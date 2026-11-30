"""PostgreSQL + real adapter + shared fake S3 service; no AWS access."""
from io import BytesIO
import os
from unittest.mock import patch
import unittest
from uuid import UUID

from botocore.exceptions import ClientError, ReadTimeoutError
from fastapi.testclient import TestClient
from sqlalchemy import text
from pypdf import PdfReader

from backend.app.main import create_app
from backend.app.inference import FakePhotoAnalyzer
from backend.tests.test_postgresql_repository import PostgreSQLFixture
from backend.tests.test_s3_storage import OfflineTests
from backend.tests.test_persistence_runtime import register, pixels


class SharedObjects:
    def __init__(self):
        self.values = {}
        self.puts = 0
        self.fail_put = False
        self.lose_ack = False
        self.fail_read = False
        self.before_io = lambda: None


class FakeS3Client:
    def __init__(self, shared):
        self.shared = shared
        self.closed = False

    def head_bucket(self, **kwargs):
        return {}

    def get_object(self, *, Bucket, Key):
        self.shared.before_io()
        if self.shared.fail_read:
            raise ClientError({'Error': {'Code':'AccessDenied','Message':'private diagnostic'},
                               'ResponseMetadata': {'HTTPStatusCode':403}}, 'GetObject')
        if Key not in self.shared.values:
            raise ClientError({'Error': {'Code':'NoSuchKey'}, 'ResponseMetadata': {'HTTPStatusCode':404}}, 'GetObject')
        raw = self.shared.values[Key]
        return {'Body': BytesIO(raw), 'ContentLength': len(raw)}

    def put_object(self, *, Bucket, Key, Body, ContentType, IfNoneMatch):
        self.shared.before_io()
        assert IfNoneMatch == '*'
        self.shared.puts += 1
        if self.shared.fail_put:
            raise ReadTimeoutError(endpoint_url='https://private.invalid')
        if Key in self.shared.values:
            raise ClientError({'Error': {'Code':'PreconditionFailed'}, 'ResponseMetadata': {'HTTPStatusCode':412}}, 'PutObject')
        self.shared.values[Key] = bytes(Body)
        if self.shared.lose_ack:
            raise ReadTimeoutError(endpoint_url='https://private.invalid')
        return {}

    def close(self):
        self.closed = True


@unittest.skipUnless(os.environ.get('ROOMPROOF_TEST_DATABASE_URL'), 'requires disposable PostgreSQL database')
class S3PersistenceTests(PostgreSQLFixture, OfflineTests):
    def setUp(self):
        database_url = os.environ['ROOMPROOF_TEST_DATABASE_URL']
        super().setUp()
        os.environ['ROOMPROOF_TEST_DATABASE_URL'] = database_url
        self.database()
        with self.engine.connect() as c:
            schema = c.scalar(text('select current_schema()'))
        url = self.engine.url.update_query_dict({'options':f'-csearch_path={schema}'}).render_as_string(hide_password=False)
        os.environ.update(ROOMPROOF_REPOSITORY='postgresql', ROOMPROOF_DATABASE_URL=url,
                          ROOMPROOF_IMAGE_STORAGE='s3', ROOMPROOF_S3_BUCKET='synthetic-bucket',
                          ROOMPROOF_S3_REGION='us-east-1')
        self.shared = SharedObjects()
        self.clients = []
        def factory(*args, **kwargs):
            client = FakeS3Client(self.shared)
            self.clients.append(client)
            return client
        self.enterContext(patch('boto3.client', side_effect=factory))
        self.enterContext(patch('backend.app.runtime.OpenAI', side_effect=AssertionError('provider forbidden')))

    def app(self):
        app = create_app()
        engine = app.state.inspection_service.repository._engine
        self.shared.before_io = lambda: self.assertEqual(engine.pool.checkedout(), 0)
        return app

    def test_restart_preserves_evidence_review_and_pdf_without_reupload(self):
        with TestClient(self.app()) as first:
            iid, pid, url = register(first)
            self.assertEqual(first.put(url, content=pixels()).status_code, 204)
            analyzed = first.post(f'/inspections/{iid}/photos/{pid}/analyses').json()
            fid = analyzed['findings'][0]['id']
            reviewed = first.post(f'/inspections/{iid}/findings/{fid}/review',
                json={'action':'confirm','reportable':True}).json()
        self.assertTrue(self.clients[0].closed)
        with TestClient(self.app()) as second, patch.object(FakePhotoAnalyzer, 'analyze', side_effect=AssertionError('must not reanalyze')):
            self.assertEqual(second.get(url).status_code, 200)
            self.assertEqual(second.get(f'/inspections/{iid}').json(), reviewed)
            preview = second.get(f'/inspections/{iid}/report').json()
            self.assertTrue(preview['export_ready'])
            self.assertEqual(preview['unavailable_evidence'], 0)
            pdf = second.get(f'/inspections/{iid}/report.pdf')
            self.assertEqual(pdf.status_code, 200)
            self.assertTrue(pdf.content.startswith(b'%PDF'))
            pdf_text = ' '.join(' '.join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages).split())
            self.assertIn('This report is a snapshot at export.', pdf_text)
            self.assertIn('storage availability and retention depend on the configured system.', pdf_text)
            self.assertNotIn('storage is transient', pdf_text)
        self.assertTrue(self.clients[1].closed)
        self.assertEqual(self.shared.puts, 1)
        self.assertEqual(list(self.shared.values), [f'v1/inspections/{iid}/photos/{pid}/original'])

    def test_write_failure_leaves_binding_and_matching_retry_restores(self):
        with TestClient(self.app()) as http:
            iid, pid, url = register(http)
            self.shared.fail_put = True
            result = http.put(url, content=pixels())
            self.assertEqual(result.status_code, 503)
            self.assertNotIn('private', result.text)
            repo = http.app.state.inspection_service.repository
            bound = repo.get_content_binding(UUID(pid))
            self.assertIsNotNone(bound)
            self.assertEqual(self.shared.puts, 1)
            self.assertEqual(self.shared.values, {})
            self.assertEqual(http.put(url, content=pixels('black')).status_code, 409)
            self.assertEqual(self.shared.puts, 1)
            self.shared.fail_put = False
            self.assertEqual(http.put(url, content=pixels()).status_code, 204)
            self.assertEqual(repo.get_content_binding(UUID(pid)), bound)
            self.assertEqual(http.get(url).status_code, 200)

    def test_lost_acknowledgement_retry_does_not_write_again(self):
        with TestClient(self.app()) as http:
            _, _, url = register(http)
            self.shared.lose_ack = True
            self.assertEqual(http.put(url, content=pixels()).status_code, 503)
            self.assertEqual(self.shared.puts, 1)
            self.assertEqual(http.put(url, content=pixels()).status_code, 409)
            self.assertEqual(http.get(url).status_code, 200)
            self.assertEqual(self.shared.puts, 1)

    def test_binding_failure_never_reaches_object_write(self):
        from backend.app.persistence.repository import RepositoryUnavailable
        with TestClient(self.app()) as http:
            _, _, url = register(http)
            repo = http.app.state.inspection_service.repository
            with patch.object(repo, 'bind_content_identity', side_effect=RepositoryUnavailable('safe')):
                self.assertEqual(http.put(url, content=pixels()).status_code, 503)
            self.assertEqual(self.shared.puts, 0)
            self.assertEqual(self.shared.values, {})

    def test_missing_corrupt_and_unavailable_are_distinct(self):
        with TestClient(self.app()) as http:
            iid, pid, url = register(http)
            self.assertEqual(http.get(url).status_code, 404)
            self.assertEqual(http.put(url, content=pixels()).status_code, 204)
            key = next(iter(self.shared.values))
            original = self.shared.values.pop(key)
            self.assertEqual(http.get(url).status_code, 404)
            self.assertEqual(http.put(url, content=pixels()).status_code, 204)
            self.shared.values[key] = pixels('black')
            for result in (http.get(url), http.put(url, content=pixels())):
                self.assertEqual(result.status_code, 422)
                self.assertEqual(result.json()['detail']['code'], 'content_integrity')
            self.shared.values[key] = original
            self.shared.fail_read = True
            for result in (http.get(url), http.put(url, content=pixels())):
                self.assertEqual(result.status_code, 503)
                self.assertNotIn('private', result.text)
            self.assertEqual(self.shared.puts, 2)

    def test_corrupt_approved_evidence_blocks_report_and_pdf(self):
        with TestClient(self.app()) as http:
            iid, pid, url = register(http)
            http.put(url, content=pixels())
            fid = http.post(f'/inspections/{iid}/photos/{pid}/analyses').json()['findings'][0]['id']
            http.post(f'/inspections/{iid}/findings/{fid}/review', json={'action':'confirm','reportable':True})
            self.shared.values[next(iter(self.shared.values))] = pixels('black')
            self.assertFalse(http.get(f'/inspections/{iid}/report').json()['export_ready'])
            self.assertEqual(http.get(f'/inspections/{iid}/report.pdf').status_code, 409)
