from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pathlib import Path
from app.database import engine, Base, SessionLocal
from app.routers import daily, words, progress, history, config
from app.seed.seed_words import seed_words


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_words(db)
    finally:
        db.close()
    yield


app = FastAPI(title="DailyWords 六级学习系统", version="1.0.0", lifespan=lifespan)

app.include_router(daily.router)
app.include_router(words.router)
app.include_router(progress.router)
app.include_router(history.router)
app.include_router(config.router)

@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok", "service": "madp-dailywords"}


static_dir = Path(__file__).resolve().parent.parent / "static"
if static_dir.is_dir():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

index_path = static_dir / "index.html"
if not index_path.is_file():
    index_path = static_dir.parent.parent / "frontend" / "index.html"
if index_path.is_file():
    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(index_path)
