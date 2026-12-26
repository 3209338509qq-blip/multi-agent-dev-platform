FROM python:3.12-slim
# Build before testing. No package resolution or external network during execution.
RUN python -m pip install --no-cache-dir pytest pytest-asyncio fastapi uvicorn httpx "httpx2>=2.0,<3" \
    sqlalchemy aiosqlite pydantic-settings python-multipart
