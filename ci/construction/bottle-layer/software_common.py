import contextlib
import hashlib
import os
import stat
import json


GIT_CONFIGS = {".git/config", "Library/Taps/homebrew/homebrew-core/.git/config"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


@contextlib.contextmanager
def regular_input(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "Evidence must be a regular file")
        yield stream


def digest(stream):
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        h.update(chunk)
    return h.hexdigest()


def json_bytes(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "Duplicate JSON key")
            result[key] = value
        return result
    return json.loads(data, object_pairs_hook=unique)


def safe_rel(value):
    return isinstance(value, str) and value and not any(
        p in ("", ".", "..") for p in value.split("/")) and all(ord(c) >= 32 and ord(c) != 127 for c in value) and "\\" not in value


def entries(items):
    result = {}
    for item in items:
        name = item["path"]
        require((name == "." or safe_rel(name)) and name not in result, "Invalid inventory path")
        result[name] = item
    return result


def restricted(parts):
    for name in parts:
        name = name.lower()
        if name in {".git", ".ssh", ".gnupg", ".aws", ".docker", ".npmrc", ".netrc",
                    ".git-credentials", ".env", ".codex", ".claude", ".config"}:
            return True
        if name.startswith(".env.") or name.endswith((".keychain-db", ".p12", ".pfx")):
            return True
    return False
