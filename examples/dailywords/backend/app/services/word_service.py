import csv
import io
import json
from typing import Any
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session
from app.config import settings
from app.models import Word
from app.schemas import WordCreate, WordUpdate


def list_words(db: Session, q: str | None, page: int, page_size: int) -> tuple[int, list[Word]]:
    stmt = select(Word)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Word.word.ilike(like), Word.meaning.ilike(like)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    stmt = stmt.order_by(Word.word).offset((page - 1) * page_size).limit(page_size)
    items = list(db.scalars(stmt).all())
    return total, items


def create_word(db: Session, data: WordCreate) -> Word:
    word = Word(**data.model_dump())
    db.add(word)
    db.commit()
    db.refresh(word)
    return word


def update_word(db: Session, word_id: int, data: WordUpdate) -> Word | None:
    word = db.get(Word, word_id)
    if not word:
        return None
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(word, k, v)
    db.commit()
    db.refresh(word)
    return word


def delete_word(db: Session, word_id: int) -> bool:
    word = db.get(Word, word_id)
    if not word:
        return False
    db.delete(word)
    db.commit()
    return True


def import_words(db: Session, content: bytes, filename: str) -> dict[str, Any]:
    imported = 0
    skipped = 0
    errors: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []

    if filename.endswith(".csv"):
        text = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        for i, row in enumerate(reader, start=2):
            rows.append({"row": i, "data": row})
    elif filename.endswith(".json"):
        data = json.loads(content.decode("utf-8"))
        if not isinstance(data, list):
            raise ValueError("JSON 文件必须为数组")
        for i, item in enumerate(data, start=1):
            rows.append({"row": i, "data": item})
    else:
        raise ValueError("仅支持 .csv 或 .json 文件")

    if len(rows) > settings.max_import_rows:
        raise ValueError(f"单次最多导入 {settings.max_import_rows} 行")

    words = {
        str(entry["data"].get("word") or "").strip()
        for entry in rows if isinstance(entry["data"], dict)
    }
    existing = set(db.scalars(select(Word.word).where(Word.word.in_(words))))
    for entry in rows:
        row_no = entry["row"]
        data = entry["data"]
        try:
            word_str = (data.get("word") or "").strip()
            meaning = (data.get("meaning") or "").strip()
            if not word_str or not meaning:
                errors.append({"row": row_no, "reason": "word 或 meaning 为空"})
                continue
            if word_str in existing:
                skipped += 1
                continue
            word = Word(
                word=word_str,
                phonetic=(data.get("phonetic") or None),
                pos=(data.get("pos") or None),
                meaning=meaning,
                example=(data.get("example") or None),
            )
            db.add(word)
            existing.add(word_str)
            imported += 1
        except Exception as e:
            errors.append({"row": row_no, "reason": str(e)})

    db.commit()
    return {"imported": imported, "skipped": skipped, "errors": errors}
