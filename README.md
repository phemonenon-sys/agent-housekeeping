<p align="center"><img src="docs/banner.png" alt="Your AI agents checked out. Nobody cleaned the room." width="100%"></p>

# Agent Housekeeping

Claude Code, Codex, Cursor and the others copy your project, build it, test it, and leave the copy on your disk. Such a
copy can hold gigabytes of build output. It stays, because the next agent does not know about it.

Housekeeping is a script that your agent runs for you, installed as a skill. It shows you what was left behind and how
big it is. After your yes it deletes build folders and `node_modules`: the next build or install makes them again. Old
temp files, logs and finished git worktrees go to a lost and found first, and `undo` puts them back. After 7 days, the
next clean deletes them. Your chats and your source code are not touched. Windows, macOS and Linux.

## Get it

Paste this to your agent:

```
Install the skill from https://github.com/phemonenon-sys/agent-housekeeping
Then run it and show me the list. Clean nothing before I say yes.
```

Or install it yourself. This needs [Node.js](https://nodejs.org) 22.20 or newer, and asks for which agents:

```
npx skills add phemonenon-sys/agent-housekeeping -g
```

Then type `/housekeeping` in Claude Code or `$housekeeping` in Codex. You get a list like this one, and looking changes
nothing:

<p align="center"><img src="docs/scan.svg" alt="Report of a scan: 48.3 GB to clear, with the biggest folders, extra project copies and one file that may still be growing" width="760"></p>

<p align="center"><sub>Real output from a made-up computer. <a href="docs/picture.py">docs/picture.py</a> builds it.</sub></p>

The skill is [one Python file](skills/housekeeping/scripts/housekeeping.py) without packages and without network code. It
needs Python 3.9 or newer. Macs with the developer tools and most Linux systems have it. For Windows it is on
[python.org](https://www.python.org/downloads/).

<details>
<summary>As a Claude Code plugin, or without any agent</summary>

Plugin, inside Claude Code:

```
/plugin marketplace add phemonenon-sys/agent-housekeeping
/plugin install housekeeping@agent-housekeeping
```

There the command is `/housekeeping:housekeeping`.

Without an agent. The first line downloads it, the second only looks, the third shows the report and asks:

```
git clone https://github.com/phemonenon-sys/agent-housekeeping
python3 agent-housekeeping/skills/housekeeping/scripts/housekeeping.py scan
python3 agent-housekeeping/skills/housekeeping/scripts/housekeeping.py clean
```

On Windows, write `py` instead of `python3`.

</details>

## Why your disk is full

A Claude Code user needed 20 minutes to log on to Windows. It looked like a dying SSD, so they reinstalled Windows
and lost the work they had open. Three days later the problem was back. The cause was the agent's temp folder:
[3.8 million files, 610 GB, from two days of work](https://github.com/anthropics/claude-code/issues/113268).
After they deleted it, logging on took 7 seconds.

I wrote this tool after my own 2 TB drive filled up. My temp folder had 1.49 million entries in it, most of them from
agent runs.

Agents often work in a copy, so that they cannot break your project. When the session ends, the copy stays. The next
agent does not know about it and makes a new one. And a copy is much bigger than your code: in
[one worktree that somebody measured](https://github.com/anthropics/claude-code/issues/91246), the code was 120 MB and
the folder was 6.3 GB. The rest was build output and `node_modules`.

Other people found this on their disks:

| Left behind | Size | What housekeeping does with it |
| --- | --- | --- |
| [1,838 half-written git files](https://github.com/openai/codex/issues/50920) in one project | 774 GiB | Deletes them once they are 3 days old. Git never reads them. |
| [381 failed Codex updates](https://github.com/openai/codex/issues/61570) | 472 GB | Moves them to the lost and found after 7 days. |
| [Logs of MCP servers](https://github.com/anthropics/claude-code/issues/69427) | 242 GB | Moves logs to the lost and found after 7 days. |
| [118 copies of one repository](https://github.com/openai/codex/issues/35383), made in 3 days | 202 GB | Deletes Rust builds in them after 3 days and `node_modules` after 30. Lists the copies that are git clones, and moves the ones you pick, if nothing in them would be lost. |
| [27 forgotten worktrees](https://github.com/anthropics/claude-code/issues/63087) | 80 GB | Moves the ones where all work is committed to the lost and found. |

Agents do clear some of this themselves. Claude Code deletes old session files after 30 days, and Codex keeps its last
15 worktrees. Neither of them deletes a copy that was made with `git clone`, or the build folder in it.

## What goes and what stays

Your agent runs a script and talks to you. The script decides what may go, not the agent:

- **Build output is deleted**, but only if a file in it shows which tool made it. The name is not enough: a folder that
  is called `target` could be anything.
- **Other old things go to the lost and found.** `undo` puts them back.

| What | Only if | Unchanged for |
| --- | --- | --- |
| **Deleted** | | |
| Rust build folders, with the programs in them | Cargo's own tag file is in it, and there is a `Cargo.toml` for it | 3 days |
| `node_modules` | npm, pnpm or yarn made it, the lockfile is beside it, nobody edited a package by hand | 30 days, with the whole project. 7 days in a finished agent worktree |
| pytest, mypy and ruff caches | the tool's tag file is in it | 3 days |
| `tmp_pack_*` files in `.git` | they are git's own unfinished files, which git never reads | 3 days |
| **Lost and found** | | |
| Agent worktrees | everything is committed, every commit is on a branch, and no other file exists only there | 7 days |
| Session folders in the temp folder | no git repository in it, no program at work in it | 7 days |
| Agent logs, failed Codex updates | | 7 days |
| Rust build folders without a project, WSL crash dumps | | 3 days |
| On Windows, everything else in the temp folder | no git repository in it, no program at work in it | 7 days |

In a worktree or a project copy, folders that git ignores and that are called `build`, `dist`, `out`, `.venv` or similar
count as build output, whatever is in them. They wait in the lost and found with the rest of it.

It never touches your chats or your agents' memory and settings, and it leaves the source code in your project folders
alone. What is committed to git stays, whatever it is called. What the script cannot read or check stays too. The report
lists old things that stay, with the reason. To protect a folder yourself, put an empty file named `.do-not-disturb` in
it.

On Windows, do not keep your own work in the temp folder. Old things there are moved, whoever made them.

**Where it looks:** in the project folders that Claude Code, Codex, Cursor, VS Code and Windsurf remember, in copies
beside them such as `app-test` beside `app`, in the folders where agents keep worktrees and logs, and in the temp
folder. If your projects are somewhere else, name the folder for `scan` and for `clean`: `scan "D:\work"`. It then looks
there instead of in the remembered folders.

**When you get the space:** for deleted things at once. What is in the lost and found still takes up space. After 7 days,
the next clean deletes it. If your disk is full now, look through `held --all` and run `held --empty`. Things from
another disk wait on that disk, in a folder whose name starts with `.housekeeping-held`.

Every path that was deleted, moved or put back is in a log in `.housekeeping/logs` in your home folder, for 60 days.

## Keep it clean

**House rules.** [Eight short rules](skills/housekeeping/references/house-rules.md) for your `CLAUDE.md` or `AGENTS.md`,
such as "Never copy a whole project to try something. Use one git worktree or one working copy, reuse it for every
attempt, and remove it when you finish." The skill offers to add them for you.

**Daily run.** Agents forget rules, so `schedule on` cleans every day at 04:00 with the same checks. It is off until you
ask for it. If the settings change afterwards, it only looks until you switch it on again.

## Commands

Your agent runs these for you. You can also say `/housekeeping undo`, or run the script yourself.

```
scan                   look, change nothing
clean                  show the report, ask, clean
undo                   put back everything the last run moved away, again for the run before
held                   what is in the lost and found: --all shows everything, --empty deletes it now
hold FOLDER ...        move project copies there, if a server or another folder has all work in them
rules --add FILE       add the house rules to a file, --remove takes them out again
schedule on|off        the daily run
settings               where the settings file is: days, project folders, protected folders
uninstall              remove the daily run, settings and logs
```

## When you need something else

- Only `node_modules`: [npkill](https://github.com/voidcosmos/npkill) shows a list to pick from.
- Build folders of many languages, no agents involved: [kondo](https://github.com/tbillington/kondo).
- The whole computer, with apps, caches and a disk map: [Mole](https://github.com/tw93/Mole).
- One log that fills the disk within minutes: no daily cleaner is fast enough for that. `scan` marks such a file as
  MAY STILL BE GROWING, so you can stop the agent that writes it.

## Questions

**Can it hurt an agent that is working right now?** It leaves alone what changed in the last days, and folders in which a
program has a file open or is running.

**What can it get wrong?** It does not ask your git server. A commit counts as saved there when your last `git fetch` or
`git push` says so. An edit in `node_modules` that somebody made right after an installation, and before another one,
looks like a part of the installation. And on Windows it cannot know which old files in the temp folder are yours.

**My disk fills up faster than that.** Set `temp_idle_days = 1` in the settings. This counts for agent sessions and logs,
and on Windows for everything in the temp folder.

**Does it send anything anywhere?** No. It is one Python file without packages and without network code.
[Read it.](skills/housekeeping/scripts/housekeeping.py)

**Which agents does it know?** It finds worktrees of Claude Code, Codex, Cursor, Gemini CLI, Grok, OpenCode and
Windsurf, session folders of the first four and OpenCode, and logs of Claude Code, Copilot CLI and OpenCode. Build
folders it finds in every project, whoever made them.

**How do I get rid of it?** If you added the house rules, run `rules --remove FILE`. Empty the lost and found with `undo`
or `held --empty`. Run `uninstall`. Then `npx skills remove housekeeping -g -y`, or for the plugin
`/plugin uninstall housekeeping@agent-housekeeping`.

## Status

[![test](https://github.com/phemonenon-sys/agent-housekeeping/actions/workflows/test.yml/badge.svg)](https://github.com/phemonenon-sys/agent-housekeeping/actions/workflows/test.yml)

Version 1.0.0, and new. Every change is tested on Windows, macOS and Linux with Python 3.9 and 3.14. The tests also
install real packages with npm, pnpm and yarn, switch the daily run on, let the system start it, and remove it again. If the script offers something that should
stay, please [open an issue](https://github.com/phemonenon-sys/agent-housekeeping/issues). That is the kind of bug I
want to hear about first.

MIT license.
