# RoomProof backend reference

FastAPI exposes inspection, photo, analysis, review and report operations over
provider-neutral domain/service boundaries. Memory storage and fake analysis are
the defaults. PostgreSQL persistence, durable S3-compatible evidence, explicit real
AI and a controlled production demo gate are implemented.

- [Install, configure and test](../docs/setup.md)
- [Architecture and invariants](../docs/architecture.md)
- [Production/deployment guide](../docs/deployment.md)
- [Current application AI evaluation](../docs/evaluation.md)

## Entry points and code map

| Module | Responsibility |
|---|---|
| `app/main.py:create_app` | Local API composition; no authentication gate |
| `app/production.py:create_app` | Built frontend + `/api`, HTTPS demo/session boundary |
| `app/domain.py`, `app/reconstitution.py` | Domain validation, immutable history, persisted reconstruction |
| `app/services.py`, `app/repository.py` | Workflow orchestration and default in-memory repository |
| `app/persistence/` | SQLAlchemy schema/mapping, PostgreSQL transactions and runtime |
| `app/images.py`, `app/image_storage.py`, `app/photo_content.py` | Preparation, storage contracts and scoped content coordinator |
| `app/storage/` | Immutable S3-compatible implementation and composition |
| `app/inference.py`, `app/openai_analyzer.py`, `app/runtime.py` | Analyzer boundary, structured adapter and explicit mode selection |
| `app/reports.py`, `app/report_pdf.py` | Approved report projection and in-memory PDF |

Use Python 3.13. Full commands and environment variables live in the setup guide.
Local `/docs` exposes the interactive API contract; production disables its outer
OpenAPI UI. The local app must not be exposed publicly as a substitute for the gate.

## HTTP contract

Paths below are relative to the local API root. Browser development requests use
Vite `/api`; production mounts the same API at `/api`.

| Method | Path | Purpose |
|---|---|---|
| POST | `/inspections` | Create property/renter inspection |
| GET | `/inspections` | List inspection summaries |
| GET | `/inspections/{inspection_id}` | Detached inspection workflow snapshot |
| POST | `/inspections/{inspection_id}/rooms` | Add room |
| POST | `/inspections/{inspection_id}/rooms/{room_id}/photos` | Register metadata only |
| PUT | `/inspections/{inspection_id}/photos/{photo_id}/content` | Upload immutable raw image bytes |
| GET | `/inspections/{inspection_id}/photos/{photo_id}/content` | Retrieve prepared PNG evidence |
| POST | `/inspections/{inspection_id}/photos/{photo_id}/analyses` | Explicit analysis attempt |
| POST | `/inspections/{inspection_id}/findings/{finding_id}/review` | Confirm, edit-and-confirm or reject |
| GET | `/inspections/{inspection_id}/report` | Authoritative preview/eligibility |
| GET | `/inspections/{inspection_id}/report.pdf` | Revalidated PDF export |

See `app/schemas.py` and local OpenAPI for exact JSON fields. Creation/mutation
responses return authoritative state. Review requests discriminate `confirm`,
`edit_and_confirm`, and `reject`; confirmation requires an explicit boolean
`reportable`. Editing preserves original AI content and stores approved content
separately. Evidence must remain inspection/room-scoped. Terminal review conflicts
return 409 rather than overwriting a prior decision.

Content upload accepts raw request bytes, not multipart. It validates actual
single-frame JPEG/PNG content, at most 20 MiB and 20 million pixels. Existing readable
content returns 409, even for duplicate uploads; missing bound content can be restored
only with identical original bytes. GET prepares PNG and returns no-store headers.

## Errors and report semantics

- 404: unknown/scoped resource; content-specific `detail.code=content_missing`
  identifies genuinely absent evidence.
- 409: conflicting mutation/content replacement or incomplete PDF export.
- 413: input/storage bound exceeded.
- 422: HTTP/domain validation, invalid image or integrity violation. OpenAPI describes
  both standard HTTP validation and domain-error responses.
- 503: unavailable repository/object storage; not a missing-content assertion.

Analysis execution failures are stored as safe failed-attempt state, distinct from
request validation failures. A failed attempt can be explicitly retried; pending or
successful attempts prevent competing analysis. Raw provider diagnostics are not
persisted in workflow state. No automatic model retries occur.

Report preview remains available while work is incomplete. Export checks every
registered photo's successful analysis, completed reviews, no active analyses and
valid approved evidence. Only confirmed + reportable findings appear. A zero-finding
PDF is permitted after completeness checks but does not certify absence of damage.
Approved human content/evidence is used; report generation never invokes AI or mutates
review state. Missing evidence blocks export until restored.

## Verification and remaining boundaries

Use the network-guarded commands in [setup](../docs/setup.md#testing). PostgreSQL
suites need an explicitly disposable database; mocks cover provider/storage behavior
without real credentials. CI also checks the frozen ML baseline. Tests establish
workflow correctness, not AI accuracy or deployed-cloud availability.

PostgreSQL + S3 shared-instance behavior and local restart recovery are verified;
memory modes remain process-local. One worker is the recommended initial deployment
default. Pending-analysis recovery, PDF aggregate resource limits, CJK font support
and storage reconciliation are deferred. The shared demo gate is not account/tenant
isolation. Actual Render/AWS provisioning is deferred until after Phase 7.
