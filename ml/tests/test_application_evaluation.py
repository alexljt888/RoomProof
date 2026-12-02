"""Synthetic adapter integration; client construction and sockets forbidden by CI runner."""
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from ml.evaluation import application as app
from ml.evaluation.schema import Label, load_dataset


class ApplicationEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        with BytesIO() as buffer:
            Image.new('RGB', (8, 6), 'white').save(buffer, format='PNG')
            self.content = buffer.getvalue()
        (self.root / 'synthetic.png').write_bytes(self.content)
        self.manifest = self.root / 'manifest.jsonl'
        self.labels = self.root / 'labels.jsonl'
        self.manifest.write_text(json.dumps(dict(image_id='img001', path='synthetic.png',
            sha256=app.file_hash(self.root / 'synthetic.png'), split='development', scene_group='synthetic')) + '\n')
        self.labels.write_text(Label(image_id='img001', visible_mark='no', reportable_damage='no',
                                     observations=[]).model_dump_json() + '\n')
        self.config, _, _ = app.configuration(self.manifest, self.labels, 'development', 'synthetic-model')
        self.client = Mock()
        self.client.with_options.return_value = self.client
        self.client.responses.parse.return_value = SimpleNamespace(status='completed', output=[],
            model='synthetic-model', output_parsed=app.ProviderResult(
                outcome='no_visible_findings', findings=[], limitations=[]))

    def record(self):
        return app.analyze_bytes('img001', self.content, self.client, self.config)

    def save(self, record=None):
        (self.root / 'config.json').write_text(json.dumps(self.config))
        (self.root / 'predictions.jsonl').write_text((record or self.record()).model_dump_json() + '\n')

    def test_real_adapter_request_and_clean_mapping(self):
        result = self.record()
        self.assertEqual(result.prediction.result.assessment, 'no_visible_damage')
        self.client.responses.parse.assert_called_once()
        self.client.with_options.assert_called_once_with(timeout=90.0, max_retries=0)
        request = self.client.responses.parse.call_args.kwargs
        self.assertEqual(request['instructions'], app.PROMPT)
        self.assertIs(request['text_format'], app.ProviderResult)
        self.assertEqual(request['input'][0]['content'][0]['detail'], 'high')
        self.assertTrue(request['input'][0]['content'][0]['image_url'].startswith('data:image/png;base64,'))
        self.assertNotIn('max_output_tokens', request)
        self.assertFalse(request['store'])
        self.assertEqual(result.provenance['original_sha256'], app.file_hash(self.root / 'synthetic.png'))
        self.assertEqual(self.config['max_prepared_image_bytes'], 20971520)

    def test_chip_countertop_and_usefulness_false_positive(self):
        self.client.responses.parse.return_value.output_parsed = app.ProviderResult(
            outcome='findings_present', findings=[dict(category='chip', surface='countertop',
                location='center', description='Missing material', certainty='clear')], limitations=[])
        self.labels.write_text(Label(image_id='img001', visible_mark='yes', reportable_damage='no',
            observations=[dict(category='chip', surface='countertop', reportable='no')]).model_dump_json() + '\n')
        self.config, _, _ = app.configuration(self.manifest, self.labels, 'development', 'synthetic-model')
        self.save()
        report = app.score(self.manifest, self.labels, self.root)
        self.assertEqual(report['targets']['visible_mark']['counts']['TP'], 1)
        self.assertEqual(report['targets']['reportable_damage']['counts']['FP'], 1)
        self.assertEqual(report['targets']['visible_mark']['categories']['chip']['support'], 1)

    def test_uncertain_is_abstention_not_negative(self):
        self.client.responses.parse.return_value.output_parsed = app.ProviderResult(
            outcome='uncertain', findings=[], limitations=['Blur'])
        self.save()
        report = app.score(self.manifest, self.labels, self.root)
        self.assertEqual(report['targets']['visible_mark']['counts']['uncertain'], 1)
        self.assertEqual(report['targets']['visible_mark']['precision']['value'], 'N/A')

    def test_provider_failure_safe_no_retry(self):
        self.client.responses.parse.side_effect = RuntimeError('secret diagnostic')
        result = self.record()
        self.assertEqual(result.prediction.status, 'api_error')
        self.assertNotIn('secret', result.model_dump_json())
        self.client.responses.parse.assert_called_once()
        self.save(result)
        self.assertEqual(app.score(self.manifest, self.labels, self.root)['api_failure_rate']['value'], 1)

    def test_invalid_response_separate_from_image_error(self):
        self.client.responses.parse.return_value.output_parsed = None
        self.assertEqual(self.record().prediction.status, 'invalid_response')
        self.client.reset_mock()
        result = app.analyze_bytes('img001', b'invalid image', self.client, self.config)
        self.assertEqual(result.prediction.status, 'image_error')
        self.client.responses.parse.assert_not_called()

    def test_provenance_run_and_target_rejected(self):
        for change in ('run', 'provenance', 'target'):
            with self.subTest(change=change):
                record = self.record()
                if change == 'run':
                    record.run_id = 'different'
                elif change == 'provenance':
                    record.provenance['prompt_sha256'] = '0' * 64
                else:
                    record.target = 'baseline_v1'
                self.save(record)
                with self.assertRaises(ValueError):
                    app.score(self.manifest, self.labels, self.root)

    def test_config_and_label_mutation_rejected(self):
        self.save()
        self.config['model'] = 'changed'
        (self.root / 'config.json').write_text(json.dumps(self.config))
        with self.assertRaises(ValueError):
            app.score(self.manifest, self.labels, self.root)
        self.config, _, _ = app.configuration(self.manifest, self.labels, 'development', 'synthetic-model')
        self.save()
        self.labels.write_text(self.labels.read_text() + '\n')
        with self.assertRaises(ValueError):
            app.score(self.manifest, self.labels, self.root)

    def test_missing_predictions_count_as_errors(self):
        self.save()
        (self.root / 'predictions.jsonl').write_text('')
        report = app.score(self.manifest, self.labels, self.root)
        self.assertEqual(report['targets']['visible_mark']['counts']['error'], 1)
        self.assertEqual(report['structured_output_validity']['value'], 'N/A')

    def test_split_isolation_and_empty_held_out(self):
        with self.assertRaises(ValueError):
            app.configuration(self.manifest, self.labels, 'held_out', 'synthetic-model')
        entry = json.loads(self.manifest.read_text())
        entry.update(image_id='img002', split='held_out', sha256='0' * 64)
        self.manifest.write_text(self.manifest.read_text() + json.dumps(entry) + '\n')
        self.labels.write_text(self.labels.read_text() + Label(image_id='img002', visible_mark='no',
                               reportable_damage='no', observations=[]).model_dump_json() + '\n')
        with self.assertRaisesRegex(ValueError, 'scene_group'):
            load_dataset(self.manifest, self.labels)

    def test_no_authorization_or_key_never_constructs_client(self):
        with patch('openai.OpenAI') as client, patch.dict('os.environ', {}, clear=True):
            with self.assertRaises(ValueError):
                app.run(self.manifest, self.labels, 'development', 'synthetic-model')
            with self.assertRaises(ValueError):
                app.run(self.manifest, self.labels, 'development', 'synthetic-model', True)
            client.assert_not_called()

    def test_mocked_batch_stops_on_failure_and_scores_without_client(self):
        # A second independent synthetic scene would be next, but must not be called.
        with BytesIO() as buffer:
            Image.new('RGB', (8, 6), 'blue').save(buffer, format='PNG')
            (self.root / 'second.png').write_bytes(buffer.getvalue())
        entry = dict(image_id='img002', path='second.png',
                     sha256=app.file_hash(self.root / 'second.png'),
                     split='development', scene_group='second')
        self.manifest.write_text(self.manifest.read_text() + json.dumps(entry) + '\n')
        self.labels.write_text(self.labels.read_text() + Label(image_id='img002', visible_mark='no',
            reportable_damage='no', observations=[]).model_dump_json() + '\n')
        config, selected, truth = app.configuration(self.manifest, self.labels, 'development', 'synthetic-model')
        self.client.responses.parse.side_effect = RuntimeError('private raw diagnostic')
        self.client.__enter__ = Mock(return_value=self.client)
        self.client.__exit__ = Mock(return_value=False)
        with patch('openai.OpenAI', return_value=self.client) as constructor, \
                patch.dict('os.environ', {'OPENAI_API_KEY': 'synthetic-test-only'}, clear=True), \
                patch.object(app, 'ROOT', self.root), \
                patch.object(app, 'configuration', return_value=(config, selected, truth)):
            directory = app.run(self.manifest, self.labels, 'development', 'synthetic-model', True)
            self.assertEqual(constructor.call_args.kwargs['max_retries'], 0)
        self.client.responses.parse.assert_called_once()
        with patch('openai.OpenAI', side_effect=AssertionError('Scoring must be offline')):
            report = app.score(self.manifest, self.labels, directory)
        self.assertEqual(report['api_errors'], 1)
        self.assertEqual(report['missing'], 1)
        self.assertEqual(report['targets']['visible_mark']['counts']['error'], 2)
        self.assertNotIn('private raw diagnostic', (directory / 'predictions.jsonl').read_text())

    def test_held_out_uses_only_held_out_labels(self):
        entry = json.loads(self.manifest.read_text())
        entry['split'] = 'held_out'
        self.manifest.write_text(json.dumps(entry) + '\n')
        self.config, _, _ = app.configuration(self.manifest, self.labels, 'held_out', 'synthetic-model')
        self.save()
        report = app.score(self.manifest, self.labels, self.root)
        self.assertEqual(report['split'], 'held_out')
        self.assertEqual(report['total'], 1)
        self.assertEqual(report['targets']['visible_mark']['counts']['TN'], 1)

    def test_external_run_and_offline_score_cli(self):
        directory = self.root / 'external' / 'run'
        self.client.__enter__ = Mock(return_value=self.client)
        self.client.__exit__ = Mock(return_value=False)
        common = ['--manifest', str(self.manifest), '--labels', str(self.labels)]
        with patch('openai.OpenAI', return_value=self.client), \
                patch.dict('os.environ', {'OPENAI_API_KEY': 'synthetic-test-only'}, clear=True), \
                patch('sys.argv', ['application', 'run', *common, '--split', 'development',
                      '--model', 'synthetic-model', '--authorize-real-inference',
                      '--output-dir', str(directory)]):
            app.main()
        self.assertEqual({p.name for p in directory.iterdir()}, {'config.json', 'predictions.jsonl'})
        self.client.responses.parse.assert_called_once()
        with patch('openai.OpenAI', side_effect=AssertionError('Must not construct client')), \
                patch('sys.argv', ['application', 'score', *common, '--run', str(directory)]):
            app.main()
        metrics = json.loads((directory / 'metrics.json').read_text())
        self.assertEqual(metrics['targets']['visible_mark']['counts']['TN'], 1)
        # External paths retain frozen-label validation.
        self.labels.write_text(self.labels.read_text() + '\n')
        with self.assertRaises(ValueError):
            app.score(self.manifest, self.labels, directory)

    def test_existing_output_directory_rejected_before_client(self):
        with patch('openai.OpenAI') as client, \
                patch.dict('os.environ', {'OPENAI_API_KEY': 'synthetic-test-only'}, clear=True):
            with self.assertRaises(FileExistsError):
                app.run(self.manifest, self.labels, 'development', 'synthetic-model', True,
                        output_dir=self.root)
            client.assert_not_called()
        self.assertFalse((self.root / 'config.json').exists())

    def test_score_cli_missing_or_invalid_directory(self):
        common = ['application', 'score', '--manifest', str(self.manifest), '--labels', str(self.labels)]
        for extra in ([], ['--run', str(self.root / 'absent')],
                      ['--run', str(self.manifest)], ['--run', str(self.root)]):
            with self.subTest(extra=extra), patch('sys.argv', common + extra), \
                    patch('sys.stderr'), patch('openai.OpenAI') as client:
                with self.assertRaises(SystemExit) as caught:
                    app.main()
                self.assertEqual(caught.exception.code, 2)
                client.assert_not_called()
        self.assertFalse((self.root / 'metrics.json').exists())
