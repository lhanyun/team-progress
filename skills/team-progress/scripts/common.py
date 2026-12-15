#!/usr/bin/env python3
"""team-progress 共享工具库（纯 Python 标准库，宿主无关）。

提供：路径安全（safe_path）、ID/日期校验、更新期计算、YAML 子集解析、
错误脱敏、Git 调用封装、数据仓库文件解析与状态文件键级合并规则。

规则出处：references/data-conventions.md（数据仓库契约）。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


# ---------------------------------------------------------------------------
# 常量与校验规则
# ---------------------------------------------------------------------------

TEAM_YAML = "team.yaml"
MEMBERS_DIR = "members"
MEETINGS_DIR = "meetings"
ACTIONS_DIR = "actions"
WEEKLY_DIR = "weekly"
MEETINGS_STATE = "meetings/_state.json"
WEEKLY_STATE = "weekly/_state.json"

# 保留名：member_id 不得使用（N7）
RESERVED_NAMES = ("team", "members", "meetings", "actions", "weekly", "_state")

MEMBER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
RECORD_ID_RE = re.compile(r"^[0-9]+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
GOAL_ID_RE = re.compile(r"^G-[a-z0-9][a-z0-9-]{0,31}-\d{2,}$")
ACTION_ID_RE = re.compile(r"^A-\d{3,}$")

# 目标状态枚举（N10）：done=验收标准达成；closed=放弃/关闭，仅负责人操作
GOAL_STATUSES = ("active", "at_risk", "done", "closed")
# 待办状态枚举
ACTION_STATUSES = ("open", "in_progress", "blocked", "done", "cancelled")
# 调度任务状态（N9）：后两态须准确标记「未启用」
TASK_STATUSES = ("registered", "pending_manual", "unsupported")
# 会议同步记录状态（N2）
MEETING_SYNC_STATUSES = (
    "synced",
    "pending_minutes",
    "permission_error",
    "connection_error",
    "validation_error",
)

# 内容版本判定（M6）：C_t = 最近一次触及内容路径的提交。
# 内容路径 = team.yaml | members/** | actions/** | meetings/**，
# 但 meetings/_state.json 与 weekly/_state.json 是状态文件，按「文件精确排除」，
# 不得按目录前缀把状态文件算作内容提交。
STATE_EXACT_FILES = ("meetings/_state.json", "weekly/_state.json")


def is_content_path(path: str) -> bool:
    """判断一个仓库相对路径是否属于「内容路径」（参与源 commit 版本判定）。"""
    if path in STATE_EXACT_FILES:
        return False
    if path == TEAM_YAML:
        return True
    for prefix in (MEMBERS_DIR + "/", ACTIONS_DIR + "/", MEETINGS_DIR + "/"):
        if path.startswith(prefix):
            return True
    return False


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class TeamProgressError(Exception):
    """基础异常，str(err) 已脱敏。"""


class SafePathError(TeamProgressError):
    pass


class YAMLError(TeamProgressError):
    pass


class GitError(TeamProgressError):
    pass


class ConfigError(TeamProgressError):
    pass


# ---------------------------------------------------------------------------
# 脱敏（凭证与错误输出一律脱敏；密钥禁止写入 Git 与日志）
# ---------------------------------------------------------------------------

_REDACT_PATTERNS = (
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{8,}"), "gh*_***REDACTED***"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{8,}"), "github_pat_***REDACTED***"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer ***REDACTED***"),
    (re.compile(r"https?://[^\s/:@]+:[^\s/@]+@"), "https://***:***@"),
    (
        re.compile(r"(?i)\b(token|password|passwd|secret|api[_-]?key)\b\s*[:=]\s*\S+"),
        r"\1=***REDACTED***",
    ),
)

# 运行期注册的密钥字面值（W7）：进程内持有，绝不落盘/入日志
_REGISTERED_SECRETS: list = []


def redact_register_secret(value: str) -> None:
    """注册密钥字面值：此后任何含该值的输出整体替换为 ``[REDACTED]``（W7）。

    模式匹配覆盖不到裸密钥（如 ``invalid token abc123``）；各流程启动时读取
    宿主注入的实际密钥值并注册，值只存在于本进程内。
    """
    value = str(value or "").strip()
    if value and value not in _REGISTERED_SECRETS:
        _REGISTERED_SECRETS.append(value)


def redact(text: str) -> str:
    """移除常见凭证形态与已注册密钥字面值，用于一切对外错误输出。"""
    if not text:
        return text
    out = str(text)
    for secret in _REGISTERED_SECRETS:
        out = out.replace(secret, "[REDACTED]")
    for pattern, repl in _REDACT_PATTERNS:
        out = pattern.sub(repl, out)
    return out


# ---------------------------------------------------------------------------
# 路径与命名边界（N7）
# ---------------------------------------------------------------------------


def safe_path(*parts: str) -> str:
    """所有仓库内路径拼接统一过检：拒绝 ``..``、绝对路径、反斜杠与控制字符。"""
    for part in parts:
        if not isinstance(part, str) or not part:
            raise SafePathError("路径分段为空")
        if part in (".", ".."):
            raise SafePathError("路径分段不得为 . 或 ..")
        if "/" in part or "\\" in part:
            raise SafePathError("路径分段不得包含分隔符: %r" % part)
        if ":" in part:
            raise SafePathError("路径分段不得包含冒号: %r" % part)
        for ch in part:
            if ord(ch) < 32 or ord(ch) == 127:
                raise SafePathError("路径分段包含控制字符")
    joined = "/".join(parts)
    if joined.startswith("/") or joined.startswith("\\"):
        raise SafePathError("不得使用绝对路径")
    return joined


def validate_member_id(member_id: str) -> None:
    if not MEMBER_ID_RE.match(member_id or ""):
        raise ConfigError(
            "member_id 非法: %r（须匹配 ^[a-z0-9][a-z0-9-]{0,31}$）" % member_id
        )
    if member_id in RESERVED_NAMES:
        raise ConfigError("member_id 与保留名冲突: %r" % member_id)


def validate_record_id(record_id: str) -> None:
    if not RECORD_ID_RE.match(record_id or ""):
        raise ConfigError("会议记录 ID 非法: %r（须为纯数字）" % record_id)


def validate_date(value: str) -> date:
    """日期须匹配 ^\\d{4}-\\d{2}-\\d{2}$ 且为真实日历日。"""
    if not DATE_RE.match(value or ""):
        raise ConfigError("日期格式非法: %r（须为 YYYY-MM-DD）" % value)
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ConfigError("日期不是真实日历日: %r" % value) from exc


# ---------------------------------------------------------------------------
# 按更新日期计算所属周
# ---------------------------------------------------------------------------

SUPPORTED_CADENCE = ("weekly",)


def _zone(name: str):
    if ZoneInfo is None:
        raise ConfigError("运行环境缺少 zoneinfo，无法使用时区 %s" % name)
    try:
        return ZoneInfo(name)
    except Exception as exc:  # noqa: BLE001
        raise ConfigError("时区非法: %r（%s）" % (name, redact(str(exc)))) from exc


def today_in_zone(timezone_name: str) -> date:
    return datetime.now(_zone(timezone_name)).date()


def period_start_for(day: date, cadence: str) -> date:
    """报告日期所属更新期的期起始日。weekly 节奏以周一为周期起点。"""
    if cadence not in SUPPORTED_CADENCE:
        raise ConfigError("暂不支持的汇总节奏: %r（当前支持 %s）" % (cadence, SUPPORTED_CADENCE))
    return day - timedelta(days=day.weekday())


def next_period_start(start: date, cadence: str = "weekly") -> date:
    if cadence not in SUPPORTED_CADENCE:
        raise ConfigError("暂不支持的汇总节奏: %r" % cadence)
    return start + timedelta(days=7)


# ---------------------------------------------------------------------------
# YAML 子集解析（team.yaml / update 头部）
# ---------------------------------------------------------------------------


def _strip_comment(line: str) -> str:
    out, quote = [], None
    for ch in line:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            continue
        if ch == "#":
            break
        out.append(ch)
    return "".join(out).rstrip()


def _split_flow(text: str):
    parts, buf, depth, quote = [], [], 0, None
    for ch in text:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            continue
        if ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_scalar(text: str):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        value = text[1:-1]
        return value.replace("''", "'") if text[0] == "'" else value
    if text in ("null", "~", ""):
        return None
    if text == "true":
        return True
    if text == "false":
        return False
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [_parse_scalar(p) for p in _split_flow(inner)] if inner else []
    if text.startswith("{") and text.endswith("}"):
        inner = text[1:-1].strip()
        result = {}
        if inner:
            for part in _split_flow(inner):
                kv = _split_key(part)
                if kv is None:
                    raise YAMLError("流式映射项缺少冒号: %r" % part)
                result[kv[0]] = _parse_scalar(kv[1])
        return result
    return text


def _split_key(content: str):
    depth, quote = 0, None
    for idx, ch in enumerate(content):
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            continue
        if ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == ":" and depth == 0:
            if idx + 1 == len(content) or content[idx + 1] == " ":
                return content[:idx].strip(), content[idx + 1 :].strip()
    return None


def load_yaml_text(text: str):
    """解析 YAML 子集：嵌套映射、块式列表（标量/映射）、流式列表/映射、注释。"""
    lines = []
    for raw in text.splitlines():
        stripped = _strip_comment(raw)
        if not stripped.strip():
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        lines.append([indent, stripped.strip()])
    if not lines:
        return {}
    value, _ = _parse_block(lines, 0, lines[0][0])
    return value


def _parse_block(lines, i, indent):
    if lines[i][1] == "-" or lines[i][1].startswith("- "):
        return _parse_list(lines, i, indent)
    return _parse_map(lines, i, indent)


def _parse_map(lines, i, indent):
    result = {}
    while i < len(lines):
        line_indent, content = lines[i]
        if line_indent < indent:
            break
        if line_indent > indent:
            raise YAMLError("缩进异常: %r" % content)
        if content == "-" or content.startswith("- "):
            break
        kv = _split_key(content)
        if kv is None:
            raise YAMLError("期望 key: value，得到: %r" % content)
        key, rest = kv
        if rest:
            result[key] = _parse_scalar(rest)
            i += 1
        else:
            if i + 1 < len(lines) and lines[i + 1][0] > indent:
                value, i = _parse_block(lines, i + 1, lines[i + 1][0])
                result[key] = value
            else:
                result[key] = None
                i += 1
    return result, i


def _parse_list(lines, i, indent):
    result = []
    while i < len(lines):
        line_indent, content = lines[i]
        if line_indent != indent or not (content == "-" or content.startswith("- ")):
            break
        item_text = content[2:].strip() if content.startswith("- ") else ""
        if not item_text:
            if i + 1 < len(lines) and lines[i + 1][0] > indent:
                value, i = _parse_block(lines, i + 1, lines[i + 1][0])
                result.append(value)
            else:
                result.append(None)
                i += 1
            continue
        kv = _split_key(item_text)
        if kv is None:
            result.append(_parse_scalar(item_text))
            i += 1
        else:
            # 映射列表项：首键内联，后续键位于 indent+2
            lines[i] = [indent + 2, item_text]
            value, i = _parse_map(lines, i, indent + 2)
            result.append(value)
    return result, i


# ---------------------------------------------------------------------------
# Git 封装
# ---------------------------------------------------------------------------


def run_git(args, cwd=None, check=True, timeout=None):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        proc = subprocess.run(
            ["git"] + list(args), cwd=str(cwd) if cwd else None,
            capture_output=True, text=True, env=env, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise GitError(redact("git %s 超时（%s 秒）：目标不可达或网络中断" % (args[0], timeout)))
    if check and proc.returncode != 0:
        raise GitError(redact((proc.stderr or proc.stdout).strip() or "git %s 失败" % args[0]))
    return proc


# ---------------------------------------------------------------------------
# 默认分支探测（data-conventions.md §推送协议：branch_state 唯一口径）
# ---------------------------------------------------------------------------

# empty（空仓，首推通告分支）| branch（默认分支名，复用）| unknown（悬空 HEAD，禁止推送）
DEFAULT_BRANCH_STATES = ("empty", "branch", "unknown")


def parse_symref_head(text: str):
    """解析 ``git ls-remote --symref <url> HEAD`` 输出 → (通告分支名, HEAD sha)。

    正常输出两行：``ref: refs/heads/<分支>\\tHEAD`` 与 ``<sha>\\tHEAD``；
    unborn symref 只有 ``ref:`` 行（无 sha 行）；悬空 HEAD 无输出。
    """
    name = sha = None
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        left, _, right = line.partition("\t")
        left, right = left.strip(), right.strip()
        if left.startswith("ref: "):
            target = left[len("ref: "):].strip()
            if target.startswith("refs/heads/") and target != "refs/heads/":
                name = target[len("refs/heads/"):]
        elif right == "HEAD" and not left.startswith("ref:") and re.match(r"^[0-9a-f]{40,64}$", left):
            sha = left
    return name, sha


def classify_branch_state(refs, symref_name, symref_sha):
    """branch_state 三分支（严格口径）：

    refs=0 → empty（default_branch=通告名，若有）；
    refs>0 且 symref+sha → branch；其余（refs>0 无有效 symref）→ unknown（悬空 HEAD）。
    """
    count = len(refs)
    if count == 0:
        return {"ok": True, "branch_state": "empty", "default_branch": symref_name,
                "refs_count": 0, "error": ""}
    if symref_name and symref_sha:
        return {"ok": True, "branch_state": "branch", "default_branch": symref_name,
                "refs_count": count, "error": ""}
    return {"ok": True, "branch_state": "unknown", "default_branch": None,
            "refs_count": count, "error": ""}


def detect_default_branch(url: str, timeout: float = 45.0):
    """两路探测远端默认分支：``ls-remote <url>``（全部引用）+ ``ls-remote --symref <url> HEAD``。

    返回 dict：``ok`` / ``branch_state`` / ``default_branch`` / ``refs_count`` /
    ``ref_names`` / ``error``（探测本身失败——不可达/超时——时 ``ok=False`` 且
    ``branch_state=None``，error 已脱敏；**不抛异常**，调用方按 GAP/失败处理）。
    """
    try:
        proc = run_git(["ls-remote", url], check=False, timeout=timeout)
    except GitError as exc:
        return {"ok": False, "branch_state": None, "default_branch": None, "refs_count": 0,
                "ref_names": [], "error": redact(str(exc))}
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout).strip().splitlines()
        return {"ok": False, "branch_state": None, "default_branch": None, "refs_count": 0,
                "ref_names": [], "error": redact(lines[0] if lines else "未知错误")}
    refs = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    try:
        sym = run_git(["ls-remote", "--symref", url, "HEAD"], check=False, timeout=timeout)
    except GitError as exc:
        return {"ok": False, "branch_state": None, "default_branch": None, "refs_count": len(refs),
                "ref_names": [ln.split("\t")[1] for ln in refs if "\t" in ln],
                "error": redact(str(exc))}
    if sym.returncode != 0:
        lines = (sym.stderr or sym.stdout).strip().splitlines()
        return {"ok": False, "branch_state": None, "default_branch": None, "refs_count": len(refs),
                "ref_names": [ln.split("\t")[1] for ln in refs if "\t" in ln],
                "error": redact(lines[0] if lines else "未知错误")}
    name, sha = parse_symref_head(sym.stdout)
    info = classify_branch_state(refs, name, sha)
    info["ref_names"] = [ln.split("\t")[1] for ln in refs if "\t" in ln]
    return info


# ---------------------------------------------------------------------------
# team.yaml 配置
# ---------------------------------------------------------------------------


def folder_key(value):
    return unicodedata.normalize("NFC", value).casefold()


def validate_folder(folder):
    """目录只允许一个跨平台可用的路径段。"""
    if (not isinstance(folder, str) or not folder or folder.startswith(".")
            or folder != folder.strip() or folder.endswith(".")
            or len(folder.encode("utf-8")) > 240
            or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', folder)
            or folder_key(folder) == "readme.md"
            or re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?", folder)):
        raise ConfigError(f"成员目录名不可用：{folder!r}")


@dataclass
class Member:
    member_id: str
    name: str = ""
    folder: str = ""

    def __post_init__(self):
        if not self.folder:
            self.folder = self.member_id


@dataclass
class TeamConfig:
    name: str = ""
    timezone: str = "Asia/Shanghai"
    cadence: str = "weekly"
    roles: dict = field(default_factory=lambda: {"lead": "负责人", "member": "成员"})
    members: list = field(default_factory=list)
    meeting_selector: str = ""
    mcp_enabled: bool = True
    raw: dict = field(default_factory=dict)

    def member_by_folder(self, folder):
        return next((m for m in self.members if m.folder == folder), None)

    def member_by_id(self, member_id):
        for m in self.members:
            if m.member_id == member_id:
                return m
        return None

def load_team_config(repo: Path) -> TeamConfig:
    path = Path(repo) / TEAM_YAML
    if not path.exists():
        raise ConfigError("缺少 %s（先运行 scripts/init_repo.py 完成初始化）" % TEAM_YAML)
    return parse_team_config(path.read_text(encoding="utf-8"))


def parse_team_config(text: str) -> TeamConfig:
    try:
        raw = load_yaml_text(text)
    except YAMLError as exc:
        raise ConfigError("team.yaml 解析失败: %s" % redact(str(exc))) from exc
    if not isinstance(raw, dict):
        raise ConfigError("team.yaml 顶层结构须为映射")

    team = raw.get("team") or {}
    if not isinstance(team, dict):
        raise ConfigError("team.yaml 的 team 段须为映射")
    name = str(team.get("name") or "")
    tz = str(team.get("timezone") or "Asia/Shanghai")
    cadence = "weekly"
    if isinstance(team.get("cadence"), dict):
        cadence = str(team["cadence"].get("update") or "weekly")
    roles = team.get("roles") if isinstance(team.get("roles"), dict) else {}
    _zone(tz)  # 提前暴露时区错误
    if cadence not in SUPPORTED_CADENCE:
        raise ConfigError("暂不支持的汇总节奏: %r" % cadence)

    members = []
    seen = set()
    folders = set()
    for item in raw.get("members") or []:
        if not isinstance(item, dict):
            raise ConfigError("名册尚未分配成员编号，请先运行 scripts/init_repo.py。")
        mid = str(item.get("member_id") or "")
        if not mid:
            raise ConfigError("名册尚未分配成员编号，请先运行 scripts/init_repo.py。")
        validate_member_id(mid)
        if mid in seen:
            raise ConfigError("member_id 重复: %r" % mid)
        seen.add(mid)
        folder = item.get("folder", mid)
        validate_folder(folder)
        if folder_key(folder) in folders:
            raise ConfigError(f"成员目录重复：{folder}")
        folders.add(folder_key(folder))
        members.append(Member(member_id=mid, name=str(item.get("name") or mid), folder=folder))

    integrations = raw.get("integrations") or {}
    tm = integrations.get("tencent_meeting") or {}
    cfg = TeamConfig(
        name=name, timezone=tz, cadence=cadence, roles=dict(roles), members=members,
        meeting_selector=str(tm.get("selector") or ""), mcp_enabled=bool(tm.get("enabled", True)),
        raw=raw,
    )
    state = raw.get("state") or {}
    cfg.initialized_at = (state or {}).get("initialized_at")
    cfg.tasks_state = dict((state or {}).get("tasks") or {})
    return cfg


# ---------------------------------------------------------------------------
# 数据文件解析
# ---------------------------------------------------------------------------

_PLACEHOLDER_RE = re.compile(r"^（[^）]*）$")
_GOAL_HEADING_RE = re.compile(r"^##\s+(G-[A-Za-z0-9-]+)\s*(?:[·:：\s]\s*(.*))?$")


def parse_goals_text(text: str) -> list:
    """解析 goals.md：`## G-<id> · 标题` + `- 期限/验收标准/状态` 列表。

    跳过 `<!-- ... -->` 注释块（含跨行块）：模板/骨架注释中的格式示例
    不得被解析成真实目标（R1）。
    """
    goals, current = [], None
    in_comment = False
    for line in text.splitlines():
        stripped = line.strip()
        if in_comment:
            if "-->" in stripped:
                in_comment = False
            continue
        if stripped.startswith("<!--"):
            if "-->" not in stripped:
                in_comment = True
            continue
        m = _GOAL_HEADING_RE.match(stripped)
        if m:
            current = {
                "id": m.group(1),
                "title": (m.group(2) or "").strip(),
                "due": None,
                "acceptance": "",
                "status": "active",
            }
            goals.append(current)
            continue
        if current is not None and stripped.startswith("-"):
            kv = _split_key(stripped.lstrip("-").strip())
            if kv:
                key, value = kv[0], kv[1]
                if key == "期限":
                    current["due"] = str(value)
                elif key == "验收标准":
                    current["acceptance"] = str(value)
                elif key == "状态":
                    current["status"] = str(value)
    return goals
UPDATE_SECTIONS = ("进展", "产出", "阻塞", "下一步")


def _content_lines(lines):
    out = []
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#") or _PLACEHOLDER_RE.match(s):
            continue
        # 去掉列表标记，报告内联拼接用
        if s.startswith("- "):
            s = s[2:].strip()
        elif s.startswith("* "):
            s = s[2:].strip()
        if s:
            out.append(s)
    return out


def parse_update_text(text: str) -> dict:
    """保留自由正文，兼容带目标和固定章节的旧模板。"""
    lines = text.splitlines()
    front, rest = {}, lines
    if lines and lines[0].strip() == "---":
        for idx in range(1, len(lines)):
            if lines[idx].strip() != "---":
                continue
            try:
                header = load_yaml_text("\n".join(lines[1:idx]))
            except (TeamProgressError, ValueError):
                break  # Markdown 分隔线也可以是正文
            if isinstance(header, dict) and header.keys() & {"member", "period", "goals"}:
                front, rest = header, lines[idx + 1:]
            break
    goals = front.get("goals") or []
    if isinstance(goals, str):
        goals = [goals]
    if not isinstance(goals, list):
        goals = []
    body = "\n".join(rest).strip()
    sections = {key: [] for key in UPDATE_SECTIONS}
    current = None
    extra = []
    for line in rest:
        if line.startswith("## "):
            heading = line[3:].strip()
            current = heading if heading in UPDATE_SECTIONS else None
            if not current:
                extra.append(line)
            continue
        if line.startswith("#"):
            continue
        if current is not None:
            sections[current].extend(_content_lines([line]))
        elif not line.strip().startswith("<!--"):
            extra.append(line)
    return {
        "body": body,
        "extra": "\n".join(extra).strip(),
        "member": front.get("member"),
        "period": front.get("period"),
        "goals": [str(g) for g in goals],
        "sections": sections,
    }


_LEDGER_ROW_RE = re.compile(r"^\|(.+)\|\s*$")


def parse_ledger_text(text: str) -> list:
    """解析 actions/ledger.md 表格：ID | 事项 | 负责人 | 期限 | 状态 | 来源。

    来源格式 `<会议记录ID>#<事项序号>`（行动项匹配键，N10）或为空。
    """
    items = []
    for line in text.splitlines():
        m = _LEDGER_ROW_RE.match(line.strip())
        if not m:
            continue
        cells = [c.strip() for c in m.group(1).split("|")]
        if len(cells) < 6 or cells[0] in ("ID", "") or set(cells[0]) <= {"-", " ", ":"}:
            continue
        source = cells[5]
        record_id, item_index = "", None
        if source and "#" in source:
            rid, idx = source.rsplit("#", 1)
            if RECORD_ID_RE.match(rid):
                record_id, item_index = rid, idx
        items.append(
            {
                "id": cells[0],
                "item": cells[1],
                "owner": cells[2],
                "due": cells[3] or None,
                "status": cells[4] or "open",
                "source_record_id": record_id,
                "source_index": item_index,
            }
        )
    return items


# ---------------------------------------------------------------------------
# JSON 读写与状态文件键级合并（N10）
# ---------------------------------------------------------------------------


def load_json(path: Path, default):
    path = Path(path)
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ConfigError("JSON 解析失败 %s: %s" % (path, redact(str(exc)))) from exc


def write_json_atomic(path: Path, obj) -> None:
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def merge_state_maps(ours: dict, theirs: dict) -> dict:
    """``_state.json`` 冲突时的键级合并规则（N10）。

    - 映射递归合并；其余标量以远端（theirs）为准；
    - ``first_seen`` 与 ``period_start`` 取更早值、``retry_count`` 取更大值，
      保证重试计数与首次发现不被回退覆盖。
    """
    merged = dict(ours)
    for key, value in theirs.items():
        if key in ("first_seen", "period_start") and key in merged:
            merged[key] = min(str(merged[key]), str(value))
        elif key == "retry_count" and key in merged:
            try:
                merged[key] = max(int(merged[key]), int(value))
            except (TypeError, ValueError):
                merged[key] = value
        elif isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_state_maps(merged[key], value)
        else:
            merged[key] = value
    return merged


def utc_now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
