"""Recompute rental scheduling and balances from a public /api/desk snapshot."""
from collections import defaultdict
from datetime import date

from ledger_checks import by, matches, require


def _date(text):
    try:
        value = date.fromisoformat(text)
    except (TypeError, ValueError):
        raise AssertionError("Invalid rental date") from None
    require(value.isoformat() == text, "Non-canonical rental date")
    return value


def validate_desk(desk):
    """Check every document, including browser data unrelated to the current test."""
    require(isinstance(desk, dict), "Expected a desk object")
    assets = by(desk.get("assets"), "code")
    rentals = by(desk.get("rentals"), "ref")
    returns = by(desk.get("returns"), "ref")
    for code, asset in assets.items():
        require(all(type(asset.get(k)) is int and 1 <= asset[k] <= 1_000_000
                    for k in ("daily", "deposit")), f"Invalid price for {code}")
    settled = defaultdict(dict)
    release = {}
    for position, (ref, row) in enumerate(reversed(returns.items()), 1):
        rental, code, amount = row.get("rental"), row.get("code"), row.get("damage")
        require(isinstance(rental, str) and rental in rentals and isinstance(code, str)
                and code in assets and code not in settled[rental], f"Duplicate or orphan return {ref}")
        deposit = assets[code]["deposit"]
        require(type(amount) is int and 0 <= amount <= deposit and matches(row.get("refund"), deposit - amount),
                f"Incorrect settlement for {ref}")
        settled[rental][code] = amount
        release[rental, code] = position

    schedule = defaultdict(dict)
    earliest_creation = 0
    checked_out = set()
    # Newest first is part of the HTTP contract. Even a subsequently cancelled
    # reservation could never have overlapped an earlier, still occupied day.
    for ref, rental in reversed(rentals.items()):
        codes = rental.get("codes")
        require(isinstance(codes, list) and 1 <= len(codes) <= 6
                and all(isinstance(c, str) and c in assets for c in codes)
                and len(set(codes)) == len(codes), f"Invalid device list for {ref}")
        start, end = _date(rental.get("start")), _date(rental.get("end"))
        days = (end - start).days
        require(1 <= days <= 30, f"Invalid duration for {ref}")
        fee = days * sum(assets[c]["daily"] for c in codes)
        deposit = sum(assets[c]["deposit"] for c in codes)
        returned = settled[ref]
        require(returned.keys() <= set(codes), f"Return for unrelated device on {ref}")
        status = rental.get("status")
        remaining = set(codes) - returned.keys()
        allowed = ("closed",) if not remaining else ("partial",) if returned else ("booked", "cancelled", "active")
        require(status in allowed, f"Incorrect rental status for {ref}")
        period = range(start.toordinal(), end.toordinal())
        for code in codes:
            days_for_asset = schedule[code]
            for day in period:
                # Absent means free, None means still held. Otherwise this
                # booking had to be created after the previous return.
                prior = days_for_asset.get(day, 0)
                require(prior is not None, f"Overlapping bookings for {code}")
                earliest_creation = max(earliest_creation, prior)
                if status != "cancelled":
                    days_for_asset[day] = release.get((ref, code))
        require(all(release[ref, code] > earliest_creation for code in returned),
                f"Return precedes possible booking of {ref}")
        issued = status in ("active", "partial", "closed")
        if issued:
            require(checked_out.isdisjoint(remaining), f"Simultaneous possession on {ref}")
            checked_out.update(remaining)
        held = sum(assets[c]["deposit"] for c in remaining) if issued else 0
        damage = sum(returned.values())
        refund = sum(assets[c]["deposit"] for c in returned) - damage
        require(matches(rental, dict(fee=fee, deposit=deposit, held=held, damage=damage, refund=refund)),
                f"Rental balances do not reconcile for {ref}")

    # A rental's first return proves that the entire order was already picked
    # up. Replay the shortest possible custody intervals, in receipt order.
    # Adjacent rental dates alone cannot prove historical possession.
    started, in_hand = set(), set()
    for row in reversed(returns.values()):
        ref = row["rental"]
        if ref not in started:
            codes = rentals[ref]["codes"]
            require(in_hand.isdisjoint(codes), f"Overlapping possession before first return on {ref}")
            started.add(ref)
            in_hand.update(codes)
        in_hand.remove(row["code"])
    return desk
