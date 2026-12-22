---
name: housekeeping
description: >-
  Finds and clears what AI coding agents leave on the disk: build folders in forgotten project copies,
  finished git worktrees, old session and temp folders, old logs. Shows the list first, asks, then
  cleans. Old worktrees, logs and temp files wait 7 days, with undo. Use when the user says the disk is full,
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
   `scan --seconds 900` in the background before you ask anything, and tell the user it takes some minutes. If that is
   not enough either, scan folder by folder: `clean` has no time limit and also clears what a scan did not reach.
   It looks in the project folders that the user's agents remember. If it found none, or one that the user works in is
   missing, ask where the projects are. `scan "D:\work" "D:\other"` looks in these folders instead of the remembered
   ones, so name all of them. The temp folder and agent logs are always included.

2. **Show.** Tell the user in plain words how full the disk is, how much can go at once, how much goes to the lost
   and found, and what takes the most space. Name the three biggest paths. If the report says that a clean also deletes
   something for good that has waited in the lost and found, say that too: every clean does it, also with `--only`.
   The report shows only the biggest things. `scan --json` lists up to 50 of each kind.
   If a file MAY STILL BE GROWING, say that first. Its path names the project and session, and stopping that agent
   matters more than cleaning. Once it has stopped, `hold "FILE"` moves a file from the temp folder or a log folder to
   the lost and found. It refuses files in the Codex folder, where the chats and databases are: leave them.

3. **Ask once.** "Shall I clean this up?" Wait for a clear yes. If the user has said yes to only a part, use
   `--only` or `--skip` with these kinds: `cargo`, `modules`, `cache`, `pack`, `leftover` (deleted), `worktree`,
   `orphan`, `session`, `log`, `dump`, `temp` (moved to the lost and found).

4. **Clean.** Run `clean --yes`, with the same folders and kinds as agreed. It can take minutes, so run it in the
   background if your commands have a time limit. If your commands run in a sandbox (Codex does this by default), ask
   for approval to run this one outside of it: it works on folders outside the project.

5. **Report.** Say what was deleted, what waits in the lost and found, and what could not be cleared. If `node_modules`
   went, say that these projects need an install (`npm install`, `pnpm install`, ...) before they run again.
   The lost and found still takes up space. The first clean after 7 days deletes what is in it, and `held --empty` does
   it now. If the disk is nearly full, offer that. First look through `held --all` and name everything that does not look
   like an agent's leftover. Say that `held --empty` deletes all of it and that nothing brings it back.

## Then offer, one at a time

- **Extra project copies.** The report lists several clones of one project. Ask which one is the user's own project and
  always keep that one. It is probably the one without an ending such as `-test`, `-copy` or `-2`. Show path, size and
  age of the others. After a yes, move them with one command: `hold "FOLDER1" "FOLDER2"`. Say that the first clean after
  7 days deletes them for good. If a commit or a file is in none of the user's other folders and on no server, the
  command moves nothing and lists all that would be lost. Show the user this whole list. If the user says that all of it
  may go for one folder, move that folder with `--even-unsaved` in a command of its own.
- **Worktrees that the report keeps.** Under OLD, BUT KEPT it says what speaks against each one, for example a commit
  that is on no branch. If the user does not need that work, `hold "FOLDER" --even-unsaved` moves the worktree.
- **House rules.** Eight short rules that make agents clean up after themselves. Show them with `rules`. After a yes:
  `rules --add FILE`, where FILE is what the user's agent reads in every session: `~/.claude/CLAUDE.md`,
  `~/.codex/AGENTS.md`, `~/.gemini/GEMINI.md`, `~/.config/opencode/AGENTS.md` or
  `~/.copilot/copilot-instructions.md`. For Cursor, the user pastes them into User Rules.
- **Daily run.** `schedule on` cleans every day at 04:00 (`--at 13:30` for another time), with the same checks and
  the same lost and found. Only after a yes to exactly this. If the user wanted some kind left alone, add
  `--skip worktree` or similar here too. If the user named folders, write them into the settings file first, below the
  line `projects =`, one per line. The daily run cleans only with the settings that were there when it was switched on.
  After a change it only looks, until someone runs `schedule on` again. Do that after an update of this skill too. It
  keeps the time and the skipped kinds.

## Other commands

| Command | What it does |
| --- | --- |
| `undo` | puts back everything that the last run moved to the lost and found. A `hold` and a daily run are runs too. Run it again for the run before. |
| `held` | shows the 20 biggest things in the lost and found, `--all` shows everything, `--empty` deletes it for good |
| `settings` | prints the path of the settings file: project folders, protected folders, number of days |
| `schedule status`, `schedule off` | shows or stops the daily run |
| `uninstall` | removes the daily run, settings and logs. Do this before the skill is removed. |

"Where did my file go?" Look at its old place, then in `held`, then in the log: the folder `logs` beside the settings
file has one file per day with every path that was deleted, held or restored, for 60 days.

To protect a folder, put an empty file named `.do-not-disturb` in it. Nothing in it is touched, and no folder around it
is moved.

Exit code 2: the script stopped, and its message says why and what to do. Do not work around it. What it did before that
is in the log.
