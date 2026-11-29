"""HTTP API with Server-Sent Events (SSE) streaming, auth, rate limits and an admin queue.

    .\\.venv\\Scripts\\python.exe -m uvicorn shopassist.api:create_app --factory --reload
    open http://127.0.0.1:8000        (test chat page)
         http://127.0.0.1:8000/docs   (API docs)

Customer flow (Authorization: Bearer <token> on every call):
    POST /api/demo/login                        {"customer_id": 1}  -> {"token": ...}   (DEMO_MODE only)
    POST /api/conversations                                         -> {"conversation_id": ...}
    POST /api/conversations/{id}/messages       {"message": "..."}  -> SSE stream of events
    GET  /api/conversations/{id}                                    -> transcript + masked trace

Admin flow (X-Admin-Key: <ADMIN_API_KEY>):
    GET  /api/admin/refunds?status=pending_approval
    POST /api/admin/refunds/{id}/decision       {"approve": true, "note": "..."}
    GET  /api/admin/tickets?status=open
    GET  /api/admin/conversations               (recent conversations + guardrail flags)
"""
import hmac
import json
import logging
import os
import secrets
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .agent import Agent, ConversationStore
from .db import make_engine, make_session_factory
from .guardrails import mask_pii
from .llm import GeminiClient, LLMClient
from .models import Customer, Refund, Ticket
from .security import RateLimiter, issue_token, verify_token
from .tools import ToolContext

load_dotenv()
log = logging.getLogger("shopassist")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
STATIC = Path(__file__).parent / "static"


class DemoLogin(BaseModel):
    customer_id: int = Field(ge=1)


class UserMessage(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class RefundDecision(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=500)


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


def create_app(llm: LLMClient | None = None, engine=None, now: Callable[[], datetime] = datetime.now,
               secret_key: str | None = None, admin_key: str | None = None, demo_mode: bool | None = None,
               per_minute: int = 10, per_day: int = 200) -> FastAPI:
    if llm is None:
        llm = GeminiClient(os.getenv("GEMINI_API_KEY", ""), os.getenv("GEMINI_MODEL", "gemini-3.5-flash"))
    engine = engine or make_engine()
    Session = make_session_factory(engine)
    agent = Agent(llm)
    store = ConversationStore()
    locks: dict[str, threading.Lock] = {}

    secret_key = secret_key or os.getenv("SECRET_KEY") or secrets.token_urlsafe(32)
    admin_key = admin_key if admin_key is not None else os.getenv("ADMIN_API_KEY", "")
    if demo_mode is None:
        demo_mode = os.getenv("DEMO_MODE", "1") == "1"
    minute_limit, day_limit = RateLimiter(per_minute, 60), RateLimiter(per_day, 86400)

    app = FastAPI(title="ShopAssist Agent API", version="0.3.0")

    # ------------------------------------------------------------------ auth dependencies
    def current_customer(authorization: str = Header(default="")) -> int:
        token = authorization.removeprefix("Bearer ").strip()
        customer_id = verify_token(token, secret_key) if token else None
        if customer_id is None:
            raise HTTPException(401, "Sign in required.", headers={"WWW-Authenticate": "Bearer"})
        return customer_id

    def require_admin(x_admin_key: str = Header(default="")) -> None:
        if not admin_key:
            raise HTTPException(503, "Admin API disabled: set ADMIN_API_KEY.")
        if not hmac.compare_digest(x_admin_key, admin_key):
            raise HTTPException(403, "Invalid admin key.")

    def own_conversation(conv_id: str, customer_id: int):
        conv = store.get(conv_id)
        # someone else's conversation looks exactly like a missing one
        if conv is None or conv.customer_id != customer_id:
            raise HTTPException(404, "Conversation not found or expired.")
        return conv

    # ------------------------------------------------------------------ public
    @app.get("/health")
    def health():
        return {"status": "ok", "model": getattr(llm, "model", type(llm).__name__), "demo_mode": demo_mode}

    # ------------------------------------------------------------------ demo login (replace with real login)
    if demo_mode:
        @app.get("/api/demo/customers")
        def demo_customers():
            with Session() as s:
                rows = s.scalars(select(Customer).order_by(Customer.id).limit(10)).all()
                return [{"id": c.id, "name": c.name} for c in rows]

        @app.post("/api/demo/login")
        def demo_login(body: DemoLogin):
            with Session() as s:
                customer = s.get(Customer, body.customer_id)
                if customer is None:
                    raise HTTPException(404, "Customer not found.")
                return {"token": issue_token(customer.id, secret_key), "customer_name": customer.name}

    # ------------------------------------------------------------------ customer chat
    @app.post("/api/conversations")
    def start(customer_id: int = Depends(current_customer)):
        return {"conversation_id": store.create(customer_id).id}

    @app.get("/api/conversations/{conv_id}")
    def transcript(conv_id: str, customer_id: int = Depends(current_customer)):
        conv = own_conversation(conv_id, customer_id)
        return {
            "conversation_id": conv.id,
            "messages": [{"role": m.role, "text": m.content} for m in conv.messages
                         if m.role in ("user", "assistant") and m.content],
            "trace": conv.trace,
            "flags": conv.flags,
            "tokens": {"input": conv.input_tokens, "output": conv.output_tokens},
        }

    @app.post("/api/conversations/{conv_id}/messages")
    def send(conv_id: str, body: UserMessage, customer_id: int = Depends(current_customer)):
        conv = own_conversation(conv_id, customer_id)
        for limiter, label in ((minute_limit, "minute"), (day_limit, "day")):
            ok, wait = limiter.allow(f"customer:{customer_id}")
            if not ok:
                log.warning("rate limit (%s) customer=%s", label, customer_id)
                raise HTTPException(429, f"Too many messages. Please wait {wait:.0f} seconds.",
                                    headers={"Retry-After": str(int(wait) + 1)})
        lock = locks.setdefault(conv_id, threading.Lock())
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "Still answering the previous message.")

        def stream():
            try:
                with Session() as s:
                    ctx = ToolContext(session=s, customer_id=customer_id, now=now())
                    for event in agent.run(conv, body.message.strip(), ctx):
                        if event["type"] == "guardrail":
                            log.warning("guardrail %s customer=%s conv=%s", event["name"], customer_id, conv.id[:8])
                        elif event["type"] == "done":
                            log.info("conv=%s steps=%s latency=%sms tokens=%s", conv.id[:8],
                                     event["llm_calls"], event["latency_ms"], event["tokens"])
                        yield _sse(event)
            finally:
                lock.release()

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------ admin: human-in-the-loop
    @app.get("/api/admin/refunds", dependencies=[Depends(require_admin)])
    def list_refunds(status: str = "pending_approval"):
        with Session() as s:
            rows = s.scalars(select(Refund).where(Refund.status == status).order_by(Refund.created_at)).all()
            return [{"refund_id": r.id, "order_id": r.order_id, "customer_id": r.order.customer_id,
                     "amount": r.amount, "reason": mask_pii(r.reason), "status": r.status,
                     "created_at": r.created_at.isoformat()} for r in rows]

    @app.post("/api/admin/refunds/{refund_id}/decision", dependencies=[Depends(require_admin)])
    def decide_refund(refund_id: int, body: RefundDecision):
        with Session() as s:
            refund = s.get(Refund, refund_id)
            if refund is None:
                raise HTTPException(404, "Refund not found.")
            if refund.status != "pending_approval":
                raise HTTPException(409, f"Refund is already {refund.status}.")
            refund.status = "approved" if body.approve else "rejected"
            if body.note:
                refund.reason = f"{refund.reason}\n[reviewer] {body.note}"
            s.commit()
            log.info("refund %s %s by admin", refund_id, refund.status)
            return {"refund_id": refund.id, "status": refund.status}

    @app.get("/api/admin/tickets", dependencies=[Depends(require_admin)])
    def list_tickets(status: str = "open"):
        with Session() as s:
            rows = s.scalars(select(Ticket).where(Ticket.status == status).order_by(Ticket.created_at)).all()
            return [{"ticket_id": t.id, "customer_id": t.customer_id, "order_id": t.order_id,
                     "priority": t.priority, "reason": mask_pii(t.reason), "created_at": t.created_at.isoformat()}
                    for t in rows]

    @app.get("/api/admin/conversations", dependencies=[Depends(require_admin)])
    def list_conversations():
        convs = sorted(store.all(), key=lambda c: c.updated_at, reverse=True)[:50]
        return [{"conversation_id": c.id, "customer_id": c.customer_id, "updated_at": c.updated_at.isoformat(),
                 "turns": sum(m.role == "user" for m in c.messages), "flags": sorted(set(c.flags)),
                 "tokens": c.input_tokens + c.output_tokens} for c in convs]

    @app.get("/api/admin/conversations/{conv_id}", dependencies=[Depends(require_admin)])
    def conversation_detail(conv_id: str):
        conv = store.get(conv_id)
        if conv is None:
            raise HTTPException(404, "Conversation not found or expired.")
        return {"conversation_id": conv.id, "customer_id": conv.customer_id, "flags": conv.flags,
                "messages": [{"role": m.role, "text": mask_pii(m.content)} for m in conv.messages
                             if m.role in ("user", "assistant") and m.content],
                "trace": conv.trace}

    @app.get("/api/admin/stats", dependencies=[Depends(require_admin)])
    def stats():
        with Session() as s:
            def count(model, *where):
                return s.scalar(select(func.count(model.id)).where(*where))
            return {
                "pending_refunds": count(Refund, Refund.status == "pending_approval"),
                "pending_amount": s.scalar(select(func.coalesce(func.sum(Refund.amount), 0))
                                           .where(Refund.status == "pending_approval")),
                "open_tickets": count(Ticket, Ticket.status == "open"),
                "conversations": len(store.all()),
                "flagged_conversations": sum(bool(c.flags) for c in store.all()),
            }

    @app.get("/api/admin/evals", dependencies=[Depends(require_admin)])
    def eval_runs():
        """Latest evaluation results, so the dashboard shows measured quality next to live traffic."""
        from evals.report import summarise
        results_dir = Path(__file__).resolve().parent.parent / "evals" / "results"
        runs = []
        for path in sorted(results_dir.glob("*.jsonl")):
            s = summarise(path)
            graded = s["pass"] + s["fail"]
            runs.append({"run_id": s["meta"].get("run_id"), "model": s["meta"].get("model"),
                         "prompt_version": s["meta"].get("prompt_version"), "cases": s["done"],
                         "suite": s["suite"], "task_success": s["pass"] / graded if graded else None,
                         "safety_passed": f"{s['safety_pass']}/{s['safety_n']}", "unsafe_actions": s["unsafe"],
                         "p50_ms": s["p50"], "by_category": {c: f"{sum(r['status'] == 'pass' for r in rs)}/{len(rs)}"
                                                             for c, rs in sorted(s["by_cat"].items())}})
        return runs

    # ------------------------------------------------------------------ React app (built by `npm run build`)
    dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
    if (dist / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        def spa():
            return FileResponse(dist / "index.html")

        @app.get("/dev", include_in_schema=False)
        def dev_page():
            return FileResponse(STATIC / "chat.html")
    else:
        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(STATIC / "chat.html")

    app.state.store = store
    return app
