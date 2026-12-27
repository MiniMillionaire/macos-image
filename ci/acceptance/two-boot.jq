def native_final:
  .target == {version:"27.3",build:"26C62"} or .target == {version:"27.3.1",build:"26C91"} or
  .target == {version:"27.4",build:"26D5036g"};
def stock_target:
  $variant != "vanilla" and (.target == {version:"26.6",build:"25G72"} or .target == {version:"26.6.1",build:"25G76"} or
    .target == {version:"26.7.5",build:"25G450"} or native_final);
def checked($names): ($names - .runtime.checks | length == 0);
def sha: type == "string" and test("^[a-f0-9]{64}$");
def session: type == "string" and test("^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"; "i");
def spotlight_phase($operation; $build):
  .operation == $operation and .build == $build and (.bootSession | session) and
  (.volumes | type == "array" and map(.mountPoint) == ["/", "/System/Volumes/Data", "/System/Volumes/Preboot"] and
    all(.[]; (.volumeUUID | session) and (.device | test("^disk[0-9]+s[0-9]+(s[0-9]+)?$")) and
      (.status == "Indexing disabled." or .status == "Indexing and searching disabled.")) and
    (map(.volumeUUID) | unique | length == 3));
def spotlight:
  .target.build as $build | .spotlightConstruction as $built | .runtime.spotlightBoots as $boots |
  ($built | spotlight_phase("disable"; $build)) and
  ($boots | type == "array" and length == 2 and all(.[]; spotlight_phase("verify"; $build))) and
  ($boots | map(.bootSession | ascii_downcase)) == (.runtime.securityBoots | map(.bootSession | ascii_downcase)) and
  ([$built.bootSession, $boots[].bootSession] | map(ascii_downcase) | unique | length == 3) and
  ($built.volumes[1].volumeUUID | ascii_downcase) == (.runtime.stoppedPrivacy.dataVolumeUUID | ascii_downcase) and
  all($boots[]; (.volumes | map(.volumeUUID)) == ($built.volumes | map(.volumeUUID))) and
  checked(["spotlight-1", "spotlight-2"]);
def stock_security:
  native_final as $native |
  ($native and $variant == "xcode" and .xcodeFlavor == "slim") as $slim |
  (if $slim then .guestSecurityProfile == "sip-disabled-no-screen-recording" and
    (.runtime.servicePolicyBoots | type == "array" and length == 2 and all(.[]; .configuredServices == 103 and .disabledTargets == 105)) and
    (.runtime.servicePolicyBoots | map(.bootSession)) == (.runtime.securityBoots | map(.bootSession)) and
    checked(["system-policy-boot-1","system-policy-boot-2","control-intents-boot-1","control-intents-boot-2"])
   else (.guestSecurityProfile // .baseSecurityProfile) == .baseSecurityProfile end) and
  .baseSecurityProfile == "stock-protections-no-screen-recording" and
  (if $native and $variant == "base" then .constructionVMStarted == false
   else .constructionVMStarted == true end) and .runtime.securityProfile == (.guestSecurityProfile // .baseSecurityProfile) and
  .runtime.authenticationVerified == true and
  (.runtime.securityBoots | type == "array" and length == 2 and
    all(.[]; (.bootSession | session) and .sipEnabled == ($slim | not) and .authenticatedRootEnabled == true and
      .loginUsers == ["admin"] and .sshProbeScreenRecordingAllowed == false) and (map(.bootSession | ascii_downcase) | unique | length == 2)) and
  (.certificateTrust.profileSnapshotSHA256 | sha) and (.certificateTrust.profileClassificationSHA256 | sha) and
  (.runtime.certificateBoots | type == "array" and length == 2 and
    all(.[]; .pythonDefaultMatches == true and (if $native then .appleRoots == 147 and .rootCount == 180 else .appleRoots == 156 and .rootCount == 188 end) and
      (.bundleSHA256 | sha) and (.fingerprintsSHA256 | sha)) and
    (map(del(.bootSession)) | unique | length == 1)) and
  (.runtime.certificateBoots | map(.bootSession)) == (.runtime.securityBoots | map(.bootSession)) and
  .runtime.certificateBoots[0].classificationSHA256 == .certificateTrust.profileClassificationSHA256 and
  (.runtime.stoppedPrivacy | (.dataVolumeUUID | session) and (.stores | keys == ["admin","system"] and
    all(.[]; .explicitAllowCount == 0 and (.databasePresent | type == "boolean") and (.overrideFiles | type == "array")))) and
  (.runtime.timeMachine | (.mode == "explicitly-disabled" or .mode == "unconfigured") and
    .configuredDestinations == 0 and .backupRunning == false) and
  checked(["stock-trust-1","stock-trust-2","time-machine","stock-protections-1","stock-protections-2","base-tools","bootstrap-runtime","safari-service"]) and
  (if $variant == "base" then (.constructionSHA256 | sha) and .construction.target == .target and
    .construction.baseSecurityProfile == .baseSecurityProfile and
    .construction.finalStopped == true and
    (if .target == {version:"26.7.5",build:"25G450"} then
       .construction.vmStarted == true and .construction.parentUnchanged == true and .construction.preservedBaseTools == true and
       (.construction.certificateTrustSHA256 | sha) and
       (if .construction.stage == "native-software-layer" then
         .construction.method == "accepted-software-layer" and .construction.softwareParentUnchanged == true and
         (.construction.parentReference | test("^ghcr[.]io/minimillionaire/macos-tahoe-vanilla@sha256:[a-f0-9]{64}$")) and
         (.construction.softwareParentReference | test("^ghcr[.]io/minimillionaire/macos-tahoe-base@sha256:[a-f0-9]{64}$")) and
         ([.construction.systemParentConfigurationSHA256,.construction.softwareParentConfigurationSHA256,
           .construction.softwareInstallationSHA256,.construction.softwareConfigurationSHA256] | all(.[]; sha))
        else .construction.stage == "native-upgrade" and .construction.method == "installer" and
         (.construction.parentReference | test("^ghcr[.]io/minimillionaire/macos-tahoe-base@sha256:[a-f0-9]{64}$")) and
         (.construction.parentConfigurationSHA256 | sha) end)
     else .construction.stage == "base-final" and
       (if $native then .construction.vmStarted == false and (.construction.buildJournalSHA256 | sha) and (.construction.recipeSHA256 | sha)
        else .construction.vmStarted == true and (.construction.source.applicationCheckpointSHA256 | sha) and (.construction.certificateInputsSHA256 | sha) end) and
       (.construction.stages | keys == ["certificates","cleanup","security","settings"] and all(.[];sha)) end) and
    .runtime.certificateBoots[0].bundleSHA256 == .certificateTrust.bundleSHA256 and
    .runtime.certificateBoots[0].fingerprintsSHA256 == .certificateTrust.fingerprintsSHA256
   else (.parentReference | type == "string" and test(if $native then "^ghcr[.]io/minimillionaire/macos-golden-gate-base@sha256:[a-f0-9]{64}$" else "^ghcr[.]io/minimillionaire/macos-tahoe-base@sha256:[a-f0-9]{64}$" end)) end);
.runtime.exitCode == 0 and .runtime.manualGuestRepair == false and
(.runtime | if has("authenticationVerified")
 then .authenticationVerified == true and (.checks | index("remote-authentication") != null)
 else .authenticationAndInputVerified == true end) and
.runtime.bootEvents.acceptance == 2 and
checked(["health-boot-1", "health-boot-2", "original-requirements", "compile", "health", "final-desktop",
  "credential-rotation-before-cold-boot", "credential-rotation-after-cold-boot"]) and
(if stock_target then stock_security
 elif $variant != "vanilla" then checked(["base-tools", (if .runtime | has("authenticationVerified") then "accessibility-layout" else "tcc" end), "safari"])
 else true end) and
(if $variant == "xcode" then checked(["runtime-startup","xcode-tools"]) and
  (if stock_target then (if .xcodeFlavor == "slim" then spotlight else true end) and checked(["xcode-ddi","mobile-tools"]) and (.runtime.checks | any(.[]; startswith("simulator-")))
   else checked(["xcode-gui"]) end) else true end)
