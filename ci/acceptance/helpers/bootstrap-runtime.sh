#!/bin/bash
set -euo pipefail
prefix=$(cd "${1:-/opt/homebrew}" && pwd -P)
git=(/usr/bin/git --no-optional-locks -c "safe.directory=$prefix" -C "$prefix")
export GIT_NO_LAZY_FETCH=1

expect() {
  if [[ "$2" != "$3" ]]; then
    printf '%s: expected %s, found %s\n' "$1" "$2" "$3" >&2
    exit 1
  fi
}

expect 'Homebrew release' "${EXPECTED_BREW_COMMIT:?}" "$("${git[@]}" rev-parse --verify "refs/tags/${EXPECTED_BREW:?}^{commit}")"
expect 'Installed Homebrew commit' "$EXPECTED_BREW_COMMIT" "$("${git[@]}" rev-parse --verify HEAD)"
vendor=Library/Homebrew/vendor
"${git[@]}" diff --quiet --no-ext-diff "$EXPECTED_BREW_COMMIT" -- bin/brew Library/Homebrew/brew.sh "$vendor/portable-ruby-version"
[[ -x "$prefix/bin/brew" ]]
ruby_version=$("${git[@]}" show "$EXPECTED_BREW_COMMIT:$vendor/portable-ruby-version")
[[ "$ruby_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
ruby_dir="$prefix/$vendor/portable-ruby"
expect 'Bundled Ruby selection' "$ruby_version" "$(readlink "$ruby_dir/current")"
[[ ! -L "$ruby_dir/$ruby_version" && ! -L "$ruby_dir/$ruby_version/bin/ruby" ]]
ruby=$("$ruby_dir/current/bin/ruby" --disable-gems -e 'abort unless RUBY_ENGINE == "ruby"; puts RUBY_VERSION')
expect 'Running bundled Ruby' "$ruby_version" "$ruby"
unset HOMEBREW_VERSION
brew_output=$(HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_INSTALL_FROM_API=1 \
  /usr/bin/sandbox-exec -D "PREFIX=$prefix" \
  -p '(version 1)(allow default)(deny network*)(deny file-write* (subpath (param "PREFIX")))' "$prefix/bin/brew" --version)
expect 'Running Homebrew' "Homebrew $EXPECTED_BREW" "${brew_output%%$'\n'*}"
printf 'Homebrew %s (%s), Portable Ruby %s\n' "$EXPECTED_BREW" "$EXPECTED_BREW_COMMIT" "$ruby"
