from datetime import date, timedelta
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from app.models import Progress, DailyBatch


def upsert_progress(db: Session, user_id: str, word_id: int, target_date: date, status: str, is_favorite: bool | None) -> Progress:
    prog = db.scalar(
        select(Progress).where(
            Progress.user_id == user_id,
            Progress.word_id == word_id,
            Progress.date == target_date,
        )
    )
    if prog:
        prog.status = status
        if is_favorite is not None:
            prog.is_favorite = is_favorite
    else:
        prog = Progress(
            user_id=user_id,
            word_id=word_id,
            date=target_date,
            status=status,
            is_favorite=is_favorite or False,
        )
        db.add(prog)
    db.commit()
    db.refresh(prog)
    return prog


def calculate_streak(db: Session, user_id: str) -> int:
    dates = db.scalars(
        select(DailyBatch.date)
        .where(DailyBatch.user_id == user_id)
        .order_by(DailyBatch.date.desc())
    ).all()
    if not dates:
        return 0
    streak = 0
    expected = date.today()
    date_set = set(dates)
    # 允许从今天或昨天开始计算
    if expected not in date_set:
        expected = expected - timedelta(days=1)
        if expected not in date_set:
            return 0
    while expected in date_set:
        streak += 1
        expected -= timedelta(days=1)
    return streak


def get_stats(db: Session, user_id: str) -> dict:
    streak = calculate_streak(db, user_id)
    total_learned = db.scalar(
        select(func.count(func.distinct(Progress.word_id))).where(Progress.user_id == user_id)
    ) or 0
    total_mastered = db.scalar(
        select(func.count(func.distinct(Progress.word_id))).where(
            Progress.user_id == user_id, Progress.status == "mastered"
        )
    ) or 0
    return {"streak_days": streak, "total_learned": total_learned, "total_mastered": total_mastered}
