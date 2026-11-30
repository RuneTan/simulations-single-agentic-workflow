"""Export a versioned Nikhef source release and optional checksum-pinned installer caches."""
import argparse
from datetime import UTC, datetime
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RPMS = ['gcc', 'gcc-c++', 'gcc-gfortran', 'make', 'tar', 'gzip', 'curl', 'ca-certificates',
        'patch', 'perl', 'zlib-devel']
BLOCKED = {'.git', '.aws', '.ssh', '.gnupg', '.config', '.codex', '.venv', '.tools', '.cache',
           '.pytest_cache', '__pycache__', 'backends', 'models', 'workspace', 'memory', 'private',
           '.netrc', '.git-credentials', '.pypirc', '.npmrc', '.docker', '.kube',
           'id_rsa', 'id_ecdsa', 'id_ed25519', 'id_dsa'}
INPUTS = {'uv_lock_sha256': 'uv.lock', 'backend_requirements_sha256': 'scripts/backend-requirements.txt',
          'setup_sh_sha256': 'scripts/setup.sh'}


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root)


def compute_product(name):
    return name in {'bundle.json', 'receipt.json', 'state.json'} or name.startswith(('events.lhe', 'events.hepmc'))


def forbidden(path):
    if path.is_relative_to('src/nsbi_agent/models'):
        path = path.relative_to('src/nsbi_agent/models')
    for part in map(str.lower, path.parts):
        if (compute_product(part)
                or part in BLOCKED or part.endswith(('.pem', '.key', '.p12', '.pfx', '.pyc'))
                or part.startswith('.env') and part != '.env.example'
                or re.fullmatch(r'(?:\.?secrets?|credentials?|api[_-]?key|service[_-]account)(?:\..*)?', part)):
            return True
    return False


def check_path(root, relative):
    """Validate release paths and keep symlink targets inside the permitted source tree."""
    if relative.is_absolute() or '..' in relative.parts or forbidden(relative):
        raise ValueError(f'Forbidden release path: {relative}')
    path = root / relative
    if path.parent != path.parent.resolve():
        raise ValueError(f'Symlinked source directory: {relative}')
    if path.is_symlink():
        target = path.readlink()
        if target.is_absolute():
            raise ValueError(f'Unsafe symlink: {relative}')
        location = path.parent
        for part in target.parts:
            location = (location / part).resolve(strict=True)
            if not location.is_relative_to(root) or forbidden(location.relative_to(root)):
                raise ValueError(f'Unsafe symlink: {relative}')
    elif not path.is_file():
        raise ValueError(f'Expected a regular source file: {relative}')
    return path


def source_archive(root, tar_path, prefix, commit, dirty):
    """Archive the selected Git commit or the validated tracked files in a dirty checkout."""
    if dirty and git(root, 'ls-files', '--cached', '--ignored', '--exclude-standard', '-z'):
        raise ValueError('The Git index includes ignored files')
    tracked = set(git(root, 'ls-files', '--cached', '-z').split(b'\0')) - {b''}
    if not dirty:
        for name in tracked:
            check_path(root, Path(os.fsdecode(name)))
        with tar_path.open('wb') as out:
            subprocess.run(['git', 'archive', '--format=tar', '--prefix=' + prefix + '/', commit],
                           cwd=root, stdout=out, check=True)
        return
    inspected_dirs = set()
    with tarfile.open(tar_path, 'w') as archive:
        for name in sorted(tracked):
            rel = Path(os.fsdecode(name))
            if not os.path.lexists(root / rel):
                continue
            path = check_path(root, rel)
            for parent in rel.parents:
                if parent not in inspected_dirs:
                    for entry in (root / parent).iterdir():
                        if compute_product(entry.name.lower()):
                            raise ValueError(f'Compute product directory contains {entry.relative_to(root)}')
                    inspected_dirs.add(parent)
            archive.inodes.clear()  # Two tracked names can share an inode in a local checkout.
            archive.add(path, arcname=f'{prefix}/{rel.as_posix()}', recursive=False)


def cache_pins(archive, prefix):
    def read(name):
        return archive.extractfile(f'{prefix}/scripts/{name}').read()
    pins = {}
    # Use the same pins as the installer in this release, including dirty exports.
    setup = read('setup.sh').decode()
    uv = re.search(r'^archive_sha256=([0-9a-f]{64})$', setup, re.M)
    if uv:
        pins['downloads/uv.tar.gz'] = uv[1]
    for line in setup.splitlines():
        if line.strip().startswith('verify_archive '):
            _, url, digest, *_ = shlex.split(line)
            pins['backend_downloads/' + url.rsplit('/', 1)[-1]] = digest
    for lock, directory, package in [('backend_source.json', 'backend_downloads', 'madgraph'),
                                     ('official_model_sources.json', 'model_downloads', 'SMEFTsim')]:
        data = json.loads(read('setup/' + lock))
        pins[f"{directory}/{package}-{data['commit']}.tar.gz"] = data['archive_sha256']
    return pins


def cache_archive(root, destination, pins):
    with tarfile.open(destination, 'w:gz') as out:
        for name, expected in sorted(pins.items()):
            rel = Path(name)
            if (len(rel.parts) != 2 or rel.parts[0] not in {'downloads', 'backend_downloads', 'model_downloads'}
                    or not re.fullmatch(r'[\w.+-]+\.(?:tgz|tar\.gz)', rel.name)):
                raise ValueError(f'Invalid installer archive name: {name}')
            path = root / '.cache' / rel
            if path != path.resolve():
                raise ValueError(f'Symlink in offline cache path: {name}')
            if not path.exists():
                continue
            if not path.is_file() or sha(path) != expected:
                raise ValueError(f'Installer cache SHA-256 mismatch: {name}')
            out.add(path, arcname=name, recursive=False)
    # Check the bytes actually archived, including in the presence of a concurrent installer.
    with tarfile.open(destination, 'r:gz') as archive:
        for entry in archive:
            if not entry.isfile() or hashlib.file_digest(archive.extractfile(entry), 'sha256').hexdigest() != pins[entry.name]:
                raise ValueError(f'Installer cache changed during export: {entry.name}')


def export_release(root, output, version=None, *, allow_dirty=False, with_cache_bundle=False):
    root = root.resolve()
    commit = git(root, 'rev-parse', '--verify', 'HEAD').decode().strip()
    dirty = bool(git(root, 'status', '--porcelain', '--untracked-files=all'))
    if dirty and not allow_dirty:
        raise ValueError('Working tree is dirty. Pass --allow-dirty to include local changes.')
    version = commit[:12] if version is None else version
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]*', version):
        raise ValueError('Invalid release version label')
    prefix = f'nsbi-workflow-{version}'
    output.mkdir(parents=True, exist_ok=True)
    # source_archive enumerates Git paths before opening its first temporary file.
    with tempfile.TemporaryDirectory(dir=output, prefix='.nsbi-release-') as temp:
        work = Path(temp)
        source = work / 'source.tar'
        source_archive(root, source, prefix, commit, dirty)
        archives = [work / (prefix + '.tar.gz')]
        with tarfile.open(source) as archive:
            members = archive.getmembers()
            for member in members:
                rel = Path(member.name).relative_to(prefix)
                if '..' in rel.parts or forbidden(rel) or not (member.isdir() or member.isfile() or member.issym()):
                    raise ValueError(f'Unsafe release archive member: {member.name}')
                if member.issym() and (Path(member.linkname).is_absolute()
                                       or (root / rel).readlink() != Path(member.linkname)):
                    raise ValueError(f'Unsafe release archive symlink: {member.name}')
            hashes = {}
            for key, name in INPUTS.items():
                member = archive.getmember(f'{prefix}/{name}')
                if not member.isfile():
                    raise ValueError(f'Expected regular release input: {name}')
                hashes[key] = hashlib.file_digest(archive.extractfile(member), 'sha256').hexdigest()
            if with_cache_bundle:
                cache = work / (prefix + '-offline-cache.tar.gz')
                cache_archive(root, cache, cache_pins(archive, prefix))
                archives.append(cache)
        with source.open('rb') as src, gzip.open(archives[0], 'wb') as out:
            shutil.copyfileobj(src, out)
        records = [dict(filename=path.name, size_bytes=path.stat().st_size, sha256=sha(path)) for path in archives]
        manifest = dict(version=version, git_commit=commit, dirty=dirty, created_utc=datetime.now(UTC).isoformat(),
                        source_file_count=sum(not m.isdir() for m in members), **hashes,
                        target_platform='AlmaLinux 9 (EL9) x86_64', required_el9_rpms=RPMS, archives=records)
        info = work / 'release-manifest.json'
        info.write_text(json.dumps(manifest, indent=2) + '\n')
        sums = work / 'SHA256SUMS'
        sums.write_text(''.join(f"{item['sha256']}  {item['filename']}\n" for item in records)
                        + f'{sha(info)}  {info.name}\n')
        published = []
        try:
            for path in [*archives, info, sums]:
                target = output / path.name
                os.link(path, target)  # Same filesystem, atomic and exclusive.
                published.append(target)
        except OSError:
            for target in published:
                target.unlink()
            raise
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--version')
    parser.add_argument('--allow-dirty', action='store_true')
    parser.add_argument('--with-cache-bundle', action='store_true')
    args = parser.parse_args()
    try:
        export_release(ROOT, **vars(args))
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'{error}\n')
    print(args.output / 'release-manifest.json')


if __name__ == '__main__':
    main()
