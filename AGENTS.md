# AGENTS.md

## Project Overview

Single-agent LangGraph workflow (`simulations-single-agentic-workflow`) that turns natural-language particle-physics requests into MadGraph5_aMC@NLO (+ optional Pythia 8) simulations and analyses, verified by five independent checkers across environment, spec, native cards, event samples, and memory entries.

## Setup & Verification

```bash
./run.sh test -q
./run.sh inspect
```

Python dependencies are locked in `uv.lock` (agent Python 3.12; MadGraph backend Python 3.10). Keep edits minimal and run `./run.sh test -q` after code changes.

## Code Review Rules

Focus strictly on **P0/P1 correctness, physics validity, workflow safety, and portability regressions**.

### 1. Physics & Checker Correctness
- **Process, coupling orders & cards**: carefully review changes in `src/nsbi_agent/checkers/gate3_card_rules.py`, `src/nsbi_agent/physics/orders.py`, `src/nsbi_agent/checkers/gate3_cards.py`, `src/nsbi_agent/models/catalog.py`, and `src/nsbi_agent/models/selection.py` for wrong MadGraph order semantics (`=` vs `==`, `NP`, `NP^2`, `NPprop`, `SMHLOOP`), invalid restriction/parameter handling, or broken cut validation.
- **Event & spectrum analysis**: check `src/nsbi_agent/optional/analysis_template.py` and `src/nsbi_agent/physics/readers.py` for LHE/HepMC parsing bugs, wrong weight normalization, broken bin-edge/overflow handling, or invalid statistical error propagation.
- **Checker independence**: checkers must fail loudly on real mismatches rather than silently passing, fabricating values, or relaxing physical assertions without justification.

### 2. Workflow State & Interaction Safety
- Verify LangGraph state transitions and pause/resume gates in `src/nsbi_agent/workflow/graph.py`, `state.py`, and `interaction/` so card-review confirmation (`runtime.require_card_review`) cannot be bypassed unintentionally. Routine tasks require only native card review. Check that missing values, conflicts, errors, native card fallback and explicit `/params` requests still trigger parameter review in reviewed runs.
- Flag silent exception swallowing, unguarded shell interpolation, or non-deterministic behavior that breaks task reproducibility under `workspace/tasks/`.

### 3. Portability, Secrets & Anti-Overengineering
- **Portability**: block hardcoded user-specific absolute paths (e.g., `/home/smeft/...`) in tracked source code, scripts, or tests (`tests/test_portability.py`).
- **Secrets & runtime artifacts**: block any API keys, tokens, `.env.local`, or generated runtime directories (`.venv/`, `.tools/`, `backends/`, `models/`, `workspace/`, `memory/`) from being committed.
- **Scope discipline**: flag unrelated refactors, redundant defensive wrappers, or overly strict validations that reject valid physics inputs.

### 4. What to Ignore
- Do not flag formatting, line-length, or subjective naming preferences unless they hurt readability of physics logic or break tests.
