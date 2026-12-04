import hashlib
import random
from datetime import date
from typing import Sequence


def pick_daily_words(
    user_id: str,
    target_date: date,
    count: int,
    candidates: Sequence[tuple[int, str]],
    used_ids: set[int],
    cycle_no: int,
    previous_ids: set[int] | None = None,
) -> tuple[list[int], int, bool]:
    """
    纯函数：确定性抽取每日单词。
    candidates: [(word_id, word_str), ...] 已按 word_str 排序
    used_ids: 当前周期已使用的 word_id 集合
    返回: (选中的 word_id 列表, 新的 cycle_no, 是否发生周期重置)
    """
    available = [(wid, w) for wid, w in candidates if wid not in used_ids]
    reset = False

    if not available:
        if not candidates:
            return [], cycle_no, True
        cycle_no += 1
        available = list(candidates)
        reset = True

    seed_str = f"{user_id}:{target_date.isoformat()}:{cycle_no}"
    seed = int(hashlib.sha256(seed_str.encode()).hexdigest(), 16)
    rng = random.Random(seed)

    shuffled = available[:]
    rng.shuffle(shuffled)
    # 周期轮换时优先选上个学习日没出现过的词，词量不足才允许重复。
    if reset and previous_ids:
        shuffled.sort(key=lambda item: item[0] in previous_ids)

    take = min(count, len(shuffled))
    selected = [wid for wid, _ in shuffled[:take]]
    return selected, cycle_no, reset
