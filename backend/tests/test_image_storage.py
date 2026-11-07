"""Provider-neutral coordination with synthetic bytes, no database or network."""
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
import hashlib
import unittest
from uuid import uuid4

from backend.app.image_storage import ContentBinding, PhotoContent
from backend.app.images import ImageAlreadyBound, ImageNotFound, InvalidImage
from backend.tests.test_photo_content import picture


class ByteStore:
    """Independent implementation, deliberately not an InMemoryImageSource."""
    def __init__(self):
        self.values = {}
        self.before_io = lambda: None

    def read(self, pid):
        self.before_io()
        if pid not in self.values:
            raise ImageNotFound("missing")
        return self.values[pid]

    def bind(self, pid, raw):
        self.before_io()
        if pid in self.values:
            raise ImageAlreadyBound("duplicate")
        self.values[pid] = bytes(raw)


class Bindings:
    def __init__(self):
        self.values = {}
        self.active = False

    def get_content_binding(self, pid):
        return self.values.get(pid)

    def bind_content_identity(self, iid, pid, **identity):
        self.active = True
        try:
            old = self.values.get(pid)
            if old:
                if old.inspection_id != iid or any(getattr(old, k) != v for k, v in identity.items()):
                    raise ImageAlreadyBound("conflict")
            else:
                self.values[pid] = ContentBinding(iid, pid, **identity, bound_at=datetime.now(timezone.utc))
        finally:
            self.active = False


class ImageStorageTests(unittest.TestCase):
    def setUp(self):
        self.store, self.bindings = ByteStore(), Bindings()
        self.content = PhotoContent(self.store, self.bindings)
        self.iid, self.pid = uuid4(), uuid4()
        self.raw = picture()
        self.store.before_io = lambda: self.assertFalse(self.bindings.active)

    def test_identity_committed_before_insert_and_restore_preserves_it(self):
        def verify():
            self.assertFalse(self.bindings.active)
            self.assertEqual(self.bindings.values[self.pid].original_sha256,
                             hashlib.sha256(self.raw).hexdigest())
        self.store.before_io = verify
        self.content.upload(self.iid, self.pid, self.raw)
        binding = self.bindings.values[self.pid]
        self.assertEqual(self.content.read(self.pid), self.raw)
        self.store.values.clear()
        with self.assertRaises(ImageNotFound):
            self.content.read(self.pid)
        self.content.upload(self.iid, self.pid, self.raw)
        self.assertIs(self.bindings.values[self.pid], binding)
        with self.assertRaises(FrozenInstanceError):
            binding.byte_length = 1

    def test_duplicate_and_different_restoration_fail_without_replacement(self):
        self.content.upload(self.iid, self.pid, self.raw)
        with self.assertRaises(ImageAlreadyBound):
            self.content.upload(self.iid, self.pid, self.raw)
        self.store.values.clear()
        with self.assertRaises(ImageAlreadyBound):
            self.content.upload(self.iid, self.pid, picture('JPEG'))
        self.assertEqual(self.store.values, {})
        self.content.upload(self.iid, self.pid, self.raw)

    def test_unbound_or_corrupt_bytes_never_escape(self):
        self.store.values[self.pid] = self.raw
        with self.assertRaises(ImageNotFound):
            self.content.read(self.pid)
        self.store.values.clear()
        self.content.upload(self.iid, self.pid, self.raw)
        for corrupt in (b'x', b'x' * len(self.raw)):
            self.store.values[self.pid] = corrupt
            with self.assertRaises(InvalidImage):
                self.content.read(self.pid)

    def test_invalid_input_does_not_bind_identity(self):
        with self.assertRaises(InvalidImage):
            self.content.upload(self.iid, self.pid, b'invalid')
        self.assertEqual(self.bindings.values, {})
        self.assertEqual(self.store.values, {})

    def test_metadata_failure_never_inserts_bytes(self):
        def fail(*args, **kwargs):
            raise RuntimeError('synthetic database failure')
        self.bindings.bind_content_identity = fail
        with self.assertRaises(RuntimeError):
            self.content.upload(self.iid, self.pid, self.raw)
        self.assertEqual(self.store.values, {})

    def test_insertion_failure_retains_identity_for_retry(self):
        original = self.store.bind
        def fail(*args):
            raise RuntimeError('synthetic store failure')
        self.store.bind = fail
        with self.assertRaises(RuntimeError):
            self.content.upload(self.iid, self.pid, self.raw)
        binding = self.bindings.values[self.pid]
        self.store.bind = original
        self.content.upload(self.iid, self.pid, self.raw)
        self.assertIs(self.bindings.values[self.pid], binding)

    def test_provider_neutral_store_works_through_http(self):
        import os
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from backend.app.main import create_app
        from backend.tests.test_photo_content import PhotoContentTests
        with patch.dict(os.environ, {}, clear=True), TestClient(create_app(image_source=self.store)) as http:
            iid, pid = PhotoContentTests().register(http)
            url = f'/inspections/{iid}/photos/{pid}/content'
            self.assertEqual(http.put(url, content=self.raw).status_code, 204)
            self.assertEqual(http.get(url).status_code, 200)
            self.assertEqual(http.put(url, content=self.raw).status_code, 409)
            self.assertEqual(http.post(f'/inspections/{iid}/photos/{pid}/analyses').status_code, 200)
