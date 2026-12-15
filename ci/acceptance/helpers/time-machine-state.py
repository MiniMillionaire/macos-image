#!/usr/bin/env python3
import json
import os
import plistlib
import subprocess


def command(*args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                          env=dict(os.environ, LC_ALL="C", LANG="C"), timeout=30)


def destinations(xml, plain):
    no_destinations = b"tmutil: No destinations configured."
    if (xml.returncode != 0 or xml.stderr.strip() or plain.returncode != 0 or plain.stderr.strip() or
            plain.stdout.strip() != no_destinations):
        raise ValueError("Time Machine did not confirm zero destinations")
    if plistlib.loads(xml.stdout) not in ({}, [], {"Destinations":[]}):
        raise ValueError("The destination property list is not empty")
    return 0


def inactive(reply):
    if reply.returncode or reply.stderr.strip():
        raise ValueError(f"Could not check the current backup (exit {reply.returncode})")
    running = plistlib.loads(reply.stdout)["Running"]
    if running is not False and not (type(running) is int and running == 0):
        raise ValueError("Time Machine did not confirm an inactive backup")


def backup_mode(preference):
    error = preference.stderr.strip()
    if preference.returncode == 0 and preference.stdout.strip() == b"0" and not error:
        return "explicitly-disabled"
    missing = b"Error: Could not find key 'AutoBackup' in domain 'com.apple.TimeMachine'."
    legacy = b"The domain/default pair of (/Library/Preferences/com.apple.TimeMachine, AutoBackup) does not exist"
    if preference.returncode == 1 and not preference.stdout.strip() and (error == missing or error.endswith(legacy)):
        return "unconfigured"
    raise ValueError("Time Machine automatic backup is enabled or unreadable")


def inspect():
    mode = backup_mode(command("/usr/bin/defaults", "read", "/Library/Preferences/com.apple.TimeMachine", "AutoBackup"))
    count = destinations(command("/usr/bin/tmutil", "destinationinfo", "-X"), command("/usr/bin/tmutil", "destinationinfo"))
    inactive(command("/usr/bin/tmutil", "status", "-X"))
    return {"mode":mode, "configuredDestinations":count, "backupRunning":False}


if __name__ == "__main__":
    print(json.dumps(inspect(), sort_keys=True))
