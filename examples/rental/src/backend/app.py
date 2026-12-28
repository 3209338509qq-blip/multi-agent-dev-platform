"""Single-store equipment rentals. Prices, deposits and deductions are integer cents."""
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import date
from itertools import groupby
import os
import sqlite3
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    seq INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL,
    daily INTEGER NOT NULL CHECK (daily BETWEEN 1 AND 1000000),
    deposit INTEGER NOT NULL CHECK (deposit BETWEEN 1 AND 1000000)
);
CREATE TABLE IF NOT EXISTS rentals (
    seq INTEGER PRIMARY KEY, ref TEXT UNIQUE NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'booked' CHECK (state IN ('booked', 'active', 'cancelled')),
    CHECK (start < end)
);
CREATE TABLE IF NOT EXISTS lines (
    rental TEXT NOT NULL REFERENCES rentals(ref), code TEXT NOT NULL REFERENCES assets(code),
    position INTEGER NOT NULL, PRIMARY KEY (rental, code), UNIQUE(rental, position)
);
CREATE INDEX IF NOT EXISTS by_device ON lines(code, rental);
CREATE TABLE IF NOT EXISTS receipts (
    seq INTEGER PRIMARY KEY, ref TEXT UNIQUE NOT NULL, rental TEXT NOT NULL, code TEXT NOT NULL,
    damage INTEGER NOT NULL CHECK (damage >= 0),
    UNIQUE (rental, code), FOREIGN KEY (rental, code) REFERENCES lines(rental, code)
);
"""


def connect():
    db = sqlite3.connect(os.getenv("DB_PATH", "rental.db"), isolation_level=None, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@asynccontextmanager
async def lifespan(_):
    with closing(connect()) as db:
        db.executescript(SCHEMA)
    yield


app = FastAPI(title="镜场 · 设备租赁", lifespan=lifespan)


@contextmanager
def transaction(*, write=True):
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


ID = r"^[A-Z0-9]{1,16}$"
Code = Annotated[str, Field(pattern=ID)]
RentalRef = Annotated[str, Path(pattern=ID)]
Price = Annotated[int, Field(strict=True, ge=1, le=1000000)]
Day = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Asset(Input):
    code: Code
    daily: Price
    deposit: Price


class Booking(Input):
    ref: Code
    start: Day
    end: Day
    codes: list[Code] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def valid(self):
        if len(set(self.codes)) != len(self.codes):
            raise ValueError("不能重复选择同一设备")
        if not 1 <= (date.fromisoformat(self.end) - date.fromisoformat(self.start)).days <= 30:
            raise ValueError("租期应为 1 至 30 天")
        return self


class Receipt(Input):
    ref: Code
    rental: Code
    code: Code
    damage: int = Field(ge=0, le=1000000)


# Derive the current state and balances from immutable prices and one receipt
# per returned item. No separate totals can get out of sync during a replay.
DETAIL = """
SELECT r.ref, r.start, r.end, r.state, l.code, a.daily, a.deposit, t.damage
FROM rentals r JOIN lines l ON l.rental=r.ref JOIN assets a ON a.code=l.code
LEFT JOIN receipts t ON t.rental=l.rental AND t.code=l.code
"""
RETURNS = """
SELECT t.ref, t.rental, t.code, t.damage, a.deposit-t.damage AS refund
FROM receipts t JOIN assets a ON a.code=t.code
"""


def rentals(db, ref=None):
    where = "WHERE r.ref=?" if ref is not None else ""
    rows = db.execute(DETAIL + where + " ORDER BY r.seq DESC, l.position", () if ref is None else (ref,))
    for key, group in groupby(rows, lambda row: row["ref"]):
        lines = list(group)
        first = lines[0]
        status, start, end = first["state"], first["start"], first["end"]
        days = (date.fromisoformat(end) - date.fromisoformat(start)).days
        deposit = sum(row["deposit"] for row in lines)
        settled = [row for row in lines if row["damage"] is not None]
        released = sum(row["deposit"] for row in settled)
        damage = sum(row["damage"] for row in settled)
        if settled:
            status = "closed" if len(lines) == len(settled) else "partial"
        yield dict(ref=key, start=start, end=end, codes=[row["code"] for row in lines], status=status,
                   fee=days * sum(row["daily"] for row in lines), deposit=deposit,
                   held=deposit - released if first["state"] == "active" else 0,
                   damage=damage, refund=released - damage)


def rental(db, ref):
    item = next(rentals(db, ref), None)
    if item is None:
        raise HTTPException(404, "租单不存在")
    return item


def replay(record, request, response):
    if any(record[key] != value for key, value in request.model_dump().items()):
        raise HTTPException(409, "该编号已使用，请核对原始内容")
    response.status_code = 200
    return dict(record)


@app.get("/api/desk")
def desk(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with transaction(write=False) as db:
        return dict(assets=[dict(row) for row in db.execute("SELECT code,daily,deposit FROM assets ORDER BY seq DESC")],
                    rentals=list(rentals(db)), returns=[dict(row) for row in db.execute(RETURNS + "ORDER BY t.seq DESC")])


@app.post("/api/assets", status_code=201)
def register(item: Asset, response: Response):
    with transaction() as db:
        existing = db.execute("SELECT code,daily,deposit FROM assets WHERE code=?", (item.code,)).fetchone()
        if existing:
            return replay(existing, item, response)
        db.execute("INSERT INTO assets(code,daily,deposit) VALUES(?,?,?)", (item.code, item.daily, item.deposit))
        return item


@app.post("/api/rentals", status_code=201)
def book(item: Booking, response: Response):
    with transaction() as db:
        existing = next(rentals(db, item.ref), None)
        if existing:
            return replay(existing, item, response)
        marks = ",".join("?" for _ in item.codes)
        if db.execute(f"SELECT count(*) FROM assets WHERE code IN ({marks})", item.codes).fetchone()[0] != len(item.codes):
            raise HTTPException(404, "设备不存在")
        conflict = db.execute(DETAIL + f"""
            WHERE l.code IN ({marks}) AND r.state!='cancelled' AND t.ref IS NULL
              AND r.start < ? AND r.end > ? LIMIT 1""", [*item.codes, item.end, item.start]).fetchone()
        if conflict:
            raise HTTPException(409, "档期冲突")
        db.execute("INSERT INTO rentals(ref,start,end) VALUES(?,?,?)", (item.ref, item.start, item.end))
        db.executemany("INSERT INTO lines(rental,code,position) VALUES(?,?,?)",
                       ((item.ref, code, pos) for pos, code in enumerate(item.codes)))
        return rental(db, item.ref)


def transition(ref, target):
    with transaction() as db:
        row = rental(db, ref)
        status = row["status"]
        if status != "booked":
            if (status == "cancelled") == (target == "cancelled"):
                return row
            raise HTTPException(409, "该租单已取消" if status == "cancelled" else "领用后无法取消")
        if target == "active" and db.execute(DETAIL + """
                JOIN lines other ON other.code=l.code AND other.rental=?
                WHERE r.state='active' AND t.ref IS NULL LIMIT 1""", (ref,)).fetchone():
            raise HTTPException(409, "设备未归还")
        db.execute("UPDATE rentals SET state=? WHERE ref=?", (target, ref))
        return rental(db, ref)


@app.post("/api/rentals/{ref}/pickup")
def pickup(ref: RentalRef):
    return transition(ref, "active")


@app.post("/api/rentals/{ref}/cancel")
def cancel(ref: RentalRef):
    return transition(ref, "cancelled")


@app.post("/api/returns", status_code=201)
def give_back(item: Receipt, response: Response):
    with transaction() as db:
        existing = db.execute(RETURNS + "WHERE t.ref=?", (item.ref,)).fetchone()
        if existing:
            return replay(existing, item, response)
        record = rental(db, item.rental)
        if record["status"] in ("booked", "cancelled"):
            raise HTTPException(409, "租单未领用")
        if item.code not in record["codes"]:
            raise HTTPException(409, "该设备不属于这张租单")
        line = db.execute(DETAIL + "WHERE r.ref=? AND l.code=?", (item.rental, item.code)).fetchone()
        if line["damage"] is not None:
            raise HTTPException(409, "这台设备已归还")
        if item.damage > line["deposit"]:
            raise HTTPException(409, "扣款超过押金")
        db.execute("INSERT INTO receipts(ref,rental,code,damage) VALUES(?,?,?,?)",
                   (item.ref, item.rental, item.code, item.damage))
        return dict(item.model_dump(), refund=line["deposit"] - item.damage)
