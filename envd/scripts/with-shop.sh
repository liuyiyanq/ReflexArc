#!/usr/bin/env bash
# 起一个连到实例库 env_it 的 shop-admin 容器，带上环境变量运行给定命令（通常是 go test），结束后删除容器。
# 需要先 make dev-up，并用 python -m shop_admin build-template 建好 tpl_shop_v1。
# 额外的 docker build 参数（如代理）可通过 SHOP_BUILD_ARGS 传入。
set -euo pipefail
cd "$(dirname "$0")/../.."

export DOCKER_HOST="${DOCKER_HOST:-unix://$HOME/.colima/default/docker.sock}"
NAME=reflexarc-shop-it
PORT=18100
SCHEMA=env_it
REDIS_DB=62
TOKEN=it-reset-token
MYSQL_PW="${MYSQL_ROOT_PASSWORD:-reflexarc}"

# shellcheck disable=SC2086
docker build -q ${SHOP_BUILD_ARGS:-} -t reflexarc/shop-admin:dev apps/shop-admin >/dev/null
docker exec reflexarc-dev-mysql-1 mysql -uroot -p"$MYSQL_PW" -e "CREATE DATABASE IF NOT EXISTS $SCHEMA" 2>/dev/null

docker rm -f "$NAME" >/dev/null 2>&1 || true
trap 'docker rm -f "$NAME" >/dev/null 2>&1 || true' EXIT
docker run -d --name "$NAME" --network reflexarc-dev_default -p "127.0.0.1:$PORT:8000" \
  -e DATABASE_URL="mysql+pymysql://root:$MYSQL_PW@mysql:3306/$SCHEMA" \
  -e REDIS_URL="redis://redis:6379/$REDIS_DB" \
  -e RESET_TOKEN="$TOKEN" \
  reflexarc/shop-admin:dev >/dev/null

for _ in $(seq 1 30); do
  curl -sf --noproxy '*' "http://127.0.0.1:$PORT/__health" >/dev/null 2>&1 && break
  sleep 1
done

export ENVD_SHOP_URL="http://127.0.0.1:$PORT"
export ENVD_SHOP_SCHEMA="$SCHEMA"
export ENVD_SHOP_REDIS_DB="$REDIS_DB"
export ENVD_SHOP_TOKEN="$TOKEN"
export ENVD_MYSQL_DSN="root:$MYSQL_PW@tcp(127.0.0.1:3306)/"
export ENVD_REDIS_ADDR="127.0.0.1:6379"
"$@"
