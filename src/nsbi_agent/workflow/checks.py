"""Invoke the five accepted checkers and retain their untouched results.

The graph never re-implements a checker: it builds the documented request
contract, calls the existing function, stores the original ``ToolResult``
JSON under ``checks/`` together with the request/artifact hashes that were
checked, and returns a compact record for routing and model context.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from pydantic import ValidationError

from nsbi_agent.checkers.contracts import (
    CardPaths, CardValidationRequest, EnvironmentRequest, ExperienceRequest, IntentRequest,
    SampleRequest,
)
from nsbi_agent.checkers.gate1_environment import inspect_environment
from nsbi_agent.checkers.gate2_spec import validate_spec
from nsbi_agent.checkers.gate3_cards import validate_cards
from nsbi_agent.checkers.gate4_sample import check_sample
from nsbi_agent.physics.decay_chain import is_standalone_decay
from nsbi_agent.workflow.state import TaskStore, json_fingerprint, sha256_file, utc_now

# Check number -> stable file prefix; one file per version is never overwritten.
CHECK_PREFIX = {1: '01_environment', 2: '02_spec', 3: '03_cards', 4: '04_sample', 5: '05_experience'}
ENVIRONMENT_PACKAGES = {'langgraph': '1.2.17', 'pydantic': '2.14.1'}
ENVIRONMENT_BACKENDS = ['madgraph', 'gfortran', 'make']


def run_environment_check(store: TaskStore) -> dict:
    """Check the execution environment and retain the result in the task workspace."""
    request = EnvironmentRequest(packages=ENVIRONMENT_PACKAGES, backend_names=ENVIRONMENT_BACKENDS)
    started = time.time()
    result = inspect_environment(request)
    return _retain(store, 1, 1, result, {'request': request.model_dump()}, started)


def request_spec_failed(state: dict) -> bool:
    """Check the prior request itself before attributing a job failure to planning."""
    request = state.get('request')
    if not request:
        return False
    try:
        intent = IntentRequest.model_validate(request)
    except ValidationError:
        return False
    result = validate_spec(intent)
    if result.status != 'failed':
        return False
    # A missing or corrupt local catalog does not establish a physics-plan error.
    return (any(check.status == 'fail' and check.name != 'model.catalog' for check in result.checks)
            or any(error.code in {'MODEL_SELECTION_CONFLICT', 'INVALID_MODEL_INPUT'} for error in result.errors))


def run_spec_check(store: TaskStore, state: dict, version: int) -> dict:
    """Validate the current request and retain evidence bound to its fingerprint."""
    request = IntentRequest.model_validate(state['request'])
    started = time.time()
    result = validate_spec(request)
    record = _retain(store, 2, version, result, {
        'request_sha256': json_fingerprint(request.original()),
        'request_path': state.get('request_file'),
    }, started)
    if result.data.get('intent_sha256'):
        record['intent_sha256'] = result.data['intent_sha256']
    return record


def run_card_check(store: TaskStore, state: dict, version: int, phase: str = 'configuration') -> dict:
    """Validate native configuration or run-record cards and bind the evidence to their hashes."""
    if not state.get('cards'):
        raise ValueError('no cards recorded in task state')
    request = IntentRequest.model_validate(state['request'])
    paths = state['cards']
    if phase == 'run_record' and state.get('cards_snapshot'):
        # The run phase compares the recorded banner with the frozen checked
        # cards; MadGraph rewrites Cards/run_card.dat while generating events.
        paths = {name: item['path'] for name, item in state['cards_snapshot'].items()}
    card_paths = {name: path for name, path in paths.items() if name in CardPaths.model_fields}
    if phase == 'run_record' and state.get('banner'):
        card_paths['banner'] = state['banner']
    artifacts = CardPaths.model_validate(card_paths)
    validation = CardValidationRequest(
        request=request, artifacts=artifacts,
        expected_intent_sha256=state.get('intent_sha256'), phase=phase)
    started = time.time()
    result = validate_cards(validation)
    bindings = {'request_sha256': json_fingerprint(request.original()),
                'intent_sha256': state.get('intent_sha256'),
                'artifact_sha256': {name: sha256_file(path)
                                    for name, path in card_paths.items() if Path(path).is_file()}}
    record = _retain(store, 3, version, result, bindings, started, label=phase)
    record['phase'] = phase
    record['spec_status'] = result.data.get('spec_status')
    return record


def eft_validity_cutoff_GeV(simulation: dict, *, default_cutoff: float | int | None = None) -> float | int | None:
    """Return the active EFT cutoff scale when baseline or reweight points have nonzero Wilson coefficients."""
    eft = simulation.get('eft') or {}
    has_nonzero_eft = (
        any(bool(v) for v in (eft.get('coefficients') or {}).values())
        or any(bool(v) for pt in (simulation.get('reweighting') or [])
               for v in (pt.get('coefficients') or {}).values())
    )
    if not has_nonzero_eft:
        return None
    cutoff = eft.get('cutoff_GeV')
    return cutoff if cutoff is not None else default_cutoff


def run_sample_check(store: TaskStore, state: dict, version: int, *, required_weight_ids: list[str] | None = None) -> dict:
    """Check generated events against the request, including any required weight IDs."""
    job = state.get('job') or {}
    event_file = find_event_file(job)
    if event_file is None:
        raise ValueError('no LHE event file found in the finished job outputs')
    simulation = state['request']['simulation']
    generation = simulation.get('generation', {})
    if required_weight_ids is None:
        required_weight_ids = [point['weight_id'] for point in simulation.get('reweighting', [])]
    spec_record = (state.get('checks') or {}).get('spec') or {}
    default_cutoff = None
    if spec_record.get('path'):
        try:
            from nsbi_agent.workflow.state import read_json
            default_cutoff = (read_json(spec_record['path']).get('data') or {}).get('cutoff_GeV')
        except (OSError, ValueError):
            default_cutoff = None
    eft_cutoff = eft_validity_cutoff_GeV(simulation, default_cutoff=default_cutoff)
    eft_weight_ids = [
        pt['weight_id'] for pt in (simulation.get('reweighting') or [])
        if pt.get('weight_id') and any(bool(v) for v in (pt.get('coefficients') or {}).values())
    ]
    standalone = is_standalone_decay(simulation.get('process'))
    request = SampleRequest(
        event_file=str(Path(event_file).resolve()),
        expected_events=generation.get('nevents'),
        required_weight_ids=required_weight_ids,
        eft_weight_ids=eft_weight_ids,
        standalone_decay=standalone,
        run_exit_code=job.get('exit_code'),
        log_file=find_job_log(job),
        eft_cutoff_GeV=eft_cutoff,
    )
    started = time.time()
    result = check_sample(request)
    bindings = {'request_sha256': json_fingerprint(state['request']),
                'event_file_sha256': next((a.get('sha256') for a in result.artifacts
                                           if a['role'] == 'events'), None)}
    return _retain(store, 4, version, result, bindings, started)


def run_experience_check(store: TaskStore, payload: dict, version: int) -> dict:
    """Validate the proposed memory entry and retain evidence for its payload."""
    request = ExperienceRequest.model_validate(payload)
    started = time.time()
    from nsbi_agent.optional.experience import check_experience
    result = check_experience(request)
    return _retain(store, 5, version, result, {'payload_sha256': json_fingerprint(payload)}, started)


_DECAYED_RUN_RE = re.compile(r'^(?P<base>.+)_decayed_(?P<index>\d+)$')


def _is_lhe_file(path: Path) -> bool:
    return path.is_file() and (path.suffix.lower() == '.lhe' or path.name.lower().endswith('.lhe.gz'))


def _is_stale_lhe(path: Path, preexisting_lhes: dict[str, list[int]] | None,
                  preexisting_runs: set[str] | None = None) -> bool:
    """Return True when path is an unchanged LHE from before this job started."""
    if preexisting_lhes is not None:
        prev = preexisting_lhes.get(str(path.resolve()))
        if prev is None:
            return False
        try:
            st = path.stat()
            return [st.st_mtime_ns, st.st_size] == list(prev)
        except OSError:
            return True
    return bool(preexisting_runs and path.parent.name in preexisting_runs)


def _select_lhe(root: Path, preexisting_lhes: dict[str, list[int]] | None = None,
                preexisting_runs: set[str] | None = None) -> str | None:
    """Resolve the unique final LHE under root, preferring MadSpin decayed runs over pre-decay parents."""
    if not root.is_dir():
        return None
    all_candidates = sorted(p for p in root.rglob('*') if _is_lhe_file(p))
    if not all_candidates:
        return None
    candidates = [p for p in all_candidates if not _is_stale_lhe(p, preexisting_lhes, preexisting_runs)]
    if not candidates:
        raise ValueError(f'No newly generated LHE found under {root} (only preexisting LHE files exist)')
    # Group files by top-level run directory when under an Events directory (or nested subdirs).
    events_root = root if root.name == 'Events' else (root / 'Events' if (root / 'Events').is_dir() else None)
    if events_root is not None:
        scoped = [p for p in candidates if p.is_relative_to(events_root)]
        if scoped:
            by_run: dict[str, list[Path]] = {}
            for path in scoped:
                rel = path.relative_to(events_root)
                run_name = rel.parts[0] if len(rel.parts) > 1 else ''
                by_run.setdefault(run_name, []).append(path)
            # Collapse MadSpin decay chains: <base>_decayed_<k> supersedes <base> and lower <k>.
            best_decayed: dict[str, tuple[int, str]] = {}
            for run_name in by_run:
                match = _DECAYED_RUN_RE.fullmatch(run_name)
                if match:
                    base, idx = match.group('base'), int(match.group('index'))
                    prev = best_decayed.get(base)
                    if prev is None or idx > prev[0]:
                        best_decayed[base] = (idx, run_name)
            active_runs = {}
            for run_name, files in by_run.items():
                match = _DECAYED_RUN_RE.fullmatch(run_name)
                if match:
                    base = match.group('base')
                    if best_decayed[base][1] == run_name:
                        active_runs[run_name] = files
                elif run_name not in best_decayed:
                    active_runs[run_name] = files
            if len(active_runs) > 1:
                raise ValueError(
                    f'Ambiguous LHE run directories under {events_root}: {sorted(active_runs)}'
                )
            only_files = next(iter(active_runs.values()))
            if len(only_files) > 1:
                raise ValueError(
                    f'Ambiguous LHE files in run directory under {events_root}: {[str(p) for p in only_files]}'
                )
            return str(only_files[0])
    if len(candidates) > 1:
        raise ValueError(f'Ambiguous LHE event files under {root}: {[str(p) for p in candidates]}')
    return str(candidates[0])


def find_event_file(job: dict) -> str | None:
    """Locate the final LHE/LHE.gz produced by a finished job (expected outputs first)."""
    pre_runs = set(job.get('preexisting_runs') or ())
    raw_pre_lhes = job.get('preexisting_lhes')
    pre_lhes = dict(raw_pre_lhes) if isinstance(raw_pre_lhes, dict) else None
    for expected in job.get('expected_outputs') or []:
        path = Path(expected)
        if _is_lhe_file(path):
            if _is_stale_lhe(path, pre_lhes, pre_runs):
                raise ValueError(f'Expected LHE file {path} was not updated by this job')
            return str(path)
        if path.is_dir():
            found = _select_lhe(path, pre_lhes, pre_runs)
            if found:
                return found
    cwd = Path(job.get('cwd') or '.')
    if cwd.is_dir():
        return _select_lhe(cwd / 'Events', pre_lhes, pre_runs) or _select_lhe(cwd, pre_lhes, pre_runs)
    return None


def find_job_log(job: dict) -> str | None:
    """Prefer a non-empty wrapper log; fall back to the generator's own log."""
    wrapper = Path(job.get('log') or '')
    if wrapper.is_file() and wrapper.stat().st_size > 0:
        return str(wrapper)
    cwd = Path(job.get('cwd') or '.')
    for name in ('run.log', 'generation.log'):
        candidate = cwd / name
        if candidate.is_file() and candidate.stat().st_size > 0:
            return str(candidate)
    if wrapper.is_file():
        return str(wrapper)
    return None


def find_banner(job: dict, event_file: str | None = None) -> str | None:
    """Locate the MadGraph run banner paired with the selected event sample."""
    resolved_event = event_file
    if resolved_event is None:
        try:
            resolved_event = find_event_file(job)
        except ValueError:
            resolved_event = None
    if resolved_event:
        event_path = Path(resolved_event)
        run_dir = event_path.parent
        local = sorted(run_dir.glob('*_banner.txt')) if run_dir.is_dir() else []
        if not local:
            return None
        tag_match = re.search(r'(tag_\d+)', event_path.name)
        if tag_match:
            candidates = [p for p in local if p.name.endswith(f'_{tag_match.group(1)}_banner.txt')]
            if len(candidates) == 1:
                return str(candidates[0])
            raise ValueError(f'No unique banner matching {tag_match.group(1)} in {run_dir}: {[p.name for p in local]}')
        if len(local) == 1:
            return str(local[0])
        preferred = [p for p in local if p.name.startswith(run_dir.name + '_')]
        if len(preferred) == 1:
            return str(preferred[0])
        raise ValueError(f'Ambiguous run banners in {run_dir}: {[p.name for p in local]}')
    roots = []
    for expected in job.get('expected_outputs') or []:
        path = Path(expected)
        if path.is_dir():
            roots.append(path)
        elif path.is_file():
            roots.append(path.parent)
    roots.append(Path(job.get('cwd') or '.'))
    preexisting = set(job.get('preexisting_runs') or ())
    for root in roots:
        if not root.is_dir():
            continue
        matches = sorted(
            p for p in root.rglob('*_banner.txt')
            if not (preexisting and p.parent.name in preexisting)
        )
        if len(matches) == 1:
            return str(matches[0])
    return None


def _first_lhe(root: Path) -> str | None:
    """Compatibility helper delegating to deterministic final-LHE resolution."""
    return _select_lhe(root)


def _retain(store: TaskStore, number: int, version: int, result, bindings: dict,
            started: float, label: str | None = None) -> dict:
    """Persist versioned checker evidence and return its graph-facing record."""
    suffix = f'_{label}' if label else ''
    name = f'{CHECK_PREFIX[number]}_v{version:02d}{suffix}.json'
    record = {
        'tool': result.tool,
        'check_number': number,
        'status': result.status,
        'data': result.data,
        'checks_failed': [c.model_dump() for c in result.checks if c.status == 'fail'],
        'errors': [e.model_dump() for e in result.errors],
        'artifacts': result.artifacts,
        'bindings': bindings,
        'elapsed_s': round(time.time() - started, 3),
        'retained_at': utc_now(),
    }
    path = store.write_json(f'checks/{name}', record)
    store.trace('check_result', number=number, version=version, phase=label,
                path=str(path), sha256=sha256_file(path), result=record)
    summary = result.data.get('summary', {})
    return {
        'number': number, 'version': version, 'path': str(path),
        'sha256': sha256_file(path), 'status': result.status,
        'summary': summary,
        'review_items': result.data.get('review_items', []),
        'errors': [e.message for e in result.errors][:8],
        'failed_checks': [(c.name, c.expected, c.actual)
                          for c in result.checks if c.status == 'fail'][:8],
        'intent_sha256': result.data.get('intent_sha256'),
        'elapsed_s': record['elapsed_s'],
        'bindings': bindings,
    }


def record_retrieval(store: TaskStore, query: dict, chosen: list) -> dict:
    """Retain retrieved experience as evidence for the current task."""
    content = '\n\n'.join('Entry %s (score %s):\n%s' % (item['entry_sha256'], item['score'], item['lesson'])
                          for item in chosen)
    result = {'query': query, 'matched': chosen, 'content': content, 'retrieved_at': utc_now()}
    store.event('experience_retrieved', query=query,
                matched=[(item['entry_sha256'], item['score']) for item in chosen])
    return result
