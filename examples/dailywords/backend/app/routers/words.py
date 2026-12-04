from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from app.deps import get_db
from app.schemas import WordCreate, WordUpdate, WordOut, WordListOut, ImportOut
from app.services import word_service
from app.config import settings

router = APIRouter(prefix="/api/words", tags=["words"])


@router.get("", response_model=WordListOut)
def list_words(
    q: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    total, items = word_service.list_words(db, q, page, page_size)
    return WordListOut(total=total, page=page, page_size=page_size, items=items)


@router.post("", response_model=WordOut, status_code=201)
def create_word(data: WordCreate, db: Session = Depends(get_db)):
    try:
        return word_service.create_word(db, data)
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="单词已存在") from exc


@router.put("/{word_id}", response_model=WordOut)
def update_word(word_id: int, data: WordUpdate, db: Session = Depends(get_db)):
    try:
        word = word_service.update_word(db, word_id, data)
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="单词已存在") from exc
    if not word:
        raise HTTPException(status_code=404, detail="单词不存在")
    return word


@router.delete("/{word_id}", status_code=204)
def delete_word(word_id: int, db: Session = Depends(get_db)):
    if not word_service.delete_word(db, word_id):
        raise HTTPException(status_code=404, detail="单词不存在")
    return None


@router.post("/import", response_model=ImportOut)
async def import_words(file: UploadFile = File(...), db: Session = Depends(get_db)):
    content = await file.read(settings.max_upload_size + 1)
    if len(content) > settings.max_upload_size:
        raise HTTPException(status_code=413, detail="文件过大")
    try:
        result = word_service.import_words(db, content, file.filename or "")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return ImportOut(**result)
