"""Order book and refund ledger for the demo. In-memory and seeded from data/orders.json;
relative dates ("-5d") are resolved against `today` so the demo data never goes stale.
Replace with your order service + payments API in production: the guards in tools.py stay the same."""
import itertools
import json
import threading
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data" / "orders.json"


def _resolve(day, today: date):
    if day is None:
        return None
    if isinstance(day, str) and day.startswith("-") and day.endswith("d"):
        return today - timedelta(days=int(day[1:-1]))
    return date.fromisoformat(day)


@dataclass
class Store:
    today: date = field(default_factory=date.today)
    customers: dict = field(default_factory=dict)
    orders: dict = field(default_factory=dict)
    refunds: list = field(default_factory=list)
    tickets: list = field(default_factory=list)

    def __post_init__(self):
        self._lock = threading.Lock()
        self._ids = itertools.count(1)

    @classmethod
    def load(cls, path: Path = DATA, today: date | None = None) -> "Store":
        raw = json.loads(Path(path).read_text())
        s = cls(today=today or date.today(), customers=raw["customers"])
        for o in raw["orders"]:
            s.orders[o["id"]] = {**o, "delivered_on": _resolve(o.get("delivered_on"), s.today)}
        return s

    def order_for(self, customer_id: str, order_id: str):
        o = self.orders.get(str(order_id).strip().upper())
        return o if o and o["customer_id"] == customer_id else None      # never reveal other customers' orders

    def refunded(self, order_id: str) -> float:
        return sum(r["amount_inr"] for r in self.refunds if r["order_id"] == order_id)

    def refunded_today(self, customer_id: str) -> float:
        return sum(r["amount_inr"] for r in self.refunds if r["customer_id"] == customer_id and r["day"] == self.today)

    def add_refund(self, **kw) -> dict:
        with self._lock:
            r = {"id": f"RF{next(self._ids):05d}", "day": self.today, **kw}
            self.refunds.append(r)
            return r

    def add_ticket(self, **kw) -> dict:
        with self._lock:
            t = {"id": f"TK{next(self._ids):05d}", **kw}
            self.tickets.append(t)
            return t