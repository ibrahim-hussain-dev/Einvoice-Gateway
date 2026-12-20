FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Run as a normal user, not root.
RUN useradd --create-home --uid 10001 app
WORKDIR /app

# Dependencies first, so this layer is reused when only the code changes.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY --chown=app:app . .
USER app

EXPOSE 8000

# No secrets are baked in. DJANGO_SECRET_KEY, CREDENTIALS_ENCRYPTION_KEY and the database settings
# come from the environment when the container starts. See deploy/compose.yml.
# gunicorn.conf.py gathers the HTTP metrics of the three workers (only when PROMETHEUS_MULTIPROC_DIR is set).
CMD ["gunicorn", "config.wsgi:application", "--config", "deploy/gunicorn.conf.py", "--bind", "0.0.0.0:8000", "--workers", "3", "--access-logfile", "-"]
