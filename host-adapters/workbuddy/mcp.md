# WorkBuddy 腾讯会议读取

## 先探测宿主能力

在 WorkBuddy 内，优先探测已授权的腾讯会议原生连接器。它必须在实际执行环境（会话或定时任务）中能列出已结束会议、找到数字型 `record_file_id`、读取当前账号有权访问的测试纪要；只看插件存在或连接状态不足以判定。满足这三个条件就用宿主工具读取。

连接器无法完成这组探针时，尝试复用已安装、已登录的 `tmeet`。定时任务中已实测可以沿用登录态读取智能纪要。仅执行只读命令：

1. `command -v tmeet`、`tmeet auth status`。仅记录工具是否可用、是否需要授权，不输出账号详情。
2. `tmeet meeting list-ended --start "$START" --end "$END" --page-size 20`。按 [同步规则](../../references/meeting-sync.md) 的时间窗与会议号或选择器筛选；如有 `data.next_page_token`，以 `--page-token` 逐页查询。
3. `tmeet record list --meeting-id "$MEETING_ID" --start "$START" --end "$END"`。按游标翻页，提取录制文件 ID；同一组会有多条记录时逐条处理，勿合并 ID。
4. `tmeet record smart-minutes --record-file-id "$RECORD_FILE_ID" --lang zh`。检查退出码及返回状态，从 `data` 中取 `meeting_minute`（正文为 `minute`）和 `todo` / `todos`。按同步规则过滤再归档。工具错误与录制访问链接禁止写入日志或 Git；不自动安装 CLI、登录或申请录制权限。

保留同一轮已选通道。遇到单场权限错误或纪要未就绪时，按同步规则记录并重试后续轮次。若宿主通道均不可用，可选择已明确配置的 stdio；否则报告会议同步未就绪。

将探针结论写到 Git 之外，仅保留能力布尔值和通道，例如 `{"provider":"tmeet","discovery_verified":true,"minutes_verified":true,"selector_configured":true}`。用 `python3 scripts/preflight.py --data-repo <URL> --probe workbuddy-meeting=<探针文件>` 查看 `meeting.readiness`。首次配置可以在会议未就绪时继续建数据仓。调度注册独立记录在 `state.tasks`，每次执行仍要检查读取权限和选择器。

## stdio MCP 备选通道

官方架构：本地 stdio 代理（官方封装包 `scripts/tencent_meeting.py` / `mcp_proxy.py`）注入 `X-Tencent-Meeting-Token` 转发 `mcp.meeting.tencent.com`。18 个工具中本 Skill 使用 4 个只读类工具：发现 `get_user_ended_meetings`、录制列表 `get_records_list`、智能纪要 `get_smart_minutes`、时间换算 `convert_timestamp`（参数实名以官方包 `references/api_references.md` 为准，安装后逐一核对回填本文件）。

## 1. 获取 Token

1. 打开 [腾讯会议 AI Skill 专区](https://meeting.tencent.com/ai-skill.html)。
2. 用**个人账号**登录（自动跳转企业账号时：到腾讯会议官网右上角切换个人账号后重试）。
3. 复制 Token（长期有效；怀疑泄露在专区**重置**，旧 Token 立即失效）。

## 2. 安装官方封装包（无 Token 路径）

**硬约束：Token 绝不进入聊天、安装命令、Git、日志。** 官方「对话安装」会把 Token 拼进指令文本（Token 进入聊天记录），**禁止使用**。两条无 Token 安装路径：

| 路径 | 动作 | 说明 |
|---|---|---|
| 技能市场 | WorkBuddy 技能市场搜索/安装腾讯会议 Skill | 安装动作不含 Token |
| 上传技能包 | 负责人从官方渠道获取包体，WorkBuddy「上传技能」导入 | 上传必过安全检测（脚本类高风险需人工确认——属预期，人工确认即可；导入后系统自动完成配置，新会话生效） |

## 3. Token 注入（唯一方式）

安装完成后，在 WorkBuddy 凭证配置为运行环境注入环境变量 `TENCENT_MEETING_TOKEN`（官方代理启动时从环境变量读取，明文不出现在任何脚本/配置文件）。WorkBuddy 具体配置入口位置在 AC-7 实测中确认并回填本节。

**兜底规则（定案）**：若实测确认技能市场无此 Skill 且包文件仅随含 Token 指令分发——不为通过验收放松 Token 边界：在工单记录该阻塞项交负责人在「提供包文件 / 放宽口径」之间取舍，AC-7 保持受阻直至有解。

## 4. MCP 调用统一经 mcp_call.py（R3）

使用 stdio 时，代理调用（发现、录制列表、智能纪要）统一经本技能的 `scripts/mcp_call.py`。脱敏集中在一个进程：

```bash
# 列出工具（验证身份）
python3 skills/team-progress/scripts/mcp_call.py --mcp-config mcp.json --list-tools

# 发现窗口内已结束会议（时间窗参数由 meeting-sync.md §1 规则生成）
python3 skills/team-progress/scripts/mcp_call.py --mcp-config mcp.json \
  --tool get_user_ended_meetings \
  --arguments '{"start_time": "2026-11-23T00:00:00+08:00", "end_time": "2026-11-30T00:00:00+08:00", "page_number": 1, "page_size": 20}'

# 录制列表（发现链：会议 → record_file_id）
python3 skills/team-progress/scripts/mcp_call.py --mcp-config mcp.json \
  --tool get_records_list --arguments '{...按官方 api_references.md...}'

# 智能纪要（lang 取值 default/zh/en/ja）
python3 skills/team-progress/scripts/mcp_call.py --mcp-config mcp.json \
  --tool get_smart_minutes --arguments '{"record_file_id": "<记录文件ID>", "lang": "zh"}'
```

`mcp.json`（供 mcp_call.py 与 preflight `--mcp-config` 共用；command 为拉起官方包本地代理的完整命令）：

```json
{
  "command": ["python3", "<官方包安装路径>/scripts/tencent_meeting.py"],
  "records_tool": "get_user_ended_meetings",
  "records_arguments": {"start_time": "2026-11-23T00:00:00+08:00", "end_time": "2026-11-30T00:00:00+08:00"}
}
```

## 5. 发现链与 pending_minutes（W4）

```text
get_user_ended_meetings（按时间窗 + 分页遍历）
  → 按会议号或备用选择器（主题关键词 / 系列会议 ID）筛选
  → get_records_list（按会议查录制，时间范围 ≤31 天）→ record_file_id
      无录制 / 纪要未生成 → pending_minutes（云录制需主持人开启，结束后 5–30 分钟生成），下轮重查
  → get_smart_minutes(record_file_id, lang) → 智能纪要 → meeting-sync.md §4 提炼归档
```

- 时间窗、分页与 31 天上限规则：meeting-sync.md §1。
- 记录 ID 校验 `^[0-9]+$`、去重与失败状态：meeting-sync.md §2–§3/§6。
- 组会配置位于 `team.yaml` 的 `integrations.tencent_meeting`，优先使用 `meeting_number`，留空时读取 `selector`。

## 6. 验收（AC-7 口径）

- `mcp.tools` / `mcp.minutes` 探针 OK：`python3 skills/team-progress/scripts/preflight.py --data-repo <url> --mcp-config mcp.json`。
- 实测经 mcp_call.py 调 `get_smart_minutes` 成功读取一场已生成智能纪要的测试会议；证据含该 `record_file_id` 与调用记录（已脱敏输出）。
- 四处脱敏核查（合成 Token 注入）：聊天、安装命令、Git、任务日志均无该字面值。
