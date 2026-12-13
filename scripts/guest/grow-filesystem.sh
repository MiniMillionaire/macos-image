#!/usr/bin/env bash
set -euo pipefail

die() {
  echo "$*" >&2
  exit 1
}

value() {
  plutil -extract "$2" raw - <<< "$1"
}

bytes() {
  local size
  size=$(value "$1" "$2") && [[ $size =~ ^[1-9][0-9]*$ ]] || die "Invalid size or offset for $2"
  printf '%s\n' "$size"
}

read_geometry() {
  local layout whole recovery info limits system_start recovery_start recovery_size capacity
  local prefix=AllDisksAndPartitions.0
  layout=$(diskutil list -plist physical) || return 1
  capacity=$(bytes "$layout" "$prefix.Size") || return 1
  [[ $capacity == "$target_bytes" ]] || die 'Physical disk does not match the requested size'
  [[ $(value "$layout" "$prefix.Partitions.0.Content") == Apple_APFS_ISC &&
     $(value "$layout" "$prefix.Partitions.1.Content") == Apple_APFS &&
     $(value "$layout" "$prefix.Partitions.2.Content") == Apple_APFS_Recovery ]] ||
    die 'Unexpected macOS partition layout'
  if value "$layout" "$prefix.Partitions.3.Size" >/dev/null 2>&1 ||
     value "$layout" AllDisksAndPartitions.1.Size >/dev/null 2>&1; then
    die 'Unexpected extra disk or partition'
  fi
  whole=$(value "$layout" "$prefix.DeviceIdentifier") || return 1
  store=$(value "$layout" "$prefix.Partitions.1.DeviceIdentifier") || return 1
  recovery=$(value "$layout" "$prefix.Partitions.2.DeviceIdentifier") || return 1
  [[ $whole =~ ^disk[0-9]+$ && $store == "${whole}s2" && $recovery == "${whole}s3" ]] ||
    die 'Unexpected APFS devices'
  store_size=$(bytes "$layout" "$prefix.Partitions.1.Size") || return 1
  recovery_size=$(bytes "$layout" "$prefix.Partitions.2.Size") || return 1
  info=$(diskutil info -plist "$store") || return 1
  system_start=$(bytes "$info" PartitionMapPartitionOffset) || return 1
  info=$(diskutil info -plist "$recovery") || return 1
  recovery_start=$(bytes "$info" PartitionMapPartitionOffset) || return 1
  gap=$((recovery_start - system_start - store_size))
  (( gap >= 0 && recovery_start + recovery_size <= capacity &&
     capacity - recovery_start - recovery_size <= 1048576 )) ||
    die 'Unexpected system or Recovery partition boundaries'
  limits=$(diskutil apfs resizeContainer "$store" limits -plist) || return 1
  [[ $(value "$limits" Type) == APFSPhysicalStore &&
     $(bytes "$limits" CurrentSize) == "$store_size" &&
     $(bytes "$limits" ContainerCurrentSize) == "$store_size" ]] ||
    die 'APFS capacity differs from its partition'
}

verify_capacity() (
  local data_kib data_bytes
  read_geometry || exit 1
  (( gap <= 1048576 )) || exit 1
  data_kib=$(df -k /System/Volumes/Data | awk 'NR == 2 { print $2 }')
  [[ $data_kib =~ ^[1-9][0-9]*$ ]] || exit 1
  data_bytes=$((data_kib * 1024))
  (( data_bytes >= store_size - 67108864 && data_bytes <= store_size )) || exit 1
  printf 'Verified resized disk: physical=%s, system APFS=%s, Data=%s bytes\n' "$target_bytes" "$store_size" "$data_bytes"
)

[[ ${TARGET_DISK_SIZE_GB:-} =~ ^[1-9][0-9]*$ ]] || die 'Invalid target disk size'
target_bytes=$((TARGET_DISK_SIZE_GB * 1000000000))
case ${APFS_RESIZE_ACTION:-grow} in
  verify)
    for _ in {1..60}; do
      if verify_capacity; then exit 0; fi
      sleep 5
    done
    die 'Guest filesystem did not reach the requested size'
    ;;
  grow) ;;
  *) die 'Invalid APFS resize action' ;;
esac
read_geometry
if (( gap > 1048576 )); then
  before=$store_size
  sudo -n diskutil apfs resizeContainer "$store" 0 || die 'Could not grow the APFS container'
  read_geometry
  (( gap <= 1048576 && store_size > before )) || die 'APFS did not grow to the Recovery partition'
fi
