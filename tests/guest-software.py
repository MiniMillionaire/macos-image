import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LOCATION = ROOT/"ci/construction/guest-software"
sys.path.insert(0, str(LOCATION))
spec = importlib.util.spec_from_file_location("guest_build", LOCATION/"run.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
from stages import copy_checkout
import consume


class GuestSoftwareTests(unittest.TestCase):
    def test_recipe_pins_and_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            inputs = root/"continued/taps"
            inputs.mkdir(parents=True)
            plan = inputs/"plan.json"
            raw = b'{"target":{"version":"26.6.1","build":"25G76"}}'
            plan.write_bytes(raw)
            record = {"path":"continued/taps/plan.json", "sha256":hashlib.sha256(raw).hexdigest(), "bytes":len(raw)}
            step = {"stage":"taps", "directories":{"inputs":"continued/taps"}, "files":{"plan":record}}
            recipe = {"schemaVersion":1, "steps":[step]}
            self.assertEqual(runner.recipe_stage(root, recipe, "taps"), (inputs,plan,record))
            self.assertEqual(runner.pinned_json(plan, record["sha256"], len(raw)), json.loads(raw))
            with self.assertRaises(ValueError):
                runner.pinned_json(plan, "0"*64)
            with self.assertRaises(ValueError):
                runner.recipe_stage(root, dict(recipe, steps=[step,step]), "taps")
            (root/"alias").symlink_to(inputs, target_is_directory=True)
            for bad in ("alias", "../continued/taps"):
                with self.assertRaises(ValueError):
                    runner.recipe_stage(root, dict(recipe, steps=[dict(step, directories={"inputs":bad})]), "taps")

    def test_guest_identity_and_network(self):
        recipe = {"username":"admin", "target":{"version":"26.6.1","build":"25G76"}}
        answers = {
            ("hw.model",):"VirtualMac2,1", ("kern.hv_vmm_present",):"1",
            ("-productVersion",):"26.6.1", ("-buildVersion",):"25G76", ("inet",):"",
            ("-l",):"lo0 en0", ("en0",):"en0: flags=0", ("kern.bootsessionuuid",):"c3dc7bd6-c5fb-4a51-b124-faad0e010002",
        }
        def answer(*argv, env):
            return answers[(argv[-1],)]
        with patch.object(runner.os, "getuid", return_value=501), patch.object(runner.os, "geteuid", return_value=501), \
             patch.object(runner.pwd, "getpwuid") as account, patch.object(runner, "output", side_effect=answer):
            account.return_value.pw_name = "admin"
            self.assertEqual(runner.check_guest(recipe, {}), answers[("kern.bootsessionuuid",)])
            for key, wrong in (("hw.model","Mac17,8"), ("-buildVersion","25G72"),
                               ("en0","en0: flags=1\n inet6 fe80::1%en0"), ("inet","default 192.0.2.1 UGSc en0")):
                with self.subTest(key=key), patch.dict(answers, {(key,):wrong}), self.assertRaises(ValueError):
                    runner.check_guest(recipe, {})

    def test_gcm_binding_and_private_journal(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            plan = {"target":{"version":"26.6.1", "build":"25G76"}}
            file = root/"plan.json"
            file.write_text(json.dumps(plan))
            record = {"sha256":hashlib.sha256(file.read_bytes()).hexdigest(), "bytes":file.stat().st_size}
            recipe = {"target":plan["target"], "username":"admin"}
            session = "c3dc7bd6-c5fb-4a51-b124-faad0e010002"
            result = {"plan":plan,"planSHA256":record["sha256"],"bootSession":session,
                      "caskRegistrationVerified":True,"gitConfigurationVerified":True,
                      "packagePostinstallExecuted":False,"vendorPackageReceiptInstalled":False}
            app = SimpleNamespace(stage="gcm", output=root/"out", recipe_sha256="a"*64, miso_sha256="b"*64)
            def execute(*args, env):
                if args[0] == "/usr/bin/sudo":
                    self.assertEqual(args[1:6], ("-n", "miso", "base", "gcm", "install-guest"))
                    self.assertEqual(args[args.index("--output")+1], root/"local/gcm")
                    return json.dumps(result)
                if args[-1] == "--help":
                    return help_text
                if args[0] == "miso":
                    return json.dumps(plan)
                return ""
            with patch.object(runner, "output", side_effect=execute), \
                 patch.object(runner.tempfile, "mkdtemp", return_value=str(root/"local")):
                help_text = "USAGE: miso base gcm <subcommand>"
                with self.assertRaisesRegex(ValueError, "Pinned MISO release lacks"):
                    runner.install_stage(app, recipe, plan, root, file, record, "miso", {}, session)
                self.assertFalse(app.output.exists())
                help_text = "USAGE: miso base gcm install-guest --plan <plan>"
                runner.install_stage(app, recipe, plan, root, file, record, "miso", {}, session)
                receipt = json.loads((app.output/"result.json").read_bytes())
                self.assertEqual(receipt["result"], result)
                self.assertEqual(list(app.output.iterdir()), [app.output/"result.json"])
                app.output = root/"failed"
                result["vendorPackageReceiptInstalled"] = True
                with self.assertRaisesRegex(ValueError, "GCM result"):
                    runner.install_stage(app, recipe, plan, root, file, record, "miso", {}, session)
                self.assertFalse((app.output/"result.json").exists())

    def test_application_checkpoint_reuse_and_tampering(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            binding = {"checkpointSHA256":"1"*64, "implementationSHA256":"2"*64}
            def build(job):
                for subdir in ("share","factory","cold"):
                    (job/subdir).mkdir()
                (job/"share/workspace.sparseimage").write_bytes(b"carrier")
                (job/"cold/runtime.json").write_text("{}")
                for stage in consume.STAGES:
                    (job/"factory"/(stage+".json")).write_text(stage)
                return {"carrierStamp":list(consume.stamp(job/"share/workspace.sparseimage")[1:]),
                        "coldRuntimeSHA256":consume.file_hash(job/"cold/runtime.json"),
                        "stages":{s:consume.file_hash(job/"factory"/(s+".json")) for s in consume.STAGES}}
            marker = consume.continue_once(root, "local-100-1", binding, False, build)
            duplicate = lambda job: self.fail("Duplicated a completed build")
            self.assertEqual(consume.continue_once(root, "101-1", binding, False, duplicate), marker)
            for field in ("checkpointSHA256","implementationSHA256"):
                with self.assertRaises(ValueError):
                    consume.continue_once(root, "102-1", dict(binding, **{field:"3"*64}), False, duplicate)
            (marker.parent/"local-100-1/cold/runtime.json").write_text("changed")
            with self.assertRaises(ValueError):
                consume.continue_once(root, "103-1", binding, False, duplicate)

    def test_incomplete_application_requires_explicit_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root/"applications/101-1").mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "incomplete"):
                consume.continue_once(root, "102-1", {}, False, lambda job: self.fail("Unexpected rebuild"))

    def test_bottle_producer_event_is_bound(self):
        run = {"id":11,"run_attempt":2,"path":".github/workflows/bottle-checkpoint.yml","event":"workflow_run",
               "head_branch":"main","repository":{"full_name":"MiniMillionaire/macos-image"},
               "head_repository":{"full_name":"MiniMillionaire/macos-image"},"status":"completed","conclusion":"success",
               "actor":{"login":"cocoa-xu"},"triggering_actor":{"login":"cocoa-xu"},"head_sha":"a"*40}
        check = lambda r: consume.upstream.check_run(r, 11, 2, "cocoa-xu", run["path"], ("workflow_run","workflow_dispatch"))
        check(run)
        for change in ({"path":".github/workflows/pull-request.yml"},{"event":"pull_request"},{"conclusion":"failure"},
                       {"run_attempt":1},{"head_branch":"topic"},{"triggering_actor":{"login":"another"}}):
            with self.assertRaises(ValueError):
                check(dict(run, **change))

    @unittest.skipUnless(sys.platform == "darwin", "Mac symlink mode semantics")
    def test_authenticated_tap_alias_modes(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            source = work/"source"
            source.mkdir(mode=0o755)
            for name in ("Aliases", "Formula"):
                (source/name).mkdir(mode=0o755)
            (source/"Formula/tool.rb").write_bytes(b"tool")
            link = source/"Aliases/tool"
            link.symlink_to("../Formula/tool.rb")
            for mode in (0o700, 0o755):
                os.lchmod(link, mode)
                entries = [{"path":p, "kind":"directory", "mode":stat.S_IMODE((source/p).stat().st_mode)}
                           for p in (".","Aliases","Formula")]
                entries += [{"path":"Formula/tool.rb", "kind":"file", "bytes":4, "sha256":hashlib.sha256(b"tool").hexdigest(),
                             "mode":stat.S_IMODE((source/"Formula/tool.rb").stat().st_mode)},
                            {"path":"Aliases/tool","kind":"symlink","link":"../Formula/tool.rb","mode":mode}]
                target = work/("result-"+str(mode))
                copy_checkout(source, target, entries)
                self.assertEqual(stat.S_IMODE((target/"Aliases/tool").lstat().st_mode), mode)
                self.assertEqual(os.readlink(target/"Aliases/tool"), "../Formula/tool.rb")
                self.assertEqual((target/"Formula/tool.rb").read_bytes(), b"tool")
                entries[-1]["mode"] ^= 0o055
                with self.assertRaisesRegex(ValueError, "Source tap mode"):
                    copy_checkout(source, work/"rejected", entries)
                self.assertFalse((work/"rejected").exists())


if __name__ == "__main__":
    unittest.main()
