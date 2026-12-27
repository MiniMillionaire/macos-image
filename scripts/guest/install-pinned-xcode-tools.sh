#!/bin/bash
set -euo pipefail
inputs='/Volumes/My Shared Files/ToolInputs'
configuration="$inputs/tools.json"
phase=${1:?Installation phase required}
eval "$(/opt/homebrew/bin/brew shellenv)"
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_FROM_API=1 HOMEBREW_NO_INSTALL_CLEANUP=1
export CI=true FLUTTER_SUPPRESS_ANALYTICS=true
append_line() {
  grep -Fqx "$1" "$HOME/.zprofile" || printf '%s\n' "$1" >> "$HOME/.zprofile"
}

case "$phase" in
  formulae)
    for entry in 'homebrew/core homebrewCoreCommit' 'wix/brew wixCommit'; do
      read -r tap key <<< "$entry"
      directory=$(brew --repo "$tap")
      if [[ ! -d "$directory/.git" ]]; then brew tap "$tap"; fi
      revision=$(jq -er --arg key "$key" '.[$key]' "$configuration")
      [[ "$revision" =~ ^[0-9a-f]{40}$ ]]
      if [[ $(git -C "$directory" rev-parse HEAD) != "$revision" ]]; then
        git -C "$directory" fetch --depth=1 origin "$revision"
        git -C "$directory" checkout --detach "$revision"
      fi
    done
    ;;
  developer)
    tap="$(brew --repository)/Library/Taps/macos-image/homebrew-tools"
    mkdir -p "$tap/Casks"
    git -C "$tap" init
    for source in "$inputs"/casks/*/*.rb; do cp "$source" "$tap/Casks/"; done
    git -C "$tap" add Casks
    if ! git -C "$tap" diff --cached --quiet; then
      env GIT_AUTHOR_NAME=Cocoa GIT_AUTHOR_EMAIL=i@uwucocoa.moe \
        GIT_COMMITTER_NAME=Cocoa GIT_COMMITTER_EMAIL=i@uwucocoa.moe \
        git -C "$tap" commit -m 'Pin approved developer casks'
    fi
    while IFS=$'\t' read -r -u 3 token version archive; do
      brew trust --cask "macos-image/tools/$token"
      installed=$(brew list --cask --versions "$token" 2>/dev/null || true)
      if [[ "$installed" == "$token $version" ]]; then continue; fi
      [[ -z "$installed" ]]
      cache=$(brew --cache --cask "macos-image/tools/$token")
      mkdir -p "$(dirname "$cache")"
      cp "$inputs/$archive" "$cache"
      brew install --cask "macos-image/tools/$token" </dev/null
      [[ $(brew list --cask --versions "$token") == "$token $version" ]]
    done 3< <(jq -er '.casks[] | [.token,.version,.archive] | @tsv' "$configuration")
    version=$(jq -er .tuistVersion "$configuration")
    destination="/Library/Developer/MISO/Tuist/$version"
    if [[ ! -e "$destination" ]]; then
      sudo -n mkdir -p "$destination"
      sudo -n ditto -xk "$inputs/tuist.zip" "$destination"
    fi
    codesign --verify --strict "$destination/tuist"
    MISE_OFFLINE=true mise link "tuist@$version" "$destination"
    MISE_OFFLINE=true mise use --global --pin "tuist@$version"
    mise reshim
    append_line 'export PATH="$HOME/.local/share/mise/shims:$PATH"'
    export PATH="$HOME/.local/share/mise/shims:$PATH"
    [[ $(tuist version) == "$version" ]]
    ;;
  mobile)
    brew install openjdk@17
    export JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home
    export PATH="$JAVA_HOME/bin:$PATH"
    export ANDROID_HOME="$HOME/android-sdk" ANDROID_SDK_ROOT="$HOME/android-sdk"
    mkdir -p "$ANDROID_HOME"
    while IFS=$'\t' read -r -u 3 identifier archive root revision; do
      destination="$ANDROID_HOME/$(printf '%s' "$identifier" | tr ';' '/')"
      if [[ ! -e "$destination" ]]; then
        scratch=$(mktemp -d)
        ditto -xk "$inputs/$archive" "$scratch" </dev/null
        mkdir -p "$(dirname "$destination")"
        mv "$scratch/$root" "$destination"
        rm -r "$scratch"
      fi
      installed=$(sed -n 's/^Pkg[.]Revision[[:space:]]*=[[:space:]]*//p' "$destination/source.properties")
      [[ "$installed" == "$revision" ]]
      cp "$inputs/$archive.package.xml" "$destination/package.xml"
    done 3< <(jq -er '.android[] | [.identifier,.archive,.root,.revision] | @tsv' "$configuration")
    append_line 'export PATH="/opt/homebrew/opt/openjdk@17/bin:$PATH"'
    append_line 'export ANDROID_HOME="$HOME/android-sdk"'
    append_line 'export ANDROID_SDK_ROOT="$ANDROID_HOME"'
    append_line 'export PATH="$PATH:$ANDROID_HOME/cmdline-tools/20.0/bin:$ANDROID_HOME/platform-tools"'
    export PATH="$PATH:$ANDROID_HOME/cmdline-tools/20.0/bin:$ANDROID_HOME/platform-tools"
    sdkmanager --list_installed
    yes | sdkmanager --licenses >/dev/null || [[ ${PIPESTATUS[1]} == 0 ]]
    if [[ ! -e "$HOME/flutter" ]]; then tar -xf "$inputs/flutter.tar" -C "$HOME"; fi
    [[ $(git -C "$HOME/flutter" rev-parse HEAD) == "$(jq -er .flutter.frameworkRevision "$configuration")" ]]
    mkdir -p "$HOME/flutter/bin/cache"
    if [[ ! -e "$HOME/flutter/bin/cache/dart-sdk" ]]; then
      ditto -xk "$inputs/dart-sdk.zip" "$HOME/flutter/bin/cache"
    fi
    jq -er .flutter.engineRevision "$configuration" > "$HOME/flutter/bin/cache/engine-dart-sdk.stamp"
    append_line 'export FLUTTER_HOME="$HOME/flutter"'
    append_line 'export PATH="$FLUTTER_HOME/bin:$FLUTTER_HOME/bin/cache/dart-sdk/bin:$PATH"'
    export PATH="$HOME/flutter/bin:$HOME/flutter/bin/cache/dart-sdk/bin:$PATH"
    flutter precache
    flutter --version --machine | jq -e --slurpfile inputs "$configuration" 'contains($inputs[0].flutter)'
    flutter doctor
    ;;
  gems)
    eval "$(rbenv init - bash)"
    [[ $(ruby -e 'print RUBY_VERSION') == "$(jq -er .rubyVersion "$configuration")" ]]
    [[ $(gem --version) == "$(jq -er .rubygemsVersion "$configuration")" ]]
    export DEVELOPER_DIR=/Library/Developer/CommandLineTools
    SDKROOT=$(xcrun --sdk macosx --show-sdk-path)
    export SDKROOT
    (
      cd "$inputs/gems"
      ruby -rjson -rrubygems -e '
        missing = JSON.parse(File.read(ARGV.fetch(0))).fetch("gems").reject do |item|
          Gem::Specification.find_all_by_name(item.fetch("name"), item.fetch("version")).any?
        end
        exit if missing.empty?
        archives = missing.map { |item| "#{item.fetch("name")}-#{item.fetch("version")}.gem" }
        exec Gem.ruby, "-S", "gem", "install", "--local", "--no-document", "--env-shebang", *archives
      ' "$configuration"
    )
    rbenv rehash
    ruby -rjson -rrubygems -e '
      JSON.parse(File.read(ARGV.fetch(0))).fetch("gems").each do |item|
        spec = Gem::Specification.find_by_name(item.fetch("name"), item.fetch("version"))
        spec.dependencies.select { |dependency| dependency.type == :runtime }.each do |dependency|
          raise "Unsatisfied dependency: #{dependency}" if dependency.to_specs.empty?
        end
      end
    ' "$configuration"
    ;;
  *) exit 64 ;;
esac
