"""Audit the public ticket desk without using application code or its database."""
from ledger_checks import by, matches, require

SEATS = {row + str(number): multiplier for row, multiplier in zip("ABC", (3, 2, 1))
         for number in range(1, 7)}


def _possible(holds, changes):
    """Can the two creation-ordered lists be interleaved without a blocked seat?

    Cancelling immediately after a lock is always at least as permissive as
    cancelling later. Likewise, a paid order can be paid immediately. A prefix
    of locks and a prefix of changes determine the occupied bits uniquely.
    Only reachable prefixes are allowed to extend either timeline.
    """
    flips = [0]
    for _, _, change in changes:
        flips.append(flips[-1] ^ change)
    reachable = {0}
    occupied = 0
    for count in range(len(holds) + 1):
        pending = list(reachable)
        while pending:
            j = pending.pop()
            if j == len(changes) or j + 1 in reachable:
                continue
            owner, target, _ = changes[j]
            if owner <= count and not (occupied ^ flips[j]) & target:
                reachable.add(j + 1)
                pending.append(j + 1)
        if count == len(holds):
            return len(changes) in reachable
        seats, cancelled = holds[count]
        reachable = {j for j in reachable if not (occupied ^ flips[j]) & seats}
        if not reachable:
            return False
        if not cancelled:
            occupied ^= seats


def validate_desk(desk):
    """Reconstruct ticket positions, prices and cash totals, then check seat custody."""
    require(isinstance(desk, dict), "Expected a desk object")
    shows = by(desk.get("shows"), "code")
    orders = by(desk.get("orders"), "ref")
    actions = by(desk.get("actions"), "ref")
    for code, show in shows.items():
        require(type(show.get("base")) is int and 1 <= show["base"] <= 1_000_000, f"Invalid price for {code}")
    # Allocate a bit only when a seat first appears in the public history.
    numbers = {}

    def bit(show, seat):
        return 1 << numbers.setdefault((show, seat), len(numbers))

    holds, changes, items, position = [], [], {}, {}
    for ref, row in reversed(orders.items()):
        show, seats, status = row.get("show"), row.get("seats"), row.get("status")
        require(isinstance(show, str) and show in shows, f"Unknown show on {ref}")
        require(isinstance(seats, list) and 1 <= len(seats) <= 6
                and all(isinstance(s, str) and s in SEATS for s in seats) and len(set(seats)) == len(seats),
                f"Invalid lock on {ref}")
        require(status in ("held", "paid", "cancelled"), f"Unknown status on {ref}")
        state = {"held": "locked", "paid": "valid", "cancelled": "released"}[status]
        tickets = [dict(seat=s, price=shows[show]["base"] * SEATS[s], state=state) for s in seats]
        initial = sum(t["price"] for t in tickets) if status == "paid" else 0
        items[ref] = dict(ref=ref, show=show, seats=seats, status=status, tickets=tickets,
                          charged=initial, refunded=0, net=initial)
        holds.append((sum(bit(show, s) for s in seats), status == "cancelled"))
        position[ref] = len(holds)

    for ref, row in reversed(actions.items()):
        key, kind, seat, target = (row.get(k) for k in ("order", "kind", "seat", "target"))
        require(isinstance(key, str) and key in items and kind in ("move", "check", "refund"),
                f"Unknown order or action on {ref}")
        item = items[key]
        valid = [t for t in item["tickets"] if t["state"] == "valid" and t["seat"] == seat]
        require(len(valid) == 1, f"Cannot use ticket on {ref}")
        ticket, show = valid[0], item["show"]
        old = ticket["price"]
        change = 0
        destination = 0
        if kind == "move":
            require(isinstance(target, str) and target in SEATS and target != seat, f"Invalid target on {ref}")
            ticket.update(seat=target, price=shows[show]["base"] * SEATS[target])
            destination = bit(show, target)
            change = bit(show, seat) | destination
            delta = ticket["price"] - old
        else:
            require(target == "", f"Unexpected target on {ref}")
            ticket["state"] = "used" if kind == "check" else "refunded"
            delta = 0 if kind == "check" else -old
            if kind == "refund":
                change = bit(show, seat)
        require(matches(row.get("delta"), delta), f"Incorrect delta on {ref}")
        item["charged"] += max(0, delta)
        item["refunded"] += max(0, -delta)
        item["net"] += delta
        changes.append((position[key], destination, change))

    require(_possible(holds, changes), "Impossible ticket chronology or overlapping seats")
    for ref, item in items.items():
        value = sum(t["price"] for t in item["tickets"] if t["state"] in ("valid", "used"))
        require(value == item["net"] and matches(orders[ref], item), f"Incorrect tickets or totals on {ref}")
    # Ignore non-contract metadata when comparing consecutive public snapshots.
    return dict(shows=[dict(code=k, base=v["base"]) for k, v in shows.items()],
                orders=[items[k] for k in orders],
                actions=[{k: row[k] for k in ("ref", "order", "kind", "seat", "target", "delta")}
                         for row in actions.values()])
