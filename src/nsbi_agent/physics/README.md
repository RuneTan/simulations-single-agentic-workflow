# Deterministic physics rules

[中文](README.zh-CN.md) · [Source overview](../../README.md)

The workflow and checkers share these rules for interpreting MadGraph requests, native cards and generated evidence.

## File guide

| File | Purpose |
|---|---|
| [`orders.py`](orders.py) | Interpret production and EFT coupling-order selectors. |
| [`decay_chain.py`](decay_chain.py) | Parse nested decays and identify external legs and process channels. |
| [`polarization.py`](polarization.py) | Interpret polarization tags and validate matrix-element frames. |
| [`scales.py`](scales.py) | Interpret effective factorization-scale flags. |
| [`boson_cuts.py`](boson_cuts.py) | Resolve boson transverse-momentum cut targets and install the native cut hook. |
| [`widths.py`](widths.py) | Check SM tree-level LO decay-chain resonance widths against UFO defaults (`WT`, `WZ`, `WW`, `WH`). |
| [`readers.py`](readers.py) | Read LHE initialization records, banner sections, SLHA (including `DECAY ... Auto`) and run-card settings. |

## Entry points

The [parameter reference](../../../docs/ParaList.md) documents the supported inputs. Run `./run.sh test -q tests/test_boson_cuts.py tests/test_polarization.py` from the repository root for focused tests.
