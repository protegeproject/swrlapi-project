#!/usr/bin/env python3
"""Exercise the actual plugin artifact in its declared Protégé host."""
import argparse
import json
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import zipfile
import urllib.request
from targets import configuration, check_package


def run(*args, cwd=None):
    subprocess.run([str(a) for a in args], cwd=cwd, check=True)


def verify(root):
    scripts = Path(__file__).resolve().parent
    project = scripts.parent
    manifest = json.loads((root / 'candidate/manifest.json').read_text())
    target, version = manifest['target'], manifest['version']
    config = configuration(target, version)
    plugin = root / 'swrltab-plugin'
    artifact = plugin / 'target' / f'swrltab-plugin-{version}.jar'
    check_package(plugin, target, version)
    bundle = root / 'swrlapi-parent/target/central-publishing/central-bundle.zip'
    with zipfile.ZipFile(bundle) as archive:
        signed_bytes = archive.read(f'edu/stanford/swrl/swrltab-plugin/{version}/swrltab-plugin-{version}.jar')
    if signed_bytes != artifact.read_bytes():
        raise ValueError('Runtime plugin differs from the signed Central bundle')
    host = root / 'host'
    host.mkdir(exist_ok=True)
    if target == 'protege-5':
        archive_path = host / 'Protege-5.6.9-platform-independent.zip'
        if not archive_path.exists():
            url = 'https://github.com/protegeproject/protege-distribution/releases/download/protege-5.6.9/' + archive_path.name
            urllib.request.urlretrieve(url, archive_path)
    else:
        archive_path = host / f"protege-desktop-{config['host_version']}-platform-independent.zip"
        run('mvn', '-B', 'org.apache.maven.plugins:maven-dependency-plugin:3.6.1:copy',
            f"-Dartifact=edu.stanford.protege:protege-desktop:{config['host_version']}:zip:platform-independent",
            '-DoutputDirectory=' + str(host))
    run('mvn', '-B', 'org.apache.maven.plugins:maven-dependency-plugin:3.6.1:copy',
        '-Dartifact=org.apache.felix:org.apache.felix.main:7.0.5', '-DoutputDirectory=' + str(host))
    with zipfile.ZipFile(archive_path) as archive:
        archive.extractall(host)
    distribution = host / ('Protege-' + config['host_version'])
    for shell in distribution.glob('*.sh'):
        shell.chmod(shell.stat().st_mode | 0o111)
    java_home = Path(os.environ['JAVA_HOME'])
    java = java_home / 'bin/java'
    felix = host / 'org.apache.felix.main-7.0.5.jar'
    ontology = root / 'smoke.ttl'
    if target == 'protege-6':
        experiments = project / 'ops/experiments'
        run(sys.executable, experiments / 'verify-host-bundles.py', distribution)
        run(sys.executable, experiments / 'build-contributor-fixture.py', plugin, root / 'contributor.jar')
        run(java, '-cp', felix, experiments / 'PluginSmoke.java', distribution, artifact, ontology, root / 'contributor.jar')
        run(sys.executable, experiments / 'build-contributor-fixture.py', plugin, root / 'graphical.jar', '--graphical')
    else:
        run(java, '-cp', felix, scripts / 'LegacyPluginSmoke.java', distribution, artifact, ontology)
        compiled = root / 'legacy-fixture'
        compiled.mkdir(exist_ok=True)
        classpath = os.pathsep.join(str(p) for p in (distribution / 'bundles').glob('*.jar'))
        run(java_home / 'bin/javac', '--release', '11', '-cp', classpath, '-d', compiled, scripts / 'LegacyGraphicalProbe.java')
        with zipfile.ZipFile(root / 'graphical.jar', 'w') as fixture:
            fixture.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\r\nBundle-ManifestVersion: 2\r\n'
                'Bundle-SymbolicName: swrlapi-legacy-graphical-fixture\r\nBundle-Version: 1.0.0\r\n'
                'Bundle-Activator: org.swrltab.fixture.LegacyGraphicalProbe\r\n'
                'Import-Package: org.osgi.framework,com.google.common.base,javax.swing,\r\n'
                ' javax.swing.event,\r\n'
                ' javax.swing.table,org.protege.editor.core,\r\n'
                ' org.protege.editor.core.editorkit,org.protege.editor.core.plugin,\r\n'
                ' org.protege.editor.core.ui.workspace,org.protege.editor.owl,\r\n'
                ' org.protege.editor.owl.model,org.semanticweb.owlapi.model\r\n\r\n')
            for file in compiled.rglob('*.class'):
                fixture.write(file, file.relative_to(compiled))
    command = [sys.executable, project / 'ops/experiments/run-graphical-smoke.py', distribution, artifact,
               root / 'graphical.jar', ontology, '--java-home', java_home,
               '--evidence-dir', root / 'evidence/runtime']
    if sys.platform.startswith('linux'):
        command = ['xvfb-run', '--auto-servernum'] + command
    run(*command)
    proof = {'target': target, 'version': version,
             'plugin_sha256': hashlib.sha256(signed_bytes).hexdigest(),
             'packaged_rules_and_queries': True, 'graphical_rules_and_queries': True}
    (root / 'candidate/runtime-verification.json').write_text(json.dumps(proof, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    verify(parser.parse_args().workspace.resolve())
