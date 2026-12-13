#!/usr/bin/env python3
import argparse
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sys
import tempfile
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bottle-layer"))
from software_common import digest, json_bytes, regular_input, require, safe_rel
from stages import install_packages, install_ruby, install_taps, output


def pinned_json(path, sha, size=None):
    with regular_input(path) as stream:
        require(re.fullmatch(r"[0-9a-f]{64}", sha) and digest(stream) == sha, "Wrong digest for " + str(path))
        if size is not None:
            require(os.fstat(stream.fileno()).st_size == size, "Input size differs")
        stream.seek(0)
        return json_bytes(stream.read())


def rooted(workspace, name):
    require(safe_rel(name), "Invalid recipe path")
    path = workspace / name
    require(path.resolve(strict=True) == path, "Recipe input path contains a symlink")
    return path


def recipe_stage(workspace, recipe, name):
    require(recipe["schemaVersion"] == 1, "Unsupported recipe schema")
    stages = [item for item in recipe["steps"] if item["stage"] == name]
    require(len(stages) == 1, "Missing or duplicate recipe stage")
    record = stages[0]["files"]["plan"]
    inputs = rooted(workspace, stages[0]["directories"]["inputs"])
    plan = rooted(workspace, record["path"])
    require(inputs.is_dir() and plan == inputs / "plan.json", "Plan and stage inputs differ")
    return inputs, plan, record


def check_guest(recipe, env):
    require(os.geteuid() != 0 and pwd.getpwuid(os.getuid()).pw_name == recipe["username"], "Wrong build user")
    require(re.fullmatch(r"VirtualMac[0-9]+,[0-9]+", output("/usr/sbin/sysctl", "-n", "hw.model", env=env)) and
            output("/usr/sbin/sysctl", "-n", "kern.hv_vmm_present", env=env) == "1", "Expected a booted virtual Mac")
    actual = {"version":output("/usr/bin/sw_vers", "-productVersion", env=env),
              "build":output("/usr/bin/sw_vers", "-buildVersion", env=env)}
    require(recipe["target"] == actual, "Booted OS differs from recipe")
    routes = output("/usr/sbin/netstat", "-rn", "-f", "inet", env=env)
    require(not re.search(r"^default\s", routes, re.M), "Disconnect the factory network before installation")
    for interface in output("/sbin/ifconfig", "-l", env=env).split():
        if re.fullmatch(r"en[0-9]+", interface):
            state = output("/sbin/ifconfig", interface, env=env)
            require(not re.search(r"\binet6?\s", state), "Factory network interface is configured")
    return str(uuid.UUID(output("/usr/sbin/sysctl", "-n", "kern.bootsessionuuid", env=env)))


def main():
    parser = argparse.ArgumentParser(description="Install one pinned application stage inside a disconnected Base factory.")
    for name in ("workspace", "recipe", "miso", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--recipe-sha256", required=True)
    parser.add_argument("--miso-sha256", required=True)
    parser.add_argument("--stage", choices=("ruby", "packages", "taps", "gcm"), required=True)
    args = parser.parse_args()
    recipe = pinned_json(args.recipe, args.recipe_sha256)
    inputs, plan_path, record = recipe_stage(args.workspace.resolve(strict=True), recipe, args.stage)
    plan = pinned_json(plan_path, record["sha256"], record["bytes"])
    require(plan["target"] == recipe["target"], "Plan and recipe targets differ")
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    env = {"HOME":str(home), "USER":recipe["username"], "LOGNAME":recipe["username"],
           "PATH":"/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL":"C",
           "HOMEBREW_NO_AUTO_UPDATE":"1", "HOMEBREW_NO_ANALYTICS":"1", "HOMEBREW_NO_INSTALL_FROM_API":"1",
           "HOMEBREW_NO_ENV_HINTS":"1", "HOMEBREW_NO_INSTALL_CLEANUP":"1", "HOMEBREW_NO_BOOTSNAP":"1",
           "GIT_CONFIG_NOSYSTEM":"1", "GIT_CONFIG_GLOBAL":"/dev/null", "GIT_OPTIONAL_LOCKS":"0"}
    boot = check_guest(recipe, env)
    with tempfile.TemporaryDirectory(prefix="miso-software-command-", dir="/private/tmp") as scratch:
        miso = Path(scratch) / "miso"
        with regular_input(args.miso) as source, miso.open("xb") as dest:
            shutil.copyfileobj(source, dest)
        with regular_input(miso) as stream:
            require(digest(stream) == args.miso_sha256, "MISO binary digest differs")
        miso.chmod(0o700)
        install_stage(args, recipe, plan, inputs, plan_path, record, miso, env, boot)


def install_stage(args, recipe, plan, inputs, plan_path, record, miso, env, boot):
    output("/usr/bin/codesign", "--verify", "--strict", miso, env=env)
    verify = [miso, "base", args.stage, "verify", "--plan", plan_path, "--inputs", inputs]
    require(json.loads(output(*verify, env=env)) == plan, "MISO verified a different plan")
    if args.stage == "gcm":
        help_text = output(miso, "base", "gcm", "install-guest", "--help", env=env)
        require(re.search(r"^USAGE: miso base gcm install-guest(?:\s|$)", help_text, re.M),
                "Pinned MISO release lacks base gcm install-guest")
    out = args.output.resolve()
    out.mkdir(mode=0o700)
    if args.stage == "gcm":
        local = Path(tempfile.mkdtemp(prefix="miso-factory-gcm-", dir="/private/tmp"))
        result = json.loads(output("/usr/bin/sudo", "-n", miso, "base", "gcm", "install-guest",
                                "--plan", plan_path, "--plan-sha256", record["sha256"], "--inputs", inputs,
                                "--output", local / "gcm", "--username", recipe["username"], env=env))
        require(result["plan"] == plan and result["planSHA256"] == record["sha256"] and
                str(uuid.UUID(result["bootSession"])) == boot and result["caskRegistrationVerified"] and
                result["gitConfigurationVerified"] and not result["packagePostinstallExecuted"] and
                not result["vendorPackageReceiptInstalled"], "GCM result differs from the verified plan")
    else:
        install = {"ruby":install_ruby, "packages":install_packages, "taps":install_taps}[args.stage]
        result = install(plan, inputs, env, out)
    require(pinned_json(plan_path, record["sha256"], record["bytes"]) == plan and
            json.loads(output(*verify, env=env)) == plan, "Stage inputs changed")
    receipt = {"stage":args.stage, "target":recipe["target"], "bootSession":boot, "username":recipe["username"],
               "recipeSHA256":args.recipe_sha256, "planSHA256":record["sha256"], "misoSHA256":args.miso_sha256,
               "result":result, "baseComplete":False}
    with (out / "result.json").open("x") as stream:
        json.dump(receipt, stream, indent=2, sort_keys=True)
        stream.write("\n")


if __name__ == "__main__":
    main()
