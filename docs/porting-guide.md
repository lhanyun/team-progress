# 其他 Agent 移植指南（docs/porting-guide.md）

核心 Skill 可整体复用：`skills/team-progress/` 为纯标准库 Python 3 + 文档流程，不含宿主耦合。

## 移植步骤（AC-4 口径：至少跑通前置检查与手动汇总；AC-9 同入口）

1. **获取核心 Skill**：优先走同一「一句话安装」入口（AC-9 口径）——读取源仓根目录 `llms.txt`（https://raw.githubusercontent.com/lhanyun/team-progress/release/llms.txt）按其 Agent 安装指令执行，并以 `--skills-dir <目标宿主技能目录>` 显式落点；或直接复用 `host-adapters/workbuddy/install.sh`（安装语义与其他宿主无关）——
   - 版本固定：`bash install.sh --ref <完整 40 位十六进制 commit SHA> [--skills-dir <目标目录>]`（M3：分支名/短 SHA 一律拒绝），`--src` 可指向其他源仓镜像；
   - 幂等：安装标记 `.team-progress-install` 记录实际 SHA；重复执行同一 `--ref` 为 no-op（退出 0）；版本不一致默认拒绝，`--force` 覆盖；
   - 安全：通过匿名 Git 解析发布版本，按固定 SHA 安装；失败不留半安装状态。
   若目标宿主不支持 Shell（或技能市场/包管理分发），退回手工复制 `skills/team-progress/` 到该 Agent 的 Skill 目录（或等价加载位置）。
2. **接入凭证**：按 references/host-adapters.md §适配面 注入凭证——数据仓库（读+写，任意可读写 Git 远端：GitHub / Gitee / 其他）与腾讯会议 MCP；默认路径（GitHub 建仓，阶梯②）另需建仓 PAT（`TEAM_PROGRESS_GITHUB_TOKEN`，repo scope）。
3. **实现适配层**（最小 = 一个安装文档 + 两个探针文件）：
   - MCP 探针配置（`--mcp-config`，含 `records_arguments` 时间窗参数）；MCP 调用统一经 `scripts/mcp_call.py`（Token 注册脱敏集中一个进程）；
   - 调度探针结果（`--probe schedule=`）与分支保护探针结果（`--probe branch-protection=`）；
   - 任务注册或「手动 + 如实标记未启用」。
4. **选仓与前置检查**：按 references/init.md §0 三级阶梯选定数据仓库（提供远端 → GitHub 默认建仓 `scripts/create_data_repo.py`（仅默认路径需要）→ 网页手动建仓）；随后 `python3 scripts/preflight.py --data-repo <url> --mcp-config ... --probe ...`，GAP=0 通过（`data.branch` 三分支：empty / branch / unknown，unknown = 悬空 HEAD → GAP；负责人 `--default-branch <分支>` 显式确认且分支存在于远端引用时降级 WARN 允许继续）。
5. **复用现有数据仓库**：不做二次初始化覆盖——`init_repo.py` 幂等，只补缺失项；首次提交与推送经 `scripts/first_push.py`（先探测后提交，默认分支口径见 data-conventions.md §推送协议，不假定 main）。
6. **手动汇总**：`python3 scripts/render_weekly.py --repo <path>`（同口径生成 weekly/ 报告）。
7. **记录调度适配结果**：能接入宿主调度 → 注册两个任务并回填状态；仅手动 → 记录 `pending_manual`；不可用 → `unsupported`。记录位置：宿主的任务说明或 issue 评论。

## 不变量（任何宿主不得更改）

- 数据仓库契约（data-conventions.md）：目录、ID、命名、状态文件、推送协议。
- 成员推送前校验规则与理由码（member-updates.md）——网页通道也必须接到同一套校验。
- 共享范围过滤与复核清单边界（meeting-sync.md）：被过滤内容不落 Git、不进日志。
- 周报源 commit/基线口径（weekly-report.md）：内容路径定义、按周期基线、无易变字段。

## 已知宿主

- `host-adapters/workbuddy/` —— WorkBuddy 安装、腾讯会议接入与调度配置。
