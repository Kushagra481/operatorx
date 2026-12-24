# syntax=docker/dockerfile:1
FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PLAYWRIGHT_BROWSERS_PATH=/opt/browsers \
    PATH=/app/.venv/bin:$PATH
WORKDIR /app

# Dependencies and Chromium change rarely, so they get their own cached layers.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
# Playwright's bundled Node.js needs libatomic1, which the slim image leaves out.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*

COPY packages packages
COPY apps/api apps/api
COPY benchmarks benchmarks
RUN uv sync --frozen --no-dev --no-editable

RUN useradd --create-home --uid 10001 operatorx \
    && install -d -o operatorx -g operatorx /data
USER operatorx
WORKDIR /home/operatorx
ENV OPERATORX_HOST=0.0.0.0 OPERATORX_DATA_DIR=/data
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=4s --start-period=30s --retries=6 \
    CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)"]
CMD ["operatorx-api"]
