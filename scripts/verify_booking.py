"""Verify an independently deployed booking delivery, including races across API workers."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
from threading import Barrier

from delivery_stack import ROOT, deployment, read_delivery

BASE = "/api/sessions"
CONFIRMED, WAITING, CANCELLED = "confirmed", "waiting", "cancelled"


def together(count, request):
    barrier = Barrier(count, timeout=10)

    def start(index):
        barrier.wait()
        return request(index)

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(start, range(count)))


class BookingChecks:
    """Make all observations via HTTP, without importing generated code or inspecting SQLite."""

    def __init__(self, client):
        self.client = client
        self.passed = []

    def check(self, name, condition):
        if not condition:
            raise AssertionError("Booking check failed: " + name)
        self.passed.append(name)

    def request(self, method, path, status, data=None):
        response = self.client.request(method, BASE + path, json=data)
        if response.status_code != status:
            raise AssertionError(f"{method} {path}: expected {status}, got {response.status_code}")
        if status in (200, 201) and method != "DELETE":
            return response.json()

    def sessions(self):
        rows = self.request("GET", "", 200)
        if not isinstance(rows, list) or len({r["code"] for r in rows}) != len(rows):
            raise AssertionError("Expected unique sessions")
        if any(type(r[k]) is not int for r in rows for k in ("capacity", "confirmed", "waiting")):
            raise AssertionError("Expected integer capacity and counts")
        return {r["code"]: r for r in rows}

    def ledger(self, code):
        rows = self.request("GET", f"/{code}/bookings", 200)
        ids = [row["id"] for row in rows]
        if any(type(i) is not int for i in ids) or ids != sorted(set(ids)):
            raise AssertionError("Expected unique booking IDs in ascending order")
        return [(row["id"], row["user"], row["status"]) for row in rows]

    def functional(self, recreate):
        self.check("initial empty database", self.sessions() == {})
        first = {"code": "A", "title": "夜观星空", "capacity": 1}
        second = {"code": "B", "title": "晨间徒步", "capacity": 50}
        for field, value in (("capacity", True), ("capacity", 1.0), ("capacity", "1"), ("capacity", 0),
                             ("capacity", 51), ("code", ""), ("code", "abc"), ("code", "A!"),
                             ("code", "Z" * 17), ("title", "  "), ("title", 123)):
            self.request("POST", "", 422, {**first, field: value})
            self.check(f"reject {field}={value!r} without side effects", self.sessions() == {})
        row = self.request("POST", "", 201, {**first, "title": "  夜观星空  "})
        self.check("new session", all(row[k] == v for k, v in dict(first, confirmed=0, waiting=0).items()))
        self.request("POST", "", 409, {**first, "capacity": 20})
        self.request("POST", "", 201, second)
        self.check("duplicate rejected and endpoints inclusive", self.sessions()["A"] == row
                   and self.sessions()["B"]["capacity"] == 50)

        def book(user, status, code="A"):
            result = self.request("POST", f"/{code}/bookings", 201, {"user": user})
            self.check(f"{code} {user} {status}", result["user"] == user.strip() and result["status"] == status)
            return result["id"]

        def cancel(key, status=200, code="A"):
            self.request("DELETE", f"/{code}/bookings/{key}", status)

        for user in ("   ", 123):
            self.request("POST", "/A/bookings", 422, {"user": user})
        self.request("GET", "/NONE/bookings", 404)
        self.request("POST", "/NONE/bookings", 404, {"user": "甲"})
        self.check("reject missing sessions and invalid users", not self.ledger("A") and len(self.sessions()) == 2)
        a = book("  甲 ", CONFIRMED)
        self.request("POST", "/A/bookings", 409, {"user": "甲"})
        b, c, d = [book(name, WAITING) for name in ("乙", "丙", "丁")]
        self.request("POST", "/A/bookings", 409, {"user": " 乙 "})
        other = book("甲", CONFIRMED, "B")
        cancel(other, 404)
        cancel(a, 404, "NONE")
        cancel(other + 1, 404)
        self.check("global IDs, trim, no phantom signups", a < b < c < d < other and self.ledger("A") == [
            (a, "甲", CONFIRMED), (b, "乙", WAITING), (c, "丙", WAITING), (d, "丁", WAITING)])
        cancel(b)
        self.check("cancelling a waitlisted booking frees no seat", self.ledger("A") == [
            (a, "甲", CONFIRMED), (b, "乙", CANCELLED), (c, "丙", WAITING), (d, "丁", WAITING)])
        cancel(a)
        cancel(a, 409)
        again = book("甲", WAITING)
        self.check("FIFO skips cancelled and puts returning attendee last", again > other and self.ledger("A") == [
            (a, "甲", CANCELLED), (b, "乙", CANCELLED), (c, "丙", CONFIRMED), (d, "丁", WAITING),
            (again, "甲", WAITING)])
        before = self.sessions()
        self.check("active counts and isolation", [(before[k]["confirmed"], before[k]["waiting"])
                                                    for k in ("A", "B")] == [(1, 2), (1, 0)]
                   and self.ledger("B") == [(other, "甲", CONFIRMED)])
        snapshot = {k: self.ledger(k) for k in before}
        recreate()
        self.check("persistence across container recreation", self.sessions() == before
                   and {k: self.ledger(k) for k in before} == snapshot)
        cancel(c)
        self.check("queue still advances after restart", self.ledger("A")[-2:] == [
            (d, "丁", CONFIRMED), (again, "甲", WAITING)])

    def contention(self, batches=5):
        for batch in range(batches):
            code = f"RACE{batch}"
            self.request("POST", "", 201, dict(code=code, title="并发报名", capacity=3))
            path = f"{BASE}/{code}/bookings"
            replies = together(12, lambda i: self.client.post(path, json={"user": f"U{i}"}))
            self.check(code + " distinct signups", all(r.status_code == 201 for r in replies))
            rows = self.ledger(code)
            self.check(code + " exact allocation by id", len(rows) == 12 and
                       [r[2] for r in rows] == [CONFIRMED] * 3 + [WAITING] * 9 and
                       rows == sorted((r.json()["id"], f"U{i}", r.json()["status"]) for i, r in enumerate(replies)))
            duplicates = together(8, lambda _: self.client.post(path, json={"user": "同一人"}))
            self.check(code + " duplicate race", sorted(r.status_code for r in duplicates) == [201] + [409] * 7)
            # Compete to cancel the same two bookings. Only two people may be promoted.
            cancelled = together(8, lambda i: self.client.delete(f"{path}/{rows[i % 2][0]}"))
            self.check(code + " double cancellation", all(
                sorted(r.status_code for r in cancelled[i::2]) == [200, 409, 409, 409] for i in (0, 1)))
            final = self.ledger(code)
            session = self.sessions()[code]
            self.check(code + " FIFO and counts after races", len(final) == 13
                       and [r[:2] for r in final[:12]] == [r[:2] for r in rows] and final[-1][1] == "同一人"
                       and [r[2] for r in final] == [CANCELLED] * 2 + [CONFIRMED] * 3 + [WAITING] * 8
                       and (session["confirmed"], session["waiting"]) == (3, 8))
        return {"batches": batches, "signups": batches * 12, "duplicate_attempts": batches * 8,
                "cancellation_attempts": batches * 8}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root.resolve(strict=True)
    evidence, data = read_delivery(root, "booking")
    if (evidence.get("fresh_run") != {"initial_files": 0, "initial_runs": 0, "starts": 1}
            or "previous_failure" in evidence or "starting_archive_sha256" in evidence):
        raise SystemExit("Expected a single fresh booking run")
    with deployment(root, "booking", data) as (client, recreate):
        checks = BookingChecks(client)
        checks.functional(recreate)
        print("Passed", len(checks.passed), "independent booking checks", flush=True)
        subprocess.run(["node", "frontend/scripts/check-booking.mjs", str(root), str(client.base_url)],
                       cwd=ROOT, check=True, timeout=90)
        contention = checks.contention()
        print("Verified booking races:", contention, flush=True)
    evidence.update(independent_tests=len(checks.passed), booking_checks=checks.passed,
                    browser_verified=True, concurrent_bookings=contention)
    (root / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
