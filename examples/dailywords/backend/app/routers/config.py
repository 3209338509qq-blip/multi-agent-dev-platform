from datetime import date
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.deps import get_db, get_current_user_id
from app.models import UserConfig
from app.schemas import ConfigOut, ConfigIn, StatsOut
from app.services import config_service, progress_service

router = APIRouter(prefix="/api", tags=["config"])


@router.get("/config", response_model=ConfigOut)
def get_config(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    today = date.today()
    effective_from = db.scalar(select(UserConfig.effective_from).where(
        UserConfig.user_id == user_id, UserConfig.effective_from > today,
    ))
    return ConfigOut(
        daily_count=config_service.get_effective_daily_count(db, user_id, today),
        effective_from=effective_from,
    )


@router.put("/config", response_model=ConfigOut)
def update_config(
    data: ConfigIn, db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)
):
    cfg = config_service.update_config(db, user_id, data.daily_count)
    return ConfigOut(daily_count=cfg.daily_count, effective_from=cfg.effective_from)


@router.get("/stats", response_model=StatsOut)
def get_stats(db: Session = Depends(get_db), user_id: str = Depends(get_current_user_id)):
    return StatsOut(**progress_service.get_stats(db, user_id))
