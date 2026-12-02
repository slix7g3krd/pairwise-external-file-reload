"""外部文件修改与自动重载冲突处理核心模块。

覆盖六类修复：
- 变更按版本比对   efr_version_compare
- 覆盖按冲突合并   efr_conflict_merge
- 删除按存在性拦截 efr_delete_block
- 监听按路径重绑   efr_watch_rebind
- 读取按写入完成   efr_read_after_write
- 提示按节流合并   efr_prompt_throttle

以及流水线辅助函数：load / build / render / validate / metrics /
audit / fallback / determinism / replay。
"""

from __future__ import annotations

import copy
import hashlib
import os
import time

# ---------------------------------------------------------------------------
# 状态规范化
# ---------------------------------------------------------------------------

_DEFAULT_STATE = {
    "path": "document.txt",
    "base_content": "line1\nline2\n",
    "local_content": "line1\nline2\n",
    "disk_content": "line1\nline2\n",
    "local_version": 1,
    "disk_version": 1,
    "base_version": 1,
    "disk_exists": True,
    "watched_path": "document.txt",
    "renamed_to": None,
    "disk_size": None,
    "disk_mtime": None,
    "last_prompt_at": 0.0,
    "prompt_window": 2.0,
    "pending_events": [],
    "now": 0.0,
}


def _normalize(state):
    """把任意输入规范化为完整的状态字典（不修改入参）。"""
    merged = dict(_DEFAULT_STATE)
    if isinstance(state, dict):
        merged.update(state)
    return merged


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 1. 变更按版本比对
# ---------------------------------------------------------------------------

def efr_version_compare(state=None):
    """按版本号 + 内容哈希比对本地与磁盘，决定是否需要处理外部变更。

    返回: {"relation": ..., "local_version": int, "disk_version": int}
    relation ∈ same / disk_newer / local_newer / conflict
    """
    s = _normalize(state)
    lv, dv, bv = s["local_version"], s["disk_version"], s["base_version"]
    same_content = _hash(s["local_content"]) == _hash(s["disk_content"])

    if same_content and lv == dv:
        relation = "same"
    elif dv > lv and lv <= bv:
        # 只有磁盘前进：外部修改，本地未动 → 可安全重载
        relation = "disk_newer"
    elif lv > dv and dv <= bv:
        # 只有本地前进：本地未保存的编辑
        relation = "local_newer"
    elif dv > bv and lv > bv:
        # 双方都基于 base 前进 → 真冲突
        relation = "conflict"
    elif same_content:
        relation = "same"
    else:
        relation = "conflict"

    return {
        "relation": relation,
        "local_version": lv,
        "disk_version": dv,
        "base_version": bv,
        "content_equal": same_content,
    }


# ---------------------------------------------------------------------------
# 2. 覆盖按冲突合并
# ---------------------------------------------------------------------------

def _merge_lines(base, local, disk):
    """简单三路行级合并。返回 (merged_lines, had_conflict)。"""
    base_lines = base.splitlines()
    local_lines = local.splitlines()
    disk_lines = disk.splitlines()

    if local_lines == disk_lines:
        return list(local_lines), False
    if local_lines == base_lines:
        return list(disk_lines), False
    if disk_lines == base_lines:
        return list(local_lines), False

    merged = []
    had_conflict = False
    n = max(len(base_lines), len(local_lines), len(disk_lines))
    for i in range(n):
        b = base_lines[i] if i < len(base_lines) else None
        l = local_lines[i] if i < len(local_lines) else None
        d = disk_lines[i] if i < len(disk_lines) else None
        if l == d:
            if l is not None:
                merged.append(l)
        elif l == b:
            if d is not None:
                merged.append(d)
        elif d == b:
            if l is not None:
                merged.append(l)
        else:
            had_conflict = True
            merged.append("<<<<<<< local")
            if l is not None:
                merged.append(l)
            merged.append("=======")
            if d is not None:
                merged.append(d)
            merged.append(">>>>>>> disk")
    return merged, had_conflict


def efr_conflict_merge(state=None):
    """自动保存前不直接覆盖磁盘，而是三路合并 base/local/disk。

    返回: {"merged": str, "had_conflict": bool, "action": ...}
    action ∈ clean_merge / conflict_marked / skipped
    """
    s = _normalize(state)
    cmp_result = efr_version_compare(s)
    relation = cmp_result["relation"]

    if relation == "same":
        return {"merged": s["local_content"], "had_conflict": False,
                "action": "skipped", "relation": relation}
    if relation == "disk_newer":
        return {"merged": s["disk_content"], "had_conflict": False,
                "action": "clean_merge", "relation": relation}
    if relation == "local_newer":
        return {"merged": s["local_content"], "had_conflict": False,
                "action": "clean_merge", "relation": relation}

    merged_lines, had_conflict = _merge_lines(
        s["base_content"], s["local_content"], s["disk_content"])
    trailing = "\n" if s["local_content"].endswith("\n") or \
        s["disk_content"].endswith("\n") else ""
    merged = "\n".join(merged_lines) + trailing
    return {
        "merged": merged,
        "had_conflict": had_conflict,
        "action": "conflict_marked" if had_conflict else "clean_merge",
        "relation": relation,
    }


# ---------------------------------------------------------------------------
# 3. 删除按存在性拦截
# ---------------------------------------------------------------------------

def efr_delete_block(state=None):
    """外部删除后拦截自动保存，禁止在磁盘上重建同名文件。

    返回: {"allow_save": bool, "reason": ...}
    """
    s = _normalize(state)
    exists = s["disk_exists"]
    # 若调用方给了真实路径且未显式指定存在性，以文件系统为准
    if "disk_exists" not in (state if isinstance(state, dict) else {}):
        path = s.get("path")
        if isinstance(path, str) and os.path.exists(path):
            exists = True
    if not exists:
        return {
            "allow_save": False,
            "reason": "deleted_externally",
            "message": "文件已被外部删除，自动保存已拦截，未重建同名文件",
        }
    return {"allow_save": True, "reason": "exists", "message": ""}


# ---------------------------------------------------------------------------
# 4. 监听按路径重绑
# ---------------------------------------------------------------------------

def efr_watch_rebind(state=None):
    """外部改名（含改后缀）后按新路径重绑监听，而不是让监听失效。

    策略：监听父目录，按 inode/文件名事件解析新路径并重绑。
    返回: {"watched_path": str, "rebound": bool, "watch_dir": str}
    """
    s = _normalize(state)
    old = s["watched_path"]
    new = s.get("renamed_to")

    if new and new != old:
        return {
            "watched_path": new,
            "rebound": True,
            "watch_dir": os.path.dirname(new) or ".",
            "previous_path": old,
        }
    return {
        "watched_path": old,
        "rebound": False,
        "watch_dir": os.path.dirname(old) or ".",
        "previous_path": old,
    }


# ---------------------------------------------------------------------------
# 5. 读取按写入完成
# ---------------------------------------------------------------------------

def efr_read_after_write(state=None):
    """重新加载前确认磁盘写入已完成（大小/mtime 稳定），避免读到半截文件。

    真实模式下对文件做两次采样；模拟模式下依据 state 中的
    disk_size/disk_mtime 与 pending_events 判断。
    返回: {"ready": bool, "content": str|None, "waited_ms": int}
    """
    s = _normalize(state)
    path = s.get("path")

    def _stable_real(p, interval=0.05, retries=3):
        try:
            prev = (os.path.getsize(p), os.path.getmtime(p))
        except OSError:
            return False
        waited = 0
        for _ in range(retries):
            time.sleep(interval)
            waited += int(interval * 1000)
            try:
                cur = (os.path.getsize(p), os.path.getmtime(p))
            except OSError:
                return False
            if cur == prev:
                return True
            prev = cur
        return False

    if isinstance(path, str) and os.path.exists(path):
        if _stable_real(path):
            with open(path, "r", encoding="utf-8") as f:
                return {"ready": True, "content": f.read(), "waited_ms": 0}
        return {"ready": False, "content": None, "waited_ms": 0}

    # 模拟模式：有未完成的写入事件则视为不稳定
    writing = any(e == "writing" for e in s.get("pending_events", []))
    if writing:
        return {"ready": False, "content": None, "waited_ms": 0}
    return {"ready": True, "content": s["disk_content"], "waited_ms": 0}


# ---------------------------------------------------------------------------
# 6. 提示按节流合并
# ---------------------------------------------------------------------------

def efr_prompt_throttle(state=None):
    """短时间内的多次外部变更合并为一次冲突提示（节流）。

    返回: {"show_prompt": bool, "merged_events": int, "suppressed": int}
    """
    s = _normalize(state)
    now = s.get("now") or time.monotonic()
    window = s.get("prompt_window", 2.0)
    events = list(s.get("pending_events", []))
    last = s.get("last_prompt_at", 0.0)

    n = len([e for e in events if e not in ("writing",)])
    if n == 0:
        return {"show_prompt": False, "merged_events": 0, "suppressed": 0}

    if now - last < window:
        # 窗口内：合并到既有提示，不再弹新窗
        return {"show_prompt": False, "merged_events": n, "suppressed": n}

    return {"show_prompt": True, "merged_events": n, "suppressed": max(0, n - 1)}


# ---------------------------------------------------------------------------
# 流水线辅助函数
# ---------------------------------------------------------------------------

def load_filereload(state=None):
    """加载并规范化一份文件同步状态。"""
    s = _normalize(state)
    s["loaded"] = True
    return s


def build_filereload(state=None):
    """基于当前状态构建一次同步决策（比对→拦截→合并→读取→提示）。"""
    s = load_filereload(state)
    delete = efr_delete_block(s)
    if not delete["allow_save"]:
        decision = {"action": "blocked", "delete": delete}
    else:
        cmp_result = efr_version_compare(s)
        merge = efr_conflict_merge(s)
        read = efr_read_after_write(s)
        prompt = efr_prompt_throttle(s)
        decision = {
            "action": merge["action"],
            "compare": cmp_result,
            "merge": merge,
            "read": read,
            "prompt": prompt,
            "delete": delete,
        }
    decision["watch"] = efr_watch_rebind(s)
    return decision


def render_filereload(state=None):
    """把同步决策渲染为给用户看的文本摘要。"""
    decision = build_filereload(state)
    lines = [f"action: {decision['action']}"]
    if "compare" in decision:
        lines.append(f"relation: {decision['compare']['relation']}")
    if "merge" in decision:
        lines.append(f"conflict: {decision['merge']['had_conflict']}")
    if decision.get("delete") and not decision["delete"]["allow_save"]:
        lines.append(f"blocked: {decision['delete']['reason']}")
    if decision.get("watch", {}).get("rebound"):
        lines.append(f"watch rebound -> {decision['watch']['watched_path']}")
    return "\n".join(lines)


def validate_filereload(state=None):
    """校验决策结果的基本不变量。"""
    decision = build_filereload(state)
    errors = []
    if decision["action"] not in ("blocked", "clean_merge",
                                  "conflict_marked", "skipped"):
        errors.append("unknown action")
    if decision["action"] == "blocked" and decision["delete"]["allow_save"]:
        errors.append("blocked but save allowed")
    if "merge" in decision and decision["merge"]["merged"] is None:
        errors.append("merge produced no content")
    return {"ok": not errors, "errors": errors}


def metrics_filereload(state=None):
    """统计本次同步决策的关键指标。"""
    decision = build_filereload(state)
    return {
        "action": decision["action"],
        "had_conflict": bool(decision.get("merge", {}).get("had_conflict")),
        "prompt_shown": bool(decision.get("prompt", {}).get("show_prompt")),
        "prompts_suppressed": decision.get("prompt", {}).get("suppressed", 0),
        "watch_rebound": bool(decision.get("watch", {}).get("rebound")),
        "read_ready": bool(decision.get("read", {}).get("ready", False)),
    }


def audit_filereload(state=None):
    """生成审计记录：决策 + 校验 + 指标 + 内容指纹。"""
    s = _normalize(state)
    decision = build_filereload(s)
    validation = validate_filereload(s)
    metrics = metrics_filereload(s)
    return {
        "decision": decision,
        "validation": validation,
        "metrics": metrics,
        "fingerprints": {
            "local": _hash(s["local_content"]),
            "disk": _hash(s["disk_content"]),
            "base": _hash(s["base_content"]),
        },
    }


def fallback_filereload(state=None):
    """决策失败时的兜底：不覆盖磁盘，保留本地内容并提示用户。"""
    try:
        decision = build_filereload(state)
        if validate_filereload(state)["ok"]:
            return {"used_fallback": False, "decision": decision}
    except Exception as exc:  # noqa: BLE001 - 兜底必须吃掉一切
        decision = {"error": str(exc)}
    s = _normalize(state)
    return {
        "used_fallback": True,
        "decision": {"action": "keep_local", "merged": s["local_content"]},
        "reason": "primary_pipeline_failed",
    }


def determinism_filereload(state=None):
    """同一状态跑两次决策，验证结果确定性一致。"""
    d1 = build_filereload(copy.deepcopy(_normalize(state)))
    d2 = build_filereload(copy.deepcopy(_normalize(state)))
    return {"deterministic": d1 == d2, "decision": d1}


def replay_filereload(state=None):
    """按事件序列重放：依次应用事件后给出最终决策。"""
    s = _normalize(state)
    events = list(s.get("pending_events", []))
    for ev in events:
        if ev == "external_save":
            s["disk_version"] += 1
            s["disk_content"] = s.get("disk_content", "") + ""
        elif ev == "local_edit":
            s["local_version"] += 1
        elif ev == "external_delete":
            s["disk_exists"] = False
        elif ev == "rename":
            s["watched_path"] = s.get("renamed_to") or s["watched_path"]
    s["pending_events"] = []
    return {"replayed": len(events), "decision": build_filereload(s)}
