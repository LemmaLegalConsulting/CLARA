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
from datetime import datetime, timezone
from urllib.request import urlopen

WRITE_FLAGS = ('LEGALSERVER_ALLOW_WRITES', 'LEGALSERVER_SAVE_DOCUMENTS_DEFAULT',
               'LEGALSERVER_SAVE_RESEARCH_DEFAULT', 'LEGALSERVER_SAVE_TRIAGE_DEFAULT')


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
    env = {e['name']: e for e in containers[0]['env']}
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
    refs = {s['name'] for s in app['properties']['configuration'].get('secrets', []) if s.get('keyVaultUrl') and s.get('identity')}
    for name in config['required_secret_env']:
        if env.get(name, {}).get('secretRef') not in refs:
            raise RuntimeError('Expected managed-identity Key Vault reference missing')
    stores = {v.get('storageName') for v in app['properties']['template'].get('volumes', [])}
    if not set(config['required_storage_names']).issubset(stores):
        raise RuntimeError('Persistent storage mount missing')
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
    return {'location': app['location'], 'identity': copy.deepcopy(app['identity']), 'properties': {
        'environmentId': p['environmentId'], 'workloadProfileName': p.get('workloadProfileName', 'Consumption'),
        'configuration': {'triggerType': 'Manual', 'replicaTimeout': 900, 'replicaRetryLimit': 0,
                          'manualTriggerConfig': {'parallelism': 1, 'replicaCompletionCount': 1},
                          'registries': copy.deepcopy(p['configuration'].get('registries', [])),
                          'secrets': [copy.deepcopy(s) for s in p['configuration']['secrets'] if s['name'] in refs]},
        'template': {'containers': [container], 'volumes': copy.deepcopy(p['template'].get('volumes', []))}}}


def az(config, *args):
    command = [shutil.which('az') or 'az', *args, '--subscription', config['subscription_id'], '--only-show-errors', '-o', 'json']
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError('Azure CLI operation failed; diagnostic omitted to avoid exposing configuration')
    return json.loads(result.stdout) if result.stdout.strip() else None


def save_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + '\n')


def deploy(config, image, *, apply=False, migrate=False, backup_reference='', report_path=None, timeout=1200):
    if config.get('environment') != 'dev':
        raise RuntimeError('Explicit dev configuration required')
    prefix = config['registry_name'] + '.azurecr.io/' + config['image_repository'] + '@sha256:'
    if not image.startswith(prefix) or not re.fullmatch(r'[a-f0-9]{64}', image[len(prefix):]):
        raise RuntimeError('Use an immutable image digest in the configured dev registry/repository')
    if migrate and not backup_reference.strip():
        raise RuntimeError('Schema migrations require a verified backup reference and reviewed rollback plan')
    account = az(config, 'account', 'show')
    if account['tenantId'] != config['tenant_id'] or account['id'] != config['subscription_id']:
        raise RuntimeError('Wrong Azure tenant/subscription; use the approved browser Cloud Shell')
    common = ['-g', config['resource_group'], '-n', config['app_name']]
    before = az(config, 'containerapp', 'show', *common)
    validate_app(before, config)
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
        raise RuntimeError('Release job timed out; web application was not rolled')
    current = az(config, 'containerapp', 'show', *common)
    if protected_state(current) != baseline or current['properties']['template']['containers'][0]['image'] != old_image:
        raise RuntimeError('Concurrent application change detected; stop and reconcile')
    suffix = 'upd-' + datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')
    revision = config['app_name'] + '--' + suffix
    report.update(status='ROLLING', candidateRevision=revision)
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
    print('REDEPLOY PASS ' + json.dumps(report), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, help='Private dev target JSON; never commit completed configuration')
    parser.add_argument('--image', required=True, help='Reviewed immutable registry/repository@sha256 digest')
    parser.add_argument('--apply', action='store_true', help='Run release job and update image after read-only preflight')
    parser.add_argument('--migrate', action='store_true', help='Apply reviewed schema migrations; otherwise only check for pending ones')
    parser.add_argument('--backup-reference', default='')
    parser.add_argument('--report', required=True, help='Private local JSON checkpoint/rollback reference')
    args = parser.parse_args()
    try:
        deploy(json.loads(Path(args.config).read_text(encoding='utf-8-sig')), args.image, apply=args.apply,
               migrate=args.migrate, backup_reference=args.backup_reference, report_path=args.report)
    except Exception as error:
        print('REDEPLOY STOP: ' + str(error), flush=True)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
