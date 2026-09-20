# Build from the repository root:
#   docker build -f apps/worker/Dockerfile -t cockpit-worker .
# The default command syncs FRED. Override the arguments to run another command:
#   docker run cockpit-worker cost-check
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SERIES_REGISTRY_PATH=/srv/registry/series.json

WORKDIR /srv
COPY packages/mc-runtime /srv/packages/mc-runtime
COPY apps/worker /srv/apps/worker
COPY packages/series-registry/series.json /srv/registry/series.json
RUN pip install /srv/packages/mc-runtime /srv/apps/worker \
    && useradd --system --uid 10001 cockpit

USER cockpit
ENTRYPOINT ["python", "-m", "app.main"]
CMD ["sync-fred"]
