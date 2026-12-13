.runtime.exitCode == 0 and .runtime.manualGuestRepair == false and
(.runtime | if has("authenticationVerified")
 then .authenticationVerified == true and (.checks | index("remote-authentication") != null)
 else .authenticationAndInputVerified == true end) and
.runtime.bootEvents.acceptance == 2 and
(["health-boot-1", "health-boot-2", "original-requirements", "compile", "health", "final-desktop",
  "credential-rotation-before-cold-boot", "credential-rotation-after-cold-boot"] - .runtime.checks | length == 0) and
(if $variant != "vanilla" then ["base-tools", (if .runtime | has("authenticationVerified") then "accessibility-layout" else "tcc" end), "safari"] - .runtime.checks | length == 0 else true end) and
(if $variant != "vanilla" and (.target == {version:"26.6",build:"25G72"} or .target == {version:"26.6.1",build:"25G76"})
 then (.runtime.checks | index("bootstrap-runtime") != null) else true end) and
(if $variant == "xcode" then ["runtime-startup", "xcode-tools", "xcode-gui"] - .runtime.checks | length == 0 else true end)
