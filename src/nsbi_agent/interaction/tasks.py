"""Allocate task directories and save answers without changing the request."""
import json
from pathlib import Path
import re

from nsbi_agent.workflow.state import PROJECT_ROOT, tasks_root

TASKS_ROOT = _DEFAULT_TASKS_ROOT = PROJECT_ROOT / 'workspace' / 'tasks'
TASK_NAME = re.compile(r'task([1-9][0-9]*)')


def _task_root(root: Path | None) -> Path:
    if root is not None:
        return Path(root)
    return tasks_root() if TASKS_ROOT == _DEFAULT_TASKS_ROOT else Path(TASKS_ROOT)


def create_task(user_request: str, root: Path | None = None, *, runtime: dict | None = None,
                parameter_form: bool = False, initial_values: dict | None = None) -> Path:
    """Reserve the next number with mkdir, then write taskN/taskN.json."""
    if not user_request.strip() and not parameter_form:
        raise ValueError('Please enter a simulation request.')
    root = _task_root(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    numbers = [int(match[1]) for path in root.iterdir()
               if (match := TASK_NAME.fullmatch(path.name))]
    number = max(numbers, default=0) + 1
    while True:
        workspace = root / f'task{number}'
        try:
            workspace.mkdir()
            break
        except FileExistsError:
            number += 1
    task_id = workspace.name
    path = workspace / f'{task_id}.json'
    payload = {'task_id': task_id, 'user_request': user_request.strip(), 'workspace': str(workspace)}
    if runtime is not None:
        payload['runtime'] = dict(runtime)
    if parameter_form:
        payload['parameter_form'] = {'values': dict(initial_values or {}), 'kept': {}}
    _write_json(path, payload)
    return path


def task_path(name: str, root: Path | None = None) -> Path:
    """Resolve a task number or canonical task name to its existing request file."""
    name = 'task' + name if name.isdecimal() else name
    if not TASK_NAME.fullmatch(name):
        raise ValueError('Specify a task identifier, e.g. /resume task1.')
    path = _task_root(root).resolve() / name / f'{name}.json'
    if not path.is_file():
        raise ValueError(f'Task {name} not found. Run /tasks to list existing tasks.')
    return path


def save_answer(path: Path, topic: str, answer: str) -> None:
    """Persist a nonblank answer under its review topic in the task request file."""
    if not answer.strip():
        raise ValueError('Please provide an answer, or enter /quit to resume later.')
    payload = json.loads(path.read_text(encoding='utf-8'))
    decisions = dict(payload.get('user_decisions') or {})
    decisions[topic] = answer.strip()
    payload['user_decisions'] = decisions
    _write_json(path, payload)


def save_parameter_form(path: Path, form: dict, *, text: str | None = None) -> None:
    """Save the draft and clear earlier clarification answers when replacement text is supplied."""
    payload = json.loads(path.read_text(encoding='utf-8'))
    payload['parameter_form'] = form
    if text is not None:
        # Earlier clarifications apply to the previous request text.
        payload['user_request'] = text.strip()
        payload['user_decisions'] = {
            key: value for key, value in (payload.get('user_decisions') or {}).items()
            if not key.startswith('clarification_')
        }
    _write_json(path, payload)


def list_tasks(root: Path | None = None) -> list[tuple[str, str]]:
    """Return numbered tasks in numeric order with their recorded status."""
    root = _task_root(root)
    if not root.is_dir():
        return []
    result = []
    directories = [path for path in root.iterdir() if TASK_NAME.fullmatch(path.name)]
    for path in sorted(directories, key=lambda item: int(TASK_NAME.fullmatch(item.name)[1])):
        state = path / 'state.json'
        status = 'created'
        if state.is_file():
            try:
                status = json.loads(state.read_text(encoding='utf-8')).get('status', 'created')
            except (OSError, ValueError):
                status = 'unreadable state file'
        result.append((path.name, status))
    return result


def save_outputs(task_file: Path, result: dict) -> Path | None:
    """Index final artifacts in their owning task without duplicating samples."""
    if result.get('status') != 'completed':
        return None
    workspace = task_file.parent.resolve()
    delivery = {**(result.get('delivery') or {}), **(result.get('trajectory') or {})}
    files = {}
    for name in ('plot', 'plot_vector', 'table', 'events', 'hepmc', 'summary', 'program', 'analysis_config', 'trajectory', 'trajectory_summary'):
        if not delivery.get(name):
            continue
        artifact = Path(delivery[name]).resolve()
        if not artifact.is_relative_to(workspace):
            raise ValueError('Task artifact must live inside the current workspace: ' + str(artifact))
        if name in ('plot', 'plot_vector') and not artifact.is_file():
            continue
        files[name] = str(artifact)
    if not files:
        return None
    target = workspace / 'outputs.json'
    _write_json(target, {'task_id': workspace.name, 'status': 'completed', 'files': files})
    return target


def _write_json(path: Path, value: dict) -> None:
    """Replace the destination with a complete UTF-8 JSON document."""
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)
