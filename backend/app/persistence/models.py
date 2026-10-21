"""Explicit relational records, separate from the domain graph."""

from sqlalchemy import (
    MetaData,
    Table,
    Column,
    Text,
    BigInteger,
    Integer,
    Boolean,
    DateTime,
    CheckConstraint,
    ForeignKeyConstraint,
    UniqueConstraint,
    Index,
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import registry

metadata = MetaData(naming_convention={"ck": "ck_%(table_name)s_%(constraint_name)s"})
mapper_registry = registry(metadata=metadata)


def col(name, kind=Text, nullable=False, **kw):
    return Column(name, kind, nullable=nullable, **kw)


def fk(names, target):
    return ForeignKeyConstraint(names, target, ondelete="RESTRICT")


def choice(name, values):
    return CheckConstraint(
        f"{name} IN ({','.join(repr(v) for v in values)})", name=name
    )


def ordered():
    return [col("ordinal", BigInteger), CheckConstraint("ordinal >= 0", name="ordinal")]


def identity():
    return [
        col("id", UUID, primary_key=True),
        col("created_at", DateTime(timezone=True)),
    ]


def table(name, *items):
    result = Table(name, metadata, *items)
    record = type("".join(s.title() for s in name.split("_")) + "Record", (), {})
    mapper_registry.map_imperatively(record, result)
    RECORDS[name] = record
    return result


RECORDS = {}
CATEGORY = (
    "scratch",
    "scuff",
    "stain",
    "crack",
    "hole",
    "chipped_paint",
    "dirt",
    "chip",
)
SURFACE = ("wall", "floor", "door", "trim", "countertop")


def content(prefix=""):
    return [
        col(prefix + n) for n in ("category", "surface", "location", "description")
    ] + [choice(prefix + "category", CATEGORY), choice(prefix + "surface", SURFACE)]


inspections = table(
    "inspections",
    *identity(),
    *ordered(),
    col("address"),
    col("unit", nullable=True),
    col("renter_name"),
    UniqueConstraint("ordinal"),
)
rooms = table(
    "rooms",
    *identity(),
    *ordered(),
    col("inspection_id", UUID),
    col("name"),
    fk(["inspection_id"], ["inspections.id"]),
    UniqueConstraint("inspection_id", "ordinal"),
    UniqueConstraint("id", "inspection_id"),
)
photos = table(
    "photos",
    *identity(),
    *ordered(),
    col("inspection_id", UUID),
    col("room_id", UUID),
    col("original_filename"),
    col("declared_media_type"),
    col("capture_surface_hint", nullable=True),
    choice("capture_surface_hint", SURFACE),
    choice(
        "declared_media_type",
        ("image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"),
    ),
    fk(["room_id", "inspection_id"], ["rooms.id", "rooms.inspection_id"]),
    UniqueConstraint("inspection_id", "ordinal"),
    UniqueConstraint("id", "room_id", "inspection_id"),
)
analyses = table(
    "analyses",
    *identity(),
    *ordered(),
    col("inspection_id", UUID),
    col("room_id", UUID),
    col("photo_id", UUID),
    col("analyzer_id"),
    col("analyzer_version"),
    col("status"),
    col("completed_at", DateTime(timezone=True), nullable=True),
    col("outcome", nullable=True),
    col("failure_code", nullable=True),
    col("limitations", JSONB),
    choice("status", ("pending", "succeeded", "failed")),
    choice("outcome", ("findings_present", "no_visible_findings", "uncertain")),
    choice("failure_code", ("unavailable", "invalid_response", "unreadable_image")),
    CheckConstraint(
        "(status = 'pending' AND completed_at IS NULL AND outcome IS NULL AND failure_code IS NULL) OR (status = 'succeeded' AND completed_at IS NOT NULL AND outcome IS NOT NULL AND failure_code IS NULL) OR (status = 'failed' AND completed_at IS NOT NULL AND outcome IS NULL AND failure_code IS NOT NULL)",
        name="terminal_shape",
    ),
    CheckConstraint("jsonb_typeof(limitations) = 'array'", name="limitations"),
    fk(
        ["photo_id", "room_id", "inspection_id"],
        ["photos.id", "photos.room_id", "photos.inspection_id"],
    ),
    UniqueConstraint("inspection_id", "ordinal"),
    UniqueConstraint("id", "room_id", "inspection_id"),
)
Index(
    "uq_analysis_nonfailed_photo",
    analyses.c.photo_id,
    unique=True,
    postgresql_where=analyses.c.status.in_(["pending", "succeeded"]),
)
provenance_fields = (
    "analyzer_id",
    "analyzer_version",
    "requested_model",
    "provider_model",
    "prompt_version",
    "prompt_sha256",
    "schema_version",
    "schema_sha256",
    "preparation_version",
    "original_sha256",
    "prepared_sha256",
)
analysis_provenance = table(
    "analysis_provenance",
    col("analysis_id", UUID, primary_key=True),
    col("kind", primary_key=True),
    choice("kind", ("attempt", "result")),
    *[
        col(n, nullable=n not in ("analyzer_id", "analyzer_version"))
        for n in provenance_fields
    ],
    fk(["analysis_id"], ["analyses.id"]),
    *[
        CheckConstraint(f"{n} ~ '^[0-9a-f]{{64}}$'", name=n)
        for n in provenance_fields
        if n.endswith("sha256")
    ],
    *[
        CheckConstraint(
            f"({n}_version IS NULL) = ({n}_sha256 IS NULL)", name=n + "_pair"
        )
        for n in ("prompt", "schema")
    ],
    CheckConstraint(
        "(original_sha256 IS NULL) = (prepared_sha256 IS NULL)", name="image_pair"
    ),
    CheckConstraint(
        "prepared_sha256 IS NULL OR preparation_version IS NOT NULL", name="preparation"
    ),
)
findings = table(
    "findings",
    *identity(),
    *ordered(),
    col("inspection_id", UUID),
    col("room_id", UUID),
    col("source_analysis_id", UUID),
    *content(),
    col("certainty"),
    choice("certainty", ("clear", "possible")),
    fk(
        ["source_analysis_id", "room_id", "inspection_id"],
        ["analyses.id", "analyses.room_id", "analyses.inspection_id"],
    ),
    UniqueConstraint("inspection_id", "ordinal"),
    UniqueConstraint("id", "room_id", "inspection_id"),
)
finding_reviews = table(
    "finding_reviews",
    col("finding_id", UUID, primary_key=True),
    col("room_id", UUID),
    col("inspection_id", UUID),
    col("action"),
    col("reviewed_at", DateTime(timezone=True)),
    col("reason", nullable=True),
    *[
        col("approved_" + n, nullable=True)
        for n in ("category", "surface", "location", "description")
    ],
    col("reportable", Boolean, nullable=True),
    choice("action", ("confirm", "edit_and_confirm", "reject")),
    choice("approved_category", CATEGORY),
    choice("approved_surface", SURFACE),
    CheckConstraint(
        "(action = 'reject' AND approved_category IS NULL AND approved_surface IS NULL AND approved_location IS NULL AND approved_description IS NULL AND reportable IS NULL) OR (action IN ('confirm','edit_and_confirm') AND reason IS NULL AND approved_category IS NOT NULL AND approved_surface IS NOT NULL AND approved_location IS NOT NULL AND approved_description IS NOT NULL AND reportable IS NOT NULL)",
        name="approved_shape",
    ),
    fk(
        ["finding_id", "room_id", "inspection_id"],
        ["findings.id", "findings.room_id", "findings.inspection_id"],
    ),
    UniqueConstraint("finding_id", "room_id", "inspection_id"),
)
for name, parent, idcol in [
    ("finding_original_evidence", "findings", "id"),
    ("finding_approved_evidence", "finding_reviews", "finding_id"),
]:
    table(
        name,
        col("finding_id", UUID, primary_key=True),
        col("photo_id", UUID, primary_key=True),
        col("room_id", UUID),
        col("inspection_id", UUID),
        col("position", Integer),
        CheckConstraint("position >= 0", name="position"),
        UniqueConstraint("finding_id", "position"),
        fk(
            ["finding_id", "room_id", "inspection_id"],
            [parent + "." + idcol, parent + ".room_id", parent + ".inspection_id"],
        ),
        fk(
            ["photo_id", "room_id", "inspection_id"],
            ["photos.id", "photos.room_id", "photos.inspection_id"],
        ),
    )
photo_content_bindings = table(
    "photo_content_bindings",
    col("photo_id", UUID, primary_key=True),
    col("original_sha256"),
    col("byte_length", BigInteger),
    col("verified_media_type"),
    col("bound_at", DateTime(timezone=True)),
    fk(["photo_id"], ["photos.id"]),
    CheckConstraint("original_sha256 ~ '^[0-9a-f]{64}$'", name="digest"),
    CheckConstraint("byte_length > 0", name="byte_length"),
    choice("verified_media_type", ("image/jpeg", "image/png")),
)
for t, columns in [
    (photos, ("room_id",)),
    (analyses, ("photo_id",)),
    (findings, ("source_analysis_id",)),
]:
    Index("ix_" + t.name + "_" + columns[0], *[t.c[c] for c in columns])
