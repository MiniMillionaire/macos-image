import importlib.util
import os
from pathlib import Path
import plistlib
import tempfile


project = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "capture_reminder", project / "scripts/guest/configure-capture-reminder.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

with tempfile.TemporaryDirectory(prefix="capture-reminder-") as temporary:
    root = Path(temporary).resolve()
    home = root / "home"
    parent = home / "Library/Group Containers/group.com.apple.replayd"
    parent.mkdir(parents=True)
    path = parent / "ScreenCaptureApprovals.plist"
    other = {"unrelated.app": {"preserved": True}, module.CLIENT: {"unknownField": 42}}
    path.write_bytes(plistlib.dumps(other))
    module.write_preferences(home)
    result = plistlib.loads(path.read_bytes())
    assert result["unrelated.app"] == other["unrelated.app"]
    assert result[module.CLIENT]["unknownField"] == 42
    assert result[module.CLIENT]["kScreenCapturePrivacyHintDate"].year == 2100
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.stat().st_uid == os.getuid()
    first = path.read_bytes()
    module.write_preferences(home)
    assert path.read_bytes() == first

    for invalid in ([], {module.CLIENT: []}):
        path.write_bytes(plistlib.dumps(invalid))
        before = path.read_bytes()
        try:
            module.write_preferences(home)
        except RuntimeError:
            pass
        else:
            raise AssertionError("Invalid preferences were accepted")
        assert path.read_bytes() == before

    path.unlink()
    target = root / "preserved.plist"
    target.write_bytes(plistlib.dumps(other))
    path.symlink_to(target)
    try:
        module.write_preferences(home)
    except RuntimeError:
        pass
    else:
        raise AssertionError("Symlink preferences were accepted")
    assert plistlib.loads(target.read_bytes()) == other

print("Capture reminders preserve unrelated entries, reject unsafe files and remain idempotent.")
