FROM ghcr.io/astral-sh/uv:0.14.0 AS uv
FROM python:3.12-slim-bookworm AS builder
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project --extra bedrock --extra observability
COPY maryada_mcp ./maryada_mcp
COPY maryada_bench ./maryada_bench
RUN uv sync --locked --no-dev --no-editable --extra bedrock --extra observability

FROM python:3.12-slim-bookworm
WORKDIR /app
RUN install -d -m 0700 -o 10001 -g 10001 /var/lib/maryada
COPY --from=builder /app/.venv /app/.venv
COPY docker/healthcheck.py /app/healthcheck.py
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    MARYADA_DB=/var/lib/maryada/state.sqlite3 MARYADA_BIND=0.0.0.0
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=15s CMD ["python", "/app/healthcheck.py"]
ENTRYPOINT ["maryada"]
CMD ["serve"]
