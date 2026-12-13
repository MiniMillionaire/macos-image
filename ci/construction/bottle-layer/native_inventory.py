import ctypes as C
import errno
import hashlib
import json
import os
import stat

from software_common import GIT_CONFIGS, digest, regular_input, require, restricted
from software_volume import Volume

lib = C.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
cpath = C.c_char_p
ptr = C.c_void_p
size = C.c_size_t

def function(name, kind, arguments):
    f = getattr(lib, name)
    f.restype, f.argtypes = kind, arguments
    return f

listx = function("listxattr", C.c_ssize_t, [cpath, ptr, size, C.c_int])
getx = function("getxattr", C.c_ssize_t, [cpath, cpath, ptr, size, C.c_uint32, C.c_int])
getacl = function("acl_get_link_np", ptr, [cpath, C.c_int])
getentry = function("acl_get_entry", C.c_int, [ptr, C.c_int, C.POINTER(ptr)])
acltext = function("acl_to_text", ptr, [ptr, C.POINTER(C.c_ssize_t)])
free = function("acl_free", C.c_int, [ptr])
PREFIX = "opt/homebrew"
TRUST = "Users/admin/.homebrew"
GIT = {PREFIX + "/" + name for name in GIT_CONFIGS}

def digest_bytes(value):
    return hashlib.sha256(value).hexdigest()

def digest_file(path):
    with regular_input(path) as stream:
        return digest(stream)


def metadata(path):
    binary = os.fsencode(path); n = listx(binary, None, 0, 1)
    require(0 <= n <= 2**20, "Cannot list extended attributes")
    attrs = {}
    if n:
        result = C.create_string_buffer(n)
        require(listx(binary, result, n, 1) == n, "Extended attribute list changed")
        for key in sorted(result.raw.rstrip(b"\0").split(b"\0")):
            length = getx(binary,key,None,0,0,1)
            require(0 <= length <= 256*2**20,"Cannot size extended attribute")
            data = C.create_string_buffer(max(1,length))
            require(getx(binary,key,data,length,0,1) == length,"Cannot read extended attribute")
            attrs[key.decode()] = {"bytes":length,"sha256":digest_bytes(data.raw[:length])}
    acl = getacl(binary,0x100)
    if not acl:
        require(C.get_errno() == errno.ENOENT,"Cannot read ACL")
        return attrs, None
    try:
        entry = ptr()
        rc = getentry(acl, 0, C.byref(entry))
        if rc < 0:
            require(C.get_errno() in (errno.EINVAL,errno.ENOENT),"Could not query ACL")
            return attrs,None
        if not entry: return attrs,None
        length=C.c_ssize_t(); value=acltext(acl,C.byref(length))
        require(value and 0 <= length.value <= 2**20,"Could not serialize ACL")
        try: return attrs,digest_bytes(C.string_at(value,length.value))
        finally: free(value)
    finally: free(acl)

def inventory(base, out):
    volume = Volume(base)
    seen = {}
    totals = {"entries": 0, "files": 0, "directories": 0, "links": 0, "restrictedRoots": 0, "restrictedRootHashes": []}

    def record(relative, pinned_config=False):
        path = volume.path / relative
        info = path.lstat()
        require(info.st_dev == volume.dev, "Software tree crosses a volume")
        if stat.S_ISREG(info.st_mode):
            kind = "file"
        elif stat.S_ISDIR(info.st_mode):
            kind = "directory"
        elif stat.S_ISLNK(info.st_mode):
            kind = "symlink"
        else:
            raise ValueError("Unsupported software node")
        if restricted([path.name]) and not pinned_config:
            totals["restrictedRoots"] += 1
            totals["restrictedRootHashes"].append({"pathSHA256": digest_bytes(os.fsencode(relative)), "kind": kind})
            return
        if relative.startswith(TRUST + "/"):
            require(relative in {TRUST + "/trust.json", TRUST + "/trust.json.lock"}, "Unexpected user trust data")
        attrs, acl = metadata(path)
        row = {"path": relative, "kind": kind, "uid": info.st_uid, "gid": info.st_gid, "mode": stat.S_IMODE(info.st_mode),
               "flags": info.st_flags, "mtime_ns": info.st_mtime_ns, "xattrs": attrs, "aclSHA256": acl}
        if kind == "file":
            if info.st_nlink > 1:
                row["hardlinkGroup"] = seen.setdefault(info.st_ino, relative)
                row["linkCount"] = info.st_nlink
            row.update(bytes=info.st_size, sha256=digest_file(path))
            totals["files"] += 1
        elif kind == "symlink":
            row["link"] = os.readlink(path)
            totals["links"] += 1
        else:
            totals["directories"] += 1
        out.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
        totals["entries"] += 1
        if kind == "directory":
            for leaf in sorted(os.listdir(path)):
                record(relative + "/" + leaf)

    try:
        with volume.directory(PREFIX):
            record(PREFIX)
        for relative in sorted(GIT):
            with volume.directory(relative.rsplit("/", 1)[0]):
                record(relative, pinned_config=True)
        with volume.directory("Users/admin") as home:
            try:
                info = os.stat(".homebrew", dir_fd=home, follow_symlinks=False)
            except FileNotFoundError:
                return totals
            require(stat.S_ISDIR(info.st_mode) and info.st_dev == volume.dev, "Unsafe Homebrew trust directory")
            record(TRUST)
        return totals
    finally:
        os.close(volume.fd)
