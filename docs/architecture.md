# Architecture and correctness boundaries

RoomProof organizes observable property conditions; it does not establish cause,
age, responsibility or legal reportability. Software/workflow correctness and
model accuracy are different claims. See [evaluation](evaluation.md) for measured
AI evidence and [setup](setup.md) for runnable modes.

## Browser and application

React/TypeScript uses an `InspectionApi` interface with HTTP and fixture implementations.
HTTP mode registers Photo metadata, uploads binary content, explicitly requests
analysis and submits human reviews. Backend responses drive counts and report
eligibility. Vite proxies `/api` in development; production serves the API and built
frontend on the same HTTPS origin. Fixture mode demonstrates UI only, not actual PDF.

FastAPI schemas serialize domain snapshots; `InspectionService` orchestrates the
repository and analyzer. Expected domain conflicts map to safe HTTP responses.
Frontend/provider secrets never cross this boundary. No analysis is triggered by
upload, evidence retrieval or report generation.

## Domain and persistence

An inspection owns rooms, photos, analysis attempts and findings. Photo is metadata,
not a filesystem path, object key or byte buffer. Canonical ownership relationships,
UUIDs, timestamps and collection ordering survive PostgreSQL reconstruction without
replaying user actions. ORM objects remain inside the persistence boundary.

`InMemoryInspectionRepository` is the default. `PostgreSQLInspectionRepository`
uses explicit transactions and inspection-row locking for mutations, reconstructs
and validates the aggregate, then persists allowed changes atomically. Original AI
content, historical attempts/provenance and terminal reviews cannot be overwritten
by callbacks. Reads return detached snapshots. Alembic migrations are explicit,
not worker startup operations; runtime fails closed on invalid schema/configuration.

Analysis reserves state before calling the provider; inference happens outside DB
transactions. Completion and findings persist atomically afterward. Duplicate active
or successful analyses conflict; a failed attempt permits a later explicit retry.
Interrupted pending analyses remain blocked; automatic recovery is deferred.

## Evidence storage and preparation

Consumers read through `ImageSource.read(photo_id)`. Provider-neutral immutable
storage contracts keep application code independent of buckets, keys and SDK types.
The photo-content coordinator resolves PostgreSQL bindings and verifies original-byte
identity. Validation precedes identity binding; the identity commits before object
insertion, with no DB transaction held across object I/O. A failed insertion can be
restored only with identical bytes, never substituted content.

Memory storage is process-local. S3-compatible storage persists original bytes under
scoped opaque inspection/photo keys, using conditional writes to prevent replacement.
No public URLs or binary data are stored in domain models. S3 mode requires PostgreSQL.
The backend retrieves bytes and serves prepared evidence; browsers do not access
objects directly. Missing content differs from temporary storage failure. Only a
verified missing response offers re-upload; other failures offer retry-loading.

Image preparation validates JPEG/PNG, byte/pixel/frame limits and decoding, applies
orientation, flattens transparency, strips metadata and bounds the longest side.
Prepared RGB PNG bytes and original/prepared hashes support analysis provenance.
The same verified source supplies analysis and approved report evidence.

## AI proposal and human authority

`PhotoAnalyzer` returns provider-neutral observations plus provenance. The fake
analyzer returns a deterministic synthetic scratch without inspecting pixels.
The explicitly configured OpenAI adapter uses Responses/Pydantic Structured Outputs,
finite timeout and zero retries. It records requested/returned model, prompt/schema
versions and hashes, preparation version and image identities. Its outcomes distinguish
findings, no visible findings and uncertainty; safe execution/contract failures are
separate from a successful empty or uncertain result.

Every finding begins `pending_review`, regardless of model certainty:

- Confirm: preserve the proposal as approved content with explicit human reportability.
- Edit and confirm: preserve a separate human-approved content/evidence snapshot.
- Reject: record rejection without approved reportable content.

Reviews are terminal. Original proposal/evidence remains immutable, and approved
evidence must belong to the same inspection/room. Only confirmed, reportable findings
are included in reports; the AI supplies no reportability verdict.

## Reports and PDFs

Backend report projection is authoritative. Preview may show incomplete work;
PDF export independently rechecks that every photo has a successful analysis,
there are no pending analyses/findings, and approved evidence exists and is valid.
Historical failed attempts remain disclosed after a successful retry.

ReportLab builds the PDF in memory from human-approved content and approved evidence,
with bounded thumbnails, pagination and safe filenames. Generation invokes no AI
and changes no review state. Zero-finding reports require completeness and cannot
claim the property is damage-free. No server-side PDF persistence is added. Current
font coverage and aggregate PDF resource limits remain limitations.

## Production composition and demo access

`backend.app.production:create_app` serves `frontend/dist`, mounts the API at `/api`,
and forwards lifespan ownership to close DB/storage/AI clients. SPA fallback applies
to known navigation routes, not arbitrary missing assets or API paths.

A controlled shared-password gate protects UI, API, evidence and PDFs. Stateless
signed sessions use a host-only `__Host-` cookie with Secure, HttpOnly and SameSite=Strict.
Exact HTTPS Origin is required for mutations, including unlock/logout; missing/null/
foreign origins are rejected. Referrer-Policy is same-origin. Logout clears the
cookie; rotating either secret invalidates sessions. `/healthz` is intentionally
public process liveness only, not storage readiness.

This is not user accounts or tenant isolation: admitted users share inspection access.
There is no login rate limiter or per-session revocation; use strong random secrets
and non-sensitive demo data. Local HTTPS/browser acceptance passed. Actual cloud
provisioning and public acceptance remain deferred until after Phase 7.

## Shared-state correctness and limits

Offline tests compose independent engines, repositories, services and S3 clients over
shared PostgreSQL/fake object storage. They cover competing uploads, immutable
identity, restoration, analysis/review contention, evidence/PDF visibility and independent
shutdown. Production-wrapper tests also verify shared signed sessions. Local Versity
HTTP acceptance verified conditional writes and restart persistence, not real AWS.

PostgreSQL + S3 has no correctness-based one-worker restriction under compatible
shared configuration; one worker remains the initial deployment default. Memory-backed
configurations require one worker. These checks do not establish HA, scaling,
capacity, automatic crash recovery or indefinite retention. Pending-analysis recovery,
PDF resource limits, CJK fonts and object reconciliation remain deferred.
