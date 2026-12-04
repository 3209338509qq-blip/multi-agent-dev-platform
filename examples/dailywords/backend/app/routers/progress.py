from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from app.deps import get_db, get_current_user_id
from app.models import Word
from app.schemas import ProgressIn, ProgressOut
from app.services import progress_service

router = APIRouter(prefix="/api", tags=["progress"])


@router.post("/progress", response_model=ProgressOut)
def update_progress(
    data: ProgressIn,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    word = db.get(Word, data.word_id)
    if not word:
        raise HTTPException(status_code=404, detail="单词不存在")
    prog = progress_service.upsert_progress(
        db, user_id, data.word_id, data.date, data.status, data.is_favorite
    )
    streak = progress_service.calculate_streak(db, user_id)
    return ProgressOut(
        word_id=prog.word_id,
        date=prog.date,
        status=prog.status,
        is_favorite=prog.is_favorite,
        streak_days=streak,
    )
