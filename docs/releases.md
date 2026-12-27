# Publishing

## Automated release

Run **Build and release macOS image** from `main` as the trusted repository actor.
Choose the macOS profile, `vanilla`, `base`, or `xcode`, and the configured Xcode
version and flavor when applicable. Set `publish: false` to construct and accept
without changing registry tags. The job uses the existing self-hosted Apple
silicon runner. Profiles requiring privileged host construction use its authorized
`MISO_ROOT_COMMAND`. Packer with the pinned
Tart plugin, Go, Tart, Xcode command-line tools and Homebrew OpenSSL must be
available on that runner. `XCODE_BASE_URL` remains a repository secret.

Each new construction first checks the runner's disk-inspection command with
standard input closed and a 30-second deadline. A failed `host-access` stage
preserves the build workspace and reports the missing runner prerequisite.
Select **Re-run failed jobs** after restoring the runner's build privileges.

When a guest provisioning step fails, keep its stage log and correct the recipe.
Validate the change on a disposable clone, then run construction and the two
independent acceptance boots in CI. A successful diagnostic boot covers only the
step it tested.

For Xcode on macOS 26.6 (25G72) or 26.6.1 (25G76), pass the published Base
manifest digest as `parent_digest` and leave `parent_run_id` empty. The release
checks the Base version, build and security profile against the registry.
The enrolled builder handles offline disk operations. Slim applies the recipe's
optional service and indexing settings to a separate Base copy before Xcode
installation. Both flavors inherit the parent's Gatekeeper settings.

For other IPSW-based derivatives, `parent_run_id` can reuse an existing offline build
whose matching evidence artifact remains available. Base uses a Vanilla parent;
Xcode uses a Base parent. Parent identity and provenance use the existing import
checks, and successful construction retains the imported parent cache. Leave it
empty to construct the required parents in the same job. Native Tahoe Xcode
profiles already select their pinned Base without a parent run ID.

For the 26.6 and 26.6.1 Vanilla parents, **Prepare stopped Base bootstrap** on
`main` builds stages 01 (static) and 02 (Homebrew bootstrap) with MISO 0.5.27.
The profile's checked-in Vanilla acceptance receipt pins the construction run
and published OCI digest. The job uses the same parent importer, policy
inspection and Base recipe generation as the release workflow. A disposable
clone of the enrolled `ci-fixtures/25G72` builder performs privileged disk
operations inside the guest. The self-hosted runner uses its normal login
account. The target remains stopped. A complete
`base prepare` result in `base-software/<build>` under the image cache is
replayed offline. MISO verifies the target, configuration and input receipts
before use. A matching retained parent and sealed carrier allow a COW build
using twice the parent receipt's shrink reserve for scratch space. A fresh
import uses the regular offline build space requirement.

The `bootstrap-<profile>-<run>-<attempt>` artifact contains `checkpoint.json`.
Its `workspace` is relative to the runner's macos-image storage directory
(default `~/.local/share/macos-image`). The private APFS image at
`<workspace>/<carrier.path>` retains the accepted Vanilla, prepared software,
recipe and stopped checkpoint. The receipt pins the APFS volume UUID and the
recipe and journal inside `<carrier.work>`. Read the original with a read-only
mount, or clone it before resuming preparation. Retire the private image after
dependent stages finish.

The job performs construction, mandatory logical disk shrinking, two cold boots,
functional acceptance, publication, eligible stable aliases, and payload cleanup.
Acceptance uses a separate APFS clone of the local result, avoiding a candidate
upload and download. Existing version tags require matching publication receipts;
this workflow does not replace previously released images. Prereleases never
advance stable aliases, and older stable backfills cannot lower `latest`.

IPSW profiles retain the MISO construction path. Profiles with `updateProfile`
use the existing pinned native installer or software-update route. Construction
finishes post-upgrade setup, prepares inherited tool metadata, removes inherited
Rosetta, and shuts down before acceptance. The
acceptance clone receives no interactive repair. Tahoe Xcode profiles use their
digest-pinned `nativeBase`, the pinned XIP in their input configuration, native
Xcode component installation, and the same functional acceptance scripts.
The 26.7.5 Base starts from its accepted Vanilla image and copies the approved
software from the protected 26.6.1 Base, preserving stock protections. Its native Xcode build reads
`native-tools-27.3.json` for fixed developer-tool versions, archives and checksums.
`ci/prepare-native-tools.py` can reuse retained archives through `--reuse`;
`NATIVE_TOOL_INPUTS` selects a previously prepared directory whose receipt and
file identities are checked before reuse. Native Full and Slim retain the
complete Apple-signed Xcode application and all nine SDKs; the selected simulator
runtimes differ by flavor.
The 26.7.5 profile installs the exact simulator builds through Xcode's managed
MobileAsset downloads. Directory imports did not retain usable mounts across
cold boots on this release. Metal continues to use its verified native export.
Both native routes apply the declared image system policy to a separate parent
clone before its first boot, renewing the inherited Gatekeeper rearm timestamp.

For Tahoe 25G72 and 25G76, Base and Xcode acceptance runs the pinned Homebrew
and its bundled Portable Ruby on the first boot. The profile pins the Homebrew
commit, the Base configuration pins its release, and that commit identifies the
Portable Ruby version. Promotion requires the successful `bootstrap-runtime`
check in the acceptance receipt.

The `27.4-beta1` Base profile targets macOS 27.4 build `26D5036g` and uses
`stock-protections-no-screen-recording`. Construction runs offline from the
matching Vanilla image. Acceptance uses a disposable clone and requires SIP,
Authenticated Root, Screen Recording consent, the pinned Homebrew bootstrap,
and the measured certificate roots across two cold boots. Publication uses
`27.4-beta1` and the `27.4-beta` alias without advancing stable tags.
Stopped privacy inspection uses `MISO_ROOT_COMMAND` or noninteractive `sudo`
to read root-owned TCC stores while preserving filesystem ownership.
The security stage revokes the recognized inherited MISO Screen Recording grant
and performs a fresh read-only consent audit; unknown grants fail construction.

Use **Re-run failed jobs** on the same runner to reuse an unchanged completed
construction or acceptance. The durable recipe must still match the commit,
profile, MISO version and publication mode. An interrupted construction restarts
from its pinned cached inputs. A failed upload keeps the accepted source for
retry; completed publication and interrupted cleanup do not rebuild it. Source
mutation fails closed. Active or mounted disks cannot be removed by cleanup.

Set `storage_directory` to an existing APFS directory, or use the repository's
`IMAGE_STORAGE_DIRECTORY` variable. Otherwise durable release workspaces live in
`~/.local/share/macos-image/releases/<run-id>`. Successful Xcode and Vanilla
payloads are retired; the accepted Base source remains available for derivatives.
Failed runs retain their evidence and current payloads for diagnosis and retry.

The `release-<run-id>-<attempt>` artifact contains acceptance records, component
receipts, construction evidence, and `stages.jsonl` with elapsed seconds and exit
codes. Each stage also retains `/usr/bin/time -lp` resource counters, including
CPU time, maximum resident set size and block I/O operations. These describe the
measured process tree; work delegated to an external privilege service is not
included in its memory and I/O counters. MISO journal summaries preserve their
existing timing metadata. Nested
timings such as execution-environment preparation and its file-copy time must
not be added together. No extra whole-image hash pass is introduced for timing.

## Separate candidate workflows

The existing build, verification and promotion workflows remain available:

| Workflow | Purpose |
| --- | --- |
| Build offline macOS images | Build and upload a candidate; Xcode components install in an isolated VM |
| Verify offline macOS images | Download and test a disposable clone on the M5 |
| Publish accepted offline macOS images | Publish the accepted digest and remove its temporary tags |

## Build

Run **Build offline macOS images** from `main`. Select `macos_version` and
`image_type` (`vanilla`, `base`, or `xcode`). Configuration lives under
`config/miso/<macos_version>/`.

Missing parents are built in order: Vanilla → Base → Xcode. Set `parent_run_id`
to reuse a published Vanilla build for Base, or a Base build for Xcode. Its build
artifact must still be available; retention is 30 days.

For consecutive Xcode builds on the same self-hosted runner, set
`keep_parent_image: true` to retain the imported parent. The next build with the
same parent and disk size reuses it without downloading it again. Leave the
option off on the last build to use and then remove that parent. Only one parent
is retained, outside the runner's temporary directory; changing the parent or
disk size replaces it. Other build files are cleaned normally.

For Xcode, select a configured `xcode_version`, such as `27.1-rc`, and
`xcode_flavor: full` or `slim`. Set the repository secret `XCODE_BASE_URL` to the
private download base URL. The configured Apple archive filename is appended.

To replace Android in an existing Xcode image, set its build as `parent_run_id`
and set `xcode_tools: android`. The parent must be a completed, never-booted MISO
image. Set `xcode_tools: components` to replace legacy simulator installations
with Xcode-managed components. This mode also accepts a native Xcode parent and
uses an ordinary Tart clone, without importing it as an unbooted MISO bundle.
Both paths require VM acceptance.

macOS, Base, the Xcode application, and developer tools are assembled offline.
An isolated builder replaces legacy simulator copies with Apple's managed
installations. It runs `xcodebuild -downloadPlatform` and `-downloadComponent` commands, using
the configured runtime builds and arm64 architecture. It waits for installation
transactions to finish, verifies one available installation per runtime, and
shuts down before export. This stage needs a running VM slot but no VNC interaction.
The final Xcode image is not an unbooted MISO source for subsequent offline edits.

Starting with macOS 27.3, Slim acceptance runs the Shortcuts client after each
cold boot. WidgetKit controls use its intent provider. The check also runs on
newer targets even when their service policy falls back to a broader rule.
The acceptance recorder rejects a real SIGTRAP from the built-in Screenshot,
Display, or Window Manager control in the guest crash archive. Each failure
identifies the original IPS report for inspection.

The macOS 26.7 through 26.7.3 `config/tahoe-<version>.env` profiles use
`scripts/image update` with pinned 26.6.2 parents. Versions 26.7, 26.7.1, and
26.7.2 use Apple's full installer to select the exact older release; each
installer's size and SHA-256 are pinned in its profile.
Version 26.7.3 uses the exact same-major software update. Each variant keeps
its own parent digest and inherited toolset.

Both methods grow the stopped disk and then explicitly grow and verify the guest
APFS container before staging downloads. Vanilla has no guest agent to perform
that second step. Both methods configure Screen Sharing after the upgrade.
Complete the existing post-upgrade startup and desktop cleanup stages before
removing Rosetta: Apple can queue its installation for the next boot. If the
upgraded construction VM shows a lock screen, authenticate normally through guest
Screen Sharing or the VM console before preparing the independent acceptance
clone; that clone must cold-boot to an unlocked desktop without intervention.
The inherited Base toolset uses Homebrew 7.0.2. Pin its formula metadata to the
installation-time core snapshot `db131bf51ae092c2f193e865cc346b2a1adefed8` so the
installed bottles retain matching dependency declarations. Base acceptance reads
a dedicated TextEdit window through Accessibility. Xcode acceptance checks its
first-launch windows and controls. CI records the outcome without capturing the
display or asking for screen recording access.
On the stopped image, apply the Screen Sharing input policy with
`sudo python3 scripts/configure-screen-sharing-policy.py
<image-directory>`. Before local publication, remove inherited Rosetta artifacts
with `scripts/remove-rosetta`, then shrink and accept the image against the current
requirements.
The corresponding `config/miso/<version>/profile.json` supplies publication
identity and the automated native route; it is not an input to the offline IPSW
build workflow.

Build artifacts retain the intermediate `offline-source-manifest.json` and
`offline-export.json` separately from the native component receipt. Their disk
hashes describe the offline intermediate, not the final, booted Xcode image.

Vanilla and Base use hosted Apple silicon runners. Xcode uses the M5 runner with
administrator access through `sudo -n` or the authorized `MISO_ROOT_COMMAND`
repository variable for offline assembly. Component-only refresh and VM acceptance
run as the ordinary runner user. Registry transfers use 4 concurrent requests on hosted
runners and 8 on the M5, unless `MISO_TRANSFER_CONCURRENCY` overrides them.

## Verify

After a successful build, run **Verify offline macOS images** with its
`build_run_id` and matching version, image type and Xcode flavor. The
`image-acceptance` environment requires Cocoa or a repository administrator to
approve the M5 job.

The job downloads the candidate once, boots a disposable clone, runs functional
checks, stops the VM and uploads logs and an acceptance record. Download progress
and test output are visible in CI. Xcode acceptance starts its runtime checks as
soon as first-boot SSH connects: it installs and launches an iOS app, runs XCTest
on the simulator, and repeats after at least 11 minutes. Runtime inventory and
paths are monitored throughout. This does not delay the image's readiness signal.

Review the acceptance artifact, including diagnostics, then commit its
`evidence/acceptance.json` under `config/miso/<macos_version>/`:

- `acceptance-vanilla.json` or `acceptance-base.json`
- `acceptance-xcode-<xcode_version>.json` for full Xcode
- `acceptance-slim-xcode-<xcode_version>.json` for Slim Xcode

## Publish

Run **Publish accepted offline macOS images** with matching inputs. It verifies
the committed acceptance record, publishes the recorded digest and removes the
build's temporary candidate tags.

Vanilla and Base tags use the macOS version, such as `27.0.1`. Xcode tags include
both versions, such as `27.0.1-xcode27.1-rc`. Slim uses the same tag in the separate
`macos-golden-gate-slim-xcode` package. No CI run suffix remains on the formal tag.

The workflow refuses to replace an existing version tag with a different digest.
Published images can be downloaded with any compatible OCI client, including Tart.
See [Validation](validation.md) for historical releases and retained evidence.

### Publish a locally accepted image

For an image already built and accepted on the self-hosted Xcode runner, prepare
`~/.local/share/macos-image/publications/<id>/` and dispatch the same publication
workflow with `local_publication: <id>` and matching image/profile inputs. This
uploads the existing image with the job's package permission, without rebuilding,
booting a VM or requiring a personal registry token.

The private directory contains:

- `source-directory.txt`: the absolute path to the accepted Tart-compatible image.
- `source-state.txt`: the accepted source's `stat -f '%i %z %b %.9Fm %.9Fc'` output
  for `disk.img`, `nvram.bin`, then `config.json`. Capture this state before VM
  acceptance and confirm it remains unchanged afterward. Never refresh the record
  to admit a modified source.
- `acceptance.json`: the reviewed local acceptance record, with `target`, `variant`
  (`vanilla`, `base`, `xcode` or `xcode-slim`), `customTag`, `misoVersion`, `prerelease`,
  `reviewAccepted: true`, and the successful `runtime` result including its check
  names. Xcode records also contain `xcodeConfiguration` and the completed
  `componentInstallation` receipt; `parentReference` is optional.

Run `bash ci/publish-local-image.sh --check` with the matching workflow environment
to validate the record and source locally before dispatch. Local publication
requires completed acceptance. Replacing a tag also requires `replace_existing`
and its exact previous digest in `replacesReference`. It retains each upload
attempt, verifies the anonymous manifest and configuration, and writes
`publication.json` only after verification. A retry can reuse a matching upload
receipt without transferring the image again. The published receipt is also saved
as a workflow artifact; source paths and private input URLs are not included.

A disk-only resize can reuse the published source's successful content acceptance
without downloading it again for acceptance or repeating Xcode and simulator tests.
Keep that original record in `acceptanceInheritance`, bound to the exact immutable
`parentReference` and `replacesReference`. Its target, variant and Xcode configuration
must match the replacement. The record must include its verified download,
acceptance date and successful content checks; an explicit failed review is rejected.

For this path, set `transformation: "disk-shrink"` and
`constructionVMStarted: false`, and leave `componentInstallation` empty. The new
`runtime` result has `validationScope: "disk-shrink"` and records only the fresh
disposable clone's cold boot, SSH and System/Data filesystem checks. The clone must
be stopped and its source unchanged. Retain the matching shrink receipt and source
state as usual; inherited content checks must not be reported as newly executed.
