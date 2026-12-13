#!/usr/bin/env python3
"""成员更新推送前校验（references/member-updates.md）。

按路径识别成员：只接受同一个已登记成员在当期的更新文件新增或修改。
读取名册与目标，检查内容完整度。退出码 0 通过、1 有违规、2 配置或运行失败。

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
    ConfigError,
    TeamProgressError,
    parse_team_config,
    parse_goals_text,
    parse_update_text,
    period_start_for,
    redact,
    run_git,
    today_in_zone,
    validate_date,
)

UPDATE_PATH_RE = re.compile(
    r"^members/(?P<member_id>[a-z0-9][a-z0-9-]{0,31})/updates/(?P<date>\d{4}-\d{2}-\d{2})\.md$"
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


def update_path_allowed(config, path, status):
    """仅接受名册中的成员更新路径，且不能删除或替换文件类型。"""
    match = UPDATE_PATH_RE.fullmatch(path)
    return bool(match and status in ("A", "M") and config.member_by_id(match["member_id"]))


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
    parser.add_argument("--pr-author", help=argparse.SUPPRESS)  # 旧调用仍可传入，按路径归属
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
        if run_git(["merge-base", "--is-ancestor", args.base, args.head], cwd=repo, check=False).returncode:
            raise ConfigError("本地提交未基于远端默认分支，请先拉取并 rebase。")
        base_config = run_git(["show", f"{args.base}:team.yaml"], cwd=repo).stdout
        config = parse_team_config(base_config)
        at = validate_date(args.at) if args.at else today_in_zone(config.timezone)
        current_period = period_start_for(at, config.cadence).isoformat()

        # 检查每笔待推送提交，避免先写越界文件、再删除时被净差异掩盖。
        history = run_git(["rev-list", "--parents", f"{args.base}..{args.head}"], cwd=repo)
        members = set()
        for commit in history.stdout.splitlines():
            sha, *parents = commit.split()
            if len(parents) > 1:
                fail("path", "path_forbidden", "成员更新需用线性提交，请先 rebase。")
                continue
            for status, path in changed_files(repo, None, sha):
                if not update_path_allowed(config, path, status):
                    fail("path", "path_forbidden", "提交 %s 不能修改 %s（%s）" % (sha[:12], path, status))
                    continue
                members.add(UPDATE_PATH_RE.fullmatch(path)["member_id"])
        if len(members) > 1:
            fail("path", "path_forbidden", "一个待推送范围只能包含一个成员的更新目录。")

        # 内容按最终准备推送的文件版本检查。
        for status, path in changed_files(repo, args.base, args.head):
            if not update_path_allowed(config, path, status):
                continue
            match = UPDATE_PATH_RE.fullmatch(path)
            member_id, period = match["member_id"], match["date"]
            if period != current_period:
                fail("period", "period_mismatch", "%s 须以本期起始日 %s 命名" % (path, current_period))
            try:
                update = parse_update_text(file_at_ref(repo, args.head, path) or "")
            except TeamProgressError as exc:
                fail("field", "missing_section", "%s 解析失败: %s" % (path, redact(str(exc))))
                continue
            if update["member"] is not None and str(update["member"]) != member_id:
                fail("path", "path_forbidden", "%s 的 member 与目录不一致" % path)
            if update["period"] is not None and str(update["period"]) != period:
                fail("period", "period_mismatch", "%s 的 period 与文件名日期不一致" % path)

            goals = file_at_ref(repo, args.base, f"members/{member_id}/goals.md")
            goals_by_id = {goal["id"]: goal for goal in parse_goals_text(goals or "")}
            if not update["goals"]:
                fail("field", "missing_section", "%s 未关联任何目标（goals ≥1）" % path)
            for goal_id in update["goals"]:
                goal = goals_by_id.get(goal_id)
                if goal is None:
                    fail("field", "goal_not_found", "%s 关联目标 %s 不在该目录的 goals.md" % (path, goal_id))
                elif goal["status"] == "closed":
                    fail("field", "goal_closed", "%s 关联目标 %s 已关闭" % (path, goal_id))
            for section in ("进展", "下一步"):
                if not update["sections"].get(section):
                    fail("field", "missing_section", "%s 的「%s」须填写实际内容" % (path, section))

        if not violations:
            ok("updates", "路径、周期和内容校验通过" if members else "无待推送的更新")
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
