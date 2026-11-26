# herdr-setup

My setup for running many Claude Code sessions in [Herdr](https://herdr.dev) on macOS.

## What you get

- **Named sessions.** Each new Claude session gets a short name (Claude Haiku picks it from your
  first message). The Herdr tab and space get the same name.
- **Background work in the agents list.** Under each session you see its subagents and background
  shells, running or just finished. A session stays in "Working" while its subagents run, not only
  while Claude types. Duplicate rows for one session are merged.
- **One "done" sound, at the real end.** The sound plays when the session and all its background
  work are finished, not when Claude's turn ends.
- **Banners that take you to the tab.** When a session asks you something or finishes and Herdr is in
  the background, you get a macOS banner. Click it and Herdr opens that space and tab.
- **Sessions come back after a reboot.** A terminal that ran a Claude session resumes it.
- **`herdr-tidy`** closes spaces nobody used for 2+ days (it asks first).

## How it works

```
Claude Code ──hooks──> herdr_session.py ── names the session, renames the Herdr tab/space,
     │                                     labels the terminal claude.session=<id>
     │
     ├──hooks──> attention.py ──────────── macOS banner on "ask" / "done", click → that tab
     │
     └── writes subagents/shells to disk
                    │
           claude_bg.py (reads them) ──> agents-tree mod (Herdr sidebar, polls every 4 s)

zsh start in a recovered Herdr terminal ──> herdr_session.py restore ──> claude --resume <id>
```

- `claude/hooks/herdr_session.py`: Claude Code hooks for session start, each prompt, stop and exit.
- `claude/hooks/claude_bg.py`: prints a session's subagents and background shells as JSON.
- `claude/hooks/attention.py`: the banners. Outside Herdr it marks Ghostty tabs instead.
- `herdr/mods/agents-tree`: a copy of Herdr's own `agents` mod with the extras above.
- `herdr/layouts/claude-setup.json`: Herdr's `main` layout with `agents-tree` and slots for the
  third-party mods below.
- `bin/herdr-tidy` and `launchd/herdr-tidy.plist`: the cleanup tool and a daily 11:00 reminder.

## Install

You need: the Herdr app (its `hc` and `herdr-app` in `~/.local/bin`), Claude Code, Python 3.9+,
and [Homebrew](https://brew.sh). Optional: `terminal-notifier` for clickable banners.

```sh
brew install ffmpeg terminal-notifier
git clone https://github.com/drkhwo/herdr-setup && cd herdr-setup
```

**1. Herdr layout, mod and sounds**

```sh
H=~/.config/herdr-app
cp herdr/layouts/claude-setup.json $H/layouts/
cp -R herdr/mods/agents-tree $H/mods/
mkdir -p $H/sounds && cp herdr/sounds/silent.mp3 $H/sounds/
ffmpeg -i /System/Library/Sounds/Hero.aiff $H/sounds/done.mp3   # the "done" sound
herdr-app check mods/agents-tree
```

Then add the keys from `herdr/keys.snippet.json` to `~/.config/herdr-app/keys.json` and the
`sounds` part of `herdr/settings.snippet.json` to `~/.config/herdr-app/settings.json`. The
silent sound turns off Herdr's own "done" sound, because the mod plays it at the right time.
`cmd-e` in a terminal sends `/exit` to Claude.

**2. Claude Code hooks**

```sh
mkdir -p ~/.claude/hooks && cp claude/hooks/*.py ~/.claude/hooks/
```

Add the entries from `claude/settings.hooks.json` to `"hooks"` in `~/.claude/settings.json`. If
you already have hooks for the same events, add these next to yours. This does it for you:

```sh
python3 - <<'EOF'
import json, os
p = os.path.expanduser("~/.claude/settings.json")
s = json.load(open(p)) if os.path.exists(p) else {}
for event, groups in json.load(open("claude/settings.hooks.json"))["hooks"].items():
    s.setdefault("hooks", {}).setdefault(event, []).extend(groups)
json.dump(s, open(p, "w"), indent=2)
EOF
```

**3. Resume after a reboot (zsh)**

```sh
cat shell/zshrc.snippet >> ~/.zshrc
```

**4. herdr-tidy (optional)**

```sh
cp bin/herdr-tidy ~/.local/bin/ && chmod +x ~/.local/bin/herdr-tidy
cp herdr-permanent.example.txt ~/.claude/herdr-permanent.txt   # spaces it never closes, one per line
sed "s|__HOME__|$HOME|g" launchd/herdr-tidy.plist > ~/Library/LaunchAgents/dev.herdr-setup.herdr-tidy.plist
launchctl load ~/Library/LaunchAgents/dev.herdr-setup.herdr-tidy.plist
```

**5. Third-party mods**

The layout has places for these three. Install them from their authors, so you get their updates.
The easiest way is to ask Claude Code in a Herdr terminal: *"add the Herdr mod at github.com/…"*.

| Mod | What it does | Where it goes |
|---|---|---|
| [mathieucroset/herdr-pokemon-agents](https://github.com/mathieucroset/herdr-pokemon-agents) | Every agent is a pixel Pokémon at the bottom of the window | the `pokemon-agents` block |
| [nozikov/herdr-usage-limits](https://github.com/nozikov/herdr-usage-limits) | Claude and Codex limits in the status bar | the `usage-limits` block |
| [wobsoriano/herdr-sim](https://github.com/wobsoriano/herdr-sim) | iOS simulator / Android emulator in a pane (`cmd-shift-s`) | its own layout; the key opens a pane in any layout |

Don't want one of them? Remove its block from `claude-setup.json` (the `pokemon-agents` block, or the
`usage-limits` block inside `status-row`) and its key from `keys.json`.

**6. Switch to the layout**

```sh
herdr-app do layout.switch '{"name":"claude-setup"}'
```

`ctrl-shift-l` switches between layouts.

## Uninstall

Delete what you copied (`layouts/claude-setup.json`, `mods/agents-tree`, the hooks, `herdr-tidy`),
remove the hook entries, the keys, the `sounds.done` setting and the zsh block, and run
`launchctl unload ~/Library/LaunchAgents/dev.herdr-setup.herdr-tidy.plist`.

## Good to know

- Naming costs one short Haiku call for each of the first few prompts of a session, until it has a name.
- It reads Claude Code's own files (`~/.claude/projects`, `~/.claude/jobs`, `~/.claude/sessions`), which
  are not a public API. A Claude Code update can change them.
- State and logs: `~/.claude/herdr-names/`.
- Built and used on Herdr 0.1.16 and Claude Code 2.1, macOS on Apple Silicon.

## License

- My hooks and scripts (`claude/`, `bin/`, `launchd/`, `shell/`): MIT, see `LICENSE`.
- `herdr/mods/agents-tree` and `herdr/layouts/claude-setup.json`: modified copies of Herdr's built-in
  `agents` mod and `main` layout, so they stay under Apache-2.0. See `herdr/LICENSE-APACHE` and
  `herdr/NOTICE`.
