"""Offline production routing/gate tests; no credentials, private files or providers."""
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import socket
import time
import unittest
from unittest.mock import patch, Mock

from fastapi.testclient import TestClient

from backend.app import production
from backend.app.demo_access import COOKIE_NAME, SESSION_SECONDS, DemoAccess
from backend.app.main import create_app as development_app

ORIGIN = 'https://demo.example.test'
PASSWORD = 'synthetic-demo-password-for-tests'
SECRET = 'synthetic-session-signing-secret-for-tests'


class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        for owner, name in ((socket, 'getaddrinfo'), (socket.socket, 'connect'), (socket.socket, 'connect_ex')):
            self.enterContext(patch.object(owner, name, side_effect=AssertionError('network forbidden')))
        self.api = development_app()
        self.closed = Mock()
        original_lifespan = self.api.router.lifespan_context
        @asynccontextmanager
        async def lifespan(app):
            async with original_lifespan(app):
                try:
                    yield
                finally:
                    self.closed()
        self.api.router.lifespan_context = lifespan
        os.environ.update(ROOMPROOF_PUBLIC_ORIGIN=ORIGIN, ROOMPROOF_DEMO_PASSWORD=PASSWORD,
                          ROOMPROOF_SESSION_SECRET=SECRET, ROOMPROOF_REPOSITORY='postgresql',
                          ROOMPROOF_IMAGE_STORAGE='s3', ROOMPROOF_ANALYZER='fake')
        directory = Path(self.enterContext(TemporaryDirectory()))
        (directory / 'assets').mkdir()
        (directory / 'index.html').write_text('<html>synthetic frontend</html>')
        (directory / 'assets' / 'app.js').write_text('/* synthetic asset */')
        self.directory = directory
        self.enterContext(patch.object(production, 'FRONTEND_DIST', directory))
        self.factory = self.enterContext(patch.object(production, 'create_api', return_value=self.api))
        self.client = self.enterContext(TestClient(production.create_app(), base_url=ORIGIN, follow_redirects=False))

    def unlock(self, password=PASSWORD, **kwargs):
        return self.client.post('/unlock', data={'password': password}, headers={'Origin': ORIGIN}, **kwargs)

    def test_health_is_public_minimal_and_not_a_dependency_probe(self):
        for host in (ORIGIN, 'http://internal-health.test'):
            response = self.client.get(host + '/healthz')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {'status': 'ok'})
        self.assertEqual(self.client.post('/healthz').status_code, 403)

    def test_anonymous_ui_assets_redirect_to_unlock(self):
        for path in ('/', '/new', '/inspections/example', '/assets/app.js'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers['location'], '/unlock')
        page = self.client.get('/unlock')
        self.assertEqual(page.status_code, 200)
        self.assertIn('type="password"', page.text)
        self.assertNotIn(PASSWORD, page.text)

    def test_anonymous_api_evidence_pdf_and_analysis_blocked_before_handler(self):
        with patch.object(self.api.state.inspection_service, 'analyze_photo') as analyze:
            for path in ('/api', '/api/inspections', '/api/inspections/example/photos/photo/content',
                         '/api/inspections/example/report.pdf', '/api/docs', '/api/openapi.json'):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json(), {'error': 'Demo access required'})
            response = self.client.post('/api/inspections/example/photos/photo/analyses', headers={'Origin': ORIGIN})
            self.assertEqual(response.status_code, 401)
            analyze.assert_not_called()

    def test_unlock_sets_secure_cookie_without_password_and_serves_frontend(self):
        response = self.unlock()
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['location'], '/')
        cookie = response.headers['set-cookie']
        for flag in ('Secure', 'HttpOnly', 'SameSite=strict', 'Path=/', f'Max-Age={SESSION_SECONDS}', COOKIE_NAME):
            self.assertIn(flag, cookie)
        self.assertNotIn('Domain=', cookie)
        self.assertNotIn(PASSWORD, cookie)
        self.assertNotIn(SECRET, cookie)
        for path in ('/', '/new', '/inspections/example'):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertIn('synthetic frontend', page.text)
        self.assertEqual(self.client.get('/assets/app.js').text, '/* synthetic asset */')

    def test_wrong_password_does_not_grant_access_or_echo_input(self):
        response = self.unlock('private-wrong-password')
        self.assertEqual(response.status_code, 401)
        self.assertNotIn('private-wrong-password', response.text)
        self.assertNotIn('set-cookie', response.headers)
        self.assertEqual(self.client.get('/api/inspections').status_code, 401)

    def test_cookie_is_not_sent_on_http(self):
        self.unlock()
        self.assertEqual(self.client.get('http://demo.example.test/api/inspections').status_code, 401)

    def test_api_errors_never_become_html(self):
        self.unlock()
        for path in ('/api', '/api/', '/api/unknown', '/api/inspections/not-a-uuid'):
            response = self.client.get(path)
            self.assertIn(response.status_code, (404, 422))
            self.assertIn('application/json', response.headers['content-type'])
            self.assertNotIn('synthetic frontend', response.text)
        self.assertEqual(self.client.get('/assets/missing.js').status_code, 404)
        self.assertEqual(self.client.get('/unrelated').status_code, 404)

    def test_authenticated_api_uses_existing_service(self):
        self.unlock()
        response = self.client.post('/api/inspections', json={
            'property_details': {'address': 'Synthetic'}, 'renter_name': 'Synthetic'}, headers={'Origin': ORIGIN})
        self.assertEqual(response.status_code, 201)
        iid = response.json()['id']
        self.assertEqual(self.client.get(f'/api/inspections/{iid}').status_code, 200)
        self.assertEqual(len(self.client.get('/api/inspections').json()), 1)
        self.assertEqual(len(self.api.state.inspection_service.list_inspections()), 1)

    def test_mutations_require_exact_origin_even_with_valid_cookie(self):
        self.unlock()
        for origin in (None, 'null', 'https://attacker.test', ORIGIN + '.attacker.test', ORIGIN + '/'):
            headers = {} if origin is None else {'Origin': origin}
            for method, path in (('POST','/unlock'), ('POST','/logout'), ('POST','/api/inspections'),
                                 ('PUT','/api/inspections/example/photos/photo/content'), ('DELETE','/api/unknown')):
                response = self.client.request(method, path, headers=headers)
                self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.post('/logout', headers={'Origin':ORIGIN, 'Sec-Fetch-Site':'cross-site'}).status_code, 403)
        self.assertEqual(self.api.state.inspection_service.list_inspections(), [])

    def test_invalid_host_is_rejected(self):
        self.assertEqual(self.client.get('/unlock', headers={'Host':'attacker.test'}).status_code, 400)

    def test_logout_clears_cookie_and_requires_unlock_again(self):
        self.unlock()
        response = self.client.post('/logout', headers={'Origin':ORIGIN})
        self.assertEqual(response.status_code, 303)
        self.assertIn('Max-Age=0', response.headers['set-cookie'])
        self.assertEqual(self.client.get('/api/inspections').status_code, 401)

    def test_expired_future_tampered_and_malformed_sessions_are_rejected(self):
        gate = DemoAccess(None, origin=ORIGIN, password=PASSWORD, session_secret=SECRET)
        now = time.time()
        with patch('backend.app.demo_access.time.time', return_value=now-SESSION_SECONDS-1):
            expired = gate.issue()
        with patch('backend.app.demo_access.time.time', return_value=now+60):
            future = gate.issue()
        valid = gate.issue()
        for token in (expired, future, valid[:-1] + ('0' if valid[-1] != '0' else '1'), 'invalid', 'v1.'+'9'*500):
            response = self.client.get('/api/inspections', headers={'Cookie':f'{COOKIE_NAME}={token}'})
            self.assertEqual(response.status_code, 401)

    def test_signed_session_survives_composition_but_rotation_invalidates_it(self):
        a = DemoAccess(None, origin=ORIGIN, password=PASSWORD, session_secret=SECRET)
        token = a.issue()
        self.assertTrue(DemoAccess(None, origin=ORIGIN, password=PASSWORD, session_secret=SECRET).valid(token))
        self.assertFalse(DemoAccess(None, origin=ORIGIN, password=PASSWORD+'new', session_secret=SECRET).valid(token))
        self.assertFalse(DemoAccess(None, origin=ORIGIN, password=PASSWORD, session_secret=SECRET+'new').valid(token))

    def test_unlock_body_validation_and_bound(self):
        for content, content_type, status in ((b'x'*2049, 'application/x-www-form-urlencoded', 413),
                (b'password=a&password=b', 'application/x-www-form-urlencoded',400),
                (b'password=\xff', 'application/x-www-form-urlencoded',400),
                (b'password=a', 'text/plain',400)):
            response = self.client.post('/unlock', content=content,
                headers={'Origin':ORIGIN,'Content-Type':content_type})
            self.assertEqual(response.status_code, status)
            self.assertNotIn('set-cookie', response.headers)

    def test_private_responses_are_not_cached_or_frameable(self):
        for path in ('/unlock', '/api/inspections', '/healthz'):
            response = self.client.get(path)
            self.assertEqual(response.headers['cache-control'], 'no-store')
            self.assertEqual(response.headers['referrer-policy'], 'same-origin')
            self.assertIn("frame-ancestors 'none'", response.headers['content-security-policy'])
            self.assertNotIn(PASSWORD, response.text)
            self.assertNotIn(SECRET, response.text)
        self.unlock()
        self.assertEqual(self.client.get('/').headers['cache-control'], 'no-store')

    def test_unlock_policy_preserves_form_origin_without_relaxing_validation(self):
        self.assertEqual(self.client.get('/unlock').headers['referrer-policy'], 'same-origin')
        for origin in (None, 'null', 'https://attacker.test', ORIGIN + '/'):
            headers = {} if origin is None else {'Origin': origin}
            response = self.client.post('/unlock', data={'password': PASSWORD}, headers=headers)
            self.assertEqual(response.status_code, 403)
            self.assertNotIn('set-cookie', response.headers)
            self.assertEqual(self.client.get('/api/inspections').status_code, 401)
        response = self.unlock()
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['referrer-policy'], 'same-origin')
        self.assertEqual(self.client.get('/api/inspections').status_code, 200)

    def test_static_paths_do_not_expose_repository_or_symlink_targets(self):
        secret_file = self.directory.parent / (self.directory.name + '-outside.txt')
        secret_file.write_text('private synthetic data')
        self.addCleanup(secret_file.unlink)
        (self.directory / 'outside.txt').symlink_to(secret_file)
        self.unlock()
        for path in ('/outside.txt', '/%2e%2e/.env', '/.env', '/backend/app/main.py', '/assets/../outside.txt'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 404)
            self.assertNotIn('private synthetic data', response.text)

    def test_mounted_api_lifespan_is_closed(self):
        self.closed.assert_not_called()
        self.client.__exit__(None, None, None)
        self.closed.assert_called_once()

    def test_configuration_fails_before_runtime_composition(self):
        cases = ({'ROOMPROOF_PUBLIC_ORIGIN':''}, {'ROOMPROOF_PUBLIC_ORIGIN':'http://demo.example.test'},
                 {'ROOMPROOF_PUBLIC_ORIGIN':'https://user:secret@example.test'},
                 {'ROOMPROOF_PUBLIC_ORIGIN':ORIGIN+'/'}, {'ROOMPROOF_PUBLIC_ORIGIN':ORIGIN+':bad'},
                 {'ROOMPROOF_DEMO_PASSWORD':'short'}, {'ROOMPROOF_SESSION_SECRET':'short'},
                 {'ROOMPROOF_SESSION_SECRET':PASSWORD}, {'ROOMPROOF_REPOSITORY':'memory'},
                 {'ROOMPROOF_IMAGE_STORAGE':'memory'})
        for values in cases:
            with patch.dict(os.environ, values), patch.object(production, 'create_api') as factory:
                with self.assertRaises(production.ProductionConfigurationError) as caught:
                    production.create_app()
                factory.assert_not_called()
                self.assertNotIn(PASSWORD, str(caught.exception))
                self.assertNotIn(SECRET, str(caught.exception))
        (self.directory / 'index.html').unlink()
        with patch.object(production, 'create_api') as factory, self.assertRaises(production.ProductionConfigurationError):
            production.create_app()
        factory.assert_not_called()

    def test_development_entrypoint_remains_ungated_memory_fake(self):
        with patch.dict(os.environ, {}, clear=True), TestClient(development_app()) as client:
            self.assertEqual(client.get('/inspections').status_code, 200)
            self.assertEqual(client.get('/inspections').json(), [])
