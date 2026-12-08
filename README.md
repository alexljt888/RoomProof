# RoomProof

AI-assisted move-in inspection that turns room photos into structured, evidence-linked
proposals, requires renter review, and generates an evidence-backed inspection PDF.

**AI suggests. You verify.**

## Why RoomProof

A folder of apartment photos is hard to review or explain later. RoomProof organizes
observable conditions by room and preserves the evidence behind each approved finding.
A photo does not prove when damage occurred, who caused it, or legal responsibility.

## How it works

1. Create an inspection and add rooms and JPEG/PNG photos.
2. Explicitly analyze a photo to receive structured proposals.
3. Confirm, edit and confirm, or reject each proposal; decide reportability yourself.
4. Review the report and download a PDF containing approved content and evidence.

PDF export stays blocked until every photo has a successful analysis, reviews are
complete, no analysis is pending, and approved evidence is available.

## Product walkthrough

Captured locally with non-sensitive demo data, memory storage and the deterministic fake analyzer.

**Evidence capture — uploaded room photos ready for analysis.**

![Uploaded room photos ready for analysis](docs/images/evidence-capture.png)

**Human review — AI proposals can be confirmed, rejected, or corrected before approval.**

![Confirmed, rejected and corrected demo proposals](docs/images/human-review.png)

**Report preview — only human-approved reportable findings enter the final report.**

![Eligible report with two confirmed reportable findings](docs/images/report-preview.png)

Follow the [deterministic, key-free walkthrough](docs/setup.md#safe-demo-walkthrough).

## Architecture

```text
React / TypeScript → FastAPI → application services → domain
                                  ├── repository → PostgreSQL metadata/workflow
                                  ├── image-storage boundary → private S3-compatible bytes
                                  ├── analyzer boundary → fake / OpenAI structured observations
                                  └── approved report snapshot → ReportLab PDF
```

Memory-backed repositories/storage and a deterministic fake analyzer support local
work without cloud accounts. PostgreSQL and S3-compatible adapters preserve workflow
state and evidence across backend restarts. AWS deployment has not occurred.
See [architecture](docs/architecture.md).

## Human-in-the-loop AI

The model describes visible conditions with category, surface, location, certainty
and visibility limitations. Original AI proposals and evidence remain immutable.
Human confirm/edit/reject decisions are recorded separately; only confirmed,
explicitly reportable human-approved findings enter reports. An AI confidence label
is not approval, severity, or proof that damage is pre-existing. No LLM writes the PDF.

## Evaluation

A frozen **20-image real held-out evaluation**, labeled before inference, exercised
the actual application analyzer and preparation path using `gpt-6-luna`.

| Decisive-output metric | Visible-mark detection | Proposal usefulness against human judgment |
|---|---:|---:|
| Precision | 94.4% | 61.1% |
| Recall | 100% | 100% |
| F1 | 97.1% | 75.9% |

**Coverage: 90%; abstention: 10%.** Only three clean negatives were included: one
false positive and two abstentions. This is bounded evidence, **not broad accuracy
proof**. The model noticed visible abnormalities better than its proposals aligned
with human judgments of inspection usefulness, reinforcing mandatory human review;
it does not itself decide reportability. See [denominators, methodology and limitations](docs/evaluation.md).

## Tech stack

| Area | Tools |
|---|---|
| Frontend | React, TypeScript, Vite |
| Backend | Python, FastAPI, Pydantic |
| AI | OpenAI Responses API / Structured Outputs; injected fake analyzer |
| Data/evidence | PostgreSQL, SQLAlchemy, Alembic, S3-compatible storage via boto3 |
| PDF | ReportLab |
| Verification | unittest, Vitest, Testing Library, ESLint, GitHub Actions |

## Quick start

Install Python **3.13**, Node **22 (22.22.2 minimum)** and npm. From the cloned repository root:

```sh
python3.13 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements-dev.txt -r ml/requirements.txt
ROOMPROOF_REPOSITORY=memory ROOMPROOF_IMAGE_STORAGE=memory ROOMPROOF_ANALYZER=fake \
  backend/.venv/bin/python -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000
```

In a second terminal, from the repository root:

```sh
npm --prefix frontend ci
VITE_DEMO=false npm --prefix frontend run dev
```

Open `http://127.0.0.1:5173`. No PostgreSQL, S3 or API key is required. Fake analysis
returns synthetic findings without inspecting images. Memory state is lost on
backend restart. This ungated development server is for loopback use only.
See [complete setup, optional modes and troubleshooting](docs/setup.md).

## Testing

CI checks backend/domain/API tests, database-free and PostgreSQL-backed suites,
ML/evaluation tests, frontend tests/typecheck/lint/build, dependency consistency and
the frozen Phase 1 baseline hash. Python tests use a network guard; PostgreSQL tests
allow only an explicitly selected disposable database. S3/provider mocks avoid cloud
calls. Dependency installation requires network access. CI does not deploy the app.
[Commands and test isolation](docs/setup.md#testing).

## Deployment status

Production-style composition exists: FastAPI serves the built frontend and API on
one origin behind a controlled shared-password demo gate. It has local HTTPS/session
and persistence acceptance coverage; it is not a public multi-tenant SaaS.

The planned recruiter deployment is Render + managed PostgreSQL + private AWS S3.
**Actual cloud provisioning is deferred until after Phase 7. There is currently no
public hosted recruiter URL.** See [deployment preparation and acceptance](docs/deployment.md).

## Documentation

- [Setup and safe demo](docs/setup.md)
- [Architecture and invariants](docs/architecture.md)
- [AI evaluation](docs/evaluation.md)
- [Deployment guide](docs/deployment.md)
- [Backend API reference](backend/README.md), [frontend notes](frontend/README.md), [frozen ML baseline](ml/README.md)

Private photos, labels, raw predictions and secrets are excluded from Git. Public
test fixtures are synthetic. Real AI is opt-in and sends prepared images to OpenAI.
