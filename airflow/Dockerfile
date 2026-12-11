FROM apache/airflow:3.4.0-python3.11

USER root
RUN mkdir -p /opt/fondinsyn && chown airflow:0 /opt/fondinsyn

USER airflow

# ETL and dbt run in their own virtualenvs so their pinned dependencies
# (SQLAlchemy < 2 for the ETL) cannot conflict with Airflow's.
COPY --chown=airflow:0 requirements.txt /tmp/etl-requirements.txt
COPY --chown=airflow:0 dbt/requirements.txt /tmp/dbt-requirements.txt
RUN python -m venv /home/airflow/etl-venv \
    && /home/airflow/etl-venv/bin/pip install --no-cache-dir -r /tmp/etl-requirements.txt \
    && python -m venv /home/airflow/dbt-venv \
    && /home/airflow/dbt-venv/bin/pip install --no-cache-dir -r /tmp/dbt-requirements.txt

WORKDIR /opt/fondinsyn
COPY --chown=airflow:0 app/ app/
COPY --chown=airflow:0 dbt/ dbt/
COPY --chown=airflow:0 airflow/dags/ /opt/airflow/dags/
