# 运维手册（docs/ops-runbook.md）

## 权限表

| 环节 | 所需权限 | 说明 / 额度 |
|---|---|---|
| 数据仓库读 | Git clone/pull（PAT 或部署密钥，经宿主凭证注入；任意可读写 Git 远端：GitHub / Gitee / 其他） | preflight `data.read` 分项探测 |
| 数据仓库写 | Git push | preflight `data.write` 分项探测（403 = GAP）；两个定时任务与确认流程都需要 |
| 默认分支判定 | Git 只读（`ls-remote` 全部引用 + `ls-remote --symref HEAD` 两路探测） | preflight `data.branch` 三分支：`empty`（空仓）/ `branch`（默认分支名）/ `unknown`（悬空 HEAD → GAP，禁止初始化与推送；负责人 `--default-branch` 显式确认且分支在远端引用中 → WARN 允许继续，first_push 同参数按 WARN 语义）；口径见 data-conventions.md §推送协议 |
| 建仓（默认路径阶梯②） | GitHub PAT 含 repo scope（`POST /user/repos`，环境变量 `TEAM_PROGRESS_GITHUB_TOKEN` 或 git credential） | `create_data_repo.py` 两阶段确认；403/404 → forbidden（降级阶梯③网页手动建仓）；401 → no_auth；422 已存在 → 写探针通过复用（exit 10）/不可写 exit 1；复核建仓结果用同账号只读 PAT 精确请求 `GET /repos/<login>/<name>`（404 = 未创建），不要用列表分页按名过滤 |
| 腾讯会议 MCP | 会议身份 + 智能纪要读取（环境变量 `TENCENT_MEETING_TOKEN`，WorkBuddy 凭证配置注入） | preflight `mcp.tools` / `mcp.minutes` 探针可区分身份不可用 / 无权限 / 列表为空 |
| Skill 安装（WorkBuddy） | 匿名读取 GitHub 公开源码 | install.sh 经 Git 浅取固定 SHA |
| 源码仓库 | 团队只需读；维护版本才需写 | preflight 分开报告，写失败仅 WARN |

密钥只存宿主凭证配置；一切输出脱敏（`common.redact` + 运行期密钥注册 `redact_register_secret`，进程内持有）。

## 调度

- 两个任务（先读取团队时区和 cadence；以下为缺省 cron）：`team-progress-meeting-sync` `0 9 * * *`；`team-progress-weekly-report` `0 8 * * * 1`。
- 以任务名为准去重；宿主仅手动入口 → 导入/粘贴配置并标记 `pending_manual`（未启用）。
- 状态三态 `registered | pending_manual | unsupported` 必须与宿主任务列表实际情况一致。

## 三类失败的诊断与恢复

1. **权限不足（MCP / Git）**：`_state.json` 对应记录/周期 `status=permission_error`、`reason_redacted`（脱敏）。恢复：在宿主凭证配置补权限 → 重跑对应流程；重试计数与状态随重试更新。
2. **纪要未生成**：`status=pending_minutes`，下轮自动重查（`retry_count` 递增可观察）。无需人工干预。
3. **Git 读取失败（周报）**：`weekly/_state.json` 该周期 `last_error` 非空；`weekly/<当期>.md` 保持最近成功版本（哈希不变）。恢复：修复网络/凭证后重跑。

推送失败（无人值守）：按 data-conventions.md §推送协议 有界重试 ≤3（指数退避），仍失败保留本地提交与诊断状态，等下次运行续做。

## 发布 Skill

1. 将源码变更合入 GitHub 源码仓的 `main`，在同一个提交运行 `python3 tests/selftest.py`。
2. 自检通过后用 `git push origin main:release` 快进发布分支。安装入口始终取 `release` 对应的固定提交。
3. 用干净的技能目录验证匿名安装，核对 `.team-progress-install` 的 SHA。验收数据仍写入独立的私有数据仓。

## 验收环境（AC 实测资源与执行方）

| 资源 | 说明 | 执行人 |
|---|---|---|
| WorkBuddy 实例 | AC-1/2/3/5/6/7 实测环境；干净工作区 = 全新安装 + 新用户目录/新项目，技能目录无 `team-progress` | 项目负责人或其授权测试人员 |
| 数据仓库 | ① GitHub 私有测试仓（默认路径：建仓 + 空仓初始化）；② 非 GitHub 测试仓（自选路径：Gitee 等，含空仓与默认分支非 main 的已有仓），PAT 仓库读写 | 负责人 |
| 腾讯会议测试组会 | 已生成智能纪要（可取 `record_file_id`）、未生成纪要各一场 | 负责人（就位前 AC-3/AC-7 不开始） |
| 可降权远端 | 可临时撤销权限的数据仓库远端（AC-3 Git 读取失败场景） | 负责人 |
| AC-4 执行 | 支持加载 Skill 并执行 Git 和 Python 的宿主 | 授权测试人员 |
| release 分支 | 一句话安装版本解析入口（`refs/heads/release`，fast-forward 推送见 §发布 Skill） | 维护者（负责人或触发的实施 Agent 收尾 run） |
| AC-8 干净 WorkBuddy 工作区 | 全新用户目录/新项目，技能目录无 `team-progress`；release 分支已按 §发布 Skill 就位并回填 SHA | 项目负责人或授权测试人员 |
| AC-9 执行 | 支持读 URL 和执行 shell 的其他宿主，`--skills-dir` 指向其技能目录 | 授权测试人员 |
| AC-10 免 PAT 环境 | 无任何源仓凭据的干净环境（源码仓公开后，B1-A） | 负责人或授权测试人员 |

**证据形式（每个 AC）**：命令/操作 + 退出码 + 关键输出（或截图）+ 数据仓库 commit SHA，由执行人回帖工单；实测通过后交接复核。

## AC 与工单验收映射

| AC | 工单验收 | 关键断言 |
|---|---|---|
| AC-1 安装与幂等初始化 | 1 | 前置检查逐项输出（写探测 GAP 可被暴露）；目录/数据/任务重跑零重复（init.md 幂等断言）；任务状态与宿主列表一致；未启用分支保护 → preflight WARN；成员提交审计从 Git 读取 |
| AC-2 双示例与目标关联 | 2 | 两套示例同一实现；不同 G ID；有名册的成员目录通过，越界路径或目录与文件头不一致时被拒（理由码 + 退出码）；`done` 收尾引用通过、`closed` 拒绝 `goal_closed`；路径断言按期起始日口径 |
| AC-3 会议全链路与三类失败 | 3 | 归档按记录 ID 去重零新增；`_state.json` 的 `last_sync`/`window` 与去重计数可观察；行动项确认入账（匹配键沿用 A-NNN）并进周报；`pending_minutes` 主断言（retry 字段）；权限不足 `permission_error`；Git 读取失败保留最近成功周报（哈希不变）+ `last_error` |
| AC-4 其他 Agent 移植 | 4 | 任意可读写远端 → preflight（含 `data.branch`）→ init 幂等 → 提交 → render_weekly 跑通；默认分支复用（master 仓不产生平行 main）；调度适配结果如实记录（porting-guide.md §步骤） |
| AC-5 一键安装 | 1（11-29 增补） | 干净工作区执行安装 Shell → 自检通过、`.team-progress-install` 记录 SHA == 送验 head SHA；重复执行不重复安装；技能列表出现 `team-progress` 且 Agent 读取 SKILL.md 进入 init 流程 |
| AC-6 Git 初始化引导 | 2（11-29 增补，扩展） | 路径 a 默认 GitHub：两阶段确认（`--check` → `--create --expect-login`）→ 建私有空仓 → GAP=0 → init → `first_push.py` 推通告分支 + symref 验证 → 周报；路径 b 自选非 GitHub（含空仓与默认分支非 main 的已有仓）→ 初始化、提交、周报走通，已有数据保留、无平行 main；降级路径（forbidden/no_auth → 阶梯②/③，未创建任何仓库）。证据必须含首推后 `ls-remote --symref` 返回推送分支，以及删除本地 clone 重新 clone 能检出数据；复核建仓结果用 `GET /repos/<login>/<name>`（404 = 未创建） |
| AC-7 腾讯会议官方 MCP 接入 | 3（11-29 增补） | MCP 调用全部经 mcp_call.py；实测 `get_smart_minutes` 读取已生成纪要的测试会议（证据含 `record_file_id` 与脱敏调用记录）；`mcp.tools`/`mcp.minutes` 探针 OK；四处（聊天/安装命令/Git/日志）合成 Token 核查无字面值 |
| AC-8 WorkBuddy 一句话安装 | 14 | 新工作区仅发送 README 唯一提示词：技能「已安装」列表出现 `team-progress`；`marker.commit` == release 分支 SHA == 工单回填 release SHA；新对话可读 SKILL.md 进入 init 流程；同句重跑「已安装 @ SHA」exit 0、无副本、标记不变；无 Token/无效 Token 负向给出凭证配置指引且无聊天贴钥请求；四处无 Token 字面值；数据仓库零提交 |
| AC-9 其他 Agent 可移植性检查 | 14 | 同一 llms.txt 入口 + `--skills-dir` 完成安装；与 AC-8 同口径断言（标记 SHA、幂等重跑无副本、安装后即停）；宿主调度/凭证适配结果回帖工单 |
| AC-10 公开免 PAT 安装 | 14 | 源码仓公开后（B1-A）：无任何源仓凭据的干净环境仅发送 README 提示词 → AC-8 ①–⑤ 断言复跑通过，全程零 Token 使用；发布环节更新 README/llms.txt 中「该仓库当前为私有」表述（R2） |
