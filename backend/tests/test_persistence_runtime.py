"""Runtime configuration and durable identity tests; synthetic images only."""

import os
from io import BytesIO
import unittest
from unittest.mock import Mock, patch
from uuid import UUID
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from backend.app.main import create_app
from backend.app.repository import InMemoryInspectionRepository
from backend.app.persistence import runtime
from backend.app.persistence.repository import PostgreSQLInspectionRepository
from backend.app.persistence.models import metadata
from backend.app.images import InMemoryImageSource, ImageTooLarge
from backend.app.inference import FakePhotoAnalyzer
from backend.tests.test_postgresql_repository import PostgreSQLFixture


def pixels(color="white", fmt="PNG"):
    with Image.new("RGB", (8, 6), color) as image, BytesIO() as output:
        image.save(output, format=fmt)
        return output.getvalue()


def register(client):
    response = client.post(
        "/inspections",
        json={
            "property_details": {"address": "Synthetic property"},
            "renter_name": "Synthetic renter",
        },
    )
    assert response.status_code == 201, response.status_code
    iid = response.json()["id"]
    state = client.post(
        f"/inspections/{iid}/rooms", json={"name": "Synthetic room"}
    ).json()
    rid = state["rooms"][0]["id"]
    state = client.post(
        f"/inspections/{iid}/rooms/{rid}/photos",
        json={"original_filename": "synthetic.png", "declared_media_type": "image/png"},
    ).json()
    pid = state["photos"][0]["id"]
    return iid, pid, f"/inspections/{iid}/photos/{pid}/content"


class RepositoryRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def test_default_and_explicit_memory_never_construct_engine(self):
        for mode in (None, "memory"):
            if mode:
                os.environ["ROOMPROOF_REPOSITORY"] = mode
            with patch.object(runtime, "create_engine") as factory, TestClient(
                create_app()
            ) as client:
                self.assertIsInstance(
                    client.app.state.inspection_service.repository,
                    InMemoryInspectionRepository,
                )
                self.assertIsInstance(
                    client.app.state.inspection_service.analyzer, FakePhotoAnalyzer
                )
                factory.assert_not_called()

    def test_invalid_mode_and_database_configuration_fail_without_engine(self):
        for mode, url in [
            ("other", ""),
            ("postgresql", ""),
            ("postgresql", " "),
            ("postgresql", "not-a-url"),
            ("postgresql", "sqlite:///test.db"),
            ("postgresql", "postgresql+psycopg://"),
        ]:
            with self.subTest(mode=mode), patch.dict(
                os.environ,
                {"ROOMPROOF_REPOSITORY": mode, "ROOMPROOF_DATABASE_URL": url},
            ), patch.object(runtime, "create_engine") as factory:
                with self.assertRaises(RuntimeError):
                    create_app()
                factory.assert_not_called()

    def test_database_startup_failure_sanitized_and_engine_disposed(self):
        os.environ.update(
            ROOMPROOF_REPOSITORY="postgresql",
            ROOMPROOF_DATABASE_URL="postgresql+psycopg://synthetic:synthetic-secret@localhost/synthetic",
        )
        engine = Mock()
        engine.connect.side_effect = OperationalError(
            "private SQL", {}, Exception("synthetic-secret")
        )
        with patch.object(runtime, "create_engine", return_value=engine), patch(
            "backend.app.main.compose_analyzer"
        ) as analyzer:
            with self.assertRaisesRegex(
                RuntimeError, "^PostgreSQL startup failed"
            ) as error:
                create_app()
            self.assertNotIn("synthetic-secret", str(error.exception))
            engine.dispose.assert_called_once()
            analyzer.assert_not_called()

    def test_owned_engine_disposed_on_shutdown(self):
        engine = Mock()
        with patch(
            "backend.app.main.compose_repository",
            return_value=(InMemoryInspectionRepository(), engine),
        ):
            with TestClient(create_app()):
                engine.dispose.assert_not_called()
        engine.dispose.assert_called_once()

    def test_owned_engine_disposed_if_analyzer_configuration_fails(self):
        engine = Mock()
        with patch(
            "backend.app.main.compose_repository",
            return_value=(InMemoryInspectionRepository(), engine),
        ), patch(
            "backend.app.main.compose_analyzer",
            side_effect=RuntimeError("synthetic failure"),
        ):
            with self.assertRaises(RuntimeError):
                create_app()
        engine.dispose.assert_called_once()

    def test_owned_resources_disposed_if_app_construction_fails(self):
        engine, client = Mock(), Mock()
        with patch(
            "backend.app.main.compose_repository",
            return_value=(InMemoryInspectionRepository(), engine),
        ), patch(
            "backend.app.main.compose_analyzer", return_value=(Mock(), client)
        ), patch(
            "backend.app.main.FastAPI", side_effect=RuntimeError("synthetic failure")
        ):
            with self.assertRaises(RuntimeError):
                create_app()
        engine.dispose.assert_called_once()
        client.close.assert_called_once()


@unittest.skipUnless(
    os.environ.get("ROOMPROOF_TEST_DATABASE_URL"),
    "requires disposable PostgreSQL database",
)
class PersistentRuntimeTests(PostgreSQLFixture, unittest.TestCase):
    def setUp(self):
        self.database()
        with self.engine.connect() as connection:
            schema = connection.scalar(text("select current_schema()"))
        url = self.engine.url.update_query_dict(
            {"options": f"-csearch_path={schema}"}
        ).render_as_string(hide_password=False)
        self.enterContext(
            patch.dict(
                os.environ,
                {"ROOMPROOF_REPOSITORY": "postgresql", "ROOMPROOF_DATABASE_URL": url},
                clear=True,
            )
        )

    def client(self, **kwargs):
        return self.enterContext(TestClient(create_app(**kwargs)))

    def binding(self, pid):
        table = metadata.tables["photo_content_bindings"]
        with self.engine.connect() as connection:
            row = (
                connection.execute(select(table).where(table.c.photo_id == UUID(pid)))
                .mappings()
                .first()
            )
            return dict(row) if row else None

    def test_binding_lookup_detached_and_no_connection_during_byte_io(self):
        from dataclasses import FrozenInstanceError
        source = InMemoryImageSource()
        client = self.client(image_source=source)
        iid, pid, url = register(client)
        repo = client.app.state.inspection_service.repository
        self.assertIsNone(repo.get_content_binding(UUID(pid)))
        original_bind, original_read = source.bind, source.read

        def bind(photo_id, raw):
            self.assertEqual(repo._engine.pool.checkedout(), 0)
            self.assertIsNotNone(repo.get_content_binding(photo_id))
            original_bind(photo_id, raw)

        def read(photo_id):
            self.assertEqual(repo._engine.pool.checkedout(), 0)
            return original_read(photo_id)

        with patch.object(source, "bind", side_effect=bind), patch.object(source, "read", side_effect=read):
            self.assertEqual(client.put(url, content=pixels()).status_code, 204)
            self.assertEqual(client.get(url).status_code, 200)
        binding = repo.get_content_binding(UUID(pid))
        self.assertEqual(binding.inspection_id, UUID(iid))
        self.assertEqual(binding.photo_id, UUID(pid))
        self.assertEqual(binding.bound_at, self.binding(pid)["bound_at"])
        self.assertEqual(repo._engine.pool.checkedout(), 0)
        with self.assertRaises(FrozenInstanceError):
            binding.byte_length = 0

    def test_corrupt_bytes_fail_closed_on_read_and_upload(self):
        source = InMemoryImageSource()
        client = self.client(image_source=source)
        _, _, url = register(client)
        self.assertEqual(client.put(url, content=pixels()).status_code, 204)
        with patch.object(source, "read", return_value=pixels("black")):
            self.assertEqual(client.get(url).status_code, 422)
            self.assertEqual(client.put(url, content=pixels()).status_code, 422)

    def test_selected_repository_and_actual_engine_shutdown(self):
        app = create_app()
        repo = app.state.inspection_service.repository
        self.assertIsInstance(repo, PostgreSQLInspectionRepository)
        self.assertIsInstance(app.state.inspection_service.analyzer, FakePhotoAnalyzer)
        with patch.object(
            repo._engine.pool, "dispose", wraps=repo._engine.pool.dispose
        ) as dispose:
            with TestClient(app):
                self.assertEqual(repo._engine.pool.checkedout(), 0)
            dispose.assert_called_once()

    def test_postgresql_and_explicit_openai_adapter_are_independent(self):
        from backend.app.openai_analyzer import OpenAIPhotoAnalyzer, AnalyzerConfig

        source = InMemoryImageSource()
        provider = Mock()
        adapter = OpenAIPhotoAnalyzer(
            source, provider, AnalyzerConfig("synthetic-model")
        )
        with TestClient(create_app(analyzer=adapter)) as client:
            self.assertIsInstance(
                client.app.state.inspection_service.repository,
                PostgreSQLInspectionRepository,
            )
            self.assertIs(client.app.state.image_source,
                          client.app.state.inspection_service.analyzer.image_source)
            self.assertIs(adapter.image_source, source)
        self.assertEqual(provider.mock_calls, [])

    def test_binding_database_failure_never_inserts_memory_bytes(self):
        client = self.client()
        iid, pid, url = register(client)
        from backend.app.persistence.repository import RepositoryUnavailable

        with patch.object(
            client.app.state.inspection_service.repository,
            "bind_content_identity",
            side_effect=RepositoryUnavailable("inspection storage unavailable"),
        ):
            self.assertEqual(client.put(url, content=pixels()).status_code, 503)
        self.assertEqual(client.get(url).status_code, 404)
        self.assertIsNone(self.binding(pid))

    def test_restart_identical_restore_preserves_binding_and_history(self):
        raw = pixels()
        with TestClient(create_app()) as first:
            iid, pid, url = register(first)
            self.assertEqual(first.put(url, content=raw).status_code, 204)
            state = first.get(f"/inspections/{iid}").json()
            binding = self.binding(pid)
        with TestClient(create_app()) as second:
            self.assertEqual(second.get(f"/inspections/{iid}").json(), state)
            self.assertEqual(second.get(url).status_code, 404)
            self.assertEqual(second.put(url, content=pixels("black")).status_code, 409)
            self.assertEqual(second.get(url).status_code, 404)
            self.assertEqual(self.binding(pid), binding)
            self.assertEqual(second.put(url, content=raw).status_code, 204)
            self.assertEqual(second.app.state.image_source.read(UUID(pid)), raw)
            self.assertEqual(self.binding(pid), binding)
            self.assertEqual(second.get(f"/inspections/{iid}").json(), state)
            self.assertEqual(second.put(url, content=raw).status_code, 409)

    def test_report_blocked_after_restart_until_identical_restore(self):
        raw = pixels(fmt="JPEG")
        with TestClient(create_app()) as first:
            iid, pid, url = register(first)
            self.assertEqual(first.put(url, content=raw).status_code, 204)
            state = first.post(f"/inspections/{iid}/photos/{pid}/analyses").json()
            fid = state["findings"][0]["id"]
            response = first.post(
                f"/inspections/{iid}/findings/{fid}/review",
                json={"action": "confirm", "reportable": True},
            )
            self.assertEqual(response.status_code, 200)
            original = response.json()
        with TestClient(create_app()) as second, patch.object(
            FakePhotoAnalyzer, "analyze", side_effect=AssertionError("must not analyze")
        ):
            self.assertEqual(
                second.get(f"/inspections/{iid}/report").json()["unavailable_evidence"],
                1,
            )
            self.assertEqual(
                second.get(f"/inspections/{iid}/report.pdf").status_code, 409
            )
            self.assertEqual(second.put(url, content=raw).status_code, 204)
            self.assertTrue(
                second.get(f"/inspections/{iid}/report").json()["export_ready"]
            )
            pdf = second.get(f"/inspections/{iid}/report.pdf")
            self.assertEqual(pdf.status_code, 200)
            self.assertTrue(pdf.content.startswith(b"%PDF"))
            self.assertEqual(second.get(f"/inspections/{iid}").json(), original)

    def test_durable_commit_survives_memory_capacity_failure(self):
        raw = pixels()
        with TestClient(
            create_app(image_source=InMemoryImageSource(max_total_bytes=1))
        ) as first:
            iid, pid, url = register(first)
            self.assertEqual(first.put(url, content=raw).status_code, 413)
            binding = self.binding(pid)
            self.assertIsNotNone(binding)
            self.assertEqual(first.get(url).status_code, 404)
            self.assertEqual(first.put(url, content=pixels("black")).status_code, 409)
        with TestClient(create_app()) as second:
            self.assertEqual(second.put(url, content=raw).status_code, 204)
            self.assertEqual(self.binding(pid), binding)

    def test_upload_scope_and_invalid_image_never_bind(self):
        client = self.client()
        iid, pid, url = register(client)
        other, _, _ = register(client)
        self.assertEqual(
            client.put(
                f"/inspections/{other}/photos/{pid}/content", content=pixels()
            ).status_code,
            404,
        )
        self.assertIsNone(self.binding(pid))
        self.assertEqual(client.put(url, content=b"invalid").status_code, 422)
        self.assertIsNone(self.binding(pid))

    def test_database_failure_during_request_is_safe_503_without_analysis(self):
        client = self.client()
        iid, pid, url = register(client)
        engine = client.app.state.inspection_service.repository._engine
        with patch.object(
            engine,
            "connect",
            side_effect=OperationalError(
                "private SQL", {}, Exception("private diagnostic")
            ),
        ), patch.object(FakePhotoAnalyzer, "analyze") as analyzer:
            for response in (
                client.get(f"/inspections/{iid}"),
                client.put(url, content=pixels()),
                client.post(f"/inspections/{iid}/photos/{pid}/analyses"),
            ):
                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.json()["error"]["code"], "storage_unavailable"
                )
                self.assertNotIn("private", response.text)
            analyzer.assert_not_called()
        self.assertIsNone(self.binding(pid))
        self.assertEqual(client.get(f"/inspections/{iid}").json()["analyses"], [])

    def test_missing_or_outdated_schema_fails_closed(self):
        for statement in (
            "UPDATE alembic_version SET version_num='outdated'",
            "DROP TABLE alembic_version",
        ):
            with self.subTest(statement=statement):
                with self.engine.begin() as c:
                    c.execute(text(statement))
                with self.assertRaisesRegex(RuntimeError, "^PostgreSQL startup failed"):
                    create_app()

    def test_missing_table_with_current_revision_fails_closed(self):
        with self.engine.begin() as c:
            c.execute(text("DROP TABLE photo_content_bindings"))
        with self.assertRaisesRegex(RuntimeError, "^PostgreSQL startup failed"):
            create_app()

    def test_concurrent_different_first_uploads_cannot_replace_identity(self):
        client = self.client()
        iid, pid, url = register(client)
        barrier = Barrier(2)
        raw = [pixels("white"), pixels("black")]

        def upload(index):
            barrier.wait(timeout=5)
            return client.put(url, content=raw[index]).status_code

        with ThreadPoolExecutor(2) as pool:
            a, b = pool.submit(upload, 0), pool.submit(upload, 1)
            codes = [a.result(timeout=10), b.result(timeout=10)]
        self.assertCountEqual(codes, [204, 409])
        winner = codes.index(204)
        self.assertEqual(client.app.state.image_source.read(UUID(pid)), raw[winner])
        import hashlib

        self.assertEqual(
            self.binding(pid)["original_sha256"],
            hashlib.sha256(raw[winner]).hexdigest(),
        )
