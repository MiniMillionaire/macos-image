#!/usr/bin/env python3
import json
import plistlib
import sqlite3
import stat
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "construction/bottle-layer"))
from factory_vm import readonly_data

SCREEN_RECORDING_POLICY = "ScreenCapture"


def contents(path, limit):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise ValueError(f"Invalid guest privacy evidence: {path.name}")
    return path.read_bytes()


def store_directory(volume, relative):
    folder = volume
    for component in relative.parts:
        folder /= component
        try:
            mode = folder.lstat().st_mode
        except FileNotFoundError:
            return None
        if not stat.S_ISDIR(mode):
            raise ValueError(f"Unexpected guest privacy directory: {relative}")
    return folder


def audit_overrides(folder):
    overrides = []
    for name in ("SiteOverrides.plist", "MDMOverrides.plist"):
        data = contents(folder / name, 2**20)
        if data is None:
            continue
        policy = plistlib.loads(data)
        services = policy.get("Services") if isinstance(policy, dict) else None
        if name == "MDMOverrides.plist" and services is None and policy == {}:
            services = {}
        if not isinstance(services, dict):
            raise ValueError(f"Unrecognized guest policy in {folder.name}/{name}")
        entries = services.get(SCREEN_RECORDING_POLICY, [])
        if not isinstance(entries, list) or any(not isinstance(entry, dict) or
                not ((entry.get("Allowed") is False or entry.get("Authorization") == "Deny") and
                     entry.get("Allowed", False) is False and entry.get("Authorization", "Deny") == "Deny")
                for entry in entries):
            raise ValueError(f"Guest screen recording policy present in {folder.name}/{name}")
        overrides.append(name)
    return overrides


def audit_database(folder):
    database = contents(folder / "TCC.db", 64 * 1024**2)
    wal = contents(folder / "TCC.db-wal", 64 * 1024**2)
    if contents(folder / "TCC.db-journal", 64 * 1024**2):
        raise ValueError(f"Unresolved rollback journal at {folder.name}")
    if database is None:
        if wal:
            raise ValueError(f"Orphan guest permission WAL at {folder.name}")
    else:
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / "TCC.db"
            copy.write_bytes(database)
            if wal:
                copy.with_name("TCC.db-wal").write_bytes(wal)
            connection = sqlite3.connect(copy.as_uri() + "?mode=ro", uri=True)
            try:
                connection.execute("PRAGMA query_only=ON")
                connection.execute("PRAGMA trusted_schema=OFF")
                if connection.execute("SELECT type FROM sqlite_schema WHERE name='access'").fetchone() != ("table",):
                    raise ValueError(f"Unrecognized guest permission database at {folder.name}")
                grant = connection.execute(
                    "SELECT client FROM access WHERE service=? AND (auth_value IS NULL OR auth_value NOT IN (0,1)) LIMIT 1",
                    ("kTCCServiceScreenCapture",)).fetchone()
                if grant:
                    raise ValueError(f"Explicit screen recording authorization at {folder.name} for {grant[0]!r}")
            finally:
                connection.close()
    return database is not None


def audit_store(volume, relative):
    folder = store_directory(volume, relative)
    try:
        return {"databasePresent": audit_database(folder) if folder else False,
                "overrideFiles": audit_overrides(folder) if folder else [], "explicitAllowCount": 0}
    except (ValueError, sqlite3.Error, OSError) as error:
        raise ValueError(f"Could not verify {relative}: {error}") from error


def audit(volume):
    policies = Path("Library/Application Support/com.apple.TCC")
    return {"system": audit_store(volume, policies), "admin": audit_store(volume, Path("Users/admin") / policies)}


if __name__ == "__main__":
    disk = Path(sys.argv[1])
    if disk.name != "disk.img" or disk.resolve(strict=True) != disk:
        raise ValueError("Expected an independent local VM disk")
    with readonly_data(disk) as (volume, identity):
        if not (volume / "Users/admin").is_dir() or (volume / "Users/admin").is_symlink():
            raise ValueError("Missing release user on the stopped Data volume")
        print(json.dumps({"dataVolumeUUID": identity, "stores": audit(volume)}))
