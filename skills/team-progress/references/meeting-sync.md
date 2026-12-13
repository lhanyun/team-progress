# 阶段三 a：组会同步（meeting-sync）

定时任务（默认 `0 9 * * *`，团队时区）或手动触发。由宿主按本流程执行，状态写 `meetings/_state.json`。

定位数据仓后，先按[数据仓推送协议](data-conventions.md#推送协议组会同步与组周报共用)同步远端默认分支，再读 `team.yaml`、`meetings/_state.json` 和已有归档，避免旧选择器或旧水位造成误读、重复归档。同步失败则报告并停止。随后识别宿主并选择会议读取通道。WorkBuddy 按 [宿主会议适配](../host-adapters/workbuddy/mcp.md) 探测原生腾讯会议连接器及 `tmeet`。选择 stdio MCP 时，所有代理调用经 `scripts/mcp_call.py`，由该脚本处理脱敏。

调度注册和会议读取分别确认。会议号或选择器未配置、仍是占位、所选通道未就绪时，本轮只报告原因，不推进水位、不写归档、不申请新权限。

## 1. 发现组会（时间窗与分页，R1）

- 优先用 `team.yaml` 的 `integrations.tencent_meeting.meeting_number`。将用户填入的会议号和会议记录返回的参会号码去空格、去连字符，再按数字字符串精确匹配。保留前导零；会议号须加引号。参会号码、内部会议 ID 和录制文件 ID 各有不同用途。
- 会议号已填写但不是合法数字，或当前通道无法取得参会号码时，报告原因，本轮停止。只有会议号留空时，才沿用 `selector` 的主题关键词或系列会议 ID。例会每次使用不同会议号时，用系列 ID 或主题关键词覆盖多次会议。
- **时间窗**（全部按 `team.yaml.timezone` 换算；全局水位记在 `meetings/_state.json` 的 `last_sync`，本轮实际查询窗口记在 `window`）：
  - 首轮（无 `last_sync`）：`end = now`，`start = now − 7 天`。
  - 增量：`start = max(last_sync − 7 天重叠, now − 31 天)`，`end = now`（7 天重叠覆盖选择器变更与上轮部分失败的补查）。
  - 长中断（`last_sync − 7 天` 早于 `now − 31 天`）：从 `now − 31 天` 起按 **31 天一片**向过去分段补查，直到覆盖目标起点或触及官方下限（起始不早于 1 年前）；触及下限仍未覆盖 → 在 `_state.json` 记 `truncated_window` 诊断并停止向更早回溯。
  - `get_records_list` 按会议逐个查询且时间范围 ≤ 31 天（同窗口规则）。
- **分页遍历**：stdio 的 `get_user_ended_meetings` 以 `page_number` 从 1 递增、`page_size` 固定 20，短页或空页即止。WorkBuddy 的连接器或 `tmeet` 使用实际返回的分页游标，分片补查对每片独立分页。
- 按选择器筛出本团队的记录。每条记录独立处理：**单条失败不阻塞其他记录**。

## 2. 按记录 ID 去重

- `meetings/<记录ID>.md` 已存在，或 `_state.json` 该记录 `status=synced` → 跳过（不新增文件、不重复出现）。
- `_state.json` 的 `last_attempt`/`retry_count` 变化不参与去重判定。
- 每轮同步结束把本轮去重结果（新增归档数、跳过数）与 `last_sync`/`window` 一并写 `_state.json`（AC-3/AC-7 证据）。

## 3. 获取智能纪要（发现链 W4）

- stdio 发现链：`get_user_ended_meetings` → selector 匹配 → `get_records_list` → `get_smart_minutes(record_file_id, lang)`。WorkBuddy 原生连接器和 `tmeet` 映射到相同流程。统一以 `record_file_id` 作为归档去重键，保持既有归档和行动项关联。
- 记录 ID 校验：`^[0-9]+$`；非法 → 不归档，写 `status=validation_error`。
- 无录制或纪要未生成（云录制需主持人开启，结束后 **5–30 分钟**生成）→ `status=pending_minutes`，下轮重查。
- 权限/连接失败 → `status=permission_error` / `connection_error`，`reason_redacted`（脱敏，不含任何密钥），不写内容文件。
- `retry_count` 每次尝试 +1、`last_attempt` 更新——重试可观察。

## 4. 提炼与共享范围过滤（写入前过滤）

从纪要提炼：**决议 / 待确认问题 / 行动项草稿**。

写入前按共享范围规则过滤（AI 按规则先行过滤，负责人在确认环节可覆盖增/减）：

| 默认排除（不入数据仓库） | 默认保留 |
|---|---|
| 个人评价与考核薪酬相关 | 决议 |
| 未公开的第三方信息（未发表数据、未公开合作） | 行动项草稿 |
| 与团队跟进无关的闲聊、敏感个人信息（健康、家庭等） | 待确认问题 |

- 保留项写入 `meetings/<记录ID>.md`（模板 templates/meeting.md），头部记 `filtered_count`（仅数量，被过滤内容不落数据仓库任何文件）。
- **排除项写入宿主侧临时复核清单**（由宿主适配层承载：任务输出/消息通道；不入 Git、不进日志），含条目原文与排除原因，保留至该记录确认完成或 7 天（先到为准）。
- **增回**：负责人在确认环节下达指令——宿主有回信/消息通道 → 「并入第 N 项」即时生效；探测不到回信通道 → 降级为下一次同步运行读取复核清单后执行，并在探测结果写明降级原因。增回后该事项移入对应区块、`filtered_count` 减 1。
- 落盘后按 data-conventions.md §推送协议 提交推送（组会同步只拥有 `meetings/` 写权）。

## 5. 行动项确认入账（负责人）

负责人的确认指令到达后，先同步远端默认分支，再从最新 `meetings/<记录ID>.md` 和 `actions/ledger.md` 核对草稿和已有记录。确认负责人、期限、状态：

- **匹配键 = 来源会议记录ID + 会议内事项序号**。台账已有该键 → 沿用原 `A-NNN` 更新；不存在 → 分配新 `A-NNN`。
- 写入 `actions/ledger.md`（确认流程只拥有 `actions/` 写权），原事项沿用稳定 ID。
- 默认仅入库适合仓库成员共享的内容（即第 4 步保留项；负责人可在此环节再增/减）。

## 6. 失败状态（AC-3 断言口径）

| 场景 | `_state.json` 观察 | 内容文件 |
|---|---|---|
| 权限不足 | `status=permission_error`、`reason_redacted` 非空且不含密钥、`retry_count` 随重试递增 | `meetings/<记录ID>.md` 不存在 |
| 纪要未生成 | 连续两次运行：`last_attempt` 更新、`retry_count` 递增、仍为 `pending_minutes` | 不存在 |
| 记录 ID 非法 | `status=validation_error` | 不归档 |
| 成功 | `status=synced`、`source_commit` 记录归档提交 | 归档就位；重复运行零新增文件 |
