#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
fixture=$(mktemp -d)
trap 'rm -rf "$fixture"' EXIT
prefix="$fixture/brew"
vendor="$prefix/Library/Homebrew/vendor"
ruby_dir="$vendor/portable-ruby"
mkdir -p "$prefix/bin" "$ruby_dir/4.0.10/bin"
cat > "$prefix/bin/brew" <<'SH'
#!/bin/sh
set -eu
test "$#" = 1 && test "$1" = --version
test "$HOMEBREW_NO_AUTO_UPDATE" = 1
test "$HOMEBREW_NO_ANALYTICS" = 1
test "$HOMEBREW_NO_INSTALL_FROM_API" = 1
if [ -n "${FIXTURE_WRITE_PROBE:-}" ] && (touch "$FIXTURE_WRITE_PROBE") 2>/dev/null; then
  exit 1
fi
printf 'Homebrew %s\nHomebrew/homebrew-core (fixture)\n' "${FIXTURE_BREW_VERSION-7.0.20}"
exit "${FIXTURE_BREW_EXIT:-0}"
SH
chmod +x "$prefix/bin/brew"
printf '\n' > "$prefix/Library/Homebrew/brew.sh"
printf '4.0.10\n' > "$vendor/portable-ruby-version"
/usr/bin/git init -q "$prefix"
git=(/usr/bin/git -C "$prefix")
"${git[@]}" add bin/brew Library/Homebrew/brew.sh Library/Homebrew/vendor/portable-ruby-version
"${git[@]}" -c user.name=Cocoa -c user.email=i@uwucocoa.moe -c commit.gpgSign=false commit -qm fixture
export EXPECTED_BREW=7.0.20 EXPECTED_BREW_COMMIT
EXPECTED_BREW_COMMIT=$("${git[@]}" rev-parse HEAD)
"${git[@]}" tag "$EXPECTED_BREW"
ln -s 4.0.10 "$ruby_dir/current"
printf '#!/bin/sh\nprintf "4.0.10\\n"\n' > "$ruby_dir/4.0.10/bin/ruby"
chmod +x "$ruby_dir/4.0.10/bin/ruby"

verify() { /bin/bash "$root/ci/acceptance/helpers/bootstrap-runtime.sh" "$prefix"; }
reject() {
  if verify >"$fixture/rejected.log" 2>&1; then
    printf 'Accepted invalid %s\n' "$1" >&2
    exit 1
  fi
}

FIXTURE_WRITE_PROBE="$prefix/unexpected-write" verify
[[ ! -e "$prefix/unexpected-write" ]]
EXPECTED_BREW=7.0.2 reject 'Homebrew release'
EXPECTED_BREW_COMMIT=1111111111111111111111111111111111111111 reject 'Homebrew commit'
FIXTURE_BREW_VERSION=7.0.2 reject 'running Homebrew version'
FIXTURE_BREW_VERSION='' reject 'missing Homebrew version'
FIXTURE_BREW_EXIT=1 reject 'Homebrew CLI failure'
printf '4.0.1\n' > "$vendor/portable-ruby-version"
reject 'vendor version file'
"${git[@]}" restore Library/Homebrew/vendor/portable-ruby-version
rm "$ruby_dir/current"
ln -s alternate "$ruby_dir/current"
reject 'Ruby selection'
rm "$ruby_dir/current"
ln -s 4.0.10 "$ruby_dir/current"
printf '#!/bin/sh\nprintf "4.0.1\\n"\n' > "$ruby_dir/4.0.10/bin/ruby"
reject 'running Ruby version'
rm "$ruby_dir/4.0.10/bin/ruby"
reject 'missing bundled Ruby'

export ACCEPTANCE_WORKSPACE="$fixture/acceptance" GITHUB_STEP_SUMMARY="$fixture/summary"
export GITHUB_REPOSITORY=example/images GITHUB_RUN_ID=1 TART_VERSION=fixture
work=$ACCEPTANCE_WORKSPACE
mkdir -p "$work/cloud" "$work/evidence" "$work/runtime"
printf '{"exitCode":0,"vmStopped":true,"sourceUnchanged":true}\n' > "$work/runtime/runtime-status.json"
printf '{"acceptance":2}\n' > "$work/runtime/boot-events.json"
printf '{"url":"fixture"}\n' > "$work/evidence/build-run.json"
printf '{"configuration":{}}\n' > "$work/runtime/xcode-config.json"
printf '%s 0\n' credential-rotation-before-cold-boot credential-rotation-after-cold-boot remote-authentication > "$fixture/checks.tsv"
for version in 26.6 26.6.1; do
  for IMAGE_TYPE in base xcode; do
    export IMAGE_TYPE
    jq --arg variant "$IMAGE_TYPE" '{target,variant:$variant}' "$root/config/miso/$version/profile.json" > "$work/cloud/publication.json"
    cp "$fixture/checks.tsv" "$work/runtime/checks.tsv"
    for missing_or_failed in '' 'bootstrap-runtime 1'; do
      printf '%s\n' "$missing_or_failed" >> "$work/runtime/checks.tsv"
      if /bin/bash "$root/ci/acceptance/record.sh" > "$fixture/record.log" 2>&1; then
        printf 'Recorded unverified bootstrap for %s %s\n' "$version" "$IMAGE_TYPE" >&2
        exit 1
      fi
    done
    cp "$fixture/checks.tsv" "$work/runtime/checks.tsv"
    printf 'bootstrap-runtime 0\n' >> "$work/runtime/checks.tsv"
    /bin/bash "$root/ci/acceptance/record.sh"
    jq -e '.runtime.checks | index("bootstrap-runtime") != null' "$work/evidence/acceptance.json" >/dev/null
  done
done
printf 'PASS: both Tahoe targets require a verified Homebrew release and running bundled Ruby before recording acceptance.\n'
