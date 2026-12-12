#!/usr/bin/env python3
"""统一 MCP 调用入口（references/meeting-sync.md）：所有腾讯会议 MCP 调用一律经本脚本。

Agent 不直接调代理——Token 注册与脱敏集中在一个进程（R3）：
- 启动即读取环境变量 ``TENCENT_MEETING_TOKEN`` / ``TEAM_PROGRESS_GITEE_TOKEN``
  / ``TEAM_PROGRESS_GITHUB_TOKEN`` 并注册到脱敏器
  （``common.redact_register_secret``，值仅存在于本进程内）；
- stdout 输出的 JSON 与代理 stderr 诊断均经 ``common.redact`` 脱敏；
- 代理 stderr 只在失败时输出尾部若干行（脱敏后），避免旁路日志。

用法：
    python3 mcp_call.py --mcp-config <file> --tool <name> [--arguments '<json>']
    python3 mcp_call.py --mcp-config <file> --list-tools

--mcp-config（JSON，同 preflight）：``{"command": [...], "records_tool": "...",
"records_arguments": {...}}``；command 为拉起 MCP stdio 代理的完整命令。
退出码：0 = 调用完成；1 = 配置/调用失败（错误输出已脱敏）。
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import redact, redact_register_secret  # noqa: E402

MCP_CALL_TIMEOUT = 15.0
STDERR_TAIL_LINES = 8

# 环境变量名（只引用变量名，不引用值）
SECRET_ENV_VARS = (
    "TENCENT_MEETING_TOKEN",
    "TEAM_PROGRESS_GITEE_TOKEN",
    "TEAM_PROGRESS_GITHUB_TOKEN",
)


def register_secrets() -> None:
    """注册宿主注入的密钥值到脱敏器（W7）。值为空/未设置时跳过。"""
    for var in SECRET_ENV_VARS:
        value = os.environ.get(var, "").strip()
        if value:
            redact_register_secret(value)


class McpStdioClient:
    """stdio JSON-RPC 客户端（官方代理按行读 JSON）。

    代理 stderr 会被收集（脱敏后仅在失败诊断时输出尾部），不旁路打印。
    """

    def __init__(self, command):
        self.queue = queue.Queue()
        self.stderr_tail = []
        self.proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1,
        )
        self.reader = threading.Thread(target=self._pump_stdout, daemon=True)
        self.reader.start()
        self.stderr_reader = threading.Thread(target=self._pump_stderr, daemon=True)
        self.stderr_reader.start()
        self.next_id = 0

    def _pump_stdout(self):
        try:
            for line in self.proc.stdout:
                self.queue.put(line)
        except Exception:  # noqa: BLE001
            pass

    def _pump_stderr(self):
        try:
            for line in self.proc.stderr:
                self.stderr_tail.append(line.rstrip("\n"))
                if len(self.stderr_tail) > STDERR_TAIL_LINES:
                    del self.stderr_tail[:-STDERR_TAIL_LINES]
        except Exception:  # noqa: BLE001
            pass

    def call(self, method, params=None, timeout=MCP_CALL_TIMEOUT, notify=False):
        self.next_id += 1
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notify:
            payload["id"] = self.next_id
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        if notify:
            return None
        try:
            line = self.queue.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError("MCP 调用超时: %s" % method)
        try:
            return json.loads(line)
        except ValueError as exc:
            raise RuntimeError("MCP 响应非 JSON") from exc

    def close(self):
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            self.proc.kill()

    def redacted_stderr_tail(self) -> str:
        return redact("\n".join(self.stderr_tail).strip())


def load_mcp_config(path: str) -> dict:
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(cfg, dict) or not isinstance(cfg.get("command"), list) or not cfg["command"]:
        raise ValueError("mcp-config 缺少 command（拉起 MCP stdio 代理的完整命令）")
    return cfg


def main():
    parser = argparse.ArgumentParser(description="team-progress 统一 MCP 调用入口（输出已脱敏）")
    parser.add_argument("--mcp-config", required=True, help="MCP stdio 探针配置 JSON 文件")
    parser.add_argument("--tool", help="要调用的工具名（省略且无 --list-tools 时列出工具）")
    parser.add_argument("--arguments", default="{}", help="工具参数 JSON（默认 {}）")
    parser.add_argument("--list-tools", action="store_true", help="仅 initialize + tools/list")
    args = parser.parse_args()

    register_secrets()

    try:
        cfg = load_mcp_config(args.mcp_config)
    except (OSError, ValueError) as exc:
        print(redact("mcp-config 不可读: %s" % exc), file=sys.stderr)
        return 1

    try:
        arguments = json.loads(args.arguments)
        if not isinstance(arguments, dict):
            raise ValueError("arguments 必须是 JSON 对象")
    except ValueError as exc:
        print(redact("--arguments 解析失败: %s" % exc), file=sys.stderr)
        return 1

    try:
        client = McpStdioClient([str(c) for c in cfg["command"]])
    except OSError as exc:
        print(redact("MCP 服务启动失败: %s" % exc), file=sys.stderr)
        return 1

    try:
        init = client.call("initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "team-progress-mcp-call", "version": "1.0"},
        })
        client.call("notifications/initialized", notify=True)
        if "error" in init:
            print(redact("MCP initialize 失败: %s" % init["error"]), file=sys.stderr)
            return 1
        tools_resp = client.call("tools/list", {})
        if "error" in tools_resp:
            print(redact("tools/list 失败: %s" % tools_resp["error"]), file=sys.stderr)
            return 1
        tools = (tools_resp.get("result") or {}).get("tools") or []
        names = [str(t.get("name")) for t in tools]
        if args.list_tools or not args.tool:
            print(redact(json.dumps({"tools": names}, ensure_ascii=False, indent=2)))
            return 0
        if args.tool not in names:
            print(redact("工具 %r 不存在（可用: %s）" % (args.tool, ", ".join(names) or "无")),
                  file=sys.stderr)
            return 1
        call = client.call("tools/call", {"name": args.tool, "arguments": arguments})
        if "error" in call:
            print(redact("tools/call 失败: %s" % call["error"]), file=sys.stderr)
            tail = client.redacted_stderr_tail()
            if tail:
                print(redact("代理 stderr 尾部: %s" % tail), file=sys.stderr)
            return 1
        print(redact(json.dumps(call.get("result"), ensure_ascii=False, indent=2)))
        return 0
    except TimeoutError as exc:
        print(redact("MCP 响应超时: %s" % exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(redact("MCP 调用失败: %s" % exc), file=sys.stderr)
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
