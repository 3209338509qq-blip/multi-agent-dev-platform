from datetime import datetime, date
from pydantic import BaseModel, Field, ConfigDict, field_validator


class WordBase(BaseModel):
    word: str = Field(..., min_length=1, max_length=100)
    phonetic: str | None = Field(None, max_length=100)
    pos: str | None = Field(None, max_length=50)
    meaning: str
    example: str | None = None


class WordCreate(WordBase):
    pass


class WordUpdate(BaseModel):
    word: str | None = Field(None, min_length=1, max_length=100)
    phonetic: str | None = Field(None, max_length=100)
    pos: str | None = Field(None, max_length=50)
    meaning: str | None = None
    example: str | None = None

    @field_validator("word", "meaning")
    @classmethod
    def reject_null_or_blank(cls, value: str | None) -> str:
        if value is None or not value.strip():
            raise ValueError("单词和释义不能为空")
        return value


class WordOut(WordBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class WordListOut(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[WordOut]


class DailyWordOut(BaseModel):
    id: int
    word: str
    phonetic: str | None
    pos: str | None
    meaning: str
    example: str | None
    is_favorite: bool = False
    status: str = "review"


class DailyOut(BaseModel):
    date: date
    user_id: str
    count: int
    words: list[DailyWordOut]
    cycle_reset: bool = False
    message: str | None = None


class ProgressIn(BaseModel):
    word_id: int
    date: date
    status: str = Field(..., pattern="^(mastered|review)$")
    is_favorite: bool | None = None


class ProgressOut(BaseModel):
    word_id: int
    date: date
    status: str
    is_favorite: bool
    streak_days: int


class HistoryWordOut(BaseModel):
    id: int
    word: str
    meaning: str
    status: str
    is_favorite: bool


class HistoryItemOut(BaseModel):
    date: date
    words: list[HistoryWordOut]


class HistoryOut(BaseModel):
    total: int
    items: list[HistoryItemOut]
    streak_days: int


class ConfigOut(BaseModel):
    daily_count: int
    effective_from: date | None


class ConfigIn(BaseModel):
    daily_count: int = Field(..., ge=1, le=50)


class StatsOut(BaseModel):
    streak_days: int
    total_learned: int
    total_mastered: int


class ImportErrorOut(BaseModel):
    row: int
    reason: str


class ImportOut(BaseModel):
    imported: int
    skipped: int
    errors: list[ImportErrorOut]
