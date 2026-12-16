#!/bin/bash
set -euo pipefail
work=${ACCEPTANCE_WORKSPACE:?}
runtime="$work/runtime/runtime-status.json"
jq -e '.exitCode == 0 and .vmStopped and .sourceUnchanged' "$runtime" >/dev/null
grep -qx 'credential-rotation-before-cold-boot 0' "$work/runtime/checks.tsv"
grep -qx 'credential-rotation-after-cold-boot 0' "$work/runtime/checks.tsv"
grep -qx 'remote-authentication 0' "$work/runtime/checks.tsv"
if [[ "$IMAGE_TYPE" != vanilla ]] && jq -e '.baseSecurityProfile == "stock-protections-no-screen-recording" or (.target.version | . == "26.6" or . == "26.6.1")' "$work/cloud/publication.json" >/dev/null; then
  grep -qx 'bootstrap-runtime 0' "$work/runtime/checks.tsv"
fi
diagnostics='Health and boot checks retained; crash archive not collected.'
if [[ -s "$work/runtime/diagnostics.tar" ]]; then
  diagnostics='Crash archive and health checks retained in the acceptance artifact.'
  tar -tf "$work/runtime/diagnostics.tar" > "$work/evidence/diagnostic-files.txt"
  if grep -Eq '[.]panic$' "$work/evidence/diagnostic-files.txt"; then exit 1; fi
  /usr/bin/python3 "$(dirname "$0")/check-control-crashes.py" "$work/runtime/diagnostics.tar"
fi
jq -n --slurpfile publication "$work/cloud/publication.json" \
  --slurpfile runtime "$runtime" \
  --slurpfile build "$work/evidence/build-run.json" \
  --arg date "$(date -u +%FT%TZ)" --arg model "$(sysctl -n hw.model)" \
  --arg macos "$(sw_vers -productVersion)" --arg os_build "$(sw_vers -buildVersion)" \
  --arg tart "$TART_VERSION" \
  --arg diagnostics "$diagnostics" \
  --arg run "https://github.com/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID" \
  --rawfile checks "$work/runtime/checks.tsv" '
  $publication[0] as $p |
  {schemaVersion:1,target:$p.target,profile:$p.profile,publication:$p.publication,variant:$p.variant,reference:$p.reference,
   sourceRevision:$p.revision,buildRun:$build[0].url,buildCandidate:$p.run,
   acceptanceRun:$run,acceptanceAttempt:env.GITHUB_RUN_ATTEMPT,
   anonymousDownloadVerified:true,constructionVMStarted:$p.vmStarted,componentInstallation:$p.componentInstallation,acceptedAt:$date,
   xcodeFlavor:$p.xcodeFlavor,diskShrink:$p.diskShrink,
   runtime:($runtime[0] + {rosettaInstalled:false,manualGuestRepair:false,
     desktopPolicy:{allowedNotificationCenterWindows:1,otherApplicationWindows:0},
     host:{model:$model,macOS:$macos,build:$os_build,tart:$tart},
     checks:($checks | split("\n") | map(select(length > 0) | split(" ")[0])),
     authenticationVerified:true,diagnostics:$diagnostics})}' \
  > "$work/evidence/acceptance.json"
if [[ -f "$work/runtime/stock-construction.json" ]]; then
  jq --slurpfile construction "$work/runtime/stock-construction.json" --slurpfile privacy "$work/runtime/stock-privacy.json" \
    --slurpfile ca1 "$work/runtime/stock-trust-1.log" --slurpfile ca2 "$work/runtime/stock-trust-2.log" \
    --slurpfile backup "$work/runtime/time-machine.log" \
    --slurpfile first "$work/runtime/stock-protections-1.log" --slurpfile second "$work/runtime/stock-protections-2.log" '
    . + $construction[0] | .runtime += {securityProfile:($construction[0].guestSecurityProfile // $construction[0].baseSecurityProfile),
      securityBoots:[$first[0],$second[0]],certificateBoots:[$ca1[0],$ca2[0]],stoppedPrivacy:$privacy[0],timeMachine:$backup[0]}
  ' "$work/evidence/acceptance.json" > "$work/evidence/acceptance-stock.json"
  mv "$work/evidence/acceptance-stock.json" "$work/evidence/acceptance.json"
fi
if [[ "$IMAGE_TYPE" == xcode ]]; then
  jq --slurpfile xcode "$work/runtime/xcode-config.json" \
    '. + {xcodeConfiguration:$xcode[0].configuration}' "$work/evidence/acceptance.json" \
    > "$work/evidence/acceptance-xcode.json"
  mv "$work/evidence/acceptance-xcode.json" "$work/evidence/acceptance.json"
fi
if [[ "$IMAGE_TYPE" == xcode && ${XCODE_FLAVOR:-full} == slim && -f "$work/runtime/stock-construction.json" ]]; then
  jq --slurpfile construction "$work/cloud/spotlight-indexing.json" \
    --slurpfile first "$work/runtime/spotlight-1.log" --slurpfile second "$work/runtime/spotlight-2.log" '
    .spotlightConstruction = $construction[0] | .runtime.spotlightBoots = [$first[0], $second[0]]
  ' "$work/evidence/acceptance.json" > "$work/evidence/acceptance-spotlight.json"
  mv "$work/evidence/acceptance-spotlight.json" "$work/evidence/acceptance.json"
fi
if [[ -f "$work/runtime/service-coverage-1.json" ]]; then
  jq --slurpfile first "$work/runtime/service-coverage-1.json" --slurpfile second "$work/runtime/service-coverage-2.json" \
    '.runtime.servicePolicyBoots = [$first[0],$second[0]]' "$work/evidence/acceptance.json" > "$work/evidence/acceptance-services.json"
  mv "$work/evidence/acceptance-services.json" "$work/evidence/acceptance.json"
fi
if [[ -f "$work/runtime/system-policy-final.json" ]]; then
  jq --slurpfile policy "$work/runtime/system-policy-final.json" \
    --slurpfile boots "$work/runtime/boot-times.json" \
    '.runtime += {systemPolicy:$policy[0],bootTimes:$boots[0]}' "$work/evidence/acceptance.json" \
    > "$work/evidence/acceptance-policy.json"
  mv "$work/evidence/acceptance-policy.json" "$work/evidence/acceptance.json"
fi
jq --slurpfile boots "$work/runtime/boot-events.json" \
  '.runtime.bootEvents = $boots[0]' "$work/evidence/acceptance.json" \
  > "$work/evidence/acceptance-boots.json"
mv "$work/evidence/acceptance-boots.json" "$work/evidence/acceptance.json"
if [[ -f "$work/cloud/inherited-xcode.json" ]]; then
  jq --slurpfile parent "$work/cloud/inherited-xcode.json" \
    '.supersededCandidate = ($parent[0] | {reference,run})' "$work/evidence/acceptance.json" \
    > "$work/evidence/acceptance-derived.json"
  mv "$work/evidence/acceptance-derived.json" "$work/evidence/acceptance.json"
fi
printf 'Runtime acceptance passed for `%s`. The disposable VM is stopped and the source is unchanged.\n' \
  "$(jq -r .reference "$work/evidence/acceptance.json")" >> "$GITHUB_STEP_SUMMARY"
