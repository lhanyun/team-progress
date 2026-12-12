#!/usr/bin/env python3
"""建仓脚本（references/init.md §0 阶梯②：默认路径 GitHub 私有空仓，两阶段确认）。

用法：
  阶段一（只查不建）：
    python3 scripts/create_data_repo.py --check --name <repo> [--api-base <url>] [--json]
  阶段二（复核登录名后创建）：
    python3 scripts/create_data_repo.py --create --name <repo> --expect-login <login> \
        [--api-base <url>] [--json]

两阶段确认（防误账号/误建仓）：--check 经 GET /user 显示**实际登录名**、repo_url、
名称是否已存在（不创建）；负责人确认账号与仓名后，--create --expect-login 复核登录名
一致才 POST /user/repos 创建私有空仓（登录名不符 → 拒绝，无 POST）。

权限判定不做 POST 前预判，按响应映射：
  201 → created；403/404 → forbidden（降级：提供已有远端【阶梯①】或网页手动建仓【阶梯③】）；
  401 → no_auth；422 → 查存在性：已存在且 push --dry-run 写探针通过 → exit 10 复用；
  不可写或名称非法（GET /repos 404）→ exit 1 给指引。
  --check 存在性同按状态映射：200 → 存在；404 → 不存在；401 → no_auth；
  其余（403/500…）→ error exit 1（服务端错误不视为「不存在」）。

退出码（避开 argparse 用法错误的 2）：0 = created；10 = exists（可复用）；11 = forbidden；
12 = no_auth；1 = 其他（网络失败有界重试后仍失败、登录名不符、同名仓不可写等）。
--json 输出 {"status": "created|exists|forbidden|no_auth|error|ok", ...}。

Token（仅默认路径需要）：TEAM_PROGRESS_GITHUB_TOKEN 显式提供时优先；否则
`git credential fill`（protocol=https, host=web 基址：api.github.com → github.com）。
取得后立即注册脱敏（common.redact_register_secret）；一切错误输出经 common.redact，
令牌值绝不进入输出。422 写探针在 Token 来自环境变量时注入临时 credential helper
（值经 $TEAM_PROGRESS_GITHUB_TOKEN 引用，见 write_probe_args）。
GIT_TERMINAL_PROMPT=0；仅标准库（urllib.request）。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import redact, redact_register_secret  # noqa: E402
from preflight import probe_git_write  # noqa: E402

DEFAULT_API_BASE = "https://api.github.com"
HTTP_TIMEOUT = 20.0
HTTP_RETRIES = 3
TOKEN_ENV = "TEAM_PROGRESS_GITHUB_TOKEN"


class NetworkError(Exception):
    """网络失败（有界重试后仍不可达）。"""


def _parse_json(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def _message(text):
    payload = _parse_json(text) or {}
    return str(payload.get("message") or (text or "").strip()[:200])


def credential_fill(host: str) -> str:
    """`git credential fill`（protocol=https）取 Token；无凭证返回空串。

    payload 为 str（text=True 模式下 input 必须是 str，传 bytes 会 AttributeError）。
    """
    payload = "protocol=https\nhost=%s\n\n" % host
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="false")
    try:
        proc = subprocess.run(["git", "credential", "fill"], input=payload,
                              capture_output=True, text=True, env=env, timeout=15)
    except (subprocess.TimeoutExpired, OSError):
        return ""
    if proc.returncode != 0:
        return ""
    for line in proc.stdout.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1].strip()
    return ""


def resolve_token(api_base: str):
    """TEAM_PROGRESS_GITHUB_TOKEN 显式优先；否则 git credential fill。

    凭证查询 host 取 web 基址（api.github.com → github.com）：credential helper 按
    web 域存储，按 API 域查询永远落空。返回 (token, from_env)——from_env 标记
    Token 是否来自环境变量（422 写探针凭证注入的依据）。取得后立即注册脱敏——
    此后任何含该值的输出整体替换为 [REDACTED]。
    """
    value = os.environ.get(TOKEN_ENV, "").strip()
    from_env = bool(value)
    if not value:
        host = urllib.parse.urlparse(web_base(api_base)).hostname or "github.com"
        value = credential_fill(host)
    if value:
        redact_register_secret(value)
    return value, from_env


def api_request(method, url, token="", body=None):
    """单次 API 调用 → (status, json, raw_text)。HTTPError 返回状态码；网络错误抛异常。"""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "team-progress-create-data-repo")
    if token:
        req.add_header("Authorization", "Bearer %s" % token)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            text = resp.read().decode("utf-8", "replace")
            return resp.status, _parse_json(text), text
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        return exc.code, _parse_json(text), text


def api_call(method, url, token="", body=None):
    """API 调用 + 网络失败有界重试（≤3，退避 1s/2s）。"""
    last_err = ""
    for attempt in range(1, HTTP_RETRIES + 1):
        try:
            return api_request(method, url, token=token, body=body)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            last_err = redact(str(exc))
            if attempt < HTTP_RETRIES:
                time.sleep(attempt)
    raise NetworkError(last_err or "网络失败")


def web_base(api_base: str) -> str:
    """API 基址 → 仓库 web 基址（api.github.com → github.com；自定义端点按 host 原样）。"""
    parsed = urllib.parse.urlparse(api_base)
    host = parsed.hostname or "github.com"
    if host.startswith("api."):
        host = host[len("api."):]
    netloc = "%s:%d" % (host, parsed.port) if parsed.port else host
    return "%s://%s" % (parsed.scheme or "https", netloc)


def repo_url_for(api_base: str, login: str, name: str) -> str:
    return "%s/%s/%s.git" % (web_base(api_base), login, name)


def write_probe_args(token_from_env: bool):
    """422 写探针的凭证注入参数（install.sh 同款模式）。

    仅当 Token 来自 TEAM_PROGRESS_GITHUB_TOKEN 环境变量时注入临时 credential helper：
    argv 只含环境变量名（$TEAM_PROGRESS_GITHUB_TOKEN），令牌值绝不进 argv/日志。
    追加而非清空既有 helper（无 credential.helper= 置空），宿主已配置的凭证仍先被咨询。
    """
    if not token_from_env:
        return []
    helper = "!f(){ echo username=x-access-token; echo password=$%s; }; f" % TOKEN_ENV
    return ["-c", "credential.helper=%s" % helper]


def main():
    parser = argparse.ArgumentParser(
        description="team-progress 建仓脚本（默认路径：GitHub 私有空仓，两阶段确认）")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true",
                      help="只查不建：显示实际登录名、repo_url、名称是否已存在")
    mode.add_argument("--create", action="store_true",
                      help="创建私有空仓（须与 --expect-login 同用，复核登录名一致才创建）")
    parser.add_argument("--name", required=True, help="仓库名（如 team-progress-data）")
    parser.add_argument("--expect-login", dest="expect_login",
                        help="--create 必填：--check 显示的登录名（复核一致才 POST）")
    parser.add_argument("--api-base", default=DEFAULT_API_BASE,
                        help="API 基址（默认 %s；自检可指向假端点）" % DEFAULT_API_BASE)
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args()

    if args.create and not args.expect_login:
        parser.error("--create 必须与 --expect-login 同用（复核 --check 显示的登录名，防误账号）")

    api_base = args.api_base.rstrip("/")
    token, token_from_env = resolve_token(api_base)

    def emit(status, exit_code, detail="", fix="", **fields):
        payload = {"status": status, "detail": redact(detail)}
        if fix:
            payload["fix"] = fix
        payload.update(fields)
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("状态: %s" % status)
            if detail:
                print("说明: %s" % redact(detail))
            if fix:
                print("指引: %s" % fix)
            for key, value in fields.items():
                print("%s: %s" % (key, value))
        return exit_code

    def get_user():
        """GET /user → (login, exit_code)；失败时已 emit，exit_code 非 None。"""
        try:
            status, payload, text = api_call("GET", api_base + "/user", token=token)
        except NetworkError as exc:
            return None, emit("error", 1, detail="GET /user 失败: %s" % exc,
                              fix="检查网络与 --api-base 后重试")
        if status == 401:
            return None, emit("no_auth", 12,
                              detail="GET /user 返回 401（Token 无效或未配置）",
                              fix="检查 %s 或 git credential（github.com）" % TOKEN_ENV)
        if status != 200:
            return None, emit("error", 1,
                              detail="GET /user 失败（HTTP %d）: %s" % (status, _message(text)))
        login = str((payload or {}).get("login") or "")
        if not login:
            return None, emit("error", 1, detail="GET /user 未返回 login")
        return login, None

    def get_repo(login, name):
        """GET /repos/<login>/<name> → (status, payload, text) 或 (None, None, NetworkError)。"""
        try:
            return api_call("GET", "%s/repos/%s/%s" % (api_base, login, name), token=token)
        except NetworkError as exc:
            return None, None, exc

    if args.check:
        login, err = get_user()
        if err is not None:
            return err
        repo_url = repo_url_for(api_base, login, args.name)
        status, payload, text = get_repo(login, args.name)
        if status is None:
            return emit("error", 1, detail="GET /repos/%s/%s 失败: %s" % (login, args.name, text),
                        fix="检查网络后重试")
        # 存在性按状态码严格映射：服务端错误（403/500…）≠「不存在」
        if status == 200:
            clone_url = str((payload or {}).get("clone_url") or "")
            return emit("ok", 0, detail="%s（存在: 是）" % login,
                        login=login, repo_url=repo_url, exists=True, clone_url=clone_url or None)
        if status == 404:
            return emit("ok", 0, detail="%s（存在: 否）" % login,
                        login=login, repo_url=repo_url, exists=False, clone_url=None)
        if status == 401:
            return emit("no_auth", 12,
                        detail="GET /repos/%s/%s 返回 401（Token 无效或未配置）" % (login, args.name),
                        fix="检查 %s 或 git credential（github.com）" % TOKEN_ENV)
        return emit("error", 1,
                    detail="GET /repos/%s/%s 失败（HTTP %d）: %s" % (login, args.name, status, _message(text)),
                    fix="检查网络与 Token 权限后重试（存在性未知，不视为不存在）",
                    login=login, repo_url=repo_url)

    # --create：登录名复核 → POST /user/repos（权限按响应映射，不做 POST 前预判）
    login, err = get_user()
    if err is not None:
        return err
    if login != args.expect_login:
        return emit("error", 1,
                    detail="登录名不符（实际 %s，期望 %s）：未创建任何仓库"
                          % (login, args.expect_login),
                    fix="用 --check 重新确认实际登录名后再试")
    repo_url = repo_url_for(api_base, login, args.name)
    try:
        status, payload, text = api_call(
            "POST", api_base + "/user/repos", token=token,
            body={"name": args.name, "private": True})
    except NetworkError as exc:
        return emit("error", 1, detail="POST /user/repos 失败: %s" % exc,
                    fix="检查网络后重试（重跑不会重复创建：已存在时按 exists 复用）")
    if status == 201:
        clone_url = str((payload or {}).get("clone_url") or repo_url)
        return emit("created", 0, detail="私有空仓已创建（private: true）",
                    login=login, repo_url=repo_url, clone_url=clone_url,
                    next_step="preflight → clone → init_repo.py → first_push.py")
    if status in (403, 404):
        return emit("forbidden", 11,
                    detail="建仓被拒（HTTP %d）: %s" % (status, _message(text)),
                    fix="缺建仓权限：提供已有可写 Git 远端（阶梯①）；或降级阶梯③在 GitHub 网页"
                        "手动创建私有空仓（不初始化 README）后把克隆地址交回阶梯①（未创建任何仓库）",
                    login=login)
    if status == 401:
        return emit("no_auth", 12, detail="POST /user/repos 返回 401: %s" % _message(text),
                    fix="检查 %s 或 git credential（github.com）" % TOKEN_ENV)
    if status == 422:
        rstatus, rpayload, rtext = get_repo(login, args.name)
        if rstatus is None:
            return emit("error", 1, detail="GET /repos/%s/%s 失败: %s" % (login, args.name, rtext),
                        fix="检查网络后重试")
        if rstatus == 200:
            clone_url = str((rpayload or {}).get("clone_url") or repo_url)
            # 写探针注入临时凭证（仅 Token 来自环境变量时；值经 $VAR 引用，不入 argv）
            w_status, w_detail, _ = probe_git_write(
                clone_url, extra_args=write_probe_args(token_from_env))
            if w_status == "OK":
                return emit("exists", 10,
                            detail="同名仓库已存在且可写（push --dry-run 写探针通过），直接复用",
                            login=login, repo_url=repo_url, clone_url=clone_url)
            return emit("error", 1,
                        detail="同名仓库已存在但不可写（写探针被拒: %s）" % w_detail,
                        fix="提供已有可写远端（阶梯①）或更换仓库名",
                        login=login, repo_url=repo_url)
        return emit("error", 1,
                    detail="名称被拒（HTTP 422 且未被占用）: %s" % _message(rtext or text),
                    fix="更换仓库名，或降级阶梯③网页手动建仓")
    return emit("error", 1, detail="POST /user/repos 失败（HTTP %d）: %s" % (status, _message(text)),
                login=login, repo_url=repo_url)


if __name__ == "__main__":
    sys.exit(main())
