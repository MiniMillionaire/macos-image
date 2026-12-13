#!/usr/bin/env python3
import hashlib
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MISO_SHA = "d56293f4673f17d6ed35a725ff7a893fd62e6e75be7026cad4f6d0d3e0be0154"


def source_key(marker):
    key = marker["source"]["applicationRun"]
    if not re.fullmatch("[1-9][0-9]*-[1-9][0-9]*", key):
        raise ValueError("Invalid registered application source")
    return tuple(int(value) for value in key.split("-"))


def bind(path, runs, miso):
    sys.path.insert(0, str(ROOT / "ci/construction/finalize-applications"))
    from source import apps, source
    from finish import checked_final
    from factory_inputs import rooted

    if path.is_symlink() or path.stat().st_size > 128 * 1024:
        raise ValueError("Invalid finalization artifact")
    raw = path.read_bytes()
    marker = json.loads(raw)
    run, attempt = source_key(marker)
    producer, _, _, identity, _ = source(runs.resolve(strict=True), run, attempt, os.environ["TRUSTED_ACTOR"])
    slot = rooted(producer, "final-base")
    local = rooted(slot, "final-base.json")
    if local.read_bytes() != raw:
        raise ValueError("Downloaded finalization artifact differs from the registered checkpoint")
    checked_final(slot, local, identity, miso, MISO_SHA)
    job = rooted(slot, marker["request"])
    evidence = rooted(job, "evidence")
    publication = apps.upstream.read_json(rooted(evidence, "publication.json"))
    return {"image": str(rooted(job, "tart/vms/base")), "evidence": str(evidence),
            "version": publication["target"]["version"], "constructionSHA256": publication["constructionSHA256"],
            "markerSHA256": hashlib.sha256(raw).hexdigest()}


if __name__ == "__main__":
    print(json.dumps(bind(*map(Path, sys.argv[1:]))))
