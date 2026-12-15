#!/usr/bin/env bash
# Build the shop-admin image, attach it to the local dependency network, and run Playwright E2E tests. Requires `make dev-up` first.
# Extra docker build arguments (such as proxies) can be passed via SHOP_BUILD_ARGS.
set -euo pipefail
cd "$(dirname "$0")/.."

export DOCKER_HOST="${DOCKER_HOST:-unix://$HOME/.colima/default/docker.sock}"
NAME=reflexarc-shop-e2e
PORT=18000
DB=shop_e2e
TOKEN=e2e-reset-token
MYSQL_PW="${MYSQL_ROOT_PASSWORD:-reflexarc}"

# shellcheck disable=SC2086
docker build -q ${SHOP_BUILD_ARGS:-} -t reflexarc/shop-admin:dev . >/dev/null
docker exec reflexarc-dev-mysql-1 mysql -uroot -p"$MYSQL_PW" -e "CREATE DATABASE IF NOT EXISTS $DB" 2>/dev/null

docker rm -f "$NAME" >/dev/null 2>&1 || true
trap 'docker rm -f "$NAME" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$NAME" --network reflexarc-dev_default -p "127.0.0.1:$PORT:8000" \
  -e DATABASE_URL="mysql+pymysql://root:$MYSQL_PW@mysql:3306/$DB" \
  -e REDIS_URL="redis://redis:6379/1" \
  -e RESET_TOKEN="$TOKEN" \
  reflexarc/shop-admin:dev >/dev/null

for _ in $(seq 1 30); do
  curl -sf "http://127.0.0.1:$PORT/__health" >/dev/null 2>&1 && break
  sleep 1
done

SHOP_E2E_URL="http://127.0.0.1:$PORT" \
SHOP_E2E_DB="mysql+pymysql://root:$MYSQL_PW@127.0.0.1:3306/$DB" \
SHOP_E2E_REDIS="redis://127.0.0.1:6379/1" \
SHOP_E2E_TOKEN="$TOKEN" \
  uv run pytest -q tests/test_e2e.py "$@"
