# Local setup and safe demo

Run commands from the repository root unless specified otherwise. Use Git, Python
3.13 (`.python-version`), Node 22 (22.22.2 minimum) (`.node-version` selects Node 22), and npm.
Install these prerequisites using your platform's supported method before cloning.
Use `git clone <repository-url>` and enter the resulting checkout. No cloud account
or API key is required for the default workflow. Independent fresh-clone reproduction passed with dependencies installed from scratch:
memory repository/storage and fake analysis, the browser workflow through PDF, and
tests/typecheck/lint/build all passed without real OpenAI or AWS calls.

## Install and run without cloud services

```sh
python3.13 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements-dev.txt -r ml/requirements.txt
backend/.venv/bin/python -m pip check
ROOMPROOF_REPOSITORY=memory ROOMPROOF_IMAGE_STORAGE=memory ROOMPROOF_ANALYZER=fake \
  backend/.venv/bin/python -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000
```

Second terminal:

```sh
npm --prefix frontend ci
VITE_DEMO=false npm --prefix frontend run dev
```

Open `http://127.0.0.1:5173`; local API documentation is at
`http://127.0.0.1:8000/docs`. Vite proxies `/api` to port 8000 and removes that prefix.
No CORS configuration or frontend secret is needed. Keep this unauthenticated
entry point on loopback. Memory metadata and image bytes disappear on backend
restart. Restarting only Vite does not reset the backend.

`VITE_DEMO=true` selects browser-only fixtures, not this HTTP workflow; fixture mode
is unsuitable for demonstrating actual report/PDF generation. Keep it false here.

## Safe demo walkthrough

Use fictitious property/renter values (e.g. Demo Apartment, Unit 101, Demo Renter),
one room, and three explicitly non-sensitive JPEG/PNG photos or synthetic demo
images. Do not reuse private evaluation evidence. Avoid unsupported PDF characters
in demo text. No screenshots or demo images are supplied by this guide.

1. Create the inspection and room; register/upload three photos.
2. Open Report: export is blocked because photos have not been analyzed.
3. Analyze each photo once. The fake analyzer always returns one synthetic scratch
   proposal; **it does not visually inspect the image**. Pending review blocks export.
4. Confirm the first proposal with reportability **Yes**.
5. Edit the second proposal and confirm with reportability **Yes**. Inspect the
   preserved original proposal and the separate approved content.
6. Reject the third proposal. Reviews are terminal; use separate proposals to show
   these three actions rather than attempting to change a completed review.
7. Verify all reviews are complete. Report now includes the two confirmed reportable
   findings and approved evidence, excluding the rejected proposal.
8. Download/open the PDF. It is generated from approved data without AI invocation.

This demonstrates workflow correctness, not model accuracy. Memory mode cannot
show restart persistence. Use configured PostgreSQL + S3 for that separate check.

## Optional persistent PostgreSQL

Provision a local UTF-8 PostgreSQL database using your platform's normal tooling;
PostgreSQL 14 is exercised by CI. The database/user must already exist. Configure
privately in the process environment (the app does not load `.env`):

| Variable | Value |
|---|---|
| `ROOMPROOF_REPOSITORY` | `postgresql` |
| `ROOMPROOF_DATABASE_URL` | `postgresql+psycopg://<user>:<password>@127.0.0.1:<port>/<database>` |
| `ROOMPROOF_IMAGE_STORAGE` | `memory` initially, or `s3` below |
| `ROOMPROOF_ANALYZER` | `fake` |

Replace placeholders locally, URL-encode credentials, and never commit them.
With that environment set, migrate explicitly before starting the backend:

```sh
backend/.venv/bin/python -m alembic -c backend/alembic.ini upgrade head
backend/.venv/bin/python -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000
```

Workers do not migrate automatically. Startup checks the schema and fails rather
than falling back to memory. PostgreSQL + memory images preserves metadata but loses
image bytes on restart. Only identical original bytes can restore an existing
binding; approved evidence must be available before PDF export.

## Optional durable S3-compatible evidence

S3 mode requires PostgreSQL. Create the private bucket using your chosen service's
own setup, then configure:

| Variable | Meaning |
|---|---|
| `ROOMPROOF_IMAGE_STORAGE` | `s3` |
| `ROOMPROOF_S3_BUCKET` | Existing private bucket |
| `ROOMPROOF_S3_REGION` | Explicit signing region |
| `ROOMPROOF_S3_ENDPOINT_URL` | Trusted compatible endpoint; omit for AWS S3 |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Server-only credentials for that service |

Use only local test credentials with a local endpoint; HTTP endpoints are allowed
only on loopback. Storage must support conditional `If-None-Match: *` PUTs. Local
Versity acceptance verified this behavior and backend restart persistence; it did
not test real AWS. Startup checks bucket access, not every permission. Keep one
worker initially. Memory-backed configurations require one worker.
See [deployment permissions/configuration](deployment.md) for eventual AWS use;
cloud provisioning remains deferred.

## Optional real analysis

Keep fake mode for the demo above. Real analysis is a separate, explicit choice:
set `ROOMPROOF_ANALYZER=openai`, `ROOMPROOF_OPENAI_MODEL` to an authorized available
model (the evaluated identifier was `gpt-6-luna`), and `OPENAI_API_KEY` securely in
the backend process environment. Restart the backend to change modes. Never put
keys in `VITE_*`, screenshots, commands saved to history, or committed files.

Only clicking Analyze invokes the provider; prepared images leave the machine and
incur usage charges. Runtime uses a 90-second timeout and zero SDK retries. Tests
and startup do not establish account/model access. Do not rerun frozen evaluation
examples for demonstration. See [evaluation](evaluation.md).

## Production composition

The production factory is distinct from local `main:create_app`. It requires built
assets, PostgreSQL + S3, an exact HTTPS origin, and distinct demo/session secrets.
In the intended native hosting environment, with its Python environment active:

```sh
sh backend/scripts/build_web.sh
python -m alembic -c backend/alembic.ini upgrade head
sh backend/scripts/start_web.sh
```

The start script requires `PORT`; it binds `0.0.0.0`, uses one worker, and disables
access logs. Do not run it as an ungated public substitute for local development.
The hosting proxy supplies HTTPS. For local production acceptance use trusted HTTPS
and external certificate files; do not weaken Secure cookies or bypass TLS checks.
[Deployment guide](deployment.md) owns all production variables and acceptance steps.

## Testing

From repository root:

```sh
backend/.venv/bin/python scripts/test_offline.py backend
backend/.venv/bin/python scripts/test_offline.py ml
backend/.venv/bin/python -m pip check
npm --prefix frontend run typecheck
npm --prefix frontend run lint
npm --prefix frontend test
VITE_DEMO=false npm --prefix frontend run build
```

Database-free backend runs intentionally skip PostgreSQL tests. To include them,
set `ROOMPROOF_TEST_DATABASE_URL` to a **disposable** UTF-8 database using
`postgresql+psycopg://<user>:<password>@127.0.0.1:<port>/<test-database>` with an
explicit port and no query parameters, then rerun the backend command. Never use
inspection/acceptance data. Tests create isolated schemas/apply migrations; a
PostgreSQL-enabled run fails if tests skip.

The Python runner clears inherited provider configuration, blocks external Python
DNS/socket access and permits only the configured test database. S3/provider tests
use mocks; frontend tests mock requests. These guards are not an untrusted-code
sandbox. GitHub Actions runs Python and frontend jobs with PostgreSQL 14, no provider
secrets, no deployment and no artifact publication. Install steps need network access.

## Troubleshooting

- Backend unreachable: check port 8000 and both terminals; Vite's proxy targets that
  exact port. Avoid silently using another Vite port when following demo instructions.
- Unsupported image: export actual JPEG/PNG bytes; renaming HEIC is insufficient.
  Input must be single-frame, at most 20 MiB and 20 million pixels. Preparation
  corrects orientation and bounds the longest side to 4096; real analysis also
  limits prepared PNG bytes to 20 MiB.
- Missing evidence: only `404 content_missing` offers original-byte re-upload.
  Storage/network/integrity errors offer retry-loading, not replacement evidence.
- PDF blocked: inspect backend report blockers (analysis, review, evidence).
  A successful retry resolves a failed analysis but preserves its history.
- PDF text rejected: current font coverage is limited; CJK support is deferred.
- Database startup fails: check the URL, database access and explicit migration;
  no automatic fallback occurs.
- Production unlock rejected: exact public HTTPS origin must match; missing/null/
  foreign origins fail. A trusted local certificate and full browser restart may
  be needed after changing trust. Never bypass browser certificate validation.
