"""Reconstruct a freight desk from original bookings and receipts, without importing the delivery."""
from collections import Counter
import re

from ledger_checks import by, matches, require


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Z0-9]{1,16}", value) is not None


def integer(value, low=0, high=1000):
    return type(value) is int and low <= value <= high


def fee(trucks, leg):
    units = leg["dry"] + 2 * leg["cold"]
    return units * (leg["end"] - leg["start"]) * trucks[leg["truck"]]["rate"]


def booking(trucks, body, state="held"):
    dry, cold, legs = (body.get(key) for key in ("dry", "cold", "legs"))
    require(identifier(body.get("ref")) and integer(dry) and integer(cold)
            and 1 <= dry + cold <= 1000, "Invalid original cargo")
    require(isinstance(legs, list) and 1 <= len(legs) <= 4, "Invalid original route")
    status = {"held": "locked", "paid": "ready", "cancelled": "released"}[state]
    original, segments = [], []
    for item in legs:
        require(isinstance(item, dict) and identifier(item.get("truck")) and item["truck"] in trucks
                and integer(item.get("start"), 1, 4) and integer(item.get("end"), 2, 5)
                and item["start"] < item["end"] and (not original or original[-1]["end"] == item["start"]),
                "Invalid or disconnected leg")
        vehicle = trucks[item["truck"]]
        require(dry + cold <= vehicle["capacity"] and cold <= vehicle["cold_limit"],
                "Initial load never fit the assigned truck")
        leg = {k: item[k] for k in ("truck", "start", "end")}
        original.append(leg)
        part = dict(leg, dry=dry, cold=cold, state=status)
        segments.append(dict(part, fee=fee(trucks, part)))
    charged = sum(s["fee"] for s in segments) if state == "paid" else 0
    return dict(ref=body["ref"], dry=dry, cold=cold, legs=original, segments=segments, status=state,
                version=int(state != "held"), charged=charged, refunded=0, net=charged)


def apply(trucks, order, action):
    """Apply a successful write. Derive its signed amount from the new net, not the server's delta."""
    require(identifier(action.get("ref")) and order["status"] == "paid"
            and action.get("order") == order["ref"] and type(action.get("version")) is int
            and action["version"] == order["version"], "Action applied to the wrong order version")
    segments = order["segments"]
    require(integer(action.get("leg"), 1, len(segments)), "Invalid leg number")
    pos = action["leg"] - 1
    segment = segments[pos]
    kind, target = action.get("kind"), action.get("truck")
    dry, cold = action.get("lost_dry"), action.get("lost_cold")
    require(kind in ("move", "send", "receive") and integer(dry) and integer(cold)
            and (kind == "receive" or dry + cold == 0)
            and (kind == "move" or target == ""), "Invalid dispatch action")
    if kind == "move":
        require(segment["state"] == "ready" and identifier(target) and target in trucks
                and target != segment["truck"], "Invalid reassignment")
        require(segment["dry"] + segment["cold"] <= trucks[target]["capacity"]
                and segment["cold"] <= trucks[target]["cold_limit"], "Reassignment exceeds truck capacity")
        segment["truck"] = target
        segment["fee"] = fee(trucks, segment)
    elif kind == "send":
        require(segment["state"] == "ready" and all(s["state"] == "received" for s in segments[:pos]),
                "Out-of-order departure")
        segment["state"] = "moving"
    else:
        require(segment["state"] == "moving" and dry <= segment["dry"] and cold <= segment["cold"],
                "Receipt exceeds the moving load")
        segment["state"] = "received"
        lost = dry + cold == segment["dry"] + segment["cold"]
        for later in segments[pos + 1:]:
            later.update(dry=later["dry"] - dry, cold=later["cold"] - cold)
            later["fee"] = fee(trucks, later)
            if lost:
                later["state"] = "released"
        if lost:
            order["status"] = "lost"
        elif pos == len(segments) - 1:
            order["status"] = "delivered"
    net = sum(s["fee"] for s in segments)
    delta = net - order["net"]
    order.update(version=order["version"] + 1, net=net, charged=order["charged"] + max(0, delta),
                 refunded=order["refunded"] + max(0, -delta))
    return dict(ref=action["ref"], order=action["order"], version=action["version"], kind=kind,
                leg=pos + 1, truck=target, lost_dry=dry, lost_cold=cold, delta=delta)


def capacities(desk):
    """Return per-section residual total and cold slots. Received legs remain occupied."""
    lanes = {t["code"]: [[t["capacity"], t["cold_limit"]] for _ in range(4)] for t in desk["trucks"]}
    for sale in desk["orders"]:
        for leg in sale["segments"]:
            if leg["state"] != "released":
                for index in range(leg["start"] - 1, leg["end"] - 1):
                    remaining = lanes[leg["truck"]][index]
                    remaining[0] -= leg["dry"] + leg["cold"]
                    remaining[1] -= leg["cold"]
                    require(min(remaining) >= 0, "Overbooked total or refrigerated slots")
    return lanes


def space(lanes, truck, start, end):
    sections = lanes[truck][start - 1:end - 1]
    free = min(t for t, _ in sections)
    return dict(free=free, cold_free=min(free, min(c for _, c in sections)))


def load(segments):
    result = Counter()
    for part in segments:
        if part["state"] == "released":
            continue
        for station in range(part["start"], part["end"]):
            result[part["truck"], station, "capacity"] += part["dry"] + part["cold"]
            result[part["truck"], station, "cold_limit"] += part["cold"]
    return result


def possible_history(trucks, holds, changes):
    """Find a legal interleaving of the two separate creation-ordered lists.

    The number of holds and receipts uniquely determines the load, regardless
    of their interleaving. Each prefix can extend by one hold or by the next
    receipt of an existing order. Even a cancelled hold must fit momentarily.
    """
    def fits(used, delta):
        return all(used[key] + count <= trucks[key[0]][key[2]] for key, count in delta.items() if count > 0)

    initial = Counter()
    reachable = {0}
    for count in range(len(holds) + 1):
        used = initial.copy()
        following = set()
        for j in range(len(changes) + 1):
            if j in reachable and count < len(holds) and fits(used, holds[count][0]):
                following.add(j)
            if j == len(changes):
                break
            owner, delta = changes[j]
            if owner > count:
                break
            if j in reachable and fits(used, delta):
                reachable.add(j + 1)
            used.update(delta)
        if count == len(holds):
            return len(changes) in reachable
        if not following:
            return False
        occupied, cancelled = holds[count]
        if not cancelled:
            initial.update(occupied)
        reachable = following


def validate_desk(desk):
    """Check original inputs, exact receipt chronology per order, totals and current allocations."""
    require(isinstance(desk, dict), "Expected a desk")
    trucks = by(desk.get("trucks"), "code")
    for truck in trucks.values():
        require(integer(truck.get("capacity"), 1) and integer(truck.get("cold_limit"), 0, truck["capacity"])
                and integer(truck.get("rate"), 1, 100000), "Invalid truck")
    rows = by(desk.get("orders"), "ref")
    orders = {}
    for ref, row in rows.items():
        status = row.get("status")
        require(status in ("held", "cancelled", "paid", "delivered", "lost"), "Unknown freight order status")
        orders[ref] = booking(trucks, row, status if status in ("held", "cancelled") else "paid")
    position, holds, changes = {}, [], []
    for ref in reversed(orders):
        order = orders[ref]
        cancelled = order["status"] == "cancelled"
        original = booking(trucks, order) if cancelled else order
        holds.append((load(original["segments"]), cancelled))
        position[ref] = len(holds)
    actions = by(desk.get("actions"), "ref")
    reconstructed = []
    for action in reversed(actions.values()):
        require(identifier(action.get("order")) and action["order"] in orders, "Unmatched freight receipt")
        order = orders[action["order"]]
        before = load(order["segments"])
        expected = apply(trucks, order, action)
        delta = load(order["segments"])
        delta.subtract(before)
        changes.append((position[order["ref"]], {key: n for key, n in delta.items() if n}))
        require(matches(action, expected), "Receipt or signed freight difference disagrees with billing")
        reconstructed.append(expected)
    expected = dict(trucks=[{k: t[k] for k in ("code", "capacity", "cold_limit", "rate")} for t in trucks.values()],
                    orders=list(orders.values()), actions=list(reversed(reconstructed)))
    require(matches(desk, expected), "Original route, current cargo, lifecycle or charged/refunded totals disagree")
    capacities(expected)
    require(possible_history(trucks, holds, changes), "No legal order of allocations and receipts")
    return expected
