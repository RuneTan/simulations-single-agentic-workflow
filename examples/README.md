# Example inputs

[中文](README.zh-CN.md) · [Repository README](../README.md)

These examples cover a batch request, direct checker inputs and templates for checks that need local artifact paths.

## File guide

| File | Purpose |
|---|---|
| [`request.txt`](request.txt) | Plain-text parton-level generation and analysis request for the batch launcher. |
| [`request_sm.json`](request_sm.json) | Minimal SM decay request for spec validation. |
| [`environment.json`](environment.json) | Expected Python package versions for environment inspection. |
| [`check_existing_cards.json`](check_existing_cards.json) | Gate 3 template for the SM decay card fixture. |
| [`check_sample.json`](check_sample.json) · [`two_events.lhe`](data/two_events.lhe) | Gate 4 template and its two-event LHE sample with reweights. |
| [`check_experience.json`](check_experience.json) | Gate 5 lesson template backed by the generated sample report. |

## Entry points

From the repository root after setup, run:

```bash
./.venv/bin/python -I -B scripts/verify/prepare_examples.py
./run.sh validate-spec examples/request_sm.json
./run.sh check-sample .cache/examples/check_sample.json
```

[prepare_examples.py](../scripts/verify/prepare_examples.py) replaces `{PROJECT_ROOT}` with the checkout root and `{EXAMPLE_OUTPUT}` with its `.cache/examples/` directory. It writes the three checker inputs, expands the fixture process card and generates `sample_report.json` there. [All checker examples](../docs/ToolList.md) · [Test fixtures](../tests/README.md)
