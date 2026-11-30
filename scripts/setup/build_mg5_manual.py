"""Rebuild the offline reference from the installed distribution using .tools/mg5-venv/bin/python."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


PROJECT = Path(__file__).resolve().parents[2]
VERSION = "2.9.27"
MG = PROJECT / "backends" / "madgraph" / VERSION / "source"
DEST = PROJECT / "src/nsbi_agent/workflow/manual/mg5-2.9.27.json"


def command_help():
    """Discover native help topics, then capture their text through the project MG5 launcher."""
    def session(commands):
        with tempfile.TemporaryDirectory() as directory:
            cmd = Path(directory) / "manual.mg5"
            cmd.write_text("\n".join([*commands, "quit", ""]))
            text = subprocess.run([PROJECT / "scripts/mg5.sh", "-f", cmd], cwd=directory,
                                  capture_output=True, text=True, check=True).stdout
        return re.sub(r"\x1b\[[\d;]*m", "", text).splitlines()

    index = session(["help"])
    sections = re.findall(r"(?:Main|Documented) commands \(type help <topic>\):\n=+\n(.*?)\n\n",
                          "\n".join(index), re.S)
    names = sorted(set(" ".join(sections).split()))
    if not {"generate", "define", "launch", "output"} <= set(names):
        raise ValueError("could not identify MG5 help topics")
    commands = ["help " + name for name in names]
    transcript = session(commands)
    start = transcript.index(commands[0])
    entries = {}
    for name, following in zip(names, [*commands[1:], "quit"]):
        end = transcript.index(following, start + 1)
        text = "\n".join(line.rstrip() for line in transcript[start + 1:end]).strip()
        if not text or "No help on" in text or str(PROJECT) in text:
            raise ValueError("unexpected help output for " + name)
        entries[name] = text
        start = end
    return entries


def native_fields():
    """Combine native LO run-card defaults with template comments and source locations."""
    sys.path.insert(0, str(MG))
    from madgraph.various.banner import RunCardLO

    card = RunCardLO()
    comments = {}
    template = "Template/LO/Cards/run_card.dat"
    for line_no, line in enumerate((MG / template).read_text().splitlines(), 1):
        match = re.search(r"%\([^)]+\)\w+\s*=\s*(\w+)\s*!\s*(.+)", line)
        if match:
            comments[match[1].lower()] = (match[2].strip(), f"{template}:{line_no}")
    rows = {}
    for key, value in sorted(card.items()):
        native, source = comments.get(key, ("", ""))
        extra = card.comments.get(key, "")
        parts = list(dict.fromkeys(x for x in (native, extra) if x))
        parts.append("MG5 native default: " + repr(value))
        if key in card.system_only:
            parts.append("MG5 system-only field.")
        rows[key] = {"text": " ".join(parts), "source": " + ".join(x for x in
                     (source, "madgraph/various/banner.py:RunCardLO") if x)}
    return rows


if __name__ == "__main__":
    if f"version = {VERSION}" not in (MG / "VERSION").read_text().splitlines():
        sys.exit("unexpected MadGraph distribution")
    result = {"version": VERSION, "commands": command_help(), "run_card": native_fields()}
    DEST.parent.mkdir(exist_ok=True)
    DEST.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    print(f"{len(result['commands'])} commands, {len(result['run_card'])} LO run-card fields")
