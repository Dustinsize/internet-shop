FROM apache/superset:6.1.0

USER root
# Драйверы: ClickHouse (clickhouse-connect, SQLAlchemy-диалект clickhousedb) и Postgres для метабазы
COPY requirements.txt /tmp/requirements-superset.txt
RUN uv pip install --python /app/.venv/bin/python --no-cache -r /tmp/requirements-superset.txt \
    && rm /tmp/requirements-superset.txt

COPY superset_config.py /app/pythonpath/superset_config.py
COPY bootstrap/ /app/bootstrap/
RUN chmod 755 /app/bootstrap/*.sh

USER superset
