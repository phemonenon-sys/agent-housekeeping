---
name: housekeeping
description: >-
  Finds and clears what AI coding agents leave on the disk: build folders in forgotten project copies,
  finished git worktrees, old session and temp folders, runaway logs. Shows the list first, asks, then
  cleans, with undo for everything that cannot rebuild itself. Use when the user says the disk is full,
  asks where the space went, wants to clean up after Claude Code, Codex, Cursor, Gemini CLI or other
  agents, asks about leftover worktrees, node_modules, target or temp folders, wants agents to tidy up
  after themselves, or says "housekeeping". Don't use for cleaning up code or for deleting files that
  belong to a project.
license: MIT
compatibility: Python 3.9 or newer. Windows, macOS or Linux. Works without network access.
---

# Housekeeping

One script does the work: `scripts/housekeeping.py` in the folder of this file (in Claude Code:
`${CLAUDE_SKILL_DIR}/scripts/housekeeping.py`). Call it with its full path in quotes:

- macOS and Linux: `python3 "/full/path/scripts/housekeeping.py" scan`
- Windows: `py -3 "C:\full\path\scripts\housekeeping.py" scan`, or `python` if there is no `py`

Let the script do all deleting. Do not delete anything it reports with your own commands: the script checks
links, git state, open files and protected folders first, and `rm` does not.

If the user named an action (`undo`, `rules`, `schedule on`, ...), do only that one.

## Steps

1. **Look.** Run `scan`. It changes nothing and stops after 100 seconds. If the report says that time ran out
   and little was found, run `scan --seconds 900` in the background and tell the user it takes some minutes.
   To look at certain folders only, add them: `scan "D:\work"`.

2. **Show.** Tell the user in plain words how much can go now, how much goes to the lost and found, and what
   takes the most space. Name the three biggest paths. If a file is STILL GROWING, say that first: some agent
   is writing it at this moment, and stopping that agent matters more than cleaning.

3. **Ask once.** "Shall I clean this up?" Wait for a clear yes. If the user has said yes to only a part, use
   `--only` or `--skip` with these kinds: `cargo`, `modules`, `cache`, `worktree`, `pack`, `leftover`, `session`,
   `log`, `dump`, `temp`.

4. **Clean.** Run `clean --yes`, with the same folders and kinds as agreed. It can take minutes, so run it in the
   background if your commands have a time limit.

5. **Report.** Say what was deleted, what waits in the lost and found and for how many days, and what could not be
   touched. Space in the lost and found is free only after those days, or after `held --empty`.

## Then offer, one at a time

- **Extra project copies.** The report lists several clones of one project. Ask which ones are no longer needed,
  then `hold "FOLDER"` moves them to the lost and found. It refuses when work in them is not committed or pushed.
  Tell the user what is unsaved. Add `--even-unsaved` only when the user says that this work may go.
- **House rules.** Eight short rules that make agents clean up after themselves. Show them with `rules`. After a yes:
  `rules --add FILE`, where FILE is what the user's agent reads in every session: `~/.claude/CLAUDE.md`,
  `~/.codex/AGENTS.md`, `~/.gemini/GEMINI.md`, `~/.config/opencode/AGENTS.md` or
  `~/.copilot/copilot-instructions.md`. For Cursor, the user pastes them into User Rules in the settings.
- **Daily run.** `schedule on` cleans every day at 04:00 (`--at 13:30` for another time), with the same checks and
  the same lost and found. Only after a yes to exactly this. If the settings change later, the daily run only
  looks until someone runs `schedule on` again.

## Other commands

| Command | What it does |
| --- | --- |
| `undo` | puts back what the last run moved to the lost and found |
| `held` | shows what is in the lost and found, `--empty` deletes it for good |
| `settings` | prints the path of the settings file: project folders, protected folders, number of days |
| `schedule status`, `schedule off` | shows or stops the daily run |
| `uninstall` | removes the daily run, settings and logs. Do this before the skill is removed. |
| `scan --json` | the full report as data, with up to 50 paths per kind |

To protect a folder, put an empty file named `.do-not-disturb` in it. Nothing in it is touched.

Exit code 2 means the script stopped by itself and changed nothing after that point. Its message says why and what
to do. Do not work around it.
