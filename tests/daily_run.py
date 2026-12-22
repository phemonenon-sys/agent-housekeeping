"""Switches the real daily run on, lets the system start it once, and removes it again.

This uses the real home folder and the real scheduler, so it is for a throwaway machine such as a
GitHub runner. It refuses to work anywhere else.
"""
import os
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO, "skills", "housekeeping", "scripts", "housekeeping.py")
sys.path.insert(0, os.path.dirname(SCRIPT))
import housekeeping as hk  # noqa: E402


def run(*args):
    done = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True)
    print("$", *args, "\n" + done.stdout + done.stderr, flush=True)
    assert done.returncode == 0
    return done.stdout


def start_now():
    """Start the job through the system, exactly as it would start at 04:00."""
    if hk.WINDOWS:
        return hk.tool("powershell", "-NoProfile", "-Command", f"Start-ScheduledTask {hk.ps(hk.TASK)}")
    if hk.MAC:
        return hk.tool("launchctl", "kickstart", f"gui/{os.getuid()}/{hk.LABEL}")
    if os.path.exists(os.path.join(hk.unit_folder(), hk.UNIT + ".service")):
        return hk.tool("systemctl", "--user", "start", hk.UNIT + ".service")
    line = next(line for line in hk.tool("crontab", "-l")[1].splitlines() if hk.CRON_MARK in line)
    print("cron:", line)
    return hk.tool("sh", "-c", line.split(" ", 5)[5])


def cron_too():
    """Linux without systemd uses cron. Pretend that systemd is missing."""
    real = hk.tool
    hk.tool = lambda *command, text=None: (False, "") if command[0] == "systemctl" else real(*command, text=text)
    real("crontab", "-", text="5 5 * * * true # mine\n")
    hk.schedule_on(hk.base_folder(), hk.load_settings(hk.base_folder()), "04:30")
    assert hk.is_scheduled()
    print(real("crontab", "-l")[1])
    worked, output = start_now()
    assert worked, output
    hk.schedule_off()
    assert not hk.is_scheduled()
    assert real("crontab", "-l")[1] == "5 5 * * * true # mine", "the other line in crontab must stay"
    hk.tool = real


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        sys.exit("This test changes the real scheduler. It runs only on GitHub.")
    logs = os.path.join(hk.base_folder(), "logs")
    work = os.path.join(hk.home(), "work-for-housekeeping")
    os.makedirs(work, exist_ok=True)
    with open(run("settings").strip(), "w", encoding="utf-8") as fh:
        fh.write(f"[housekeeping]\nprojects = {work}\n")
    assert "is off" in run("schedule", "status")
    run("schedule", "on", "--at", "04:30")
    assert "is on: every day at 04:30." in run("schedule", "status")
    worked, output = start_now()
    assert worked, output
    text = ""
    for _ in range(120):
        if os.path.isdir(logs) and os.listdir(logs):
            with open(os.path.join(logs, os.listdir(logs)[0]), encoding="utf-8") as fh:
                text = fh.read()
        if "DONE" in text:
            break
        time.sleep(1)
    print(text)
    assert "DONE" in text, "the daily run did not finish"
    run("schedule", "off")
    assert "is off" in run("schedule", "status")
    if sys.platform == "linux":
        cron_too()
    run("uninstall", "--yes")
    assert not os.path.exists(hk.base_folder()), os.listdir(hk.base_folder())


if __name__ == "__main__":
    main()
