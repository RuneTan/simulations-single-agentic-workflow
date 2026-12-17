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


_FORBIDDEN_PYTHIA_NAMESPACES = frozenset({
    'hepmcoutput', 'lhefinputs', 'random', 'main', 'init', 'next', 'stat', 'tune',
    'jetmatching', 'merging',
})
_FORBIDDEN_PYTHIA_KEYS = frozenset({
    'beams:lhef', 'beams:frametype', 'beams:ida', 'beams:idb',
    'check:eptolerr', 'check:event',
})
_FORBIDDEN_KEY_SUFFIXES = ('file', 'path', 'dir', 'library', 'script', 'xml', 'cmnd')


def validate_options(commands, seed):
    """Check the seed and validate safe single-line Pythia physics and decay settings."""
    if type(seed) is not int or not 1 <= seed <= 900000000:
        raise ValueError("Invalid Pythia random seed")
    if not isinstance(commands, (list, tuple)):
        raise ValueError("Expected a list of single-line Pythia physics or decay commands")
    for command in commands:
        if not isinstance(command, str) or "\n" in command or "\r" in command or "\x00" in command:
            raise ValueError("Expected single-line Pythia commands without control characters")
        stripped = command.strip()
        if "=" not in stripped:
            raise ValueError(f"Invalid Pythia command syntax: {command!r}")
        raw_key, raw_arg = (part.strip() for part in stripped.split("=", 1))
        if ":" not in raw_key or not raw_arg:
            raise ValueError(f"Invalid Pythia command syntax: {command!r}")
        namespace, setting = (part.strip() for part in raw_key.split(":", 1))
        ns_low, set_low = namespace.lower(), setting.lower()
        key_low = f"{ns_low}:{set_low}"
        arg_low = raw_arg.lower()
        if ns_low in _FORBIDDEN_PYTHIA_NAMESPACES or key_low in _FORBIDDEN_PYTHIA_KEYS:
            raise ValueError(
                f"Driver-managed Pythia control setting is not overridable: {command!r} "
                "(the Pythia driver already applies the built-in standalone ATLAS A14 NNPDF23LO tune and "
                "Check:epTolErr = 1e-4; omit built-in tune/control lines from simulation.shower.decays when "
                "matching defaults, or call search_manual('pythia tune', 'workflow') for the exact built-in list)"
            )
        if set_low.endswith(_FORBIDDEN_KEY_SUFFIXES) or "/" in raw_arg or "\\" in raw_arg:
            raise ValueError(f"File or path Pythia setting is not allowed in user commands: {command!r}")
        if re.fullmatch(r"\d+", namespace):
            if int(namespace) <= 0:
                raise ValueError(f"Invalid PDG code in Pythia decay command: {command!r}")
            if set_low == "onmode":
                valid = arg_low in ("on", "off", "0", "1", "2", "3")
            elif set_low == "maydecay":
                valid = arg_low in ("on", "off", "0", "1")
            elif set_low in ("onifany", "onifall", "onifmatch", "offifany", "offifall", "offifmatch"):
                valid = all(re.fullmatch(r"-?\d+", tok) and int(tok) != 0 for tok in raw_arg.split())
            elif re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", setting):
                valid = bool(re.fullmatch(r"[A-Za-z0-9_.+-]+(?: +[A-Za-z0-9_.+-]+)*", raw_arg))
            else:
                valid = False
            if not valid:
                raise ValueError(f"Invalid Pythia particle decay setting: {command!r}")
            continue
        if not (re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", namespace)
                and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", setting)):
            raise ValueError(f"Invalid Pythia module:setting identifier: {command!r}")
        if key_low == "spaceshower:dipolerecoil":
            if arg_low not in ("on", "off"):
                raise ValueError(f"Invalid SpaceShower:dipoleRecoil flag: {command!r}")
            continue
        if not re.fullmatch(r"[A-Za-z0-9_.+,>{}~-]+(?: +[A-Za-z0-9_.+,>{}~-]+)*", raw_arg):
            raise ValueError(f"Invalid Pythia setting argument: {command!r}")


def read_text(path):
    """Open an LHE file for text reading with transparent gzip support."""
    if path.suffix == ".gz":
        return gzip.open(path, "rt")
    return path.open()


def settings(commands, seed, events, *, ep_tol_err="1e-4"):
    """Build the Pythia command list for the given seed, event count, and overrides."""
    return [
        *TUNE, "PartonLevel:ISR = on", "PartonLevel:FSR = on",
        "PartonLevel:MPI = on", "HadronLevel:all = on", "HadronLevel:Hadronize = on",
        "HadronLevel:Decay = on", "JetMatching:merge = off", "JetMatching:setMad = off",
        "SysCalc:fullCutVariation = off", "Random:setSeed = on", f"Random:seed = {seed}",
        f"Main:numberOfEvents = {events}", "HEPMCoutput:file = events.hepmc",
        "HEPMCoutput:scaling = 1.e9", "Beams:frameType = 4", f"Check:epTolErr = {ep_tol_err}",
        *commands, "LHEFInputs:nSubruns = 1", "Main:subrun = 0",
        "Beams:LHEF = input.lhe.gz",
    ]


def run(case_id, commands, lhe, output, events, seed=DEFAULT_SEED, *, ep_tol_err="1e-4"):
    """Shower the supplied LHE into a validated, digest-bound HepMC bundle or reuse a matching bundle."""
    validate_options(commands, seed)
    if type(events) is not int or events <= 0:
        raise ValueError("Expected a positive requested event count")
    lhe = Path(lhe).resolve(strict=True)
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        record = json.loads((output / "run.json").read_text())
        expected = settings(commands, seed, events, ep_tol_err=ep_tol_err)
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
        card.write_text("\n".join(settings(commands, seed, events, ep_tol_err=ep_tol_err)) + "\n")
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
