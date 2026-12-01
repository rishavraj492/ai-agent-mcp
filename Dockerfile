# Backend for Railway: FastAPI API + weekly pipeline. Runs from the source tree because
# the app reads config/, prompts/ and pulse/web/static/ next to the code.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PULSE_DATA_DIR=/data

WORKDIR /app
COPY pyproject.toml ./
COPY pulse ./pulse
COPY config ./config
COPY prompts ./prompts
# Runs as root: Railway mounts volumes owned by root, so a non-root user couldn't write
# runs, taxonomy.json or state.json to /data.
RUN pip install -e . && mkdir -p /data

# Railway sets $PORT. 0.0.0.0 (IPv4): Railway's public edge connects over IPv4, and on
# its VM hosts a socket bound to "::" can be IPv6-only, which the edge can't reach (502).
# Health check: GET /healthz.
CMD ["sh", "-c", "uvicorn pulse.web.app:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
