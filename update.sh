#!/bin/sh
# MinerU 更新入口（Linux / macOS）：拉取本 checkout 当前分支的远端更新 → 更新依赖 → 自动重启服务。
#
#   ./update.sh                  # 在跑：停掉旧服务，用新代码与新依赖按原样重启；没在跑：只更新，不启动
#   ./update.sh install          # 只更新代码与依赖，不碰服务
#   ./update.sh api|webui|…      # 更新后用这个 mode 启动（没在跑也会启动）
#
# 重启用 `setup.sh restart`：停启与 mode 反推都只有一份实现（mineru/kit/launch.py），
# 这里不自己猜要重启哪一组服务。upstream（opendatalab/MinerU）只读，同步上游请按
# fork-remote.md 手动 merge，不在这里代劳。
set -eu

cd "$(dirname "$0")" || exit 1

log() { echo "[update] $*"; }
die() { echo "[update] $*" >&2; exit 1; }

[ -d .git ] || die "这里不是 git checkout（缺少 .git），只能手动更新后重跑 ./setup.sh。"

# 第一个参数若是 mode，就是本次重启目标；其余参数交给 setup.sh。
ACTION="auto"
case "${1:-}" in
  install)
    ACTION="install"
    shift
    ;;
  api | webui | vlm | router | all | restart)
    ACTION="$1"
    shift
    ;;
esac

# 在跑的服务用启动器的归属判定来问（launch.py modes：退出码 0 有 / 1 没有 / 2 读不到）。
# 这一步在 git merge 之前：旧服务还在跑时重装 editable 包，会让 import 落在半新半旧的树上。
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
fi
[ -n "$PYTHON" ] || die "需要 Python 3.10+ 才能识别在跑的服务（launcher 只用标准库）。"

if [ "$ACTION" = "auto" ]; then
  set +e
  "$PYTHON" mineru/kit/launch.py modes >/dev/null
  RC=$?
  set -e
  case "$RC" in
    0) ACTION="restart" ;;
    1) ACTION="install" ;;
    *) die "无法识别在跑的服务；先 ./setup.sh status 确认，再手动 ./stop.sh + ./setup.sh。" ;;
  esac
fi

BRANCH="$(git symbolic-ref --short HEAD 2>/dev/null)" || die "HEAD 不在分支上（detached）；先切回分支再更新。"
REMOTE="$(git config --get "branch.${BRANCH}.remote" 2>/dev/null)" || REMOTE=""
if [ -z "$REMOTE" ]; then
  REMOTE="origin"
  log "分支 ${BRANCH} 没有配置远端，按默认用 ${REMOTE}。"
fi

log "从 ${REMOTE}/${BRANCH} 拉取更新（ff-only，不动本地提交）"
git fetch "$REMOTE" "$BRANCH" || die "git fetch ${REMOTE} ${BRANCH} 失败；检查网络与远端配置。"
BEHIND="$(git rev-list --count "HEAD..${REMOTE}/${BRANCH}")"
if [ "$BEHIND" = "0" ]; then
  log "${BRANCH} 已是最新（${REMOTE}/${BRANCH} 没有新提交）。"
else
  # ff 会把未提交的本地改动烘进本次更新，而本脚本既不提交也不回滚；带冲突风险时报错退出，
  # 比默默合起来安全，也不会让服务跑在一份没人审阅过的树上。未跟踪文件不算：editable
  # 安装的 *.egg-info 与本地产物本来就在根目录，不能拿它们卡住更新。
  git --no-optional-locks diff --quiet || die "工作区有未提交改动；先提交或 stash 再更新。"
  git --no-optional-locks diff --cached --quiet || die "暂存区有未提交改动；先提交或 unstage 再更新。"
  git merge --ff-only "${REMOTE}/${BRANCH}" ||
    die "${BRANCH} 与 ${REMOTE}/${BRANCH} 已分叉，无法 ff-only；请手动 rebase/merge 后再跑 ./update.sh。"
  log "已前进 ${BEHIND} 个提交。"
fi

# 代码落定之后才装依赖：新代码配旧依赖是白装。entry point 过期时 setup.sh 会重新 editable 安装，
# pyproject 没变时这一步几乎无操作。
if [ "$ACTION" = "install" ]; then
  log "更新代码与依赖：./setup.sh install"
  exec ./setup.sh install "$@"
fi

log "重启服务（含依赖重装）：./setup.sh ${ACTION} $*"
exec ./setup.sh "$ACTION" "$@"
