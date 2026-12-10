#!/usr/bin/env python3
"""Prepare immutable release candidates and publish their verified bytes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

CORE = ('swrlapi-parent', 'swrlapi', 'swrlapi-drools-engine', 'swrltab-plugin', 'swrltab')
AUX = ('swrlapi-example', 'swrlapi-integration-tests')
OWNER = 'protegeproject'
PROJECT = OWNER + '/swrlapi-project'
SCRIPT = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT))
from targets import configuration, repositories, check_sources, prepare_plugin, check_package


def require(condition, message):
    if not condition:
        raise ValueError(message)


def version(value):
    require(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', value) is not None, 'Expected a release version x.y.z')
    return value


def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def api(path, payload=None, missing=False):
    command = ['gh', 'api', path]
    if payload is not None:
        command += ['--input', '-']
    result = subprocess.run(command, input=json.dumps(payload) if payload is not None else None,
                            capture_output=True, text=True)
    if missing and result.returncode and '(HTTP 404)' in result.stderr:
        return None
    require(result.returncode == 0, 'GitHub API request failed: ' + path)
    return json.loads(result.stdout)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n')


def check_access():
    expected = {OWNER + '/' + name for name in CORE} | {PROJECT}
    accessible = api('installation/repositories?per_page=100')
    require(accessible.get('total_count') == len(expected)
            and {repo['full_name'] for repo in accessible['repositories']} == expected,
            'Organization bot token must be scoped to exactly the six SWRL repositories')
    for name in CORE:
        info = api(f'repos/{OWNER}/{name}')
        require(info.get('full_name') == OWNER + '/' + name and info.get('archived') is False,
                'Release repository is unavailable or archived: ' + name)
    workflow = api(f'repos/{PROJECT}/actions/workflows/release.yml')
    require(workflow.get('path') == '.github/workflows/release.yml' and workflow.get('state') == 'active',
            'Organization bot cannot read the coordinator release workflow')
    print('PASS: scoped organization bot can access all release repositories and coordinator workflow')


def check_run(info, run_id):
    require(str(info['id']) == str(run_id) and info['repository']['full_name'] == PROJECT,
            'Candidate must come from this repository')
    require(info['path'] == '.github/workflows/release.yml' and info['event'] == 'push'
            and re.fullmatch(r'swrlapi-[0-9]+\.[0-9]+\.[0-9]+', info['head_branch']) is not None,
            'Expected the coordinator tag release workflow; manual verification runs cannot publish')
    # The publish job runs before its containing workflow has concluded. Recovery
    # also accepts a failed publication, but always requires successful preparation.
    jobs = api(f'repos/{PROJECT}/actions/runs/{run_id}/jobs?filter=all&per_page=100')['jobs']
    prepared = [j for j in jobs if j['name'] == 'Prepare signed candidate']
    require(bool(prepared) and max(prepared, key=lambda j: j['id'])['conclusion'] == 'success',
            'The candidate preparation job did not succeed')


def source_manifest(project, release):
    path = project / 'release/manifests' / (version(release) + '.json')
    manifest = json.loads(path.read_text())
    require(manifest.get('schema_version') == 2 and manifest.get('version') == release,
            'Source manifest version does not match the release')
    configuration(manifest.get('target'), release)
    require(set(manifest.get('repositories', {})) == set(repositories(manifest['target'])),
            'Source manifest must pin every component and test repository for its target')
    require(all(isinstance(sha, str) and re.fullmatch(r'[0-9a-f]{40}', sha)
                for sha in manifest['repositories'].values()), 'Source manifest requires full commit SHAs')
    return manifest


def parse_refs(values):
    refs = {}
    for value in values:
        name, separator, ref = value.partition('=')
        require(separator and name in CORE + AUX + ('swrlapi-builtin-library-example',) and ref.strip() == ref and bool(ref),
                'Expected --ref REPOSITORY=REF for a SWRL component or test repository')
        require(name not in refs, 'Repository specified more than once: ' + name)
        refs[name] = ref
    return refs


def write_source_manifest(project, release, branch=None, refs=None, local_workspace=None, *, target=None):
    config = configuration(target, release)
    names = repositories(target)
    require(not (branch and local_workspace), '--branch and --local-workspace cannot be combined')
    branch = branch or config['branch']
    require(not branch.startswith('-'), 'Expected a source branch')
    refs = refs or {}
    require(set(refs).issubset(names), 'Unknown repository override')
    local = {}
    if local_workspace is not None:
        for name in names:
            repo = local_workspace.resolve() / name
            require(repo.is_dir(), 'Missing local checkout: ' + str(repo))
            top = Path(run('git', 'rev-parse', '--show-toplevel', cwd=repo)).resolve()
            require(top == repo.resolve(), 'Expected a repository checkout at ' + str(repo))
            require(not run('git', 'status', '--porcelain', cwd=repo), 'Commit local changes before generating the manifest: ' + name)
            local[name] = run('git', 'rev-parse', '--verify', '--end-of-options',
                              refs.get(name, 'HEAD') + '^{commit}', cwd=repo)
    revisions = {}
    for name in names:
        ref = local[name] if local_workspace is not None else refs.get(name, branch)
        path = f'repos/{OWNER}/{name}/commits/{urllib.parse.quote(ref, safe="")}'
        commit = api(path, missing=True) if local_workspace is not None else api(path)
        require(commit is not None, 'Selected local commit is not available on GitHub; push it first: ' + name)
        sha = commit.get('sha')
        require(isinstance(sha, str) and re.fullmatch(r'[0-9a-f]{40}', sha),
                'GitHub returned an invalid commit for ' + name)
        require(local_workspace is None or sha == ref,
                'Push the selected local commit to its GitHub repository before releasing: ' + name)
        revisions[name] = sha
        print(name, sha)
    path = project / 'release/manifests' / (release + '.json')
    value = {'schema_version': 2, 'version': release, 'target': target, 'repositories': revisions}
    path.parent.mkdir(parents=True, exist_ok=True)
    require(not path.exists() or json.loads(path.read_text()) == value,
            'An existing source manifest differs; review it before changing the release inputs')
    dump(path, value)
    print('Review and commit', path, 'before creating swrlapi-' + release)


def release_identity(release):
    version(release)
    event, ref = os.environ.get('GITHUB_EVENT_NAME'), os.environ.get('GITHUB_REF')
    if event == 'push':
        require(ref == 'refs/tags/swrlapi-' + release, 'Coordinator tag and release version differ')
        return True, 'swrlapi-' + release
    require(event == 'workflow_dispatch' and ref in {'refs/heads/protege-6', 'refs/heads/development'},
            'Expected a coordinator tag or manual verification on protege-6 or development')
    return False, None


def test_signing_key():
    require(os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch',
            'Disposable signing keys are only for non-publishing verification runs')
    home = os.environ.get('GNUPGHOME', '')
    require(bool(home) and Path(home).is_absolute() and Path(home).is_dir()
            and not any(Path(home).iterdir()), 'Verification signing requires a fresh isolated GNUPGHOME')
    subprocess.run(['gpg', '--batch', '--generate-key'], check=True, text=True, input='''Key-Type: RSA
Key-Length: 2048
Key-Usage: sign
Name-Real: SWRLAPI workflow verification only
Name-Email: release-test@example.invalid
Expire-Date: 1d
%no-protection
%commit
''')


def prepare(root, release):
    publishable, tag = release_identity(release)
    bases = {}
    project = root / 'swrlapi-project'
    sources = source_manifest(project, release)
    target_name = sources['target']
    config = configuration(target_name, release)
    require(run('git', 'rev-parse', 'HEAD', cwd=project) == os.environ['GITHUB_SHA'],
            'Coordinator checkout differs from the triggering workflow revision')
    # Use a fresh local branch for version preparation. Existing compatibility
    # branches may have advanced beyond the coordinator tag and must not be used.
    branch = 'swrlapi-release-source'
    subprocess.run(['git', 'switch', '-c', branch, os.environ['GITHUB_SHA']], cwd=project, check=True)
    for name in repositories(target_name):
        target = root / name
        require(not target.exists(), 'Sibling checkout already exists: ' + name)
        subprocess.run(['git', 'init', '-q', str(target)], check=True)
        subprocess.run(['git', 'remote', 'add', 'origin', f'https://github.com/{OWNER}/{name}.git'],
                       cwd=target, check=True)
        sha = sources['repositories'][name]
        # Keep ancestry so the exported Git bundle is self-contained on publication.
        subprocess.run(['git', 'fetch', 'origin', sha], cwd=target, check=True)
        subprocess.run(['git', 'checkout', '-b', branch, 'FETCH_HEAD'], cwd=target, check=True)
        require(run('git', 'rev-parse', 'HEAD', cwd=target) == sha, 'Pinned checkout differs: ' + name)
    for name in ('swrlapi-project',) + repositories(target_name):
        repo = root / name
        require(not run('git', 'status', '--porcelain', cwd=repo), 'Dirty source checkout: ' + name)
        bases[name] = run('git', 'rev-parse', 'HEAD', cwd=repo)
    for name in CORE:
        require(api(f'repos/{OWNER}/{name}/git/ref/tags/release-{release}', missing=True) is None,
                'Release tag already exists: ' + name)
    check_sources(root, target_name)
    subprocess.run([sys.executable, str(SCRIPT / 'set-version.py'), release,
                    '--branch', branch, '--workspace', str(root)], check=True)
    metadata = prepare_plugin(root / 'swrltab-plugin', target_name, release)
    output = root / 'candidate'
    output.mkdir()
    commits = {}
    for name in CORE:
        repo = root / name
        paths = ['pom.xml']
        if name == 'swrltab-plugin':
            paths += metadata
        subprocess.run(['git', 'add', '--', *paths], cwd=repo, check=True)
        subprocess.run(['git', '-c', 'user.name=github-actions[bot]',
                        '-c', 'user.email=41898282+github-actions[bot]@users.noreply.github.com',
                        'commit', '-m', f'Prepare release {release}'], cwd=repo, check=True)
        commits[name] = run('git', 'rev-parse', 'HEAD', cwd=repo)
        subprocess.run(['git', 'bundle', 'create', str(output / (name + '.bundle')), 'HEAD'],
                       cwd=repo, check=True)
    dump(output / 'manifest.json', {'target': target_name, 'version': release, 'run_id': os.environ['GITHUB_RUN_ID'],
                                  'workflow_sha': os.environ['GITHUB_SHA'],
                                  'source_manifest_sha256': digest(project / 'release/manifests' / (release + '.json')),
                                  'publishable': publishable, 'coordinator_tag': tag,
                                  'bases': bases, 'commits': commits})
    if 'GITHUB_OUTPUT' in os.environ:
        with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
            stream.write('version=' + release + '\n')
            stream.write('target=' + target_name + '\n')
            for key in ('profiles', 'host_version', 'owlapi_version'):
                stream.write(key + '=' + config[key] + '\n')


def seal(root, candidate):
    manifest = json.loads((candidate / 'manifest.json').read_text())
    for name, commit in manifest['commits'].items():
        repo = root / name
        require(run('git', 'rev-parse', 'HEAD', cwd=repo) == commit
                and not run('git', 'status', '--porcelain', cwd=repo), 'Release sources changed: ' + name)
    configuration(manifest.get('target'), manifest['version'])
    check_sources(root, manifest['target'])
    check_package(root / 'swrltab-plugin', manifest['target'], manifest['version'])
    source = root / 'swrlapi-parent/target/central-publishing/central-bundle.zip'
    (candidate / 'central-bundle.zip').write_bytes(source.read_bytes())
    check_runtime_proof(candidate, manifest, source)
    keys = subprocess.check_output(['gpg', '--batch', '--armor', '--export'])
    require(bool(keys), 'No signing public key exported')
    (candidate / 'signing-key.asc').write_bytes(keys)
    manifest['files'] = {p.name: digest(p) for p in candidate.iterdir() if p.name != 'manifest.json'}
    dump(candidate / 'manifest.json', manifest)


def retain_evidence(root):
    # The subsequent signed clean/deploy rebuild removes module test reports.
    for name in CORE + AUX + ('swrlapi-builtin-library-example',):
        target = root / name / 'target'
        output = root / 'evidence' / name
        for reports in ('surefire-reports', 'failsafe-reports'):
            if (target / reports).is_dir():
                shutil.copytree(target / reports, output / reports, dirs_exist_ok=True)
        if (target / 'spotbugsXml.xml').is_file():
            output.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target / 'spotbugsXml.xml', output / 'spotbugsXml.xml')


def validate_candidate(candidate, release, run_id, workflow_sha):
    m = json.loads((candidate / 'manifest.json').read_text())
    require(m['version'] == version(release) and str(m['run_id']) == str(run_id)
            and m['workflow_sha'] == workflow_sha, 'Candidate identity differs from the verified workflow run')
    require(m.get('publishable') is True and m.get('coordinator_tag') == 'swrlapi-' + release,
            'Verification candidates cannot be published')
    configuration(m.get('target'), release)
    require(set(m['commits']) == set(CORE), 'Expected exactly five release commits')
    expected = {name + '.bundle' for name in CORE} | {'central-bundle.zip', 'signing-key.asc', 'runtime-verification.json'}
    require(set(m['files']) == expected, 'Unexpected candidate files')
    require(all(re.fullmatch(r'[0-9a-f]{40}', s) for s in m['commits'].values()), 'Invalid commit identity')
    for name, checksum in m['files'].items():
        require(digest(candidate / name) == checksum, 'Candidate checksum mismatch: ' + name)
    return m


def check_runtime_proof(candidate, manifest, bundle):
    proof = json.loads((candidate / 'runtime-verification.json').read_text())
    require(proof.get('target') == manifest['target'] and proof.get('version') == manifest['version']
            and proof.get('packaged_rules_and_queries') is True
            and proof.get('graphical_rules_and_queries') is True, 'Missing matching runtime verification')
    version = manifest['version']
    with zipfile.ZipFile(bundle) as archive:
        payload = archive.read(f'edu/stanford/swrl/swrltab-plugin/{version}/swrltab-plugin-{version}.jar')
    require(hashlib.sha256(payload).hexdigest() == proof.get('plugin_sha256'),
            'Runtime-tested plugin differs from the signed candidate')


class Release:
    """Use a draft plugin release as durable upload state across workflow retries."""
    def __init__(self, candidate, manifest):
        self.candidate, self.manifest = candidate, manifest
        self.tag = 'release-' + manifest['version']
        self.repo = OWNER + '/swrltab-plugin'
        self.marker = 'SWRLAPI candidate sha256:' + manifest['files']['central-bundle.zip']
        self.info = None

    def draft(self):
        self.info = api(f'repos/{self.repo}/releases/tags/{self.tag}', missing=True)
        if self.info is None:
            # GitHub's tag lookup excludes drafts; receipts live on the draft.
            matches, page = [], 1
            while True:
                entries = api(f'repos/{self.repo}/releases?per_page=100&page={page}')
                matches.extend(entry for entry in entries if entry['tag_name'] == self.tag)
                if len(entries) < 100:
                    break
                page += 1
            require(len(matches) <= 1, 'Multiple releases use this candidate tag; inspect saved receipts')
            if matches:
                self.info = matches[0]
        if self.info is None:
            self.info = api(f'repos/{self.repo}/releases', {
                'tag_name': self.tag, 'name': 'SWRLTab ' + self.manifest['version'], 'draft': True,
                'body': (f"{configuration(self.manifest['target'])['name']} only. "
                         f"OWLAPI {configuration(self.manifest['target'])['owlapi_version']}; "
                         f"tested with {configuration(self.manifest['target'])['host_version']} on JDK 17.\n\n<!-- {self.marker} -->")})
        require(self.marker in (self.info.get('body') or ''), 'Existing release belongs to a different candidate')

    def read(self, name):
        self.info = api(f'repos/{self.repo}/releases/{self.info["id"]}')
        entries = [a for a in self.info['assets'] if a['name'] == name]
        require(len(entries) <= 1, 'Duplicate release asset: ' + name)
        if not entries:
            return None
        return subprocess.check_output(['gh', 'api', '-H', 'Accept: application/octet-stream',
                                        f'repos/{self.repo}/releases/assets/{entries[0]["id"]}'])

    def save(self, path):
        prior = self.read(path.name)
        if prior is not None:
            require(prior == path.read_bytes(), 'Refusing to replace release asset: ' + path.name)
            return
        subprocess.run(['gh', 'release', 'upload', self.tag, str(path), '--repo', self.repo], check=True)


def deployment(release, deployment_id, portal, wait, pause):
    """Persist intent before upload; uncertain uploads require explicit recovery."""
    output = release.candidate
    receipt = release.read('central-receipt.json')
    intent = release.read('central-upload-intent.json')
    expected = 'SWRLAPI ' + release.manifest['version'] + ' ' + release.manifest['files']['central-bundle.zip']
    if receipt is not None:
        identifier = json.loads(receipt)['deploymentId']
        require(not deployment_id or identifier == deployment_id, 'Recovery ID conflicts with the saved receipt')
    elif deployment_id:
        identifier = str(uuid.UUID(deployment_id))
        state = portal('status', identifier)
        require(state.get('deploymentName') == expected, 'Recovery deployment belongs to different bytes')
    else:
        require(intent is None, 'A previous upload may have succeeded. Recover its deployment ID from Central; do not upload again.')
        path = output / 'central-upload-intent.json'
        dump(path, {'deploymentName': expected})
        release.save(path)
        identifier = portal('upload', expected)
    path = output / 'central-receipt.json'
    # A recovered ID must be checked before it becomes the persistent receipt.
    state = portal('status', identifier)
    require(state.get('deploymentName') == expected, 'Central deployment differs from this candidate')
    if receipt is None:
        dump(path, {'deploymentId': identifier})
        release.save(path)
    requested = False
    for _ in range(wait):
        state = portal('status', identifier)
        require(state.get('deploymentName') == expected, 'Central deployment identity changed')
        status = state.get('deploymentState')
        print('Central deployment:', identifier, status, flush=True)
        if status == 'PUBLISHED':
            return identifier
        if status == 'FAILED':
            details = {'deploymentId': identifier, 'deploymentState': status, 'errors': state.get('errors', {})}
            dump(output / 'central-validation.json', details)
            print('Central validation errors:', json.dumps(details['errors']), flush=True)
        require(status in {'PENDING', 'VALIDATING', 'VALIDATED', 'PUBLISHING'}, 'Central validation failed; inspect the Portal')
        if status == 'VALIDATED' and not requested:
            portal('publish', identifier)
            requested = True
        pause(10)
    raise TimeoutError('Central is still processing. Resume the same candidate; its deployment receipt has been saved.')


def publish(candidate, release, run_id, deployment_id):
    require(run_id.isdecimal(), 'Expected a numeric run ID')
    info = api(f'repos/{PROJECT}/actions/runs/{run_id}')
    check_run(info, run_id)
    m = validate_candidate(candidate, release, run_id, info['head_sha'])
    require(info['head_branch'] == m['coordinator_tag'], 'Candidate tag differs from the workflow run')
    subprocess.run(['gpg', '--batch', '--import', str(candidate / 'signing-key.asc')], check=True)
    subprocess.run([sys.executable, str(SCRIPT / 'verify-bundle.py'),
                    str(candidate / 'central-bundle.zip'), release, '--target', m['target']], check=True)
    check_runtime_proof(candidate, m, candidate / 'central-bundle.zip')
    with zipfile.ZipFile(candidate / 'central-bundle.zip') as archive:
        entry = f'edu/stanford/swrl/swrltab-plugin/{release}/swrltab-plugin-{release}.jar'
        check_package(None, m['target'], release, archive.read(entry))
    tag = 'release-' + release
    # Check every existing tag before making the first remote change.
    for name in CORE:
        prior = api(f'repos/{OWNER}/{name}/git/ref/tags/{tag}', missing=True)
        require(prior is None or prior['object']['sha'] == m['commits'][name], 'Conflicting release tag: ' + name)
    repos = candidate / 'repositories'
    repos.mkdir(exist_ok=True)
    for name in CORE:
        repo = repos / name
        if not repo.exists():
            subprocess.run(['git', 'init', '--bare', str(repo)], check=True)
        subprocess.run(['git', 'fetch', str(candidate / (name + '.bundle')), 'HEAD'], cwd=repo, check=True)
        require(run('git', 'rev-parse', 'FETCH_HEAD', cwd=repo) == m['commits'][name], 'Git bundle differs: ' + name)
    # Validate every source bundle before creating the first remote tag.
    for name in CORE:
        repo = repos / name
        subprocess.run(['git', '-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential',
                        'push', f'https://github.com/{OWNER}/{name}.git',
                        m['commits'][name] + ':refs/tags/' + tag], cwd=repo, check=True)
    state = Release(candidate, m)
    state.draft()

    def portal(action, argument):
        command = [sys.executable, str(SCRIPT / 'portal.py'), action]
        if action == 'upload':
            receipt = candidate / 'upload-response.json'
            subprocess.run(command + [str(candidate / 'central-bundle.zip'), '--name', argument,
                                      '--receipt', str(receipt)], check=True)
            return json.loads(receipt.read_text())['deploymentId']
        result = run(*command, argument)
        return json.loads(result) if action == 'status' else None

    deployment(state, deployment_id, portal, 120, time.sleep)
    # Check availability and bytes, not merely the Portal's terminal status.
    with zipfile.ZipFile(candidate / 'central-bundle.zip') as bundle:
        for name in CORE:
            relative = f'edu/stanford/swrl/{name}/{release}/{name}-{release}.pom'
            for attempt in range(60):
                try:
                    with urllib.request.urlopen('https://repo.maven.apache.org/maven2/' + relative, timeout=30) as response:
                        require(response.read() == bundle.read(relative), 'Maven Central POM differs: ' + name)
                    break
                except urllib.error.HTTPError as error:
                    if error.code != 404 or attempt == 59:
                        raise
                    time.sleep(10)
            # Other signed payloads remain together in the verified Central bundle.
        for name, suffix in [('swrltab-plugin', '.jar'), ('swrltab', configuration(m['target'])['standalone_suffix'])]:
            payload = f'{name}-{release}{suffix}'
            path = candidate / payload
            path.write_bytes(bundle.read(f'edu/stanford/swrl/{name}/{release}/{payload}'))
            owner = state
            if name == 'swrltab':
                owner = Release(candidate, m)
                owner.repo = OWNER + '/swrltab'
                owner.draft()
            owner.save(path)
            owner.save(candidate / 'manifest.json')
            subprocess.run(['gh', 'release', 'edit', tag, '--repo', owner.repo, '--draft=false'], check=True)
    print('Published five Maven artifacts and both GitHub releases. Register the selected target feed from the release tag.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    p = sub.add_parser('prepare'); p.add_argument('version'); p.add_argument('--workspace', type=Path, required=True)
    p = sub.add_parser('manifest'); p.add_argument('version')
    p.add_argument('--target', required=True, choices=['protege-5', 'protege-6'])
    sources = p.add_mutually_exclusive_group()
    sources.add_argument('--branch', help='GitHub branch for unspecified repositories (default: target compatibility branch)')
    sources.add_argument('--local-workspace', type=Path,
                         help='Directory containing local component/test checkouts; record their HEAD commits')
    p.add_argument('--ref', dest='refs', action='append', default=[], metavar='REPOSITORY=REF',
                   help='Select a commit, tag, or branch for one repository; repeat for other repositories')
    sub.add_parser('test-key')
    sub.add_parser('check-access')
    p = sub.add_parser('seal'); p.add_argument('--workspace', type=Path, required=True); p.add_argument('--candidate', type=Path, required=True)
    p = sub.add_parser('evidence'); p.add_argument('--workspace', type=Path, required=True)
    p = sub.add_parser('check-run'); p.add_argument('run_id')
    p = sub.add_parser('publish'); p.add_argument('version'); p.add_argument('run_id'); p.add_argument('--candidate', type=Path, required=True); p.add_argument('--deployment-id', default='')
    args = parser.parse_args()
    if args.action == 'prepare': prepare(args.workspace.resolve(), args.version)
    elif args.action == 'manifest': write_source_manifest(SCRIPT.parent, args.version, args.branch,
                                                         parse_refs(args.refs), args.local_workspace, target=args.target)
    elif args.action == 'test-key': test_signing_key()
    elif args.action == 'check-access': check_access()
    elif args.action == 'seal': seal(args.workspace.resolve(), args.candidate.resolve())
    elif args.action == 'evidence': retain_evidence(args.workspace.resolve())
    elif args.action == 'check-run':
        require(args.run_id.isdecimal(), 'Expected a numeric run ID')
        check_run(api(f'repos/{PROJECT}/actions/runs/{args.run_id}'), args.run_id)
    else: publish(args.candidate.resolve(), args.version, args.run_id, args.deployment_id)


if __name__ == '__main__':
    main()
