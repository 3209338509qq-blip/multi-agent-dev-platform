"""Cross-check the ledger against a small independent state machine."""
from itertools import permutations, product
from pathlib import Path


def reachable(devices, start):
    """Enumerate possible histories with fixed booking order, including early releases."""
    visited = set()

    def visit(states, receipts):
        if (states, receipts) in visited:
            return
        visited.add((states, receipts))
        reserved, issued = set(), set()
        for i, state in enumerate(states):
            for code in devices[i]:
                if state == "cancelled" or (i, code) in receipts:
                    continue
                reserved.add((start[i], code))
                if state == "active":
                    issued.add(code)
        n = len(states)
        if n < len(devices) and all((start[n], c) not in reserved for c in devices[n]):
            visit((*states, "booked"), receipts)
        for i, state in enumerate(states):
            if state == "booked":
                visit((*states[:i], "cancelled", *states[i+1:]), receipts)
                if issued.isdisjoint(devices[i]):
                    visit((*states[:i], "active", *states[i+1:]), receipts)
            elif state == "active":
                for code in devices[i]:
                    if (i, code) not in receipts:
                        visit(states, (*receipts, (i, code)))

    visit((), ())
    return visited


def snapshot(devices, start, states, receipts):
    assets = [dict(code=c, daily=1, deposit=1) for c in "AB"]
    returns = [dict(ref=f"T{j}", rental=str(i), code=c, damage=0, refund=1)
               for j, (i, c) in enumerate(receipts)]
    rentals = []
    for i, state in enumerate(states):
        count = len(devices[i])
        returned = sum((i, c) in receipts for c in devices[i])
        held = count - returned if state == "active" else 0
        status = state if not returned else "partial" if held else "closed"
        rentals.append(dict(ref=str(i), codes=list(devices[i]), start=f"2028-01-0{start[i]}",
                            end=f"2028-01-0{start[i]+1}", status=status, fee=count, deposit=count,
                            held=held, refund=returned, damage=0))
    return dict(assets=assets, rentals=rentals[::-1], returns=returns[::-1])


def test_reachable_desk_snapshots(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    from rental_ledger import validate_desk

    # For one-day intervals, only equality of dates affects availability.
    accepted = rejected = 0
    for start in [(1, 1), (1, 2), (1, 1, 1), (1, 1, 2), (1, 2, 1), (1, 2, 2), (1, 2, 3)]:
        for devices in product(["A", "B", "AB"], repeat=len(start)):
            valid = reachable(devices, start)
            for states in product(["booked", "cancelled", "active"], repeat=len(start)):
                possible = [(i, c) for i, state in enumerate(states) if state == "active" for c in devices[i]]
                for size in range(len(possible) + 1):
                    for receipts in permutations(possible, size):
                        desk = snapshot(devices, start, states, receipts)
                        try:
                            validate_desk(desk)
                        except AssertionError:
                            assert (states, receipts) not in valid, desk
                            rejected += 1
                        else:
                            assert (states, receipts) in valid, desk
                            accepted += 1
    assert (accepted, rejected) == (12054, 31987)
