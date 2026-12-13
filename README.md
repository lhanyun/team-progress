# team-progress

跟进团队目标、每周进展、组会纪要和行动项的通用 Agent Skill。

## 一句话安装（WorkBuddy）

向 WorkBuddy 发送下面这句话。公开源码可匿名访问。

> 帮我安装 team-progress：读取 https://raw.githubusercontent.com/lhanyun/team-progress/release/llms.txt 并按它完成安装。

也可以复制以下命令到终端。

```bash
(
  # team-progress 等价 Shell 命令（与 README.md / llms.txt 同步修改）
  set -eu
  SOURCE="https://github.com/lhanyun/team-progress.git"
  RAW="https://raw.githubusercontent.com/lhanyun/team-progress"
  INSTALLER="host-adapters/workbuddy/install.sh"
  die() { printf '安装未完成：%s\n' "$*" >&2; exit 1; }
  for command_name in git python3 curl; do
    command -v "$command_name" >/dev/null || die "缺少 $command_name。"
  done
  export GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=false
  REF="$(git -c credential.helper= ls-remote --exit-code "$SOURCE" refs/heads/release)" ||
    die "无法读取 release 分支，请检查 GitHub 网络或发布状态。"
  SHA="$(printf '%s\n' "$REF" | awk '$2 == "refs/heads/release" {print $1}')"
  case "$SHA" in *[!0-9a-f]*|"") die "发布提交 SHA 不合法。" ;; esac
  [ "${#SHA}" -eq 40 ] || die "发布提交 SHA 不是 40 位。"
  TMP="$(mktemp)" || die "mktemp 失败。"
  trap 'rm -f "$TMP"' EXIT
  curl -q -fLsS --proto '=https' --proto-redir '=https' --max-redirs 5 --max-time 30 \
    "$RAW/$SHA/$INSTALLER" -o "$TMP" || die "无法下载发布提交的安装器。"
  bash "$TMP" --src "$SOURCE" --ref "$SHA"
)
```

安装后按[首次配置](skills/team-progress/references/init.md)设置团队数据仓、名册、目标、会议和调度。名册只需填写姓名，初始化会分配成员编号。

## 使用说明

「团队目标与进展跟进」Skill：成员更新、组会纪要、待办与组周报全部落在**独立的团队私有 Git 数据仓库**；本仓库只存 Skill、模板与示例，不存团队数据与密钥。

```text
skills/team-progress/      核心 Skill（宿主无关，纯标准库）
  SKILL.md                 入口：日常问答与主要流程
  references/              init / data-conventions / member-updates / meeting-sync / weekly-report / host-adapters
  templates/               team.yaml、profile、goals、update、meeting、ledger、weekly 模板
  scripts/                 preflight.py · create_data_repo.py · init_repo.py · first_push.py · check_update.py · render_weekly.py · mcp_call.py · common.py
  examples/                师生（teacher-student）与管理者—成员（manager-member）两套示例
host-adapters/             宿主适配：workbuddy/（install.sh、install.md、mcp.md、tasks.json）
docs/                      porting-guide.md（移植到其他 Agent）· ops-runbook.md（运维与验收）
tests/                     selftest.py（自检套件：`python3 tests/selftest.py`）
llms.txt                   Agent 安装入口（一句话安装读这里）
```

## 许可证

[MIT](LICENSE)
