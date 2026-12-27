#!/bin/bash
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd -P)
validate_request() {
  if [[ "$1" == 26.7.5 ]]; then
    case "$2" in shrink|native-finalize|inspect-privacy|xcode-grow|xcode-slim) return 0 ;; *) return 1 ;; esac
  fi
  case "$1" in 26.6|26.6.1) ;; *) return 1 ;; esac
  case "$2" in bootstrap|bottles|shrink|restore-stock-policy|xcode-grow|xcode-slim) ;; *) return 1 ;; esac
}

if [[ ${1:-} == guest ]]; then
  [[ $(id -u) == 0 ]]
  version=$2
  operation=$3
  validate_request "$version" "$operation"
  share='/Volumes/My Shared Files/control'
  case "$operation" in
    shrink) exec /bin/bash "$root/ci/shrink-image.sh" "$share/image" "$share/disk-shrink.json" ;;
    xcode-grow) exec /usr/bin/python3 "$root/ci/grow-tart-image.py" "$share/image/disk.img" 220000000000 ;;
    restore-stock-policy) exec /bin/bash "$root/ci/restore-stock-policy.sh" "$version" "$share" ;;
    native-finalize) exec /bin/bash "$root/ci/native-finalize.sh" guest "$version" ;;
    inspect-privacy) exec /usr/bin/python3 "$root/ci/acceptance/stock-privacy.py" "$share/image/disk.img" ;;
  esac
  scratch=$(mktemp -d /private/tmp/miso-bootstrap.XXXXXXXX)
  volume="$scratch/workspace"
  mkdir -m 700 "$volume"
  attached=false
  finish() {
    local status=$?
    if [[ "$attached" == true ]]; then hdiutil detach "$volume" > "$share/guest-detach.log" || status=1; fi
    rmdir "$volume" "$scratch" || status=1
    exit "$status"
  }
  trap finish EXIT
  hdiutil attach -readwrite -nobrowse -owners on -mountpoint "$volume" -plist "$share/workspace.sparseimage" > "$share/guest-attach.plist"
  attached=true
  /bin/bash "$root/ci/guest-$operation.sh" "$version" "$volume/work" "$share"
  /bin/sync
  exit 0
fi

[[ $(id -u) != 0 ]]
version=$1
operation=${5:?Missing builder operation}
validate_request "$version" "$operation"
job=$(cd "${2:?Missing private job directory}" && pwd -P)
fixture=$(cd "${3:?Missing enrolled builder fixture}/guest" && pwd -P)
inputs=$(cd "${4:?Missing read-only inputs}" && pwd -P)
if [[ "$operation" == native-finalize ]]; then
  [[ -f "$job/share/tart/vms/candidate/disk.img" && ! -L "$job/share/tart/vms/candidate/disk.img" ]]
elif [[ "$operation" == shrink || "$operation" == restore-stock-policy || "$operation" == xcode-grow || "$operation" == inspect-privacy ]]; then
  [[ -f "$job/share/image/disk.img" && ! -L "$job/share/image/disk.img" ]]
else
  [[ -f "$job/share/workspace.sparseimage" && ! -L "$job/share/workspace.sparseimage" ]]
fi
[[ -f "$fixture/ssh_config" && ! -L "$fixture/ssh_config" ]]
export TART_HOME="$job/tart" TART_NO_AUTO_PRUNE=1
vm="$TART_HOME/vms/bootstrap"
mkdir -p "$TART_HOME/vms"
mkdir "$vm"
pid=
finish() {
  local status=$?
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then tart stop bootstrap >> "$job/stop.log" 2>&1 || status=1; fi
  if [[ -n "$pid" ]]; then wait "$pid" || status=1; fi
  exit "$status"
}
trap finish EXIT
snapshot() { stat -f '%i %z %b %.9Fm %.9Fc' "$fixture/01-static/"{config.json,nvram.bin,disk.img}; }
source_state=$(snapshot)
opened=0
/usr/sbin/lsof -t "$fixture/01-static/"{config.json,nvram.bin,disk.img} > "$job/source-open-pids" || opened=$?
[[ "$opened" == 1 && ! -s "$job/source-open-pids" ]]
for file in config.json disk.img nvram.bin; do
  [[ -f "$fixture/01-static/$file" && ! -L "$fixture/01-static/$file" ]]
  /bin/cp -c "$fixture/01-static/$file" "$vm/$file"
  [[ ! "$fixture/01-static/$file" -ef "$vm/$file" ]]
done
tart set bootstrap --random-mac
mac=$(/usr/bin/plutil -extract macAddress raw "$vm/config.json")
tart run bootstrap --dir="control:$job/share" --dir="recipe:$inputs:ro" \
  --no-graphics --no-audio --no-clipboard > "$job/boot.log" 2>&1 &
pid=$!
ip=$(tart ip bootstrap --wait 180)
python3 -c 'import ipaddress,sys; a=ipaddress.ip_address(sys.argv[1]); sys.exit(not a.is_private or a.is_loopback)' "$ip"
ssh=(/usr/bin/ssh -T -F "$fixture/ssh_config" -o "HostName=$ip" -o HostKeyAlias=miso-bootstrap-fixture
     -o StrictHostKeyChecking=yes -o UpdateHostKeys=no -o BatchMode=yes -o ForwardAgent=no -o ClearAllForwardings=yes
     -o ConnectTimeout=5 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 miso-bootstrap-fixture)
observed=
for ((i=0;i<90;i++)); do
  kill -0 "$pid"
  if observed=$("${ssh[@]}" "/sbin/ifconfig en0 | /usr/bin/awk '/ether /{print \$2;exit}'" </dev/null 2>"$job/ssh.log"); then break; fi
  sleep 2
done
[[ "$observed" == "$mac" ]]
"${ssh[@]}" 'test "$(/usr/bin/sw_vers -buildVersion)" = 25G72 && /usr/bin/sudo -n /usr/bin/id -u' </dev/null | grep -Fxq 0
"${ssh[@]}" "/usr/bin/sudo -n /bin/bash '/Volumes/My Shared Files/recipe/ci/checkpoint-builder.sh' guest $version $operation" \
  </dev/null > "$job/build.log" 2>&1
status=0
"${ssh[@]}" '/bin/sync && /usr/bin/sudo -n /sbin/shutdown -h now' </dev/null > "$job/shutdown.log" 2>&1 || status=$?
[[ "$status" == 0 || "$status" == 255 ]]
for ((i=0;i<120;i++)); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
if kill -0 "$pid" 2>/dev/null; then exit 1; fi
wait "$pid"
pid=
tart get bootstrap --format json | jq -e '.State == "stopped" and .Running == false' > /dev/null
[[ $(snapshot) == "$source_state" ]]
tart delete bootstrap
