import hashlib
import os
import posixpath
import stat
import tarfile

from software_common import digest, regular_input, require, restricted, safe_rel
from source_inventory import PREFIX, valid_sha


def verified_fixtures(archive_dir, declared, prefix_links, selection, added, volume, after):
    selected = {item["formula"]["name"]: item for item in selection["payloads"]}
    expected = {(item["pathSHA256"], "file") for item in declared}
    expected.update((entry["pathSHA256"], "symlink") for entry in prefix_links)
    require(len(expected) == len(declared) + len(prefix_links) and expected == added, "Vendor member evidence differs from the policy")
    rows, contents = {}, {}
    for item in declared:
        formula = item["formula"]
        archive = selected[formula]["archive"]
        member = item["member"]
        path = PREFIX + "/Cellar/" + member
        require(safe_rel(member) and member.startswith(formula + "/") and archive["path"] == formula + ".tar.gz" and
                archive["sha256"] == item["archiveSHA256"] and valid_sha(item["sha256"]) and
                hashlib.sha256(path.encode()).hexdigest() == item["pathSHA256"], "Unbound vendor member path")
        with regular_input(archive_dir / archive["path"]) as stream:
            require(os.fstat(stream.fileno()).st_size == archive["bytes"] and digest(stream) == archive["sha256"],
                    "Vendor member archive differs from the verified selection")
            stream.seek(0)
            with tarfile.open(fileobj=stream, mode="r|gz") as package:
                found = False
                for entry in package:
                    if entry.name != member:
                        continue
                    require(not found and entry.isreg() and not entry.pax_headers and entry.size == item["bytes"] and
                            entry.mode == item["mode"] and entry.mtime == item["mtime"], "Unexpected vendor member metadata")
                    found = True
                    with package.extractfile(entry) as source:
                        value = source.read()
                    require(len(value) == item["bytes"] and hashlib.sha256(value).hexdigest() == item["sha256"],
                            "Original bottle member content mismatch")
                    contents[path] = value
                require(found, "Verified vendor member missing from its original archive")
        parent, leaf = path.rsplit("/", 1)
        with volume.directory(parent) as fd:
            node = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        require(stat.S_ISREG(node.st_mode) and node.st_dev == volume.dev and node.st_nlink == 1 and
                node.st_size == item["bytes"], "Stopped source has an unexpected vendor member type or size")
        data = {"path": path, "kind": "file", "bytes": item["bytes"], "sha256": item["sha256"],
                "mode": stat.S_IMODE(node.st_mode), "uid": node.st_uid, "gid": node.st_gid, "flags": node.st_flags,
                "mtime_ns": node.st_mtime_ns, "aclSHA256": None, "xattrs": {}}
        origin = {k: v for k, v in item.items() if k != "kind"}
        rows[path] = {"path": path, "op": "upsert", "source": "verifiedBottle", "sourceProofType": "bottleMember", "nativeMetadata": data, "verifiedBottle": origin}
    members = {record["verifiedBottle"]["pathSHA256"]: record for record in rows.values()}
    for link in prefix_links:
        source = members[link["memberPathSHA256"]]
        origin = source["verifiedBottle"]
        path = link["path"]
        member = origin["member"]
        require(len(member.split("/", 2)) == 3 and path == PREFIX + "/" + member.split("/", 2)[2] and
                hashlib.sha256(path.encode()).hexdigest() == link["pathSHA256"] and path not in rows,
                "Prefix link path does not match the verified keg member")
        parent, leaf = posixpath.split(path)
        source_parent = posixpath.dirname(source["path"])
        witnesses = link["witnesses"]
        require(isinstance(witnesses, list) and witnesses and len(witnesses) == len(set(witnesses)), "Missing prefix link witnesses")
        for name in witnesses:
            require(safe_rel(name) and "/" not in name and not restricted([name]), "Invalid prefix link witness")
            neighbour = after[parent + "/" + name]
            target = source_parent + "/" + name
            require(neighbour["kind"] == "symlink" and target in after and
                    neighbour["link"] == posixpath.relpath(target, parent), "Verified keg link layout differs")
        target = posixpath.relpath(source["path"], parent)
        with volume.directory(parent) as fd:
            node = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        require(stat.S_ISLNK(node.st_mode) and node.st_dev == volume.dev and node.st_nlink == 1 and
                node.st_size == len(os.fsencode(target)), "Unexpected shape of package-derived prefix link")
        meta = {"path": path, "kind": "symlink", "link": target, "mode": stat.S_IMODE(node.st_mode),
                "uid": node.st_uid, "gid": node.st_gid, "flags": node.st_flags, "mtime_ns": node.st_mtime_ns,
                "aclSHA256": None, "xattrs": {}}
        rows[path] = {"path": path, "op": "upsert", "source": "verifiedBottle", "sourceProofType": "homebrewPrefixLink",
                      "derivedLinkTo": source["path"], "verifiedBottle": origin, "nativeMetadata": meta}
    return rows, contents


def export_fixtures(destination, contents):
    for relative, data in contents.items():
        target = destination / relative
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)
