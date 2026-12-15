#!/usr/bin/env python3
"""幂等初始化（references/init.md）：只补缺失项，不覆盖已有数据。

职责：
  1. 校验数据仓库为 Git 工作区，team.yaml 可解析、名册合法（member_id 规则/保留名/不重复）。
  2. 脚手架：members/<成员目录>/{profile.md,goals.md,updates/}、meetings/、
     actions/ledger.md、weekly/、meetings/_state.json、weekly/_state.json。
     已有文件一律保留（存在即跳过），模板绝不覆盖用户数据。
  3. 记录 state.initialized_at（仅首次写入）与 state.tasks.<name>（registered /
     pending_manual / unsupported），以任务名为准去重，不重复注册。
  4. 输出对账清单（kept / created）与分支保护配置指引。

脚本只操作本地工作区，不做 git 提交/推送；提交与推送按
references/data-conventions.md §推送协议 由宿主执行。
"""

from __future__ import annotations

import argparse
from collections import Counter
from html import escape
from urllib.parse import quote
from itertools import count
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
    TASK_STATUSES,
    TEAM_YAML,
    WEEKLY_DIR,
    WEEKLY_STATE,
    ConfigError,
    GitError,
    TeamProgressError,
    load_yaml_text,
    redact,
    run_git,
    utc_now_iso,
    validate_member_id,
    validate_folder,
    folder_key,
    write_json_atomic,
)

SKILL_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = SKILL_ROOT / "templates"

TASK_NAMES = ("meeting_sync", "weekly_report")
TASK_DEFS = {
    "meeting_sync": {
        "name": "team-progress-meeting-sync",
        "cron": "0 9 * * *",
        "desc": "组会同步：发现指定组会 → 获取智能纪要 → 提炼归档（references/meeting-sync.md）",
    },
    "weekly_report": {
        "name": "team-progress-weekly-report",
        "cron": "0 8 * * 1",
        "desc": "组周报：固定 Git 版本读取 → 生成 weekly/ 报告（references/weekly-report.md）",
    },
}


def render_profile(member: dict, roles: dict, dimensions: list) -> str:
    """按 team.yaml 的角色称呼与 info_dimensions 渲染成员档案（新成员文件生成用）。"""
    role_label = str(roles.get("member") or "成员")
    dim_lines = []
    for dim in dimensions:
        label = str(dim.get("label") or dim.get("key") or "").strip()
        if label:
            dim_lines.append("## %s\n（待填写）\n" % label)
    if not dim_lines:  # 未配置维度时退回默认三节
        dim_lines = ["## 研究方向\n（待填写）\n", "## 职责\n（待填写）\n", "## 当前阶段\n（待填写）\n"]
    return "# %s档案 · %s\n\n%s" % (role_label, member["member_id"], "\n".join(dim_lines))


def render_goals(member_id: str) -> str:
    """goals.md 骨架（目标 ID 规则内嵌，成员内递增不复用）。"""
    return (
        "# 阶段目标 · %s\n\n"
        "<!-- 目标 ID: G-%s-NN，成员内递增、不复用；由负责人维护。 -->\n"
        "<!-- 状态: active | at_risk | done | closed（done=验收标准达成；closed=放弃/关闭，仅负责人操作）。 -->\n"
        "<!-- 格式示例（复制后填写）：\n"
        "## G-%s-01 目标标题\n"
        "- 期限: YYYY-MM-DD\n"
        "- 验收标准: 达成标准\n"
        "- 状态: active\n"
        "-->\n" % (member_id, member_id, member_id)
    )

BRANCH_PROTECTION_GUIDE = """数据仓默认分支 %s：允许团队成员普通推送，禁止强制推送和删除。
  成员可在 members/README.md 按姓名打开进度目录。
  周报按成员目录归集进度。"""


def branch_protection_guide(default_branch):
    """分支保护指引参数化：显式分支名 > 探测值 > 通用「默认分支」文案。"""
    label = default_branch or "默认分支"
    return BRANCH_PROTECTION_GUIDE % label


def detect_local_default_branch(repo: Path):
    """运行期读值（data-conventions.md §推送协议）：origin/HEAD → 默认分支名。

    先 `git remote set-head origin -a` 刷新（以远端为准，防本地缓存过期输出旧分支），
    再读 ``refs/remotes/origin/HEAD``；远端不可达/无远端时退回缓存值，再无则 None
    （**不得静默回退到本地当前分支**）。
    """
    def read_origin_head():
        proc = run_git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
                       cwd=repo, check=False)
        if proc.returncode == 0:
            name = proc.stdout.strip()
            if name.startswith("origin/") and len(name) > len("origin/"):
                return name[len("origin/"):]
        return None

    try:
        run_git(["remote", "set-head", "origin", "-a"], cwd=repo, check=False, timeout=45.0)
    except GitError:
        pass  # 远端不可达/无远端：退回缓存值
    return read_origin_head()


def ensure_dir(repo: Path, rel: str, plan):
    path = repo / rel
    if path.exists():
        plan.append({"item": rel, "action": "kept", "note": ""})
    else:
        path.mkdir(parents=True, exist_ok=True)
        plan.append({"item": rel, "action": "created", "note": ""})


def ensure_file_from_template(repo: Path, rel: str, template: Path, plan):
    path = repo / rel
    if path.exists():
        plan.append({"item": rel, "action": "kept", "note": "已有数据，跳过"})
        return
    template_text = template.read_text(encoding="utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(template_text, encoding="utf-8")
    plan.append({"item": rel, "action": "created", "note": "来自模板 %s" % template.name})


def ensure_member_file(repo: Path, rel: str, content: str, plan):
    """生成成员文件，存在即跳过。"""
    path = repo / rel
    if path.exists():
        plan.append({"item": rel, "action": "kept", "note": "已有数据，跳过"})
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    plan.append({"item": rel, "action": "created", "note": "按团队配置渲染"})


def normalize_roster(raw: dict, repo: Path):
    """接受姓名或现有记录，按现有成员编号和目录避免冲突。"""
    entries = raw.get("members", [])
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        raise ConfigError("members 须为姓名列表。")

    members = []
    seen = set()
    for entry in entries:
        item = {"name": entry} if isinstance(entry, str) else entry
        if not isinstance(item, dict):
            raise ConfigError("名册须填写成员姓名。")
        mid = str(item.get("member_id") or "")
        name = item.get("name") or mid
        if not isinstance(name, str) or not name.strip() or len(name.splitlines()) != 1:
            raise ConfigError("成员姓名须为非空的单行文本。")
        if mid:
            validate_member_id(mid)
            if mid in seen:
                raise ConfigError("member_id 重复: %r" % mid)
            seen.add(mid)
        members.append({**item, "member_id": mid, "name": name.strip()})

    names = Counter(member["name"] for member in members)
    member_dir = repo / MEMBERS_DIR
    if member_dir.is_symlink():
        raise ConfigError("成员根目录不能是符号链接")
    previous = roster_at_head(repo)
    previous_names = Counter(name for name, folder in previous.values())
    ids_by_name = {name: mid for mid, (name, folder) in previous.items() if previous_names[name] == 1}
    used = seen | set(previous)
    if member_dir.is_dir():
        used.update(path.name for path in member_dir.iterdir())
    occupied = {folder_key(item) for item in used}
    occupied.update(folder_key(folder) for name, folder in previous.values())
    high = max((int(mid.split("-")[1]) for mid in used if re.fullmatch(r"member-[0-9]+", mid)), default=0)
    numbering = count(high + 1)
    for member in members:
        if member["member_id"]:
            occupied.add(folder_key(str(member.get("folder", member["member_id"]))))
    assigned = set()
    for member in members:
        if not member["member_id"]:
            if names[member["name"]] > 1:
                raise ConfigError("同名成员 %r 请先在姓名中加区分信息。" % member["name"])
            confirmed_id = ids_by_name.get(member["name"])
            if confirmed_id and confirmed_id not in seen:
                member["member_id"] = confirmed_id
                seen.add(confirmed_id)
            else:
                mid = "member-%03d" % next(numbering)
                while mid in occupied:
                    mid = "member-%03d" % next(numbering)
                member["member_id"] = mid
                folder = member["name"]
                try:
                    validate_folder(folder)
                except ConfigError:
                    folder = mid
                if folder_key(folder) in occupied:
                    folder = mid
                member["folder"] = folder
        mid = member["member_id"]
        if mid in previous:
            old_folder = previous[mid][1]
            if member.get("folder", old_folder) != old_folder:
                raise ConfigError(f"请保留已有成员目录：{old_folder}")
            if old_folder != mid:
                member["folder"] = old_folder
        folder = member.get("folder", mid)
        validate_folder(folder)
        key = folder_key(folder)
        if key in assigned:
            raise ConfigError(f"成员目录重复：{folder}")
        if (member_dir / folder).is_symlink() or (member_dir / folder / "updates").is_symlink():
            raise ConfigError(f"成员目录不能是符号链接：{folder}")
        assigned.add(key)
        occupied.add(key)
    return members


def roster_at_head(repo: Path):
    """重新提交姓名列表时，复用已提交名册中唯一匹配的成员编号。"""
    previous = run_git(["show", "HEAD:team.yaml"], cwd=repo, check=False)
    if previous.returncode:
        return {}
    raw = load_yaml_text(previous.stdout)
    if not isinstance(raw, dict) or not isinstance(raw.get("members"), list):
        return {}
    result = {}
    for item in raw["members"]:
        if isinstance(item, dict) and item.get("member_id"):
            mid = str(item["member_id"])
            validate_member_id(mid)
            folder = item.get("folder", mid)
            validate_folder(folder)
            result[mid] = (str(item.get("name") or mid).strip(), folder)
    return result


def update_member_index(repo, members, plan):
    """只维护自动生成的姓名索引，保留已有的自定义说明。"""
    path = repo / MEMBERS_DIR / "README.md"
    marker = "<!-- team-progress:member-index -->"
    if path.is_symlink() or (not members and not path.exists()):
        return
    old = path.read_text(encoding="utf-8") if path.exists() else None
    if old is not None and not old.startswith(marker + "\n"):
        return
    lines = [marker, "# 成员进度目录", "", "点击姓名打开个人进度目录。", ""]
    for member in sorted(members, key=lambda m: m["name"]):
        label = re.sub(r"([\\\[\]*_`])", r"\\\1", escape(member["name"], quote=False))
        folder = member.get("folder", member["member_id"])
        suffix = "" if member["name"] == folder else f" · {escape(folder, quote=False)}"
        lines.append(f"- [{label}](./{quote(folder)}/updates/){suffix}")
    text = "\n".join(lines) + "\n"
    if old != text:
        path.write_text(text, encoding="utf-8")
        plan.append({"item": "members/README.md", "action": "created" if old is None else "updated",
                     "note": "成员进度索引"})


def roster_value(value):
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key}: {roster_value(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(map(roster_value, value)) + "]"
    if value is None or isinstance(value, bool):
        return json.dumps(value)
    return "'" + str(value).replace("'", "''") + "'"


def assign_roster_ids(path: Path, members):
    """只改名册区段，保留其它团队配置和已有成员记录。"""
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if re.match(r"^members\s*:", line)]
    if len(starts) != 1:
        raise ConfigError("请在 team.yaml 顶层保留一个 members 区段。")
    start = starts[0]
    end = start + 1
    while end < len(lines) and (lines[end].startswith((" ", "#")) or not lines[end].strip()):
        end += 1
    while end > start + 1 and (lines[end - 1].lstrip().startswith("#") or not lines[end - 1].strip()):
        end -= 1
    block = ["members:\n"]
    for member in members:
        block.append(f"  - member_id: {member['member_id']}\n")
        block.extend(f"    {key}: {roster_value(value)}\n" for key, value in member.items() if key != "member_id")
    path.write_text("".join([*lines[:start], *block, *lines[end:]]), encoding="utf-8")


def update_team_yaml_state(repo: Path, initialized_at, task_statuses: dict) -> list:
    """对 team.yaml 的 state 段做行级外科手术更新，绝不重写其余内容。

    顶层 state 行可带行内注释（模板即如此），须剥离注释后匹配，
    否则会追加重复的 state 键（F2）。
    """
    path = repo / TEAM_YAML
    lines = path.read_text(encoding="utf-8").splitlines()
    changed = []

    state_line_re = re.compile(r"^state:\s*(?:#.*)?$")
    tasks_line_re = re.compile(r"^\s{2}tasks:\s*(?:#.*)?$")

    state_idx = -1
    for idx, line in enumerate(lines):
        if state_line_re.match(line.rstrip()):
            state_idx = idx
            break

    if state_idx == -1:
        lines.append("")
        lines.append("state:")
        lines.append("  initialized_at: %s" % (initialized_at or "null"))
        lines.append("  tasks:")
        for name in TASK_NAMES:
            lines.append("    %s: %s" % (name, task_statuses.get(name, "pending_manual")))
        changed.append("state: 新增")
    else:
        # 定位 state 段范围（下一个顶级键或文件尾）
        end = len(lines)
        for idx in range(state_idx + 1, len(lines)):
            s = lines[idx]
            if s and not s.startswith(" ") and not s.startswith("#"):
                end = idx
                break
        block = lines[state_idx + 1 : end]

        def set_kv(block_lines, key, value, indent):
            pat = re.compile(r"^ {%d}%s:" % (indent, re.escape(key)))
            for i, ln in enumerate(block_lines):
                if pat.match(ln):
                    block_lines[i] = " " * indent + "%s: %s" % (key, value)
                    return True
            return False

        if not set_kv(block, "initialized_at", initialized_at, 2):
            insert_at = 0
            for i, ln in enumerate(block):
                if ln.strip().startswith("tasks:"):
                    insert_at = i
                    break
            block.insert(insert_at, "  initialized_at: %s" % initialized_at)
            changed.append("state.initialized_at: 新增")

        tasks_idx = -1
        for i, ln in enumerate(block):
            if tasks_line_re.match(ln.rstrip()):
                tasks_idx = i
                break
        if tasks_idx == -1:
            block.append("  tasks:")
            tasks_idx = len(block) - 1
            changed.append("state.tasks: 新增")
        task_block_start = tasks_idx + 1
        task_block_end = task_block_start
        while task_block_end < len(block) and (block[task_block_end].startswith("    ") or not block[task_block_end].strip()):
            task_block_end += 1
        task_block = block[task_block_start:task_block_end]
        for name, status in task_statuses.items():
            if not set_kv(task_block, name, status, 4):
                task_block.append("    %s: %s" % (name, status))
                changed.append("state.tasks.%s: 新增 = %s" % (name, status))
        block[task_block_start:task_block_end] = task_block
        lines[state_idx + 1 : end] = block

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return changed


def main():
    parser = argparse.ArgumentParser(description="team-progress 幂等初始化")
    parser.add_argument("--repo", required=True, help="数据仓库本地工作区路径")
    parser.add_argument(
        "--default-branch", dest="default_branch",
        help="默认分支名（优先级：显式参数 > 探测值 origin/HEAD > 通用「默认分支」文案；仅用于指引文案，不改变仓库内容）",
    )
    parser.add_argument(
        "--task-status", action="append", default=[], metavar="NAME=STATUS",
        help="调度任务状态：%s（如 meeting_sync=registered）" % "|".join(TASK_NAMES),
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出对账清单")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    plan = []

    def emit(obj):
        plan.append(obj)

    try:
        run_git(["rev-parse", "--is-inside-work-tree"], cwd=repo)
    except GitError:
        print("错误: %s 不是 Git 工作区；先 git clone / git init 数据仓库" % repo, file=sys.stderr)
        return 2

    # 1) team.yaml
    team_yaml = repo / TEAM_YAML
    if team_yaml.exists():
        try:
            raw = load_yaml_text(team_yaml.read_text(encoding="utf-8"))
        except TeamProgressError as exc:
            print("错误: team.yaml 解析失败: %s" % redact(str(exc)), file=sys.stderr)
            return 2
        emit({"item": TEAM_YAML, "action": "kept", "note": "已有配置，保留"})
    else:
        template = TEMPLATES / TEAM_YAML
        team_yaml.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
        raw = load_yaml_text(team_yaml.read_text(encoding="utf-8"))
        emit({"item": TEAM_YAML, "action": "created", "note": "来自模板，需负责人完成首次配置"})

    if not isinstance(raw, dict):
        print("错误: team.yaml 顶层结构须为映射", file=sys.stderr)
        return 2

    try:
        members = normalize_roster(raw, repo)
        if any(
            not isinstance(item, dict) or not item.get("member_id")
            or item.get("folder") != member.get("folder")
            for item, member in zip(raw.get("members") or [], members)
        ):
            assign_roster_ids(team_yaml, members)
    except ConfigError as exc:
        print("错误: 名册校验失败: %s" % exc, file=sys.stderr)
        return 2

    # 2) 目录与文件脚手架（存在即跳过）
    ensure_dir(repo, MEMBERS_DIR, plan)
    ensure_dir(repo, MEETINGS_DIR, plan)
    ensure_dir(repo, ACTIONS_DIR, plan)
    ensure_dir(repo, WEEKLY_DIR, plan)

    team_section = raw.get("team") or {}
    roles = team_section.get("roles") if isinstance(team_section.get("roles"), dict) else {}
    cadence = team_section.get("cadence")
    cadence = cadence if isinstance(cadence, dict) else {}
    dimensions = [d for d in (raw.get("info_dimensions") or []) if isinstance(d, dict)]

    for member in members:
        mid = member["member_id"]
        folder = member.get("folder", mid)
        ensure_dir(repo, "%s/%s" % (MEMBERS_DIR, folder), plan)
        ensure_dir(repo, "%s/%s/updates" % (MEMBERS_DIR, folder), plan)
        ensure_member_file(repo, "%s/%s/profile.md" % (MEMBERS_DIR, folder),
                           render_profile(member, roles, dimensions), plan)
        ensure_member_file(repo, "%s/%s/goals.md" % (MEMBERS_DIR, folder),
                           render_goals(mid), plan)
        ensure_file_from_template(repo, "%s/%s/updates/README.md" % (MEMBERS_DIR, folder),
                                  TEMPLATES / "updates-readme.md", plan)

    update_member_index(repo, members, plan)
    ensure_file_from_template(repo, ACTIONS_DIR + "/ledger.md", TEMPLATES / "ledger.md", plan)

    meetings_state = repo / MEETINGS_STATE
    if meetings_state.exists():
        emit({"item": MEETINGS_STATE, "action": "kept", "note": "已有状态，保留"})
    else:
        write_json_atomic(meetings_state, {"records": {}})
        emit({"item": MEETINGS_STATE, "action": "created", "note": "records: {}"})

    weekly_state = repo / WEEKLY_STATE
    if weekly_state.exists():
        emit({"item": WEEKLY_STATE, "action": "kept", "note": "已有状态，保留"})
    else:
        write_json_atomic(weekly_state, {"periods": {}})
        emit({"item": WEEKLY_STATE, "action": "created", "note": "periods: {}"})

    # 3) 任务状态（以任务名为准去重；不重复注册）
    task_statuses = {}
    for spec in args.task_status:
        name, _, status = spec.partition("=")
        if name not in TASK_NAMES:
            print("错误: 任务名须为 %s（得到 %r）" % ("/".join(TASK_NAMES), name), file=sys.stderr)
            return 2
        if status not in TASK_STATUSES:
            print("错误: 任务状态须为 %s（得到 %r）" % ("/".join(TASK_STATUSES), status), file=sys.stderr)
            return 2
        task_statuses[name] = status

    state_raw = raw.get("state") or {}
    existing_initialized = (state_raw.get("initialized_at") if isinstance(state_raw, dict) else None)
    initialized_at = existing_initialized or utc_now_iso()
    update_team_yaml_state(repo, initialized_at, task_statuses)

    # 4) 输出（默认分支：显式参数 > 探测值 > 通用文案）
    default_branch = args.default_branch or detect_local_default_branch(repo)
    created = [p for p in plan if p["action"] == "created"]
    if args.json:
        print(json.dumps({
            "repo": str(repo),
            "members": [m["member_id"] for m in members],
            "folders": {m["member_id"]: m.get("folder", m["member_id"]) for m in members},
            "roster": [{"name": m["name"], "member_id": m["member_id"]} for m in members],
            "plan": plan,
            "created_count": len(created),
            "kept_count": len(plan) - len(created),
            "task_statuses": task_statuses,
            "default_branch": default_branch,
        }, ensure_ascii=False, indent=2))
    else:
        print("初始化对账清单（只补缺失，不覆盖已有数据）:")
        for p in plan:
            note = "（%s）" % p["note"] if p["note"] else ""
            print("  %-8s %s %s" % (p["action"], p["item"], note))
        print("小计: created=%d kept=%d" % (len(created), len(plan) - len(created)))
        print("成员名册: %s" % (", ".join(f"{m['name']} (members/{m.get('folder', m['member_id'])}/updates/)" for m in members) or "（空）"))
        print("默认分支: %s（首推与推送口径见 references/data-conventions.md §推送协议）"
              % (default_branch or "未探测到，按通用「默认分支」处理"))
        print(branch_protection_guide(default_branch))
        print(
            "任务注册（宿主适配层执行，以任务名为准去重）: "
            + "; ".join("%s → %s（cron %s）" % (TASK_DEFS[n]["name"], TASK_DEFS[n]["desc"], cadence.get(n) or TASK_DEFS[n]["cron"]) for n in TASK_NAMES)
        )
        print(
            "提示: 完成后运行 scripts/first_push.py 完成首次提交与推送（先探测后提交）。"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
