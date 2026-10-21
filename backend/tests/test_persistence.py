"""Offline mapper contracts plus opt-in disposable PostgreSQL schema verification."""

import copy
from contextlib import ExitStack
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable, CreateIndex
from alembic import command
from alembic.config import Config
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext

from backend.app import domain as d
from backend.app.inference import AnalysisOutput, FakePhotoAnalyzer, ProposedFinding
from backend.app.repository import InMemoryInspectionRepository
from backend.app.services import InspectionService
from backend.app.persistence.models import metadata, RECORDS
from backend.app.persistence.mapping import dump, load
from backend.app.reconstitution import restore


def example():
    proposed = ProposedFinding(
        d.Category.SCRATCH,
        d.Surface.WALL,
        "center",
        "Synthetic mark",
        d.Certainty.CLEAR,
    )
    service = InspectionService(
        InMemoryInspectionRepository(),
        FakePhotoAnalyzer(
            AnalysisOutput(
                d.AnalysisOutcome.FINDINGS_PRESENT, (proposed, proposed, proposed)
            )
        ),
    )
    state = service.create_inspection(
        d.PropertyDetails("Synthetic property", "Example unit"), "Synthetic renter"
    )
    iid = state.inspection.id
    state = service.add_room(iid, "First room")
    room = next(iter(state.rooms))
    service.add_room(iid, "Second room")
    state = service.register_photo(iid, room, "synthetic.png", "image/png")
    photo = next(iter(state.photos))
    state = service.register_photo(iid, room, "synthetic-other.png", "image/png")
    other = list(state.photos)[-1]
    good = service.analyzer
    service.analyzer = FakePhotoAnalyzer(d.FailureCode.UNAVAILABLE)
    service.analyze_photo(iid, photo)
    service.analyzer = good
    state = service.analyze_photo(iid, photo)
    first, second, third = state.findings
    service.edit_and_confirm_finding(
        iid,
        first,
        category=d.Category.SCUFF,
        surface=d.Surface.WALL,
        location="lower",
        description="Human-approved mark",
        reportable=True,
        evidence_photo_ids=(other, photo),
    )
    service.reject_finding(iid, second, "Insignificant")
    service.confirm_finding(iid, third, reportable=False)
    return service.get_inspection(iid)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.state = example()
        self.rows = dump(self.state)

    def test_complete_round_trip_preserves_every_persisted_value(self):
        self.assertEqual(dump(load(self.rows)), self.rows)
        self.assertEqual(load(self.rows), self.state)

    def test_reconstruction_never_generates_identity_time_or_replays_actions(self):
        with ExitStack() as constructors:
            for cls in (
                d.Inspection,
                d.Room,
                d.Photo,
                d.Analysis,
                d.AnalysisResult,
                d.Finding,
                d.FindingReview,
            ):
                constructors.enter_context(
                    patch.object(
                        cls,
                        "__init__",
                        side_effect=AssertionError("creation constructor called"),
                    )
                )
            self.assertEqual(dump(load(self.rows)), self.rows)
        with patch(
            "backend.app.domain.uuid4", side_effect=AssertionError("generated ID")
        ), patch(
            "backend.app.domain._now", side_effect=AssertionError("generated time")
        ), patch.object(
            d.Finding, "confirm", side_effect=AssertionError("replayed review")
        ), patch.object(
            d.Analysis, "complete", side_effect=AssertionError("replayed analysis")
        ):
            self.assertEqual(dump(load(self.rows)), self.rows)

    def test_order_survives_unordered_database_results(self):
        for records in self.rows.values():
            records.reverse()
        restored = load(self.rows)
        for name in ("rooms", "photos", "analyses", "findings"):
            self.assertEqual(
                list(getattr(restored, name)), list(getattr(self.state, name))
            )
        self.assertEqual(dump(restored), dump(self.state))

    def test_canonical_references_and_detachment(self):
        restored = load(self.rows)
        restored.validate()
        for p in restored.photos.values():
            self.assertIs(p.room, restored.rooms[p.room_id])
        for f in restored.findings.values():
            self.assertIs(f.source_analysis, restored.analyses[f.source_analysis_id])
            for p in f.original_proposal.evidence_photos:
                self.assertIs(p, restored.photos[p.id])
        restored.rooms.clear()
        self.assertEqual(len(self.state.rooms), 2)

    def test_history_and_separate_human_snapshot(self):
        state = load(self.rows)
        self.assertEqual(
            [a.status for a in state.analyses.values()],
            [d.AnalysisStatus.FAILED, d.AnalysisStatus.SUCCEEDED],
        )
        edited, rejected, confirmed = state.findings.values()
        self.assertEqual(edited.original_proposal.category, d.Category.SCRATCH)
        self.assertEqual(edited.review.approved.category, d.Category.SCUFF)
        self.assertEqual(len(edited.review.approved.evidence_photos), 2)
        self.assertTrue(edited.eligible_for_report)
        self.assertEqual(rejected.state, d.FindingState.REJECTED)
        self.assertFalse(confirmed.eligible_for_report)

    def test_pending_analysis_and_pending_finding(self):
        rows = copy.deepcopy(self.rows)
        rows["finding_reviews"] = []
        rows["finding_approved_evidence"] = []
        self.assertTrue(
            all(
                f.state is d.FindingState.PENDING_REVIEW
                for f in load(rows).findings.values()
            )
        )
        state = self.state
        photo = list(state.photos.values())[-1]
        analysis = d.Analysis(photo, "fake", "1")
        state.analyses[analysis.id] = analysis
        self.assertEqual(
            load(dump(state)).analyses[analysis.id].status, d.AnalysisStatus.PENDING
        )

    def test_rejects_naive_timestamps_invalid_ids_and_missing_fields(self):
        for field, value in [
            (
                "created_at",
                self.rows["inspections"][0]["created_at"].replace(tzinfo=None),
            ),
            ("id", "not-uuid"),
        ]:
            rows = copy.deepcopy(self.rows)
            rows["inspections"][0][field] = value
            with self.assertRaises(d.InvalidDomainData):
                load(rows)
        with self.assertRaises(d.InvalidDomainData):
            restore(d.Inspection, id=uuid4())

    def test_rejects_foreign_ownership(self):
        for table, key in [
            ("rooms", "inspection_id"),
            ("analyses", "room_id"),
            ("finding_reviews", "room_id"),
            ("finding_original_evidence", "inspection_id"),
        ]:
            rows = copy.deepcopy(self.rows)
            rows[table][0][key] = uuid4()
            with self.assertRaises(d.InvalidDomainData):
                load(rows)

    def test_rejects_duplicate_order_and_orphan_rows(self):
        for table in ("rooms", "analyses", "findings"):
            rows = copy.deepcopy(self.rows)
            rows[table][1]["ordinal"] = rows[table][0]["ordinal"]
            with self.assertRaises(d.InvalidDomainData):
                load(rows)
        rows = copy.deepcopy(self.rows)
        rows["finding_original_evidence"][0]["finding_id"] = uuid4()
        with self.assertRaises(d.InvalidDomainData):
            load(rows)

    def test_rejects_contradictory_provenance(self):
        rows = copy.deepcopy(self.rows)
        rows["analysis_provenance"][0]["analyzer_id"] = "different"
        with self.assertRaises(d.InvalidDomainData):
            load(rows)

    def test_rejects_confirmation_that_changed_original(self):
        rows = copy.deepcopy(self.rows)
        next(r for r in rows["finding_reviews"] if r["action"] == "confirm")[
            "approved_description"
        ] = "Changed"
        with self.assertRaises(d.InvalidDomainData):
            load(rows)

    def test_full_provenance_preserves_configured_and_terminal_snapshots(self):
        state = self.state
        state.analyses.clear()
        state.findings.clear()
        photo = next(iter(state.photos.values()))
        configured = d.AnalysisProvenance(
            "synthetic-provider",
            "1",
            requested_model="synthetic-model",
            prompt_version="v1",
            prompt_sha256="a" * 64,
            schema_version="v1",
            schema_sha256="b" * 64,
            preparation_version="synthetic-preparation",
        )
        final = d.AnalysisProvenance(
            **{
                **configured.__dict__,
                "provider_model": "synthetic-model",
                "original_sha256": "c" * 64,
                "prepared_sha256": "d" * 64,
            }
        )
        analysis = d.Analysis(photo, "synthetic-provider", "1", configured)
        analysis.complete(
            d.AnalysisOutcome.NO_VISIBLE_FINDINGS,
            ("Synthetic limitation",),
            provenance=final,
        )
        state.analyses[analysis.id] = analysis
        restored = load(dump(state)).analyses[analysis.id]
        self.assertEqual(restored.attempt_provenance, configured)
        self.assertEqual(restored.result.provenance, final)
        self.assertEqual(restored.result.completed_at, analysis.result.completed_at)

    def test_schema_compiles_as_postgresql_and_has_ten_tables(self):
        self.assertEqual(len(metadata.tables), 10)
        for table in metadata.sorted_tables:
            sql = str(CreateTable(table).compile(dialect=postgresql.dialect()))
            self.assertIn("UUID", sql)
            for fk in table.foreign_key_constraints:
                self.assertEqual(fk.ondelete, "RESTRICT")
        index = next(i for i in metadata.tables["analyses"].indexes if i.unique)
        sql = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
        self.assertIn("WHERE status IN ('pending', 'succeeded')", sql)

    def test_orm_records_do_not_enter_domain_graph(self):
        record = RECORDS["inspections"](**self.rows["inspections"][0])
        self.assertEqual(record.id, self.state.inspection.id)
        self.assertIsInstance(load(self.rows).inspection, d.Inspection)


@unittest.skipUnless(
    os.environ.get("ROOMPROOF_TEST_DATABASE_URL"),
    "requires disposable PostgreSQL database",
)
class PostgreSQLFoundationTests(unittest.TestCase):
    def setUp(self):
        # Use only an explicitly supplied disposable DB; isolate each test in a schema.
        self.engine = create_engine(os.environ["ROOMPROOF_TEST_DATABASE_URL"])
        self.connection = self.engine.connect()
        self.schema = "test_" + uuid4().hex
        self.connection.exec_driver_sql(f"CREATE SCHEMA {self.schema}")
        self.connection.exec_driver_sql(f"SET search_path TO {self.schema}")
        self.connection.commit()
        self.config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        self.config.attributes["connection"] = self.connection
        command.upgrade(self.config, "head")

    def tearDown(self):
        self.connection.rollback()
        self.connection.exec_driver_sql("SET search_path TO public")
        self.connection.exec_driver_sql(f"DROP SCHEMA {self.schema} CASCADE")
        self.connection.commit()
        self.connection.close()
        self.engine.dispose()

    def insert_example(self):
        rows = dump(example())
        for table in metadata.sorted_tables:
            if rows[table.name]:
                self.connection.execute(table.insert(), rows[table.name])
        self.connection.commit()
        return rows

    def test_migration_round_trip_and_schema_matches(self):
        self.assertEqual(
            set(inspect(self.connection).get_table_names()),
            set(metadata.tables) | {"alembic_version"},
        )
        self.assertEqual(
            compare_metadata(MigrationContext.configure(self.connection), metadata), []
        )
        rows = self.insert_example()
        actual = {
            t.name: [dict(r) for r in self.connection.execute(select(t)).mappings()]
            for t in metadata.sorted_tables
        }
        self.assertEqual(dump(load(actual)), rows)
        self.connection.rollback()
        command.downgrade(self.config, "base")
        self.assertEqual(
            inspect(self.connection).get_table_names(), ["alembic_version"]
        )

    def test_nonfailed_unique_index_allows_failed_history(self):
        rows = self.insert_example()
        row = dict(rows["analyses"][-1], id=uuid4(), ordinal=2)
        with self.assertRaises(IntegrityError), self.connection.begin_nested():
            self.connection.execute(metadata.tables["analyses"].insert(), row)
        row.update(status="failed", outcome=None, failure_code="unavailable")
        self.connection.execute(metadata.tables["analyses"].insert(), row)

    def test_scoping_review_shape_digest_and_restrict_delete(self):
        rows = self.insert_example()
        tests = [
            metadata.tables["photos"].update().values(room_id=rows["rooms"][1]["id"]),
            metadata.tables["finding_reviews"].update().values(action="reject"),
            metadata.tables["photos"].delete(),
            metadata.tables["photo_content_bindings"]
            .insert()
            .values(
                photo_id=rows["photos"][0]["id"],
                original_sha256="bad",
                byte_length=1,
                verified_media_type="image/png",
                bound_at=rows["photos"][0]["created_at"],
            ),
        ]
        for statement in tests:
            with self.subTest(statement=type(statement).__name__):
                with self.assertRaises(IntegrityError), self.connection.begin_nested():
                    self.connection.execute(statement)
