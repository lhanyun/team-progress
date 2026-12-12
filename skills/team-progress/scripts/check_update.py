#!/usr/bin/env python3
"""成员更新推送前校验（references/member-updates.md）。

校验规则（N1）：
  1. 区间内每个 commit 的 author/committer 邮箱 ∈ 该成员 git_identities。
     显式提供 --pr-author 时额外检查旧版 PR 账号绑定。
  2. 路径白名单：变更文件集 ⊆ members/<本人 member_id>/updates/<期起始日>.md
     → 触碰他人目录、goals.md、team.yaml、actions/、weekly/、meetings/ 均为 path_forbidden。
  3. 字段校验：关联目标 ≥1 且存在于本人 goals.md、状态非 closed
     （done 允许用于收尾记录）→ goal_not_found / goal_closed；
     进展、下一步必填非空，产出、阻塞可空 → missing_section；
     文件日期须为当前更新期的期起始日 → period_mismatch。
  4. 可观察输出：每条违规输出固定理由码 + 明细行；退出码 0 通过 / 1 拒绝。

用法：
  check_update.py --repo <path> --base <ref> [--head HEAD] [--at <YYYY-MM-DD>] [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    DATE_RE,
    ConfigError,
    TeamProgressError,
    parse_team_config,
    parse_goals_text,
    parse_update_text,
    period_start_for,
    redact,
    run_git,
    today_in_zone,
)

UPDATE_PATH_RE = re.compile(
    r"^members/(?P<member_id>[a-z0-9][a-z0-9-]{0,31})/updates/(?P<date>\d{4}-\d{2}-\d{2})\.md$"
)

REASON_CODES = (
    "identity_mismatch",
    "path_forbidden",
    "goal_not_found",
    "goal_closed",
    "missing_section",
    "period_mismatch",
)


def changed_files(repo: Path, base: str | None, head: str):
    """返回 [(status, path)]。只有 head 时比较单个提交与其父提交。"""
    options = ["--name-status", "--no-renames", "-z"]
    if base is None:
        command = ["diff-tree", "--root", "--no-commit-id", "-r", *options, head]
    else:
        command = ["diff", *options, base, head, "--"]
    fields = run_git(command, cwd=repo).stdout.split("\0")
    return list(zip(fields[::2], fields[1::2]))


def update_permission(config, author, committer, path, status):
    """校验成员更新的 Git 邮箱、目录和变更类型。"""
    match = UPDATE_PATH_RE.fullmatch(path)
    if match is None or status not in ("A", "M"):
        return "path_forbidden"
    member = config.member_by_id(match["member_id"])
    if member is None:
        return "path_forbidden"
    allowed = {str(email).strip().lower() for email in member.git_identities}
    if not {author, committer} <= allowed:
        return "identity_mismatch"
    return None


def commit_identities(repo: Path, base: str, head: str):
    proc = run_git(["log", "--format=%H%x00%ae%x00%ce", base + ".." + head], cwd=repo)
    out = []
    for line in proc.stdout.splitlines():
        parts = line.split("\x00")
        if len(parts) == 3:
            out.append({"sha": parts[0], "author": parts[1].strip().lower(), "committer": parts[2].strip().lower()})
    return out


def file_at_ref(repo: Path, ref: str, path: str):
    proc = run_git(["show", "%s:%s" % (ref, path)], cwd=repo, check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout


def main():
    parser = argparse.ArgumentParser(description="team-progress 成员更新推送前校验")
    parser.add_argument("--repo", required=True, help="数据仓库本地工作区路径")
    parser.add_argument("--base", required=True, help="基线引用（如 origin/<默认分支>）")
    parser.add_argument("--head", default="HEAD", help="准备推送的本地提交（默认 HEAD）")
    parser.add_argument("--pr-author", dest="pr_author", help="兼容旧流程：额外校验 PR 作者账号")
    parser.add_argument("--at", help="校验时点日期 YYYY-MM-DD（默认：团队时区当日；测试可覆盖）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    violations = []
    checks = []

    def ok(name, detail):
        checks.append({"check": name, "result": "OK", "detail": detail})

    def fail(name, code, detail):
        violations.append({"check": name, "code": code, "detail": detail})

    try:
        if args.pr_author is None and run_git(
            ["merge-base", "--is-ancestor", args.base, args.head], cwd=repo, check=False
        ).returncode:
            raise ConfigError("本地提交未基于远端默认分支，请先拉取并 rebase。")
        base_config = run_git(["show", f"{args.base}:team.yaml"], cwd=repo).stdout
        config = parse_team_config(base_config)
        at_date = None
        if args.at:
            if not DATE_RE.match(args.at):
                raise ConfigError("--at 须为 YYYY-MM-DD")
            from datetime import date as _date

            at_date = _date.fromisoformat(args.at)
        else:
            at_date = today_in_zone(config.timezone)
        current_period = period_start_for(at_date, config.cadence)

        changes = changed_files(repo, args.base, args.head)
        files = [p for _, p in changes]
        invalid_changes = {p for status, p in changes if status not in ("A", "M")}
        commits = commit_identities(repo, args.base, args.head)
        if args.pr_author is None:
            for commit in commits:
                if len(run_git(["rev-list", "--parents", "-n", "1", commit["sha"]], cwd=repo).stdout.split()) > 2:
                    fail("path", "path_forbidden", "成员更新需用线性提交，请先 rebase。")
                for status, path in changed_files(repo, None, commit["sha"]):
                    reason = update_permission(config, commit["author"], commit["committer"], path, status)
                    if reason:
                        fail("path" if reason == "path_forbidden" else "identity", reason,
                             "提交 %s 不能修改 %s（%s）" % (commit["sha"][:12], path, status))
        if not files:
            ok("empty", "无变更文件，无需校验")
        else:
            member_id = None
            # ---- 1) 路径白名单 ----
            for f in files:
                m = UPDATE_PATH_RE.match(f)
                if not m:
                    fail("path", "path_forbidden", "变更文件越界: %s（仅允许 members/<本人>/updates/<期起始日>.md）" % f)
                    continue
                if f in invalid_changes:
                    fail("path", "path_forbidden",
                         "成员提交只能新增或修改 updates 文件: %s（撤回需负责人处理）" % f)
                    continue
                if config.member_by_id(m.group("member_id")) is None:
                    fail("path", "path_forbidden", "member_id 不在名册: %s" % m.group("member_id"))
                    continue
                if member_id is None:
                    member_id = m.group("member_id")
                elif member_id != m.group("member_id"):
                    fail("path", "path_forbidden", "不得同时修改多个成员的目录: %s vs %s" % (member_id, m.group("member_id")))

            if member_id is None:
                ok("path", "无可校验的本人更新文件（其余违规见上）")
            else:
                ok("path", "变更文件均位于 members/%s/updates/ 内" % member_id)

                member = config.member_by_id(member_id)

                # ---- 2) 提交身份 ----
                if member is not None:
                    if args.pr_author is not None and args.pr_author not in member.accounts:
                        fail("identity", "identity_mismatch",
                             "PR 作者 %r 不是 %s 的绑定账号（名册 accounts: %s）"
                             % (args.pr_author, member_id, ", ".join(member.accounts)))
                    elif args.pr_author is not None:
                        ok("identity", "PR 作者账号 %s ∈ 名册 accounts" % args.pr_author)

                    if args.pr_author is not None:
                        allowed = {str(e).strip().lower() for e in member.git_identities}
                        for commit in commits:
                            if not {commit["author"], commit["committer"]} <= allowed:
                                fail("identity", "identity_mismatch",
                                     "提交 %s 的作者或提交者邮箱不在 %s 的 git_identities"
                                     % (commit["sha"][:12], member_id))
                    if not any(v["code"] == "identity_mismatch" for v in violations):
                        ok("identity", "区间内全部 commit 的 author/committer 邮箱 ∈ git_identities")

                # ---- 3) 字段校验 ----
                goals_raw = file_at_ref(repo, args.base, "members/%s/goals.md" % member_id)
                goals = parse_goals_text(goals_raw or "") if goals_raw is not None else []
                goals_by_id = {g["id"]: g for g in goals}

                update_files = [f for f in files if UPDATE_PATH_RE.fullmatch(f) and f not in invalid_changes]
                for f in update_files:
                    text = file_at_ref(repo, args.head, f)
                    if text is None:
                        continue  # 该文件被删除：跳过内容校验
                    date_part = UPDATE_PATH_RE.match(f).group("date")
                    try:
                        from datetime import date as _date

                        file_date = _date.fromisoformat(date_part)
                    except ValueError:
                        fail("period", "period_mismatch", "文件名日期非法: %s" % f)
                        continue
                    expected = period_start_for(at_date, config.cadence)
                    if date_part != expected.isoformat():
                        fail("period", "period_mismatch",
                             "文件名 %s 不是当前更新期的期起始日 %s（%s）" % (f, expected.isoformat(), config.timezone))
                    try:
                        update = parse_update_text(text)
                    except TeamProgressError as exc:
                        fail("field", "missing_section", "%s 解析失败: %s" % (f, redact(str(exc))))
                        continue
                    if update["member"] is None or str(update["member"]) != member_id:
                        fail("identity", "identity_mismatch",
                             "%s 头部 member=%r 与路径 member_id=%s 不一致" % (f, update["member"], member_id))
                    if update["period"] is not None and str(update["period"]) != date_part:
                        fail("period", "period_mismatch",
                             "%s 头部 period=%r 与文件名日期 %s 不一致" % (f, update["period"], date_part))
                    if not update["goals"]:
                        fail("field", "missing_section", "%s 未关联任何目标（goals ≥1）" % f)
                    for goal_id in update["goals"]:
                        goal = goals_by_id.get(goal_id)
                        if goal is None:
                            fail("field", "goal_not_found", "%s 关联目标 %s 不在本人 goals.md" % (f, goal_id))
                        elif goal["status"] == "closed":
                            fail("field", "goal_closed",
                                 "%s 关联目标 %s 已关闭（closed；done 允许用于收尾记录）" % (f, goal_id))
                    for section in ("进展", "下一步"):
                        if not update["sections"].get(section):
                            fail("field", "missing_section", "%s 的「%s」必填且不能为空或占位符" % (f, section))
                if not any(v["code"] == "missing_section" for v in violations):
                    ok("field", "字段校验通过（进展/下一步非空、目标均有效）")

        result = {
            "repo": str(repo),
            "base": args.base,
            "head": args.head,
            "pr_author": args.pr_author,
            "violations": violations,
            "checks": checks,
            "decision": "pass" if not violations else "reject",
        }
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            for c in checks:
                print("[OK]   %s: %s" % (c["check"], c["detail"]))
            for v in violations:
                print("[FAIL] %s: %s: %s" % (v["check"], v["code"], v["detail"]))
            print("结论: %s" % ("通过（exit 0）" if not violations else "拒绝（exit 1）"))
        return 0 if not violations else 1
    except TeamProgressError as exc:
        print("错误: %s" % redact(str(exc)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
