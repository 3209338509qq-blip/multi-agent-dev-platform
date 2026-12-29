"""Compare the public JSON fields of a delivery, including strict integer types."""
import re


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def matches(actual, expected):
    """Check contract fields, preserving array order and distinguishing bool, float and int."""
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return all(k in actual and matches(actual[k], v) for k, v in expected.items())
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(matches(x, y) for x, y in zip(actual, expected))
    return actual == expected


def by(rows, key):
    require(isinstance(rows, list), f"Expected a list indexed by {key}")
    index = {}
    for row in rows:
        identifier = row.get(key) if isinstance(row, dict) else None
        require(isinstance(identifier, str) and re.fullmatch(r"[A-Z0-9]{1,16}", identifier)
                and identifier not in index, f"Invalid or duplicate {key}")
        index[identifier] = row
    return index


def feasible_history(holds, changes):
    """Can the two creation-ordered lists be interleaved without a double allocation?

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
