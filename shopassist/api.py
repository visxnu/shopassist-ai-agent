"""HTTP API with Server-Sent Events (SSE) streaming.

    .\\.venv\\Scripts\\python.exe -m uvicorn shopassist.api:create_app --factory --reload
    open http://127.0.0.1:8000        (test chat page)
         http://127.0.0.1:8000/docs   (API docs)

Flow:
    POST /api/conversations                     {"customer_id": 1}      -> {"conversation_id": ...}
    POST /api/conversations/{id}/messages       {"message": "..."}      -> stream of events:
        data: {"type": "tool_call",   "name": "get_order", "args": {...}}
        data: {"type": "tool_result", "name": "get_order", "ok": true, ...}
        data: {"type": "message",     "text": "Your order ..."}
        data: {"type": "done",        "latency_ms": 2140, "tokens": {...}}

Login is simulated (pick a customer id) until Phase 3 adds real authentication.
"""
import json
import logging
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from .agent import Agent, ConversationStore
from .db import make_engine, make_session_factory
from .llm import GeminiClient, LLMClient
from .models import Customer
from .tools import ToolContext

load_dotenv()
log = logging.getLogger("shopassist")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
STATIC = Path(__file__).parent / "static"


class NewConversation(BaseModel):
    customer_id: int = Field(ge=1)


class UserMessage(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


def create_app(llm: LLMClient | None = None, engine=None,
               now: Callable[[], datetime] = datetime.now) -> FastAPI:
    if llm is None:
        llm = GeminiClient(os.getenv("GEMINI_API_KEY", ""), os.getenv("GEMINI_MODEL", "gemini-2.5-flash"))
    engine = engine or make_engine()
    Session = make_session_factory(engine)
    agent = Agent(llm)
    store = ConversationStore()
    locks: dict[str, threading.Lock] = {}

    app = FastAPI(title="ShopAssist Agent API", version="0.2.0")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "chat.html")

    @app.get("/health")
    def health():
        return {"status": "ok", "model": getattr(llm, "model", type(llm).__name__)}

    @app.get("/api/customers")
    def demo_customers():
        """Demo-only login picker. Removed in Phase 3."""
        with Session() as s:
            rows = s.scalars(select(Customer).order_by(Customer.id).limit(10)).all()
            return [{"id": c.id, "name": c.name, "city": c.city} for c in rows]

    @app.post("/api/conversations")
    def start(body: NewConversation):
        with Session() as s:
            customer = s.get(Customer, body.customer_id)
            if customer is None:
                raise HTTPException(404, "Customer not found.")
            conv = store.create(customer.id)
            return {"conversation_id": conv.id, "customer_name": customer.name}

    @app.get("/api/conversations/{conv_id}")
    def transcript(conv_id: str):
        conv = store.get(conv_id)
        if conv is None:
            raise HTTPException(404, "Conversation not found or expired.")
        return {
            "conversation_id": conv.id,
            "customer_id": conv.customer_id,
            "messages": [{"role": m.role, "text": m.content} for m in conv.messages
                         if m.role in ("user", "assistant") and m.content],
            "trace": conv.trace,
            "tokens": {"input": conv.input_tokens, "output": conv.output_tokens},
        }

    @app.post("/api/conversations/{conv_id}/messages")
    def send(conv_id: str, body: UserMessage):
        conv = store.get(conv_id)
        if conv is None:
            raise HTTPException(404, "Conversation not found or expired.")
        lock = locks.setdefault(conv_id, threading.Lock())
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "Still answering the previous message.")

        def stream():
            try:
                with Session() as s:
                    ctx = ToolContext(session=s, customer_id=conv.customer_id, now=now())
                    for event in agent.run(conv, body.message.strip(), ctx):
                        if event["type"] == "done":
                            log.info("conv=%s steps=%s latency=%sms tokens=%s", conv.id[:8],
                                     event["llm_calls"], event["latency_ms"], event["tokens"])
                        yield _sse(event)
            finally:
                lock.release()

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    app.state.store = store
    return app
