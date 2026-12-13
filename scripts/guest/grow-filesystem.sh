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
  layout=$(diskutil list -plist physical)
  capacity=$(bytes "$layout" "$prefix.Size")
  [[ $capacity == "$target_bytes" ]] || die 'Physical disk does not match the requested size'
  [[ $(value "$layout" "$prefix.Partitions.0.Content") == Apple_APFS_ISC &&
     $(value "$layout" "$prefix.Partitions.1.Content") == Apple_APFS &&
     $(value "$layout" "$prefix.Partitions.2.Content") == Apple_APFS_Recovery ]] ||
    die 'Unexpected macOS partition layout'
  if value "$layout" "$prefix.Partitions.3.Size" >/dev/null 2>&1 ||
     value "$layout" AllDisksAndPartitions.1.Size >/dev/null 2>&1; then
    die 'Unexpected extra disk or partition'
  fi
  whole=$(value "$layout" "$prefix.DeviceIdentifier")
  store=$(value "$layout" "$prefix.Partitions.1.DeviceIdentifier")
  recovery=$(value "$layout" "$prefix.Partitions.2.DeviceIdentifier")
  [[ $whole =~ ^disk[0-9]+$ && $store == "${whole}s2" && $recovery == "${whole}s3" ]] ||
    die 'Unexpected APFS devices'
  store_size=$(bytes "$layout" "$prefix.Partitions.1.Size")
  recovery_size=$(bytes "$layout" "$prefix.Partitions.2.Size")
  info=$(diskutil info -plist "$store")
  system_start=$(bytes "$info" PartitionMapPartitionOffset)
  info=$(diskutil info -plist "$recovery")
  recovery_start=$(bytes "$info" PartitionMapPartitionOffset)
  gap=$((recovery_start - system_start - store_size))
  (( gap >= 0 && recovery_start + recovery_size <= capacity &&
     capacity - recovery_start - recovery_size <= 1048576 )) ||
    die 'Unexpected system or Recovery partition boundaries'
  limits=$(diskutil apfs resizeContainer "$store" limits -plist)
  [[ $(value "$limits" Type) == APFSPhysicalStore &&
     $(bytes "$limits" CurrentSize) == "$store_size" &&
     $(bytes "$limits" ContainerCurrentSize) == "$store_size" ]] ||
    die 'APFS capacity differs from its partition'
}

[[ ${TARGET_DISK_SIZE_GB:-} =~ ^[1-9][0-9]*$ ]] || die 'Invalid target disk size'
target_bytes=$((TARGET_DISK_SIZE_GB * 1000000000))
read_geometry
if (( gap > 1048576 )); then
  before=$store_size
  sudo -n diskutil apfs resizeContainer "$store" 0 || die 'Could not grow the APFS container'
  read_geometry
  (( gap <= 1048576 && store_size > before )) || die 'APFS did not grow to the Recovery partition'
fi
