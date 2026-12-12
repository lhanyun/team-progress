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
  - 报告文件不含易变字段（生成时间只存 _state.json），因此同周期、无新内容提交
    重跑时 weekly/<期>.md 字节一致（AC 证据：cmp / SHA-256）。
  - 读取失败：保留最近成功报告不动，错误写入 _state.json 的 last_error（N2）。
  - 按 Git 增量检查成员进度提交的邮箱、路径和删除操作。

用法：
  render_weekly.py --repo <path> [--at YYYY-MM-DD] [--period YYYY-MM-DD]
                   [--previous-period] [--source-ref HEAD] [--dry-run] [--json]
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
from check_update import changed_files, update_permission  # noqa: E402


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


def member_commits(repo: Path, baseline: str, c_t: str):
    """提交明细区间 (baseline, C_t] 的 members/ 非合并提交（N3）。"""
    rng = ("%s..%s" % (baseline, c_t)) if baseline else c_t
    proc = run_git(["log", "--no-merges", "--format=%H%x00%ae%x00%ce%x00%s", rng, "--", "members/"], cwd=repo)
    out = []
    for line in proc.stdout.splitlines():
        parts = line.split("\x00", 3)
        if len(parts) == 4:
            sha, author, committer, subject = parts
            out.append({"sha": sha, "email": author.strip().lower(),
                        "committer": committer.strip().lower(), "subject": subject})
    return out


def audit_updates(repo, config, commits):
    """检查已推送的进度提交。老师单独维护 goals.md 等提交不计入。"""
    checked = flagged = 0
    warnings = []
    for commit in commits:
        sha = commit["sha"]
        changes = changed_files(repo, None, sha)
        if not any(path.startswith("members/") and "/updates/" in path
                   and not path.endswith("/updates/README.md") for _, path in changes):
            continue
        checked += 1
        reasons = [(update_permission(config, commit["email"], commit["committer"], path, status), path)
                   for status, path in changes]
        if any(reason for reason, _ in reasons):
            flagged += 1
            for reason, path in reasons:
                if reason:
                    warnings.append("- WARN: %s · %s · %s" % (reason, sha[:10], path))
    return ["- 成员进度提交审计: %d 项，%d 项需复核" % (checked, flagged), *warnings]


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
        goals_by_id = {g["id"]: g for g in member_updates["goals"]}
        for goal in member_updates["goals"]:
            agg = member_updates["per_goal"].get(goal["id"], {"进展": [], "产出": [], "阻塞": []})
            lines.append("#### %s · %s" % (goal["id"], goal["title"] or "（未命名目标）"))
            lines.append("- 状态: %s ｜ 期限: %s" % (goal.get("status", "active"), goal.get("due") or "无"))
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
        lines.append("-（区间内无 members/ 提交）")
    lines.append("")

    lines.append("## 诊断")
    lines.append("")
    lines.extend(audit_lines)
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main():
    parser = argparse.ArgumentParser(description="team-progress 组周报渲染")
    parser.add_argument("--repo", required=True, help="数据仓库本地工作区路径（运行前先按推送协议取回 origin/<默认分支>）")
    parser.add_argument("--at", help="时点日期 YYYY-MM-DD（默认：团队时区当日；用于确定当前周期）")
    period_group = parser.add_mutually_exclusive_group()
    period_group.add_argument("--period", help="直接指定期起始日 YYYY-MM-DD（须为真实周期起点，如周一）")
    period_group.add_argument("--previous-period", action="store_true", help="生成上一完整周期的周报")
    parser.add_argument("--source-ref", default="HEAD", help="版本基线引用（默认 HEAD；宿主先取回 origin/<默认分支>）")
    parser.add_argument("--audit", help=argparse.SUPPRESS)  # 旧调度参数兼容，审计直接读取 Git
    parser.add_argument("--dry-run", action="store_true", help="只渲染不写文件")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出摘要")
    args = parser.parse_args()

    # W7：与其他脚本一致，启动即注册宿主注入的密钥值（周报虽不直接调腾讯 MCP，
    # 但审计/诊断输出可能携带错误文本，统一在进程内注册）
    register_secrets()

    repo = Path(args.repo).resolve()
    period_key = None
    try:
        revision = run_git(["rev-parse", "--verify", f"{args.source_ref}^{{commit}}"], cwd=repo).stdout.strip()
        c_t = latest_content_commit(repo, revision)
        config_text = file_at(repo, c_t, "team.yaml") if c_t else None
        if config_text is None:
            raise TeamProgressError("所选内容版本缺少 team.yaml")
        config = parse_team_config(config_text)
        if args.period:
            if not DATE_RE.match(args.period):
                raise TeamProgressError("--period 须为 YYYY-MM-DD")
            period = date.fromisoformat(args.period)
        else:
            at = date.fromisoformat(args.at) if args.at else today_in_zone(config.timezone)
            period = period_start_for(at, config.cadence)
            if args.previous_period:
                period = period_start_for(period - timedelta(days=1), config.cadence)
        if period != period_start_for(period, config.cadence):
            raise TeamProgressError("%s 不是 %s 节奏下的期起始日（周一）" % (period.isoformat(), config.cadence))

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
        status = run_git(["status", "--porcelain"], cwd=repo)
        for line in status.stdout.splitlines():
            changed = line[3:].strip()
            if changed and is_content_path(changed):
                raise TeamProgressError("工作区内容路径不干净: %s（先提交或暂存）" % changed)

        # 读取 @ C_t：目标、更新、台账
        updates = {}
        blockers = []
        for member in config.members:
            goals_text = file_at(repo, c_t, "members/%s/goals.md" % member.member_id)
            goals = parse_goals_text(goals_text or "")
            update_path = safe_path("members", member.member_id, "updates", period_key + ".md")
            update_text = file_at(repo, c_t, update_path)
            per_goal = {}
            if update_text:
                parsed = parse_update_text(update_text)
                for goal_id in parsed["goals"]:
                    per_goal.setdefault(goal_id, {"进展": [], "产出": [], "阻塞": []})
                for section in ("进展", "产出", "阻塞"):
                    for line in parsed["sections"].get(section, []):
                        if section == "阻塞":
                            blockers.append("[%s] %s" % (member.member_id, line))
                        for goal_id in parsed["goals"]:
                            per_goal[goal_id][section].append(line)
            updates[member.member_id] = {"goals": goals, "per_goal": per_goal, "submitted": bool(update_text)}
        updates["__blockers__"] = blockers

        ledger_text = file_at(repo, c_t, "actions/ledger.md")
        ledger = parse_ledger_text(ledger_text or "")

        # 提交明细（N3）
        commits = member_commits(repo, baseline, c_t) if c_t else []
        email_map = config.email_to_member()
        for c in commits:
            c["member_label"] = email_map.get(c["email"]) or ("未登记:%s" % c["email"])

        audit_lines = audit_updates(repo, config, commits)

        unscheduled = sum(1 for item in ledger if not item["due"] and item["status"] not in ("done", "cancelled"))

        report = render_report(config, period, c_t, baseline, updates, ledger, commits, audit_lines, unscheduled)
        report_sha = hashlib.sha256(report.encode("utf-8")).hexdigest()
        report_rel = safe_path("weekly", period_key + ".md")
        report_path = repo / report_rel

        if args.dry_run:
            if args.json:
                print(json.dumps({
                    "period": period_key, "source_commit": c_t, "baseline_commit": baseline or None,
                    "report": report_rel, "sha256": report_sha, "dry_run": True,
                }, ensure_ascii=False, indent=2))
            else:
                print(report)
                print("（dry-run）%s sha256=%s 源commit=%s 基线=%s" % (report_rel, report_sha[:16], c_t, baseline or "仓库起点"))
            return 0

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
        }
        periods[period_key] = new_entry
        state["periods"] = dict(sorted(periods.items()))
        write_json_atomic(state_path, state)

        if args.json:
            print(json.dumps({
                "period": period_key, "source_commit": c_t, "baseline_commit": baseline or None,
                "report": report_rel, "sha256": report_sha, "last_attempt": now,
            }, ensure_ascii=False, indent=2))
        else:
            print("已生成 %s（源 commit %s，基线 %s，sha256 %s）"
                  % (report_rel, c_t, baseline or "仓库起点", report_sha[:16]))
        return 0
    except (TeamProgressError, ValueError) as exc:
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
