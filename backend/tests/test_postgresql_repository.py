"""Shared existing contracts plus independent-connection PostgreSQL tests."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import OperationalError
from alembic import command
from alembic.config import Config

from backend.app import domain as d
from backend.app.repository import InMemoryInspectionRepository, NotFound
from backend.app.persistence.repository import (
    PostgreSQLInspectionRepository,
    RepositoryUnavailable,
)
from backend.app.persistence.models import metadata, analyses
from backend.app.services import InspectionService
from backend.app.inference import FakePhotoAnalyzer, AnalysisOutput, ProposedFinding
from backend.tests import test_repository as existing_repository
from backend.tests import test_services as existing_services


def fake():
    return FakePhotoAnalyzer(
        AnalysisOutput(
            d.AnalysisOutcome.FINDINGS_PRESENT,
            (
                ProposedFinding(
                    d.Category.SCRATCH,
                    d.Surface.WALL,
                    "center",
                    "Synthetic mark",
                    d.Certainty.CLEAR,
                ),
            ),
        )
    )


class PostgreSQLFixture:
    def database(self):
        url = os.environ["ROOMPROOF_TEST_DATABASE_URL"]
        admin = create_engine(url)
        schema = "test_" + uuid4().hex
        self.addCleanup(admin.dispose)
        with admin.begin() as c:
            c.execute(text(f"CREATE SCHEMA {schema}"))

        def drop():
            with admin.begin() as c:
                c.execute(text(f"DROP SCHEMA {schema} CASCADE"))

        self.addCleanup(drop)
        engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
        self.addCleanup(engine.dispose)
        with engine.connect() as c:
            config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            config.attributes["connection"] = c
            command.upgrade(config, "head")
        self.engine = engine
        return PostgreSQLInspectionRepository(engine)


@unittest.skipUnless(
    os.environ.get("ROOMPROOF_TEST_DATABASE_URL"),
    "requires disposable PostgreSQL database",
)
class PostgreSQLContractTests(PostgreSQLFixture, existing_repository.RepositoryTests):
    def setUp(self):
        self.repo = self.database()
        self.inspection = d.Inspection(
            d.PropertyDetails("Example address"), "Example renter"
        )
        self.repo.create(self.inspection)


@unittest.skipUnless(
    os.environ.get("ROOMPROOF_TEST_DATABASE_URL"),
    "requires disposable PostgreSQL database",
)
class PostgreSQLServiceTests(PostgreSQLFixture, existing_services.ServiceTests):
    def setUp(self):
        repo = self.database()
        with patch.object(
            existing_services, "InMemoryInspectionRepository", return_value=repo
        ):
            super().setUp()


class OrderingContract:
    def test_creation_and_returned_snapshot_order(self):
        service = InspectionService(self.repo, fake())
        first = service.create_inspection(
            d.PropertyDetails("First"), "Synthetic renter"
        )
        second = service.create_inspection(
            d.PropertyDetails("Second"), "Synthetic renter"
        )
        self.assertEqual(
            [i.id for i in self.repo.list_inspections()],
            [first.inspection.id, second.inspection.id],
        )
        a = service.add_room(first.inspection.id, "First room")
        b = service.add_room(first.inspection.id, "Second room")
        self.assertEqual([r.name for r in a.rooms.values()], ["First room"])
        self.assertEqual(
            [r.name for r in b.rooms.values()], ["First room", "Second room"]
        )
        self.assertEqual(
            self.repo.get(first.inspection.id).inspection.created_at,
            first.inspection.created_at,
        )


class MemoryOrderingTests(OrderingContract, unittest.TestCase):
    def setUp(self):
        self.repo = InMemoryInspectionRepository()


@unittest.skipUnless(
    os.environ.get("ROOMPROOF_TEST_DATABASE_URL"),
    "requires disposable PostgreSQL database",
)
class PostgreSQLTransactionTests(
    PostgreSQLFixture, OrderingContract, unittest.TestCase
):
    def setUp(self):
        self.repo = self.database()

    def workflow(self):
        service = InspectionService(self.repo, fake())
        state = service.create_inspection(
            d.PropertyDetails("Synthetic property"), "Synthetic renter"
        )
        iid = state.inspection.id
        state = service.add_room(iid, "Synthetic room")
        rid = next(iter(state.rooms))
        state = service.register_photo(iid, rid, "synthetic.png", "image/png")
        return service, iid, rid, next(iter(state.photos))

    def test_independent_repositories_serialize_updates_and_return_own_snapshot(self):
        service, iid, _, _ = self.workflow()
        other = InspectionService(PostgreSQLInspectionRepository(self.engine), fake())
        barrier = Barrier(2)

        def add(s, name):
            barrier.wait(timeout=5)
            return s.add_room(iid, name)

        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(add, service, "A")
            b = pool.submit(add, other, "B")
            ra, rb = a.result(timeout=10), b.result(timeout=10)
        self.assertEqual(list(ra.rooms.values())[-1].name, "A")
        self.assertEqual(list(rb.rooms.values())[-1].name, "B")
        self.assertEqual(len(self.repo.get(iid).rooms), 3)

    def test_independent_review_sessions_only_one_wins(self):
        service, iid, _, pid = self.workflow()
        state = service.analyze_photo(iid, pid)
        fid = next(iter(state.findings))
        other = InspectionService(PostgreSQLInspectionRepository(self.engine), fake())
        barrier = Barrier(2)

        def review(s, reportable):
            barrier.wait(timeout=5)
            try:
                s.confirm_finding(iid, fid, reportable=reportable)
                return reportable
            except d.TransitionConflict:
                return "conflict"

        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(review, service, True)
            b = pool.submit(review, other, False)
            results = [a.result(timeout=10), b.result(timeout=10)]
        self.assertEqual(results.count("conflict"), 1)
        self.assertEqual(
            self.repo.get(iid).findings[fid].review.approved.reportable,
            next(v for v in results if v != "conflict"),
        )

    def test_partial_index_conflict_is_safe_and_rolls_back(self):
        _, iid, _, pid = self.workflow()

        def duplicate(state):
            for _ in range(2):
                a = d.Analysis(state.photos[pid], "fake", "1")
                state.analyses[a.id] = a

        with self.assertRaises(d.TransitionConflict) as error:
            self.repo.update(iid, duplicate)
        self.assertNotIn("SQL", str(error.exception))
        self.assertFalse(self.repo.get(iid).analyses)

    def test_persisted_pending_blocks_new_service_without_invoking_analyzer(self):
        _, iid, _, pid = self.workflow()

        def reserve(state):
            a = d.Analysis(state.photos[pid], "fake", "1")
            state.analyses[a.id] = a

        self.repo.update(iid, reserve)
        analyzer = fake()
        with patch.object(
            type(analyzer), "analyze", side_effect=AssertionError("must not run")
        ):
            with self.assertRaises(d.TransitionConflict):
                InspectionService(
                    PostgreSQLInspectionRepository(self.engine), analyzer
                ).analyze_photo(iid, pid)

    def test_terminal_history_original_and_evidence_cannot_be_rewritten(self):
        service, iid, _, pid = self.workflow()
        state = service.analyze_photo(iid, pid)
        fid = next(iter(state.findings))
        service.confirm_finding(iid, fid, reportable=True)
        before = self.repo.get(iid)
        mutations = [
            lambda s: object.__setattr__(
                s.findings[fid].original_proposal, "description", "replacement"
            ),
            lambda s: object.__setattr__(
                s.findings[fid].review.approved, "reportable", False
            ),
            lambda s: s.analyses.clear(),
            lambda s: object.__setattr__(
                next(iter(s.analyses.values())).result, "limitations", ("replacement",)
            ),
        ]
        for mutate in mutations:
            with self.assertRaises(d.InvalidDomainData):
                self.repo.update(iid, mutate)
            self.assertEqual(self.repo.get(iid), before)

    def test_database_failure_after_terminal_update_rolls_back_findings_and_result(
        self,
    ):
        service, iid, _, pid = self.workflow()

        def fail_insert(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("INSERT INTO findings"):
                raise OperationalError(
                    "synthetic SQL", {}, Exception("private diagnostic")
                )

        event.listen(self.engine, "before_cursor_execute", fail_insert)
        try:
            with self.assertRaises(RepositoryUnavailable) as error:
                service.analyze_photo(iid, pid)
            self.assertEqual(str(error.exception), "inspection storage unavailable")
        finally:
            event.remove(self.engine, "before_cursor_execute", fail_insert)
        state = self.repo.get(iid)
        self.assertFalse(state.findings)
        self.assertEqual(
            [a.status for a in state.analyses.values()], [d.AnalysisStatus.PENDING]
        )
        with self.engine.connect() as c:
            self.assertEqual(
                len(c.execute(select(metadata.tables["analysis_provenance"])).all()), 1
            )

    def test_repeatable_read_cannot_mix_old_parent_and_new_children(self):
        service, iid, _, _ = self.workflow()
        paused, release = Event(), Event()

        # Pause immediately after the root SELECT establishes the read snapshot.
        def pause(conn, cursor, statement, parameters, context, executemany):
            if (
                statement.startswith("SELECT inspections.")
                and "FOR UPDATE" not in statement
            ):
                paused.set()
                if not release.wait(5):
                    raise AssertionError("reader release timed out")

        reader_engine = self.engine
        event.listen(reader_engine, "after_cursor_execute", pause)
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.repo.get, iid)
            try:
                self.assertTrue(paused.wait(5))
                service.add_room(iid, "Concurrent room")
            finally:
                release.set()
            snapshot = result.result(timeout=10)
        event.remove(reader_engine, "after_cursor_execute", pause)
        self.assertEqual(len(snapshot.rooms), 1)
        self.assertEqual(len(self.repo.get(iid).rooms), 2)

    def test_concurrent_inspection_creation_allocates_unique_order(self):
        barrier = Barrier(2)

        def create():
            barrier.wait(timeout=5)
            return self.repo.create(
                d.Inspection(d.PropertyDetails("Synthetic"), "Synthetic renter")
            )

        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(create)
            b = pool.submit(create)
            self.assertNotEqual(
                a.result(timeout=10).inspection.id, b.result(timeout=10).inspection.id
            )
        self.assertEqual(len(self.repo.list_inspections()), 2)

    def test_analyzer_and_report_projection_run_without_repository_connection(self):
        from backend.app.images import InMemoryImageSource
        from backend.app.reports import project_report

        service, iid, _, pid = self.workflow()
        engine = self.engine
        delegate = fake()

        class CheckingAnalyzer:
            configured_provenance = delegate.configured_provenance

            def analyze(self, photo):
                if engine.pool.checkedout() != 0:
                    raise AssertionError("repository connection held during inference")
                return delegate.analyze(photo)

        service.analyzer = CheckingAnalyzer()
        state = service.analyze_photo(iid, pid)
        self.assertEqual(
            next(iter(state.analyses.values())).status, d.AnalysisStatus.SUCCEEDED
        )
        fid = next(iter(state.findings))
        state = service.confirm_finding(iid, fid, reportable=True)
        self.assertEqual(engine.pool.checkedout(), 0)
        report = project_report(state, InMemoryImageSource())
        self.assertEqual(report.finding_count, 1)
        self.assertEqual(report.unavailable_evidence, 1)
        self.assertFalse(report.export_ready)

    def test_new_findings_cannot_be_approved_in_completion_transaction(self):
        _, iid, _, pid = self.workflow()

        def reserve(state):
            a = d.Analysis(state.photos[pid], "fake", "1")
            state.analyses[a.id] = a

        reserved = self.repo.update(iid, reserve)
        aid = next(iter(reserved.analyses))

        def complete_and_approve(state):
            a = state.analyses[aid]
            a.complete(d.AnalysisOutcome.FINDINGS_PRESENT)
            proposal = d.FindingProposal(
                d.Category.SCRATCH,
                d.Surface.WALL,
                "center",
                "Synthetic",
                d.Certainty.CLEAR,
                (a.photo,),
            )
            f = d.Finding(a, proposal)
            f.confirm(reportable=True)
            state.findings[f.id] = f

        with self.assertRaises(d.InvalidDomainData):
            self.repo.update(iid, complete_and_approve)
        self.assertEqual(
            self.repo.get(iid).analyses[aid].status, d.AnalysisStatus.PENDING
        )

    def test_aggregate_update_does_not_remove_content_binding(self):
        service, iid, _, pid = self.workflow()
        table = metadata.tables["photo_content_bindings"]
        state = self.repo.get(iid)
        with self.engine.begin() as c:
            c.execute(
                table.insert().values(
                    photo_id=pid,
                    original_sha256="a" * 64,
                    byte_length=12,
                    verified_media_type="image/png",
                    bound_at=state.photos[pid].created_at,
                )
            )
        service.add_room(iid, "Another room")
        with self.engine.connect() as c:
            row = c.execute(select(table)).mappings().one()
            self.assertEqual(row["original_sha256"], "a" * 64)

    def test_order_gaps_are_preserved_when_appending(self):
        service, iid, _, _ = self.workflow()
        with self.engine.begin() as c:
            c.execute(metadata.tables["rooms"].update().values(ordinal=10))
        service.add_room(iid, "Next")
        with self.engine.connect() as c:
            self.assertEqual(
                c.execute(
                    select(metadata.tables["rooms"].c.ordinal).order_by(
                        metadata.tables["rooms"].c.ordinal
                    )
                )
                .scalars()
                .all(),
                [10, 11],
            )
