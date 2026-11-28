"""Reviewed offline execution, publication boundaries and the Nikhef release format."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tarfile

import pytest

from nsbi_agent.workflow import card_review, checks, compute_bundle as compute
from nsbi_agent.workflow.graph import TaskController
from nsbi_agent.workflow.state import TaskStore
from nsbi_agent.workflow.state import PROJECT_ROOT as ROOT, sha256_file


def write_json(path, obj):
    path.write_text(json.dumps(obj))


def approve(task, request, paths, job):
    store = TaskStore(task).create()
    task_file = task / 'task.json'
    snapshot = dict(task_id='reviewed-test', request=request, card_version=1, cards=paths,
                    proposed_job=job, task_file=str(task_file), stage='awaiting_user', status='awaiting_user',
                    question_return='card_review')
    snapshot['checks'] = {'cards': checks.run_card_check(store, snapshot, 1)}
    assert snapshot['checks']['cards']['status'] == 'succeeded', snapshot['checks']['cards']
    snapshot['cards_snapshot'] = TaskController(store, None, {})._snapshot_cards(snapshot, 1)
    review = card_review.checklist(store, snapshot, Path(job['cwd']) / 'SubProcesses/dummy_fct.f')
    write_json(task_file, {'task_id': 'reviewed-test', 'workspace': str(task), 'user_decisions': {review['topic']: '/run'}})
    write_json(task / 'state.json', {**snapshot, 'card_review': review})


@pytest.fixture
def reviewed(tmp_path):
    task = tmp_path / 'task'
    cards = task / 'process/Cards'
    cards.mkdir(parents=True)
    request = json.loads((ROOT / 'examples/check_existing_cards.json').read_text())['request']
    request['simulation']['generation']['nevents'] = 2
    paths = {}
    for role in ('process_card', 'run_card', 'param_card'):
        name = compute.CARDS[role]
        source = 'proc_card.mg5' if role == 'process_card' else name
        content = (ROOT / 'tests/fixtures/sm_decay_cards' / source).read_text()
        path = cards / name
        path.write_text(content.replace('{PROJECT_ROOT}', str(ROOT)).replace('29 = nevents', '2 = nevents'))
        paths[role] = str(path)
    script = task / 'launch.sh'
    script.write_text('#!/usr/bin/env bash\nexec bash ' + shlex.quote(str(compute.state.PROJECT_ROOT / 'scripts/mg5_run.sh'))
                      + ' ' + shlex.quote(str(cards.parent)) + ' -f\n')
    approve(task, request, paths, {'script': str(script), 'cwd': str(cards.parent)})
    return task


def run(bundle, output, **kwargs):
    return compute.run_bundle(bundle, output, expected_bundle_sha256=sha256_file(bundle / 'bundle.json'), **kwargs)


@pytest.fixture
def bundle(reviewed, tmp_path):
    return compute.pack_bundle(reviewed, tmp_path / 'bundle')


def test_pack_whitelist_and_metadata(bundle, reviewed):
    manifest = compute.verify_bundle(bundle)
    assert manifest['model']['collection'] == 'tutorial'
    assert manifest['model']['model_id'] == 'SMEFTsim_U35_MwScheme_UFO'
    assert (manifest['seed'], manifest['nevents'], manifest['stage']) == (864209, 2, 'parton')
    assert set(manifest['files_sha256']) == {'cards/' + name for name in
                                             ('proc_card_mg5.dat', 'run_card.dat', 'param_card.dat')} | {'request.json'}
    with pytest.raises(FileExistsError):
        compute.pack_bundle(reviewed, bundle)


@pytest.mark.parametrize('fault', ['approval', 'needs_review', 'request', 'snapshot', 'frozen_bytes', 'binding'])
def test_pack_requires_checked_snapshot(reviewed, tmp_path, fault):
    state_file = reviewed / 'state.json'
    state = json.loads(state_file.read_text())
    if fault == 'approval':
        state['card_approval'] = 'forged'
        write_json(reviewed / 'task.json', {'user_decisions': {}})
    elif fault == 'needs_review':
        state['checks']['cards']['status'] = fault
    elif fault == 'frozen_bytes':
        Path(state['cards_snapshot']['run_card']['path']).write_text('edited after confirmation')
    elif fault == 'binding':
        state['checks']['cards']['sha256'] = '0' * 64
    else:
        del state['request' if fault == 'request' else 'cards_snapshot']
    write_json(state_file, state)
    with pytest.raises(ValueError):
        compute.pack_bundle(reviewed, tmp_path / 'output')
    assert list(tmp_path.iterdir()) == [reviewed]


@pytest.mark.parametrize('fault', ['missing', 'modified', 'extra', 'unlisted', 'escape', 'absolute',
                                   'root_link', 'card_link', 'dir_link', 'dangling', 'parent', 'model',
                                   'seed', 'nevents', 'stage', 'shower', 'schema_version', 'extra_reweight'])
def test_verification_rejects_inconsistent_input_before_scratch(bundle, tmp_path, fault):
    manifest_file = bundle / 'bundle.json'
    manifest = json.loads(manifest_file.read_text())
    card = bundle / 'cards/run_card.dat'
    arg = bundle
    if fault == 'missing':
        card.unlink()
    elif fault == 'modified':
        card.write_bytes(card.read_bytes() + b' ')
    elif fault in ('extra', 'unlisted', 'extra_reweight'):
        name = {'extra': 'cards/dummy_fct.f', 'unlisted': 'launch.sh', 'extra_reweight': 'cards/reweight_card.dat'}[fault]
        (bundle / name).touch()
        if fault != 'unlisted':
            manifest['files_sha256'][name] = sha256_file(bundle / name)
    elif fault in ('escape', 'absolute'):
        manifest['files_sha256']['../file' if fault == 'escape' else str(tmp_path / 'file')] = '0' * 64
    elif fault == 'root_link':
        arg = tmp_path / 'link'
        arg.symlink_to(bundle)
    elif fault == 'parent':
        arg = bundle / '..' / bundle.name
    elif fault in ('card_link', 'dir_link', 'dangling'):
        path = card.parent if fault == 'dir_link' else card
        target = tmp_path / 'external'
        path.rename(target)
        path.symlink_to(target if fault != 'dangling' else tmp_path / 'absent')
    else:
        manifest[fault] = {'model': {}, 'seed': 17, 'nevents': 1, 'stage': 'particle',
                           'shower': {}, 'schema_version': True}[fault]
    write_json(manifest_file, manifest)
    with pytest.raises(ValueError):
        compute.run_bundle(arg, tmp_path / 'output', expected_bundle_sha256=sha256_file(manifest_file), scratch=tmp_path / 'scratch')
    assert not (tmp_path / 'scratch').exists() and not (tmp_path / 'output').exists()


@pytest.mark.parametrize('role', ['request', 'process_card', 'run_card', 'param_card'])
def test_pack_requires_independent_bindings(reviewed, tmp_path, role):
    task = json.loads((reviewed / 'state.json').read_text())
    record = task['checks']['cards']
    path = Path(record['path'])
    evidence = json.loads(path.read_text())
    if role == 'request':
        del evidence['bindings']['request_sha256']
    else:
        del evidence['bindings']['artifact_sha256'][role]
    write_json(path, evidence)
    record['sha256'] = sha256_file(path)
    write_json(reviewed / 'state.json', task)
    with pytest.raises(ValueError):
        compute.pack_bundle(reviewed, tmp_path / 'bundle')


@pytest.mark.parametrize('extra', ['! echo unexpected', 'launch', 'set gauge axial', 'output x\nlaunch',
                                  'output x; quit', 'import model sm'])
def test_replay_never_exports_unapproved_commands(bundle, tmp_path, extra, monkeypatch):
    card = bundle / 'cards/proc_card_mg5.dat'
    card.write_text(card.read_text() + extra + '\n')
    manifest = json.loads((bundle / 'bundle.json').read_text())
    manifest['files_sha256']['cards/proc_card_mg5.dat'] = sha256_file(card)
    write_json(bundle / 'bundle.json', manifest)
    monkeypatch.setattr(compute.card_preparation, 'export_process', lambda *a: pytest.fail('export started'))
    with pytest.raises(ValueError):
        run(bundle, tmp_path / 'output', scratch=tmp_path / 'scratch')
    assert not list((tmp_path / 'scratch').iterdir())


@pytest.fixture
def backend(tmp_path, monkeypatch):
    # Substitute only the two backend commands. The three checkers use real cards and LHE bytes.
    release = tmp_path / 'release'
    (release / 'scripts').mkdir(parents=True)
    monkeypatch.setattr(compute.state, 'PROJECT_ROOT', release)

    def export(model, commands, work, directory):
        assert model['collection'] == 'tutorial' and model['restriction'] == 'SMlimit_massless'
        assert commands == ['generate h > e- ve~ mu+ vm QCD<=0 QED<=4 SMHLOOP=0 NP=0 NPprop=0']
        cards = work / directory / 'Cards'
        cards.mkdir(parents=True)
        (cards / 'me5_configuration.txt').write_text('nb_core = 77\nrun_mode = 1\nkeep = yes\n')
        source = ROOT / 'tests/fixtures/sm_decay_cards/proc_card.mg5'
        (cards / 'proc_card_mg5.dat').write_text(source.read_text().replace('{PROJECT_ROOT}', str(ROOT)))
        binary = cards.parent / 'bin/generate_events'
        binary.parent.mkdir()
        binary.write_text('print(open("Cards/me5_configuration.txt").read())')
        (work / 'confirmed-export.log').write_text('export complete\n')
    monkeypatch.setattr(compute.card_preparation, 'export_process', export)
    script = release / 'scripts/mg5_run.sh'
    script.write_text('set -eu\ntest "$2" = -f\ncd "$1"\n'
                      f'bash {shlex.quote(str(ROOT / "scripts/mg5_run.sh"))} "$1" -f\n'
                      'mkdir -p Events/run_01\n'
                      '{ echo "<mg5proccard>"; cat Cards/proc_card_mg5.dat; echo "</mg5proccard>"; '
                      'echo "<mgruncard>"; cat Cards/run_card.dat; echo "</mgruncard>"; '
                      'echo "<slha>"; cat Cards/param_card.dat; echo "</slha>"; } > Events/run_01/run_01_tag_1_banner.txt\n'
                      f'gzip -c {shlex.quote(str(ROOT / "examples/data/two_events.lhe"))} '
                      '> Events/run_01/unweighted_events.lhe.gz\n')
    return script


@pytest.mark.parametrize('cores,stage', [(1, 'parton'), (4, 'particle')])
def test_compute_publishes_checked_receipt(backend, reviewed, tmp_path, monkeypatch, cores, stage):
    if stage == 'particle':
        path = reviewed / 'state.json'
        state = json.loads(path.read_text())
        state['request']['simulation'].update(stage=stage, shower={'seed': 1971, 'decays': ['23:mayDecay = on']})
        approve(reviewed, state['request'], state['cards'], state['proposed_job'])

        def shower(case, commands, lhe, directory, nevents, seed):
            assert (case, commands, nevents, seed) == ('reviewed-test', ['23:mayDecay = on'], 2, 1971)
            assert lhe.is_file()
            directory.mkdir()
            for name in ('events.hepmc.gz', 'run.json', 'shower.log', 'shower.cmd'):
                (directory / name).write_text(name)
        monkeypatch.setattr(compute.shower, 'run', shower)
    bundle = compute.pack_bundle(reviewed, tmp_path / 'bundle')
    scratch = tmp_path / 'scratch'
    monkeypatch.setenv('NSBI_SCRATCH_ROOT', str(scratch))
    output = tmp_path / 'persistent/result'
    receipt = run(bundle, output, cores=cores)
    assert receipt == json.loads((output / 'receipt.json').read_text())
    assert receipt['checks_status'] == dict.fromkeys(('spec', 'cards', 'cards_run_record', 'sample'), 'succeeded')
    assert (receipt['stage'], receipt['cores'], receipt['events']) == (stage, cores, 2)
    assert receipt['bundle_sha256'] == sha256_file(bundle / 'bundle.json')
    assert receipt['files_sha256'] == {p.relative_to(output).as_posix(): sha256_file(p)
                                       for p in output.rglob('*') if p.is_file() and p.name != 'receipt.json'}
    config = (output / 'logs/generate.log').read_text().splitlines()
    assert [x for x in config if x.startswith('nb_core')] == [f'nb_core = {cores}']
    assert [x for x in config if x.startswith('run_mode')] == [f'run_mode = {0 if cores == 1 else 2}']
    assert (output / 'shower/events.hepmc.gz').is_file() == (stage == 'particle')
    assert (output / 'run_01_tag_1_banner.txt').is_file()
    assert not list(scratch.iterdir())
    with pytest.raises(FileExistsError):
        compute.run_bundle(tmp_path / 'absent', output, expected_bundle_sha256='0' * 64)


@pytest.mark.parametrize('fault', ['spec', 'cards', 'sample', 'copy', 'scratch'])
def test_failed_run_never_publishes(backend, reviewed, tmp_path, fault, monkeypatch):
    bundle = compute.pack_bundle(reviewed, tmp_path / 'bundle')
    manifest = json.loads((bundle / 'bundle.json').read_text())
    if fault == 'spec':
        path = bundle / 'request.json'
        request = json.loads(path.read_text())
        request['simulation']['generation']['nevents'] = -1
        write_json(path, request)
        manifest['nevents'] = -1
    if fault == 'cards':
        path = bundle / 'cards/run_card.dat'
        path.write_text(path.read_text().replace('2 = nevents', '3 = nevents'))
    if fault in {'cards', 'spec'}:
        manifest['files_sha256'][path.relative_to(bundle).as_posix()] = sha256_file(path)
        write_json(bundle / 'bundle.json', manifest)
    if fault in {'cards', 'spec', 'scratch'}:
        backend.write_text('echo generation-started > "$0.called"\nexit 91\n')
    if fault == 'sample':
        with backend.open('a') as stream:
            stream.write('echo invalid > Events/run_01/unweighted_events.lhe.gz\n')
    if fault == 'copy':
        original = shutil.copyfile
        def corrupt(src, dst):
            original(src, dst)
            if any(p.name.startswith('.staging-') for p in Path(dst).parents):
                Path(dst).write_bytes(b'corrupted')
        monkeypatch.setattr(compute.shutil, 'copyfile', corrupt)
    scratch = tmp_path / ('scratch space' if fault == 'scratch' else 'scratch')
    with pytest.raises(ValueError, match={'copy': 'Copy verification', 'scratch': 'Scratch'}.get(fault, fault)):
        run(bundle, tmp_path / 'output', scratch=scratch)
    assert not list(tmp_path.glob('.staging-*'))
    assert not (tmp_path / 'output').exists() and not list(scratch.glob('*'))
    assert not backend.with_suffix('.sh.called').exists()


def test_native_boson_cut_is_rebuilt_on_relocation(tmp_path):
    model = {'model_id': 'SMEFTsim_U35_MwScheme_UFO', 'restriction': 'full'}
    request = {'simulation': {
        'model': model, 'process': 'u u~ > z a', 'stage': 'parton',
        'generation': {'seed': 42, 'nevents': 20, 'beam_types': [1, 1], 'beam_energies_GeV': [6500, 6500],
                       'pdf': {'label': 'nn23lo1', 'set_id': 230000},
                       'cuts': [{'observable': 'boson_pt', 'particle': 'z', 'minimum': 60, 'unit': 'GeV'}]},
        'eft': {'contribution': 'sm', 'coefficients': {}, 'coefficient_policy': 'zero_then_set',
                'width_policy': 'fixed_ufo_defaults', 'cutoff_GeV': 1000,
                'sm_higgs_loop_vertices': 'excluded', 'propagator_corrections': 'excluded'}}}
    prepared = compute.card_preparation.prepare_confirmed(request, tmp_path / 'approved')
    paths = prepared['artifacts']
    checked = compute.validate_cards(compute.CardValidationRequest(request=request, artifacts=paths))
    approve(tmp_path, request, paths, prepared['proposed_job'])
    bundle = compute.pack_bundle(tmp_path, tmp_path / 'bundle')
    manifest = compute.verify_bundle(bundle)
    hook = Path(prepared['proposed_job']['cwd']) / 'SubProcesses/dummy_fct.f'
    assert manifest['hook_sha256'] == sha256_file(hook)
    with hook.open('a') as stream:
        stream.write('! changed after verification\n')
    with pytest.raises(ValueError, match='dummy_fct.f'):
        compute.pack_bundle(tmp_path, tmp_path / 'modified')
    shutil.rmtree(tmp_path / 'approved')
    output = tmp_path / 'result'
    receipt = run(bundle, output, cores=1, scratch=tmp_path / 'scratch')
    assert receipt['events'] == 20
    write_json(bundle / 'bundle.json', {**manifest, 'hook_sha256': '0' * 64})
    with pytest.raises(ValueError, match='hook_sha256'):
        run(bundle, tmp_path / 'bad-result', cores=1, scratch=tmp_path / 'scratch')
    assert not (tmp_path / 'bad-result').exists()
    check = json.loads((output / 'checks/cards.json').read_text())
    approved_hook = next(a['sha256'] for a in checked.artifacts if a['role'] == 'dummy_cuts')
    assert next(a['sha256'] for a in check['artifacts'] if a['role'] == 'dummy_cuts') == approved_hook
    assert not list(bundle.rglob('*.f')) and not list((tmp_path / 'scratch').iterdir())


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / 'repo'
    scripts = root / 'scripts'
    (scripts / 'setup').mkdir(parents=True)
    for name in ('export_release.py', 'backend-requirements.txt', 'setup/backend_source.json', 'setup/official_model_sources.json'):
        shutil.copyfile(ROOT / 'scripts' / name, scripts / name)
    (scripts / 'setup.sh').write_text('archive_sha256=' + hashlib.sha256(b'pinned').hexdigest() + '\n')
    model_package = root / 'src/nsbi_agent/models'
    model_package.mkdir(parents=True)
    (model_package / 'selection.py').touch()
    (root / 'uv.lock').write_text('lock\n')
    (root / 'alias').symlink_to('uv.lock')
    (root / '.gitignore').write_text('.cache\n.venv\n.env.local\n')
    for args in (['init', '-q'], ['add', '.'], ['-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.com',
                                                'commit', '-qm', 'fixture']):
        subprocess.run(['git', *args], cwd=root, check=True)
    return root


def export(repo, output, *flags):
    return subprocess.run([sys.executable, '-I', '-B', str(repo / 'scripts/export_release.py'),
                           '--output', str(output), '--version', 'test', *flags], capture_output=True, text=True)


@pytest.mark.parametrize('dirty', [False, True])
def test_release_reproduces_git_inventory(repo, tmp_path, dirty):
    out = tmp_path / 'dist'
    for name in ('.env.local', '.venv/not-source', '.cache/downloads/uv.tar.gz', '.cache/downloads/other.tar.gz'):
        target = repo / name
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(b'pinned' if name.endswith('uv.tar.gz') else b'ignored')
    if dirty:
        (repo / 'uv.lock').write_text('modified')
        (repo / 'added').touch()
        (repo / 'private').mkdir()
        (repo / 'private/key').touch()
        (repo / 'credentials.json').touch()
        assert export(repo, out).returncode and not out.exists()
    result = export(repo, out, '--with-cache-bundle', *(['--allow-dirty'] if dirty else []))
    assert result.returncode == 0, result.stderr
    manifest = json.loads((out / 'release-manifest.json').read_text())
    assert manifest['dirty'] is dirty and manifest['version'] == 'test'
    assert manifest['git_commit'] == subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip()
    assert manifest['uv_lock_sha256'] == sha256_file(repo / 'uv.lock')
    assert manifest['setup_sh_sha256'] == sha256_file(repo / 'scripts/setup.sh')
    assert manifest['backend_requirements_sha256'] == sha256_file(repo / 'scripts/backend-requirements.txt')
    for item in manifest['archives']:
        archive = out / item['filename']
        assert item['size_bytes'] == archive.stat().st_size and item['sha256'] == sha256_file(archive)
    with tarfile.open(out / 'nsbi-workflow-test.tar.gz') as archive:
        names = {Path(entry.name).relative_to('nsbi-workflow-test').as_posix()
                 for entry in archive if not entry.isdir()}
        assert len(names) == manifest['source_file_count']
        scripts = {p.relative_to(repo).as_posix() for p in (repo / 'scripts').rglob('*') if p.is_file()}
        assert names == {'.gitignore', 'alias', 'uv.lock', 'src/nsbi_agent/models/selection.py', *scripts}
        assert archive.extractfile('nsbi-workflow-test/uv.lock').read() == (repo / 'uv.lock').read_bytes()
        assert archive.getmember('nsbi-workflow-test/alias').linkname == 'uv.lock'
    with tarfile.open(out / 'nsbi-workflow-test-offline-cache.tar.gz') as archive:
        assert archive.getnames() == ['downloads/uv.tar.gz']
    subprocess.run(['sha256sum', '--check', 'SHA256SUMS'], cwd=out, check=True)


@pytest.mark.parametrize('fault', ['cache_hash', 'cache_symlink', 'absolute_link', 'traversing_link',
                                   'reentry_link', 'tracked_secret', 'version'])
def test_release_rejects_unsafe_inputs(repo, tmp_path, fault):
    flags = ['--allow-dirty']
    if fault.startswith('cache'):
        path = repo / '.cache/downloads/uv.tar.gz'
        path.parent.mkdir(parents=True)
        if fault == 'cache_symlink':
            path.symlink_to(repo / 'uv.lock')
        else:
            path.write_text('corrupted')
        flags.append('--with-cache-bundle')
    elif fault.endswith('_link'):
        (tmp_path / 'external').touch()
        target = {'traversing_link': '../external', 'reentry_link': '../repo/uv.lock', 'absolute_link': repo / 'uv.lock'}
        (repo / 'link').symlink_to(target[fault])
        subprocess.run(['git', 'add', 'link'], cwd=repo, check=True)
    elif fault == 'tracked_secret':
        (repo / '.env.local').touch()
        subprocess.run(['git', 'add', '-f', '.env.local'], cwd=repo, check=True)
    else:
        flags += ['--version', '../escape']
    out = tmp_path / 'out'
    assert export(repo, out, *flags).returncode != 0
    assert not list(out.glob('*'))


def test_compute_batch_isolates_worker_and_preserves_argument_boundaries(tmp_path):
    project = tmp_path / 'release'
    script = project / 'scripts/run_compute_batch.sh'
    script.parent.mkdir(parents=True)
    shutil.copy(ROOT / 'scripts/run_compute_batch.sh', script)
    python = project / '.venv/bin/python'
    python.parent.mkdir(parents=True)
    python.write_text('#!/bin/sh\ntest -z "${PYTHONHOME-}${PYTHONPATH-}${VIRTUAL_ENV-}" || exit 91\n'
                      'printf "%s\\n" "$XDG_CACHE_HOME" "$@"\n')
    python.chmod(0o755)
    env = {'PATH': os.environ['PATH'], 'TMPDIR': str(tmp_path), 'NSBI_CORES': '4',
           'PYTHONHOME': 'bad', 'PYTHONPATH': 'bad', 'VIRTUAL_ENV': 'bad', 'NSBI_RUN_ROOT': str(project)}
    args = ['bundle space', 'out space']
    assert subprocess.run([script, *args], env=env).returncode != 0
    pinned = subprocess.check_output([script, *args, 'b' * 64], env=env, text=True).splitlines()
    assert pinned[-2:] == ['--expected-bundle-sha256', 'b' * 64]
    env['NSBI_BUNDLE_SHA256'] = 'a' * 64
    for extra, cache in [({}, tmp_path / '.cache'), ({'NSBI_RUN_ROOT': str(tmp_path / 'run')}, tmp_path / 'run/.cache'),
                         ({'NSBI_CACHE_DIR': 'site-cache'}, 'site-cache'),
                         ({'NSBI_CACHE_DIR': 'site-cache', 'XDG_CACHE_HOME': 'explicit'}, 'explicit')]:
        actual = subprocess.check_output([script, *args], text=True, env={**env, **extra}).splitlines()
        assert actual == [str(cache), '-I', '-B', str(script.with_name('run_reviewed_compute.py')),
                          'run', '--bundle', args[0], '--output', args[1], '--cores', '4', '--expected-bundle-sha256', 'a' * 64]


@pytest.mark.parametrize('name', ['madspin_card.dat', 'shower_card.dat', 'pythia8_card.dat', 'pythia_card.dat',
                                  'pgs_card.dat', 'delphes_card.dat', 'madanalysis5_parton_card.dat',
                                  'madanalysis5_hadron_card.dat', 'reweight_card.dat', 'plot_card.dat',
                                  'delphes_trigger.dat', 'dummy_fct.f'])
def test_pack_rejects_approved_but_unreplayable_inputs(reviewed, tmp_path, name):
    task = json.loads((reviewed / 'state.json').read_text())
    cwd = Path(task['proposed_job']['cwd'])
    extra = cwd / ('SubProcesses' if name.endswith('.f') else 'Cards') / name
    extra.parent.mkdir(exist_ok=True)
    extra.write_text('approved custom input')
    approve(reviewed, task['request'], task['cards'], task['proposed_job'])
    with pytest.raises(ValueError, match=name):
        compute.pack_bundle(reviewed, tmp_path / 'packed')


@pytest.mark.parametrize('change', ['none', 'script', 'request', 'event_token', 'revoked', 'frozen'])
def test_pack_after_normal_resume_checks_durable_event(reviewed, tmp_path, monkeypatch, change):
    from nsbi_agent.workflow import runner
    store = TaskStore(reviewed)
    initial = store.load_state()
    task = json.loads(Path(initial['task_file']).read_text())
    task.update(task_file=initial['task_file'], runtime={}, fixtures=[], experience={})
    controller = TaskController(store, None, task)
    monkeypatch.setattr(controller.jobs, 'start', lambda **kwargs: {'job_id': 'generation'})
    def launch(_, store, state):
        store.save_state({**state, **controller.node_launch(state)})
    monkeypatch.setattr(runner, '_execute', launch)
    runner._resume_locked(task, store)
    launched = store.load_state()
    assert launched['job_launches'] == 1 and launched['card_approval'] is None
    Path(launched['cards']['run_card']).write_text('MG5 rewrote the live run card')
    if change == 'script':
        Path(launched['proposed_job']['script']).write_text('different command')
    elif change == 'request':
        launched['clarifications'] = [{'answer': 'different request'}]
        store.save_state(launched)
    elif change == 'event_token':
        store.events_path.write_text(json.dumps({'kind': 'user_card_review', 'action': '/run', 'token': 'wrong'}))
    elif change == 'revoked':
        store.event('user_card_review', action='/recard', token=initial['card_review']['token'])
    elif change == 'frozen':
        Path(launched['cards_snapshot']['run_card']['path']).write_text('changed frozen card')
    out = tmp_path / 'packed'
    if change == 'none':
        assert compute.verify_bundle(compute.pack_bundle(reviewed, out))['card_approval'] == initial['card_review']['token']
    else:
        with pytest.raises(ValueError):
            compute.pack_bundle(reviewed, out)
        assert not out.exists()


@pytest.mark.parametrize('change', ['missing', 'duplicate', 'seed', 'process', 'param', 'cuts', 'live_and_banner'])
def test_banner_must_match_prelaunch_cards(bundle, tmp_path, backend, change):
    banner = 'Events/run_01/run_01_tag_1_banner.txt'
    commands = {'missing': f'rm {banner}', 'duplicate': f'cp {banner} Events/run_01/extra_banner.txt',
                'seed': f'sed -i s/864209/864210/g {banner}',
                'process': f"sed -i 's/QED<=4/QED<=3/g' {banner}",
                'param': f"sed -i '/<slha>/a BLOCK EXTRA\\n  1 123' {banner}",
                'cuts': f"sed -i '/<mgruncard>/a 5 = newcut' {banner}",
                'live_and_banner': f'sed -i s/864209/864210/g Cards/run_card.dat {banner}'}
    with backend.open('a') as stream:
        stream.write(commands[change] + '\n')
    with pytest.raises(ValueError, match='banner|cards_run_record'):
        run(bundle, tmp_path / 'result')
    assert not (tmp_path / 'result').exists()


def test_submit_digest_rejects_internally_consistent_replacement(bundle, tmp_path):
    digest = sha256_file(bundle / 'bundle.json')
    manifest = compute.verify_bundle(bundle)
    manifest['task_id'] = 'other-approved-task'
    write_json(bundle / 'bundle.json', manifest)
    assert compute.verify_bundle(bundle)['task_id'] == 'other-approved-task'
    scratch = tmp_path / 'scratch'
    with pytest.raises(ValueError, match='SHA-256'):
        compute.run_bundle(bundle, tmp_path / 'result', scratch=scratch, expected_bundle_sha256=digest)
    assert not scratch.exists()


@pytest.mark.parametrize('marker', ['bundle.json', 'receipt.json', 'state.json', 'events.lhe.gz', 'events.hepmc'])
def test_dirty_release_excludes_compute_products(repo, tmp_path, marker):
    path = repo / 'nested' / 'result' / marker
    path.parent.mkdir(parents=True)
    path.write_text('private')
    out = tmp_path / 'dist'
    assert export(repo, out, '--allow-dirty').returncode == 0
    with tarfile.open(out / 'nsbi-workflow-test.tar.gz') as archive:
        assert not any('/nested/' in name for name in archive.getnames())
    sibling = path.parent / 'cards' / 'run_card.dat'
    sibling.parent.mkdir()
    sibling.touch()
    subprocess.run(['git', 'add', str(sibling)], cwd=repo, check=True)
    assert export(repo, tmp_path / 'mixed', '--allow-dirty').returncode
    subprocess.run(['git', 'add', 'nested'], cwd=repo, check=True)
    rejected = export(repo, tmp_path / 'tracked', '--allow-dirty')
    assert rejected.returncode and marker in rejected.stderr


def test_unpacked_release_scans_source_without_git(repo, tmp_path):
    tests = repo / 'tests'
    tests.mkdir()
    shutil.copyfile(ROOT / 'tests/test_portability.py', tests / 'test_portability.py')
    subprocess.run(['git', 'add', 'tests'], cwd=repo, check=True)
    out = tmp_path / 'dist'
    result = export(repo, out, '--allow-dirty')
    assert result.returncode == 0, result.stderr
    unpacked = tmp_path / 'unpacked'
    with tarfile.open(out / 'nsbi-workflow-test.tar.gz') as archive:
        archive.extractall(unpacked, filter='data')
    release = unpacked / 'nsbi-workflow-test'
    assert not (release / '.git').exists()
    args = [sys.executable, '-I', '-B', '-m', 'pytest', '-q',
            'tests/test_portability.py::test_tracked_sources_have_no_user_absolute_paths']
    subprocess.run(args, cwd=release, check=True)
    bad = release / 'docs/example.py'
    bad.parent.mkdir()
    bad.write_text('path = "' + '/ho' + 'me/operator/private"')
    rejected = subprocess.run(args, cwd=release, capture_output=True, text=True)
    assert rejected.returncode == 1 and 'docs/example.py' in rejected.stdout


def test_pack_cli_prints_digest_for_batch_submission(reviewed, tmp_path):
    bundle = tmp_path / 'bundle'
    pack = subprocess.run([sys.executable, '-I', '-B', str(ROOT / 'scripts/run_reviewed_compute.py'), 'pack',
                           '--task-dir', reviewed, '--output', bundle], check=True, capture_output=True, text=True)
    assert 'bundle_sha256=' + sha256_file(bundle / 'bundle.json') in pack.stdout.splitlines()
    submit = (ROOT / 'deploy/nikhef/compute.sub').read_text().splitlines()
    args = next(line for line in submit if line.startswith('arguments ='))
    assert args.endswith("'$(bundle_dir)' '$(output_dir)' '$(bundle_sha256)'\"")


def test_reweight_card_must_match_request(reviewed, tmp_path):
    # Exercise the transfer contract with a retained success, independently of the
    # current checker's needs_review policy for reweight execution.
    task = json.loads((reviewed / 'state.json').read_text())
    task['request']['simulation']['reweighting'] = [{'weight_id': 'c1'}]
    path = Path(task['proposed_job']['cwd']) / 'Cards/reweight_card.dat'
    path.write_text('launch --rwgt_name=c1\n')
    task['cards']['reweight_card'] = str(path)
    store = TaskStore(reviewed)
    task['cards_snapshot'] = TaskController(store, None, {})._snapshot_cards(task, 1)
    review = card_review.checklist(store, task, path.parent.parent / 'SubProcesses/dummy_fct.f')
    task['card_review'] = review
    write_json(Path(task['task_file']), {'user_decisions': {review['topic']: '/run'}})
    record = task['checks']['cards']
    evidence = json.loads(Path(record['path']).read_text())
    evidence['bindings']['request_sha256'] = compute.state.json_fingerprint(task['request'])
    evidence['bindings']['artifact_sha256']['reweight_card'] = sha256_file(path)
    evidence['artifacts'].append({'role': 'reweight_card', 'path': str(path), 'sha256': sha256_file(path)})
    write_json(Path(record['path']), evidence)
    record['sha256'] = sha256_file(record['path'])
    write_json(reviewed / 'state.json', task)
    bundle = compute.pack_bundle(reviewed, tmp_path / 'with-weights')
    assert compute.verify_bundle(bundle)['files_sha256']['cards/reweight_card.dat'] == sha256_file(path)
    del task['cards_snapshot']['reweight_card']
    write_json(reviewed / 'state.json', task)
    with pytest.raises(ValueError, match='reweight_card'):
        compute.pack_bundle(reviewed, tmp_path / 'missing')


def test_pack_accepts_stock_dummy_hook_and_rejects_noncanonical_script(reviewed, tmp_path):
    task = json.loads((reviewed / 'state.json').read_text())
    cwd = Path(task['proposed_job']['cwd'])
    stock_template = ROOT / 'backends/madgraph/2.9.27/source/Template/LO/SubProcesses/dummy_fct.f'
    hook = cwd / 'SubProcesses/dummy_fct.f'
    hook.parent.mkdir(exist_ok=True)
    shutil.copyfile(stock_template, hook)
    approve(reviewed, task['request'], task['cards'], task['proposed_job'])
    packed = compute.pack_bundle(reviewed, tmp_path / 'with-stock-hook')
    manifest = compute.verify_bundle(packed)
    assert manifest['stock_hook_sha256'] == sha256_file(stock_template)
    assert 'hook_sha256' not in manifest

    bad_script = Path(task['proposed_job']['script'])
    bad_script.write_text('exit 0\n')
    approve(reviewed, task['request'], task['cards'], task['proposed_job'])
    with pytest.raises(ValueError, match='non-canonical launch script'):
        compute.pack_bundle(reviewed, tmp_path / 'bad-script')
