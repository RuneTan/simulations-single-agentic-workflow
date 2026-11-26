"""Run the external-LHE transform inside an allocated, ATLAS-configured worker."""
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys


def run(payload, result):
    config = json.loads((payload / "manifest.json").read_text(encoding="utf-8"))
    for relative, expected in {"source.lhe": config["lhe_sha256"], **config["job_options_sha256"]}.items():
        fingerprint = hashlib.sha256()
        with (payload / relative).open("rb") as data:
            for block in iter(lambda: data.read(1024 * 1024), b""):
                fingerprint.update(block)
        if fingerprint.hexdigest() != expected:
            raise ValueError(f"Transferred input differs: {relative}")
    jo = config["job_config"]
    if jo.startswith("./"):
        shutil.copytree(payload / jo, Path(jo))
    # The ATLAS skeleton resolves a unique *.events input by its dataset prefix.
    events = "nsbi._00001.events"
    source = payload / "source.lhe"
    with source.open("rb") as file:
        compressed = file.read(2) == b"\x1f\x8b"
    reader = gzip.open if compressed else open
    with reader(source, "rb") as upstream, open(events, "xb") as dest:
        shutil.copyfileobj(upstream, dest)
    output = "EVNT.pool.root"
    command = [
        "Gen_tf.py", f"--jobConfig={jo}", f"--ecmEnergy={config['ecm_GeV']:g}",
        f"--maxEvents={config['max_events']}", f"--randomSeed={config['random_seed']}",
        "--firstEvent=1", f"--inputGeneratorFile={events}", f"--outputEVNTFile={output}",
    ]
    print("Running", *command, flush=True)
    subprocess.run(command, check=True)
    report = json.loads(Path("jobReport.json").read_text(encoding="utf-8"))
    entries = [f.get("nentries") for group in report["files"]["output"]
               for f in group.get("subFiles", []) if Path(f["name"]).name == output]
    if report.get("exitCode") != 0 or entries != [config["max_events"]]:
        raise ValueError(f"EVNT failed validation. Reported entries: {entries}")
    with open(output, "rb") as stream:
        if stream.read(4) != b"root":
            raise ValueError("EVNT output lacks a ROOT file header")
    partial = result / (output + ".partial")
    try:
        shutil.move(output, partial)
        partial.rename(result / output)
    finally:
        if partial.exists():
            partial.unlink()


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
