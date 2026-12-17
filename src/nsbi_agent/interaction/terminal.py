"""A small terminal conversation around the existing task runner."""
from pathlib import Path
import sys
import time

from nsbi_agent.interaction.form_ui import HELP as PARAMETER_HELP, edit_review
from nsbi_agent.interaction.tasks import create_task, list_tasks, save_answer, save_outputs, task_path
from nsbi_agent.models.selection import RELEASE
from nsbi_agent.models.store import ModelStoreError, inspect_local_model
from nsbi_agent.workflow.model_client import ModelError
from nsbi_agent.workflow import runner

# Ordered interactively with the most common SMEFTsim flavour and EW schemes first.
INTERACTIVE_FLAVOURS = ('U35', 'MFV', 'top', 'topU3l', 'general')
INTERACTIVE_EW_SCHEMES = ('MwScheme', 'alphaScheme')
DEFAULT_SM_RESTRICTIONS = ('default', 'no_b_mass', 'zeromass_ckm', 'full')
DEFAULT_SMEFT_RESTRICTIONS = ('massless', 'SMlimit_massless', 'full')

HELP = (
    '\nChat commands\n'
    '  Enter a natural-language physics request directly. Complete requests proceed to card preparation and pause once for card review before launch.\n'
    '  /model           choose or clear the pre-selected UFO model for new tasks\n'
    '  /params [notes]  open the editable parameter form, optionally with request text\n'
    '  /tasks  list tasks  /resume taskN  resume an existing task\n'
    '  /help  show commands  /quit  exit\n'
    '\nAvailable inside /params\n'
    + PARAMETER_HELP
)
STATUS = {'created': 'created', 'running': 'running', 'waiting_job': 'job running',
          'awaiting_user': 'awaiting user input', 'completed': 'completed', 'failed': 'failed'}


def _available_restrictions(model_id: str, version: str, collection: str) -> list[str]:
    """List installed restriction names for a model, ordered with common physics choices first."""
    preferred = DEFAULT_SM_RESTRICTIONS if collection == 'builtin' else DEFAULT_SMEFT_RESTRICTIONS
    registry = 'official_registry.json' if collection == 'official' else 'registry.json'
    try:
        local = inspect_local_model(model_id, version, registry_name=registry)
        names = [
            name.removeprefix('restrict_').removesuffix('.dat')
            for name in sorted(local.get('files') or ())
            if name.startswith('restrict_') and name.endswith('.dat')
        ]
        if collection != 'builtin' and 'full' not in names:
            names.append('full')
    except (ModelStoreError, OSError, ValueError):
        names = list(preferred)
    ordered = [item for item in preferred if item in names]
    ordered.extend(item for item in names if item not in ordered)
    return ordered or list(preferred)


def _choose_option(prompt: str, options: list[str], read, show, *, default_index: int = 1) -> str:
    """Prompt the user to pick one option by number or exact name."""
    for index, label in enumerate(options, 1):
        show(f'  {index}. {label}')
    while True:
        answer = read(f'{prompt} [1-{len(options)}, default {default_index}] > ').strip()
        if answer in ('/quit', '/exit'):
            raise EOFError
        if not answer:
            return options[default_index - 1]
        if answer.isdecimal() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1]
        for label in options:
            if answer.lower() == label.lower():
                return label
        show(f'Enter a number between 1 and {len(options)}, or /quit to exit.')


def _format_model_selection(values: dict) -> str:
    """Format a compact summary of the active pre-selected UFO model."""
    if not values:
        return 'Auto-detect from request text'
    model_id = values.get('simulation.model.model_id', 'unknown')
    collection = values.get('simulation.model.collection', '')
    restriction = values.get('simulation.model.restriction')
    suffix = f', restriction={restriction}' if restriction else ''
    return f'{model_id} ({collection}{suffix})'


def select_ufo_model(read, show) -> dict:
    """Interactively pre-select the UFO model (Built-in SM or 5x2 Official SMEFTsim) before request input."""
    show('\nSelect UFO model for new tasks:')
    families = [
        'Built-in Standard Model (sm, MadGraph 2.9.27)',
        f'Official SMEFTsim {RELEASE} (choose flavour x EW scheme)',
        'Auto-detect from request text (no pre-selection)',
    ]
    family = _choose_option('Model family', families, read, show, default_index=2)
    if family == families[2]:
        return {}
    if family == families[0]:
        restrictions = _available_restrictions('sm', '2.9.27', 'builtin')
        show('\nSelect Built-in SM restriction card:')
        restriction = _choose_option('SM restriction', restrictions, read, show, default_index=1)
        return {
            'simulation.model.collection': 'builtin',
            'simulation.model.model_id': 'sm',
            'simulation.model.version': '2.9.27',
            'simulation.model.restriction': restriction,
        }
    show('\nSelect SMEFTsim flavour scheme:')
    flavour = _choose_option('Flavour scheme', list(INTERACTIVE_FLAVOURS), read, show, default_index=1)
    show('\nSelect SMEFTsim EW input scheme:')
    ew_scheme = _choose_option('EW input scheme', list(INTERACTIVE_EW_SCHEMES), read, show, default_index=1)
    model_id = f'SMEFTsim_{flavour}_{ew_scheme}_UFO'
    restrictions = _available_restrictions(model_id, RELEASE, 'official')
    show(f'\nSelect restriction card for {model_id}:')
    restriction = _choose_option('Restriction card', restrictions, read, show, default_index=1)
    return {
        'simulation.model.collection': 'official',
        'simulation.model.model_id': model_id,
        'simulation.model.version': RELEASE,
        'simulation.model.basis': 'Warsaw',
        'simulation.model.flavour_scheme': flavour,
        'simulation.model.ew_input_scheme': ew_scheme,
        'simulation.model.restriction': restriction,
    }


def run_chat(*, tasks_root: Path | None = None, input_fn=None, output_fn=None,
             run_fn=None, resume_fn=None, sleep_fn=None, select_model: bool | None = None) -> int:
    """Drive the interactive terminal chat session over the task runner."""
    read = input_fn or input
    show = output_fn or print
    run = run_fn or runner.run_task
    resume = resume_fn or runner.run_resume
    sleep = sleep_fn or time.sleep
    # Run the interactive UFO model wizard automatically on live TTY sessions, while keeping
    # piped CLI invocations and mocked-input tests non-blocking unless select_model=True.
    prompt_model = (input_fn is None and sys.stdin.isatty()) if select_model is None else bool(select_model)
    active = None
    selected_model: dict = {}
    show('Simulations Single Agentic Workflow · Interactive Task Console')
    show(HELP)
    try:
        if prompt_model:
            selected_model = select_ufo_model(read, show)
            show(f'Active UFO model: {_format_model_selection(selected_model)} (use /model to change).')
        while True:
            text = read('\nYou: ').strip()
            if not text:
                continue
            if text in {'/quit', '/exit'}:
                break
            if text == '/help':
                show(HELP)
                continue
            if text == '/model':
                selected_model = select_ufo_model(read, show)
                show(f'Active UFO model: {_format_model_selection(selected_model)} (use /model to change).')
                continue
            if text == '/tasks':
                entries = list_tasks(tasks_root)
                show('\n'.join(f'{name}: {STATUS.get(status, status)}' for name, status in entries)
                     or 'No tasks yet.')
                continue
            try:
                parameter_command = text == '/params' or text.startswith('/params ')
                if text.startswith('/resume '):
                    active = task_path(text.split(maxsplit=1)[1].strip(), tasks_root)
                    show(f'Resuming {active.parent.name}.')
                    result = resume(str(active))
                elif text.startswith('/') and not parameter_command:
                    show(HELP)
                    continue
                else:
                    request = text.removeprefix('/params').strip() if parameter_command else text
                    active = create_task(request, tasks_root, parameter_form=True,
                                         initial_values=selected_model or None,
                                         runtime={'require_parameter_review': True} if parameter_command else None)
                    show(f'Created {active.parent.name}: {active}')
                    if selected_model:
                        show(f'Pre-selected model: {_format_model_selection(selected_model)}')
                    if request:
                        show('Planner is extracting parameters; please wait.')
                    result = run(str(active))
                result = _continue_task(active, result, read, show, resume, sleep)
                index = save_outputs(active, result)
                _show_result(result, show)
                if index:
                    show(f'Outputs index: {index}')
                if result.get('status') == 'completed' and (result.get('delivery') or {}).get('table'):
                    if not _plot_dialog(active, read, show):
                        break
                active = None
            except (OSError, ValueError) as error:
                show(f'Task input error: {error}')
                if active:
                    show(f'Task file: {active}')
                active = None
    except (EOFError, KeyboardInterrupt):
        show('')
        if active:
            show(f'Task saved. Resume with: /resume {active.parent.name}')
    show('Exited interactive task console.')
    return 0


def _plot_dialog(path, read, show):
    """Handle follow-up questions about delivered plots in the current terminal session."""
    history = []
    while True:
        question = read('Numerical table ready. Ask a question, /back to return, /quit to exit > ').strip()
        if question.lower() in ('/quit', '/exit', 'quit', 'exit'):
            return False
        if question == '/back':
            return True
        if question == '/ask' or question.startswith('/ask '):
            question = question[4:].strip()
        if not question or question.startswith('/'):
            show('Enter a question about the current sample, or use /back or /quit.')
            continue
        try:
            from nsbi_agent.optional.plot_questions import answer_question
            answer = answer_question(path, question, history)
        except (ModelError, OSError, ValueError) as error:
            show(f'Question could not be answered. The numerical table remains saved. {error}')
            continue
        show(answer)
        history = [*history[-6:], {'role': 'user', 'content': question}, {'role': 'assistant', 'content': answer}]


def _continue_task(path, result, read, show, resume, sleep):
    """Poll active jobs and collect persisted review decisions until the task can return to chat."""
    waiting_notice = False
    last_review = None
    while result.get('exit_code') in (3, 5):
        if result['exit_code'] == 3:
            if not waiting_notice:
                show('Job running; will resume automatically. Press Ctrl+C to leave and resume later.')
                waiting_notice = True
            sleep(2)
        elif review := result.get('card_review'):
            show(review['preview'])
            show('Full checklist and native cards: ' + review['path'])
            while True:
                action = read('/run launch, /params edit form, /revise <physics>, /recard <card issue>, /back defer > ').strip()
                if action in ('/quit', '/exit'):
                    raise EOFError
                if action == '/back':
                    return result
                if action in ('/run', '/params') or (action.partition(' ')[0] in ('/revise', '/recard')
                                                      and action.partition(' ')[2].strip()):
                    break
                show('Enter one of the commands above; include concrete feedback with /revise or /recard.')
            # Bind the decision to the review topic before resuming the task.
            save_answer(path, review['topic'], action)
            last_review = None
        elif (review := result.get('parameter_review')) is not None:
            if not edit_review(path, review, read, show,
                               display=last_review is None or last_review['text'] != review['text']):
                show(f'Draft configuration saved. Resume with /resume {path.parent.name}.')
                return result
            last_review = review
        else:
            last_review = None
            questions = result.get('user_questions') or []
            if not questions:
                show('Review the saved question, then continue with /resume.')
                return result
            for question in questions:
                show('\nAgent: ' + str(question.get('question') or question.get('reason') or question['topic']))
                if question.get('check_sha256'):
                    show('  Actions: /accept <reason>, /repair <instruction>, /reject <reason>, /abort <reason>')
                choices = question.get('choices') or []
                for index, choice in enumerate(choices, 1):
                    show(f'  {index}. {choice}')
                while True:
                    answer = read('Your answer: ').strip()
                    if answer in {'/quit', '/exit'}:
                        raise EOFError
                    if answer:
                        break
                    show('Enter an answer or /quit to resume later.')
                if answer.isdecimal() and 1 <= int(answer) <= len(choices):
                    answer = choices[int(answer) - 1]
                key = (f"{question['topic']}@{question['check_sha256'][:12]}"
                       if question.get('check_sha256') else question['topic'])
                save_answer(path, key, answer)
            show('Answer saved; resuming task.')
            waiting_notice = False
        result = resume(str(path))
    return result


def _show_result(result, show):
    """Print the terminal summary and delivered artifact paths for a task."""
    status = result.get('status', 'unknown')
    show(f'\n{result.get("task_id") or "task"}: {STATUS.get(status, status)}')
    if result.get('message'):
        show(str(result['message']))
    delivery = result.get('delivery') or {}
    for key, label in [('summary', 'Summary'), ('plot', 'Plot'), ('table', 'Table'),
                       ('events', 'LHE'), ('hepmc', 'HepMC2')]:
        if delivery.get(key):
            show(f'{label}: {delivery[key]}')
    if result.get('workspace'):
        show('Workspace: ' + result['workspace'])
