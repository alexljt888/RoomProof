"""PostgreSQL aggregate storage; engine ownership remains with the caller.

Callbacks are short trusted application code, as in the in-memory repository.
No connection survives a method call and no operation is automatically retried.
"""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import re
from uuid import UUID

from sqlalchemy import Engine, select, func, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ..domain import Inspection, InvalidDomainData, TransitionConflict
from ..images import ImageAlreadyBound
from ..image_storage import ContentBinding
from ..repository import InspectionState, NotFound
from .models import metadata, inspections, analyses
from .mapping import dump, load


class RepositoryUnavailable(RuntimeError):
    """Safe infrastructure failure, distinct from a domain conflict."""


def _id(value):
    if not isinstance(value, UUID):
        raise InvalidDomainData("inspection ID must be a UUID")


class PostgreSQLInspectionRepository:
    def __init__(self, engine: Engine):
        if engine.dialect.name != "postgresql":
            raise ValueError("PostgreSQL engine required")
        self._engine = engine

    @contextmanager
    def _transaction(self, *, read_only=False):
        try:
            with self._engine.connect().execution_options(
                isolation_level="REPEATABLE READ" if read_only else "READ COMMITTED"
            ) as connection:
                with connection.begin():
                    if read_only:
                        connection.execute(text("SET TRANSACTION READ ONLY"))
                    yield connection
        except IntegrityError as exc:
            code = getattr(exc.orig, "sqlstate", None)
            if code == "23505":
                raise TransitionConflict(
                    "persistent state conflicts with this operation"
                ) from None
            if code in ("23503", "23514", "23502"):
                raise InvalidDomainData(
                    "persistent state violates inspection rules"
                ) from None
            raise RepositoryUnavailable("inspection storage unavailable") from None
        except SQLAlchemyError as exc:
            if getattr(getattr(exc, "orig", None), "sqlstate", None) in (
                "40001",
                "40P01",
            ):
                raise TransitionConflict(
                    "concurrent inspection operation conflicted"
                ) from None
            raise RepositoryUnavailable("inspection storage unavailable") from None

    def _rows(self, connection, inspection_id, *, lock=False):
        query = select(inspections).where(inspections.c.id == inspection_id)
        if lock:
            query = query.with_for_update()
        root = connection.execute(query).mappings().first()
        if root is None:
            raise NotFound("resource not found in requested inspection")
        rows = {name: [] for name in metadata.tables}
        rows["inspections"] = [dict(root)]
        for name, table in metadata.tables.items():
            if name in ("inspections", "photo_content_bindings"):
                continue
            if name == "analysis_provenance":
                predicate = table.c.analysis_id.in_(
                    select(analyses.c.id).where(
                        analyses.c.inspection_id == inspection_id
                    )
                )
            else:
                predicate = table.c.inspection_id == inspection_id
            rows[name] = [
                dict(r)
                for r in connection.execute(select(table).where(predicate)).mappings()
            ]
        return rows

    def create(self, inspection: Inspection) -> InspectionState:
        if not isinstance(inspection, Inspection):
            raise InvalidDomainData("inspection required")
        state = InspectionState(deepcopy(inspection))
        with self._transaction() as connection:
            # Only creation needs global ordering. This transaction-scoped lock
            # serializes ordinal allocation without locking existing inspections.
            connection.execute(text("SELECT pg_advisory_xact_lock(90503566708550)"))
            ordinal = connection.scalar(
                select(func.coalesce(func.max(inspections.c.ordinal), -1) + 1)
            )
            rows = dump(state, inspection_ordinal=ordinal)
            snapshot = load(rows)
            connection.execute(inspections.insert(), rows["inspections"])
        return snapshot

    def get_content_binding(self, photo_id: UUID) -> ContentBinding | None:
        """Return immutable detached identity/ownership, never a live SQL row."""
        _id(photo_id)
        photos = metadata.tables["photos"]
        bindings = metadata.tables["photo_content_bindings"]
        with self._transaction(read_only=True) as connection:
            row = connection.execute(
                select(photos.c.inspection_id, bindings)
                .join(bindings, bindings.c.photo_id == photos.c.id)
                .where(photos.c.id == photo_id)
            ).mappings().first()
            result = ContentBinding(**dict(row)) if row is not None else None
        return result

    def bind_content_identity(
        self,
        inspection_id: UUID,
        photo_id: UUID,
        *,
        original_sha256: str,
        byte_length: int,
        verified_media_type: str
    ) -> None:
        """Commit identity before transient insertion; matching restoration is a no-op.

        No bytes enter this transaction. Inspection locking serializes bindings
        with ownership changes and competing uploads, including first uploads.
        """
        _id(inspection_id)
        _id(photo_id)
        if (
            not isinstance(original_sha256, str)
            or re.fullmatch(r"[0-9a-f]{64}", original_sha256) is None
            or type(byte_length) is not int
            or byte_length <= 0
            or verified_media_type not in ("image/jpeg", "image/png")
        ):
            raise InvalidDomainData("invalid photo content identity")
        photos = metadata.tables["photos"]
        bindings = metadata.tables["photo_content_bindings"]
        identity = dict(
            original_sha256=original_sha256,
            byte_length=byte_length,
            verified_media_type=verified_media_type,
        )
        with self._transaction() as connection:
            root = connection.scalar(
                select(inspections.c.id)
                .where(inspections.c.id == inspection_id)
                .with_for_update()
            )
            if (
                root is None
                or connection.scalar(
                    select(photos.c.id).where(
                        photos.c.id == photo_id, photos.c.inspection_id == inspection_id
                    )
                )
                is None
            ):
                raise NotFound("resource not found in requested inspection")
            existing = (
                connection.execute(
                    select(bindings).where(bindings.c.photo_id == photo_id)
                )
                .mappings()
                .first()
            )
            if existing is not None:
                if any(existing[key] != value for key, value in identity.items()):
                    raise ImageAlreadyBound("Photo content identity cannot be replaced")
            else:
                connection.execute(
                    bindings.insert().values(
                        photo_id=photo_id,
                        bound_at=datetime.now(timezone.utc),
                        **identity
                    )
                )

    def get(self, inspection_id: UUID) -> InspectionState:
        _id(inspection_id)
        with self._transaction(read_only=True) as connection:
            snapshot = load(self._rows(connection, inspection_id))
        return snapshot

    def list_inspections(self) -> list[Inspection]:
        with self._transaction(read_only=True) as connection:
            rows = connection.execute(
                select(inspections).order_by(inspections.c.ordinal)
            ).mappings()
            result = []
            for row in rows:
                record = {name: [] for name in metadata.tables}
                record["inspections"] = [dict(row)]
                result.append(load(record).inspection)
        return result

    def update(self, inspection_id: UUID, operation) -> InspectionState:
        _id(inspection_id)
        with self._transaction() as connection:
            before = self._rows(connection, inspection_id, lock=True)
            state = load(before)
            operation(state)
            state.validate()
            after = dump(state, inspection_ordinal=before["inspections"][0]["ordinal"])
            self._preserve_order(before, after)
            # Reconstitute again before writing: validate even deliberately mutated
            # frozen values and detach from anything retained by the callback.
            snapshot = load(after)
            self._persist_delta(connection, before, after)
        return snapshot

    @staticmethod
    def _preserve_order(before, after):
        for name in ("rooms", "photos", "analyses", "findings"):
            old = sorted(before[name], key=lambda r: r["ordinal"])
            new = after[name]
            if [r["id"] for r in new[: len(old)]] != [r["id"] for r in old]:
                raise InvalidDomainData("existing collection order cannot change")
            ordinals = {r["id"]: r["ordinal"] for r in old}
            next_ordinal = max(ordinals.values(), default=-1) + 1
            for row in new:
                if row["id"] in ordinals:
                    row["ordinal"] = ordinals[row["id"]]
                else:
                    row["ordinal"] = next_ordinal
                    next_ordinal += 1

    @staticmethod
    def _persist_delta(connection, before, after):
        def indexed(name, records):
            keys = [c.name for c in metadata.tables[name].primary_key]
            return {tuple(r[k] for k in keys): r for r in records}

        old = {n: indexed(n, records) for n, records in before.items()}
        new = {n: indexed(n, records) for n, records in after.items()}
        added = {n: [r for key, r in new[n].items() if key not in old[n]] for n in old}
        completed = set()
        changes = []
        mutable_result = {
            "status",
            "completed_at",
            "outcome",
            "failure_code",
            "limitations",
        }
        for name, records in old.items():
            if not records.keys() <= new[name].keys():
                raise InvalidDomainData("inspection history cannot be removed")
            for key, row in records.items():
                updated = new[name][key]
                if row == updated:
                    continue
                if (
                    name != "analyses"
                    or row["status"] != "pending"
                    or updated["status"] not in ("succeeded", "failed")
                ):
                    raise InvalidDomainData(
                        "immutable inspection history cannot change"
                    )
                if any(
                    updated[k] != v for k, v in row.items() if k not in mutable_result
                ):
                    raise InvalidDomainData(
                        "analysis identity and configuration cannot change"
                    )
                completed.add(row["id"])
                changes.append(updated)
        if added["inspections"]:
            raise InvalidDomainData("inspection identity cannot change")
        new_analysis_ids = {r["id"] for r in added["analyses"]}
        for row in added["analyses"]:
            if row["status"] != "pending":
                raise InvalidDomainData("analysis must be reserved before completion")
        new_findings = {r["id"] for r in added["findings"]}
        new_reviews = {r["finding_id"] for r in added["finding_reviews"]}
        if new_findings & new_reviews:
            raise InvalidDomainData("new findings require a separate human review")
        for row in added["findings"]:
            if row["source_analysis_id"] not in completed:
                raise InvalidDomainData(
                    "findings must be saved with analysis completion"
                )
        for row in changes:
            count = sum(f["source_analysis_id"] == row["id"] for f in added["findings"])
            if (row["outcome"] == "findings_present" and not count) or (
                count
                and (
                    row["status"] != "succeeded"
                    or row["outcome"] == "no_visible_findings"
                )
            ):
                raise InvalidDomainData("analysis outcome and findings disagree")
        for row in added["analysis_provenance"]:
            permitted = new_analysis_ids if row["kind"] == "attempt" else completed
            if row["analysis_id"] not in permitted:
                raise InvalidDomainData(
                    "provenance must accompany its analysis transition"
                )
        for name, allowed in [
            ("finding_original_evidence", new_findings),
            ("finding_approved_evidence", new_reviews),
        ]:
            if any(r["finding_id"] not in allowed for r in added[name]):
                raise InvalidDomainData("existing evidence cannot change")
        # Plan/validate the complete delta before writing any row. SQL failures
        # still roll back this transaction, including prior terminal updates.
        for row in changes:
            connection.execute(
                analyses.update()
                .where(analyses.c.id == row["id"])
                .values(**{k: row[k] for k in mutable_result})
            )
        for table in metadata.sorted_tables:
            if added[table.name]:
                connection.execute(table.insert(), added[table.name])
