# Backend domain foundation

Python 3.11+. Domain, repository, and services use the standard library;
the HTTP layer uses FastAPI/Pydantic. From the repository root, create a
separate backend environment (keep the existing ML environment unchanged):

```sh
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements-dev.txt
PYTHONDONTWRITEBYTECODE=1 backend/.venv/bin/python -m unittest discover -s backend/tests -v
backend/.venv/bin/python -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000
```

Visit `http://127.0.0.1:8000/docs` for the local interactive contract. HTTP tests
use TestClient in process; no server, network requests, image files, or API key
are needed. HTTPX is included for TestClient; unittest remains the test runner.

`app/domain.py` defines inspections with embedded property details and renter
names, rooms, registered photo metadata, analyses, and findings. Parent object
references enforce ownership; ID properties expose these relationships. The repository groups rooms, photos, analyses, and findings in an
`InspectionState` aggregate.
The domain does not import `ml/`.

AI proposes; the renter confirms. Every finding starts `pending_review`, even
with clear AI certainty. `confirm(reportable=...)` copies the original proposal;
`edit_and_confirm(ApprovedContent(...))` records human replacement content;
`reject(reason)` records rejection without approved content. The latter two
confirmation actions both lead to `confirmed`; editing is an action, not a state.
A completed review cannot be repeated. Only confirmed findings with approved
`reportable=True` are eligible for eventual report inclusion. Eligibility does
not prove image availability; the report export separately checks approved evidence.

Original proposals, evidence references, and approved review snapshots are frozen.
Dataclasses prevent normal attribute assignment; the two controlled terminal
transitions internally replace a private result/review exactly once. This is
practical immutability, not protection against deliberate Python reflection.
Services use atomic repository updates for transitions across concurrent
requests. There is no human authorization yet; renter names are not authentication.

Photo metadata accepts a basename and declared image media type, not bytes, paths,
or URLs. It does not verify an upload or media contents. Capture surface hints
are optional and do not constrain AI classification. Original `FindingProposal.evidence_photos` must include the analyzed photo.
`ApprovedContent.evidence_photos` records the human-approved selection and may
instead contain other photos. Both selections must be nonempty, unique, and
belong to the finding's room and inspection. Confirm-original copies original
evidence. Edit-and-confirm requires a complete `ApprovedContent`, including an
explicit nonempty evidence selection at the domain level; pass `finding.original_proposal.evidence_photos`
when retaining it. The domain snapshot has no nullable evidence selection.
Original evidence and analysis provenance remain unchanged after review. Neither
selection implies durable or tamper-proof storage.

Evidence and limitations accept lists or tuples, copy them into tuples, and
reject invalid containers/members with `InvalidDomainData`. Once reviewed, public
review methods check state before validating a new payload and raise
`TransitionConflict` for subsequent attempts.

An analysis completes with `findings_present`, `no_visible_findings`, or
`uncertain`, or fails with a safe enumerated code. Only successful analyses whose
outcome permits findings can be their source. Services assemble the
analysis and findings atomically through the injected analyzer. `FakePhotoAnalyzer`
remains the default; `OpenAIPhotoAnalyzer` requires explicit injection. Raw provider errors
must not be stored as failure information.

`InvalidDomainData` identifies invalid values/relationships (future HTTP 422);
`TransitionConflict` identifies repeated terminal operations (future HTTP 409).
Backend surface/category vocabulary is intentionally independent of ML.


## Local workflow

`repository.py` defines the small `InspectionRepository` protocol and its
`InMemoryInspectionRepository` implementation. Storage belongs to each instance.
Create, read, update input, committed state, and returned results are isolated by
deep copies. A single lock protects each repository. An update callback works on
a private aggregate; validation or callback failure discards the entire update.
Callbacks are trusted internal service code, must be short, and must not call
back into the repository. They are not an external mutation API.

`services.py` supports `create_inspection`, `add_room`, `register_photo`,
`analyze_photo`, `confirm_finding`, `edit_and_confirm_finding`, `reject_finding`,
`get_inspection`, and `list_inspections`. Operations return detached `InspectionState` snapshots.
Resources are looked up within the requested inspection; unknown or foreign IDs
raise `NotFound`. Malformed IDs/content raise `InvalidDomainData`. UUID possession
is not authorization. Approved evidence IDs resolve to registered photos, and
the service offers a convenience distinct from the domain constructor:
omitted evidence IDs or explicit `None` retain original proposal evidence;
an empty list is invalid; supplied IDs resolve to registered same-room photos.
The service always constructs a domain snapshot with explicit nonempty evidence.

`inference.py` defines `PhotoAnalyzer`, `AnalyzerExecution`, `AnalysisOutput`, and
`ProposedFinding`. `analyze(photo)` returns one execution containing output and
immutable provider-neutral provenance.
The boundary has no review status, approved content, or reportability fields.
`FakePhotoAnalyzer` wraps its explicitly configured output with fake provenance or raises an
`AnalyzerFailure` with a safe code. It is not AI, never reads image bytes, and
never branches on filenames. Configure one/multiple proposals, no visible
findings, uncertainty, or a failure code directly.

Analysis reserves a pending record atomically, releases the repository lock for
the analyzer call, then atomically completes the analysis and creates pending
findings. Pending/successful analyses block duplicates with `TransitionConflict`.
Failures create no partial findings and permit another attempt; previous failed
records remain. Failed calls return a snapshot with a failed analysis, rather
than exposing provider exceptions. Invalid output uses `invalid_response`, including wrong return types and
`AnalyzerContractError` raised during output construction. `AnalysisOutput`
validation raises that small contract-specific error; analyzer adapters must
translate their own output parsing/shape errors into it. Unexpected execution or
provider exceptions remain `unavailable`; explicit `AnalyzerFailure` safe codes
are preserved. No exception text or invalid output object is exposed in state. Only explicit review methods
can approve findings. Review checks and writes happen within one locked update.

A small offline example, from the repository root:

```python
from backend.app.domain import AnalysisOutcome, PropertyDetails
from backend.app.inference import AnalysisOutput, FakePhotoAnalyzer
from backend.app.repository import InMemoryInspectionRepository
from backend.app.services import InspectionService

service = InspectionService(
    InMemoryInspectionRepository(),
    FakePhotoAnalyzer(AnalysisOutput(AnalysisOutcome.NO_VISIBLE_FINDINGS)),
)
state = service.create_inspection(PropertyDetails("Example address"), "Example renter")
inspection_id = state.inspection.id
state = service.add_room(inspection_id, "Living room")
room_id = next(iter(state.rooms))
state = service.register_photo(inspection_id, room_id, "example.jpg", "image/jpeg")
photo_id = next(iter(state.photos))
state = service.analyze_photo(inspection_id, photo_id)
```

This repository is development/testing only: process-local, non-durable, no
persistence across restart, and unsuitable for multiple production workers.
There is no production image upload/storage, authentication, or deployment. The manual smoke harness can read one local image and
explicitly compose the real adapter; the default app requires no API key. A process interruption can leave a pending
analysis in a surviving repository instance; recovery/timeouts are not implemented.


## HTTP workflow

`main.create_app(analyzer=...)` creates a fresh in-memory repository and service
for each application. Tests inject deterministic scenarios through the factory;
there is no scenario-selection HTTP field. The default fake always proposes one
synthetic clear wall scratch and explicitly reports that no image was inspected.
Restarting the app loses all state. This is a local workflow milestone, not a
production-ready inspection system.

| Method | Path | Success response |
| --- | --- | --- |
| POST | `/inspections` | 201, inspection state |
| GET | `/inspections` | 200, inspection summaries |
| GET | `/inspections/{inspection_id}` | 200, inspection state |
| POST | `/inspections/{inspection_id}/rooms` | 201, updated inspection state |
| POST | `/inspections/{inspection_id}/rooms/{room_id}/photos` | 201, updated inspection state |
| POST | `/inspections/{inspection_id}/photos/{photo_id}/analyses` | 200, updated inspection state, including handled failure |
| POST | `/inspections/{inspection_id}/findings/{finding_id}/review` | 200, updated inspection state |

Request schemas forbid unknown fields and client-supplied IDs/timestamps.
Review requests are discriminated by `action`:

- `confirm`: requires a JSON boolean `reportable`; copies original content/evidence.
- `edit_and_confirm`: requires category, surface, location, description, and a JSON
  boolean `reportable`. Optional `evidence_photo_ids` follow the service rules above.
- `reject`: accepts only the action and an optional reason; no approved content.

Clients cannot directly submit a finding state, review record, or report
eligibility. Routes only translate inputs and call services. `schemas.py` maps
explicit fields to responses; parent references become UUIDs, never recursive
Python objects. Findings expose `original_proposal`, separate `review.approved`,
source analysis ID, state, and eligibility. Analyses expose provenance, status,
outcome, completion time, limitations, and safe failure code. UUIDs and UTC times
serialize as strings. Photos remain registered metadata, not verified uploads.

Application/domain errors have the stable shape:

```json
{"error": {"code": "not_found", "message": "Resource not found in the requested inspection."}}
```

`NotFound` maps to 404/`not_found`; `TransitionConflict` to
409/`transition_conflict`; `InvalidDomainData` to 422/`invalid_domain_input`.
Messages are fixed and do not expose exception text. Unknown and foreign resource
IDs share the same scoped 404. A registered photo in the wrong room, duplicate
evidence, and empty evidence map to domain 422. These checks are resource scoping,
not authentication.

FastAPI request validation keeps its normal 422 `detail` response. It runs before
services, so malformed review requests can return schema 422 even for already
reviewed findings; valid repeated actions return 409. Handled analyzer failures
remain failed analysis state with HTTP 200, rather than becoming server errors.


OpenAPI documents both HTTP 422 shapes on domain-validating operations using
an `anyOf` union of `HTTPValidationError` and `ErrorResponse`. The validation
models are documentation-only; FastAPI's built-in handler remains unchanged.

Known P2 item for final Phase 2 review: Starlette 1.7.0 TestClient emits
`StarletteDeprecationWarning` when falling back to HTTPX 0.28.1. Installed
requirements are compatible and tests pass; the warning is not suppressed.
Dependency cleanup is deferred and does not change runtime correctness.

## Phase 3 Step 1: transient image preparation

`images.py` adds a provider-neutral `ImageSource.read(photo_id) -> bytes` boundary.
`InMemoryImageSource.bind(photo_id, content)` binds bytes once to a UUID, with a
lock and defensive copying of bytearrays. Missing and duplicate bindings fail;
instances share no state. This is development infrastructure, not an upload API.
The source never interprets filenames or paths and does not verify domain ownership;
the existing service remains responsible for scoped photo lookup. A future storage
source can implement the same read contract.

`prepare_image` detects actual JPEG/PNG content, verifies integrity and fully
decodes pixels, applies EXIF orientation, composites transparency onto white, and
encodes a fresh RGB PNG without EXIF, ICC, or text metadata. Grayscale is converted
to RGB. Animated/multipage images and other formats (including HEIC/HEIF) are
unsupported even though the domain permits their metadata declarations.

The versioned `rgb-png-v1` policy limits input to 20 MiB and decoded images to
20 million pixels, accommodating ordinary apartment photos while bounding per-call
memory use. Images above a 4096-pixel longest side are reduced with aspect-preserving
Lanczos resizing; smaller images are not resized. This preserves substantial detail
without forwarding arbitrarily large images. Fresh PNG avoids another lossy JPEG
encode; prepared output is capped at 32 MiB during encoding. These limits are local
preparation policy, not provider limits. Resizing can still reduce subtle detail.
Pillow's bomb protections remain enabled; the explicit pixel cap is stricter than
its default threshold. Existing Pillow warnings are not globally suppressed.

`PreparedImage` is a transient frozen value holding immutable encoded bytes
(excluded from repr), output media type/dimensions, original and prepared SHA-256,
and policy version. Hashes describe content, not guaranteed model repeatability;
PNG byte reproducibility is scoped to the same policy and encoder environment.
Do not log or serialize image bytes; repr exclusion is not a general redaction tool.
Image-layer errors distinguish missing bindings, duplicate bindings, invalid
images, unsupported formats, and resource limits using fixed safe messages.

Step 1 alone added no bytes or hashes to `Photo` or `InspectionState`; Step 3 later
added analysis provenance hashes, never image bytes. No service/analyzer wiring,
image upload, filesystem loading, S3, or real AI calls are implemented in this step.
The development source retains all bound bytes until its instance is released;
it has no total-storage quota and is not production storage. Synthetic in-memory
tests run with the existing backend test command above.

## Phase 3 Step 2: explicitly injected OpenAI adapter

`openai_analyzer.py` implements `OpenAIPhotoAnalyzer` with an injected image source,
SDK client, and frozen `AnalyzerConfig` requiring an explicit model identifier.
It creates no client, reads no environment or `.env`, and makes no request at import.
Client creation, credential handling, and lifecycle belong to explicit composition,
now provided by the manual Step 4 harness. The normal `create_app()` still uses `FakePhotoAnalyzer`.
The controlled real-provider integration result is recorded under Step 4 below.

`analyze(photo)` uses only `photo.id` to resolve bytes, calls Step 1 preparation,
and sends the prepared PNG plus the versioned instructions using Responses
`parse(text_format=ProviderResult, store=False)`. No filename, path, renter,
address, inspection graph, or evidence IDs are sent. The injected client's options
are copied with a finite timeout (90 seconds by default) and `max_retries=0`.
There is at most one SDK request invocation per analysis, and none for invalid
image input. Composition must not inject a custom transport that independently
retries requests. The caller owns the client's shared transport lifetime.

The adapter's Pydantic schema uses all five surfaces and eight categories, keeping
`chip` distinct from `chipped_paint`. `findings_present` requires at least one clear
observation; `uncertain` permits only possible observations or none;
`no_visible_findings` requires none. Empty observation text/limitations, unknown
vocabulary, and extra approval/reportability fields are rejected. Structured
responses are translated into the existing `AnalysisOutput`/`ProposedFinding`
values; the provider schema never enters the domain. AI supplies observations,
never approval or reportability, and the service still attaches source evidence.

Image-layer failures map to `unreadable_image`. Provider failures (including
credentials, timeout, rate limit, and unexpected SDK exceptions) map to
`unavailable`. Refusal, incomplete/missing structured output, SDK response
validation errors, and schema/semantic violations raise `AnalyzerContractError`
for existing `invalid_response` handling. Messages are fixed; provider diagnostics
are not returned. No fallback model or automatic model retry is selected.

`analyze(photo)` is the only execution method and returns the provider-neutral
`AnalyzerExecution(output, provenance)` from `inference.py`. The former separate
metadata execution method has been removed. Output and provenance describe the
same invocation; there is no mutable last-result state.

## Phase 3 Step 3: application integration and provenance

`AnalysisProvenance` is a frozen domain value containing analyzer identity/version,
optional requested/reported model, prompt/schema versions and SHA-256, preparation
version, and original/prepared image hashes. SHA-256 values use lowercase hex;
prompt/schema versions require their hashes, and image hashes occur together with
a preparation version. No image bytes, prompts, raw responses, secrets, SDK objects,
or exception details belong in this value. The schema hash identifies canonical
Pydantic schema, not necessarily the SDK-transformed wire schema.

The service captures one analyzer reference and its `configured_provenance` before
reserving an `Analysis`. Reservation stores immutable `attempt_provenance`. Inference
runs outside the repository lock exactly once. Completion validates the execution
and stores `AnalysisResult.provenance`, outcome, and all pending-review findings in
one repository update. Invalid output or provenance rolls back the whole completion.
Analyzer identity and all populated configured fields must agree with final provenance.
For direct domain callers, omitted attempt provenance defaults to identity-only;
the application always supplies its configured snapshot explicitly.

Safe failures retain available provenance and no findings. Image preparation failures
retain configuration; successful preparation adds both image hashes. Invalid or
contradictory failure provenance is discarded in favor of the reservation snapshot,
without changing the safe failure classification. Unexpected exceptions also use
that snapshot. A configured preparation version does not prove preparation completed,
and an unavailable failure does not prove the remote provider received a request.
Retries remain explicit new application attempts. Terminal results remain one-shot.

The default fake returns deterministic identity-only provenance with no invented
model, prompt, or image information. The real adapter remains injected through
`create_app(analyzer=...)`; no real client or key is created/loaded by default.
Tests register Photo metadata through HTTP, bind generated PNG bytes internally to
the returned UUID using the same `InMemoryImageSource`, and analyze through the
existing endpoint. Photo remains metadata-only; Phase 4 adds scoped transient content endpoints.

HTTP analyses expose `provenance: null` while pending. Terminal responses select only
`requested_model`, `provider_model`, `prompt_version`, `schema_version`, and
`preparation_version`. Existing analyzer identity fields remain. All hashes stay
internal. Human review, reportability, original evidence, approved evidence, and
source-analysis links are unchanged. In-memory provenance is not durable storage.

`AnalyzerConfig.max_prepared_image_bytes` accepts a positive integer or `None`.
`None` disables the provider-specific bound for this offline stage; Step 1's generic
32 MiB output limit still applies. The adapter checks a supplied bound after image
preparation and before base64 allocation or provider invocation. Rejection returns
`unreadable_image` with preparation provenance. Base64 adds roughly one third to the
image size, before JSON/prompt/schema overhead. Step 4 composition explicitly supplies the approved 20971520-byte prepared-image
bound; this is smoke configuration, not a general claim about all provider limits. Step 1 policy is unchanged.

The permanent SDK compatibility regression uses OpenAI 3.8.0 with HTTPX2
`MockTransport`, a synthetic placeholder credential, and blocked socket connections.
It covers structured parsing/request construction and one transport attempt for a
retryable failure despite retries on the caller's client. Other tests use injected
stubs and memory-only synthetic images; these tests make no real provider calls.

Normal tests use generated in-memory images and injected clients. They need no
API key, private images, or network. OpenAI 3.8.0 adds HTTPX2 transitively; with it
installed, Starlette 1.7.0 selects HTTPX2 and no longer emits the previously noted
HTTPX fallback warning. The existing direct dependency pins remain unchanged.

## Phase 3 Step 4: controlled integration smoke

`backend/scripts/smoke_openai_analysis.py` uses `InspectionService` directly with
`InMemoryInspectionRepository`, `InMemoryImageSource`, and an explicitly injected
`OpenAIPhotoAnalyzer`. It creates synthetic property/renter/room metadata,
registers one photo, and binds one local JPEG/PNG to its UUID. Only prepared pixels
are sent; the local path and filename are not sent. No results are persisted.

One controlled real-provider smoke succeeded: one request, zero retries, a
`succeeded` analysis with `findings_present`, structured execution provenance, and
one `pending_review` finding with report eligibility false. Requested and returned
model were `gpt-4.1-mini-2025-04-14`; prompt/schema version was
`roomproof-observations-v1` and preparation version was `rgb-png-v1`. No private
smoke artifact was written. This verifies integration, **not model accuracy or
quality**. Human review remains required; AI makes no reportability decision.

Phase 3 real AI integration is implemented. The fake remains the default; there
is still no production image upload/storage, durable persistence, or deployment.
The command below is for any future separately authorized run, from the repository root:

```sh
backend/.venv/bin/python -m backend.scripts.smoke_openai_analysis '<local-image-path>'
```

Supply `OPENAI_API_KEY` through the process environment using your existing secure
local workflow; do not put a key in command arguments, shell history, or Git.
The harness does not load `.env` automatically and does not add a second secret
file. Missing/blank keys fail before client construction. Default `create_app()`
continues to use `FakePhotoAnalyzer`, requires no key, and never runs this script.
Importing the script does not execute it. Automated tests use synthetic inputs
and mocked clients, never the live smoke.

Fixed approved smoke settings are model `gpt-4.1-mini-2025-04-14`, prepared-image
bound `20971520` bytes (20 MiB), existing `detail="high"`, 90-second adapter timeout,
and `max_retries=0`. No output-token cap was added. There is one service analysis
attempt and at most one Responses invocation; invalid images make no provider
request. There is no retry loop, fallback, or second verification call. A timeout
cannot establish whether the provider received the request. Failures stop with a
nonzero exit; do not automatically rerun. The explicit OpenAI endpoint prevents
an environment base-URL override from redirecting this smoke.

Output is an allowlisted JSON summary of analysis status/outcome/safe failure code,
finding count and observation fields, review state/report eligibility, analyzer
identity, models, and prompt/schema/preparation versions. It excludes paths,
filenames, credentials, raw requests/responses, image bytes, hashes, and property
metadata. SDK logging is disabled during execution to avoid diagnostic leakage.
Keep terminal observations private. Use only a manually approved, non-sensitive
image already in ignored local storage; never copy it into tracked fixtures.

Exit 0 means the integration completed, including valid zero-finding or uncertain
outcomes. It does not establish model accuracy. Findings remain pending review,
with no AI approval or reportability decision. Exit 1 means analysis/setup could
not complete; exit 2 means missing configuration or invalid local input. No durable
persistence or production deployment is introduced.

## Phase 4 Step 2: transient browser photo content

The original seven JSON operations remain compatible. Two scoped content routes
now bind browser bytes without changing Photo domain metadata:

- `PUT /inspections/{inspection_id}/photos/{photo_id}/content`: raw JPEG/PNG
  request body; success 204. Verify ownership, bound streaming input to 20 MiB,
  validate with `prepare_image`, then bind original bytes once. Invalid input
  returns safe 422; input/storage limits 413; replacement 409; wrong scope 404.
  Invalid uploads leave the registered UUID available for a corrected upload.
- `GET` at the same path: sanitized `image/png`, `Cache-Control: no-store`, and
  `X-Content-Type-Options: nosniff`. Missing content returns safe 404. Original
  EXIF and other metadata are never served. Error bodies use safe `detail`
  code/message objects, alongside the existing JSON API error formats.

`InMemoryImageSource` enforces a 100 MiB aggregate encoded-byte bound per app
instance under its binding lock, in addition to existing per-image limits.
Transient preparation/request buffers also consume memory; this is not a total
process-memory quota or production storage. Nothing writes images to disk.
`create_app(image_source=...)` can inject a smaller-capacity source for testing.
An analyzer exposing `image_source` shares that exact source automatically;
supplying a different upload source is rejected. Future storage can replace
read/bind behavior without putting storage details into the Photo domain.

The default factory still uses the offline fake and needs no key. Explicit real
adapter injection remains available as in Phase 3; the explicit local runtime
configuration below now composes it for the HTTP workflow. Content upload does
not invoke analysis. Browser analysis buttons require loaded content; legacy
metadata-only fake API callers remain compatible.

Run locally with one process (avoid reload when retaining in-memory inspections):

```sh
backend/.venv/bin/python -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000
```

Run Vite separately as documented in `frontend/README.md`. These local servers
have no authentication and must not be publicly exposed. Server restart loses
all state and image bytes; no durable persistence, S3, or deployment exists.

## Phase 4 Step 3: explicit local analyzer mode

`runtime.py` composes the existing adapter into the same service and HTTP routes.
Missing `ROOMPROOF_ANALYZER` or `ROOMPROOF_ANALYZER=fake` uses the deterministic
fake without a key or OpenAI client. `ROOMPROOF_ANALYZER=openai` requires both
nonblank `OPENAI_API_KEY` and `ROOMPROOF_OPENAI_MODEL`; unknown modes or missing
configuration fail startup with fixed safe messages, never a silent fallback.
Explicit `create_app(analyzer=...)` injection bypasses environment selection.

For a **future authorized manual real-AI run**, provide the key through a secure
backend process environment (never a command argument, frontend `VITE_` variable,
or Git). This factory does not load `.env`. From the repository root:

```sh
ROOMPROOF_ANALYZER=openai ROOMPROOF_OPENAI_MODEL=gpt-6-luna \
  backend/.venv/bin/python -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000
```

Run `npm run dev` from `frontend/` separately. Stop the existing fake server before
switching; switching/restarting loses all in-memory inspections and images. Use
one worker, loopback only, without reload for a controlled session. To explicitly
return to offline mode, use `ROOMPROOF_ANALYZER=fake` with the same backend command.
Normal `uvicorn app.main:create_app --factory --reload` from `backend/` remains
fake/key-free when analyzer configuration is absent.

The upload bridge and OpenAI adapter share exactly one `InMemoryImageSource`.
Upload alone does not invoke AI. Clicking Analyze in real mode sends prepared
image pixels to OpenAI and consumes API credits. Photo stays metadata-only.
The selected model is explicit/configurable; initial development configuration is
`gpt-6-luna`. The runtime fixes a 90-second timeout, `max_retries=0`, official OpenAI
endpoint, and 20971520-byte (20 MiB) prepared-image bound. Existing `detail="high"`,
structured output, preparation protections, and no output-token override remain.
There is no automatic retry/fallback; failures use existing safe analysis states.
Provider/transport diagnostic logging is disabled to avoid payload leakage;
application/server logging remains available. The app closes its owned SDK client
on shutdown; explicitly injected clients remain caller-owned.

Real findings start pending review. Only human confirmation with explicit
reportability can make a finding eligible; AI never decides reportability.
Original proposals/evidence remain separate from approved content. Safe provenance
passes through HTTP, while hashes stay internal. The UI uses returned analyzer
identity for fake labels, never frontend provider configuration or credentials.

Runtime integration tests use synthetic JPEG/PNG, synthetic credentials, the
pinned SDK with MockTransport, and blocked DNS/sockets. One controlled Step 3
UI-driven live test passed with `gpt-6-luna`: upload, one analysis POST (200),
structured output, pending review, and human Edit & Confirm. The user corrected
the approved category from scratch to hole and selected reportability; the
original AI proposal and source evidence remained intact. No visible automatic
retry, traceback, or credential exposure was observed. This verifies live access
and integration, not accuracy. The earlier Phase 3 smoke is also not a benchmark. Storage remains transient; no authentication, durable persistence,
production storage, or deployment is provided.

## Phase 4 Step 4: reviewed reports (complete)

Hands-on review, final focused review, and final Phase 4 integration review passed.
Phase 4 is the complete local product; Phase 5 is next and is not implemented.

`reports.py` projects one validated repository snapshot into an allowlisted read
model. Only confirmed findings with approved `reportable=True` appear, grouped by
room, using approved text and approved evidence IDs. Preview/export never mutate
inspection or review state and never invoke an analyzer. Domains remain metadata-only.

- `GET /inspections/{id}/report`: backend-authoritative JSON preview, no-store.
  Includes room/finding counts, pending reviews/analyses, unanalysed photos and
  failed attempts. Pending findings are excluded but prominently counted.
- `GET /inspections/{id}/report.pdf`: memory-only deterministic ReportLab PDF,
  `application/pdf`, fixed attachment filename `roomproof-inspection.pdf`, no-store.
  Any registered photo without successful analysis, pending review, or active
  analysis blocks with 409. Missing/invalid approved evidence
  also blocks with safe 409. Both endpoints return 404 for unknown inspections.
  No arbitrary path or URL input is accepted. Images resolve by validated UUID
  from ImageSource and pass existing preparation before embedding.

Zero findings is valid, explicitly stated without claiming the property is
undamaged. Unanalysed photos and failed attempts remain disclosed. `export_ready` is computed
from photos lacking successful analysis, pending reviews/analyses, and unavailable
approved evidence; both PDF generation and the UI use this backend decision.
A failed attempt blocks until that photo has a successful retry; historical failures
remain disclosed but do not block after success. Every registered photo is required,
including replacement-evidence photos and metadata awaiting upload.
`review_complete` alone is not export eligibility. PDF export rechecks the current snapshot even
if the preview is stale. All approved evidence is required, including replacements;
original AI evidence is never substituted. The download is a snapshot, not a finalization lock.

ReportLab 4.4.9 is the runtime dependency; pypdf 6.10.0 is test-only in
`requirements-dev.txt` for text/image verification. The bundled Vera font is used
without system-font dependencies. Unsupported characters (including CJK) explicitly
block PDF export with 422 rather than silently disappearing; preview preserves text.
No server PDF files or report persistence are created. Existing transient storage
limits and restart data loss still apply. Do not expose the unauthenticated app publicly.

Phase 4 finishes the local product; Phase 5 adds durable infrastructure and hardening
(see root roadmap). Deferred P2s: post-client/pre-lifespan construction cleanup,
existing photo-card missing/connection error ambiguity, and a dedicated aggregate
memory race test. Phase 5 also retains PDF aggregate resource/concurrency limits
and PDF font/CJK coverage (unsupported text currently returns 422) as deferred P2s.
Report evidence errors use neutral wording and export checks bytes
server-side, so the existing photo-card ambiguity cannot silently omit report evidence.

## Phase 5.1 Step 1 — persistence foundation

The runtime still uses `InMemoryInspectionRepository`. SQLAlchemy records,
validated domain reconstruction, and an explicit initial Alembic migration are
available for the later PostgreSQL repository; no runtime database switching is
implemented. Install the existing backend requirements as usual; they now pin
SQLAlchemy 2.0.48, Alembic 1.18.4, and Psycopg 3.3.3 (binary distribution).

From the repository root:

```sh
backend/.venv/bin/python -m unittest backend.tests.test_persistence -v
backend/.venv/bin/python -m alembic -c backend/alembic.ini upgrade head --sql
```

Offline tests require no database. To run the three PostgreSQL migration/constraint
tests, explicitly set `ROOMPROOF_TEST_DATABASE_URL` to a **disposable UTF-8
PostgreSQL database**, then run the same test command. Each test creates and drops
its own randomly named schema. Tests never read `.env` or use an AI provider.
Use a local database role authorized to create schemas; do not use production data.

For an intentional migration, set `ROOMPROOF_DATABASE_URL` in the process
environment to a `postgresql+psycopg://...` connection URL and run:

```sh
backend/.venv/bin/python -m alembic -c backend/alembic.ini upgrade head
```

Do not commit connection credentials. Migrations are never invoked by app startup.
The initial migration is self-contained; it does not import live model definitions.

Mapping restores canonical domain references, original IDs/timestamps, explicit
collection/evidence order, separate configured/result provenance, and separate
original/approved content. The row mapper handles one inspection snapshot and
returns eager domain objects. A future repository must allocate inspection ordering
and preserve existing child ordinals; it must persist only allowed transitions,
not use these round-trip helpers as a destructive aggregate replacement strategy.
Cross-row rules (nonempty evidence, source-photo membership, terminal provenance,
and immutable originals) remain domain/repository responsibilities in addition to
SQL ownership, shape, ordering, and nonfailed-analysis uniqueness constraints.

`photo_content_bindings` records only original-byte SHA-256, size, verified type,
and binding time. Prepared hashes remain per-analysis provenance because image
preparation can change across versions. Binding metadata is separate from the
domain snapshot mapper; no bytes, storage URLs, paths, or availability flags are
stored. Upload coordination/identical-byte restoration belongs to Step 3, and
persistent image storage to Step 4B (below). There is no existing durable user-data
migration. Current upload/report behavior is unchanged.

## Phase 5.1 Step 2 — PostgreSQL repository (explicit use only)

`PostgreSQLInspectionRepository(engine)` implements the existing inspection
repository contract using a caller-owned synchronous SQLAlchemy PostgreSQL engine.
The caller applies migrations first and disposes the engine when finished. The
repository owns/closes each operation's connection and transaction; it never owns
or shuts down the engine. `create_app` still constructs the in-memory repository.
No environment-based repository selection or database startup hook is added.

Updates take `FOR UPDATE` on the inspection before reading its graph. Validated
inserts and pending-to-terminal analysis updates commit together; existing original
proposals/evidence, terminal results/provenance, and reviews cannot be overwritten
or deleted. New findings require the same transaction's successful completion;
new findings cannot also receive a review in that operation. Existing collection
ordinals remain stable, including gaps. Inspection creation alone uses a fixed
transaction-scoped PostgreSQL advisory lock to allocate global listing order.

Reads use short read-only repeatable-read transactions. Returned objects are eager,
detached snapshots of that operation, not a subsequent reread. Services release
reservation transactions before invoking an analyzer; report/image work receives
snapshots after connections have closed. No transaction or model call is retried.
Expected integrity conflicts become existing safe domain errors; unexpected
SQLAlchemy failures become `RepositoryUnavailable` without raw database details.
Runtime HTTP handling for that infrastructure error belongs to Step 3.

Persisted pending attempts remain blocking after interruption. There is no automatic
stale-attempt takeover, fallback to memory, or provider retry. Explicit maintenance
recovery is still required before retrying an interrupted attempt. Content bindings
are left untouched by aggregate writes; upload restoration remains Step 3 work.

With `ROOMPROOF_TEST_DATABASE_URL` set to the disposable UTF-8 PostgreSQL database:

```sh
backend/.venv/bin/python -m unittest backend.tests.test_postgresql_repository -v
```

The suite runs the existing repository/service contracts against PostgreSQL and
adds independent-connection concurrency, atomicity, ordering, immutability, and
snapshot tests. Database tests are skipped when the explicit test URL is absent;
the memory ordering contract still runs. All analyzer tests use fakes.

## Phase 5.1 Step 3 — explicit PostgreSQL runtime and content restoration

Unset `ROOMPROOF_REPOSITORY` (or `memory`) preserves the existing in-memory mode;
no database URL or PostgreSQL connection is needed. `ROOMPROOF_ANALYZER` remains
independent and defaults to `fake` in either repository mode.

For PostgreSQL mode, set `ROOMPROOF_REPOSITORY=postgresql` and supply
`ROOMPROOF_DATABASE_URL` through the process environment using the
`postgresql+psycopg://...` format. Do not commit credentials. Apply migrations
explicitly before starting the app:

```sh
backend/.venv/bin/python -m alembic -c backend/alembic.ini upgrade head
backend/.venv/bin/python -m uvicorn backend.app.main:create_app --factory --reload
```

The factory checks connectivity, the exact supported Alembic revision, and expected
tables/columns. Missing/outdated schema or invalid configuration fails safely; no
migration or fallback to memory happens automatically. Runtime database connections
use UTC to keep timestamp serialization stable across restarts. The application
owns and disposes its engine at shutdown and if later application construction
fails. Request-time infrastructure errors return a sanitized `503 storage_unavailable`;
requests and analyses are never automatically retried.

PostgreSQL now preserves inspection metadata, history, reviews, and immutable
original-byte bindings. **Memory-mode image bytes remain transient.** Step 4B
adds explicit durable storage below. Memory-backed metadata or image bytes require
one application worker. PostgreSQL + S3 worker guidance is described in Step 4C.

A valid first upload commits original SHA-256, byte length, verified JPEG/PNG type,
and binding time before inserting bytes into memory. A memory capacity/insertion
failure can therefore leave a durable binding without available content. After
restart or such a failure, the existing PUT content endpoint accepts only the
identical original bytes. Different bytes return 409 without replacing identity;
an upload while bytes are already present still returns 409 as before. Restoration
never changes binding time, analysis history, human review, or evidence references.
Images are validated before database work, and no database transaction spans image
preparation or memory insertion.

Missing approved evidence remains unavailable in report preview and blocks PDF
export with 409. Identical restoration makes that evidence usable again; it does
not invoke analysis or change review state. This is recovery of transient content,
not persistent image storage. Pending analyses remain blocking after interruption;
explicit maintenance recovery is still deferred.

Focused runtime/restart verification (PostgreSQL tests require the same disposable
`ROOMPROOF_TEST_DATABASE_URL` described above):

```sh
backend/.venv/bin/python -m unittest backend.tests.test_persistence_runtime -v
```

## Phase 5.1 Step 4A — provider-neutral photo-content boundary

`ImageSource.read(photo_id)` remains the analysis/report read contract.
`ImageStore` adds only atomic, write-once `bind(photo_id, bytes)`; duplicate writes
raise `ImageAlreadyBound`, including identical duplicates. Byte stores do not
prepare images, access the database, or perform domain transitions.

`PhotoContent` coordinates validated uploads and verified reads. Its optional
`ContentBindings` dependency returns frozen, detached identity/ownership metadata.
PostgreSQL commits immutable identity before byte insertion; matching restoration
preserves the original binding timestamp. Reads compare byte length and SHA-256
with the durable binding before returning content. Missing identity/content and
mismatched content fail closed. No database connection spans image preparation or
byte-store I/O. The HTTP endpoints and analysis/review/report rules are unchanged.

The factory still constructs `InMemoryImageSource` by default. PostgreSQL mode
shares the coordinator with display, analysis, and report readers. An explicitly
injected image-reading analyzer is copied for this wiring (dataclass replacement
for the frozen OpenAI adapter), preserving the caller's source and client ownership;
no provider client is constructed. Runtime typing uses the read protocol.

**Step 4A alone did not implement durable storage.** It added no S3 adapter, storage
configuration, or dependency; Step 4B extends this boundary below. Bytes remain transient, identical-byte
restoration remains necessary after restart, and the one-worker restriction stays.


## Phase 5.1 Step 4B — private S3-compatible original bytes

The default is still `ROOMPROOF_IMAGE_STORAGE=memory` and fake analysis. Default
startup constructs no S3 client and needs no AWS account, credentials, or bucket.
Explicit S3 mode requires the PostgreSQL runtime/migrations from Step 3:

| Variable | S3 mode requirement |
| --- | --- |
| `ROOMPROOF_REPOSITORY` | `postgresql` |
| `ROOMPROOF_DATABASE_URL` | Existing PostgreSQL runtime connection configuration |
| `ROOMPROOF_IMAGE_STORAGE` | `s3` |
| `ROOMPROOF_S3_BUCKET` | Existing private bucket name |
| `ROOMPROOF_S3_REGION` | Explicit signing region, e.g. `us-east-1` |
| `ROOMPROOF_S3_ENDPOINT_URL` | Optional trusted HTTPS endpoint; HTTP allowed only for explicit loopback development endpoints |

Credentials use the standard Boto3 credential chain (environment or deployment
roles); RoomProof never loads `.env`, embeds credentials, provisions a bucket,
or returns object URLs. Keep credentials outside Git. Explicit source injection
bypasses environment storage composition and retains caller ownership.

The sole direct dependency added is `boto3==1.40.76`, installed through existing
backend requirements; its required Botocore/transfer dependencies provide the SDK.
Client connections have 5-second connect and 15-second read timeouts, with one
attempt and no SDK retries. Startup validates configuration and performs a
read-only `HeadBucket` access check; failures close the owned client and fail
startup without falling back to memory. This probe does not prove PUT permissions
or a particular compatible server's conditional-write implementation. App shutdown
and later startup failures close app-owned clients; injected clients stay owned
by their caller. Configure the bucket/endpoint once and keep it stable across
restarts; silently selecting a different bucket makes existing evidence unavailable.

`BoundImageStore` resolves detached content-binding ownership outside the raw
adapter. Keys are exactly `v1/inspections/{UUID}/photos/{UUID}/original`: no
filename, property/renter information, path, or hash. `S3ObjectStore` only reads
and conditionally inserts immutable objects. It has no DB connection, domain
object, deletion/listing API, or image preparation. Original bytes are stored
as private supporting evidence; HTTP display continues to serve prepared PNGs.

Uploads commit the DB identity first, then use `PutObject(IfNoneMatch="*")`.
There is no HEAD-then-PUT overwrite path. A precondition failure triggers one
bounded verification read: identical content produces the existing 409 duplicate
response; different content is an integrity error. A lost write acknowledgement
returns 503 without retry; the next caller retry checks verified existing content
and returns 409 if the write succeeded. GET then resolves that content normally.
DB failure prevents insertion. Failed insertion leaves identity available for
identical-byte restoration. Existing DB bindings without objects require the same
original-byte re-upload; no data/schema migration or re-analysis is necessary.

Reads are bounded to 20 MiB, check declared versus actual size, always close the
stream, and verify actual length/SHA-256 against PostgreSQL before consumers see
bytes. Permission failures, generic 404/bucket errors, timeouts, and 5xx map to
sanitized 503 `storage_unavailable`, never missing content. Only `NoSuchKey` with
404 becomes missing/recoverable content. Corruption maps to 422
`content_integrity`; replacement/duplicate uploads remain 409. Missing/corrupt/
unavailable approved evidence blocks PDF export, without changing review state.
The real analyzer maps storage outages to its existing `unavailable` failure before
any provider request; its prompts, models, parsing, and retry behavior are unchanged.

Operate with a private bucket, Block Public Access, encryption at rest, and
least-privilege access to the evidence prefix (GetObject, conditional PutObject,
and the bucket access needed for HeadBucket/missing-key discrimination). No public
ACL, presigned URL, CDN, or browser-to-bucket access is introduced. The app cannot
compensate for an operator making the bucket public or externally overwriting
objects; integrity checking fails closed. Authentication/deployment remain separate
work. No automatic object deletion, orphan sweep, or reconciliation is implemented.

**One worker remains the recommended initial deployment default.** Step 4C below
verifies shared-state correctness for PostgreSQL + S3. PDF aggregate resource limits
and interrupted analysis recovery remain deferred. This step does not deploy AWS.

Offline verification:

```sh
backend/.venv/bin/python -m unittest backend.tests.test_s3_storage backend.tests.test_image_storage -v
# Explicit disposable PostgreSQL test URL required, as described above:
backend/.venv/bin/python -m unittest backend.tests.test_s3_persistence_runtime -v
```

SDK Stubber tests use dummy credentials and block DNS/socket access. PostgreSQL
integration uses the actual adapter against a shared in-memory fake S3 service:
new app/client instances retain evidence, analysis/review, and PDF eligibility
without re-upload. They also cover binding/write failure ordering, lost
acknowledgements, and corrupt/unavailable evidence. These tests prove application
integration, not live AWS availability or every S3-compatible server's behavior.
No real AWS or AI request is part of automated verification. Manual acceptance
passed against local Versity Gateway v1.11.0 with PostgreSQL and fake analysis:
conditional replacement was rejected with HTTP 412, and evidence, confirmed
review, and PDF export survived a backend restart without re-upload. This does
not establish AWS deployment readiness or multi-worker safety.

PDFs describe a snapshot at export and advise retaining the downloaded copy.
Storage availability and retention depend on the configured system; the report
does not claim that every runtime is transient or guarantee durable retention.


## Phase 5.1 Step 4C — shared-state correctness and evidence-load failures

Two independently composed apps, with distinct engines/repositories/services and
S3 clients, share PostgreSQL and a thread-safe fake object service in offline tests.
They verify cross-instance reads, competing identical/different uploads, restoration
after failed insertion, a single analysis execution, one winning terminal review,
approved evidence/PDF resolution, and independent client shutdown. Conditional
object insertion and PostgreSQL locks enforce correctness; no process-local lock
is relied on across instances. The adapter's real HTTP conditional-write behavior
was separately verified in the Step 4B local acceptance test.

PostgreSQL + S3 no longer has a correctness-based single-worker restriction when
all instances use the same database, bucket, and compatible configuration. Keep
one worker as the simple initial deployment default. Any mode using in-memory
metadata or image bytes still requires one worker. These tests establish workflow
correctness, not scalability, HA, capacity, or recovery of interrupted analyses.

After a photo fails to display, the frontend checks the existing content endpoint.
Only HTTP 404 with `detail.code=content_missing` offers original-byte re-upload.
Other failures show safe evidence-load messaging and a manual image-load retry;
no upload or analysis is automatically retried. Late/aborted results are ignored.
Report eligibility remains backend-authoritative. Pending-analysis recovery,
PDF resource limits, CJK support, and object reconciliation remain deferred.

## Step 5A — same-origin controlled demo

`backend.app.production:create_app` mounts the existing API at `/api` and serves
`frontend/dist` on the same origin. Known React navigation routes receive the SPA
shell; missing assets and API errors remain HTTP errors. `/healthz` is public
process liveness only, not a database/storage readiness check.

The production factory requires PostgreSQL + S3 runtime configuration described
above, a built frontend, and these additional **server-only** environment values:

- `ROOMPROOF_PUBLIC_ORIGIN`: exact HTTPS origin, without a trailing slash/path.
- `ROOMPROOF_DEMO_PASSWORD`: independently generated high-entropy secret, 24–256 characters.
- `ROOMPROOF_SESSION_SECRET`: a different random signing secret, 32–256 characters.

Never put these secrets in `VITE_*`, command history, source control, or URLs.
The browser unlock form issues a signed eight-hour cookie with Secure, HttpOnly,
SameSite=Strict, and host-only scope. All UI, assets, API, evidence, PDF, and
analysis routes are gated. Mutating requests require the exact configured Origin.
No production CORS configuration is needed. Reload the page to unlock again if
an API operation fails after session expiry. `/unlock` also offers “Lock this browser.”

This is shared demo access, **not tenant isolation**: everyone with access sees
the same inspections. Use synthetic or explicitly approved demo data. Logout
clears this browser's cookie; stateless tokens have no individual revocation.
Rotating either secret invalidates all tokens. There is no login rate limiter;
use a random secret rather than a memorable password. Do not expose the ungated
development entry point publicly.

From the repository root, native build/start commands are:

```sh
sh backend/scripts/build_web.sh
python -m alembic -c backend/alembic.ini upgrade head
sh backend/scripts/start_web.sh
```

The build installs pinned Python/frontend dependencies and builds with demo
fixtures disabled. Version files select Python 3.13 and Node 22. Migration is an
explicit separate operation, never run by workers. Startup uses `$PORT`, one
worker, and disables access logs. Existing runtime checks validate database,
storage, and analyzer configuration; fake analysis remains the default.

For local manual testing use only the local PostgreSQL/S3 acceptance environment
with `ROOMPROOF_ANALYZER=fake`, and serve the production factory through local
HTTPS with a trusted development certificate matching `ROOMPROOF_PUBLIC_ORIGIN`.
Uvicorn accepts `--ssl-certfile` and `--ssl-keyfile` for that purpose; keep certificate
files outside the repository. Plain HTTP is not a valid Secure-cookie acceptance
test. The normal `backend.app.main:create_app` + Vite proxy workflow is unchanged.
Offline composition tests use synthetic assets, an HTTPS TestClient, and fake
dependencies; they do not connect to cloud services. Actual Render/AWS setup and
deployed verification are Step 5B, not established by these tests.
