import os
from datetime import datetime, timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.providers.standard.operators.python import ShortCircuitOperator
from airflow.sdk import DAG 

PROJECT_DIR = "/opt/fondinsyn"
ETL = "/home/airflow/etl-venv/bin/python -m app.etl_cli"
DBT = (
    "/home/airflow/dbt-venv/bin/dbt {command} "
    f"--project-dir {PROJECT_DIR}/dbt --profiles-dir {PROJECT_DIR}/dbt "
    "--target-path /tmp/dbt-target --log-path /tmp/dbt-logs"
)


def superset_sync_enabled() -> bool:
    return os.getenv("ENABLE_SUPERSET_SYNC", "false").lower() == "true"


with DAG(
    dag_id="fondinsyn_pipeline",
    description="FI quarterly holdings: fetch, load, refresh analytics, dbt build and test.",
    schedule="0 5 * * 1",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=10)},
    tags=["fondinsyn"],
) as dag:

    def etl(task_id: str, phase: str) -> BashOperator:
        return BashOperator(
            task_id=task_id,
            bash_command=f"{ETL} {phase}",
            cwd=PROJECT_DIR,
        )

    init_schema = etl("init_schema", "init_schema")
    pre_check = etl("pre_check", "pre_check")
    fetch = etl("fetch", "fetch")
    extract_transform = etl("extract_transform", "extract_transform")
    load = etl("load", "load")
    refresh_analytics = etl("refresh_analytics", "refresh_analytics")

    dbt_build = BashOperator(
        task_id="dbt_build",
        bash_command=DBT.format(command="build"),
        cwd=PROJECT_DIR,
    )

    check_superset_enabled = ShortCircuitOperator(
        task_id="check_superset_enabled",
        python_callable=superset_sync_enabled,
        retries=0,  # Prevents inheriting default_args retries on skip/evaluation.
    )
    superset_sync = etl("superset_sync", "superset_sync")

    init_schema >> pre_check >> fetch >> extract_transform >> load
    load >> [refresh_analytics, dbt_build]
    refresh_analytics >> check_superset_enabled >> superset_sync