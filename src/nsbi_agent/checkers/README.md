# Independent checkers

[中文](README.zh-CN.md) · [Source overview](../../README.md)

Gates 1–4 check the inputs and evidence at successive handoffs in a task.

## File guide

| File | Purpose |
|---|---|
| [`gate1_environment.py`](gate1_environment.py) | Gate 1 inspects the installed environment. |
| [`gate2_spec.py`](gate2_spec.py) | Gate 2 validates the requested simulation specification. |
| [`gate3_cards.py`](gate3_cards.py) · [`gate3_card_rules.py`](gate3_card_rules.py) | Gate 3 reads and checks native MG5 cards against the request using deterministic card rules. |
| [`gate4_sample.py`](gate4_sample.py) | Gate 4 checks LHE sample evidence against the expected output. |
| [`contracts.py`](contracts.py) | Define typed checker requests, reports and results. |
| [`graph_entry.py`](graph_entry.py) | Expose standalone LangGraph entry points for Gates 1 and 2. |

## Entry points

From the repository root, try `./run.sh inspect` or `./run.sh validate-spec-graph examples/request_sm.json`. [Checker commands and contracts](../../../docs/ToolList.md) · [Runnable examples](../../../examples/README.md)
