"""Tests for housekeeping. They work only in a fresh temporary folder.

Run from the repository folder:  python -m unittest discover tests

A test cannot make a file old, because no system lets a program set the creation or ctime of a
file. So the tests move the clock: the tool is told that today is 100 days from now. Everything
a test makes is then 100 days old, and fresh() gives a file a new date.
"""
import contextlib
import functools
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "skills", "housekeeping", "scripts"))
sys.dont_write_bytecode = True
import housekeeping as hk  # noqa: E402

NOW = time.time() + 100 * hk.DAY
WINDOWS = os.name == "nt"


class Sandbox(unittest.TestCase):
    """A small computer: a home folder, a temp folder and a folder with projects."""

    def setUp(self):
        self.top = os.path.realpath(tempfile.mkdtemp(prefix="hk-test-"))
        self.addCleanup(self.wipe)
        self.home, self.temp, self.dev = (self.folder(n) for n in ("home", "Temp", "dev"))
        self.base = os.path.join(self.home, ".housekeeping")
        env = {"HOME": self.home, "USERPROFILE": self.home, "APPDATA": os.path.join(self.home, "AppData"),
               "LOCALAPPDATA": os.path.join(self.home, "LocalAppData"),
               "GIT_CONFIG_GLOBAL": os.path.join(self.home, "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
               **dict.fromkeys(("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "CLAUDE_CONFIG_DIR",
                                "CODEX_HOME", "COPILOT_HOME"), "")}
        for patch in (mock.patch.dict(os.environ, env), mock.patch.object(tempfile, "tempdir", self.temp),
                      mock.patch.object(hk.Inspector, "temp_folders", staticmethod(lambda: [self.temp]))):
            patch.start()
            self.addCleanup(patch.stop)
        self.settings = {name: default for name, (default, _) in hk.SETTINGS.items()}
        self.settings["projects"] = [self.dev]

    def wipe(self):
        for folder, names, files in os.walk(hk.long(self.top)):
            for name in names + files:
                path = os.path.join(folder, name)
                if not hk.is_link(os.lstat(path)):
                    os.chmod(path, stat.S_IRWXU)
        shutil.rmtree(hk.long(self.top))

    # ---- making things

    def folder(self, *parts):
        path = os.path.join(self.top, *parts)
        os.makedirs(hk.long(path), exist_ok=True)
        return path

    def file(self, *parts, data=b"x"):
        path = os.path.join(self.top, *parts)
        os.makedirs(hk.long(os.path.dirname(path)), exist_ok=True)
        with open(hk.long(path), "wb") as fh:
            fh.write(data)
        return path

    @staticmethod
    def fresh(path, days=0):
        os.utime(path, (NOW - days * hk.DAY,) * 2)
        return path

    def cargo(self, *parts):
        """A build folder as Cargo makes it, in a project."""
        if len(parts) > 2:
            self.file(*parts[:-1], "Cargo.toml")
        self.file(*parts, "CACHEDIR.TAG", data=hk.CACHE_TAG + b"\n# cargo\n")
        self.file(*parts, "debug", "deps", "app.rlib", data=b"x" * 5000)
        return os.path.join(self.top, *parts)

    def modules(self, *parts, lock="package-lock.json"):
        """A project with node_modules as npm makes it."""
        self.file(*parts, "package.json", data=b'{"name": "app"}')
        if lock:
            self.file(*parts, lock)
        self.file(*parts, "node_modules", "left-pad", "package.json", data=b'{"name": "left-pad"}')
        self.file(*parts, "node_modules", "left-pad", "index.js", data=b"x" * 5000)
        self.file(*parts, "node_modules", ".package-lock.json")  # npm writes it last
        return os.path.join(self.top, *parts, "node_modules")

    @staticmethod
    def edited(path, seconds):
        """As if somebody had saved this file so many seconds after it was made."""
        os.utime(path, (time.time() + seconds,) * 2)
        return path

    def commit(self, folder, name="new.py", text="new"):
        with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
            fh.write(text)
        self.git(folder, "add", ".")
        self.git(folder, "commit", "-qm", f"add {name}")

    def clone(self, name, source="app"):
        path = os.path.join(self.dev, name)
        self.git(self.dev, "clone", "-q", os.path.join(self.dev, source), path)
        return path

    def git(self, folder, *args):
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main",
               "-c", "protocol.file.allow=always", "-c", "commit.gpgsign=false"]
        done = subprocess.run(["git", *who, "-C", folder, *args], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def repo(self, *parts):
        path = self.folder(*parts)
        self.git(path, "init", "-q")
        self.file(*parts, "main.py", data=b"print()\n")
        self.file(*parts, ".gitignore", data=b"node_modules\ntarget\ndist\n.env\n*.sqlite\n")
        self.git(path, "add", ".")
        self.git(path, "commit", "-qm", "first")
        return path

    def worktree(self, name="fix", *args):
        """A repository with an agent worktree, where everything is committed."""
        repo = os.path.join(self.dev, "app")
        if not os.path.exists(repo):
            self.repo("dev", "app")
        path = os.path.join(repo, ".claude", "worktrees", name)
        self.git(repo, "worktree", "add", "-q", *(args or ("-b", name)), path)
        return path

    def link(self, target, *parts):
        path = os.path.join(self.top, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if WINDOWS:
            subprocess.run(["cmd", "/c", "mklink", "/J", path, target], capture_output=True, check=True)
        else:
            os.symlink(target, path)
        return path

    # ---- running

    def inspector(self, now=NOW, **more):
        return hk.Inspector(self.settings, self.base, now=now, **more)

    def scan(self, **more):
        self.last = self.inspector(**more)
        return hk.look(self.last, set(hk.KINDS))

    def clean(self, now=NOW, kinds=None, hold=True):
        self.last = self.inspector(now)
        os.makedirs(self.base, exist_ok=True)
        result = hk.clean(self.last, self.base, kinds or set(hk.KINDS), hold, lambda text: None)
        self.failed = result[1]
        return result

    def cli(self, *args, code=0, stdin=None):
        out, err = io.TextIOWrapper(io.BytesIO(), "utf-8"), io.TextIOWrapper(io.BytesIO(), "utf-8")
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(sys, "stdin", io.StringIO(stdin or "")):
            got = hk.main(["--base", self.base, *args])
        for stream in (out, err):
            stream.flush()
        text = out.buffer.getvalue().decode() + err.buffer.getvalue().decode()
        self.assertEqual(got, code, text)
        return text

    def reason(self, path):
        return next((r for p, r, _ in self.last.kept if hk.key(p) == hk.key(path)), None)

    def assertGone(self, *paths):
        for path in paths:
            self.assertFalse(os.path.lexists(hk.long(path)), f"should be gone: {path}")

    def assertKept(self, *paths):
        for path in paths:
            self.assertTrue(os.path.lexists(hk.long(path)), f"should be kept: {path}")


class BuildFolders(Sandbox):
    def test_rust_builds_go_and_the_source_stays(self):
        source = self.file("dev", "app", "src", "main.rs")
        self.file("dev", "app", "Cargo.toml")
        builds = [self.cargo("dev", "app", "target"), self.cargo("dev", "app-target"),
                  self.cargo("dev", "app_target"), self.cargo("dev", "a", "b", "c", "target")]
        self.clean()
        self.assertGone(*builds)
        self.assertKept(source)

    def test_a_recent_build_stays(self):
        build = self.cargo("dev", "app", "target")
        self.fresh(os.path.join(build, "debug", "deps", "app.rlib"), days=2)
        found = self.scan()
        self.assertEqual(found["delete"], {})
        self.assertGreater(found["in_use"]["cargo"], 0)
        self.clean()
        self.assertKept(build)

    def test_a_folder_named_target_without_the_tag_stays(self):
        plain = self.file("dev", "app", "target", "notes.txt")
        wrong = self.file("dev", "b", "target", "CACHEDIR.TAG", data=b"not the signature")
        self.clean()
        self.assertKept(plain, wrong)

    def test_a_build_folder_that_is_committed_stays(self):
        repo = self.repo("dev", "app")
        build = self.cargo("dev", "app", "target")
        self.git(repo, "add", "-f", "target")
        self.git(repo, "commit", "-qm", "with build")
        self.clean()
        self.assertKept(build)
        self.assertEqual(self.reason(build), "is committed to git")

    def test_a_build_folder_with_a_repository_or_a_sign_in_it_stays(self):
        one, two = self.cargo("dev", "a", "target"), self.cargo("dev", "b", "target")
        self.folder("dev", "a", "target", "x", ".git")
        self.file("dev", "b", "target", "x", hk.SIGN)
        self.clean()
        self.assertKept(one, two)
        self.assertEqual(self.reason(one), "contains a git repository")

    def test_node_modules_goes_when_the_whole_project_is_idle(self):
        old, used = self.modules("dev", "old"), self.modules("dev", "used")
        self.fresh(self.file("dev", "used", "src", "index.js"), days=20)
        self.clean()
        self.assertGone(old)
        self.assertKept(used, os.path.join(self.dev, "old", "package.json"))

    def test_node_modules_needs_a_lockfile_and_proof(self):
        no_lock = self.modules("dev", "a", lock=None)
        by_hand = self.file("dev", "b", "node_modules", "mine.js")
        self.file("dev", "b", "package-lock.json")
        self.clean()
        self.assertKept(no_lock, by_hand)
        self.assertEqual(self.reason(no_lock), "has no lockfile to rebuild it from")
        self.assertIn("was not made by npm", self.reason(os.path.dirname(by_hand)))

    def test_node_modules_deeper_down_needs_its_own_lockfile(self):
        top = self.modules("dev", "mono")
        inner = self.modules("dev", "mono", "packages", "web", lock=None)
        self.clean()
        self.assertGone(top)
        self.assertKept(inner)

    def test_node_modules_that_somebody_edited_stays(self):
        path = self.modules("dev", "app")
        self.fresh(os.path.join(path, "left-pad", "index.js"), days=60)
        cached = self.modules("dev", "web")
        self.fresh(self.file("dev", "web", "node_modules", ".cache", "x"), days=60)
        self.clean()
        self.assertKept(path)
        self.assertIn("changed after", self.reason(path))
        self.assertGone(cached)

    def test_an_edit_right_after_the_installation(self):
        for name, file, seconds in (("a", "index.js", 20), ("b", "index.js", 1800), ("c", "package.json", 600)):
            with self.subTest(file=file, seconds=seconds):
                path = self.modules("dev", name)
                self.edited(os.path.join(path, "left-pad", file), seconds)
                self.clean()
                self.assertKept(path)
                self.assertIn("changed after", self.reason(path))

    def test_an_edit_between_two_installations(self):
        path = self.modules("dev", "app")
        self.edited(os.path.join(path, "left-pad", "index.js"), 1800)
        self.edited(os.path.join(path, ".package-lock.json"), 3000)
        self.clean()
        self.assertKept(path)

    def test_what_an_installation_writes_itself_is_no_edit(self):
        own, project = self.modules("dev", "own"), self.modules("dev", "project")
        self.file("dev", "own", "node_modules", "left-pad", "package.json", data=b'{"scripts": {"install": "make"}}')
        self.file("dev", "project", "package.json", data=b'{"scripts": {"postinstall": "patch-package"}}')
        for path in (own, project):
            self.edited(os.path.join(path, "left-pad", "index.js"), 1200)
        later = self.modules("dev", "later")
        self.edited(self.file("dev", "later", "node_modules", "left-pad", "node_modules", ".bin", "x.cmd"), 9000)
        self.clean()
        self.assertGone(own, project, later)

    def test_packages_that_were_copied_after_the_proof_are_not_edited(self):
        def file(date):
            return mock.Mock(st_mtime=date, st_nlink=1)
        edited = functools.partial(hk.Inspector.was_edited, scripts=False)
        self.assertFalse(edited(file(1000), 1000, (1000, self.dev), 900))
        self.assertTrue(edited(file(1000), 1000, (950, self.dev), 960))
        self.assertTrue(edited(file(1000), 1000, (800, self.dev), 700))

    def test_an_edit_is_seen_after_a_later_install_and_with_pnpm(self):
        npm, pnpm = self.modules("dev", "npm"), self.modules("dev", "pnpm")
        self.fresh(os.path.join(npm, "left-pad", "index.js"), days=60)
        self.fresh(os.path.join(npm, ".package-lock.json"), days=50)
        inside = ("dev", "pnpm", "node_modules", ".pnpm", "x@1", "node_modules", "x")
        self.file(*inside, "package.json")
        self.fresh(self.file(*inside, "index.js"), days=60)
        self.clean()
        for path in (npm, pnpm):
            self.assertKept(path)
            self.assertIn("changed after", self.reason(path))

    def test_a_build_beside_another_project_is_not_deleted_for_good(self):
        self.file("dev", "mono", "tools", "Cargo.toml")
        self.file("dev", "mono", "package.json")
        path = self.cargo("dev", "mono", "gone", "target")
        os.remove(os.path.join(self.dev, "mono", "gone", "Cargo.toml"))
        self.clean()
        self.assertGone(path)
        self.cli("undo")
        self.assertKept(path)

    def test_committed_node_modules_stays_when_only_a_part_of_the_repository_is_looked_at(self):
        path = self.modules("dev", "mono", "web")
        self.git(self.dev + "/mono", "init", "-q")
        self.git(self.dev + "/mono", "add", "-f", ".")
        self.git(self.dev + "/mono", "commit", "-qm", "all")
        self.settings["projects"] = [os.path.join(self.dev, "mono", "web")]
        self.clean()
        self.assertKept(path)

    def test_a_tag_of_another_program_is_not_cargo(self):
        photo = self.file("dev", "backup-target", "photos", "a.jpg")
        self.file("dev", "backup-target", "CACHEDIR.TAG", data=hk.CACHE_TAG + b"\n# made by a backup program\n")
        self.clean()
        self.assertKept(photo)

    def test_a_build_without_its_source_can_come_back(self):
        path = self.cargo("dev", "old-target")
        self.clean()
        self.assertGone(path)
        self.cli("undo")
        self.assertKept(path)

    def test_work_deep_down_or_in_an_inner_repository_counts_as_use(self):
        first, second = self.modules("dev", "one"), self.modules("dev", "two")
        self.fresh(self.file("dev", "one", *"abcdefghij", "main.js"))
        self.repo("dev", "two", "packages", "lib")
        self.fresh(os.path.join(self.dev, "two", "packages", "lib", "main.py"))
        self.clean()
        self.assertKept(first, second)

    def test_a_commit_counts_as_use(self):
        repo = self.repo("dev", "app")
        modules = self.modules("dev", "app")
        self.fresh(os.path.join(repo, ".git", "logs", "HEAD"), days=5)
        self.clean()
        self.assertKept(modules)

    @unittest.skipIf(WINDOWS, "links need special rights on Windows")
    def test_a_tag_that_is_a_link_proves_nothing(self):
        real = self.file("dev", "tag", data=hk.CACHE_TAG)
        path = self.folder("dev", "app", "target")
        os.symlink(real, os.path.join(path, "CACHEDIR.TAG"))
        self.clean()
        self.assertKept(path)

    def test_tool_caches_need_their_tag(self):
        self.file("dev", "app", ".ruff_cache", "CACHEDIR.TAG", data=hk.CACHE_TAG)
        tagged = os.path.join(self.dev, "app", ".ruff_cache")
        plain = self.file("dev", "app", ".mypy_cache", "x")
        self.clean()
        self.assertGone(tagged)
        self.assertKept(plain)

    def test_unfinished_packs_go_and_real_packs_stay(self):
        repo = self.repo("dev", "app")
        self.git(repo, "gc", "-q")
        real = os.path.join(repo, ".git", "objects", "pack")
        before = sorted(os.listdir(real))
        old = self.file("dev", "app", ".git", "objects", "pack", "tmp_pack_AbC123", data=b"x" * 5000)
        new = self.fresh(self.file("dev", "app", ".git", "objects", "pack", "tmp_pack_new"))
        self.clean()
        self.assertGone(old)
        self.assertKept(new)
        self.assertEqual(sorted(set(os.listdir(real)) - {"tmp_pack_new"}), before)
        self.git(repo, "fsck")

    def test_a_sign_protects_a_whole_project(self):
        build = self.cargo("dev", "app", "target")
        self.file("dev", "app", hk.SIGN)
        self.clean()
        self.assertKept(build)

    def test_a_sign_above_the_project_folder_protects_it(self):
        build = self.cargo("dev", "group", "app", "target")
        self.file("dev", "group", hk.SIGN)
        self.settings["projects"] = [self.dev]
        self.clean()
        self.assertKept(build)

    def test_an_interrupted_delete_is_finished(self):
        rest = self.file("dev", "app", "target" + hk.GOING, "x")
        self.clean()
        self.assertGone(os.path.dirname(rest))


class Worktrees(Sandbox):
    def test_a_finished_worktree_goes_and_its_branch_stays(self):
        path = self.worktree()
        build = self.cargo("dev", "app", ".claude", "worktrees", "fix", "target")
        self.git(path, "add", ".")
        self.git(path, "commit", "-qm", "Cargo.toml")
        self.file("dev", "app", ".claude", "worktrees", "fix", "dist", "app.js")
        self.clean()
        self.assertEqual(self.failed, [])
        self.assertGone(path)
        held = hk.LostAndFound(self.base).entries()
        self.assertEqual([e["from"] for e in held], [path])
        self.assertFalse(os.path.exists(os.path.join(held[0]["to"], "target")), build)  # deleted, not moved
        repo = os.path.join(self.dev, "app")
        self.assertIn("fix", self.git(repo, "branch"))
        self.assertNotIn("fix", self.git(repo, "worktree", "list"))

    def stays(self, path, reason):
        self.clean()
        self.assertKept(path)
        self.assertIn(reason, self.reason(path) or "no reason")

    def test_undo_brings_a_worktree_back_as_it_was(self):
        path = self.worktree()
        result = self.file("dev", "app", ".claude", "worktrees", "fix", "dist", "result.csv")
        repo = os.path.join(self.dev, "app")
        self.clean()
        self.assertGone(path)
        self.git(repo, "switch", "-q", "fix")  # git has let go of the branch
        self.git(repo, "switch", "-q", "main")
        with mock.patch.object(hk.time, "time", lambda: NOW):
            self.cli("undo")
        self.assertKept(result)
        self.assertEqual(self.git(path, "status", "--porcelain"), "")
        self.assertIn("fix", self.git(repo, "worktree", "list"))
        self.clean(NOW + hk.DAY)  # the next run does not take it again
        self.assertKept(path)

    def test_after_the_days_git_has_forgotten_it_too(self):
        path = self.worktree()
        self.clean()
        self.clean(NOW + 8 * hk.DAY)
        self.assertGone(path)
        self.assertEqual(hk.LostAndFound(self.base).entries(), [])
        self.assertFalse(os.listdir(os.path.join(self.dev, "app", ".git", "worktrees")))

    def test_a_worktree_in_use_stays_complete(self):
        path = self.worktree()
        files = [self.file("dev", "app", ".claude", "worktrees", "fix", "dist", n) for n in "abc"]
        with open(files[1], "rb"):
            self.clean()
        self.assertKept(path, *files, os.path.join(path, "main.py"), os.path.join(path, ".git"))
        self.assertEqual(self.git(path, "status", "--porcelain"), "")

    def test_what_hides_in_a_build_folder(self):
        for name, words in (("repo", "git repository"), ("sign", hk.SIGN), ("env", "only exist here")):
            path = self.worktree(name)
            inside = ("dev", "app", ".claude", "worktrees", name)
            if name == "repo":
                self.repo(*inside, "dist", "lib")
            elif name == "sign":
                self.file(*inside, "dist", hk.SIGN)
            else:  # a folder with source in it that is only called build
                self.file(*inside, "build", "make.py")
                self.git(path, "add", ".")
                self.git(path, "commit", "-qm", "build script")
                self.file(*inside, "build", ".env")
            self.clean()
            self.assertKept(path)
            self.assertIn(words, self.reason(path))

    def test_a_commit_that_was_left_behind(self):
        path = self.worktree("fix", "--detach")
        self.file("dev", "app", ".claude", "worktrees", "fix", "new.py")
        self.git(path, "add", ".")
        self.git(path, "commit", "-qm", "only here")
        self.git(path, "checkout", "-q", "--detach", "main")
        self.clean()
        self.assertKept(path)
        self.assertIn("on no branch", self.reason(path))

    def test_a_commit_that_was_left_behind_for_a_branch(self):
        path = self.worktree("fix", "--detach")
        self.file("dev", "app", ".claude", "worktrees", "fix", "new.py")
        self.git(path, "add", ".")
        self.git(path, "commit", "-qm", "only here")
        self.git(path, "checkout", "-q", "-b", "later", "main")
        self.stays(path, "on no branch")

    def test_a_commit_that_its_branch_remembers_does_not_keep_it(self):
        path = self.worktree()
        self.file("dev", "app", ".claude", "worktrees", "fix", "new.py")
        self.git(path, "add", ".")
        self.git(path, "commit", "-qm", "first try")
        self.git(path, "commit", "-q", "--amend", "-m", "second try")
        self.clean()
        self.assertIsNone(self.reason(path))
        self.assertGone(path)

    def test_a_commit_in_a_private_ref(self):
        path = self.worktree()
        tree = self.git(path, "write-tree").strip()
        commit = self.git(path, "commit-tree", tree, "-m", "note").strip()
        self.git(path, "update-ref", "refs/worktree/mine", commit)
        self.stays(path, "on no branch")

    def test_a_repository_that_was_added_as_a_link(self):
        path = self.worktree()
        self.repo("dev", "app", ".claude", "worktrees", "fix", "lib")
        self.git(path, "add", ".")
        self.git(path, "commit", "-qm", "lib")
        self.assertEqual(self.git(path, "status", "--porcelain"), "")
        self.stays(path, "another git repository")

    def test_a_copy_of_a_worktree_shares_its_record(self):
        path = self.worktree()
        copy = path + "-copy"
        shutil.copytree(path, copy)
        record = os.path.join(self.dev, "app", ".git", "worktrees", "fix", "gitdir")
        for owner in (path, copy):
            with open(record, "w", encoding="utf-8") as fh:
                fh.write(os.path.join(owner, ".git") + "\n")
            self.clean()
            self.assertKept(path, copy)
            self.assertIn("shares git's record", self.reason(path))
        self.assertEqual(self.git(path, "status", "--porcelain"), "")

    def test_a_sign_that_is_committed(self):
        path = self.worktree()
        self.file("dev", "app", ".claude", "worktrees", "fix", "notes", hk.SIGN)
        self.git(path, "add", ".")
        self.git(path, "commit", "-qm", "sign")
        self.stays(path, hk.SIGN)

    def test_a_folder_that_cannot_be_read(self):
        path = self.worktree()
        blocked = self.folder("dev", "app", ".claude", "worktrees", "fix", "blocked")
        real = hk.listing
        with mock.patch.object(hk, "listing", lambda p: None if p == blocked else real(p)):
            self.stays(path, "cannot be read")
            self.assertIn("could not read", hk.render(self.scan(), 7))

    def test_a_folder_that_is_only_called_out(self):
        path = self.worktree()
        self.file("dev", "app", ".claude", "worktrees", "fix", "out", "results.sqlite")
        self.stays(path, "only exist here: out/results.sqlite")

    def test_a_build_folder_that_is_ignored_with_a_star(self):
        path = self.worktree()
        self.file("dev", "app", ".claude", "worktrees", "fix", ".gitignore", data=b"build/*\n")
        self.git(path, "commit", "-qam", "ignore")
        self.file("dev", "app", ".claude", "worktrees", "fix", "build", "app.js")
        self.clean()
        self.assertGone(path)

    def test_unfinished_git_work(self):
        path = self.worktree()
        self.folder("dev", "app", ".git", "worktrees", "fix", "sequencer")
        self.stays(path, "unfinished git work")

    def test_a_name_that_is_not_unicode(self):
        self.assertIsNotNone(hk.git(self.repo("dev", "app"), "check-attr", "--stdin", "-z", "filter",
                                    text="caf\udce9.txt\0"))

    def test_a_worktree_inside_a_worktree(self):
        outer = self.worktree("outer")
        inner = os.path.join(outer, ".claude", "worktrees", "inner")
        self.git(outer, "worktree", "add", "-q", "-b", "inner", inner)
        found = self.scan()
        self.assertEqual(found["hold"]["worktree"]["count"], 1)
        self.clean()
        self.assertKept(outer)
        self.assertGone(inner)
        self.cli("undo")
        self.assertEqual(self.git(inner, "status", "--porcelain"), "")

    def test_new_work_before_the_second_try(self):
        path = self.worktree()
        real = hk.LostAndFound.put

        def busy_once(shelf, item, *more):
            if item.path == path and not os.path.exists(os.path.join(path, "new.py")):
                self.file("dev", "app", ".claude", "worktrees", "fix", "new.py")
                return "in use or locked: just now"
            return real(shelf, item, *more)
        with mock.patch.object(hk.LostAndFound, "put", busy_once):
            self.clean()
        self.assertKept(path)
        self.assertEqual(len(self.failed), 1)

    def test_a_commit_before_the_second_try(self):
        path, real, tries = self.worktree(), hk.LostAndFound.put, []

        def busy_once(shelf, item, *more):
            tries.append(item.path)
            if len(tries) > 1:
                return real(shelf, item, *more)
            self.commit(path)
            self.fresh(os.path.join(path, "new.py"))
            return "in use or locked: just now"
        with mock.patch.object(hk.LostAndFound, "put", busy_once):
            self.clean()
        self.assertKept(path)
        self.assertEqual(tries, [path])

    def test_files_that_git_stores_in_a_changed_form(self):
        path = self.worktree()
        self.file("dev", "app", ".claude", "worktrees", "fix", ".gitattributes", data=b"*.ipynb filter=strip\n")
        self.git(path, "add", ".")
        self.file("dev", "app", ".claude", "worktrees", "fix", "a.ipynb")
        self.git(path, "add", ".")
        self.git(path, "commit", "-qm", "notebook")
        self.clean()
        self.assertKept(path)

    def test_node_modules_that_nobody_can_name_goes_with_the_worktree(self):
        path = self.worktree()
        self.file("dev", "app", ".claude", "worktrees", "fix", "packages", "a", "node_modules", ".bin", "tsc.cmd")
        self.clean()
        self.assertIsNone(self.reason(path))
        self.assertGone(path)

    def test_a_link_to_the_node_modules_of_the_project(self):
        path = self.worktree()
        real = self.file("dev", "app", "node_modules", "left-pad", "index.js")
        self.link(os.path.dirname(os.path.dirname(real)), "dev", "app", ".claude", "worktrees", "fix", "node_modules")
        self.clean()
        self.assertIsNone(self.reason(path))
        self.assertGone(path)
        self.assertKept(real)

    def test_the_steps_of_a_rebase_do_not_keep_it(self):
        path = self.worktree()
        self.commit(path, "a.py")
        self.commit(path, "main.py", "one")
        self.commit(os.path.join(self.dev, "app"), "main.py", "two")
        with self.assertRaises(AssertionError):  # a conflict
            self.git(path, "rebase", "main")
        self.git(path, "rebase", "--abort")
        self.clean()
        self.assertIsNone(self.reason(path))
        self.assertGone(path)

    def test_an_amended_commit_that_got_a_branch_later(self):
        path = self.worktree("fix", "--detach")
        self.commit(path)
        self.git(path, "commit", "-q", "--amend", "-m", "better words")
        self.git(path, "switch", "-qc", "feature")
        self.clean()
        self.assertGone(path)

    def test_a_commit_that_was_fetched_from_a_folder(self):
        path = self.worktree("fix", "--detach")
        other = self.clone("other")
        self.commit(other)
        self.git(path, "fetch", "-q", other, "main")
        self.git(path, "checkout", "-q", "FETCH_HEAD")
        self.stays(path, "on no branch")
        fetched = os.path.join(self.dev, "app", ".git", "worktrees", "fix", "FETCH_HEAD")
        with open(fetched, encoding="utf-8") as fh:
            commit = fh.read().split()[0]
        with open(fetched, "w", encoding="utf-8") as fh:
            fh.write(f"{commit}\t\t'refs/pull/5/head' of https://example.com/me/app\n")
        self.clean()
        self.assertGone(path)

    def test_a_git_format_that_it_cannot_read(self):
        path = self.worktree()
        self.folder("dev", "app", ".git", "reftable")
        self.stays(path, "new git format")

    def test_ignored_folders_that_the_project_has_too(self):
        path = self.worktree()
        inside = ("dev", "app", ".claude", "worktrees", "fix")
        self.file(*inside, ".gitignore", data=b"certs/\n*.tsbuildinfo\nobj/\nbin/\n")
        self.file(*inside, "src", "app.csproj")
        self.git(path, "add", ".")
        self.git(path, "commit", "-qm", "ignore more")
        for place in (("dev", "app"), inside):
            self.file(*place, "certs", "own", "a.pem", data=b"key")
        for name in ("tsconfig.tsbuildinfo", "src/obj/x.dll", "src/bin/x.dll"):
            self.file(*inside, *name.split("/"))
        other = self.file(*inside, "certs", "own", "b.pem")
        self.stays(path, "only exist here: certs")
        os.remove(other)
        self.clean()
        self.assertIsNone(self.reason(path))
        self.assertGone(path)

    def test_the_project_of_a_worktree_is_gone(self):
        path = self.worktree()
        os.rename(os.path.join(self.dev, "app", ".git"), os.path.join(self.dev, "app", "git"))
        self.stays(path, "no longer there")

    def test_a_worktree_that_is_left_out_keeps_its_node_modules(self):
        path = self.worktree()
        modules = self.modules("dev", "app", ".claude", "worktrees", "fix")
        self.git(path, "add", ".")
        self.git(path, "commit", "-qm", "package")
        self.fresh(os.path.join(path, "main.py"), days=10)
        self.git(path, "add", ".")
        self.clean(kinds=set(hk.KINDS) - {"worktree"})
        self.assertKept(modules)
        self.clean()
        self.assertGone(path)

    def test_changed_file(self):
        path = self.worktree()
        self.file("dev", "app", ".claude", "worktrees", "fix", "main.py", data=b"new work")
        self.stays(path, "not committed")

    def test_new_file(self):
        path = self.worktree()
        self.file("dev", "app", ".claude", "worktrees", "fix", "idea.md")
        self.stays(path, "not committed")

    def test_ignored_file_that_exists_only_here(self):
        path = self.worktree()
        self.file("dev", "app", ".claude", "worktrees", "fix", "data.sqlite")
        self.stays(path, "only exist here: data.sqlite")

    def test_env_file_that_was_changed_here(self):
        path = self.worktree()
        self.file("dev", "app", ".env", data=b"KEY=1")
        self.file("dev", "app", ".claude", "worktrees", "fix", ".env", data=b"KEY=2")
        self.stays(path, "only exist here: .env")

    def test_env_file_that_is_a_copy_does_not_keep_it(self):
        path = self.worktree()
        self.file("dev", "app", ".env", data=b"KEY=1")
        self.file("dev", "app", ".claude", "worktrees", "fix", ".env", data=b"KEY=1")
        self.clean()
        self.assertIsNone(self.reason(path))
        self.assertEqual(self.failed, [])
        self.assertGone(path)

    def test_commit_on_no_branch(self):
        path = self.worktree("loose", "--detach")
        self.file("dev", "app", ".claude", "worktrees", "loose", "main.py", data=b"new work")
        self.git(path, "commit", "-qam", "on no branch")
        self.stays(path, "on no branch")

    def test_detached_on_a_branch_commit_goes(self):
        path = self.worktree("loose", "--detach")
        self.clean()
        self.assertGone(path)

    def test_locked(self):
        path = self.worktree()
        self.git(os.path.join(self.dev, "app"), "worktree", "lock", path)
        self.stays(path, "locked")

    def test_changes_git_was_told_to_ignore(self):
        path = self.worktree()
        self.git(path, "update-index", "--skip-worktree", "main.py")
        self.file("dev", "app", ".claude", "worktrees", "fix", "main.py", data=b"hidden work")
        self.stays(path, "told to ignore changes: main.py")

    def test_recent(self):
        path = self.worktree()
        self.fresh(os.path.join(path, "main.py"), days=6)
        self.clean()
        self.assertKept(path)

    def test_a_worktree_that_no_agent_made(self):
        repo = self.repo("dev", "app")
        path = os.path.join(self.dev, "app-by-hand")
        self.git(repo, "worktree", "add", "-q", "-b", "mine", path)
        build = self.cargo("dev", "app-by-hand", "target")
        self.clean()
        self.assertKept(path)
        self.assertGone(build)

    def test_worktrees_in_the_agents_own_folder(self):
        repo = self.repo("dev", "app")
        path = os.path.join(self.home, ".codex", "worktrees", "1a2b", "app")
        self.git(repo, "worktree", "add", "-q", "--detach", path)
        secret = self.file("home", ".codex", "auth.json")
        self.clean()
        self.assertGone(path)
        self.assertKept(secret, os.path.join(self.home, ".codex", "worktrees"))


class TempFolder(Sandbox):
    """Session folders on every system, everything old on Windows."""

    def session(self, name="s1", agent="claude"):
        return os.path.dirname(self.file("Temp", agent, "project", name, "scratch.txt", data=b"x" * 3000))

    def test_old_sessions_wait_in_the_lost_and_found(self):
        path = self.session()
        self.clean()
        self.assertGone(path)
        self.assertEqual([e["from"] for e in hk.LostAndFound(self.base).entries()], [path])

    def test_recent_session_stays(self):
        path = self.session()
        self.fresh(os.path.join(path, "scratch.txt"), days=6)
        self.clean()
        self.assertKept(path)

    def test_session_with_a_repository_stays_but_its_build_goes(self):
        path = self.session()
        self.repo("Temp", "claude", "project", "s1", "clone")
        build = self.cargo("Temp", "claude", "project", "s1", "clone", "sub", "target")
        self.clean()
        self.assertKept(path)
        self.assertEqual(self.reason(path), "contains a git repository")
        self.assertGone(build)

    def test_build_folders_of_a_session_in_use(self):
        path = self.session()
        self.fresh(os.path.join(path, "scratch.txt"))
        build = self.cargo("Temp", "claude", "project", "s1", "try", "target")
        self.clean()
        self.assertGone(build)
        self.assertKept(path)

    @unittest.skipUnless(WINDOWS, "only Windows never empties its temp folder")
    def test_everything_old_goes_on_windows(self):
        old = [self.file("Temp", "a.tmp"), os.path.dirname(self.file("Temp", "b", "c.txt"))]
        new = self.fresh(self.file("Temp", "new.tmp"), days=6)
        dump = self.file("Temp", "wsl-crashes", "one.dmp")
        self.clean()
        self.assertGone(*old, dump)
        self.assertKept(new)

    @unittest.skipIf(WINDOWS, "on Windows everything old goes")
    def test_other_things_stay_on_mac_and_linux(self):
        other = self.file("Temp", "something", "data.txt")
        build = self.cargo("Temp", "try", "target")
        self.clean()
        self.assertKept(other)
        self.assertGone(build)

    @unittest.skipIf(WINDOWS, "no sockets in folders on Windows")
    def test_a_socket_keeps_a_session(self):
        path = self.session()
        here = os.getcwd()
        with socket.socket(socket.AF_UNIX) as sock:
            os.chdir(path)  # a socket path must be short
            sock.bind("s")
            os.chdir(here)
            self.clean()
        self.assertKept(path)
        self.assertIn("socket", self.reason(path))

    def test_strange_names(self):
        names = ["a&b %PATH% $(x) عربي", "-rf", "'quote'"]
        paths = [self.session(name) for name in names]
        deep = self.session("deep")
        self.file("Temp", "claude", "project", "deep", *["d" * 60] * 6, "f.txt")
        self.clean()
        self.assertEqual(self.failed, [])
        self.assertGone(*paths, deep)
        back, stuck = hk.LostAndFound(self.base).undo()
        self.assertEqual((len(back), stuck), (4, []))
        self.assertKept(*paths, deep)

    def test_a_folder_with_an_open_file_stays_complete(self):
        path, build = self.session(), self.cargo("dev", "app", "target")
        with open(os.path.join(path, "scratch.txt"), "rb"), open(os.path.join(build, "CACHEDIR.TAG"), "rb"):
            self.clean()
        self.assertKept(os.path.join(path, "scratch.txt"), os.path.join(build, "debug", "deps", "app.rlib"))
        if WINDOWS:
            self.assertEqual(len(self.failed), 2)
        else:
            self.assertEqual({self.reason(path), self.reason(build)}, {"is in use by a running program"})
        self.clean()
        self.assertGone(path, build)


class AgentFolders(Sandbox):
    """What agents keep outside of projects."""

    def cache(self, *parts):
        return ("home", *(("LocalAppData",) if WINDOWS else ("Library", "Caches") if hk.MAC else (".cache",)), *parts)

    def test_old_logs_go_and_everything_around_them_stays(self):
        old = [self.file("home", ".claude", "debug", "a.txt"), self.file("home", ".copilot", "logs", "a.log"),
               self.file("home", ".local", "share", "opencode", "tool-output", "tool_1"),
               self.file(*self.cache("claude-cli-nodejs", "my-app", "mcp-logs-x", "1.jsonl"))]
        new = self.fresh(self.file("home", ".claude", "debug", "new.txt"), days=6)
        stay = [self.file("home", ".claude", "projects", "p", "chat.jsonl"), self.file("home", ".claude", "CLAUDE.md"),
                self.file("home", ".codex", "sessions", "2020", "a.jsonl"), self.file("home", ".codex", "a.sqlite"),
                self.file("home", ".gemini", "tmp", "p", "chats", "a.json"),
                self.file("home", ".local", "share", "opencode", "opencode.db")]
        self.clean()
        for path in old:
            self.assertGone(path)
        for path in (new, *stay):
            self.assertKept(path)
        self.cli("undo")
        for path in old:
            self.assertKept(path)

    def test_failed_codex_installs_go_and_the_installed_one_stays(self):
        folder = ("home", ".cache", "codex-runtimes")
        failed = os.path.dirname(self.file(*folder, "codex-runtime-install-ab12", "node.tar.xz"))
        now = self.fresh(self.file(*folder, "codex-runtime-install-cd34", "node.tar.xz"))
        installed = self.file(*folder, "codex-primary-runtime", "node")
        self.clean()
        self.assertGone(failed)
        self.assertKept(now, installed)

    def test_an_agent_that_lives_elsewhere(self):
        logs = self.file("elsewhere", "debug", "a.txt")
        chat = self.file("elsewhere", "projects", "a.jsonl")
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": os.path.join(self.top, "elsewhere")}):
            self.clean()
        self.assertGone(logs)
        self.assertKept(chat)

    def test_huge_files_and_big_places_are_only_reported(self):
        output = self.file("Temp", "claude", "project", "s1", "tasks", "b1.output")
        chat = self.file("home", ".codex", "sessions", "a.jsonl", data=b"x" * 9000)
        self.fresh(output)
        self.file("Temp", "claude", "project", "s2", "b2.output")  # goes as a session, so not listed twice
        with mock.patch.object(hk, "RUNAWAY", 1), mock.patch.object(hk, "MB", 1), \
                mock.patch.object(hk, "weight", lambda st: st.st_size):
            found = self.scan()
        self.assertEqual({r["path"]: r["may_be_growing"] for r in found["runaways"]}, {output: True, chat: False})
        self.assertEqual([p["name"] for p in found["your_call"]], ["Codex chats"])
        self.assertIn("MAY STILL BE GROWING", hk.render(found, 7))
        self.clean()
        self.assertKept(output)
        self.assertKept(chat)

    def test_every_place_has_a_known_name(self):
        for patterns in (hk.AGENT_HOMES, hk.WORKTREE_HOMES, hk.LOG_FOLDERS, hk.RUNAWAY_FOLDERS,
                         *(where for _, _, where in hk.PLACES)):
            hk.places_like(patterns)  # a wrong name raises KeyError


class Safety(Sandbox):
    def test_links_are_not_followed(self):
        outside = self.cargo("outside", "target")
        treasure = self.file("outside", "treasure.txt")
        self.link(os.path.join(self.top, "outside"), "dev", "link")
        self.link(os.path.join(self.top, "outside"), "Temp", "claude", "project", "s")
        self.cargo("dev", "app", "target")
        self.link(os.path.join(self.top, "outside"), "dev", "app", "target", "link")
        self.clean()
        self.assertGone(os.path.join(self.dev, "app", "target"))
        self.assertKept(outside, treasure)

    def test_refusal_stands_on_its_own(self):
        """The searches never offer these, so ask the last check directly."""
        self.cargo("outside", "target")
        self.link(os.path.join(self.top, "outside"), "dev", "link")
        self.file("home", ".claude", "projects", "x.jsonl")
        self.file("dev", "repo", ".git", "HEAD")
        inside = self.file("dev", "repo", "notes", "a.txt")
        inspector = self.inspector()
        for path, words in (
                (os.path.join(self.dev, "link", "target"), "link"), (os.path.join(self.dev, "link"), "link"),
                (os.path.join(self.top, "outside", "target"), "outside"), (self.dev, "outside"),
                (os.path.join(self.home, ".claude", "projects"), "protected"), (inside, "git repository")):
            root = self.home if within_home(path, self.home) else self.dev
            self.assertIn(words, inspector.refusal(path, root, False) or "may go", path)
        self.assertIn("main folder", inspector.refusal(self.dev, self.top, True))
        self.assertIsNone(inspector.refusal(self.file("dev", "plain.txt"), self.dev, False))

    def test_protected_folders(self):
        build = self.cargo("dev", "secret", "target")
        logs = self.file("home", ".claude", "debug", "a.txt")
        self.settings["protect"] = [os.path.join(self.dev, "secret"), os.path.dirname(logs)]
        self.clean()
        self.assertKept(build, logs)

    def test_a_sign_above_everything_counts(self):
        build = self.cargo("dev", "clients", "acme", "target")
        logs = self.file("home", ".claude", "debug", "a.txt")
        self.file("dev", "clients", hk.SIGN)
        self.file("home", ".claude", hk.SIGN)
        self.settings["projects"] = [os.path.join(self.dev, "clients", "acme")]
        self.clean()
        self.assertKept(build, logs)

    def test_a_protected_folder_that_does_not_exist_stops_the_run(self):
        self.settings["protect"] = [os.path.join(self.dev, "secrett")]
        with self.assertRaises(hk.Stop):
            self.inspector()

    def test_a_full_disk_does_not_stop_the_clean(self):
        build = self.cargo("dev", "app", "target")
        full = OSError(28, "No space left on device")
        with mock.patch.object(hk.os, "makedirs", side_effect=full), mock.patch.object(hk.Log, "write", hk.Log.write):
            hk.clean(self.inspector(), self.base, set(hk.KINDS), True, lambda text: None)
        self.assertGone(build)

    def test_unreadable_folder_stays(self):
        path = os.path.dirname(self.file("Temp", "claude", "project", "s1", "x"))
        blocked = self.folder("Temp", "claude", "project", "s1", "blocked")
        real = hk.listing
        with mock.patch.object(hk, "listing", lambda p: None if p == blocked else real(p)):
            self.clean()
        self.assertKept(path)
        self.assertIn("cannot be read", self.reason(path))

    def test_read_only_things_can_go(self):
        build = self.cargo("dev", "app", "target")
        os.chmod(os.path.join(build, "debug", "deps", "app.rlib"), stat.S_IREAD)
        if not WINDOWS:
            os.chmod(os.path.join(build, "debug", "deps"), 0o555)
        self.clean()
        self.assertGone(build)

    def test_scan_changes_nothing(self):
        self.worktree()
        self.cargo("dev", "app", "target")
        self.modules("dev", "web")
        self.file("Temp", "claude", "project", "s1", "x")

        def everything():
            return {os.path.join(d, n): os.lstat(os.path.join(d, n)).st_mtime_ns
                    for d, names, files in os.walk(self.top) for n in names + files}
        for name in ("gitdir", "index"):  # git likes to renew the date of these
            path = os.path.join(self.dev, "app", ".git", "worktrees", "fix", name)
            os.utime(path, (time.time() - 3 * hk.DAY,) * 2)
        before = everything()
        found = self.scan()
        self.assertEqual(set(found["delete"]), {"cargo", "modules"})
        self.assertEqual(set(found["hold"]), {"session", "worktree"})
        hk.render(found, 7)
        self.assertEqual(everything(), before)

    def test_scan_and_clean_agree(self):
        self.worktree()
        self.cargo("dev", "app", "target")
        self.modules("dev", "web")
        self.file("Temp", "claude", "project", "s1", "x")
        found = self.scan()
        done = self.clean()[0]
        promised = {k: [g["count"], g["bytes"]] for part in ("delete", "hold") for k, g in found[part].items()}
        self.assertEqual(done, promised)
        self.assertEqual(self.scan()["delete"], {})

    def test_time_limit(self):
        self.cargo("dev", "app", "target")
        found = self.scan(seconds=0)
        self.assertIn("your projects", found["not_finished"])
        self.assertIn("Time ran out", hk.render(found, 7))


def within_home(path, home):
    return hk.within(path, home)


class LostAndFound(Sandbox):
    def setUp(self):
        super().setUp()
        self.path = os.path.dirname(self.file("Temp", "claude", "project", "s1", "x", data=b"work"))

    def test_undo(self):
        self.clean()
        self.assertGone(self.path)
        self.assertIn("Put back 1", self.cli("undo"))
        with open(os.path.join(self.path, "x"), "rb") as fh:
            self.assertEqual(fh.read(), b"work")
        self.assertIn("empty", self.cli("undo"))

    def test_undo_takes_only_the_last_run(self):
        self.clean()
        second = os.path.dirname(self.file("Temp", "claude", "project", "s2", "x"))
        self.clean(NOW + 60)
        self.cli("undo")
        self.assertKept(second)
        self.assertGone(self.path)
        self.cli("undo")
        self.assertKept(self.path)

    def test_undo_does_not_overwrite(self):
        self.clean()
        self.file("Temp", "claude", "project", "s1", "new")
        self.assertIn("there is a new", self.cli("undo"))
        self.assertGone(os.path.join(self.path, "x"))
        self.assertEqual(len(hk.LostAndFound(self.base).entries()), 1)

    def test_things_are_gone_after_the_days(self):
        self.clean()
        held = hk.LostAndFound(self.base).entries()[0]["to"]
        self.clean(NOW + 6 * hk.DAY)
        self.assertKept(held)
        self.clean(NOW + 7 * hk.DAY)
        self.assertGone(held, os.path.dirname(held))

    def test_empty(self):
        self.clean()
        self.assertIn("1 thing in", self.cli("held"))
        self.assertIn("Freed", self.cli("held", "--empty"))
        self.assertIn("0 things", self.cli("held"))

    def test_no_hold(self):
        self.clean(hold=False)
        self.assertGone(self.path)
        self.assertEqual(hk.LostAndFound(self.base).entries(), [])

    def test_a_cut_off_journal_line_is_skipped(self):
        self.clean()
        with open(os.path.join(self.base, "held.jsonl"), "a") as fh:
            fh.write('{"run": "2026')
        self.cli("undo")
        self.assertKept(self.path)

    def test_other_disk_uses_a_folder_beside_it(self):
        real = os.stat

        def other_disk(path, *args, **kwargs):
            result = real(path, *args, **kwargs)
            if str(path).endswith("held"):
                return mock.Mock(st_dev=-1, st_mode=result.st_mode)
            return result
        with mock.patch.object(hk.os, "stat", other_disk):
            self.clean()
        entry = hk.LostAndFound(self.base).entries()[0]
        self.assertTrue(entry["to"].startswith(os.path.join(self.temp, hk.HELD)), entry["to"])
        self.clean(NOW + 60)  # the next run leaves it alone
        self.assertEqual(len(hk.LostAndFound(self.base).entries()), 1)
        self.cli("undo")
        self.assertKept(self.path)

    def on_other_disk(self):
        real = os.stat
        return mock.patch.object(hk.os, "stat", lambda path, *a, **k: mock.Mock(st_dev=-1, st_mode=stat.S_IFDIR)
                                 if str(path) == os.path.join(self.base, "held") else real(path, *a, **k))

    def test_other_disk_with_projects(self):
        path = self.worktree()
        repo = os.path.join(self.dev, "app")
        build = self.cargo("dev", "app", "old-target")
        os.remove(os.path.join(repo, "Cargo.toml"))
        self.settings["projects"] = [repo]
        with self.on_other_disk():
            for day in (0, 1, 5):
                self.clean(NOW + day * hk.DAY)
                self.assertEqual({e["from"] for e in hk.LostAndFound(self.base).here()}, {self.path, path, build})
                self.assertNotIn(hk.HELD, self.git(repo, "status", "--porcelain", "--ignored"))
            self.cli("undo")
            self.assertKept(path, build)
            self.assertEqual(self.git(path, "status", "--porcelain"), "")
            self.assertEqual([n for n in os.listdir(self.dev) if n.startswith(hk.HELD)], [])
            self.clean(NOW + 30 * hk.DAY)
            self.assertGone(path, build)
            self.clean(NOW + 38 * hk.DAY)
        self.assertEqual(hk.LostAndFound(self.base).entries(), [])
        self.assertEqual([n for n in os.listdir(self.dev) if n.startswith(hk.HELD)], [])

    def test_undo_of_a_worktree_is_all_or_nothing(self):
        path, real = self.worktree(), os.rename
        self.clean()

        def blocked(steps, old, new):
            steps.append(new)
            if new.endswith("worktrees" + os.sep + "fix") and len(steps) == number:
                raise PermissionError(13, "Access is denied")
            real(old, new)
        for number in (1, 2):  # noqa: B007  git's record goes back first, then the folder
            with mock.patch.object(hk.os, "rename", functools.partial(blocked, [])):
                self.assertIn(f"Not put back: {path}", self.cli("undo"))
            self.assertGone(path)
            self.assertEqual(len([e for e in hk.LostAndFound(self.base).here() if e["from"] == path]), 1)
        self.cli("undo")
        self.assertEqual(self.git(path, "status", "--porcelain"), "")

    @unittest.skipIf(hk.MAC, "macOS does not run a copy of a system program")
    def test_a_running_program(self):
        programs = [os.path.join(self.path, "wait.exe"),
                    os.path.join(self.cargo("dev", "app", "target"), "debug", "app.exe"),
                    os.path.join(self.folder("Temp", "claude", "project", "s2"), "read-only.exe")]
        if WINDOWS:
            programs.append(os.path.join(self.temp, "alone.exe"))
        for program in programs:
            shutil.copy(shutil.which("ping" if WINDOWS else "bash"), program)
        os.chmod(programs[2], stat.S_IREAD | stat.S_IEXEC)
        running = [subprocess.Popen([p, *(("-n", "60", "127.0.0.1") if WINDOWS else ("-c", "read x"))],
                                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, cwd=self.top) for p in programs]
        try:
            self.clean()
            self.assertKept(*programs, os.path.join(self.dev, "app", "target", "debug", "deps", "app.rlib"))
            self.assertFalse(os.access(programs[2], os.W_OK) and WINDOWS)  # still read-only
        finally:
            for process in running:
                process.kill()
                process.communicate()

    def test_what_cannot_go_back_does_not_block_older_runs(self):
        self.clean()
        second = os.path.dirname(self.file("Temp", "claude", "project", "s2", "x"))
        self.clean(NOW + 60)
        self.file("Temp", "claude", "project", "s2", "new")
        text = self.cli("undo")
        self.assertIn("Put back 1", text)
        self.assertIn(f"Not put back: {second}", text)
        self.assertKept(self.path)

    def test_what_was_in_a_folder_waits_for_the_folder(self):
        copy = os.path.dirname(self.file("dev", "copy", "main.py"))
        inner = self.cargo("dev", "copy", "old", "target")
        os.remove(os.path.join(copy, "old", "Cargo.toml"))
        self.clean()
        self.assertGone(inner)
        with mock.patch.object(hk.time, "time", lambda: NOW + 1):
            self.cli("hold", copy, "--even-unsaved")
        real = os.rename

        def locked(old, new):
            if new == hk.long(copy):
                raise PermissionError(13, "Access is denied")
            real(old, new)
        with mock.patch.object(hk.os, "rename", locked):
            self.assertIn("has to go back first", self.cli("undo"))
        self.assertGone(copy)
        self.cli("undo")
        self.cli("undo")
        self.assertKept(copy, inner)

    def test_the_branch_was_checked_out_again(self):
        path, repo = self.worktree(), os.path.join(self.dev, "app")
        self.clean()
        self.git(repo, "switch", "-q", "fix")
        self.assertIn("checked out somewhere else", self.cli("undo"))
        self.git(repo, "switch", "-q", "main")
        self.cli("undo")
        self.assertKept(path)

    def test_git_uses_the_name_of_a_worktree_again(self):
        path, repo = self.worktree(), os.path.join(self.dev, "app")
        self.clean()
        self.git(repo, "worktree", "add", "-q", "-b", "other", os.path.join(self.dev, "z", "fix"))
        self.assertIn(os.path.join(".git", "worktrees", "fix"), self.cli("undo"))
        self.assertGone(path)

    def test_a_record_that_could_not_be_deleted_is_not_forgotten(self):
        self.worktree()
        self.clean()
        real = hk.remove
        with mock.patch.object(hk, "remove", lambda p: "locked" if p.endswith("record") else real(p)):
            self.assertIn("git-record (locked)", self.cli("held", "--empty", code=1))
        self.assertIn("1 thing in", self.cli("held"))
        self.assertIn("partly deleted", self.cli("undo"))
        self.cli("held", "--empty")
        self.assertEqual(os.listdir(os.path.join(self.base, "held")), [])

    def test_a_move_that_fails_leaves_nothing_behind(self):
        with mock.patch.object(hk.LostAndFound, "move", side_effect=PermissionError(13, "Access is denied")):
            self.clean()
        self.assertKept(self.path)
        self.assertEqual(os.listdir(os.path.join(self.base, "held")), [])

    def test_a_lost_and_found_that_was_deleted_is_forgotten(self):
        with self.on_other_disk():
            self.clean()
        self.assertEqual(len(hk.LostAndFound(self.base).here()), 1)
        self.file("Temp", "something.txt")
        shutil.rmtree(next(os.path.join(self.temp, n) for n in os.listdir(self.temp) if n.startswith(hk.HELD)))
        self.assertEqual(hk.LostAndFound(self.base).entries(), [])

    def test_everything_that_is_held_can_be_seen(self):
        for number in range(25):
            self.file("Temp", "claude", "project", f"t{number}", "x")
        self.clean()
        self.assertIn("and 6 smaller ones", self.cli("held"))
        self.assertEqual(self.cli("held", "--all").count("days left"), 26)

    def test_a_delete_that_stops_half_way_is_tried_again(self):
        self.clean()
        with mock.patch.object(hk.shutil, "rmtree", lambda *a, **k: None):
            self.assertIn("Could not delete", self.cli("held", "--empty", code=1))
            self.assertIn("could not empty", self.cli("uninstall", "--yes", code=2))
        self.assertIn("1 thing in", self.cli("held"))
        self.cli("held", "--empty")
        self.assertEqual(os.listdir(os.path.join(self.base, "held")), [])

    def test_a_build_that_is_half_deleted_is_reported(self):
        self.cargo("dev", "app", "target")
        with mock.patch.object(hk.shutil, "rmtree", lambda *a, **k: None):
            self.clean()
        self.assertEqual(len(self.failed), 1)
        self.assertIn("partly", self.failed[0][1])

    def test_a_second_try_is_one_thing(self):
        real, tries = os.rename, []

        def busy_once(old, new):
            tries.append(old)
            if len(tries) == 1:
                raise PermissionError(13, "Access is denied")
            real(old, new)
        with mock.patch.object(hk.os, "rename", busy_once):
            self.clean()
        self.assertEqual((self.failed, len(hk.LostAndFound(self.base).entries())), ([], 1))

    def test_a_full_disk_does_not_stop_undo(self):
        self.clean()
        with mock.patch.object(hk.os, "replace", side_effect=OSError(28, "No space left on device")):
            self.assertIn("Put back 1", self.cli("undo"))
        self.assertIn("empty", self.cli("undo"))

    def test_the_report_and_the_log_name_what_goes_for_good(self):
        self.clean()
        self.last = self.inspector(NOW + 8 * hk.DAY)
        self.assertIn("deletes for good what has waited 7 days", hk.render(hk.look(self.last, set(hk.KINDS)), 7))
        log = self.clean(NOW + 8 * hk.DAY)[4]
        with open(log, encoding="utf-8") as fh:
            self.assertRegex(fh.read(), "EXPIRED .*s1")

    def test_an_interrupted_delete_is_not_forgotten(self):
        self.clean()
        entry = hk.LostAndFound(self.base).entries()[0]
        os.rename(entry["to"], entry["to"] + hk.GOING)
        self.assertIn("1 thing in", self.cli("held"))
        self.assertIn("partly deleted", self.cli("undo"))
        self.cli("held", "--empty")
        self.assertGone(entry["to"] + hk.GOING)

    def test_a_disk_that_is_not_there_is_remembered(self):
        shelf = hk.LostAndFound(self.base)
        self.clean()
        gone = {"run": "0", "from": self.path, "to": os.path.join(self.top, "usb", hk.HELD, "0", "x"), "size": 1,
                "kind": "temp", "when": 0}
        with open(shelf.journal, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(gone) + "\nnull\n{\"run\"")
        self.cli("undo")
        self.assertEqual([e["to"] for e in shelf.entries()], [gone["to"]])
        self.assertEqual(shelf.here(), [])
        self.assertIsNone(shelf.put(hk.Item("temp", self.path, self.temp), "1", 1, NOW))
        self.assertEqual(len(shelf.here()), 1)  # the cut-off line did not swallow it


class PickedByHand(Sandbox):
    def test_copies_are_found_and_can_be_moved(self):
        first = self.repo("dev", "app")
        self.git(first, "remote", "add", "origin", "https://user:secret@example.com/me/app.git")
        second, third = (os.path.join(self.dev, n) for n in ("app-try1", "app-try2"))
        self.git(self.dev, "clone", "-q", first, second)
        self.git(self.dev, "clone", "-q", second, third)
        found = self.scan()
        self.assertEqual([(c["name"], len(c["folders"])) for c in found["copies"]], [("app", 3)])
        self.assertNotIn("secret", json.dumps(found) + hk.render(found, 7))
        self.cli("hold", second, third)  # `app` has everything that is in them
        self.assertGone(second, third)
        self.cli("undo")
        self.assertKept(second, third)

    def test_unsaved_work_is_not_moved(self):
        first = self.repo("dev", "app")
        copy = os.path.join(self.dev, "copy")
        self.git(self.dev, "clone", "-q", first, copy)
        self.file("dev", "copy", "new.txt")
        self.assertIn("not committed", self.cli("hold", copy, code=2))
        self.git(copy, "add", ".")
        self.git(copy, "commit", "-qm", "new")
        self.assertIn("nowhere else", self.cli("hold", copy, code=2))
        self.assertKept(copy)
        self.cli("hold", copy, "--even-unsaved")
        self.assertGone(copy)

    def lost(self, *folders):
        """What `hold` says would be lost. Nothing moves."""
        text = self.cli("hold", *folders, code=2)
        self.assertIn("Nothing was moved", text)
        self.assertKept(*folders)
        return text

    def test_commits_that_only_a_tag_or_a_log_knows(self):
        self.repo("dev", "app")
        tagged, logged = self.clone("tagged"), self.clone("logged")
        for path in (tagged, logged):
            self.git(path, "checkout", "-q", "--detach")
            self.commit(path, f"{os.path.basename(path)}.py")
        self.git(tagged, "tag", "keep-this")
        for path in (tagged, logged):
            self.git(path, "checkout", "-q", "main")
            self.assertRegex(self.lost(path), r"a commit that is saved nowhere else: \w+ add " + os.path.basename(path))
        text = self.cli("hold", logged, "--even-unsaved")
        self.assertIn("add logged.py", text)
        self.assertIn("after 7 days deletes it for good", text)

    def test_the_folder_it_was_cloned_from_is_gone(self):
        first = self.repo("dev", "app")
        copy = self.clone("copy")
        self.assertIn("nowhere else", self.lost(first, copy))
        self.cli("hold", first, "--even-unsaved")
        self.assertIn("nowhere else", self.lost(copy))
        self.cli("undo")
        self.git(copy, "remote", "set-url", "origin", "../app")  # a path, too
        self.git(copy, "commit", "-q", "--allow-empty", "-m", "more")
        self.git(copy, "push", "-q", "origin", "main:feature")
        self.cli("hold", copy)
        self.assertGone(copy)

    def test_a_copy_does_not_count_as_its_own_origin(self):
        self.repo("dev", "app")
        copy = self.clone("copy")
        self.commit(copy)
        self.link(copy, "elsewhere", "link")
        self.git(copy, "remote", "set-url", "origin", os.path.join(self.top, "elsewhere", "link"))
        self.git(copy, "fetch", "-q")
        self.assertIn("saved nowhere else", self.lost(copy))

    def test_what_another_copy_has_is_saved(self):
        first = self.repo("dev", "app")
        self.git(first, "tag", "v1")
        self.commit(first)
        one, two = self.clone("one"), self.clone("two")
        self.file("dev", "one", ".env", data=b"KEY=1")
        for path in (first, one, two):
            if path != first:
                self.git(path, "remote", "remove", "origin")
            self.git(path, "remote", "add", "origin", "https://example.com/me/app.git")
        self.assertIn("only exist here: .env", self.lost(one))
        self.file("dev", "app", ".env", data=b"KEY=1")
        self.cli("hold", one)
        self.assertGone(one)
        self.commit(two, "more.py")
        self.assertIn("a commit that is saved nowhere else", self.lost(two))
        self.git(two, "update-ref", "refs/remotes/origin/main", "HEAD")  # as after a push
        self.git(two, "commit", "-q", "--amend", "-m", "again")
        self.git(two, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.cli("hold", two)
        self.assertGone(two)

    def test_everything_that_would_be_lost_is_named(self):
        self.repo("dev", "app")
        one, two = self.clone("one"), self.clone("two")
        self.file("dev", "one", ".env")
        self.file("dev", "one", "work.sqlite")
        self.commit(two)
        self.file("dev", "two", "idea.md")
        self.git(two, "stash", "-qu")
        text = self.lost(one, two)
        for words in (".env, work.sqlite", "add new.py", "stashed changes"):
            self.assertIn(words, text)

    def test_a_copy_with_worktrees_of_its_own(self):
        self.repo("dev", "app")
        copy = self.clone("copy")
        inner = os.path.join(copy, ".claude", "worktrees", "w")
        self.git(copy, "worktree", "add", "-q", "-b", "w", inner)
        self.cli("hold", copy)
        self.assertGone(copy)
        self.cli("undo")
        self.assertEqual(self.git(inner, "status", "--porcelain"), "")
        self.commit(inner)
        self.assertIn("add new.py", self.lost(copy))

    def test_a_worktree_of_another_repository_inside(self):
        repo, path = self.repo("dev", "app"), os.path.join(self.dev, "wt")
        self.git(repo, "worktree", "add", "-q", "-b", "a", path)
        self.git(repo, "worktree", "add", "-q", "-b", "b", os.path.join(path, "node_modules", "v"))
        self.assertIn("worktree of another repository", self.cli("hold", path, "--even-unsaved", code=2))
        self.assertKept(path)

    def test_a_folder_that_the_settings_name(self):
        self.repo("dev", "app")
        copy = self.clone("copy")
        self.file("home", ".housekeeping", "settings.ini", data=f"[housekeeping]\nprojects =\n{copy}\n".encode())
        self.assertIn("under `projects`", self.cli("hold", copy, code=2))
        self.assertKept(copy)

    def test_work_that_is_easy_to_miss(self):
        first = self.repo("dev", "app")

        def copy(name):
            self.git(self.dev, "clone", "-q", first, os.path.join(self.dev, name))
            return os.path.join(self.dev, name)
        loose = copy("loose")
        self.git(loose, "checkout", "-q", "--detach")
        self.git(loose, "commit", "-q", "--allow-empty", "-m", "on no branch")
        self.git(loose, "checkout", "-q", "--detach")
        env = copy("env")
        self.file("dev", "env", ".env", data=b"KEY=2")
        around = os.path.dirname(copy(os.path.join("around", "inner")))
        self.file("dev", "around", "inner", "new.py")
        signed = copy("signed")
        self.file("dev", "signed", "data", hk.SIGN)
        plain = os.path.dirname(self.file("dev", "plain", "notes.txt"))
        nested = copy("nested")
        self.git(nested, "worktree", "add", "-q", "-b", "w", os.path.join(nested, "node_modules", "w"))
        self.file("dev", "nested", "node_modules", "w", "new.py")
        for path, words in ((loose, "nowhere else"), (env, "only exist here: .env"), (signed, hk.SIGN),
                            (around, "not a git repository"), (plain, "not a git repository"),
                            (nested, "not committed")):
            self.assertIn(words, self.cli("hold", path, code=2))
            self.assertKept(path)
        self.assertIn(hk.SIGN, self.cli("hold", signed, "--even-unsaved", code=2))
        self.cli("hold", around, os.path.join(around, "inner"), "--even-unsaved")
        self.assertGone(around)
        self.cli("undo")
        self.assertKept(os.path.join(around, "inner", "new.py"))

    def test_a_worktree_comes_back_after_a_prune(self):
        repo, path = self.repo("dev", "app"), os.path.join(self.dev, "by-hand")
        self.git(repo, "worktree", "add", "-q", "-b", "mine", path)
        self.cli("hold", path)
        self.git(repo, "worktree", "prune")
        self.cli("undo")
        self.assertEqual(self.git(path, "status", "--porcelain"), "")

    def test_a_sign_or_a_worktree_elsewhere_keeps_it(self):
        self.file("dev", "mine", hk.SIGN)
        self.assertIn("will not move", self.cli("hold", os.path.join(self.dev, "mine"), code=2))
        repo = self.repo("dev", "app")
        self.git(repo, "worktree", "add", "-q", "-b", "x", os.path.join(self.dev, "elsewhere"))
        self.assertIn("need it", self.cli("hold", repo, "--even-unsaved", code=2))
        self.assertKept(repo, os.path.join(self.dev, "mine"))

    def test_main_folders_are_not_moved(self):
        self.settings["projects"] = [self.dev]
        self.file("home", ".housekeeping", "settings.ini", data=f"[housekeeping]\nprojects = {self.dev}\n".encode())
        for path in (self.home, self.temp, self.top, os.path.join(self.home, ".housekeeping")):
            self.assertIn("will not move", self.cli("hold", path, code=2))
            self.assertKept(path)


class CommandLine(Sandbox):
    def ini(self, text):
        self.file("home", ".housekeeping", "settings.ini", data=text.encode("utf-8-sig"))

    def test_clean_needs_a_yes(self):
        build = self.cargo("dev", "app", "target")
        with mock.patch.object(hk.time, "time", lambda: NOW):
            self.assertIn("run it with --yes", self.cli("clean", self.dev, code=2))
            self.assertKept(build)
            self.assertIn("Deleted", self.cli("clean", self.dev, "--yes"))
        self.assertGone(build)

    def test_only_and_skip(self):
        build, modules = self.cargo("dev", "app", "target"), self.modules("dev", "web")
        with mock.patch.object(hk.time, "time", lambda: NOW):
            self.assertIn("Unknown kind", self.cli("scan", "--only", "carg", code=2))
            self.cli("clean", self.dev, "--yes", "--skip", "cargo")
            self.assertKept(build)
            self.assertGone(modules)
            self.cli("clean", self.dev, "--yes", "--only", "cargo")
        self.assertGone(build)

    def test_the_daily_run_only_looks_after_a_change_of_settings(self):
        build = self.cargo("dev", "app", "target")
        self.ini(f"[housekeeping]\nprojects = {self.dev}\n")
        with mock.patch.object(hk.time, "time", lambda: NOW):
            self.cli("clean", "--daily")
            self.assertKept(build)
            with mock.patch.object(hk, "tool", lambda *a, **k: (True, "")):
                self.cli("schedule", "on")
            self.ini(f"[housekeeping]\nprojects = {self.dev}\ntemp_idle_days = 1\n")
            self.cli("clean", "--daily")
            self.assertKept(build)
            self.ini(f"[housekeeping]\nprojects = {self.dev}\n")
            self.cli("clean", "--daily")
        self.assertGone(build)

    def test_remembered_projects(self):
        for name in ("one", "one-copy", "two", "three", "unrelated"):
            self.folder("dev", name)
        paths = [os.path.join(self.dev, n) for n in ("one", "two", "three")]
        self.file("home", ".claude.json", data=json.dumps({"projects": {paths[0]: {}, self.home: {}}}).encode())
        self.file("home", ".codex", "config.toml",
                  data=f"[projects.{json.dumps(paths[1])}]\ntrust = 1\n[projects.'{paths[2]}']\n".encode())
        self.settings["projects"] = []
        self.assertEqual(sorted(self.inspector().roots), sorted([*paths, paths[0] + "-copy"]))
        self.file("home", ".codex", "config.toml", data=b"")
        worktrees = [self.folder("dev", "four", ".claude", "worktrees", "x"),
                     self.folder("home", ".codex", "worktrees", "1a", "four")]
        self.file("home", ".claude.json", data=json.dumps({"projects": dict.fromkeys(worktrees, {})}).encode())
        self.assertEqual(self.inspector().roots, [os.path.join(self.dev, "four")])

    def test_without_a_known_project_it_asks_for_one(self):
        self.settings["projects"] = []
        self.assertIn("scan FOLDER", hk.render(self.scan(), 7))

    def test_settings_file(self):
        path = self.cli("settings").strip()
        self.assertEqual(hk.load_settings(self.base), {n: d for n, (d, _) in hk.SETTINGS.items()})
        with open(path, encoding="utf-8") as fh:
            self.assertIn("hold_days = 7", fh.read())
        self.ini(f"[housekeeping]\nprotect =\n  {self.dev}\n  ~/keep\nhold_days = 0\n")
        self.assertEqual(hk.load_settings(self.base)["protect"],
                         [self.dev, os.path.normpath(os.path.join(self.home, "keep"))])

    def test_mistakes_in_the_settings_stop_the_run(self):
        build = self.cargo("dev", "app", "target")
        for text in ("temp_idle_days = 0", "temp_idle_days = -5", "temp_idle_days = soon", "temp_idle_days =",
                     "temp_idle_day = 9", "projects = relative/path", "protect = %NOT_SET%/x"
                     if WINDOWS else "protect = x/y", "hold_days = 1.5"):
            self.ini(f"[housekeeping]\n{text}\n")
            self.assertTrue(self.cli("clean", self.dev, "--yes", code=2), text)
        for text in ("temp_idle_days = 9", "[other]\nx = 1", "[housekeeping]\nhold_days = 1\nhold_days = 2"):
            self.ini(text)
            self.assertTrue(self.cli("clean", self.dev, "--yes", code=2), text)
        self.assertKept(build)

    def test_two_runs_do_not_overlap(self):
        with hk.only_one(self.base):
            self.assertIn("Another run", self.cli("clean", self.dev, "--yes", code=2))
        self.cli("clean", self.dev, "--yes")

    def test_rules_in_a_file(self):
        for start in (b"", b"# Mine\r\n\r\nBe kind.\r\n", b"# Mine\nBe kind."):
            path = self.file("home", "CLAUDE.md", data=start)
            self.cli("rules", "--add", path)
            self.cli("rules", "--add", path)
            with open(path, "rb") as fh:
                text = fh.read()
            self.assertEqual(text.count(hk.RULES_START.encode()), 1)
            self.assertTrue(text.startswith(start.rstrip()))
            self.assertEqual(b"\r\n" in text, b"\r\n" in start)
            self.cli("rules", "--remove", path)
            with open(path, "rb") as fh:
                self.assertEqual(fh.read().rstrip(), start.rstrip())

    def test_rules_do_not_touch_a_damaged_file(self):
        for data in (f"{hk.RULES_START}\nold rules\n\n# My notes\n".encode(), "Regeln für mich".encode("utf-16")):
            path = self.file("home", "CLAUDE.md", data=data)
            self.cli("rules", "--add", path, code=2)
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), data)

    def test_rules_after_a_file_that_could_not_be_written(self):
        path = self.file("home", "CLAUDE.md", data=b"# Mine\n")
        with mock.patch.object(hk.os, "replace", side_effect=PermissionError(13, "Access is denied")):
            self.assertIn("Could not write", self.cli("rules", "--add", path, code=2))
        self.assertEqual([n for n in os.listdir(self.home) if "housekeeping-new" in n], [])
        os.chmod(self.file("home", "CLAUDE.md.housekeeping-new"), stat.S_IREAD)
        self.cli("rules", "--add", path)
        self.assertIn("is a folder", self.cli("rules", "--add", self.home, code=2))

    def test_schedule_on_again_keeps_what_was_agreed(self):
        with mock.patch.object(hk, "tool", lambda *a, **k: (True, "")):
            self.cli("schedule", "on", "--at", "13:30", "--skip", "worktree")
            self.assertIn("13:30, without finished agent worktrees", self.cli("schedule", "on"))
            self.assertIn("13:30, without finished agent worktrees", self.cli("schedule", "status"))
            self.assertNotIn("without", self.cli("schedule", "on", "--skip", "none"))
            with mock.patch.object(hk.time, "sleep", lambda s: None), \
                    mock.patch.object(hk, "write_crontab", lambda lines: (False, "not allowed")):
                self.assertIn("did not remove", self.cli("schedule", "off", code=2))

    def test_the_timer_replaces_a_line_in_the_crontab(self):
        written = []
        with mock.patch.object(hk, "tool", lambda *a, **k: (True, hk.CRON_MARK if "crontab" in a else "")), \
                mock.patch.object(hk, "other_cron_lines", lambda: b"mine\n"), \
                mock.patch.object(hk, "write_crontab", written.append):
            hk.linux_on(["python3", "x.py"], "04", "00")
        self.assertEqual(written, [b"mine\n"])

    def test_other_lines_in_the_crontab_stay_as_they_are(self):
        def crontab(code, out, err):
            return mock.patch.object(hk.subprocess, "run", lambda *a, **k: mock.Mock(
                returncode=code, stdout=out, stderr=err))
        mine = b"MAILTO=me\n0 1 * * * /home/jos\xe9/backup.sh\n"
        with crontab(0, mine + b"1 1 * * * x " + hk.CRON_MARK.encode() + b"\n", b"a notice"):
            self.assertEqual(hk.other_cron_lines(), mine)
        with crontab(1, b"", b"no crontab for me"):
            self.assertEqual(hk.other_cron_lines(), b"")
        with crontab(1, b"", b"cannot allocate memory"), self.assertRaises(hk.Stop):
            hk.other_cron_lines()

    def test_the_daily_run_knows_what_to_skip_and_where_agents_live(self):
        build, modules = self.cargo("dev", "app", "target"), self.modules("dev", "web")
        self.ini(f"[housekeeping]\nprojects = {self.dev}\n")
        chat = self.modules("dev", "claude", "plugin")
        with mock.patch.object(hk.time, "time", lambda: NOW):
            with mock.patch.object(hk, "tool", lambda *a, **k: (True, "")), \
                    mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": os.path.join(self.dev, "claude")}):
                self.cli("schedule", "on", "--skip", "cargo")
            with mock.patch.object(hk, "tool", lambda *a, **k: (True, "")):
                os.environ["CLAUDE_CONFIG_DIR"] = ""
                self.assertIn("with CLAUDE_CONFIG_DIR=", self.cli("schedule", "on"))
            self.cli("clean", "--daily")
        self.assertKept(build, chat)
        self.assertGone(modules)

    def test_uninstall(self):
        self.file("Temp", "claude", "project", "s1", "x")
        self.clean()
        self.cli("settings")
        with mock.patch.object(hk, "tool", lambda *a, **k: (False, "")):
            self.assertIn("lost and found", self.cli("uninstall", code=2))
            self.cli("undo")
            with hk.only_one(self.base):
                self.assertIn("Another run", self.cli("uninstall", code=2))
            self.cli("uninstall")
        self.assertGone(self.base)


if __name__ == "__main__":
    unittest.main()
