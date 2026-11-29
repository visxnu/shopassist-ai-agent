"""Fill the database with a realistic, reproducible store.

    python -m shopassist.seed            # creates data/shop.db

Customers 1 and 2 have hand-written orders covering every interesting case
(refund allowed, refund too late, refund needs approval, non-returnable item,
in transit, not yet shipped). Tests and demos rely on these. Everyone else is
random but deterministic (seeded), so results are repeatable.
"""
import random
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from .db import Base, make_engine, make_session_factory
from .models import Customer, Order, OrderItem, Product, Shipment

PRODUCTS = [
    # name, category, price, warranty_months, returnable
    ("Wireless Earbuds Pro", "audio", 1499, 12, True),
    ("Over-Ear ANC Headphones", "audio", 6999, 12, True),
    ("Portable Bluetooth Speaker", "audio", 2499, 12, True),
    ("USB-C Cable 1m", "accessories", 299, 6, True),
    ("65W GaN Fast Charger", "accessories", 1899, 12, True),
    ("20000mAh Power Bank", "accessories", 1299, 6, True),
    ("Silicone Phone Case", "accessories", 399, 0, True),
    ("Smartwatch Fit 3", "wearables", 4999, 12, True),
    ("Fitness Band Lite", "wearables", 1999, 12, True),
    ("Android Phone X5 (8/128GB)", "phones", 18999, 12, True),
    ("Android Phone X7 (12/256GB)", "phones", 32999, 12, True),
    ("Ultrabook 14 (i5, 16GB)", "laptops", 54999, 12, True),
    ("Gaming Laptop 15 (RTX)", "laptops", 89999, 24, True),
    ("Wireless Mouse", "accessories", 699, 12, True),
    ("Mechanical Keyboard", "accessories", 3499, 12, True),
    ("1TB Portable SSD", "storage", 6499, 36, True),
    ("64GB Pendrive", "storage", 549, 24, True),
    ("Store Gift Card ₹1000", "gift_cards", 1000, 0, False),
    ("Antivirus 1-Year Licence", "software", 799, 0, False),
    ("Smart LED Bulb (2-pack)", "smart_home", 899, 12, True),
]

FIRST = ["Anjali", "Rahul", "Arjun", "Meera", "Akhil", "Fathima", "Nikhil", "Sneha", "Vishnu", "Aisha",
         "Rohan", "Divya", "Karthik", "Lakshmi", "Faisal", "Priya", "Sanjay", "Neha", "Joel", "Ananya"]
LAST = ["Menon", "Nair", "Pillai", "Kumar", "Thomas", "Rahman", "Varghese", "Iyer", "Shetty", "Joseph",
        "Krishnan", "Das", "Reddy", "George", "Hegde"]
CITIES = ["Kochi", "Kozhikode", "Thiruvananthapuram", "Kasaragod", "Bengaluru", "Mangaluru", "Chennai",
          "Thrissur", "Kannur", "Hyderabad"]
CARRIERS = ["BlueDart", "Delhivery", "Ekart", "India Post"]
PAYMENTS = ["UPI", "UPI", "UPI", "card", "COD", "netbanking"]   # UPI is most common in India


def _shipment(rng: random.Random, order: Order, status: str, now: datetime) -> Shipment:
    carrier = rng.choice(CARRIERS)
    placed = order.created_at
    events = [{"at": placed.isoformat(), "location": "Bengaluru Warehouse", "status": "packed"}]
    eta = placed + timedelta(days=4)
    if status in ("shipped", "out_for_delivery", "delivered"):
        events.append({"at": (placed + timedelta(days=1)).isoformat(), "location": "Bengaluru Hub", "status": "shipped"})
    if status in ("out_for_delivery", "delivered"):
        at = order.delivered_at or now
        events.append({"at": (at - timedelta(hours=6)).isoformat(), "location": order.customer.city,
                       "status": "out_for_delivery"})
    if status == "delivered":
        events.append({"at": order.delivered_at.isoformat(), "location": order.customer.city, "status": "delivered"})
        eta = order.delivered_at
    return Shipment(order=order, carrier=carrier, tracking_number=f"{carrier[:2].upper()}{rng.randint(10**9, 10**10 - 1)}",
                    status=status, eta=eta, events=events)


def _order(session: Session, rng: random.Random, oid: int, customer: Customer, items: list[tuple[Product, int]],
           status: str, created: datetime, now: datetime, delivered: datetime | None = None,
           payment: str | None = None) -> Order:
    order = Order(id=oid, customer=customer, status=status, payment_method=payment or rng.choice(PAYMENTS),
                  created_at=created, delivered_at=delivered,
                  total=sum(p.price * q for p, q in items))
    order.items = [OrderItem(product=p, quantity=q, unit_price=p.price) for p, q in items]
    session.add(order)
    if status != "placed" and status != "cancelled":
        session.add(_shipment(rng, order, status, now))
    return order


def seed(session: Session, now: datetime | None = None, n_customers: int = 50, n_random_orders: int = 194) -> None:
    now = (now or datetime.now()).replace(microsecond=0)
    rng = random.Random(42)

    products = [Product(id=i, name=n, category=c, price=p, warranty_months=w, returnable=r)
                for i, (n, c, p, w, r) in enumerate(PRODUCTS, start=1)]
    session.add_all(products)
    P = {p.name: p for p in products}

    customers = [
        Customer(id=1, name="Anjali Menon", email="anjali.menon@example.com", phone="+91 98470 11111",
                 city="Kochi", created_at=now - timedelta(days=400)),
        Customer(id=2, name="Rahul Nair", email="rahul.nair@example.com", phone="+91 98470 22222",
                 city="Kozhikode", created_at=now - timedelta(days=200)),
    ]
    for cid in range(3, n_customers + 1):
        first, last = rng.choice(FIRST), rng.choice(LAST)
        customers.append(Customer(
            id=cid, name=f"{first} {last}", email=f"{first.lower()}.{last.lower()}{cid}@example.com",
            phone=f"+91 9{rng.randint(100000000, 999999999)}", city=rng.choice(CITIES),
            created_at=now - timedelta(days=rng.randint(30, 900))))
    session.add_all(customers)
    C = {c.id: c for c in customers}
    d = lambda days: now - timedelta(days=days)

    # ---- hand-written demo scenarios ----
    _order(session, rng, 1001, C[1], [(P["Wireless Earbuds Pro"], 1), (P["USB-C Cable 1m"], 1)],
           "delivered", d(6), now, delivered=d(3), payment="UPI")                 # refundable, small amount
    _order(session, rng, 1002, C[1], [(P["Portable Bluetooth Speaker"], 1)],
           "delivered", d(28), now, delivered=d(25), payment="card")              # outside 10-day window
    _order(session, rng, 1003, C[1], [(P["Smartwatch Fit 3"], 1)],
           "shipped", d(2), now, payment="UPI")                                   # in transit
    _order(session, rng, 1004, C[1], [(P["Ultrabook 14 (i5, 16GB)"], 1)],
           "delivered", d(5), now, delivered=d(2), payment="card")                # big refund -> approval
    _order(session, rng, 1005, C[2], [(P["Store Gift Card ₹1000"], 1), (P["Silicone Phone Case"], 1)],
           "delivered", d(3), now, delivered=d(1), payment="UPI")                 # non-returnable item
    _order(session, rng, 1006, C[2], [(P["20000mAh Power Bank"], 1)],
           "placed", d(0), now, payment="COD")                                    # not shipped yet

    # ---- random history for everyone else ----
    for oid in range(1007, 1007 + n_random_orders):
        cust = C[rng.randint(3, n_customers)]
        items = [(p, rng.choice([1, 1, 1, 2])) for p in rng.sample(products, rng.choice([1, 1, 2, 3]))]
        age = rng.randint(0, 90)
        created = d(age) - timedelta(hours=rng.randint(0, 23))
        if age <= 1:
            status, delivered = "placed", None
        elif age <= 3:
            status, delivered = rng.choice(["shipped", "out_for_delivery"]), None
        elif rng.random() < 0.06:
            status, delivered = "cancelled", None
        else:
            status, delivered = "delivered", created + timedelta(days=rng.randint(2, 5))
        _order(session, rng, oid, cust, items, status, created, now, delivered)

    session.commit()


def reset_and_seed(engine, now: datetime | None = None) -> None:
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with make_session_factory(engine)() as s:
        seed(s, now)


if __name__ == "__main__":
    engine = make_engine()
    reset_and_seed(engine)
    with make_session_factory(engine)() as s:
        print(f"Seeded {s.query(Customer).count()} customers, {s.query(Order).count()} orders, "
              f"{s.query(Product).count()} products -> {engine.url}")
