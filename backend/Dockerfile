FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    clang \
    cmake \
    ninja-build \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

WORKDIR /workspace

COPY cpp_core ./cpp_core
COPY backend/pyproject.toml backend/uv.lock ./backend/

WORKDIR /workspace/backend
RUN uv sync --frozen --no-dev --python 3.12

COPY backend/alembic.ini ./
COPY backend/alembic ./alembic
COPY backend/app ./app

CMD ["uv", "run", "--no-sync", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
