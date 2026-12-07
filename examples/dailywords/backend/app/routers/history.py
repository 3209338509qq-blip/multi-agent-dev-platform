from datetime import date, timedelta
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from app.deps import get_db, get_current_user_id
from app.models import DailyBatch, DailyBatchItem, Word, Progress
from app.schemas import HistoryOut, HistoryItemOut, HistoryWordOut
from app.services.progress_service import calculate_streak

router = APIRouter(prefix="/api", tags=["history"])


@router.get("/history", response_model=HistoryOut)
def get_history(
    start_date: date | None = Query(None),
    end_date: date | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    today = date.today()
    end = end_date or today
    start = start_date or end - timedelta(days=29)

    base = select(DailyBatch).where(
        DailyBatch.user_id == user_id,
        DailyBatch.date >= start,
        DailyBatch.date <= end,
    )
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    batches = db.scalars(
        base.order_by(DailyBatch.date.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()

    items = []
    for batch in batches:
        rows = db.execute(
            select(Word, Progress)
            .join(DailyBatchItem, DailyBatchItem.word_id == Word.id)
            .outerjoin(
                Progress,
                (Progress.word_id == Word.id)
                & (Progress.user_id == user_id)
                & (Progress.date == batch.date),
            )
            .where(DailyBatchItem.batch_id == batch.id)
            .order_by(DailyBatchItem.position)
        ).all()
        words = [
            HistoryWordOut(
                id=w.id,
                word=w.word,
                meaning=w.meaning,
                status=p.status if p else "review",
                is_favorite=p.is_favorite if p else False,
            )
            for w, p in rows
        ]
        items.append(HistoryItemOut(date=batch.date, words=words))

    return HistoryOut(total=total, items=items, streak_days=calculate_streak(db, user_id))
