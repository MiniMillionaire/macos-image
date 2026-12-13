import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ("26.6", "26.6.1")


def read_json(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4 * 1024**2:
        raise ValueError(f"Invalid receipt: {path}")
    return json.loads(path.read_bytes())


def output(*args):
    return subprocess.check_output(args, text=True, timeout=120).strip()


def pinned(repository, tag):
    if tag not in output("oras", "repo", "tags", repository).splitlines():
        return None
    digest = output("oras", "resolve", f"{repository}:{tag}")
    if not re.fullmatch("sha256:[0-9a-f]{64}", digest):
        raise ValueError(f"Invalid digest for {repository}:{tag}")
    reference = f"{repository}@{digest}"
    config = json.loads(output("oras", "manifest", "fetch-config", reference))
    return reference, config["config"]["Labels"]


def matches(labels, expected, reference):
    if any(labels.get("dev.macos-image." + key) != value for key, value in expected.items()):
        raise ValueError(f"Unexpected release identity or parent on {reference}")


def accepted_base(config, reference, publications):
    version = config.name
    for path in sorted(publications.glob(f"protected-{version}-base-*/publication.json")):
        receipt = read_json(path)
        if receipt["reference"] != reference:
            continue
        record = path.with_name("acceptance.json")
        accepted = read_json(record)
        if not (receipt["status"] == "published" and receipt["tag"] == version and
                receipt["anonymousManifestVerified"] is True and receipt["anonymousConfigVerified"] is True and
                receipt["acceptance"] == accepted and accepted["reviewAccepted"] is True and
                accepted["variant"] == "base" and accepted["target"] == read_json(config / "profile.json")["target"] and
                path.parent.name == f"protected-{version}-base-{accepted['constructionSHA256']}"):
            raise ValueError(f"Published receipt differs from accepted Base {reference}")
        subprocess.run(["jq", "-e", "--arg", "variant", "base", "-f", ROOT / "ci/acceptance/two-boot.jq", record],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run([sys.executable, "-B", ROOT / "ci/acceptance/stock_ca.py", record, config], check=True)
        return
    raise ValueError(f"No matching accepted Base publication receipt for {reference}")


def plan(publications, resolve=pinned, verify=accepted_base):
    parents = []
    rows = []
    for version in PROFILES:
        config = ROOT / "config/miso" / version
        profile = read_json(config / "profile.json")
        repo = profile["repository"]
        base = resolve(repo + "-base", version)
        if base is None:
            print(f"Waiting for the {version} Base publication.")
            continue
        ref, labels = base
        identity = {**profile["target"], "base-security-profile": profile["baseSecurityProfile"]}
        matches(labels, {**identity, "variant": "base", "publication-tag": version}, ref)
        verify(config, ref, publications)
        parents.append((config, repo, identity, ref))
    if len(parents) != len(PROFILES):
        return rows
    for config, repo, identity, parent in parents:
        xcode = read_json(config / "xcode-27.2.json")
        tag = f"{config.name}-xcode{xcode['version']}"
        for flavor, package in (("full", "xcode"), ("slim", "slim-xcode")):
            child = resolve(f"{repo}-{package}", tag)
            if child is not None:
                ref, labels = child
                matches(labels, {**identity, "parent": parent, "variant": "xcode", "publication-tag": tag,
                                 "xcode-flavor": flavor, "xcode-version": xcode["version"], "xcode-build": xcode["build"]}, ref)
                print(f"Already published {ref} ({tag}, {flavor}) from {parent}.")
                continue
            print(f"Queueing {tag} ({flavor}) from {parent}.")
            rows.append({"profile": config.name, "xcode": xcode["version"], "flavor": flavor, "digest": parent.split("@")[1]})
    return rows


if __name__ == "__main__":
    rows = plan(Path.home() / ".local/share/macos-image/publications")
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        print("matrix=" + json.dumps({"include": rows}, separators=(",", ":")), file=stream)
        print("ready=" + ("true" if rows else "false"), file=stream)
