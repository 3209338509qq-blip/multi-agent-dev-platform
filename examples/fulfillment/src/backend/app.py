"""Local fulfillment demo. Every action returns the state read within its transaction."""
from contextlib import asynccontextmanager, closing, contextmanager
import os
import sqlite3
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA = '''
CREATE TABLE IF NOT EXISTS stock (
    sku TEXT PRIMARY KEY,
    on_hand INTEGER NOT NULL DEFAULT 0 CHECK (on_hand >= 0),
    reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0 AND reserved <= on_hand)
);
CREATE TABLE IF NOT EXISTS receipts (
    ref TEXT PRIMARY KEY,
    sku TEXT NOT NULL,
    qty INTEGER NOT NULL CHECK (qty BETWEEN 1 AND 1000),
    seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    ref TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('pending','shipped','cancelled','partial','returned')),
    seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS order_items (
    order_ref TEXT NOT NULL REFERENCES orders(ref) ON DELETE CASCADE,
    sku TEXT NOT NULL,
    qty INTEGER NOT NULL CHECK (qty BETWEEN 1 AND 1000),
    returned INTEGER NOT NULL DEFAULT 0 CHECK (returned >= 0 AND returned <= qty),
    position INTEGER NOT NULL,
    PRIMARY KEY (order_ref, sku)
);
CREATE TABLE IF NOT EXISTS returns (
    ref TEXT PRIMARY KEY,
    order_ref TEXT NOT NULL REFERENCES orders(ref),
    sku TEXT NOT NULL,
    qty INTEGER NOT NULL CHECK (qty BETWEEN 1 AND 1000),
    seq INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS receipts_seq ON receipts(seq);
CREATE UNIQUE INDEX IF NOT EXISTS orders_seq ON orders(seq);
CREATE UNIQUE INDEX IF NOT EXISTS returns_seq ON returns(seq);
'''


def connect():
    conn = sqlite3.connect(os.environ.get("DB_PATH", "orders.db"), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@asynccontextmanager
async def lifespan(_app):
    with closing(connect()) as db:
        db.executescript(SCHEMA)
    yield


app = FastAPI(title="拾单 · 订单履约", lifespan=lifespan)
REF = "^[A-Z0-9]{1,16}$"
Identifier = Annotated[str, Field(pattern=REF)]
OrderRef = Annotated[str, Path(pattern=REF)]
Quantity = Annotated[int, Field(strict=True, ge=1, le=1000)]


class Line(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: Identifier
    qty: Quantity


class Receipt(Line):
    ref: Identifier


class Return(Receipt):
    order: Identifier


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref: Identifier
    items: list[Line] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def unique_items(self):
        if len({line.sku for line in self.items}) != len(self.items):
            raise ValueError("明细 SKU 不能重复")
        return self


@contextmanager
def transaction(*, write=False):
    # One connection per operation. A failed line rolls back the whole basket.
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def stock(db):
    return [dict(row) for row in db.execute(
        "SELECT sku, on_hand, reserved, on_hand - reserved AS available FROM stock ORDER BY rowid"
    )]


def orders(db, ref=None):
    # Keep order status and all lines in one snapshot, regardless of order count.
    sql = """
        SELECT o.ref, o.status, i.sku, i.qty, i.returned
        FROM orders o JOIN order_items i ON i.order_ref = o.ref
    """
    if ref is not None:
        sql += " WHERE o.ref = ?"
    sql += " ORDER BY o.seq DESC, i.position"
    result = []
    for row in db.execute(sql, (ref,) if ref is not None else ()):
        if not result or result[-1]["ref"] != row["ref"]:
            result.append({"ref": row["ref"], "status": row["status"], "items": []})
        result[-1]["items"].append({k: row[k] for k in ("sku", "qty", "returned")})
    return result


def returns(db):
    return [dict(row) for row in db.execute(
        'SELECT ref, order_ref AS "order", sku, qty FROM returns ORDER BY seq DESC'
    )]


@app.get("/api/dashboard")
def dashboard():
    with transaction() as db:
        return {"stock": stock(db), "orders": orders(db), "returns": returns(db)}


@app.get("/api/stock")
def list_stock():
    with transaction() as db:
        return stock(db)


@app.get("/api/orders")
def list_orders():
    with transaction() as db:
        return orders(db)


@app.get("/api/returns")
def list_returns():
    with transaction() as db:
        return returns(db)


def replay(response, saved, submitted):
    if saved != submitted:
        raise HTTPException(409, "单号已存在且内容不同")
    response.status_code = 200


@app.post("/api/receipts", status_code=201)
def create_receipt(body: Receipt, response: Response):
    with transaction(write=True) as db:
        prior = db.execute("SELECT ref, sku, qty FROM receipts WHERE ref = ?", (body.ref,)).fetchone()
        if prior:
            replay(response, dict(prior), body.model_dump())
        else:
            db.execute("""
                INSERT INTO receipts(ref, sku, qty, seq)
                VALUES (?, ?, ?, (SELECT COALESCE(MAX(seq), 0) + 1 FROM receipts))
            """, (body.ref, body.sku, body.qty))
            db.execute("""
                INSERT INTO stock(sku, on_hand) VALUES (?, ?)
                ON CONFLICT(sku) DO UPDATE SET on_hand = on_hand + excluded.on_hand
            """, (body.sku, body.qty))
        return body


@app.post("/api/orders", status_code=201)
def create_order(body: Order, response: Response):
    with transaction(write=True) as db:
        prior = orders(db, body.ref)
        if prior:
            saved = [(item["sku"], item["qty"]) for item in prior[0]["items"]]
            replay(response, saved, [(item.sku, item.qty) for item in body.items])
            return prior[0]
        db.execute("""
            INSERT INTO orders(ref, status, seq)
            VALUES (?, 'pending', (SELECT COALESCE(MAX(seq), 0) + 1 FROM orders))
        """, (body.ref,))
        for position, item in enumerate(body.items):
            updated = db.execute("""
                UPDATE stock SET reserved = reserved + ?
                WHERE sku = ? AND on_hand - reserved >= ?
            """, (item.qty, item.sku, item.qty))
            if updated.rowcount != 1:
                raise HTTPException(409, "可用库存不足")
            db.execute("INSERT INTO order_items(order_ref, sku, qty, position) VALUES (?, ?, ?, ?)",
                       (body.ref, item.sku, item.qty, position))
        return orders(db, body.ref)[0]


def finish(ref, ship):
    with transaction(write=True) as db:
        existing = orders(db, ref)
        if not existing:
            raise HTTPException(404, "订单不存在")
        order = existing[0]
        if order["status"] != "pending":
            if ship and order["status"] == "cancelled":
                raise HTTPException(409, "订单已取消")
            if not ship and order["status"] != "cancelled":
                raise HTTPException(409, "订单已发货，无法取消")
            return order
        for line in order["items"]:
            qty = line["qty"]
            changed = db.execute("""
                UPDATE stock SET reserved = reserved - ?, on_hand = on_hand - ?
                WHERE sku = ? AND reserved >= ?
            """, (qty, qty if ship else 0, line["sku"], qty))
            if changed.rowcount != 1:
                raise HTTPException(409, "预留数量不一致，请核对库存")
        order["status"] = "shipped" if ship else "cancelled"
        db.execute("UPDATE orders SET status = ? WHERE ref = ?", (order["status"], ref))
        return order


@app.post("/api/orders/{ref}/ship")
def ship_order(ref: OrderRef):
    return finish(ref, ship=True)


@app.post("/api/orders/{ref}/cancel")
def cancel_order(ref: OrderRef):
    return finish(ref, ship=False)


@app.post("/api/returns", status_code=201)
def create_return(body: Return, response: Response):
    with transaction(write=True) as db:
        prior = db.execute('SELECT ref, order_ref AS "order", sku, qty FROM returns WHERE ref = ?',
                           (body.ref,)).fetchone()
        if prior:
            replay(response, dict(prior), body.model_dump())
            return body
        existing = orders(db, body.order)
        if not existing:
            raise HTTPException(404, "订单不存在")
        order = existing[0]
        if order["status"] in ("pending", "cancelled"):
            raise HTTPException(409, "订单未发货" if order["status"] == "pending" else "订单已取消")
        item = next((line for line in order["items"] if line["sku"] == body.sku), None)
        if not item:
            raise HTTPException(409, "商品不属于该订单")
        item["returned"] += body.qty
        if item["returned"] > item["qty"]:
            raise HTTPException(409, "超过可退数量")
        db.execute("UPDATE stock SET on_hand = on_hand + ? WHERE sku = ?", (body.qty, body.sku))
        db.execute("UPDATE order_items SET returned = ? WHERE order_ref = ? AND sku = ?",
                   (item["returned"], body.order, body.sku))
        complete = all(line["qty"] == line["returned"] for line in order["items"])
        db.execute("UPDATE orders SET status = ? WHERE ref = ?",
                   ("returned" if complete else "partial", body.order))
        db.execute("""
            INSERT INTO returns(ref, order_ref, sku, qty, seq)
            VALUES (?, ?, ?, ?, (SELECT COALESCE(MAX(seq), 0) + 1 FROM returns))
        """, (body.ref, body.order, body.sku, body.qty))
        return body
