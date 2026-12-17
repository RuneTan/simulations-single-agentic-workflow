# Independent checkers

[中文](ToolList.zh-CN.md) · [README](../README.md) · [Architecture](ARCHITECTURE.md) · [Parameters](ParaList.md)

The workflow calls these five modules automatically. Their CLI forms also support independent checks of existing files.

| Number / command | Function | Input | Output |
|---|---|---|---|
| 1 inspect | Inventory environment and compare expectations | Optional package/backend names and expected versions | Actual versions, paths, matches and differences |
| 2 validate-spec | Resolve SM/EFT points and check parameter consistency | simulation; optional production/analysis/extensions | Original request, hash, defaults/provenance, points and differences |
| 3 validate-cards | Compare actual cards with intent | request, absolute card paths; optional banner/hash | Parameters, contribution orders, scales, cuts and recorded configuration |
| 4 check-sample | Stream initialized LHE/LHE.gz event records | event_file; optional expected count, weight IDs, exit code/log, `eft_cutoff_GeV`, `eft_validity_max_abs_weight_fraction` | Event count, nominal/reweight sumw/sumw2, negative counts, partonic `partonic_shat_GeV`, `eft_validity` ($\sqrt{\hat{s}}$ and $t$-channel $\sqrt{-t}$), and log tail |
| 5 check-experience | Assemble experience and check evidence/review | lesson, applies_to, evidence, review | ready/review/revise, evidence-bound entry and entry hash |

Tool 2 validates physics requests, rejecting unsafe native MG5 `dilepton_pt` (`ptllmin`) when external neutrinos or opposite-flavor lepton pairs are present, rejecting `contribution="interference"` combined with `propagator_corrections="linearized"`, and checking multiparticle aliases across nested decays and qualifiers. Tool 3 compares cards before generation (`configuration`) and the recorded banner after generation (`run_record`), including multiparticle PDG-set consistency checks, native SLHA/`QNUMBERS` inventory checks, decay-chain LO width consistency checks (flagging inconsistent UFO defaults such as SMEFTsim `WT` or MG5 `sm` `WH`, with support for `DECAY ... Auto` under `eft.width_policy="auto"`), and general handling of inactive SMEFTsim 3.0.2 auxiliary propagator rows (`z1`/`w1+`/`t1`/`h1`) when `NPprop` is excluded. The latter reads MG5 2.9.27's CDATA wrappers and list-valued settings. Tool 4 reports stored event weights separately from init-reported cross sections (or `reported_partial_width_GeV` in GeV for standalone $1\to n$ decays), monitors both partonic $\sqrt{\hat{s}}$ and $t$-channel momentum transfer $\sqrt{-t}$ against $\Lambda$ when `eft_cutoff_GeV` is supplied, and raises `needs_review` (`sample.eft_validity`) when the effective above-cutoff $|w|$ fraction exceeds `eft_validity_max_abs_weight_fraction` (default `0.01`). Tool 5 binds a lesson to the evidence version and review actually supplied.

The scope is environment identity, independent SMEFTsim inputs, MG5 2.9.27 configuration, LHE structure/statistics, and experience evidence. The Agent and user assess the physical interpretation and task fit.

## Run the small examples

Artifact readers use absolute paths. This command fills the example templates with paths from your checkout and creates the two-event sample report:

```bash
./.venv/bin/python -I -B scripts/verify/prepare_examples.py
./run.sh validate-spec examples/request_sm.json
./run.sh validate-cards .cache/examples/check_existing_cards.json
./run.sh check-sample .cache/examples/check_sample.json
./run.sh check-experience .cache/examples/check_experience.json
```

The JSON files in `examples/` use `{PROJECT_ROOT}` and `{EXAMPLE_OUTPUT}` as template tokens. `prepare_examples.py` writes runnable inputs to `.cache/examples/`; the checker APIs themselves receive explicit file paths. Full contracts, units and defaults are in the parameter list.

## Local manual lookup

Planner and Card Agent can call `search_manual(query, section)` for `commands`, `run_card`, `workflow`, or all three. The offline keyword index combines the installed MG5 2.9.27 command help and native LO run-card registry with the current editable fields, supported cut mappings and the request-parameter table. MG5 native defaults and workflow settings have separate sources. Each query returns up to three cited excerpts in 2,400 characters. Each stage retains the latest three lookup responses in full. The corpus excludes task records and reference answers. Rebuild the pinned MG5 data with `.tools/mg5-venv/bin/python scripts/setup/build_mg5_manual.py`; see `docs/third_party/MadGraph-NCSA.txt`.
