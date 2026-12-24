# syntax=docker/dockerfile:1
# The API and the dashboard in one container on one port, for hosts that run a single service.
FROM node:24-slim AS web
WORKDIR /web
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY apps/web .
ENV OPERATORX_EXPORT=1 NEXT_PUBLIC_API_URL="" NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PLAYWRIGHT_BROWSERS_PATH=/opt/browsers \
    PATH=/app/.venv/bin:$PATH
WORKDIR /app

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
COPY --from=web /web/out /app/web

RUN useradd --create-home --uid 10001 operatorx \
    && install -d -o operatorx -g operatorx /data
USER operatorx
WORKDIR /home/operatorx
# The container is the sandbox here. See "Deployment" in docs/security.md.
ENV OPERATORX_HOST=0.0.0.0 \
    OPERATORX_PORT=8000 \
    OPERATORX_WEB_DIR=/app/web \
    OPERATORX_DATA_DIR=/data \
    OPERATORX_DATABASE_URL=sqlite+aiosqlite:////data/operatorx.db \
    OPERATORX_BROWSER_SANDBOX=false
EXPOSE 8000
CMD ["operatorx-api"]
