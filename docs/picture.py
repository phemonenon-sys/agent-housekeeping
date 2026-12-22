"""Makes docs/scan.svg, the picture in the README.

    python docs/picture.py              write the picture
    python docs/picture.py FOLDER ...   build the demo computer in FOLDER and run housekeeping there,
                                        for example:  python docs/picture.py /tmp/demo scan

The report in the picture is the real output of the tool. The computer is made up: a small home
folder in which 128 bytes count as one megabyte, and in which 60 days have gone by.
"""
import contextlib
import html
import io
import os
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

DOCS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(DOCS), "skills", "housekeeping", "scripts"))
sys.dont_write_bytecode = True
import housekeeping as hk  # noqa: E402

LATER = 60 * hk.DAY


def build(top):
    """The demo computer. Sizes are in megabytes, ages in days."""
    now = time.time() + LATER

    def put(path, size=1, age=60, data=None):
        path = os.path.join(top, *path.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(b"x" * (size * 128 + 77) if data is None else data)
        if age < 60:
            os.utime(path, (now - age * hk.DAY,) * 2)

    def git(folder, *args):
        command = ["git", "-C", os.path.join(top, folder)]
        for setting in ("user.name=demo", "user.email=demo@example.com", "init.defaultBranch=main",
                        "commit.gpgsign=false", "core.autocrlf=false"):
            command += ["-c", setting]
        subprocess.run([*command, *args], check=True, capture_output=True)

    def cargo(folder, size, age):
        put(folder + "/CACHEDIR.TAG", data=hk.CACHE_TAG + b"\n# Made by cargo.\n", age=age)
        put(folder + "/debug/app", size, age)

    def modules(folder, size, age):
        put(folder + "/package.json", age=age)
        put(folder + "/package-lock.json", age=age)
        put(folder + "/node_modules/.package-lock.json", age=age)
        put(folder + "/node_modules/next/index.js", size, age)

    put("dev/shop/src/main.rs", 30, 0)
    put("dev/shop/Cargo.toml", 0, 0)
    put("dev/shop/.gitignore", data=b"target\nnode_modules\n", age=0)
    git("dev/shop", "init", "-q")
    git("dev/shop", "remote", "add", "origin", "https://example.com/shop.git")
    git("dev/shop", "add", ".")
    git("dev/shop", "commit", "-qm", "Shop")
    for copy in ("shop-copy", "shop-test-round2", "shop-test-round3"):
        git("dev", "clone", "-q", "shop", copy)
    cargo("dev/shop/target", 4300, 0)
    cargo("dev/shop-copy/target", 6800, 12)
    cargo("dev/shop-test-round2/target", 6500, 26)
    cargo("dev/shop-test-round3/target", 6400, 25)
    git("dev/shop", "worktree", "add", "-q", "-b", "fix-cart", os.path.join(top, "dev/shop/.claude/worktrees/fix-cart"))
    cargo("dev/shop/.claude/worktrees/fix-cart/target", 5900, 19)
    git("dev/shop", "worktree", "add", "-q", "-b", "search", os.path.join(top, "dev/shop/.claude/worktrees/search"))
    cargo("dev/shop/.claude/worktrees/search/target", 5200, 31)
    git("dev/shop", "worktree", "add", "-q", "-b", "invoices", os.path.join(top, "home/.codex/worktrees/a41c/shop"))
    put("home/.codex/worktrees/a41c/shop/src/invoice.rs", 1, 21)
    put("dev/shop/.git/objects/pack/tmp_pack_x8Kd2c", 7400, 33)
    modules("dev/landing-page", 1340, 48)
    session = "tmp/claude-501/-dev-shop/"
    put(session + "0b7f/tasks/b81.output", 9300, 30)
    put(session + "3c1d/scratchpad/notes.txt", 210, 41)
    put(session + "91ae/tasks/b02.output", 2600, 0)
    put("home/.claude/debug/old.txt", 340, 40)
    os.makedirs(os.path.join(top, "home", ".housekeeping"), exist_ok=True)
    put("home/.housekeeping/settings.ini", data=f"[housekeeping]\nprojects = {os.path.join(top, 'dev')}\n".encode())


def run(top, args):
    """Run housekeeping as if this folder were the whole computer."""
    os.environ.update(HOME=os.path.join(top, "home"), USERPROFILE=os.path.join(top, "home"),
                      LOCALAPPDATA=os.path.join(top, "home", "none"), APPDATA=os.path.join(top, "home", "none"),
                      CLAUDE_CONFIG_DIR="", CODEX_HOME="", COPILOT_HOME="", XDG_CONFIG_HOME="", XDG_CACHE_HOME="",
                      XDG_DATA_HOME="", TMPDIR=os.path.join(top, "tmp"))
    tempfile.tempdir = os.path.join(top, "tmp")
    clock = time.time
    hk.time.time = lambda: clock() + LATER
    hk.weight = lambda st: st.st_size // 128 * hk.MB if st.st_size % 128 == 77 else st.st_size
    hk.Inspector.temp_folders = staticmethod(lambda: [os.path.join(top, "tmp")])
    hk.shutil.disk_usage = lambda folder: SimpleNamespace(total=994 * hk.GB, free=9 * hk.GB)
    hk.tool = lambda *command, text=None: (True, "")  # never the real scheduler
    return hk.main(args)


def picture(report):
    """The report as a terminal window in SVG."""
    wide, high = 8.43, 20
    lines = ["> /housekeeping", "", *report.splitlines()]
    width = int(max(len(line) for line in lines) * wide + 56)
    height = len(lines) * high + 76
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
           'role="img" aria-label="Report of a housekeeping scan">',
           f'<rect width="{width}" height="{height}" rx="10" fill="#14171c"/>',
           *(f'<circle cx="{x}" cy="22" r="6" fill="{colour}"/>'
             for x, colour in ((24, "#ec6a5e"), (44, "#f4bf4f"), (64, "#61c554"))),
           '<g font-family="ui-monospace,SFMono-Regular,Menlo,Consolas,\'Liberation Mono\',monospace" font-size="14" '
           'xml:space="preserve">']
    for number, line in enumerate(lines):
        text = line.strip()
        colour, bold = "#c9d1d9", ""
        if number == 0 or text and text.split("  ")[0].isupper():
            colour, bold = "#f2c14e", ' font-weight="700"'
        elif "STILL BE GROWING" in line:
            colour = "#ff9b73"
        elif line.startswith("       ") and not line[7:9].strip().isdigit() and not line[:9].strip():
            colour = "#8b949e"
        elif line.startswith("  ") and not line[:9].strip().replace(",", "").isdigit():
            colour = "#8b949e"
        if text:
            out.append(f'<text x="28" y="{60 + number * high}" fill="{colour}"{bold} style="white-space:pre" '
                       f'textLength="{len(line) * wide:.0f}">{html.escape(line)}</text>')
    return "\n".join([*out, "</g>", "</svg>"]) + "\n"


def main():
    if len(sys.argv) > 1:
        top = os.path.realpath(sys.argv[1])
        if not os.path.exists(os.path.join(top, "home")):
            build(top)
        return run(top, sys.argv[2:])
    with tempfile.TemporaryDirectory() as top:
        top = os.path.realpath(top)
        build(top)
        with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), "utf-8")) as shown:
            run(top, ["scan"])
            shown.flush()
            report = shown.buffer.getvalue().decode()
        for real, demo in ((os.path.join(top, "home"), "~"), (os.path.join(top, "dev"), "~/dev"), (top, "")):
            report = report.replace(real, demo)
    with open(os.path.join(DOCS, "scan.svg"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(picture(report))
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
