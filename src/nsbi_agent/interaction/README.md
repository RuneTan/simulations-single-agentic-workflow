# Interactive task interface

[中文](README.zh-CN.md) · [Source overview](../../README.md)

The terminal turns free-text requests into tasks and collects user input during review and delivery.

## File guide

| File | Purpose |
|---|---|
| [`terminal.py`](terminal.py) | Run the chat loop, open existing tasks, dispatch to the runner and handle review and plot dialogs. |
| [`form_ui.py`](form_ui.py) | Display the editable parameter table and collect field edits and answers. |
| [`tasks.py`](tasks.py) | Allocate and list tasks, persist answers and forms, and collect outputs. |

## Entry points

From the repository root, run `./run.sh chat`. Use `/help` for terminal commands and `/params` to request parameter review.

The task runner handles persisted execution state.

[Task workflow](../workflow/README.md) · [Parameter reference](../../../docs/ParaList.md)
