# {member_id} 的每周进度

1. 先在团队数据仓的默认分支运行 `git pull --rebase`，再在当前 `updates/` 目录新建一个 Markdown 文件。文件名用团队时区的**本周周一**，格式为 `YYYY-MM-DD.md`。同一周补充进度时编辑原文件，下周再建新文件。
2. 复制下面的示例到新文件，把日期、目标 ID 和正文换成你自己的内容。头部的 `period` 与文件名日期一致。目标 ID 从 [我的目标](../goals.md) 中选取。进展和下一步必填，产出和阻塞可空。
3. 用名册登记的 Git 邮箱，只提交本次填写的进度文件。推送前从数据仓根目录执行以下命令，将示例中的 Skill 路径和默认分支名替换为实际值。

   ```bash
   python3 "<Skill 根目录>/scripts/check_update.py" --repo . --base "origin/<默认分支>" && git push
   ```

   校验通过后再执行 `git push`，定时任务会在下次拉取时读到进度。

## 文件示例

文件名示例为 `2026-11-23.md`。

```markdown
---
member: {member_id}
period: 2026-11-23
goals:
  - G-{member_id}-01
---

## 进展
- 完成初版数据整理。

## 产出
- 数据整理记录。

## 阻塞
- 暂无。

## 下一步
- 抽查数据质量并记录问题。
```
