"""Check release resources and run the actual Windows EXE in isolated storage."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import types

from PyInstaller.archive.readers import CArchiveReader

from app_version import VERSION

ROOT = Path(__file__).resolve().parent


def require(condition, message):
    if not condition:
        raise ValueError(message)


def pem_references(code):
    found = set()
    for value in code.co_consts:
        if isinstance(value, str) and value.endswith('.pem'):
            found.add(value)
        elif isinstance(value, types.CodeType):
            found.update(pem_references(value))
    return found


def verify_resources(exe):
    archive = CArchiveReader(str(exe))
    names = {name.replace('\\', '/'): name for name in archive.toc}
    expected = set(json.loads((ROOT / 'release_resources.json').read_text(encoding='utf-8'))['files'])
    actual = {name for name in names if name.split('/')[0] in {'engine', 'web', 'assets', 'licenses'}}
    require(actual == expected, 'Packaged application resources differ from the release allowlist')
    for name in sorted(expected):
        require(archive.extract(names[name]) == (ROOT / name).read_bytes(),
                'Packaged resource differs from source: ' + name)
    require(not any(name.split('/')[0] in {'.tmp', 'outputs', '.git', '.history'} for name in names),
            'Private build or runtime directories were bundled')
    require(not any(Path(name).name in {'keys.json', 'workspace.json', 'preferences.json', '.env'}
                    for name in names), 'Private runtime data was bundled')

    pyz = archive.open_embedded_archive(next(name for name in archive.toc if name.endswith('.pyz')))
    required_modules = ('engine.single_page_five', 'engine.studio_render', 'engine.iterative_recovery',
                        'engine.iterative_comic_render', 'engine.job_diagnostics', 'network_diagnostics')
    for module in required_modules:
        require(module in pyz.toc, 'Missing packaged module: ' + module)

    # Preserve the render fixes from 1.0.28 while repairing the independent TLS issue.
    render = next(value for value in pyz.extract('engine.single_page_five').co_consts
                  if getattr(value, 'co_name', None) == 'verify_rendered')
    recovery = next(value for value in pyz.extract('engine.iterative_recovery').co_consts
                    if getattr(value, 'co_name', None) == 'archive_failed_stage')
    require('parameter_rounding' in render.co_varnames, 'Image rounding fix is missing')
    require('verify_rendered' in recovery.co_varnames, 'Saved image recovery fix is missing')

    # Inspect the shipped bytecode rather than assuming a particular build runtime.
    policies = {}
    for name in sorted(pem_references(pyz.extract('ssl'))):
        require(Path(name).name == name, 'Unexpected SSL policy resource path: ' + name)
        require(name in names, 'SSL policy referenced by packaged code is missing: ' + name)
        source = Path(ssl.__file__).with_name(name)
        require(source.is_file(), 'Cannot verify SSL policy against the build runtime: ' + name)
        packaged = archive.extract(names[name])
        require(packaged == source.read_bytes(), 'Packaged SSL policy differs from build runtime: ' + name)
        policies[name] = hashlib.sha256(packaged).hexdigest()
    return dict(exact_allowlisted_resources=len(expected), source_matches=True,
                ssl_policy_sha256=policies, previous_render_fixes_present=True)


def run_diagnostics(exe, flag, output, environment):
    output.unlink(missing_ok=True)
    result = subprocess.run([str(exe), flag, str(output)], env=environment,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=90)
    require(result.returncode == 0, flag + ' failed with exit code ' + str(result.returncode))
    require(output.is_file(), flag + ' did not write its result')
    report = json.loads(output.read_text(encoding='utf-8'))
    require('error' not in report, flag + ' reported an error')
    require(report.get('version') == VERSION, flag + ' reported an unexpected version')
    return report


def verify(exe, output_dir):
    exe, output_dir = Path(exe).resolve(), Path(output_dir).resolve()
    output = output_dir / 'verification.json'
    require(exe.is_file(), 'Executable does not exist: ' + str(exe))
    output.parent.mkdir(parents=True, exist_ok=True)
    report = dict(artifact=str(exe), version=VERSION, size_bytes=exe.stat().st_size,
                  sha256=hashlib.sha256(exe.read_bytes()).hexdigest(), **verify_resources(exe))
    with tempfile.TemporaryDirectory(prefix='packaged-verification-', dir=output.parent) as temporary:
        folder = Path(temporary)
        environment = dict(os.environ, LOCALAPPDATA=str(folder), TEMP=str(folder), TMP=str(folder))
        gui = run_diagnostics(exe, '--diagnostics', folder / 'gui.json', environment)
        require(gui.get('icon_present') is True, 'Packaged window/icon diagnostics failed')
        network = run_diagnostics(exe, '--network-diagnostics', folder / 'network.json', environment)
        validate_network_diagnostics(network)
        report.update(gui_diagnostics_success=True, network_diagnostics=network)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def validate_network_diagnostics(report):
    # The frozen diagnostic must exercise real TLS initialization, even when
    # transport responses are supplied locally to avoid using account credits.
    require(report.get('frozen') is True, 'Network diagnostics did not run in the EXE')
    require(report.get('success') is True, 'Network diagnostics did not succeed')
    tls = report.get('tls', {})
    require(tls.get('certificate_verification_required') is True, 'Certificate verification is disabled')
    require(tls.get('hostname_verification') is True, 'Hostname verification is disabled')
    probes = report.get('probes', {})
    for name in ('story', 'quota', 'key_registration', 'updater'):
        require(probes.get(name) is True, 'Packaged request path was not verified: ' + name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('exe', type=Path)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(verify(args.exe, args.output_dir), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
