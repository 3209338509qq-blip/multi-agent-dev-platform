"""Rebuild a rail desk from public reservations and versioned receipts only.

The order and receipt arrays have no shared timestamp. Track each (train,
seat, station interval) separately and check whether any interleaving could
have produced the claimed ownership, including locks that were cancelled.
"""
from ledger_checks import by, feasible_history, matches, require

SEATS = ("A1", "A2", "A3", "B1", "B2", "B3")
FIELDS = ("train", "seat", "start", "end")
RECEIPT = ("ref", "order", "version", "kind", "leg", "train", "seat", "delta")


def price(leg, rates):
    return rates[leg["train"]] * (leg["end"] - leg["start"]) * (2 if leg["seat"][0] == "A" else 1)


def _original(row, rates):
    ref, status, legs = row["ref"], row.get("status"), row.get("legs")
    require(status in ("held", "paid", "cancelled"), f"Invalid sale status for {ref}")
    require(isinstance(legs, list) and 1 <= len(legs) <= 3, f"Invalid itinerary for {ref}")
    state = {"held": "locked", "paid": "valid", "cancelled": "released"}[status]
    original, tickets = [], []
    for leg in legs:
        require(isinstance(leg, dict) and all(key in leg for key in FIELDS), f"Missing leg on {ref}")
        train, seat, start, end = (leg[key] for key in FIELDS)
        require(isinstance(train, str) and train in rates and seat in SEATS, f"Invalid resource on {ref}")
        require(type(start) is type(end) is int and 1 <= start < end <= 5, f"Invalid interval on {ref}")
        require(not original or original[-1]["end"] == start, f"Disconnected legs on {ref}")
        original.append({key: leg[key] for key in FIELDS})
        tickets.append(dict(original[-1], price=price(leg, rates), state=state))
    charged = sum(t["price"] for t in tickets) if status == "paid" else 0
    return dict(ref=ref, legs=original, tickets=tickets, status=status, version=int(status != "held"),
                charged=charged, refunded=0, net=charged)


def _apply(row, order, rates, mask):
    ref, kind = row["ref"], row["kind"]
    leg, tickets = row["leg"], order["tickets"]
    require(order["status"] == "paid" and matches(row["version"], order["version"]),
            f"Wrong version or unpaid order on {ref}")
    require(type(leg) is int and 1 <= leg <= len(tickets), f"Invalid leg on {ref}")
    ticket = tickets[leg - 1]
    require(ticket["state"] == "valid", f"Unavailable ticket on {ref}")
    train, seat = row["train"], row["seat"]
    target = change = delta = 0
    if kind == "change":
        require(isinstance(train, str) and train in rates and seat in SEATS and
                (train, seat) != (ticket["train"], ticket["seat"]), f"Invalid change on {ref}")
        old = mask(ticket)
        ticket.update(train=train, seat=seat)
        target = mask(ticket)
        change = old ^ target
        amount = price(ticket, rates)
        delta = amount - ticket["price"]
        ticket["price"] = amount
    else:
        require(train == seat == "" and kind in ("board", "refund"), f"Invalid operation on {ref}")
        if kind == "board":
            require(all(t["state"] == "used" for t in tickets[:leg - 1]), f"Boarded out of order on {ref}")
            ticket["state"] = "used"
        else:
            for t in tickets[leg - 1:]:
                if t["state"] == "valid":
                    delta -= t["price"]
                    change |= mask(t)
                    t["state"] = "refunded"
    require(matches(row["delta"], delta), f"Incorrect receipt on {ref}")
    order["version"] += 1
    order["charged"] += max(delta, 0)
    order["refunded"] += max(-delta, 0)
    order["net"] += delta
    return target, change


def validate_desk(desk):
    """Reject impossible histories and return the normalized contract fields."""
    require(isinstance(desk, dict), "Expected a rail desk")
    trains = by(desk.get("trains"), "code")
    orders = by(desk.get("orders"), "ref")
    actions = by(desk.get("actions"), "ref")
    rates = {code: row.get("rate") for code, row in trains.items()}
    for code, rate in rates.items():
        require(type(rate) is int and 1 <= rate <= 1_000_000, f"Invalid rate for {code}")
    resources = {}

    def mask(ticket):
        key = ticket["train"], ticket["seat"]
        offset = 4 * resources.setdefault(key, len(resources))
        return sum(1 << (offset + i - 1) for i in range(ticket["start"], ticket["end"]))

    items, positions, holds, changes = {}, {}, [], []
    for ref, row in reversed(orders.items()):
        item = items[ref] = _original(row, rates)
        holds.append((sum(mask(t) for t in item["tickets"]), item["status"] == "cancelled"))
        positions[ref] = len(holds)
    for ref, row in reversed(actions.items()):
        require(all(key in row for key in RECEIPT), f"Incomplete receipt on {ref}")
        sale = row["order"]
        require(isinstance(sale, str) and sale in items, f"Unknown order on {ref}")
        target, change = _apply(row, items[sale], rates, mask)
        changes.append((positions[sale], target, change))

    require(feasible_history(holds, changes), "Impossible interleaving or overlapping rail intervals")
    for ref, item in items.items():
        value = sum(t["price"] for t in item["tickets"] if t["state"] in ("valid", "used"))
        require(item["net"] == value and matches(orders[ref], item), f"Incorrect journey or balance on {ref}")
    return dict(trains=[dict(code=code, rate=rate) for code, rate in rates.items()],
                orders=[items[ref] for ref in orders],
                actions=[{key: row[key] for key in RECEIPT} for row in actions.values()])
