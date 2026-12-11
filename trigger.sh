#!/usr/bin/env bash
set -euo pipefail

cd /Users/joseffsdev/desktop/OPS/index-funds-etlMaster

echo "Starting orchestration services (airflow-apiserver, airflow-scheduler)..."
docker compose --profile orchestration up -d airflow-apiserver airflow-scheduler

echo "Waiting for scheduler container to be ready..."
scheduler_hostname="$(docker exec index-funds-etl-airflow-scheduler-1 hostname)"
ready=0
for _ in $(seq 1 30); do
  if docker exec index-funds-etl-airflow-scheduler-1 airflow jobs check --job-type SchedulerJob --hostname "$scheduler_hostname" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done

if [ "$ready" -eq 0 ]; then
  echo "airflow jobs check unavailable or still warming up; using fallback check..."
  sleep 5
  docker compose --profile orchestration ps
fi

echo "Triggering fondinsyn_pipeline..."
docker exec index-funds-etl-airflow-scheduler-1 airflow dags trigger fondinsyn_pipeline

echo "Recent runs:"
docker exec index-funds-etl-airflow-scheduler-1 airflow dags list-runs fondinsyn_pipeline --limit 3