# 管理者—成员示例（manager-member）

数据仓库种子数据：负责人—成员形态（carol、dave 两名成员，不同阶段目标）。与 teacher-student 使用**同一套 Skill 实现**，仅配置不同（角色称呼、信息维度、组会选择器）。

## 载入方法（AC-2）

1. `git init` 空数据仓库，把本目录内容复制为仓库根，提交并推送。
2. `python3 skills/team-progress/scripts/init_repo.py --repo <数据仓库本地路径>`（幂等）。
3. 负责人核对目标与期限。

## 用于验收的要点

- 同一套实现先后载入两套示例（teacher-student / manager-member），目录结构与流程完全同构。
- carol 双目标（active + at_risk）、dave 单目标；dave 的更新含空「阻塞」节（可空字段样例）。
- `actions/ledger.md`：A-003（期限 2026-12-01，落在下周期的行动）；无来源项（非会议来源）。teacher-student 示例另含无期限项（进入周报「未排期待办」计数）。
