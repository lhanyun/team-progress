# 数据仓库契约（data-conventions）

数据仓库 = 团队私有 Git 仓库。Skill 源码仓库不存团队数据。

## 目录结构

```text
<data-repo>/
├── team.yaml                  # 团队配置（见 templates/team.yaml）
├── members/
│   └── <member_id>/           # member_id 稳定，登记于 team.yaml 名册
│       ├── profile.md         # 按配置的信息维度组织
│       ├── goals.md           # 阶段目标 G-<member_id>-NN
│       └── updates/
│           ├── README.md         # 初始化生成的填写说明
│           └── <期起始日>.md     # 本期更新；同期沿用同一文件
├── meetings/
│   ├── _state.json            # 会议同步运行状态（机器可读，非成员内容）
│   └── <会议记录ID>.md        # 智能纪要归档 + 决议/待确认/行动项草稿
├── actions/
│   └── ledger.md              # 待办台账 A-NNN
└── weekly/
    ├── _state.json            # 周报运行状态（按周期保存基线）
    └── <期起始日>.md          # 组周报
```

四个内容目录（`members/`、`meetings/`、`actions/`、`weekly/`）与两个状态文件（`meetings/_state.json`、`weekly/_state.json`）的写入者：

| 路径 | 唯一写入者 |
|---|---|
| `members/<id>/profile.md`、`goals.md` | 成员本人维护档案，负责人维护目标 |
| `members/<id>/updates/README.md` | 初始化生成，负责人维护说明 |
| `members/<id>/updates/<期起始日>.md` | 成员本人按期填写，校验本地提交后直接推送 |
| `meetings/<记录ID>.md`、`meetings/_state.json` | 组会同步任务 |
| `actions/ledger.md` | 负责人（行动项确认流程） |
| `weekly/_state.json` | 组周报任务，记录成功响应的源提交和基线 |
| `weekly/<期>.md` | 手动导出周报时生成 |
| `team.yaml` | 负责人（state 段由 scripts/init_repo.py 维护） |

## 稳定 ID 与去重键

- `member_id`：初始化从姓名生成后写入名册。改显示名或调整顺序保留编号；新增成员使用新编号。
- 目标 `G-<member_id>-NN`：成员内递增，不复用；状态 `active | at_risk | done | closed`（`done` = 验收标准达成，`closed` = 放弃/关闭，仅负责人操作；周报进展计算依据 = 本期 update 关联内容，目标状态仅作汇总展示）。
- 行动项 `A-NNN`：确认入账时分配。**匹配键 = 来源会议记录ID + 会议内事项序号**；重复确认命中该键则沿用原 `A-NNN` 更新，未命中才分配新 ID。台账 `来源` 列格式 `<会议记录ID>#<事项序号>`，非会议来源留空。
- 会议文件以腾讯会议记录 ID 命名，天然按记录去重；`_state.json` 的 `last_attempt`/`retry_count` 变化不参与去重判定。
- 调度任务以任务名去重（`team-progress-meeting-sync`、`team-progress-weekly-report`），重复运行不重复注册。

## 命名与路径边界

所有仓库内路径拼接必须经过 `scripts/common.py` 的 `safe_path()`（拒绝 `..`、绝对路径、反斜杠、控制字符）。成员内容写入前逐项校验：

| 项 | 规则 | 失败处置 |
|---|---|---|
| `member_id` | `^[a-z0-9][a-z0-9-]{0,31}$`，且不得为保留名（`team`、`members`、`meetings`、`actions`、`weekly`、`_state`） | init 拒绝；保留名冲突即拒绝改名 |
| 会议记录 ID | `^[0-9]+$` | 不归档，写 `meetings/_state.json` 该记录 `status=validation_error` |
| 日期 | `^\d{4}-\d{2}-\d{2}$` 且为真实日历日 | 拒绝写入 |

**更新文件命名口径（统一工单与实现）**：文件名 = 报告日期所属更新期的期起始日。`period_start(报告日期)` 按 `team.yaml.timezone` 与 `cadence.update` 计算（weekly 以周一为周期起点）。成员提交属于当前更新期时，文件名必须是 `period_start(今日)`。

## 更新文件格式

头部 YAML + 四个章节（模板见 templates/update.md）：

```markdown
---
goals:
  - G-alice-01
---
## 进展
- …（必填非空）
## 产出
- …（可空）
## 阻塞
- …（可空）
## 下一步
- …（必填非空）
```

## 状态文件

`meetings/_state.json`：

```json
{
  "last_sync": "RFC3339",
  "window": {"start": "RFC3339", "end": "RFC3339"},
  "truncated_window": null,
  "records": {
    "<会议记录ID>": {
      "status": "synced | pending_minutes | permission_error | connection_error | validation_error",
      "reason_redacted": "脱敏原因",
      "first_seen": "RFC3339",
      "last_attempt": "RFC3339",
      "retry_count": 0,
      "source_commit": "<sha>"
    }
  }
}
```

全局水位（R1）：`last_sync` = 上次成功同步完成时刻（ISO 带时区）；`window` = 本轮实际查询窗口 `{start, end}`（首轮 `now−7 天`；增量 `max(last_sync−7 天, now−31 天)`；长中断按 31 天分片回溯，起始不早于 1 年前）。触及 1 年下限仍未覆盖目标起点时 `truncated_window` 记诊断（非 null），并停止向更早回溯。窗口计算与分页规则见 meeting-sync.md §1；每轮同步把去重结果（新增归档数、跳过数）随 `last_sync`/`window` 一并写入。

`weekly/_state.json`（按周期保存基线，M1/M6）：

```json
{
  "periods": {
    "<期起始日>": {
      "period_start": "2026-11-23",
      "baseline_commit": "<sha 或 null>",
      "last_source_commit": "<sha 或 null>",
      "last_attempt": "RFC3339",
      "last_error": null,
      "output": "response",
      "last_success": {"generated_at": "RFC3339"}
    }
  }
}
```

`_state.json` 冲突时按**键级合并**：映射递归合并，标量以远端为准；`first_seen` 与 `period_start` 取更早值、`retry_count` 取更大值（`common.merge_state_maps`）。首期 `baseline_commit` 为 `null`（仓库起点）。

## 推送协议（组会同步与组周报共用）

### 默认分支（唯一口径）

数据仓库支持任意可读写 Git 远端（GitHub、Gitee 等），默认分支**以远端为准**：仓库内一切命令示例统一 `origin/<默认分支>`，不假定 `main`。

- **两路探测**：`git ls-remote <url>`（全部引用）+ `git ls-remote --symref <url> HEAD`。
- **`branch_state` 三分支**（严格口径）：
  - `empty`：refs=0（unborn symref 有 `ref:` 行无 sha 时 `default_branch` = 通告名）→ 首推宿主通告分支（`first_push.py`，策略 B，不强制 main）；
  - `branch`：refs>0 且 symref+sha → `default_branch` = 分支名，直接复用（默认分支非 main 的已有仓不产生平行 main）；
  - `unknown`：refs>0 但无有效 symref（悬空 HEAD）→ **禁止初始化与推送**（preflight `data.branch` 为 GAP、`first_push.py` 非零退出）：再克隆得到空工作区、init 会重复脚手架；请在托管方把 HEAD 指回已有分支，修复后丢弃本地克隆重新 clone。负责人显式确认的降级出口：`preflight.py --default-branch <分支>`（分支须存在于远端引用）→ `data.branch` 降为 WARN、`first_push.py --default-branch` 同参数按 WARN 语义继续（推送后 `symref_verified=false`，仍需在托管方修复 HEAD）。
- **运行期读值优先级**（不得静默回退到本地当前分支）：`git remote set-head origin -a` 成功 → `git symbolic-ref --short refs/remotes/origin/HEAD`；失败 → 用 `ls-remote --symref` 已验证的分支名；再无 → 显式指定（`preflight.py --default-branch` / `init_repo.py --default-branch` / `first_push.py --default-branch`，用于不通告 symref 的托管方，由负责人确认）。
- 示例：成员推送前校验 `--base origin/<默认分支>`；周报运行前取回 `origin/<默认分支>`（`git pull --rebase`）。

1. **先同步再读业务输入**。成员编辑进度前，负责人改名册、目标或确认行动项前，组会读取选择器、水位和归档前，周报确定周期及基线前，都先取回远端默认分支。组周报的 `--scheduled` 自动取回并快进；其余写入流程由宿主准备好默认分支并执行 `git pull --rebase`。成功后读取、写入、提交并推送。日常问答只做远端快照读取。
2. push 被拒 → 重新 `git pull --rebase`，有界重试 ≤ 3 次（指数退避）；仍失败则保留本地提交并写诊断状态，等待下次运行。
3. 冲突按文件所有权处置：组会同步只写 `meetings/`，定时周报只写 `weekly/_state.json`，确认流程只写 `actions/`；`_state.json` 冲突做键级合并（上节）；其余目录冲突（不应发生）→ 中止并写诊断状态。
4. **禁止 force push。**
