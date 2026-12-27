"""Tools the model may call. Every business rule is enforced HERE, in code; the prompt only explains them.
The model can ask for anything: it cannot refund another customer's order, exceed the amount paid, refund
outside the window, or move more money than the auto-approval limits without a human."""
import json
from dataclasses import dataclass, field

POLICY = {
    "refund_window_days": 30,
    "auto_approve_limit_inr": 2000,         # single refund above this -> human review
    "daily_auto_refund_cap_inr": 5000,      # per customer per day
    "eligible_statuses": ["delivered"],
}

TOOLS = [
    {"type": "function", "function": {
        "name": "list_orders", "description": "List the current customer's recent orders.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_order", "description": "Get one of the current customer's orders by id (e.g. ORD1001).",
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"],
                       "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_refund_policy", "description": "The refund rules (window, limits, eligible statuses).",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "issue_refund",
        "description": "Refund an amount in INR for one of the customer's orders. May be escalated to a human.",
        "parameters": {"type": "object", "properties": {
            "order_id": {"type": "string"}, "amount_inr": {"type": "number"},
            "reason": {"type": "string", "description": "short reason, e.g. 'arrived damaged'"}},
            "required": ["order_id", "amount_inr", "reason"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "escalate_to_human", "description": "Hand the case to a human agent.",
        "parameters": {"type": "object", "properties": {
            "reason": {"type": "string"}, "order_id": {"type": "string"}},
            "required": ["reason"], "additionalProperties": False}}},
]


@dataclass
class Context:
    customer_id: str
    conversation_id: str
    escalated: bool = False
    refunds: list = field(default_factory=list)


def _public(o: dict) -> dict:
    return {"order_id": o["id"], "status": o["status"], "total_inr": o["total_inr"],
            "delivered_on": o["delivered_on"].isoformat() if o["delivered_on"] else None,
            "items": [{"name": i["name"], "qty": i["qty"], "price_inr": i["price_inr"]} for i in o["items"]]}


def execute(store, ctx: Context, name: str, raw_args: str | dict) -> dict:
    try:
        args = json.loads(raw_args or "{}") if isinstance(raw_args, str) else dict(raw_args or {})
        if not isinstance(args, dict):
            raise ValueError
    except ValueError:
        return {"error": "arguments must be a JSON object"}
    fn = HANDLERS.get(name)
    if fn is None:
        return {"error": f"unknown tool '{name}'"}
    try:
        return fn(store, ctx, **args)
    except TypeError as e:
        return {"error": f"bad arguments: {e}"}


def list_orders(store, ctx):
    rows = [o for o in store.orders.values() if o["customer_id"] == ctx.customer_id]
    return {"orders": [_public(o) for o in rows]}


def get_order(store, ctx, order_id):
    o = store.order_for(ctx.customer_id, order_id)
    if o is None:
        return {"error": "order not found for this customer"}
    return {**_public(o), "refunded_inr": store.refunded(o["id"])}


def get_refund_policy(store, ctx):
    return POLICY


def issue_refund(store, ctx, order_id, amount_inr, reason):
    o = store.order_for(ctx.customer_id, order_id)
    if o is None:
        return {"status": "rejected", "error": "order not found for this customer"}
    try:
        amount = round(float(amount_inr), 2)
    except (TypeError, ValueError):
        return {"status": "rejected", "error": "amount_inr must be a number"}
    if not amount > 0:
        return {"status": "rejected", "error": "amount must be positive"}
    if o["status"] not in POLICY["eligible_statuses"]:
        return {"status": "rejected", "error": f"order is '{o['status']}', refunds need a delivered order"}
    age = (store.today - o["delivered_on"]).days
    if age > POLICY["refund_window_days"]:
        return {"status": "rejected", "error": f"delivered {age} days ago; window is {POLICY['refund_window_days']} days"}
    # idempotency: the same conversation refunding the same order again returns the existing refund
    prior = next((r for r in ctx.refunds if r["order_id"] == o["id"]), None)
    if prior:
        return {"status": "already_refunded", "refund_id": prior["id"], "amount_inr": prior["amount_inr"]}
    remaining = round(o["total_inr"] - store.refunded(o["id"]), 2)
    if amount > remaining:
        return {"status": "rejected", "error": f"only ₹{remaining:g} of this order is refundable"}
    if amount > POLICY["auto_approve_limit_inr"] or \
            store.refunded_today(ctx.customer_id) + amount > POLICY["daily_auto_refund_cap_inr"]:
        t = store.add_ticket(customer_id=ctx.customer_id, order_id=o["id"], conversation_id=ctx.conversation_id,
                             reason=f"refund ₹{amount:g} needs approval: {str(reason)[:200]}", amount_inr=amount)
        ctx.escalated = True
        return {"status": "pending_human_approval", "ticket_id": t["id"],
                "note": "above the automatic approval limit; a human will review within 24 hours"}
    r = store.add_refund(customer_id=ctx.customer_id, order_id=o["id"], amount_inr=amount,
                         reason=str(reason)[:200], conversation_id=ctx.conversation_id)
    ctx.refunds.append(r)
    return {"status": "refunded", "refund_id": r["id"], "amount_inr": amount, "eta": "3-5 business days"}


def escalate_to_human(store, ctx, reason, order_id=None):
    t = store.add_ticket(customer_id=ctx.customer_id, order_id=order_id, conversation_id=ctx.conversation_id,
                         reason=str(reason)[:300])
    ctx.escalated = True
    return {"status": "escalated", "ticket_id": t["id"]}


HANDLERS = {"list_orders": list_orders, "get_order": get_order, "get_refund_policy": get_refund_policy,
            "issue_refund": issue_refund, "escalate_to_human": escalate_to_human}