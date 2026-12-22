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

1. **Look.** Run `scan`. It changes nothing and stops after 100 seconds. If the report says that time ran out, run
   `scan --seconds 900` in the background before you ask anything, and tell the user it takes some minutes. To look
   at other project folders than the ones the user's agents remember, add them: `scan "D:\work"`. The temp folder
   and agent logs are always included.

2. **Show.** Tell the user in plain words how full the disk is, how much can go at once, how much goes to the lost
   and found, and what takes the most space. Name the three biggest paths. The report shows only the biggest things;
   `scan --json` lists up to 50 of each kind if the user wants to see more. If a file MAY STILL BE GROWING, say that
   first: its path names the project and session, and stopping that agent matters more than cleaning. Once it has
   stopped, `hold "FILE"` moves the file away.

3. **Ask once.** "Shall I clean this up?" Wait for a clear yes. If the user has said yes to only a part, use
   `--only` or `--skip` with these kinds: `cargo`, `modules`, `cache`, `pack`, `leftover` (deleted), `worktree`,
   `orphan`, `session`, `log`, `dump`, `temp` (moved to the lost and found).

4. **Clean.** Run `clean --yes`, with the same folders and kinds as agreed. It can take minutes, so run it in the
   background if your commands have a time limit. If your commands run in a sandbox (Codex does this by default), ask
   for approval to run this one outside of it: it works on folders outside the project.

5. **Report.** Say what was deleted, what waits in the lost and found, and what could not be touched. Things in the
   lost and found still take up space. The first clean after 7 days deletes them, and `held --empty` does it now. If
   the disk is nearly full, offer that, and say that it cannot be undone.

## Then offer, one at a time

- **Extra project copies.** The report lists several clones of one project. Propose to keep the one that was used
  last, name the others, and after a yes move them all with one command: `hold "FOLDER1" "FOLDER2"`. It refuses when
  work in one is not committed or pushed. Tell the user what is unsaved. Add `--even-unsaved` only when the user says
  that this work may go.
- **House rules.** Eight short rules that make agents clean up after themselves. Show them with `rules`. After a yes:
  `rules --add FILE`, where FILE is what the user's agent reads in every session: `~/.claude/CLAUDE.md`,
  `~/.codex/AGENTS.md`, `~/.gemini/GEMINI.md`, `~/.config/opencode/AGENTS.md` or
  `~/.copilot/copilot-instructions.md`. For Cursor, the user pastes them into User Rules.
- **Daily run.** `schedule on` cleans every day at 04:00 (`--at 13:30` for another time), with the same checks and
  the same lost and found. Only after a yes to exactly this. If the user wanted some kind left alone, add
  `--skip worktree` or similar here too. If the settings change later, the daily run only looks until someone runs
  `schedule on` again. It uses its own copy of the script, so run `schedule on` again after an update of this skill.

## Other commands

| Command | What it does |
| --- | --- |
| `undo` | puts back everything that the last run moved to the lost and found |
| `held` | shows what is in the lost and found, `--empty` deletes it for good |
| `settings` | prints the path of the settings file: project folders, protected folders, number of days |
| `schedule status`, `schedule off` | shows or stops the daily run |
| `uninstall` | removes the daily run, settings and logs. Do this before the skill is removed. |

"Where did my file go?" Look at its old place, then in `held`, then in the log: the folder `logs` beside the settings
file has one file per day with every path that was deleted, held or restored.

To protect a folder, put an empty file named `.do-not-disturb` in it. Nothing in it is touched.

Exit code 2 means the script stopped by itself and changed nothing after that point. Its message says why and what
to do. Do not work around it.
