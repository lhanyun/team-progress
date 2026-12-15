# 宿主适配契约（host-adapters）

核心 Skill（skills/team-progress/）宿主无关：纯标准库脚本 + 文档流程。宿主差异全部收敛到适配层。

## 适配面

| 适配面 | 契约 | 说明 |
|---|---|---|
| 凭证 | 宿主凭证库；git credential helper 注入；密钥不写入 Git、日志、Skill 文件 | 数据仓库凭证、MCP 凭证均按此；默认路径建仓另需 GitHub PAT（`TEAM_PROGRESS_GITHUB_TOKEN`，repo scope） |
| 建仓（默认路径） | `scripts/create_data_repo.py` 两阶段确认建 GitHub 私有空仓；`forbidden`/`no_auth` 降级阶梯③网页手动建仓 | 仅默认路径需要；自选远端直接用 URL（阶梯①），见 references/init.md §0 |
| 会议 | WorkBuddy 探测已授权的连接器或已登录的 `tmeet`。其他宿主可配置 stdio MCP | 调度注册和会议就绪分别报告 |
| 调度 | 定时任务按名注册（不重复）；或导入手动配置并标记未启用 | `state.tasks` 三态如实记录 |
| 成员提交入口 | 成员在本地填写后提交，推送前跑 check_update.py；网页入口沿用相同校验 | 默认分支允许成员普通推送 |
| 回信通道 | 宿主消息/回信通道能力探测：可用 → 「并入第 N 项」即时生效；不可用 → 降级为下一次同步运行执行，写明降级原因 | M2 增回路径 |
| 过滤复核清单 | 被过滤事项存宿主侧（任务输出/消息），不入 Git、不进日志，保留至确认完成或 7 天 | M2 |

## 探针结果文件（供 preflight.py）

1. **MCP 探针配置**（`--mcp-config`，JSON）：

```json
{
  "command": ["<宿主拉起 MCP 的完整命令>"],
  "records_tool": "get_user_ended_meetings",
  "records_arguments": {"start_time": "<ISO 带时区>", "end_time": "<ISO 带时区>", "page_number": 1, "page_size": 20}
}
```

preflight 以 stdio JSON-RPC 执行 initialize → tools/list → tools/call（一次发现工具调用，`records_arguments` 为该工具的时间窗参数，由宿主适配层按团队时区生成——通常取近 7 天或上一同步窗口；失败时输出官方参数校验信息）。可区分身份不可用 / 无权限 / 列表为空（OK）。MCP 客户端与密钥注册复用 `scripts/mcp_call.py`（W5/R3）；宿主适配层与 Agent 的所有 MCP 调用同样统一经 mcp_call.py（见 host-adapters/workbuddy/mcp.md）。

2. **调度探针结果**（`--probe schedule=<file>`，JSON）：`{"status": "OK|GAP|WARN", "detail": "...", "fix": "..."}`。
3. **分支保护探针结果**（`--probe branch-protection=<file>`，JSON）：`{"protected": true|false, "detail": "..."}`（如 Gitee `GET /repos/{owner}/{repo}/branches/{默认分支}` 的产出）。
4. **WorkBuddy 会议探针**（`--probe workbuddy-meeting=<file>`）：见 [WorkBuddy 会议适配](../host-adapters/workbuddy/mcp.md)。探针由实际运行的宿主提供。

## 任务注册

- 任务名固定：`team-progress-meeting-sync`、`team-progress-weekly-report`（以任务名为准去重）。
- 注册或更新时从 `team.yaml` 读取团队时区、`team.cadence.meeting_sync` 和 `team.cadence.weekly_report`，覆盖模板 cron。配置缺省时使用模板。周报按 `team.cadence.weekly_report_period` 选择上一完整周期或当期，默认上一完整周期。
- 注册结果回传 `init_repo.py --task-status <name>=<status>`（`registered | pending_manual | unsupported`）。
- 宿主专属配置放 `host-adapters/<host>/`，例如 `host-adapters/workbuddy/`。

## 新宿主接入清单

1. 凭证：为数据仓库与 MCP 注入凭证（凭证库/helper）。
2. 调度：注册两个定时任务，或提供可导入/粘贴配置并如实标记未启用。
3. 提交入口：给成员本地克隆和推送权限，校验本人本期更新；网页入口复用相同校验。
4. 通道：任务输出可被负责人读到（复核清单/增回指令）。
5. 运行 `preflight.py` 全项通过后初始化；其他 Agent 的完整安装与配置步骤见 docs/porting-guide.md。
