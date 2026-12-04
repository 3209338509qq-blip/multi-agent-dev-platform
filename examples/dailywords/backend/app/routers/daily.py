from datetime import date
from threading import Lock
from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.deps import get_db, get_current_user_id
from app.models import Word, DailyBatch, DailyBatchItem, Progress, WordUsage
from app.schemas import DailyOut, DailyWordOut
from app.services.daily_service import pick_daily_words
from app.services.config_service import get_effective_daily_count

router = APIRouter(prefix="/api", tags=["daily"])
daily_batch_lock = Lock()


@router.get("/daily", response_model=DailyOut)
def get_daily(
    target_date: date | None = Query(None, alias="date"),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    target_date = target_date or date.today()
    # 在本机单进程中，串行创建批次，多个标签同时打开也会复用同一批。
    with daily_batch_lock:
        return load_daily(db, user_id, target_date)


def load_daily(db: Session, user_id: str, target_date: date):
    batch = db.scalar(
        select(DailyBatch).where(DailyBatch.user_id == user_id, DailyBatch.date == target_date)
    )

    cycle_reset = False
    message = None

    if not batch:
        daily_count = get_effective_daily_count(db, user_id, target_date)
        candidates = db.execute(select(Word.id, Word.word).order_by(Word.word)).all()
        candidates = [(r[0], r[1]) for r in candidates]

        # 获取当前周期已用词
        max_cycle = db.scalar(
            select(func.max(DailyBatch.cycle_no)).where(DailyBatch.user_id == user_id)
        ) or 1
        used_ids = set(
            db.scalars(
                select(WordUsage.word_id).where(
                    WordUsage.user_id == user_id, WordUsage.cycle_no == max_cycle
                )
            ).all()
        )

        previous_batch_id = db.scalar(
            select(DailyBatch.id)
            .where(DailyBatch.user_id == user_id, DailyBatch.date < target_date)
            .order_by(DailyBatch.date.desc()).limit(1)
        )
        previous_ids = set(db.scalars(
            select(DailyBatchItem.word_id).where(DailyBatchItem.batch_id == previous_batch_id)
        ))
        selected_ids, new_cycle, reset = pick_daily_words(
            user_id, target_date, daily_count, candidates, used_ids, max_cycle, previous_ids,
        )
        cycle_reset = reset
        if reset:
            message = "词库已轮转完毕，开始新一轮学习"

        batch = DailyBatch(user_id=user_id, date=target_date, cycle_no=new_cycle)
        db.add(batch)
        db.flush()

        for pos, wid in enumerate(selected_ids):
            db.add(DailyBatchItem(batch_id=batch.id, word_id=wid, position=pos))
            db.add(WordUsage(user_id=user_id, word_id=wid, cycle_no=new_cycle, used_date=target_date))
        db.commit()
        db.refresh(batch)

    # 组装响应
    items = db.execute(
        select(DailyBatchItem, Word)
        .join(Word, DailyBatchItem.word_id == Word.id)
        .where(DailyBatchItem.batch_id == batch.id)
        .order_by(DailyBatchItem.position)
    ).all()

    word_ids = [w.id for _, w in items]
    progress_map = {}
    if word_ids:
        progs = db.scalars(
            select(Progress).where(
                Progress.user_id == user_id,
                Progress.word_id.in_(word_ids),
                Progress.date == target_date,
            )
        ).all()
        progress_map = {p.word_id: p for p in progs}

    words_out = []
    for _, w in items:
        p = progress_map.get(w.id)
        words_out.append(
            DailyWordOut(
                id=w.id,
                word=w.word,
                phonetic=w.phonetic,
                pos=w.pos,
                meaning=w.meaning,
                example=w.example,
                is_favorite=p.is_favorite if p else False,
                status=p.status if p else "review",
            )
        )

    return DailyOut(
        date=target_date,
        user_id=user_id,
        count=len(words_out),
        words=words_out,
        cycle_reset=cycle_reset,
        message=message,
    )
