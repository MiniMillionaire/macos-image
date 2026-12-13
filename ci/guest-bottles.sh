#!/bin/bash
set -euo pipefail
umask 077
version=${1:?Missing profile}
work=${2:?Missing mounted workspace}
control=${3:?Missing private control directory}
case "$version" in
  26.6) build=25G72 ;;
  26.6.1) build=25G76 ;;
  *) exit 1 ;;
esac
[[ $(id -u) == 0 && "$work" == /*/work && ! -L "$work" ]]
stage="$work/bottle-stage"
request="$control/bottle-request.json"
miso="$work/bin/miso"
sha() { /usr/bin/shasum -a 256 "$1" | /usr/bin/awk '{print $1}'; }
pin() { jq -er --arg key "$1" '.[$key] | select(type == "string" and test("^[0-9a-f]{64}$"))' "$request"; }
[[ $(sha "$miso") == 85e262dd578afe747f78ef306cac729a6cd3eb527cc06afd1bc3e4c3cda7366d ]]
/usr/bin/codesign --verify --strict "$miso"
[[ $(sha "$work/recipe.json") == "$(pin recipeSHA256)" &&
   $(sha "$work/base/journal.json") == "$(pin journalSHA256)" &&
   $(sha "$work/base/02-bootstrap/bundle/manifest.json") == "$(pin source02ManifestSHA256)" &&
   $(sha "$stage/factory-result.json") == "$(pin factoryResultSHA256)" &&
   $(sha "$stage/software-layer/layer-manifest.json") == "$(pin layerManifestSHA256)" &&
   ! -e "$stage/03-bottles" && ! -e "$stage/03-receipt.json" ]]
jq -e --arg version "$version" --arg build "$build" '
  .target == {version:$version,build:$build} and .status == "complete" and .stage == "bottle-factory" and
  .baseComplete == false and .originalsUnchanged == true' "$stage/factory-result.json" >/dev/null
formulae=()
while IFS= read -r formula; do
  [[ "$formula" =~ ^[a-z0-9+@._-]+$ ]]
  formulae+=(--formula "$formula")
done < "$stage/shared/roots"
[[ ${#formulae[@]} -gt 0 ]]
"$miso" base bottles install --source "$work/base/02-bootstrap/bundle" --resolution "$stage/shared/resolution" \
  --bottles "$stage/shared/bottles" "${formulae[@]}" --post-install --software-layer "$stage/software-layer" \
  --software-layer-sha256 "$(pin layerManifestSHA256)" --software-layer-recipe "$work/recipe.json" \
  --output "$stage/03-bottles" > "$stage/03-receipt.json"
