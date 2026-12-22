#!/bin/bash

policy() {
  if [[ $(jq -r '.inspectBasePolicy // false' "$profile") != true ]]; then return; fi
  privileged "${miso_command[@]}" base prepare-policy --source "$work/vanilla" \
    --security "$config/security.json" --settings "$config/settings.json" \
    --output "$work/target-policy" | tee "$evidence/policy.json" >/dev/null
  mkdir -p "$evidence/policy"
  local name
  for name in security settings; do
    privileged cat "$work/target-policy/$name.json" > "$evidence/policy/$name.json"
  done
}

record() {
  local path=$1
  jq -n --arg path "$path" --argjson bytes "$(privileged stat -f %z "$work/$path")" \
    --arg sha256 "$(privileged shasum -a 256 "$work/$path" | awk '{print $1}')" \
    '{path:$path,bytes:$bytes,sha256:$sha256}'
}

base_recipe() {
  privileged test -f "$work/vanilla/manifest.json"
  local boot=boot material=policy-material
  if privileged test -f "$work/parent-boot/journal.json"; then
    boot="parent-boot"
    material="parent-boot"
  fi
  privileged test -f "$work/$boot/journal.json"
  privileged test -f "$work/$material/journal.json"
  privileged jq -e --argjson target "$target" '.target == $target and .construction_vm_started == false and
    .runtime_verified == false and (.base_complete != true) and (.xcode_stages == null)' \
    "$work/vanilla/manifest.json" >/dev/null
  jq -n --argjson manifest "$(record vanilla/manifest.json)" --argjson target "$target" \
    --arg reference "$(jq -er .reference "$work/parent-publication.json")" \
    '{target:$target,sourceManifest:$manifest,reference:$reference,vmStarted:false}' > "$evidence/parent.json"
  mkdir "$work/plans"
  cp "$root/data/github_known_hosts" "$work/plans/github_known_hosts"
  cp "$config/trust-snapshot.json" "$work/plans/trust-snapshot.json"
  local agent python snapshot classification runner
  agent=$(jq -er '.taps[].formulas[] | select(.name == "tart-guest-agent") |
    .version + (if .revision == 0 then "" else "_" + (.revision|tostring) end)' "$work/software/taps/plan.json")
  local policy_directory="$config"
  if [[ $(jq -r '.inspectBasePolicy // false' "$profile") == true ]]; then
    policy_directory="$work/target-policy"
  fi
  for name in security settings; do
    privileged jq --arg version "$agent" '.tartVersion = $version' "$policy_directory/$name.json" > "$work/plans/$name.json"
  done
  snapshot=$(record plans/trust-snapshot.json)
  jq --arg hash "$(jq -r .sha256 <<< "$snapshot")" '.snapshot_sha256 = $hash' \
    "$config/trust-classification.json" > "$work/plans/trust-classification.json"
  classification=$(record plans/trust-classification.json)
  python=$(jq -er '[.formulae|keys[]|select(startswith("python@"))] |
    sort_by(split("@")[1]|split(".")|map(tonumber)) | last' "$work/software/core/resolution.json")
  jq -n --argjson snapshot "$(jq '.path = "trust-snapshot.json"' <<< "$snapshot")" \
    --argjson classification "$(jq '.path = "trust-classification.json"' <<< "$classification")" \
    --arg python "$python" --argjson target "$target" '{schemaVersion:1,target:$target,
      snapshot:$snapshot,classification:$classification,pythonFormula:$python,
      pythonExecutable:($python|sub("@";""))}' > "$work/plans/certificates.json"
  runner=$(jq -er '.runner.path' "$work/software/runner/resolution.json")
  jq -n --argjson runner "$(record "software/runner/$runner")" \
    --argjson release "$(record software/runner/release.json)" \
    --argjson hosts "$(record plans/github_known_hosts)" \
    --argjson bootstrap "$(record software/bootstrap/archive.json)" \
    --argjson bottles "$(record software/core/resolution.json)" \
    --argjson ruby "$(record software/ruby/plan.json)" \
    --argjson packages "$(record software/packages/plan.json)" \
    --argjson taps "$(record software/taps/plan.json)" \
    --argjson gcm "$(record software/gcm/plan.json)" \
    --argjson security "$(record plans/security.json)" \
    --argjson settings "$(record plans/settings.json)" \
    --argjson certificates "$(record plans/certificates.json)" \
    --argjson target "$target" --arg username "$username" --arg boot "$boot" --arg material "$material" \
    --argjson formulae "$(jq '[.selectedRoots[]]|unique' "$work/software/core/resolution.json")" '
    {schemaVersion:1,target:$target,username:$username,steps:[
      {stage:"static",files:{runner:$runner,"runner-release":$release,"known-hosts":$hosts},directories:{}},
      {stage:"bootstrap",files:{archive:$bootstrap},directories:{}},
      {stage:"bottles",files:{resolution:$bottles},directories:{bottles:"software/bottles"},formulae:$formulae},
      {stage:"ruby",files:{plan:$ruby},directories:{inputs:"software/ruby"}},
      {stage:"packages",files:{plan:$packages},directories:{inputs:"software/packages"}},
      {stage:"taps",files:{plan:$taps},directories:{inputs:"software/taps"}},
      {stage:"gcm",files:{plan:$gcm},directories:{inputs:"software/gcm"}},
      {stage:"security",files:{plan:$security},directories:{boot:$boot,material:$material}},
      {stage:"settings",files:{plan:$settings},directories:{}},
      {stage:"certificates",files:{plan:$certificates},directories:{inputs:"plans"}}
    ]}' > "$work/recipe.json"
  cp "$work/recipe.json" "$evidence/recipe.json"
}
