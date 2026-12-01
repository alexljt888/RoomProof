"""PostgreSQL + real adapter + shared fake S3 service; no AWS access."""
from io import BytesIO
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
from uuid import UUID

from botocore.exceptions import ClientError, ReadTimeoutError
from fastapi.testclient import TestClient
from starlette.routing import Mount
from sqlalchemy import text
from pypdf import PdfReader

from backend.app.main import create_app
from backend.app import production
from backend.app.demo_access import COOKIE_NAME
from backend.app.inference import FakePhotoAnalyzer
from backend.tests.test_postgresql_repository import PostgreSQLFixture
from backend.tests.test_s3_storage import OfflineTests
from backend.tests.test_persistence_runtime import register, pixels


class SharedObjects:
    def __init__(self):
        self.lock = Lock()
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
        assert not self.closed
        self.shared.before_io()
        with self.shared.lock:
            if self.shared.fail_read:
                raise ClientError({'Error': {'Code':'AccessDenied','Message':'private diagnostic'},
                                   'ResponseMetadata': {'HTTPStatusCode':403}}, 'GetObject')
            if Key not in self.shared.values:
                raise ClientError({'Error': {'Code':'NoSuchKey'}, 'ResponseMetadata': {'HTTPStatusCode':404}}, 'GetObject')
            raw = self.shared.values[Key]
        return {'Body': BytesIO(raw), 'ContentLength': len(raw)}

    def put_object(self, *, Bucket, Key, Body, ContentType, IfNoneMatch):
        assert not self.closed
        self.shared.before_io()
        assert IfNoneMatch == '*'
        with self.shared.lock:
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


class S3Fixture(PostgreSQLFixture, OfflineTests):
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


@unittest.skipUnless(os.environ.get('ROOMPROOF_TEST_DATABASE_URL'), 'requires disposable PostgreSQL database')
class S3PersistenceTests(S3Fixture):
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


@unittest.skipUnless(os.environ.get('ROOMPROOF_TEST_DATABASE_URL'), 'requires disposable PostgreSQL database')
class IndependentInstanceTests(S3Fixture):
    def pair(self):
        apps = [create_app(), create_app()]
        services = [app.state.inspection_service for app in apps]
        self.assertIsNot(services[0], services[1])
        self.assertIsNot(services[0].repository, services[1].repository)
        self.assertIsNot(services[0].repository._engine, services[1].repository._engine)
        self.assertIsNot(services[0].analyzer, services[1].analyzer)
        self.assertIsNot(self.clients[0], self.clients[1])
        return tuple(self.enterContext(TestClient(app)) for app in apps)

    def assert_identity(self, http, pid, raw):
        binding = http.app.state.inspection_service.repository.get_content_binding(UUID(pid))
        self.assertEqual(binding.original_sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(binding.byte_length, len(raw))
        self.assertEqual(list(self.shared.values.values()), [raw])

    def test_cross_instance_reads_and_independent_shutdown(self):
        a, b = self.pair()
        iid, pid, url = register(a)
        raw = pixels()
        self.assertEqual(a.put(url, content=raw).status_code, 204)
        self.assertEqual(a.get(f'/inspections/{iid}').json(), b.get(f'/inspections/{iid}').json())
        self.assertEqual(a.get(url).content, b.get(url).content)
        # Close A's lifespan before exercising B. Registered context cleanup is idempotent.
        a.__exit__(None, None, None)
        self.assertTrue(self.clients[0].closed)
        self.assertFalse(self.clients[1].closed)
        self.assertEqual(b.get(url).status_code, 200)
        self.assert_identity(b, pid, raw)

    def race_uploads(self, different):
        a, b = self.pair()
        _, pid, url = register(a)
        barrier = Barrier(2)
        # Both HTTP existence checks finish before either binds identity/writes.
        for http in (a, b):
            content = http.app.state.photo_content
            original = content.upload
            def upload(*args, original=original):
                barrier.wait(timeout=5)
                return original(*args)
            self.enterContext(patch.object(content, 'upload', side_effect=upload))
        raws = [pixels(), pixels('black') if different else pixels()]
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(http.put, url, content=raw) for http, raw in zip((a,b), raws)]
            results = [future.result(timeout=10) for future in futures]
        self.assertEqual(sorted(r.status_code for r in results), [204,409])
        winner = raws[next(i for i, r in enumerate(results) if r.status_code == 204)]
        for http in (a,b):
            self.assert_identity(http, pid, winner)
            self.assertEqual(http.get(url).status_code, 200)
        self.assertEqual(self.shared.puts, 1 if different else 2)

    def test_competing_identical_uploads(self):
        self.race_uploads(False)

    def test_competing_different_uploads(self):
        self.race_uploads(True)

    def test_other_instance_restores_only_bound_bytes_after_write_failure(self):
        a, b = self.pair()
        _, pid, url = register(a)
        self.shared.fail_put = True
        self.assertEqual(a.put(url, content=pixels()).status_code, 503)
        self.shared.fail_put = False
        self.assertEqual(b.put(url, content=pixels('black')).status_code, 409)
        self.assertEqual(b.put(url, content=pixels()).status_code, 204)
        self.assert_identity(a, pid, pixels())
        self.assertEqual(a.get(url).status_code, 200)

    def test_competing_analysis_executes_once_and_is_visible_to_both(self):
        a, b = self.pair()
        iid, _, url = register(a)
        a.put(url, content=pixels())
        route = url.removesuffix('/content') + '/analyses'
        entered, release = Event(), Event()
        original = FakePhotoAnalyzer.analyze
        def analyze(analyzer, photo):
            entered.set()
            if not release.wait(timeout=5):
                raise AssertionError('analysis release timed out')
            return original(analyzer, photo)
        with patch.object(FakePhotoAnalyzer, 'analyze', autospec=True, side_effect=analyze) as executed:
            with ThreadPoolExecutor(1) as pool:
                first = pool.submit(a.post, route)
                try:
                    self.assertTrue(entered.wait(timeout=5))
                    self.assertEqual(b.get(f'/inspections/{iid}').json()['analyses'][0]['status'], 'pending')
                    self.assertEqual(b.post(route).status_code, 409)
                finally:
                    release.set()
                self.assertEqual(first.result(timeout=10).status_code, 200)
            self.assertEqual(executed.call_count, 1)
        states = [h.get(f'/inspections/{iid}').json() for h in (a,b)]
        self.assertEqual(states[0], states[1])
        self.assertEqual(states[0]['analyses'][0]['status'], 'succeeded')
        self.assertEqual(len(states[0]['findings']), 1)

    def test_competing_reviews_preserve_one_approved_snapshot_and_report(self):
        a, b = self.pair()
        iid, pid, url = register(a)
        a.put(url, content=pixels())
        fid = a.post(url.removesuffix('/content') + '/analyses').json()['findings'][0]['id']
        barrier = Barrier(2)
        def review(http, description):
            barrier.wait(timeout=5)
            return http.post(f'/inspections/{iid}/findings/{fid}/review', json={
                'action':'edit_and_confirm', 'category':'scratch', 'surface':'wall',
                'location':'center', 'description':description, 'evidence_photo_ids':[pid], 'reportable':True})
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(review, h, desc) for h, desc in zip((a,b), ('Approved A','Approved B'))]
            results = [f.result(timeout=10) for f in futures]
        self.assertEqual(sorted(r.status_code for r in results), [200,409])
        winner = ('Approved A','Approved B')[next(i for i,r in enumerate(results) if r.status_code == 200)]
        states = [h.get(f'/inspections/{iid}').json() for h in (a,b)]
        self.assertEqual(states[0], states[1])
        for http in (a,b):
            report = http.get(f'/inspections/{iid}/report').json()
            self.assertTrue(report['export_ready'])
            self.assertEqual(report['rooms'][0]['findings'][0]['description'], winner)
            self.assertEqual(report['rooms'][0]['findings'][0]['evidence_photo_ids'], [pid])
            self.assertEqual(http.get(url).status_code, 200)
            pdf = http.get(f'/inspections/{iid}/report.pdf')
            self.assertEqual(pdf.status_code, 200)
            self.assertIn(winner, ' '.join(p.extract_text() for p in PdfReader(BytesIO(pdf.content)).pages))


@unittest.skipUnless(os.environ.get('ROOMPROOF_TEST_DATABASE_URL'), 'requires disposable PostgreSQL database')
class ProductionInstanceTests(S3Fixture):
    def test_production_instances_share_session_workflow_and_independent_lifecycles(self):
        origin = 'https://demo.example.test'
        password = 'synthetic-production-demo-password'
        os.environ.update(
            ROOMPROOF_PUBLIC_ORIGIN=origin, ROOMPROOF_DEMO_PASSWORD=password,
            ROOMPROOF_SESSION_SECRET='synthetic-production-session-secret-for-tests',
            ROOMPROOF_ANALYZER='fake',
        )
        directory = Path(self.enterContext(TemporaryDirectory()))
        (directory / 'assets').mkdir()
        (directory / 'index.html').write_text('<html>Synthetic frontend</html>')
        self.enterContext(patch.object(production, 'FRONTEND_DIST', directory))
        apps = [production.create_app(), production.create_app()]
        self.assertIsNot(apps[0], apps[1])
        # Inspect composition identity only; all workflow operations use gated HTTP.
        apis = [next(route.app for route in app.routes
                     if isinstance(route, Mount) and route.path == '/api') for app in apps]
        services = [api.state.inspection_service for api in apis]
        self.assertIsNot(services[0], services[1])
        self.assertIsNot(services[0].repository, services[1].repository)
        self.assertIsNot(services[0].repository._engine, services[1].repository._engine)
        self.assertIsNot(services[0].analyzer, services[1].analyzer)
        self.assertIsNot(self.clients[0], self.clients[1])
        a, b = [self.enterContext(TestClient(app, base_url=origin, follow_redirects=False)) for app in apps]
        self.assertEqual(b.get('/api/inspections').status_code, 401)
        self.assertEqual(a.post('/unlock', data={'password': password},
                                headers={'Origin': origin}).status_code, 303)
        # Transfer only the browser cookie; no shared session registry or login on B.
        for cookie in a.cookies.jar:
            if cookie.name == COOKIE_NAME:
                b.cookies.jar.set_cookie(cookie)
        self.assertEqual(b.get('/').status_code, 200)
        for http in (a, b):
            for invalid in (None, 'null', 'https://foreign.example.test'):
                headers = {} if invalid is None else {'Origin': invalid}
                for path in ('/unlock', '/logout', '/api/inspections'):
                    self.assertEqual(http.post(path, headers=headers).status_code, 403)
            self.assertEqual(http.get('/api/inspections').json(), [])
            http.headers['Origin'] = origin

        response = a.post('/api/inspections', json={
            'property_details': {'address': 'Synthetic property'}, 'renter_name': 'Synthetic renter'})
        self.assertEqual(response.status_code, 201)
        iid = response.json()['id']
        root = f'/api/inspections/{iid}'
        response = a.post(root + '/rooms', json={'name': 'Synthetic room'})
        self.assertEqual(response.status_code, 201)
        rid = response.json()['rooms'][0]['id']
        response = a.post(root + f'/rooms/{rid}/photos', json={
            'original_filename': 'synthetic.png', 'declared_media_type': 'image/png'})
        self.assertEqual(response.status_code, 201)
        pid = response.json()['photos'][0]['id']
        photo = root + f'/photos/{pid}'
        raw = pixels()
        self.assertEqual(a.put(photo + '/content', content=raw).status_code, 204)
        self.assertEqual(a.get(root).json(), b.get(root).json())
        self.assertEqual(b.get(photo + '/content').content, raw)
        response = a.post(photo + '/analyses')
        self.assertEqual(response.status_code, 200)
        fid = response.json()['findings'][0]['id']
        state = b.get(root).json()
        self.assertEqual(state, a.get(root).json())
        self.assertEqual(state['analyses'][0]['status'], 'succeeded')
        self.assertFalse(b.get(root + '/report').json()['export_ready'])
        response = b.post(root + f'/findings/{fid}/review', json={
            'action': 'edit_and_confirm', 'category': 'scratch', 'surface': 'wall',
            'location': 'center', 'description': 'Synthetic approved observation',
            'evidence_photo_ids': [pid], 'reportable': True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(a.get(root).json(), b.get(root).json())
        self.assertEqual(a.get(root + '/report').json(), b.get(root + '/report').json())
        a.__exit__(None, None, None)
        self.assertTrue(self.clients[0].closed)
        self.assertFalse(self.clients[1].closed)
        report = b.get(root + '/report').json()
        self.assertTrue(report['export_ready'])
        finding = report['rooms'][0]['findings'][0]
        self.assertEqual(finding['description'], 'Synthetic approved observation')
        self.assertEqual(finding['evidence_photo_ids'], [pid])
        self.assertEqual(b.get(photo + '/content').content, raw)
        pdf = b.get(root + '/report.pdf')
        self.assertEqual(pdf.status_code, 200)
        self.assertIn('Synthetic approved observation',
                      ' '.join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages))
        self.assertEqual(b.post('/logout').status_code, 303)
        self.assertEqual(b.get(root).status_code, 401)
