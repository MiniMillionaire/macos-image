import os
import plistlib
import shlex
import subprocess
import tempfile
from pathlib import Path

project = Path(__file__).resolve().parents[1]
checks = project / "scripts/guest/post-upgrade/sequoia-15.sh"
with tempfile.TemporaryDirectory(prefix="sequoia-upgrade-checks-") as temporary:
    root = Path(temporary)
    binary = root / "bin"
    binary.mkdir()
    commands = {
        "sudo": '''#!/bin/bash
set -euo pipefail
[[ "$1" == -n && "$2" == plutil ]]
shift
args=("$@")
last=$((${#args[@]} - 1))
[[ "${args[$last]}" == '/Library/Application Support/CrashReporter/DiagnosticMessagesHistory.plist' ]]
args[$last]=$TEST_HISTORY
exec "${args[@]}"
''',
        "defaults": '''#!/bin/bash
[[ "$*" == 'read com.apple.SetupAssistant MiniBuddyLaunchReason' ]] || exit 1
printf '%s\\n' "${TEST_REASON:-5}"
''',
        "pgrep": '#!/bin/bash\nprintf "%s\\n" "${TEST_PID:-123}"\n',
        "log": '#!/bin/bash\nprintf "%s\\n" "$TEST_PANE"\n',
        "osascript": '#!/bin/bash\ncat >/dev/null\n[[ ${TEST_WINDOW_VALID:-true} == true ]]\n',
    }
    for name, content in commands.items():
        executable = binary / name
        executable.write_text(content)
        executable.chmod(0o755)
    history = root / "history.plist"
    environment = os.environ | {
        "PATH": str(binary) + ":" + os.environ["PATH"],
        "TEST_HISTORY": str(history),
        "TEST_PANE": "Making pane visible: DiagnosticsAndUsage",
        "EXPECTED_VERSION": "15.8.3",
        "EXPECTED_BUILD": "24H241",
    }
    cases = [
        ("unset", {}, {}, True),
        ("partial", {"ThirdPartyDataSubmit": False}, {}, True),
        ("disabled", {"AutoSubmit": False, "ThirdPartyDataSubmit": False}, {}, True),
        ("apple-enabled", {"AutoSubmit": True}, {}, False),
        ("developer-enabled", {"ThirdPartyDataSubmit": True}, {}, False),
        ("unexpected-pane", {}, {"TEST_PANE": "Making pane visible: FileVault"}, False),
        ("unexpected-reason", {}, {"TEST_REASON": "0"}, False),
        ("multiple-processes", {}, {"TEST_PID": "123\n456"}, False),
        ("unexpected-window", {}, {"TEST_WINDOW_VALID": "false"}, False),
        ("wrong-major", {}, {"EXPECTED_VERSION": "26.7.1", "EXPECTED_BUILD": "25G241"}, False),
        ("invalid-plist", b"not a plist", {}, False),
    ]
    for name, preferences, overrides, accepted in cases:
        history.write_bytes(plistlib.dumps(preferences) if isinstance(preferences, dict) else preferences)
        before = history.read_bytes()
        result = subprocess.run(
            ["/bin/bash", "-c", "source " + shlex.quote(str(checks)) + "; verify_pending_setup"],
            env=environment | overrides, capture_output=True, text=True,
        )
        assert (result.returncode == 0) == accepted, (name, result.stdout, result.stderr)
        assert history.read_bytes() == before
print("Sequoia pending setup: eleven cases passed; consent, page and window checks preserved.")
