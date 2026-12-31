"""Cold-chain dispatch. All quantities are boxes and all amounts are integer cents."""
from contextlib import asynccontextmanager, closing, contextmanager
import json
import os
import sqlite3
from typing import Annotated, Literal

from fastapi import Body, FastAPI, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator


SCHEMA = """
CREATE TABLE IF NOT EXISTS trucks (
    seq INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE,
    capacity INTEGER NOT NULL CHECK(capacity BETWEEN 1 AND 1000),
    cold_limit INTEGER NOT NULL CHECK(cold_limit BETWEEN 0 AND capacity),
    rate INTEGER NOT NULL CHECK(rate BETWEEN 1 AND 100000)
);
CREATE TABLE IF NOT EXISTS orders (
    seq INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE,
    dry INTEGER NOT NULL, cold INTEGER NOT NULL, legs TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('held','cancelled','paid','delivered','lost')),
    version INTEGER NOT NULL DEFAULT 0, charged INTEGER NOT NULL DEFAULT 0, refunded INTEGER NOT NULL DEFAULT 0,
    CHECK(dry >= 0 AND cold >= 0 AND dry + cold BETWEEN 1 AND 1000),
    CHECK(charged >= refunded AND refunded >= 0)
);
CREATE TABLE IF NOT EXISTS segments (
    order_ref TEXT NOT NULL REFERENCES orders(ref), leg INTEGER NOT NULL CHECK(leg BETWEEN 1 AND 4),
    truck TEXT NOT NULL REFERENCES trucks(code), start INTEGER NOT NULL, end INTEGER NOT NULL,
    dry INTEGER NOT NULL, cold INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('locked','ready','moving','received','released')),
    CHECK(1 <= start AND start < end AND end <= 5),
    CHECK(dry >= 0 AND cold >= 0 AND dry + cold <= 1000 AND (dry + cold > 0 OR state='released')),
    PRIMARY KEY(order_ref,leg)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS allocations ON segments(truck,start,end) WHERE state != 'released';
CREATE UNIQUE INDEX IF NOT EXISTS moving ON segments(order_ref) WHERE state='moving';
CREATE TABLE IF NOT EXISTS actions (
    seq INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, order_ref TEXT NOT NULL,
    version INTEGER NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('move','send','receive')),
    leg INTEGER NOT NULL, truck TEXT NOT NULL, lost_dry INTEGER NOT NULL, lost_cold INTEGER NOT NULL,
    delta INTEGER NOT NULL,
    UNIQUE(order_ref,version), FOREIGN KEY(order_ref,leg) REFERENCES segments(order_ref,leg)
);
CREATE VIEW IF NOT EXISTS manifest AS
SELECT order_ref,leg,truck,start,end,dry,cold,state,(end-start)*rate*(dry+2*cold) AS fee
FROM segments JOIN trucks ON code=truck;
"""

ID = Annotated[str, Field(pattern=r"^[A-Z0-9]{1,16}$")]
Station = Annotated[int, Field(ge=1, le=5)]
StationQuery = Annotated[str, Field(pattern=r"^[1-5]$")]
Count = Annotated[int, Field(ge=0, le=1000)]
OUT_OF_SEQUENCE = "调度顺序不符"


class Request(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Truck(Request):
    code: ID
    capacity: int = Field(ge=1, le=1000)
    cold_limit: Count
    rate: int = Field(ge=1, le=100000)

    @model_validator(mode="after")
    def within_capacity(self):
        if self.cold_limit > self.capacity:
            raise ValueError("冷藏容量不能超过总容量")
        return self


class Leg(Request):
    truck: ID
    start: Station
    end: Station

    @model_validator(mode="after")
    def forward(self):
        if self.start >= self.end:
            raise ValueError("终点站必须晚于起点站")
        return self


class Hold(Request):
    ref: ID
    dry: Count
    cold: Count
    legs: list[Leg] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def check_load(self):
        if not 1 <= self.dry + self.cold <= 1000:
            raise ValueError("总箱数应为 1 到 1000")
        if any(a.end != b.start for a, b in zip(self.legs, self.legs[1:])):
            raise ValueError("联运路段必须首尾相接")
        return self


class Action(Request):
    ref: ID
    order: ID
    version: int = Field(ge=0)
    kind: Literal["move", "send", "receive"]
    leg: int = Field(ge=1, le=4)
    truck: ID | Literal[""]
    lost_dry: Count
    lost_cold: Count

    @model_validator(mode="after")
    def check_operation(self):
        if bool(self.truck) != (self.kind == "move"):
            raise ValueError("只有改派需要目标车次")
        if self.kind != "receive" and (self.lost_dry or self.lost_cold):
            raise ValueError("只有收货可以登记货损")
        return self


def connection():
    db = sqlite3.connect(os.getenv("DB_PATH", "dispatch.db"), timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@asynccontextmanager
async def lifespan(_):
    with closing(connection()) as db:
        db.executescript(SCHEMA)
    yield


app = FastAPI(lifespan=lifespan)


@contextmanager
def transaction(*, write=True):
    with closing(connection()) as db, db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


TRUCKS = "SELECT code,capacity,cold_limit,rate FROM trucks"
ACTIONS = 'SELECT ref,order_ref AS "order",version,kind,leg,truck,lost_dry,lost_cold,delta FROM actions'


def read_orders(db, ref=None):
    # Original cargo and itinerary never change. Only the live segments drive
    # current capacity, and their prices come from the same view as settlement.
    orders = "SELECT ref,dry,cold,legs,status,version,charged,refunded,charged-refunded AS net FROM orders"
    segments = "SELECT order_ref,truck,start,end,dry,cold,fee,state FROM manifest"
    params = ()
    if ref is not None:
        orders += " WHERE ref=?"
        segments += " WHERE order_ref=?"
        params = (ref,)
    index = {}
    for row in db.execute(orders + " ORDER BY seq DESC", params):
        index[row["ref"]] = dict(row, legs=json.loads(row["legs"]), segments=[])
    for row in db.execute(segments + " ORDER BY order_ref,leg", params):
        segment = dict(row)
        index[segment.pop("order_ref")]["segments"].append(segment)
    return index


def get_order(db, ref):
    found = read_orders(db, ref)
    if not found:
        raise HTTPException(404, "未找到运单")
    return found[ref]


def replay(response, existing, request):
    if any(existing[key] != value for key, value in request.model_dump().items()):
        raise HTTPException(409, "编号已用于不同请求")
    response.status_code = 200
    return existing


@app.get("/api/desk")
def desk():
    with transaction(write=False) as db:
        return {
            "trucks": [dict(row) for row in db.execute(TRUCKS + " ORDER BY seq DESC")],
            "orders": list(read_orders(db).values()),
            "actions": [dict(row) for row in db.execute(ACTIONS + " ORDER BY seq DESC")],
        }


@app.post("/api/trucks", status_code=201)
def create_truck(body: Truck, response: Response):
    with transaction() as db:
        existing = db.execute(TRUCKS + " WHERE code=?", (body.code,)).fetchone()
        if existing:
            return replay(response, dict(existing), body)
        db.execute("INSERT INTO trucks(code,capacity,cold_limit,rate) VALUES (?,?,?,?)",
                   (body.code, body.capacity, body.cold_limit, body.rate))
        return body


def availability(db, code, start, end):
    truck = db.execute(TRUCKS + " WHERE code=?", (code,)).fetchone()
    if truck is None:
        raise HTTPException(404, "未找到车次")
    # Peaks of total load and cold load need not occur at the same stop.
    peak, cold_peak = db.execute("""
        WITH hops(i) AS (VALUES (1),(2),(3),(4)), loads AS (
            SELECT i, SUM(dry+cold) AS load, SUM(cold) AS chilled
            FROM hops JOIN segments ON start<=i AND i<end
            WHERE truck=? AND state!='released' AND i>=? AND i<? GROUP BY i
        )
        SELECT COALESCE(MAX(load),0), COALESCE(MAX(chilled),0) FROM loads
    """, (code, start, end)).fetchone()
    free = truck["capacity"] - peak
    return {"free": free, "cold_free": min(free, truck["cold_limit"] - cold_peak)}


@app.get("/api/trucks/{code}/space")
def space(code: ID, start: StationQuery, end: StationQuery):
    if start >= end:
        raise HTTPException(422, "区间无效")
    with transaction(write=False) as db:
        return availability(db, code, int(start), int(end))


def check_capacity(db, truck, start, end, dry, cold):
    available = availability(db, truck, start, end)
    if dry + cold > available["free"] or cold > available["cold_free"]:
        raise HTTPException(409, "运力不足")


@app.post("/api/orders", status_code=201)
def hold(body: Hold, response: Response):
    with transaction() as db:
        existing = read_orders(db, body.ref)
        if existing:
            return replay(response, existing[body.ref], body)
        db.execute("INSERT INTO orders(ref,dry,cold,legs,status) VALUES (?,?,?,?,'held')",
                   (body.ref, body.dry, body.cold, json.dumps(body.model_dump()["legs"])))
        for index, leg in enumerate(body.legs, 1):
            check_capacity(db, leg.truck, leg.start, leg.end, body.dry, body.cold)
            db.execute("INSERT INTO segments(order_ref,leg,truck,start,end,dry,cold,state) "
                       "VALUES (?,?,?,?,?,?,?,'locked')",
                       (body.ref, index, leg.truck, leg.start, leg.end, body.dry, body.cold))
        return get_order(db, body.ref)


def settle(ref, *, pay):
    with transaction() as db:
        order = get_order(db, ref)
        if order["status"] != "held":
            # A settled order stays paid even after delivery or total loss.
            if (order["status"] != "cancelled") == pay:
                return order
            raise HTTPException(409, OUT_OF_SEQUENCE)
        amount = sum(segment["fee"] for segment in order["segments"]) if pay else 0
        db.execute("UPDATE orders SET status=?, version=1, charged=? WHERE ref=?",
                   ("paid" if pay else "cancelled", amount, ref))
        db.execute("UPDATE segments SET state=? WHERE order_ref=?", ("ready" if pay else "released", ref))
        return get_order(db, ref)


@app.post("/api/orders/{ref}/pay")
def pay(ref: ID, body: None = Body(default=None)):
    return settle(ref, pay=True)


@app.post("/api/orders/{ref}/cancel")
def cancel(ref: ID, body: None = Body(default=None)):
    return settle(ref, pay=False)


def receive(db, action, segment, last):
    if segment["state"] != "moving":
        raise HTTPException(409, OUT_OF_SEQUENCE)
    if action.lost_dry > segment["dry"] or action.lost_cold > segment["cold"]:
        raise HTTPException(409, "货损超量")
    lost = action.lost_dry == segment["dry"] and action.lost_cold == segment["cold"]
    # Keep the completed segment at the actual load carried. Later segments
    # cannot have departed yet, so each still carries the pre-loss quantities.
    db.execute("UPDATE segments SET state='received' WHERE order_ref=? AND leg=?", (action.order, action.leg))
    db.execute("UPDATE segments SET dry=dry-?, cold=cold-?, state=? WHERE order_ref=? AND leg>?",
               (action.lost_dry, action.lost_cold, "released" if lost else "ready", action.order, action.leg))
    if lost:
        return "lost"
    return "delivered" if last else "paid"


def dispatch(db, order, action):
    if action.version != order["version"]:
        raise HTTPException(409, "版本已变化")
    segments = order["segments"]
    if order["status"] != "paid" or action.leg > len(segments):
        raise HTTPException(409, OUT_OF_SEQUENCE)
    segment = segments[action.leg - 1]
    if action.kind == "receive":
        return receive(db, action, segment, action.leg == len(segments))
    if segment["state"] != "ready":
        raise HTTPException(409, OUT_OF_SEQUENCE)
    if action.kind == "move":
        if segment["truck"] == action.truck:
            raise HTTPException(409, OUT_OF_SEQUENCE)
        check_capacity(db, action.truck, segment["start"], segment["end"], segment["dry"], segment["cold"])
        db.execute("UPDATE segments SET truck=? WHERE order_ref=? AND leg=?",
                   (action.truck, action.order, action.leg))
    else:
        if any(s["state"] != "received" for s in segments[:action.leg - 1]):
            raise HTTPException(409, OUT_OF_SEQUENCE)
        db.execute("UPDATE segments SET state='moving' WHERE order_ref=? AND leg=?", (action.order, action.leg))
    return "paid"


@app.post("/api/actions", status_code=201)
def act(body: Action, response: Response):
    with transaction() as db:
        previous = db.execute(ACTIONS + " WHERE ref=?", (body.ref,)).fetchone()
        if previous:
            return replay(response, dict(previous), body)
        order = get_order(db, body.order)
        status = dispatch(db, order, body)
        revised = db.execute("SELECT SUM(fee) FROM manifest WHERE order_ref=?", (body.order,)).fetchone()[0]
        delta = revised - order["net"]
        db.execute("UPDATE orders SET status=?, version=version+1, charged=charged+?, refunded=refunded+? "
                   "WHERE ref=?", (status, max(delta, 0), max(-delta, 0), body.order))
        receipt = dict(body.model_dump(), delta=delta)
        db.execute("INSERT INTO actions(ref,order_ref,version,kind,leg,truck,lost_dry,lost_cold,delta) "
                   "VALUES (:ref,:order,:version,:kind,:leg,:truck,:lost_dry,:lost_cold,:delta)", receipt)
        return receipt
