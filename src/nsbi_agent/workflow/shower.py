"""Run the workflow's MG5aMC–Pythia8 interface against a supplied LHE file."""
from nsbi_agent.workflow.state import PROJECT_ROOT, sha256_file as sha
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


MG5 = PROJECT_ROOT / "backends/madgraph/2.9.27/source"
DEFAULT_SEED = 281209
TUNE = (
    'Tune:ee = 7',
    'Tune:pp = 14',
    'SpaceShower:rapidityOrder = on',
    'SigmaProcess:alphaSvalue = 0.140',
    'SpaceShower:pT0Ref = 1.56',
    'SpaceShower:pTmaxFudge = 0.91',
    'SpaceShower:pTdampFudge = 1.05',
    'SpaceShower:alphaSvalue = 0.127',
    'TimeShower:alphaSvalue = 0.127',
    'BeamRemnants:primordialKThard = 1.88',
    'MultipartonInteractions:pT0Ref = 2.09',
    'MultipartonInteractions:alphaSvalue = 0.126',
    'PDF:pSet = 13',
    'ColourReconnection:range = 1.71',
    'SpaceShower:rapidityOrderMPI = on',
    'ParticleDecays:limitTau0 = on',
    'ParticleDecays:tau0Max = 10.0',
    'TimeShower:recoilStrategyRF = 1',
    'StringFragmentation:stopMass = 1.0',
)


def shower_commands(options):
    """Combine decay commands with the recoil setting while honoring an explicit command."""
    commands = options.get('decays', [])
    if options.get('dipole_recoil') is True and isinstance(commands, list) and all(
            isinstance(cmd, str) and cmd.partition('=')[0].strip().lower() != 'spaceshower:dipolerecoil'
            for cmd in commands):
        return ['SpaceShower:dipoleRecoil = on', *commands]
    return commands


def validate_options(commands, seed):
    """Check the seed and restrict user commands to allowed single-line settings."""
    if type(seed) is not int or not 1 <= seed <= 900000000:
        raise ValueError("Invalid Pythia random seed")
    if not isinstance(commands, (list, tuple)) or not all(
        isinstance(command, str) and re.fullmatch(
            r"SpaceShower:dipoleRecoil *= *(?:on|off)|[0-9]+:(?:onMode|onIfAny|onIfAll|onIfMatch|mayDecay) *=[ ]*(?:on|off|[-0-9]+(?: +[-0-9]+)*)",
            command, re.I) for command in commands
    ):
        raise ValueError("Expected a list of single-line Pythia decay or dipole recoil commands")


def read_text(path):
    """Open an LHE file for text reading with transparent gzip support."""
    if path.suffix == ".gz":
        return gzip.open(path, "rt")
    return path.open()


def settings(commands, seed, events):
    """Build the Pythia command list for the given seed, event count, and overrides."""
    return [
        *TUNE, "PartonLevel:ISR = on", "PartonLevel:FSR = on",
        "PartonLevel:MPI = on", "HadronLevel:all = on", "HadronLevel:Hadronize = on",
        "HadronLevel:Decay = on", "JetMatching:merge = off", "JetMatching:setMad = off",
        "SysCalc:fullCutVariation = off", "Random:setSeed = on", f"Random:seed = {seed}",
        f"Main:numberOfEvents = {events}", "HEPMCoutput:file = events.hepmc",
        "HEPMCoutput:scaling = 1.e9", "Beams:frameType = 4", "Check:epTolErr = 1e-4",
        *commands, "LHEFInputs:nSubruns = 1", "Main:subrun = 0",
        "Beams:LHEF = input.lhe.gz",
    ]


def run(case_id, commands, lhe, output, events, seed=DEFAULT_SEED):
    """Shower the supplied LHE into a validated, digest-bound HepMC bundle or reuse a matching bundle."""
    validate_options(commands, seed)
    if type(events) is not int or events <= 0:
        raise ValueError("Expected a positive requested event count")
    lhe = Path(lhe).resolve(strict=True)
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        record = json.loads((output / "run.json").read_text())
        expected = settings(commands, seed, events)
        if (record["case_id"] == case_id and record["accepted"] == events
                and record["lhe_sha256"] == sha(lhe)
                and (output / "shower.cmd").read_text().splitlines() == expected
                and all(record[key] == sha(output / name) for key, name in (
                    ("card_sha256", "shower.cmd"), ("hepmc_sha256", "events.hepmc.gz"),
                    ("log_sha256", "shower.log")))):
            return record
        raise ValueError("Existing shower bundle differs from the requested input or settings")
    with read_text(lhe) as stream:
        n_hard = sum(bool(re.match(r"\s*<event(?:\s|>)", line)) for line in stream)
    if n_hard != events:
        raise ValueError(f"Expected {events} actual LHE records, found {n_hard}")
    tools = MG5 / "HEPTools"
    interface = tools / "MG5aMC_PY8_interface"
    version = subprocess.check_output([tools / "bin/pythia8-config", "--version"], text=True).strip()
    interface_version = (interface / "VERSION").read_text().strip()
    if (version, interface_version) != ("8.317", "1.3"):
        raise ValueError(f"Unexpected versions: {version}, {interface_version}")
    with tempfile.TemporaryDirectory(prefix=f".{output.name}-", dir=output.parent) as temp:
        work = Path(temp)
        if lhe.suffix == ".gz":
            (work / "input.lhe.gz").symlink_to(lhe)
        else:
            with lhe.open("rb") as src, gzip.open(work / "input.lhe.gz", "wb") as dst:
                shutil.copyfileobj(src, dst)
        card = work / "shower.cmd"
        card.write_text("\n".join(settings(commands, seed, events)) + "\n")
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = str(tools / "lib") + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        with (work / "shower.log").open("wb") as log:
            subprocess.run([interface / "MG5aMC_PY8_interface", card.name], cwd=work, env=env,
                           check=True, stdout=log, stderr=subprocess.STDOUT, timeout=max(900, events // 2))
        log_text = (work / "shower.log").read_text(errors="replace")
        totals = re.findall(r"\|\s*sum\s*\|\s*(\d+)\s+(\d+)\s+(\d+)\s*\|", log_text)
        output_file = work / "events.hepmc"
        if not totals or not output_file.is_file() or "not recognised" in log_text.lower():
            raise RuntimeError(f"Shower failed for {case_id}: {log_text[-3500:]}")
        ids = set()
        records = 0
        trailer = False
        with output_file.open("rb") as inp:
            for row in inp:
                if row.startswith(b"E "):
                    records += 1
                    ids.add(int(row.split(None, 2)[1]))
                if row.startswith(b"HepMC::IO_GenEvent-END_EVENT_LISTING"):
                    trailer = True
        tried, selected, accepted = map(int, totals[-1])
        if not (trailer and records == len(ids) == accepted == events):
            raise ValueError(f"Incomplete shower {case_id}: LHE={n_hard}, accepted={accepted}, HepMC={records}")
        compressed = work / "events.hepmc.gz"
        with compressed.open("wb") as out:
            subprocess.run(["gzip", "-1", "-n", "-c", str(output_file)], stdout=out, check=True)
        output_file.unlink()
        (work / "input.lhe.gz").unlink()
        record = dict(case_id=case_id, pythia=version, interface=interface_version,
                      warnings_errors={message.strip(): int(count) for count, message in
                                       re.findall(r"^ *\| +(\d+) +((?:Warning|Error)\b[^|\n]+)\|", log_text, re.M)},
                      hard_events=n_hard, tried=tried, selected=selected, accepted=accepted,
                      hepmc_events=records, shower_seed=seed, lhe_sha256=sha(lhe),
                      hepmc_sha256=sha(compressed), card_sha256=sha(card), log_sha256=sha(work / "shower.log"))
        (work / "run.json").write_text(json.dumps(record, indent=2) + "\n")
        # Publish the directory only after validation and hashing of all retained outputs.
        work.rename(output)
    return record
