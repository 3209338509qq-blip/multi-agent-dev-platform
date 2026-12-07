from datetime import date, timedelta
from app.services.daily_service import pick_daily_words


def make_candidates(n=20):
    return [(i, f"word{i:03d}") for i in range(1, n + 1)]


def test_deterministic_same_input():
    cands = make_candidates()
    d = date(2024, 1, 1)
    r1 = pick_daily_words("u1", d, 5, cands, set(), 1)
    r2 = pick_daily_words("u1", d, 5, cands, set(), 1)
    assert r1 == r2


def test_different_days_different_words():
    cands = make_candidates(50)
    d1 = date(2024, 1, 1)
    d2 = date(2024, 1, 2)
    r1, _, _ = pick_daily_words("u1", d1, 5, cands, set(), 1)
    r2, _, _ = pick_daily_words("u1", d2, 5, cands, set(r1), 1)
    assert set(r1).isdisjoint(set(r2))


def test_exhaustion_resets_cycle():
    cands = make_candidates(5)
    d = date(2024, 1, 1)
    used = {1, 2, 3, 4, 5}
    selected, new_cycle, reset = pick_daily_words("u1", d, 3, cands, used, 1)
    assert reset is True
    assert new_cycle == 2
    assert len(selected) == 3


def test_new_cycle_avoids_previous_day_when_enough_words_remain():
    candidates = make_candidates(6)
    previous = {1, 2}
    selected, cycle, reset = pick_daily_words(
        "u1", date(2024, 1, 2), 3, candidates, set(range(1, 7)), 1, previous,
    )
    assert reset and cycle == 2
    assert len(selected) == 3 and not previous.intersection(selected)


def test_count_boundary():
    cands = make_candidates(10)
    d = date(2024, 1, 1)
    selected, _, _ = pick_daily_words("u1", d, 50, cands, set(), 1)
    assert len(selected) == 10


def test_empty_candidates():
    selected, cycle, reset = pick_daily_words("u1", date(2024, 1, 1), 5, [], set(), 1)
    assert selected == []
    assert reset is True
