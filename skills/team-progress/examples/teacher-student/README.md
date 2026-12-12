# 师生示例（teacher-student）

数据仓库种子数据：导师—学生形态（alice、bob 两名学生，不同阶段目标）。

## 载入方法（AC-2）

1. `git init` 空数据仓库（或使用已有私有仓库的空分支），把本目录内容复制为仓库根。
2. 提交全部文件并推送（这一步让示例数据成为真实 commit，`_state.json` 的 `source_commit` 与周报基线随后由任务回填）。
3. `python3 skills/team-progress/scripts/init_repo.py --repo <数据仓库本地路径>`（幂等，只补缺失项）。
4. 负责人（导师）核对 `members/*/goals.md` 中的目标与期限，按需调整。

## 用于验收的要点

- 两名学生目标不同（G-alice-01/02 与 G-bob-01/02），其中含 `done`（alice 收尾引用）与 `closed`（bob 拒绝引用）状态样本。
- `members/*/updates/2026-11-23.md` 为本人提交样例：路径、头部、必填节均合规。
- `meetings/1000000000000000002.md`：纪要归档样例，`filtered_count: 1`（被过滤项存宿主侧复核清单，不入 Git）。
- `actions/ledger.md`：A-001/002/003 携带来源键 `<记录ID>#<序号>`，A-004 无来源（非会议来源）且无期限（未排期样本）。
