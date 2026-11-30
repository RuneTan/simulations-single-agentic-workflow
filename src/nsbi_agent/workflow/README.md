# Task workflow

[中文](README.zh-CN.md) · [Source overview](../../README.md)

LangGraph runs the task state machine. Each stage saves its state so a task can pause for review or resume a background job.

## File guide

| File | Purpose |
|---|---|
| [`runner.py`](runner.py) · [`graph.py`](graph.py) · [`state.py`](state.py) | Start or resume tasks, route stages and persist task state. |
| [`stages_plan.py`](stages_plan.py) | Allocate the task, inspect the environment, resolve parameters and check the request. |
| [`stages_cards.py`](stages_cards.py) | Prepare and check native cards, request approval when configured and launch. |
| [`stages_run.py`](stages_run.py) | Wait for MadGraph, check LHE evidence and route particle-level requests to showering. |
| [`stages_deliver.py`](stages_deliver.py) | Deliver the checked samples and readout, with optional analysis or experience drafting. |
| [`card_preparation.py`](card_preparation.py) · [`card_review.py`](card_review.py) · [`templates/`](templates/) | Prepare the native MG5 cards and produce review records. |
| [`jobs.py`](jobs.py) · [`shower.py`](shower.py) · [`compute_bundle.py`](compute_bundle.py) | Manage background jobs, run Pythia 8 and pack or execute approved offline compute bundles. |
| [`model_client.py`](model_client.py) · [`model_backends.py`](model_backends.py) · [`agent.py`](agent.py) | Run agent stages through a unified LLM client with API and CLI adapters. |

## Entry points

Run `./run.sh task <task.json>` or `./run.sh resume <task.json>` from the repository root. Use `./run.sh probe-model` to check the configured LLM connection. [Stage routing](../../../docs/ARCHITECTURE.md) · [Offline compute](../../../deploy/nikhef/README.md)
