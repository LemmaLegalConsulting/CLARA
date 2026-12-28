#!/usr/bin/env python3
"""Update a dev Container App image without reprovisioning its configuration."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from urllib.request import urlopen

WRITE_FLAGS = ('LEGALSERVER_ALLOW_WRITES', 'LEGALSERVER_SAVE_DOCUMENTS_DEFAULT',
               'LEGALSERVER_SAVE_RESEARCH_DEFAULT', 'LEGALSERVER_SAVE_TRIAGE_DEFAULT')
SENSITIVE_ENV = re.compile(r'(?:PASSWORD|SECRET|SECRET_KEY|PRIVATE_KEY|API_KEY|API_TOKEN|ACCESS_TOKEN|REFRESH_TOKEN|CLIENT_SECRET|CONNECTION_STRING|DATABASE_URL)$')


def canonical(value):
    if isinstance(value, dict):
        return {k: canonical(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        items = [canonical(v) for v in value]
        return sorted(items, key=lambda v: v['name']) if items and all(isinstance(v, dict) and 'name' in v for v in items) else items
    return value


def protected_state(app):
    """All operator configuration except the deliberately changing image/suffix."""
    template = copy.deepcopy(app['properties']['template'])
    template.pop('revisionSuffix', None)
    for container in template['containers']:
        container.pop('image', None)
        # Azure may materialize value:"" (or null) beside an unchanged secretRef
        # during an image-only update. No literal value is configured in either
        # representation. Preserve empty literal env values and all nonempty data.
        for entry in container.get('env', []):
            if entry.get('secretRef') and entry.get('value') in (None, ''):
                entry.pop('value', None)
    return canonical({'identity': app.get('identity'),
                      'environmentId': app['properties'].get('environmentId'),
                      'configuration': app['properties']['configuration'], 'template': template})


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def validate_app(app, config):
    if app['name'] != config['app_name']:
        raise RuntimeError('Unexpected application')
    containers = app['properties']['template']['containers']
    if len(containers) != 1:
        raise RuntimeError('This update tool requires a single-container app')
    entries = containers[0]['env']
    env = {e['name']: e for e in entries}
    if len(env) != len(entries):
        raise RuntimeError('Duplicate environment names are ambiguous; reconcile before deployment')
    if any(e.get('value') not in (None, '') and (SENSITIVE_ENV.search(e['name']) or e.get('secretRef')) for e in entries):
        raise RuntimeError('Credentials must use secret references, never inline values')
    for name in WRITE_FLAGS:
        if str(env.get(name, {}).get('value', '')).lower() != 'false':
            raise RuntimeError('LegalServer write/default-save guard failed')
    for name, expected in (('POSTGRES_DB', config['expected_database']),
                           ('LEGALSERVER_BASE_URL', config['expected_legalserver_url']),
                           ('PROMPT_CATALOG_DIR', config['prompt_catalog_dir'])):
        if env.get(name, {}).get('value') != expected:
            raise RuntimeError('Dev database, integration or prompt configuration guard failed')
    if app['properties']['configuration'].get('activeRevisionsMode') != 'Single':
        raise RuntimeError('Single active revision mode required')
    traffic = app['properties']['configuration'].get('ingress', {}).get('traffic', [])
    if len(traffic) != 1 or traffic[0].get('latestRevision') is not True or traffic[0].get('weight') != 100:
        raise RuntimeError('All ingress traffic must follow the latest revision before image-only deployment')
    assigned = {name.casefold() for name in app.get('identity', {}).get('userAssignedIdentities', {})}
    refs = {s['name'] for s in app['properties']['configuration'].get('secrets', [])
            if s.get('keyVaultUrl') and str(s.get('identity', '')).casefold() in assigned}
    for name in config['required_secret_env']:
        if env.get(name, {}).get('secretRef') not in refs:
            raise RuntimeError('Expected managed-identity Key Vault reference missing')
    volumes = app['properties']['template'].get('volumes', [])
    by_store = {v.get('storageName'): v for v in volumes if v.get('storageType') == 'AzureFile'}
    mounts = containers[0].get('volumeMounts', [])
    by_volume = {m.get('volumeName'): m for m in mounts if m.get('mountPath')}
    if len(by_volume) != len(mounts):
        raise RuntimeError('Volume mounts must have unique volume names and nonempty paths')
    if not set(config['required_storage_names']).issubset(by_store):
        raise RuntimeError('Persistent storage mount missing')
    if any(by_store[name].get('name') not in by_volume for name in config['required_storage_names']):
        raise RuntimeError('Persistent storage is registered but not mounted in the app container')
    paths = [m['mountPath'] for m in mounts]
    if len(set(paths)) != len(paths):
        raise RuntimeError('Duplicate mount paths require operator review')
    for volume, expected_path in config.get('expected_mount_paths', {}).items():
        if by_volume.get(volume, {}).get('mountPath') != expected_path:
            raise RuntimeError('Persistent mount path differs from the approved dev configuration')
    return env


def release_job(app, image, migrate=False):
    """Only Django migration checking/application; never content bootstrap."""
    p = app['properties']
    container = copy.deepcopy(p['template']['containers'][0])
    # The release job needs only database and Django secrets, not provider tokens.
    allowed = {'POSTGRES_PASSWORD', 'DJANGO_SECRET_KEY'}
    container['env'] = [e for e in container['env'] if not e.get('secretRef') or e['name'] in allowed]
    refs = {e['secretRef'] for e in container['env'] if e.get('secretRef')}
    container.update(name='release', image=image, command=['/opt/venv/bin/python'],
                     args=['/app/backend/manage.py', 'migrate', '--noinput', '--skip-checks'] + ([] if migrate else ['--check']))
    container.pop('probes', None)
    identity = {'type': 'UserAssigned', 'userAssignedIdentities': {
        key: {} for key in app['identity']['userAssignedIdentities']}}
    return {'location': app['location'], 'identity': identity, 'properties': {
        'environmentId': p['environmentId'], 'workloadProfileName': p.get('workloadProfileName') or 'Consumption',
        'configuration': {'triggerType': 'Manual', 'replicaTimeout': 900, 'replicaRetryLimit': 0,
                          'manualTriggerConfig': {'parallelism': 1, 'replicaCompletionCount': 1},
                          'registries': copy.deepcopy(p['configuration'].get('registries', [])),
                          'secrets': [copy.deepcopy(s) for s in p['configuration']['secrets'] if s['name'] in refs]},
        'template': {'containers': [container], 'volumes': copy.deepcopy(p['template'].get('volumes', []))}}}


def _preflight_read_label(config, args):
    if args == ('account', 'show'):
        return 'subscription-account-read'
    if args == ('containerapp', 'show', '-g', config['resource_group'], '-n', config['app_name']):
        return 'dev-containerapp-read'
    return None


def _cli_error_category(stderr):
    # Classify in memory. Only fixed labels may leave this function.
    message = (stderr or '').casefold()
    if any(marker in message for marker in (
        'authorizationfailed', 'authenticationfailed', 'forbidden', 'unauthorized',
        'insufficient privileges', 'does not have authorization',
    )):
        return 'authorization'
    if any(marker in message for marker in (
        'resourcegroupnotfound', 'resourcenotfound', 'parentresourcenotfound', 'subscriptionnotfound',
        'subscription was not found', 'subscription does not exist', 'could not be found',
    )):
        return 'missing-target'
    if any(marker in message for marker in (
        'unrecognized arguments', 'misspelled or not recognized', 'no module named',
        'not a recognized command', 'extension is not installed',
    )):
        return 'command/version'
    return 'other'


def az(config, *args):
    label = _preflight_read_label(config, args)
    command = [shutil.which('az') or 'az', *args, '--subscription', config['subscription_id'], '--only-show-errors', '-o', 'json']
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        if label:
            raise RuntimeError(f'{label}: failed (other)') from None
        raise RuntimeError('Azure CLI operation timed out; inspect checkpoint/current state before retrying') from None
    except FileNotFoundError:
        if label:
            raise RuntimeError(f'{label}: failed (command/version)') from None
        raise
    if result.returncode:
        if label:
            raise RuntimeError(f'{label}: failed ({_cli_error_category(result.stderr)})')
        raise RuntimeError('Azure CLI operation failed; diagnostic omitted to avoid exposing configuration')
    try:
        value = json.loads(result.stdout) if result.stdout.strip() else None
    except json.JSONDecodeError:
        if label:
            raise RuntimeError(f'{label}: failed (other)') from None
        raise
    if label:
        if not isinstance(value, dict):
            raise RuntimeError(f'{label}: failed (other)')
        print(f'{label}: succeeded', flush=True)
    return value


def save_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Checkpoints contain private resource identifiers, but never raw app config.
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(json.dumps(report, indent=2) + '\n')
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def preflight(config):
    if config.get('environment') != 'dev':
        raise RuntimeError('Explicit dev configuration required')
    account = az(config, 'account', 'show')
    if account['tenantId'] != config['tenant_id'] or account['id'] != config['subscription_id']:
        raise RuntimeError('Wrong Azure tenant/subscription; use the approved browser Cloud Shell')
    app = az(config, 'containerapp', 'show', '-g', config['resource_group'], '-n', config['app_name'])
    validate_app(app, config)
    return app


def source_commit(source, commit):
    if not re.fullmatch(r'[a-f0-9]{40}', commit):
        raise RuntimeError('Source build requires an explicit reviewed 40-character commit SHA')
    result = subprocess.run(['git', '-C', str(source), 'rev-parse', '--verify', commit + '^{commit}'],
                            capture_output=True, text=True, timeout=30)
    if result.returncode or result.stdout.strip() != commit:
        raise RuntimeError('Reviewed commit is not available in the source checkout; fetch it explicitly')
    return commit


def validate_source_archive(archive):
    for member in archive.infolist():
        path = Path(member.filename)
        if path.is_absolute() or '..' in path.parts or '\\' in member.filename:
            raise RuntimeError('Unsafe source archive path')
        if member.is_dir():
            continue
        if (path.name.startswith('.env') and not path.name.endswith('.example')) or path.parts[0] in (
                'private-content', 'media', 'storage', '.env.cleveland'):
            raise RuntimeError('Private/runtime data must not be tracked in a release source archive')


def build_image(config, source, commit):
    """Build only committed source; private target/config stays outside context."""
    preflight(config)
    source_commit(source, commit)
    tag = config['image_repository'] + ':dev-' + commit
    with tempfile.TemporaryDirectory(prefix='containerapp-build-') as temp:
        archive_path = Path(temp) / 'source.zip'
        source_path = Path(temp) / 'source'
        result = subprocess.run(['git', '-c', 'core.autocrlf=false', '-C', str(source), 'archive', '--format=zip',
                                 '--output=' + str(archive_path), commit], capture_output=True, timeout=60)
        if result.returncode:
            raise RuntimeError('Clean tracked-source archive failed')
        with zipfile.ZipFile(archive_path) as archive:
            validate_source_archive(archive)
            archive.extractall(source_path)
        if not (source_path / 'Dockerfile').is_file():
            raise RuntimeError('Reviewed source has no Dockerfile')
        print('Building reviewed source commit ' + commit + ' in ACR', flush=True)
        command = [shutil.which('az') or 'az', 'acr', 'build', '-r', config['registry_name'],
                   '-g', config['resource_group'], '-t', tag, '-f', str(source_path / 'Dockerfile'), str(source_path),
                   '--subscription', config['subscription_id'], '--only-show-errors', '-o', 'none']
        try:
            result = subprocess.run(command, capture_output=True, timeout=1800)
        except subprocess.TimeoutExpired:
            raise RuntimeError('Image build timed out; inspect ACR run before retrying') from None
        if result.returncode:
            raise RuntimeError('Image build failed; application image was not changed')
    metadata = az(config, 'acr', 'repository', 'show', '-n', config['registry_name'], '--image', tag)
    digest = metadata.get('digest', '')
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
        raise RuntimeError('ACR did not return an immutable image digest')
    return config['registry_name'] + '.azurecr.io/' + config['image_repository'] + '@' + digest


def deploy(config, image, *, apply=False, migrate=False, backup_reference='', report_path=None, timeout=1200):
    if config.get('environment') != 'dev':
        raise RuntimeError('Explicit dev configuration required')
    prefix = config['registry_name'] + '.azurecr.io/' + config['image_repository'] + '@sha256:'
    if not image.startswith(prefix) or not re.fullmatch(r'[a-f0-9]{64}', image[len(prefix):]):
        raise RuntimeError('Use an immutable image digest in the configured dev registry/repository')
    if migrate and not backup_reference.strip():
        raise RuntimeError('Schema migrations require a verified backup reference and reviewed rollback plan')
    common = ['-g', config['resource_group'], '-n', config['app_name']]
    before = preflight(config)
    baseline = protected_state(before)
    old_image = before['properties']['template']['containers'][0]['image']
    report = {'startedUtc': datetime.now(timezone.utc).isoformat(), 'status': 'PLAN',
              'app': config['app_name'], 'previousImage': old_image, 'candidateImage': image,
              'previousRevision': before['properties'].get('latestReadyRevisionName'),
              'protectedConfigurationSha256': fingerprint(baseline), 'legalServerWrites': False,
              'migrationsRequested': migrate, 'backupReference': backup_reference,
              'rollback': 'Use previousImage only after confirming schema compatibility; never rerun initial provisioning'}
    report_path = Path(report_path or 'redeploy-report.json')
    save_report(report_path, report)
    if not apply:
        print('PLAN PASS: target guards validated; no Azure mutation', flush=True)
        return report
    # Verify the candidate exists before changing anything.
    az(config, 'acr', 'repository', 'show', '-n', config['registry_name'], '--image', image.split('/', 1)[1])
    job_name = config['release_job_name']
    if config.get('existing_release_job_only'):
        # A job-scoped identity can inspect this job without enumerating the group.
        job = az(config, 'containerapp', 'job', 'show', '-g', config['resource_group'], '-n', job_name)
        if not job or job.get('name') != job_name:
            raise RuntimeError('Expected release job is missing')
        exists = True
    else:
        jobs = az(config, 'containerapp', 'job', 'list', '-g', config['resource_group']) or []
        exists = any(j['name'] == job_name for j in jobs)
    if exists:
        executions = az(config, 'containerapp', 'job', 'execution', 'list', '-g', config['resource_group'], '-n', job_name) or []
        if any(e.get('properties', {}).get('status') in ('Running', 'Processing', 'Pending') for e in executions):
            raise RuntimeError('Another release job is active; do not run overlapping releases')
    spec = release_job(before, image, migrate)
    with tempfile.TemporaryDirectory(prefix='containerapp-release-') as temp:
        spec_path = Path(temp) / 'job.json'
        spec_path.write_text(json.dumps(spec))
        os.chmod(spec_path, 0o600)
        az(config, 'containerapp', 'job', 'update' if exists else 'create', '-g', config['resource_group'], '-n', job_name, '--yaml', str(spec_path))
    report.update(status='RELEASE_JOB_STARTING', schemaMayHaveChanged=migrate)
    save_report(report_path, report)
    execution = az(config, 'containerapp', 'job', 'start', '-g', config['resource_group'], '-n', job_name)['name']
    report.update(status='RELEASE_JOB_RUNNING', execution=execution)
    save_report(report_path, report)
    print('Release job started: ' + execution, flush=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = az(config, 'containerapp', 'job', 'execution', 'show', '-g', config['resource_group'], '-n', job_name, '--job-execution-name', execution)
        status = result['properties']['status']
        if status == 'Succeeded':
            break
        if status in ('Failed', 'Degraded', 'Stopped'):
            report.update(status='RELEASE_JOB_FAILED', detail='Web image unchanged; inspect migration check/job privately')
            save_report(report_path, report)
            raise RuntimeError('Release job failed; web application was not rolled')
        time.sleep(5)
    else:
        report.update(status='RELEASE_JOB_TIMEOUT', detail='Web image unchanged; job may still be running; inspect before retrying')
        save_report(report_path, report)
        raise RuntimeError('Release job timed out; web application was not rolled')
    report.update(status='RELEASE_JOB_SUCCEEDED')
    save_report(report_path, report)
    current = az(config, 'containerapp', 'show', *common)
    if protected_state(current) != baseline or current['properties']['template']['containers'][0]['image'] != old_image:
        raise RuntimeError('Concurrent application change detected; stop and reconcile')
    suffix = 'upd-' + datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')
    revision = config['app_name'] + '--' + suffix
    report.update(status='ROLLING', candidateRevision=revision, webMayHaveChanged=True)
    save_report(report_path, report)
    # Image and unique suffix only: no env/secret/volume/domain/scale reapplication.
    az(config, 'containerapp', 'update', *common, '--image', image, '--revision-suffix', suffix)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        after = az(config, 'containerapp', 'show', *common)
        validate_app(after, config)
        if protected_state(after) != baseline:
            raise RuntimeError('Protected configuration changed; do not continue deployment')
        if after['properties'].get('latestReadyRevisionName') == revision:
            break
        time.sleep(5)
    else:
        raise RuntimeError('New revision did not become ready; inspect saved rollback reference')
    if after['properties']['template']['containers'][0]['image'] != image:
        raise RuntimeError('Unexpected deployed image')
    host = after['properties']['configuration']['ingress']['fqdn']
    for path in ('/healthz', '/readyz'):
        with urlopen('https://' + host + path, timeout=30) as response:
            if response.status != 200:
                raise RuntimeError('Health/readiness check failed')
    report.update(status='PASS', readyRevision=revision, protectedConfigurationUnchanged=True, healthz=200, readyz=200)
    save_report(report_path, report)
    print('REDEPLOY PASS: protected configuration, revision and health checks verified', flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, help='Private dev target JSON; never commit completed configuration')
    candidate = parser.add_mutually_exclusive_group(required=True)
    candidate.add_argument('--image', help='Reviewed immutable registry/repository@sha256 digest')
    candidate.add_argument('--commit', help='Reviewed full commit SHA to build from a clean git archive')
    parser.add_argument('--source', help='Existing source checkout containing the reviewed commit; needed with --commit')
    parser.add_argument('--apply', action='store_true', help='Run release job and update image after read-only preflight')
    parser.add_argument('--migrate', action='store_true', help='Apply reviewed schema migrations; otherwise only check for pending ones')
    parser.add_argument('--backup-reference', default='')
    parser.add_argument('--report', required=True, help='Private local JSON checkpoint/rollback reference')
    args = parser.parse_args()
    started = time.time()
    try:
        config = json.loads(Path(args.config).read_text(encoding='utf-8-sig'))
        image = args.image
        if args.commit:
            if not args.source:
                raise RuntimeError('--commit requires --source checkout')
            before = preflight(config)
            source_commit(args.source, args.commit)
            if not args.apply:
                save_report(Path(args.report), {'status': 'SOURCE_PLAN', 'sourceCommit': args.commit,
                            'previousImage': before['properties']['template']['containers'][0]['image'],
                            'previousRevision': before['properties'].get('latestReadyRevisionName'),
                            'protectedConfigurationSha256': fingerprint(protected_state(before)), 'legalServerWrites': False})
                print('SOURCE PLAN PASS: dev guards and explicit commit validated; no build or Azure mutation', flush=True)
                return
            if args.migrate and not args.backup_reference.strip():
                raise RuntimeError('Schema migrations require a verified backup reference and reviewed rollback plan')
            save_report(Path(args.report), {'status': 'BUILDING', 'sourceCommit': args.commit,
                        'previousImage': before['properties']['template']['containers'][0]['image'],
                        'legalServerWrites': False})
            image = build_image(config, args.source, args.commit)
        report = deploy(config, image, apply=args.apply,
               migrate=args.migrate, backup_reference=args.backup_reference, report_path=args.report)
        if args.commit:
            report['sourceCommit'] = args.commit
            save_report(Path(args.report), report)
    except Exception as error:
        path = Path(args.report)
        if path.is_file() and path.stat().st_mtime >= started:
            report = json.loads(path.read_text(encoding='utf-8'))
            report.update(status='STOPPED', lastStage=report['status'], detail=str(error))
            if args.commit:
                report['sourceCommit'] = args.commit
            save_report(path, report)
        print('REDEPLOY STOP: ' + str(error), flush=True)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
