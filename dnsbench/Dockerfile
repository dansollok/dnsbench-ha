# DNSBench Home Assistant app.
# Built on the device by the Supervisor (no prebuilt image is referenced).
# Since Supervisor 2026.04 BUILD_FROM is no longer passed, so it has a default.
ARG BUILD_FROM=ghcr.io/home-assistant/base-python:3.13-alpine3.24
FROM ${BUILD_FROM}

ARG BUILD_ARCH
ARG BUILD_VERSION

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore \
    PYTHONPATH=/opt/dnsbench/src \
    DNSBENCH_HOST=0.0.0.0 \
    DNSBENCH_PORT=8099 \
    DNSBENCH_DATA_DIR=/data \
    DNSBENCH_ALLOWED_CLIENTS=172.30.32.2

WORKDIR /opt/dnsbench

# Hash-pinned binary wheels only (musllinux, amd64 and aarch64): no compiler needed.
COPY requirements.lock ./
RUN python3 -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.lock

COPY src ./src
RUN python3 -m compileall -q src

LABEL org.opencontainers.image.title="DNSBench" \
      org.opencontainers.image.source="https://github.com/dansollok/dnsbench-ha"

# Docker's init (config.yaml: init: true) is PID 1 and forwards SIGTERM to Python;
# the s6-overlay entrypoint of the base image is not used.
ENTRYPOINT []
CMD ["python3", "-m", "dnsbench"]
