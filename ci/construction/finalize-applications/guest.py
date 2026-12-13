import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(args, timeout=180, check=True):
    return subprocess.run(args, check=check, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          text=True, timeout=timeout, env=dict(os.environ, LC_ALL="C"))


def read(path):
    return json.loads(path.read_bytes())


def verify(condition, message):
    if not condition:
        raise ValueError(message)


def save(output, doc):
    with output.open("x") as stream:
        json.dump(doc, stream, sort_keys=True, indent=2)
        stream.write("\n")


def text(*args):
    return run(args).stdout.strip()


def protections():
    sip = text("/usr/bin/csrutil", "status")
    auth = text("/usr/bin/csrutil", "authenticated-root", "status")
    verify(sip == "System Integrity Protection status: enabled." and auth.rstrip(".") == "Authenticated Root status: enabled",
           "Expected full SIP and authenticated root; observed " + sip + " / " + auth)
    return sip, auth


def verified_migration(doc, target):
    before, after = doc["beforeSHA256"], doc["afterSHA256"]
    def sha(value):
        return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)
    removed = (doc["projectScreenRecordingGrantRemoved"] is True and sha(before) and sha(after) and before != after)
    absent = (doc["projectScreenRecordingGrantRemoved"] is False and doc.get("priorProjectGrantAbsent") is True and
              before == after and (before is None or sha(before)))
    return (doc["target"] == target and bool(uuid.UUID(doc["dataVolumeUUID"])) and
            doc["otherPolicyPreserved"] is True and doc["readonlyVerified"] is True and (removed or absent))


def finalize(scratch, out, shared):
    inputs = scratch / "inputs"
    prepared = read(shared / "binding.json")
    recipe = read(inputs / "recipe.json")
    ca_inputs = read(shared / "certificate-inputs.json")
    verify(digest(shared / "certificate-inputs.json") == prepared["certificateInputsSHA256"] and
           ca_inputs["originalRecipeSHA256"] == prepared["source"]["recipeSHA256"] and
           digest(inputs / "recipe.json") == prepared["effectiveRecipeSHA256"] == ca_inputs["effectiveRecipeSHA256"] and
           prepared["plans"]["certificates"]["sha256"] == ca_inputs["effectivePlanSHA256"] and
           ca_inputs["detachedSnapshotVerified"] is True, "Wrong Base certificate recipe binding")
    target = {"version": text("/usr/bin/sw_vers", "-productVersion"), "build": text("/usr/bin/sw_vers", "-buildVersion")}
    verify(target == prepared["target"] == recipe["target"], "Wrong booted Base target")
    session = str(uuid.UUID(text("/usr/sbin/sysctl", "-n", "kern.bootsessionuuid")))
    (out / "boot-session").write_text(session + "\n")
    sip, auth = protections()
    print("Verified stock SIP and authenticated root", flush=True)
    migration = read(shared / "screen-policy-migration.json")
    migration_hash = digest(shared / "screen-policy-migration.json")
    verify(migration_hash == prepared["inheritedPolicyMigrationSHA256"] and verified_migration(migration, target),
           "Missing verified project policy removal")
    enabled = run(["/usr/bin/defaults", "read", "com.apple.Safari", "AllowRemoteAutomation"], check=False)
    safari_exit = None
    if enabled.stdout.strip() != "1":
        try:
            safari_exit = run(["/usr/bin/sudo", "-n", "/usr/bin/safaridriver", "--enable"], timeout=45, check=False).returncode
        except subprocess.TimeoutExpired:
            safari_exit = 124
    backup = json.loads(run(["/usr/bin/python3", "-B", shared / "time-machine-state.py"]).stdout)
    verify(backup["mode"] in ("explicitly-disabled", "unconfigured") and backup["configuredDestinations"] == 0 and
           backup["backupRunning"] is False, "Unexpected Time Machine state")
    security = {"schemaVersion":1, "stage":"security", "baseSecurityProfile":"stock-protections-no-screen-recording",
                "target":target, "bootSession":session, "sipEnabled":True, "authenticatedRootEnabled":True,
                "sipStatus":sip, "authenticatedRootStatus":auth, "screenRecordingPregrantApplied":False,
                "inheritedPolicyMigrationSHA256":migration_hash,
                "safariWebDriverEnabled":enabled.stdout.strip() == "1" or safari_exit == 0, "safariWebDriverExit":safari_exit,
                "timeMachineAutoBackup":False, "timeMachine":backup, "sourceApplicationCheckpointSHA256":prepared["source"]["applicationCheckpointSHA256"]}
    save(out / "security.json", security)
    prior = out / "security.json"
    miso = scratch / "miso"

    def install(stage, command, plan, sha, extra=()):
        nonlocal prior
        verify(digest(plan) == sha and protections() == (sip, auth), "Protection or stage plan changed")
        destination = scratch / (stage + "-logs")
        result = json.loads(run(["/usr/bin/sudo", "-n", miso, "base", *command, "--plan", plan, "--plan-sha256", sha,
                                 "--username", "admin", "--output", destination, *extra], timeout=1800).stdout)
        journal = json.loads(text("/usr/bin/sudo", "-n", "/bin/cat", destination / "journal.json"))
        verify(journal["status"] == "complete" and journal["result"] == result and
               str(uuid.UUID(result["bootSession"])) == session and result["baseComplete"] is False,
               "Incomplete guest journal for " + stage)
        details = result.get("details", result)
        verify(details["planSHA256"] == sha and details.get("plan", {}).get("target", target) == target,
               "Wrong result plan for " + stage)
        if stage == "settings":
            verify(set(result["indexingDisabled"]) == {"/","/System/Volumes/Data","/System/Volumes/Preboot"} and
                   result["serviceFiles"], "Setting verification incomplete")
        elif stage == "certificates":
            verify(result["defaultPythonFingerprintsVerified"] and result["verifiedSnapshotFiles"] > 0 and
                   details["targetOpenSSLVerified"] and details["targetPythonVerified"], "Missing CA checks")
        else:
            verify(all(details[key] for key in ("dependencyCheckPassed","linkageCheckPassed","rubyExtensionsVerified",
                                                "pythonTrustVerified")), "Incomplete cleanup checks")
        evidence = {"stage":stage, "target":target, "bootSession":session, "priorStageSHA256":digest(prior), "result":result}
        prior = out / (stage + ".json")
        save(prior, evidence)
        print("Verified " + stage, flush=True)
        return destination / "journal.json"

    r = prepared["plans"]
    install("settings", ["settings-guest"], inputs / r["settings"]["path"], r["settings"]["sha256"])
    plan = inputs / r["certificates"]["path"]
    cert_journal = install("certificates", ["ca", "install-guest"], plan, r["certificates"]["sha256"],
                           ["--inputs", plan.parent])
    cleanup = scratch / "cleanup-plan.json"
    cert_sha = text("/usr/bin/sudo", "-n", "/usr/bin/shasum", "-a", "256", cert_journal).split()[0]
    run(["/usr/bin/sudo", "-n", miso, "base", "cleanup-guest-plan", "--recipe", inputs / "recipe.json",
         "--inputs", inputs, "--certificate-journal", cert_journal, "--certificate-journal-sha256", cert_sha,
         "--output", cleanup])
    run(["/usr/bin/sudo", "-n", "/bin/chmod", "644", cleanup])
    install("cleanup", ["cleanup-guest"], cleanup, digest(cleanup))
    verify(protections() == (sip, auth), "System protections changed")


if __name__ == "__main__":
    finalize(*(Path(arg) for arg in sys.argv[1:]))
