#!/usr/bin/env bash
# GPU 窗口 2 开机检查：GPU、磁盘、Docker、外网和 API 连通性。只读，不安装任何东西。
#
#   bash scripts/gpu/check_machine.sh
#
# 窗口 2 的 rollout 要在这台机器上调 OpenRouter 和 TypeSafe；国内机器连不上的话，执行器全部用不了，需要先解决再开训。
set -uo pipefail

fail=0
pass() { printf '  ✓ %s\n' "$1"; }
bad() { printf '  ✗ %s\n' "$1"; fail=1; }
warn() { printf '  ! %s\n' "$1"; }

probe() { # 名称 URL 必需(1/0)
  local code
  code=$(curl -s -o /dev/null -m 10 -w '%{http_code}' "$2" || true)
  # 451 是地区限制（TypeSafe 对中国大陆返回 451），403 多半是被拦截，都算不可达
  if [[ "$code" =~ ^[234] && "$code" != 451 && "$code" != 403 ]]; then
    pass "$1 可达（HTTP $code）"
  elif [ "$3" = 1 ]; then
    bad "$1 不可达（$2，HTTP ${code:-超时}）"
  else
    warn "$1 不可达（$2），有替代源时可忽略"
  fi
}

echo "GPU"
if command -v nvidia-smi >/dev/null; then
  pass "$(nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader)"
else
  bad "没有 nvidia-smi"
fi

echo "CPU / 内存 / 磁盘"
cores=$(nproc)
mem=$(free -g | awk '/Mem:/{print $2}')
[ "$cores" -ge 16 ] && pass "$cores 核" || warn "$cores 核，少于建议的 16 核，envd 并发要调低"
[ "$mem" -ge 64 ] && pass "内存 ${mem}G" || warn "内存 ${mem}G，少于建议的 64G"
data_free=$(df -BG --output=avail /data 2>/dev/null | tail -1 | tr -dc 0-9)
if [ -n "$data_free" ] && [ "$data_free" -ge 100 ]; then
  pass "/data 剩余 ${data_free}G"
else
  bad "/data 没挂载或剩余不足 100G（模型、两套环境、轨迹和 checkpoint 预计要 60–80G）"
fi

echo "Docker（envd 要起应用容器、MySQL、Redis）"
if ! command -v docker >/dev/null; then
  bad "没装 Docker；如果是容器实例而不是虚拟机，大概率装不了，需要换机型"
elif docker info >/dev/null 2>&1; then
  pass "Docker 可用（$(docker version --format '{{.Server.Version}}'))"
  mirrors=$(docker info --format '{{json .RegistryConfig.Mirrors}}')
  [ "$mirrors" != "[]" ] && pass "镜像加速：$mirrors" || warn "没配置镜像加速，国内拉 mysql、redis、python 基础镜像可能失败"
else
  bad "docker 命令在，但 daemon 连不上"
fi

echo "外网"
probe "PyPI 阿里云镜像" https://mirrors.aliyun.com/pypi/simple/ 1
probe "hf-mirror" https://hf-mirror.com 0
probe "Docker 镜像加速 daocloud" https://docker.m.daocloud.io/v2/ 0
probe "Playwright Chromium 国内镜像" https://registry.npmmirror.com/-/binary/playwright/ 0
probe "GitHub" https://github.com 0

echo "模型 API（rollout 必需）"
probe "OpenRouter" https://openrouter.ai/api/v1/models 1
probe "TypeSafe" https://api.typesafe.ai 1
if [ -f .env ]; then
  key=$(grep -E '^OPENROUTER_API_KEY=' .env | cut -d= -f2- | tr -d '"')
  if [ -n "$key" ]; then
    code=$(curl -s -o /dev/null -m 10 -w '%{http_code}' -H "Authorization: Bearer $key" https://openrouter.ai/api/v1/key || true)
    [ "$code" = 200 ] && pass "OpenRouter key 有效" || bad "OpenRouter key 校验失败（HTTP ${code:-超时}）"
  fi
  unset key
else
  warn "仓库根目录没有 .env，跳过 key 校验（rollout 前要把 .env 传上来，权限 600）"
fi

echo
if [ "$fail" = 0 ]; then echo "检查通过"; else echo "有必须解决的问题（✗）"; fi
exit "$fail"
