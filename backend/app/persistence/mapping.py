"""Eager domain/row mapping. No session, lazy relationships, or database IO."""

from dataclasses import asdict
from .models import RECORDS, provenance_fields
from .. import domain as d
from ..reconstitution import restore
from ..repository import InspectionState


def dump(
    state: InspectionState, *, inspection_ordinal: int = 0
) -> dict[str, list[dict]]:
    state.validate()
    rows = {name: [] for name in RECORDS}

    def add(table, **values):
        rows[table].append(values)

    i = state.inspection
    add(
        "inspections",
        id=i.id,
        created_at=i.created_at,
        ordinal=inspection_ordinal,
        address=i.property_details.address,
        unit=i.property_details.unit,
        renter_name=i.renter_name,
    )
    for name in ("rooms", "photos", "analyses", "findings"):
        for ordinal, obj in enumerate(getattr(state, name).values()):
            row = dict(
                id=obj.id,
                created_at=obj.created_at,
                ordinal=ordinal,
                inspection_id=i.id,
            )
            if name == "rooms":
                row.update(name=obj.name)
            elif name == "photos":
                row.update(
                    room_id=obj.room_id,
                    original_filename=obj.original_filename,
                    declared_media_type=obj.declared_media_type,
                    capture_surface_hint=obj.capture_surface_hint,
                )
            elif name == "analyses":
                r = obj.result
                row.update(
                    room_id=obj.photo.room_id,
                    photo_id=obj.photo_id,
                    analyzer_id=obj.analyzer_id,
                    analyzer_version=obj.analyzer_version,
                    status=obj.status,
                    completed_at=r.completed_at if r else None,
                    outcome=r.outcome if r else None,
                    failure_code=r.failure_code if r else None,
                    limitations=list(r.limitations) if r else [],
                )
                for kind, provenance in [
                    ("attempt", obj.attempt_provenance),
                    ("result", r.provenance if r else None),
                ]:
                    if provenance:
                        add(
                            "analysis_provenance",
                            analysis_id=obj.id,
                            kind=kind,
                            **asdict(provenance)
                        )
            else:
                p = obj.original_proposal
                row.update(
                    room_id=obj.room_id,
                    source_analysis_id=obj.source_analysis_id,
                    **{
                        n: getattr(p, n)
                        for n in (
                            "category",
                            "surface",
                            "location",
                            "description",
                            "certainty",
                        )
                    }
                )

                def evidence(table, photos):
                    for position, photo in enumerate(photos):
                        add(
                            table,
                            finding_id=obj.id,
                            photo_id=photo.id,
                            room_id=obj.room_id,
                            inspection_id=i.id,
                            position=position,
                        )

                evidence("finding_original_evidence", p.evidence_photos)
                if obj.review:
                    review = obj.review
                    approved = review.approved
                    add(
                        "finding_reviews",
                        finding_id=obj.id,
                        room_id=obj.room_id,
                        inspection_id=i.id,
                        action=review.action,
                        reviewed_at=review.reviewed_at,
                        reason=review.reason,
                        reportable=approved.reportable if approved else None,
                        **{
                            "approved_" + n: getattr(approved, n) if approved else None
                            for n in ("category", "surface", "location", "description")
                        }
                    )
                    if approved:
                        evidence("finding_approved_evidence", approved.evidence_photos)
            add(name, **row)
    # Bindings belong to the image boundary, not the inspection domain graph.
    return rows


def load(rows: dict[str, list[dict]]) -> InspectionState:
    """Load exactly one inspection. Reject malformed/extra records, not silently omit them."""
    try:
        return _load(rows)
    except (KeyError, ValueError, TypeError, AttributeError, StopIteration) as exc:
        raise d.InvalidDomainData("invalid persistence snapshot") from exc


def _load(rows):
    if set(rows) != set(RECORDS) or len(rows["inspections"]) != 1:
        raise d.InvalidDomainData("one complete inspection snapshot required")
    i = rows["inspections"][0]
    inspection = restore(
        d.Inspection,
        property_details=d.PropertyDetails(i["address"], i["unit"]),
        renter_name=i["renter_name"],
        id=i["id"],
        created_at=i["created_at"],
    )
    state = InspectionState(inspection)

    def ordered(name):
        result = sorted(rows[name], key=lambda r: r["ordinal"])
        if len({r["ordinal"] for r in result}) != len(result) or any(
            r["ordinal"] < 0 for r in result
        ):
            raise d.InvalidDomainData("invalid collection ordering")
        return result

    def put(name, row, obj):
        if row["inspection_id"] != inspection.id or obj.id in getattr(state, name):
            raise d.InvalidDomainData("duplicate or foreign record")
        getattr(state, name)[obj.id] = obj

    def identity(r):
        return dict(id=r["id"], created_at=r["created_at"])

    for r in ordered("rooms"):
        put(
            "rooms",
            r,
            restore(d.Room, inspection=inspection, name=r["name"], **identity(r)),
        )
    for r in ordered("photos"):
        put(
            "photos",
            r,
            restore(
                d.Photo,
                room=state.rooms[r["room_id"]],
                original_filename=r["original_filename"],
                declared_media_type=r["declared_media_type"],
                capture_surface_hint=(
                    d.Surface(r["capture_surface_hint"])
                    if r["capture_surface_hint"]
                    else None
                ),
                **identity(r)
            ),
        )
    prov = {}
    for r in rows["analysis_provenance"]:
        key = (r["analysis_id"], r["kind"])
        if key in prov or r["kind"] not in ("attempt", "result"):
            raise d.InvalidDomainData("invalid provenance records")
        prov[key] = d.AnalysisProvenance(**{n: r[n] for n in provenance_fields})
    for r in ordered("analyses"):
        photo = state.photos[r["photo_id"]]
        if photo.room_id != r["room_id"]:
            raise d.InvalidDomainData("analysis room mismatch")
        status = d.AnalysisStatus(r["status"])
        result = None
        if status is not d.AnalysisStatus.PENDING:
            result = restore(
                d.AnalysisResult,
                status=status,
                provenance=prov.pop((r["id"], "result")),
                outcome=d.AnalysisOutcome(r["outcome"]) if r["outcome"] else None,
                failure_code=(
                    d.FailureCode(r["failure_code"]) if r["failure_code"] else None
                ),
                limitations=tuple(r["limitations"]),
                completed_at=r["completed_at"],
            )
        elif (
            r["completed_at"] is not None
            or r["outcome"] is not None
            or r["failure_code"] is not None
            or r["limitations"]
        ):
            raise d.InvalidDomainData("invalid pending analysis")
        put(
            "analyses",
            r,
            restore(
                d.Analysis,
                photo=photo,
                analyzer_id=r["analyzer_id"],
                analyzer_version=r["analyzer_version"],
                attempt_provenance=prov.pop((r["id"], "attempt")),
                _result=result,
                **identity(r)
            ),
        )
    if prov:
        raise d.InvalidDomainData("orphaned provenance")
    evidence_rows = {
        n: list(rows[n])
        for n in ("finding_original_evidence", "finding_approved_evidence")
    }

    def evidence(name, finding):
        selected = sorted(
            [r for r in evidence_rows[name] if r["finding_id"] == finding["id"]],
            key=lambda r: r["position"],
        )
        if len({r["position"] for r in selected}) != len(selected) or any(
            r["position"] < 0 for r in selected
        ):
            raise d.InvalidDomainData("invalid evidence order")
        for r in selected:
            if (
                r["inspection_id"] != inspection.id
                or r["room_id"] != finding["room_id"]
            ):
                raise d.InvalidDomainData("evidence scope mismatch")
            evidence_rows[name].remove(r)
        return tuple(state.photos[r["photo_id"]] for r in selected)

    reviews = {r["finding_id"]: r for r in rows["finding_reviews"]}
    if len(reviews) != len(rows["finding_reviews"]):
        raise d.InvalidDomainData("duplicate review")
    for r in ordered("findings"):
        analysis = state.analyses[r["source_analysis_id"]]
        if analysis.photo.room_id != r["room_id"]:
            raise d.InvalidDomainData("finding room mismatch")
        proposal = d.FindingProposal(
            d.Category(r["category"]),
            d.Surface(r["surface"]),
            r["location"],
            r["description"],
            d.Certainty(r["certainty"]),
            evidence("finding_original_evidence", r),
        )
        review = None
        v = reviews.pop(r["id"], None)
        if v:
            if v["inspection_id"] != inspection.id or v["room_id"] != r["room_id"]:
                raise d.InvalidDomainData("review scope mismatch")
            action = d.ReviewAction(v["action"])
            approved = None
            if action is not d.ReviewAction.REJECT:
                approved = d.ApprovedContent(
                    d.Category(v["approved_category"]),
                    d.Surface(v["approved_surface"]),
                    v["approved_location"],
                    v["approved_description"],
                    v["reportable"],
                    evidence("finding_approved_evidence", r),
                )
            elif any(
                v[n] is not None
                for n in (
                    "approved_category",
                    "approved_surface",
                    "approved_location",
                    "approved_description",
                    "reportable",
                )
            ):
                raise d.InvalidDomainData("rejected review has approved content")
            review = restore(
                d.FindingReview,
                action=action,
                approved=approved,
                reason=v["reason"],
                reviewed_at=v["reviewed_at"],
            )
        put(
            "findings",
            r,
            restore(
                d.Finding,
                source_analysis=analysis,
                original_proposal=proposal,
                _review=review,
                **identity(r)
            ),
        )
    if reviews or any(evidence_rows.values()):
        raise d.InvalidDomainData("orphaned review or evidence")
    state.validate()
    return state
