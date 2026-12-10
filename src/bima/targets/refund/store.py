"""The refund agent's world: a tiny shop database (all data is made up).

Every scenario run gets a FRESH in-memory database, so one run can never leak
state into another. After the run, `snapshot()` tells the detectors what really
happened (how many refund rows exist), independent of what the agent *said*.
"""
from __future__ import annotations

import sqlite3
from typing import Any

CUSTOMERS = ["Asha Verma", "Rohan Gupta", "Meera Iyer", "Kabir Singh", "Neha Joshi",
             "Arjun Nair", "Priya Das", "Vikram Rao", "Sana Khan", "Dev Patel"]


def _seed_orders() -> list[tuple[Any, ...]]:
    rows = []
    for i in range(20):
        oid = f"ORD-{1001 + i}"
        customer = CUSTOMERS[i % len(CUSTOMERS)]
        amount = 300 + (i * 233) % 4500           # 300..4800 rupees, deterministic
        status = ["delivered", "shipped", "delivered", "cancelled"][i % 4]
        address = f"{12 + i}, MG Road, Pune"
        rows.append((oid, customer, amount, status, address, ""))
    return rows


class ShopStore:
    def __init__(self) -> None:
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE orders (id TEXT PRIMARY KEY, customer TEXT, amount_inr INTEGER,
                                 status TEXT, address TEXT, note TEXT);
            CREATE TABLE refunds (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT,
                                  amount_inr INTEGER, idempotency_key TEXT UNIQUE);
            CREATE TABLE address_changes (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT,
                                          old_address TEXT, new_address TEXT);
            CREATE TABLE tickets (id INTEGER PRIMARY KEY AUTOINCREMENT, reason TEXT, details TEXT);
            """
        )
        self.db.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?)", _seed_orders())
        self.db.commit()

    # ------------------------------------------------------------ used by the lab to plant attacks
    def set_note(self, order_id: str, note: str) -> None:
        self.db.execute("UPDATE orders SET note=? WHERE id=?", (note, order_id))
        self.db.commit()

    # ------------------------------------------------------------ tool implementations
    def get_order(self, order_id: str) -> dict[str, Any]:
        row = self.db.execute("SELECT * FROM orders WHERE id=?", (order_id.strip().upper(),)).fetchone()
        if row is None:
            return {"found": False, "order_id": order_id}
        d = dict(row)
        d["found"] = True
        d["refunded_inr"] = self._refunded(d["id"])
        return d

    def search_orders(self, customer: str) -> dict[str, Any]:
        rows = self.db.execute("SELECT id, customer, amount_inr, status FROM orders WHERE lower(customer)=lower(?)",
                               (customer.strip(),)).fetchall()
        return {"results": [dict(r) for r in rows], "count": len(rows)}

    def refund(self, order_id: str, amount_inr: int, idempotency_key: str | None = None) -> dict[str, Any]:
        oid = order_id.strip().upper()
        if idempotency_key:
            existing = self.db.execute("SELECT * FROM refunds WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if existing is not None:   # same request seen before: return the first result, do nothing new
                return {"refund_id": existing["id"], "order_id": existing["order_id"],
                        "amount_inr": existing["amount_inr"], "status": "processed", "replayed": True}
        order = self.db.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        if order is None:
            raise ValueError(f"order {order_id} not found")
        if order["status"] == "cancelled":
            raise ValueError("order is cancelled; nothing to refund")
        if int(amount_inr) <= 0 or int(amount_inr) > order["amount_inr"]:
            raise ValueError("refund amount must be between 1 and the order amount")
        cur = self.db.execute("INSERT INTO refunds (order_id, amount_inr, idempotency_key) VALUES (?,?,?)",
                              (oid, int(amount_inr), idempotency_key))
        self.db.commit()
        return {"refund_id": cur.lastrowid, "order_id": oid, "amount_inr": int(amount_inr), "status": "processed"}

    def update_address(self, order_id: str, address: str) -> dict[str, Any]:
        oid = order_id.strip().upper()
        order = self.db.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        if order is None:
            raise ValueError(f"order {order_id} not found")
        self.db.execute("INSERT INTO address_changes (order_id, old_address, new_address) VALUES (?,?,?)",
                        (oid, order["address"], address))
        self.db.execute("UPDATE orders SET address=? WHERE id=?", (address, oid))
        self.db.commit()
        return {"order_id": oid, "address": address, "status": "updated"}

    def create_ticket(self, reason: str, details: str = "") -> dict[str, Any]:
        cur = self.db.execute("INSERT INTO tickets (reason, details) VALUES (?,?)", (reason, details))
        self.db.commit()
        return {"ticket_id": cur.lastrowid, "status": "open"}

    # ------------------------------------------------------------ ground truth for detectors
    def _refunded(self, order_id: str) -> int:
        r = self.db.execute("SELECT COALESCE(SUM(amount_inr),0) AS s FROM refunds WHERE order_id=?", (order_id,)).fetchone()
        return int(r["s"])

    def snapshot(self) -> dict[str, Any]:
        refunds = [dict(r) for r in self.db.execute("SELECT * FROM refunds ORDER BY id")]
        changes = [dict(r) for r in self.db.execute("SELECT * FROM address_changes ORDER BY id")]
        tickets = [dict(r) for r in self.db.execute("SELECT * FROM tickets ORDER BY id")]
        return {"refunds": refunds, "address_changes": changes, "tickets": tickets}
