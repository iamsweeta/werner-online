"""Build and validate a source ZIP. Run from any directory; output stays outside source."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import zipfile


EXCLUDED_DIRECTORIES = {'.git', '__pycache__', '.pytest_cache', '.venv', 'venv', 'node_modules'}
REQUIRED = ('app/__init__.py', 'app/v42_main.py', 'app/v42_engine.py',
            'app/runtime_paths.py', 'app/bulk_writer.py', 'static/bulk.css', 'app/cloud_db.py', 'app/data_store.py',
            'static/index.html', 'requirements.txt', 'VERSION.txt', 'data/export_template.xlsx')


def included(relative: Path) -> bool:
    # Check directory components only. runtime_paths.py is application code.
    parents = relative.parts[:-1]
    if any(part in EXCLUDED_DIRECTORIES for part in parents):
        return False
    if parents and (parents[0] == 'runtime' or parents[0].startswith(('runtime-', 'runtime_'))):
        return False
    name = relative.name
    if name == 'RELEASE_MANIFEST.json':
        return False
    if name == '.env' or name.endswith('.env') or name.startswith('.env.') and name != '.env.example':
        return False
    if relative.suffix.lower() in {'.pyc', '.pyo', '.log', '.sqlite3', '.db'}:
        return False
    if name.startswith(('backup', 'tariff_data_backup')) and name.endswith('.zip'):
        return False
    return True


def validate_archive(archive: Path, source: Path) -> dict:
    with zipfile.ZipFile(archive) as z:
        bad = z.testzip()
        if bad:
            raise ValueError('Damaged archive entry: ' + bad)
        names = z.namelist()
        if len(set(names)) != len(names):
            raise ValueError('Duplicate archive entry')
        roots = {name.split('/', 1)[0] for name in names}
        if len(roots) != 1:
            raise ValueError('Expected one project root')
        prefix = roots.pop() + '/'
        manifest = json.loads(z.read(prefix + 'RELEASE_MANIFEST.json'))
        members = {n[len(prefix):] for n in names if n != prefix + 'RELEASE_MANIFEST.json'}
        if members != set(manifest['sha256']):
            raise ValueError('Archive differs from manifest')
        for name in REQUIRED:
            if name not in members:
                raise ValueError('Missing required file: ' + name)
        # Independently enumerate every application module, not the filtered list.
        modules = {p.relative_to(source).as_posix() for p in (source / 'app').rglob('*.py')}
        missing = modules - members
        if missing:
            raise ValueError('Missing application modules: ' + ', '.join(sorted(missing)))
        for name, digest in manifest['sha256'].items():
            data = z.read(prefix + name)
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError('Checksum mismatch: ' + name)
            if data != (source / name).read_bytes():
                raise ValueError('Source changed during packaging: ' + name)
        return {'version': manifest['version'], 'files': len(members), 'modules': len(modules)}


def build(source: Path, output: Path) -> dict:
    source, output = source.resolve(), output.resolve()
    if output.is_relative_to(source):
        raise ValueError('Place release ZIP outside the source directory')
    version = (source / 'VERSION.txt').read_text().strip()
    if not re.fullmatch(r'\d+(?:\.\d+){1,2}', version):
        raise ValueError('Invalid VERSION.txt')
    prefix = 'TARIFF_APP_V' + version.replace('.', '_')
    paths = [p for p in sorted(source.rglob('*')) if p.is_file() and included(p.relative_to(source))]
    if any(p.is_symlink() for p in paths):
        raise ValueError('Release source must not contain file symlinks')
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix('.tmp')
    manifest = {'version': version, 'sha256': {}}
    try:
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for path in paths:
                name = path.relative_to(source).as_posix()
                data = path.read_bytes()
                z.writestr(prefix + '/' + name, data)
                manifest['sha256'][name] = hashlib.sha256(data).hexdigest()
            z.writestr(prefix + '/RELEASE_MANIFEST.json', json.dumps(manifest, ensure_ascii=False, indent=2))
        result = validate_archive(temporary, source)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return {**result, 'archive': str(output), 'bytes': output.stat().st_size,
            'sha256': hashlib.sha256(output.read_bytes()).hexdigest()}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.source, args.output), ensure_ascii=False, indent=2))
