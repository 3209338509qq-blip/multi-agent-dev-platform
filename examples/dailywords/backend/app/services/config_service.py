from datetime import date, timedelta
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.models import UserConfig
from app.config import settings


def get_or_create_config(db: Session, user_id: str) -> UserConfig:
    cfg = db.scalar(select(UserConfig).where(UserConfig.user_id == user_id))
    if not cfg:
        cfg = UserConfig(user_id=user_id, daily_count=settings.default_daily_count)
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def get_effective_daily_count(db: Session, user_id: str, target_date: date) -> int:
    cfg = db.scalar(select(UserConfig).where(UserConfig.user_id == user_id))
    if cfg is None:
        return settings.default_daily_count
    if cfg.pending_daily_count is not None and cfg.effective_from and target_date >= cfg.effective_from:
        return cfg.pending_daily_count
    return cfg.daily_count


def update_config(db: Session, user_id: str, daily_count: int) -> UserConfig:
    cfg = get_or_create_config(db, user_id)
    cfg.daily_count = get_effective_daily_count(db, user_id, date.today())
    tomorrow = date.today() + timedelta(days=1)
    cfg.pending_daily_count = daily_count
    cfg.effective_from = tomorrow
    db.commit()
    db.refresh(cfg)
    return cfg
