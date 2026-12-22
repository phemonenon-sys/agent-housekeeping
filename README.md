<p align="center"><img src="docs/banner.png" alt="Your AI agents checked out. Nobody cleaned the room." width="100%"></p>

# Agent Housekeeping

Claude Code, Codex, Cursor and the others copy your project, build it, test it and leave. The copies stay on your
disk, with gigabytes of build output in each one.

Housekeeping is a skill for your agent. It finds what was left behind, shows you the list, and clears it after you
say yes. Windows, macOS and Linux.

<p align="center"><img src="docs/scan.svg" alt="Report of a scan: 48.3 GB to clear, with the biggest folders, extra project copies and one file that is still growing" width="760"></p>

<p align="center"><sub>Real output, made-up computer (<a href="docs/picture.py">docs/picture.py</a> builds it).</sub></p>

## Get it

Paste this to your agent:

```
Install the skill from https://github.com/phemonenon-sys/agent-housekeeping and run it. Show me the list before you clean anything.
```

Or install it yourself:

```
npx skills add phemonenon-sys/agent-housekeeping -g
```

Then type `/housekeeping` in Claude Code, `$housekeeping` in Codex, or say "my disk is full" to either.

It needs Python 3.9 or newer. Macs with the developer tools and most Linux systems have it, for Windows it is on
[python.org](https://www.python.org/downloads/).

<details>
<summary>As a Claude Code plugin, or without any agent</summary>

Plugin, inside Claude Code:

```
/plugin marketplace add phemonenon-sys/agent-housekeeping
/plugin install housekeeping@agent-housekeeping
```

Without an agent. The first command downloads, the second only looks, the third shows the list and asks:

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

Agents work in copies, and that is a good habit: a copy cannot break your project. But the agent that made the copy is
gone when its session ends, and the next one does not know that the copy exists. So it stays, and it is much bigger
than your code. In [one worktree that somebody measured](https://github.com/anthropics/claude-code/issues/91246), the
code was 120 MB and the folder was 6.3 GB. The rest was build output and `node_modules`.

Other people found this on their disks:

| Left behind | Size | What housekeeping does with it |
| --- | --- | --- |
| [1,838 half-written git files](https://github.com/openai/codex/issues/50920) in one project | 774 GiB | Deletes them once they are 3 days old. Git never reads them. |
| [381 failed Codex updates](https://github.com/openai/codex/issues/61570) | 472 GB | Moves them to the lost and found after 7 days. |
| [Logs of MCP servers](https://github.com/anthropics/claude-code/issues/69427) | 242 GB | Moves logs older than 14 days to the lost and found. |
| [118 copies of one repository](https://github.com/openai/codex/issues/35383), made in 3 days | 202 GB | Deletes old Rust builds and `node_modules` in them, lists the copies, and moves the ones you pick. |
| [27 forgotten worktrees](https://github.com/anthropics/claude-code/issues/63087) | 80 GB | Removes the ones where git confirms that nothing would be lost. |

Agents do clear some of this themselves. Claude Code deletes old session files after 30 days, and Codex keeps its last
15 worktrees. That covers the files an agent keeps track of. It does not cover a copy made with `git clone`, or the
build folder in it.

## What goes and what stays

The agent only runs a script and talks to you. The script decides what may go, by two fixed rules:

1. **Something that rebuilds itself, and proves it, is deleted.** A folder called `target` proves nothing. A folder
   called `target` with Cargo's own tag file in it does.
2. **Something old that does not rebuild waits in the lost and found for 7 days.** `undo` puts it back.

| | Needs to be true | Unchanged for |
| --- | --- | --- |
| **Deleted** | | |
| Rust build folders | Cargo's tag file is in it | 3 days |
| `node_modules` | the package manager's own file is in it, and there is a lockfile to rebuild it from | 30 days, with the whole project |
| pytest, mypy and ruff caches | the tool's tag file is in it | 3 days |
| Agent worktrees | nothing uncommitted, no commit without a branch, no file that exists only there | 7 days |
| `tmp_pack_*` files in `.git` | git's name for unfinished files | 3 days |
| **Lost and found** | | |
| Session folders in the temp folder, agent logs | no git repository in it, no program is using it | 14 days |
| WSL crash dumps | | 3 days |
| The rest of the temp folder, on Windows only | no git repository in it, no program is using it | 7 days |

It never touches your code, your chats, or your agents' memory and settings. Build folders that are committed to git
stay. So does everything it cannot read or check, and the report says why. To protect a folder yourself, put an empty
file named `.do-not-disturb` in it.

You get the space of deleted things at once. The lost and found takes up space until its 7 days are over, or until you
run `held --empty`.

## So that it stays clean

**House rules.** [Eight short rules](skills/housekeeping/references/house-rules.md) for your `CLAUDE.md` or `AGENTS.md`,
such as "Never copy a whole project to try something. Use one git worktree, reuse it for every attempt, and remove it
when you finish." The skill offers to add them for you. Agents forget rules now and then, so there is a second part.

**Daily run.** `schedule on` cleans every day at 04:00 with the same checks. It is off until you ask for it. If the
settings change afterwards, it only looks, until you switch it on again.

## Commands

Your agent runs these for you. You can also say `/housekeeping undo`, or run the script yourself.

```
scan                   look, change nothing
clean                  show the list, ask, clean
undo                   put back what the last run moved away
held                   what is in the lost and found
hold FOLDER            move a project copy there, if its work is committed and pushed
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
  STILL GROWING, so you can stop the agent that writes it.

## Questions

**Can it hurt an agent that is working right now?** It leaves alone what changed in the last days. On Windows a folder
in use cannot be moved, so it stays complete. On macOS and Linux the script asks the system which files are open.

**Does it send anything anywhere?** No. It is one Python file without packages and without network code.
[Read it.](skills/housekeeping/scripts/housekeeping.py)

**Which agents does it know?** It finds worktrees of Claude Code, Codex, Cursor, Gemini CLI, Grok, OpenCode and
Windsurf, session folders of the first four and OpenCode, and logs of Claude Code, Copilot CLI and OpenCode. Build
folders it finds in every project, whoever made them.

**How do I get rid of it?** Run `uninstall`, then `npx skills remove housekeeping -g`.

## Status

[![test](https://github.com/phemonenon-sys/agent-housekeeping/actions/workflows/test.yml/badge.svg)](https://github.com/phemonenon-sys/agent-housekeeping/actions/workflows/test.yml)

Version 1.0.0, and new. Every change is tested on Windows, macOS and Linux with Python 3.9 and 3.14. The test also
switches the daily run on, lets the system start it, and removes it again. If the script offers something that should
stay, please [open an issue](https://github.com/phemonenon-sys/agent-housekeeping/issues). That is the kind of bug I
want to hear about first.

MIT license.
