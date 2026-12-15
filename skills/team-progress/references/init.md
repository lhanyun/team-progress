# 阶段一：安装、前置校验与初始化（init）

## §0 首启第一步：选择数据仓库（三级阶梯）

数据仓库 = 团队私有 Git 仓库，支持**任意可读写 Git 远端**（GitHub、Gitee 及其他）。首次使用先选仓，再进入初始化：

1. **阶梯①（提供远端）**：负责人提供已有 Git URL（HTTPS）→ 直接使用该远端。已有仓库、默认分支与已有数据全部复用，不做二次初始化覆盖（`init_repo.py` 只补缺失项）。
2. **阶梯②（默认路径：GitHub 私有仓）**：未提供远端时，默认引导用现有 GitHub 身份创建私有空仓（两阶段确认，见下）。
3. **阶梯③（网页手动建仓）**：建仓无权限（`forbidden` / `no_auth`）或负责人选择网页操作时，**优先直接提供已有可写远端（阶梯①）**；或在托管方网页手动创建私有空仓（**不**初始化 README/.gitignore，保持空仓）后，把克隆地址交回阶梯①。

**阶梯② 两阶段确认**（`scripts/create_data_repo.py`，防误账号/误建仓）：

```bash
# 阶段一（只查不建）：显示实际登录名、repo_url、名称是否已存在（exit 0；401 → exit 12；服务端错误 → exit 1）
python3 scripts/create_data_repo.py --check --name team-progress-data

# 阶段二（负责人确认账号与仓名后）：复核登录名一致才创建私有空仓
python3 scripts/create_data_repo.py --create --name team-progress-data --expect-login <阶段一显示的登录名>
```

- 退出码：`0` = created；`10` = exists（同名仓已存在且 `push --dry-run` 写探针通过，可复用）；`11` = forbidden（无建仓权限 → 提供已有远端【阶梯①】或阶梯③网页建仓）；`12` = no_auth（凭证问题 → 检查 Token）；`1` = 其他（网络失败、名称被拒、同名仓不可写等，均给出指引）。`--json` 输出 `status` 与明细。
- 建仓前**必须**与负责人确认账号与目标仓名；`--expect-login` 与实际登录名不符 → 拒绝且不发起 POST。
- 权限判定不做 POST 前预判，按响应映射；403/404 → 提供已有远端（阶梯①）或降级阶梯③（**未创建任何仓库**，可用同账号只读 PAT 精确请求 `GET /repos/<login>/<name>`（404 = 未创建）复核）。
- `--check` 存在性按状态映射：200 = 已存在；404 = 不存在；401 = no_auth；其余（403/500…）= error（存在性未知，不视为不存在）。
- Token：环境变量 `TEAM_PROGRESS_GITHUB_TOKEN` 显式提供时优先；否则 `git credential fill`（protocol=https, host=github.com）。令牌值取得后立即注册脱敏，绝不进入输出。
- 建仓之后的读写检测、初始化、汇总和提交审计走通用 Git；分支保护指引可按宿主降级（references/host-adapters.md）。

## 首次配置引导（克隆后确认）

新数据仓在克隆后开始配置。为已有数据仓更新设置、名册或目标前，先取回远端默认分支。和负责人确认四项：

1. **成员名册**：只需姓名，例如 `members: [张三, 李四]`。新成员按姓名建目录，编号由初始化自动分配。同名请补充区分信息。已有记录保留 `member_id` 和 `folder`，缺少 `folder` 时沿用编号目录。数据仓推送权限由 Git 托管方配置。
2. **成员目标**：负责人维护 `members/<成员目录>/goals.md` 中的目标、期限和验收标准。
3. **会议号**：优先填写 `integrations.tencent_meeting.meeting_number`（有引号的会议号）；需要关联每场号码会变化的系列会议时，留空并使用 `selector` 填主题关键词或系列会议 ID。
4. **定时周期**：确认团队时区（默认 `Asia/Shanghai`）、周更新节奏、成员截止时间、组会和周报 cron。默认周一生成上一完整周期的周报；若安排在当周截止后出当期周报，设 `team.cadence.weekly_report_period: current`。

团队名称、角色称呼、档案维度可沿用模板，也可按需调整。数据仓地址在选仓时已确定；负责人维护目标时无需把自己登记为进度成员。密钥通过宿主凭证配置注入。

## 首次 Git 引导（AC-6）

首次运行时按以下步骤逐步引导负责人（每步都向负责人确认后再进入下一步）：

1. **选仓（§0）**：三级阶梯确定数据仓库。
2. **克隆地址与凭证**：复制 **HTTPS** 克隆地址；PAT / 部署密钥经宿主凭证库或 git credential helper 注入运行环境（令牌值不入聊天、命令行、Git 与日志）。
3. **前置校验（preflight）**：`data.read` / `data.write` 双 **OK**（写探针为 `push --dry-run`，不产生实际引用；403 = GAP）；`data.branch` 显示默认分支状态（`empty | branch | unknown`；`unknown` = 悬空 HEAD → GAP，先在托管方把 HEAD 指回分支再继续；负责人可用 `--default-branch` 显式确认默认分支，分支存在于远端引用时降级 WARN 允许继续）。
4. **克隆**：`git clone <url>`。空仓克隆提示 "You appear to have cloned an empty repository" 属正常。
5. **提交身份**：确认/设置负责人的 git 提交身份（`git config user.name / user.email`，或首推时 `--author` 提供）。
6. **配置与初始化**：按上节完成 team.yaml 确认 → `init_repo.py` 只补缺失项（已有数据一律保留）。
7. **首推（first_push.py）**：先探测后提交——空仓推**宿主通告分支**（不强制 main）并验证 symref；已有仓校验当前分支 = 默认分支后推送。
8. **重跑验证**：再次 `init_repo.py` → 对账清单 `created=0`、已有数据全部 `kept`（幂等断言，见下节）；`render_weekly.py --scheduled --dry-run` 核对周报正文与来源。
9. **绑定日常问答**：首次推送后运行 `python3 <Skill 根目录>/scripts/query.py bind --repo '<本地克隆的绝对路径>'`，验证 `query.py recent` 能刷新 `origin` 的默认分支并返回对应提交。只有本地仓的测试可用 `query.py recent --local`。已有团队可直接绑定现有克隆。

## 前置校验

运行（数据仓库为必检，源码仓库分开报告；读/写分别成项）：

```bash
python3 scripts/preflight.py \
  --data-repo <数据仓库地址> \
  --source-repo <源码仓库地址，可选> \
  --mcp-config <宿主适配层生成的 MCP 探针配置> \
  --probe schedule=<宿主调度探针结果文件> \
  --probe branch-protection=<分支保护探针结果文件> \
  [--default-branch <负责人显式确认的默认分支>]
```

分级输出 OK / GAP / WARN（含修复方式），任一 GAP 时**不得开始初始化**：

| 项 | 探测方法 | 说明 |
|---|---|---|
| `data.read` / `data.write` | `git ls-remote` / `push --dry-run` 探针分支（不产生实际引用，403 即 GAP） | 读通不等于写通，分别成项 |
| `data.branch` | `git ls-remote <url>`（全部引用）+ `git ls-remote --symref <url> HEAD` 两路探测 | 三分支：`empty`（空仓，首推通告分支）/ `branch`（默认分支名，复用）/ `unknown`（悬空 HEAD → **GAP**：在托管方把 HEAD 指回分支；修复后丢弃本地克隆重新 clone。负责人 `--default-branch <分支>` 显式确认且该分支存在于远端引用时 → **WARN** 允许继续，first_push 同参数按 WARN 语义处理） |
| `source.read` / `source.write` | 同上 | 源码仓库写失败仅 WARN（维护 Skill 才需要写） |
| `mcp.tools` | MCP stdio：initialize + tools/list | 身份可用性 |
| `mcp.minutes` | 调用一次发现工具 `get_user_ended_meetings`（时间窗参数由宿主适配层按团队时区生成，`records_arguments`） | 可区分 `permission_error`（无权限）与列表为空（OK；纪要未生成属下游状态） |
| `schedule` | 宿主适配层能力探针结果 | 手动宿主 → WARN + 输出可导入/粘贴的任务配置并标记「未启用」 |
| `branch.protection` | 宿主适配层探针结果（如 `gh api .../branches/<默认分支>/protection`） | 未启用 → WARN（默认分支应允许普通推送，同时保护分支免于误删和强制改写） |

## 幂等初始化

数据仓库本地工作区内运行：

```bash
python3 scripts/init_repo.py --repo <数据仓库本地路径> \
  [--default-branch <默认分支>] \
  --task-status meeting_sync=registered --task-status weekly_report=registered
```

（任务状态取值 `registered | pending_manual | unsupported`，由宿主适配层注册结果决定；未传则保留已有值。）

规则（存在即跳过，只补缺失）：

- `team.yaml`、`members/<成员目录>/{profile.md,goals.md,updates/README.md}`、`meetings/`、`actions/ledger.md`、`weekly/`、两个 `_state.json`：缺失才创建，**模板绝不覆盖用户数据**。提交 README 后，成员首次克隆就能看到 `updates/` 及填写说明。
- 名册变更后重跑，更新自动生成的 `members/README.md` 姓名索引并为新成员补目录。已有自定义说明保留。直接追加姓名即可，改显示名时编辑该成员记录的 `name`，保留已分配编号。已有成员数据一律保留。
- `state.initialized_at` 仅首次写入；任务以任务名为准去重，不重复注册。
- `--default-branch` 优先级：显式参数 > 探测值（`origin/HEAD`）> 通用「默认分支」文案；仅用于输出指引文案，不改变仓库内容。
- 任何一步失败修复后重跑继续，不产生重复目录/数据/任务。

**幂等断言（反例，AC-1）**：完成首次初始化、成员填写 profile、台账确认一条 A-001、注册两个任务后，再次运行 `init_repo.py`：profile.md 内容哈希不变、A-001 编号与内容不变、任务数量不变、无模板覆盖 diff（对账清单全部 `kept`，`created=0`）。

## 首次提交与推送（first_push.py）

初始化后由负责人运行（先探测后提交，策略 B；默认分支口径见 data-conventions.md §推送协议）：

```bash
python3 scripts/first_push.py --repo <数据仓库本地路径> \
  [--default-branch <默认分支>] [--author "姓名 <邮箱>"] [--include <额外路径>] [--json]
```

- **顺序**：① 两路探测远端 `branch_state`；`unknown`（悬空 HEAD）→ 非零退出，不提交不推送（在托管方修复后丢弃本地克隆重新 clone）。② 本地校验：空仓 → 首推分支 B0 = 宿主通告分支（探测不到时用本地分支；两者都有且不一致 → 停止，用 `--default-branch` 显式确认）；已有仓 → 当前分支必须等于默认分支（否则非零退出，不产生新提交——防平行分支）。③ 提交白名单 = 契约路径（`team.yaml`、`members/`、`meetings/`、`actions/`、`weekly/`、两个 `_state.json`），契约外变更/未跟踪文件列出并拒绝（`--include` 显式放行）；无变更跳过提交（空仓无变更 → 明确报错）；缺提交身份 → 明确报错（`--author` 或 `git config` 提供）。④ 推送：空仓 `push -u origin B0` 后验证 `ls-remote --symref` 返回 `refs/heads/B0 HEAD`（未返回 → 非零退出并阻断后续步骤；B0 来自 `--default-branch` 显式确认时降级 WARN：退出码 0、`symref_verified=false`）；已有仓直接 `push`。
- **失败分类**：non-fast-forward → `git pull --rebase` 有界重试 ≤3（冲突时 `rebase --abort` 恢复，交负责人解决）；protected / 403 / 远端拒绝 → 停止并给指引（不重试）。
- `--default-branch`：远端不通告 symref（`empty` / `unknown`）时由负责人显式确认默认分支后继续（与远端通告冲突时拒绝）；推送后 symref 仍未验证 → WARN 语义：退出码 0、`symref_verified=false`，提示在托管方把 HEAD 指回分支（不阻断后续步骤）。**未**显式确认分支的空仓首推 symref 验证失败仍非零退出阻断（防悬空 HEAD）。
- `--json` 输出 `{branch_state, default_branch, pushed_branch, commit, symref_verified}`；退出码 0 成功 / 1 失败。

## 调度任务

- 宿主支持定时任务：按 host-adapters/<宿主>/tasks 配置注册，根据 team.yaml 的团队时区和 cadence 覆盖模板 cron；`team.yaml state.tasks` = `registered`。
- 仅手动入口：输出可导入/粘贴的任务配置（host-adapters/workbuddy/tasks.json），`state.tasks` = `pending_manual`，且必须如实标记「未启用」。
- 不支持调度：`state.tasks` = `unsupported`（同样如实标记）。

## P2 扩展

已落地（原 P2 建仓）：GitHub 默认路径建仓（`create_data_repo.py` 两阶段确认 + 权限降级阶梯）。仍为 P2：其他托管方建仓 API（Gitee / 自建 Git 服务）、网页表单引导建仓；就位后在此补实现与验收。

## 数据仓默认分支配置

团队成员应能普通推送到远端默认分支，强制推送和删除默认分支应禁用。成员在推送前校验本期更新。周报从 Git 提交复核异常，详见 [成员更新](member-updates.md) 和 [周报审计](weekly-report.md)。
