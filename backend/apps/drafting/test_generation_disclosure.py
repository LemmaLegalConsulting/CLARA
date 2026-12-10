import copy
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from openai import OpenAIError

from apps.ai.openai_client import OpenAIBackendError
from apps.drafting.components import record_sections
from apps.drafting.generation_jobs import _execute
from apps.drafting.models import DraftDocument, DraftGenerationJob, DraftingSession
from apps.drafting.services import create_draft, create_or_update_plan
from apps.matters.models import Matter
from apps.templates_app.models import DocumentTemplate, TemplateBlock


@override_settings(AI_DRAFTING_ENABLED=True, ENABLE_DEMO_MATTERS=True)
class GenerationDisclosureTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('reviewer', is_staff=True)
        self.client.force_login(self.user)
        matter = Matter.objects.create(external_id='SYNTHETIC-DISCLOSURE', client_name='Example', source_system='Demo')
        self.template = DocumentTemplate.objects.create(title='Synthetic motion', slug='synthetic-disclosure', kind='motion')
        TemplateBlock.objects.create(
            template=self.template, key='body', label='Argument', block_type='argument',
            body='Template example facts must not become generated text.', required=True,
            ai_fill_mode='constrained_generation',
        )
        self.session = DraftingSession.objects.create(
            matter=matter, template=self.template, mode='draft_from_template',
            selected_template_ids=[self.template.pk], selected_block_keys=['body'],
        )
        create_or_update_plan(self.session, {'templateId': self.template.pk})

    def existing_draft(self):
        with override_settings(AI_DRAFTING_ENABLED=False):
            draft = create_draft(self.session)
        record_sections(draft, [{**draft.sections[0], 'origin': 'human', 'body': 'Reviewed text must survive.'}],
                        origin='human', editor_state={'format': 'lexical_blocks', 'blocks': {'body': {'retained': True}}})
        return draft

    @patch('apps.ai.services.OpenAICompatibleClient')
    def test_failed_refinement_preserves_text_editor_history_and_origin(self, client):
        draft = self.existing_draft()
        before = copy.deepcopy((draft.sections, draft.editor_state, draft.plain_text))
        versions = draft.components.get().versions.count()
        client.return_value.complete.side_effect = OpenAIBackendError('provider-internal-details')

        response = self.client.post(f'/api/drafts/{draft.pk}/blocks/body/regenerate/',
                                    data={'instruction': 'Synthetic rewrite'}, content_type='application/json')

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()['error'], 'AI generation failed. Please try again.')
        self.assertNotIn('provider-internal-details', response.content.decode())
        draft.refresh_from_db()
        self.assertEqual((draft.sections, draft.editor_state, draft.plain_text), before)
        self.assertEqual(draft.components.get().versions.count(), versions)
        self.assertEqual(draft.components.get().current_version.origin, 'human')

    @patch('apps.ai.services.OpenAICompatibleClient')
    def test_initial_provider_failure_or_empty_output_creates_no_draft(self, client):
        for result in (OpenAIBackendError('provider-internal-details'), '', '  \n '):
            with self.subTest(result=type(result).__name__):
                client.return_value.complete.side_effect = result if isinstance(result, Exception) else None
                client.return_value.complete.return_value = result if isinstance(result, str) else None
                response = self.client.post(f'/api/drafting-sessions/{self.session.pk}/draft/',
                                            data={}, content_type='application/json')
                self.assertEqual(response.status_code, 502)
                self.assertFalse(DraftDocument.objects.exists())
                self.assertNotIn('provider-internal-details', response.content.decode())

    @patch('apps.ai.services.OpenAICompatibleClient', side_effect=OpenAIError('constructor-internal-details'))
    def test_client_configuration_error_is_reported_without_provider_details(self, client):
        response = self.client.post(f'/api/drafting-sessions/{self.session.pk}/draft/',
                                    data={}, content_type='application/json')
        self.assertEqual(response.status_code, 502)
        self.assertNotIn('constructor-internal-details', response.content.decode())
        self.assertFalse(DraftDocument.objects.exists())

    @patch('apps.ai.services.OpenAICompatibleClient')
    def test_background_generation_reports_failed_instead_of_template_success(self, client):
        client.return_value.complete.side_effect = OpenAIBackendError('provider-internal-details')
        job = DraftGenerationJob.objects.create(session=self.session, created_by=self.user)
        _execute(job, user=self.user)
        job.refresh_from_db()
        self.assertEqual(job.status, 'failed')
        self.assertEqual(job.error, 'AI generation failed. Please try again.')
        self.assertEqual(job.draft_ids, [])
        self.assertFalse(DraftDocument.objects.exists())

    @override_settings(AI_DRAFTING_ENABLED=False)
    @patch('apps.ai.services.OpenAICompatibleClient')
    def test_disabled_generation_is_template_origin_and_refinement_is_rejected(self, client):
        draft = create_draft(self.session)
        section = draft.sections[0]
        self.assertEqual(section['origin'], 'template')
        self.assertEqual(section['aiGeneration'], {'status': 'disabled'})
        self.assertEqual(draft.components.get().current_version.origin, 'template')
        response = self.client.post(f'/api/drafts/{draft.pk}/blocks/body/regenerate/',
                                    data={}, content_type='application/json')
        self.assertEqual(response.status_code, 502)
        self.assertIn('turned off', response.json()['error'])
        client.assert_not_called()
        self.assertEqual(draft.components.get().versions.count(), 1)

    @patch('apps.ai.services.OpenAICompatibleClient')
    def test_successful_refinement_records_actual_ai_version(self, client):
        draft = self.existing_draft()
        client.return_value = SimpleNamespace(complete=lambda **kwargs: 'Actual synthetic model text.')
        response = self.client.post(f'/api/drafts/{draft.pk}/blocks/body/regenerate/',
                                    data={}, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        draft.refresh_from_db()
        self.assertEqual(draft.sections[0]['body'], 'Actual synthetic model text.')
        self.assertEqual(draft.sections[0]['aiGeneration'], {'status': 'succeeded'})
        self.assertEqual(draft.components.get().current_version.origin, 'ai')
