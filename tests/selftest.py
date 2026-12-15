#!/usr/bin/env python3
"""team-progress 自检套件（纯标准库，可在任意环境复跑）。

锁定代码审查 F1/F2/S1–S4/R1 修复断言，以及 v5–v7 增补轮的
W7（运行期密钥注册）、R3（mcp_call.py 统一 MCP 调用脱敏）、
W5（preflight records_arguments 带参探针）、AC-5（install.sh
幂等/原子/拒绝路径/脱敏，本地可测部分），并包含核心流程冒烟回归。

AI-15（自选 Git 仓库，默认 GitHub）新增：B1 preflight data.branch 三分支、
B2/B3 已有 master 仓端到端与周报通用性、B4 建仓脚本两阶段确认与退出码
（--api-base 假端点）、B5 空仓首推策略 B + symref 验证 + 再 clone 复核、
B6 first_push 边界（悬空 HEAD/不可达/契约外/非默认分支/无变更/缺身份/
non-FF 重试/protected 停止）、LINT 默认分支措辞参数化、产物断言（安装后
含 create_data_repo.py 与 first_push.py）。

代码审查返工轮：B1-f 探测超时不抛异常（P1-3）、B1-g preflight
--default-branch 悬空 HEAD 降级 WARN（P2-3）、B2-f origin/HEAD 本地缓存
过期以远端为准（P2-1）、B4-m --check 状态映射不吞服务端错误（P2-4）、
B4-n credential fill 回退按 web 域查询（P1-1/P1-2）、B4-o 422 写探针
凭证注入只含环境变量名（P2-5）、B6-k 推送有界超时（P2-2）、B7 不通告
symref 托管方空仓 + --default-branch → WARN 语义（P2-3）。

用法（仓库根目录）：
    python3 tests/selftest.py
退出码 0 = 全部通过；1 = 存在失败项。
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "team-progress" / "scripts"
TEMPLATES = ROOT / "skills" / "team-progress" / "templates"
PY = sys.executable

sys.path.insert(0, str(SCRIPTS))
import common  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name, (" — " + detail) if detail else ""))


def sh(cmd, cwd=None):
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True)


def run_py(script, *args):
    return sh([PY, str(SCRIPTS / script)] + [str(a) for a in args])


def git(*args, cwd=None):
    return sh(["git"] + list(args), cwd=cwd)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def commit_all(repo, msg, email="lead@example.com", name="Lead"):
    git("add", "-A", cwd=repo)
    return git("-c", "user.email=%s" % email, "-c", "user.name=%s" % name,
               "commit", "-q", "-m", msg, cwd=repo)


TEAM_YAML_TEMPLATE = (TEMPLATES / "team.yaml").read_text(encoding="utf-8")

TEAM_YAML_TWO_DIM = """team:
  name: 自检团队
  timezone: Asia/Shanghai
  roles: {lead: 负责人, member: 成员}
  cadence:
    update: weekly
members:
  - member_id: alice
    name: Alice
    git_identities: [alice@example.com]
    accounts: [alice-gh]
info_dimensions:
  - {key: duty, label: 职责, required: false}
  - {key: stage, label: 当前阶段, required: false}
state:                                 # 以下由 init 维护（带行内注释，F2 样本）
  initialized_at: null
  tasks:
    meeting_sync: pending_manual
    weekly_report: pending_manual
"""

ALICE_GOALS = """# 阶段目标 · alice

## G-alice-01 开题报告
- 期限: 2026-12-15
- 验收标准: 通过评审
- 状态: active
"""


def update_file(member, period, goals):
    goals_lines = "\n".join("  - %s" % g for g in goals)
    return """---
member: %s
period: %s
goals:
%s
---

# 更新 · %s · %s 期

## 进展
- 完成初稿

## 产出
- 草稿 v1

## 阻塞

## 下一步
- 提交评审
""" % (member, period, goals_lines, member, period)


def new_repo(tmp, name, team_yaml=None):
    repo = Path(tmp) / name
    git("init", "-q", "-b", "main", str(repo))
    write(repo / "team.yaml", team_yaml or TEAM_YAML_TEMPLATE)
    write(repo / "members/alice/goals.md", ALICE_GOALS)
    write(repo / "actions/ledger.md", (TEMPLATES / "ledger.md").read_text(encoding="utf-8"))
    write(repo / "meetings/_state.json", '{"records": {}}\n')
    write(repo / "weekly/_state.json", '{"periods": {}}\n')
    commit_all(repo, "init")
    return repo


# ---------------------------------------------------------------------------
# AI-15：自选 Git 仓库（默认 GitHub）——B1–B6 + lint + 产物断言
# 身份注入：first_push 提交以 GIT_AUTHOR_*/GIT_COMMITTER_* 注入，干净环境可跑
# ---------------------------------------------------------------------------

IDENTITY_ENV = {
    "GIT_AUTHOR_NAME": "Lead",
    "GIT_AUTHOR_EMAIL": "lead@example.com",
    "GIT_COMMITTER_NAME": "Lead",
    "GIT_COMMITTER_EMAIL": "lead@example.com",
}

CLEAN_IDENTITY_ENV = {
    "GIT_AUTHOR_NAME": None, "GIT_AUTHOR_EMAIL": None,
    "GIT_COMMITTER_NAME": None, "GIT_COMMITTER_EMAIL": None,
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def seed_repo_on(tmp, name, branch, team_yaml=None, with_update=False):
    """在指定分支上造已有数据仓（B2/B6 用：默认分支非 main 的已有仓）。"""
    repo = Path(tmp) / name
    git("init", "-q", "-b", branch, str(repo))
    write(repo / "team.yaml", team_yaml or TEAM_YAML_TWO_DIM)
    write(repo / "members/alice/goals.md", ALICE_GOALS)
    write(repo / "actions/ledger.md", (TEMPLATES / "ledger.md").read_text(encoding="utf-8"))
    write(repo / "meetings/_state.json", '{"records": {}}\n')
    write(repo / "weekly/_state.json", '{"periods": {}}\n')
    if with_update:
        write(repo / "members/alice/updates/2026-11-23.md",
              update_file("alice", "2026-11-23", ["G-alice-01"]))
    commit_all(repo, "seed: existing team data on %s" % branch)
    return repo


def make_bare(tmp, name, default_branch):
    bare = Path(tmp) / name
    git("init", "-q", "--bare", "-b", default_branch, str(bare))
    return bare


def push_branch(src, bare, branch):
    return git("push", "-q", str(bare), branch, cwd=src)


# 假 git 包装：PATH 前置目录中的可执行脚本，未命中的分支 exec 真 git
REAL_GIT = shutil.which("git") or "git"


def make_fake_git(tmp, name, body):
    """生成 PATH 前置的假 git 包装脚本，返回其所在目录。"""
    bindir = Path(tmp) / name
    write(bindir / "git", body)
    (bindir / "git").chmod(0o755)
    return bindir


def first_push(repo, *extra, env=None):
    return run_py_env("first_push.py", ["--repo", repo, "--json"] + [str(a) for a in extra],
                      env or IDENTITY_ENV)


def preflight_json(data_repo, *extra):
    p = run_py("preflight.py", "--data-repo", data_repo, "--json", *[str(a) for a in extra])
    try:
        items = {i["item"]: i for i in json.loads(p.stdout)["items"]}
    except ValueError:
        items = {}
    return p, items


def test_b1_preflight_data_branch(tmp):
    # a) 已有仓（默认分支 master）→ branch / master
    seed = seed_repo_on(tmp, "b1-seed", "master")
    bare = make_bare(tmp, "b1-bare.git", "master")
    push_branch(seed, bare, "master")
    p, items = preflight_json(bare)
    entry = items.get("data.branch") or {}
    check("B1-a master 已有仓 → data.branch OK branch/master",
          p.returncode == 0 and entry.get("status") == "OK"
          and entry.get("extra", {}).get("branch_state") == "branch"
          and entry.get("extra", {}).get("default_branch") == "master",
          json.dumps(entry, ensure_ascii=False))

    # b) 空仓 → empty
    empty_bare = make_bare(tmp, "b1-empty.git", "master")
    p, items = preflight_json(empty_bare)
    entry = items.get("data.branch") or {}
    check("B1-b 空仓 → data.branch OK empty",
          p.returncode == 0 and entry.get("status") == "OK"
          and entry.get("extra", {}).get("branch_state") == "empty",
          json.dumps(entry, ensure_ascii=False))

    # c) 悬空 HEAD（refs>0 无 symref）→ unknown，直接 GAP（阻断 clone/init），preflight 退出 1
    dangling = make_bare(tmp, "b1-dangling.git", "master")
    push_branch(seed, dangling, "master~0" if False else "master")
    # 把 HEAD 指向不存在分支：先推 master，再挪走
    (dangling / "refs" / "heads" / "master").rename(dangling / "refs" / "heads" / "moved")
    p, items = preflight_json(dangling)
    entry = items.get("data.branch") or {}
    check("B1-c 悬空 HEAD → data.branch GAP unknown（preflight exit 1）",
          p.returncode == 1 and entry.get("status") == "GAP"
          and entry.get("extra", {}).get("branch_state") == "unknown",
          json.dumps(entry, ensure_ascii=False))

    # d) 不可达 → data.read 与 data.branch 均 GAP
    p, items = preflight_json(str(Path(tmp) / "nonexistent" / "repo.git"))
    check("B1-d 远端不可达 → data.read/data.branch 双 GAP（exit 1）",
          p.returncode == 1
          and items.get("data.read", {}).get("status") == "GAP"
          and items.get("data.branch", {}).get("status") == "GAP",
          "")

    # e) unborn symref 形态（合成输入）：empty + 通告名
    name, sha = common.parse_symref_head("ref: refs/heads/trunk\tHEAD\n")
    info = common.classify_branch_state([], name, sha)
    check("B1-e unborn symref 解析 → empty + 通告名 trunk",
          info["branch_state"] == "empty" and info["default_branch"] == "trunk",
          json.dumps(info, ensure_ascii=False))

    # f) 探测超时（P1-3）：睡眠假 git + PATH 前置 → 进程内调用不抛异常，ok=False + 超时
    bin_f = make_fake_git(tmp, "b1f-bin", "#!/bin/sh\nsleep 5\nexec %s \"$@\"\n" % REAL_GIT)
    saved_path = os.environ["PATH"]
    try:
        os.environ["PATH"] = "%s%s%s" % (bin_f, os.pathsep, saved_path)
        info = common.detect_default_branch(str(bare), timeout=0.3)
    finally:
        os.environ["PATH"] = saved_path
    check("B1-f detect_default_branch 超时 → ok=False + 超时信息（不抛异常）",
          info["ok"] is False and info["branch_state"] is None and "超时" in info["error"],
          json.dumps(info, ensure_ascii=False))

    # f-2) ref_names 字段：branch 态列出远端引用名（--default-branch 降级判据）
    info = common.detect_default_branch(str(bare))
    check("B1-f-2 branch 态探测返回 ref_names（含分支引用）",
          info["ok"] and "refs/heads/master" in info["ref_names"]
          and "HEAD" in info["ref_names"], str(info["ref_names"]))

    # g) 悬空 HEAD + --default-branch（P2-3）：分支在 refs → WARN 允许继续；不在 refs → 维持 GAP
    p, items = preflight_json(dangling, "--default-branch", "moved")
    entry = items.get("data.branch") or {}
    check("B1-g 悬空 HEAD + --default-branch moved（在 refs）→ WARN 允许继续（exit 0）",
          p.returncode == 0 and entry.get("status") == "WARN"
          and entry.get("extra", {}).get("default_branch") == "moved",
          json.dumps(entry, ensure_ascii=False))
    p, items = preflight_json(dangling, "--default-branch", "nonexistent")
    entry = items.get("data.branch") or {}
    check("B1-g-2 悬空 HEAD + --default-branch 不存在分支 → 维持 GAP（exit 1）",
          p.returncode == 1 and entry.get("status") == "GAP"
          and "不在远端引用" in entry.get("detail", ""),
          json.dumps(entry, ensure_ascii=False))


def test_b2_existing_repo_master(tmp):
    # 已有 master 数据仓 → clone → init_repo → first_push → 远端仅 refs/heads/master
    seed = seed_repo_on(tmp, "b2-seed", "master")
    bare = make_bare(tmp, "b2-bare.git", "master")
    push_branch(seed, bare, "master")
    clone = Path(tmp) / "b2-clone"
    git("clone", "-q", str(bare), str(clone))

    p = run_py("init_repo.py", "--repo", clone, "--json")
    check("B2-a 已有仓 init 只补缺失（created>0）",
          p.returncode == 0 and json.loads(p.stdout)["created_count"] > 0, p.stdout[:80])

    p = first_push(clone)
    j = json.loads(p.stdout)
    check("B2-b first_push → branch/master 校验一致后推送",
          p.returncode == 0 and j["branch_state"] == "branch" and j["default_branch"] == "master"
          and j["pushed_branch"] == "master" and j["commit"] and j["symref_verified"] is True,
          p.stdout[:150])

    ref_names = [ln.split("\t")[1] for ln in git("ls-remote", str(bare)).stdout.strip().splitlines()
                 if ln and ln.split("\t")[1] != "HEAD"]
    check("B2-c 远端仅 refs/heads/master（无平行 main）",
          ref_names == ["refs/heads/master"], str(ref_names))

    author = git("log", "-1", "--format=%an <%ae>", cwd=clone).stdout.strip()
    check("B2-d 提交身份 = 注入身份（GIT_AUTHOR_*/GIT_COMMITTER_*）",
          author == "Lead <lead@example.com>", author)

    p2 = run_py("init_repo.py", "--repo", clone, "--json")
    check("B2-e 重跑 init created=0 全 kept",
          p2.returncode == 0 and json.loads(p2.stdout)["created_count"] == 0, p2.stdout[:80])

    # B3：master 默认分支仓周报通用性（生成 + 同周期重跑字节一致）
    write(clone / "members/alice/updates/2026-11-23.md",
          update_file("alice", "2026-11-23", ["G-alice-01"]))
    commit_all(clone, "alice: update 2026-11-23", email="alice@example.com", name="Alice")
    p = run_py("render_weekly.py", "--repo", clone, "--period", "2026-11-23")
    report = clone / "weekly" / "2026-11-23.md"
    h1 = sh(["sha256sum", str(report)]).stdout.split()[0]
    p2 = run_py("render_weekly.py", "--repo", clone, "--period", "2026-11-23")
    h2 = sh(["sha256sum", str(report)]).stdout.split()[0]
    check("B3 master 默认分支仓周报生成 + 同周期重跑字节一致",
          p.returncode == 0 and p2.returncode == 0 and h1 == h2, "sha256=%s…" % h1[:12])

    # f) origin/HEAD 本地缓存过期（P2-1）：init 先 set-head -a 刷新，以远端为准报 main
    bare_f = make_bare(tmp, "b2-bare-f.git", "main")
    push_branch(seed_repo_on(tmp, "b2-seed-f-main", "main"), bare_f, "main")
    push_branch(seed_repo_on(tmp, "b2-seed-f-master", "master"), bare_f, "master")
    clone_f = Path(tmp) / "b2-clone-f"
    git("clone", "-q", str(bare_f), str(clone_f))
    git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master", cwd=clone_f)
    stale = git("symbolic-ref", "--short", "refs/remotes/origin/HEAD", cwd=clone_f).stdout.strip()
    p = run_py("init_repo.py", "--repo", clone_f, "--json")
    j = json.loads(p.stdout) if p.stdout.strip().startswith("{") else {}
    check("B2-f origin/HEAD 缓存过期（%s）→ init 以远端为准报 main" % stale,
          p.returncode == 0 and j.get("default_branch") == "main", p.stdout[:120])


# ---------------------------------------------------------------------------
# B4：create_data_repo.py（--api-base 假端点，线程内 HTTP 服务）
# ---------------------------------------------------------------------------

FAKE_API_STATE = {"posts": 0}


class _FakeGithubHandler:
    """按 Token 值与仓名驱动行为的假 GitHub API（http.server）。"""

    writable_bare = ""

    def __new__(cls):
        from http.server import BaseHTTPRequestHandler

        outer = cls

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                body = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/stats":
                    self._send(200, {"posts": FAKE_API_STATE["posts"]})
                    return
                if self.path == "/user":
                    if self.headers.get("Authorization") == "Bearer tok-noauth":
                        self._send(401, {"message": "Bad credentials"})
                    else:
                        self._send(200, {"login": "testuser"})
                    return
                if self.path == "/repos/testuser/exists-writable":
                    self._send(200, {"clone_url": outer.writable_bare, "private": True})
                elif self.path == "/repos/testuser/exists-readonly":
                    self._send(200, {"clone_url": str(Path(self.server.fake_root) / "nonexistent.git")})
                elif self.path == "/repos/testuser/forbidden-check":
                    self._send(403, {"message": "Resource not accessible by token"})
                elif self.path == "/repos/testuser/server-error":
                    self._send(500, {"message": "Internal Server Error"})
                else:
                    self._send(404, {"message": "Not Found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
                name = str(body.get("name", ""))
                FAKE_API_STATE["posts"] += 1
                auth = self.headers.get("Authorization", "")
                if auth == "Bearer tok-forbid":
                    self._send(403, {"message": "Resource not accessible (token: %s)" % auth[len("Bearer "):]})
                elif name.startswith("exists-") or name == "badname":
                    self._send(422, {"message": "name already exists on this account"})
                else:
                    self._send(201, {"full_name": "testuser/%s" % name,
                                     "clone_url": "https://example.com/testuser/%s.git" % name,
                                     "private": True})

        return Handler


def start_fake_github_api(tmp):
    from http.server import ThreadingHTTPServer
    import threading

    handler_cls = _FakeGithubHandler()
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    server.fake_root = str(tmp)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return "http://127.0.0.1:%d" % server.server_address[1], server


def fake_posts(base):
    import urllib.request
    with urllib.request.urlopen(base + "/stats", timeout=5) as resp:
        return json.loads(resp.read())["posts"]


def test_b4_create_data_repo(tmp):
    import os

    writable = make_bare(tmp, "b4-writable.git", "main")
    _FakeGithubHandler.writable_bare = str(writable)
    base, _server = start_fake_github_api(tmp)

    def run_create(args, token="tok-good"):
        return run_py_env("create_data_repo.py", list(args) + ["--api-base", base, "--json"],
                          {"TEAM_PROGRESS_GITHUB_TOKEN": token})

    # a) --check 新名：登录名 / repo_url / 不存在（exit 0）
    p = run_create(["--check", "--name", "fresh"])
    j = json.loads(p.stdout)
    check("B4-a --check 输出登录名/repo_url/不存在（exit 0）",
          p.returncode == 0 and j["status"] == "ok" and j["login"] == "testuser"
          and j["exists"] is False and j["repo_url"].endswith("/testuser/fresh.git"),
          p.stdout[:120])

    # b) --check 已存在 → exists=true（exit 0）
    p = run_create(["--check", "--name", "exists-writable"])
    j = json.loads(p.stdout)
    check("B4-b --check 同名已存在 → exists=true（exit 0）",
          p.returncode == 0 and j["status"] == "ok" and j["exists"] is True, p.stdout[:120])

    # c) --check 401 → exit 12 no_auth
    p = run_create(["--check", "--name", "x"], token="tok-noauth")
    check("B4-c --check 401 → exit 12 no_auth",
          p.returncode == 12 and json.loads(p.stdout)["status"] == "no_auth", p.stdout[:120])

    # d) --check 网络失败 → exit 1 error
    p = run_py_env("create_data_repo.py", ["--check", "--name", "x",
                                            "--api-base", "http://127.0.0.1:1", "--json"],
                   {"TEAM_PROGRESS_GITHUB_TOKEN": "tok-good"})
    check("B4-d --check 网络失败 → exit 1 error",
          p.returncode == 1 and json.loads(p.stdout)["status"] == "error", p.stdout[:120])

    # e) --create 缺 --expect-login → 用法错误退出且无 POST
    posts0 = fake_posts(base)
    p = run_create(["--create", "--name", "fresh"])
    check("B4-e --create 缺 --expect-login → 拒绝且无 POST",
          p.returncode == 2 and fake_posts(base) == posts0,
          "rc=%d posts=%d→%d" % (p.returncode, posts0, fake_posts(base)))

    # f) --create 登录名不符 → 拒绝且无 POST
    p = run_create(["--create", "--name", "fresh", "--expect-login", "someone-else"])
    j = json.loads(p.stdout) if p.stdout.strip().startswith("{") else {}
    check("B4-f --create 登录名不符 → 拒绝（exit 1）且无 POST",
          p.returncode == 1 and j.get("status") == "error" and fake_posts(base) == posts0,
          p.stdout[:120])

    # g) --create 成功 → exit 0 created
    p = run_create(["--create", "--name", "fresh", "--expect-login", "testuser"])
    j = json.loads(p.stdout)
    check("B4-g --create 复核一致 → exit 0 created（POST 恰一次）",
          p.returncode == 0 and j["status"] == "created"
          and fake_posts(base) == posts0 + 1, p.stdout[:120])

    # h) --create forbidden → exit 11，且 Token 字面值不出现在输出（服务端回显 Token）
    p = run_create(["--create", "--name", "fresh2", "--expect-login", "testuser"], token="tok-forbid")
    j = json.loads(p.stdout)
    check("B4-h --create 403 → exit 11 forbidden（Token 不现于输出）",
          p.returncode == 11 and j["status"] == "forbidden"
          and "tok-forbid" not in p.stdout + p.stderr and "REDACTED" in p.stdout,
          p.stdout[:120])

    # i) --create no_auth → exit 12
    p = run_create(["--create", "--name", "fresh3", "--expect-login", "testuser"], token="tok-noauth")
    check("B4-i --create 401 → exit 12 no_auth",
          p.returncode == 12 and json.loads(p.stdout)["status"] == "no_auth", p.stdout[:120])

    # j) --create 422 已存在且可写 → 写探针通过 → exit 10 exists 复用
    p = run_create(["--create", "--name", "exists-writable", "--expect-login", "testuser"])
    j = json.loads(p.stdout)
    check("B4-j 422 已存在可写 → exit 10 exists（写探针通过）",
          p.returncode == 10 and j["status"] == "exists", p.stdout[:120])

    # k) --create 422 已存在但不可写 → exit 1 指引
    p = run_create(["--create", "--name", "exists-readonly", "--expect-login", "testuser"])
    j = json.loads(p.stdout)
    check("B4-k 422 同名只读仓不复用 → exit 1 error",
          p.returncode == 1 and j["status"] == "error", p.stdout[:150])

    # l) --create 422 名称被拒（未占用）→ exit 1
    p = run_create(["--create", "--name", "badname", "--expect-login", "testuser"])
    j = json.loads(p.stdout)
    check("B4-l 422 名称被拒 → exit 1 error（给指引）",
          p.returncode == 1 and j["status"] == "error" and j.get("fix"), p.stdout[:150])

    # m) --check 存在性状态映射（P2-4）：403/500 → error exit 1（不把服务端错误当「不存在」）
    p = run_create(["--check", "--name", "forbidden-check"])
    j = json.loads(p.stdout)
    check("B4-m-1 --check GET /repos 403 → exit 1 error（存在性未知）",
          p.returncode == 1 and j["status"] == "error"
          and "403" in j.get("detail", "") and j.get("fix"), p.stdout[:150])
    p = run_create(["--check", "--name", "server-error"])
    j = json.loads(p.stdout)
    check("B4-m-2 --check GET /repos 500 → exit 1 error（不输出 exists=false）",
          p.returncode == 1 and j["status"] == "error" and j.get("exists") is None,
          p.stdout[:150])

    # n) credential fill 回退（P1-1/P1-2）：无环境变量时按 web 域（github.com）查询，不崩溃
    import create_data_repo as cdr
    creds = Path(tmp) / "b4n-creds"
    fixture_secret = "tok-fill-secret"
    write(creds, f"https://alice:{fixture_secret}@github.com\n")
    saved = {k: os.environ.pop(k) for k in ("TEAM_PROGRESS_GITHUB_TOKEN",) if k in os.environ}
    saved.update({k: os.environ.pop(k) for k in list(os.environ) if k.startswith("GIT_CONFIG_")})
    try:
        os.environ["GIT_CONFIG_COUNT"] = "2"
        os.environ["GIT_CONFIG_KEY_0"] = "credential.helper"
        os.environ["GIT_CONFIG_VALUE_0"] = ""  # 清空宿主 helper，测试确定性
        os.environ["GIT_CONFIG_KEY_1"] = "credential.helper"
        os.environ["GIT_CONFIG_VALUE_1"] = "store --file=%s" % creds
        tok, from_env = cdr.resolve_token("https://api.github.com")
    finally:
        for k in [k for k in os.environ if k.startswith("GIT_CONFIG_")]:
            os.environ.pop(k)
        os.environ.update(saved)
    check("B4-n 无环境变量时 credential fill 回退（api.github.com → 查询 github.com）",
          tok == "tok-fill-secret" and from_env is False,
          "from_env=%s tok=%s" % (from_env, "已取得" if tok else "(空)"))

    # o) 422 写探针凭证注入（P2-5）：argv 只含环境变量名；令牌值绝不进 argv
    ok_unit = (cdr.write_probe_args(True) ==
               ["-c", "credential.helper=!f(){ echo username=x-access-token; "
                      "echo password=$TEAM_PROGRESS_GITHUB_TOKEN; }; f"]
               and cdr.write_probe_args(False) == [])
    check("B4-o-1 write_probe_args 单元：env 来源注入 $VAR 名，非 env 来源不注入", ok_unit,
          str(cdr.write_probe_args(True)))
    log = Path(tmp) / "b4o-git-argv.log"
    bin_o = make_fake_git(tmp, "b4o-bin",
                          '#!/bin/sh\nprintf "ARG %%s\\n" "$@" >> "%s"\nexec %s "$@"\n'
                          % (log, REAL_GIT))
    env_o = dict(os.environ, TEAM_PROGRESS_GITHUB_TOKEN="tok-good",
                 PATH="%s%s%s" % (bin_o, os.pathsep, os.environ["PATH"]))
    p = run_py_env("create_data_repo.py",
                   ["--create", "--name", "exists-writable", "--expect-login", "testuser",
                    "--api-base", base, "--json"], env_o)
    argv_log = log.read_text(encoding="utf-8") if log.exists() else ""
    push_argv = [ln for ln in argv_log.splitlines() if "credential.helper" in ln]
    check("B4-o-2 422 写探针经假 git 记录 argv：注入 credential.helper 且值不出现",
          p.returncode == 10 and any("TEAM_PROGRESS_GITHUB_TOKEN" in ln for ln in push_argv)
          and "tok-good" not in argv_log,
          "rc=%d argv 行数=%d" % (p.returncode, len(push_argv)))


def test_b5_empty_repo_first_push(tmp):
    bare = make_bare(tmp, "b5-bare.git", "master")  # 空仓，宿主通告 master
    clone = Path(tmp) / "b5-clone"
    git("clone", "-q", str(bare), str(clone))
    branch = git("symbolic-ref", "--short", "HEAD", cwd=clone).stdout.strip()
    check("B5-a 空仓克隆检出宿主通告分支 master", branch == "master", branch)

    # 克隆后确认 team.yaml（§0 引导顺序：clone → 配置确认 → init → first_push）
    write(clone / "team.yaml", TEAM_YAML_TWO_DIM)
    p = run_py("init_repo.py", "--repo", clone, "--json")
    check("B5-b 空仓 init 脚手架（created>0）",
          p.returncode == 0 and json.loads(p.stdout)["created_count"] > 0, p.stdout[:80])
    p = first_push(clone)
    j = json.loads(p.stdout)
    check("B5-c 空仓首推通告分支（策略 B，不强制 main）+ symref 验证通过",
          p.returncode == 0 and j["branch_state"] == "empty" and j["pushed_branch"] == "master"
          and j["commit"] and j["symref_verified"] is True, p.stdout[:150])

    sym = git("ls-remote", "--symref", str(bare), "HEAD").stdout
    check("B5-d 首推后 ls-remote --symref 返回 refs/heads/master HEAD",
          "ref: refs/heads/master" in sym and "HEAD" in sym, sym.strip()[:80])

    # 模拟托管方默认分支操作（把裸仓 HEAD 设为推送分支）后重新 clone 检出数据
    git("symbolic-ref", "HEAD", "refs/heads/master", cwd=bare)
    fresh = Path(tmp) / "b5-fresh"
    git("clone", "-q", str(bare), str(fresh))
    updates_dir = fresh / "members/alice/updates"
    guide = updates_dir / "README.md"
    check("B5-e 无实际进度时重新克隆仍能取得 updates 目录及简短说明",
          guide.is_file() and guide.read_bytes() == (TEMPLATES / "updates-readme.md").read_bytes()
          and sorted(path.name for path in updates_dir.iterdir()) == ["README.md"])
    custom_guide = "团队自定义填写说明\n"
    update = updates_dir / "2026-11-23.md"
    contents = update_file("alice", "2026-11-23", ["G-alice-01"])
    write(guide, custom_guide)
    write(update, contents)
    p2 = run_py("init_repo.py", "--repo", fresh, "--json")
    check("B5-f 重跑初始化保留自定义 README 和已有进度",
          p2.returncode == 0 and json.loads(p2.stdout)["created_count"] == 0
          and guide.read_text(encoding="utf-8") == custom_guide
          and update.read_text(encoding="utf-8") == contents, p2.stdout[:80])


def test_b6_first_push_boundaries(tmp):
    # a) 悬空 HEAD → unknown 非零退出，不产生新提交
    seed = seed_repo_on(tmp, "b6-seed", "main")
    dangling = make_bare(tmp, "b6-dangling.git", "master")  # HEAD=master 不存在
    push_branch(seed, dangling, "main")
    clone = Path(tmp) / "b6-clone"
    git("clone", "-q", str(dangling), str(clone))
    # 先检出远端已有分支（悬空 HEAD 的克隆是空工作区），再脚手架——与真实修复流程一致
    git("checkout", "-q", "-B", "main", "origin/main", cwd=clone)
    run_py("init_repo.py", "--repo", clone, "--json")
    p = first_push(clone)
    j = json.loads(p.stdout)
    base_count = git("rev-list", "--count", "HEAD", cwd=clone).stdout.strip()
    check("B6-a 悬空 HEAD → unknown 非零退出且无新提交",
          p.returncode == 1 and j["branch_state"] == "unknown"
          and j.get("error") and "悬空 HEAD" in j["error"]
          and git("rev-list", "--count", "HEAD", cwd=clone).stdout.strip() == base_count,
          p.stdout[:150])
    check("B6-a-2 错误输出含修复指引（托管方指回分支 + 丢弃重新 clone）",
          "重新 clone" in j.get("error", "") and "--default-branch" in j.get("error", ""),
          j.get("error", "")[:120])

    # b) 悬空 HEAD + --default-branch 显式确认 → 继续推送（symref 仍未验证，如实报告）
    p = first_push(clone, "--default-branch", "main")
    j = json.loads(p.stdout)
    check("B6-b 悬空 HEAD + --default-branch main → 推送 main（WARN 仍悬空）",
          p.returncode == 0 and j["default_branch"] == "main" and j["pushed_branch"] == "main"
          and j["symref_verified"] is False, p.stdout[:150])

    # c) 远端不可达 → 错误退出
    bare = make_bare(tmp, "b6-bare-c.git", "master")
    seedc = seed_repo_on(tmp, "b6-seed-c", "master")
    push_branch(seedc, bare, "master")
    clone_c = Path(tmp) / "b6-clone-c"
    git("clone", "-q", str(bare), str(clone_c))
    git("remote", "set-url", "origin", str(Path(tmp) / "gone" / "repo.git"), cwd=clone_c)
    p = first_push(clone_c)
    check("B6-c 远端不可达 → 非零退出",
          p.returncode == 1 and json.loads(p.stdout).get("error"), p.stdout[:120])

    # d) 契约外文件（含假凭证）→ 拒绝提交且不入库；--include 显式放行后才可提交
    bare_d = make_bare(tmp, "b6-bare-d.git", "master")
    seedd = seed_repo_on(tmp, "b6-seed-d", "master")
    push_branch(seedd, bare_d, "master")
    clone_d = Path(tmp) / "b6-clone-d"
    git("clone", "-q", str(bare_d), str(clone_d))
    run_py("init_repo.py", "--repo", clone_d, "--json")
    write(clone_d / ".credentials", "TEAM_PROGRESS_GITHUB_TOKEN=fake-secret-value\n")
    p = first_push(clone_d)
    j = json.loads(p.stdout)
    tracked = git("ls-files", "--error-unmatch", ".credentials", cwd=clone_d).returncode == 0
    check("B6-d 契约外文件 → 拒绝提交且不入库",
          p.returncode == 1 and "契约外" in j.get("error", "") and not tracked,
          p.stdout[:150])
    p = first_push(clone_d, "--include", ".credentials")
    j = json.loads(p.stdout)
    tracked = git("ls-files", "--error-unmatch", ".credentials", cwd=clone_d).returncode == 0
    check("B6-d-2 --include 显式放行 → 提交成功",
          p.returncode == 0 and j["commit"] and tracked, p.stdout[:150])

    # e) 非默认分支 → 非零退出且无新提交
    clone_e = Path(tmp) / "b6-clone-e"
    git("clone", "-q", str(bare_d), str(clone_e))
    git("checkout", "-q", "-b", "feat/parallel", cwd=clone_e)
    write(clone_e / "members/alice/updates/2026-11-23.md",
          update_file("alice", "2026-11-23", ["G-alice-01"]))
    p = first_push(clone_e)
    j = json.loads(p.stdout)
    ahead = git("rev-list", "--count", "origin/master..feat/parallel", cwd=clone_e).stdout.strip()
    check("B6-e 非默认分支 → 非零退出无新提交（防平行分支）",
          p.returncode == 1 and "非默认分支" in j.get("error", "") and ahead == "0",
          p.stdout[:150])

    # f) 无变更（branch 态）→ 跳过提交成功
    clone_f = Path(tmp) / "b6-clone-f"
    git("clone", "-q", str(bare_d), str(clone_f))
    p = first_push(clone_f)
    j = json.loads(p.stdout)
    check("B6-f branch 态无变更 → 跳过提交（commit=null）推送成功",
          p.returncode == 0 and j["commit"] is None and j["pushed_branch"] == "master",
          p.stdout[:150])

    # g) 空仓且无变更 → 明确报错（不是空 push）
    bare_g = make_bare(tmp, "b6-bare-g.git", "master")
    clone_g = Path(tmp) / "b6-clone-g"
    git("clone", "-q", str(bare_g), str(clone_g))
    p = first_push(clone_g)
    j = json.loads(p.stdout)
    check("B6-g 空仓且无变更 → 明确报错",
          p.returncode == 1 and "空仓" in j.get("error", ""), p.stdout[:150])

    # h) 缺提交身份 → 明确报错；--author 提供后成功
    bare_h = make_bare(tmp, "b6-bare-h.git", "master")
    clone_h = Path(tmp) / "b6-clone-h"
    git("clone", "-q", str(bare_h), str(clone_h))
    run_py("init_repo.py", "--repo", clone_h, "--json")
    p = first_push(clone_h, env=CLEAN_IDENTITY_ENV)
    j = json.loads(p.stdout)
    check("B6-h 缺身份 → 明确报错（提示 --author）",
          p.returncode == 1 and "--author" in j.get("error", ""), p.stdout[:150])
    p = run_py_env("first_push.py", ["--repo", clone_h, "--json", "--author", "Lead <lead@example.com>"],
                   CLEAN_IDENTITY_ENV)
    check("B6-h-2 --author 提供后 → 成功",
          p.returncode == 0 and json.loads(p.stdout)["commit"], p.stdout[:150])

    # i) non-fast-forward → pull --rebase 有界重试后成功
    bare_i = make_bare(tmp, "b6-bare-i.git", "master")
    clone_i1 = Path(tmp) / "b6-clone-i1"
    clone_i2 = Path(tmp) / "b6-clone-i2"
    git("clone", "-q", str(bare_i), str(clone_i1))
    git("clone", "-q", str(bare_i), str(clone_i2))
    write(clone_i2 / "meetings/123.md", "# 纪要\n")
    commit_all(clone_i2, "other: meeting data")
    git("push", "-q", cwd=clone_i2)
    run_py("init_repo.py", "--repo", clone_i1, "--json")
    p = first_push(clone_i1)
    j = json.loads(p.stdout)
    log = git("log", "--oneline", cwd=clone_i1).stdout
    check("B6-i non-fast-forward → rebase 重试后推送成功",
          p.returncode == 0 and j["commit"] and "other: meeting data" in log, p.stdout[:150])

    # j) protected（pre-receive 拒绝）→ 停止 + 指引，不重试
    bare_j = make_bare(tmp, "b6-bare-j.git", "master")
    hook = bare_j / "hooks" / "pre-receive"
    write(hook, "#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    clone_j = Path(tmp) / "b6-clone-j"
    git("clone", "-q", str(bare_j), str(clone_j))
    run_py("init_repo.py", "--repo", clone_j, "--json")
    p = first_push(clone_j)
    j = json.loads(p.stdout)
    check("B6-j 分支保护/远端拒绝 → 停止并给指引（不重试）",
          p.returncode == 1 and "不重试" in j.get("error", ""), p.stdout[:150])

    # k) push 有界超时（P2-2）：睡眠假 git → (False, "other", 超时)，不无限等待
    import first_push as fp_mod
    bin_k = make_fake_git(tmp, "b6k-bin", "#!/bin/sh\nsleep 5\nexec %s \"$@\"\n" % REAL_GIT)
    saved_path = os.environ["PATH"]
    try:
        os.environ["PATH"] = "%s%s%s" % (bin_k, os.pathsep, saved_path)
        ok_push, kind, out = fp_mod.push_with_retry(clone_i1, ["origin", "master"],
                                                    "master", timeout=0.5)
    finally:
        os.environ["PATH"] = saved_path
    check("B6-k push_with_retry 超时 → (False, other, 超时) 有界失败",
          ok_push is False and kind == "other" and "超时" in out, out[:120])


# ---------------------------------------------------------------------------
# B7：不通告 symref 的托管方（fake git 静默过滤 --symref）——P2-3 WARN 语义
# ---------------------------------------------------------------------------

def test_b7_no_symref_host(tmp):
    """托管方 ls-remote --symref 永不返回 symref（exit 0 空输出）。

    空仓首推：无 --default-branch → 验证失败硬阻断（exit 1，防悬空 HEAD）；
    --default-branch master → WARN 语义：exit 0、symref_verified=false。
    """
    bin7 = make_fake_git(
        tmp, "b7-bin",
        '#!/bin/sh\n'
        'if [ "$1" = "ls-remote" ] && [ "$2" = "--symref" ]; then exit 0; fi\n'
        'exec %s "$@"\n' % REAL_GIT)
    env7 = dict(IDENTITY_ENV, PATH="%s%s%s" % (bin7, os.pathsep, os.environ["PATH"]))

    # a) 无显式确认 → 空仓首推推送成功但 symref 验证失败 → 非零退出（防悬空 HEAD）
    bare_a = make_bare(tmp, "b7-bare-a.git", "master")
    clone_a = Path(tmp) / "b7-clone-a"
    git("clone", "-q", str(bare_a), str(clone_a))
    run_py("init_repo.py", "--repo", clone_a, "--json")
    write(clone_a / "members/alice/updates/2026-11-23.md",
          update_file("alice", "2026-11-23", ["G-alice-01"]))
    p = run_py_env("first_push.py", ["--repo", clone_a, "--json"], env7)
    j = json.loads(p.stdout) if p.stdout.strip().startswith("{") else {}
    pushed = git("ls-remote", str(bare_a), "refs/heads/master").stdout.strip()
    check("B7-a 未确认分支：推送完成但 symref 验证失败 → exit 1（防悬空 HEAD）",
          p.returncode == 1 and "symref" in j.get("error", "") and pushed != "",
          p.stdout[:150])

    # b) --default-branch master → WARN 语义：exit 0、symref_verified=false
    bare_b = make_bare(tmp, "b7-bare-b.git", "master")
    clone_b = Path(tmp) / "b7-clone-b"
    git("clone", "-q", str(bare_b), str(clone_b))
    run_py("init_repo.py", "--repo", clone_b, "--json")
    write(clone_b / "members/alice/updates/2026-11-23.md",
          update_file("alice", "2026-11-23", ["G-alice-01"]))
    p = run_py_env("first_push.py", ["--repo", clone_b, "--json", "--default-branch", "master"],
                   env7)
    j = json.loads(p.stdout) if p.stdout.strip().startswith("{") else {}
    check("B7-b --default-branch master → exit 0 WARN 语义（symref_verified=false）",
          p.returncode == 0 and j["branch_state"] == "empty" and j["default_branch"] == "master"
          and j["pushed_branch"] == "master" and j["symref_verified"] is False,
          p.stdout[:150])

    # c) 通告 symref 的远端 + --default-branch 冲突 → 拒绝（以远端通告为准；真 git，无过滤）
    bare_c = make_bare(tmp, "b7-bare-c.git", "master")
    seed_c = seed_repo_on(tmp, "b7-seed-c", "master")
    push_branch(seed_c, bare_c, "master")
    clone_c = Path(tmp) / "b7-clone-c"
    git("clone", "-q", str(bare_c), str(clone_c))
    write(clone_c / "members/alice/updates/2026-11-30.md",
          update_file("alice", "2026-11-30", ["G-alice-01"]))
    p = first_push(clone_c, "--default-branch", "main")
    j = json.loads(p.stdout) if p.stdout.strip().startswith("{") else {}
    check("B7-c 远端通告 master + --default-branch main → 拒绝（以通告为准）",
          p.returncode == 1 and "不一致" in j.get("error", ""), p.stdout[:150])

    # d) 空仓通告 unborn symref trunk + --default-branch master → 拒绝（空仓通告同样优先）
    bin_d = make_fake_git(
        tmp, "b7-bin-d",
        '#!/bin/sh\n'
        'if [ "$1" = "ls-remote" ] && [ "$2" = "--symref" ]; then\n'
        '  printf "ref: refs/heads/trunk\\tHEAD\\n"\n'
        '  exit 0\n'
        'fi\n'
        'exec %s "$@"\n' % REAL_GIT)
    env_d = dict(IDENTITY_ENV, PATH="%s%s%s" % (bin_d, os.pathsep, os.environ["PATH"]))
    bare_d = make_bare(tmp, "b7-bare-d.git", "master")
    clone_d = Path(tmp) / "b7-clone-d"
    git("clone", "-q", str(bare_d), str(clone_d))
    run_py("init_repo.py", "--repo", clone_d, "--json")
    p = run_py_env("first_push.py", ["--repo", clone_d, "--json", "--default-branch", "master"],
                   env_d)
    j = json.loads(p.stdout) if p.stdout.strip().startswith("{") else {}
    check("B7-d 空仓通告 trunk + --default-branch master → 拒绝（空仓通告优先）",
          p.returncode == 1 and "不一致" in j.get("error", ""), p.stdout[:150])


# ---------------------------------------------------------------------------
# LINT：默认分支措辞参数化（仓库内无裸 origin/main 与 /branches/main）
# ---------------------------------------------------------------------------

def test_lint_default_branch_wording(tmp):
    targets = []
    targets += sorted((ROOT / "skills/team-progress/references").glob("*.md"))
    targets += [ROOT / "skills/team-progress/SKILL.md"]
    for pattern in ("*.md", "*.sh", "*.json"):
        targets += sorted((ROOT / "host-adapters").rglob(pattern))
    targets += sorted((ROOT / "skills/team-progress/scripts").glob("*.py"))
    bad = []
    for path in targets:
        text = path.read_text(encoding="utf-8")
        if "origin/main" in text or "/branches/main" in text:
            bad.append(str(path.relative_to(ROOT)))
    check("LINT 无裸 origin/main 与 /branches/main（默认分支措辞参数化，共 %d 文件）" % len(targets),
          not bad, "、".join(bad))


# ---------------------------------------------------------------------------
# F2：空配置初始化只生成一个 state 键
# ---------------------------------------------------------------------------


def test_f2_state_key(tmp):
    repo = new_repo(tmp, "f2-repo", team_yaml=TEAM_YAML_TEMPLATE)
    p = run_py("init_repo.py", "--repo", repo,
               "--task-status", "meeting_sync=registered",
               "--task-status", "weekly_report=registered", "--json")
    team_yaml = (repo / "team.yaml").read_text(encoding="utf-8")
    count = sum(1 for ln in team_yaml.splitlines() if ln.rstrip().startswith("state:"))
    parsed = common.load_yaml_text(team_yaml)
    state = parsed.get("state") or {}
    check("F2-a 空配置初始化后 ^state: 键计数为 1", count == 1 and p.returncode == 0,
          "count=%d" % count)
    check("F2-b initialized_at 写入且 tasks 与传入状态一致",
          bool(state.get("initialized_at"))
          and state.get("tasks", {}).get("meeting_sync") == "registered"
          and state.get("tasks", {}).get("weekly_report") == "registered",
          json.dumps(state.get("tasks"), ensure_ascii=False))

    p2 = run_py("init_repo.py", "--repo", repo,
                "--task-status", "meeting_sync=registered",
                "--task-status", "weekly_report=registered", "--json")
    team_yaml2 = (repo / "team.yaml").read_text(encoding="utf-8")
    count2 = sum(1 for ln in team_yaml2.splitlines() if ln.rstrip().startswith("state:"))
    out2 = json.loads(p2.stdout)
    check("F2-c 重跑不新增键（created=0，键计数仍 1）",
          count2 == 1 and out2["created_count"] == 0,
          "count=%d created=%d" % (count2, out2["created_count"]))


# ---------------------------------------------------------------------------
# F1：正常直推与异常成员进度提交
# ---------------------------------------------------------------------------


def test_f1_direct_updates(tmp):
    mixed = TEAM_YAML_TWO_DIM.replace("info_dimensions:", "  - member_id: bob\n    name: Bob\ninfo_dimensions:")
    daily = new_repo(tmp, "daily", team_yaml=mixed)
    start = git("rev-parse", "HEAD", cwd=daily).stdout.strip()
    for day in range(23, 30):
        write(daily / f"members/alice/updates/2026-11-{day}.md", f"完成实验 {day}")
    commit_all(daily, "daily updates")
    result = run_py("check_update.py", "--repo", daily, "--base", start, "--at", "2026-12-01")
    check("允许补交整周自由格式更新", result.returncode == 0, result.stdout + result.stderr)
    write(daily / "members/bob/updates/2026-11-24.md", "---\n整理笔记")
    write(daily / "members/bob/updates/2026-11-26.md", "## 今日总结\n完成调研")
    commit_all(daily, "Bob updates")
    result = run_py("query.py", "recent", "--local", "--repo", daily, "--brief")
    entries = json.loads(result.stdout)
    check("简洁问答覆盖所有成员和日期，隐藏 Git 诊断",
          len(entries) == 10 and entries[-1] == {"actions": []}
          and "完成实验 29" in result.stdout and "完成调研" in result.stdout
          and "commit" not in result.stdout and "truncated" not in result.stdout)
    result = run_py("query.py", "member", "--member", "Bob", "--period", "2026-11-25",
                    "--local", "--repo", daily, "--brief")
    check("成员问答按周筛选多日更新", len(json.loads(result.stdout)) == 2 and "完成实验" not in result.stdout)
    result = run_py("render_weekly.py", "--repo", daily, "--period", "2026-11-25", "--dry-run")
    check("跨成员汇总自由文本和 Markdown 分隔线", "整理笔记" in result.stdout and "完成调研" in result.stdout
          and "完成实验 23" in result.stdout and "完成实验 29" in result.stdout, result.stderr)

    repo = new_repo(tmp, "f1-repo", team_yaml=TEAM_YAML_TWO_DIM)
    init = run_py("init_repo.py", "--repo", repo, "--json")
    if init.returncode:
        raise RuntimeError(init.stderr)
    commit_all(repo, "init: member update guides")
    base = git("rev-parse", "HEAD", cwd=repo).stdout.strip()
    update = repo / "members/alice/updates/2026-11-23.md"
    progress = update_file("alice", "2026-11-23", ["G-alice-01"])
    progress = progress.replace("member: alice\nperiod: 2026-11-23\n", "")
    write(update, progress)
    commit_all(repo, "first weekly progress", email="unregistered@example.com", name="Unknown")
    p = run_py("check_update.py", "--repo", repo, "--base", base, "--at", "2026-11-26")
    check("F1-a 目录和周进度格式正确时不依赖 Git 作者邮箱及冗余头部",
          p.returncode == 0, p.stdout + p.stderr)

    p = run_py("render_weekly.py", "--repo", repo, "--at", "2026-11-30",
               "--previous-period", "--dry-run")
    check("F1-b 周报按变更目录归给 Alice，忽略 README 和 Git 邮箱",
          p.returncode == 0 and "2026-11-23 ~ 2026-11-29" in p.stdout
          and "1 项，0 项需复核" in p.stdout and "Alice first weekly progress" in p.stdout
          and "unregistered@example.com" not in p.stdout, p.stderr)

    later = git("rev-parse", "HEAD", cwd=repo).stdout.strip()
    write(update, progress + "\n")
    write(repo / "members/alice/goals.md", ALICE_GOALS + "\n")
    commit_all(repo, "weekly update with out-of-scope goals change")
    p = run_py("check_update.py", "--repo", repo, "--base", later, "--at", "2026-11-26")
    check("F1-c 校验仍会阻止进度提交一并修改目标",
          p.returncode == 1 and "path_forbidden" in p.stdout and "goals.md" in p.stdout)
    p = run_py("render_weekly.py", "--repo", repo, "--period", "2026-11-23", "--dry-run")
    check("F1-d 周报按提交和路径诊断越界",
          p.returncode == 0 and "2 项，1 项需复核" in p.stdout and "WARN: path_forbidden" in p.stdout)

    git("rm", "-q", str(update), cwd=repo)
    commit_all(repo, "unexpected update deletion", email="alice@example.com", name="Alice")
    p = run_py("render_weekly.py", "--repo", repo, "--period", "2026-11-23", "--dry-run")
    check("F1-e 进度删除触发路径诊断",
          p.returncode == 0 and "3 项，2 项需复核" in p.stdout and "WARN: path_forbidden" in p.stdout)


def test_name_only_roster(tmp):
    repo = new_repo(tmp, "name-only-roster", team_yaml="team: {name: Roster}\nmembers: [张三, 李四]\n")
    first = run_py("init_repo.py", "--repo", repo, "--json")
    assert first.returncode == 0, first.stderr
    roster = json.loads(first.stdout)["roster"]
    check("名册仅有姓名时保存稳定编号并建立成员说明",
          roster == [{"name": "张三", "member_id": "member-001"},
                     {"name": "李四", "member_id": "member-002"}]
          and (repo / "members/李四/updates/README.md").is_file(), first.stdout[:150])
    config = repo / "team.yaml"
    saved = config.read_bytes()
    rerun = run_py("init_repo.py", "--repo", repo, "--json")
    check("姓名名册重跑不重新分配或修改配置",
          rerun.returncode == 0 and json.loads(rerun.stdout)["created_count"] == 0 and config.read_bytes() == saved)
    commit_all(repo, "initialize names")
    base = git("rev-parse", "HEAD", cwd=repo).stdout.strip()
    write(repo / "members/张三/updates/2026-12-15.md", "完成实验 3")
    commit_all(repo, "Tuesday progress")
    validation = run_py("check_update.py", "--repo", repo, "--base", base)
    query = run_py("query.py", "member", "--member", "张三", "--brief", "--local", "--repo", repo)
    report = run_py("render_weekly.py", "--repo", repo, "--period", "2026-12-15", "--dry-run")
    check("中文目录可提交、按姓名查询、进入周报和提交明细",
          validation.returncode == query.returncode == report.returncode == 0
          and "完成实验 3" in query.stdout and "完成实验 3" in report.stdout
          and "张三 Tuesday progress" in report.stdout and "path_forbidden" not in report.stdout,
          validation.stdout + query.stderr + report.stderr)
    data = config.read_text()
    before = data[:data.index("members:")]
    after = data[data.index("state:"):]
    write(config, before + "members: [李四, 张三, 'O''Connor #3']\n\n" + after)
    append = run_py("init_repo.py", "--repo", repo, "--json")
    assert append.returncode == 0, append.stderr
    ids = {member.name: member.member_id for member in common.load_team_config(repo).members}
    check("姓名名单顺序变化后复用已有编号，新人只补自己的目录",
          ids == {"李四": "member-002", "张三": "member-001", "O'Connor #3": "member-003"}
          and (repo / "members/O'Connor #3/updates/README.md").is_file())
    check("名册调序保留成员目录，索引链接可处理特殊字符",
          (repo / "members/张三/updates/2026-12-15.md").read_text() == "完成实验 3"
          and not (repo / "members/member-001").exists()
          and "O%27Connor%20%233/updates/" in (repo / "members/README.md").read_text())
    legacy = new_repo(tmp, "legacy-folders", team_yaml=TEAM_YAML_TWO_DIM)
    write(legacy / "members/alice/updates/2026-12-15.md", "保留原进度")
    result = run_py("init_repo.py", "--repo", legacy, "--json")
    index = legacy / "members/README.md"
    check("已有编号目录通过姓名索引访问", result.returncode == 0
          and "[Alice](./alice/updates/)" in index.read_text()
          and (legacy / "members/alice/updates/2026-12-15.md").read_text() == "保留原进度")
    write(index, "自定义目录说明")
    run_py("init_repo.py", "--repo", legacy, "--json")
    check("已有团队自定义目录说明保留", index.read_text() == "自定义目录说明")
    write(config, before + "members: [张三, '../外部', '张/三']\n" + after)
    safe = run_py("init_repo.py", "--repo", repo, "--json")
    check("无法用于目录的名称退回安全编号", safe.returncode == 0
          and not (repo / "外部").exists()
          and not (repo / "members/张").exists(), safe.stderr)
    write(config, before + "members: [张三, 张三]\n\n" + after)
    duplicate = run_py("init_repo.py", "--repo", repo, "--json")
    check("重名且无法区分时拒绝分配", duplicate.returncode == 2 and "同名成员" in duplicate.stderr)


def test_query_refresh(tmp):
    remote = make_bare(tmp, "query-remote.git", "main")
    seed = new_repo(tmp, "query-seed")
    path = "weekly/2026-11-23.md"
    write(seed / path, "old committed weekly\n")
    commit_all(seed, "initial weekly")
    git("remote", "add", "origin", str(remote), cwd=seed)
    git("push", "origin", "main", cwd=seed)

    clone = Path(tmp) / "query-clone"
    git("clone", "-q", str(remote), str(clone))
    local_sha = git("rev-parse", "HEAD", cwd=clone).stdout.strip()
    write(clone / path, "uncommitted local edits\n")
    fetch_head = clone / ".git" / "FETCH_HEAD"
    write(fetch_head, "other prior fetch\n")

    git("switch", "-c", "new-default", cwd=seed)
    write(seed / path, "latest remote weekly\n")
    commit_all(seed, "new weekly on default")
    remote_sha = git("rev-parse", "HEAD", cwd=seed).stdout.strip()
    git("push", "origin", "new-default", cwd=seed)
    git("symbolic-ref", "HEAD", "refs/heads/new-default", cwd=remote)

    def query(*args):
        return run_py("query.py", "weekly", "--repo", clone, *args)

    refreshed = query()
    result = json.loads(refreshed.stdout) if refreshed.returncode == 0 else {}
    check("问答刷新实际远端默认分支，即使本地 origin/HEAD 仍指向旧分支",
          result.get("source") == "remote" and result.get("commit") == remote_sha
          and result.get("documents", [{}])[0].get("text") == "latest remote weekly\n", refreshed.stderr)
    check("刷新不改变本地 HEAD、未提交文件、FETCH_HEAD，且清理查询引用",
          git("rev-parse", "HEAD", cwd=clone).stdout.strip() == local_sha
          and (clone / path).read_text() == "uncommitted local edits\n"
          and fetch_head.read_text() == "other prior fetch\n"
          and not git("for-each-ref", "refs/team-progress/query/", cwd=clone).stdout.strip())

    git("remote", "set-url", "origin", str(Path(tmp) / "missing-query-remote.git"), cwd=clone)
    failed = query()
    check("远端不可读时不输出旧快照", failed.returncode == 1 and not failed.stdout
          and "刷新数据仓失败" in failed.stderr)
    local = query("--local")
    result = json.loads(local.stdout) if local.returncode == 0 else {}
    check("显式离线仍可读取带来源的本地已提交快照",
          result.get("source") == "local" and result.get("commit") == local_sha
          and result.get("documents", [{}])[0].get("text") == "old committed weekly\n", local.stderr)


def test_scheduled_weekly_response(tmp):
    remote = make_bare(tmp, "scheduled-remote.git", "main")
    def config_for(period):
        return TEAM_YAML_TWO_DIM.replace(
            "    update: weekly", f"    update: weekly\n    weekly_report_period: {period}")
    seed = new_repo(tmp, "scheduled-seed", team_yaml=config_for("current"))
    git("remote", "add", "origin", str(remote), cwd=seed)
    git("push", "origin", "main", cwd=seed)

    clone = Path(tmp) / "scheduled-clone"
    git("clone", "-q", str(remote), str(clone))
    team = seed / "team.yaml"
    write(team, config_for("previous"))
    commit_all(seed, "schedule previous week")
    wanted = "members/alice/updates/2026-11-23.md"
    write(seed / wanted, update_file("alice", "2026-11-23", ["G-alice-01"]))
    commit_all(seed, "finished weekly progress")
    write(seed / "members/alice/updates/2026-11-30.md",
          update_file("alice", "2026-11-30", ["G-alice-01"]))
    commit_all(seed, "next-cycle progress")
    sunday = "members/alice/updates/2026-11-29.md"
    write(seed / sunday, "## 今日总结\n周日完成调研，等待反馈。")
    commit_all(seed, "Sunday progress")
    git("push", "origin", "main", cwd=seed)
    content = git("rev-parse", "HEAD", cwd=seed).stdout.strip()

    def run(*flags):
        return run_py("render_weekly.py", "--repo", clone, "--scheduled",
                      "--at", "2026-11-30", *flags)

    p = run("--dry-run")
    check("定时预演先拉取再读配置，返回上一周正文和 Git 来源",
          p.returncode == 0 and "2026-11-23 ~ 2026-11-29" in p.stdout
          and "finished weekly progress" in p.stdout and wanted in p.stdout
          and content in p.stdout and "查看详情" in p.stdout
          and git("rev-parse", "HEAD", cwd=clone).stdout.strip() == content
          and not git("status", "--porcelain", cwd=clone).stdout.strip(), p.stderr)
    check("同周兼容周一模板和周日自由进展，排除下周",
          "next-cycle progress" not in p.stdout
          and "WARN: period_mismatch" not in p.stdout and sunday in p.stdout
          and "周日完成调研" in p.stdout and "完成初稿" in p.stdout, p.stderr)

    p = run()
    check("定时周报直接响应，只写周期状态",
          p.returncode == 0 and "组周报" in p.stdout
          and git("status", "--porcelain", cwd=clone).stdout.strip() == "M weekly/_state.json"
          and not list((clone / "weekly").glob("*.md")), p.stderr)
    state_path = clone / "weekly/_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))["periods"]["2026-11-23"]
    check("周报状态保存响应类型和准确来源",
          state["output"] == "response" and state["last_source_commit"] == content)
    commit_all(clone, "save report state")
    git("push", "origin", "main", cwd=clone)

    reader = Path(tmp) / "scheduled-reader"
    git("clone", "-q", str(remote), str(reader))
    q = run_py("query.py", "weekly", "--repo", reader)
    document = json.loads(q.stdout)["documents"][0] if q.returncode == 0 else {}
    check("没有周报文件时，问答按成功状态还原同一份周报",
          document.get("path") == "weekly/_state.json" and document.get("source_commit") == content
          and document.get("text") == p.stdout and wanted in document.get("source_paths", []), q.stderr)

    brief = run_py("query.py", "weekly", "--repo", reader, "--brief", "--period", "2026-11-29")
    check("周内任意日期可查同周简报，省略提交与诊断",
          brief.returncode == 0 and "周日完成调研" in brief.stdout
          and content not in brief.stdout and "提交明细" not in brief.stdout and "诊断" not in brief.stdout,
          brief.stderr)

    git("remote", "set-url", "origin", str(Path(tmp) / "missing-scheduled-remote.git"), cwd=clone)
    before = state_path.read_bytes()
    error = run()
    check("定时周报读取远端失败时没有正文或状态写入",
          error.returncode == 1 and not error.stdout and state_path.read_bytes() == before, error.stderr)


# ---------------------------------------------------------------------------
# S1：成员删除 updates 文件被拒绝
# ---------------------------------------------------------------------------


def test_s1_delete_rejected(tmp):
    repo = new_repo(tmp, "s1-repo", team_yaml=TEAM_YAML_TWO_DIM)
    write(repo / "members/alice/updates/2026-11-23.md",
          update_file("alice", "2026-11-23", ["G-alice-01"]))
    commit_all(repo, "alice: update 2026-11-23", email="alice@example.com", name="Alice")
    git("checkout", "-q", "-b", "feat/delete-update", cwd=repo)
    git("rm", "-q", "members/alice/updates/2026-11-23.md", cwd=repo)
    commit_all(repo, "delete own update", email="alice@example.com", name="Alice")
    p = run_py("check_update.py", "--repo", repo, "--base", "main", "--head", "feat/delete-update",
               "--at", "2026-11-26")
    git("checkout", "-q", "main", cwd=repo)
    git("branch", "-q", "-D", "feat/delete-update", cwd=repo)
    check("S1 删除本人 updates 文件 → path_forbidden exit 1",
          p.returncode == 1 and "path_forbidden" in p.stdout,
          next((l.strip() for l in p.stdout.splitlines() if "path_forbidden" in l), p.stdout[:120]))


# ---------------------------------------------------------------------------
# S2：run_git 超时
# ---------------------------------------------------------------------------


def test_s2_timeout(tmp):
    repo = new_repo(tmp, "s2-repo")
    try:
        common.run_git(["status"], cwd=repo, timeout=0.001)
        ok = False
        detail = "未抛出异常"
    except common.GitError as exc:
        ok = "超时" in str(exc)
        detail = str(exc)
    check("S2 run_git 超时抛 GitError（含超时说明）", ok, detail)


# ---------------------------------------------------------------------------
# S3：profile/goals 按 info_dimensions 与角色称呼渲染
# ---------------------------------------------------------------------------


def test_s3_profile_render(tmp):
    repo = new_repo(tmp, "s3-repo", team_yaml=TEAM_YAML_TWO_DIM)
    write(repo / "team.yaml", TEAM_YAML_TWO_DIM.replace(
        "  - member_id: alice",
        "  - member_id: eve\n    name: Eve\n    git_identities: [eve@example.com]\n    accounts: [eve-gh]\n  - member_id: alice"))
    commit_all(repo, "add eve to roster")
    run_py("init_repo.py", "--repo", repo, "--json")
    profile = (repo / "members/eve/profile.md").read_text(encoding="utf-8")
    goals = (repo / "members/eve/goals.md").read_text(encoding="utf-8")
    check("S3-a profile 标题用角色称呼与 member_id",
          "# 成员档案 · eve" in profile, profile.splitlines()[0])
    check("S3-b profile 章节按 info_dimensions 渲染（职责/当前阶段，无研究方向）",
          "## 职责" in profile and "## 当前阶段" in profile and "研究方向" not in profile)
    check("S3-c goals 骨架内嵌真实 member_id 的 ID 规则",
          "G-eve-NN" in goals and "{member_id}" not in goals)


# ---------------------------------------------------------------------------
# S4：首期基线为 null；merge_state_maps 的 period_start 取更早值
# ---------------------------------------------------------------------------


def test_s4_baseline_and_merge(tmp):
    repo = new_repo(tmp, "s4-repo", team_yaml=TEAM_YAML_TWO_DIM)
    write(repo / "members/alice/updates/2026-11-23.md",
          update_file("alice", "2026-11-23", ["G-alice-01"]))
    commit_all(repo, "alice: update 2026-11-23", email="alice@example.com", name="Alice")
    p = run_py("render_weekly.py", "--repo", repo, "--period", "2026-11-23", "--json")
    state = json.loads((repo / "weekly/_state.json").read_text(encoding="utf-8"))
    entry = state["periods"]["2026-11-23"]
    check("S4-a 首期 baseline_commit 为 null（非空串）",
          p.returncode == 0 and entry["baseline_commit"] is None,
          "baseline_commit=%r" % entry["baseline_commit"])
    check("S4-b 报告基线行显示仓库起点",
          "基线 commit: 仓库起点" in (repo / "weekly/2026-11-23.md").read_text(encoding="utf-8"))

    ours = {"period_start": "2026-11-23", "retry_count": 2, "x": "ours"}
    theirs = {"period_start": "2026-11-30", "retry_count": 1, "x": "theirs"}
    merged = common.merge_state_maps(ours, theirs)
    check("S4-c merge_state_maps：period_start 取更早值、retry_count 取更大、其余以远端为准",
          merged["period_start"] == "2026-11-23" and merged["retry_count"] == 2 and merged["x"] == "theirs",
          json.dumps(merged, ensure_ascii=False))


# ---------------------------------------------------------------------------
# R1：goals 骨架注释中的格式示例不得被解析为真实目标
# ---------------------------------------------------------------------------


def test_r1_goals_comment(tmp):
    import init_repo  # noqa: PLC0415（render_goals 与生产代码同源）

    # a) 未填写：渲染骨架解析为空目标
    rendered = init_repo.render_goals("eve")
    parsed = common.parse_goals_text(rendered)
    check("R1-a 未填写 goals.md（init 渲染骨架）解析为空目标", parsed == [], "parsed=%r" % parsed)

    # b) 引用示例目标 → goal_not_found（合并校验不被注释示例绕过）
    repo = new_repo(tmp, "r1-repo", team_yaml=TEAM_YAML_TWO_DIM.replace(
        "  - member_id: alice",
        "  - member_id: eve\n    name: Eve\n    git_identities: [eve@example.com]\n    accounts: [eve-gh]\n  - member_id: alice"))
    run_py("init_repo.py", "--repo", repo, "--json")
    commit_all(repo, "init: eve member files (unfilled goals)", email="lead@example.com", name="Lead")
    git("checkout", "-q", "-b", "feat/eve-fake-goal", cwd=repo)
    write(repo / "members/eve/updates/2026-11-23.md",
          update_file("eve", "2026-11-23", ["G-eve-01"]))
    commit_all(repo, "eve: update", email="eve@example.com", name="Eve")
    p = run_py("check_update.py", "--repo", repo, "--base", "main", "--head", "feat/eve-fake-goal",
               "--pr-author", "eve-gh", "--at", "2026-11-26")
    git("checkout", "-q", "main", cwd=repo)
    git("branch", "-q", "-D", "feat/eve-fake-goal", cwd=repo)
    check("R1-b 引用注释示例目标 → goal_not_found exit 1",
          p.returncode == 1 and "goal_not_found" in p.stdout,
          next((l.strip() for l in p.stdout.splitlines() if "goal_not_found" in l), p.stdout[:120]))

    # c) 未填写时周报不出现该成员的目标条目（alice 的真实目标正常出现）
    out = run_py("render_weekly.py", "--repo", repo, "--period", "2026-11-23", "--dry-run").stdout
    check("R1-c 未填写 goals.md 时周报不出现该成员目标条目（G-eve 不出现）",
          "G-eve" not in out and "G-alice-01" in out,
          "eve 出现=%s，alice 出现=%s" % ("G-eve" in out, "G-alice-01" in out))

    # d) 填写真实目标后仍正常解析、校验通过
    goals_md = repo / "members/eve/goals.md"
    goals_md.write_text(
        rendered.replace("-->", "-->\n\n## G-eve-01 真实目标\n- 期限: 2026-12-15\n- 验收标准: 达成\n- 状态: active\n", 1),
        encoding="utf-8")
    commit_all(repo, "eve: fill real goal", email="lead@example.com", name="Lead")
    filled = common.parse_goals_text(goals_md.read_text(encoding="utf-8"))
    check("R1-d-1 填写真实目标后正常解析（恰 1 条 G-eve-01）",
          len(filled) == 1 and filled[0]["id"] == "G-eve-01" and filled[0]["due"] == "2026-12-15",
          "n=%d" % len(filled))
    git("checkout", "-q", "-b", "feat/eve-real-goal", cwd=repo)
    write(repo / "members/eve/updates/2026-11-23.md",
          update_file("eve", "2026-11-23", ["G-eve-01"]))
    commit_all(repo, "eve: real update", email="eve@example.com", name="Eve")
    p = run_py("check_update.py", "--repo", repo, "--base", "main", "--head", "feat/eve-real-goal",
               "--pr-author", "eve-gh", "--at", "2026-11-26")
    git("checkout", "-q", "main", cwd=repo)
    git("branch", "-q", "-D", "feat/eve-real-goal", cwd=repo)
    check("R1-d-2 引用真实目标 → 校验通过 exit 0", p.returncode == 0)


# ---------------------------------------------------------------------------
# W7：运行期密钥注册（redact_register_secret）
# ---------------------------------------------------------------------------

SYNTHETIC_TOKEN = "SYNTHETICTOKENw701qz"


def test_w7_redact_register(tmp):
    # a) 注册后裸密钥整体替换（模式匹配覆盖不到的形态）
    common.redact_register_secret(SYNTHETIC_TOKEN)
    out = common.redact("invalid token %s rejected" % SYNTHETIC_TOKEN)
    check("W7-a 注册后裸密钥错误文本被整体替换", out == "invalid token [REDACTED] rejected", out)

    # b) 未注册其他字面值不受影响；既有模式仍生效
    check("W7-b 既有凭证模式仍脱敏",
          "gho_12345678abc" not in common.redact("cred gho_12345678abc"),
          common.redact("cred gho_12345678abc"))

    # c) 空值注册为 no-op，不污染后续输出
    common.redact_register_secret("")
    common.redact_register_secret(None)  # type: ignore[arg-type]
    check("W7-c 空值注册为 no-op", common.redact("plain") == "plain", "plain")

    # d) 重复注册幂等
    common.redact_register_secret(SYNTHETIC_TOKEN)
    out2 = common.redact("again %s" % SYNTHETIC_TOKEN)
    check("W7-d 重复注册幂等且仍生效", out2 == "again [REDACTED]", out2)


# ---------------------------------------------------------------------------
# R3：mcp_call.py 统一 MCP 调用入口（脱敏集中一个进程）
# ---------------------------------------------------------------------------

FAKE_MCP_SERVER = r'''
import json
import os
import sys

TOKEN = os.environ.get("TENCENT_MEETING_TOKEN", "")
TOOLS = [{"name": "get_user_ended_meetings"}, {"name": "convert_timestamp"}]


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    method = msg.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2024-11-05"}})
    elif method == "notifications/initialized":
        pass
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": TOOLS}})
    elif method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        if name != "get_user_ended_meetings":
            send({"jsonrpc": "2.0", "id": msg["id"],
                 "error": {"code": -1, "message": "unknown tool %s" % name}})
        elif not args.get("start_time") or not args.get("end_time"):
            # 模拟泄漏代理：错误文本与 stderr 都带上 Token 值
            sys.stderr.write("leaky stderr token %s\n" % TOKEN)
            sys.stderr.flush()
            send({"jsonrpc": "2.0", "id": msg["id"],
                 "error": {"code": -1,
                           "message": "start_time/end_time required (invalid token %s)" % TOKEN}})
        else:
            send({"jsonrpc": "2.0", "id": msg["id"],
                 "result": {"content": [{"type": "text",
                                        "text": "meetings issued by token %s" % TOKEN}]}})
'''


def run_py_env(script, args, env_extra):
    import os
    env = dict(os.environ)
    for key, value in env_extra.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return subprocess.run([PY, str(SCRIPTS / script)] + [str(a) for a in args],
                          capture_output=True, text=True, env=env)


def test_r3_mcp_call(tmp):
    server = Path(tmp) / "fake_mcp_server.py"
    write(server, FAKE_MCP_SERVER)
    cfg = Path(tmp) / "mcp-r3.json"
    write(cfg, json.dumps({"command": [PY, str(server)]}))
    env = {"TENCENT_MEETING_TOKEN": SYNTHETIC_TOKEN}

    # a) --list-tools：正常列出
    p = run_py_env("mcp_call.py", ["--mcp-config", cfg, "--list-tools"], env)
    check("R3-a mcp_call --list-tools 正常",
          p.returncode == 0 and "get_user_ended_meetings" in p.stdout, p.stdout[:80])

    # b) 带参调用：成功输出的 JSON 已脱敏（泄漏代理回显 Token → [REDACTED]）
    p = run_py_env("mcp_call.py", [
        "--mcp-config", cfg, "--tool", "get_user_ended_meetings",
        "--arguments", json.dumps({"start_time": "2026-11-23T00:00:00+08:00",
                                   "end_time": "2026-11-30T00:00:00+08:00"})], env)
    check("R3-b 成功输出经脱敏（Token 字面值 → [REDACTED]）",
          p.returncode == 0 and SYNTHETIC_TOKEN not in p.stdout and "[REDACTED]" in p.stdout,
          p.stdout[:100])

    # c) 缺参调用：错误路径退出 1，错误与代理 stderr 尾部均脱敏
    p = run_py_env("mcp_call.py", [
        "--mcp-config", cfg, "--tool", "get_user_ended_meetings", "--arguments", "{}"], env)
    check("R3-c 错误路径 exit 1 且错误文本脱敏",
          p.returncode == 1 and SYNTHETIC_TOKEN not in p.stdout + p.stderr
          and "[REDACTED]" in p.stdout + p.stderr,
          (p.stdout + p.stderr)[:120])

    # d) 工具不存在：exit 1
    p = run_py_env("mcp_call.py", ["--mcp-config", cfg, "--tool", "no_such_tool"], env)
    check("R3-d 不存在的工具 → exit 1", p.returncode == 1 and "不存在" in p.stderr, p.stderr[:80])


# ---------------------------------------------------------------------------
# W5：preflight MCP 探针带参（records_arguments）
# ---------------------------------------------------------------------------

def test_w5_preflight_records_args(tmp):
    server = Path(tmp) / "fake_mcp_server.py"
    write(server, FAKE_MCP_SERVER)
    repo = new_repo(tmp, "w5-repo")

    # a) 带 records_arguments → mcp.minutes OK（带时间窗参数）
    cfg = Path(tmp) / "mcp-w5.json"
    write(cfg, json.dumps({
        "command": [PY, str(server)],
        "records_tool": "get_user_ended_meetings",
        "records_arguments": {"start_time": "2026-11-23T00:00:00+08:00",
                              "end_time": "2026-11-30T00:00:00+08:00",
                              "page_number": 1, "page_size": 20},
    }))
    p = run_py_env("preflight.py", ["--data-repo", repo, "--mcp-config", cfg, "--json"],
                   {"TENCENT_MEETING_TOKEN": SYNTHETIC_TOKEN})
    items = {i["item"]: i for i in json.loads(p.stdout)["items"]}
    check("W5-a records_arguments 带参探针 → mcp.tools/mcp.minutes 双 OK",
          items["mcp.tools"]["status"] == "OK" and items["mcp.minutes"]["status"] == "OK"
          and "带时间窗参数" in items["mcp.minutes"]["detail"],
          items["mcp.minutes"]["detail"])

    # b) 不带 records_arguments → GAP 且输出官方参数校验信息（脱敏后）
    cfg2 = Path(tmp) / "mcp-w5-noargs.json"
    write(cfg2, json.dumps({
        "command": [PY, str(server)],
        "records_tool": "get_user_ended_meetings",
    }))
    p = run_py_env("preflight.py", ["--data-repo", repo, "--mcp-config", cfg2, "--json"],
                   {"TENCENT_MEETING_TOKEN": SYNTHETIC_TOKEN})
    items = {i["item"]: i for i in json.loads(p.stdout)["items"]}
    check("W5-b 无参探针 → GAP 且输出官方校验信息",
          items["mcp.minutes"]["status"] == "GAP"
          and "官方校验信息" in items["mcp.minutes"]["detail"]
          and "start_time" in items["mcp.minutes"]["detail"],
          items["mcp.minutes"]["detail"])
    check("W5-c 探针输出整体脱敏（合成 Token 不出现）",
          SYNTHETIC_TOKEN not in p.stdout + p.stderr and "[REDACTED]" in p.stdout,
          items["mcp.minutes"]["detail"][:80])


# ---------------------------------------------------------------------------
# AC-5（W2/W3）：install.sh 幂等 / 原子 / 拒绝路径 / 脱敏（本地可测部分）
# ---------------------------------------------------------------------------

INSTALL_SH = ROOT / "host-adapters" / "workbuddy" / "install.sh"


def test_ac5_install_sh(tmp):
    import os
    # 在临时镜像仓造两个相邻版本（HEAD 与 HEAD~1 均含全部脚本）：
    # 安装自检断言 create_data_repo.py / first_push.py 就位，指向缺脚本的旧历史
    # 版本会被正确拒绝，因此版本切换用例不直接依赖源仓历史。
    mirror = Path(tmp) / "ac5-mirror"
    git("clone", "-q", str(ROOT), str(mirror))
    prev = git("rev-parse", "HEAD", cwd=mirror).stdout.strip()
    skill_md = mirror / "skills" / "team-progress" / "SKILL.md"
    write(skill_md, skill_md.read_text(encoding="utf-8") + "\n")
    commit_all(mirror, "bump: install test version")
    head = git("rev-parse", "HEAD", cwd=mirror).stdout.strip()
    skills = Path(tmp) / "skills-ac5"
    skills.mkdir(parents=True, exist_ok=True)

    def run_install(*args, env_extra=None):
        env = dict(os.environ, **(env_extra or {}))
        return subprocess.run(["bash", str(INSTALL_SH)] + [str(a) for a in args],
                              capture_output=True, text=True, env=env)

    # a) 干净安装：退出 0，SKILL.md 与安装标记就位，标记 SHA == --ref
    p = run_install("--src", str(mirror), "--ref", head, "--skills-dir", str(skills))
    marker = (skills / "team-progress" / ".team-progress-install").read_text(encoding="utf-8")
    check("AC-5-a 干净安装 exit 0 且标记记录 --ref SHA",
          p.returncode == 0 and (skills / "team-progress" / "SKILL.md").exists()
          and '"commit": "%s"' % head in marker, p.stdout[:80])
    installed = skills / "team-progress"
    task_config = installed / "host-adapters/workbuddy/tasks.json"
    check("安装包含 WorkBuddy 适配文件和两个任务模板",
          all((installed / name).is_file() for name in (
              "host-adapters/workbuddy/install.md", "host-adapters/workbuddy/mcp.md"))
          and not (installed / "docs").exists()
          and task_config.is_file()
          and len(json.loads(task_config.read_text(encoding="utf-8"))["tasks"]) == 2)

    meeting_probe = Path(tmp) / "workbuddy-meeting.json"
    meeting_remote = make_bare(tmp, "workbuddy-meeting.git", "main")
    for minutes_verified, expected in ((False, "WARN"), (True, "OK")):
        write(meeting_probe, json.dumps({"provider": "tmeet", "discovery_verified": True,
                                         "minutes_verified": minutes_verified,
                                         "selector_configured": True}))
        result = run_py("preflight.py", "--data-repo", str(meeting_remote), "--json", "--probe",
                        f"workbuddy-meeting={meeting_probe}")
        statuses = {item["item"]: item["status"] for item in json.loads(result.stdout)["items"]}
        check(f"WorkBuddy 会议探针 {expected} 与调度状态分开",
              result.returncode == 0 and statuses.get("meeting.readiness") == expected
              and statuses.get("schedule") == "WARN" and "mcp.minutes" not in statuses, str(statuses))

    # a-2) 产物含建仓与首推脚本（存在 + --help 退出 0）
    installed_scripts = skills / "team-progress" / "scripts"
    help_rc = lambda name: subprocess.run(  # noqa: E731
        [PY, str(installed_scripts / name), "--help"], capture_output=True).returncode
    check("AC-5-a-2 产物含 create_data_repo.py / first_push.py（存在 + --help 退出 0）",
          (installed_scripts / "create_data_repo.py").exists()
          and (installed_scripts / "first_push.py").exists()
          and help_rc("create_data_repo.py") == 0 and help_rc("first_push.py") == 0,
          str(sorted(x.name for x in installed_scripts.iterdir())))

    # b) 安装目录不含 .git（只落 skills/team-progress）
    check("AC-5-b 安装目录不含 .git",
          not (skills / "team-progress" / ".git").exists())

    # c) 幂等：同 --ref 重跑 → 「已安装」exit 0，标记不变，无副本目录
    marker_before = (skills / "team-progress" / ".team-progress-install").read_bytes()
    p = run_install("--src", str(mirror), "--ref", head, "--skills-dir", str(skills))
    entries = sorted(x.name for x in skills.iterdir())
    check("AC-5-c 同版本重跑不重复安装（已安装 + exit 0 + 无副本）",
          p.returncode == 0 and "已安装" in p.stdout and entries == ["team-progress"]
          and (skills / "team-progress" / ".team-progress-install").read_bytes() == marker_before,
          "stdout=%s entries=%s" % (p.stdout[:40], entries))

    # d) 版本不一致：默认拒绝，标记不变；--force 才覆盖
    p = run_install("--src", str(mirror), "--ref", prev, "--skills-dir", str(skills))
    marker_d = (skills / "team-progress" / ".team-progress-install").read_text(encoding="utf-8")
    check("AC-5-d 版本不一致默认拒绝（提示 --force，标记不变）",
          p.returncode == 1 and "--force" in p.stdout + p.stderr
          and '"commit": "%s"' % head in marker_d, (p.stdout + p.stderr)[:80])
    p = run_install("--src", str(mirror), "--ref", prev, "--skills-dir", str(skills), "--force")
    marker_d2 = (skills / "team-progress" / ".team-progress-install").read_text(encoding="utf-8")
    check("AC-5-d-2 --force 覆盖到新版本", p.returncode == 0 and '"commit": "%s"' % prev in marker_d2)

    # e) 目标目录已存在且无安装标记：默认拒绝，用户文件保留
    skills2 = Path(tmp) / "skills-ac5-noedge"
    (skills2 / "team-progress").mkdir(parents=True)
    (skills2 / "team-progress" / "user.txt").write_text("user data", encoding="utf-8")
    p = run_install("--src", str(mirror), "--ref", head, "--skills-dir", str(skills2))
    check("AC-5-e 无标记目录默认拒绝且用户文件保留",
          p.returncode == 1 and "拒绝覆盖" in p.stdout + p.stderr
          and (skills2 / "team-progress" / "user.txt").read_text(encoding="utf-8") == "user data",
          (p.stdout + p.stderr)[:80])

    # f) 公开 URL 无 Token 安装；用本地镜像替代远端以便离线验证。
    env = dict(os.environ)
    env.pop("TEAM_PROGRESS_GITEE_TOKEN", None)
    public_url = "https://example.invalid/team-progress.git"
    public_skills = Path(tmp) / "skills-ac5-public"
    p = subprocess.run(["bash", str(INSTALL_SH), "--src", public_url, "--ref", head,
                        "--skills-dir", str(public_skills)],
                       capture_output=True, text=True,
                       env=dict(env, GIT_CONFIG_COUNT="1",
                                GIT_CONFIG_KEY_0=f"url.{mirror.as_uri()}.insteadOf",
                                GIT_CONFIG_VALUE_0=public_url))
    public_marker = public_skills / "team-progress" / ".team-progress-install"
    check("AC-5-f 公开 HTTP 源仓无 Token 可安装且标记 SHA 一致",
          p.returncode == 0 and public_marker.exists()
          and json.loads(public_marker.read_text(encoding="utf-8"))["commit"] == head,
          (p.stdout + p.stderr)[:100])

    # 私有源仓模拟登录要求：拒绝匿名访问后提示凭据，且不留安装目录。
    auth_bin = Path(tmp) / "auth-bin"
    fake_git = auth_bin / "git"
    write(fake_git, "#!/usr/bin/env bash\n"
                    "for arg in \"$@\"; do\n"
                    "  if [ \"$arg\" = fetch ]; then\n"
                    "    [ \"${GIT_TERMINAL_PROMPT:-}\" = 0 ] || exit 2\n"
                    "    echo 'fatal: Authentication required' >&2\n"
                    "    exit 128\n"
                    "  fi\n"
                    "done\n"
                    "exec \"$AC5_REAL_GIT\" \"$@\"\n")
    fake_sleep = auth_bin / "sleep"
    write(fake_sleep, "#!/bin/sh\nexit 0\n")
    fake_git.chmod(0o755)
    fake_sleep.chmod(0o755)
    private_skills = Path(tmp) / "skills-ac5-private"
    p = subprocess.run(["bash", str(INSTALL_SH), "--src", public_url, "--ref", head,
                        "--skills-dir", str(private_skills)],
                       env=dict(env, AC5_REAL_GIT=shutil.which("git"),
                                PATH=f"{auth_bin}{os.pathsep}{env.get('PATH', '')}"),
                       capture_output=True, text=True)
    check("AC-5-f-2 私有 HTTP 源仓拒绝匿名读取时提示凭据且无残留",
          p.returncode == 1 and "公开状态" in p.stderr
          and "匿名读取源仓被拒" in p.stderr and list(private_skills.iterdir()) == [],
          (p.stdout + p.stderr)[:100])

    # g) 失败不留半安装：坏 --ref → exit 1，无 team-progress 目录、无 .team-progress.tmp.* 残留
    skills3 = Path(tmp) / "skills-ac5-fail"
    skills3.mkdir(parents=True)
    p = run_install("--src", str(mirror), "--ref", "0" * 40, "--skills-dir", str(skills3))
    leftovers = [x.name for x in skills3.iterdir()]
    check("AC-5-g 失败不留半安装（exit 1 且无残留目录）",
          p.returncode == 1 and leftovers == [], "leftovers=%s" % leftovers)

    # h) Shell 侧脱敏（--self-test-redact）：Token 字面值 → [REDACTED]
    p = subprocess.run(["bash", str(INSTALL_SH), "--self-test-redact"],
                       input="error: fetch failed with token %s inside\nplain line\n" % SYNTHETIC_TOKEN,
                       capture_output=True, text=True,
                       env=dict(os.environ, TEAM_PROGRESS_GITEE_TOKEN=SYNTHETIC_TOKEN))
    check("AC-5-h install.sh redact 替换 Token 字面值",
          p.returncode == 0 and SYNTHETIC_TOKEN not in p.stdout
          and "[REDACTED]" in p.stdout, p.stdout.strip()[:60])
    # 空 Token 时 redact 不误伤
    env2 = dict(os.environ)
    env2.pop("TEAM_PROGRESS_GITEE_TOKEN", None)
    p = subprocess.run(["bash", str(INSTALL_SH), "--self-test-redact"],
                      input="nothing to redact\n", capture_output=True, text=True, env=env2)
    check("AC-5-h-2 空 Token 时 redact 不误伤输出",
          p.returncode == 0 and p.stdout == "nothing to redact\n", repr(p.stdout))

    # i) 参数校验（C2 建议）：--ref 缺值 → 明确报错而非静默退出
    p = run_install("--ref")
    check("AC-5-i --ref 缺值 → 明确报错 exit 1",
          p.returncode == 1 and "--ref 缺值" in p.stdout + p.stderr, (p.stdout + p.stderr)[:60])
    p = run_install("--src")
    check("AC-5-i-2 --src 缺值 → 明确报错 exit 1",
          p.returncode == 1 and "--src 缺值" in p.stdout + p.stderr, (p.stdout + p.stderr)[:60])

    # j) C1 升级失败回滚：注入假 mv 使「旧让位」或「新落位」失败，旧版本必须完好
    fakebin = Path(tmp) / "fakebin"
    fakebin.mkdir(parents=True, exist_ok=True)
    real_mv = shutil.which("mv")
    fake_mv = fakebin / "mv"
    write(fake_mv, "#!/usr/bin/env bash\n"
                    "for a in \"$@\"; do case \"$a\" in */team-progress.old) "
                    "[ \"${FAKE_MV_FAIL:-}\" = old ] && exit 41 ;; esac; done\n"
                    "for a in \"$@\"; do case \"$a\" in */.team-progress.tmp.*/team-progress) "
                    "[ \"${FAKE_MV_FAIL:-}\" = staged ] && exit 31 ;; esac; done\n"
                    "exec %s \"$@\"\n" % real_mv)
    fake_mv.chmod(0o755)

    # j-1) 新版本落位失败（staged→target）：回滚到旧版本，无 .old 残留
    skills_j = Path(tmp) / "skills-c1"
    skills_j.mkdir(parents=True, exist_ok=True)
    run_install("--src", str(mirror), "--ref", prev, "--skills-dir", str(skills_j))
    env_fake = dict(os.environ, PATH="%s:%s" % (fakebin, os.environ.get("PATH", "")),
                    FAKE_MV_FAIL="staged")
    p = subprocess.run(["bash", str(INSTALL_SH), "--src", str(mirror), "--ref", head,
                        "--skills-dir", str(skills_j), "--force"],
                       capture_output=True, text=True, env=env_fake)
    marker_j = (skills_j / "team-progress" / ".team-progress-install").read_text(encoding="utf-8")
    check("C1-a 新版本落位失败 → 回滚旧版本（标记不变、SKILL.md 在、无 .old）",
          p.returncode == 1 and '"commit": "%s"' % prev in marker_j
          and (skills_j / "team-progress" / "SKILL.md").exists()
          and not (skills_j / "team-progress.old").exists()
          and "已回滚到原版本" in p.stdout + p.stderr,
          (p.stdout + p.stderr).strip()[:80])

    # j-2) 旧版本让位失败（target→old）：旧版本原状，无残留
    p = subprocess.run(["bash", str(INSTALL_SH), "--src", str(mirror), "--ref", head,
                        "--skills-dir", str(skills_j), "--force"],
                       capture_output=True, text=True,
                       env=dict(env_fake, FAKE_MV_FAIL="old"))
    marker_j2 = (skills_j / "team-progress" / ".team-progress-install").read_text(encoding="utf-8")
    check("C1-b 旧版本让位失败 → 旧版本保持原状（标记不变、无 .old）",
          p.returncode == 1 and '"commit": "%s"' % prev in marker_j2
          and (skills_j / "team-progress" / "SKILL.md").exists()
          and not (skills_j / "team-progress.old").exists()
          and "旧版本保持原状" in p.stdout + p.stderr,
          (p.stdout + p.stderr).strip()[:80])

    # j-3) 回滚修复后正常 --force 升级仍可用
    p = run_install("--src", str(mirror), "--ref", head, "--skills-dir", str(skills_j), "--force")
    marker_j3 = (skills_j / "team-progress" / ".team-progress-install").read_text(encoding="utf-8")
    check("C1-c 回滚后 --force 升级正常（标记更新到新 SHA、.old 清理）",
          p.returncode == 0 and '"commit": "%s"' % head in marker_j3
          and not (skills_j / "team-progress.old").exists(), marker_j3[:60])


# ---------------------------------------------------------------------------
# 核心冒烟回归
# ---------------------------------------------------------------------------


def test_smoke(tmp):
    repo = new_repo(tmp, "smoke-repo", team_yaml=TEAM_YAML_TWO_DIM)
    # 合规提交通过
    git("checkout", "-q", "-b", "feat/alice-ok", cwd=repo)
    write(repo / "members/alice/updates/2026-11-23.md",
          update_file("alice", "2026-11-23", ["G-alice-01"]))
    commit_all(repo, "alice: update 2026-11-23", email="alice@example.com", name="Alice")
    p = run_py("check_update.py", "--repo", repo, "--base", "main", "--head", "feat/alice-ok",
               "--pr-author", "alice-gh", "--at", "2026-11-26")
    git("checkout", "-q", "main", cwd=repo)
    check("SMOKE-a 合规成员更新 exit 0", p.returncode == 0)

    # 周报同周期重跑字节一致
    p = run_py("render_weekly.py", "--repo", repo, "--period", "2026-11-23")
    report = repo / "weekly/2026-11-23.md"
    h1 = sh(["sha256sum", str(report)]).stdout.split()[0]
    p2 = run_py("render_weekly.py", "--repo", repo, "--period", "2026-11-23")
    h2 = sh(["sha256sum", str(report)]).stdout.split()[0]
    check("SMOKE-b 周报同周期重跑字节一致",
          p.returncode == 0 and p2.returncode == 0 and h1 == h2,
          "sha256=%s…（两次相同）" % h1[:12])


# ---------------------------------------------------------------------------
# AI-14：WorkBuddy 一句话安装（llms.txt 契约 / 等价命令端到端 / M3 / M6+R3）
# ---------------------------------------------------------------------------

LLMS_TXT = ROOT / "llms.txt"
README_MD = ROOT / "README.md"
INSTALL_MD = ROOT / "host-adapters" / "workbuddy" / "install.md"
EQ_CMD_MARKER = "# team-progress 安装命令"
PUBLIC_SOURCE = "https://github.com/lhanyun/team-progress.git"
RAW_BASE = "https://raw.githubusercontent.com/lhanyun/team-progress"
PROMPT_HEAD = f"帮我安装 team-progress：读取 {RAW_BASE}/main/llms.txt 并按它完成安装。"


def extract_eq_cmd(path):
    """提取文件中带 EQ_CMD_MARKER 标记的等价 Shell 命令块（含起始 ``(''，到围栏结束）。"""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    for i, ln in enumerate(lines):
        if ln.strip() == EQ_CMD_MARKER:
            start = i - 1 if i > 0 and lines[i - 1].strip() == "(" else i
            k = i
            while k < len(lines) and lines[k].strip() != "```":
                k += 1
            return "\n".join(lines[start:k])
    return None


def test_ai14_contract():
    docs = [p.read_text(encoding="utf-8") for p in (README_MD, LLMS_TXT, INSTALL_MD)]
    readme, instructions, workbuddy = docs
    command = extract_eq_cmd(LLMS_TXT)
    check("README 仅提供安装提示词，完整安装命令由 llms.txt 提供",
          bool(command) and "```bash" not in readme and EQ_CMD_MARKER not in readme)
    check("README 和 WorkBuddy 使用同一 GitHub 安装提示",
          PROMPT_HEAD in readme and PROMPT_HEAD in workbuddy)
    check("安装命令只解析稳定标签并使用完整提交下载",
          "ls-remote --tags" in command and "refs/tags/v*" in command and "$RAW/$SHA/$INSTALLER" in command
          and '${#SHA}' in command and '--ref "$SHA"' in command)
    check("公开入口不会调用凭证助手或携带 Gitee Token",
          "-c credential.helper=" in command and "GIT_TERMINAL_PROMPT=0" in command
          and "TEAM_PROGRESS_GITEE_TOKEN" not in command and "--src" in command)
    check("安装和首次配置分开", "此流程只安装 Skill" in instructions)


def test_ai14_eq_cmd_e2e(tmp):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    work = Path(tmp) / "eq-work"
    git("clone", "-q", "--no-tags", str(ROOT), str(work))
    release_sha = git("rev-parse", "HEAD", cwd=work).stdout.strip()
    git("-c", "user.name=Tester", "-c", "user.email=test@example.com",
        "tag", "-a", "v1.10.0", "-m", "stable", release_sha, cwd=work)
    write(work / "UNPUBLISHED-MAIN-TIP.txt", "unpublished main tip\n")
    commit_all(work, "unpublished main tip")
    for tag in ("v1.9.0", "v2.0.0-rc.1", "v03.0.0", "v4"):
        git("tag", tag, cwd=work)
    mirror = Path(tmp) / "eq-mirror.git"
    git("clone", "-q", "--bare", str(work), str(mirror))
    installer = subprocess.check_output(
        ["git", "-C", str(work), "show", f"{release_sha}:host-adapters/workbuddy/install.sh"])
    visits = []
    failing_download = False

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            visits.append((self.path, self.headers.get("Authorization")))
            if failing_download:
                body, code = b"not found", 404
            elif self.path == f"/{release_sha}/host-adapters/workbuddy/install.sh":
                self.send_response(302)
                self.send_header("Location", "/redirected-installer")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            elif self.path == "/redirected-installer":
                body, code = installer, 200
            else:
                body, code = b"not found", 404
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            command = extract_eq_cmd(LLMS_TXT).replace(
                RAW_BASE, f"http://127.0.0.1:{server.server_address[1]}"
            ).replace("'=https'", "'=http'")

            def install_to(name):
                home = Path(tmp) / name
                (home / ".workbuddy").mkdir(parents=True, exist_ok=True)
                env = dict(os.environ, HOME=str(home), GIT_CONFIG_COUNT="1",
                           GIT_CONFIG_KEY_0=f"url.{mirror.as_uri()}.insteadOf",
                           GIT_CONFIG_VALUE_0=PUBLIC_SOURCE, TEAM_PROGRESS_GITEE_TOKEN=SYNTHETIC_TOKEN)
                env.pop("WORKBUDDY_SKILLS_DIR", None)
                proc = subprocess.run(["bash", "-c", command], cwd=str(home), env=env,
                                      capture_output=True, text=True, timeout=30)
                return proc, home / ".workbuddy" / "skills"

            proc, skills = install_to("eq-home")
            marker = skills / "team-progress" / ".team-progress-install"
            check("公开命令按数字选最新稳定标签并解析注解标签的提交，跟随 raw 跳转，安装包有成员说明模板",
                  proc.returncode == 0 and marker.is_file()
                  and json.loads(marker.read_text(encoding="utf-8"))["commit"] == release_sha
                  and (marker.parent / "templates/updates-readme.md").is_file()
                  and visits == [(f"/{release_sha}/host-adapters/workbuddy/install.sh", None),
                                 ("/redirected-installer", None)],
                  proc.stderr)
            proc, skills = install_to("eq-home")
            check("再次运行公开安装命令复用同一版本",
                  proc.returncode == 0 and "已安装" in proc.stdout
                  and sorted(path.name for path in skills.iterdir()) == ["team-progress"])
            failing_download = True
            proc, skills = install_to("eq-raw-404")
            check("raw 下载失败时安静停止，无半安装",
                  proc.returncode != 0 and "无法下载发布提交" in proc.stderr and not skills.exists())
            direct = ["bash", str(INSTALL_SH), "--src", str(mirror), "--skills-dir", str(skills)]
            proc = subprocess.run(direct, capture_output=True, text=True)
            check("直接运行安装器默认选择最新稳定标签", proc.returncode == 0 and "v1.10.0" in proc.stdout,
                  proc.stderr)
            proc = subprocess.run(direct + ["--ref", "v1.9.0", "--force"], capture_output=True, text=True)
            installed = skills / "team-progress" / ".team-progress-install"
            check("显式指定轻量标签安装历史版本", proc.returncode == 0
                  and json.loads(installed.read_text())["commit"] == git("rev-parse", "HEAD", cwd=work).stdout.strip(),
                  proc.stderr)
            proc = subprocess.run(direct + ["--ref", "v9.9.9"], capture_output=True, text=True)
            check("指定不存在的版本时停止", proc.returncode != 0 and "找不到指定" in proc.stderr)
            git("tag", "-d", "v1.10.0", "v1.9.0", cwd=mirror)
            before = len(visits)
            proc, skills = install_to("eq-no-release")
            check("没有稳定标签时不访问 raw，不安装 main",
                  proc.returncode != 0 and "没有可用的稳定版本标签" in proc.stderr
                  and not skills.exists() and len(visits) == before)
        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_ai14_m3_m6(tmp):
    import os

    head = git("rev-parse", "HEAD", cwd=ROOT).stdout.strip()

    def run_install_env(args, env_extra=None, cwd=None):
        env = dict(os.environ)
        env.pop("WORKBUDDY_SKILLS_DIR", None)
        env.update(env_extra or {})
        return subprocess.run(["bash", str(INSTALL_SH)] + [str(a) for a in args],
                              capture_output=True, text=True, env=env,
                              cwd=str(cwd) if cwd else None)

    # T-M3a：--ref 分支名 / 短 SHA → 拒绝且零写入
    skills = Path(tmp) / "skills-m3a"
    skills.mkdir(parents=True)
    p = run_install_env(["--src", str(ROOT), "--ref", "main", "--skills-dir", str(skills)])
    check("T-M3a-1 --ref main → 拒绝（exit 1）且零写入",
          p.returncode == 1 and "40 位" in p.stdout + p.stderr
          and list(skills.iterdir()) == [], (p.stdout + p.stderr).strip()[:80])
    p = run_install_env(["--src", str(ROOT), "--ref", head[:8], "--skills-dir", str(skills)])
    check("T-M3a-2 --ref 短 SHA → 拒绝（exit 1）且零写入",
          p.returncode == 1 and list(skills.iterdir()) == [], (p.stdout + p.stderr).strip()[:80])

    # T-M6：双父目录候选（--skills-dir 与 WORKBUDDY_SKILLS_DIR 均未提供）
    home = Path(tmp) / "m6-home"
    proj = Path(tmp) / "m6-proj"
    (home / ".workbuddy").mkdir(parents=True)
    (proj / ".workbuddy").mkdir(parents=True)
    env_home = {"HOME": str(home)}
    home_skills = home / ".workbuddy" / "skills"

    # a) 无既有安装 → 拒绝并列出候选清单，零写入
    p = run_install_env(["--src", str(ROOT), "--ref", head], env_extra=env_home, cwd=proj)
    out = p.stdout + p.stderr
    check("T-M6-a 双候选无既有安装 → 拒绝并列出候选（零写入）",
          p.returncode == 1 and str(home_skills) in out
          and str(proj / ".workbuddy" / "skills") in out and "--skills-dir" in out
          and not home_skills.exists() and not (proj / ".workbuddy" / "skills").exists(),
          out.strip()[:120])

    # b) 显式 --skills-dir → 正常安装（home 侧）
    p = run_install_env(["--src", str(ROOT), "--ref", head, "--skills-dir", str(home_skills)],
                        env_extra=env_home, cwd=proj)
    marker = home_skills / "team-progress" / ".team-progress-install"
    check("T-M6-b 显式 --skills-dir → 正常安装",
          p.returncode == 0 and marker.exists()
          and json.loads(marker.read_text(encoding="utf-8"))["commit"] == head,
          (p.stdout + p.stderr).strip()[:80])

    # c) R3：双候选恰有一个已有安装 → 同句重跑走幂等分支，不写另一侧
    marker_before = marker.read_bytes()
    p = run_install_env(["--src", str(ROOT), "--ref", head], env_extra=env_home, cwd=proj)
    check("T-M6-c R3 双候选恰一个已安装 → 幂等分支（已安装、无副本、标记不变）",
          p.returncode == 0 and "已安装" in p.stdout
          and sorted(x.name for x in home_skills.iterdir()) == ["team-progress"]
          and marker.read_bytes() == marker_before
          and not (proj / ".workbuddy" / "skills" / "team-progress").exists(),
          (p.stdout + p.stderr).strip()[:100])

    # d) 双侧都已安装（多个已有安装）→ 拒绝
    run_install_env(["--src", str(ROOT), "--ref", head,
                    "--skills-dir", str(proj / ".workbuddy" / "skills")],
                    env_extra=env_home, cwd=proj)
    p = run_install_env(["--src", str(ROOT), "--ref", head], env_extra=env_home, cwd=proj)
    out = p.stdout + p.stderr
    check("T-M6-d 双候选且双侧均已安装 → 拒绝并列出候选",
          p.returncode == 1 and "多候选歧义" in out and "--skills-dir" in out,
          out.strip()[:100])


def main():
    with tempfile.TemporaryDirectory(prefix="tp-selftest-") as tmp:
        test_f2_state_key(tmp)
        test_f1_direct_updates(tmp)
        test_name_only_roster(tmp)
        test_query_refresh(tmp)
        test_scheduled_weekly_response(tmp)
        test_s1_delete_rejected(tmp)
        test_s2_timeout(tmp)
        test_s3_profile_render(tmp)
        test_s4_baseline_and_merge(tmp)
        test_r1_goals_comment(tmp)
        test_w7_redact_register(tmp)
        test_r3_mcp_call(tmp)
        test_w5_preflight_records_args(tmp)
        test_ac5_install_sh(tmp)
        test_ai14_contract()
        test_ai14_eq_cmd_e2e(tmp)
        test_ai14_m3_m6(tmp)
        test_smoke(tmp)
        test_b1_preflight_data_branch(tmp)
        test_b2_existing_repo_master(tmp)
        test_b4_create_data_repo(tmp)
        test_b5_empty_repo_first_push(tmp)
        test_b6_first_push_boundaries(tmp)
        test_b7_no_symref_host(tmp)
        test_lint_default_branch_wording(tmp)
    failed = [r for r in RESULTS if not r[1]]
    print("\n======== 自检汇总: %d 项，通过 %d，失败 %d ========" % (
        len(RESULTS), len(RESULTS) - len(failed), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
