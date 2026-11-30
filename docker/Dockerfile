# One image for every QRD service; the command decides which service runs.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    QRD_DATA_DIR=/data \
    QRD_CONFIG_DIR=/app/config

WORKDIR /app

# Dependencies first so code changes don't reinstall them (layer caching).
COPY pyproject.toml ./
RUN mkdir -p src/qrd && touch src/qrd/__init__.py \
 && pip install . && pip uninstall -y qrd

COPY src ./src
COPY config ./config
COPY ideas ./ideas
COPY recordings ./recordings
RUN pip install --no-deps . \
 && useradd --create-home --uid 10001 qrd && mkdir -p /data && chown qrd /data

USER qrd
VOLUME ["/data"]
CMD ["qrd", "--help"]
