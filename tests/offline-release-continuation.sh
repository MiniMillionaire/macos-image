#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

workflow=.github/workflows/offline-release-continuation.yml
step() {
  ruby -ryaml -e 'puts YAML.load_file(ARGV[0]).fetch("jobs").fetch(ARGV[1]).fetch("steps").find { |s| s["name"] == ARGV[2] }.fetch("run")' "$@"
}
step .github/workflows/offline-image.yml build 'Record requested release' > "$work/record"
step "$workflow" request 'Find the release request from this build attempt' > "$work/find"
step "$workflow" request 'Validate the candidate against the release profile' > "$work/validate"
export RUNNER_TEMP="$work" GITHUB_OUTPUT="$work/output" GITHUB_REPOSITORY=MiniMillionaire/macos-image
export BUILD_RUN=100 BUILD_ATTEMPT=2 GITHUB_RUN_ID=100 GITHUB_RUN_ATTEMPT=2 IMAGE_PROFILE=26.6
export BUILD_SHA=0123456789012345678901234567890123456789 GITHUB_SHA=0123456789012345678901234567890123456789
export TARGET_VARIANT=xcode XCODE_VERSION=27.2 XCODE_FLAVOR=slim
tag="ghcr.io/minimillionaire/macos-tahoe-slim-xcode@sha256:$(printf %064d 1)"
candidate="$work/offline-evidence/xcode"
mkdir -p "$candidate" "$work/bin"
echo exit=0 | tee "$candidate/export.status" > "$candidate/publish.status"
jq -n --arg ref "$tag" --arg sha "$BUILD_SHA" '{
  profile:"26.6",target:{version:"26.6",build:"25G72"},publication:{tag:"26.6",prerelease:false},
  variant:"xcode",run:"100-2",revision:$sha,uploaded:true,reference:$ref,xcodeVersion:"27.2",xcodeFlavor:"slim"
}' > "$candidate/publication.json"

bash -e "$work/record"
cp "$work/release-request.json" "$work/original"
(cd "$work" && zip -q request-fixture.zip release-request.json)
cat > "$work/bin/gh" <<'MOCK'
#!/bin/bash
set -eu
case "$*" in
  "api --paginate repos/$GITHUB_REPOSITORY/actions/runs/100/artifacts?per_page=100") cat "$RUNNER_TEMP/artifacts" ;;
  "api repos/$GITHUB_REPOSITORY/actions/artifacts/99/zip") cat "$RUNNER_TEMP/request-fixture.zip" ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$work/bin/gh"
export PATH="$work/bin:$PATH"
echo '{"artifacts":[{"name":"release-request-100-1"},{"name":"offline-26.6-xcode-27.2-slim-100-2"}]}' > "$work/artifacts"
: > "$GITHUB_OUTPUT"
bash "$work/find"
[[ ! -s "$GITHUB_OUTPUT" ]]
digest=$(shasum -a 256 "$work/request-fixture.zip" | cut -d' ' -f1)
jq -n --arg digest "sha256:$digest" '{artifacts:[{id:99,name:"release-request-100-2",expired:false,size_in_bytes:540,digest:$digest}]}' > "$work/artifacts"
bash "$work/find"
grep -qx 'found=true' "$GITHUB_OUTPUT"
bash "$work/validate"
sed -n 's/^coordinates=//p' "$GITHUB_OUTPUT" | jq -e --arg ref "$tag" '.profile == "26.6" and .reference == $ref and .variant == "xcode" and .xcodeFlavor == "slim"' >/dev/null
for modification in '.run="100-1"' '.revision="wrong"' '.profile="../26.6"' '.target.build="25G76"' '.xcodeFlavor="full"' '.reference |= sub("sha256:";"bogus:")'; do
  jq "$modification" "$work/original" > "$work/release-request.json"
  if bash "$work/validate"; then echo "Invalid request accepted: $modification" >&2; exit 1; fi
done
jq --arg ref "${tag/-slim-xcode/-vanilla}" '.variant="vanilla" | .reference=$ref | .xcodeVersion=null | .xcodeFlavor=null' "$work/original" > "$work/release-request.json"
bash "$work/validate"
tail -1 "$GITHUB_OUTPUT" | sed 's/^coordinates=//' | jq -e '.variant == "vanilla" and .xcodeVersion == "" and .xcodeFlavor == "full"' >/dev/null
jq '.artifacts[0].digest="sha256:"+("0"*64)' "$work/artifacts" > "$work/bad-digest"
cp "$work/artifacts" "$work/good-artifacts"
mv "$work/bad-digest" "$work/artifacts"
if bash "$work/find"; then echo 'Wrong release request digest accepted' >&2; exit 1; fi
mv "$work/good-artifacts" "$work/artifacts"
jq '.artifacts += .artifacts' "$work/artifacts" > "$work/duplicate"
mv "$work/duplicate" "$work/artifacts"
if bash "$work/find" 2>/dev/null; then echo 'Duplicate release request accepted' >&2; exit 1; fi
echo exit=1 > "$candidate/publish.status"
if bash -e "$work/record"; then echo 'Failed publication accepted' >&2; exit 1; fi
echo 'PASS: only a verified request for the exact successful build attempt proceeds to acceptance.'
