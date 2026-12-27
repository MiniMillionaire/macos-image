#!/bin/bash

configure_miso() {
  miso_command=("$1")
  local profile="$2/restore.profile.yaml"
  if [[ -e "$profile" || -L "$profile" ]]; then
    [[ -f "$profile" && ! -L "$profile" ]] || return 1
    miso_command+=(--profile "$profile")
  fi
}

offline_publication() {
  jq -ce '
    if (.target.version | type == "string" and test("^[1-9][0-9]*[.](0|[1-9][0-9]*)([.](0|[1-9][0-9]*))?$")) and
       (.target.build | type == "string" and test("^[0-9]{2}[A-Z][0-9]+[a-z]?$"))
    then . else error("Invalid macOS target") end |
    .target.version as $version |
    (if has("publication") then .publication else {tag:$version,prerelease:false} end) as $publication |
    if ($publication | type == "object") and
       ($publication | keys == ["prerelease","tag"]) and
       ($publication.prerelease | type == "boolean") and
       ($publication.tag | type == "string" and length <= 64) and
       (if $publication.prerelease then
          ($publication.tag | startswith($version + "-")) and
          ($publication.tag | ltrimstr($version + "-") | test("^(rc|beta)([1-9][0-9]*)?$"))
        else $publication.tag == $version end)
    then $publication else error("Invalid image publication identity") end
  ' "$1"
}

offline_receipt_matches_profile() {
  local record=$1 profile=$2 name=$3 publication
  publication=$(offline_publication "$profile") || return 1
  jq -e --argjson target "$(jq -c .target "$profile")" --arg name "$name" \
    --argjson publication "$publication" '
    .target == $target and
    (if $publication.prerelease then .profile == $name and .publication == $publication
     else (if .profile == null then $name else .profile end) == $name and
          (if .publication == null then $publication else .publication end) == $publication end)
  ' "$record" >/dev/null
}

xcode_defaults() {
  local miso=$1 config=$2 flavor=$3
  local profile="${config%.json}-slim.yml"
  local options=(--config "$config")
  case "$flavor" in
    full) ;;
    slim)
      if [[ -f "$profile" ]]; then
        options+=(--profile "$profile")
      else
        options+=(--slim)
      fi
      ;;
    *) return 1 ;;
  esac
  "$miso" xcode defaults "${options[@]}"
}

base_security_profile() {
  jq -er 'if (.target == {version:"26.6",build:"25G72"} or .target == {version:"26.6.1",build:"25G76"} or
    .target == {version:"27.3",build:"26C62"} or .target == {version:"27.3.1",build:"26C91"} or
    .target == {version:"27.4",build:"26D5036g"} or .target == {version:"26.7.5",build:"25G450"})
    then .baseSecurityProfile | select(. == "stock-protections-no-screen-recording")
    elif .baseSecurityProfile != null then error("Unsupported Base security profile")
    else "legacy" end' "$1"
}

xcode_slim_guest_sip() {
  jq -er '
    if .baseSecurityProfile == "stock-protections-no-screen-recording" and
       (.target.version | split(".") | map(tonumber) | .[:2] >= [27,3]) then
      .xcodeSlimGuestSIP | select(. == "disabled") // error("Protected Slim requires xcodeSlimGuestSIP=disabled")
    else
      (.xcodeSlimGuestSIP // "enabled") | select(. == "enabled" or . == "disabled")
    end' "$1"
}

native_base_reference() {
  local profile=$1 base repository tag digest reference security
  security=$(base_security_profile "$profile") || return 1
  base=$(jq -er .nativeBase "$profile") || return 1
  repository=$(jq -er '.repository | select(test("^ghcr[.]io/minimillionaire/[a-z0-9-]+$"))' "$profile") || return 1
  repository="$repository-base"
  if [[ "$base" == "$repository@"* && "${base##*@}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
    if [[ "$security" == legacy ]]; then printf '%s\n' "$base"; return; fi
    reference=$base
  else
    tag=$(offline_publication "$profile" | jq -er .tag) || return 1
    [[ "$base" == "$repository:$tag" ]] || return 1
    digest=$(oras resolve "$base") || return 1
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
    reference="$repository@$digest"
  fi
  oras manifest fetch-config "$reference" | jq -e --arg security "$security" --slurpfile profile "$profile" '
    .config.Labels as $labels | $profile[0].target as $target |
    $labels["dev.macos-image.variant"] == "base" and
    $labels["dev.macos-image.version"] == $target.version and
    $labels["dev.macos-image.build"] == $target.build and
    ($security == "legacy" or $labels["dev.macos-image.base-security-profile"] == $security)' >/dev/null || return 1
  printf '%s\n' "$reference"
}

validate_xcode_requirements() {
  local xcode=$1 requirements=$2
  jq -e --argjson platforms "$(jq .platforms "$xcode")" '.schemaVersion == 1 and
    ((.runtimeInstallation // "cached-import") | . == "cached-import" or . == "managed") and
    (.diskBytes | type == "number" and . >= 64000000000 and . <= 2000000000000 and . % 1000000000 == 0) and
    (.runtimes | map(.platform) | unique) == ($platforms | sort) and
    (.runtimes | all(.[]; (.build | type == "string" and test("^[0-9]{2}[A-Z][0-9]{1,6}[a-z]?$")))) and
    (.runtimes | length == (unique_by([.platform, .build]) | length)) and
    (if has("metalToolchainBuild") then (.metalToolchainBuild | type == "string" and test("^[0-9]{2}[A-Z][0-9]{1,6}[a-z]?$")) else true end) and
    (.formulae | type == "array" and length > 0)' "$requirements" >/dev/null
}
