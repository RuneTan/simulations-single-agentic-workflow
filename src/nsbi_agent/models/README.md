# UFO models and catalogs

[中文](README.zh-CN.md) · [Source overview](../../README.md)

This package resolves a requested UFO identity and supplies model and restriction metadata to the workflow and checkers.

## File guide

| File | Purpose |
|---|---|
| [`selection.py`](selection.py) | Map a model query to an identity and collection. |
| [`store.py`](store.py) | Inspect installed official or reference UFO sources and verify their provenance. |
| [`catalog.py`](catalog.py) | Load and extract static model metadata and read built-in restriction cards. |
| [`restrictions.py`](restrictions.py) | Interpret restriction values as fixed parameters, retained defaults and equality groups. |
| [`model_catalog.json`](../data/model_catalog.json) · [`model_catalog.sha256`](../data/model_catalog.sha256) · [`mg5-sm-2.9.27.json`](../data/mg5-sm-2.9.27.json) | Store the static model catalog, its digest and the built-in MG5 SM catalog. |

## Entry points

The installer populates the repository-root `models/` store. See the [setup scripts](../../../scripts/README.md).

Run `./run.sh test -q tests/test_catalog.py` from the repository root to check catalog behavior.
