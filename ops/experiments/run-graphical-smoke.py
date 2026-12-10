#!/usr/bin/env python3
"""Run the opt-in Swing regression fixture in a fresh copy of the built host."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile


def capture_diagnostics(java_home, process, root):
    java = java_home / 'bin/java'
    if not java.is_file() or not os.environ.get('DISPLAY'):
        return
    try:
        subprocess.run([str(java), str(Path(__file__).with_name('CaptureScreen.java')),
                        str(root / 'screen.png')], timeout=15, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        processes = subprocess.run(['ps', '-eo', 'pid=,pgid=,comm='], capture_output=True,
                                   text=True, timeout=5, check=True).stdout.splitlines()
        with (root / 'thread-dump.txt').open('w') as output:
            for line in processes:
                pid, group, command = line.split(None, 2)
                if int(group) == process.pid and Path(command).name == 'java':
                    subprocess.run([str(java_home / 'bin/jcmd'), pid, 'Thread.print'],
                                   stdout=output, stderr=subprocess.STDOUT, timeout=15, check=False)
    except (OSError, ValueError, subprocess.SubprocessError) as failure:
        print('Could not collect all graphical diagnostics:', failure, flush=True)


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('distribution', type=Path)
parser.add_argument('plugin', type=Path)
parser.add_argument('fixture', type=Path)
parser.add_argument('ontology', type=Path)
parser.add_argument('--java-home', type=Path, required=True)
parser.add_argument('--keep-open', action='store_true')
parser.add_argument('--evidence-dir', type=Path,
                    help='Retain launcher output and the graphical result for CI artifacts')
args = parser.parse_args()
root = Path(tempfile.mkdtemp(prefix='swrlapi-graphical-'))
app = root / 'application'
shutil.copytree(args.distribution, app)
(app / 'plugins').mkdir(exist_ok=True)
# Replace the bundled copy inside this disposable host. Otherwise a legacy host
# can open the old SWRLTab while the new artifact is merely installed beside it.
for existing in (app / 'plugins').glob('*.jar'):
    with zipfile.ZipFile(existing) as jar:
        text = jar.read('META-INF/MANIFEST.MF').decode().replace('\r\n ', '').replace('\n ', '')
    headers = dict(line.split(': ', 1) for line in text.splitlines() if ': ' in line)
    if headers.get('Bundle-SymbolicName', '').split(';')[0] == 'swrltab-plugin':
        print('Replacing bundled plugin:', existing.name, flush=True)
        existing.unlink()

for path in (args.plugin, args.fixture):
    shutil.copy2(path, app / 'plugins' / path.name)
    print(path.name, hashlib.sha256(path.read_bytes()).hexdigest(), flush=True)
shutil.copy2(args.ontology, root / 'smoke.owl')
result = root / 'result.txt'
profile_options = []
if sys.platform.startswith('linux'):
    # The Linux CI host must not interrupt the probe with startup update dialogs.
    # FileSystemPreferences uses platform-native methods unavailable on macOS.
    preferences = root / 'preferences'
    system_preferences = root / 'system-preferences'
    preferences.mkdir()
    (system_preferences / '.systemPrefs').mkdir(parents=True)
    profile_options = [
        '-Djava.util.prefs.PreferencesFactory=java.util.prefs.FileSystemPreferencesFactory',
        f'-Djava.util.prefs.userRoot={preferences}',
        f'-Djava.util.prefs.systemRoot={system_preferences}',
    ]
    subprocess.run([str(args.java_home / 'bin/java'), *profile_options,
                    str(Path(__file__).with_name('PrepareGraphicalProfile.java'))], check=True)
(app / 'conf/jvm.conf').write_text(
    f'max_heap_size=2G\njava_home={args.java_home}\n'
    f'append=-Duser.home={root / "user"} -Dswrlapi.guiSmoke={result} '
    f'-Dswrlapi.guiSmoke.closeEditor={str(not args.keep_open).lower()} '
    + ' '.join(profile_options) + '\n')
print('Evidence directory:', root, flush=True)
with (root / 'launch.log').open('w') as log:
    process = subprocess.Popen(['./run.sh', str(root / 'smoke.owl')], cwd=app,
                               stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    passed = False
    try:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and process.poll() is None:
            if result.exists():
                evidence = result.read_text()
                print(evidence, flush=True)
                if not evidence.endswith('GRAPHICAL PLUGIN PASS\n'):
                    raise SystemExit('Graphical regression failed; see ' + str(root))
                passed = True
                break
            time.sleep(0.5)
        if not passed:
            if process.poll() is not None:
                raise SystemExit(f'Protégé exited before graphical verification completed '
                                 f'(exit {process.returncode}); see {root}')
            raise SystemExit('No graphical PASS within 120 seconds; see ' + str(root))
    finally:
        try:
            if not passed:
                capture_diagnostics(args.java_home, process, root)
            if not (passed and args.keep_open):
                try:
                    os.killpg(process.pid, 15)
                except ProcessLookupError:
                    pass
                process.wait(timeout=15)
            else:
                print('Test process group:', process.pid, flush=True)
        finally:
            log.flush()
            if args.evidence_dir is not None:
                args.evidence_dir.mkdir(parents=True, exist_ok=True)
                for name in ('launch.log', 'result.txt', 'screen.png', 'thread-dump.txt'):
                    if (root / name).exists():
                        shutil.copy2(root / name, args.evidence_dir / name)
            if not passed:
                print('Protégé launcher output (last 120 lines):', flush=True)
                print('\n'.join((root / 'launch.log').read_text(errors='replace').splitlines()[-120:]),
                      flush=True)
