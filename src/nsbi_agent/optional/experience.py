"""Local experience memory: retrieve before acting, admit through checker 5.

Layout (run root, shared by tasks):
    memory/candidates/<sha256>.json   draft lessons, never used for retrieval
    memory/entries/<sha256>.json      admitted entries (check 5 returned ready)

Retrieval is intentionally simple and transparent: token-overlap scoring of
``applies_to`` values against a query built from the task/model/backend, no
embeddings.  Every retrieval result is recorded in the task state so the
delivery can show which stale or missing knowledge was available.
"""
from __future__ import annotations

import re
from pathlib import Path

from nsbi_agent.checkers.contracts import ExperienceRequest, Report, fingerprint
from nsbi_agent.checkers.gate4_sample import file_record
from nsbi_agent.physics.readers import load_json, read_file
from nsbi_agent.workflow.checks import record_retrieval
from nsbi_agent.workflow.state import (
    PROJECT_ROOT, TaskStore, json_fingerprint, memory_root, read_json, sha256_file, utc_now,
)

MEMORY_ROOT = PROJECT_ROOT / 'memory'
ENTRY_DIR = MEMORY_ROOT / 'entries'
CANDIDATE_DIR = MEMORY_ROOT / 'candidates'
_TOKEN = re.compile(r'[a-z0-9]+')


def _memory_dir(directory: Path, name: str) -> Path:
    return memory_root() / name if directory == MEMORY_ROOT / name else directory


def _tokens(value) -> set[str]:
    text = value if isinstance(value, str) else ' '.join(str(v) for v in value)
    return set(_TOKEN.findall(text.lower()))


def _score(entry: dict, query: dict) -> float:
    applies = _tokens(list((entry.get('applies_to') or {}).values()))
    query_tokens = _tokens([str(v) for v in query.values()])
    return len(applies & query_tokens)


def build_query(request: dict, task_type: str) -> dict:
    """Compact, stable query describing what this task needs experience on."""
    model = request.get('simulation', {}).get('model', {})
    generation = request.get('simulation', {}).get('generation', {})
    return {
        'backend': 'madgraph 2.9.27',
        'model': 'SMEFTsim %s %s %s %s' % (model.get('flavour_scheme', ''), model.get('ew_input_scheme', ''),
                                           model.get('version', ''), model.get('restriction', '')),
        'process': str(request.get('simulation', {}).get('process', ''))[:200],
        'beams': 'beam energies %s GeV' % generation.get('beam_energies_GeV', ''),
        'task': task_type,
    }


def retrieve(store: TaskStore, query: dict) -> dict:
    """Rank stored experience entries by relevance to the current request."""
    entries = []
    entry_dir = _memory_dir(ENTRY_DIR, 'entries')
    if entry_dir.is_dir():
        for path in sorted(entry_dir.glob('*.json')):
            try:
                payload = read_json(path)
                entry = payload.get('entry', payload)
            except (OSError, ValueError):
                continue
            score = _score(entry, query)
            if score > 0:
                entries.append({'entry_sha256': payload.get('entry_sha256', path.stem),
                                'path': str(path), 'score': score,
                                'lesson': entry.get('lesson', ''),
                                'applies_to': entry.get('applies_to', {})})
    entries.sort(key=lambda item: (-item['score'], item['entry_sha256']))
    chosen = entries[:2]
    return record_retrieval(store, query, chosen)


def candidate_payload(lesson: str, applies_to: dict, evidence: list, review: dict) -> dict:
    return {'lesson': lesson, 'applies_to': applies_to,
            'evidence': [{'path': path, 'role': role} for path, role in evidence],
            'review': review}


def save_candidate(store: TaskStore, payload: dict) -> dict:
    """Save a proposed memory entry in the current task for checker review."""
    candidate_dir = _memory_dir(CANDIDATE_DIR, 'candidates')
    candidate_dir.mkdir(parents=True, exist_ok=True)
    digest = json_fingerprint(payload)
    record = {'candidate_sha256': digest, 'created_at': utc_now(),
              'source_task': store.workspace.name, 'payload': payload}
    path = candidate_dir / f'{digest}.json'
    store.write_json(f'experience/candidate-{digest}.json', record)
    path.write_text(_dumps(record), encoding='utf-8')
    store.event('experience_candidate', candidate_sha256=digest, path=str(path))
    return {'candidate_sha256': digest, 'path': str(path), 'payload': payload}


def persist_entry(store: TaskStore, entry: dict, entry_sha256: str) -> dict:
    """Persist an admitted memory entry under its verified digest."""
    entry_dir = _memory_dir(ENTRY_DIR, 'entries')
    entry_dir.mkdir(parents=True, exist_ok=True)
    record = {'entry_sha256': entry_sha256, 'admitted_at': utc_now(),
              'source_task': store.workspace.name, 'entry': entry}
    path = entry_dir / f'{entry_sha256}.json'
    path.write_text(_dumps(record), encoding='utf-8')
    store.event('experience_persisted', entry_sha256=entry_sha256, path=str(path))
    return {'entry_sha256': entry_sha256, 'path': str(path), 'sha256': sha256_file(path)}


def _dumps(value) -> str:
    import json
    return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + '\n'


def check_experience(request: ExperienceRequest):
    """Check the lesson, review, and supporting artifacts before admitting an experience entry."""
    report, evidence, refs = Report('check_experience'), [], []
    for item in request.evidence:
        try:
            text = None
            if item.role == 'validation':
                text, digest = read_file(item.path)
                record = {'role': item.role, 'path': item.path, 'sha256': digest}
            else:
                _, record = file_record(item.path, item.role)
            evidence.append(record)
            report.check('evidence.file', True, 'readable evidence', record['path'])
            if item.sha256:
                report.check('evidence.hash', record['sha256'] == item.sha256, item.sha256, record['sha256'], 'EVIDENCE_CHANGED')
            refs.append({'path': item.path, 'role': item.role, 'sha256': record['sha256']})
            if item.role == 'validation':
                result = load_json(text)
                if not isinstance(result, dict): raise ValueError('Validation record must be a JSON object')
                status = result.get('status')
                if status == 'failed':
                    report.check('evidence.validation', False, 'succeeded', status, 'VALIDATION_FAILED')
                elif status == 'succeeded':
                    if 'passed' in result and type(result['passed']) is not bool:
                        report.unknown('validation', item.path, 'Review the passed field type')
                    else:
                        report.check('evidence.validation', result.get('passed') is not False,
                                     'consistent successful conclusion', {'status': status, 'passed': result.get('passed')}, 'VALIDATION_FAILED')
                elif 'status' in result:
                    report.unknown('validation', status, 'Review the primary status')
                elif type(result.get('passed')) is bool:
                    report.check('evidence.validation', result['passed'], 'passed=true', result['passed'], 'VALIDATION_FAILED')
                else:
                    report.unknown('validation', item.path, 'Review the validation result')
        except (OSError, ValueError, TypeError) as error:
            report.check('evidence.read', False, 'readable evidence', error, 'EVIDENCE_READ_FAILED')
    if request.review is None:
        report.unknown('review', 'review record requested', 'Add user or Agent review')
    elif request.review.verdict == 'revise':
        report.unknown('review', request.review.reason, 'Revise the lesson using this feedback')
    else:
        report.check('review.accepted', True, 'accept', request.review.by)
    entry = {'lesson': request.lesson, 'applies_to': request.applies_to, 'evidence': refs,
             'review': request.review.model_dump() if request.review else None}
    result = report.result({'tool_number': 5, 'scope': 'Experience fields, evidence fingerprints and review record.',
                            'entry': entry, 'entry_sha256': fingerprint(entry)}, evidence)
    result.data['admission'] = {'succeeded':'ready', 'failed':'revise', 'needs_review':'review'}[result.status]
    if request.review and request.review.verdict == 'revise':
        result.data['admission'] = 'revise'
    return result
