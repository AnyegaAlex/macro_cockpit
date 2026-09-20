# Build from the repository root:
#   docker build -f apps/api/Dockerfile -t cockpit-api .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

WORKDIR /srv
COPY packages/mc-runtime /srv/packages/mc-runtime
COPY apps/api /srv/apps/api
RUN pip install /srv/packages/mc-runtime /srv/apps/api \
    && useradd --system --uid 10001 cockpit

USER cockpit
EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT} --no-access-log"]
