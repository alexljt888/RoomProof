"""Actual SDK request contracts with stubs; never credentials or network."""
from io import BytesIO
import os
import socket
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError, ReadTimeoutError
from botocore.response import StreamingBody
from botocore.stub import Stubber

from backend.app.images import (
    ImageAlreadyBound, ImageIntegrityError, ImageNotFound, ImageStorageUnavailable,
)
from backend.app.storage.s3 import S3ObjectStore
from backend.app.storage.runtime import compose_image_store, StorageConfigurationError


class OfflineTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"AWS_EC2_METADATA_DISABLED": "true",
            "AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull}, clear=True))
        self.guards = [self.enterContext(patch.object(owner, name, side_effect=AssertionError("network forbidden")))
                       for owner, name in ((socket, 'getaddrinfo'), (socket.socket, 'connect'), (socket.socket, 'connect_ex'))]

    def tearDown(self):
        for guard in self.guards:
            guard.assert_not_called()


class S3StoreTests(OfflineTests):
    def setUp(self):
        super().setUp()
        self.client = boto3.client('s3', region_name='us-east-1',
            aws_access_key_id='synthetic', aws_secret_access_key='synthetic',
            config=Config(retries={'total_max_attempts': 1}))
        self.addCleanup(self.client.close)
        self.stub = self.enterContext(Stubber(self.client))
        self.store = S3ObjectStore(self.client, 'synthetic-bucket', max_read_bytes=32)
        self.key = f'v1/inspections/{uuid4()}/photos/{uuid4()}/original'
        self.params = {'Bucket': 'synthetic-bucket', 'Key': self.key}

    def tearDown(self):
        self.stub.assert_no_pending_responses()
        super().tearDown()

    def get(self, raw=b'original', length=None):
        source = BytesIO(raw)
        body = StreamingBody(source, len(raw) if length is None else length)
        self.stub.add_response('get_object', {'Body': body, 'ContentLength': len(raw) if length is None else length}, self.params)
        return source

    def put_error(self, code, status):
        self.stub.add_client_error('put_object', code, 'private diagnostic', status,
            expected_params={**self.params, 'Body': b'original', 'ContentType': 'application/octet-stream', 'IfNoneMatch': '*'})

    def test_conditional_put_only_no_head_no_acl(self):
        self.stub.add_response('put_object', {}, {**self.params, 'Body': b'original',
            'ContentType': 'application/octet-stream', 'IfNoneMatch': '*'})
        self.store.bind(self.key, b'original')

    def test_bounded_read_closes_stream(self):
        source = self.get()
        self.assertEqual(self.store.read(self.key), b'original')
        self.assertTrue(source.closed)

    def test_same_duplicate_is_conflict_after_verified_read(self):
        self.put_error('PreconditionFailed', 412)
        source = self.get()
        with self.assertRaises(ImageAlreadyBound):
            self.store.bind(self.key, b'original')
        self.assertTrue(source.closed)

    def test_different_existing_object_is_integrity_error(self):
        self.put_error('PreconditionFailed', 412)
        source = self.get(b'corrupt')
        with self.assertRaises(ImageIntegrityError):
            self.store.bind(self.key, b'original')
        self.assertTrue(source.closed)

    def test_missing_only_for_no_such_key(self):
        self.stub.add_client_error('get_object', 'NoSuchKey', 'private diagnostic', 404, expected_params=self.params)
        with self.assertRaises(ImageNotFound):
            self.store.read(self.key)

    def test_access_bucket_and_service_errors_not_missing(self):
        for code, status in [('AccessDenied',403), ('NoSuchBucket',404), ('404',404), ('InternalError',500), ('SlowDown',503)]:
            with self.subTest(code=code):
                self.stub.add_client_error('get_object', code, 'private diagnostic', status, expected_params=self.params)
                with self.assertRaises(ImageStorageUnavailable) as caught:
                    self.store.read(self.key)
                self.assertNotIn('private', str(caught.exception))
                self.assertNotIn('synthetic-bucket', str(caught.exception))

    def test_write_errors_do_not_retry(self):
        for code, status in [('AccessDenied',403), ('ConditionalRequestConflict',409), ('InternalError',500)]:
            self.put_error(code, status)
            with self.assertRaises(ImageStorageUnavailable):
                self.store.bind(self.key, b'original')

    def test_missing_during_duplicate_check_is_unavailable(self):
        self.put_error('PreconditionFailed', 412)
        self.stub.add_client_error('get_object', 'NoSuchKey', 'private', 404, expected_params=self.params)
        with self.assertRaises(ImageStorageUnavailable):
            self.store.bind(self.key, b'original')

    def test_oversized_content_length_closes_without_reading(self):
        source = self.get(b'x' * 33)
        with self.assertRaises(ImageIntegrityError):
            self.store.read(self.key)
        self.assertTrue(source.closed)

    def test_actual_read_bound_even_when_content_length_lies(self):
        body = Mock()
        body.read.return_value = b'x' * 33
        self.stub.add_response('get_object', {'Body': body, 'ContentLength': 1}, self.params)
        with self.assertRaises(ImageIntegrityError):
            self.store.read(self.key)
        body.read.assert_called_once_with(33)
        body.close.assert_called_once()

    def test_short_body_fails_closed_and_closes(self):
        body = BytesIO(b'x')
        self.stub.add_response('get_object', {'Body': body, 'ContentLength': 2}, self.params)
        with self.assertRaises(ImageIntegrityError):
            self.store.read(self.key)
        self.assertTrue(body.closed)

    def test_stream_timeout_and_close_failure_sanitized(self):
        for operation in ('read', 'close'):
            body = Mock()
            body.read.side_effect = [b'original', b'']
            getattr(body, operation).side_effect = ReadTimeoutError(endpoint_url='https://private.invalid')
            self.stub.add_response('get_object', {'Body': body, 'ContentLength': 8}, self.params)
            with self.assertRaises(ImageStorageUnavailable) as caught:
                self.store.read(self.key)
            self.assertNotIn('private', str(caught.exception))
            body.close.assert_called_once()


class StorageRuntimeTests(OfflineTests):
    def configure(self):
        os.environ.update(ROOMPROOF_IMAGE_STORAGE='s3', ROOMPROOF_S3_BUCKET='synthetic-bucket',
                          ROOMPROOF_S3_REGION='us-east-1')

    def test_memory_default_never_constructs_client(self):
        with patch('boto3.client') as factory:
            store, owned = compose_image_store(None)
        self.assertIsNone(owned)
        factory.assert_not_called()

    def test_invalid_configuration_fails_before_client(self):
        for updates in ({'ROOMPROOF_IMAGE_STORAGE':'unknown'}, {'ROOMPROOF_S3_BUCKET':''},
                        {'ROOMPROOF_S3_REGION':''}, {'ROOMPROOF_S3_BUCKET':'private/path'},
                        {'ROOMPROOF_S3_ENDPOINT_URL':'http://external.invalid'},
                        {'ROOMPROOF_S3_ENDPOINT_URL':'https://user:secret@example.invalid'},
                        {'ROOMPROOF_S3_ENDPOINT_URL':'https://example.invalid/?secret=x'},
                        {'ROOMPROOF_S3_ENDPOINT_URL':'https://example.invalid:bad'}):
            self.configure()
            os.environ.pop('ROOMPROOF_S3_ENDPOINT_URL', None)
            os.environ.update(updates)
            with patch('boto3.client') as factory, self.assertRaises(StorageConfigurationError):
                compose_image_store(Mock())
            factory.assert_not_called()

    def test_s3_requires_durable_bindings(self):
        self.configure()
        with patch('boto3.client') as factory, self.assertRaises(StorageConfigurationError):
            compose_image_store(None)
        factory.assert_not_called()

    def test_explicit_endpoint_timeouts_no_retry_and_client_ownership(self):
        self.configure()
        os.environ['ROOMPROOF_S3_ENDPOINT_URL'] = 'http://127.0.0.1:9000'
        client = Mock()
        with patch('boto3.client', return_value=client) as factory:
            _, owned = compose_image_store(Mock())
        self.assertIs(owned, client)
        client.head_bucket.assert_called_once_with(Bucket='synthetic-bucket')
        client.close.assert_not_called()
        options = factory.call_args.kwargs
        self.assertEqual(options['endpoint_url'], 'http://127.0.0.1:9000')
        self.assertEqual(options['region_name'], 'us-east-1')
        self.assertEqual(options['config'].connect_timeout, 5)
        self.assertEqual(options['config'].read_timeout, 15)
        self.assertEqual(options['config'].retries['total_max_attempts'], 1)
        self.assertTrue(options['config'].ignore_configured_endpoint_urls)

    def test_startup_probe_failure_closes_owned_client(self):
        self.configure()
        client = Mock()
        client.head_bucket.side_effect = RuntimeError('private credentials')
        with patch('boto3.client', return_value=client), self.assertRaises(StorageConfigurationError) as caught:
            compose_image_store(Mock())
        self.assertNotIn('private', str(caught.exception))
        client.close.assert_called_once()

    def test_app_shutdown_and_later_startup_failure_close_client(self):
        from fastapi.testclient import TestClient
        from backend.app.main import create_app
        from backend.app.persistence.repository import PostgreSQLInspectionRepository
        self.configure()
        for fail in (False, True):
            client = Mock()
            repo, engine = Mock(spec=PostgreSQLInspectionRepository), Mock()
            with patch('backend.app.main.compose_repository', return_value=(repo,engine)), patch('boto3.client', return_value=client):
                if fail:
                    with patch('backend.app.main.compose_analyzer', side_effect=RuntimeError('failure')):
                        with self.assertRaises(RuntimeError):
                            create_app()
                else:
                    with TestClient(create_app()):
                        client.close.assert_not_called()
            client.close.assert_called_once()
            engine.dispose.assert_called_once()


class StorageConsumerTests(OfflineTests):
    def test_storage_failure_stops_analyzer_before_provider_and_keeps_provenance(self):
        from backend.app.domain import Photo, Room, Inspection, PropertyDetails, FailureCode
        from backend.app.inference import AnalyzerFailure
        from backend.app.openai_analyzer import OpenAIPhotoAnalyzer, AnalyzerConfig
        # Use real domain objects and adapter; the provider must remain untouched.
        inspection = Inspection(PropertyDetails('Synthetic'), 'Example')
        room = Room(inspection, 'Synthetic room')
        photo = Photo(room, 'synthetic.png', 'image/png')
        for error, code in ((ImageStorageUnavailable('safe'), FailureCode.UNAVAILABLE),
                            (ImageIntegrityError('safe'), FailureCode.UNREADABLE_IMAGE)):
            source, provider = Mock(), Mock()
            source.read.side_effect = error
            adapter = OpenAIPhotoAnalyzer(source, provider, AnalyzerConfig('synthetic-model'))
            with self.assertRaises(AnalyzerFailure) as caught:
                adapter.analyze(photo)
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(caught.exception.provenance, adapter.configured_provenance)
            self.assertEqual(provider.mock_calls, [])

    def test_injected_client_remains_caller_owned(self):
        from backend.app.main import create_app
        from backend.app.image_storage import BoundImageStore
        from fastapi.testclient import TestClient
        client, bindings = Mock(), Mock()
        store = BoundImageStore(S3ObjectStore(client, 'synthetic-bucket'), bindings)
        with TestClient(create_app(image_source=store)):
            pass
        client.close.assert_not_called()
