import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import redeploy_containerapp as release


def fixture():
    config = dict(environment='dev', tenant_id='test-tenant', subscription_id='test-sub',
                  resource_group='test-rg', app_name='test-dev', registry_name='testacr',
                  image_repository='app', release_job_name='test-release', expected_database='test_dev',
                  expected_legalserver_url='https://demo.example.invalid', prompt_catalog_dir='/persistent/prompts',
                  required_secret_env=['POSTGRES_PASSWORD', 'DJANGO_SECRET_KEY', 'LEGALSERVER_API_TOKEN'],
                  required_storage_names=['media', 'raw', 'validated', 'published'])
    env = [{'name': n, 'value': 'false'} for n in release.WRITE_FLAGS]
    env += [{'name': n, 'value': config[k]} for n,k in [('POSTGRES_DB','expected_database'),('LEGALSERVER_BASE_URL','expected_legalserver_url'),('PROMPT_CATALOG_DIR','prompt_catalog_dir')]]
    env += [{'name': n, 'secretRef': n.lower().replace('_','-')} for n in config['required_secret_env']]
    app = dict(name='test-dev', location='test-region', identity={'type':'UserAssigned','userAssignedIdentities':{'/identity/test':{}}}, properties={
        'environmentId':'/environment/test', 'latestReadyRevisionName':'test-dev--old',
        'configuration':{'activeRevisionsMode':'Single','ingress':{'fqdn':'test.example.invalid','traffic':[{'latestRevision':True,'weight':100}],'customDomains':[{'name':'dev.example.invalid','certificateId':'/certificate/test'}]},
                         'registries':[{'server':'testacr.azurecr.io','identity':'/identity/test'}],
                         'secrets':[{'name':n.lower().replace('_','-'),'keyVaultUrl':'https://vault.example.invalid/secrets/'+n,'identity':'/identity/test'} for n in config['required_secret_env']]},
        'template':{'revisionSuffix':'old','containers':[{'name':'app','image':'testacr.azurecr.io/app@sha256:'+'a'*64,'env':env,'resources':{'cpu':1},'volumeMounts':[{'volumeName':n,'mountPath':'/app/'+n} for n in config['required_storage_names']],'probes':[{'type':'Startup'}]}],
                    'volumes':[{'name':n,'storageName':n,'storageType':'AzureFile'} for n in config['required_storage_names']], 'scale':{'minReplicas':1,'maxReplicas':1}}})
    return config, app


class ReleaseTests(unittest.TestCase):
    def test_preflight_diagnostic_emits_only_fixed_operation_and_category(self):
        config, app = fixture()
        commands = [
            (('account', 'show'), 'subscription-account-read'),
            (('containerapp', 'show', '-g', config['resource_group'], '-n', config['app_name']), 'dev-containerapp-read'),
        ]
        secret = 'SYNTHETIC_SENSITIVE_ID'
        for args, label in commands:
            for stderr, category in (
                ('AuthorizationFailed: ' + secret, 'authorization'),
                ('ResourceNotFound: ' + secret, 'missing-target'),
                ('unrecognized arguments: ' + secret, 'command/version'),
                ('Unexpected failure: ' + secret, 'other'),
            ):
                with self.subTest(label=label, category=category):
                    result = subprocess.CompletedProcess(['az'], 1, stdout=secret, stderr=stderr)
                    with patch.object(release.subprocess, 'run', return_value=result), patch('builtins.print') as logged:
                        with self.assertRaises(RuntimeError) as error:
                            release.az(config, *args)
                    self.assertEqual(str(error.exception), f'{label}: failed ({category})')
                    logged.assert_not_called()
                    self.assertNotIn(secret, str(error.exception))
            with patch.object(release.subprocess, 'run', return_value=subprocess.CompletedProcess(['az'], 0, stdout=json.dumps(app), stderr=secret)), patch('builtins.print') as logged:
                self.assertEqual(release.az(config, *args), app)
                logged.assert_called_once_with(f'{label}: succeeded', flush=True)
            for bad_stdout in ('', secret, '[]'):
                with patch.object(release.subprocess, 'run', return_value=subprocess.CompletedProcess(['az'], 0, stdout=bad_stdout, stderr=secret)), patch('builtins.print') as logged:
                    with self.assertRaises(RuntimeError) as error:
                        release.az(config, *args)
                    self.assertEqual(str(error.exception), f'{label}: failed (other)')
                    logged.assert_not_called()

    def test_unrelated_cli_failure_remains_redacted(self):
        config, _ = fixture()
        result = subprocess.CompletedProcess(['az'], 1, stdout='private', stderr='AuthorizationFailed: private')
        with patch.object(release.subprocess, 'run', return_value=result):
            with self.assertRaises(RuntimeError) as error:
                release.az(config, 'containerapp', 'update', '-n', config['app_name'])
        self.assertEqual(str(error.exception), 'Azure CLI operation failed; diagnostic omitted to avoid exposing configuration')

    def test_image_and_suffix_change_preserves_protected_configuration(self):
        _, before = fixture()
        after = copy.deepcopy(before)
        after['properties']['template']['revisionSuffix'] = 'new'
        after['properties']['template']['containers'][0]['image'] = 'new-image'
        self.assertEqual(release.protected_state(before), release.protected_state(after))

    def test_empty_or_null_value_beside_same_secret_reference_is_equivalent(self):
        _,before=fixture()
        expected=release.protected_state(before)
        for value in ('',None):
            after=copy.deepcopy(before)
            entry=next(e for e in after['properties']['template']['containers'][0]['env'] if e['name']=='LEGALSERVER_API_TOKEN')
            entry['value']=value
            self.assertEqual(expected,release.protected_state(after))
            # Fingerprinting must not alter the source configuration object.
            self.assertIn('value',entry)

    def test_empty_literal_environment_value_remains_significant(self):
        _,before=fixture()
        before['properties']['template']['containers'][0]['env'].append({'name':'OPTIONAL_LITERAL'})
        for value in ('',None):
            after=copy.deepcopy(before)
            next(e for e in after['properties']['template']['containers'][0]['env'] if e['name']=='OPTIONAL_LITERAL')['value']=value
            self.assertNotEqual(release.protected_state(before),release.protected_state(after))

    def test_secret_reference_or_nonempty_value_change_is_not_normalized(self):
        config,before=fixture()
        after=copy.deepcopy(before)
        entry=next(e for e in after['properties']['template']['containers'][0]['env'] if e['name']=='LEGALSERVER_API_TOKEN')
        entry['secretRef']='different-token'
        self.assertNotEqual(release.protected_state(before),release.protected_state(after))
        for value in ('synthetic-only',0,False):
            after=copy.deepcopy(before)
            entry=next(e for e in after['properties']['template']['containers'][0]['env'] if e['name']=='LEGALSERVER_API_TOKEN')
            entry['value']=value
            self.assertNotEqual(release.protected_state(before),release.protected_state(after))
            with self.assertRaisesRegex(RuntimeError,'inline values'):release.validate_app(after,config)

    def test_data_secret_setting_and_domain_changes_are_detected(self):
        _, before = fixture()
        for mutate in (
            lambda a: a['properties']['template']['containers'][0]['env'].append({'name':'NEW_SETTING','value':'changed'}),
            lambda a: a['properties']['configuration']['secrets'][0].update(keyVaultUrl='https://other.example.invalid'),
            lambda a: a['properties']['template']['volumes'].clear(),
            lambda a: a['properties']['configuration']['ingress']['customDomains'].clear(),
            lambda a: a['identity'].update(type='SystemAssigned'),
            lambda a: a['properties']['template']['scale'].update(minReplicas=0),
        ):
            after = copy.deepcopy(before); mutate(after)
            self.assertNotEqual(release.protected_state(before), release.protected_state(after))

    def test_write_enable_and_wrong_database_are_rejected(self):
        config, app = fixture(); release.validate_app(app, config)
        for name in (*release.WRITE_FLAGS, 'POSTGRES_DB', 'LEGALSERVER_BASE_URL'):
            changed = copy.deepcopy(app)
            next(e for e in changed['properties']['template']['containers'][0]['env'] if e['name']==name)['value']='unsafe'
            with self.assertRaises(RuntimeError): release.validate_app(changed, config)

    def test_missing_secret_or_storage_fails(self):
        config, app = fixture()
        changed=copy.deepcopy(app); changed['properties']['configuration']['secrets']=[]
        with self.assertRaises(RuntimeError): release.validate_app(changed, config)
        changed=copy.deepcopy(app); changed['properties']['template']['volumes']=[]
        with self.assertRaises(RuntimeError): release.validate_app(changed, config)

    def test_job_never_bootstraps_or_receives_legalserver_token(self):
        _, app = fixture(); job=release.release_job(app,'candidate')
        container=job['properties']['template']['containers'][0]
        self.assertIn('--check',container['args'])
        self.assertNotIn('bootstrap',str(container['command']))
        self.assertNotIn('LEGALSERVER_API_TOKEN',[e['name'] for e in container['env']])
        self.assertNotIn('legalserver-api-token',[s['name'] for s in job['properties']['configuration']['secrets']])
        self.assertNotIn('--check',release.release_job(app,'candidate',True)['properties']['template']['containers'][0]['args'])

    def test_plan_only_performs_reads_and_records_old_image(self):
        config, app=fixture(); calls=[]
        def fake(c,*args):
            calls.append(args)
            return {'tenantId':'test-tenant','id':'test-sub'} if args[:2]==('account','show') else app
        with tempfile.TemporaryDirectory() as t, patch.object(release,'az',side_effect=fake):
            report=release.deploy(config,'testacr.azurecr.io/app@sha256:'+'b'*64,report_path=Path(t)/'report.json')
        self.assertEqual(report['status'],'PLAN')
        self.assertTrue(all('show' in args for args in calls))
        self.assertEqual(report['previousImage'],app['properties']['template']['containers'][0]['image'])

    def test_failed_migration_check_never_rolls_web(self):
        config, app=fixture(); calls=[]
        def fake(c,*args):
            calls.append(args)
            if args[:2]==('account','show'): return {'tenantId':'test-tenant','id':'test-sub'}
            if args[:2]==('containerapp','show'): return app
            if args[:3]==('containerapp','job','list'): return []
            if args[:3]==('containerapp','job','start'): return {'name':'test-execution'}
            if args[:4]==('containerapp','job','execution','show'): return {'properties':{'status':'Failed'}}
            return {}
        with tempfile.TemporaryDirectory() as t, patch.object(release,'az',side_effect=fake):
            with self.assertRaisesRegex(RuntimeError,'web application was not rolled'):
                release.deploy(config,'testacr.azurecr.io/app@sha256:'+'b'*64,apply=True,report_path=Path(t)/'report.json')
        self.assertFalse(any(a[:2]==('containerapp','update') for a in calls))

    def test_schema_application_requires_backup_reference(self):
        config,_=fixture()
        with self.assertRaisesRegex(RuntimeError,'verified backup reference'):
            release.deploy(config,'testacr.azurecr.io/app@sha256:'+'b'*64,migrate=True)

    def test_mutable_image_rejected_before_azure_access(self):
        config,_=fixture()
        with patch.object(release,'az') as az:
            with self.assertRaises(RuntimeError): release.deploy(config,'testacr.azurecr.io/app:latest')
            az.assert_not_called()

    def test_registered_but_unmounted_share_is_rejected(self):
        config,app=fixture()
        app['properties']['template']['containers'][0]['volumeMounts'].pop()
        with self.assertRaisesRegex(RuntimeError,'not mounted'): release.validate_app(app,config)

    def test_fixed_old_revision_traffic_is_rejected(self):
        config,app=fixture()
        app['properties']['configuration']['ingress']['traffic']=[{'revisionName':'old','weight':100}]
        with self.assertRaisesRegex(RuntimeError,'latest revision'): release.validate_app(app,config)

    def test_inline_provider_credentials_and_duplicate_env_are_rejected(self):
        config,app=fixture()
        app['properties']['template']['containers'][0]['env'].append({'name':'EXAMPLE_ACCESS_TOKEN','value':'synthetic-only'})
        with self.assertRaisesRegex(RuntimeError,'inline values'): release.validate_app(app,config)
        config,app=fixture()
        app['properties']['template']['containers'][0]['env'].append({'name':'POSTGRES_DB','value':'test_dev'})
        with self.assertRaisesRegex(RuntimeError,'Duplicate environment'): release.validate_app(app,config)

    def test_report_is_atomic_and_private(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'report.json'
            release.save_report(path,{'status':'PLAN'})
            release.save_report(path,{'status':'PASS'})
            self.assertEqual(json.loads(path.read_text()),{'status':'PASS'})
            self.assertEqual(list(Path(temp).iterdir()),[path])
            if os.name!='nt': self.assertEqual(path.stat().st_mode & 0o777,0o600)

    def test_source_archive_rejects_private_data_and_traversal(self):
        for name in ('../escape','.env','private-content/template.docx','storage/private.txt'):
            data=io.BytesIO()
            with zipfile.ZipFile(data,'w') as archive: archive.writestr(name,'synthetic-only')
            with zipfile.ZipFile(data) as archive:
                with self.assertRaises(RuntimeError): release.validate_source_archive(archive)
        data=io.BytesIO()
        with zipfile.ZipFile(data,'w') as archive:
            archive.writestr('.env.example','EXAMPLE=')
            archive.writestr('Dockerfile','FROM example')
        with zipfile.ZipFile(data) as archive: release.validate_source_archive(archive)

    def test_build_uses_committed_archive_excluding_worktree_credentials(self):
        config,_=fixture()
        real_run=subprocess.run
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/'repo';source.mkdir()
            real_run(['git','init',str(source)],capture_output=True,check=True)
            real_run(['git', '-C', str(source), 'config', 'core.autocrlf', 'true'], check=True)
            (source/'Dockerfile').write_text('FROM example.invalid/base\n')
            real_run(['git','-C',str(source),'add','Dockerfile'],capture_output=True,check=True)
            real_run(['git','-C',str(source),'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-m','Synthetic fixture'],capture_output=True,check=True)
            commit=real_run(['git','-C',str(source),'rev-parse','HEAD'],capture_output=True,text=True,check=True).stdout.strip()
            (source/'.env').write_text('SYNTHETIC_WORKTREE_SECRET=not-real\n')
            (source/'Dockerfile').write_text('UNCOMMITTED CHANGE')
            def run(command,**kwargs):
                if 'acr' in command and 'build' in command:
                    context=Path(command[command.index('--subscription')-1])
                    self.assertFalse((context/'.env').exists())
                    self.assertEqual((context/'Dockerfile').read_bytes(), b'FROM example.invalid/base\n')
                    return subprocess.CompletedProcess(command,0)
                return real_run(command,**kwargs)
            with patch.object(release,'preflight'),patch.object(release.subprocess,'run',side_effect=run),patch.object(release,'az',return_value={'digest':'sha256:'+'b'*64}):
                image=release.build_image(config,source,commit)
            self.assertEqual(image,'testacr.azurecr.io/app@sha256:'+'b'*64)

    def test_existing_job_only_stops_before_mutations_if_missing(self):
        config, app = fixture()
        config['existing_release_job_only'] = True
        candidate = 'testacr.azurecr.io/app@sha256:' + 'b' * 64
        with tempfile.TemporaryDirectory() as temp, patch.object(release, 'preflight', return_value=app), \
                patch.object(release, 'az', return_value=None) as azure:
            with self.assertRaisesRegex(RuntimeError, 'release job is missing'):
                release.deploy(config, candidate, apply=True, report_path=Path(temp) / 'report.json')
            self.assertEqual([call.args[1:4] for call in azure.call_args_list], [
                ('acr', 'repository', 'show'), ('containerapp', 'job', 'show'),
            ])

    def test_successful_release_changes_only_image_suffix_and_checks_exact_revision(self):
        config, app=fixture(); calls=[]
        candidate='testacr.azurecr.io/app@sha256:'+'b'*64
        def fake(c,*args):
            calls.append(args)
            if args[:2]==('account','show'): return {'tenantId':'test-tenant','id':'test-sub'}
            if args[:2]==('containerapp','show'): return copy.deepcopy(app)
            if args[:3]==('containerapp','job','list'): return []
            if args[:3]==('containerapp','job','start'): return {'name':'test-execution'}
            if args[:4]==('containerapp','job','execution','show'): return {'properties':{'status':'Succeeded'}}
            if args[:2]==('containerapp','update'):
                self.assertNotIn('--set-env-vars',args)
                self.assertNotIn('--yaml',args)
                app['properties']['template']['containers'][0]['image']=args[args.index('--image')+1]
                # Observed Azure response: unchanged secretRef gains an empty
                # value field during the image-only update.
                next(e for e in app['properties']['template']['containers'][0]['env'] if e['name']=='LEGALSERVER_API_TOKEN')['value']=''
                suffix=args[args.index('--revision-suffix')+1]
                app['properties']['template']['revisionSuffix']=suffix
                app['properties']['latestReadyRevisionName']='test-dev--'+suffix
                return app
            return {}
        response=unittest.mock.MagicMock()
        response.__enter__.return_value.status=200
        with tempfile.TemporaryDirectory() as t, patch.object(release,'az',side_effect=fake),patch.object(release,'urlopen',return_value=response) as health:
            with patch('builtins.print') as logged:
                report=release.deploy(config,candidate,apply=True,report_path=Path(t)/'report.json',
                                      backup_reference='private-restore-point')
            self.assertEqual(json.loads((Path(t)/'report.json').read_text())['backupReference'], 'private-restore-point')
            self.assertNotIn('private-restore-point', str(logged.call_args_list))
            self.assertNotIn(candidate, str(logged.call_args_list))
        self.assertEqual(report['status'],'PASS')
        self.assertTrue(report['protectedConfigurationUnchanged'])
        self.assertEqual(report['readyRevision'],app['properties']['latestReadyRevisionName'])
        self.assertEqual(health.call_count,2)
        self.assertEqual(len([c for c in calls if c[:2]==('containerapp','update')]),1)

    def test_unassigned_keyvault_identity_is_rejected(self):
        config,app=fixture()
        app['properties']['configuration']['secrets'][0]['identity']='/identity/not-assigned'
        with self.assertRaisesRegex(RuntimeError,'Key Vault reference missing'): release.validate_app(app,config)

    def test_main_records_stopped_stage_without_exposing_config(self):
        config,_=fixture()
        with tempfile.TemporaryDirectory() as temp:
            config_path=Path(temp)/'private.json';config_path.write_text(json.dumps(config))
            report_path=Path(temp)/'report.json'
            def fail(*args,**kwargs):
                release.save_report(report_path,{'status':'ROLLING','candidateRevision':'test-dev--candidate'})
                raise RuntimeError('Synthetic rollout failure')
            argv=['redeploy_containerapp.py','--config',str(config_path),'--image','testacr.azurecr.io/app@sha256:'+'b'*64,'--report',str(report_path),'--apply']
            with patch.object(sys,'argv',argv),patch.object(release,'deploy',side_effect=fail):
                with self.assertRaises(SystemExit): release.main()
            report=json.loads(report_path.read_text())
            self.assertEqual(report['status'],'STOPPED')
            self.assertEqual(report['lastStage'],'ROLLING')
            self.assertNotIn('tenant_id',report)


if __name__=='__main__': unittest.main()
