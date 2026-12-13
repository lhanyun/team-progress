# 阶段三 b：组周报（weekly-report）

定时任务（默认 `0 8 * * * 1`，团队时区）或手动触发，运行 `scripts/render_weekly.py`。

## 运行前

按 data-conventions.md §推送协议 先取回 `origin/<默认分支>`（`git pull --rebase`；默认分支以远端为准，不假定 main）。工作区内容路径必须干净。

## 源 commit 与基线（M6 / M1）

- **`C_t` = 所选分支（`--source-ref`，默认 HEAD）的第一父链上最近一次触及「内容路径」的提交**。
  内容路径 = `team.yaml`、`members/**`、`actions/**`、`meetings/**`；其中 `meetings/_state.json` 与 `weekly/_state.json` 是状态文件，**按文件精确排除**，不得按目录前缀算作内容提交；`weekly/` 与状态文件自身的提交不参与版本判定。
- **按周期保存基线**（`weekly/_state.json periods[<期起始日>]`）：
  - 同周期重跑：复用该周期 `baseline_commit`，不取上一轮 `source_commit`；
  - 新周期开始：`baseline_commit = 上一周期的 last_source_commit`；首次为空仓库起点。
- 提交明细区间 `(baseline_commit, C_t]`（两端点均为内容版本提交），只列修改成员 `updates/` 中文件的非合并提交，填写说明 README 除外。

区间用于找本期以来的新提交及需要复核的变更。报告正文从固定快照读取这个周期的进度文件，并重新计算目标、阻塞、逾期和行动项。重跑保留同一周期的基线，晚提交纳入后也保留先前已经提交的内容。

## 计算口径（N3）

- **目标进展**：对每个成员，取 `C_t` 下该成员本期（`team.yaml.timezone` 计算的期起止）updates；每目标聚合其关联 update 的进展/产出/阻塞；`goals.md` @ `C_t` 的目标状态单列展示。
- **逾期判定**：目标期限 < 周期结束时刻（timezone 换算）且状态非 `done`/`closed` → 逾期，列逾期天数。
- **阻塞来源**：本期各 update「阻塞」节非空项 ∪ 台账中 `status=blocked` 的项。
- **下周期行动**：台账中期限落在下一周期的项；无期限项不纳入正文，仅在尾部列「未排期待办」计数。
- **提交明细**：按 Git 中变化的 `members/<member_id>/updates/` 路径归属成员，展示名册姓名。
- **幂等**：同周期重跑覆盖同一文件；报告是 (数据仓库 @ `C_t`, baseline) 的纯函数。

## 报告文件（M6）

`weekly/<期起始日>.md` **不含易变字段**（不写生成时间）；生成时间只存 `weekly/_state.json`（`last_attempt` / `last_success.generated_at`）。因此：

> 同周期、期间新增提交仅触及 `weekly/` 与状态文件（即无新内容提交）运行两次 → 报告文件**字节一致**（含源 commit 行——两次运行的 `C_t` 指向同一内容版本），且两版提交明细非空且相同。

**AC 证据命令**：`cmp <首版> <重跑版>` 或比对两次运行输出的 SHA-256，无需排除任何行。

## 诊断区：成员进度提交审计

直接从 Git 读取区间内触及成员进度文件的非合并提交。检查未登记目录、删除、越界路径等异常，并列出涉及的提交和文件。单独维护的目标、档案或填写说明不算进度变更。

## 失败恢复（N2）

远端读取失败（拉取失败、git 错误）：保留最近成功周报（`weekly/<当期>.md` 不改动），错误写入 `weekly/_state.json` 该周期 `last_error`（脱敏），下轮重试。退出码 1。

## 命令

```bash
python3 scripts/render_weekly.py --repo <数据仓库本地路径> \
  [--at YYYY-MM-DD] [--period YYYY-MM-DD | --previous-period] [--source-ref HEAD]
```

`--dry-run` 只渲染不写文件（幂等验证用）；`--json` 输出机器可读摘要（含 sha256）。
