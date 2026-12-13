import json
import os
from pathlib import Path
import subprocess
import sys

def run(*args):
    return subprocess.check_output(args, text=True, stdin=subprocess.DEVNULL, timeout=180).strip()


def verify(recipe, workspace):
    expected = {s["stage"]:json.loads((workspace/s["files"]["plan"]["path"]).read_bytes())
                for s in recipe["steps"] if s["stage"] in ("ruby","packages","taps","gcm")}
    target = {"version":run("/usr/bin/sw_vers","-productVersion"),"build":run("/usr/bin/sw_vers","-buildVersion")}
    if target != recipe["target"] or any(p["target"] != target for p in expected.values()):
        raise ValueError("Cold OS and verified plans differ")
    prefix = Path("/opt/homebrew")
    rubies = Path.home()/".rbenv/versions"
    probes = []
    for item in expected["ruby"]["builds"]:
        result = json.loads(run(rubies/item["version"]/"bin/ruby", Path(__file__).parent/"guest-software/probe.rb"))
        if result["version"] != item["version"] or not all(result[k] for k in ("openssl","psych","zlib")):
            raise ValueError("Cold Ruby probe failed")
        probes.append(result)
    packages = expected["packages"]
    ruby = rubies/packages["rubyVersion"]/"bin"
    node = prefix/"opt"/packages["nodeFormula"]/"bin"
    os.environ.update(PATH=f"{ruby}:{node}:/opt/homebrew/bin:/usr/bin:/bin", npm_config_offline="true",
                      HOMEBREW_NO_AUTO_UPDATE="1", HOMEBREW_NO_ANALYTICS="1", HOMEBREW_NO_INSTALL_FROM_API="1")
    bundler = run(ruby/"bundle","--version").removeprefix("Bundler version ")
    tools = {p["name"]:run(prefix/"bin"/p["name"],"--version") for p in packages["npm"] if p["name"] in ("yarn","pnpm")}
    if bundler != packages["bundler"]["version"] or tools != {p["name"]:p["version"] for p in packages["npm"] if p["name"] in ("yarn","pnpm")}:
        raise ValueError("Cold language package versions differ")
    formulae = {r.split()[0]:" ".join(r.split()[1:]) for r in run(prefix/"bin/brew","list","--formula","--versions").splitlines()}
    revisions = {}
    for tap in expected["taps"]["taps"]:
        owner, name = tap["name"].split("/")
        repo = prefix/"Library/Taps"/owner/("homebrew-"+name)
        revisions[tap["name"]] = run("/usr/bin/git","--no-optional-locks","-C",repo,"rev-parse","HEAD")
        if revisions[tap["name"]] != tap["revision"]:
            raise ValueError("Cold tap revision differs")
        for f in tap["formulas"]:
            if formulae.get(f["name"]) != f["version"]+("_"+str(f["revision"]) if f["revision"] else ""):
                raise ValueError("Cold tap version differs")
    if run(prefix/"bin/brew","missing"):
        raise ValueError("Cold Homebrew dependencies are missing")
    gcm = run("/usr/local/bin/git-credential-manager","--version")
    if gcm.split("+")[0] != expected["gcm"]["version"] or run(prefix/"bin/brew","list","--cask","--versions","git-credential-manager") != "git-credential-manager "+expected["gcm"]["version"]:
        raise ValueError("Cold GCM version or cask differs")
    run("/usr/bin/codesign","--verify","--strict","/usr/local/share/gcm-core/git-credential-manager")
    helper = subprocess.check_output(["/usr/bin/git","config","--global","--null","--get-all","credential.helper"])
    if helper != b"\x00/usr/local/share/gcm-core/git-credential-manager\x00" or run("/usr/bin/git","config","--global","--get-all","credential.https://dev.azure.com.useHttpPath") != "true":
        raise ValueError("Cold GCM configuration differs")
    return {"target":target,"rubies":probes,"bundler":bundler,"tools":tools,"tapRevisions":revisions,
            "installed":formulae,"gcm":gcm,"gitConfigurationVerified":True}


if __name__ == "__main__":
    print(json.dumps(verify(json.loads(Path(sys.argv[1]).read_bytes()), Path(sys.argv[2])), sort_keys=True))
