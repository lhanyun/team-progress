#!/usr/bin/env python3
"""Read the latest committed team-progress snapshot from the data repository."""

import argparse
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from common import (
    GitError, TeamProgressError, WEEKLY_STATE, load_json, parse_goals_text, parse_ledger_text, parse_team_config,
    parse_update_text, period_start_for, redact, run_git, validate_date, validate_record_id, write_json_atomic,
)
from check_update import UPDATE_PATH_RE
from render_weekly import render_snapshot, updates_by_member, with_source_files


PERIOD = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
WEEKLY = re.compile(rf"weekly/({PERIOD})\.md")
LEDGER = "actions/ledger.md"


def snapshot(path, ref="HEAD"):
    revision = run_git(["rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=path, check=False, timeout=5)
    if revision.returncode:
        return None
    commit = revision.stdout.strip()
    entries = run_git(["ls-tree", "-rz", commit], cwd=path, timeout=5).stdout.split("\0")
    files = {entry.split("\t", 1)[1] for entry in entries if entry.startswith("100")}
    if {"team.yaml", LEDGER} <= files:
        return path, commit, files
    return None


def local_snapshot(path):
    if not path.is_dir():
        return None
    git_root = run_git(["rev-parse", "--show-toplevel"], cwd=path, check=False, timeout=5)
    if git_root.returncode or Path(git_root.stdout.strip()).resolve() != path:
        return None
    return snapshot(path)


@contextmanager
def refresh_snapshot(repo):
    if run_git(["remote", "get-url", "origin"], cwd=repo, check=False, timeout=5).returncode:
        raise TeamProgressError("数据仓没有 origin 远端。请配置远端，或明确使用 --local 查询本地版本。")

    # Fetch the server's HEAD in one request. A per-query ref keeps concurrent
    # queries and scheduled pulls from sharing FETCH_HEAD or moving a checkout.
    ref = f"refs/team-progress/query/{uuid4().hex}"
    try:
        try:
            run_git(["fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                     "--refmap=", "origin", f"HEAD:{ref}"], cwd=repo, timeout=20)
        except GitError as exc:
            raise TeamProgressError(f"刷新数据仓失败。请检查网络或 Git 远端读取权限。{exc}") from exc
        refreshed = snapshot(repo, ref)
        if refreshed is None:
            raise TeamProgressError("远端默认分支缺少 team.yaml 或 actions/ledger.md，请核对数据仓和初始化状态。")
        yield refreshed
    finally:
        run_git(["update-ref", "-d", ref], cwd=repo, check=False, timeout=5)


def locate(repo, binding):
    if repo is not None or binding.exists():
        value = repo if repo is not None else load_json(binding, None)
        if isinstance(value, str) and value and (result := local_snapshot(Path(value).expanduser().resolve())):
            return result
        raise TeamProgressError("已指定的数据仓无效。请提供正确的本地克隆路径，再运行 bind。")

    cwd = Path.cwd().resolve()
    git_root = run_git(["rev-parse", "--show-toplevel"], cwd=cwd, check=False, timeout=5)
    if git_root.returncode == 0:
        result = snapshot(Path(git_root.stdout.strip()).resolve())
        if result:
            return result
    result = local_snapshot((cwd / "team-progress-data").resolve())
    if result:
        return result
    raise TeamProgressError("没有找到已绑定的数据仓。请提供本地克隆路径，再运行 bind。")


def dated_files(files, pattern, period):
    matches = [(match[1], path) for path in files if (match := pattern.fullmatch(path))]
    if not matches:
        return []
    selected = period or max(date for date, _ in matches)
    return sorted(path for date, path in matches if date == selected)


def read_file(repo, commit, path):
    return run_git(["show", f"{commit}:{path}"], cwd=repo, timeout=5).stdout


def select_files(args, files, config):
    if args.mode == "actions":
        return [LEDGER]
    if args.mode == "meeting":
        path = f"meetings/{args.record}.md"
        return [path] if path in files else []
    if args.mode == "weekly":
        week = period_start_for(validate_date(args.period), "weekly") if args.period else None
        return dated_files(files, WEEKLY, week.isoformat() if week else None)
    period = period_start_for(validate_date(args.period), config.cadence) if args.period else None
    if args.mode == "member":
        member = config.member_by_id(args.member)
        if not member:
            matches = [item for item in config.members if item.name == args.member]
            if len(matches) != 1:
                raise TeamProgressError("成员姓名没有唯一匹配。请提供 member_id。")
            member = matches[0]
        files = [path for path in files if path.startswith(f"members/{member.folder}/")]
    grouped = updates_by_member(files, config, period)
    paths = [path for group in grouped.values() for path in group]
    if args.mode == "member":
        return paths
    week = period.isoformat() if period else None
    return dated_files(files, WEEKLY, week) + paths + [LEDGER]


def answer_data(args, repo, commit, files, source):
    response_runs = {}
    if args.mode in ("recent", "weekly") and WEEKLY_STATE in files:
        state = json.loads(read_file(repo, commit, WEEKLY_STATE))
        response_runs = {
            f"weekly/{period}.md": entry for period, entry in (state.get("periods") or {}).items()
            if isinstance(entry, dict) and entry.get("output") == "response"
            and entry.get("last_success") and entry.get("last_source_commit")
        }
    team = None
    if args.mode in ("recent", "member"):
        team = parse_team_config(read_file(repo, commit, "team.yaml"))
    paths = select_files(args, files | response_runs.keys(), team)
    documents = []
    members = {}
    for path in paths:
        if path in response_runs:
            entry = response_runs[path]
            period = validate_date(WEEKLY.fullmatch(path)[1])
            source_commit = entry["last_source_commit"]
            config = parse_team_config(read_file(repo, source_commit, "team.yaml"))
            report, source_paths = render_snapshot(repo, config, period, source_commit, entry.get("baseline_commit"))
            raw = with_source_files(report, source_paths)
            document = {"path": WEEKLY_STATE, "period": period.isoformat(),
                        "source_commit": source_commit, "source_paths": source_paths}
        else:
            raw = read_file(repo, commit, path)
            document = {"path": path}
        match = UPDATE_PATH_RE.fullmatch(path)
        if match:
            member = team.member_by_folder(match["folder"])
            member_id = member.member_id
            document["member_id"] = member_id
            if member_id not in members:
                goal_path = f"members/{member.folder}/goals.md"
                goals = parse_goals_text(read_file(repo, commit, goal_path)) if goal_path in files else []
                members[member_id] = {
                    "name": redact(member.name or member_id),
                    "goals": {goal["id"]: redact(goal["title"]) for goal in goals if goal["title"]},
                }
        limit = 2000 if args.mode == "recent" and match else 8000
        documents.append({**document, "text": redact(raw[:limit]), "truncated": len(raw) > limit})
    return {
        "source": source,
        "commit": commit,
        "documents": documents,
        "members": members,
        "omitted_files": 0,
    }


def brief_answer_data(result):
    """日常问答只给 Agent 业务内容，完整模式保留来源和诊断。"""
    entries = []
    for doc in result["documents"]:
        path = doc["path"]
        text = doc["text"]
        match = UPDATE_PATH_RE.fullmatch(path)
        if match:
            member = result["members"][doc["member_id"]]
            update = parse_update_text(text)
            goals = member["goals"]
            linked = [goals[key] for key in update["goals"] if key in goals]
            entry = {"name": member["name"], "date": match["date"], "update": update["body"]}
            if linked:
                entry["linked_goals"] = linked
            elif goals:
                entry["possible_goals"] = list(goals.values())
        elif path.startswith("weekly/"):
            body = text.split("\n## 提交明细\n", 1)[0]
            body = "\n".join(line for line in body.splitlines()
                             if not line.startswith(("- 源 commit:", "- 基线 commit:")))
            entry = {"weekly": body}
        elif path == LEDGER:
            entry = {"actions": [
                {key: action[key] for key in ("id", "item", "owner", "due", "status")}
                for action in parse_ledger_text(text)
            ]}
        else:
            entry = {"meeting": text}
        if doc["truncated"]:
            entry["partial"] = True
        entries.append(entry)
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("bind", "recent", "weekly", "member", "actions", "meeting"))
    parser.add_argument("--repo", help="本地数据仓克隆路径")
    parser.add_argument("--period", help="周内任意日期 YYYY-MM-DD")
    parser.add_argument("--member", help="成员姓名或 ID")
    parser.add_argument("--record", help="会议记录 ID")
    parser.add_argument("--brief", action="store_true", help="日常问答仅输出业务内容")
    parser.add_argument("--local", action="store_true", help="明确只读本地 HEAD，跳过远端刷新")
    args = parser.parse_args()
    if args.mode == "bind" and not args.repo:
        parser.error("bind 需要 --repo")
    if args.mode == "member" and not args.member:
        parser.error("member 需要 --member")
    if args.mode == "meeting" and not args.record:
        parser.error("meeting 需要 --record")

    binding = Path.home() / ".team-progress" / "data-repo.json"
    os.environ["GIT_NO_LAZY_FETCH"] = "1"
    try:
        if args.period:
            validate_date(args.period)
        if args.record:
            validate_record_id(args.record)
        repo, commit, files = locate(args.repo, binding)
        if args.mode == "bind":
            binding.parent.mkdir(parents=True, exist_ok=True)
            write_json_atomic(binding, str(repo))
            print(json.dumps({"repo": str(repo), "commit": commit}, ensure_ascii=False))
            return 0

        if args.local:
            result = answer_data(args, repo, commit, files, "local")
        else:
            with refresh_snapshot(repo) as (repo, commit, files):
                result = answer_data(args, repo, commit, files, "remote")
        if args.brief:
            result = brief_answer_data(result)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, TeamProgressError) as exc:
        print(redact(str(exc)), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
