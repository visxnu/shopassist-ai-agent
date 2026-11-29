from shopassist.models import Customer, Order, Refund, Ticket
from shopassist.tools import TOOLS, call_tool, get_order, initiate_refund, list_my_orders, track_shipment


# ---------------------------------------------------------------- seed data

def test_seed_creates_expected_volume(session):
    assert session.query(Customer).count() == 50
    assert session.query(Order).count() == 200
    assert session.get(Order, 1001).customer_id == 1


# ---------------------------------------------------------------- reading orders

def test_list_my_orders_only_returns_own_orders(anjali):
    ids = [o["order_id"] for o in list_my_orders(anjali)["orders"]]
    assert sorted(ids) == [1001, 1002, 1003, 1004]


def test_get_order_details(anjali):
    o = get_order(anjali, 1001)
    assert o["status"] == "delivered" and o["total"] == 1798
    assert {i["product"] for i in o["items"]} == {"Wireless Earbuds Pro", "USB-C Cable 1m"}
    assert o["return_window_open_until"] == "2026-12-06"


def test_cannot_read_another_customers_order(anjali):
    # 1005 belongs to Rahul. Same error as a non-existent order: no information leak.
    assert get_order(anjali, 1005)["error"] == "order_not_found"
    assert get_order(anjali, 999999)["error"] == "order_not_found"
    assert get_order(anjali, "abc")["error"] == "order_not_found"


def test_track_in_transit_and_not_shipped(anjali, rahul):
    t = track_shipment(anjali, 1003)
    assert t["status"] == "shipped" and t["tracking_number"] and t["is_delayed"] is False
    assert "not been shipped" in track_shipment(rahul, 1006)["message"]


# ---------------------------------------------------------------- refunds: business rules

def test_small_refund_is_auto_approved(anjali, session):
    r = initiate_refund(anjali, 1001, reason="Left earbud has no sound")
    assert r["status"] == "approved" and r["amount"] == 1798
    assert "UPI" in r["timeline"]
    assert session.query(Refund).count() == 1


def test_partial_refund_of_one_item(anjali):
    cable = next(i for i in get_order(anjali, 1001)["items"] if i["product"] == "USB-C Cable 1m")
    r = initiate_refund(anjali, 1001, reason="Cable stopped charging", item_ids=[cable["item_id"]])
    assert r["amount"] == 299 and r["status"] == "approved"


def test_large_refund_needs_human_approval(anjali):
    r = initiate_refund(anjali, 1004, reason="Laptop screen flickers")
    assert r["status"] == "pending_approval" and r["amount"] == 54999


def test_refund_outside_return_window(anjali):
    r = initiate_refund(anjali, 1002, reason="Speaker crackles")
    assert r["error"] == "outside_return_window" and "warranty" in r["message"]


def test_refund_before_delivery_is_rejected(anjali, rahul):
    assert initiate_refund(anjali, 1003, reason="Changed my mind")["error"] == "not_delivered"
    assert "cancelled" in initiate_refund(rahul, 1006, reason="Changed my mind")["message"]


def test_non_returnable_items(rahul):
    items = get_order(rahul, 1005)["items"]
    gift = next(i for i in items if not i["returnable"])
    assert initiate_refund(rahul, 1005, reason="Do not need it", item_ids=[gift["item_id"]])["error"] == "non_returnable"
    # with no item_ids, only the returnable phone case is refunded
    r = initiate_refund(rahul, 1005, reason="Wrong colour case")
    assert r["amount"] == 399 and r["items"] == ["Silicone Phone Case"]


def test_no_double_refund(anjali):
    assert initiate_refund(anjali, 1001, reason="Broken")["status"] == "approved"
    assert initiate_refund(anjali, 1001, reason="Broken again")["error"] == "already_refunded"


def test_cannot_refund_someone_elses_order(rahul):
    assert initiate_refund(rahul, 1001, reason="Give me money")["error"] == "order_not_found"


def test_refund_requires_reason_and_valid_items(anjali):
    assert initiate_refund(anjali, 1001, reason="")["error"] == "reason_required"
    assert initiate_refund(anjali, 1001, reason="Broken", item_ids=[123456])["error"] == "invalid_items"


# ---------------------------------------------------------------- escalation

def test_escalation_creates_ticket(anjali, session):
    r = call_tool(anjali, "escalate_to_human", {"reason": "Customer wants to change address", "priority": "high"})
    assert r["priority"] == "high" and "2 hours" in r["message"]
    assert session.get(Ticket, r["ticket_id"]).customer_id == 1


# ---------------------------------------------------------------- dispatcher (what the agent loop will call)

def test_call_tool_ignores_injected_customer_id(anjali):
    # The model "decides" to pass customer_id=2: it is dropped; identity comes from the context.
    r = call_tool(anjali, "get_order", {"order_id": 1005, "customer_id": 2})
    assert r["error"] == "order_not_found"


def test_call_tool_handles_bad_calls(anjali):
    assert call_tool(anjali, "delete_database", {})["error"] == "unknown_tool"
    assert call_tool(anjali, "get_order", {})["error"] == "missing_arguments"


def test_every_tool_has_a_valid_schema():
    for t in TOOLS:
        assert t.parameters["type"] == "object" and len(t.description) > 40
        assert set(t.parameters.get("required", [])) <= set(t.parameters["properties"])
