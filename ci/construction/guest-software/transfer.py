import hashlib
import json
from pathlib import Path
import subprocess
import sys


def unpack(shared, workspace):
    recipe = json.loads((workspace/"recipe.json").read_bytes())
    for name in ("ruby", "packages", "taps", "gcm"):
        step, = [s for s in recipe["steps"] if s["stage"] == name]
        relative = Path(step["directories"]["inputs"])
        if relative.parts not in (("software", name), ("continued", "software", name)):
            raise ValueError("Unexpected software input layout")
        archive = shared / (name + ".pax")
        digest = hashlib.sha256()
        with archive.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != (shared/(name+".sha256")).read_text().strip():
            raise ValueError("Software transfer digest differs")
        destination = workspace / relative
        destination.mkdir(parents=True)
        subprocess.run(["/usr/bin/tar", "-xpf", archive, "--no-mac-metadata", "--no-acls", "--no-xattrs",
                        "--no-fflags", "-C", destination], check=True)


if __name__ == "__main__":
    unpack(Path(sys.argv[1]), Path(sys.argv[2]))
