"""Keep the two release lines separate at each compatibility boundary."""
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import targets
import automation


class TargetTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def sources(self, target):
        config = targets.configuration(target)
        for name in targets.repositories(target):
            path = self.root / name / 'pom.xml'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('<project xmlns="http://maven.apache.org/POM/4.0.0"><properties>'
                f"<owlapi.version>{config['owlapi_version']}</owlapi.version>"
                f"<protege.version>{config['host_version']}</protege.version>"
                '</properties></project>')

    def bundle(self, target, version, imports=None):
        config = targets.configuration(target)
        imports = imports or ','.join(f'{family};version="{config["host_import_range"]}"'
                                     for family in ['org.protege.editor.core', 'org.protege.editor.owl'])
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as jar:
            jar.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\n'
                f'Bundle-SymbolicName: swrltab-plugin\nBundle-Version: {version}\nImport-Package: {imports}\n\n')
            jar.writestr('readme.html', f"{config['name']} release {version}")
        return output.getvalue()

    def test_target_and_noncolliding_version_lines_are_required(self):
        for target, version in [('protege-5', '2.1.5'), ('protege-6', '3.0.0')]:
            targets.configuration(target, version)
        for target, version in [(None, '3.0.0'), ('protege-7', '3.0.0'),
                                 ('protege-5', '3.0.0'), ('protege-6', '2.1.5')]:
            with self.assertRaises(ValueError):
                targets.configuration(target, version)

    def test_github_manifest_defaults_and_auxiliary_modules_match_target(self):
        for target, version in [('protege-5', '2.1.5'), ('protege-6', '3.0.0')]:
            with patch.object(automation, 'api', return_value={'sha': 'a'*40}) as api:
                automation.write_source_manifest(self.root, version, target=target)
            manifest = automation.source_manifest(self.root, version)
            self.assertEqual(manifest['target'], target)
            self.assertEqual(set(manifest['repositories']), set(targets.repositories(target)))
            self.assertTrue(all(c.args[0].endswith('/commits/' + targets.configuration(target)['branch'])
                                for c in api.call_args_list))
        path = self.root / 'release/manifests/2.1.5.json'
        manifest = json.loads(path.read_text())
        del manifest['repositories']['swrlapi-builtin-library-example']
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'every component'):
            automation.source_manifest(self.root, '2.1.5')

    def test_wrong_owlapi_in_any_component_or_test_module_is_rejected(self):
        for target in targets.TARGETS:
            self.sources(target)
            targets.check_sources(self.root, target)
            for name in targets.repositories(target):
                path = self.root / name / 'pom.xml'
                original = path.read_text()
                path.write_text(original.replace(targets.configuration(target)['owlapi_version'], '99.0.0'))
                with self.assertRaisesRegex(ValueError, 'OWLAPI source'):
                    targets.check_sources(self.root, target)
                path.write_text(original)

    def test_explicit_dependency_override_cannot_bypass_target_property(self):
        self.sources('protege-5')
        path = self.root / 'swrlapi/pom.xml'
        path.write_text(path.read_text().replace('</project>', '<dependencies><dependency>'
            '<groupId>net.sourceforge.owlapi</groupId><artifactId>owlapi-api</artifactId>'
            '<version>5.5.1</version></dependency></dependencies></project>'))
        with self.assertRaisesRegex(ValueError, 'Explicit OWLAPI'):
            targets.check_sources(self.root, 'protege-5')

    def test_wrong_host_dependency_is_rejected(self):
        self.sources('protege-5')
        path = self.root / 'swrltab-plugin/pom.xml'
        path.write_text(path.read_text().replace('5.6.9', '6.0.0-alpha-1'))
        with self.assertRaisesRegex(ValueError, 'host dependency'):
            targets.check_sources(self.root, 'protege-5')

    def test_packaged_host_bounds_are_checked_in_both_directions(self):
        for target, version, other in [('protege-5', '2.1.5', 'protege-6'), ('protege-6', '3.0.0', 'protege-5')]:
            targets.check_package(None, target, version, self.bundle(target, version))
            for value in [targets.configuration(other)['host_import_range'], '[5.0.0,7.0.0)', '5.6.4']:
                imports = ','.join(f'{name};version="{value}"' for name in ['org.protege.editor.core', 'org.protege.editor.owl'])
                with self.assertRaisesRegex(ValueError, 'crosses targets'):
                    targets.check_package(None, target, version, self.bundle(target, version, imports))
            imports = ','.join(f'{name};version="{targets.configuration(target)["host_import_range"]}";resolution:=optional'
                               for name in ['org.protege.editor.core', 'org.protege.editor.owl'])
            with self.assertRaisesRegex(ValueError, 'mandatory'):
                targets.check_package(None, target, version, self.bundle(target, version, imports))

    def test_preparing_legacy_feed_preserves_the_other_channel(self):
        plugin = self.root / 'plugin'
        plugin.mkdir()
        (plugin / 'pom.xml').write_text('<Import-Package>org.protege.editor.core.*;version="${protege.version}",'
                                       'org.protege.editor.owl.*;version="${protege.version}"</Import-Package>')
        notes = plugin / 'src/main/resources/readme.html'
        notes.parent.mkdir(parents=True)
        notes.write_text('<h1>SWRLTab</h1><h3>Version Information</h3>Previous release notes')
        other = plugin / 'update-info/protege-6/update.properties'
        other.parent.mkdir(parents=True)
        other.write_bytes(b'Frozen other channel\n')
        targets.prepare_plugin(plugin, 'protege-5', '2.1.5')
        self.assertEqual(other.read_bytes(), b'Frozen other channel\n')
        self.assertIn('[5.6.4,6.0.0)', (plugin / 'pom.xml').read_text())
        self.assertIn('/release-2.1.5/', (plugin / 'update-info/protege-5/update.properties').read_text())
        self.assertIn('Previous release notes', notes.read_text())

    def test_runtime_proof_cannot_be_reused_for_another_target_or_plugin(self):
        import hashlib
        bundle = self.root / 'central-bundle.zip'
        payload = self.bundle('protege-6', '3.0.0')
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.writestr('edu/stanford/swrl/swrltab-plugin/3.0.0/swrltab-plugin-3.0.0.jar', payload)
        manifest = {'target': 'protege-6', 'version': '3.0.0'}
        proof = dict(manifest, plugin_sha256=hashlib.sha256(payload).hexdigest(),
                     packaged_rules_and_queries=True, graphical_rules_and_queries=True)
        path = self.root / 'runtime-verification.json'
        path.write_text(json.dumps(proof))
        automation.check_runtime_proof(self.root, manifest, bundle)
        for key, value in [('target', 'protege-5'), ('version', '2.1.5'),
                           ('graphical_rules_and_queries', False), ('packaged_rules_and_queries', False),
                           ('plugin_sha256', 'f'*64)]:
            path.write_text(json.dumps(dict(proof, **{key: value})))
            with self.assertRaises(ValueError):
                automation.check_runtime_proof(self.root, manifest, bundle)


if __name__ == '__main__':
    unittest.main()
