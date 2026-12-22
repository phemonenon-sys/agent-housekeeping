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
MEASURE_ONLY = {".venv", "venv", "site-packages", "__pycache__"}
# In a worktree whose work is committed, git-ignored folders with these names are build output.
GENERATED = {"node_modules", "target", "dist", "build", "out", "coverage", ".next", ".nuxt",
             ".svelte-kit", ".turbo", ".parcel-cache", ".cache", ".venv", "venv", "__pycache__",
             ".pytest_cache", ".mypy_cache", ".ruff_cache", ".gradle", ".ds_store", "thumbs.db"}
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
    "projects": ([], "Folders where your agents work, one per line. Empty: the project folders\n"
                     "that Claude Code, Codex, Cursor and VS Code already remember."),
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
    list: there a folder in use cannot be renamed, so it cannot be removed either."""
    paths = []
    if os.path.isdir("/proc/self/fd"):
        for link in glob.iglob("/proc/[0-9]*/cwd"), glob.iglob("/proc/[0-9]*/fd/*"), glob.iglob("/proc/[0-9]*/exe"):
            for path in link:
                with contextlib.suppress(OSError):
                    paths.append(os.readlink(path))
    elif not WINDOWS:
        paths = [line[1:] for line in tool("lsof", "-w", "-n", "-P", "-F", "n", "-u", str(os.getuid()))[1].splitlines()
                 if line.startswith("n/")]
        if not paths:
            return None  # lsof did not work: at least this very process has files open
    return everything_above({key(path) for path in paths if path.startswith("/")})


def listing(folder):
    """[(name, lstat)] of a folder, or None when it cannot be read completely."""
    try:
        with os.scandir(long(folder)) as entries:
            return [(e.name, e.stat(follow_symlinks=False)) for e in entries]
    except OSError:
        return None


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


def git(folder, *args, text=None):
    """Output of a git command that only reads, or None when it fails."""
    command = ["git", "-c", "core.fsmonitor=false", "-c", "core.longpaths=true", "-C", folder, *args]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"  # `git status` must not write to the index
    try:
        done = subprocess.run(command, capture_output=True, timeout=300, env=env, input=(text or "").encode(),
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "surrogateescape") if done.returncode == 0 else None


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
            parser.read_string(fh.read())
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
        self.size, self.newest, self.locks, self.builds = 0, 0.0, set(), []
        self.has_cargo, self.build_newest = False, 0.0

    def add(self, st):
        self.size += weight(st)
        self.newest = max(self.newest, changed(st))

    @functools.cached_property
    def git_folder(self):
        """The folder that holds HEAD and index. For a worktree it lies in the main repository."""
        path = os.path.join(self.path, ".git")
        if self.dot_git == "folder":
            return path
        try:
            with open(long(path), encoding="utf-8") as fh:
                target = re.match(r"gitdir: (.+)", fh.read()).group(1).strip()
        except (OSError, AttributeError, UnicodeDecodeError):
            return None
        return os.path.normpath(os.path.join(self.path, target))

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
        self.kept = []  # (path, reason): old enough to go, but something speaks against it
        self.warm = {}  # kind -> bytes in things that are still in use
        self.projects_seen = []
        self.runaways = []
        self.your_call = []
        self.unfinished = []
        self.home = home()
        self.temps = self.temp_folders()
        self.roots = self.find_roots(roots)
        env = os.environ.get
        fixed = [env(n) for n in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "OneDrive",
                                  "OneDriveConsumer", "OneDriveCommercial")] if WINDOWS else \
            ["/bin", "/boot", "/etc", "/lib", "/opt", "/sbin", "/usr", "/var/lib", "/System", "/Applications",
             "/Library", os.path.join(self.home, "Library/Mobile Documents"),
             os.path.join(self.home, "Library/CloudStorage")]
        self.worktree_homes, self.log_folders = places_like(WORKTREE_HOMES), places_like(LOG_FOLDERS)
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

    def measure(self, path, st, cutoff=None, spread=True):
        """(size, newest change, veto) of a file or a whole folder. With a cutoff it stops soon
        after it saw something newer. The veto is a reason why it must never go."""
        size, newest, veto = weight(st), changed(st), None
        if not stat.S_ISDIR(st.st_mode):
            return size, newest, None if stat.S_ISREG(st.st_mode) else "is not an ordinary file"
        level, linked = [path], {}
        while level:
            self.tick()
            if cutoff is not None and newest > cutoff:
                break
            # Opening a folder is slow when a virus scanner looks on, so many are opened at once.
            parts = [level[i:i + 32] for i in range(0, len(level), 32)]
            look = functools.partial(self.measure_folders, st.st_dev)
            level = []
            for deeper, part_size, part_newest, part_veto, part_linked in (
                    self.pool.map(look, parts) if spread and len(parts) > 1 else map(look, parts)):
                level += deeper
                size += part_size
                newest = max(newest, part_newest)
                veto = veto or part_veto
                linked.update(part_linked)
        return size + sum(linked.values()), newest, veto

    def measure_folders(self, device, folders):
        """One step of measure: these folders without what lies deeper."""
        deeper, size, newest, veto, linked = [], 0, 0.0, None, {}
        for folder in folders:
            self.tick()
            entries = listing(folder)
            if entries is None:
                veto = veto or "cannot be read completely"
                continue
            names = {name.lower() for name, _ in entries}
            if ".git" in names or {"head", "objects", "refs"} <= names:
                veto = "contains a git repository"
            elif SIGN in names:
                veto = f"contains {SIGN}"
            for name, info in entries:
                newest = max(newest, changed(info))
                if is_link(info):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if not WINDOWS and info.st_dev != device:
                        veto = "has another disk mounted in it"
                    else:
                        deeper.append(os.path.join(folder, name))
                elif not stat.S_ISREG(info.st_mode):
                    veto = veto or "has a socket or pipe in it, so a program may be using it"
                elif info.st_nlink > 1:  # hard links: the same bytes count once
                    linked[info.st_dev, info.st_ino] = weight(info)
                else:
                    size += weight(info)
        return deeper, size, newest, veto, linked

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
        """True when the item may go. Otherwise it is remembered with the reason."""
        try:
            reason = veto or self.refusal(item.path, item.root, in_repo_ok)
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
                                 ("the temp folder", self.temp, 0.7)):
            self.share(part)
            try:
                yield from step()
            except OutOfTime:
                self.unfinished.append(name)
                self.pool.shutdown(wait=False, cancel_futures=True)
                self.pool = ThreadPoolExecutor(THREADS)

    def all_projects(self):
        for root in [*self.roots, *self.worktree_homes]:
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
            if entries is None or SIGN in names:
                continue
            if ".git" in names or project is None and names & MANIFESTS:
                dot_git = None
                if ".git" in names:
                    mode = next(st.st_mode for name, st in entries if name == ".git")
                    dot_git = "folder" if stat.S_ISDIR(mode) else "file"
                project = Project(folder, dot_git, project)
                stack.append((folder, -1, project, None))
                self.projects_seen.append(project)
            if project and names & LOCKFILES:
                project.locks.add(key(folder))
            if project and "Cargo.toml" in names:
                project.has_cargo = True
            for name, st in entries:
                path = os.path.join(folder, name)
                if is_link(st):
                    continue
                if not stat.S_ISDIR(st.st_mode):
                    if project:
                        project.add(st)
                    continue
                low = name.lower()
                kind = None
                if low.endswith(GOING):
                    kind = "leftover"
                elif (low == "target" or low.endswith(("-target", "_target"))) and has_cache_tag(path, b"cargo"):
                    kind = "cargo"
                elif low in TAGGED_CACHES and has_cache_tag(path):
                    kind = "cache"
                elif low == "node_modules":
                    kind = "modules"
                if kind:
                    owner = project or Project(folder, None)
                    owner.builds.append((kind, path, st))
                    if not project:
                        yield from self.finish(owner, root)
                elif low == ".git" or low in MEASURE_ONLY:
                    if project:
                        project.size += self.measure(path, st)[0]
                    if low == ".git":
                        yield from self.broken_packs(path, root)
                elif depth < MAX_DEPTH:
                    stack.append((path, depth + 1, project, self.pool.submit(listing, path)))
                elif project:
                    size, newest, _ = self.measure(path, st)
                    project.size += size
                    project.newest = max(project.newest, newest)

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
        """Judge the build folders of a project, then the project itself if it is an agent's worktree."""
        found, unknown = [], []
        for kind, path, st in project.builds:
            size, newest, veto = self.measure(path, st)
            project.size += size
            project.build_newest = max(project.build_newest, newest)
            if kind == "modules":
                veto = self.modules_veto(project, path, newest, veto)
                if veto is False:  # nothing proves that a package manager made it
                    unknown.append("node_modules in it was not made by a package manager I know")
                    continue
                newest = max(newest, project.last_used())
            elif kind == "cargo" and not project.has_cargo:
                kind = "orphan"
            found.append((Item(kind, path, root, size, newest, project), veto))
        if project.outer:  # work in a repository inside this one counts as work on the outer one
            project.outer.newest = max(project.outer.newest, project.last_used())
        finished = None
        if project.is_agent_worktree:
            newest = max([project.last_used()] + [item.newest for item, _ in found])
            if self.older(newest, "worktree_idle_days"):
                item = Item("worktree", project.path, root, project.size, newest, project)
                vetoes = unknown + [f"{os.path.basename(i.path)} in it {veto}" for i, veto in found if veto]
                if self.judge(item, vetoes[0] if vetoes else self.unfinished_work(project), True):
                    finished = item
        for item, veto in found:
            if not finished and not self.older(item.newest, IDLE[item.kind]):
                self.warm[item.kind] = self.warm.get(item.kind, 0) + item.size
            elif finished and item.kind == "orphan":
                pass  # it moves with the worktree
            elif self.judge(item, veto or self.committed(project, item.path), True):
                if finished:
                    finished.size -= item.size
                yield item
        if finished:
            yield finished

    def modules_veto(self, project, path, newest, veto):
        """Why this node_modules must stay. False: it is not known what made it."""
        proof = 0.0
        for name in MODULES_PROOF:
            with contextlib.suppress(OSError):
                proof = max(proof, changed(os.stat(long(os.path.join(path, name)))))
        if not proof:
            return False
        if veto or key(os.path.dirname(path)) not in project.locks:
            return veto or "has no lockfile to rebuild it from"
        if newest > proof + 3600:  # tools write to folders such as .cache in it, people to the others
            for name, st in listing(path) or ():
                if not name.startswith(".") and self.measure(os.path.join(path, name), st)[1] > proof + 3600:
                    return "has files that were changed after the installation"
        return None

    def committed(self, project, path):
        """Some people commit node_modules or a build folder. Then it is source, not output."""
        if not project.dot_git and not self.in_repo(project.path):
            return None
        files = git(project.path, "ls-files", "-z", "--", path)
        return "git could not tell me if it is committed" if files is None else \
            "is committed to git" if files else None

    def unfinished_work(self, project):
        """Why this worktree must stay. None when git has all the work in it."""
        folder, state = project.path, project.git_folder
        for name in ("locked", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "rebase-merge",
                     "rebase-apply", "modules"):
            if os.path.exists(os.path.join(state, name)):
                return "is locked" if name == "locked" else f"has unfinished git work ({name})"
        status = git(folder, "status", "--porcelain", "-z", "--untracked-files=all", "--ignored=matching")
        if status is None:
            return "git could not read it"
        main = os.path.dirname(os.path.dirname(os.path.dirname(state)))
        for line in filter(None, status.split("\0")):
            if not line.startswith("!! "):
                return "has changes that are not committed"
            path = line[3:].rstrip("/")
            full = os.path.normpath(os.path.join(folder, path))
            if any(key(full) == key(build) for _, build, _ in project.builds):
                continue  # judged already
            try:
                veto = self.measure(full, os.lstat(long(full)))[2]
            except OSError:
                return "changed while I looked at it"
            if veto:
                return f"has a folder {path} that {veto}"
            if self.is_generated(folder, path):
                continue
            if not self.same_file(full, os.path.normpath(os.path.join(main, path))):
                return f"has a file that only exists here: {path}"
        flags = git(folder, "ls-files", "-v", "-z")
        if flags is None:
            return "git could not read it"
        for line in filter(None, flags.split("\0")):  # files that git was told to ignore changes in
            if (line[0].islower() or line[0] == "S") and os.path.lexists(os.path.join(folder, line[2:])):
                return f"git was told to ignore changes in {line[2:]}"
        names = git(folder, "ls-files", "-z")
        filters = git(folder, "check-attr", "--stdin", "-z", "filter", text=names or "")
        if filters is None or set(filters.split("\0")[2::3]) - {"unspecified", "unset", "lfs"}:
            return "has files that git stores in a changed form"
        if not git(folder, "symbolic-ref", "-q", "HEAD"):  # on no branch, so look at every commit it was ever on
            try:
                with open(long(os.path.join(state, "logs", "HEAD")), encoding="utf-8", errors="replace") as fh:
                    commits = {line.split(" ", 2)[1] for line in fh if line.count(" ") > 1}
            except OSError:
                commits = set()
            if git(folder, "rev-list", "-1", "HEAD", *sorted(commits)[:300], "--not", "--branches", "--remotes",
                   "--tags") != "":
                return "has commits that are on no branch"
        return None

    @staticmethod
    def is_generated(folder, path):
        """True for build output by its name, unless git has files in the folder with that name."""
        parts = path.split("/")
        for number, part in enumerate(parts, 1):
            if part.lower().endswith((".pyc", ".egg-info")):
                return True
            if part.lower() in GENERATED:
                return git(folder, "ls-files", "-z", "--", "/".join(parts[:number])) == ""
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
        return f"in use or locked: {error.strerror}"
    # Windows refuses to rename a folder while a program has a file in it open. So the rename
    # makes it all or nothing: a folder in use stays complete.
    doomed = path
    if not path.endswith(GOING):
        doomed = path + GOING
        try:
            os.rename(long(path), long(doomed))
        except OSError as exc:
            return f"in use or locked: {exc.strerror}"
    shutil.rmtree(long(doomed), ignore_errors=True)
    if os.path.lexists(long(doomed)):  # read-only things: unlock them, then try again
        for folder, names, files in os.walk(long(doomed)):
            for name in files if WINDOWS else names:
                with contextlib.suppress(OSError):
                    target = os.path.join(folder, name)
                    if not is_link(os.lstat(target)):
                        os.chmod(target, stat.S_IWRITE if WINDOWS else stat.S_IRWXU)
        with contextlib.suppress(OSError):
            os.chmod(long(doomed), stat.S_IRWXU)
        shutil.rmtree(long(doomed), ignore_errors=True)
    return f"only partly deleted, the rest is in {doomed}" if os.path.lexists(long(doomed)) else None


class LostAndFound:
    """Old things wait here before they are gone. held.jsonl says where each one came from."""

    def __init__(self, base):
        self.base, self.journal = base, os.path.join(base, "held.jsonl")

    def entries(self):
        found = []
        with contextlib.suppress(OSError):
            with open(self.journal, encoding="utf-8", errors="surrogateescape") as fh:
                for line in fh:
                    with contextlib.suppress(ValueError, KeyError, TypeError):  # a line cut off by a crash
                        entry = json.loads(line)
                        if not os.path.lexists(long(entry["to"])) and os.path.lexists(long(entry["to"] + GOING)):
                            entry["to"] += GOING  # a delete that was interrupted
                        entry["here"] = os.path.lexists(long(entry["to"]))
                        if entry["here"] or not os.path.isdir(os.path.dirname(os.path.dirname(entry["to"]))):
                            found.append(entry)  # not here, but its disk is missing too: remember it
        return found

    def here(self):
        return [entry for entry in self.entries() if entry["here"]]

    def tidy(self, entries):
        """Forget what is no longer here."""
        temporary = self.journal + ".new"
        with open(temporary, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.writelines(json.dumps(e) + "\n" for e in entries if not e["here"] or os.path.lexists(long(e["to"])))
        os.replace(temporary, self.journal)
        for folder in {os.path.dirname(e["to"]) for e in entries}:
            with contextlib.suppress(OSError):
                os.rmdir(long(folder))  # works only when it is empty

    def place_for(self, path, root, run):
        """A folder on the same disk, because a move to another disk would be a copy."""
        folder = os.path.join(self.base, "held")
        os.makedirs(folder, exist_ok=True)
        if os.stat(folder).st_dev != os.lstat(long(path)).st_dev:
            folder = os.path.join(root, HELD if WINDOWS else f"{HELD}-{os.getuid()}")
        os.makedirs(long(os.path.join(folder, run)), mode=0o700, exist_ok=True)
        return os.path.join(folder, run)

    def put(self, item, run, number, now):
        """Move an item here. The journal is written first, so a crash loses nothing. A worktree
        comes with git's record of it, so git forgets it now and knows it again after an undo."""
        name = f"{number:06d}-" + re.sub(r"[^\w.-]", "_", os.path.basename(item.path))[:60].rstrip(". ")
        record = item.project.git_folder if item.kind == "worktree" else None
        try:
            target = os.path.join(self.place_for(item.path, item.root, run), name)
            entry = {"run": run, "from": item.path, "to": target, "size": item.size, "kind": item.kind, "when": now}
            if record:
                shelf = self.place_for(record, os.path.dirname(os.path.dirname(record)), run)
                entry["record"] = [record, os.path.join(shelf, name + ".git-record")]
            with open(self.journal, "a", encoding="utf-8", errors="surrogateescape") as fh:
                fh.write("\n" + json.dumps(entry) + "\n")  # the first line end closes a line that a crash cut off
            os.rename(long(item.path), long(target))
        except OSError as exc:
            return f"in use or locked: {exc.strerror}"
        if record:
            with contextlib.suppress(OSError):  # git clears a record without a folder by itself
                os.rename(long(record), long(entry["record"][1]))
        return None

    def expire(self, before):
        """Delete what came in before this time. Returns the bytes that are now free."""
        entries = self.entries()
        old = [e for e in entries if e["here"] and e["when"] <= before]
        freed = 0
        for entry in old:
            if not remove(entry["to"]):
                freed += entry["size"]
                if "record" in entry:
                    remove(entry["record"][1])
        if old:
            self.tidy(entries)
        return freed

    def undo(self, run=None):
        """Put back everything from one run, the last one by default."""
        entries = self.entries()
        here = [e for e in entries if e["here"]]
        run = run or max((e["run"] for e in here), default=None)
        back, stuck = [], []
        for entry in (e for e in here if e["run"] == run):
            record = entry.get("record")
            try:
                if entry["to"].endswith(GOING):
                    raise OSError(0, "it was partly deleted already")
                if os.path.lexists(long(entry["from"])) or record and os.path.lexists(long(record[1])) \
                        and os.path.lexists(long(record[0])):
                    raise FileExistsError(0, "something new is there")
                os.makedirs(long(os.path.dirname(entry["from"])), exist_ok=True)
                os.rename(long(entry["to"]), long(entry["from"]))
                back.append(entry)
                if record and os.path.lexists(long(record[1])):
                    os.makedirs(long(os.path.dirname(record[0])), exist_ok=True)
                    os.rename(long(record[1]), long(record[0]))
                # Used today, so the next run does not take it again at once.
                for path in (entry["from"], os.path.join(record[0], "HEAD") if record else None):
                    if path:
                        with contextlib.suppress(OSError):
                            os.utime(long(path), (time.time(),) * 2)
            except OSError as exc:
                stuck.append((entry, exc.strerror))
        if back:
            self.tidy(entries)
        return back, stuck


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
    """Delete or move everything that may go. Returns {kind: [count, bytes]} and the failures."""
    with Log(base) as log:
        return *clean_with(log, inspector, LostAndFound(base), kinds, hold, say), log.path


def clean_with(log, inspector, shelf, kinds, hold, say):
    now = inspector.now
    run, done, failed, left, again = new_run(now), {}, [], {}, []
    log.write(f"START     version {VERSION}")
    freed = shelf.expire(now - inspector.settings["hold_days"] * DAY)
    if freed:
        log.write(f"EXPIRED   {human(freed)} from the lost and found")

    def handle(number, item):
        """Delete or move one item. Returns an error text, or None."""
        move = KINDS[item.kind][0] == "hold" and hold and inspector.settings["hold_days"]
        error = shelf.put(item, run, number, now) if move else remove(item.path)
        if not error and not move and item.kind == "worktree":
            remove(item.project.git_folder)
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
        elif handle(number, item):
            again.append((number, item))
    for number, item in again:  # on a full disk nothing can be moved before something was deleted
        error = handle(number, item) if os.path.lexists(long(item.path)) else None
        if error:
            failed.append((item.path, error))
    for path, reason, _ in inspector.kept[:2000]:
        log.write(f"KEPT      {path}  ({reason})")
    log.write("DONE")
    return done, failed, freed, left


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
        schedule_off()
        raise Stop(f"The system did not accept the daily run: {output}")
    moved = {name: os.environ[name] for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME", "XDG_CONFIG_HOME",
                                                 "XDG_CACHE_HOME", "XDG_DATA_HOME") if os.environ.get(name)}
    with open(os.path.join(base, "daily.json"), "w", encoding="utf-8") as fh:
        json.dump({"settings": fingerprint(settings), "skip": sorted(skip), "environment": moved}, fh)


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
        return tool("systemctl", "--user", "enable", "--now", UNIT + ".timer")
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
    if WINDOWS:
        tool("powershell", "-NoProfile", "-NonInteractive", "-Command",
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
            write_crontab(other_cron_lines())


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
    started, groups, going = time.monotonic(), {}, set()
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
    for group in groups.values():
        group["biggest"] = sorted(group["biggest"], key=lambda b: -b["bytes"])[:50]
    in_kind = {what: {k: g for k, g in groups.items() if KINDS[k][0] == what} for what in ("delete", "hold")}
    return {
        "version": VERSION,
        "seconds": round(time.monotonic() - started),
        "disks": disks([home(), *inspector.roots, *inspector.temps]),
        "projects": inspector.roots, "temp": inspector.temps, "not_finished": inspector.unfinished,
        "delete": in_kind["delete"], "hold": in_kind["hold"],
        "copies": inspector.copies(),
        "runaways": [{"path": p, "bytes": b, "may_be_growing": g} for p, b, g in
                     sorted(inspector.runaways, key=lambda r: -r[1]) if going.isdisjoint(upward(key(p)))],
        "your_call": [{"name": n, "bytes": b, "advice": a} for n, b, a in
                      sorted(inspector.your_call, key=lambda p: -p[1])],
        "in_use": inspector.warm,
        "kept": [{"path": p, "reason": r, "bytes": b} for p, r, b in
                 sorted(inspector.kept, key=lambda k: -k[2])[:200]],
        "kept_count": len(inspector.kept),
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
    now, later = (sum(g["bytes"] for g in found[what].values()) for what in ("delete", "hold"))
    if now + later:
        add("")
        split = f": {human(now)} at once, {human(later)} through the lost and found." if now else \
            ", all of it through the lost and found."
        add(f"I can clear {human(now + later)}" + (split if later and hold_days else "."))
    if found["delete"]:
        title("CAN GO NOW", now, "Rebuilds itself when you need it again.")
        groups(found["delete"])
    if found["hold"]:
        note = f"`undo` brings these back. The first clean after {days_text(hold_days)} deletes them." if hold_days \
            else "Old leftovers. hold_days is 0, so they are deleted at once."
        title("GOES TO THE LOST AND FOUND", later, note)
        groups(found["hold"])
    if not found["delete"] and not found["hold"]:
        add("")
        add("Nothing to clear. The room is tidy.")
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
        title("OLD, BUT KEPT", 0, f"{many:,} things. Each one has a reason to stay." if many > 1 else
              "One thing. It has a reason to stay.")
        for item in found["kept"][:5]:
            add(f"          {short(item['path'])}")
            add(f"              {item['reason']}")
    return "\n".join(lines)


def summary(done, failed, freed, left, log_path, hold_days):
    lines = [""]
    deleted = sum(size for kind, (_, size) in done.items() if KINDS[kind][0] == "delete" or not hold_days)
    held = sum(size for _, size in done.values()) - deleted
    lines.append(f"Deleted:             {human(deleted + freed)}")
    if held:
        lines.append(f"In lost and found:   {human(held)}. `undo` brings it back. The first clean after "
                     f"{days_text(hold_days)} deletes it, `held --empty` does so now.")
    if left:
        lines.append("Left out:            " + ", ".join(
            f"{count} {KINDS[kind][1 if count == 1 else 2]} ({human(size)})" for kind, (count, size) in left.items()))
    if failed:
        lines.append(f"Could not touch:     {len(failed)}, mostly because a program has them open.")
    for disk in disks([home()]):
        lines.append(f"{disk['name'] + ':':<20} {human(disk['free'])} free of {human(disk['total'])}")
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
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8", newline="") as fh:
                text = fh.read()
        except UnicodeDecodeError:
            raise Stop(f"{path} is not UTF-8 text, so I left it alone.") from None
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
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".housekeeping-new"
    try:
        with open(temporary, "w", encoding="utf-8", newline="") as fh:  # written whole before it takes the place
            fh.write(rest)
        if os.path.exists(path):
            shutil.copymode(path, temporary)
        os.replace(temporary, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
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
    now, chosen = time.time(), []
    run = new_run(now)
    for path in paths:
        path = os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(path))),
                            os.path.basename(os.path.normpath(path)))
        if not os.path.lexists(long(path)):
            raise Stop(f"Not found: {path}")
        inspector = Inspector(settings, base, now=now)
        if path in inspector.roots:  # a project the user picked may go, the folders above it may not
            inspector.main_folders.discard(key(path))
        reason = inspector.refusal(path, os.path.dirname(path), True)
        size, _, veto = inspector.measure(path, os.lstat(long(path)))
        if not reason and veto and not veto.startswith("contains a git"):
            reason = veto
        if reason:
            raise Stop(f"I will not move {path}: it {reason}")
        others = [other for other in linked_worktrees(path) if not within(other, path)]
        if others:
            raise Stop(f"I will not move {path}: these worktrees need it: {', '.join(others)}")
        if os.path.lexists(os.path.join(path, ".git")) and not unsaved_ok:
            if git(path, "status", "--porcelain") != "":
                raise Stop(f"{path} has changes that are not committed. Commit them, or add --even-unsaved.")
            if git(path, "log", "--branches", "--not", "--remotes", "--format=%h", "-1") != "" \
                    or git(path, "stash", "list") != "":
                raise Stop(f"{path} has commits or stashes that are nowhere else. Push them, or add --even-unsaved.")
        chosen.append((path, size))
    shelf = LostAndFound(base)
    for number, (path, size) in enumerate(chosen, 1):
        error = shelf.put(Item("picked", path, os.path.dirname(path), size), run, number, now)
        with Log(base) as log:
            log.write(f"{'FAILED   ' if error else 'HELD     '} {human(size):>8}  {path}  {error or ''}")
        print(f"Could not move {path}: {error}" if error else
              f"Moved {human(size)} to the lost and found: {path}")
    print("`undo` brings back what this command moved.")


def pick_kinds(only, skip):
    kinds = set(KINDS)
    for names, keep in ((only, True), (skip, False)):
        if names:
            wanted = {n.strip() for n in names.split(",")}
            if wanted - set(KINDS):
                raise Stop(f"Unknown kind: {', '.join(sorted(wanted - set(KINDS)))}. Kinds: {', '.join(KINDS)}")
            kinds = kinds & wanted if keep else kinds - wanted
    return kinds


def run_command(args):
    base = os.path.realpath(args.base) if args.base else base_folder()
    if getattr(args, "daily", False):  # the scheduler does not know the variables of your shell
        for name, value in agreed(base).get("environment", {}).items():
            os.environ.setdefault(name, value)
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
            do_hold(args.folders, settings, base, args.even_unsaved)

    elif args.command == "undo":
        with only_one(base), Log(base) as log:
            back, stuck = shelf.undo()
            for entry in back:
                log.write(f"RESTORED  {human(entry['size']):>8}  {entry['from']}")
        print(f"Put back {len(back)} thing{'s' * (len(back) != 1)}, {human(sum(e['size'] for e in back))}."
              if back or stuck else "The lost and found is empty.")
        for entry in sorted(back, key=lambda e: -e["size"])[:20]:
            print(f"  {human(entry['size']):>8}  {short(entry['from'])}")
        for entry, reason in stuck[:20]:
            print(f"  Not put back: {entry['from']} ({reason}). It is still in {entry['to']}")

    elif args.command == "held":
        if args.empty:
            with only_one(base):
                print(f"Freed {human(shelf.expire(float('inf')))}.")
            return 0
        entries = shelf.here()
        print(f"{len(entries)} thing{'s' * (len(entries) != 1)} in the lost and found, "
              f"{human(sum(e['size'] for e in entries))}.")
        for entry in sorted(entries, key=lambda e: -e["size"])[:20]:
            days = max(0, hold_days - (time.time() - entry["when"]) / DAY)
            print(f"  {human(entry['size']):>8}  {short(entry['from'])}  "
                  f"({f'{days:.0f} days left' if days >= 1 else 'the next clean deletes it'})")

    elif args.command == "rules":
        if args.add or args.remove:
            changed_it = rules_in(args.add or args.remove, bool(args.add))
            print(f"{'Added to' if args.add else 'Removed from' if changed_it else 'No house rules in'} "
                  f"{args.add or args.remove}")
        else:
            print(rules_text())

    elif args.command == "schedule":
        if args.what == "on":
            schedule_on(base, settings, args.at, set(KINDS) - pick_kinds(None, args.skip))
            print(f"On. Every day at {args.at}, with the settings in {write_settings(base)}")
        elif args.what == "off":
            schedule_off()
            with contextlib.suppress(OSError):
                os.remove(os.path.join(base, "daily.json"))
            print("Off.")
        else:
            text = "The daily run is off."
            if is_scheduled():
                text = "The daily run is on."
                if agreed(base).get("settings") != fingerprint(settings):
                    text = "The daily run is on, but the settings changed. It only looks until you run " \
                           "`schedule on` again."
                elif not same_text(os.path.join(base, "housekeeping.py"), __file__):
                    text += " It uses another version of this script. Run `schedule on` again to renew it."
            print(text)

    elif args.command == "settings":
        print(write_settings(base))

    elif args.command == "uninstall":
        held = shelf.here()
        if held and not args.yes:
            raise Stop(f"{len(held)} things are in the lost and found. Run `undo` or `held --empty` first, "
                       "or add --yes to delete them.")
        shelf.expire(float("inf"))
        schedule_off()
        for name in ("housekeeping.py", "settings.ini", "daily.json", "held.jsonl", "running"):
            with contextlib.suppress(OSError):
                os.remove(os.path.join(base, name))
        for name in ("logs", "held", ""):
            path = os.path.join(base, name).rstrip(os.sep)
            if name == "logs":
                for log in glob.glob(os.path.join(glob.escape(path), "????-??-??.log")):
                    os.remove(log)
            with contextlib.suppress(OSError):
                os.rmdir(path)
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
    command("held", "show what is in the lost and found").add_argument(
        "--empty", action="store_true", help="delete all of it now")
    sub = command("rules", "print the house rules, or put them in a file your agent reads")
    group = sub.add_mutually_exclusive_group()
    group.add_argument("--add", metavar="FILE", help="for example ~/.claude/CLAUDE.md")
    group.add_argument("--remove", metavar="FILE")
    sub = command("schedule", "clean once a day")
    sub.add_argument("what", choices=["on", "off", "status"])
    sub.add_argument("--at", default="04:00", help="time of day (default 04:00)")
    sub.add_argument("--skip", metavar="KINDS", help="kinds that the daily run leaves alone")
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
