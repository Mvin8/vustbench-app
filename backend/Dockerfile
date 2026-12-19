FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VUSTBENCH_DATA_DIR=/app/data \
    VUSTBENCH_ARTIFACTS_DIR=/app/artifacts \
    OVERPASS_CACHE_DIR=/app/artifacts/cache/iduedu \
    OVERPASS_TIMEOUT=120 \
    OVERPASS_MAX_RETRIES=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates coinor-cbc \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY constraints.txt /app/constraints.txt
COPY packages/vustbench-core/pyproject.toml /app/packages/vustbench-core/
COPY packages/vustbench-core/src/vustbench_core/__init__.py /app/packages/vustbench-core/src/vustbench_core/
COPY backend/pyproject.toml /app/backend/
COPY backend/src/vustbench_app/__init__.py /app/backend/src/vustbench_app/
COPY scripts/install_urbanomy.py /app/scripts/install_urbanomy.py
RUN --mount=type=cache,target=/root/.cache/pip pip install -c /app/constraints.txt -e /app/packages/vustbench-core -e /app/backend \
    && python /app/scripts/install_urbanomy.py \
    && pip check \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /app/artifacts \
    && chown app:app /app/artifacts

COPY packages/vustbench-core/src /app/packages/vustbench-core/src
COPY backend/src /app/backend/src
USER app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=30m --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"
CMD ["python", "-m", "vustbench_app", "serve", "--prepare"]
