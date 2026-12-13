import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from software_common import digest, regular_input, require, safe_rel

BREW = Path("/opt/homebrew")
CLT = Path("/Library/Developer/CommandLineTools")


def output(*command, env, cwd=None):
    return subprocess.check_output(command, env=env, cwd=cwd, text=True, stdin=subprocess.DEVNULL,
                                   timeout=300).strip()


def verified_file(path, record):
    with regular_input(path) as stream:
        require(os.fstat(stream.fileno()).st_size == record["bytes"] and digest(stream) == record["sha256"],
                "Software input differs from its manifest")
    return path


def stage_cache(source, target, record):
    verified_file(source, record)
    if target.exists() or target.is_symlink():
        verified_file(target, record)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with regular_input(source) as src, target.open("xb") as dst:
        shutil.copyfileobj(src, dst)
    verified_file(target, record)


def install_ruby(plan, inputs, env, out):
    home = Path(env["HOME"])
    sdk = output("/usr/bin/xcrun", "--show-sdk-path", env=env)
    require(re.fullmatch(r"/Library/Developer/CommandLineTools/SDKs/[a-zA-Z0-9.]+\.sdk", sdk), "Unexpected target SDK")
    darwin = re.match(r"[0-9]+", plan["target"]["build"]).group()
    deployment = plan["target"]["version"].split(".")[0] + ".0"
    triplet = "aarch64-apple-darwin" + darwin
    rbenv = home / ".rbenv"
    cache = BREW / "var/ruby-cache"
    env = dict(env, DEVELOPER_DIR=str(CLT), SDKROOT=sdk, MACOSX_DEPLOYMENT_TARGET=deployment,
               MAKE_OPTS=f"-j{plan['jobs']}", CC=f"{CLT}/usr/bin/clang -target arm64-apple-macos{deployment}",
               CXX=f"{CLT}/usr/bin/clang++ -target arm64-apple-macos{deployment}", RBENV_ROOT=str(rbenv),
               RUBY_BUILD_CACHE_PATH=str(cache), RUBY_BUILD_SKIP_MIRROR="1")
    here = Path(__file__).resolve().parent
    require(output("/bin/sh", here / "compile-control.sh", env=env) == "offline-target", "Compiler control failed")
    resolution = json.loads((inputs / "resolution.json").read_bytes())
    require(resolution["plan"] == plan and len(resolution["definitions"]) == len(plan["builds"]),
            "Ruby definitions differ from the plan")
    definitions = {d["path"]: d for d in resolution["definitions"]}
    probes = []
    for build in plan["builds"]:
        version = build["version"]
        tree = rbenv / "versions" / version
        require(not tree.exists() and not tree.is_symlink(), "Ruby destination exists")
        record = definitions["definitions/" + version]
        verified_file(inputs / record["path"], record)
        definition = verified_file(BREW / "share/ruby-build" / version, record).read_text()
        for entry in build["sources"]:
            name = entry["path"]
            require(Path(name).name == name and entry["sha256"] in definition, "Ruby build definition differs")
            stage_cache(inputs / name, cache / name, entry)
        options = f"--build={triplet} --host={triplet} --disable-install-doc --with-libyaml-dir={BREW}/opt/libyaml"
        environment = env.copy()
        if build.get("opensslFormula"):
            options += f" --with-openssl-dir={BREW}/opt/{build['opensslFormula']} --with-baseruby={BREW}/Library/Homebrew/vendor/portable-ruby/current/bin/ruby"
        else:
            environment["RUBY_BUILD_VENDOR_OPENSSL"] = "1"
        environment["RUBY_CONFIGURE_OPTS"] = options
        with (out / ("build-" + version + ".log")).open("x") as log:
            subprocess.run([BREW/"bin/rbenv", "install", "-v", version], env=environment, stdin=subprocess.DEVNULL,
                           stdout=log, stderr=subprocess.STDOUT, timeout=1800, check=True)
        report = json.loads(output(tree/"bin/ruby", here/"probe.rb", env=env))
        require(report["version"] == version and report["host"] in (triplet, "arm64-apple-darwin"+darwin)
                and report["platform"] in ("arm64-darwin"+darwin, "aarch64-darwin"+darwin)
                and all(report[k] for k in ("openssl", "psych", "zlib")), "Ruby runtime probe failed")
        probes.append(report)
    output(BREW/"bin/rbenv", "global", plan["defaultVersion"], env=env)
    output(BREW/"bin/rbenv", "rehash", env=env)
    require(output(rbenv/"shims/ruby", "-e", "print RUBY_VERSION", env=env) == plan["defaultVersion"],
            "Default Ruby differs from the plan")
    return {"probes":probes, "sdk":sdk}


def install_packages(plan, inputs, env, out):
    home = Path(env["HOME"])
    rbenv = home/".rbenv"
    ruby = rbenv/"versions"/plan["rubyVersion"]/"bin"
    node = BREW/"opt"/plan["nodeFormula"]/"bin"
    renv = dict(env, PATH=f"{ruby}:{env['PATH']}", RBENV_ROOT=str(rbenv))
    nenv = dict(env, PATH=f"{node}:{env['PATH']}", npm_config_cache=str(home/"Library/Caches/npm"),
                npm_config_prefix=str(BREW), npm_config_audit="false", npm_config_fund="false",
                npm_config_offline="true", npm_config_engine_strict="true", COREPACK_ENABLE_NETWORK="0")
    require(output(ruby/"ruby", "-e", "print RUBY_VERSION", env=renv) == plan["rubyVersion"], "Unexpected Ruby")
    versions = {"node":output(node/"node", "-p", "process.versions.node", env=nenv),
                "npm":output(node/"npm", "--version", env=nenv),
                "rubygems":output(ruby/"ruby", "-rrubygems", "-e", "print Gem::VERSION", env=renv)}
    require(versions == plan["runtimes"], "Package runtimes differ from plan")
    def installed():
        result = json.loads(output(node/"npm", "ls", "--global", "--json", "--depth=0", env=nenv))
        require(not result.get("problems"), "Broken global npm installation")
        return {name:info["version"] for name,info in result.get("dependencies", {}).items()}
    refs = [pkg["payload"] for pkg in [plan["bundler"], *plan["npm"]]]
    archives = [verified_file(inputs/ref["path"], ref) for ref in refs]
    output(ruby/"gem", "install", "--local", archives[0], "--no-document", env=renv)
    output(BREW/"bin/rbenv", "rehash", env=renv)
    bundler = plan["bundler"]["version"]
    require(output(rbenv/"shims/bundle", "--version", env=renv) in (bundler, "Bundler version "+bundler),
            "Bundler version differs")
    expected = installed()
    expected.update({pkg["name"]:pkg["version"] for pkg in plan["npm"]})
    output(node/"npm", "install", "--global", "--offline", "--omit=optional", "--foreground-scripts", *archives[1:], env=nenv)
    require(installed() == expected, "Global npm packages differ")
    probes = {}
    for item in plan["npm"]:
        name = item["name"]
        if name in ("pnpm", "yarn"):
            binary = BREW/"bin"/name
            require(output(binary, "--version", env=nenv) == item["version"], "Unexpected " + name + " version")
            with tempfile.TemporaryDirectory(prefix="miso-package-control-") as temp:
                (Path(temp)/"package.json").write_text('{"name":"offline-control","version":"1.0.0","private":true}')
                output(binary, "install", "--offline", "--ignore-scripts", env=nenv, cwd=temp)
            probes[name] = item["version"]
    return {"bundler":bundler, "globalNpm":expected, "offlineInstallControls":probes, "runtimes":versions}


def copy_checkout(source, destination, entries):
    require(entries and any(e["path"] == "." and e["kind"] == "directory" for e in entries), "Missing tap root")
    require(not destination.exists() and not destination.is_symlink(), "Tap checkout already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".miso-tap-", dir=destination.parent) as temp:
        staged = Path(temp) / "checkout"
        dirs = []
        for entry in sorted(entries, key=lambda item: (item["path"].count("/"), item["path"])):
            name = entry["path"]
            require(name == "." or safe_rel(name), "Unsafe tap member")
            src, dst = source / name, staged / name
            mode = entry["mode"]
            metadata = src.lstat()
            require(stat.S_IMODE(metadata.st_mode) == mode, "Source tap mode differs from the verified archive")
            if entry["kind"] == "directory":
                require(stat.S_ISDIR(metadata.st_mode), "Source tap directory changed")
                dst.mkdir(mode=0o700)
                dirs.append((dst, mode))
            elif entry["kind"] == "file":
                require(stat.S_ISREG(metadata.st_mode), "Source tap file changed")
                with regular_input(src) as a, dst.open("xb") as b:
                    shutil.copyfileobj(a, b)
                verified_file(dst, entry)
                dst.chmod(mode)
            else:
                require(entry["kind"] == "symlink" and stat.S_ISLNK(metadata.st_mode) and
                        os.readlink(src) == entry["link"], "Source tap alias changed")
                dst.symlink_to(entry["link"])
                os.lchmod(dst, mode)
                require(os.readlink(dst) == entry["link"], "Copied tap alias changed")
            if entry["kind"] != "directory":
                require(stat.S_IMODE(dst.lstat().st_mode) == mode, "Copied tap mode differs")
        for path, mode in reversed(dirs):
            path.chmod(mode)
            require(stat.S_IMODE(path.lstat().st_mode) == mode, "Copied tap directory mode differs")
        staged.rename(destination)


def install_taps(plan, inputs, env, out):
    brew = BREW / "bin/brew"
    cache = Path(env["HOME"]) / "Library/Caches/Homebrew"
    env = dict(env, HOMEBREW_CACHE=str(cache))
    archive = json.loads(verified_file(inputs/plan["archive"]["path"], plan["archive"]).read_bytes())
    def installed():
        lines = output(brew, "list", "--formula", "--versions", env=env).splitlines()
        return {line.split()[0]:" ".join(line.split()[1:]) for line in lines}
    expected = installed()
    revisions = {}
    for tap in plan["taps"]:
        owner, name = tap["name"].split("/")
        target = BREW/"Library/Taps"/owner/("homebrew-" + name)
        source = inputs/"resources"/tap["resource"]/tap["path"]
        resource, = [r for r in archive["resources"] if r["name"] == tap["resource"]]
        prefix = tap["path"] + "/"
        entries = [dict(e, path="." if e["path"] == tap["path"] else e["path"][len(prefix):])
                   for e in resource["entries"] if e["path"] == tap["path"] or e["path"].startswith(prefix)]
        copy_checkout(source, target, entries)
        git = [CLT/"usr/bin/git", "--no-optional-locks", "-c", "core.fsmonitor=false",
               "-c", "core.hooksPath=/dev/null", "-C", target]
        require(output(*git, "rev-parse", "HEAD", env=env) == tap["revision"] and
                not output(*git, "status", "--porcelain", "--untracked-files=all", env=env), "Tap checkout differs")
        revisions[tap["name"]] = tap["revision"]
        for formula in tap["formulas"]:
            name = formula["name"]
            require(name not in expected, "Tap formula is already installed")
            full = tap["name"] + "/" + name
            output(brew, "trust", "--formula", full, env=env)
            cached = Path(output(brew, "--cache", full, env=env))
            require(cached.parent == cache/"downloads", "Unexpected Homebrew download cache")
            record = formula["payload"]
            stage_cache(inputs/record["path"], cached, record)
            output(brew, "install", full, env=env)
            expected[name] = formula["version"] + ("_" + str(formula["revision"]) if formula["revision"] else "")
    require(installed() == expected and not output(brew, "missing", env=env), "Installed tap formulae differ")
    return {"tapRevisions":revisions, "installed":expected, "missing":""}
