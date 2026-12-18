FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv/generator
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin generator
USER generator

# Healthcheck: процесс жив, если за последние 2 минуты обновлял heartbeat
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import os,sys,time; sys.exit(0 if time.time() - os.path.getmtime('/tmp/heartbeat') < 120 else 1)"

STOPSIGNAL SIGTERM
CMD ["python", "-m", "app"]
