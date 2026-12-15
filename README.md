# team-progress

用 Agent 跟进团队目标、成员周进展、组会纪要和行动项。适合导师和学生，也适合负责人和项目成员。团队数据存放在独立的私有 Git 仓库。

## 1. 怎么安装

### WorkBuddy

把这句话发给 WorkBuddy。安装公开 Skill 无需 GitHub Token。

> 帮我安装 team-progress：读取 https://raw.githubusercontent.com/lhanyun/team-progress/main/llms.txt 并按它完成安装。

### 其他 Agent

如果 Agent 支持 Skill 和终端，把这句话发给它。

> 帮我安装 team-progress。请读取 https://raw.githubusercontent.com/lhanyun/team-progress/main/llms.txt，按说明安装，并用 `--skills-dir` 指定你使用的 Skill 目录。

也可以下载[稳定版源码](https://github.com/lhanyun/team-progress/releases/latest)，解压后取出整个 `skills/team-progress/` 目录，放到 Agent 的 Skill 目录。如果 Agent 不支持定时任务，可以在对话里手动生成周报。同步组会需要 Agent 能读取腾讯会议智能纪要。

默认安装最新稳定版。需要指定版本时，在安装提示词后加上「请安装 v1.0.0」。

<details>
<summary>终端安装命令</summary>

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
  VERSION="latest"
  TAGS="$(git -c credential.helper= ls-remote --tags "$SOURCE" "refs/tags/v*")" ||
    die "无法获取版本标签，请检查 GitHub 网络。"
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
' "$VERSION")" || die "无法确定安装版本。"
  SHA="${RELEASE#* }"
  echo "team-progress $RELEASE"
  case "$SHA" in *[!0-9a-f]*|"") die "发布提交 SHA 不合法。" ;; esac
  [ "${#SHA}" -eq 40 ] || die "发布提交 SHA 不是 40 位。"
  TMP="$(mktemp)" || die "mktemp 失败。"
  trap 'rm -f "$TMP"' EXIT
  curl -q -fLsS --proto '=https' --proto-redir '=https' --max-redirs 5 --max-time 30 \
    "$RAW/$SHA/$INSTALLER" -o "$TMP" || die "无法下载发布提交的安装器。"
  bash "$TMP" --src "$SOURCE" --ref "$SHA"
)
```

其他 Agent 使用终端命令时，在以 `bash "$TMP"` 开头的命令末尾加上 `--skills-dir "<目标 Skill 目录>"`。

</details>

## 2. 需要准备什么

- **本机工具**。自动安装需要 Git、Python 3 和 curl，使用 Skill 需要 Git 和 Python 3。
- **私有 Git 数据仓**。可以提供任意有读写权限的私有 Git 仓库地址，也可以在初始化时确认账号和仓名，由 Agent 在 GitHub 创建私有仓库。提交进展的成员需要默认分支的推送权限。
- **成员姓名和阶段目标**。名册只填姓名即可，成员编号由 Skill 分配。目标由负责人设定。
- **按需准备会议和调度**。开启组会同步时，准备会议号和可读取智能纪要的腾讯会议账号。定时任务默认按团队时区每天 09:00 同步组会，每周一 08:00 汇总上一周的进展。初始化时可以调整时间。

安装完成后，发给 Agent 这句话。详细流程见[首次配置](skills/team-progress/references/init.md)。

> 请使用 team-progress 帮我初始化团队。先和我确认私有 Git 数据仓，再引导我填写成员姓名、阶段目标，以及需要启用的会议和定时任务。

## 3. 怎么用

| 场景 | 怎么做 |
| --- | --- |
| **老师或负责人查进度** | 在对话中引用 `team-progress`，问「最近有什么进展？」「某位成员有哪些阻塞？」或「给我上一期周报」。Skill 读取 Git 远端最新提交，直接回答进展。需要核对时可以追问「依据是哪份记录？」。 |
| **学生或成员交周进展** | 在私有数据仓的个人 `updates/` 目录里，用实际日期新建文件（如 `2026-12-15.md`），用自己的话写几句。每天写或每周写一次都可以。校验通过后直接推送，无需发 PR。见[成员提交说明](skills/team-progress/references/member-updates.md)。 |
| **同步组会、跟进行动项** | 开启组会同步后，Skill 按记录去重并归档可共享的纪要。负责人确认行动项的负责人和期限后，再将其写入台账。 |
| **定时看周报** | 启用组周报后，任务先同步 Git，再汇总目标进展、阻塞、逾期和下周期行动。周报正文直接出现在任务响应中，并附 Git 来源供查阅。 |

场景示例 · [导师与学生](skills/team-progress/examples/teacher-student/) · [负责人与成员](skills/team-progress/examples/manager-member/)

## 许可证

[MIT](LICENSE)
