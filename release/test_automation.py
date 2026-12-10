"""Exercise immutable candidates and interrupted-publication recovery offline."""
import importlib.util
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('automation', Path(__file__).with_name('automation.py'))
automation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(automation)


class MemoryRelease:
    def __init__(self, root):
        self.candidate = root
        self.manifest = {'version': '3.0.0', 'files': {'central-bundle.zip': 'a' * 64}}
        self.assets = {}

    def read(self, name):
        return self.assets.get(name)

    def save(self, path):
        if path.name in self.assets and self.assets[path.name] != path.read_bytes():
            raise ValueError('Refusing to overwrite state')
        self.assets[path.name] = path.read_bytes()


class BotAccessTest(unittest.TestCase):
    def setUp(self):
        self.names = {automation.OWNER + '/' + name for name in automation.CORE} | {automation.PROJECT}

    def response(self, path, payload=None):
        self.assertIsNone(payload, 'Access verification must not mutate GitHub resources')
        if path.startswith('installation/repositories'):
            return {'total_count': len(self.names),
                    'repositories': [{'full_name': name} for name in self.names]}
        if path.endswith('/actions/workflows/release.yml'):
            return {'path': '.github/workflows/release.yml', 'state': 'active'}
        return {'full_name': path.removeprefix('repos/'), 'archived': False}

    def test_scoped_token_checks_all_component_repositories_and_workflow(self):
        with patch.object(automation, 'api', side_effect=self.response) as requests:
            automation.check_access()
        self.assertEqual(requests.call_count, 7)

    def test_missing_or_extra_repository_is_rejected(self):
        for names in [self.names - {automation.OWNER + '/swrltab'}, self.names | {'protegeproject/unrelated'}]:
            self.names = names
            with patch.object(automation, 'api', side_effect=self.response):
                with self.assertRaisesRegex(ValueError, 'exactly the six'):
                    automation.check_access()
            self.setUp()

    def test_archived_component_is_rejected(self):
        def archived(path):
            result = self.response(path)
            if path == 'repos/protegeproject/swrltab-plugin':
                result['archived'] = True
            return result
        with patch.object(automation, 'api', side_effect=archived):
            with self.assertRaisesRegex(ValueError, 'archived'):
                automation.check_access()

    def test_coordinator_actions_read_failure_is_not_ignored(self):
        def denied(path):
            if path.endswith('/actions/workflows/release.yml'):
                raise ValueError('Actions access denied')
            return self.response(path)
        with patch.object(automation, 'api', side_effect=denied):
            with self.assertRaisesRegex(ValueError, 'Actions access denied'):
                automation.check_access()


class AutomationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.release = MemoryRelease(self.root)
        self.identifier = '28570f16-da32-4c14-bd2e-c1acc0782365'
        self.name = 'SWRLAPI 3.0.0 ' + 'a' * 64
        self.calls = []

    def portal(self, action, argument):
        self.calls.append((action, argument))
        if action == 'upload':
            self.assertIn('central-upload-intent.json', self.release.assets)
            return self.identifier
        if action == 'status':
            return {'deploymentName': self.name, 'deploymentState': 'PUBLISHED'}

    def test_versions_reject_snapshots_and_shell_or_path_syntax(self):
        self.assertEqual(automation.version('3.0.0'), '3.0.0')
        for value in ['3.0.0-SNAPSHOT', '../3.0.0', '3.0.0;echo bad', '3.0.0\n']:
            with self.assertRaises(ValueError):
                automation.version(value)

    def test_verification_reports_survive_the_signed_clean_build(self):
        target = self.root / 'swrlapi/target'
        reports = target / 'surefire-reports'
        reports.mkdir(parents=True)
        (reports / 'TEST-example.xml').write_bytes(b'<testsuite tests="1" failures="0"/>')
        (target / 'spotbugsXml.xml').write_bytes(b'<BugCollection/>')
        automation.retain_evidence(self.root)
        shutil.rmtree(target)
        self.assertEqual((self.root / 'evidence/swrlapi/surefire-reports/TEST-example.xml').read_bytes(),
                         b'<testsuite tests="1" failures="0"/>')
        self.assertEqual((self.root / 'evidence/swrlapi/spotbugsXml.xml').read_bytes(), b'<BugCollection/>')

    def test_candidate_run_requires_tag_trigger_and_successful_preparation(self):
        info = {'id': 123, 'repository': {'full_name': automation.PROJECT},
                'path': '.github/workflows/release.yml', 'event': 'push',
                'head_branch': 'swrlapi-3.0.0', 'conclusion': None}
        jobs = {'jobs': [{'id': 4, 'name': 'Prepare signed candidate', 'conclusion': 'success'}]}
        with patch.object(automation, 'api', return_value=jobs):
            automation.check_run(info, '123')
            # Recovery remains possible when the later publication job failed.
            automation.check_run(dict(info, conclusion='failure'), '123')
        for key, value in [('event', 'pull_request'), ('event', 'workflow_dispatch'),
                           ('head_branch', 'protege-6'), ('path', '.github/workflows/other.yml')]:
            with self.assertRaises(ValueError):
                automation.check_run(dict(info, **{key: value}), '123')
        with self.assertRaises(ValueError):
            automation.check_run(info, '124')
        for status in ['failure', 'skipped', None]:
            jobs['jobs'][0]['conclusion'] = status
            with patch.object(automation, 'api', return_value=jobs):
                with self.assertRaisesRegex(ValueError, 'preparation job did not succeed'):
                    automation.check_run(info, '123')

    def test_candidate_hashes_and_identity_are_enforced(self):
        files = {name + '.bundle' for name in automation.CORE} | {'central-bundle.zip', 'signing-key.asc', 'runtime-verification.json'}
        for name in files:
            (self.root / name).write_bytes(name.encode())
        manifest = {'version': '3.0.0', 'run_id': '123', 'workflow_sha': 'b' * 40,
                    'target': 'protege-6', 'publishable': True, 'target': 'protege-6', 'coordinator_tag': 'swrlapi-3.0.0',
                    'commits': {name: 'c' * 40 for name in automation.CORE},
                    'files': {name: automation.digest(self.root / name) for name in files}}
        automation.dump(self.root / 'manifest.json', manifest)
        automation.validate_candidate(self.root, '3.0.0', '123', 'b' * 40)
        for release, run_id, sha in [('3.0.1', '123', 'b' * 40), ('3.0.0', '124', 'b' * 40),
                                      ('3.0.0', '123', 'd' * 40)]:
            with self.assertRaises(ValueError):
                automation.validate_candidate(self.root, release, run_id, sha)
        (self.root / 'swrlapi.bundle').write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            automation.validate_candidate(self.root, '3.0.0', '123', 'b' * 40)

    def test_manual_verification_candidate_cannot_be_published(self):
        automation.dump(self.root / 'manifest.json', {
            'version': '3.0.0', 'run_id': '123', 'workflow_sha': 'b' * 40,
            'publishable': False, 'coordinator_tag': None})
        with self.assertRaisesRegex(ValueError, 'Verification candidates cannot be published'):
            automation.validate_candidate(self.root, '3.0.0', '123', 'b' * 40)

    def test_tag_and_version_must_agree(self):
        with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': 'refs/tags/swrlapi-3.0.0'}):
            self.assertEqual(automation.release_identity('3.0.0'), (True, 'swrlapi-3.0.0'))
            with self.assertRaisesRegex(ValueError, 'tag and release version differ'):
                automation.release_identity('3.0.1')
        with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': 'refs/heads/protege-6'}):
            self.assertEqual(automation.release_identity('3.0.0'), (False, None))

    def test_manifest_requires_all_exact_repository_revisions(self):
        project = self.root / 'swrlapi-project'
        directory = project / 'release/manifests'
        directory.mkdir(parents=True)
        manifest = {'schema_version': 2, 'target': 'protege-6', 'version': '3.0.0',
                    'repositories': {name: 'a' * 40 for name in automation.CORE + automation.AUX}}
        path = directory / '3.0.0.json'
        automation.dump(path, manifest)
        self.assertEqual(automation.source_manifest(project, '3.0.0'), manifest)
        for bad in [dict(manifest, version='3.0.1'),
                    dict(manifest, repositories={name: 'main' for name in automation.CORE + automation.AUX}),
                    dict(manifest, repositories={name: 'a' * 40 for name in automation.CORE})]:
            automation.dump(path, bad)
            with self.assertRaises(ValueError):
                automation.source_manifest(project, '3.0.0')

    def test_upload_intent_precedes_request_and_saved_receipt_prevents_duplicate(self):
        automation.deployment(self.release, '', self.portal, 2, lambda _: None)
        self.assertEqual([a for a, _ in self.calls].count('upload'), 1)
        self.calls.clear()
        automation.deployment(self.release, '', self.portal, 2, lambda _: None)
        self.assertNotIn('upload', [a for a, _ in self.calls])

    def test_unknown_upload_is_never_automatically_repeated(self):
        self.release.assets['central-upload-intent.json'] = b'{}'
        with self.assertRaisesRegex(ValueError, 'previous upload may have succeeded'):
            automation.deployment(self.release, '', self.portal, 2, lambda _: None)
        self.assertEqual(self.calls, [])
        automation.deployment(self.release, self.identifier, self.portal, 2, lambda _: None)
        self.assertNotIn('upload', [a for a, _ in self.calls])

    def test_recovery_id_must_identify_same_bundle(self):
        def wrong(action, argument):
            return {'deploymentName': 'another candidate', 'deploymentState': 'PUBLISHED'}
        with self.assertRaisesRegex(ValueError, 'different bytes'):
            automation.deployment(self.release, self.identifier, wrong, 2, lambda _: None)
        self.assertNotIn('central-receipt.json', self.release.assets)

    def test_only_validated_deployment_is_published(self):
        published = False
        def portal(action, argument):
            nonlocal published
            self.calls.append((action, argument))
            if action == 'upload':
                return self.identifier
            if action == 'publish':
                published = True
            if action == 'status':
                return {'deploymentName': self.name,
                        'deploymentState': 'PUBLISHED' if published else 'VALIDATED'}
        automation.deployment(self.release, '', portal, 3, lambda _: None)
        self.assertEqual([a for a, _ in self.calls].count('publish'), 1)

    def test_processing_timeout_keeps_receipt_for_resume(self):
        def portal(action, argument):
            if action == 'upload':
                return self.identifier
            return {'deploymentName': self.name, 'deploymentState': 'PUBLISHING'}
        with self.assertRaises(TimeoutError):
            automation.deployment(self.release, '', portal, 2, lambda _: None)
        self.assertIn('central-receipt.json', self.release.assets)

    def test_failed_validation_is_not_published(self):
        errors = {'edu.stanford.swrl:swrlapi:3.0.0': ['Validation explanation']}
        def portal(action, argument):
            self.calls.append((action, argument))
            if action == 'upload':
                return self.identifier
            return {'deploymentName': self.name, 'deploymentState': 'FAILED', 'errors': errors}
        with self.assertRaisesRegex(ValueError, 'validation failed'):
            automation.deployment(self.release, '', portal, 2, lambda _: None)
        self.assertNotIn('publish', [a for a, _ in self.calls])
        self.assertEqual(json.loads((self.release.candidate / 'central-validation.json').read_text()),
                         {'deploymentId': self.identifier, 'deploymentState': 'FAILED', 'errors': errors})
        self.calls.clear()
        with self.assertRaisesRegex(ValueError, 'validation failed'):
            automation.deployment(self.release, '', portal, 2, lambda _: None)
        self.assertNotIn('upload', [a for a, _ in self.calls])

    def test_conflicting_tag_stops_before_any_remote_write(self):
        info = {'id': 123, 'repository': {'full_name': automation.PROJECT},
                'path': '.github/workflows/release.yml', 'event': 'push',
                'head_branch': 'swrlapi-3.0.0', 'conclusion': None, 'head_sha': 'b' * 40}
        manifest = {'target': 'protege-6', 'coordinator_tag': 'swrlapi-3.0.0',
                    'commits': {name: 'c' * 40 for name in automation.CORE}}
        def responses(path, **kwargs):
            if '/jobs?' in path:
                return {'jobs': [{'id': 1, 'name': 'Prepare signed candidate', 'conclusion': 'success'}]}
            if '/actions/runs/' in path:
                return info
            return {'object': {'sha': 'd' * 40}}
        with patch.object(automation, 'api', side_effect=responses), \
             patch.object(automation, 'validate_candidate', return_value=manifest), \
             patch.object(automation.zipfile, 'ZipFile'), \
             patch.object(automation, 'check_package'), \
             patch.object(automation, 'check_runtime_proof'), \
             patch.object(automation.subprocess, 'run') as commands:
            with self.assertRaisesRegex(ValueError, 'Conflicting release tag'):
                automation.publish(self.root, '3.0.0', '123', '')
            self.assertFalse(any(c.args[0][0] == 'git' for c in commands.call_args_list))

    def test_existing_release_assets_cannot_be_replaced(self):
        state = automation.Release(self.root, self.release.manifest)
        state.info = {'id': 42}
        path = self.root / 'swrltab-plugin-3.0.0.jar'
        path.write_bytes(b'new bytes')
        with patch.object(automation, 'api', return_value={
                'id': 42, 'assets': [{'name': path.name, 'id': 99}]}), \
             patch.object(automation.subprocess, 'check_output', return_value=b'old bytes'), \
             patch.object(automation.subprocess, 'run') as commands:
            with self.assertRaisesRegex(ValueError, 'Refusing to replace release asset'):
                state.save(path)
            commands.assert_not_called()

    def test_draft_hidden_from_tag_lookup_is_reused_with_its_receipt(self):
        state = automation.Release(self.root, self.release.manifest)
        draft = {'id': 42, 'tag_name': state.tag, 'draft': True, 'body': state.marker,
                 'assets': [{'name': 'central-receipt.json', 'id': 99}]}
        first = [{'tag_name': 'old-' + str(i)} for i in range(100)]
        with patch.object(automation, 'api', side_effect=[None, first, [draft], draft]) as requests, \
             patch.object(automation.subprocess, 'check_output', return_value=b'{"deploymentId":"saved"}'):
            state.draft()
            self.assertEqual(state.info['id'], 42)
            self.assertEqual(json.loads(state.read('central-receipt.json')), {'deploymentId': 'saved'})
        self.assertTrue(all(len(call.args) == 1 for call in requests.call_args_list),
                        'Recovery must not create a second draft')
        self.assertIn('page=2', requests.call_args_list[2].args[0])

    def test_duplicate_drafts_are_rejected_before_creating_or_uploading(self):
        state = automation.Release(self.root, self.release.manifest)
        draft = {'id': 42, 'tag_name': state.tag, 'body': state.marker}
        with patch.object(automation, 'api', side_effect=[None, [draft, dict(draft, id=43)]]) as requests:
            with self.assertRaisesRegex(ValueError, 'Multiple releases'):
                state.draft()
        self.assertEqual(requests.call_count, 2)

    def test_draft_for_other_candidate_is_rejected(self):
        state = automation.Release(self.root, self.release.manifest)
        draft = {'id': 42, 'tag_name': state.tag, 'body': 'Different candidate'}
        with patch.object(automation, 'api', side_effect=[None, [draft]]) as requests:
            with self.assertRaisesRegex(ValueError, 'different candidate'):
                state.draft()
        self.assertEqual(requests.call_count, 2)

    def test_all_source_bundles_are_checked_before_any_tag_is_pushed(self):
        info = {'id': 123, 'repository': {'full_name': automation.PROJECT},
                'path': '.github/workflows/release.yml', 'event': 'push',
                'head_branch': 'swrlapi-3.0.0', 'head_sha': 'b' * 40}
        manifest = {'target': 'protege-6', 'coordinator_tag': 'swrlapi-3.0.0',
                    'commits': {name: 'c' * 40 for name in automation.CORE}}
        def responses(path, **kwargs):
            if '/jobs?' in path:
                return {'jobs': [{'id': 1, 'name': 'Prepare signed candidate', 'conclusion': 'success'}]}
            return info if '/actions/runs/' in path else None
        def commit(*args, cwd):
            return 'd' * 40 if cwd.name == automation.CORE[-1] else 'c' * 40
        with patch.object(automation, 'api', side_effect=responses), \
             patch.object(automation, 'validate_candidate', return_value=manifest), \
             patch.object(automation.zipfile, 'ZipFile'), \
             patch.object(automation, 'check_package'), \
             patch.object(automation, 'check_runtime_proof'), \
             patch.object(automation, 'run', side_effect=commit), \
             patch.object(automation.subprocess, 'run') as commands:
            with self.assertRaisesRegex(ValueError, 'Git bundle differs: swrltab'):
                automation.publish(self.root, '3.0.0', '123', '')
            self.assertFalse(any('push' in c.args[0] for c in commands.call_args_list))


class PreparationTest(unittest.TestCase):
    def test_preparation_freezes_real_poms_metadata_and_commits_without_remote_writes(self):
        workspace = automation.SCRIPT.parents[1]
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            fixtures, target = base / 'fixtures', base / 'workspace'
            target.mkdir()
            for name in ('swrlapi-project',) + automation.CORE + automation.AUX:
                repo = fixtures / name
                repo.mkdir(parents=True)
                (repo / 'pom.xml').write_bytes((workspace / name / 'pom.xml').read_bytes())
                if name == 'swrltab-plugin':
                    for relative in ['src/main/resources/readme.html',
                                     'update-info/protege-6/update.properties.template',
                                     'update-info/protege-5/update.properties']:
                        path = repo / relative
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes((workspace / name / relative).read_bytes())
                subprocess.run(['git', 'init', '-q', '-b', 'protege-6', str(repo)], check=True)
                subprocess.run(['git', 'add', '.'], cwd=repo, check=True)
                subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                                'commit', '-qm', 'Fixture'], cwd=repo, check=True)
            pins = {name: automation.run('git', 'rev-parse', 'HEAD', cwd=fixtures / name)
                    for name in automation.CORE + automation.AUX}
            # The selected source remains the old commit after a branch advances.
            later = fixtures / 'swrlapi/fixture-source.txt'
            later.write_text('This later branch content must not enter the release')
            subprocess.run(['git', 'add', 'fixture-source.txt'], cwd=later.parent, check=True)
            subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                            'commit', '-qm', 'Later branch change'], cwd=later.parent, check=True)
            path = fixtures / 'swrlapi-project/release/manifests/3.0.0.json'
            path.parent.mkdir(parents=True)
            automation.dump(path, {'schema_version': 2, 'target': 'protege-6', 'version': '3.0.0', 'repositories': pins})
            subprocess.run(['git', 'add', 'release/manifests/3.0.0.json'], cwd=fixtures / 'swrlapi-project', check=True)
            subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                            'commit', '-qm', 'Pin release sources'], cwd=fixtures / 'swrlapi-project', check=True)
            subprocess.run(['git', 'clone', '-q', str(fixtures / 'swrlapi-project'),
                            str(target / 'swrlapi-project')], check=True)
            original = subprocess.run
            def local_sources(args, **kwargs):
                if args[:4] == ['git', 'remote', 'add', 'origin']:
                    args = list(args)
                    name = args[-1].rsplit('/', 1)[-1].removesuffix('.git')
                    args[-1] = str(fixtures / name)
                return original(args, **kwargs)
            coordinator_sha = automation.run('git', 'rev-parse', 'HEAD', cwd=target / 'swrlapi-project')
            subprocess.run(['git', 'checkout', '--detach'], cwd=target / 'swrlapi-project', check=True)
            subprocess.run(['git', 'branch', '-d', 'protege-6'], cwd=target / 'swrlapi-project', check=True)
            with patch.object(automation.subprocess, 'run', side_effect=local_sources), \
                 patch.object(automation, 'api', return_value=None), \
                 patch.dict(os.environ, {'GITHUB_RUN_ID': '123', 'GITHUB_SHA': coordinator_sha,
                                         'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': 'refs/tags/swrlapi-3.0.0'}):
                automation.prepare(target, '3.0.0')
            manifest = json.loads((target / 'candidate/manifest.json').read_text())
            self.assertEqual(set(manifest['commits']), set(automation.CORE))
            self.assertTrue(manifest['publishable'])
            self.assertEqual({name: manifest['bases'][name] for name in pins}, pins)
            self.assertFalse((target / 'swrlapi/fixture-source.txt').exists())
            for name in automation.CORE:
                self.assertTrue((target / ('candidate/' + name + '.bundle')).is_file())
                self.assertNotEqual(manifest['commits'][name], manifest['bases'][name])
                self.assertEqual(automation.run('git', 'status', '--porcelain', cwd=target / name), '')
                restored = base / ('restore-' + name)
                subprocess.run(['git', 'init', '-q', '--bare', str(restored)], check=True)
                subprocess.run(['git', 'fetch', str(target / ('candidate/' + name + '.bundle')), 'HEAD'],
                               cwd=restored, check=True)
                self.assertEqual(automation.run('git', 'rev-parse', 'FETCH_HEAD', cwd=restored), manifest['commits'][name])
            plugin = target / 'swrltab-plugin'
            self.assertIn('version=3.0.0', (plugin / 'update-info/protege-6/update.properties').read_text())
            self.assertNotIn('development build', (plugin / 'src/main/resources/readme.html').read_text())
            self.assertEqual((plugin / 'update-info/protege-5/update.properties').read_bytes(),
                             (fixtures / 'swrltab-plugin/update-info/protege-5/update.properties').read_bytes())


class GitHubManifestTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name) / 'swrlapi-project'
        self.project.mkdir()
        self.revisions = {name: format(i, '040x') for i, name in enumerate(automation.CORE + automation.AUX, 1)}
        self.path = self.project / 'release/manifests/3.0.0.json'

    def response(self, path):
        name = path.split('/')[2]
        return {'sha': self.revisions[name]}

    def test_manifest_uses_github_without_any_component_checkout(self):
        with patch.object(automation, 'api', side_effect=self.response) as github, \
             patch.object(automation, 'run', side_effect=AssertionError('Local Git must not be used')):
            automation.write_source_manifest(self.project, '3.0.0', target='protege-6')
        manifest = automation.source_manifest(self.project, '3.0.0')
        self.assertEqual(manifest['repositories'], self.revisions)
        self.assertEqual([c.args[0] for c in github.call_args_list],
                         [f'repos/protegeproject/{name}/commits/protege-6' for name in automation.CORE + automation.AUX])
        self.assertEqual(list(self.project.parent.iterdir()), [self.project])

    def test_named_branch_is_encoded_for_the_api(self):
        with patch.object(automation, 'api', side_effect=self.response) as github:
            automation.write_source_manifest(self.project, '3.0.0', target='protege-6', branch='release/candidate')
        self.assertTrue(all(c.args[0].endswith('/commits/release%2Fcandidate') for c in github.call_args_list))

    def test_specific_refs_are_resolved_to_full_commits_with_defaults_for_others(self):
        refs = automation.parse_refs(['swrlapi=abc1234', 'swrltab-plugin=release/selected'])
        def response(path):
            if path.endswith('/abc1234'):
                return {'sha': 'a' * 40}
            if path.endswith('/release%2Fselected'):
                return {'sha': 'b' * 40}
            return self.response(path)
        with patch.object(automation, 'api', side_effect=response) as github:
            automation.write_source_manifest(self.project, '3.0.0', target='protege-6', refs=refs)
        expected = dict(self.revisions, swrlapi='a' * 40, **{'swrltab-plugin': 'b' * 40})
        self.assertEqual(automation.source_manifest(self.project, '3.0.0')['repositories'], expected)
        self.assertEqual(sum(c.args[0].endswith('/commits/protege-6') for c in github.call_args_list), 5)

    def test_repository_overrides_reject_typos_empty_values_and_duplicates(self):
        for refs in [['swrlapi'], ['unknown=abc1234'], ['swrlapi='], ['swrlapi= '],
                     ['swrlapi=abc1234', 'swrlapi=def5678']]:
            with self.assertRaises(ValueError):
                automation.parse_refs(refs)

    def test_override_lookup_failure_leaves_existing_manifest_unchanged(self):
        with patch.object(automation, 'api', side_effect=self.response):
            automation.write_source_manifest(self.project, '3.0.0', target='protege-6')
        before = self.path.read_bytes()
        with patch.object(automation, 'api', side_effect=ValueError('Selected commit not found')):
            with self.assertRaisesRegex(ValueError, 'Selected commit not found'):
                automation.write_source_manifest(self.project, '3.0.0', target='protege-6', refs={'swrlapi': 'missing'})
        self.assertEqual(self.path.read_bytes(), before)

    def test_failed_lookup_does_not_write_a_partial_manifest(self):
        with patch.object(automation, 'api', side_effect=[{'sha': 'a' * 40}, ValueError('GitHub lookup failed')]):
            with self.assertRaisesRegex(ValueError, 'GitHub lookup failed'):
                automation.write_source_manifest(self.project, '3.0.0', target='protege-6')
        self.assertFalse(self.path.exists())

    def test_invalid_github_commit_is_rejected(self):
        with patch.object(automation, 'api', return_value={'sha': 'main'}):
            with self.assertRaisesRegex(ValueError, 'invalid commit'):
                automation.write_source_manifest(self.project, '3.0.0', target='protege-6')
        self.assertFalse(self.path.exists())

    def test_existing_manifest_is_not_replaced_by_changed_branch_heads(self):
        with patch.object(automation, 'api', side_effect=self.response):
            automation.write_source_manifest(self.project, '3.0.0', target='protege-6')
            before = self.path.read_bytes()
            automation.write_source_manifest(self.project, '3.0.0', target='protege-6')
            self.revisions['swrlapi'] = 'f' * 40
            with self.assertRaisesRegex(ValueError, 'existing source manifest differs'):
                automation.write_source_manifest(self.project, '3.0.0', target='protege-6')
        self.assertEqual(self.path.read_bytes(), before)


class LocalManifestTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'swrlapi-project'
        self.project.mkdir()
        self.expected = {}
        for name in automation.CORE + automation.AUX:
            repo = self.root / name
            subprocess.run(['git', 'init', '-q', '-b', 'local-testing', str(repo)], check=True)
            (repo / 'code.txt').write_text(name)
            subprocess.run(['git', 'add', 'code.txt'], cwd=repo, check=True)
            self.commit(repo, 'Initial code')
            self.expected[name] = automation.run('git', 'rev-parse', 'HEAD', cwd=repo)

    def commit(self, repo, message):
        subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                        'commit', '-qm', message], cwd=repo, check=True)

    def github(self, path, **kwargs):
        return {'sha': path.rsplit('/', 1)[-1]}

    def test_local_mode_uses_checked_out_commits_including_detached_head(self):
        repo = self.root / 'swrlapi'
        (repo / 'code.txt').write_text('Later code on branch')
        subprocess.run(['git', 'add', 'code.txt'], cwd=repo, check=True)
        self.commit(repo, 'Advance branch')
        subprocess.run(['git', 'checkout', '-q', '--detach', self.expected['swrlapi']], cwd=repo, check=True)
        with patch.object(automation, 'api', side_effect=self.github) as github:
            automation.write_source_manifest(self.project, '3.0.0', target='protege-6', local_workspace=self.root)
        self.assertEqual(automation.source_manifest(self.project, '3.0.0')['repositories'], self.expected)
        self.assertEqual([c.args[0].rsplit('/', 1)[-1] for c in github.call_args_list], list(self.expected.values()))

    def test_local_override_is_resolved_before_checking_github(self):
        repo = self.root / 'swrlapi'
        subprocess.run(['git', 'tag', 'selected-code'], cwd=repo, check=True)
        (repo / 'code.txt').write_text('Later code')
        subprocess.run(['git', 'add', 'code.txt'], cwd=repo, check=True)
        self.commit(repo, 'Later code')
        with patch.object(automation, 'api', side_effect=self.github):
            automation.write_source_manifest(self.project, '3.0.0', target='protege-6', refs={'swrlapi': 'selected-code'}, local_workspace=self.root)
        self.assertEqual(automation.source_manifest(self.project, '3.0.0')['repositories'], self.expected)

    def test_dirty_checkout_stops_before_any_github_lookup(self):
        (self.root / 'swrltab/uncommitted.txt').write_text('Work in progress')
        with patch.object(automation, 'api') as github:
            with self.assertRaisesRegex(ValueError, 'Commit local changes'):
                automation.write_source_manifest(self.project, '3.0.0', target='protege-6', local_workspace=self.root)
            github.assert_not_called()
        self.assertFalse((self.project / 'release/manifests/3.0.0.json').exists())

    def test_missing_local_checkout_stops_before_lookup(self):
        shutil.rmtree(self.root / 'swrltab')
        with patch.object(automation, 'api') as github:
            with self.assertRaisesRegex(ValueError, 'Missing local checkout'):
                automation.write_source_manifest(self.project, '3.0.0', target='protege-6', local_workspace=self.root)
            github.assert_not_called()

    def test_local_commit_must_be_available_on_github(self):
        with patch.object(automation, 'api', return_value=None):
            with self.assertRaisesRegex(ValueError, 'push it first'):
                automation.write_source_manifest(self.project, '3.0.0', target='protege-6', local_workspace=self.root)
        self.assertFalse((self.project / 'release/manifests/3.0.0.json').exists())

    def test_local_workspace_and_github_branch_cannot_be_combined(self):
        with self.assertRaisesRegex(ValueError, 'cannot be combined'):
            automation.write_source_manifest(self.project, '3.0.0', target='protege-6', branch='protege-6', local_workspace=self.root)


if __name__ == '__main__':
    unittest.main()
