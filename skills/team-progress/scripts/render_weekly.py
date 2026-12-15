#!/usr/bin/env python3
"""组周报渲染（references/weekly-report.md）。

核心口径：
  - 源 commit C_t = source-ref 上最近一次触及「内容路径」的提交；
    内容路径 = team.yaml | members/** | actions/** | meetings/**，
    其中 meetings/_state.json 与 weekly/_state.json 是状态文件，按文件精确排除，
    weekly/ 与状态文件的提交不参与版本判定（M6）。
  - 按周期保存基线（M1）：weekly/_state.json 的 periods[<期起始日>].baseline_commit；
    同周期重跑复用该周期 baseline_commit，不取上一轮 source_commit；
    新周期 baseline_commit = 上一周期的 last_source_commit；首次为仓库起点。
  - 定时模式先同步 Git，再把周报写到响应；仅保存 weekly/_state.json。
  - 同周期与内容版本下，报告正文一致。
  - 读取失败：保留最近成功报告不动，错误写入 _state.json 的 last_error（N2）。
  - 按 Git 增量定位变更的成员进度文件，并检查路径和删除操作。

用法：
  render_weekly.py --repo <path> [--at YYYY-MM-DD] [--period YYYY-MM-DD]
                   [--previous-period] [--scheduled | --source-ref HEAD] [--dry-run] [--json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    DATE_RE,
    WEEKLY_STATE,
    TeamProgressError,
    is_content_path,
    parse_team_config,
    parse_symref_head,
    next_period_start,
    parse_goals_text,
    parse_ledger_text,
    parse_update_text,
    period_start_for,
    redact,
    run_git,
    today_in_zone,
    utc_now_iso,
    write_json_atomic,
    safe_path,
)
from mcp_call import register_secrets  # noqa: E402
from check_update import UPDATE_PATH_RE, changed_files, update_path_allowed  # noqa: E402


def latest_content_commit(repo: Path, ref: str):
    """内容进入所选分支的最近版本，忽略派生报告和运行状态。"""
    args = ["log", "-1", "--first-parent", "--format=%H", ref, "--",
            "team.yaml", "members/", "actions/", "meetings/", ":(exclude)meetings/_state.json"]
    return run_git(args, cwd=repo).stdout.strip() or None


def file_at(repo: Path, ref: str, path: str):
    proc = run_git(["show", "%s:%s" % (ref, path)], cwd=repo, check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout


def updates_by_member(files, config, period=None):
    """按文件日期选取整周，未指定时取有成员更新的最近一周。"""
    weeks = {}
    registered = {member.folder: member.member_id for member in config.members}
    for path in sorted(files):
        match = UPDATE_PATH_RE.fullmatch(path)
        if not match or match["folder"] not in registered:
            continue
        try:
            day = date.fromisoformat(match["date"])
        except ValueError:
            continue
        week = period_start_for(day, config.cadence)
        if period is None or week == period:
            weeks.setdefault(week, {}).setdefault(registered[match["folder"]], []).append(path)
    return weeks[max(weeks)] if weeks else {}


def member_commits(repo: Path, config, period: date, baseline: str, source_commit: str):
    """以变更的 updates 路径归属提交，且略过 README 和其它脚手架。"""
    revision_range = f"{baseline}..{source_commit}" if baseline else source_commit
    candidates = run_git(["log", "--no-merges", "--format=%H%x00%s", revision_range,
                          "--", "members/"], cwd=repo).stdout.splitlines()
    names = {member.folder: member.name for member in config.members}
    commits, warnings = [], []
    checked = flagged = 0
    for candidate in candidates:
        sha, subject = candidate.split("\x00", 1)
        changes = changed_files(repo, None, sha)
        members = set()
        period_warnings = []
        has_relevant_change = False
        for status, path in changes:
            parts = path.split("/")
            if len(parts) < 4 or parts[0] != "members" or parts[2] != "updates" or parts[3:] == ["README.md"]:
                continue
            match = UPDATE_PATH_RE.fullmatch(path)
            if match is None:
                has_relevant_change = True
                continue
            try:
                update_date = date.fromisoformat(match["date"])
            except ValueError:
                update_date = None
            if update_date is None:
                has_relevant_change = True
                period_warnings.append("- WARN: period_mismatch · %s · %s" % (sha[:10], path))
            elif period_start_for(update_date, config.cadence) == period:
                has_relevant_change = True
                members.add(parts[1])
        if not has_relevant_change:
            continue
        checked += 1
        if members:
            labels = {names.get(folder) or folder for folder in members}
            commits.append({"sha": sha, "member_label": "、".join(sorted(labels)), "subject": subject})
        invalid_paths = [path for status, path in changes if not update_path_allowed(config, path, status)]
        if invalid_paths or period_warnings:
            flagged += 1
            warnings.extend(period_warnings)
            warnings.extend("- WARN: path_forbidden · %s · %s" % (sha[:10], path) for path in invalid_paths)
    return commits, ["- 成员进度提交审计: %d 项，%d 项需复核" % (checked, flagged), *warnings]


def render_report(config, period: date, c_t, baseline, updates, ledger, commits, audit_lines, unscheduled_count):
    """纯函数：仅依赖 (repo@C_t, baseline) 产出确定性文本，不含易变字段（M6）。"""
    tz = config.timezone
    period_end = next_period_start(period, config.cadence)
    period_last_day = date.fromordinal(period_end.toordinal() - 1)
    lines = []
    lines.append("# %s 组周报 · %s ~ %s" % (config.name or "团队", period.isoformat(), period_last_day.isoformat()))
    lines.append("")
    lines.append("- 源 commit: %s" % (c_t or "（无内容提交）"))
    lines.append("- 基线 commit: %s" % (baseline or "仓库起点"))
    lines.append("- 周期: %s 至 %s（%s，%s）" % (period.isoformat(), period_last_day.isoformat(), tz, config.cadence))
    lines.append("")
    lines.append("## 目标进展")
    lines.append("")
    for member in config.members:
        lines.append("### %s（%s）" % (member.name or member.member_id, member.member_id))
        member_updates = updates.get(member.member_id)
        if not member_updates or not member_updates["submitted"]:
            lines.append("- 本期未提交更新")
        if not member_updates:
            lines.append("")
            continue
        for day, note in member_updates["notes"]:
            lines.append("#### %s · 成员更新" % day)
            lines.extend("> " + line for line in note.splitlines())
            lines.append("")
        goals_by_id = {g["id"]: g for g in member_updates["goals"]}
        for goal in member_updates["goals"]:
            agg = member_updates["per_goal"].get(goal["id"], {"进展": [], "产出": [], "阻塞": []})
            lines.append("#### %s · %s" % (goal["id"], goal["title"] or "（未命名目标）"))
            lines.append("- 状态: %s ｜ 期限: %s" % (goal.get("status", "active"), goal.get("due") or "无"))
            if not any(agg.values()) and member_updates["notes"]:
                continue
            lines.append("- 进展: %s" % ("；".join(agg["进展"]) or "无"))
            lines.append("- 产出: %s" % ("；".join(agg["产出"]) or "无"))
            lines.append("")
        for goal_id, agg in member_updates["per_goal"].items():
            if goal_id not in goals_by_id:
                lines.append("#### %s ·（goals.md 中已不存在）" % goal_id)
                lines.append("- 进展: %s" % ("；".join(agg["进展"]) or "无"))
                lines.append("- 产出: %s" % ("；".join(agg["产出"]) or "无"))
                lines.append("")
    lines.append("## 阻塞")
    lines.append("")
    blocked = list(updates.get("__blockers__", []))
    for item in ledger:
        if item["status"] == "blocked":
            blocked.append("[%s] %s（负责人 %s）" % (item["id"], item["item"], item["owner"] or "未指派"))
    if blocked:
        lines.extend("- " + b for b in blocked)
    else:
        lines.append("-（无）")
    lines.append("")

    lines.append("## 逾期")
    lines.append("")
    overdue = []
    for member in config.members:
        member_updates = updates.get(member.member_id) or {}
        for goal in member_updates.get("goals", []):
            status = goal.get("status", "active")
            due = goal.get("due")
            if not due or status in ("done", "closed"):
                continue
            try:
                due_date = date.fromisoformat(due)
            except ValueError:
                continue
            if due_date < period_end:
                days = (period_end - due_date).days
                overdue.append("- %s %s 期限 %s，已逾期 %d 天（状态 %s）" % (goal["id"], goal["title"] or "", due, days, status))
    if overdue:
        lines.extend(overdue)
    else:
        lines.append("-（无）")
    lines.append("")

    lines.append("## 下周期行动")
    lines.append("")
    next_start = period_end
    next_end = next_period_start(next_start, config.cadence)
    actions = []
    for item in ledger:
        due = item.get("due")
        if not due or item["status"] in ("done", "cancelled"):
            continue
        try:
            due_date = date.fromisoformat(due)
        except ValueError:
            continue
        if next_start <= due_date < next_end:
            actions.append("- [%s] %s · 负责人 %s · 期限 %s" % (item["id"], item["item"], item["owner"], due))
    if actions:
        lines.extend(actions)
    else:
        lines.append("-（无）")
    lines.append("")
    lines.append("未排期待办: %d 项" % unscheduled_count)
    lines.append("")

    lines.append("## 提交明细")
    lines.append("")
    if commits:
        for c in commits:
            lines.append("- %s %s %s" % (c["sha"][:10], c["member_label"], c["subject"]))
    else:
        lines.append("-（区间内无成员进度文件提交）")
    lines.append("")

    lines.append("## 诊断")
    lines.append("")
    lines.extend(audit_lines)
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def sync_scheduled_repo(repo):
    """Update a clean default-branch checkout before reading report inputs."""
    status = run_git(["status", "--porcelain"], cwd=repo, timeout=5)
    if status.stdout:
        raise TeamProgressError("定时周报的工作区有未提交修改，请先处理。")
    advertised = run_git(["ls-remote", "--symref", "origin", "HEAD"], cwd=repo, timeout=20)
    branch, sha = parse_symref_head(advertised.stdout)
    if not branch or not sha:
        raise TeamProgressError("无法确认数据仓远端默认分支。")
    current = run_git(["symbolic-ref", "--quiet", "HEAD"], cwd=repo, check=False, timeout=5)
    if current.stdout.strip() != f"refs/heads/{branch}":
        raise TeamProgressError(f"定时周报需在数据仓默认分支 {branch} 的工作区运行。")
    tracking = f"refs/remotes/origin/{branch}"
    run_git(["fetch", "--no-tags", "--no-recurse-submodules", "origin",
             f"+refs/heads/{branch}:{tracking}"], cwd=repo, timeout=20)
    revision = run_git(["rev-parse", "--verify", f"{tracking}^{{commit}}"], cwd=repo, timeout=5).stdout.strip()
    head = run_git(["rev-parse", "--verify", "HEAD"], cwd=repo, timeout=5).stdout.strip()
    if run_git(["merge-base", "--is-ancestor", head, revision], cwd=repo, check=False, timeout=5).returncode:
        raise TeamProgressError("定时周报的分支包含未推送提交或已分叉，请先同步。")
    if head != revision:
        run_git(["merge", "--ff-only", revision], cwd=repo, timeout=15)
    return revision


def render_snapshot(repo, config, period, c_t, baseline):
    """Render from one pinned content snapshot, including paths for the response."""
    tree = run_git(["ls-tree", "-rz", c_t, "--", "members/"], cwd=repo).stdout
    paths = [entry.split("\t", 1)[1] for entry in tree.split("\0") if entry.startswith("100")]
    by_member = updates_by_member(paths, config, period)
    sources = ["team.yaml"]
    updates = {}
    blockers = []
    for member in config.members:
        goals_path = safe_path("members", member.folder, "goals.md")
        goals_text = file_at(repo, c_t, goals_path)
        if goals_text is not None:
            sources.append(goals_path)
        goals = parse_goals_text(goals_text or "")
        per_goal = {}
        notes = []
        submitted = False
        for update_path in by_member.get(member.member_id, []):
            update_text = run_git(["show", f"{c_t}:{update_path}"], cwd=repo).stdout
            parsed = parse_update_text(update_text)
            if not parsed["body"]:
                continue
            sources.append(update_path)
            submitted = True
            if not parsed["goals"] or not any(parsed["sections"].values()):
                notes.append((Path(update_path).stem, parsed["body"]))
            else:
                details = [parsed["extra"]]
                if parsed["sections"]["下一步"]:
                    details.append("下一步：" + "；".join(parsed["sections"]["下一步"]))
                if any(details):
                    notes.append((Path(update_path).stem, "\n".join(details).strip()))
            for goal_id in parsed["goals"]:
                per_goal.setdefault(goal_id, {"进展": [], "产出": [], "阻塞": []})
            for section in ("进展", "产出", "阻塞"):
                for line in parsed["sections"].get(section, []):
                    if section == "阻塞":
                        blockers.append("[%s] %s" % (member.member_id, line))
                    for goal_id in parsed["goals"]:
                        per_goal[goal_id][section].append(line)
        updates[member.member_id] = {"goals": goals, "per_goal": per_goal, "submitted": submitted, "notes": notes}
    updates["__blockers__"] = blockers

    ledger_text = file_at(repo, c_t, "actions/ledger.md")
    if ledger_text is not None:
        sources.append("actions/ledger.md")
    ledger = parse_ledger_text(ledger_text or "")

    # Git 变更来自区间，进度正文始终来自已固定的本期文件。
    commits, audit_lines = member_commits(repo, config, period, baseline, c_t)

    unscheduled = sum(1 for item in ledger if not item["due"] and item["status"] not in ("done", "cancelled"))

    report = render_report(config, period, c_t, baseline, updates, ledger, commits, audit_lines, unscheduled)
    return report, sources


def with_source_files(report, paths):
    files = "\n".join("- `%s`" % path for path in paths)
    return report + "\n## 查看详情\n\n在上方源提交中查看这些 Git 文件：\n\n" + files + "\n"


def print_scheduled_report(args, report, period, commit, sha):
    if args.json:
        print(json.dumps({"period": period, "source_commit": commit, "sha256": sha,
                          "text": report, "dry_run": args.dry_run}, ensure_ascii=False))
    else:
        print(report, end="")


def main():
    parser = argparse.ArgumentParser(description="team-progress 组周报渲染")
    parser.add_argument("--repo", required=True, help="数据仓库本地工作区路径")
    parser.add_argument("--at", help="时点日期 YYYY-MM-DD（默认：团队时区当日；用于确定当前周期）")
    period_group = parser.add_mutually_exclusive_group()
    period_group.add_argument("--period", help="指定周内任意日期 YYYY-MM-DD")
    period_group.add_argument("--previous-period", action="store_true", help="生成上一完整周期的周报")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--source-ref", help="手动导出读取的版本引用，默认 HEAD")
    source.add_argument("--scheduled", action="store_true", help="先拉取远端默认分支，直接输出周报正文")
    parser.add_argument("--audit", help=argparse.SUPPRESS)  # 旧调度参数兼容，审计直接读取 Git
    parser.add_argument("--dry-run", action="store_true", help="渲染后不落盘周报或周期状态")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出摘要")
    args = parser.parse_args()

    # W7：与其他脚本一致，启动即注册宿主注入的密钥值（周报虽不直接调腾讯 MCP，
    # 但审计/诊断输出可能携带错误文本，统一在进程内注册）
    register_secrets()

    repo = Path(args.repo).resolve()
    period_key = None
    try:
        if args.scheduled:
            revision = sync_scheduled_repo(repo)
        else:
            ref = args.source_ref or "HEAD"
            revision = run_git(["rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=repo).stdout.strip()
        c_t = latest_content_commit(repo, revision)
        config_text = file_at(repo, c_t, "team.yaml") if c_t else None
        if config_text is None:
            raise TeamProgressError("所选内容版本缺少 team.yaml")
        config = parse_team_config(config_text)
        if args.period:
            if not DATE_RE.match(args.period):
                raise TeamProgressError("--period 须为 YYYY-MM-DD")
            period = period_start_for(date.fromisoformat(args.period), config.cadence)
        else:
            at = date.fromisoformat(args.at) if args.at else today_in_zone(config.timezone)
            period = period_start_for(at, config.cadence)
            cadence = (config.raw.get("team") or {}).get("cadence")
            scheduled_period = cadence.get("weekly_report_period", "previous") if isinstance(cadence, dict) else "previous"
            if args.previous_period or (args.scheduled and scheduled_period != "current"):
                period = period_start_for(period - timedelta(days=1), config.cadence)

        state_path = repo / WEEKLY_STATE
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"periods": {}}
        periods = state.get("periods") or {}
        period_key = period.isoformat()

        # 基线口径（M1）
        prev_entry = None
        for key in sorted(periods):
            if key < period_key:
                prev_entry = periods[key]
        entry = periods.get(period_key) or {}
        baseline = entry.get("baseline_commit", (prev_entry or {}).get("last_source_commit")) or ""

        # 工作区必须干净（内容路径），保证读取 == C_t 内容
        status = run_git(["status", "--porcelain", "-z", "--no-renames"], cwd=repo)
        for line in status.stdout.split("\0"):
            changed = line[3:]
            if changed and is_content_path(changed):
                raise TeamProgressError("工作区内容路径不干净: %s（先提交或暂存）" % changed)

        report, sources = render_snapshot(repo, config, period, c_t, baseline)
        if args.scheduled:
            report = redact(with_source_files(report, sources))
        report_sha = hashlib.sha256(report.encode("utf-8")).hexdigest()
        report_rel = safe_path("weekly", period_key + ".md")
        report_path = repo / report_rel

        if args.dry_run:
            if args.scheduled:
                print_scheduled_report(args, report, period_key, c_t, report_sha)
            elif args.json:
                print(json.dumps({
                    "period": period_key, "source_commit": c_t, "baseline_commit": baseline or None,
                    "report": report_rel, "sha256": report_sha, "dry_run": True,
                }, ensure_ascii=False, indent=2))
            else:
                print(report)
                print("（dry-run）%s sha256=%s 源commit=%s 基线=%s" % (report_rel, report_sha[:16], c_t, baseline or "仓库起点"))
            return 0

        if not args.scheduled:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(report, encoding="utf-8")

        now = utc_now_iso()
        new_entry = {
            "period_start": period_key,
            "baseline_commit": baseline or None,
            "last_source_commit": c_t,
            "last_attempt": now,
            "last_error": None,
            "last_success": {"generated_at": now},
            "output": "response" if args.scheduled else "file",
        }
        periods[period_key] = new_entry
        state["periods"] = dict(sorted(periods.items()))
        write_json_atomic(state_path, state)

        if args.scheduled:
            print_scheduled_report(args, report, period_key, c_t, report_sha)
        elif args.json:
            print(json.dumps({
                "period": period_key, "source_commit": c_t, "baseline_commit": baseline or None,
                "report": report_rel, "sha256": report_sha, "last_attempt": now,
            }, ensure_ascii=False, indent=2))
        else:
            print("已生成 %s（源 commit %s，基线 %s，sha256 %s）"
                  % (report_rel, c_t, baseline or "仓库起点", report_sha[:16]))
        return 0
    except (TeamProgressError, OSError, ValueError) as exc:
        message = redact(str(exc))
        if not args.dry_run and period_key is not None:
            # 失败恢复（N2）：保留最近成功周报，只把错误写入状态文件
            try:
                state_path = repo / WEEKLY_STATE
                state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"periods": {}}
                periods = state.get("periods") or {}
                entry = periods.get(period_key) or {}
                entry.update({
                    "period_start": period_key,
                    "last_attempt": utc_now_iso(),
                    "last_error": message,
                })
                entry.setdefault("baseline_commit", None)
                entry.setdefault("last_source_commit", None)
                periods[period_key] = entry
                state["periods"] = dict(sorted(periods.items()))
                write_json_atomic(state_path, state)
            except Exception:  # noqa: BLE001
                pass
        print("错误: %s（最近成功周报未改动）" % message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
