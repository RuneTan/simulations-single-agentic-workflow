"""Relocation, site-toolchain and fresh-checkout examples."""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

from nsbi_agent import backend
from nsbi_agent.workflow import prompts, shower
from nsbi_agent.workflow.state import PROJECT_ROOT


def test_tracked_sources_have_no_user_absolute_paths():
    root = Path(__file__).resolve().parents[1]
    if (root / '.git').exists():
        tracked = subprocess.check_output(['git', 'ls-files', '--cached', '-z', '--',
                                          'src', 'scripts', 'deploy', 'tests'], cwd=root, text=True)
        paths = [root / name for name in tracked.split('\0') if name]
    else:
        excluded = {'.venv', '.tools', '.cache', 'backends', 'models', 'workspace', 'memory',
                    '__pycache__', '.pytest_cache'}
        paths = [path for path in root.iterdir() if path.is_file() and path.name != '.env.local']
        for source in ('src', 'scripts', 'tests', 'deploy', 'docs', 'examples', 'experiments'):
            for directory, dirs, files in os.walk(root / source):
                dirs[:] = [name for name in dirs if name not in excluded
                           or Path(directory, name) == root / 'src/nsbi_agent/models']
                paths.extend(Path(directory) / name for name in files)
    user_path = re.compile(rb'(?<![\w./-])/(?:(?:home|Users)/[\w.-]+|root/)')
    offenders = []
    for path in paths:
        if path.is_file():
            raw = path.read_bytes()
            if path == root / 'AGENTS.md':
                # The portability rule itself illustrates the forbidden pattern with an ellipsis.
                raw = re.sub(rb'\(e\.g\., `/home/[\w.-]+/\.\.\.`\)', b'', raw)
            if user_path.search(raw):
                offenders.append(str(path.relative_to(root)))
    assert not offenders, f'Hardcoded user paths in: {", ".join(offenders)}'


def test_shower_uses_project_backend():
    assert shower.MG5 == PROJECT_ROOT/'backends/madgraph/2.9.27/source'


def test_setup_shell_syntax():
    subprocess.run(['bash', '-n', str(PROJECT_ROOT/'scripts/setup.sh')], check=True)


def test_stage_commands_follow_current_project_root(monkeypatch, tmp_path):
    root = tmp_path/'relocated project'
    monkeypatch.setattr(prompts, 'PROJECT_ROOT', root)
    request = {'simulation': {'process': 'p p > e+ e-'}}
    prepare = prompts.stage_prepare_cards(request, str(root/'workspace/task1'), 1, None)
    analysis = prompts.stage_analysis({'plot_request': 'plot rapidity'}, {}, root/'workspace/task1/analysis')
    assert shlex.quote(str(root/'scripts/mg5.sh')) in prepare
    assert shlex.quote(str(root/'workspace/task1/attempts/001/cards.mg5')) in prepare
    assert shlex.quote(str(root/'workspace/task1/attempts/001/process')) in prepare
    assert shlex.quote(str(root/'scripts/mg5_run.sh')) + ' "$(pwd)" -f' in prepare
    assert shlex.quote(str(root/'src/nsbi_agent/optional/analysis_template.py')) in analysis
    assert shlex.quote(str(root/'.venv/bin/python')) in analysis


def test_compiler_inventory_uses_site_path(monkeypatch, tmp_path):
    compiler = tmp_path/'gfortran'
    compiler.write_text('#!/bin/sh\nprintf "Site Fortran 14.2.0\\n"\n')
    compiler.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path))
    info = backend.software_version('gfortran')
    assert info['version'] == '14.2.0' and info['path'] == str(compiler)


def test_checkout_examples_are_self_contained():
    subprocess.run([sys.executable, '-I', '-B', str(PROJECT_ROOT/'scripts/verify/prepare_examples.py')],
                   check=True, capture_output=True, text=True)
    for command, name in [('check-sample', 'check_sample'), ('validate-cards', 'check_existing_cards'),
                          ('check-experience', 'check_experience')]:
        done = subprocess.run([str(PROJECT_ROOT/'run.sh'), command,
                               str(PROJECT_ROOT/'.cache/examples'/(name+'.json'))],
                              capture_output=True, text=True)
        result = json.loads(done.stdout)
        assert done.returncode == 0, result
        assert result['status'] == 'succeeded'


def test_deployment_requires_an_executable_interface(tmp_path):
    import runpy
    check = runpy.run_path(str(PROJECT_ROOT/'scripts/check_deployment.py'))['check_pythia8']
    config = tmp_path/'bin/pythia8-config'
    config.parent.mkdir()
    config.write_text('#!/bin/sh\necho 8.317\n')
    config.chmod(0o755)
    binary = tmp_path/'MG5aMC_PY8_interface/MG5aMC_PY8_interface'
    binary.parent.mkdir()
    binary.with_name('VERSION').write_text('1.3')
    for mode in (None, 0o644, 0o755):
        if mode is not None:
            binary.touch()
            binary.chmod(mode)
        errors = []
        info = check(tmp_path, True, errors)
        if mode == 0o755:
            assert not errors and info['status'] == 'passed'
        else:
            assert errors and info['missing'] == [str(binary.relative_to(tmp_path))]


def test_batch_wrapper_passes_exact_arguments(tmp_path, monkeypatch):
    monkeypatch.delenv('NSBI_CORES', raising=False)
    monkeypatch.delenv('NSBI_JOB_TIMEOUT', raising=False)
    import shutil
    script = tmp_path/'scripts/run_batch.sh'
    script.parent.mkdir()
    shutil.copy(PROJECT_ROOT/'scripts/run_batch.sh', script)
    python = tmp_path/'.venv/bin/python'
    python.parent.mkdir(parents=True)
    python.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    python.chmod(0o755)
    for args, expected in [
        (['input file'], ['--request-file', 'input file']),
        (['input file', '--no-card-review'], ['--request-file', 'input file', '--no-card-review']),
        (['--no-card-review', 'input file'], ['--request-file', 'input file', '--no-card-review']),
        (['--resume', 'approved task.json'], ['--resume', 'approved task.json']),
    ]:
        actual = subprocess.check_output([script, *args], text=True).splitlines()
        assert actual == ['-I', '-B', 'scripts/run_task.py', *expected, '--cores', '2', '--job-timeout', '10800']


def test_shower_setup_checks_all_cached_sources_before_extraction(tmp_path, monkeypatch):
    import os
    import shutil
    # Isolate the installer entry point. Intercept extraction, downloads and MG5.
    script = tmp_path/'scripts/setup.sh'
    script.parent.mkdir()
    shutil.copy(PROJECT_ROOT/'scripts/setup.sh', script)
    binary = tmp_path/'backends/madgraph/2.9.27/source/bin/mg5_aMC'
    binary.parent.mkdir(parents=True)
    binary.touch(mode=0o755)
    bin_dir = tmp_path/'bin'
    bin_dir.mkdir()
    monkeypatch.setenv('PATH', str(bin_dir) + os.pathsep + os.environ['PATH'])
    script.with_name('backend_env.sh').write_text('mg5_python=mock-python\n')
    for name, body in {
        'sha256sum': 'read -r digest file\necho "$digest ${file##*/}" >> checks\n'
                     'test "${file##*/}" != "$REJECT"',
        'curl': 'exit 90',
        'tar': 'echo tar >> calls',
        'mock-python': 'echo "$@" >> calls\nexit 91',
    }.items():
        path = bin_dir/name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)
    archives = {
        'HEPToolsInstaller_V168.tar.gz': 'f4759cf3deeeb8eb5a95ac6150eb4dd2b8510c106e7ad548844fa0210025365f',
        'pythia8317.tgz': '1ae551d14dac495ddfe6b344792035ebe410fe6c6004d44a335e0ece0e745adf',
        'hepmc2.06.09.tgz': 'e0f8fddd38472c5615210894444686ac5d72df3be682f7d151b562b236d9b422',
        'zlib-1.3.2.tar.gz': 'bb329a0a2cd0274d05519d61c667c062e06990d72e125ee2dfa8de64f0119d16',
        'MG5aMC_PY8_interface_V1.3.tar.gz': '1a7a62e96207701f9a8a44fec01426b7f474b580ba2c4fbb82ecd0d83fcea332',
    }
    cache = tmp_path/'.cache/backend_downloads'
    cache.mkdir(parents=True)
    for name in archives:
        (cache/name).touch()
    calls = tmp_path/'calls'
    for reject in (*archives, ''):
        monkeypatch.setenv('REJECT', reject)
        result = subprocess.run([script, '--pythia8-only'])
        if reject:
            assert result.returncode == 1 and not calls.exists()
        else:
            assert result.returncode == 91
            assert set((tmp_path/'checks').read_text().splitlines()) == {
                f'{digest} {name}' for name, digest in archives.items()}
            extracted, install = calls.read_text().splitlines()
            assert extracted == 'tar'
            for tool, name in zip(('pythia8', 'hepmc', 'zlib', 'mg5amc_py8_interface'), list(archives)[1:]):
                assert f'--{tool}_tarball={cache/name}' in install.split()
        (tmp_path/'checks').unlink()


def test_default_particle_task_runs_without_optional_package(tmp_path, monkeypatch):
    # Use a fresh interpreter so other tests cannot satisfy imports from sys.modules.
    monkeypatch.setenv('NSBI_RUN_ROOT', str(tmp_path))
    (tmp_path / 'memory/entries').mkdir(parents=True)
    program = """
import sys
from pathlib import Path

sys.modules['nsbi_agent.optional'] = None
from nsbi_agent import __main__
from nsbi_agent.interaction import terminal
from nsbi_agent.workflow import runner
from nsbi_agent.workflow.state import TaskStore, sha256_file

store = TaskStore(Path.cwd())
controller = runner.TaskController(store, None, {})
allocated = controller.node_allocate({'user_request': 'generate particle-level events'})
assert allocated['experience']['retrieval']['matched'] == []
lhe = store.workspace / 'events.lhe'
lhe.write_text('<LesHouchesEvents><init>1 1 5 5 0 0 0 0 3 1\\n2.5 0.1 1 10\\n</init></LesHouchesEvents>')
hepmc = store.workspace / 'events.hepmc.gz'
hepmc.touch()
state = {'task_id': 't', 'request': {'simulation': {'stage': 'particle'}},
         'job': {'expected_outputs': [str(lhe)]},
         'shower': {'directory': str(store.workspace), 'hepmc_sha256': sha256_file(hepmc)}}
result = controller.node_analyze_deliver(state)
assert result['stage'] == 'done' and result['delivery']['plot_mode'] == 'hepmc_only'
assert result['delivery']['init_processes'][0]['cross_section_pb'] == 2.5
"""
    subprocess.run([sys.executable, '-I', '-B', '-c', program], cwd=tmp_path, check=True)
