"""Package a reviewed NSBI parton sample for a Stoomboot Gen_tf.py job."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import tempfile


HERE = Path(__file__).resolve().parent


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def prepare(args):
    summary = read_json(args.summary)
    if (summary["status"] != "completed" or summary.get("exit_code") != 0
            or summary["runtime"].get("require_card_review") is not True
            or summary["checks"]["sample"]["status"] != "succeeded"):
        raise ValueError("Expected a completed, card-reviewed task with a successful sample check")
    delivery = summary["delivery"]
    table = args.table or Path(delivery["table"])
    if sha256(table) != delivery["table_sha256"]:
        raise ValueError("Analysis table differs from the reviewed delivery")
    analysis = read_json(table)
    if "task_id" in analysis and analysis["task_id"] != summary["task_id"]:
        raise ValueError("Analysis belongs to another task")
    sample = summary["checks"]["sample"]
    check_path = Path(sample["path"])
    if not check_path.is_file():
        check_path = args.summary.parent / "checks" / check_path.name
    raw = check_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sample["sha256"]:
        raise ValueError("Sample checker result differs from the task summary")
    record = json.loads(raw)
    checked_digest = record["bindings"]["event_file_sha256"]
    if (record["check_number"] != 4 or record["status"] != "succeeded"
            or not any(a["role"] == "events" and a["sha256"] == checked_digest for a in record["artifacts"])):
        raise ValueError("Missing or inconsistent LHE evidence in the sample checker result")
    verified = delivery["verified_configuration"]
    run_card = verified["recorded_run_card"]
    beams = [float(run_card[f"ebeam{i}"]) for i in (1, 2)]
    if not (math.isfinite(beams[0]) and beams[0] > 0 and beams[0] == beams[1]
            and run_card["lpp1"] == run_card["lpp2"] == 1):
        raise ValueError("This transform interface supports symmetric proton beams")
    available = record["data"]["events"]
    if (type(available) is not int or available <= 0 or
            available != verified["sample_reading"]["events"] or available != run_card["nevents"]):
        raise ValueError("Inconsistent delivered, requested and observed event counts")
    if "events" in analysis and (type(analysis["events"]) is not int or analysis["events"] != available):
        raise ValueError("Event count differs from the checked analysis")
    count = available if args.max_events is None else args.max_events
    if not 1 <= count <= available or not 1 <= args.seed <= 2147483647:
        raise ValueError("Invalid output count for this LHE or invalid transform random seed")
    if not re.fullmatch(r"(?:AthGeneration|Athena),[0-9]+(?:\.[0-9]+){2,3}", args.release):
        raise ValueError("Pass the exact AthGeneration or Athena release, e.g. AthGeneration,X.Y.Z")

    # A local DSID directory is staged in full. A numeric DSID is resolved by
    # the ATLAS installation on the worker, where CVMFS is available.
    jo = Path(args.job_config)
    if jo.is_dir():
        if not re.fullmatch(r"[0-9]{6,}", jo.name) or len(list(jo.glob("mc.*.py"))) != 1:
            raise ValueError("Use a numeric DSID directory containing one mc.*.py job option")
        job_config = "./" + jo.name
    elif re.fullmatch(r"[0-9]{6,}", args.job_config):
        job_config = args.job_config
    else:
        raise ValueError("Job config must be a local DSID directory or a published numeric DSID")
    target = args.output.resolve()
    if target.exists():
        raise FileExistsError(f"Choose a new bundle directory: {target}")
    if jo.is_dir() and (target == jo.resolve() or jo.resolve() in target.parents):
        raise ValueError("The output cannot be inside the job options")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        bundle = Path(staging) / "bundle"
        payload = bundle / "payload"
        payload.mkdir(parents=True)
        source = args.lhe or Path(delivery["events"])
        shutil.copyfile(source, payload / "source.lhe")
        payload_digest = sha256(payload / "source.lhe")
        if payload_digest != checked_digest:
            raise ValueError("LHE differs from the sample checker digest")
        if "file_sha256" in analysis and payload_digest != analysis["file_sha256"]:
            raise ValueError("LHE differs from the sample used for the checked analysis")
        if jo.is_dir():
            shutil.copytree(jo, payload / jo.name)
        for name in ("worker.sh", "run_transform.py"):
            content = (HERE / name).read_bytes().replace(b"\r\n", b"\n")
            (payload / name).write_bytes(content)
        manifest = {
            "task": summary["task_id"], "process": verified["process"],
            "lhe_sha256": checked_digest, "event_file_sha256": checked_digest, "analysis_sha256": delivery["table_sha256"],
            "input_events": available, "hard_process_seed": run_card["iseed"],
            "release": args.release, "job_config": job_config, "ecm_GeV": sum(beams),
            "max_events": count, "random_seed": args.seed,
            "job_options_sha256": {
                p.relative_to(payload).as_posix(): sha256(p)
                for p in sorted((payload / jo.name).rglob("*")) if p.is_file()
            } if jo.is_dir() else {},
        }
        (payload / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        (bundle / "job.sub").write_bytes((HERE / "job.sub").read_bytes().replace(b"\r\n", b"\n"))
        bundle.rename(target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", type=Path, required=True, help="Workflow task's summary.json")
    parser.add_argument("--lhe", type=Path, help="Relocated LHE, checked against the analysis hash")
    parser.add_argument("--table", type=Path, help="Relocated analysis.json, checked against summary")
    parser.add_argument("--release", required=True, help="Pinned ATLAS release compatible with the JO")
    parser.add_argument("--job-config", required=True, help="Reviewed external-LHE JO directory or DSID")
    parser.add_argument("--seed", type=int, required=True, help="ATLAS generation random seed")
    parser.add_argument("--max-events", type=int, help="Requested EVNT count; defaults to LHE count")
    parser.add_argument("--output", type=Path, required=True, help="New directory for condor_submit")
    try:
        print(prepare(parser.parse_args()))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Could not prepare Gen_tf job: {exc}\n")
