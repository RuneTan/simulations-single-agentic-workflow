"""The user approves a concrete set of live cards before event generation."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

import pytest

from nsbi_agent.interaction.tasks import save_answer
from nsbi_agent.interaction.terminal import _continue_task
from nsbi_agent.workflow import runner
from nsbi_agent.workflow.card_preparation import UnsupportedCards, export_process
from nsbi_agent.workflow.graph import TaskController
from nsbi_agent.workflow.jobs import JobManager
from nsbi_agent.workflow.state import TaskStore
from nsbi_agent.workflow.tools import ToolBox, ToolError


def pending(tmp_path, monkeypatch, gates):
    monkeypatch.setattr(runner, 'PROJECT_ROOT', tmp_path)
    workspace = tmp_path / 'workspace' / 'trial'
    store = TaskStore(workspace).create()
    task_file = workspace / 'trial.json'
    task_file.write_text(json.dumps({'workspace': str(workspace), 'task_id': 'trial',
                                    'user_request': 'Gluon fusion in proton collisions.',
                                    'runtime': {'gates_enabled': gates}}))
    task = runner.load_task_file(task_file)
    cards = workspace / 'process' / 'Cards'
    cards.mkdir(parents=True)
    process = cards / 'proc_card_mg5.dat'
    process.write_text('import model sm\ndefine p = g u u~\ngenerate p p > z b b~, z > mu+ mu-\n')
    run = cards / 'run_card.dat'
    run.write_text('1 = lpp1\n1 = lpp2\n30 = ptj\n0 = ptb\n')
    param = cards / 'param_card.dat'
    param.write_text('Block mass\n 5 4.18 # MB\n')
    script = workspace / 'launch.sh'
    script.write_text('exit 0\n')
    state = {**runner.initial_state(task), 'stage': 'launch', 'card_version': 1,
             'request': {'simulation': {'process': 'p p > z b b~'}},
             'cards': {'process_card': str(process), 'run_card': str(run), 'param_card': str(param)},
             'proposed_job': {'script': str(script), 'cwd': str(cards.parent)}}
    store.save_state(state)
    return store, task_file, run


@pytest.mark.parametrize('gates', [False, True])
def test_public_resume_checks_bytes_then_starts_once(tmp_path, monkeypatch, gates):
    store, path, run = pending(tmp_path, monkeypatch, gates)
    calls = []
    def start(self, **kwargs):
        calls.append(kwargs)
        return {'job_id': 'released', 'status': 'running'}
    monkeypatch.setattr(JobManager, 'start', start)
    monkeypatch.setattr(TaskController, 'node_await_job', lambda self, state: {'stage':'wait', 'status':'waiting_job'})
    def resume():
        return runner.run_resume(str(path))
    first = resume()['card_review']
    assert 'Gluon fusion' in first['preview'] and 'Actual hard-scattering initial state: p p' in first['preview']
    assert 'define p = g u u~' in first['preview'] and 'lpp1=1' in first['preview']
    assert 'MB=4.18' in first['preview'] and '# MB' in Path(first['path']).read_text()
    save_answer(path, first['topic'], 'yes')
    assert resume()['exit_code'] == 5
    save_answer(path, first['topic'], '/run')
    run.write_text(run.read_text().replace('30 = ptj','40 = ptj'))
    second = resume()['card_review']
    assert second['token'] != first['token'] and 'ptj=40' in second['preview']
    assert calls == []
    save_answer(path, second['topic'], '/run')
    with ThreadPoolExecutor(max_workers=2) as workers:
        simultaneous = list(workers.map(lambda _: resume()['job_launches'], range(2)))
    assert simultaneous == [1, 1] and len(calls) == 1


@pytest.mark.parametrize(('command', 'stage'), [('/revise use two gluons', 'plan_resolve'),
                                               ('/recard preserve the decay', 'prepare_cards')])
def test_return_with_feedback_without_launch(tmp_path, monkeypatch, command, stage):
    store, path, _ = pending(tmp_path, monkeypatch, False)
    first = runner.run_resume(str(path))
    steps = iter(['yes', command])
    def stop(_, store, state):
        assert state['stage'] == stage
        assert state['human_interventions'] == 1 and state['job_launches'] == 0
        if stage == 'plan_resolve':
            assert state['clarifications'][-1]['answer'] == 'use two gluons'
            assert not state.get('parameter_confirmation')
        else:
            assert 'preserve the decay' in str(state['repair_feedback'])
        return {'exit_code': 0}
    monkeypatch.setattr(runner, '_execute', stop)
    _continue_task(path, first, lambda _: next(steps), lambda _: None, runner.run_resume, None)


def test_early_generation_is_unavailable_and_export_is_data_only(tmp_path, monkeypatch):
    store, path, _ = pending(tmp_path, monkeypatch, False)
    task = runner.load_task_file(path)
    seen = []
    def stage(store, client, stage, prompt, toolbox, **opts):
        seen.append(opts['allowed_tools'])
        raise RuntimeError('inspect')
    monkeypatch.setattr('nsbi_agent.workflow.graph.run_stage', stage)
    controller = TaskController(store, None, task)
    for name in ('plan_resolve','prepare_cards','dispositions'):
        with pytest.raises(RuntimeError, match='inspect'):
            controller._run_agent_stage(store.load_state(), name, 'test')
        assert not {'start_job','run_command'} & seen[-1]
    for command in ('launch', 'generate g g > t t~\nlaunch', 'generate g g > t t~; launch'):
        with pytest.raises(UnsupportedCards):
            export_process({}, [command], tmp_path, 'process')
    box = ToolBox(store, controller.jobs)
    box.export_context = ({}, tmp_path)
    with pytest.raises(ToolError):
        box.tool_write_file({'path': str(path), 'content': 'invalid'})
