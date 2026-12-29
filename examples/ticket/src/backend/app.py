"""Local theatre desk. An order keeps its original seats even after an exchange."""
from contextlib import asynccontextmanager, closing, contextmanager
import os
import sqlite3
from typing import Annotated, Literal

from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA = """
CREATE TABLE IF NOT EXISTS shows (
    seq INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, base INTEGER NOT NULL CHECK(base BETWEEN 1 AND 1000000)
);
CREATE TABLE IF NOT EXISTS orders (
    seq INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, show TEXT NOT NULL REFERENCES shows(code),
    status TEXT NOT NULL CHECK(status IN ('held','paid','cancelled')), UNIQUE(ref, show)
);
CREATE TABLE IF NOT EXISTS tickets (
    sale TEXT NOT NULL, show TEXT NOT NULL, pos INTEGER NOT NULL, original TEXT NOT NULL,
    seat TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('locked','valid','used','refunded','released')),
    FOREIGN KEY(sale,show) REFERENCES orders(ref,show),
    PRIMARY KEY(sale,pos), UNIQUE(sale,original)
);
CREATE UNIQUE INDEX IF NOT EXISTS occupied ON tickets(show,seat)
    WHERE state IN ('locked','valid','used');
CREATE TABLE IF NOT EXISTS actions (
    seq INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, sale TEXT NOT NULL REFERENCES orders(ref),
    kind TEXT NOT NULL CHECK(kind IN ('move','check','refund')),
    seat TEXT NOT NULL, target TEXT NOT NULL, delta INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS by_sale ON actions(sale);
"""


def connect():
    db = sqlite3.connect(os.environ.get("DB_PATH", "ticket.db"), timeout=15, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@asynccontextmanager
async def lifespan(_):
    with closing(connect()) as db:
        db.executescript(SCHEMA)
    yield


app = FastAPI(title="光幕 · 演出票务", lifespan=lifespan)


@contextmanager
def transaction(*, write=True):
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


Code = Annotated[str, Field(pattern=r"^[A-Z0-9]{1,16}$")]
Seat = Annotated[str, Field(pattern=r"^[ABC][1-6]$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Show(Input):
    code: Code
    base: int = Field(ge=1, le=1_000_000)


class Hold(Input):
    ref: Code
    show: Code
    seats: list[Seat] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def distinct(self):
        if len(set(self.seats)) != len(self.seats):
            raise ValueError("请勿重复选座")
        return self


class Action(Input):
    ref: Code
    order: Code
    kind: Literal["move", "refund", "check"]
    seat: Seat
    target: Seat | Literal[""]

    @model_validator(mode="after")
    def destination(self):
        if (self.kind == "move") != bool(self.target) or self.seat == self.target:
            raise ValueError("请核对换座目标")
        return self


def price(seat, base):
    return {"A": 3, "B": 2, "C": 1}[seat[0]] * base


def single(db, sql, *args):
    return db.execute(sql, args).fetchone()


def replay(response, body, previous):
    if any(previous[field] != value for field, value in body.model_dump().items()):
        raise HTTPException(409, "编号已用于其他内容")
    response.status_code = 200
    return previous


def orders(db, ref=None):
    # The initial charge follows the original seats. Subsequent charges and
    # refunds come exclusively from immutable movements, never a mutable total.
    condition = "" if ref is None else "WHERE o.ref=?"
    args = () if ref is None else (ref,)
    rows = db.execute(f"""
        SELECT o.ref, o.show, o.status, s.base, t.original, t.seat, t.state
        FROM orders o JOIN shows s ON s.code=o.show JOIN tickets t ON t.sale=o.ref
        {condition} ORDER BY o.seq DESC, t.pos
    """, args)
    result = {}
    for row in rows:
        key = row["ref"]
        if key not in result:
            result[key] = dict(ref=key, show=row["show"], seats=[], status=row["status"], tickets=[],
                               charged=0, refunded=0, net=0)
        item = result[key]
        item["seats"].append(row["original"])
        item["tickets"].append(dict(seat=row["seat"], price=price(row["seat"], row["base"]), state=row["state"]))
        if row["status"] == "paid":
            item["charged"] += price(row["original"], row["base"])
    condition = "" if ref is None else "WHERE sale=?"
    for sale, plus, minus in db.execute(f"""
        SELECT sale, SUM(MAX(delta,0)), SUM(MAX(-delta,0)) FROM actions {condition} GROUP BY sale
    """, args):
        result[sale]["charged"] += plus
        result[sale]["refunded"] = minus
    for item in result.values():
        item["net"] = item["charged"] - item["refunded"]
    return list(result.values())


def lookup(db, ref):
    found = orders(db, ref)
    if not found:
        raise HTTPException(404, "订单不存在")
    return found[0]


LEDGER = 'SELECT ref, sale AS "order", kind, seat, target, delta FROM actions'


@app.get("/api/desk")
def desk():
    with transaction(write=False) as db:
        return dict(shows=[dict(r) for r in db.execute("SELECT code,base FROM shows ORDER BY seq DESC")],
                    orders=orders(db), actions=[dict(r) for r in db.execute(LEDGER + " ORDER BY seq DESC")])


@app.post("/api/shows", status_code=201)
def create_show(body: Show, response: Response):
    with transaction() as db:
        found = single(db, "SELECT code,base FROM shows WHERE code=?", body.code)
        if found:
            return replay(response, body, dict(found))
        db.execute("INSERT INTO shows(code,base) VALUES (?,?)", (body.code, body.base))
        return body


@app.post("/api/orders", status_code=201)
def hold(body: Hold, response: Response):
    with transaction() as db:
        existing = orders(db, body.ref)
        if existing:
            return replay(response, body, existing[0])
        if not single(db, "SELECT 1 FROM shows WHERE code=?", body.show):
            raise HTTPException(404, "场次不存在")
        db.execute("INSERT INTO orders(ref,show,status) VALUES (?,?,'held')", (body.ref, body.show))
        try:
            db.executemany("""INSERT INTO tickets(sale,show,pos,original,seat,state)
                              VALUES (?,?,?,?,?,'locked')""",
                           [(body.ref, body.show, i, seat, seat) for i, seat in enumerate(body.seats)])
        except sqlite3.IntegrityError:
            raise HTTPException(409, "座位已占用") from None
        return lookup(db, body.ref)


def finish(ref, status, state):
    with transaction() as db:
        existing = lookup(db, ref)
        if existing["status"] == status:
            return existing
        if existing["status"] != "held":
            raise HTTPException(409, "订单状态已改变")
        db.execute("UPDATE orders SET status=? WHERE ref=?", (status, ref))
        db.execute("UPDATE tickets SET state=? WHERE sale=?", (state, ref))
        return lookup(db, ref)


@app.post("/api/orders/{ref}/pay")
def pay(ref: Code):
    return finish(ref, "paid", "valid")


@app.post("/api/orders/{ref}/cancel")
def cancel(ref: Code):
    return finish(ref, "cancelled", "released")


@app.post("/api/actions", status_code=201)
def apply(body: Action, response: Response, x_original_seat: Annotated[str | None, Header()] = None):
    with transaction() as db:
        existing = single(db, LEDGER + " WHERE ref=?", body.ref)
        if existing:
            return replay(response, body, dict(existing))
        show = single(db, "SELECT base FROM orders JOIN shows ON shows.code=orders.show WHERE ref=?", body.order)
        if not show:
            raise HTTPException(404, "订单不存在")
        # An older refunded ticket may have the very same seat in this order.
        ticket = single(db, "SELECT pos,original FROM tickets WHERE sale=? AND seat=? AND state='valid'",
                        body.order, body.seat)
        if not ticket:
            raise HTTPException(409, "票不可操作")
        # The desk pins the ticket, not just its mutable seat. The original
        # seat is unique within this order and cannot change on exchange.
        if x_original_seat is not None and x_original_seat != ticket["original"]:
            raise HTTPException(409, "座位已换票，请刷新后重新选择")
        state = {"move": "valid", "check": "used", "refund": "refunded"}[body.kind]
        seat = body.target or body.seat
        before = price(body.seat, show["base"])
        delta = (0 if state == "refunded" else price(seat, show["base"])) - before
        try:
            db.execute("UPDATE tickets SET state=?,seat=? WHERE sale=? AND pos=?",
                       (state, seat, body.order, ticket["pos"]))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "座位已占用") from None
        db.execute("INSERT INTO actions(ref,sale,kind,seat,target,delta) VALUES (?,?,?,?,?,?)",
                   (body.ref, body.order, body.kind, body.seat, body.target, delta))
        return dict(body.model_dump(), delta=delta)
