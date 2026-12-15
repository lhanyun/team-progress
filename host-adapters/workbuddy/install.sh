#!/usr/bin/env bash
# team-progress 一键安装（host-adapters/workbuddy/install.sh）
#
# 用法（默认安装最新稳定标签）：
#   bash install.sh [--ref v1.0.0|完整SHA] [--skills-dir <目录>] [--force]
#
# 可选覆盖：--src <源仓地址>（默认 GitHub lhanyun/team-progress）
#
# Token 边界（R2/W2）：
#   - 源仓 PAT 只经环境变量 TEAM_PROGRESS_GITEE_TOKEN 注入；本脚本与全部子进程的
#     argv 中只有变量名，值经 git 内部管道传递（内联 credential helper）；
#   - 禁用 set -x，不回显命令行/认证头；一切错误输出经 redact() 后打印；
#   - 默认 GitHub 源仓匿名读取；仅显式使用 Gitee HTTPS 源时才提供旧源仓凭据。
#
# 幂等（W3）：安装标记 .team-progress-install 记录实际安装 SHA；再次执行且 SHA 一致
# → 输出「已安装」退出 0；不一致 → 提示版本差异，--force 才覆盖。
# 目标目录已存在但无安装标记 → 默认拒绝（--force 才覆盖）。
# 原子性：临时目录建在目标 skills 目录同一文件系统（<skills>/.team-progress.tmp.$$），
# 校验通过后 mv 原子落位；任一步失败不留下半安装状态。
# 版本口径（M3/AI-14）：稳定标签解析为完整 SHA 后再安装；分支名/短 SHA 一律拒绝
#   （封死绕过 FETCH_HEAD == --ref 断言、装上 main 浮动内容的路径）。
# 目录歧义（M6/AI-14）：未显式指定 --skills-dir/WORKBUDDY_SKILLS_DIR 且 ~/.workbuddy 与
#   <cwd>/.workbuddy 双候选 → 拒绝并列出候选（禁止猜测落点）；恰有一个候选已装过本技能时
#   自动选它走幂等分支（同一句安装提示词重跑不被歧义卡死，R3）。

set -euo pipefail

SRC_DEFAULT="https://github.com/lhanyun/team-progress.git"
SKILL_NAME="team-progress"
MARKER=".team-progress-install"

# ---------------------------------------------------------------------------
# 脱敏（Shell 侧）：Token 值只存在于本进程的环境变量内，替换为 [REDACTED]
# ---------------------------------------------------------------------------

redact() {
  local line token
  token="${TEAM_PROGRESS_GITEE_TOKEN:-}"
  while IFS= read -r line || [ -n "$line" ]; do
    if [ -n "$token" ]; then
      line="${line//"$token"/[REDACTED]}"
    fi
    printf '%s\n' "$line"
  done
}

die() {
  printf '%s\n' "$*" | redact >&2
  exit 1
}

cleanup() {
  [ -n "${TMP_DIR:-}" ] && [ -d "$TMP_DIR" ] && rm -rf "$TMP_DIR" || true
}
TMP_DIR=""
trap cleanup EXIT

# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------

REF="latest"
SKILLS_DIR_ARG=""
SRC="$SRC_DEFAULT"
FORCE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --ref) [ -n "${2:-}" ] || die "--ref 缺值：请提供稳定版本标签或完整 commit SHA"; REF="$2"; shift 2 ;;
    --skills-dir) [ -n "${2:-}" ] || die "--skills-dir 缺值"; SKILLS_DIR_ARG="$2"; shift 2 ;;
    --src) [ -n "${2:-}" ] || die "--src 缺值"; SRC="$2"; shift 2 ;;
    --force) FORCE=1; shift ;;
    --self-test-redact) redact; exit 0 ;;  # 自检钩子（tests/selftest.py）：stdin → 脱敏输出
    -h|--help) sed -n '2,24p' "$0"; exit 0 ;;
    *) die "未知参数: $1（用法见 install.sh --help）" ;;
  esac
done

command -v git >/dev/null 2>&1 || die "git 不可用：请先安装 git ≥ 2.30"
command -v python3 >/dev/null 2>&1 || die "python3 不可用：本 Skill 脚本为纯标准库 Python 3"

if [[ "$REF" != latest && ! "$REF" =~ ^v[0-9]+[.][0-9]+[.][0-9]+$ && ! "$REF" =~ ^[0-9a-f]{40}$ ]]; then
  die "--ref 需要稳定标签 vX.Y.Z 或完整 40 位提交 SHA"
fi

# 源仓账号名（Gitee PAT 的 basic-auth username 必须是令牌属主登录名）：
# 1) TEAM_PROGRESS_GITEE_USER 显式覆盖；2) gitee.com 源仓经 API 解析（Bearer 头从
#    stdin 读入，Token 不进 argv）；3) 其余 https 源仓用 "token"（部分令牌形态接受）。
resolve_gitee_user() {
  local out
  if out=$(printf 'header = "Authorization: Bearer %s"\n' "$TEAM_PROGRESS_GITEE_TOKEN" | \
      curl -K - -fsSL --max-time 20 "https://gitee.com/api/v5/user" 2>/dev/null); then
    printf '%s' "$out" | python3 -c 'import json,sys
try:
    d = json.load(sys.stdin)
    print(d.get("login") or "")
except Exception:
    pass' 2>/dev/null
  fi
  return 0
}

CREDENTIAL_OPTIONS=(-c credential.helper=)
case "$SRC" in
  http://*|https://*) export GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=false ;;
esac
# 旧私有 Gitee 源仓只在显式选择该 HTTPS 目的地时使用其令牌。
case "$SRC" in
  https://gitee.com/*)
    if [ -n "${TEAM_PROGRESS_GITEE_TOKEN:-}" ]; then
      if [ -z "${TEAM_PROGRESS_GITEE_USER:-}" ]; then
        command -v curl >/dev/null 2>&1 || die "curl 不可用；请设置 TEAM_PROGRESS_GITEE_USER 为令牌属主登录名。"
        TEAM_PROGRESS_GITEE_USER="$(resolve_gitee_user)"
        [ -n "$TEAM_PROGRESS_GITEE_USER" ] || die "无法解析令牌属主；请检查 user_info 权限或设置 TEAM_PROGRESS_GITEE_USER。"
      fi
      export TEAM_PROGRESS_GITEE_USER TEAM_PROGRESS_GITEE_TOKEN
      CREDENTIAL_OPTIONS+=(-c 'credential.helper=!f(){ [ "$1" = get ] || exit 0; allowed=0; while IFS= read -r field && [ -n "$field" ]; do if [ "$field" = host=gitee.com ]; then allowed=1; fi; done; if [ "${allowed:-0}" = 1 ]; then printf "username=%s\npassword=%s\n" "$TEAM_PROGRESS_GITEE_USER" "$TEAM_PROGRESS_GITEE_TOKEN"; fi; }; f')
    fi
    ;;
esac

if [[ ! "$REF" =~ ^[0-9a-f]{40}$ ]]; then
  TAGS="$(git "${CREDENTIAL_OPTIONS[@]}" ls-remote --tags "$SRC" "refs/tags/v*" 2> >(redact >&2))" ||
    die "无法获取版本标签"
  RELEASE="$(printf '%s' "$TAGS" | python3 -c '
import re, sys
refs = {}
for line in sys.stdin:
    sha, ref = line.split()
    refs[ref] = sha
stable = {}
for ref in refs:
    match = re.fullmatch(r"refs/tags/v(0|[1-9][0-9]*)[.](0|[1-9][0-9]*)[.](0|[1-9][0-9]*)", ref)
    if match:
        stable[tuple(map(int, match.groups()))] = ref
if not stable:
    sys.exit("没有可用的稳定版本标签")
requested = sys.argv[1]
ref = stable[max(stable)] if requested == "latest" else "refs/tags/" + requested
if ref not in stable.values():
    sys.exit("找不到指定的稳定版本标签")
print(ref.split("/")[-1], refs.get(ref + "^{}", refs[ref]))
' "$REF")" || die "无法确定安装版本。"
  REF="${RELEASE#* }"
  [[ "$REF" =~ ^[0-9a-f]{40}$ ]] || die "发布提交 SHA 不合法。"
  echo "team-progress $RELEASE"
fi

# ---------------------------------------------------------------------------
# skills 目录解析：--skills-dir > WORKBUDDY_SKILLS_DIR > 已知候选路径探测
# ---------------------------------------------------------------------------

resolve_skills_dir() {
  if [ -n "$SKILLS_DIR_ARG" ]; then
    printf '%s' "$SKILLS_DIR_ARG"
    return 0
  fi
  if [ -n "${WORKBUDDY_SKILLS_DIR:-}" ]; then
    printf '%s' "$WORKBUDDY_SKILLS_DIR"
    return 0
  fi
  local candidate found installed
  found=()
  installed=()
  for candidate in "$HOME/.workbuddy/skills" "$PWD/.workbuddy/skills"; do
    if [ -d "$(dirname "$candidate")" ]; then
      # 在家目录执行时，两种探测路径可能指向同一个位置。
      if [ -n "${found[0]:-}" ] && [ "$(dirname "$candidate")" -ef "$(dirname "${found[0]}")" ]; then
        continue
      fi
      found+=("$candidate")
      if [ -e "$candidate/$SKILL_NAME/$MARKER" ] || [ -d "$candidate/$SKILL_NAME" ]; then
        installed+=("$candidate")
      fi
    fi
  done
  if [ ${#found[@]} -eq 1 ]; then
    printf '%s' "${found[0]}"
    return 0
  fi
  if [ ${#found[@]} -eq 0 ]; then
    return 1
  fi
  # M6/AI-14：多候选歧义。R3：恰有一个候选已有本技能安装 → 自动选它走幂等分支
  # （同一句安装提示词重跑不被歧义卡死）；零或多个已有安装 → 拒绝并列出候选，禁止猜测落点。
  if [ ${#installed[@]} -eq 1 ]; then
    printf '%s' "${installed[0]}"
    return 0
  fi
  {
    echo "检测到多个 WorkBuddy skills 目录候选（M6 歧义拒绝，不猜测落点）："
    for candidate in "${found[@]}"; do
      echo "  - $candidate"
    done
    echo "请用 --skills-dir 显式指定其一，或设环境变量 WORKBUDDY_SKILLS_DIR 后重试。"
  } >&2
  return 2
}

RESOLVE_RC=0
SKILLS_DIR="$(resolve_skills_dir)" || RESOLVE_RC=$?
if [ "$RESOLVE_RC" -eq 2 ]; then
  die "WorkBuddy skills 目录多候选歧义：请按上方候选清单用 --skills-dir（或设 WORKBUDDY_SKILLS_DIR）显式指定后重试。"
fi
if [ "$RESOLVE_RC" -ne 0 ]; then
  die "未能定位 WorkBuddy skills 目录：请用 --skills-dir 指定，或在环境变量 WORKBUDDY_SKILLS_DIR 配置（官方口径见 host-adapters/workbuddy/install.md）"
fi
mkdir -p "$SKILLS_DIR" || die "skills 目录不可创建: $SKILLS_DIR"
TARGET="$SKILLS_DIR/$SKILL_NAME"
MARKER_PATH="$TARGET/$MARKER"

marker_sha() {
  [ -f "$MARKER_PATH" ] && sed -n 's/.*"commit": *"\([0-9a-fA-F]*\)".*/\1/p' "$MARKER_PATH" | head -1
}

# ---------------------------------------------------------------------------
# 幂等判定
# ---------------------------------------------------------------------------

if [ -d "$TARGET" ] && [ -f "$MARKER_PATH" ]; then
  INSTALLED_SHA="$(marker_sha)"
  if [ "$INSTALLED_SHA" = "$REF" ]; then
    echo "已安装 @ ${INSTALLED_SHA}（${TARGET}）；重复执行不重复安装。"
    exit 0
  fi
  if [ "$FORCE" -ne 1 ]; then
    die "已安装版本 $INSTALLED_SHA 与目标 $REF 不一致；确认升级请加 --force 覆盖。"
  fi
  echo "版本差异（已装 $INSTALLED_SHA → ${REF}），--force 指定，覆盖安装。"
elif [ -e "$TARGET" ]; then
  if [ "$FORCE" -ne 1 ]; then
    die "目标目录已存在且无安装标记（${TARGET}）：拒绝覆盖；确认覆盖请加 --force。"
  fi
  echo "目标目录存在且 --force 指定，覆盖安装。"
fi

# ---------------------------------------------------------------------------
# 获取技能文件（R2）：git fetch --depth 1 + 内联 credential helper（argv 只有变量名）
# ---------------------------------------------------------------------------

TMP_DIR="$SKILLS_DIR/.team-progress.tmp.$$"
rm -rf "$TMP_DIR"
mkdir -p "$TMP_DIR" || die "临时目录不可创建: $TMP_DIR"

fetch_once() {
  local out
  if out=$(git -C "$TMP_DIR" \
      "${CREDENTIAL_OPTIONS[@]}" \
      fetch --depth 1 origin "$REF" 2>&1); then
    return 0
  fi
  FETCH_ERR="$(printf '%s\n' "$out" | redact)"
  printf '%s\n' "$out" | redact >&2
  return 1
}

git init -q "$TMP_DIR" || die "临时 git 仓库初始化失败（不应发生）"
git -C "$TMP_DIR" remote add origin "$SRC" || die "remote add 失败: $SRC"

FETCH_OK=0
FETCH_ERR=""
for attempt in 1 2 3; do
  if fetch_once; then FETCH_OK=1; break; fi
  if [ "$attempt" -lt 3 ]; then
    echo "fetch 第 $attempt 次失败，重试（≤3 次）" >&2
    sleep $((attempt * 3))
  else
    echo "fetch 已重试 3 次，全部失败" >&2
  fi
done
if [ "$FETCH_OK" -ne 1 ]; then
  # 按错误形态给出修复指引（C2：鉴权失败给 PAT 权限/覆盖变量两条路）
  case "$FETCH_ERR" in
    *[Uu]nauthorized*|*[Uu]sername*|*401*|*403*|*[Aa]uthentication*)
      case "$SRC" in
        https://gitee.com/*) die "无法读取 Gitee 源仓：请检查 TEAM_PROGRESS_GITEE_TOKEN 的读取权限与属主配置。" ;;
        *) die "匿名读取源仓被拒（$SRC @ ${REF}）：请检查源仓地址、公开状态或使用可信本地克隆。" ;;
      esac
      ;;
    *)
      die "获取技能文件失败（源仓 $SRC @ ${REF}）：检查网络与 --ref（超时/不可达按此处理）。"
      ;;
  esac
fi

FETCHED_SHA="$(git -C "$TMP_DIR" rev-parse FETCH_HEAD)" || die "FETCH_HEAD 解析失败"

# 版本校验（W3）：--ref 为完整 40 位 SHA 时断言 FETCH_HEAD 与之一致
if [[ "$REF" =~ ^[0-9a-f]{40}$ ]] && [ "$FETCHED_SHA" != "$REF" ]; then
  die "版本校验失败：FETCH_HEAD=$FETCHED_SHA ≠ --ref=${REF}，中止安装（不留半安装状态）。"
fi

git -C "$TMP_DIR" checkout -q FETCH_HEAD || die "工作区检出失败（不应发生）"

STAGED="$TMP_DIR/skills/$SKILL_NAME"
[ -f "$STAGED/SKILL.md" ] || die "源仓中缺少 skills/$SKILL_NAME/SKILL.md（--ref 指向的提交不含本 Skill）"
[ -f "$STAGED/scripts/preflight.py" ] || die "源仓中缺少 skills/$SKILL_NAME/scripts/preflight.py"
[ -f "$STAGED/scripts/create_data_repo.py" ] || die "源仓中缺少 skills/$SKILL_NAME/scripts/create_data_repo.py"
[ -f "$STAGED/scripts/first_push.py" ] || die "源仓中缺少 skills/$SKILL_NAME/scripts/first_push.py"

# 随技能发布运行文档和宿主任务模板，保证安装后引用的路径在技能根目录内可读。
mkdir -p "$STAGED/host-adapters/workbuddy" || die "无法创建宿主适配目录"
for adapter_file in install.md mcp.md tasks.json; do
  cp "$TMP_DIR/host-adapters/workbuddy/$adapter_file" "$STAGED/host-adapters/workbuddy/" \
    || die "安装包缺少 WorkBuddy 适配文件：${adapter_file}"
done

# ---------------------------------------------------------------------------
# 安装自检：核心脚本 --help 退出码 0（纯标准库可运行）
# ---------------------------------------------------------------------------

for self_check_script in preflight.py create_data_repo.py first_push.py; do
  ( cd "$STAGED/.." && python3 "$SKILL_NAME/scripts/$self_check_script" --help >/dev/null 2>&1 ) \
    || die "安装自检失败：$self_check_script --help 未以 0 退出（python3 环境异常）"
done

# ---------------------------------------------------------------------------
# 安装标记（单行 JSON；记录 source/commit/时间）
# ---------------------------------------------------------------------------

INSTALLED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
printf '{"source": "%s", "commit": "%s", "installed_at": "%s"}\n' \
  "$SRC" "$FETCHED_SHA" "$INSTALLED_AT" > "$STAGED/$MARKER" || die "安装标记写入失败"

# ---------------------------------------------------------------------------
# 原子落位（C1：升级先让位、失败回滚，绝不停留在「旧已删、新未落」状态）
# ---------------------------------------------------------------------------

install_to_target() {
  # 首次安装：目标不存在，直接原子改名
  if [ ! -e "$TARGET" ]; then
    if mv "$STAGED" "$TARGET"; then return 0; fi
    die "原子落位失败（mv 到 ${TARGET}）"
  fi
  # 升级/覆盖：旧版本让位 → 新版本落位 → 清理旧版本；任一步失败回滚
  rm -rf "${TARGET}.old"
  if ! mv "$TARGET" "${TARGET}.old"; then
    die "覆盖失败：旧版本让位失败（$TARGET → ${TARGET}.old），旧版本保持原状。"
  fi
  if ! mv "$STAGED" "$TARGET"; then
    if mv "${TARGET}.old" "$TARGET"; then
      die "落位失败，已回滚到原版本（$TARGET 未变化）。"
    fi
    die "落位失败且回滚失败：原版本备份在 ${TARGET}.old，请手动恢复（mv ${TARGET}.old ${TARGET}）。"
  fi
  rm -rf "${TARGET}.old" || echo "WARN: 旧版本清理失败（${TARGET}.old），可手动删除。" >&2
  return 0
}

install_to_target

echo "team-progress 已安装 @ $FETCHED_SHA"
echo "  位置: $TARGET"
echo "  标记: $TARGET/$MARKER"
echo "自检清单：SKILL.md 就位 ✓；preflight.py / create_data_repo.py / first_push.py --help 退出码 0 ✓"
echo "后续：在技能面板确认 $SKILL_NAME 已启用（新会话生效），按 host-adapters/workbuddy/install.md 配置凭证后运行 preflight。"
