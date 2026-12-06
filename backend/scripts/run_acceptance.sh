#!/usr/bin/env bash
# 车辙单位迁移端到端验收：自管 uvicorn 进程并在中途强杀重启，复现“中断后恢复旧入口”。
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -x .venv/bin/python ]; then
  PY=.venv/bin/python
else
  PY=python3
fi

exec "$PY" scripts/accept_rut_migration.py "$@"
