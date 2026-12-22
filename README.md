# macOS images for Tart

This repository builds macOS VM images offline with [MISO](https://github.com/cocoa-xu/miso) and publishes Tart-compatible OCI images to GHCR.

For a complete release, start **Build and release macOS image** from GitHub
Actions. It constructs and shrinks the image, tests an independent local APFS
clone, publishes only after acceptance, and updates eligible stable aliases.
The workflow retains stage timings and supports retries on the same self-hosted
runner. See [Automated release](docs/releases.md#automated-release) for inputs,
runner requirements, native update profiles, and retention.

The separate candidate workflow remains available as **Build offline macOS images**.
Select `macos_version` (currently `27.0.1`) and `image_type`:
`vanilla`, `base`, or `xcode`. Missing parents are built once in order,
**Vanilla → Base → Xcode**, on the same runner. Set `parent_run_id` to reuse a previous
Vanilla run for Base, or a Base run for Xcode. Parent artifacts expire after 30 days.

For an additional IPSW build, generate its YAML with `miso ipsw profile restore.ipsw`
and save it as `config/miso/<macos_version>/restore.profile.yaml`. The candidate
workflow loads this file before each construction command.

Vanilla and Base use official Apple silicon GitHub runners. Xcode uses the existing
M5 runner; set `xcode_version` to a configuration name such as `27.1-rc` and provide
`XCODE_BASE_URL` as a repository secret. The runner needs administrator access
through `sudo -n` or the `MISO_ROOT_COMMAND` repository variable pointing to its
authorized command runner. MISO expands smaller Base disks while preserving Recovery.
Choose `xcode_flavor: slim` to keep iOS/watchOS and apply native Intel trimming,
compression, cache cleanup and sparse compaction.
To refresh an existing Xcode image without reinstalling its tools, set
`xcode_tools: configuration` and use that Xcode build as `parent_run_id`.

Construction does not start a VM or install Rosetta. After upload, acceptance
downloads the candidate once and boots a disposable clone. Numbered tags follow
successful VM acceptance. The
offline workflow uses MISO for upload and download, without a Tart executable.
Transfers default to 4 concurrent requests on hosted runners and 8 on the M5;
set the `MISO_TRANSFER_CONCURRENCY` repository variable to override this.

For external storage, set `storage_directory` in the build and verification
workflows to the same existing directory on an APFS volume. Alternatively, set
the `IMAGE_STORAGE_DIRECTORY` repository variable for self-hosted jobs. Image
workspaces and retained parents stay on that volume; concurrent runs have separate
workspaces. Leave it empty to use the current runner paths. Keep the volume mounted
through cleanup. Use `keep_parent_image` to reuse a parent across builds, then leave
it off for the last build; `keep_source_image` retains an accepted source for reuse.

For VM acceptance, dispatch **Verify offline macOS images** with the build run ID.
It uses a disposable clone on the M5, displays download and test progress, and
retains its results as an artifact. The `image-acceptance` environment requires
Cocoa or a repository administrator to approve the job before it starts.

For production Worker disk growth, dispatch **Verify Worker image startup** with
either a digest-pinned `image_ref` or an existing, stopped `source_directory` on
the runner. `worker_ref` selects the Mini Control revision (normally `main`). The
job reuses the same runner and approval policy, tests an independent clone through
the real Worker engine, checks expansion and APFS, cold-boots it again, and removes
the clone. It saves machine-readable results and command output even on failure;
no LLM or manual guest repair is involved. OCI downloads are cached across runs.
Provision the runner's persistent network helper once using
[Mini Control's acceptance setup](https://github.com/MiniMillionaire/mini-control/blob/main/ci/README.md).
The guest defaults to `admin/admin`; use `guest_username` and the environment
secret `WORKER_ACCEPTANCE_PASSWORD` for different credentials.
The private Worker repository disables deploy keys. Its checkout uses the runner's
existing `gh` credential helper for a fetch from the fixed Mini Control repository.
Provision `gh` authentication with repository read access on the trusted runner
account; credentials pass directly from the helper to Git and are not exported to
workflow files or logs. The environment approval gate still applies. No personal
token is copied into an Actions secret.

macOS 27.0.1 Vanilla, Base and Xcode 27.1 RC (full or Slim) are available:

```shell
tart clone ghcr.io/minimillionaire/macos-golden-gate-vanilla:27.0.1 vanilla
tart clone ghcr.io/minimillionaire/macos-golden-gate-base:27.0.1 base
tart clone ghcr.io/minimillionaire/macos-golden-gate-xcode:27.0.1-xcode27.1-rc xcode
tart clone ghcr.io/minimillionaire/macos-golden-gate-slim-xcode:27.0.1-xcode27.1-rc xcode-slim
```

See [Publishing](docs/releases.md) for the build, acceptance and publication steps.
Previous image releases remain documented in the [validation record](docs/validation.md).
