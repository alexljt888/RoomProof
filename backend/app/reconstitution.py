"""Internal, validated restoration of domain records without creation side effects."""

from dataclasses import fields
from datetime import datetime
from uuid import UUID

from . import domain as d

_ALLOWED = (
    d.Inspection,
    d.Room,
    d.Photo,
    d.Analysis,
    d.AnalysisResult,
    d.Finding,
    d.FindingReview,
)


def restore(cls, **values):
    """Restore one complete saved record; callers must resolve canonical parents first.

    No defaults/factories or user actions run. Private terminal state is accepted
    only here and validated against its owning analysis/finding.
    """
    if cls not in _ALLOWED:
        raise d.InvalidDomainData("unsupported reconstruction type")
    expected = {f.name for f in fields(cls)}
    if set(values) != expected:
        raise d.InvalidDomainData("incomplete reconstruction record")
    for name in ("id",):
        if name in values and not isinstance(values[name], UUID):
            raise d.InvalidDomainData("invalid saved UUID")
    for name in ("created_at", "completed_at", "reviewed_at"):
        if name in values:
            value = values[name]
            if (
                not isinstance(value, datetime)
                or value.tzinfo is None
                or value.utcoffset() is None
            ):
                raise d.InvalidDomainData("saved timestamp must be timezone aware")
    obj = object.__new__(cls)
    for name, value in values.items():
        object.__setattr__(obj, name, value)
    obj.__post_init__()
    if cls is d.Analysis and obj.result is not None:
        if type(obj.result) is not d.AnalysisResult:
            raise d.InvalidDomainData("invalid saved result")
        obj.validate_provenance(obj.result.provenance)
    if cls is d.Finding and obj.review is not None:
        if type(obj.review) is not d.FindingReview:
            raise d.InvalidDomainData("invalid saved review")
        if obj.review.approved is not None:
            obj._validate_evidence_ownership(obj.review.approved.evidence_photos)
        if obj.review.action is d.ReviewAction.CONFIRM:
            original = obj.original_proposal
            approved = obj.review.approved
            for name in (
                "category",
                "surface",
                "location",
                "description",
                "evidence_photos",
            ):
                if getattr(original, name) != getattr(approved, name):
                    raise d.InvalidDomainData(
                        "confirmation differs from original proposal"
                    )
    return obj
