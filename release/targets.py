"""Compatibility rules shared by candidate preparation, verification and recovery."""
import io
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile

HERE = Path(__file__).resolve().parent
TARGETS = json.loads((HERE / 'targets.json').read_text())
CORE = ('swrlapi-parent', 'swrlapi', 'swrlapi-drools-engine', 'swrltab-plugin', 'swrltab')
NS = {'m': 'http://maven.apache.org/POM/4.0.0'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def configuration(target, version=None):
    require(target in TARGETS, 'Select an explicit target: protege-5 or protege-6')
    config = TARGETS[target]
    if version is not None:
        require(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version) is not None,
                'Expected a release version x.y.z')
        require(int(version.split('.')[0]) == config['release_major'],
                f"{config['name']} releases use {config['release_major']}.x versions")
    return config


def repositories(target):
    return CORE + tuple(configuration(target)['auxiliary_repositories'])


def props(path):
    tree = ET.parse(path)
    return {child.tag.rsplit('}', 1)[-1]: child.text for child in tree.findall('m:properties/*', NS)}


def check_sources(root, target):
    config = configuration(target)
    inherited = props(root / 'swrlapi-parent/pom.xml')
    for name in repositories(target):
        path = root / name / 'pom.xml'
        effective = dict(inherited, **props(path))
        require(effective.get('owlapi.version') == config['owlapi_version'],
                'OWLAPI source version does not match target: ' + name)
        if name == 'swrltab-plugin':
            require(effective.get('protege.version', '').split('.')[0] == target[-1],
                    'Plugin host dependency does not match target')
        # Reject explicit dependency overrides as well as mismatched properties.
        for dependency in ET.parse(path).findall('.//m:dependency', NS):
            group = dependency.findtext('m:groupId', namespaces=NS)
            artifact = dependency.findtext('m:artifactId', namespaces=NS) or ''
            value = dependency.findtext('m:version', namespaces=NS)
            if value and value.startswith('${') and value.endswith('}'):
                value = effective.get(value[2:-1])
            if group == 'net.sourceforge.owlapi' and value:
                require(value == config['owlapi_version'], 'Explicit OWLAPI dependency crosses targets: ' + name)
            if name == 'swrltab-plugin' and group == 'edu.stanford.protege' and artifact.startswith('protege-') and value:
                require(value.split('.')[0] == target[-1], 'Explicit plugin host dependency crosses targets')


def prepare_plugin(plugin, target, version):
    config = configuration(target, version)
    other = 'protege-6' if target == 'protege-5' else 'protege-5'
    frozen = {p: p.read_bytes() for p in (plugin / 'update-info' / other).glob('*') if p.is_file()}
    pom = plugin / 'pom.xml'
    contents = pom.read_text()
    if target == 'protege-5':
        for family in ('org.protege.editor.core', 'org.protege.editor.owl'):
            contents, count = re.subn(r'(' + re.escape(family) + r'\.\*;version=")[^"]+(")',
                                      lambda m: m[1] + config['host_import_range'] + m[2], contents)
            require(count == 1, 'Cannot locate host import: ' + family)
        pom.write_text(contents)
    feed = plugin / 'update-info' / target / 'update.properties'
    feed.parent.mkdir(parents=True, exist_ok=True)
    feed.write_text(f"name=SWRLTab (Protege {target[-1]} only)\nid=swrltab-plugin\nversion={version}\n"
                    f'download=https://github.com/protegeproject/swrltab-plugin/releases/download/release-{version}/swrltab-plugin-{version}.jar\n'
                    f'readme=https://raw.githubusercontent.com/protegeproject/swrltab-plugin/release-{version}/src/main/resources/readme.html\n'
                    'license=http://opensource.org/licenses/BSD-2-Clause\nauthor=Stanford University\n')
    readme = plugin / 'src/main/resources/readme.html'
    heading = '<h3>Version Information</h3>'
    text = readme.read_text()
    require(text.count(heading) == 1, 'Cannot locate plugin release notes')
    text = re.sub(r'<h3>Protégé [56] (?:development build|release [^<]+)</h3>.*?(?=<h3>Version Information</h3>)', '', text, flags=re.S)
    text = text.replace(heading, f"<h3>{config['name']} release {version}</h3>\n"
                        f"<p>For {config['name']} only, using OWLAPI {config['owlapi_version']}. "
                        f"Tested with Protégé {config['host_version']} on JDK 17.</p>\n\n" + heading)
    readme.write_text(text)
    require(all(p.read_bytes() == contents for p, contents in frozen.items()), 'Other target feed changed')
    return ['src/main/resources/readme.html', str(feed.relative_to(plugin))]


def check_imports(imports, target):
    config = configuration(target)
    found = set()
    for clause in re.split(r',(?=(?:[^"]*"[^"]*")*[^"]*$)', imports):
        package = clause.split(';')[0].strip()
        family = next((f for f in ('org.protege.editor.core', 'org.protege.editor.owl')
                       if package == f or package.startswith(f + '.')), None)
        if family:
            found.add(family)
            expected = config['host_import_range']
            value = re.search(r';\s*version\s*=\s*"([^"]+)"', clause)
            require(value is not None and value[1] == expected, 'Package import crosses targets: ' + package)
            require(not re.search(r'resolution\s*:=\s*"?optional', clause), 'Target imports must be mandatory: ' + package)
    require(len(found) == 2, 'Missing mandatory host package imports')


def check_package(plugin, target, version, data=None):
    configuration(target, version)
    if data is None:
        data = (plugin / 'target' / f'swrltab-plugin-{version}.jar').read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as jar:
        text = jar.read('META-INF/MANIFEST.MF').decode().replace('\r\n', '\n').replace('\n ', '')
        headers = dict(line.split(': ', 1) for line in text.split('\n\n')[0].splitlines() if ': ' in line)
        require(headers.get('Bundle-SymbolicName', '').split(';')[0] == 'swrltab-plugin', 'Wrong bundle identity')
        require(headers.get('Bundle-Version') == version, 'Wrong plugin bundle version')
        check_imports(headers.get('Import-Package', ''), target)
        notes = jar.read('readme.html').decode()
        require(configuration(target)['name'] + ' release ' + version in notes, 'Plugin release notes have wrong target')
    if plugin is not None:
        path = plugin / 'update-info' / target / 'update.properties'
        feed = {}
        for line in path.read_text().splitlines():
            if not line.strip() or line.lstrip().startswith(('#', '!')):
                continue
            key, value = line.split('=', 1)
            require(key.strip() not in feed, 'Duplicate update property')
            feed[key.strip()] = value.strip()
        require(feed.get('version') == version and feed.get('id') == 'swrltab-plugin'
                and feed.get('name') == f'SWRLTab (Protege {target[-1]} only)',
                'Wrong update feed target or version')
        require(feed.get('download') == f'https://github.com/protegeproject/swrltab-plugin/releases/download/release-{version}/swrltab-plugin-{version}.jar'
                and feed.get('readme') == f'https://raw.githubusercontent.com/protegeproject/swrltab-plugin/release-{version}/src/main/resources/readme.html',
                'Update feed must identify immutable release')
