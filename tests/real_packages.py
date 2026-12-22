"""Installs real packages with npm, pnpm and yarn and checks what housekeeping says about them.

    python tests/real_packages.py [npm pnpm yarn]

Needs Node.js and the network. Everything happens in a fresh temporary folder.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills", "housekeeping",
                                "scripts"))
sys.dont_write_bytecode = True
import housekeeping as hk  # noqa: E402

# esbuild runs a script when it is installed, typescript has programs in node_modules/.bin.
PROJECT = {"name": "app", "private": True, "dependencies": {"express": "4", "typescript": "5", "esbuild": "0.25"},
           "pnpm": {"onlyBuiltDependencies": ["esbuild"]}}
INSTALL = {"npm": "npm install --no-audit --no-fund", "pnpm": "npx --yes pnpm@10 install",
           "yarn": "npx --yes yarn@1 install"}


def run(command, folder):
    print(f"$ {command}", flush=True)
    subprocess.run(command, shell=True, check=True, cwd=folder, stdout=subprocess.DEVNULL)


def edit(*parts):
    """Change one file. On Linux, pnpm shares each file between all projects, so the others keep the old one."""
    file = os.path.join(*parts)
    with open(file, encoding="utf-8") as fh:
        text = fh.read()
    os.remove(file)
    with open(file, "w", encoding="utf-8") as fh:
        fh.write(text + "\n// a change by hand\n")


def main(managers):
    top = os.path.realpath(tempfile.mkdtemp(prefix="hk-real-"))
    os.environ.update({"HOME": top, "USERPROFILE": top}, npm_config_cache=os.path.join(top, "cache"))
    expected = {}
    try:
        for manager in managers:
            app = os.path.join(top, "dev", manager, "app")
            os.makedirs(app)
            with open(os.path.join(app, "package.json"), "w", encoding="utf-8") as fh:
                json.dump(PROJECT, fh)
            run(INSTALL[manager], app)
            expected[app] = None
            if manager != "pnpm":  # its links make a copy of the folder something else
                for name, copy in (("plain", shutil.copy), ("same-dates", shutil.copy2)):
                    shutil.copytree(app, f"{app}-{name}", symlinks=True, copy_function=copy)
                    expected[f"{app}-{name}"] = None
            for name, file in ("edited", "index.js"), ("version", "package.json"):
                other = os.path.join(top, "dev", manager, name)
                os.makedirs(other)
                shutil.copy(os.path.join(app, "package.json"), other)
                run(INSTALL[manager], other)
                time.sleep(8)
                edit(other, "node_modules", "express", file)
                expected[other] = "changed after"
        settings = {name: default for name, (default, _) in hk.SETTINGS.items()}
        inspector = hk.Inspector(settings, os.path.join(top, "base"), [os.path.join(top, "dev")],
                                 now=time.time() + 40 * hk.DAY)
        found = hk.look(inspector, {"modules"})
        goes = {item["path"] for item in found["delete"].get("modules", {"biggest": ()})["biggest"]}
        kept = {path: reason for path, reason, _ in inspector.kept}
        wrong = 0
        for folder, words in expected.items():
            modules = os.path.join(folder, "node_modules")
            right = modules in goes if words is None else words in kept.get(modules, "")
            wrong += not right
            print("ok   " if right else "WRONG", os.path.relpath(folder, top),
                  "goes" if modules in goes else f"stays: {kept.get(modules)}")
        return wrong
    finally:
        hk.remove(top)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or list(INSTALL)))
