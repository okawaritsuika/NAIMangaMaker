"""Build from the reviewed resource allowlist, never whole runtime directories."""
import json
from pathlib import Path, PurePosixPath
import ssl

ROOT = Path(__file__).resolve().parent


def resource_args(root=ROOT):
    manifest = json.loads((root / 'release_resources.json').read_text(encoding='utf-8'))
    if manifest.get('version') != 1 or not isinstance(manifest.get('files'), list):
        raise ValueError('Invalid release resource manifest')
    seen, args = set(), []
    for name in manifest['files']:
        path = PurePosixPath(name)
        if (name in seen or path.is_absolute() or '..' in path.parts or
                path.parts[0] not in ('assets', 'web', 'engine', 'licenses') or
                any(part in ('__pycache__', 'stories', '.history') for part in path.parts) or
                path.name in ('keys.json', 'workspace.json', 'preferences.json', 'characters.json', '.env')):
            raise ValueError('Unsafe release resource: ' + name)
        source = (root / name).resolve()
        if not source.is_relative_to(root.resolve()) or not source.is_file():
            raise ValueError('Missing or external release resource: ' + name)
        seen.add(name)
        args += ['--add-data', str(source) + ';' + str(path.parent)]
    return args


def ssl_resource_args():
    # This runtime adds a certificate rejection policy in SSLContext.__new__.
    # PyInstaller finds Python imports, but cannot infer this data dependency.
    name = 'codex-rejected-cas.pem'
    code = getattr(ssl.SSLContext.__new__, '__code__', None)
    if code is None or name not in code.co_consts:
        return []
    source = Path(ssl.__file__).resolve().with_name(name)
    if not source.is_file():
        raise ValueError('Missing SSL runtime policy resource: ' + name)
    return ['--add-data', str(source) + ';.']


def build(distpath, workpath, specpath):
    import tkinter
    # Fail before packaging if the remote controller's GUI runtime is unavailable.
    tkinter.Tcl()
    resources = [*resource_args(), *ssl_resource_args()]
    ssl.create_default_context()
    from PyInstaller.__main__ import run
    run(['--noconfirm', '--clean', '--onefile', '--windowed', '--name', 'NAIMangaMaker',
         '--distpath', str(distpath), '--workpath', str(workpath), '--specpath', str(specpath),
         '--paths', str(ROOT), '--icon', str(ROOT / 'assets/app.ico'),
         '--hidden-import', 'server', '--collect-submodules', 'engine',
         *resources, str(ROOT / 'remote.py')])
    from verify_packaged import verify
    verify(Path(distpath) / 'NAIMangaMaker.exe', Path(distpath) / 'verification')


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--distpath', type=Path, default=ROOT / 'dist')
    parser.add_argument('--workpath', type=Path, default=ROOT / 'build')
    parser.add_argument('--specpath', type=Path, default=ROOT)
    args = parser.parse_args()
    build(args.distpath.resolve(), args.workpath.resolve(), args.specpath.resolve())
