#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose ps -a
docker compose images
docker compose config --format json | python3 -c 'import json,sys
if json.load(sys.stdin)["name"] != "vustbench-spb": sys.exit("Ожидался проект vustbench-spb")'
npm --prefix frontend run build
for service in backend frontend; do
  docker compose ps --status running --services | grep -Fxq "$service" || docker compose start "$service"
done
for file in packages/vustbench-core/src/vustbench_core/*.py backend/src/vustbench_app/*.py; do
  if ! docker compose exec -T backend cat "/app/$file" | cmp -s "$file" -; then
    docker compose cp "$file" "backend:/app/$file"
  fi
done
docker compose exec -T backend python -c 'from vustbench_app.scenario_routes import SUPPORT_SUMMARY_VERSION; print(SUPPORT_SUMMARY_VERSION)'
docker compose restart backend
curl -fsS --retry 60 --retry-delay 3 --retry-connrefused --max-time 10 http://127.0.0.1:8000/api/health
docker compose cp frontend/dist/. frontend:/usr/share/nginx/html/
docker compose ps -a
curl -fsS http://localhost:8080/ | cmp frontend/dist/index.html -
curl -fsS http://localhost:8080/api/health
printf '\nhttp://localhost:8080/\n'
