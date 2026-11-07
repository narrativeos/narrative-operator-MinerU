#!/bin/sh
# MinerU 停止入口（Linux / macOS）：停掉**本 checkout** 拉起的服务，别的 checkout 不受影响。
#
#   ./stop.sh                停掉本 checkout 的 api / webui / vlm / router 进程
#
# 停止不需要 .venv，也不需要任何已装依赖——只需要一个能跑 mineru/kit/launch.py 的
# Python 3.10+（launcher 只用标准库）。没有在跑的东西时正常退出 0。
#
# 前台 ./setup.sh 用 Ctrl+C 停就够了；这个入口是给后台启动、以及“忘了开在哪个终端”用的。
# 服务编排与进程归属判定只有一份实现，在 mineru/kit/launch.py。
set -eu

cd "$(dirname "$0")" || exit 1

if [ -x ".venv/bin/python" ]; then
  PYTHON=".venv/bin/python"
else
  PYTHON=""
  for candidate in python3.12 python3.11 python3.13 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 &&
      "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      PYTHON="$candidate"
      break
    fi
  done
  [ -n "$PYTHON" ] || { echo "[stop] 需要一个 Python 3.10+（不导入本项目任何模块）。" >&2; exit 1; }
fi

exec "$PYTHON" mineru/kit/launch.py stop
