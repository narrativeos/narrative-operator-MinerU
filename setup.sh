#!/bin/sh
# MinerU 本地一键启动（Linux / macOS）：首次运行建环境并装依赖，之后只启动服务。
#
#   ./setup.sh                 # 默认 api：VLM 服务 + V1 解析 API
#   ./setup.sh api|webui|vlm|router|all|status|install|stop|restart|modes
#
# 更新代码或依赖用 ./update.sh（拉取 → 重装 → 自动重启本 checkout 的服务）。
#   ./setup.sh --help
#
# 本脚本只管环境与依赖，服务编排全部在 mineru/kit/launch.py（单一实现）。
# 可用环境变量：
#   MINERU_VENV=…            虚拟环境目录（默认 .venv）
#   MINERU_EXTRAS=[all]      安装 extras（默认 [all]，含 vllm/torch；设成 [] 只装基础依赖）
#   MINERU_SKIP_INSTALL=1    跳过依赖检查与安装
#   MINERU_MODEL_SOURCE=…    模型源（默认 modelscope）
#   MINERU_GPU=…             使用的 GPU 索引（默认 0，另一张卡留给其他服务）
set -eu

cd "$(dirname "$0")" || exit 1

VENV="${MINERU_VENV:-.venv}"
EXTRAS="${MINERU_EXTRAS-[all]}"

log() { echo "[setup] $*"; }
die() { echo "[setup] $*" >&2; exit 1; }

# status / --help 是只读请求，不应创建环境或触发几 GB 的安装。
READ_ONLY=0
skip_install="${MINERU_SKIP_INSTALL:-0}"
for arg in "$@"; do
  case "$arg" in
    status | stop | --help | -h) READ_ONLY=1; skip_install=1 ;;
    restart | restart-*) skip_install=1 ;;
  esac
done

if [ "$READ_ONLY" = "1" ] && [ ! -x "$VENV/bin/python" ]; then
  # 没有环境时也要能查状态：用 PATH 上任意可用的解释器，不创建任何东西。
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 &&
      "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      exec "$candidate" mineru/kit/launch.py "$@"
    fi
  done
  die "需要 Python 3.10+ 才能运行 status；先执行 ./setup.sh install 建环境。"
fi

if [ ! -x "$VENV/bin/python" ]; then
  if command -v uv >/dev/null 2>&1; then
    log "用 uv 创建虚拟环境 $VENV"
    uv venv "$VENV"
  else
    PY=""
    for candidate in python3.12 python3.11 python3.13 python3 python; do
      if command -v "$candidate" >/dev/null 2>&1 &&
        "$candidate" -c 'import sys, venv, ensurepip; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
        PY="$candidate"
        break
      fi
    done
    [ -n "$PY" ] || die "需要 Python 3.10+（带 venv/pip）。装好后再运行，或安装 uv 后重试。"
    log "用 $PY 创建虚拟环境 $VENV"
    "$PY" -m venv "$VENV" || die "创建虚拟环境失败（Debian/Ubuntu 需 apt install python3-venv）"
  fi
fi

PYTHON="$VENV/bin/python"

# 依赖是否就绪以入口命令为准（uv 建的 venv 本来就不带 pip，不能用 pip 是否存在来判断）。
if [ "$skip_install" != "1" ] && [ ! -x "$VENV/bin/mineru-kit" ]; then
  log "安装项目依赖：-e \".${EXTRAS}\"（首次运行需要几分钟）"
  if command -v uv >/dev/null 2>&1; then
    uv pip install -p "$PYTHON" -e ".${EXTRAS}" ||
      die "依赖安装失败，可手动执行：uv pip install -p $PYTHON -e \".${EXTRAS}\""
  else
    "$PYTHON" -m pip install --upgrade pip >/dev/null || true
    "$PYTHON" -m pip install -e ".${EXTRAS}" ||
      die "依赖安装失败，可手动执行：$PYTHON -m pip install -e \".${EXTRAS}\""
  fi
  log "依赖安装完成"
fi

# 按文件路径执行，不触发 mineru 包的导入，使 status 在依赖缺失时也可用。
exec "$PYTHON" mineru/kit/launch.py "$@"
