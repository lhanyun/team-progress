# WorkBuddy 安装与配置

## 1. 安装或升级

> 帮我安装 team-progress：读取 https://raw.githubusercontent.com/lhanyun/team-progress/main/llms.txt 并按它完成安装。

[README 的终端命令](https://github.com/lhanyun/team-progress)会匿名解析 GitHub 上版本号最高的稳定标签，从固定提交下载安装器。安装只写 Skill 目录；首次配置需另行启动。

运行 `bash install.sh` 安装最新稳定版，或用 `bash install.sh --ref v1.0.0` 指定版本。`--ref` 也接受完整提交 SHA。可用 `--src` 指定可信本地克隆，或用 `--skills-dir` 明确目标目录。已装同一 SHA 时直接退出；版本不同或目标目录无标记时，由用户确认后使用 `--force`。安装标记 `.team-progress-install` 记录实际提交。

## 2. 凭证配置（密钥不落 Git、不进日志）

在 WorkBuddy 凭证库配置（不要写入任何文件仓库）：

| 凭证 | 环境变量 | 用途 |
|---|---|---|
| 建仓 PAT（默认路径阶梯②，GitHub PAT 含 **repo** scope） | `TEAM_PROGRESS_GITHUB_TOKEN` | `create_data_repo.py` 创建 GitHub 私有空仓（两阶段确认）；422 同名复用时的 `push --dry-run` 写探针经临时 credential helper 用同一 Token（值只经 `$TEAM_PROGRESS_GITHUB_TOKEN` 引用）。自选远端（Gitee / 其他）**无需此项**——直接提供 Git URL，凭证走下一行 |
| 数据仓库 Git PAT / 部署密钥（读+写） | git credential helper 注入（或 `TEAM_PROGRESS_GITHUB_TOKEN`） | 数据仓库 clone / pull / push（GitHub、Gitee 及其他可读写 Git 远端）。未显式设置 Token 时，建仓脚本 `git credential fill` 按 web 域（github.com）查询宿主凭证 |
| 腾讯会议 MCP Token | `TENCENT_MEETING_TOKEN` | 显式选择 stdio MCP 时使用；WorkBuddy 原生连接器或 `tmeet` 使用自身的登录态 |

所有脚本与流程输出一律脱敏（`common.redact` + 运行期密钥注册 `redact_register_secret`，W7）。

## 3. 前置校验

按 mcp.md §4 生成 MCP 探针配置（含 `records_arguments` 时间窗参数），运行：

```bash
python3 skills/team-progress/scripts/preflight.py \
  --data-repo <数据仓库地址> \
  --mcp-config /path/to/mcp.json \
  --probe schedule=/path/to/schedule-probe.json \
  --probe branch-protection=/path/to/bp-probe.json \
  [--default-branch <负责人显式确认的默认分支>]
```

GAP=0 后可继续数据仓初始化。WorkBuddy 使用连接器或 `tmeet` 时，用 `--probe workbuddy-meeting=<探针文件>` 代替 `--mcp-config`。会议同步就绪由独立探针报告。`--default-branch` 仅 `data.branch` = unknown（悬空 HEAD）时生效：分支存在于远端引用 → 降级 WARN 允许继续。

## 4. 腾讯会议读取

按 [会议适配](mcp.md) 探测已授权的 WorkBuddy 连接器和已登录的 `tmeet`。需要 stdio 时再按该文档配置官方代理。已有同名任务时更新其指令即可，保持调度注册状态与会议就绪结果分别可见。

## 5. 初始化与任务

1. 按 references/init.md **§0 三级阶梯**选定数据仓库：负责人提供远端（阶梯①）→ 直接用；未提供 → 默认 GitHub 建仓（阶梯②，`create_data_repo.py` 两阶段确认：`--check` 显示实际登录名/仓名 → 负责人确认 → `--create --expect-login`）；无建仓权限 → 提供已有可写远端（阶梯①）或降级网页手动建仓（阶梯③）。preflight GAP=0 后 `git clone` → `init_repo.py`（幂等）→ `first_push.py`（先探测后提交，首推宿主通告分支）。
2. 注册或更新两个定时任务。先按 `team.yaml` 的团队时区和 `team.cadence` 配置调整 `host-adapters/workbuddy/tasks.json` 的排程，再导入。导入失败时提供可手动粘贴的配置，并在 `team.yaml state.tasks` 标记 `pending_manual`（未启用）。
3. 回信通道能力探测：WorkBuddy 任务输出支持负责人回复 → 「并入第 N 项」即时生效；否则降级为下一次同步运行执行（meeting-sync.md §4）。

## 6. 成员提交入口

成员在本地数据仓填写本人本期更新，提交后运行 `check_update.py` 校验待推送内容，再普通推送到团队默认分支。WorkBuddy 若提供成员网页表单，将其接到同一套校验。
