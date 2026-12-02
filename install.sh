#!/usr/bin/env bash
# 安装依赖并生成 .env（macOS / Linux）
set -euo pipefail
cd "$(dirname "$0")"

PY=""
for c in python3.13 python3.12 python3.11 python3 python; do
  if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
done

if [ -z "$PY" ]; then
  echo "❌ 未找到 Python。请先安装 Python 3.11+：https://www.python.org/downloads/"
  exit 1
fi

exec "$PY" deployment/release/manage.py install "$@"
