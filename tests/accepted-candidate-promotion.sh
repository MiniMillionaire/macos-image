#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
fixture=$(cd "$(mktemp -d)" && pwd -P)
trap 'rm -rf "$fixture"' EXIT
export HOME="$fixture" GITHUB_STEP_SUMMARY="$fixture/summary" GH_TOKEN=fixture GITHUB_ACTOR=cocoa-xu
export GITHUB_REPOSITORY=MiniMillionaire/macos-image GITHUB_RUN_ID=123 GITHUB_RUN_ATTEMPT=2
export BUILD_RUN=100 ACCEPTANCE_ATTEMPT=1 EXPECTED_CANDIDATE=100-3 IMAGE_PROFILE=26.6 VARIANT=base
EXPECTED_REFERENCE="ghcr.io/minimillionaire/macos-tahoe-base@sha256:$(printf '%064d' 1)"
export EXPECTED_REFERENCE PUBLISHED_TAG=26.6
mkdir "$fixture/bin"
export PATH="$fixture/bin:$PATH"
cat > "$fixture/bin/oras" <<'SCRIPT'
#!/bin/bash
set -eu
case "$1" in
  resolve)
    if [[ "$2" == "$EXPECTED_REFERENCE" ]]; then printf '%s\n' "${2##*@}"; exit 0; fi
    [[ "$2" == "${EXPECTED_REFERENCE%@*}:$PUBLISHED_TAG" && -f "$HOME/tag" ]] || exit 1
    cat "$HOME/tag" ;;
  repo)
    [[ "$2" == tags && -z ${LIST_ERROR:-} ]] || exit 1
    if [[ -f "$HOME/tag" ]]; then echo "$PUBLISHED_TAG"; fi ;;
  login) [[ "$(cat)" == fixture ]] ;;
  tag)
    [[ "$2" == "$EXPECTED_REFERENCE" && "$3" == "$PUBLISHED_TAG" ]] || exit 1
    echo tag >> "$HOME/writes"
    echo "${2##*@}" > "$HOME/tag" ;;
  *) exit 1 ;;
esac
SCRIPT
cat > "$fixture/bin/gh" <<'SCRIPT'
#!/bin/bash
set -eu
if [[ "$1" == api && "$2" == "repos/$GITHUB_REPOSITORY/actions/runs/$BUILD_RUN/attempts/3" ]]; then
  cat "$HOME/source.json"
  exit 0
fi
if [[ "$1" == run && "$2" == download ]]; then
  echo "$7" > "$RUNNER_TEMP/download"
  exit 42
fi
repository=${EXPECTED_REFERENCE%@*}
[[ "$1" == api && "$2" == --paginate && "$3" == "orgs/minimillionaire/packages/container/${repository##*/}/versions?per_page=100" ]]
jq -n --arg digest "$(cat "$HOME/tag")" --arg tag "$PUBLISHED_TAG" '[{name:$digest,metadata:{container:{tags:[$tag]}}},
  {name:"older",metadata:{container:{tags:["miso-26.6-100-1"]}}}]'
SCRIPT
cat > "$fixture/bin/miso" <<'SCRIPT'
#!/bin/bash
set -eu
[[ "$1 $2 $3" == "xcode defaults --config" && -s "$4" ]]
if [[ "$XCODE_FLAVOR" == slim ]]; then [[ ${5:-} == --slim || ${5:-} == --profile ]]; fi
jq -n --arg flavor "$XCODE_FLAVOR" '{flavor:$flavor}'
SCRIPT
chmod +x "$fixture/bin/"*
jq -n --arg reference "$EXPECTED_REFERENCE" --arg runs "https://github.com/$GITHUB_REPOSITORY/actions/runs/" '
  {schemaVersion:1,variant:"base",profile:"26.6",target:{version:"26.6",build:"25G72"},reference:$reference,
   buildRun:($runs+"100"),buildCandidate:"100-3",acceptanceRun:($runs+"123"),acceptanceAttempt:"1",
   constructionVMStarted:false,anonymousDownloadVerified:true,
   diskShrink:{version:1,reserveBytes:8589934592,stepBytes:10000000000,minimumBytes:1,
     targetBytes:10000000000,afterBytes:10000003072,beforeBytes:20000000000,diskState:"fixture"},
   runtime:{exitCode:0,vmStopped:true,sourceUnchanged:true,rosettaInstalled:false,manualGuestRepair:false,
     bootEvents:{acceptance:2},authenticationAndInputVerified:true,
     checks:["health-boot-1","health-boot-2","original-requirements","compile","health","final-desktop",
       "credential-rotation-before-cold-boot","credential-rotation-after-cold-boot","base-tools","bootstrap-runtime","tcc","safari"]}}' \
  > "$fixture/original.json"
record="$fixture/acceptance.json"
promote() { /bin/bash "$root/ci/promote-offline-image.sh" "$record"; }
reject() {
  if promote > "$fixture/rejected.log" 2>&1; then echo "Unexpected promotion: $1" >&2; exit 1; fi
  [[ ! -f "$HOME/writes" ]] || exit 1
}
for change in '.acceptanceRun += "9"' '.acceptanceAttempt = "2"' '.buildRun += "1"' '.buildCandidate = "100-1"' \
  '.profile = "26.6.1"' '.target.build = "25G76"' '.target.version = "26.6.1"' '.variant = "vanilla"' '.reference += "a"' \
  '.runtime.bootEvents.acceptance = 1' '.runtime.exitCode = 1' '.runtime.vmStopped = false' \
  '.runtime.sourceUnchanged = false' '.runtime.review = {accepted:true}' '.runtime.manualGuestRepair = true' \
  '.runtime.checks -= ["bootstrap-runtime"]' '.runtime.checks -= ["tcc"]' '.runtime.checks -= ["credential-rotation-after-cold-boot"]'; do
  jq "$change" "$fixture/original.json" > "$record"
  reject "$change"
done
cp "$fixture/original.json" "$record"
BEFORE_ACCEPTANCE=true reject before-acceptance
REPLACE_EXISTING=true reject replace-existing
LIST_ERROR=true reject registry-error
printf 'sha256:%064d\n' 2 > "$HOME/tag"
reject existing-version
rm "$HOME/tag"
promote
promote
[[ $(wc -l < "$HOME/writes") -eq 1 && $(cat "$HOME/tag") == "${EXPECTED_REFERENCE##*@}" ]]
printf 'PASS: publication requires this accepted candidate and safely retries the same digest.\n'
(
  export IMAGE_PROFILE=26.6.1 PUBLISHED_TAG=26.6.1
  rm "$HOME/tag" "$HOME/writes"
  jq '.profile = "26.6.1" | .target = {version:"26.6.1",build:"25G76"}' "$fixture/original.json" > "$fixture/base-26.6.1.json"
  for change in '.runtime.checks -= ["bootstrap-runtime"]' '.target.build = "25G72"' '.target.version = "26.6"'; do
    jq "$change" "$fixture/base-26.6.1.json" > "$record"
    reject "$change"
  done
  cp "$fixture/base-26.6.1.json" "$record"
  promote
  [[ $(cat "$HOME/tag") == "${EXPECTED_REFERENCE##*@}" ]]
)
export BUILD_RUN_ATTEMPT=3 MACOS_VERSION=26.6 IMAGE_TYPE=base XCODE_FLAVOR=full
jq -n --arg repo "$GITHUB_REPOSITORY" --arg actor "$GITHUB_ACTOR" '
  {id:100,repository:{full_name:$repo},head_repository:{full_name:$repo},status:"completed",
   conclusion:"success",event:"workflow_dispatch",head_branch:"main",head_sha:"revision",
   path:".github/workflows/offline-image.yml",run_attempt:3,actor:{login:$actor},triggering_actor:{login:$actor}}
' > "$fixture/build.json"
source_check() {
  local change=$1 publish=$2 expected=$3 rc=0
  RUNNER_TEMP=$(mktemp -d "$fixture/source.XXXXXXXX")
  export RUNNER_TEMP ACCEPTANCE_WORKSPACE="$RUNNER_TEMP/acceptance-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
  jq "$change" "$fixture/build.json" > "$fixture/source.json"
  PUBLISH_AFTER_ACCEPTANCE="$publish" /bin/bash "$root/ci/acceptance/prepare.sh" > "$fixture/prepare.log" 2>&1 || rc=$?
  if [[ "$expected" == accepted ]]; then
    [[ "$rc" == 42 && $(cat "$RUNNER_TEMP/download") == offline-26.6-base-100-3 ]]
  else
    [[ "$rc" != 0 && ! -f "$RUNNER_TEMP/download" ]]
  fi
}
source_check . true accepted
source_check '.conclusion = "failure"' false accepted
for change in '.conclusion = "failure"' '.status = "in_progress"' '.actor.login = "other"' \
  '.triggering_actor.login = "other"' '.head_repository.full_name = "other/fork"' '.head_branch = "feature"' \
  '.event = "pull_request"' '.run_attempt = 2' '.id = 101'; do
  source_check "$change" true rejected
done
printf 'PASS: only the trusted successful build attempt enters acceptance for publication.\n'
export VARIANT=xcode XCODE_VERSION=27.2
for base in "$fixture/original.json" "$fixture/base-26.6.1.json"; do
  IMAGE_PROFILE=$(jq -r .profile "$base")
  PUBLISHED_TAG="$IMAGE_PROFILE-xcode27.2"
  for XCODE_FLAVOR in full slim; do
    export XCODE_FLAVOR
    package=xcode
    if [[ "$XCODE_FLAVOR" == slim ]]; then package=slim-xcode; fi
    EXPECTED_REFERENCE="ghcr.io/minimillionaire/macos-tahoe-$package@${EXPECTED_REFERENCE##*@}"
    rm -f "$HOME/tag" "$HOME/writes"
    jq --arg ref "$EXPECTED_REFERENCE" --arg flavor "$XCODE_FLAVOR" '
      .variant="xcode" | .reference=$ref | .xcodeFlavor=$flavor |
      .runtime.checks += ["runtime-startup","xcode-tools","xcode-gui"]' "$base" > "$record"
    reject mismatched-xcode-config
    jq --arg flavor "$XCODE_FLAVOR" '.xcodeConfiguration = {flavor:$flavor}' "$record" > "$fixture/xcode.json"
    jq '.runtime.checks -= ["bootstrap-runtime"]' "$fixture/xcode.json" > "$record"
    reject missing-bootstrap-runtime
    cp "$fixture/xcode.json" "$record"
    promote
    [[ $(cat "$HOME/tag") == "${EXPECTED_REFERENCE##*@}" ]]
  done
done
printf 'PASS: Xcode Full and Slim each require the selected MISO configuration and repository.\n'
