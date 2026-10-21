"""Initial inspection schema. Frozen independently of application metadata."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_inspection_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    # Explicit initial schema.
    op.create_table(
        "inspections",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ordinal", sa.BigInteger(), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=True),
        sa.Column("renter_name", sa.Text(), nullable=False),
        sa.CheckConstraint("ordinal >= 0", name=op.f("ck_inspections_ordinal")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ordinal"),
    )
    op.create_table(
        "rooms",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ordinal", sa.BigInteger(), nullable=False),
        sa.Column("inspection_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.CheckConstraint("ordinal >= 0", name=op.f("ck_rooms_ordinal")),
        sa.ForeignKeyConstraint(
            ["inspection_id"], ["inspections.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "inspection_id"),
        sa.UniqueConstraint("inspection_id", "ordinal"),
    )
    op.create_table(
        "photos",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ordinal", sa.BigInteger(), nullable=False),
        sa.Column("inspection_id", sa.UUID(), nullable=False),
        sa.Column("room_id", sa.UUID(), nullable=False),
        sa.Column("original_filename", sa.Text(), nullable=False),
        sa.Column("declared_media_type", sa.Text(), nullable=False),
        sa.Column("capture_surface_hint", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "capture_surface_hint IN ('wall','floor','door','trim','countertop')",
            name=op.f("ck_photos_capture_surface_hint"),
        ),
        sa.CheckConstraint(
            "declared_media_type IN ('image/jpeg','image/png','image/webp','image/heic','image/heif')",
            name=op.f("ck_photos_declared_media_type"),
        ),
        sa.CheckConstraint("ordinal >= 0", name=op.f("ck_photos_ordinal")),
        sa.ForeignKeyConstraint(
            ["room_id", "inspection_id"],
            ["rooms.id", "rooms.inspection_id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "room_id", "inspection_id"),
        sa.UniqueConstraint("inspection_id", "ordinal"),
    )
    op.create_index("ix_photos_room_id", "photos", ["room_id"], unique=False)
    op.create_table(
        "analyses",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ordinal", sa.BigInteger(), nullable=False),
        sa.Column("inspection_id", sa.UUID(), nullable=False),
        sa.Column("room_id", sa.UUID(), nullable=False),
        sa.Column("photo_id", sa.UUID(), nullable=False),
        sa.Column("analyzer_id", sa.Text(), nullable=False),
        sa.Column("analyzer_version", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("failure_code", sa.Text(), nullable=True),
        sa.Column(
            "limitations", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.CheckConstraint(
            "(status = 'pending' AND completed_at IS NULL AND outcome IS NULL AND failure_code IS NULL) OR (status = 'succeeded' AND completed_at IS NOT NULL AND outcome IS NOT NULL AND failure_code IS NULL) OR (status = 'failed' AND completed_at IS NOT NULL AND outcome IS NULL AND failure_code IS NOT NULL)",
            name=op.f("ck_analyses_terminal_shape"),
        ),
        sa.CheckConstraint(
            "failure_code IN ('unavailable','invalid_response','unreadable_image')",
            name=op.f("ck_analyses_failure_code"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(limitations) = 'array'", name=op.f("ck_analyses_limitations")
        ),
        sa.CheckConstraint(
            "outcome IN ('findings_present','no_visible_findings','uncertain')",
            name=op.f("ck_analyses_outcome"),
        ),
        sa.CheckConstraint(
            "status IN ('pending','succeeded','failed')",
            name=op.f("ck_analyses_status"),
        ),
        sa.CheckConstraint("ordinal >= 0", name=op.f("ck_analyses_ordinal")),
        sa.ForeignKeyConstraint(
            ["photo_id", "room_id", "inspection_id"],
            ["photos.id", "photos.room_id", "photos.inspection_id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "room_id", "inspection_id"),
        sa.UniqueConstraint("inspection_id", "ordinal"),
    )
    op.create_index("ix_analyses_photo_id", "analyses", ["photo_id"], unique=False)
    op.create_index(
        "uq_analysis_nonfailed_photo",
        "analyses",
        ["photo_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'succeeded')"),
    )
    op.create_table(
        "photo_content_bindings",
        sa.Column("photo_id", sa.UUID(), nullable=False),
        sa.Column("original_sha256", sa.Text(), nullable=False),
        sa.Column("byte_length", sa.BigInteger(), nullable=False),
        sa.Column("verified_media_type", sa.Text(), nullable=False),
        sa.Column("bound_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "original_sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_photo_content_bindings_digest"),
        ),
        sa.CheckConstraint(
            "verified_media_type IN ('image/jpeg','image/png')",
            name=op.f("ck_photo_content_bindings_verified_media_type"),
        ),
        sa.CheckConstraint(
            "byte_length > 0", name=op.f("ck_photo_content_bindings_byte_length")
        ),
        sa.ForeignKeyConstraint(["photo_id"], ["photos.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("photo_id"),
    )
    op.create_table(
        "analysis_provenance",
        sa.Column("analysis_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("analyzer_id", sa.Text(), nullable=False),
        sa.Column("analyzer_version", sa.Text(), nullable=False),
        sa.Column("requested_model", sa.Text(), nullable=True),
        sa.Column("provider_model", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("prompt_sha256", sa.Text(), nullable=True),
        sa.Column("schema_version", sa.Text(), nullable=True),
        sa.Column("schema_sha256", sa.Text(), nullable=True),
        sa.Column("preparation_version", sa.Text(), nullable=True),
        sa.Column("original_sha256", sa.Text(), nullable=True),
        sa.Column("prepared_sha256", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('attempt','result')", name=op.f("ck_analysis_provenance_kind")
        ),
        sa.CheckConstraint(
            "original_sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_analysis_provenance_original_sha256"),
        ),
        sa.CheckConstraint(
            "prepared_sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_analysis_provenance_prepared_sha256"),
        ),
        sa.CheckConstraint(
            "prompt_sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_analysis_provenance_prompt_sha256"),
        ),
        sa.CheckConstraint(
            "schema_sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_analysis_provenance_schema_sha256"),
        ),
        sa.CheckConstraint(
            "(original_sha256 IS NULL) = (prepared_sha256 IS NULL)",
            name=op.f("ck_analysis_provenance_image_pair"),
        ),
        sa.CheckConstraint(
            "(prompt_version IS NULL) = (prompt_sha256 IS NULL)",
            name=op.f("ck_analysis_provenance_prompt_pair"),
        ),
        sa.CheckConstraint(
            "(schema_version IS NULL) = (schema_sha256 IS NULL)",
            name=op.f("ck_analysis_provenance_schema_pair"),
        ),
        sa.CheckConstraint(
            "prepared_sha256 IS NULL OR preparation_version IS NOT NULL",
            name=op.f("ck_analysis_provenance_preparation"),
        ),
        sa.ForeignKeyConstraint(["analysis_id"], ["analyses.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("analysis_id", "kind"),
    )
    op.create_table(
        "findings",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ordinal", sa.BigInteger(), nullable=False),
        sa.Column("inspection_id", sa.UUID(), nullable=False),
        sa.Column("room_id", sa.UUID(), nullable=False),
        sa.Column("source_analysis_id", sa.UUID(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("surface", sa.Text(), nullable=False),
        sa.Column("location", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("certainty", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "category IN ('scratch','scuff','stain','crack','hole','chipped_paint','dirt','chip')",
            name=op.f("ck_findings_category"),
        ),
        sa.CheckConstraint(
            "certainty IN ('clear','possible')", name=op.f("ck_findings_certainty")
        ),
        sa.CheckConstraint(
            "surface IN ('wall','floor','door','trim','countertop')",
            name=op.f("ck_findings_surface"),
        ),
        sa.CheckConstraint("ordinal >= 0", name=op.f("ck_findings_ordinal")),
        sa.ForeignKeyConstraint(
            ["source_analysis_id", "room_id", "inspection_id"],
            ["analyses.id", "analyses.room_id", "analyses.inspection_id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "room_id", "inspection_id"),
        sa.UniqueConstraint("inspection_id", "ordinal"),
    )
    op.create_index(
        "ix_findings_source_analysis_id",
        "findings",
        ["source_analysis_id"],
        unique=False,
    )
    op.create_table(
        "finding_original_evidence",
        sa.Column("finding_id", sa.UUID(), nullable=False),
        sa.Column("photo_id", sa.UUID(), nullable=False),
        sa.Column("room_id", sa.UUID(), nullable=False),
        sa.Column("inspection_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "position >= 0", name=op.f("ck_finding_original_evidence_position")
        ),
        sa.ForeignKeyConstraint(
            ["finding_id", "room_id", "inspection_id"],
            ["findings.id", "findings.room_id", "findings.inspection_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["photo_id", "room_id", "inspection_id"],
            ["photos.id", "photos.room_id", "photos.inspection_id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("finding_id", "photo_id"),
        sa.UniqueConstraint("finding_id", "position"),
    )
    op.create_table(
        "finding_reviews",
        sa.Column("finding_id", sa.UUID(), nullable=False),
        sa.Column("room_id", sa.UUID(), nullable=False),
        sa.Column("inspection_id", sa.UUID(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("approved_category", sa.Text(), nullable=True),
        sa.Column("approved_surface", sa.Text(), nullable=True),
        sa.Column("approved_location", sa.Text(), nullable=True),
        sa.Column("approved_description", sa.Text(), nullable=True),
        sa.Column("reportable", sa.Boolean(), nullable=True),
        sa.CheckConstraint(
            "(action = 'reject' AND approved_category IS NULL AND approved_surface IS NULL AND approved_location IS NULL AND approved_description IS NULL AND reportable IS NULL) OR (action IN ('confirm','edit_and_confirm') AND reason IS NULL AND approved_category IS NOT NULL AND approved_surface IS NOT NULL AND approved_location IS NOT NULL AND approved_description IS NOT NULL AND reportable IS NOT NULL)",
            name=op.f("ck_finding_reviews_approved_shape"),
        ),
        sa.CheckConstraint(
            "action IN ('confirm','edit_and_confirm','reject')",
            name=op.f("ck_finding_reviews_action"),
        ),
        sa.CheckConstraint(
            "approved_category IN ('scratch','scuff','stain','crack','hole','chipped_paint','dirt','chip')",
            name=op.f("ck_finding_reviews_approved_category"),
        ),
        sa.CheckConstraint(
            "approved_surface IN ('wall','floor','door','trim','countertop')",
            name=op.f("ck_finding_reviews_approved_surface"),
        ),
        sa.ForeignKeyConstraint(
            ["finding_id", "room_id", "inspection_id"],
            ["findings.id", "findings.room_id", "findings.inspection_id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("finding_id"),
        sa.UniqueConstraint("finding_id", "room_id", "inspection_id"),
    )
    op.create_table(
        "finding_approved_evidence",
        sa.Column("finding_id", sa.UUID(), nullable=False),
        sa.Column("photo_id", sa.UUID(), nullable=False),
        sa.Column("room_id", sa.UUID(), nullable=False),
        sa.Column("inspection_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "position >= 0", name=op.f("ck_finding_approved_evidence_position")
        ),
        sa.ForeignKeyConstraint(
            ["finding_id", "room_id", "inspection_id"],
            [
                "finding_reviews.finding_id",
                "finding_reviews.room_id",
                "finding_reviews.inspection_id",
            ],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["photo_id", "room_id", "inspection_id"],
            ["photos.id", "photos.room_id", "photos.inspection_id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("finding_id", "photo_id"),
        sa.UniqueConstraint("finding_id", "position"),
    )
    # End schema operations.


def downgrade():
    # Explicit initial schema.
    op.drop_table("finding_approved_evidence")
    op.drop_table("finding_reviews")
    op.drop_table("finding_original_evidence")
    op.drop_index("ix_findings_source_analysis_id", table_name="findings")
    op.drop_table("findings")
    op.drop_table("analysis_provenance")
    op.drop_table("photo_content_bindings")
    op.drop_index(
        "uq_analysis_nonfailed_photo",
        table_name="analyses",
        postgresql_where=sa.text("status IN ('pending', 'succeeded')"),
    )
    op.drop_index("ix_analyses_photo_id", table_name="analyses")
    op.drop_table("analyses")
    op.drop_index("ix_photos_room_id", table_name="photos")
    op.drop_table("photos")
    op.drop_table("rooms")
    op.drop_table("inspections")
    # End schema operations.
