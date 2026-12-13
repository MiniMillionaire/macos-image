# Pinned application stages in a Base factory

Run one stage at a time in a disposable Apple Silicon macOS VM cloned from the verified Base checkpoint. The caller owns the checkpoint identity, guest lifecycle, and any detached comparison of application files. Each stage verifies the MISO binary, recipe, plan, and booted macOS version/build before modifying the guest. The stage writes its receipt in a new output directory.

Provide the original resolved input directories at their recipe-relative paths on the guest's local disk. When transporting tap repositories, create a PAX archive directly from the verified source and extract it with BSD tar's preserve-permissions flag. The MISO input verifier compares symbolic-link modes as well as names, types and bytes. Pin and check the transfer archive digest before extraction.

Disconnect the disposable factory's network before starting. Start the job through the factory's normal unattended guest runner with local or shared-file input. Homebrew uses local Unix sockets and its own native process sandbox while installing tap formulae. Run the installer as the recipe user. GCM alone invokes its signed MISO guest installer through guest sudo. Its private command journal stays on the disposable guest. The requested output receives the typed application result.

```sh
/usr/bin/python3 -B ci/construction/guest-software/run.py \
  --stage ruby --workspace "$workspace" --recipe "$recipe" --recipe-sha256 "$recipe_sha" \
  --miso "$miso" --miso-sha256 "$miso_sha" --output "$results/04-ruby"
```

Follow `ruby` with `packages`, `taps`, and `gcm`, each with a new output directory. GCM requires a pinned, published MISO release that provides `base gcm install-guest`. MISO 0.5.27 lacks this command. Enable GCM after verifying the command in 0.5.28 or another published release. On a failed installation, retain the failed output and retry on a disposable clone of the preceding verified checkpoint. The guest receipt records application-stage results. Promotion still requires the separate image construction and cold acceptance stages.


## Unattended continuation

A successful **Verify stopped Base bottles** run triggers **Verify Base application stages** on the same serialized macOS runner. The consumer verifies the producer attempt and GitHub artifact digest, compares the retained checkpoint and carrier stamp, and clones the stopped carrier on APFS. It pins SSH to the public key from a read-only Data volume on a separate APFS disk clone. It verifies the recipe in the carrier, runs the application stages in the disconnected factory and cold-boots an independent clone for runtime checks. The original 03 stays stopped.

The runner retains the factory and stage and runtime receipts under the bottle producer's `applications/` directory. GitHub receives the small `applications-<run>-<attempt>` receipt. Repeated deliveries validate the completed result at the same checkpoint. For an incomplete attempt, dispatch **Verify Base application stages** with the successful bottle run ID and attempt to build a fresh clone.
