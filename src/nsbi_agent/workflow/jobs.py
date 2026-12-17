"""Background calculation jobs that outlive one foreground graph step.

A job is a shell script plus a log, a pid and an exit-code file under
``workspace/jobs/<job_id>/``.  The script is started in its own session, so it
keeps running after the foreground ``run.sh task`` process exits; ``resume``
queries the recorded job instead of launching another one (the execution section in REVIEW).
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shlex
import signal
import socket
import subprocess
import time
from pathlib import Path

from nsbi_agent.workflow.state import PROJECT_ROOT, TaskStore, task_path_allowed, utc_now
from nsbi_agent.physics.readers import parse_lha, read_run_card
from nsbi_agent.checkers.gate3_card_rules import process_records


def cold_launch_signature(cwd, script, cards, timeout):
    """Identify a fresh standard generate_events launch; custom scripts and resumable grids defer."""
    wrapper = str(PROJECT_ROOT / 'scripts/mg5_run.sh')
    try:
        lines = [line.strip() for line in script.read_text().splitlines()
                 if line.strip() and not line.lstrip().startswith('#')]
        command = ' '.join(lines).replace(' && ', ' ').replace('"$(pwd)"', '"$PWD"')
        tokens = shlex.split(command)
        if tokens[:2] == ['cd', str(cwd)]:
            tokens = tokens[2:]
        if tokens[:1] == ['exec']:
            tokens = tokens[1:]
        if (tokens[:2] != ['bash', wrapper] or len(tokens) != 4 or tokens[3] != '-f'
                or tokens[2] not in ('$PWD', '$(pwd)', str(cwd))):
            return None
        if any((cwd/'Events').glob('run_*')) or any((cwd/'SubProcesses').glob('P*/G*/results.dat')):
            return None
        imports, processes, aliases, options = process_records(Path(cards['process_card']).read_text())
        param = sorted((block, coord, value) for (block, coord), value
                       in parse_lha(Path(cards['param_card']).read_text()).items())
        run = read_run_card(Path(cards['run_card']).read_text())
        files = {}
        for pattern in ('Cards/me5_configuration.txt', 'Source/make_opts', 'SubProcesses/dummy_fct.f',
                        'SubProcesses/P*/matrix*.f', 'SubProcesses/P*/leshouche.inc'):
            for path in sorted(cwd.glob(pattern)):
                content = path.read_bytes().replace(str(cwd).encode(), b'<process-directory>')
                files[str(path.relative_to(cwd))] = hashlib.sha256(content).hexdigest()
        if not files or not processes:
            return None
        content = json.dumps([timeout, imports, processes, aliases, options, param, run, files], sort_keys=True)
        return hashlib.sha256(content.encode()).hexdigest()
    except (KeyError, OSError, TypeError, ValueError):
        return None


class JobManager:
    """Start, inspect and cancel at most a handful of long-running jobs."""

    def __init__(self, store: TaskStore, cores: int | None = None):
        """Keep the task store and default core allocation for new jobs."""
        self.store = store
        self.cores = cores

    def start(self, name: str, command: str, cwd: str,
              expected_outputs: list | None = None,
              timeout_seconds: int = 3600, cores: int | None = None,
              preexisting_lhes: dict[str, list[int]] | None = None) -> dict:
        """Launch a detached process group and persist its metadata."""
        if not command.strip():
            raise ValueError('empty job command')
        cwd_path = Path(cwd).resolve()
        if not cwd_path.is_dir() or not task_path_allowed(cwd_path, self.store.workspace, PROJECT_ROOT):
            raise ValueError('job working directory must exist inside the project or current task: ' + str(cwd_path))
        stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
        nonce = secrets.token_hex(4)
        job_id = f'{stamp}-{name}-{hashlib.sha256(command.encode()).hexdigest()[:8]}-{nonce}'
        job_dir = self.store.jobs_dir / job_id
        job_dir.mkdir(parents=True, exist_ok=False)
        log_path = job_dir / 'job.log'
        exit_code_path = job_dir / 'exit_code'
        finished_epoch_path = job_dir / 'finished_epoch'
        exit_tmp = shlex.quote(str(job_dir / 'exit_code.tmp'))
        wrapper = job_dir / 'run.sh'
        # Publish the exit marker atomically so a resumed poll sees a complete exit code.
        wrapper.write_text(
            '#!/usr/bin/env bash\n'
            'set -uo pipefail\n'
            f'cd {shlex.quote(str(cwd_path))}\n'
            f'{command}\n'
            'code=$?\n'
            f'date +%s.%N > {shlex.quote(str(finished_epoch_path))}\n'
            f'printf "%s\\n" "$code" > {exit_tmp} && mv -- {exit_tmp} {shlex.quote(str(exit_code_path))}\n'
            'exit "$code"\n', encoding='utf-8')
        wrapper.chmod(0o755)
        if cores is None:
            cores = self.cores
        with open(log_path, 'wb') as log:
            process = subprocess.Popen(
                ['bash', str(wrapper)], cwd=str(PROJECT_ROOT),
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                env={**os.environ, 'NSBI_CORES': str(cores)} if cores is not None else None,
                start_new_session=True, close_fds=True)
        record = {
            'job_id': job_id, 'name': name, 'command': command, 'cwd': str(cwd_path),
            'wrapper': str(wrapper), 'log': str(log_path),
            'exit_code_file': str(exit_code_path),
            'finished_epoch_file': str(finished_epoch_path),
            'host': socket.gethostname(), 'pid': process.pid, 'pid_start': _process_identity(process.pid),
            'started_at': utc_now(), 'started_epoch': time.time(),
            'timeout_seconds': timeout_seconds, 'expected_outputs': expected_outputs or [],
            **({'preexisting_lhes': dict(preexisting_lhes)} if preexisting_lhes is not None else {}),
            'status': 'running', 'exit_code': None,
        }
        self.store.write_json(f'jobs/{job_id}/job.json', record)
        self.store.event('job_started', job_id=job_id, name=name, command=command,
                         cwd=str(cwd_path), pid=process.pid, log=str(log_path))
        return record

    def status(self, record: dict) -> dict:
        """Read the exit file on any host. Only inspect a live PID on its recorded host.

        Audit F6: for a finished job the duration is measured from the wrapper's
        finished timestamp (or the exit-code file mtime for old jobs), never from
        the time the status happens to be queried.  Waiting for ``resume`` is
        therefore not counted as generator time.
        """
        record = dict(record)
        exit_file = Path(record['exit_code_file'])
        started = float(record.get('started_epoch') or time.time())
        now = time.time()
        exit_code = None
        finished_epoch = None
        if exit_file.is_file():
            try:
                exit_code = int(exit_file.read_text().strip() or '-1')
            except ValueError:
                exit_code = -1
            finished_epoch = _read_epoch(record.get('finished_epoch_file'))
            if finished_epoch is None:
                try:
                    finished_epoch = exit_file.stat().st_mtime
                except OSError:
                    finished_epoch = now
        elapsed = round(max((finished_epoch if finished_epoch is not None else now) - started, 0.0), 1)
        remote = record.get('host') and record['host'] != socket.gethostname()
        log_tail = self.log_tail(record.get('job_id'), 2500)
        if exit_code is not None:
            status = 'finished'
            if remote:
                status = 'completed' if exit_code == 0 else 'failed'
        elif remote or _process_alive(record.get('pid')):
            status = 'running'
            if remote:
                status = 'remote_running'
                record['remote_host'] = record['host']
                log_tail += f"\nWaiting for exit record from {record['host']}."
            timeout = int(record.get('timeout_seconds') or 0)
            if timeout and elapsed > timeout:
                status = 'timeout'
        else:
            status = 'lost'
        record.update(status=status, exit_code=exit_code, elapsed_s=elapsed,
                      finished_epoch=finished_epoch,
                      log_tail=log_tail)
        return record

    def cancel(self, record: dict) -> dict:
        """Signal a verified local process group and report whether it disappeared."""
        pid = record.get('pid')
        if record.get('host') and record['host'] != socket.gethostname():
            self.store.event('job_cancel_host_mismatch', job_id=record.get('job_id'), pid=pid,
                             host=record['host'], current_host=socket.gethostname())
            return {**self.status(record), 'cancel_confirmed': False}
        # A PID can be reused. Match the original process and its group before signaling.
        identity = _process_identity(pid)
        if (identity is None or identity != record.get('pid_start')
                or identity['session'] != pid or identity['group'] != pid):
            self.store.event('job_cancel_identity_unverified', job_id=record.get('job_id'), pid=pid)
            return {**self.status(record), 'cancel_confirmed': False}
        try:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                # The group can outlive its leader. Never signal a reused leader.
                if sig == signal.SIGKILL and _process_identity(pid) not in (identity, None):
                    break
                os.killpg(pid, sig)
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    try:
                        os.waitpid(pid, os.WNOHANG)
                    except ChildProcessError:
                        pass  # A resumed job may have been started by another runner.
                    os.killpg(pid, 0)
                    time.sleep(0.1)
        except ProcessLookupError:
            self.store.event('job_cancelled', job_id=record.get('job_id'), pid=pid)
            return {**self.status(record), 'cancel_confirmed': True}
        except PermissionError:
            pass
        self.store.event('job_cancel_unconfirmed', job_id=record.get('job_id'), pid=pid)
        return {**self.status(record), 'cancel_confirmed': False}

    def log_tail(self, job_id: str, max_chars: int = 2500) -> str:
        """Read a bounded diagnostic suffix from a job log."""
        path = self.store.jobs_dir / job_id / 'job.log'
        if not path.is_file():
            return ''
        with open(path, 'rb') as stream:
            stream.seek(max(0, path.stat().st_size - 64 * 1024))
            text = stream.read().decode('utf-8', 'replace')
        return text[-max_chars:]


def _read_epoch(path) -> float | None:
    """Parse a stored completion timestamp when available."""
    if not path:
        return None
    try:
        return float(Path(path).read_text().strip())
    except (OSError, ValueError):
        return None


def _process_identity(pid):
    """Read the Linux process start, session, group, and PID namespace."""
    try:
        root = Path('/proc') / str(int(pid))
        fields = (root / 'stat').read_text().rsplit(')', 1)[1].split()
        return {'start': int(fields[19]), 'group': int(fields[2]), 'session': int(fields[3]),
                'namespace': os.readlink(root / 'ns/pid')}
    except (OSError, ValueError, TypeError, IndexError):
        return None


def _process_alive(pid) -> bool:
    """Probe for a PID in the local process namespace."""
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, ValueError, TypeError):
        return False
    except PermissionError:
        return True
    return True


def job_identity(record: dict) -> dict:
    """Small subset safe to place in model context and summaries."""
    keys = ('job_id', 'name', 'status', 'exit_code', 'started_at', 'elapsed_s',
            'cwd', 'command', 'log', 'expected_outputs')
    return {key: record.get(key) for key in keys}


def load_job(store: TaskStore, job_id: str) -> dict:
    """Load the durable job record for a resumed poll."""
    path = store.jobs_dir / job_id / 'job.json'
    if not path.is_file():
        raise FileNotFoundError('unknown job: ' + job_id)
    with open(path, encoding='utf-8') as stream:
        return json.load(stream)
