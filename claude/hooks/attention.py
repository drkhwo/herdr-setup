#!/usr/bin/env python3
"""Tell you which Claude Code tab needs you.

Events (wired in ~/.claude/settings.json):
  Notification (permission_prompt|elicitation_dialog), PreToolUse(AskUserQuestion) -> "ask"
  Stop                                                                             -> "done"
  UserPromptSubmit                                                                 -> "clear"

ask/done: set the Ghostty tab title to "🔔/✅ <session title>", play a sound, show a macOS
banner. Clicking the banner focuses Ghostty and jumps to that tab. Nothing is shown if you are
already looking at that tab. clear: drop the override once you reply, so Claude's own title shows.

A tab title override hides Claude's own terminal title, and no hook fires on /rename. So every
override starts a small follower (`attention.py follow`) that copies Claude's title into the
override until the override is cleared or replaced.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time

NOTIFIER = shutil.which("terminal-notifier") or "/opt/homebrew/bin/terminal-notifier"
MARKS = {"ask": "🔔", "done": "✅"}
SOUNDS = {"ask": "Glass", "done": "Hero"}
SAVED = "💾"  # a session title starting with this is "saved and closing": no "done" ping


def run(args, timeout=3):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def strip_glyph(title):
    return re.sub(r"^[^\w]+", "", title or "").strip()  # drop Claude's spinner glyph


def short(title, limit=10):
    if len(title) <= limit:
        return title
    # Keep a trailing -N (numbered forks of one session) so siblings stay distinguishable.
    suffix = (re.search(r"-\d+$", title) or [""])[0]
    return title[:limit - 1 - len(suffix)].rstrip() + "…" + suffix


def session_title(transcript_path):
    """Last /rename or auto title of this session, as Claude writes it into the pane title."""
    try:
        with open(transcript_path, encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except (OSError, TypeError):
        return ""
    custom = re.findall(r'"customTitle":"((?:[^"\\]|\\.)*)"', text)
    auto = re.findall(r'"aiTitle":"((?:[^"\\]|\\.)*)"', text)
    raw = (custom or auto or [""])[-1]
    try:
        return json.loads(f'"{raw}"')
    except ValueError:
        return raw


def own_tty():
    """TTY of the interactive Claude that runs this hook, or None.

    A background session runs in the daemon; its processes inherit the tty of whatever
    started the daemon, so a tty there points at a random tab."""
    if os.environ.get("CLAUDE_JOB_DIR"):
        return None
    pid = os.getppid()
    for _ in range(6):
        out = run(["ps", "-o", "ppid=,tty=", "-p", str(pid)]).split()
        if len(out) != 2:
            return None
        if out[1] not in ("??", "-"):
            return "/dev/" + out[1]
        pid = out[0]
    return None


def ghostty_tab(data):
    """{"w", "t", "id", "override", "selected", "name"} of the Ghostty tab that shows this session, or None.

    Interactive session: the tab whose terminal has our tty. Background session: the tab whose
    terminal shows this session's title (several tabs can share a title; the first one wins)."""
    if not run(["pgrep", "-x", "ghostty"]).strip():
        return None  # "tell application" would launch Ghostty
    tty = own_tty()
    title = strip_glyph(session_title(data.get("transcript_path")))
    if not tty and not title:
        return None
    out = run(["osascript", "-e", '''tell application "Ghostty"
  set r to ""
  set sep to ASCII character 9
  repeat with wi from 1 to count of windows
    repeat with ti from 1 to count of tabs of window wi
      set t to tab ti of window wi
      repeat with x in terminals of t
        set r to r & wi & sep & ti & sep & (id of t) & sep & (selected of t) & sep & (name override of t) & sep & (tty of x) & sep & (name of x) & linefeed
      end repeat
    end repeat
  end repeat
  return r
end tell'''])
    rows = [p for p in (line.split("\t", 6) for line in out.splitlines()) if len(p) == 7]
    for p in rows:
        if (p[5] == tty) if tty else (strip_glyph(p[6]) == title):
            return {"w": p[0], "t": p[1], "id": p[2], "selected": p[3] == "true", "override": p[4],
                    "name": p[6]}
    return None


def ghostty_retitle(g, name):
    """Set (or with "" clear) the tab name override; Claude's own title shows when cleared.
    A non-empty override gets a follower, so a later /rename reaches the tab."""
    if g and g["override"] != name:
        run(["osascript", "-e",
             f'tell application "Ghostty" to perform action "set_tab_title:{name}" '
             f'on focused terminal of tab {g["t"]} of window {g["w"]}'])
        if name:
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "follow", g["id"], name],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)


def claude_title(term_name):
    """Claude's terminal title without its leading spinner glyph ("✳ 🧵 x" -> "🧵 x")."""
    return re.sub(r"^[^\w\s]\s+", "", term_name or "").strip()


def follow(tab_id, expected):
    """Keep "<mark> <title>" in tab tab_id in step with Claude's own title (it follows /rename).
    Stop when the override is cleared or replaced, or the tab is gone."""
    mark = expected.split(" ", 1)[0]
    script = '''on run argv
  tell application "Ghostty"
    repeat with w in windows
      repeat with t in tabs of w
        if id of t is (item 1 of argv) then
          if (count of argv) > 1 then set name override of t to (item 2 of argv)
          return (name override of t) & (ASCII character 9) & (name of focused terminal of t)
        end if
      end repeat
    end repeat
    return ""
  end tell
end run'''
    deadline = time.time() + 24 * 3600
    while time.time() < deadline:
        time.sleep(2)
        parts = run(["osascript", "-e", script, tab_id]).rstrip("\n").split("\t", 1)
        if len(parts) != 2 or parts[0] != expected:
            return
        title = claude_title(parts[1])
        if title and f"{mark} {short(title, 24)}" != expected:
            expected = f"{mark} {short(title, 24)}"
            run(["osascript", "-e", script, tab_id, expected])


def ghostty_frontmost():
    out = run(["osascript", "-e",
               'tell application "System Events" to get name of first process whose frontmost is true'])
    return out.strip().lower() == "ghostty"


def background_running(sid):
    """True while this session's subagents or background shells still run (claude_bg.py)."""
    if not sid:
        return False
    out = run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "claude_bg.py"), sid], timeout=8)
    try:
        work = json.loads(out or "{}").get(sid) or {}
    except ValueError:
        return False
    return any(a.get("running") for a in work.get("agents", [])) or any(s.get("running") for s in work.get("shells", []))


def herdr_attention(kind, data, t):
    """Session runs in Herdr: Herdr plays the sound and shows its own toast while it is in front.
    Here only a macOS banner when Herdr is in the background; a click opens that space and tab."""
    if kind not in MARKS:
        return
    out = run(["osascript", "-e",
               'tell application "System Events" to get name of first process whose frontmost is true'])
    if out.strip() == "Herdr":
        return
    topic = session_title(data.get("transcript_path"))
    if kind == "done" and topic.startswith(SAVED):
        return
    if kind == "done" and background_running(data.get("session_id", "")):
        return  # turn over, subagents/shells still run: the agents-tree mod shows it as "bg"
    labels = t.get("labels") or {}
    app = os.path.expanduser("~/.local/bin/herdr-app")
    click = (f"{app} do space.select --id {labels.get('herdr.space', '')}; "
             f"{app} do tab.select --id {labels.get('herdr.tab', '')}; open -b dev.herdr.app")
    msg = data.get("message") or "Waiting for your answer" if kind == "ask" else "Done, ready for the next task"
    title = f"{MARKS[kind]} {short(topic, 40) or 'Claude'}"
    args = [NOTIFIER, "-title", title, "-message", msg, "-group", f"herdr-{t.get('address', '')}",
            "-execute", click]
    try:
        ok = subprocess.run(args, capture_output=True, timeout=5).returncode == 0
    except Exception:
        ok = False
    if not ok:
        run(["osascript", "-e", f"display notification {json.dumps(msg)} with title {json.dumps(title)}"])


def main():
    kind = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        data = json.load(sys.stdin)
    except ValueError:
        data = {}

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        import herdr_session
        sid = data.get("session_id", "")
        t = herdr_session.herdr_terminal(sid, herdr_session.load(sid), data)
    except Exception:
        t = None
    if t:
        return herdr_attention(kind, data, t)
    herdr_open = run(["pgrep", "-x", "Herdr"]).strip() != ""

    g = ghostty_tab(data)
    # No title in the transcript yet (fresh session): use the one Claude shows in the tab.
    topic = session_title(data.get("transcript_path")) or claude_title((g or {}).get("name"))
    base = short(topic)

    if kind == "clear":
        ghostty_retitle(g, "")
        return

    if kind not in MARKS:
        return

    # Saved and about to be closed: keep 💾, no ping.
    if kind == "done" and g and g["override"].startswith(SAVED):
        return

    # Already looking at this tab -> stay quiet.
    if g and g["selected"] and ghostty_frontmost():
        return

    ghostty_retitle(g, f"{MARKS[kind]} {short(topic, 24)}")

    project = os.path.basename(data.get("cwd") or os.getcwd())
    where = f"{base} · {project}" if base else project
    if kind == "ask":
        msg = data.get("message") or "Waiting for your answer"
    else:
        msg = "Done, ready for the next task"

    # Sound on its own: it must not depend on notification permissions.
    subprocess.Popen(["afplay", f"/System/Library/Sounds/{SOUNDS[kind]}.aiff"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    title = f"{MARKS[kind]} {where}"
    args = [NOTIFIER, "-title", title, "-message", msg,
            "-group", f"claude-{(g or {}).get('id', project)}"]
    if topic:
        args += ["-subtitle", topic]
    if g:
        args += ["-execute",
                 f"osascript -e 'tell application \"Ghostty\" to select tab (tab {g['t']} of window {g['w']})' "
                 f"-e 'tell application \"Ghostty\" to activate window (window {g['w']})' -e 'tell application \"Ghostty\" to activate'"]
    elif not herdr_open:  # in Herdr with no matching tab: a click must not open an empty Ghostty
        args += ["-activate", "com.mitchellh.ghostty"]
    try:
        ok = subprocess.run(args, capture_output=True, timeout=5).returncode == 0
    except Exception:
        ok = False
    if not ok:
        # terminal-notifier not allowed in Notifications settings -> plain banner, no click-to-tab.
        def q(s):
            return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
        script = f"display notification {q(msg)} with title {q(title)}"
        if topic:
            script += f" subtitle {q(topic)}"
        run(["osascript", "-e", script])


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "follow":
        follow(sys.argv[2], sys.argv[3])
    else:
        main()
