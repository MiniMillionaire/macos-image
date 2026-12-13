"""Validate the manifest from an authenticated bottle factory."""
import collections
import gzip
import hashlib
import posixpath
import re

from software_common import GIT_CONFIGS, json_bytes, regular_input, require, restricted, safe_rel


PREFIX = "opt/homebrew"
TRUST = "Users/admin/.homebrew"
CONFIGS = {PREFIX + "/" + rel for rel in GIT_CONFIGS}
SHA = re.compile(r"[0-9a-f]{64}\Z")
BASE_KEYS = {"path", "kind", "uid", "gid", "mode", "flags", "mtime_ns", "xattrs", "aclSHA256"}
TRUST_REL = {TRUST, TRUST + "/trust.json", TRUST + "/trust.json.lock"}


def nonnegative(v):
    return type(v) is int and v >= 0


def valid_sha(v):
    return isinstance(v, str) and SHA.fullmatch(v) is not None


def in_domain(path):
    return path in TRUST_REL or path == PREFIX or path.startswith(PREFIX + "/")


def check_row(row):
    require(isinstance(row, dict), "Invalid manifest row")
    path, kind = row["path"], row["kind"]
    require(safe_rel(path) and in_domain(path), "Path outside software scope")
    require(path in CONFIGS or not restricted(path.split("/")), "Unexpected private software path")
    require(nonnegative(row["uid"]) and nonnegative(row["gid"]) and nonnegative(row["flags"]) and
            nonnegative(row["mtime_ns"]) and nonnegative(row["mode"]) and row["mode"] <= 0o7777,
            "Invalid native metadata")
    attrs = row["xattrs"]
    require(isinstance(attrs, dict) and all(isinstance(k, str) and isinstance(v, dict) and
            set(v) == {"bytes", "sha256"} and nonnegative(v["bytes"]) and valid_sha(v["sha256"])
            for k, v in attrs.items()), "Invalid extended attribute evidence")
    require(row["aclSHA256"] is None or valid_sha(row["aclSHA256"]), "Invalid ACL evidence")
    keys = set(BASE_KEYS)
    if kind == "file":
        keys.update({"bytes", "sha256"})
        require(nonnegative(row["bytes"]) and valid_sha(row["sha256"]), "Invalid ordinary file digest")
        if "hardlinkGroup" in row or "linkCount" in row:
            keys.update({"hardlinkGroup", "linkCount"})
            require(safe_rel(row["hardlinkGroup"]) and in_domain(row["hardlinkGroup"]) and
                    nonnegative(row["linkCount"]) and row["linkCount"] > 1, "Invalid hardlink group")
    elif kind == "symlink":
        keys.add("link")
        require(isinstance(row["link"], str) and row["link"] and "\x00" not in row["link"],
                "Invalid symlink text")
    else:
        require(kind == "directory", "Unsupported file type")
    require(set(row) == keys, "Unexpected or missing native metadata fields")


def read_rows(path, expected_digest):
    require(valid_sha(expected_digest), "Invalid manifest digest")
    result = {}
    with regular_input(path) as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
        require(h.hexdigest() == expected_digest, "Manifest digest mismatch")
        stream.seek(0)
        with gzip.GzipFile(fileobj=stream) as lines:
            while True:
                line = lines.readline(2 << 20)
                if not line:
                    break
                require(line.endswith(b"\n"), "Missing or oversized manifest row")
                row = json_bytes(line)
                check_row(row)
                require(row["path"] not in result, "Duplicate native manifest path")
                result[row["path"]] = row
    require(PREFIX in result and result[PREFIX]["kind"] == "directory", "Missing software root")
    return result


def check_tree(rows):
    groups = collections.defaultdict(list)
    for p, item in rows.items():
        if p not in CONFIGS | {PREFIX, TRUST}:
            parent = rows.get(posixpath.dirname(p), {})
            require(parent.get("kind") == "directory", "Manifest path has no ordinary directory parent")
        if p in CONFIGS:
            require(item["kind"] == "file" and "hardlinkGroup" not in item, "Unexpected Git configuration type")
        if "hardlinkGroup" in item:
            groups[item["hardlinkGroup"]].append(item)
    for first, group in groups.items():
        require(first in {row["path"] for row in group} and all(
            row["linkCount"] == len(group) and all(row[k] == group[0][k] for k in
                ["sha256", "bytes", "uid", "gid", "mode", "flags", "mtime_ns", "xattrs", "aclSHA256"])
            for row in group), "Incomplete or inconsistent hardlink group")
    return len(groups)


def link_anchor(path, link):
    if not link.startswith("/"):
        return posixpath.dirname(path).split("/"), link.split("/")
    for root in (PREFIX, TRUST):
        normalized = "/" + root
        if link == normalized or link.startswith(normalized + "/"):
            return root.split("/"), link[len(normalized):].split("/")
    raise ValueError("Absolute symlink outside software scope")


def link_semantics(rows):
    absolute = []
    dangling = 0
    for path, item in rows.items():
        if item["kind"] != "symlink":
            continue
        link = item["link"]
        if link.startswith("/"):
            absolute.append({"path": path, "link": link})
        stack, pending = link_anchor(path, link)
        seen = set()
        while pending:
            part = pending.pop(0)
            if part in ("", "."):
                continue
            if part == "..":
                require("/".join(stack) not in {PREFIX, TRUST}, "Relative symlink escapes software root")
                stack.pop()
                continue
            stack.append(part)
            target = "/".join(stack)
            require(in_domain(target) and not restricted(stack), "Symlink leaves materialized software")
            dest = rows.get(target)
            if dest is None or dest["kind"] != "symlink":
                continue
            state = (target, tuple(pending))
            require(state not in seen and len(seen) < 64, "Symlink cycle within software manifest")
            seen.add(state)
            stack, replacement = link_anchor(target, dest["link"])
            pending = replacement + pending
        dangling += "/".join(stack) not in rows
    return {"absoluteLinks": absolute, "danglingTargets": dangling}


def check_bootstrap(before, bootstrap):
    expected = {}
    for relative, marker in bootstrap.items():
        path = PREFIX if relative == "." else PREFIX + "/" + relative
        if path in CONFIGS or not restricted(path.split("/")):
            expected[path] = marker
    actual = {p for p in before if p not in TRUST_REL}
    require(actual == set(expected), "Factory before manifest differs from verified 02 software paths")
    for path, marker in expected.items():
        row = before[path]
        keys = ["kind", "mode"]
        if marker["kind"] == "file":
            keys += ["bytes", "sha256"]
        elif marker["kind"] == "symlink":
            keys += ["link"]
        require(all(row[k] == marker[k] for k in keys),
                "Factory starting bytes, mode or link differ from the verified 02 software")
    for p in CONFIGS:
        require(before[p]["sha256"] == expected[p]["sha256"], "Baseline Git configuration differs")


def verify_root_changes(before, after):
    for key in CONFIGS:
        require(before[key]["kind"] == after[key]["kind"] == "file", "Missing fixed public mirror Git configuration")
    require(TRUST + "/trust.json" in after and after[TRUST + "/trust.json"]["kind"] == "file",
            "Missing fixed tap trust file")
    if TRUST + "/trust.json.lock" in after:
        row = after[TRUST + "/trust.json.lock"]
        require(row["kind"] == "file" and row["bytes"] == 0, "Unexpected trust lock")
    unknown = {p.split("/")[2] for p in after if p.startswith(PREFIX + "/")} - {
        p.split("/")[2] for p in before if p.startswith(PREFIX + "/")}
    require(unknown <= {"Frameworks", "include", "lib", "libexec", "opt", "sbin", "share"},
            "Unexpected new top-level software content")
    result = {"added": 0, "changed": 0, "removed": len(before.keys() - after.keys())}
    for path, row in after.items():
        if path not in before:
            result["added"] += 1
        elif row != before[path]:
            result["changed"] += 1
    return result
