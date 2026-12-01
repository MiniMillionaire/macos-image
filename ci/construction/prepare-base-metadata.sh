#!/bin/bash
set -euo pipefail
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_INSTALL_FROM_API=1
policy=/private/tmp/native-update.json
brew_revision=$(/opt/homebrew/bin/jq -er .homebrewRevision "$policy")
core_revision=$(/opt/homebrew/bin/jq -er .coreRevision "$policy")
repository=$(/opt/homebrew/bin/jq -er '.coreRepository | select(test("^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$"))' "$policy")
[[ "$brew_revision" =~ ^[0-9a-f]{40}$ && "$core_revision" =~ ^[0-9a-f]{40}$ &&
  $(git -C /opt/homebrew rev-parse HEAD) == "$brew_revision" ]] || exit 1
core=/opt/homebrew/Library/Taps/homebrew/homebrew-core
if [[ ! -d "$core" ]]; then
  mkdir -p "$core"
  git -C "$core" init
  git -C "$core" remote add origin "https://github.com/$repository.git"
fi
[[ -z $(git -C "$core" status --porcelain) ]] || exit 1
git -C "$core" remote set-url origin "https://github.com/$repository.git"
git -C "$core" fetch --depth=1 origin "$core_revision"
git -C "$core" checkout --detach "$core_revision"
[[ $(git -C "$core" rev-parse HEAD) == "$core_revision" ]] || exit 1
/opt/homebrew/bin/brew --version
