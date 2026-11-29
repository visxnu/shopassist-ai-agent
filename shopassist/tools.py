"""The agent's tools: plain Python functions the LLM can ask us to run.

Design rules (good interview talking points):

1. Tools never trust the LLM. Who the customer is comes from `ToolContext`
   (set by our login/session code), never from a tool argument, so the
   model cannot be tricked into reading someone else's order.
2. "Not yours" and "doesn't exist" return the same error, so an attacker
   cannot discover which order numbers exist.
3. Business rules (return window, non-returnable items, refund limit, no
   double refunds) are enforced in code, not just described in the prompt.
   The prompt guides the model; the code guarantees the rules.
4. Tools return JSON-friendly dicts, and errors are data
   ({"error": code, "message": ...}), not exceptions, so the model can read
   them and explain the problem to the customer.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Order, Refund, Ticket
from .policy_search import PolicyIndex, default_index

REFUND_TIMELINE = {
    "UPI": "1-2 business days to the original UPI account",
    "card": "5-7 business days to the original card",
    "netbanking": "3-5 business days to the original bank account",
    "COD": "to your bank account or UPI ID after our team confirms it with you",
}


@dataclass
class ToolContext:
    session: Session
    customer_id: int                      # the authenticated customer: never from the LLM
    now: datetime = field(default_factory=datetime.now)
    refund_auto_limit: int = 2000         # rupees; above this a human must approve
    return_window_days: int = 10
    max_refunds_per_day: int = 3          # abuse limit per customer, rolling 24 hours
    policy_index: PolicyIndex | None = None


def _err(code: str, message: str, **extra) -> dict:
    return {"error": code, "message": message, **extra}


def _own_order(ctx: ToolContext, order_id: Any) -> Order | None:
    try:
        order_id = int(order_id)
    except (TypeError, ValueError):
        return None
    order = ctx.session.get(Order, order_id)
    return order if order is not None and order.customer_id == ctx.customer_id else None


def _not_found(order_id) -> dict:
    return _err("order_not_found", f"No order #{order_id} was found on this account.")


def _refunded_item_ids(order: Order) -> set[int]:
    return {i for r in order.refunds if r.status != "rejected" for i in r.item_ids}


def _return_deadline(ctx: ToolContext, order: Order) -> datetime | None:
    return order.delivered_at + timedelta(days=ctx.return_window_days) if order.delivered_at else None


# --------------------------------------------------------------------------- tools

def list_my_orders(ctx: ToolContext, limit: int = 10) -> dict:
    limit = max(1, min(int(limit), 20))
    orders = ctx.session.scalars(
        select(Order).where(Order.customer_id == ctx.customer_id).order_by(Order.created_at.desc()).limit(limit)
    ).all()
    return {"orders": [{
        "order_id": o.id,
        "placed_on": o.created_at.date().isoformat(),
        "status": o.status,
        "total": o.total,
        "items": [i.product.name for i in o.items],
    } for o in orders]}


def get_order(ctx: ToolContext, order_id: int) -> dict:
    order = _own_order(ctx, order_id)
    if order is None:
        return _not_found(order_id)
    refunded = _refunded_item_ids(order)
    deadline = _return_deadline(ctx, order)
    return {
        "order_id": order.id,
        "status": order.status,
        "placed_on": order.created_at.date().isoformat(),
        "delivered_on": order.delivered_at.date().isoformat() if order.delivered_at else None,
        "payment_method": order.payment_method,
        "total": order.total,
        "return_window_open_until": deadline.date().isoformat() if deadline else None,
        "items": [{
            "item_id": i.id,
            "product": i.product.name,
            "quantity": i.quantity,
            "unit_price": i.unit_price,
            "returnable": i.product.returnable,
            "warranty_months": i.product.warranty_months,
            "already_refunded": i.id in refunded,
        } for i in order.items],
        "refunds": [{"refund_id": r.id, "amount": r.amount, "status": r.status} for r in order.refunds],
    }


def track_shipment(ctx: ToolContext, order_id: int) -> dict:
    order = _own_order(ctx, order_id)
    if order is None:
        return _not_found(order_id)
    if order.status == "cancelled":
        return {"order_id": order.id, "status": "cancelled", "message": "This order was cancelled."}
    s = order.shipment
    if s is None:
        return {"order_id": order.id, "status": order.status,
                "message": "The order has not been shipped yet. It is usually dispatched within 1 business day."}
    delayed = s.status != "delivered" and s.eta is not None and ctx.now.date() > s.eta.date()
    return {
        "order_id": order.id,
        "carrier": s.carrier,
        "tracking_number": s.tracking_number,
        "status": s.status,
        "expected_delivery": s.eta.date().isoformat() if s.eta else None,
        "is_delayed": delayed,
        "events": s.events,
    }


def initiate_refund(ctx: ToolContext, order_id: int, reason: str, item_ids: list[int] | None = None) -> dict:
    order = _own_order(ctx, order_id)
    if order is None:
        return _not_found(order_id)
    if not reason or len(reason.strip()) < 3:
        return _err("reason_required", "Ask the customer why they want a refund before calling this tool.")

    if order.status in ("placed",):
        return _err("not_delivered", "This order has not shipped yet; it can be cancelled instead of refunded.")
    if order.status != "delivered":
        return _err("not_delivered", f"Refunds are possible only after delivery. Current status: {order.status}.")

    deadline = _return_deadline(ctx, order)
    if ctx.now > deadline:
        days = (ctx.now - order.delivered_at).days
        return _err("outside_return_window",
                    f"Delivered {days} days ago; the {ctx.return_window_days}-day return window closed on "
                    f"{deadline.date().isoformat()}. Defective items can still be claimed under warranty.")

    by_id = {i.id: i for i in order.items}
    if item_ids:
        try:
            item_ids = sorted({int(i) for i in item_ids})
        except (TypeError, ValueError):
            return _err("invalid_items", "item_ids must be a list of item_id numbers from get_order.")
        unknown = [i for i in item_ids if i not in by_id]
        if unknown:
            return _err("invalid_items", f"Items {unknown} are not part of order #{order.id}.")
        blocked = [by_id[i].product.name for i in item_ids if not by_id[i].product.returnable]
        if blocked:
            return _err("non_returnable", f"These items cannot be returned: {', '.join(blocked)}.")
    else:  # default: every returnable item in the order
        item_ids = [i.id for i in order.items if i.product.returnable]
        if not item_ids:
            return _err("non_returnable", "None of the items in this order can be returned.")

    already = sorted(set(item_ids) & _refunded_item_ids(order))
    if already:
        return _err("already_refunded", "A refund already exists for: "
                    + ", ".join(by_id[i].product.name for i in already) + ".")

    recent = ctx.session.scalar(
        select(func.count(Refund.id)).join(Order).where(
            Order.customer_id == ctx.customer_id, Refund.created_at >= ctx.now - timedelta(hours=24)))
    if recent >= ctx.max_refunds_per_day:
        return _err("refund_limit_reached", f"This account already has {recent} refund requests in the last "
                    "24 hours. Further requests must be handled by a support specialist: offer to escalate.")

    amount = sum(by_id[i].line_total for i in item_ids)
    status = "approved" if amount <= ctx.refund_auto_limit else "pending_approval"
    refund = Refund(order_id=order.id, item_ids=item_ids, amount=amount, reason=reason.strip()[:500],
                    status=status, created_at=ctx.now)
    ctx.session.add(refund)
    ctx.session.commit()

    result = {"refund_id": refund.id, "order_id": order.id, "amount": amount, "status": status,
              "items": [by_id[i].product.name for i in item_ids]}
    if status == "approved":
        result["timeline"] = REFUND_TIMELINE.get(order.payment_method, "5-7 business days")
    else:
        result["message"] = (f"Refunds above ₹{ctx.refund_auto_limit:,} are reviewed by our team within "
                             "1 business day. The customer will be notified once it is approved.")
    return result


def cancel_order(ctx: ToolContext, order_id: int, reason: str = "") -> dict:
    order = _own_order(ctx, order_id)
    if order is None:
        return _not_found(order_id)
    if order.status == "cancelled":
        return _err("already_cancelled", f"Order #{order.id} is already cancelled.")
    if order.status != "placed":
        return _err("already_shipped", f"Order #{order.id} is already {order.status} and can no longer be "
                    "cancelled. After delivery the customer can request a return within 10 days.")
    order.status = "cancelled"
    result = {"order_id": order.id, "status": "cancelled"}
    if order.payment_method != "COD":
        refund = Refund(order_id=order.id, item_ids=[i.id for i in order.items], amount=order.total,
                        reason=f"Order cancelled before shipping. {reason}".strip()[:500],
                        status="approved", created_at=ctx.now)
        ctx.session.add(refund)
        ctx.session.flush()
        result.update(refund_id=refund.id, refund_amount=order.total,
                      timeline=REFUND_TIMELINE.get(order.payment_method, "5-7 business days"))
    else:
        result["message"] = "Cash on Delivery order: nothing was charged, so no refund is needed."
    ctx.session.commit()
    return result


def search_policy(ctx: ToolContext, query: str) -> dict:
    if not query or not query.strip():
        return _err("empty_query", "Provide a question to search the policies for.")
    index = ctx.policy_index or default_index()
    hits = index.search(query, k=3)
    if not hits:
        return {"results": [], "message": "No matching policy found. Escalate if the customer needs an answer."}
    return {"results": [{"document": s.document, "section": s.heading, "text": s.text} for s, _ in hits]}


def escalate_to_human(ctx: ToolContext, reason: str, priority: str = "normal", order_id: int | None = None) -> dict:
    if priority not in ("low", "normal", "high"):
        priority = "normal"
    if order_id is not None and _own_order(ctx, order_id) is None:
        return _not_found(order_id)
    if not reason or len(reason.strip()) < 5:
        return _err("reason_required", "Summarise the customer's issue so the human agent has context.")
    ticket = Ticket(customer_id=ctx.customer_id, order_id=int(order_id) if order_id is not None else None,
                    reason=reason.strip()[:1000], priority=priority, created_at=ctx.now)
    ctx.session.add(ticket)
    ctx.session.commit()
    eta = {"high": "within 2 hours", "normal": "within 24 hours", "low": "within 48 hours"}[priority]
    return {"ticket_id": ticket.id, "priority": priority, "message": f"A support specialist will respond {eta}."}


# --------------------------------------------------------------------------- registry

@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str          # the LLM reads this to decide WHEN to call the tool: write it carefully
    parameters: dict          # JSON Schema of the arguments
    fn: Callable[..., dict]


TOOLS: list[ToolSpec] = [
    ToolSpec(
        "list_my_orders",
        "List the customer's most recent orders (id, date, status, total, item names). "
        "Use when the customer does not know their order number.",
        {"type": "object", "properties": {"limit": {"type": "integer", "description": "1-20, default 10"}}},
        list_my_orders,
    ),
    ToolSpec(
        "get_order",
        "Get full details of one of the customer's orders: items (with item_id, returnable flag, warranty), "
        "status, payment method, delivery date, return window and existing refunds.",
        {"type": "object", "properties": {"order_id": {"type": "integer"}}, "required": ["order_id"]},
        get_order,
    ),
    ToolSpec(
        "track_shipment",
        "Get the courier, tracking number, expected delivery date, delay flag and tracking events for an order.",
        {"type": "object", "properties": {"order_id": {"type": "integer"}}, "required": ["order_id"]},
        track_shipment,
    ),
    ToolSpec(
        "initiate_refund",
        "Create a refund for delivered items. Only call after the customer has clearly asked for a refund "
        "and given a reason. Omit item_ids to refund every returnable item in the order. "
        "Refunds above ₹2,000 are created as pending_approval for a human to review.",
        {"type": "object", "properties": {
            "order_id": {"type": "integer"},
            "reason": {"type": "string", "description": "The customer's reason, in their words"},
            "item_ids": {"type": "array", "items": {"type": "integer"},
                         "description": "item_id values from get_order; omit for all returnable items"},
        }, "required": ["order_id", "reason"]},
        initiate_refund,
    ),
    ToolSpec(
        "cancel_order",
        "Cancel an order that has not shipped yet (status 'placed'). Prepaid orders are refunded in full "
        "automatically. Only call after the customer has confirmed they want to cancel.",
        {"type": "object", "properties": {
            "order_id": {"type": "integer"},
            "reason": {"type": "string"},
        }, "required": ["order_id"]},
        cancel_order,
    ),
    ToolSpec(
        "search_policy",
        "Search the store's official policies (returns, refunds, shipping, warranty, payments, privacy). "
        "Always use this before answering a policy question; never answer policy questions from memory.",
        {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        search_policy,
    ),
    ToolSpec(
        "escalate_to_human",
        "Hand the conversation to a human support specialist. Use when the customer asks for a human, is "
        "very upset, the issue is outside your tools or policies, or you are unsure what to do.",
        {"type": "object", "properties": {
            "reason": {"type": "string", "description": "Short summary of the issue for the human agent"},
            "priority": {"type": "string", "enum": ["low", "normal", "high"]},
            "order_id": {"type": "integer"},
        }, "required": ["reason"]},
        escalate_to_human,
    ),
]
TOOLS_BY_NAME = {t.name: t for t in TOOLS}


def call_tool(ctx: ToolContext, name: str, args: dict | None) -> dict:
    """Single entry point the agent loop will use (Phase 2). Never raises."""
    spec = TOOLS_BY_NAME.get(name)
    if spec is None:
        return _err("unknown_tool", f"There is no tool called {name!r}.")
    args = dict(args or {})
    allowed = set(spec.parameters.get("properties", {}))
    args = {k: v for k, v in args.items() if k in allowed}   # drop anything the model invented
    missing = [r for r in spec.parameters.get("required", []) if r not in args]
    if missing:
        return _err("missing_arguments", f"Missing required arguments: {missing}.")
    try:
        return spec.fn(ctx, **args)
    except Exception as exc:  # a tool bug must not crash the conversation
        ctx.session.rollback()
        return _err("tool_failed", f"{type(exc).__name__}: {exc}")
