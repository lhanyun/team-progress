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
    GitError, TeamProgressError, WEEKLY_STATE, load_json, load_yaml_text, parse_team_config, redact, run_git,
    validate_date, validate_member_id, validate_record_id, write_json_atomic,
)
from render_weekly import render_snapshot, with_source_files


PERIOD = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
WEEKLY = re.compile(rf"weekly/({PERIOD})\.md")
UPDATE = re.compile(rf"members/[a-z0-9][a-z0-9-]{{0,31}}/updates/({PERIOD})\.md")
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


def resolve_member(repo, commit, query):
    config = load_yaml_text(read_file(repo, commit, "team.yaml"))
    if not isinstance(config, dict):
        raise TeamProgressError("team.yaml 顶层结构须为映射。")
    members = config.get("members") or []
    if not isinstance(members, list) or any(
        not isinstance(member, dict) or not isinstance(member.get("member_id"), str)
        for member in members
    ):
        raise TeamProgressError("team.yaml 的成员名册格式无效。")
    if any(member["member_id"] == query for member in members):
        return query
    matches = [member["member_id"] for member in members if member.get("name") == query]
    if len(matches) != 1:
        raise TeamProgressError("成员姓名没有唯一匹配。请提供 member_id。")
    return matches[0]


def select_files(args, repo, commit, files):
    if args.mode == "actions":
        return [LEDGER]
    if args.mode == "meeting":
        path = f"meetings/{args.record}.md"
        return [path] if path in files else []
    if args.mode == "weekly":
        return dated_files(files, WEEKLY, args.period)
    if args.mode == "member":
        member = resolve_member(repo, commit, args.member)
        validate_member_id(member)
        paths = [path for path in files if path.startswith(f"members/{member}/")]
        return dated_files(paths, UPDATE, args.period)
    return (
        dated_files(files, WEEKLY, args.period)
        + dated_files(files, UPDATE, args.period)
        + [LEDGER]
    )


def answer_data(args, repo, commit, files, source):
    response_runs = {}
    if args.mode in ("recent", "weekly") and WEEKLY_STATE in files:
        state = json.loads(read_file(repo, commit, WEEKLY_STATE))
        response_runs = {
            f"weekly/{period}.md": entry for period, entry in (state.get("periods") or {}).items()
            if isinstance(entry, dict) and entry.get("output") == "response"
            and entry.get("last_success") and entry.get("last_source_commit")
        }
    paths = select_files(args, repo, commit, files | response_runs.keys())
    selected = paths[:8]
    if args.mode == "recent" and LEDGER not in selected:
        selected[-1] = LEDGER
    documents = []
    for path in selected:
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
        limit = 2000 if args.mode == "recent" and UPDATE.fullmatch(path) else 8000
        documents.append({**document, "text": redact(raw[:limit]), "truncated": len(raw) > limit})
    return {
        "source": source,
        "commit": commit,
        "documents": documents,
        "omitted_files": len(paths) - len(selected),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("bind", "recent", "weekly", "member", "actions", "meeting"))
    parser.add_argument("--repo", help="本地数据仓克隆路径")
    parser.add_argument("--period", help="更新期起始日 YYYY-MM-DD")
    parser.add_argument("--member", help="成员姓名或 ID")
    parser.add_argument("--record", help="会议记录 ID")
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
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, TeamProgressError) as exc:
        print(redact(str(exc)), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
