#!/usr/bin/python3
import datetime
import hashlib
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile


CLIENT = "/usr/libexec/sshd-keygen-wrapper"
REPLAYD_SHA256 = "4b014b02abfb1ed74e0f4d209a52905c98e10cf0adfbde5c0a32a6f3ad2e0a72"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def output(*arguments):
    return subprocess.check_output(arguments, text=True, timeout=30).strip()


def write_preferences(home):
    parent = home / "Library/Group Containers/group.com.apple.replayd"
    require(parent.resolve() == parent, "Capture reminder directory contains a symlink")
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(parent.stat().st_uid == os.getuid(), "Capture reminder directory has another owner")
    path = parent / "ScreenCaptureApprovals.plist"
    require(not path.is_symlink() and (not path.exists() or path.is_file()),
            "Capture reminders are not a regular file")
    values = plistlib.loads(path.read_bytes()) if path.exists() else {}
    require(isinstance(values, dict), "Invalid capture reminders")
    approval = values.setdefault(CLIENT, {})
    require(isinstance(approval, dict), "Invalid SSH capture reminder")
    expires = datetime.datetime(2100, 1, 1)
    approval.update({
        "kScreenCaptureAlertableUsageCount": 1,
        "kScreenCaptureApprovalLastAlerted": expires,
        "kScreenCaptureApprovalLastUsed": expires,
        "kScreenCapturePrivacyHintDate": expires,
        "kScreenCapturePrivacyHintPolicy": 2592000,
    })
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(plistlib.dumps(values, fmt=plistlib.FMT_BINARY))
            os.fchmod(stream.fileno(), 0o600)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    require(plistlib.loads(path.read_bytes()) == values, "Capture reminder readback differs")


def configure():
    require(os.getuid() != 0, "Run as the guest account")
    home = Path.home()
    require(home == Path("/Users") / os.environ["GUEST_USERNAME"], "Unexpected guest home")
    require((os.environ["EXPECTED_VERSION"], os.environ["EXPECTED_BUILD"]) == ("15.8.3", "24H241"),
            "Capture reminders require a reviewed target")
    require(output("sw_vers", "-productVersion") == "15.8.3" and
            output("sw_vers", "-buildVersion") == "24H241", "Unexpected guest version")
    require(hashlib.sha256(Path("/usr/libexec/replayd").read_bytes()).hexdigest() == REPLAYD_SHA256,
            "Target capture implementation differs")
    granted = output("sudo", "-n", "sqlite3", "-readonly",
                     "/Library/Application Support/com.apple.TCC/TCC.db",
                     "SELECT count(*) FROM access WHERE service='kTCCServiceScreenCapture' "
                     "AND client='/usr/libexec/sshd-keygen-wrapper' AND client_type=1 AND auth_value=2;")
    require(granted == "1", "SSH screen capture permission is missing")
    write_preferences(home)
    print("Configured the existing SSH capture grant's reminder through 2100-01-01")


if __name__ == "__main__":
    configure()
