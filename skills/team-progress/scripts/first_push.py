#!/usr/bin/env python3
"""首次提交与推送（references/init.md §首次 Git 引导）：先探测后提交，策略 B。

顺序：
  ① 两路探测远端 branch_state（common.detect_default_branch）：
     unknown（悬空 HEAD）→ 非零退出，不提交不推送——在托管方把 HEAD 指回分支后，
     丢弃本地克隆重新 clone 再重跑（悬空 HEAD 的克隆是空工作区）。
  ② 本地校验：
     empty → B0 = 宿主通告分支（探测到时），否则本地 HEAD 分支；两者都有且不一致 →
     停止并用 --default-branch 显式确认；
     branch → 当前分支必须等于默认分支，否则非零退出（防平行分支，不产生新提交）。
     --default-branch：负责人显式确认默认分支（远端不通告 symref 时的兜底）；
     仅当探测不到 symref（empty / unknown）时生效，与远端通告冲突时拒绝。
  ③ 提交（白名单 = 数据契约路径）：team.yaml、members/、meetings/、actions/、
     weekly/、meetings/_state.json、weekly/_state.json；契约外变更/未跟踪文件列出并
     拒绝（--include 显式放行）；无变更跳过提交（空仓无变更 → 明确报错）；
     缺提交身份明确报错（--author 或 git config 提供）。
  ④ 推送：empty → push -u origin B0，随后验证 ls-remote --symref 返回
     refs/heads/B0 HEAD（未返回 → 非零退出并阻断；B0 来自 --default-branch
     显式确认时降级 WARN：exit 0、symref_verified=false）；branch → push。
  ⑤ 失败分类：non-fast-forward → pull --rebase 有界重试 ≤3；
     protected / 403 / 远端拒绝 → 停止并给指引（不重试）。

退出码：0 = 成功（含 branch 态无变更跳过提交，含 WARN symref_verified=false）；
1 = 失败（unknown、身份缺失、契约外变更、分支不一致、symref 验证未通过
（空仓首推未显式确认分支时）、推送失败等）。
--json 输出 {branch_state, default_branch, pushed_branch, commit, symref_verified}
（commit=null 表示无新提交）。

数据仓本地路径在 Skill 安装目录之外；脚本只在该仓库工作区内运行。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    ACTIONS_DIR,
    MEETINGS_DIR,
    MEETINGS_STATE,
    MEMBERS_DIR,
    TEAM_YAML,
    WEEKLY_DIR,
    WEEKLY_STATE,
    GitError,
    detect_default_branch,
    redact,
    run_git,
)

DEFAULT_MESSAGE = "init: team-progress data repository"
MAX_PUSH_RETRIES = 3
# 网络操作有界超时（P2-2）：远端黑洞时不得无限等待，超时按失败分类输出
LS_REMOTE_TIMEOUT = 45.0
PUSH_TIMEOUT = 120.0

# 契约路径白名单（data-conventions.md §目录结构）；提交只允许触及这些路径
CONTRACT_PREFIXES = (MEMBERS_DIR + "/", MEETINGS_DIR + "/", ACTIONS_DIR + "/", WEEKLY_DIR + "/")
CONTRACT_FILES = (TEAM_YAML, MEETINGS_STATE, WEEKLY_STATE)

PUSH_NON_FF_MARKERS = ("non-fast-forward", "fetch first", "stale info", "divergent")
PUSH_PROTECTED_MARKERS = ("remote rejected", "pre-receive", "protected", "gh006", "403", "deny")

_AUTHOR_RE = re.compile(r"^(.+?)\s*<([^<>\s]+)>$")


def is_contract_path(path: str) -> bool:
    """契约路径白名单判定（A3：add 范围必须有定义，防误放文件提交入库）。"""
    if path in CONTRACT_FILES:
        return True
    return any(path.startswith(prefix) for prefix in CONTRACT_PREFIXES)


def path_allowed(path: str, includes) -> bool:
    if is_contract_path(path):
        return True
    for inc in includes:
        if path == inc or (inc.endswith("/") and path.startswith(inc)):
            return True
    return False


def parse_author(text):
    """--author "姓名 <邮箱>" → (name, email)；格式非法返回 None。"""
    m = _AUTHOR_RE.match((text or "").strip())
    if not m or not m.group(1).strip() or not m.group(2).strip():
        return None
    return m.group(1).strip(), m.group(2).strip()


def check_identity(repo: Path) -> bool:
    """git 提交身份可用（author 与 committer，含 GIT_AUTHOR_*/GIT_COMMITTER_* 注入）。"""
    for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        proc = run_git(["var", var], cwd=repo, check=False)
        if proc.returncode != 0:
            return False
    return True


def changed_paths(repo: Path):
    """git status --porcelain -z → [{xy, path}]（重命名取新路径，原路径字段跳过）。"""
    proc = run_git(["status", "--porcelain", "-z"], cwd=repo, check=False)
    if proc.returncode != 0:
        raise GitError(redact((proc.stderr or proc.stdout).strip() or "git status 失败"))
    entries = []
    parts = proc.stdout.split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        if not entry:
            i += 1
            continue
        xy, path = entry[:2], entry[3:]
        entries.append({"xy": xy, "path": path})
        i += 1
        if xy and xy[0] in "RC":  # rename/copy 的原路径在下一个 NUL 字段
            i += 1
    return entries


def classify_push_output(out: str) -> str:
    """推送失败分类：non_ff / protected / other。"""
    low = (out or "").lower()
    if any(m in low for m in PUSH_NON_FF_MARKERS):
        return "non_ff"
    if any(m in low for m in PUSH_PROTECTED_MARKERS):
        return "protected"
    return "other"


def push_with_retry(repo: Path, refspec, default_branch: str, timeout: float = PUSH_TIMEOUT):
    """推送；non-fast-forward 按 data-conventions.md §推送协议 pull --rebase 重试 ≤3。

    返回 (ok, kind, output)（kind: "" | "non_ff" | "protected" | "other"；output 已脱敏）。
    push / pull 均有界超时（P2-2），超时按 other 失败输出，不无限等待。
    """
    def _git(args):
        return run_git(args, cwd=repo, check=False, timeout=timeout)

    try:
        proc = _git(["push"] + list(refspec))
    except GitError as exc:
        return False, "other", redact(str(exc))
    if proc.returncode == 0:
        return True, "", ""
    out = (proc.stderr or "") + (proc.stdout or "")
    kind = classify_push_output(out)
    retries = 0
    while kind == "non_ff" and retries < MAX_PUSH_RETRIES:
        try:
            pull = _git(["pull", "--rebase", "origin", default_branch])
        except GitError as exc:
            return False, "other", redact(str(exc))
        if pull.returncode != 0:
            # rebase 冲突：中止恢复到 rebase 前状态（本地提交保留），交由负责人解决
            run_git(["rebase", "--abort"], cwd=repo, check=False)
            return False, "non_ff", redact((pull.stderr or pull.stdout).strip()
                                          + "\n（已 git rebase --abort 恢复；请先解决与远端的冲突再重跑）")
        retries += 1
        try:
            proc = _git(["push"] + list(refspec))
        except GitError as exc:
            return False, "other", redact(str(exc))
        if proc.returncode == 0:
            return True, "", ""
        out = (proc.stderr or "") + (proc.stdout or "")
        kind = classify_push_output(out)
    return False, kind, redact(out.strip())


def main():
    parser = argparse.ArgumentParser(
        description="team-progress 首次提交与推送（先探测后提交，策略 B，不假定 main）")
    parser.add_argument("--repo", required=True, help="数据仓库本地工作区路径（Skill 安装目录之外）")
    parser.add_argument("--remote", default="origin", help="远端名（默认 origin）")
    parser.add_argument("--message", default=DEFAULT_MESSAGE,
                        help="提交说明（默认 %r）" % DEFAULT_MESSAGE)
    parser.add_argument("--author", help='提交身份 "姓名 <邮箱>"（缺 git config 身份时提供）')
    parser.add_argument("--include", action="append", default=[], metavar="PATH",
                        help="契约外额外放行路径（可重复；以 / 结尾按前缀匹配）")
    parser.add_argument("--default-branch", dest="default_branch",
                        help="显式确认默认分支（仅远端不通告 symref 时生效；负责人确认）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args()

    result = {"branch_state": None, "default_branch": None, "pushed_branch": None,
              "commit": None, "symref_verified": None}

    def fail(msg):
        if args.json:
            payload = dict(result)
            payload["error"] = redact(msg)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("错误: %s" % redact(msg), file=sys.stderr)
        return 1

    repo = Path(args.repo).resolve()
    try:
        run_git(["rev-parse", "--is-inside-work-tree"], cwd=repo)
        url = run_git(["remote", "get-url", args.remote], cwd=repo).stdout.strip()
    except GitError as exc:
        return fail("%s 不是 Git 工作区或无远端 %s: %s" % (repo, args.remote, exc))
    if not url:
        return fail("远端 %s 的地址为空" % args.remote)

    # ① 两路探测远端状态
    info = detect_default_branch(url)
    if not info["ok"]:
        return fail("无法探测远端默认分支: %s（检查网络与凭证后重跑）" % info["error"])
    branch_state = info["branch_state"]
    default_branch = info["default_branch"]
    result["branch_state"] = branch_state
    result["default_branch"] = default_branch

    # --default-branch：负责人显式确认（仅 empty / unknown 时生效；与远端通告冲突拒绝）
    explicit_override = False
    if args.default_branch:
        if default_branch and args.default_branch != default_branch:
            # branch 态与空仓通告 unborn symref 的远端通告都优先于显式参数
            return fail("远端通告默认分支 %s 与 --default-branch %s 不一致；以远端通告为准"
                        % (default_branch, args.default_branch))
        if branch_state == "unknown":
            try:
                probe = run_git(["ls-remote", url, "refs/heads/" + args.default_branch],
                                cwd=repo, check=False, timeout=LS_REMOTE_TIMEOUT)
            except GitError as exc:
                return fail("探测显式确认分支 %s 失败: %s" % (args.default_branch, exc))
            if probe.returncode != 0 or not probe.stdout.strip():
                return fail("显式确认的默认分支 %s 不在远端引用中" % args.default_branch)
            branch_state = "branch"
            explicit_override = True
        default_branch = args.default_branch
        result["branch_state"] = branch_state
        result["default_branch"] = default_branch

    if branch_state == "unknown":
        return fail(
            "悬空 HEAD（远端 refs>0 但默认分支不可判定）：禁止提交与推送；"
            "请在托管方把默认分支（HEAD）指回已有分支，修复后丢弃本地克隆重新 clone 再重跑；"
            "若托管方不通告 symref，由负责人用 --default-branch 显式确认默认分支"
        )

    # ② 本地校验
    local = run_git(["symbolic-ref", "--short", "HEAD"], cwd=repo, check=False)
    local_branch = local.stdout.strip() if local.returncode == 0 else None

    if branch_state == "empty":
        if default_branch and local_branch and default_branch != local_branch:
            return fail("远端通告分支 %s 与本地分支 %s 不一致；用 --default-branch 显式确认首推分支"
                        % (default_branch, local_branch))
        b0 = default_branch or local_branch
        if not b0:
            return fail("无法确定首推分支（本地 detached HEAD 且远端未通告）；用 --default-branch 显式确认")
        if local_branch and b0 != local_branch:
            return fail("本地分支 %s 与首推分支 %s 不一致；先检出首推分支或用 --default-branch 确认"
                        % (local_branch, b0))
    else:  # branch
        if not local_branch:
            return fail("本地处于 detached HEAD；检出默认分支 %s 后重试" % default_branch)
        if local_branch != default_branch:
            return fail("当前分支 %s != 远端默认分支 %s：不从非默认分支首推（防平行分支）；未产生新提交"
                        % (local_branch, default_branch))
        b0 = default_branch

    # ③ 提交（先探测后提交；白名单 = 契约路径）
    author = None
    if args.author:
        author = parse_author(args.author)
        if not author:
            return fail('--author 须为 "姓名 <邮箱>" 形式')
    elif not check_identity(repo):
        return fail("缺 git 提交身份（user.name/user.email 或 GIT_AUTHOR_*/GIT_COMMITTER_*）；"
                    '配置后重跑或用 --author "姓名 <邮箱>" 提供')

    try:
        entries = changed_paths(repo)
    except GitError as exc:
        return fail(str(exc))

    allowed, rejected = [], []
    for entry in entries:
        (allowed if path_allowed(entry["path"], args.include) else rejected).append(entry["path"])
    if rejected:
        return fail("契约外变更/文件拒绝提交（白名单 = team.yaml、members/、meetings/、actions/、"
                    "weekly/、两个 _state.json）：\n  %s\n如确需提交，用 --include 显式放行"
                    % "\n  ".join(sorted(set(rejected))))

    commit_sha = None
    if not allowed:
        if branch_state == "empty":
            return fail("空仓且无变更：无可提交内容；先运行 scripts/init_repo.py 生成契约文件后重跑")
        # branch 态无变更：跳过提交，仅推送
    else:
        paths = sorted({p for p in allowed})
        try:
            run_git(["add", "--"] + paths, cwd=repo)
        except GitError as exc:
            return fail("暂存失败: %s" % exc)
        cmd = ["commit", "-m", args.message]
        if author:
            cmd = ["-c", "user.name=%s" % author[0], "-c", "user.email=%s" % author[1]] + cmd
        proc = run_git(cmd, cwd=repo, check=False)
        if proc.returncode != 0:
            out = (proc.stdout or "") + (proc.stderr or "")
            if "nothing to commit" not in out:
                return fail("提交失败: %s" % redact(out.strip()))
        else:
            commit_sha = run_git(["rev-parse", "HEAD"], cwd=repo).stdout.strip()
    result["commit"] = commit_sha

    # ④ 推送
    refspec = ["-u", args.remote, b0] if branch_state == "empty" else [args.remote, default_branch]
    ok_push, kind, push_out = push_with_retry(repo, refspec, default_branch)
    if not ok_push:
        if kind == "protected":
            return fail("推送被远端拒绝（分支保护/权限）: %s\n指引：确认默认分支保护规则与推送权限，"
                        "或经 PR 通道合入；不重试" % push_out)
        return fail("推送失败: %s（non-fast-forward 已按推送协议 pull --rebase 重试 ≤%d 次）"
                    % (push_out, MAX_PUSH_RETRIES))
    result["pushed_branch"] = b0

    # ⑤ 首推后 symref 验证（防悬空 HEAD：空仓首推必须让 HEAD 指向推送分支）
    if branch_state == "empty":
        after = detect_default_branch(url)
        if after["ok"] and after["branch_state"] == "branch" and after["default_branch"] == b0:
            result["symref_verified"] = True
        elif args.default_branch:
            # 空仓 + 负责人显式确认分支：托管方可能始终不通告 symref，降级 WARN
            # （exit 0、symref_verified=false）不阻断；修复 HEAD 后丢弃本地克隆重新 clone
            result["symref_verified"] = False
        else:
            return fail("首推已完成，但 ls-remote --symref 验证未通过（未返回 refs/heads/%s HEAD）："
                        "请在托管方把默认分支设为 %s；验证通过前不要继续后续步骤。"
                        "本地提交保留（%s）；如需重做可丢弃本地克隆重新 clone"
                        % (b0, b0, commit_sha or "HEAD"))
    elif explicit_override:
        # unknown + --default-branch 显式确认：重探一次，仍悬空则如实报告（不阻断）
        after = detect_default_branch(url)
        result["symref_verified"] = bool(after["ok"] and after["branch_state"] == "branch"
                                          and after["default_branch"] == b0)
    else:  # branch 态：symref 在探测时已验证
        result["symref_verified"] = True

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("首推完成: 分支=%s 状态=%s 默认分支=%s 提交=%s"
              % (b0, branch_state, default_branch, commit_sha or "（无新提交，跳过）"))
        if result["symref_verified"] is False:
            print("WARN: 推送完成但远端 HEAD 仍未指向 %s（悬空 HEAD）：请在托管方把默认分支设为 %s，"
                  "修复后丢弃本地克隆重新 clone" % (b0, b0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
