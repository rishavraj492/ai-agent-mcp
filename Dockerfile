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

# Railway sets $PORT. "::" listens on IPv6 and IPv4, so both the public domain and the
# private network (<service>.railway.internal, used by the cron) can reach it.
# Health check: GET /healthz.
CMD ["sh", "-c", "uvicorn pulse.web.app:create_app --factory --host :: --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
