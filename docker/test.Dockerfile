FROM python:3.12-slim
# Build before testing. No package resolution or external network during execution.
RUN python -m pip install --no-cache-dir pytest pytest-asyncio fastapi uvicorn httpx \
    sqlalchemy aiosqlite pydantic-settings python-multipart
