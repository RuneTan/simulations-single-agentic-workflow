# Source packages

[中文](README.zh-CN.md) · [Repository README](../README.md)

`nsbi_agent` contains the task CLI, LangGraph orchestration, independent checks and simulation support.

## File guide

| File | Purpose |
|---|---|
| [`__main__.py`](nsbi_agent/__main__.py) · [`backend.py`](nsbi_agent/backend.py) | Dispatch CLI commands and read installed backend metadata. |
| [`workflow`](nsbi_agent/workflow/README.md) | Drive task stages, persistence, execution and delivery. |
| [`checkers`](nsbi_agent/checkers/README.md) | Define contracts and implement Gates 1–4. |
| [`physics`](nsbi_agent/physics/README.md) | Provide deterministic physics rules and artifact readers. |
| [`models`](nsbi_agent/models/README.md) | Select and inspect UFO models and load their parameter catalogs. |
| [`interaction`](nsbi_agent/interaction/README.md) | Handle terminal input, forms and task allocation. |
| [`optional`](nsbi_agent/optional/README.md) | Provide analysis, plotting, plot questions and Gate 5. |

## Entry points

From the repository root, use `./run.sh chat` for the terminal or `./run.sh inspect` for the environment check.

The CLI dispatches to the terminal, runner or checkers. The terminal calls the runner, and the workflow uses the checkers, physics rules and model APIs. The checkers also use physics and model helpers. Model selection and boson cuts share checker contracts, and optional features reuse workflow services. [Architecture](../docs/ARCHITECTURE.md)
