#!/usr/bin/env python3
"""claude_bg.py <session_id>... — background work of Claude sessions, as JSON.

For the Herdr agents-tree mod: what each session still runs after its turn ended.
  agents: subagents (Agent tool) — <project>/<sid>/subagents/agent-*.meta.json (+ .jsonl)
  shells: background Bash   — /private/tmp/claude-<uid>/<project>/<sid>/tasks/<id>.output

{"<sid>": {"agents": [{id, name, type, model, running, ago, doing}],
           "shells": [{id, name, running, ago}]}}
running: agent — meta says not finished, the session got no task-notification that it ended,
         and it wrote after this session process started (a subagent dies with its session);
         shell — some process still holds its output file.
Finished items stay listed for RECENT seconds so a fold shows what just ended.
Transcripts are read incrementally (offset cache), so big sessions stay cheap.
"""
import calendar
import glob
import json
import os
import re
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
PROJECTS = os.path.join(HOME, ".claude", "projects")
TMP = f"/private/tmp/claude-{os.getuid()}"
CACHE = os.path.join(HOME, ".claude", "herdr-names", "bg-cache.json")
RECENT = 300


def load_cache():
    try:
        with open(CACHE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_cache(c):
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    with open(CACHE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False)
    os.replace(CACHE + ".tmp", CACHE)


def started_at():
    """sid -> start (s) of its current process, from ~/.claude/sessions/<pid>.json of live pids."""
    out = {}
    for p in glob.glob(os.path.join(HOME, ".claude", "sessions", "*.json")):
        try:
            d = json.load(open(p, encoding="utf-8"))
            os.kill(int(d["pid"]), 0)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        sid, at = d.get("sessionId"), (d.get("startedAt") or 0) / 1000
        if sid and at > out.get(sid, 0):
            out[sid] = at
    return out


def scan_shells(path, entry):
    """Map background task id -> label, reading only what was appended since last time."""
    size = os.path.getsize(path)
    if entry.get("off", 0) > size:
        entry.clear()
    uses, tasks = entry.setdefault("uses", {}), entry.setdefault("tasks", {})
    with open(path, "rb") as f:
        f.seek(entry.get("off", 0))
        for raw in f:
            if not raw.endswith(b"\n"):
                break                                    # a record being written: next time
            entry["off"] = entry.get("off", 0) + len(raw)
            if b'"run_in_background":true' not in raw and b"backgroundTaskId" not in raw:
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            content = (d.get("message") or {}).get("content")
            if isinstance(content, list):
                for x in content:
                    if x.get("type") == "tool_use" and (x.get("input") or {}).get("run_in_background"):
                        i = x["input"]
                        uses[x["id"]] = (i.get("description") or i.get("command") or "")[:80]
                    if x.get("type") == "tool_result":
                        tid = (d.get("toolUseResult") or {}).get("backgroundTaskId") if isinstance(d.get("toolUseResult"), dict) else None
                        if tid:
                            tasks[tid] = uses.pop(x.get("tool_use_id"), "") or tid
    return tasks


ENDED = re.compile(rb'tasks/([A-Za-z0-9_-]+)\.output</output-file>(?:\\n|\s)*<status>(\w+)</status>')


def scan_ended(path, entry):
    """Task id -> when (s) the session was last notified it was over (completed/failed/killed...),
    read incrementally. Claude does not always write `finished` into a subagent's meta.json, but
    the parent always gets a task-notification when the subagent ends. A subagent continued later
    (SendMessage) writes again after that notification, so the caller compares times."""
    size = os.path.getsize(path)
    if entry.get("off", 0) > size or "at" not in entry:  # truncated, or an older cache format
        entry.clear()
    ended = entry.setdefault("at", {})
    with open(path, "rb") as f:
        f.seek(entry.get("off", 0))
        for raw in f:
            if not raw.endswith(b"\n"):
                break                                    # a record being written: next time
            entry["off"] = entry.get("off", 0) + len(raw)
            if b"task-notification" not in raw or b"<status>" not in raw:
                continue
            try:
                ts = json.loads(raw).get("timestamp")
                at = calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")) if ts else None  # ts is UTC
            except (ValueError, TypeError, AttributeError):
                at = None
            if at is None:
                continue
            for tid, status in ENDED.findall(raw):
                if status != b"running":
                    ended[tid.decode()] = max(at, ended.get(tid.decode(), 0))
    return ended


def open_files(paths):
    """Which of these files some process holds open (one lsof for all)."""
    if not paths:
        return set()
    try:
        out = subprocess.run(["lsof", "-Fn", "--", *paths], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return set()
    return {line[1:] for line in out.splitlines() if line.startswith("n")}


def last_action(path):
    """The subagent's latest tool call or text, from the tail of its transcript."""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 40000))
            lines = f.read().splitlines()
    except OSError:
        return ""
    for raw in reversed(lines):
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        content = (d.get("message") or {}).get("content")
        if d.get("type") != "assistant" or not isinstance(content, list):
            continue
        for x in reversed(content):
            if x.get("type") == "tool_use":
                i = x.get("input") or {}
                what = i.get("description") or i.get("command") or i.get("file_path") or i.get("pattern") or ""
                return f"{x['name']}: {what}"[:90]
            if x.get("type") == "text" and x.get("text", "").strip():
                return x["text"].strip().splitlines()[0][:90]
    return ""


def collect(sids):
    cache, now, starts = load_cache(), time.time(), started_at()
    result, shell_files = {}, {}
    for sid in sids:
        hits = glob.glob(os.path.join(PROJECTS, "*", f"{sid}.jsonl"))
        if not hits:
            continue
        path = hits[0]
        project = os.path.basename(os.path.dirname(path))
        res = result[sid] = {"agents": [], "shells": []}
        began = starts.get(sid, 0)

        tasks_dir = os.path.join(TMP, project, sid, "tasks")
        outs = {os.path.basename(o)[:-7]: o for o in glob.glob(os.path.join(tasks_dir, "*.output"))
                if now - os.path.getmtime(o) < 86400}
        entry = cache.setdefault(sid, {})
        own = scan_shells(path, entry.setdefault("main", {})) if outs else {}
        for tid, label in own.items():
            if tid in outs:
                shell_files[outs[tid]] = (sid, None, label)

        metas = glob.glob(os.path.join(PROJECTS, project, sid, "subagents", "agent-*.meta.json"))
        ended = scan_ended(path, entry.setdefault("ended", {})) if metas else {}
        for meta in metas:
            log = meta[: -len(".meta.json")] + ".jsonl"
            aid = os.path.basename(meta).split(".")[0].removeprefix("agent-")
            try:
                m = json.load(open(meta, encoding="utf-8"))
                wrote = os.path.getmtime(log) if os.path.exists(log) else os.path.getmtime(meta)
            except (OSError, ValueError):
                continue
            # A subagent may push its long command to the background and return at once:
            # that shell is its work, so it is listed under the subagent.
            kids = scan_shells(log, entry.setdefault(aid, {})) if outs and os.path.exists(log) else {}
            for tid, label in kids.items():
                if tid in outs:
                    shell_files[outs[tid]] = (sid, aid, label)
            res["agents"].append({
                "id": aid,
                "name": m.get("description") or m.get("agentType") or "subagent",
                "type": m.get("agentType"), "model": m.get("model"),
                "running": not m.get("finished") and ended.get(aid, 0) + 5 < wrote and bool(began) and wrote >= began,
                "ago": int(now - wrote),
                "log": log,
            })

    held = open_files(list(shell_files))
    for o, (sid, owner, label) in shell_files.items():
        running = o in held
        ago = int(now - os.path.getmtime(o))
        if not running and ago > RECENT:
            continue
        result[sid]["shells"].append({"id": os.path.basename(o)[:-7], "name": label, "owner": owner,
                                      "running": running, "ago": ago})

    for sid, res in result.items():                      # an agent whose shell still runs is still working
        busy = {sh["owner"] for sh in res["shells"] if sh["running"] and sh["owner"]}
        keep = []
        for a in res["agents"]:
            a["running"] = a["running"] or a["id"] in busy
            if a["running"] or a["ago"] <= RECENT:
                a["doing"] = last_action(a["log"]) if a["running"] else ""
                keep.append(a)
            a.pop("log")
        res["agents"] = keep

    for sid in list(cache):                               # forget sessions not asked about for a day
        if sid not in sids and now - cache[sid].get("seen", now) > 86400:
            del cache[sid]
    for sid in sids:
        if sid in cache:
            cache[sid]["seen"] = now
    save_cache(cache)
    return result


if __name__ == "__main__":
    sids = [s for s in sys.argv[1:] if re.fullmatch(r"[0-9a-f-]{36}", s)]
    print(json.dumps(collect(sids), ensure_ascii=False))
