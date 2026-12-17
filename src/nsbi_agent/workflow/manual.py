"""Bounded keyword lookup over public MG5 documentation and the current workflow contract."""
from collections import Counter
from functools import lru_cache
import json
import math
from pathlib import Path
import re

from nsbi_agent.checkers.gate3_card_rules import CUT_FIELDS
from nsbi_agent.workflow.parameters import FIELDS
from nsbi_agent.workflow.shower import TUNE
from nsbi_agent.workflow.state import PROJECT_ROOT


MANUAL_STAGES = {"plan_resolve", "prepare_cards"}
DATA = Path(__file__).with_name("manual") / "mg5-2.9.27.json"
STOP = set("a an and are as at by for from how in is it of on or the to what which with".split())


def words(text):
    """Extract searchable English and identifier tokens from manual text."""
    result = set()
    for term in re.findall(r"[a-z0-9]+(?:[._][a-z0-9]+)*", text.casefold()):
        result.add(term)
        result.update(re.split(r"[._]", term))
    return result - STOP


def passages(text):
    # Keep words and adjacent help lines together, even in long command descriptions.
    """Yield searchable passages from the manual content."""
    buffer = []
    length = 0
    for word in text.split():
        if length + len(word) + 1 > 510 and buffer:
            yield " ".join(buffer)
            buffer, length = [], 0
        buffer.append(word)
        length += len(word) + 1
    if buffer:
        yield " ".join(buffer)


def entries():
    """Read the available sources into manual search entries."""
    data = json.loads(DATA.read_text(encoding="utf-8"))
    mg = "MG5 " + data["version"]
    for name, body in data["commands"].items():
        for snippet in passages(body):
            yield "commands", name, mg + " help " + name, snippet
    for name, row in data["run_card"].items():
        for snippet in passages(row["text"]):
            yield "run_card", name, mg + " " + row["source"], snippet
    yield ("run_card", "Light jet and b-jet classification (maxjetflavor, ptj, ptb)", mg + " Template/LO/SubProcesses/setcuts.f:215-225",
           "For native jet cuts (ptj, etaj, drjj), gluons are jets. Quarks and antiquarks are classified "
           "by absolute PDG ID up to maxjetflavor. Quarks above this cutoff through flavour 5 form a separate "
           "b-jet category (ptb). These are outgoing object categories, separate from the beam PDF choice.")
    for name, description in FIELDS.items():
        yield "workflow", name, "workflow/parameters.py FIELDS", description
    for observable, (lower, upper) in CUT_FIELDS.items():
        yield ("workflow", observable, "checkers/gate3_card_rules.py CUT_FIELDS",
               f"simulation.generation.cuts observable {observable}: minimum uses {lower}; maximum uses {upper}.")
    yield ("workflow", "Pythia driver defaults (ATLAS A14 NNPDF23LO tune)", "workflow/shower.py TUNE",
           "The Pythia 8 shower driver automatically prepends the standalone ATLAS A14 NNPDF23LO tune ("
           + "; ".join(TUNE)
           + "), PartonLevel:ISR/FSR/MPI = on, HadronLevel:all/Hadronize/Decay = on, "
           "JetMatching:merge/setMad = off, SysCalc:fullCutVariation = off, and Check:epTolErr = 1e-4. "
           "Omit these built-in lines from simulation.shower.decays when the request matches the driver defaults; "
           "put only additional per-case decay or physics overrides in simulation.shower.decays. "
           "Driver-managed namespaces (Tune, JetMatching, Merging, Random, Main, Init, Next, Stat, HEPMCoutput, "
           "LHEFInputs) and keys (Beams:LHEF, Beams:frameType, Beams:idA, Beams:idB, Check:epTolErr, Check:event) "
           "are not overridable; if a request requires a conflicting non-default setting, report the limitation.")
    docs = (PROJECT_ROOT / "docs/ParaList.md").read_text(encoding="utf-8").splitlines()
    section = ""
    for line_no, line in enumerate(docs, 1):
        if line.startswith("## "):
            section = line
        elif section == "## 2 Request parameters" and line.startswith("| "):
            title, body = line.strip("|").split("|", 1)
            if title.strip().lower() not in ("field", "parameter"):
                for snippet in passages(body):
                    yield "workflow", title.strip(), f"docs/ParaList.md:{line_no}", snippet


@lru_cache(maxsize=1)
def index():
    """Build the lookup used by manual search."""
    rows, frequencies = [], Counter()
    for section, title, source, text in entries():
        names = words(title)
        keywords = names | words(text)
        rows.append((section, title, source, text, names, keywords))
        frequencies.update(keywords)
    return rows, {key: math.log1p(len(rows) / count) for key, count in frequencies.items()}


def search_manual(query, section="all"):
    """Rank passages by matched terms and return up to three hits from the requested section."""
    if not isinstance(query, str) or not query.strip() or len(query) > 240:
        raise ValueError("Use a short topic or parameter name (1–240 characters).")
    if section not in ("all", "commands", "run_card", "workflow"):
        raise ValueError("Choose commands, run_card, workflow, or all.")
    rows, weights = index()
    terms = words(query)
    ranked = []
    for category, title, source, text, names, keywords in rows:
        matched = terms & keywords
        if not matched or section not in ("all", category):
            continue
        score = sum(weights[t] * (3 if t in names else 1) for t in sorted(matched))
        if title.casefold() == query.strip().casefold():
            score += 30
        ranked.append((score, category, title, source, text))
    ranked.sort(key=lambda row: -row[0])
    result = {"matches": []}
    for _, category, title, source, text in ranked[:3]:
        hit = dict(section=category, topic=title, source=source, text=text)
        result["matches"].append(hit)
        # Include metadata and JSON escaping in the model-visible character limit.
        if len(json.dumps(result, ensure_ascii=False)) > 2400:
            result["matches"].pop()
            break
    return result
