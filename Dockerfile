# Track 3 submission: deterministic evidence-first AI interviewer (offline Docker).
# Base image double-pinned by tag + SHA-256 digest per docs/PROTOCOL.md.
FROM python:3.11.18-slim-trixie@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --create-home --shell /usr/sbin/nologin appuser

WORKDIR /app
COPY --chown=10001:10001 copilot.py /app/copilot.py
COPY --chown=10001:10001 verifier /app/verifier

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp

USER 10001:10001

# Runs with --network none and /data mounted read-only (world-readable per REFERENCE.md).
# Zero external Python packages required (stdlib only).
# git_reader.py passes -c safe.directory=* and disables hooks/gpg/fsmonitor per call.
ENTRYPOINT ["python", "/app/copilot.py"]
