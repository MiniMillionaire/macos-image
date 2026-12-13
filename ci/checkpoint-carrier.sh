#!/bin/bash

carrier_mount() {
  local image=$1 access=$2
  [[ -f "$image" && ! -L "$image" && -z $(ls -A "$mount") ]]
  hdiutil attach "-$access" -nobrowse -owners off -mountpoint "$mount" -plist "$image" > "$job/host-attach.plist"
  attached=true
  diskutil info -plist "$mount" > "$job/host-volume.plist"
  [[ $(plutil -extract FilesystemType raw "$job/host-volume.plist") == apfs &&
    $(plutil -extract MountPoint raw "$job/host-volume.plist") == "$mount" ]]
  volume_uuid=$(plutil -extract VolumeUUID raw "$job/host-volume.plist")
  [[ "$volume_uuid" =~ ^[[:xdigit:]-]{36}$ ]]
}

carrier_detach() {
  hdiutil detach "$mount" >> "$job/host-detach.log"
  attached=false
}

carrier_cleanup() {
  local status=$?
  if [[ "$attached" == true ]]; then
    if hdiutil detach "$mount" >> "$job/host-detach.log"; then attached=false; else status=1; fi
  fi
  if [[ "$attached" == false && -n ${incoming:-} && "$incoming" == "$cache_root/.incoming."* &&
    -d "$incoming" && ! -L "$incoming" ]]; then rm -r "$incoming" || status=1; fi
  exit "$status"
}

ensure_input_carrier() {
  local state file
  if [[ ! -e "$cache" && ! -L "$cache" ]]; then
    incoming=$(mktemp -d "$cache_root/.incoming.XXXXXXXX")
    hdiutil create -size 110g -fs APFS -volname MISOCheckpoint -type SPARSE "$incoming/workspace.sparseimage" > "$job/create.log"
    carrier_mount "$incoming/workspace.sparseimage" readwrite
    mkdir -p "$mount/work/vanilla"
    for file in aux.bin disk.img hardware-model.bin machine-identifier.bin manifest.json; do
      [[ -f "$work/vanilla/$file" && ! -L "$work/vanilla/$file" ]]
      cp "$work/vanilla/$file" "$mount/work/vanilla/$file"
    done
    carrier_detach
    state=$(stat -f '%i %z %b %.9Fm %.9Fc' "$incoming/workspace.sparseimage")
    jq -n --arg ref "$reference" --arg manifest "$imported" --arg uuid "$volume_uuid" --arg state "$state" \
      '{reference:$ref,importedManifestSHA256:$manifest,volumeUUID:$uuid,state:$state}' > "$incoming/identity.json"
    if ! python3 -c 'import os,sys; os.rename(sys.argv[1], sys.argv[2])' "$incoming" "$cache"; then
      [[ -d "$cache" && ! -L "$cache" ]] || return 1
      rm -r "$incoming"
    fi
    incoming=''
  fi
}

copy_checkpoint_software() {
  local source=$1 destination=$2
  mkdir "$destination"
  (cd "$source" && /usr/bin/tar --format pax --no-mac-metadata --acls --xattrs --fflags -cf - .) |
    (cd "$destination" && /usr/bin/tar --no-mac-metadata --acls --xattrs --fflags -xpf -)
}

checkpoint_with_builder() (
  local receipt=$1 job="$work/builder" cache_root="$IMAGE_CACHE_ROOT/bootstrap-carriers" file
  local cache="$cache_root/${PARENT_DIGEST#sha256:}" mount="$job/mount" attached=false volume_uuid
  local incoming= imported reference state archive="$job/share/workspace.sparseimage" controls="$job/controls"
  mkdir -p "$job/share" "$mount" "$controls/ci" "$controls/data" "$controls/config/miso/$IMAGE_PROFILE"
  trap carrier_cleanup EXIT
  image_storage_require_directory "$cache_root"
  imported=$(shasum -a 256 "$work/vanilla/manifest.json" | awk '{print $1}')
  reference=$(jq -er .reference "$receipt")
  ensure_input_carrier
  [[ -d "$cache" && ! -L "$cache" && -f "$cache/identity.json" && ! -L "$cache/identity.json" &&
    -f "$cache/workspace.sparseimage" && ! -L "$cache/workspace.sparseimage" ]]
  state=$(stat -f '%i %z %b %.9Fm %.9Fc' "$cache/workspace.sparseimage")
  jq -e --arg ref "$reference" --arg manifest "$imported" --arg state "$state" \
    '.reference == $ref and .importedManifestSHA256 == $manifest and .state == $state' "$cache/identity.json" >/dev/null
  /bin/cp -c "$cache/workspace.sparseimage" "$archive"
  [[ ! "$archive" -ef "$cache/workspace.sparseimage" ]]
  carrier_mount "$archive" readwrite
  [[ "$volume_uuid" == "$(jq -er .volumeUUID "$cache/identity.json")" && ! -L "$mount/work" &&
    $(ls -A "$mount/work") == vanilla && ! -L "$mount/work/vanilla" ]]
  cmp "$work/vanilla/manifest.json" "$mount/work/vanilla/manifest.json"
  mkdir "$mount/work/bin" "$mount/work/evidence"
  cp "$miso" "$mount/work/bin/miso"
  copy_checkpoint_software "$work/software" "$mount/work/software"
  for file in bootstrap taps; do
    "$miso" base archive verify "$mount/work/software/$file" > "$job/$file-archive.json"
  done
  cp "$work/parent-publication.json" "$mount/work/"
  if [[ -f "$work/boot/journal.json" && -f "$work/policy-material/journal.json" ]]; then
    for file in boot policy-material; do
      mkdir "$mount/work/$file"
      cp "$work/$file/journal.json" "$mount/work/$file/"
    done
  fi
  carrier_detach
  cp "$root/ci/"{checkpoint-builder,guest-bootstrap,base-recipe}.sh "$controls/ci/"
  cp "$root/data/github_known_hosts" "$controls/data/"
  for file in acceptance-vanilla.json profile.json image.json security.json settings.json trust-snapshot.json trust-classification.json; do
    cp "$config/$file" "$controls/config/miso/$IMAGE_PROFILE/"
  done
  PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH" \
    bash "$controls/ci/checkpoint-builder.sh" "$IMAGE_PROFILE" "$job" "$HOME/.local/share/macos-image/ci-fixtures/25G72" "$controls" bootstrap
  carrier_mount "$archive" readonly
  [[ "$volume_uuid" == "$(jq -er .volumeUUID "$cache/identity.json")" ]]
  (work="$mount/work"; checkpoint_handoff "$receipt" "$volume_uuid")
  carrier_detach
  require_detached
  mv "$evidence/checkpoint.pending.json" "$evidence/checkpoint.json"
  cp "$evidence/checkpoint.json" "$work/checkpoint.json"
  retain_parent_image
  rm -r "$work/software"
)
