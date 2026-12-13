import contextlib
import os
from pathlib import Path
import stat
import subprocess

from software_common import json_bytes, require, safe_rel

O_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
O_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK


class Volume:
    def __init__(self, location):
        self.path = Path(location)
        require(self.path.is_absolute() and self.path.resolve() == self.path, "Mount path must be physical")
        self.fd = os.open(self.path, O_DIR)
        self.dev = os.fstat(self.fd).st_dev
        if not os.fstatvfs(self.fd).f_flag & os.ST_RDONLY or self.dev == self.path.parent.stat().st_dev:
            os.close(self.fd)
            raise ValueError("A read-only Data volume mount point is required")

    @contextlib.contextmanager
    def directory(self, relative):
        require(safe_rel(relative), "Invalid directory path")
        fd = os.dup(self.fd)
        try:
            for part in relative.split("/"):
                nxt = os.open(part, O_DIR, dir_fd=fd)
                os.close(fd)
                fd = nxt
                require(os.fstat(fd).st_dev == self.dev, "Path crosses a mount")
            yield fd
        finally:
            os.close(fd)

    def names(self, relative):
        with self.directory(relative) as fd:
            return set(os.listdir(fd))

    @contextlib.contextmanager
    def regular(self, relative):
        require(safe_rel(relative), "Invalid file path")
        parent, leaf = relative.rsplit("/", 1)
        with self.directory(parent) as fd:
            s = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
            require(s.st_dev == self.dev and stat.S_ISREG(s.st_mode), "Expected a same-volume regular file")
            with os.fdopen(os.open(leaf, O_FILE, dir_fd=fd), "rb") as f:
                require(os.path.samestat(s, os.fstat(f.fileno())), "File identity changed")
                yield f

    def read_json(self, relative, limit):
        with self.regular(relative) as f:
            require(os.fstat(f.fileno()).st_size <= limit, "Known JSON file exceeds its size bound")
            return json_bytes(f.read(limit + 1))


def validate_receipts(candidate, selection, versions):
    root = "opt/homebrew/Cellar"
    require(candidate.names(root) == versions.keys(), "Cellar formula set differs from the selected bottles")
    results = {}
    for row in selection["payloads"]:
        f = row["formula"]
        name = f["name"]
        version = versions[name]
        require(candidate.names(root + "/" + name) == {version}, "Wrong keg versions for " + name)
        data = candidate.read_json(f"{root}/{name}/{version}/INSTALL_RECEIPT.json", 4 << 20)
        source = data.get("source", {})
        require(data.get("poured_from_bottle") is True and data.get("arch") == "arm64" and
                source.get("spec") == "stable" and source.get("tap") == "homebrew/core" and
                source.get("tap_git_head") == f["tapCommit"] and source.get("versions", {}).get("stable") == f["version"],
                "Installed bottle source differs for " + name)
        fixed = {k: v for k, v in row["tab"].items() if k not in {"runtime_dependencies", "source"}}
        require(all(data.get(k) == v for k, v in fixed.items()) and
                all(source.get(k) == v for k, v in row["tab"].get("source", {}).items()),
                "Immutable bottle metadata differs for " + name)
        deps = data.get("runtime_dependencies")
        require(isinstance(deps, list) and len({d["full_name"] for d in deps}) == len(deps) and
                all(d["full_name"] in versions and d["pkg_version"] == versions[d["full_name"]] for d in deps),
                "Installed dependency receipt is outside selected versions for " + name)
        results[name] = {"version": version, "bottleSHA256": row["archive"]["sha256"]}
    return results


def qualify_trust(candidate, approved_taps):
    path = "Users/admin/.homebrew"
    names = candidate.names(path)
    require("trust.json" in names and names <= {"trust.json", "trust.json.lock"}, "Unexpected trust files")
    config = candidate.read_json(path + "/trust.json", 4096)
    require(isinstance(config, dict) and set(config) == {"trustedtaps"} and
            isinstance(config["trustedtaps"], list) and len(config["trustedtaps"]) == 1 and
            isinstance(config["trustedtaps"][0], str) and config["trustedtaps"][0] in approved_taps,
            "Tap trust differs from the independently approved public set")
    if "trust.json.lock" in names:
        with candidate.regular(path + "/trust.json.lock") as f:
            require(os.fstat(f.fileno()).st_size == 0, "Unexpected trust lock contents")
    return {"allowed": True, "taps": config["trustedtaps"]}


def ownership_enabled(mount):
    lines = subprocess.check_output(["/sbin/mount"], text=True).splitlines()
    marker = " on " + str(mount) + " ("
    matches = [line.partition(marker)[2].removesuffix(")").split(", ") for line in lines if marker in line]
    require(len(matches) == 1 and {"apfs", "read-only"} <= set(matches[0]), "Unverified APFS mount flags")
    return "noowners" not in matches[0]
