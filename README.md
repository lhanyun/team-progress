# team-progress

老师布置阶段目标，学员用几句话记录进展。学员可以查自己的待办，了解同伴的进度。组会前，老师可以直接问「这周谁需要帮忙？」

团队共用一个**私有 Git 数据仓库**。每个人在自己的 Agent 中使用 `team-progress`，能看到的内容取决于仓库访问权限。

```mermaid
flowchart LR
    A["负责人<br/>登记成员、设定目标"] --> D[("团队私有仓库")]
    B["学员<br/>按日期提交进展"] --> D
    C["组会同步<br/>归档纪要"] --> D
    C --> F["负责人<br/>确认行动项"]
    F --> D
    D --> G["成员随时查询<br/>个人进展、团队动态、待办"]
    D --> H["负责人查看周报<br/>目标进展、阻塞、下周行动"]
    style D fill:#dbeafe,stroke:#2563eb,color:#172554
    style G fill:#dcfce7,stroke:#16a34a,color:#14532d
    style H fill:#dcfce7,stroke:#16a34a,color:#14532d
```

## 安装

每位使用 Agent 的团队成员在自己的设备上安装一次。安装器会检查 Git、Python 3 和 curl，默认安装最新稳定版，下载 Skill 无需 GitHub Token。

**WorkBuddy** · 复制下面这句话发送给 WorkBuddy。

```text
帮我安装 team-progress：读取 https://raw.githubusercontent.com/lhanyun/team-progress/main/llms.txt 并按它完成安装。
```

**其他 Agent** · 支持加载 Skill 和执行终端命令时，发送下面这句话。

```text
帮我安装 team-progress。请读取 https://raw.githubusercontent.com/lhanyun/team-progress/main/llms.txt，按说明安装，用 --skills-dir 指定你自己的技能目录。
```

安装完成后，在对话里选中或引用 `team-progress`，再发送下面的提示词。示例中的姓名、目标和日期都可以替换。

## 第一次使用

### 负责人创建团队

准备好成员姓名和每个人的阶段目标。已有私有 Git 仓库就提供 HTTPS 地址，支持 GitHub、Gitee 或其他可读写的 Git 服务。没有仓库时，可以让 Agent 用你的 GitHub 账号建一个。

```text
帮我初始化团队。先问我是否已有私有数据仓库，如需新建，请先让我确认 GitHub 账号和仓名。
学员有小林和小周。小林负责完成第一轮实验并提交结果表，小周负责整理样本并交付清单。
请逐项和我确认目标期限、组会安排和周报时间。完成后告诉我仓库地址、每个人的进度目录，以及哪些定时任务已启用。
```

初始化后，负责人在仓库的成员管理页面邀请学员，给提交进展的人开通默认分支的推送权限，再把**数据仓库地址**发给大家。成员编号和个人目录会自动生成。

### 学员加入已有团队

向负责人拿到数据仓库地址，接受仓库邀请。把下面的姓名换成自己在名册里的名字。第一次连接时使用自己的 Git 账号授权。

```text
我是小林，加入已有团队。请问我数据仓库地址。如果本机已有副本就复用，否则克隆到本机。
把它绑定为 team-progress 的默认数据仓，帮我找到个人进度目录并列出我的阶段目标。
```

只查进度的成员可以用只读权限连接。团队的组会同步和周报任务由负责人统一设置。

## 学员怎么上传进度

**直接告诉 Agent**，把当天做了什么、卡在哪里、准备怎么做写成几句话。

```text
我是小林，帮我提交今天的进展。第一轮实验已完成 8 组，还缺 2 组样本，等小周补齐后就能完成结果表。
请先同步团队仓库，只更新我的进度文件，校验通过后直接推送，并告诉我是否成功。
```

**也可以自己写文件。** 假设小林的个人目录是 `member-001`，12 月 15 日的进展可以这样放。

```text
members/
└── member-001/
    ├── goals.md              负责人维护阶段目标
    └── updates/
        ├── 2026-12-15.md     小林记录实验进度
        └── 2026-12-17.md     小林补充最新结果
```

1. 在本地数据仓先拉取最新内容，打开自己的 `updates/` 目录。
2. 按实际日期新建 `YYYY-MM-DD.md`，用自己的话写正文。每天写或每周写一次都可以，同一天补充就修改原文件。目标编号和固定章节都可以省略。
3. 保存后让 Agent 执行下面这一步。推送成功后，其他人下次查询就能看到，无需发起 PR 或等到周报生成。

```text
我已经写好今天的进度文件。请只提交我个人 updates 目录里的这次更新，
运行成员提交校验，通过后推送到团队仓库。
```

## 成员怎么查进度

选中 `team-progress` 后直接提问。查个人记录时带上名册里的姓名，查某一周时给出那周任意一天的日期。

| 想了解什么 | 可以直接这样问 |
| --- | --- |
| 自己交了什么 | 我是小林，帮我回顾本周提交的进展，还有哪些事没做完？ |
| 同伴进度 | 小周最近更新了什么？样本清单准备好了吗？ |
| 整组动态 | 最近大家有哪些新进展？按人各说一句。 |
| 自己的待办 | 小林有哪些已确认但还没完成的行动项？按截止日期排序。 |
| 历史记录 | 2026 年 12 月 15 日那一周，小林提交了哪些进展？ |
| 核对依据 | 刚才说还缺两组样本，依据是哪天的哪份记录？ |

查询会先读取远端最新提交。只保存在个人电脑上的草稿，在推送后才会出现在团队查询里。

## 负责人怎么跟进团队

### 组会前查进度

```text
请预览本周组周报，按名册逐人对照目标和进展。先列需要我协调的问题，再列已完成的工作。
单独列出还没提交更新的成员。只在对话里回复，不保存周报。
```

如果小林提交了上面的实验记录，小周还没提交更新，回答可能是这样。

> **需要协调** · 小林还缺 2 组样本，请和小周确认交付时间。
>
> **本周进展** · 小林已完成 8 组实验，结果表待样本补齐后完成。暂未收到小周的本周更新。

### 组会后确认行动项

使用腾讯会议时，提供会议号，开启云录制和智能纪要，并确认 Agent 有读取权限。WorkBuddy 可使用已授权的腾讯会议连接器或已登录的 `tmeet`。会议号经常变化时，可以用系列会议 ID 或主题关键词匹配。

```text
同步最近一次组会，归档可共享的纪要，列出决议、待确认问题和行动项草稿，等我确认后再登记行动项。
```

核对草稿后，明确由谁负责、什么时候完成。重复同步同一份录制时会跳过已有归档。

```text
确认第 1 条「补齐两组样本」，由小周负责，本周五前完成，状态为待办。其他草稿暂时保留。
```

### 每周查看汇总

启用定时任务后，默认按团队时区每天 09:00 同步组会，每周一 08:00 汇总上一周周一至周日的所有更新。周报直接发在任务响应里，末尾列出可查阅的 Git 文件。

| 场景 | 发给 Agent 的话 |
| --- | --- |
| 查看已有周报 | 给我上一期组周报，重点列出逾期目标和下周行动项。 |
| 周中临时汇报 | 先同步团队仓库，汇总本周截至今天的进展，直接在对话里回复，跳过保存和推送。 |
| 调整定时任务 | 把周报改为每周五 18:00 汇总当周。同步更新团队配置和现有任务，告诉我下次执行时间。 |
| 调整目标 | 把小林的下一阶段目标设为完成第二轮实验，验收材料是对比表。先和我确认期限，再保存并推送。 |

如果 Agent 不支持定时任务，负责人可以随时用上面的提示词手动汇总。

---

需要指定版本时，在安装提示词末尾加上「请安装 v1.0.0」。习惯使用终端的用户也可以展开下面的命令。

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

许可证 · MIT
