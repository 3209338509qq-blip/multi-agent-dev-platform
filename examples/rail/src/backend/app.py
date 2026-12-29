"""A local intercity booking desk. Each occupied station pair has a single owner."""
from contextlib import asynccontextmanager, closing, contextmanager
import json
import os
import sqlite3
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA = """
CREATE TABLE IF NOT EXISTS trains (
    seq INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, rate INTEGER NOT NULL CHECK(rate BETWEEN 1 AND 1000000)
);
CREATE TABLE IF NOT EXISTS orders (
    seq INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, legs TEXT NOT NULL, tickets TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('held','paid','cancelled')),
    version INTEGER NOT NULL, charged INTEGER NOT NULL, refunded INTEGER NOT NULL,
    CHECK(charged >= refunded AND refunded >= 0)
);
CREATE TABLE IF NOT EXISTS occupied (
    train TEXT NOT NULL REFERENCES trains(code), seat TEXT NOT NULL,
    station INTEGER NOT NULL CHECK(station BETWEEN 1 AND 4),
    sale TEXT NOT NULL REFERENCES orders(ref), leg INTEGER NOT NULL,
    PRIMARY KEY(train,seat,station)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS owner ON occupied(sale,leg);
CREATE TABLE IF NOT EXISTS actions (
    seq INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, sale TEXT NOT NULL REFERENCES orders(ref),
    version INTEGER NOT NULL, kind TEXT NOT NULL, leg INTEGER NOT NULL,
    train TEXT NOT NULL, seat TEXT NOT NULL, delta INTEGER NOT NULL, UNIQUE(sale,version)
);
"""
# Triggers also protect pre-existing ledgers without copying or renumbering
# orders. A ticket can change train or seat, but its original leg must exist.
LEG_GUARDS = "".join(f"""
CREATE TRIGGER IF NOT EXISTS {table}_{operation}_leg
BEFORE {operation} ON {table}
WHEN typeof(NEW.leg) != 'integer' OR NEW.leg NOT BETWEEN 1 AND 3
  OR NOT EXISTS (SELECT 1 FROM orders WHERE ref=NEW.sale AND json_array_length(legs)>=NEW.leg)
BEGIN
    SELECT RAISE(ABORT, 'invalid order leg');
END;
""" for table in ("actions", "occupied") for operation in ("INSERT", "UPDATE"))

ID = Annotated[str, Field(pattern=r"^[A-Z0-9]{1,16}$")]
Seat = Literal["A1", "A2", "A3", "B1", "B2", "B3"]
Station = Annotated[int, Field(strict=True, ge=1, le=5)]
QueryStation = Annotated[str, Field(pattern=r"^[1-5]$")]
SEATS = ("A1", "A2", "A3", "B1", "B2", "B3")
UNAVAILABLE = "行程不可操作"


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Train(Request):
    code: ID
    rate: int = Field(ge=1, le=1_000_000)


class Leg(Request):
    train: ID
    seat: Seat
    start: Station
    end: Station

    @model_validator(mode="after")
    def forward(self):
        if self.start >= self.end:
            raise ValueError("到达站应晚于出发站")
        return self


class Hold(Request):
    ref: ID
    legs: list[Leg] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def continuous(self):
        if any(a.end != b.start for a, b in zip(self.legs, self.legs[1:])):
            raise ValueError("相邻行程需在同一车站换乘")
        return self


class Action(Request):
    ref: ID
    order: ID
    version: int = Field(ge=0)
    kind: Literal["change", "board", "refund"]
    leg: int = Field(ge=1, le=3)
    train: ID | Literal[""]
    seat: Seat | Literal[""]

    @model_validator(mode="after")
    def destination(self):
        change = self.kind == "change"
        if bool(self.train) != change or bool(self.seat) != change:
            raise ValueError("仅改签需要新车次与新座号")
        return self


def connection():
    db = sqlite3.connect(os.getenv("DB_PATH", "rail.db"), timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@asynccontextmanager
async def lifespan(_):
    with closing(connection()) as db:
        db.executescript(SCHEMA + LEG_GUARDS)
    yield


app = FastAPI(lifespan=lifespan)


@contextmanager
def transaction(*, write=True):
    with closing(connection()) as db, db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def order(row):
    if row is None:
        raise HTTPException(404, "未找到订单")
    return dict(ref=row["ref"], legs=json.loads(row["legs"]), tickets=json.loads(row["tickets"]),
                status=row["status"], version=row["version"], charged=row["charged"],
                refunded=row["refunded"], net=row["charged"] - row["refunded"])


def get_order(db, ref):
    return db.execute("SELECT * FROM orders WHERE ref=?", (ref,)).fetchone()


def save(db, sale):
    sale["version"] += 1
    sale["net"] = sale["charged"] - sale["refunded"]
    db.execute("UPDATE orders SET status=?,version=?,charged=?,refunded=?,tickets=? WHERE ref=?",
               (sale["status"], sale["version"], sale["charged"], sale["refunded"],
                json.dumps(sale["tickets"]), sale["ref"]))


def rate(db, code):
    row = db.execute("SELECT rate FROM trains WHERE code=?", (code,)).fetchone()
    if row is None:
        raise HTTPException(404, "未找到车次")
    return row["rate"]


def price(db, leg):
    return (leg["end"] - leg["start"]) * rate(db, leg["train"]) * (2 if leg["seat"][0] == "A" else 1)


def occupy(db, ref, index, leg):
    # Each interval [start,end) is split into adjacent station pairs. The
    # database constraint arbitrates conflicts, even between worker processes.
    try:
        db.executemany("INSERT INTO occupied(train,seat,station,sale,leg) VALUES (?,?,?,?,?)",
                       [(leg["train"], leg["seat"], station, ref, index)
                        for station in range(leg["start"], leg["end"])])
    except sqlite3.IntegrityError as exc:
        if exc.sqlite_errorcode != sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY:
            raise
        raise HTTPException(409, "区间已占用") from exc


def replay(response, stored, request):
    if any(stored[key] != value for key, value in request.model_dump().items()):
        raise HTTPException(409, "编号已用于不同请求")
    response.status_code = 200
    return stored


@app.post("/api/trains", status_code=201)
def create_train(body: Train, response: Response):
    with transaction() as db:
        existing = db.execute("SELECT code,rate FROM trains WHERE code=?", (body.code,)).fetchone()
        if existing:
            return replay(response, dict(existing), body)
        db.execute("INSERT INTO trains(code,rate) VALUES (?,?)", (body.code, body.rate))
        return body


@app.get("/api/trains/{code}/seats")
def seats(code: ID, start: QueryStation, end: QueryStation):
    if start >= end:
        raise HTTPException(422, "区间无效")
    with transaction(write=False) as db:
        rate(db, code)
        taken = {r["seat"] for r in db.execute(
            "SELECT seat FROM occupied WHERE train=? AND station>=? AND station<?", (code, int(start), int(end)))}
        return [seat for seat in SEATS if seat not in taken]


@app.post("/api/orders", status_code=201)
def hold(body: Hold, response: Response):
    with transaction() as db:
        existing = get_order(db, body.ref)
        if existing:
            return replay(response, order(existing), body)
        legs = body.model_dump()["legs"]
        tickets = [dict(leg, price=price(db, leg), state="locked") for leg in legs]
        db.execute("INSERT INTO orders(ref,legs,tickets,status,version,charged,refunded) "
                   "VALUES (?,?,?,'held',0,0,0)", (body.ref, json.dumps(legs), json.dumps(tickets)))
        for index, leg in enumerate(legs, 1):
            occupy(db, body.ref, index, leg)
        return order(get_order(db, body.ref))


def finish(ref, status):
    with transaction() as db:
        sale = order(get_order(db, ref))
        if sale["status"] == status:
            return sale
        if sale["status"] != "held":
            raise HTTPException(409, UNAVAILABLE)
        sale["status"] = status
        paid = status == "paid"
        for ticket in sale["tickets"]:
            ticket["state"] = "valid" if paid else "released"
        if paid:
            sale["charged"] = sum(t["price"] for t in sale["tickets"])
        else:
            db.execute("DELETE FROM occupied WHERE sale=?", (ref,))
        save(db, sale)
        return sale


@app.post("/api/orders/{ref}/pay")
def pay(ref: ID):
    return finish(ref, "paid")


@app.post("/api/orders/{ref}/cancel")
def cancel(ref: ID):
    return finish(ref, "cancelled")


def process(db, sale, body):
    if body.version != sale["version"]:
        raise HTTPException(409, "版本已变化")
    tickets = sale["tickets"]
    if sale["status"] != "paid" or body.leg > len(tickets) or tickets[body.leg - 1]["state"] != "valid":
        raise HTTPException(409, UNAVAILABLE)
    ticket = tickets[body.leg - 1]
    if body.kind == "board":
        if any(t["state"] == "valid" for t in tickets[:body.leg - 1]):
            raise HTTPException(409, "请按顺序验票")
        ticket["state"] = "used"
        return 0
    if body.kind == "refund":
        amount = 0
        for later in tickets[body.leg - 1:]:
            if later["state"] == "valid":
                later["state"] = "refunded"
                amount += later["price"]
        db.execute("DELETE FROM occupied WHERE sale=? AND leg>=?", (body.order, body.leg))
        return -amount
    if (ticket["train"], ticket["seat"]) == (body.train, body.seat):
        raise HTTPException(409, UNAVAILABLE)
    old = ticket["price"]
    ticket.update(train=body.train, seat=body.seat)
    ticket["price"] = price(db, ticket)
    db.execute("DELETE FROM occupied WHERE sale=? AND leg=?", (body.order, body.leg))
    occupy(db, body.order, body.leg, ticket)
    return ticket["price"] - old


RECEIPTS = 'SELECT ref,sale AS "order",version,kind,leg,train,seat,delta FROM actions'


@app.post("/api/actions", status_code=201)
def apply_action(body: Action, response: Response):
    with transaction() as db:
        previous = db.execute(RECEIPTS + " WHERE ref=?", (body.ref,)).fetchone()
        if previous:
            return replay(response, dict(previous), body)
        sale = order(get_order(db, body.order))
        delta = process(db, sale, body)
        sale["charged"] += max(0, delta)
        sale["refunded"] += max(0, -delta)
        save(db, sale)
        receipt = dict(body.model_dump(), delta=delta)
        db.execute('INSERT INTO actions(ref,sale,version,kind,leg,train,seat,delta) '
                   'VALUES (:ref,:order,:version,:kind,:leg,:train,:seat,:delta)', receipt)
        return receipt


@app.get("/api/desk")
def desk():
    with transaction(write=False) as db:
        return dict(trains=[dict(row) for row in db.execute("SELECT code,rate FROM trains ORDER BY seq DESC")],
                    orders=[order(row) for row in db.execute("SELECT * FROM orders ORDER BY seq DESC")],
                    actions=[dict(row) for row in db.execute(RECEIPTS + " ORDER BY seq DESC")])
