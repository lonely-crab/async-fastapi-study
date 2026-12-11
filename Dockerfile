FROM python:3.12.8-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /bin/

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:${PATH}"

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

COPY benchmark_app ./benchmark_app
COPY load ./load
COPY analysis ./analysis
COPY tests ./tests

CMD ["uv", "run", "uvicorn", "benchmark_app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
