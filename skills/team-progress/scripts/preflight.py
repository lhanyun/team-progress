#!/usr/bin/env python3
"""前置检查（references/init.md §前置检查）：分级探测，逐项输出 OK / GAP / WARN 与修复建议。

检查项（源码仓库与数据仓库分开报告，读/写分别成项）：
  tool.git            git 可用
  source.read/write   源码仓库读 / 写（写失败仅 WARN：维护 Skill 才需要）
  data.read/write     数据仓库读 / 写（写失败为 GAP：初始化与两个定时任务必须推送）
  data.branch         数据仓库默认分支（branch_state: empty | branch | unknown；
                      unknown = 悬空 HEAD → GAP，禁止初始化与推送）
  mcp.tools           腾讯会议 MCP 工具列表可达（身份可用）
  mcp.minutes         纪要读取探针（一次发现工具调用，可区分无权限与列表为空）
  schedule            宿主调度能力探针
  branch.protection   数据仓库默认分支保护状态（未启用 → WARN）

MCP 探针通过 --mcp-config <file> 提供（JSON：{"command": [...], "records_tool": "...",
"records_arguments": {...}}）；records_arguments 为发现工具的时间窗参数（ISO 带时区，
由宿主适配层按团队时区生成，见 host-adapters.md）。MCP 客户端与密钥注册复用
mcp_call.py（Token 值注册进脱敏器，进程内持有）。schedule / branch-protection 通过
--probe <名称>=<文件> 提供宿主适配层写入的探针结果。未提供的探针项输出 WARN（未探测）与探测方法。
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    GitError,
    detect_default_branch,
    redact,
    run_git,
)
from mcp_call import McpStdioClient, register_secrets  # noqa: E402

PROBE_ITEM_NAMES = ("schedule", "branch-protection", "workbuddy-meeting")


class Report:
    def __init__(self):
        self.items = []

    def add(self, item, status, detail, fix="", extra=None):
        entry = {"item": item, "status": status, "detail": detail, "fix": fix}
        if extra is not None:
            entry["extra"] = extra
        self.items.append(entry)

    @property
    def has_gap(self):
        return any(i["status"] == "GAP" for i in self.items)

    def print_text(self):
        for i in self.items:
            line = "[%s] %-18s %s" % (i["status"], i["item"], i["detail"])
            if i["fix"]:
                line += " ｜修复: " + i["fix"]
            print(line)
        gaps = sum(1 for i in self.items if i["status"] == "GAP")
        warns = sum(1 for i in self.items if i["status"] == "WARN")
        oks = sum(1 for i in self.items if i["status"] == "OK")
        print("汇总: OK=%d WARN=%d GAP=%d（GAP>0 时禁止初始化，先修复）" % (oks, warns, gaps))


# ---------------------------------------------------------------------------
# Git 探针
# ---------------------------------------------------------------------------


def probe_git_read(url: str, timeout: float = 45.0):
    try:
        # 不过滤引用：空仓库（引用尚未建立）也能读通
        proc = run_git(["ls-remote", url], check=False, timeout=timeout)
    except GitError as exc:
        return "GAP", redact(str(exc)), "检查仓库地址、网络与读取凭证（宿主凭证配置）；探针超时按 GAP 处理"
    if proc.returncode == 0:
        refs = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        return "OK", "可读取引用（%d 个）" % len(refs), ""
    err = redact((proc.stderr or proc.stdout).strip().splitlines()[:1])
    return "GAP", "读取失败: %s" % (err[0] if err else "未知错误"), "检查仓库地址与读取凭证（宿主凭证配置）"


def probe_git_write(url: str, timeout: float = 60.0, extra_args=None):
    """push --dry-run 探针分支：不产生实际引用；403 即写权限缺失（可区分读通/写不通）。

    extra_args：额外 git -c 参数（如建仓脚本注入的临时 credential helper，值经
    环境变量名引用，不入 argv 日志）。超时按 GAP 处理，不抛异常。
    """
    with tempfile.TemporaryDirectory(prefix="tp-probe-") as td:
        probe_branch = "refs/heads/preflight-probe/%s" % uuid.uuid4().hex[:8]
        try:
            run_git(["init", "-q", "-b", "probe"], cwd=td, timeout=timeout)
            run_git(["-c", "user.email=preflight@team-progress", "-c", "user.name=preflight",
                     "commit", "-q", "--allow-empty", "-m", "preflight write probe"], cwd=td, timeout=timeout)
            proc = run_git(list(extra_args or []) + ["push", "--dry-run", url, "HEAD:" + probe_branch],
                           cwd=td, check=False, timeout=timeout)
        except GitError as exc:
            return "GAP", redact(str(exc)), "检查仓库地址、网络与写凭证（宿主凭证配置）；探针超时按 GAP 处理"
        if proc.returncode == 0:
            return "OK", "推送探针通过（--dry-run，未产生引用）", ""
        lines = (proc.stderr or proc.stdout).strip().splitlines()
        key = [ln for ln in lines if ln.strip()]
        return "GAP", "推送探针被拒: %s" % redact(key[0] if key else "未知错误"), (
            "为运行环境注入数据仓库写凭证（宿主凭证配置；禁止写入 Git/日志）"
        )


def probe_data_branch(report: Report, info, confirmed_branch=None):
    """data.branch：默认分支三分支（common.detect_default_branch 的唯一口径）。

    empty / branch → OK（首推经 first_push.py，不假定 main）；unknown（悬空 HEAD）→
    直接 GAP：再克隆得到空工作区、init 会重复脚手架，必须在托管方修复后重建本地克隆。
    负责人可用 --default-branch 显式确认默认分支：确认分支存在于远端 refs 时
    unknown 降为 WARN（允许继续，first_push --default-branch 走 WARN 语义）。
    """
    extra = {"branch_state": info["branch_state"], "default_branch": info["default_branch"]}
    if info["branch_state"] == "empty":
        report.add(
            "data.branch", "OK",
            "空仓（引用未建立）：首推将使用宿主通告分支（scripts/first_push.py，策略 B，不强制 main）",
            "", extra,
        )
    elif info["branch_state"] == "branch":
        report.add("data.branch", "OK", "默认分支: %s" % info["default_branch"], "", extra)
    else:  # unknown：悬空 HEAD
        branch_ref = "refs/heads/%s" % confirmed_branch if confirmed_branch else ""
        if confirmed_branch and branch_ref in info.get("ref_names", []):
            report.add(
                "data.branch", "WARN",
                "悬空 HEAD（refs>0 但默认分支不可判定）：负责人已显式确认默认分支 %s（--default-branch）；"
                "首推后请在托管方把 HEAD 指回该分支" % confirmed_branch,
                "first_push.py --default-branch %s 按 WARN 语义继续；再克隆依赖托管方修复 HEAD" % confirmed_branch,
                dict(extra, default_branch=confirmed_branch),
            )
        else:
            hint = ""
            if confirmed_branch:
                hint = "（--default-branch %s 不在远端引用中，未降级）" % confirmed_branch
            report.add(
                "data.branch", "GAP",
                "悬空 HEAD（refs>0 但默认分支不可判定）：再克隆得到空工作区、init 会重复脚手架——禁止初始化与推送%s"
                % hint,
                "在托管方把默认分支（HEAD）指回已有分支；修复后丢弃本地克隆重新 clone，再重跑 preflight；"
                "不通告 symref 的托管方可由负责人 --default-branch 显式确认（分支须存在于 refs）",
                extra,
            )


# ---------------------------------------------------------------------------
# MCP stdio 探针（客户端与密钥注册复用 mcp_call.py）
# ---------------------------------------------------------------------------


def probe_mcp(config: dict):
    """返回 (tools_status, tools_detail, minutes_status, minutes_detail)。"""
    command = config.get("command")
    if not isinstance(command, list) or not command:
        return "WARN", "mcp-config 缺少 command", "WARN", "未探测"
    records_tool = config.get("records_tool")
    records_arguments = config.get("records_arguments")
    if records_arguments is not None and not isinstance(records_arguments, dict):
        return "WARN", "mcp-config 的 records_arguments 必须是 JSON 对象", "WARN", "未探测"
    try:
        client = McpStdioClient([str(c) for c in command])
    except OSError as exc:
        return "GAP", "MCP 服务启动失败: %s" % redact(str(exc)), "GAP", "同左"
    try:
        init = client.call("initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "team-progress-preflight", "version": "1.0"},
        })
        client.call("notifications/initialized", notify=True)
        if "error" in init:
            return "GAP", "MCP initialize 失败: %s" % redact(str(init["error"])), "GAP", "身份不可用"
        tools_resp = client.call("tools/list", {})
        if "error" in tools_resp:
            return "GAP", "tools/list 失败: %s" % redact(str(tools_resp["error"])), "GAP", "工具列表不可达"
        tools = (tools_resp.get("result") or {}).get("tools") or []
        tools_detail = "MCP 身份可用，工具 %d 个" % len(tools)
        if not records_tool:
            return "OK", tools_detail, "WARN", "未配置 records_tool，跳过纪要读取探针"
        names = {str(t.get("name")) for t in tools}
        if str(records_tool) not in names:
            return "OK", tools_detail, "GAP", "发现工具 %r 不存在（可用: %s）" % (
                records_tool, ", ".join(sorted(names)) or "无",
            )
        # W5：探针调用发现工具，时间窗参数由宿主适配层生成（records_arguments）；
        # 未提供时以 {} 调用（供假代理/本地联调，官方 get_user_ended_meetings 必需时间窗）
        call = client.call("tools/call", {
            "name": str(records_tool),
            "arguments": records_arguments if records_arguments is not None else {},
        })
        if "error" in call:
            err_text = redact(str(call["error"]))
            low = err_text.lower()
            if any(k in low for k in ("permission", "403", "auth", "unauthorized", "denied", "forbid")):
                return "OK", tools_detail, "GAP", "纪要读取权限不足: %s" % err_text
            # 失败时输出官方参数校验信息（error 文本即官方 error_dictionary 口径）
            return "OK", tools_detail, "GAP", "纪要读取探针失败（官方校验信息）: %s" % err_text
        result = call.get("result") or {}
        content = result.get("content") or []
        args_note = "带时间窗参数" if records_arguments else "无参调用"
        return "OK", tools_detail, "OK", (
            "纪要读取探针通过（%s，返回 %d 项；空列表同样视为 OK，纪要未生成属下游状态）"
            % (args_note, len(content))
        )
    except TimeoutError as exc:
        return "GAP", "MCP 响应超时: %s" % redact(str(exc)), "GAP", "未探测（连接失败）"
    except Exception as exc:  # noqa: BLE001
        return "GAP", "MCP 探针失败: %s" % redact(str(exc)), "GAP", "未探测"
    finally:
        client.close()


# ---------------------------------------------------------------------------
# 宿主适配层探针结果文件
# ---------------------------------------------------------------------------


def load_probe_result(path: str):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return "WARN", "探针结果文件不可读: %s" % redact(str(exc)), ""
    status = str(data.get("status") or "").upper()
    if status not in ("OK", "GAP", "WARN"):
        status = "WARN"
    return status, str(data.get("detail") or ""), str(data.get("fix") or "")


def probe_schedule(report: Report, probe_file):
    if probe_file is None:
        report.add(
            "schedule", "WARN", "未探测（宿主适配层未提供调度探针结果）",
            "由宿主适配层运行能力探测并写入探针结果（host-adapters/<host>/；"
            "手动宿主将输出可导入/粘贴的任务配置并标记未启用）",
        )
        return
    status, detail, fix = load_probe_result(probe_file)
    if status == "OK" and "registered" not in detail and "tasks" not in detail:
        detail += "（确认两个任务按名注册且不重复）"
    report.add("schedule", status, detail or "调度能力探测完成", fix or "手动宿主导入 host-adapters 下 tasks 配置，并在 team.yaml state.tasks 标记 pending_manual")


def probe_workbuddy_meeting(report: Report, path):
    """Record capabilities verified in WorkBuddy's own runtime."""
    try:
        result = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = {}
    if not isinstance(result, dict):
        result = {}
    provider = result.get("provider")
    if provider in ("connector", "tmeet") and all(
        result.get(key) is True for key in ("discovery_verified", "minutes_verified", "selector_configured")
    ):
        report.add("meeting.readiness", "OK", f"WorkBuddy {provider} 读取就绪")
        return
    report.add("meeting.readiness", "WARN", "WorkBuddy 会议同步未就绪",
               "在任务运行环境验证会议发现、纪要读取与组会选择器（见 host-adapters/workbuddy/mcp.md）")


def probe_branch_protection(report: Report, probe_file):
    if probe_file is None:
        report.add(
            "branch.protection", "WARN",
            "未探测默认分支保护",
            "允许有权限的成员普通推送，禁用强制推送和删除；周报从 Git 复核成员进度提交。",
        )
        return
    try:
        data = json.loads(Path(probe_file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        report.add("branch.protection", "WARN", "探针结果不可读: %s" % redact(str(exc)), "")
        return
    protected = bool(data.get("protected"))
    detail = str(data.get("detail") or "")
    if protected:
        report.add("branch.protection", "OK", detail or "默认分支已启用分支保护")
    else:
        report.add(
            "branch.protection", "WARN", detail or "默认分支未启用分支保护",
            "配置默认分支时应允许成员普通推送，并禁止强制推送和删除。",
        )


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(description="team-progress 前置检查")
    parser.add_argument("--data-repo", required=True, help="数据仓库地址（必填）")
    parser.add_argument("--source-repo", help="Skill 源码仓库地址（可选，未指定则跳过该两项）")
    parser.add_argument(
        "--default-branch", dest="default_branch",
        help="负责人显式确认的默认分支（仅 unknown 悬空 HEAD 时生效：分支存在于远端 refs 即降级 WARN 允许继续）",
    )
    parser.add_argument("--mcp-config", help="MCP stdio 探针配置 JSON 文件")
    parser.add_argument(
        "--probe", action="append", default=[],
        metavar="NAME=FILE",
        help="宿主探针结果文件：schedule、branch-protection 或 workbuddy-meeting",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args()

    report = Report()
    # W7：注册宿主注入的密钥值（TENCENT_MEETING_TOKEN / TEAM_PROGRESS_GITEE_TOKEN），
    # 之后所有探针错误输出经 redact() 时裸密钥一并替换
    register_secrets()
    try:
        run_git(["--version"])
        report.add("tool.git", "OK", "git 可用")
    except Exception as exc:  # noqa: BLE001
        report.add("tool.git", "GAP", "git 不可用: %s" % redact(str(exc)), "安装 git ≥ 2.30")

    if args.source_repo:
        status, detail, fix = probe_git_read(args.source_repo)
        report.add("source.read", status, detail, fix)
        status, detail, fix = probe_git_write(args.source_repo)
        if status == "GAP":
            status, fix = "WARN", "团队运行只需源码仓库读权限；维护 Skill 版本才需要写权限"
        report.add("source.write", status, detail, fix)
    else:
        report.add("source.read", "WARN", "未指定 --source-repo，跳过源码仓库检查（本地安装可忽略）")
        report.add("source.write", "WARN", "同上")

    # 数据仓库：一次两路探测同时供 data.read 与 data.branch 使用（默认分支口径
    # 见 data-conventions.md §推送协议；不假定 main）
    branch_info = detect_default_branch(args.data_repo)
    if branch_info["ok"]:
        report.add("data.read", "OK", "可读取引用（%d 个）" % branch_info["refs_count"], "")
    else:
        report.add("data.read", "GAP", "读取失败: %s" % branch_info["error"],
                   "检查仓库地址、网络与读取凭证（宿主凭证配置）；探针超时按 GAP 处理")
        report.add("data.branch", "GAP", "无法探测默认分支: %s" % branch_info["error"],
                   "同上；修复后重跑 preflight（幂等）")
    status, detail, fix = probe_git_write(args.data_repo)
    report.add("data.write", status, detail, fix)
    if branch_info["ok"]:
        probe_data_branch(report, branch_info, confirmed_branch=args.default_branch)

    probes = {}
    for spec in args.probe:
        name, separator, path = spec.partition("=")
        if not separator or not path:
            parser.error("--probe 须为 NAME=FILE 形式")
        if name not in PROBE_ITEM_NAMES:
            parser.error("探针名称须为 %s" % "/".join(PROBE_ITEM_NAMES))
        probes[name] = path
    if "workbuddy-meeting" in probes and not args.mcp_config:
        probe_workbuddy_meeting(report, probes["workbuddy-meeting"])
    elif args.mcp_config:
        try:
            cfg = json.loads(Path(args.mcp_config).read_text(encoding="utf-8"))
            t_status, t_detail, m_status, m_detail = probe_mcp(cfg)
        except (OSError, ValueError) as exc:
            t_status, t_detail = "WARN", "mcp-config 不可读: %s" % redact(str(exc))
            m_status, m_detail = "WARN", "未探测"
        report.add("mcp.tools", t_status, t_detail, "检查 MCP 服务配置与腾讯会议身份")
        report.add("mcp.minutes", m_status, m_detail, "权限不足时在腾讯会议控制台为该应用开通纪要读取权限")
    else:
        report.add(
            "mcp.tools", "WARN", "未探测（未提供 --mcp-config）",
            "由宿主适配层提供 MCP stdio 命令与记录列表工具名（host-adapters/<host>/install.md）",
        )
        report.add("mcp.minutes", "WARN", "未探测", "同上")

    probe_schedule(report, probes.get("schedule"))
    probe_branch_protection(report, probes.get("branch-protection"))

    if args.json:
        print(json.dumps({"items": report.items, "has_gap": report.has_gap}, ensure_ascii=False, indent=2))
    else:
        report.print_text()
    return 1 if report.has_gap else 0


if __name__ == "__main__":
    sys.exit(main())
