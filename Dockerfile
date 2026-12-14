# syntax=docker/dockerfile:1

# --- build: resuelve dependencias con uv (solo runtime, sin grupo dev) ---
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# --- runtime: imagen mínima; arranca como root solo para ajustar /data y corre como `app` ---
FROM python:3.12-slim
RUN useradd --system --uid 10001 --no-create-home app \
    && mkdir -p /data && chown app /data
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY app ./app
COPY scripts ./scripts
COPY data ./data
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    ENVIRONMENT=production \
    DATABASE_PATH=/data/appointments.db
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
ENTRYPOINT ["docker-entrypoint.sh"]
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
