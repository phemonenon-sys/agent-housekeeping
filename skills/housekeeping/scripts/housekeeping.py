#!/usr/bin/env python3
"""housekeeping: find and clear what AI coding agents leave on your disk.

    python3 housekeeping.py scan              look, change nothing
    python3 housekeeping.py clean             show the list, ask, then clean
    python3 housekeeping.py undo              put back what the last clean moved away
    python3 housekeeping.py rules             print the house rules for your agents
    python3 housekeeping.py schedule on       clean once a day

Two rules decide everything:
  - Something that rebuilds itself, and proves it, is deleted.
  - Something old that does not rebuild is moved to the lost and found for some days.
Everything else is only reported. One file, Python 3.9+, no packages, no network.
"""
from __future__ import annotations

import argparse
import configparser
import contextlib
import errno
import functools
import glob
import hashlib
import itertools
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

VERSION = "1.0.0"
WINDOWS = os.name == "nt"
MAC = sys.platform == "darwin"
DAY = 86400
MB, GB = 1024 ** 2, 1024 ** 3

SIGN = ".do-not-disturb"  # a file with this name protects the folder it is in
HELD = ".housekeeping-held"  # the lost and found, when it must be on another disk than home
GOING = ".housekeeping-going"  # a folder gets this ending just before it is deleted
CACHE_TAG = b"Signature: 8a477f597d28d172789f06886806bc55"  # https://bford.info/cachedir/
MAX_DEPTH = 8
THREADS = 16 if WINDOWS else 8
RUNAWAY = GB  # one agent file bigger than this is worth a warning

REPO = "https://github.com/phemonenon-sys/agent-housekeeping"

MANIFESTS = {"package.json", "Cargo.toml", "pyproject.toml", "go.mod", "pom.xml"}
LOCKFILES = {"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock",
             "bun.lock", "bun.lockb"}
MODULES_PROOF = (".package-lock.json", ".modules.yaml", ".yarn-integrity", ".yarn-state.yml")
TAGGED_CACHES = {".pytest_cache", ".mypy_cache", ".ruff_cache"}
MODULES_CACHES = {".cache", ".vite", ".vite-temp", ".vitest", ".prisma", ".turbo", ".astro"}  # tools write here
MEASURE_ONLY = {".venv", "venv", "site-packages", "__pycache__"}
# In a worktree whose work is committed, folders with these names are build output if git ignores them.
GENERATED = {"node_modules", "target", "dist", "build", "out", "coverage", ".next", ".nuxt",
             ".svelte-kit", ".turbo", ".parcel-cache", ".cache", ".venv", "venv",
             ".pytest_cache", ".mypy_cache", ".ruff_cache", ".gradle", ".angular", ".dart_tool", ".terraform",
             ".tox", ".nox", "htmlcov", "playwright-report", "test-results"}
GENERATED_ENDINGS = (".pyc", ".egg-info", "__pycache__", ".ds_store", "thumbs.db", ".tsbuildinfo", ".eslintcache")
UNFINISHED = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "rebase-merge", "rebase-apply",
              "sequencer")
PROGRAMS = (".exe", ".dll", ".pyd", ".node")
# Where agents put their git worktrees.
AGENT_WORKTREES = re.compile(r"[\\/](\.(claude|codex|cursor|gemini|grok|opencode|windsurf)[\\/]worktrees"
                             r"|opencode[\\/]worktree)[\\/]", re.I)
# Names that agents give their folders in the temp folder.
AGENT_TEMP = re.compile(r"^(claude|codex|cursor|gemini|opencode)([-_.].*)?$", re.I)

# Places outside of projects. {names} are filled in by `places_like`.
AGENT_HOMES = ["{claude}", "{codex}", "{copilot}", "~/.cursor", "~/.gemini", "~/.windsurf", "~/.grok", "~/.codeium",
               "{data}/opencode"]
WORKTREE_HOMES = ["{claude}/worktrees", "{codex}/worktrees", "~/.cursor/worktrees", "~/.gemini/worktrees",
                  "~/.windsurf/worktrees", "~/.grok/worktrees", "{data}/opencode/worktree"]
LOG_FOLDERS = ["{cache}/claude-cli-nodejs/*/mcp-logs-*", "{cache}/claude-cli-nodejs/Cache/*/mcp-logs-*",
               "{claude}/debug", "{copilot}/logs", "{data}/opencode/log", "{data}/opencode/tool-output"]
INSTALLERS = ["~/.cache/codex-runtimes"]  # Codex leaves codex-runtime-install-* here when an update fails
RUNAWAY_FOLDERS = ["{temp}/claude*", "/tmp/claude-*", "{cache}/claude-cli-nodejs", "{codex}", "{data}/opencode/log"]
RUNAWAY_ENDINGS = (".output", ".log", ".jsonl", ".txt", ".sqlite-wal", ".dmp")
PLACES = [  # (name, advice, where). Only reported.
    ("Claude Code chats", "Your history. cleanupPeriodDays in Claude's settings.json limits it.",
     ["{claude}/projects"]),
    ("Claude Code file history", "Lets Claude undo its edits. Claude clears it by age.", ["{claude}/file-history"]),
    ("Claude desktop virtual machine", "Belongs to Cowork. Leave it if you use that.",
     ["{cache}/Packages/Claude_*/LocalCache/Roaming/Claude/vm_bundles", "{apps}/Claude/vm_bundles"]),
    ("Codex chats", "Your history, in folders by date.", ["{codex}/sessions", "{codex}/archived_sessions"]),
    ("Codex databases", "In use by Codex. Do not delete them by hand.", ["{codex}/*.sqlite*"]),
    ("Cursor chats and settings", "One database. Cursor needs it.", ["{apps}/Cursor/User/globalStorage"]),
    ("Gemini CLI chats", "Saved chats, although the folder is called tmp.", ["~/.gemini/tmp", "~/.gemini/history"]),
    ("OpenCode chats and undo data", "Do not run git gc in there: it deletes the undo data.",
     ["{data}/opencode/opencode.db*", "{data}/opencode/snapshot", "{data}/opencode/storage"]),
    ("Copilot CLI chats", "Your history. /session delete removes one.", ["{copilot}/session-state"]),
    ("npm cache", "npm cache clean --force", ["{cache}/npm-cache/_cacache", "~/.npm/_cacache"]),
    ("pnpm store", "pnpm store prune", ["{cache}/pnpm/store", "~/Library/pnpm/store", "{data}/pnpm/store"]),
    ("pip cache", "pip cache purge", ["{cache}/pip"]),
    ("uv cache", "uv cache prune", ["{cache}/uv/cache", "~/.cache/uv"]),
    ("Go module cache", "go clean -modcache", ["~/go/pkg/mod"]),
    ("Homebrew downloads", "brew cleanup", ["{cache}/Homebrew"]),
    ("Playwright browsers", "npx playwright uninstall --all", ["{cache}/ms-playwright"]),
    ("Hugging Face models", "hf cache prune, or delete single models", ["~/.cache/huggingface/hub"]),
    ("Ollama models", "ollama list, then ollama rm NAME", ["~/.ollama/models"]),
    ("Docker disk", "docker system prune", ["{cache}/Docker/wsl/*/*.vhdx",
                                            "~/Library/Containers/com.docker.docker/Data/vms/*/data/Docker.raw"]),
]


SETTINGS = {  # name -> (default, explanation). `settings` writes them to a file.
    "projects": ([], "Folders where your agents work, one per line, in the lines below this one.\n"
                     "Empty: the folders that Claude Code, Codex, Cursor and VS Code remember."),
    "protect": ([], "Folders where nothing is ever touched, one per line. A file named\n"
                    f"{SIGN} in a folder does the same."),
    "build_idle_days": (3, "Rust build folders and tool caches go when nothing in them changed for this long."),
    "modules_idle_days": (30, "node_modules goes when nothing in its project changed for this long."),
    "worktree_idle_days": (7, "Agent worktrees go when this old, and only when all work in them is committed."),
    "temp_idle_days": (7, "Old agent session folders, agent logs and other entries in the temp folder."),
    "hold_days": (7, "How long the lost and found keeps things. The first run after that deletes them.\n"
                     "0: do not keep them at all."),
}

# kind -> (what happens, one, many)
KINDS = {
    "cargo": ("delete", "Rust build folder", "Rust build folders"),
    "modules": ("delete", "node_modules folder", "node_modules folders"),
    "cache": ("delete", "tool cache", "tool caches"),
    "pack": ("delete", "unfinished git pack file", "unfinished git pack files"),
    "leftover": ("delete", "half-deleted folder", "half-deleted folders"),
    "worktree": ("hold", "finished agent worktree", "finished agent worktrees"),
    "orphan": ("hold", "Rust build folder without its project", "Rust build folders without their project"),
    "session": ("hold", "old agent session folder", "old agent session folders"),
    "log": ("hold", "old agent log", "old agent logs"),
    "dump": ("hold", "crash dump", "crash dumps"),
    "temp": ("hold", "old temp entry", "old temp entries"),
}


IDLE = {"cargo": "build_idle_days", "orphan": "build_idle_days", "cache": "build_idle_days",
        "leftover": "build_idle_days",
        "pack": "build_idle_days", "dump": "build_idle_days", "modules": "modules_idle_days",
        "worktree": "worktree_idle_days", "temp": "temp_idle_days", "session": "temp_idle_days",
        "log": "temp_idle_days"}


class Stop(Exception):
    """A message for the user. Nothing was changed after it."""


class OutOfTime(Exception):
    pass


# ------------------------------------------------------------------ small helpers

def long(path):
    """Windows needs this prefix for paths over 260 characters."""
    return path if not WINDOWS or path.startswith("\\\\") else "\\\\?\\" + path


def key(path):
    """For comparing. Windows and macOS do not care about upper and lower case."""
    path = os.path.normcase(os.path.normpath(path))
    return path.lower() if MAC else path


def within(path, folder):
    """True when path is folder itself or lies inside it."""
    path, folder = key(path), key(folder).rstrip(os.sep)
    return path == folder or path.startswith(folder + os.sep)


def upward(path):
    """The folder itself, then each folder above it."""
    while True:
        yield path
        path, below = os.path.dirname(path), path
        if path == below:
            return


def everything_above(folders):
    """These folders and every folder that holds one of them."""
    return {above for folder in folders for above in upward(folder)}


def is_link(st):
    """Links, and folders that are only in iCloud: opening one would download it."""
    return getattr(st, "st_flags", 0) & 0x40000000 or stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) in (
        getattr(stat, "IO_REPARSE_TAG_SYMLINK", -1), getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1))


def changed(st):
    """Last change. A copied file keeps its old modified time, but not its ctime."""
    return max(st.st_mtime, st.st_ctime)


def weight(st):
    """Bytes on disk. A sparse file is smaller than it says."""
    return st.st_blocks * 512 if hasattr(st, "st_blocks") else st.st_size


def human(size):
    if size < MB:
        return f"{size / 1024:.0f} KB"
    return f"{size / MB:.0f} MB" if size < GB else f"{size / GB:.1f} GB"


def days_text(days):
    return "1 day" if days == 1 else f"{days} days"


def ago(days):
    return "today" if days < 1 else "1 day ago" if days < 2 else f"{days:.0f} days ago"


def home():
    return os.path.realpath(os.path.expanduser("~"))


def base_folder():
    """Settings, logs and the lost and found live here."""
    return os.path.join(home(), ".housekeeping")


def places_like(patterns):
    """The paths that exist for patterns such as "{codex}/sessions" on this system."""
    def env(name, *default):
        value = os.environ.get(name, "")
        return value if os.path.isabs(value) else os.path.join(user, *default)

    user = home()
    if WINDOWS:
        cache, apps = env("LOCALAPPDATA", "AppData", "Local"), env("APPDATA", "AppData", "Roaming")
    elif MAC:
        cache, apps = (os.path.join(user, "Library", name) for name in ("Caches", "Application Support"))
    else:
        cache, apps = env("XDG_CACHE_HOME", ".cache"), env("XDG_CONFIG_HOME", ".config")
    names = {"claude": env("CLAUDE_CONFIG_DIR", ".claude"), "codex": env("CODEX_HOME", ".codex"),
             "copilot": env("COPILOT_HOME", ".copilot"), "data": env("XDG_DATA_HOME", ".local", "share"),
             "cache": cache, "apps": apps, "temp": tempfile.gettempdir()}
    names = {name: glob.escape(path) for name, path in names.items()}
    found = []
    for pattern in patterns:
        pattern = pattern.format(**names)
        if pattern.startswith("~"):
            pattern = glob.escape(user) + pattern[1:]
        found += [os.path.realpath(path) for path in glob.glob(os.path.normpath(pattern))]
    return outermost(found)


def busy_folders():
    """Folders in which a running program has a file open or is at work. Windows needs no such
    list: there a folder with an open file cannot be renamed, and `running_program` finds the rest."""
    paths = []
    if os.path.isdir("/proc/self/fd"):
        for link in glob.iglob("/proc/[0-9]*/cwd"), glob.iglob("/proc/[0-9]*/fd/*"), glob.iglob("/proc/[0-9]*/exe"):
            for path in link:
                with contextlib.suppress(OSError):
                    paths.append(os.readlink(path))
        for path in glob.iglob("/proc/[0-9]*/maps"):  # libraries that are loaded
            with contextlib.suppress(OSError):
                with open(path, encoding="utf-8", errors="surrogateescape") as fh:
                    paths += {line[line.index("/"):].rstrip("\n") for line in fh if "/" in line}
    elif not WINDOWS:
        paths = [line[1:] for line in tool("lsof", "-w", "-n", "-P", "-F", "n", "-u", str(os.getuid()))[1].splitlines()
                 if line.startswith("n/")]
        if not paths:
            return None  # lsof did not work: at least this very process has files open
    return everything_above({key(path) for path in paths if path.startswith("/")})


def running_program(path):
    """True when a program in this folder is running or a library in it is loaded. Windows lets you
    rename such a folder, but it lets nobody write to these files."""
    for file, st in itertools.chain([(path, os.lstat(long(path)))], everything_in(path)) if WINDOWS else ():
        if file.lower().endswith(PROGRAMS) and stat.S_ISREG(st.st_mode):
            read_only = st.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
            try:
                if read_only:
                    os.chmod(long(file), stat.S_IWRITE)
                open(long(file), "r+b").close()
            except PermissionError:
                return True
            except OSError:
                pass
            finally:
                if read_only:
                    with contextlib.suppress(OSError):
                        os.chmod(long(file), stat.S_IREAD)
    return False


def listing(folder):
    """[(name, lstat)] of a folder, or None when it cannot be read completely."""
    try:
        with os.scandir(long(folder)) as entries:
            return [(e.name, e.stat(follow_symlinks=False)) for e in entries]
    except OSError:
        return None


def everything_in(folder, but=()):
    """(path, lstat) of all that is in a folder, except these paths. Links are not followed."""
    stack = [folder]
    while stack:
        current = stack.pop()
        for name, st in listing(current) or ():
            path = os.path.join(current, name)
            if but and key(path) in but:
                continue
            yield path, st
            if stat.S_ISDIR(st.st_mode) and not is_link(st):
                stack.append(path)


def has_cache_tag(path, maker=b""):
    tag = long(os.path.join(path, "CACHEDIR.TAG"))
    try:
        if not stat.S_ISREG(os.lstat(tag).st_mode):
            return False
        with open(tag, "rb") as fh:
            text = fh.read(300)
            return text.startswith(CACHE_TAG) and maker in text
    except OSError:
        return False


def build_kind(name, path):
    """The kind of build folder this is, or None."""
    low = name.lower()
    if low.endswith(GOING):
        return "leftover"
    if (low == "target" or low.endswith(("-target", "_target"))) and has_cache_tag(path, b"cargo"):
        return "cargo"
    if low in TAGGED_CACHES and has_cache_tag(path):
        return "cache"
    return "modules" if low == "node_modules" else None


def linked_git_folder(folder):
    """Where the .git file of a worktree or submodule points to, or None."""
    try:
        with open(long(os.path.join(folder, ".git")), encoding="utf-8") as fh:
            target = re.match(r"gitdir: (.+)", fh.read()).group(1).strip()
    except (OSError, AttributeError, UnicodeDecodeError):
        return None
    return os.path.normpath(os.path.join(folder, target))


def git(folder, *args, text=""):
    """Output of a git command that only reads, or None when it fails."""
    command = ["git", "-c", "core.fsmonitor=false", "-c", "core.longpaths=true", "-C", folder]
    top = next((above for above in upward(folder) if os.path.lexists(long(os.path.join(above, ".git")))), folder)
    linked = linked_git_folder(top)
    if linked:  # git would write the date of this visit into its record, unless it is told where everything is
        command += [f"--git-dir={linked}", f"--work-tree={top}"]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"  # `git status` must not write to the index
    env["GIT_NO_LAZY_FETCH"] = "1"  # nor may git ask a server for what a partial clone does not have
    try:
        done = subprocess.run([*command, *args], capture_output=True, timeout=300, env=env,
                              input=text.encode("utf-8", "surrogateescape"),
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "surrogateescape") if done.returncode == 0 else None


def commits_named_in(*places):
    """Every commit that these git files, or the files in these git folders, name."""
    found = set()
    for place in places:
        for path in [place, *(path for path, _ in everything_in(place))] if os.path.isdir(long(place)) else [place]:
            with contextlib.suppress(OSError):
                with open(long(path), "rb") as fh:
                    for line in fh:
                        found |= set(re.findall(rb"\b[0-9a-f]{40,64}\b", line.split(b"\t")[0]))
    return {name.decode() for name in found if name.strip(b"0")}


def title_of(folder, commit):
    """A commit in words that a person recognises."""
    title = git(folder, "log", "-1", "--no-show-signature", "--format=%h %s", commit.strip()) if commit else None
    return (title or "git could not tell me which").strip()[:80]


def some(names):
    return ", ".join(names[:3]) + (f" and {'at least ' * (len(names) >= 20)}{len(names) - 3} more" if len(names) > 3
                                   else "")


def commits_in_logs(folder, but=()):
    """Every commit in these git logs, but not those that git replaced with a newer version itself:
    the old one of an amended commit, and the steps of a rebase."""
    found, replaced = set(), set()
    for path, st in everything_in(folder, {key(place) for place in but}):
        lines = []
        with contextlib.suppress(OSError):
            if stat.S_ISREG(st.st_mode):
                with open(long(path), "rb") as fh:
                    lines = fh.readlines()
        for line in lines:
            names, _, action = line.partition(b"\t")
            names = re.findall(rb"\b[0-9a-f]{40,64}\b", names)[:2]  # the commit before and after this action
            step = re.match(rb"(?:rebase|pull )[^:]*\((\w+)\)", action)
            if step:
                names = names[:1] if step.group(1) == b"start" else []
            elif action.startswith(b"commit (amend)"):
                replaced.update(names[:1])
            found.update(names)
    return {name.decode() for name in found - replaced if name.strip(b"0")}


def commits_from_servers(*git_folders):
    """The commits that the last `git fetch` got from a server. A fetch from a folder does not count."""
    found = set()
    for folder in git_folders:
        with contextlib.suppress(OSError):
            with open(long(os.path.join(folder, "FETCH_HEAD")), encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    name, _, source = line.partition("\t")
                    if is_on_a_server(source.rpartition(" of ")[2].strip()):
                        found.add(name)
    return found


def is_on_a_server(url):
    """False for a folder on this computer: that can be deleted, too."""
    return bool(re.match(r"(?!file:)[^/\\:]{2,}:", url))


def folder_of(url, start):
    """The folder that a remote on this computer names."""
    return os.path.normpath(os.path.join(start, re.sub(r"^file:/*(?=[A-Za-z]:|/)", "", url)))


@functools.lru_cache(maxsize=4096)
def runs_scripts(package, *more):
    """True when an installation runs scripts of this package. They may write files a while later."""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        with open(long(os.path.join(package, "package.json")), encoding="utf-8", errors="replace") as fh:
            names = {"preinstall", "install", "postinstall", *more}
            return not names.isdisjoint(json.load(fh).get("scripts") or ()) \
                or os.path.lexists(long(os.path.join(package, "binding.gyp")))
    return False


def package_date(folder, entries):
    """When the package in this folder was installed. An edit later on does not change this date."""
    entries = {name.lower(): st for name, st in entries if not is_link(st) and name.lower() != "node_modules"}
    if WINDOWS:  # it knows when something was created
        return max(os.lstat(long(folder)).st_ctime, min(st.st_ctime for st in entries.values()))
    # pnpm links the files of a package from its store, where they can be older than the installation.
    linked = {name: st.st_mtime for name, st in entries.items() if stat.S_ISREG(st.st_mode) and st.st_nlink > 1}
    if "package.json" in linked:
        return linked["package.json"]
    return min(*(changed(st) for name, st in entries.items() if name not in linked), max(linked.values(), default=1e12),
               1e12)


# ------------------------------------------------------------------ settings

def settings_path(base):
    return os.path.join(base, "settings.ini")


def full_path(text):
    path = os.path.expanduser(os.path.expandvars(text.strip()))
    if not os.path.isabs(path) or (WINDOWS and not os.path.splitdrive(path)[0]) or "%" in text and "%" in path:
        raise Stop(f"Not a full path: {text!r}")
    return os.path.normpath(path)


def load_settings(base):
    """Settings file over the defaults. A mistake stops the run: nothing is guessed."""
    settings = {name: default for name, (default, _) in SETTINGS.items()}
    path = settings_path(base)
    if not os.path.exists(path):
        return settings
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    try:
        with open(path, encoding="utf-8-sig") as fh:  # Notepad may add a byte order mark
            # A path at the start of a line belongs to the setting above it.
            parser.read_string(re.sub(r"(?m)^(?=[A-Za-z]:[\\/]|[\\/~%$])", "    ", fh.read()))
    except (configparser.Error, UnicodeDecodeError) as exc:
        raise Stop(f"Cannot read {path}: {exc}") from exc
    if parser.sections() not in ([], ["housekeeping"]) or parser.defaults():
        raise Stop(f"{path}: only one section is allowed, [housekeeping]")
    for name, value in parser["housekeeping"].items() if parser.sections() else ():
        if name not in SETTINGS:
            raise Stop(f"{path}: unknown setting {name!r}")
        if isinstance(SETTINGS[name][0], list):
            settings[name] = [full_path(line) for line in value.splitlines() if line.strip()]
            continue
        least = 0 if name == "hold_days" else 1
        if not re.fullmatch(r"\d{1,4}", value.strip()) or int(value) < least:
            raise Stop(f"{path}: {name} must be a whole number of days, {least} or more")
        settings[name] = int(value)
    return settings


def write_settings(base):
    path = settings_path(base)
    if not os.path.exists(path):
        os.makedirs(base, exist_ok=True)
        lines = ["; Settings of housekeeping. After a change, the daily run only previews",
                 "; until you run `schedule on` again.", "", "[housekeeping]"]
        for name, (default, text) in SETTINGS.items():
            lines += ["", *("; " + line for line in text.split("\n")),
                      f"{name} = {'' if isinstance(default, list) else default}".rstrip()]
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    return path


# ------------------------------------------------------------------ where agents work

def remembered_projects():
    """Project folders that agents and editors remember. Only folder names are read."""
    found, user = [], home()
    with contextlib.suppress(OSError, ValueError, AttributeError):
        with open(os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or user, ".claude.json"), encoding="utf-8") as fh:
            found += list(json.load(fh).get("projects", {}))
    for path in places_like(["{codex}/config.toml"]):
        with contextlib.suppress(OSError, ValueError):
            with open(path, encoding="utf-8") as fh:
                for quote, name in re.findall(r"^\[projects\.(['\"])(.+)\1\]\s*$", fh.read(), re.M):
                    found.append(json.loads(f'"{name}"') if quote == '"' else name)
    for path in places_like(f"{{apps}}/{app}/User/workspaceStorage/*/workspace.json"
                            for app in ("Code", "Cursor", "Windsurf")):
        with contextlib.suppress(OSError, ValueError, AttributeError):
            with open(path, encoding="utf-8") as fh:
                uri = json.load(fh).get("folder", "")
            if uri.startswith("file:///"):
                from urllib.parse import unquote
                found.append(unquote(uri[8:] if WINDOWS else uri[7:]))
    return found


def with_siblings(folder):
    """The folder and the copies that agents like to put beside it: app, app-test, app_v2."""
    parent, name = os.path.split(folder)
    yield folder
    for other, st in listing(parent) or ():
        if stat.S_ISDIR(st.st_mode) and not is_link(st) and other != name \
                and re.match(re.escape(name) + r"[-_. ]", other, re.I):
            yield os.path.join(parent, other)


def outermost(folders):
    """Drop doubles and folders that lie inside another one."""
    kept = []
    for folder in sorted(set(folders), key=lambda p: key(p).split(os.sep)):  # what is inside follows directly
        if not kept or not within(folder, kept[-1]):
            kept.append(folder)
    return kept


# ------------------------------------------------------------------ looking

class Item:
    """One thing that may go."""
    __slots__ = ("kind", "path", "root", "size", "newest", "project")

    def __init__(self, kind, path, root, size=0, newest=0.0, project=None):
        self.kind, self.path, self.root = kind, path, root
        self.size, self.newest, self.project = size, newest, project


class Project:
    """A folder with a git repository or a manifest file, and what was seen inside it."""

    def __init__(self, path, dot_git, outer=None):
        self.path, self.dot_git, self.outer = path, dot_git, outer  # dot_git: None, "folder" or "file"
        self.size, self.newest, self.builds, self.build_newest = 0, 0.0, [], 0.0
        self.locks, self.cargo = set(), set()  # folders with a lockfile, folders with a Cargo.toml
        self.veto = None  # why this folder as a whole must stay

    def add(self, st):
        self.size += weight(st)
        self.newest = max(self.newest, changed(st))

    def keep(self, reason):
        """This folder must stay, and so must every project around it."""
        project = self
        while project and reason:
            project.veto = project.veto or reason
            project = project.outer

    @functools.cached_property
    def git_folder(self):
        """The folder that holds HEAD and index. For a worktree it lies in the main repository."""
        return os.path.join(self.path, ".git") if self.dot_git == "folder" else linked_git_folder(self.path)

    @functools.cached_property
    def record(self):
        """What git knows about this worktree: a folder in the main repository. None when this is no
        worktree, or when the record belongs to another folder and this one is only a copy."""
        state = self.git_folder
        if self.dot_git != "file" or not state or os.path.basename(os.path.dirname(state)) != "worktrees":
            return None
        try:
            with open(long(os.path.join(state, "gitdir")), encoding="utf-8") as fh:
                owner = os.path.dirname(os.path.normpath(os.path.join(state, fh.read().strip())))
        except (OSError, UnicodeDecodeError):
            return None
        return state if key(os.path.realpath(owner)) == key(os.path.realpath(self.path)) else None

    @property
    def is_agent_worktree(self):
        return (self.dot_git == "file" and bool(AGENT_WORKTREES.search(self.path + os.sep))
                and bool(self.git_folder) and os.path.basename(os.path.dirname(self.git_folder)) == "worktrees")

    def last_used(self):
        """Newest change in the files, or in git: a commit or a checkout counts as use."""
        newest = self.newest
        for name in ("HEAD", "index", os.path.join("logs", "HEAD")) if self.git_folder else ():
            with contextlib.suppress(OSError):
                newest = max(newest, changed(os.stat(long(os.path.join(self.git_folder, name)))))
        return newest

    def origin(self):
        """Where the repository was cloned from, to recognise copies. A clone of a clone counts
        as a copy of the first one. A repository without a remote is its own origin."""
        if self.dot_git != "folder":
            return None
        path = os.path.realpath(self.path)
        for _ in range(9):
            url = remote_url(path)
            if not url:
                break
            path = re.sub(r"(\.git)?[\\/]*$", "", url)
            if not os.path.isabs(path):
                break
            path = os.path.realpath(path)
        return key(path) if os.path.isabs(path) else path.lower()


def remote_url(folder):
    """The remote "origin" from .git/config. Any password in it is cut off."""
    try:
        with open(long(os.path.join(folder, ".git", "config")), encoding="utf-8") as fh:
            found = re.search(r'\[remote "origin"\][^\[]*?\n\s*url\s*=\s*(\S+)', fh.read())
    except (OSError, UnicodeDecodeError):
        return None
    return re.sub(r"^file:/*(?=[A-Za-z]:|/)", "", re.sub(r"//[^/@]*@", "//", found.group(1))) if found else None


class Inspector:
    """Finds things and says why each may go or must stay. Never changes anything."""

    def __init__(self, settings, base, roots=None, now=None, seconds=None):
        self.settings, self.base = settings, base
        self.now = time.time() if now is None else now
        self.end = self.deadline = None if seconds is None else time.monotonic() + seconds
        self.pool = ThreadPoolExecutor(THREADS)
        self.kinds = set(KINDS)  # what this run may clear
        self.kept = []  # (path, reason): old enough to go, but something speaks against it
        self.warm = {}  # kind -> bytes in things that are still in use
        self.projects_seen = []
        self.worktrees = []  # judged at the end
        self.unreadable = []
        self.runaways = []
        self.your_call = []
        self.unfinished = []
        self.home = home()
        self.temps = self.temp_folders()
        self.worktree_homes, self.log_folders = places_like(WORKTREE_HOMES), places_like(LOG_FOLDERS)
        self.roots = self.find_roots(roots)
        env = os.environ.get
        fixed = [env(n) for n in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "OneDrive",
                                  "OneDriveConsumer", "OneDriveCommercial")] if WINDOWS else \
            ["/bin", "/boot", "/etc", "/lib", "/opt", "/sbin", "/usr", "/var/lib", "/System", "/Applications",
             "/Library", os.path.join(self.home, "Library/Mobile Documents"),
             os.path.join(self.home, "Library/CloudStorage")]
        # Nothing inside these goes, and nothing that contains one of them.
        for path in settings["protect"]:
            if not os.path.lexists(path):
                raise Stop(f"protect: there is no {path}. Correct or remove this line in {settings_path(base)}")
        self.off_limits = {key(os.path.realpath(p)) for p in settings["protect"]}
        self.protected = {key(os.path.realpath(p)) for p in (
            base, os.path.dirname(os.path.abspath(__file__)), sys.prefix, sys.base_prefix,
            os.path.join(self.home, ".config"), *places_like(AGENT_HOMES), *fixed) if p}
        # Agents keep throwaway things in these, inside their own protected folder.
        self.open = {key(p) for p in self.worktree_homes + self.log_folders}
        # These may hold throwaway things, but never go themselves.
        self.main_folders = everything_above({key(p) for p in (self.home, *self.temps, *self.roots)} | self.open)
        self.must_stay = everything_above(self.off_limits | self.protected)
        for name in ("real_parent", "in_repo", "is_protected", "has_sign_above"):  # asked often for the same folder
            setattr(self, name, functools.lru_cache(maxsize=1024)(getattr(self, name)))

    # ---- where to look

    @staticmethod
    def temp_folders():
        folders = [tempfile.gettempdir()] + ([] if WINDOWS else ["/tmp"])
        return outermost(os.path.realpath(f) for f in folders if os.path.isdir(f)
                         and (not WINDOWS or os.path.basename(os.path.realpath(f)).lower() in ("temp", "tmp")))

    def find_roots(self, given):
        chosen = given or self.settings["projects"]
        if chosen:
            folders = [os.path.realpath(full_path(os.path.abspath(p) if given else p)) for p in chosen]
            for folder in folders:
                if not os.path.isdir(folder):
                    raise Stop(f"Folder not found: {folder}")
            return outermost(folders)
        folders = []
        for path in remembered_projects():
            # The home folder or a whole drive is not a project, even if an agent ran there once.
            if os.path.isabs(path) and os.path.isdir(path):
                path = os.path.realpath(path)
                where = AGENT_WORKTREES.search(path + os.sep)
                if where:  # an agent ran in a worktree: the project is the folder around it
                    path = path[:where.start()]
                    if any(within(place, path) for place in self.worktree_homes):
                        continue  # looked at anyway
                if not within(self.home, path) and os.path.dirname(path) != path \
                        and not any(within(path, t) for t in self.temps):
                    folders += with_siblings(path)
        return outermost(folders)

    # ---- measuring

    def share(self, part):
        """The next step may use this part of the time that is left."""
        if self.end is not None:
            self.deadline = time.monotonic() + max(0, self.end - time.monotonic()) * part

    def tick(self):
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise OutOfTime

    def measure(self, path, st, cutoff=None, spread=True, repos=None, installed=None):
        """(size, newest change, veto) of a file or a whole folder. The veto is a reason why it must
        never go. With a cutoff it stops soon after it saw something newer.
        A git repository in it is a veto too, unless the caller gives a list to collect them in.
        With `installed`, it is one when somebody edited a package after its installation."""
        size, newest, veto = weight(st), changed(st), None
        if not stat.S_ISDIR(st.st_mode):
            return size, newest, None if stat.S_ISREG(st.st_mode) else "is not an ordinary file"
        level, linked = [(path, None)], {}
        while level:
            self.tick()
            if cutoff is not None and newest > cutoff:
                break
            # Opening a folder is slow when a virus scanner looks on, so many are opened at once.
            parts = [level[i:i + 32] for i in range(0, len(level), 32)]
            look = functools.partial(self.measure_folders, st.st_dev, repos, installed)
            level = []
            for deeper, part_size, part_newest, part_veto, part_linked in (
                    self.pool.map(look, parts) if spread and len(parts) > 1 else map(look, parts)):
                level += deeper
                size += part_size
                newest = max(newest, part_newest)
                veto = part_veto if part_veto and (not veto or SIGN in part_veto) else veto
                linked.update(part_linked)
        return size + sum(linked.values()), newest, veto

    def measure_folders(self, device, repos, installed, folders):
        """One step of measure: these folders without what lies deeper. Each comes with the package
        around it: (date, folder), None, or False where tools may write."""
        deeper, size, newest, veto, linked = [], 0, 0.0, None, {}
        for folder, package in folders:
            self.tick()
            entries = listing(folder)
            if entries is None:
                veto = veto or "cannot be read completely"
                continue
            names = {name.lower(): info for name, info in entries}
            if ".git" in names or {"head", "objects", "refs"} <= names.keys():
                if repos is None:
                    veto = veto or "contains a git repository"
                elif ".git" not in folder.split(os.sep):  # not the inside of a .git folder
                    repos.append(folder)
            if SIGN in names:
                veto = f"contains {SIGN}"
            elif any(name.startswith(HELD) for name in names):
                veto = veto or "has a lost and found in it"
            if installed and package is not False:
                if os.path.basename(folder).lower() == "node_modules":
                    package = None
                elif "package.json" in names and stat.S_ISREG(names["package.json"].st_mode):
                    try:
                        package = package_date(folder, entries), folder
                    except OSError:
                        veto = veto or "cannot be read completely"
            for name, info in entries:
                file = stat.S_ISREG(info.st_mode)
                # The ctime of a hard link says only that the same file was linked somewhere else too.
                date = info.st_mtime if file and info.st_nlink > 1 else changed(info)
                newest = max(newest, date)
                if is_link(info):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if not WINDOWS and info.st_dev != device:
                        veto = veto or "has another disk mounted in it"
                    else:
                        deeper.append((os.path.join(folder, name),
                                       False if name.lower() in MODULES_CACHES else package))
                elif not file:
                    veto = veto or "has a socket or pipe in it, so a program may be using it"
                else:
                    if installed and package and self.was_edited(info, date, package, *installed):
                        veto = veto or "has files that were changed after the installation"
                    if info.st_nlink > 1:  # the same bytes count once
                        linked[info.st_dev, info.st_ino] = weight(info)
                    else:
                        size += weight(info)
        return deeper, size, newest, veto, linked

    @staticmethod
    def installation(modules):
        """When a package manager last finished its work in this node_modules, and if the project itself
        runs scripts then."""
        dates = [float("-inf")]
        for name in MODULES_PROOF:
            with contextlib.suppress(OSError):
                dates.append(changed(os.lstat(long(os.path.join(modules, name)))))
        return max(dates) if len(dates) > 1 else float("inf"), runs_scripts(os.path.dirname(modules), "prepare")

    @staticmethod
    def was_edited(st, date, package, finished, scripts):
        """True when a file is newer than its package, or newer than the last installation. In a copy of
        the project, whole packages are newer than that. Scripts have an hour to do their work."""
        arrived, folder = package
        if date > arrived + 3600:
            return True
        late = st.st_mtime > arrived + 120 or \
            st.st_mtime > finished + 5 and (arrived <= finished or st.st_nlink > 1)
        return late and not scripts and not runs_scripts(folder)

    def older(self, newest, setting):
        return newest <= self.now - self.settings[setting] * DAY

    # ---- why a path must stay, judged by where it is

    @functools.cached_property
    def busy(self):
        return busy_folders()

    def refusal(self, path, root, in_repo_ok):
        parent = os.path.dirname(path)
        st = os.lstat(long(path))
        if is_link(st) or self.real_parent(parent) != key(parent):
            return "is reached through a link"
        if not within(path, root) or key(path) == key(root):
            return "lies outside the folder I was cleaning"
        if key(path) in self.main_folders:
            return "holds a main folder"
        if any(part.startswith(HELD) for part in path.split(os.sep)):
            return "lies in a lost and found"
        if key(path) in self.must_stay or self.is_protected(parent):
            return "lies in a protected folder"
        if not WINDOWS and st.st_uid != os.getuid():
            return "belongs to another user"
        if not in_repo_ok and self.in_repo(parent):
            return "lies inside a git repository"
        if self.has_sign_above(parent):
            return f"a folder above it has {SIGN}"
        if self.busy is None:
            return "may be in use, the system did not tell me"
        return "is in use by a running program" if key(path) in self.busy else None

    @staticmethod
    def real_parent(folder):
        return key(os.path.realpath(folder))

    def is_protected(self, folder):
        """What the user protects always stays. The rest may have an open folder in it."""
        opened = False
        for above in upward(key(folder)):
            opened = opened or above in self.open
            if above in self.off_limits or above in self.protected and not opened:
                return True
        return False

    @staticmethod
    def has_sign_above(folder):
        return any(os.path.lexists(long(os.path.join(above, SIGN))) for above in upward(folder))

    def in_repo(self, folder):
        """The home folder does not count: some people keep their settings files in git there."""
        for above in upward(folder):
            if key(above) == key(self.home):
                return False
            if os.path.lexists(os.path.join(above, ".git")):
                return True
        return False

    def judge(self, item, veto=None, in_repo_ok=False):
        """True when the item may go. Otherwise it is remembered with the reason. The veto is a
        reason, or a function that looks for one."""
        try:
            reason = self.refusal(item.path, item.root, in_repo_ok) or (veto() if callable(veto) else veto)
            if WINDOWS and os.path.isfile(long(item.path)):  # a folder listing can show an old date and size
                st = os.stat(long(item.path))
                if not self.older(changed(st), IDLE[item.kind]):
                    return False
                item.size = weight(st)
        except OSError:
            return False  # it vanished
        if reason:
            self.kept.append((item.path, reason, item.size))
        return not reason

    # ---- finding: each step yields items that may go

    def find(self):
        for name, step, part in (("agent logs", self.agent_logs, 0.1), ("your projects", self.all_projects, 0.6),
                                 ("the temp folder", self.temp, 0.6),
                                 ("agent worktrees", self.finished_worktrees, 0.6)):
            self.share(part)
            try:
                yield from step()
            except OutOfTime:
                self.unfinished.append(name)
                self.pool.shutdown(wait=False, cancel_futures=True)
                self.pool = ThreadPoolExecutor(THREADS)

    def all_projects(self):
        for root in self.roots:
            if not any(within(root, place) for place in self.worktree_homes):
                yield from self.walk(root, root)
        for root in self.worktree_homes:
            yield from self.walk(root, root)

    def walk(self, start, root):
        """Walk a folder of projects. A project is judged after everything in it was seen."""
        stack = [] if self.is_protected(start) or self.has_sign_above(start) else [(start, 0, None, None)]
        while stack:
            self.tick()
            folder, depth, project, listed = stack.pop()
            if depth < 0:
                yield from self.finish(project, root)
                continue
            if folder != start and (key(folder) in self.protected or key(folder) in self.off_limits):
                continue
            entries = listed.result() if listed else listing(folder)
            names = {name for name, _ in entries or ()}
            if entries is None:
                self.unreadable.append(folder)
            if entries is None or SIGN in names:
                if project:
                    project.keep(f"contains {SIGN}" if entries else "cannot be read completely")
                continue
            if ".git" in names or project is None and names & MANIFESTS:
                dot_git = None
                if ".git" in names:
                    mode = next(st.st_mode for name, st in entries if name == ".git")
                    dot_git = "folder" if stat.S_ISDIR(mode) else "file"
                if project:
                    project.keep("has another git repository or worktree in it")
                project = Project(folder, dot_git, project)
                stack.append((folder, -1, project, None))
                self.projects_seen.append(project)
            if project and names & LOCKFILES:
                project.locks.add(key(folder))
            if project and "Cargo.toml" in names:
                project.cargo.add(key(folder))
            for name, st in entries:
                path = os.path.join(folder, name)
                if is_link(st):
                    continue
                if name.startswith(HELD):
                    if project:
                        project.keep("has a lost and found in it")
                    continue
                if not stat.S_ISDIR(st.st_mode):
                    if project:
                        project.add(st)
                    continue
                kind = build_kind(name, path)
                if kind:
                    owner = project or Project(folder, None)
                    owner.builds.append((kind, path, st))
                    if not project:
                        yield from self.finish(owner, root)
                elif name.lower() == ".git":
                    if project:
                        project.size += self.measure(path, st)[0]
                    yield from self.broken_packs(path, root)
                elif depth < MAX_DEPTH and name.lower() not in MEASURE_ONLY:
                    stack.append((path, depth + 1, project, self.pool.submit(listing, path)))
                elif project:
                    size, newest, veto = self.measure(path, st)
                    project.size += size
                    project.newest = max(project.newest, newest)
                    project.keep(veto)

    def broken_packs(self, dot_git, root):
        """A cancelled git command leaves its half-written pack behind. Git never reads these."""
        folder = os.path.join(dot_git, "objects", "pack")
        for name, st in listing(folder) or ():
            if re.match(r"(tmp_(pack|idx|rev)_|\.tmp-\d+-pack-)", name) and stat.S_ISREG(st.st_mode) \
                    and self.older(changed(st), "build_idle_days"):
                item = Item("pack", os.path.join(folder, name), root, weight(st), changed(st))
                if self.judge(item, None, True):
                    yield item

    def finish(self, project, root):
        """Measure the build folders of a project and judge them. An agent's worktree has to wait
        until everything was seen."""
        found = []
        for kind, path, st in project.builds:
            size, newest, lost = self.measure(path, st, installed=kind == "modules" and self.installation(path))
            veto = lost
            project.size += size
            project.build_newest = max(project.build_newest, newest)
            if kind == "modules":
                newest = max(newest, project.last_used())
                veto = self.modules_veto(project, path, veto)
            elif kind == "cargo" and project.cargo.isdisjoint(map(key, upward(os.path.dirname(path)))):
                kind = "orphan"
            found.append((Item(kind, path, root, size, newest, project), veto, lost))
        if project.outer:  # work in a repository inside this one counts as work on the outer one
            project.outer.newest = max(project.outer.newest, project.last_used())
        if project.is_agent_worktree:
            self.worktrees.append((project, root, found))
        else:
            yield from self.old_builds(project, found, False)

    def old_builds(self, project, found, finished):
        """The build folders that may go. In a finished worktree their age does not matter."""
        for item, veto, _ in found:
            if not finished and not self.older(item.newest, IDLE[item.kind]):
                self.warm[item.kind] = self.warm.get(item.kind, 0) + item.size
            elif finished and (veto or item.kind == "orphan"):
                pass  # it moves together with the worktree
            elif self.judge(item, veto or functools.partial(self.committed, project, item.path), True):
                yield item

    def finished_worktrees(self):
        """Agent worktrees come last: only now is it known if two folders share git's record of one."""
        owners = [key(p.git_folder) for p in self.projects_seen if p.dot_git == "file" and p.git_folder]
        for project, root, found in self.worktrees:
            self.tick()
            newest = max([project.last_used()] + [item.newest for item, _, _ in found])
            item = Item("worktree", project.path, root, project.size, newest, project)
            shared = owners.count(key(project.git_folder)) > 1
            finished = self.older(newest, "worktree_idle_days") and self.judge(
                item, lambda p=project, f=found, s=shared: next(self.unfinished_work(p, f, s), None), True)
            for build in self.old_builds(project, found, finished and "worktree" in self.kinds):
                item.size -= build.size
                yield build
            if finished:
                yield item

    @staticmethod
    def modules_veto(project, path, veto):
        """Why this node_modules must stay."""
        if not any(os.path.lexists(long(os.path.join(path, name))) for name in MODULES_PROOF):
            return veto or "was not made by npm, pnpm or yarn"
        return veto or (None if key(os.path.dirname(path)) in project.locks else "has no lockfile to rebuild it from")

    def committed(self, project, path):
        """Some people commit node_modules or a build folder. Then it is source, not output."""
        if not project.dot_git and not self.in_repo(project.path):
            return None
        files = git(project.path, "ls-files", "-z", "--", path)
        return "git could not tell me if it is committed" if files is None else \
            "is committed to git" if files else None

    # ---- is all work in this folder saved somewhere else too?

    def unfinished_work(self, project, found=(), shared=False, repos=()):
        """Reasons why this worktree must stay. None at all when its main repository has all work in it."""
        if not project.git_folder or not os.path.isdir(long(project.git_folder)):
            yield "belongs to a repository that is no longer there"
        elif not project.record or shared:
            yield "shares git's record of it with another folder"
        elif project.veto:
            yield project.veto
        else:
            for item, _, lost in found:
                if lost:
                    yield f"{os.path.basename(item.path)} in it {lost}"
            for name, reason in ("locked", "is locked"), ("modules", "has submodules"):
                if os.path.lexists(long(os.path.join(project.record, name))):
                    yield reason
            git_folder = os.path.dirname(os.path.dirname(project.record))
            yield from self.unsaved_files(project.path, project.record, [os.path.dirname(git_folder)], repos)
            yield from self.loose_commits(project.path, project.record, git_folder)

    def unsaved_files(self, folder, state, others, repos=()):
        """What in this working folder is not in git. Files that git ignores count too, unless they are
        build output or one of the other folders has the same file. `repos` are looked at one by one."""
        for name in UNFINISHED:
            if os.path.lexists(long(os.path.join(state, name))):
                yield f"has unfinished git work ({name})"
        status = git(folder, "status", "--porcelain", "-z", "--untracked-files=all", "--ignored=matching",
                     "--ignore-submodules=none")
        flags = git(folder, "ls-files", "-v", "-z")
        if status is None or flags is None:
            yield "git could not read it"
            return
        inner, changes, only_here = {key(repo) for repo in repos} - {key(folder)}, [], []
        lines = iter(status.split("\0"))
        for line in lines:
            path = line[3:].rstrip("/")
            place = os.path.normpath(os.path.join(folder, path))
            if not line or line[:2] in ("??", "!!") and key(place) in inner:
                continue
            if "R" in line[:2] or "C" in line[:2]:
                next(lines, None)  # the old name
            if line.startswith("!!"):
                if not self.is_generated(folder, path) and not self.is_saved(folder, place, others, inner):
                    only_here.append(path)
            elif not (line.startswith("??") and os.path.basename(path).lower() in GENERATED and self.is_a_link(place)):
                changes.append(path)
            if len(changes) + len(only_here) >= 20:
                break
        if changes:
            yield f"has changes that are not committed: {some(changes)}"
        if only_here:
            yield f"has files that only exist here: {some(only_here)}"
        names = [line[2:] for line in flags.split("\0") if line]
        hidden = [line[2:] for line in flags.split("\0") if line and (line[0].islower() or line[0] == "S")
                  and os.path.lexists(long(os.path.normpath(os.path.join(folder, line[2:]))))]
        if hidden:
            yield f"has files in which git was told to ignore changes: {some(hidden)}"
        filters = git(folder, "check-attr", "--stdin", "-z", "filter", text="\0".join([*names, ""]))
        if filters is None or set(filters.split("\0")[2::3]) - {"unspecified", "unset", "lfs"}:
            yield "has files that git stores in a changed form"

    @staticmethod
    def is_a_link(path):
        try:
            return is_link(os.lstat(long(path)))
        except OSError:
            return False

    @staticmethod
    def is_generated(folder, path):
        """True for build output: by its name, if git ignores all of that folder and has no file in it."""
        parts = path.split("/")
        for number, part in enumerate(parts, 1):
            name, place = part.lower(), "/".join(parts[:number])
            if name.endswith(GENERATED_ENDINGS):
                return True
            here = os.path.normpath(os.path.join(folder, place))
            if name in GENERATED or build_kind(part, here) or name in ("bin", "obj") and glob.glob(  # .NET
                    os.path.join(glob.escape(os.path.dirname(here)), "*.*proj")):
                return git(folder, "ls-files", "-z", "--", ":(icase)" + place) == "" \
                    and git(folder, "check-ignore", "-q", "--", place + "/any-other-file") is not None
        return False

    def is_saved(self, folder, place, others, inner):
        """True when one of the other folders has the same file, or all files of this folder."""
        if self.is_a_link(place):
            return True  # only the link goes, not what it leads to
        files = [place]
        if os.path.isdir(long(place)):
            files = list(itertools.islice(everything_in(place, inner), 5000))
            if len(files) == 5000:
                return False
            files = [path for path, st in files if not stat.S_ISDIR(st.st_mode) and not is_link(st)]
        return not files or any(all(self.same_file(long(file), long(other + file[len(folder):])) for file in files)
                                for other in others)

    @staticmethod
    def loose_commits(folder, record, git_folder):
        """Commits that only git's record of this worktree knows. It goes with the worktree."""
        if any(os.path.lexists(long(os.path.join(place, "reftable"))) for place in (record, git_folder)):
            yield "is stored in a new git format that I cannot read"
            return
        here = commits_in_logs(os.path.join(record, "logs")) | commits_named_in(os.path.join(record, "refs"))
        # What a branch pointed to once is in the log of that branch.
        there = commits_named_in(os.path.join(git_folder, "logs", "refs")) | commits_from_servers(git_folder, record)
        lines = [*(here - there), *("^" + name for name in there)]
        found = git(folder, "rev-list", "-1", "--ignore-missing", "HEAD", "--stdin", "--not", "--branches",
                    "--remotes", "--tags", text="\n".join([*lines, ""]))
        if found != "":
            yield f"has a commit that is on no branch: {title_of(folder, found)}"

    def unsaved(self, folder, going, repos):
        """What is lost when this repository goes, together with the other folders in `going`. Nothing, when
        a server or a repository that stays on this computer has all of it."""
        if not os.path.lexists(long(os.path.join(folder, ".git"))):
            yield "is a bare repository, so I cannot tell if it is saved somewhere else"
            return
        project = Project(folder, "file" if os.path.isfile(long(os.path.join(folder, ".git"))) else "folder")
        state = project.git_folder

        def goes(path):
            return any(within(os.path.realpath(path), place) for place in going)

        if project.record and not goes(project.record):
            yield from self.unfinished_work(project, repos=repos)
            return
        remotes = git(folder, "remote", "-v")
        if remotes is None or not state:
            yield "git could not read it"
            return
        remotes = dict(re.findall(r"^(.+?)\t(.+) \(fetch\)", remotes, re.M))
        others = [path for path in self.same_project(folder, state, remotes) if not goes(path)]
        yield from self.unsaved_files(folder, state, others, repos)
        if goes(state):
            yield from self.unsaved_commits(folder, state, remotes, others)

    def same_project(self, folder, state, remotes):
        """Where else this work may be: what it was cloned from, and other clones of the same project."""
        found = [folder_of(url, folder) for url in remotes.values() if not is_on_a_server(url)]
        if os.path.basename(os.path.dirname(state)) == "worktrees":
            found.append(os.path.dirname(os.path.dirname(os.path.dirname(state))))
        origin, parent = Project(folder, "folder").origin(), os.path.dirname(folder)
        beside = [os.path.join(parent, name) for name, st in listing(parent) or ()
                  if stat.S_ISDIR(st.st_mode) and not is_link(st)]
        found += [path for path in [*self.roots, *beside] if key(path) != key(folder)
                  and os.path.isdir(long(os.path.join(path, ".git"))) and Project(path, "folder").origin() == origin]
        return list(dict.fromkeys(found))

    @staticmethod
    def unsaved_commits(folder, state, remotes, others):
        """Commits and stashes that no server and none of the other repositories has. Every commit counts
        that this repository can still name: by a branch, a tag, another ref or a log."""
        common = os.path.dirname(os.path.dirname(state)) if os.path.basename(os.path.dirname(state)) == "worktrees" \
            else state
        if any(os.path.lexists(long(os.path.join(place, "reftable"))) for place in (state, common)):
            yield "is stored in a new git format that I cannot read"
            return
        refs, stashes = git(folder, "for-each-ref", "--format=%(objectname) %(refname)"), git(folder, "stash", "list")
        servers = [name for name, url in remotes.items() if is_on_a_server(url)]
        logs = os.path.join(common, "logs", "refs")
        theirs = [os.path.normpath(os.path.join(logs, "remotes", name)) for name in servers]
        there = commits_named_in(*theirs) | commits_from_servers(state, common)
        here = commits_in_logs(os.path.join(state, "logs"), [*theirs, os.path.join(logs, "stash")])
        for line in (refs or "").splitlines():
            commit, _, name = line.partition(" ")
            if name != "refs/stash" and not name.startswith(tuple(f"refs/remotes/{server}/" for server in servers)):
                here.add(commit)
        left = git(folder, "rev-list", "--ignore-missing", "HEAD", "--stdin", "--not",
                   *(f"--remotes={name}" for name in servers), text="\n".join([*here, *("^" + c for c in there), ""]))
        if refs is None or stashes is None or left is None:
            yield "git could not read its commits"
            return
        if stashes:
            yield "has stashed changes"
        left = left.split()
        for place in others:
            known = git(place, "cat-file", "--batch-check=%(objectname)", text="\n".join([*left, ""])) if left else ""
            known = {line for line in (known or "").splitlines() if " " not in line}  # others are "... missing"
            # A commit that no branch leads to does not stay for long there.
            loose = git(place, "rev-list", "--ignore-missing", "--stdin", "--not", "HEAD", "--branches", "--tags",
                        "--remotes", text="\n".join([*known, ""])) if known else None
            if loose is not None:
                known -= set(loose.split())
                left = [commit for commit in left if commit not in known]
        if left:
            many = f"{len(left)} commits that are" if len(left) > 1 else "a commit that is"
            yield f"has {many} saved nowhere else" + (", the newest is " if len(left) > 1 else ": ") \
                + title_of(folder, left[0])

    def as_before(self, item):
        """Whether an item is still what was judged. Asked before a second try."""
        try:
            if item.kind == "worktree":  # this run may have deleted a build folder in it, so only files count
                return next(self.unfinished_work(item.project), None) is None and all(
                    (st.st_mtime if st.st_nlink > 1 else changed(st)) <= item.newest + 1
                    for _, st in everything_in(item.path) if stat.S_ISREG(st.st_mode))
            _, newest, veto = self.measure(item.path, os.lstat(long(item.path)),
                                           installed=item.kind == "modules" and self.installation(item.path))
            return not veto and newest <= item.newest + 1
        except OSError:
            return False

    @staticmethod
    def same_file(one, two):
        """A .env that the agent copied from the main folder is not lost with the copy."""
        try:
            if os.path.getsize(one) != os.path.getsize(two) or os.path.getsize(one) > MB:
                return False
            with open(one, "rb") as a, open(two, "rb") as b:
                return a.read() == b.read()
        except OSError:
            return False

    def temp(self):
        """Windows never empties its temp folder, so everything old goes. On macOS and Linux the
        system empties it, so only folders with an agent's name are looked at."""
        for root in self.temps:
            entries = []
            for name, st in listing(root) or ():
                self.tick()
                path = os.path.join(root, name)
                if is_link(st) or name.startswith(HELD) or not WINDOWS and st.st_uid != os.getuid():
                    continue
                folder = stat.S_ISDIR(st.st_mode)
                if folder and AGENT_TEMP.match(name):
                    entries += self.sessions(path)
                elif folder and name.lower() == "wsl-crashes":
                    for dump, info in listing(path) or ():
                        if dump.lower().endswith(".dmp") and stat.S_ISREG(info.st_mode) \
                                and self.older(changed(info), "build_idle_days"):
                            item = Item("dump", os.path.join(path, dump), root, weight(info), changed(info))
                            if self.judge(item):
                                yield item
                elif WINDOWS:
                    entries.append(("temp", path, st))
                elif folder:
                    yield from self.walk(path, root)
            yield from self.old_entries(entries, root)

    def old_entries(self, entries, root):
        """Old entries of a temp folder. If one must stay, build folders in it may still go."""
        def look(part):
            return [(entry, self.measure(entry[1], entry[2], self.now - self.settings[IDLE[entry[0]]] * DAY, False))
                    for entry in part]

        busy = []
        parts = [entries[i:i + 64] for i in range(0, len(entries), 64)]
        for part in self.pool.map(look, parts):
            for (kind, path, st), (size, newest, veto) in part:
                if self.older(newest, IDLE[kind]):
                    item = Item(kind, path, root, size, newest)
                    if self.judge(item, veto):
                        yield item
                        continue
                if stat.S_ISDIR(st.st_mode):
                    busy.append(path)
        for path in busy:
            yield from self.walk(path, root)

    @staticmethod
    def sessions(agent):
        """Agents keep temp files as <agent>/<project>/<session>."""
        for project, st in listing(agent) or ():
            path = os.path.join(agent, project)
            if is_link(st) or not stat.S_ISDIR(st.st_mode):
                continue
            for session, info in listing(path) or ():
                if not is_link(info) and stat.S_ISDIR(info.st_mode):
                    yield "session", os.path.join(path, session), info

    def agent_logs(self):
        """Old log files. Each agent clears its own at most, and only while you still use it."""
        for folder in self.log_folders:
            for name, st in listing(folder) or ():
                self.tick()
                path = os.path.join(folder, name)
                if not is_link(st) and stat.S_ISREG(st.st_mode) and self.older(changed(st), "temp_idle_days"):
                    item = Item("log", path, folder, weight(st), changed(st))
                    if self.judge(item):
                        yield item
        for folder in places_like(INSTALLERS):
            entries = [("temp", os.path.join(folder, name), st) for name, st in listing(folder) or ()
                       if name.startswith("codex-runtime-install-") and not is_link(st)]
            yield from self.old_entries(entries, folder)

    # ---- only for the report

    def find_places(self):
        """Big things that are the user's decision: (name, bytes, advice)."""
        for name, advice, patterns in PLACES:
            size = 0
            for path in places_like(patterns):
                with contextlib.suppress(OSError):
                    size += self.measure(path, os.stat(long(path)))[0]
            if size >= 100 * MB:
                self.your_call.append((name, size, advice))

    def find_runaways(self):
        """Agent files over 1 GB, of any age: output and logs that nobody stopped."""
        for folder in places_like(RUNAWAY_FOLDERS):
            stack = [folder]
            while stack:
                self.tick()
                current = stack.pop()
                for name, st in listing(current) or ():
                    path = os.path.join(current, name)
                    if is_link(st):
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(path)
                        continue
                    if not name.lower().endswith(RUNAWAY_ENDINGS):
                        continue
                    if WINDOWS:  # a folder listing shows the old size while a program writes the file
                        with contextlib.suppress(OSError):
                            st = os.stat(long(path))
                    if weight(st) >= RUNAWAY:
                        self.runaways.append((path, weight(st), self.now - st.st_mtime < 600))

    def copies(self):
        """Clones of one repository, the heaviest first."""
        groups = {}
        for project in self.projects_seen:
            origin = project.origin()
            if origin:
                groups.setdefault(origin, []).append(project)
        found = []
        for origin, group in groups.items():
            if len(group) > 1:
                name = "/".join(re.split(r"[/:\\]", origin)[-2 if os.path.isabs(origin) else -1:])
                found.append({"name": name, "bytes": sum(p.size for p in group), "folders": [
                    {"path": p.path, "bytes": p.size, "days": self.days(max(p.last_used(), p.build_newest))}
                    for p in sorted(group, key=lambda p: -p.size)]})
        return sorted(found, key=lambda c: -c["bytes"])

    def days(self, newest):
        return max(0, round((self.now - newest) / DAY))


# ------------------------------------------------------------------ changing things

def why(error):
    return f"in use or locked: {error.strerror}" if isinstance(error, PermissionError) else str(error.strerror)


def remove(path):
    """Delete a file or folder for good. Returns an error text, or None."""
    if not os.path.isdir(long(path)):
        for attempt in (1, 2):
            try:
                os.remove(long(path))
                return None
            except OSError as exc:
                error = exc
                with contextlib.suppress(OSError):
                    if WINDOWS and attempt == 1:
                        os.chmod(long(path), stat.S_IWRITE)  # a read-only file
        return why(error)
    # Windows refuses to rename a folder while a program has a file in it open. So the rename
    # makes it all or nothing: a folder in use stays complete.
    doomed = path
    if not path.endswith(GOING):
        if running_program(path):
            return "in use: a program in it is running"
        doomed = path + GOING
        try:
            os.rename(long(path), long(doomed))
        except OSError as exc:
            return why(exc)
    shutil.rmtree(long(doomed), ignore_errors=True)
    if os.path.lexists(long(doomed)):  # read-only things: unlock them, then try again
        with contextlib.suppress(OSError):
            os.chmod(long(doomed), stat.S_IRWXU)
        for place, st in everything_in(doomed):
            if not is_link(st) and (WINDOWS or stat.S_ISDIR(st.st_mode)):
                with contextlib.suppress(OSError):
                    os.chmod(long(place), stat.S_IWRITE if WINDOWS else stat.S_IRWXU)
        shutil.rmtree(long(doomed), ignore_errors=True)
    return f"only partly deleted, the rest is in {doomed}" if os.path.lexists(long(doomed)) else None


class LostAndFound:
    """Old things wait here before they are gone. held.jsonl says where each one came from."""

    def __init__(self, base):
        self.base, self.journal = base, os.path.join(base, "held.jsonl")

    @staticmethod
    def find(place):
        """Where a held thing is now. Its name has the ending GOING after a delete that did not finish."""
        return next((p for p in (place, place + GOING) if os.path.lexists(long(p))), None)

    def entries(self):
        """What the journal knows. "here" is false for things on a disk that is not connected."""
        found = {}
        with contextlib.suppress(OSError):
            with open(self.journal, encoding="utf-8", errors="surrogateescape") as fh:
                for line in fh:
                    with contextlib.suppress(ValueError, KeyError, TypeError):  # a line cut off by a crash
                        entry = json.loads(line)
                        place, record = entry["to"], entry.get("record", (None, None))[1]
                        entry = {**{name: entry[name] for name in ("run", "from", "size", "kind", "when")}, **entry,
                                 "to": self.find(place) or place,
                                 "here": bool(self.find(place) or record and self.find(record))}
                        found.pop(place, None)  # a second try has a second line
                        if entry["here"] or self.is_away(place):
                            found[place] = entry
        return list(found.values())

    @staticmethod
    def is_away(place):
        """True when the disk of a held thing is not connected. Its folder is not there then, or empty."""
        try:
            return not os.listdir(os.path.dirname(os.path.dirname(os.path.dirname(place))))
        except OSError:
            return True

    def here(self):
        return [entry for entry in self.entries() if entry["here"]]

    def tidy(self, before):
        """Forget what is no longer here, and remove the folders that are empty now."""
        temporary = self.journal + ".new"
        try:
            with open(temporary, "w", encoding="utf-8", errors="surrogateescape") as fh:
                fh.writelines(json.dumps(entry) + "\n" for entry in self.entries())
            os.replace(temporary, self.journal)
        except OSError:  # a full disk. The old journal does no harm: what is not here does not count.
            with contextlib.suppress(OSError):
                os.remove(temporary)
        for run in {os.path.dirname(place) for e in before for place in (e["to"], *e.get("record", ())[1:])}:
            shelf = os.path.dirname(run)
            with contextlib.suppress(OSError):
                os.rmdir(long(run))  # works only when it is empty
            with contextlib.suppress(OSError):
                if os.path.basename(shelf).startswith(HELD) and os.listdir(shelf) == [".gitignore"]:
                    os.remove(os.path.join(shelf, ".gitignore"))
                    os.rmdir(shelf)

    def place_for(self, path, root, run):
        """A folder on the same disk, because a move to another disk would be a copy. It is not in a
        repository if that is possible: `git clean` would empty it there."""
        disk, shelf = os.lstat(long(path)).st_dev, os.path.join(self.base, "held")
        os.makedirs(shelf, exist_ok=True)
        if os.stat(shelf).st_dev != disk:
            outside = root
            for above in upward(root):
                if os.path.lexists(os.path.join(above, ".git")):
                    outside = os.path.dirname(above)
            for place in (outside, root):
                shelf = os.path.join(place, HELD if WINDOWS else f"{HELD}-{os.getuid()}")
                with contextlib.suppress(OSError):
                    if os.stat(place).st_dev == disk:
                        os.makedirs(shelf, mode=0o700, exist_ok=True)
                        st = os.lstat(shelf)
                        if not is_link(st) and (WINDOWS or st.st_uid == os.getuid()):  # nobody else prepared it
                            with open(os.path.join(shelf, ".gitignore"), "w", encoding="utf-8") as fh:
                                fh.write("*\n")
                            break
            else:
                raise OSError(errno.EXDEV, "there is no place for the lost and found on its disk")
        os.makedirs(long(os.path.join(shelf, run)), mode=0o700, exist_ok=True)
        return os.path.join(shelf, run)

    def put(self, item, run, number, now):
        """Move an item here. The journal is written first, so a crash loses nothing. A worktree
        comes with git's record of it, so git forgets it now and knows it again after an undo."""
        name = f"{number:06d}-" + re.sub(r"[^\w.-]", "_", os.path.basename(item.path))[:60].rstrip(". ")
        project = item.project if item.project and item.project.path == item.path else None
        record, shelves = project.record if project else None, []
        try:
            if running_program(item.path):
                return "in use: a program in it is running"
            shelves.append(self.place_for(item.path, item.root, run))
            target = os.path.join(shelves[0], name)
            entry = {"run": run, "from": item.path, "to": target, "size": item.size, "kind": item.kind, "when": now}
            if record:
                shelves.append(self.place_for(record, os.path.dirname(os.path.dirname(record)), run))
                entry["record"] = [record, os.path.join(shelves[1], name + ".git-record")]
            with open(self.journal, "a", encoding="utf-8", errors="surrogateescape") as fh:
                fh.write("\n" + json.dumps(entry) + "\n")  # the first line end closes a line that a crash cut off
            self.move([(item.path, target), *([entry["record"]] if record else [])])
        except OSError as exc:
            for shelf in shelves:
                with contextlib.suppress(OSError):
                    os.rmdir(long(shelf))  # works only when it is empty
            return why(exc)
        return None

    @staticmethod
    def move(steps):
        """Rename all of these, or none."""
        done = []
        try:
            for old, new in steps:
                os.rename(long(old), long(new))
                done.append((old, new))
        except OSError:
            for old, new in reversed(done):
                os.rename(long(new), long(old))
            raise

    def expire(self, before):
        """Delete what came in before this time. Returns what is gone, and [(entry, error)]."""
        gone, stuck, entries = [], [], self.entries()
        for entry in entries:
            if entry["here"] and entry["when"] <= before:
                for place in filter(None, (entry["to"], entry.get("record", (None, None))[1])):
                    place = self.find(place)
                    error = remove(place) if place else None
                    if error:
                        stuck.append(({**entry, "to": place}, error))
                        break
                else:
                    gone.append(entry)
        if gone or stuck:
            self.tidy(entries)
        return gone, stuck

    def undo(self):
        """Put back everything from the last run. If nothing of it can go back, try the run before."""
        entries, back, stuck = self.entries(), [], []
        here = [entry for entry in entries if entry["here"]]
        runs = {entry["run"]: entry["when"] for entry in here}
        for run in sorted(runs, key=runs.get, reverse=True):
            for entry in reversed([entry for entry in here if entry["run"] == run]):  # a folder before what was in it
                around = next((e["from"] for e, _ in stuck if within(entry["from"], e["from"])), None)
                error = f"{around} has to go back first" if around else self.put_back(entry)
                if error:
                    stuck.append((entry, error))
                else:
                    back.append(entry)
            if back:
                self.tidy(entries)
                break
        return back, stuck

    def put_back(self, entry):
        """Returns an error text, or None."""
        steps = [(entry["to"], entry["from"])]
        if entry["to"].endswith(GOING) or not os.path.lexists(long(entry["to"])):
            return "it was partly deleted already"
        if "record" in entry:  # first, because without it the worktree is of no use to git
            record, kept = entry["record"]
            if os.path.lexists(long(kept)):
                if not os.path.isdir(long(os.path.dirname(os.path.dirname(record)))):
                    return "the repository it belongs to is not there"
                if self.has_new_worktree(kept, record):
                    return "its branch is checked out somewhere else now, `git worktree list` shows where"
                steps.insert(0, (kept, record))
            elif not os.path.lexists(long(record)):
                return "git's record of it is not there"
        taken = next((new for _, new in steps if os.path.lexists(long(new))), None)
        if taken:
            return f"there is a new {taken}"
        try:
            for _, new in steps:
                os.makedirs(long(os.path.dirname(new)), exist_ok=True)
            self.move(steps)
        except OSError as exc:
            return why(exc)
        # Used today, so the next run does not take it again at once.
        for path in (entry["from"], *(os.path.join(record, "HEAD") for record in entry.get("record", ())[:1])):
            with contextlib.suppress(OSError):
                os.utime(long(path), (time.time(),) * 2)
        return None


    @staticmethod
    def has_new_worktree(kept, record):
        """True when the branch of this held worktree is checked out in another one, or in the project."""
        git_folder, branches = os.path.dirname(os.path.dirname(record)), []
        for head in (os.path.join(kept, "HEAD"), os.path.join(git_folder, "HEAD"),
                     *glob.glob(os.path.join(glob.escape(git_folder), "worktrees", "*", "HEAD"))):
            with contextlib.suppress(OSError):
                with open(long(head), "rb") as fh:
                    branches.append(fh.read().strip())
        return branches[0].startswith(b"ref: ") and branches[0] in branches[1:]


class Log:
    """Everything that was changed, one file per day, for 60 days. A full disk must not stop a
    clean, so the log gives up quietly."""

    def __init__(self, base):
        folder = os.path.join(base, "logs")
        self.path, self.file = os.path.join(folder, time.strftime("%Y-%m-%d") + ".log"), None
        with contextlib.suppress(OSError):
            os.makedirs(folder, exist_ok=True)
            for name in os.listdir(folder):
                path = os.path.join(folder, name)
                if re.fullmatch(r"\d{4}-\d\d-\d\d\.log", name) and time.time() - os.path.getmtime(path) > 60 * DAY:
                    os.remove(path)
            self.file = open(self.path, "a", encoding="utf-8", errors="backslashreplace")

    def write(self, text):
        with contextlib.suppress(OSError):
            if self.file:
                self.file.write(time.strftime("%H:%M:%S ") + text + "\n")
                self.file.flush()

    def __enter__(self):
        return self

    def __exit__(self, *error):
        with contextlib.suppress(OSError):
            if self.file:
                self.file.close()


@contextlib.contextmanager
def only_one(base):
    """Two runs at the same time would get in each other's way."""
    path = os.path.join(base, "running")
    with contextlib.suppress(OSError):
        if time.time() - os.path.getmtime(path) > DAY:  # left by a run that crashed
            os.remove(path)
    try:
        os.makedirs(base, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_EXCL))
    except FileExistsError:
        raise Stop(f"Another run is at work. If that is not true, delete {path}") from None
    except OSError as exc:
        if exc.errno != errno.ENOSPC:  # on a full disk, go on without the lock
            raise Stop(f"I cannot write to {base}: {exc.strerror}. If your agent runs commands in a sandbox, "
                       "let it run this one outside of it.") from None
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            os.remove(path)


def clean(inspector, base, kinds, hold, say):
    """Delete or move everything that may go. Returns {kind: [count, bytes]}, the failures, the bytes
    that left the lost and found, what was left out, and the path of the log."""
    with Log(base) as log:
        return *clean_with(log, inspector, LostAndFound(base), kinds, hold, say), log.path


def clean_with(log, inspector, shelf, kinds, hold, say):
    now, inspector.kinds = inspector.now, kinds
    run, done, failed, left, again = new_run(now), {}, [], {}, []
    log.write(f"START     version {VERSION}")
    gone, stuck = shelf.expire(now - inspector.settings["hold_days"] * DAY)
    for entry in gone:
        log.write(f"EXPIRED   {human(entry['size']):>8}  {entry['from']}")
    failed += [(entry["to"], error) for entry, error in stuck]

    def handle(number, item):
        """Delete or move one item. Returns an error text, or None."""
        move = KINDS[item.kind][0] == "hold" and hold and inspector.settings["hold_days"]
        error = shelf.put(item, run, number, now) if move else remove(item.path)
        if not error and not move and item.kind == "worktree":
            remove(item.project.record)
        word = "FAILED   " if error else "HELD     " if move else "DELETED  "
        log.write(f"{word} {human(item.size):>8}  {item.path}" + (f"  ({error})" if error else ""))
        if not error:
            total = done.setdefault(item.kind, [0, 0])
            total[0] += 1
            total[1] += item.size
            if item.size >= 100 * MB:
                say(f"  {'moved' if move else 'deleted'} {human(item.size):>8}  {item.path}")
        return error

    for number, item in enumerate(inspector.find(), 1):
        if item.kind not in kinds:
            total = left.setdefault(item.kind, [0, 0])
            total[0] += 1
            total[1] += item.size
        else:
            error = handle(number, item)
            if error:
                again.append((number, item, error))
    for number, item, error in again:  # on a full disk nothing can be moved before something was deleted
        if os.path.lexists(long(item.path)):
            error = handle(number, item) if inspector.as_before(item) else "changed while I was at work"
        elif not os.path.lexists(long(item.path + GOING)):
            continue  # somebody else removed it
        if error:
            failed.append((item.path, error))
    for path, reason, _ in inspector.kept[:2000]:
        log.write(f"KEPT      {path}  ({reason})")
    log.write("DONE")
    return done, failed, sum(entry["size"] for entry in gone), left


def new_run(now):
    """A name for this run. Names sort by time."""
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"-{int(now * 1000) % 1000:03d}"


# ------------------------------------------------------------------ the daily run

TASK = "Agent Housekeeping"  # Windows task
LABEL = "io.github.phemonenon-sys.housekeeping"  # macOS job
UNIT = "agent-housekeeping"  # systemd timer
CRON_MARK = "# agent-housekeeping"


def python_path():
    """The real Python, not one from a virtual environment that may be deleted."""
    python = getattr(sys, "_base_executable", None) or sys.executable
    if WINDOWS:
        store = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps")
        if "\\windowsapps\\" in python.lower() and os.path.exists(os.path.join(store, "pythonw.exe")):
            return os.path.join(store, "pythonw.exe")  # Python from the Microsoft Store moves with every update
        quiet = os.path.join(os.path.dirname(python), "pythonw.exe")  # opens no window
        return quiet if os.path.exists(quiet) else python
    return python


def tool(*command, text=None):
    """Run a system tool. Returns (worked, output)."""
    try:
        done = subprocess.run(command, input=text, capture_output=True, text=True, errors="replace", timeout=120,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return done.returncode == 0, (done.stdout + done.stderr).strip()


def daily_command(base):
    return [python_path(), "-I", os.path.join(base, "housekeeping.py"), "clean", "--daily"]


def fingerprint(settings):
    """The daily run deletes only with the settings you agreed to."""
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


def agreed(base):
    """What the user agreed to with `schedule on`: settings, kinds to skip, moved agent folders."""
    try:
        with open(os.path.join(base, "daily.json"), encoding="utf-8") as fh:
            found = json.load(fh)
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def schedule_on(base, settings, at, skip=()):
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise Stop("--at needs a time such as 04:00")
    hour, minute = at.split(":")
    os.makedirs(base, exist_ok=True)
    copy = os.path.join(base, "housekeeping.py")
    if key(os.path.abspath(__file__)) != key(copy):  # a plugin folder moves with every update
        shutil.copyfile(os.path.abspath(__file__), copy)
    command = daily_command(base)
    if WINDOWS:
        worked, output = tool("powershell", "-NoProfile", "-NonInteractive", "-Command", (
            "$ErrorActionPreference='Stop';"
            f"$a=New-ScheduledTaskAction -Execute {ps(command[0])} "
            f"-Argument {ps(subprocess.list2cmdline(command[1:]))};"
            f"$t=New-ScheduledTaskTrigger -Daily -At {ps(at)};"
            "$s=New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew "
            "-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
            "-ExecutionTimeLimit (New-TimeSpan -Hours 12);"
            f"Register-ScheduledTask -TaskName {ps(TASK)} -Action $a -Trigger $t -Settings $s -Force "
            "-Description 'Clears what AI coding agents leave on this disk.' | Out-Null"))
    elif MAC:
        import plistlib
        path = os.path.join(home(), "Library", "LaunchAgents", LABEL + ".plist")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            plistlib.dump({"Label": LABEL, "ProgramArguments": command, "ProcessType": "Background",
                           "StartCalendarInterval": {"Hour": int(hour), "Minute": int(minute)}}, fh)
        tool("launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}")
        worked, output = tool("launchctl", "bootstrap", f"gui/{os.getuid()}", path)
    else:
        worked, output = linux_on(command, hour, minute)
    if not worked:
        with contextlib.suppress(Stop):
            schedule_off()
        raise Stop(f"The system did not accept the daily run, so it is off now: {output}")
    # What an earlier shell said about the folders of your agents still counts.
    moved = {**agreed(base).get("environment", {}), **{
        name: os.environ[name] for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME", "XDG_CONFIG_HOME",
                                            "XDG_CACHE_HOME", "XDG_DATA_HOME") if os.environ.get(name)}}
    with open(os.path.join(base, "daily.json"), "w", encoding="utf-8") as fh:
        json.dump({"settings": fingerprint(settings), "at": at, "skip": sorted(skip), "environment": moved}, fh)


def ps(text):
    return "'" + text.replace("'", "''") + "'"


def unit_folder():
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home(), ".config"), "systemd", "user")


def linux_on(command, hour, minute):
    """A systemd user timer, which catches up after the computer was off. Else cron."""
    import shlex
    if tool("systemctl", "--user", "show-environment")[0]:
        os.makedirs(unit_folder(), exist_ok=True)
        line = " ".join('"' + part.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'
                        for part in command)
        for ending, text in (("service", f"[Service]\nType=oneshot\nExecStart={line}\n"),
                             ("timer", f"[Timer]\nOnCalendar=*-*-* {hour}:{minute}:00\nPersistent=true\n\n"
                                       "[Install]\nWantedBy=timers.target\n")):
            with open(os.path.join(unit_folder(), f"{UNIT}.{ending}"), "w", encoding="utf-8") as fh:
                fh.write(f"[Unit]\nDescription=Housekeeping for AI coding agents\n\n{text}")
        tool("systemctl", "--user", "daemon-reload")
        done = tool("systemctl", "--user", "enable", "--now", UNIT + ".timer")
        if done[0] and CRON_MARK in tool("crontab", "-l")[1]:  # from a time without systemd
            write_crontab(other_cron_lines())
        return done
    line = f"{int(minute)} {int(hour)} * * * {shlex.join(command)}".replace("%", r"\%") + f" {CRON_MARK}\n"
    return write_crontab(other_cron_lines() + line.encode())


def other_cron_lines():
    """The crontab without our line, as bytes. If it cannot be read, nothing may be written."""
    try:
        done = subprocess.run(["crontab", "-l"], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Stop(f"Cannot read your crontab, so I left it alone: {exc}") from None
    if done.returncode and not re.search(b"no crontab|no such file", done.stderr, re.I):
        raise Stop(f"Cannot read your crontab, so I left it alone: {done.stderr.decode(errors='replace').strip()}")
    lines = [] if done.returncode else done.stdout.splitlines()
    return b"".join(line + b"\n" for line in lines if CRON_MARK.encode() not in line)


def write_crontab(lines):
    try:
        done = subprocess.run(["crontab", "-"], input=lines, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return done.returncode == 0, done.stderr.decode(errors="replace").strip()


def schedule_off():
    output = ""
    if WINDOWS:
        _, output = tool("powershell", "-NoProfile", "-NonInteractive", "-Command",
             f"Unregister-ScheduledTask -TaskName {ps(TASK)} -Confirm:$false")
    elif MAC:
        tool("launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}")
        with contextlib.suppress(OSError):
            os.remove(os.path.join(home(), "Library", "LaunchAgents", LABEL + ".plist"))
    else:
        tool("systemctl", "--user", "disable", "--now", UNIT + ".timer")
        for ending in ("service", "timer"):
            with contextlib.suppress(OSError):
                os.remove(os.path.join(unit_folder(), f"{UNIT}.{ending}"))
        if CRON_MARK in tool("crontab", "-l")[1]:
            _, output = write_crontab(other_cron_lines())
    for _ in range(10):
        if not is_scheduled():
            return
        time.sleep(0.5)
    raise Stop(f"The system did not remove the daily run. {output}".strip())


def daily_text(agreement):
    """The daily run in words."""
    skip, moved = agreement.get("skip"), agreement.get("environment")
    return f"every day at {agreement.get('at', '?')}" \
        + (f", without {', '.join(KINDS[kind][2] for kind in sorted(skip))}" if skip else "") \
        + (f", with {', '.join(f'{name}={value}' for name, value in sorted(moved.items()))}" if moved else "")


def same_text(one, two):
    try:
        with open(one, "rb") as a, open(two, "rb") as b:
            return a.read() == b.read()
    except OSError:
        return False


def is_scheduled():
    if WINDOWS:
        return tool("schtasks", "/Query", "/TN", TASK)[0]
    if MAC:
        return tool("launchctl", "print", f"gui/{os.getuid()}/{LABEL}")[0]
    return tool("systemctl", "--user", "is-enabled", UNIT + ".timer")[0] or CRON_MARK in tool("crontab", "-l")[1]


# ------------------------------------------------------------------ the report

def look(inspector, kinds):
    """Everything the scan found, as plain data."""
    started, groups, going, inspector.kinds = time.monotonic(), {}, set(), kinds
    for item in inspector.find():
        if item.kind not in kinds:
            continue
        going.add(key(item.path))
        group = groups.setdefault(item.kind, {"count": 0, "bytes": 0, "biggest": []})
        group["count"] += 1
        group["bytes"] += item.size
        group["biggest"].append({"path": item.path, "bytes": item.size, "days": inspector.days(item.newest)})
        if len(group["biggest"]) > 200:
            group["biggest"] = sorted(group["biggest"], key=lambda b: -b["bytes"])[:50]
    for name, step, part in (("huge agent files", inspector.find_runaways, 0.5), ("caches", inspector.find_places, 1)):
        inspector.share(part)
        try:
            step()
        except OutOfTime:
            inspector.unfinished.append(name)
    waited = [entry for entry in LostAndFound(inspector.base).here()
              if entry["when"] <= inspector.now - inspector.settings["hold_days"] * DAY]
    for group in groups.values():
        group["biggest"] = sorted(group["biggest"], key=lambda b: -b["bytes"])[:50]
    in_kind = {what: {k: g for k, g in groups.items() if KINDS[k][0] == what} for what in ("delete", "hold")}
    return {
        "version": VERSION,
        "seconds": round(time.monotonic() - started),
        "disks": disks([home(), *inspector.roots, *inspector.temps]),
        "projects": inspector.roots, "temp": inspector.temps, "not_finished": inspector.unfinished,
        "delete": in_kind["delete"], "hold": in_kind["hold"],
        "waited_long_enough": {"count": len(waited), "bytes": sum(entry["size"] for entry in waited)},
        "copies": inspector.copies(),
        "runaways": [{"path": p, "bytes": b, "may_be_growing": g} for p, b, g in
                     sorted(inspector.runaways, key=lambda r: -r[1]) if going.isdisjoint(upward(key(p)))],
        "your_call": [{"name": n, "bytes": b, "advice": a} for n, b, a in
                      sorted(inspector.your_call, key=lambda p: -p[1])],
        "in_use": inspector.warm,
        "kept": [{"path": p, "reason": r, "bytes": b} for p, r, b in
                 sorted(inspector.kept, key=lambda k: -k[2])[:200]],
        "kept_count": len(inspector.kept),
        "unreadable": inspector.unreadable[:50],
    }


def disks(folders):
    """Free and total bytes of the disks that these folders are on."""
    found = {}
    for folder in folders:
        with contextlib.suppress(OSError):
            usage = shutil.disk_usage(folder)
            name = os.path.splitdrive(folder)[0] or "Your disk"
            found.setdefault((name, usage.total), {"name": name, "free": usage.free, "total": usage.total})
    return list(found.values())


def short(path):
    """Paths under home are shown with ~."""
    return "~" + path[len(home()):] if within(path, home()) else path


def render(found, hold_days):
    lines = []
    add = lines.append

    def title(text, size, note):
        add("")
        add(f"{text:<60}{human(size) if size else '':>12}")
        add(f"  {note}")

    def groups(section):
        for kind, group in sorted(section.items(), key=lambda g: -g[1]["bytes"]):
            name = KINDS[kind][1 if group["count"] == 1 else 2]
            add(f"  {group['count']:>7,} {name:<50}{human(group['bytes']):>12}")
            for item in group["biggest"][:3]:
                if item["bytes"] >= MB:
                    add(f"          {human(item['bytes']):>8}  {short(item['path'])}  ({ago(item['days'])})")

    projects, temps = len(found["projects"]), len(found["temp"])
    add(f"Looked at {projects} project folder{'s' * (projects != 1)} and {temps} temp folder{'s' * (temps != 1)} "
        f"in {found['seconds']} s. Nothing was changed.")
    for disk in found["disks"]:
        add(f"{disk['name']} has {human(disk['free'])} free of {human(disk['total'])}.")
    if found["not_finished"]:
        add(f"Time ran out in {' and '.join(found['not_finished'])}, so the real numbers are higher.")
        add("Use --seconds 600 for a full look, or name the folders to look at.")
    if not projects:
        add("Your agents remember no project folder that is still there. Name the folder with your projects:")
        add("scan FOLDER")
    now, later = (sum(g["bytes"] for g in found[what].values()) for what in ("delete", "hold"))
    if now + later:
        add("")
        split = f": {human(now)} at once, {human(later)} through the lost and found." if now else \
            ", all of it through the lost and found."
        add(f"I can clear {human(now + later)}" + (split if later and hold_days else "."))
    waited = found["waited_long_enough"]
    if waited["count"]:
        add(f"A clean also deletes for good what has waited {days_text(hold_days)} in the lost and found: "
            f"{waited['count']:,} thing{'s' * (waited['count'] != 1)}, {human(waited['bytes'])}.")
    if found["delete"]:
        packs = " Git does not need its unfinished files." if "pack" in found["delete"] else ""
        title("CAN GO NOW", now, f"The next build or install makes these again.{packs} `undo` does not.")
        groups(found["delete"])
    if found["hold"]:
        note = f"`undo` brings these back. The first clean after {days_text(hold_days)} deletes them." if hold_days \
            else "Old leftovers. hold_days is 0, so they are deleted at once."
        title("GOES TO THE LOST AND FOUND", later, note)
        groups(found["hold"])
    if not found["delete"] and not found["hold"]:
        add("")
        add("Found nothing that is old enough to clear.")
    if found["copies"]:
        title("SAME PROJECT, SEVERAL COPIES", 0, "Your call. Sizes include the build folders from above.")
        for copy in found["copies"][:5]:
            add(f"  {len(copy['folders']):>7,} {'copies of ' + copy['name']:<50}{human(copy['bytes']):>12}")
            for item in copy["folders"][:4]:
                add(f"          {human(item['bytes']):>8}  {short(item['path'])}  ({ago(item['days'])})")
    if found["runaways"]:
        title("HUGE AGENT FILES", sum(r["bytes"] for r in found["runaways"]), "Your call. Stop the agent first.")
        for item in found["runaways"][:5]:
            add(f"          {human(item['bytes']):>8}  {short(item['path'])}"
                + ("  MAY STILL BE GROWING" if item["may_be_growing"] else ""))
    if found["your_call"]:
        title("ALSO BIG", sum(p["bytes"] for p in found["your_call"]), "Your call. I never touch these.")
        for place in found["your_call"][:10]:
            add(f"  {place['name']:<58}{human(place['bytes']):>12}")
            add(f"          {place['advice']}")
    if found["in_use"]:
        add("")
        add("Still in use, so left alone: " + ", ".join(
            f"{human(size)} in {KINDS[kind][2]}" for kind, size in found["in_use"].items()))
    if found["kept_count"]:
        many = found["kept_count"]
        title("OLD, BUT KEPT", 0, f"{many:,} things, the biggest first." if many > 1 else "1 thing.")
        for item in found["kept"][:5]:
            add(f"          {short(item['path'])}")
            add(f"              {item['reason']}")
    if found["unreadable"]:
        add("")
        add(f"Folders that I could not read, so I left them alone: {short(found['unreadable'][0])}"
            + (f" and {len(found['unreadable']) - 1} more" if len(found["unreadable"]) > 1 else ""))
    return "\n".join(lines)


def summary(done, failed, freed, left, log_path, hold_days):
    lines = [""]
    deleted = sum(size for kind, (_, size) in done.items() if KINDS[kind][0] == "delete" or not hold_days)
    held = sum(size for _, size in done.values()) - deleted
    lines.append(f"Deleted:             {human(deleted)}")
    if freed:
        lines.append(f"From lost and found: {human(freed)}, deleted for good. It had waited long enough.")
    if held:
        lines.append(f"In lost and found:   {human(held)}. `undo` brings it back. The first clean after "
                     f"{days_text(hold_days)} deletes it, `held --empty` does so now.")
    if left:
        lines.append("Left out:            " + ", ".join(
            f"{count} {KINDS[kind][1 if count == 1 else 2]} ({human(size)})" for kind, (count, size) in left.items()))
    if failed:
        lines.append(f"Could not clear:     {len(failed)}")
        lines += [f"  {short(path)}  ({error})" for path, error in failed[:5]]
    for disk in disks([home()]):
        lines.append(f"{disk['name'].rstrip(':') + ':':<20} {human(disk['free'])} free of {human(disk['total'])}")
    return "\n".join([*lines, f"Log:                 {log_path}"])


# ------------------------------------------------------------------ house rules

RULES_START, RULES_END = "<!-- housekeeping:start -->", "<!-- housekeeping:end -->"


def rules_text():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "references", "house-rules.md")
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        raise Stop(f"The house rules are not next to this script. Copy them from {REPO}") from None


def rules_in(path, add):
    """Add, renew or remove the rules in an instruction file. The rest of it stays as it is."""
    path = os.path.realpath(os.path.expanduser(path))
    text = ""
    if os.path.isdir(path):
        raise Stop(f"{path} is a folder. Name the file that your agent reads.")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8", newline="") as fh:
                text = fh.read()
        except UnicodeDecodeError:
            raise Stop(f"{path} is not UTF-8 text, so I left it alone.") from None
        except OSError as exc:
            raise Stop(f"Cannot read {path}: {exc.strerror}") from None
    elif not add:
        raise Stop(f"File not found: {path}")
    marks = re.findall(re.escape(RULES_START) + "|" + re.escape(RULES_END), text)
    if marks not in ([], [RULES_START, RULES_END]):
        raise Stop(f"The two housekeeping marks in {path} do not match, so I left it alone. Remove what is left of "
                   "the old house rules by hand, with both marks, and try again.")
    end_of_line = "\r\n" if "\r\n" in text else "\n"
    block = re.compile(r"(\r?\n)*" + re.escape(RULES_START) + ".*?" + re.escape(RULES_END) + r"(\r?\n)?", re.S)
    rest = block.sub(end_of_line if text and not text.startswith(RULES_START) else "", text)
    if add:
        rules = f"{RULES_START}\n{rules_text()}\n{RULES_END}\n".replace("\n", end_of_line)
        rest = rest.rstrip("\r\n") + end_of_line * 2 + rules if rest.strip() else rules
    elif rest == text:
        return False
    temporary = path + ".housekeeping-new"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with contextlib.suppress(FileNotFoundError):  # from a run that failed
            os.chmod(temporary, stat.S_IWRITE | stat.S_IREAD)
        with open(temporary, "w", encoding="utf-8", newline="") as fh:  # written whole before it takes the place
            fh.write(rest)
        if os.path.exists(path):
            shutil.copymode(path, temporary)
        os.replace(temporary, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.chmod(temporary, stat.S_IWRITE | stat.S_IREAD)
            os.remove(temporary)
        raise Stop(f"Could not write {path}: {exc.strerror}") from None
    return True


# ------------------------------------------------------------------ commands

def linked_worktrees(folder):
    """Worktrees that would break without this repository."""
    found = []
    for path in glob.glob(os.path.join(glob.escape(folder), ".git", "worktrees", "*", "gitdir")):
        with contextlib.suppress(OSError, UnicodeDecodeError):
            with open(path, encoding="utf-8") as fh:
                other = os.path.dirname(os.path.normpath(os.path.join(os.path.dirname(path), fh.read().strip())))
            if os.path.isdir(other):
                found.append(other)
    return found


def do_hold(paths, settings, base, unsaved_ok):
    """Move folders that the user picked, such as extra project copies, to the lost and found."""
    now, chosen, lost = time.time(), [], []
    paths = outermost(os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(path))),
                                   os.path.basename(os.path.normpath(path))) for path in paths)
    inspector = Inspector(settings, base, now=now)
    # A project that the user picked may go. The folders above it may not.
    inspector.main_folders -= {key(p) for p in inspector.roots if key(p) in {key(path) for path in paths}}
    for path in paths:
        if not os.path.lexists(long(path)):
            raise Stop(f"Not found: {path}")
        named = next((p for p in settings["projects"] if within(os.path.realpath(p), path)), None)
        if named:
            raise Stop(f"I will not move {path}: the settings name {named} under `projects`. Remove that line first.")
        st, repos = os.lstat(long(path)), []
        reason = inspector.refusal(path, os.path.dirname(path), True)
        size, _, veto = inspector.measure(path, st, repos=repos)
        if reason or veto:
            raise Stop(f"I will not move {path}: it {reason or veto}")
        for repo in repos:
            others = [other for other in linked_worktrees(repo) if not within(other, path)]
            if others:
                raise Stop(f"I will not move {path}: these worktrees need it: {', '.join(others)}")
            record = Project(repo, "file").record
            if record and repo != path and not any(within(record, place) for place in paths):
                raise Stop(f"I will not move {path}: {repo} in it is a worktree of another repository. "
                           "Move or remove that one first.")
        if stat.S_ISDIR(st.st_mode) and path not in repos:
            lost.append(f"  {path} is not a git repository, so I cannot tell if its files are saved somewhere else")
        for repo in repos:
            lost += [f"  {repo} {reason}" for reason in inspector.unsaved(repo, paths, repos)]
        dot_git = os.path.join(path, ".git")
        chosen.append((path, size, Project(path, "file" if os.path.isfile(long(dot_git)) else None)))
    if lost and not unsaved_ok:
        raise Stop("\n".join(["Nothing was moved. This would be lost:", *lost, "Save it first. If a folder may go with "
                              "all of that, move it with --even-unsaved, in a command of its own."]))
    if lost:
        print("\n".join(["This goes too, and it is saved nowhere else:", *lost]))
    run, moved = new_run(now), 0
    with Log(base) as log:
        for number, (path, size, project) in enumerate(chosen, 1):
            error = LostAndFound(base).put(Item("picked", path, os.path.dirname(path), size, now, project),
                                           run, number, now)
            moved += not error
            log.write(f"{'FAILED   ' if error else 'HELD     '} {human(size):>8}  {path}  {error or ''}")
            print(f"Could not move {path}: {error}" if error else
                  f"Moved {human(size)} to the lost and found: {path}")
    if moved:
        days = settings["hold_days"]
        print("`undo` brings back what this command moved. The "
              + (f"first clean after {days_text(days)}" if days else "next clean") + " deletes it for good.")
    return 0 if moved == len(chosen) else 1


def pick_kinds(only, skip):
    kinds = set(KINDS)
    for names, keep in ((only, True), (skip, False)):
        if names and names != "none":
            wanted = {n.strip() for n in names.split(",")}
            if wanted - set(KINDS):
                raise Stop(f"Unknown kind: {', '.join(sorted(wanted - set(KINDS)))}. Kinds: {', '.join(KINDS)}")
            kinds = kinds & wanted if keep else kinds - wanted
    return kinds


def run_command(args):
    base = os.path.realpath(args.base) if args.base else base_folder()
    if getattr(args, "daily", False):  # the scheduler does not know the variables of your shell
        for name, value in agreed(base).get("environment", {}).items():
            os.environ[name] = os.environ.get(name) or value
    settings = load_settings(base)
    hold_days = settings["hold_days"]
    shelf = LostAndFound(base)

    if args.command == "scan":
        inspector = Inspector(settings, base, args.folders, seconds=args.seconds)
        found = look(inspector, pick_kinds(args.only, args.skip))
        print(json.dumps(found, indent=1) if args.json else render(found, hold_days))

    elif args.command == "clean":
        kinds = pick_kinds(args.only, args.skip)
        with only_one(base):
            if args.daily:
                kinds -= set(agreed(base).get("skip", ()))
            if args.daily and agreed(base).get("settings") != fingerprint(settings):
                with Log(base) as log:
                    log.write("The settings changed after `schedule on`, so this run only looked. "
                              "Run `schedule on` again to agree to them.")
                    log.write(render(look(Inspector(settings, base), kinds), hold_days))
                return 0
            if not args.yes and not args.daily:
                print(render(look(Inspector(settings, base, args.folders), kinds), hold_days))
                if not (sys.stdin and sys.stdin.isatty()):
                    raise Stop("Nothing was changed. Show this list to the user. After a yes, run it with --yes.")
                try:
                    answer = input("\nClean this up? Type yes: ")
                except EOFError:
                    raise Stop("Nothing was changed. Show this list to the user. After a yes, "
                               "run it with --yes.") from None
                if answer.strip().lower() != "yes":
                    print("Nothing was changed.")
                    return 0
            say = (lambda text: None) if args.daily else print
            result = clean(Inspector(settings, base, args.folders), base, kinds, not args.no_hold, say)
            if sys.stdout:
                print(summary(*result, 0 if args.no_hold else hold_days))

    elif args.command == "hold":
        with only_one(base):
            return do_hold(args.folders, settings, base, args.even_unsaved)

    elif args.command == "undo":
        with only_one(base), Log(base) as log:
            back, stuck = shelf.undo()
            for entry in back:
                log.write(f"RESTORED  {human(entry['size']):>8}  {entry['from']}")
        print(f"Put back {len(back)} thing{'s' * (len(back) != 1)}, {human(sum(e['size'] for e in back))}." if back
              else "Put back nothing." if stuck else "The lost and found is empty.")
        for entry in sorted(back, key=lambda e: -e["size"])[:20]:
            print(f"  {human(entry['size']):>8}  {short(entry['from'])}")
        for entry, reason in stuck[:20]:
            print(f"  Not put back: {entry['from']} ({reason}). It is still in {entry['to']}")

    elif args.command == "held":
        if args.empty:
            with only_one(base), Log(base) as log:
                gone, stuck = shelf.expire(float("inf"))
                for entry in gone:
                    log.write(f"EMPTIED   {human(entry['size']):>8}  {entry['from']}")
            print(f"Freed {human(sum(entry['size'] for entry in gone))}.")
            for entry, error in stuck:
                print(f"  Could not delete {entry['to']} ({error})")
            return 1 if stuck else 0
        entries = shelf.here()
        print(f"{len(entries)} thing{'s' * (len(entries) != 1)} in the lost and found, "
              f"{human(sum(e['size'] for e in entries))}.")
        shown = len(entries) if args.all else 20
        for entry in sorted(entries, key=lambda e: -e["size"])[:shown]:
            days = max(0, hold_days - (time.time() - entry["when"]) / DAY)
            print(f"  {human(entry['size']):>8}  {short(entry['from'])}  "
                  f"({f'{days:.0f} days left' if days >= 1 else 'the next clean deletes it'})")
        if len(entries) > shown:
            print(f"  and {len(entries) - shown} smaller ones. `held --all` shows them too.")

    elif args.command == "rules":
        if args.add or args.remove:
            changed_it = rules_in(args.add or args.remove, bool(args.add))
            print(f"{'Added to' if args.add else 'Removed from' if changed_it else 'No house rules in'} "
                  f"{args.add or args.remove}")
        else:
            print(rules_text())

    elif args.command == "schedule":
        if args.what == "on":
            before = agreed(base)  # what was agreed to stays, unless there is something new
            at = args.at or before.get("at", "04:00")
            skip = set(before.get("skip", ())) if args.skip is None else set(KINDS) - pick_kinds(None, args.skip)
            schedule_on(base, settings, at, skip)
            print(f"On: {daily_text(agreed(base))}. The settings are in {write_settings(base)}")
        elif args.what == "off":
            schedule_off()
            with contextlib.suppress(OSError):
                os.remove(os.path.join(base, "daily.json"))
            print("Off.")
        else:
            text = "The daily run is off."
            if is_scheduled():
                text = f"The daily run is on: {daily_text(agreed(base))}."
                if agreed(base).get("settings") != fingerprint(settings):
                    text += " The settings changed since then, so it only looks until you run `schedule on` again."
                elif not same_text(os.path.join(base, "housekeeping.py"), __file__):
                    text += " It uses another version of this script. Run `schedule on` again to renew it."
            print(text)

    elif args.command == "settings":
        print(write_settings(base))

    elif args.command == "uninstall":
        with only_one(base):
            held = shelf.entries()
            away = sum(not entry["here"] for entry in held)
            if held and not args.yes:
                many = f"{len(held)} thing{'s are' if len(held) > 1 else ' is'} in the lost and found"
                if away == len(held):
                    raise Stop(f"{many}, on a disk that is not connected. Connect it and run `undo` or `held --empty` "
                               "first, or add --yes to forget about it.")
                raise Stop(f"{many}{f', {away} of them on a disk that is not connected' * bool(away)}. Run `undo` or "
                           "`held --empty` first, or add --yes to delete what is here and forget the rest.")
            _, stuck = shelf.expire(float("inf"))
            if stuck:
                raise Stop("Removed nothing else, because I could not empty the lost and found:\n" + "\n".join(
                    f"  {entry['to']} ({error})" for entry, error in stuck))
            schedule_off()
            for path in (*(os.path.join(base, name) for name in ("housekeeping.py", "settings.ini", "daily.json",
                                                                 "held.jsonl")),
                         *glob.glob(os.path.join(glob.escape(base), "logs", "????-??-??.log"))):
                with contextlib.suppress(OSError):
                    os.remove(path)
            for path in (*glob.glob(os.path.join(glob.escape(base), "held", "*")),
                         os.path.join(base, "held"), os.path.join(base, "logs")):
                with contextlib.suppress(OSError):
                    os.rmdir(path)
        with contextlib.suppress(OSError):
            os.rmdir(base)
        print("Removed the daily run, the settings and the logs. If you added the house rules to a file, "
              "`rules --remove FILE` takes them out. Your agent removes the skill itself.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="housekeeping", description="Find and clear what AI coding agents leave "
                                     "on your disk. `scan` never changes anything.")
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--base", help=argparse.SUPPRESS)  # for tests
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    def command(name, text):
        return commands.add_parser(name, help=text, description=text)

    for name, text in (("scan", "look and report, change nothing"),
                       ("clean", "show the report, ask, then clean")):
        sub = command(name, text)
        sub.add_argument("folders", nargs="*", help="project folders (default: the ones your agents remember)")
        sub.add_argument("--only", metavar="KINDS", help="only these, for example cargo,modules")
        sub.add_argument("--skip", metavar="KINDS", help=f"not these. Kinds: {', '.join(KINDS)}")
        if name == "scan":
            sub.add_argument("--json", action="store_true", help="print data instead of text")
            sub.add_argument("--seconds", type=float, default=100, help="stop looking after this time (default 100)")
        else:
            sub.add_argument("--yes", action="store_true", help="do not ask: the user has agreed")
            sub.add_argument("--no-hold", action="store_true", help="delete old leftovers at once, without undo")
            sub.add_argument("--daily", action="store_true", help=argparse.SUPPRESS)
    sub = command("hold", "move folders you picked to the lost and found")
    sub.add_argument("folders", nargs="+")
    sub.add_argument("--even-unsaved", action="store_true", help="even with work that is not committed or pushed")
    command("undo", "put back what the last run moved away")
    sub = command("held", "show what is in the lost and found")
    sub.add_argument("--all", action="store_true", help="show everything, not only the 20 biggest things")
    sub.add_argument("--empty", action="store_true", help="delete all of it now")
    sub = command("rules", "print the house rules, or put them in a file your agent reads")
    group = sub.add_mutually_exclusive_group()
    group.add_argument("--add", metavar="FILE", help="for example ~/.claude/CLAUDE.md")
    group.add_argument("--remove", metavar="FILE")
    sub = command("schedule", "clean once a day")
    sub.add_argument("what", choices=["on", "off", "status"])
    sub.add_argument("--at", metavar="HH:MM", help="time of day (default 04:00)")
    sub.add_argument("--skip", metavar="KINDS", help="kinds that the daily run leaves alone, `none` for no kind")
    command("settings", "write the settings file if there is none, and print where it is")
    command("uninstall", "remove the daily run, settings and logs").add_argument("--yes", action="store_true")

    for stream in (sys.stdout, sys.stderr):
        if stream:  # pythonw has none. Some file names cannot be shown on every console.
            stream.reconfigure(errors="replace")
    try:
        return run_command(parser.parse_args(argv))
    except Stop as stop:
        if sys.stderr:
            print(stop, file=sys.stderr)
        if "--daily" in (argv or sys.argv):
            with contextlib.suppress(OSError), Log(base_folder()) as log:
                log.write(f"STOPPED, nothing changed. {stop}")
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
