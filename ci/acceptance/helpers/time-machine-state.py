#!/usr/bin/env python3
import json
import os
import plistlib
import re
import subprocess


def command(*args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                          env=dict(os.environ, LC_ALL="C", LANG="C"), timeout=30)


def destinations(reply):
    body = reply.stdout.strip()
    notice = (reply.stderr + b"\n" + body).strip()
    if reply.returncode in (0, 1) and notice in (b"tmutil: No destinations configured.", b"No destinations configured."):
        return 0
    if reply.returncode == 0 and not reply.stderr.strip() and body:
        data = plistlib.loads(body)
        if data == []:
            return 0
        if isinstance(data, dict) and data.get("Destinations") == []:
            return 0
    raise ValueError(f"Time Machine could not confirm zero destinations (exit {reply.returncode})")


def inactive(reply):
    if reply.returncode or reply.stderr.strip():
        raise ValueError(f"Could not check the current backup (exit {reply.returncode})")
    try:
        state = plistlib.loads(reply.stdout)
        stopped = state.get("Running") in (0, False, "0")
    except plistlib.InvalidFileException:
        text = reply.stdout.decode().strip()
        stopped = (re.fullmatch(r"Backup session status:\s*\{[^{}]*\}", text, re.S) and
                   re.findall(r"(?m)^\s*Running\s*=\s*(\d+)\s*;", text) == ["0"])
    if not stopped:
        raise ValueError("Time Machine did not confirm an inactive backup")


def inspect():
    preference = command("/usr/bin/defaults", "read", "/Library/Preferences/com.apple.TimeMachine", "AutoBackup")
    if preference.returncode == 0 and preference.stdout.strip() == b"0":
        mode = "explicitly-disabled"
    elif (preference.returncode == 1 and not preference.stdout.strip() and
          b"The domain/default pair of (/Library/Preferences/com.apple.TimeMachine, AutoBackup) does not exist" in preference.stderr):
        mode = "unconfigured"
    else:
        raise ValueError("Time Machine automatic backup is enabled or unreadable")
    count = destinations(command("/usr/bin/tmutil", "destinationinfo", "-X"))
    inactive(command("/usr/bin/tmutil", "status"))
    return {"mode":mode, "configuredDestinations":count, "backupRunning":False}


if __name__ == "__main__":
    print(json.dumps(inspect(), sort_keys=True))
