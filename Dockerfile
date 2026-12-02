FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# dependencies first, so this layer is cached until requirements.txt changes
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

# do not run as root
RUN useradd --system --uid 10001 --no-create-home clouda
USER clouda

# "prod" profile by default: everything is served under /backend, which is what the nginx config forwards
ENV APP_ENV=prod
EXPOSE 8080

# ONE worker on purpose: the per-job log buffer, the SSE subscribers and the RabbitMQ consumer live in
# process memory (same as the Spring Boot service). Scale vertically, not with --workers.
# --timeout-graceful-shutdown: open SSE log streams never end by themselves; after 5 s on SIGTERM they are
# cut off so the container stops within docker's 10 s grace period and the clean shutdown still runs.
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", \
     "--proxy-headers", "--forwarded-allow-ips=*", "--timeout-graceful-shutdown", "5"]
