#!/usr/bin/env bash
set -euo pipefail

eval "$(/opt/homebrew/bin/brew shellenv)"
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_FROM_API=1 HOMEBREW_NO_INSTALL_CLEANUP=1
if [[ ${XCODE_PINNED_TOOLS:-false} == true ]]; then
  /bin/bash /tmp/install-pinned-xcode-tools.sh formulae
fi
brew pin tart-guest-agent
brew install xcodes

archive="/Users/$GUEST_USERNAME/Downloads/Xcode_$XCODE_VERSION.xip"
target="/Applications/Xcode_$XCODE_VERSION.app"

if [[ ! -d "$target" ]]; then
  sudo -n xcodes install "$XCODE_VERSION" --experimental-unxip --path "$archive" --select --empty-trash
  selected=$(xcode-select -p)
  installed=${selected%/Contents/Developer}
  sudo -n mv "$installed" "$target"
fi

rm -f "$archive"
sudo -n xcode-select --switch "$target"
sudo -n xcodebuild -license accept
sudo -n xcodebuild -runFirstLaunch

sed '/^cask /d' /tmp/Brewfile.xcode > /tmp/Brewfile.xcode-formulae
brew bundle --no-upgrade --file=/tmp/Brewfile.xcode-formulae
if [[ ${XCODE_PINNED_TOOLS:-false} == true ]]; then
  /bin/bash /tmp/install-pinned-xcode-tools.sh developer
else
  grep '^cask ' /tmp/Brewfile.xcode > /tmp/Brewfile.xcode-casks
  env -u HOMEBREW_NO_INSTALL_FROM_API brew bundle --no-upgrade --file=/tmp/Brewfile.xcode-casks
  mise use --global --pin tuist@latest
fi
grep -Fqx 'export PATH="$HOME/.local/share/mise/shims:$PATH"' "$HOME/.zprofile" ||
  printf '%s\n' 'export PATH="$HOME/.local/share/mise/shims:$PATH"' >> "$HOME/.zprofile"
export PATH="$HOME/.local/share/mise/shims:$PATH"
tuist version

download_runtime() {
  local attempt
  for attempt in 1 2 3 4; do
    if xcodebuild "$@" -architectureVariant "${XCODE_PLATFORM_ARCHITECTURE:-arm64}"; then return; fi
    (( attempt < 4 )) || return 1
    sleep "$((attempt * 30))"
  done
}
runtime_export() (
  shopt -s nullglob
  local media=("$1"/*.exportedBundle "$1"/*.exportBundle "$1"/*.dmg)
  [[ ${#media[@]} == 1 && ! -L "${media[0]}" ]] || return 1
  case "${media[0]}" in
    *.dmg) [[ -f "${media[0]}" ]] || return 1 ;;
    *) [[ -d "${media[0]}" ]] || return 1 ;;
  esac
  printf '%s\n' "${media[0]}"
)
install_runtime() {
  local platform=$1 build=$2 package
  local directory="/Volumes/My Shared Files/RuntimeInputs/$platform-$build"
  if [[ $(jq -r '.runtimeInstallation // "cached-import"' /tmp/native-xcode-inputs.json) == managed ]]; then
    download_runtime -downloadPlatform "$platform" -buildVersion "$build" </dev/null
    return
  fi
  if [[ ${XCODE_RUNTIME_CACHE:-false} == true && -d "$directory" ]]; then
    package=$(runtime_export "$directory") || return 1
    sudo -n xcodebuild -importPlatform "$package" </dev/null
  else
    download_runtime -downloadPlatform "$platform" -buildVersion "$build"
  fi
}
if [[ -f /tmp/native-xcode-inputs.json ]]; then jq . /tmp/native-xcode-inputs.json >/dev/null; fi
if [[ -f /tmp/native-xcode-inputs.json ]] && jq -e '. != null' /tmp/native-xcode-inputs.json >/dev/null; then
  jq -er '.runtimes[] | [.platform,.build] | @tsv' /tmp/native-xcode-inputs.json > /tmp/native-runtime-builds.tsv
  while IFS=$'\t' read -r -u 3 platform build; do
    install_runtime "$platform" "$build"
  done 3< /tmp/native-runtime-builds.tsv
  rm /tmp/native-runtime-builds.tsv
elif [[ -n "$XCODE_PLATFORMS" ]]; then
  IFS=',' read -ra platforms <<< "$XCODE_PLATFORMS"
  for platform in "${platforms[@]}"; do download_runtime -downloadPlatform "$platform"; done
else
  download_runtime -downloadAllPlatforms
fi

if [[ ${XCODE_PINNED_TOOLS:-false} == true ]]; then
  python3 /tmp/finalize-simulator-runtimes.py /tmp/native-xcode-inputs.json
fi

if [[ -n "$XCODE_COMPONENTS" ]]; then
  IFS=',' read -ra components <<< "$XCODE_COMPONENTS"
  for component in "${components[@]}"; do
    if [[ "$component" == MetalToolchain && ${XCODE_RUNTIME_CACHE:-false} == true ]] &&
      build=$(jq -er '.metalToolchainBuild // empty' /tmp/native-xcode-inputs.json); then
      [[ "$build" =~ ^[0-9]{2}[A-Z][0-9]{1,6}[a-z]?$ ]]
      bundle="/Volumes/My Shared Files/RuntimeInputs/MetalToolchain-$build/MetalToolchain-$build.exportedBundle"
      xcodebuild -importComponent "$component" -importPath "$bundle" </dev/null
      xcodebuild -showComponent "$component" -json |
        jq -e --arg build "$build" '.status == "installed" and .buildVersion == $build' >/dev/null
    else
      xcodebuild -downloadComponent "$component"
    fi
  done
fi
