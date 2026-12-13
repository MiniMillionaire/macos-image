# Build an offline Base bottle layer

Run this command on macOS after the dedicated bottle factory has stopped and its APFS Data volume is mounted read-only with ownership enabled.

```sh
python3 ci/construction/bottle-layer/create.py \
  --policy "$factory_policy" --policy-sha256 "$policy_sha256" \
  --receipt "$factory_receipt" --receipt-sha256 "$receipt_sha256" \
  --source-data "$mounted_data" --output "$new_layer_directory"
```

The last stdout line is the SHA-256 of `layer-manifest.json`, used by MISO's `--software-layer-sha256`. Qualification failures leave the requested output path absent. A successful directory contains the manifest, the PAX archive, the source receipt, before and after inventories, the approval and the approved path plan.

## Factory inputs

The caller obtains the two digests independently of the nominated files. The policy's `target` must equal the recipe, resolution, selected bottles and stopped factory identity. `inputs` maps `recipe`, `resolution`, `selection` and `bootstrapInventory` to JSON paths relative to the policy, and `bottles` to the original verified bottle archive directory. `pins` maps those four JSON input names to their SHA-256 digests, plus `source02Manifest`, `bootstrapDisk`, `miso` and `installer` to their release pins. The policy also specifies `formulaRoots`, `bottleCount`, `postInstall` and `approvedPublicTaps`. Every installed keg receipt must match the selected source, immutable bottle metadata, version and resolved dependencies.

The authenticated factory receipt binds its inputs, exact regular stage command, successful guest exit, unchanged source and stopped state. Its `artifacts` and `evidence` hashes bind these sibling files under `control/`.

- `before.jsonl.gz` and `after.jsonl.gz` contain native file metadata and content digests for the allowed Homebrew software trees.
- `before-counts.json` and `after-counts.json` identify any excluded private path roots by their path hash and file type.
- `bottle-result.json` and `runtime.json` record the exact installed set, dependency validation and formula-specific post-install checks. The current application profile verifies the public CA bundle, OpenSSL, Python venv creation and a GCC compile-and-execute test.

The verifier holds both Git configurations at their trusted bootstrap state and only accepts the explicitly listed public tap and its empty lock file in the user's Homebrew trust directory. It checks root containment, duplicate paths, in-scope link targets and complete hardlink groups before archiving.

## Public bottle members with private-looking names

A policy may name exact upstream fixture files in `verifiedBottleFixtures`. Each entry includes `formula`, `archiveSHA256`, the exact archive `member`, its `kind`, `bytes`, `sha256`, `mode`, `mtime` and the final `pathSHA256`. The verifier takes these bytes directly from the pinned original public archive and checks the stopped source only with a no-follow stat. Entries in `verifiedPrefixLinks` identify individual Homebrew prefix links to those members by `path`, `pathSHA256`, `memberPathSHA256` and named ordinary sibling `witnesses`. The generated link follows the verified keg layout. Empty arrays declare that no such members or links are expected.

Copies use explicit paths and disable recursive archiving. PAX retains Mac metadata. Archive verification checks every path, its content or link identity, owner, mode, nanosecond mtime and extended attributes. The installer separately verifies complete native metadata, including ACLs and file flags, against the pinned plan after import. Image publication still requires a disposable cold-boot acceptance run.

## Run the unattended 02 → 03 stage

The release runner uses this entry on the logged-in Apple Silicon build host. The production invocation takes the root journal from a completed `base build --through-bootstrap` and the journal SHA recorded by the release job. The runner pins the released MISO binary and the public-key reader from the trusted image workflow separately. The prepared recipe and its software directories must be present in the release workspace.

```sh
python3 ci/construction/bottle-layer/run-stage.py \
  --bootstrap-journal "$checkpoint/journal.json" --bootstrap-journal-sha256 "$checkpoint_sha" \
  --recipe "$inputs/recipe.json" --recipe-sha256 "$recipe_sha" --input-root "$inputs" \
  --miso "$miso" --miso-sha256 "$miso_sha" \
  --ssh-pin-helper "ci/construction/bottle-layer/guest-public-key.py" --ssh-pin-helper-sha256 "$pin_helper_sha" \
  --output "$new_stage_workspace"
```

The journal supplies the authenticated `02-bootstrap/bundle/manifest.json` and `02-bootstrap/bootstrap-payload.json` records. For an independently verified existing checkpoint, the CLI also accepts the source bundle and native bootstrap inventory with both digests. Normal Tart runs in the login session. The existing noninteractive `MISO_ROOT_COMMAND` or `sudo -n` reads owner-protected handoff artifacts, creates private verified exports and writes the new stopped 03. The stage returns ownership of its own artifacts to the runner. All VM disks are independent APFS clones.

The factory checks its product/build, installs the resolved bottles with `miso base bottles install-guest`, then runs `verify-runtime` and the application post-install tests. SSH authenticates against the public host key from an independent copy of that specific guest disk. The runner inventories the stopped factory Data volume, packages the approved layer, applies it to a separate stopped 02 bundle, then verifies the exported 03 in a fresh cold clone. A second boot-session UUID and unchanged source and target records are mandatory. Successful output includes `stage-result.json`, `03-bottles/bundle`, the pinned layer and both sets of guest evidence. `--through-factory` ends at `factory-result.json` and retains the layer for independent import. Later Base stages, Xcode and publication remain separate CI operations.

A completed, trusted **Prepare stopped Base bootstrap** attempt automatically triggers **Verify stopped Base bottles**. Manual dispatch accepts the same bootstrap run ID, attempt and profile for recovery. The consumer authenticates the exact GitHub artifact, accepted Vanilla and retained checkpoint. It takes an exclusive lock for that source attempt and returns the saved result on repeated delivery after checking the stopped carrier identity and cold-boot evidence.

The consumer uses the MISO 0.5.27 binary and public-key helper from its release commit. It clones the producer's APFS carrier. The normal runner prepares the factory layer and performs cold acceptance. The dedicated builder VM mounts the independent clone with ownership enabled and runs the fixed stage 03 importer. The runner mounts independent raw disks read-only in one attachment and selects the unique Data role on its main physical store. The runner uses that same path to read the public SSH key from a private COW before authenticating each new boot. The producer run's sibling `bottles/bottle-checkpoint.json` identifies the successful consumer workspace and its `share/workspace.sparseimage`. The completed bundle is inside that carrier at `work/bottle-stage/03-bottles/bundle`.
