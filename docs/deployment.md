# Recruiter demo deployment

Status: deployment architecture and repository preparation are complete.
**Actual Render/AWS provisioning and public acceptance are intentionally deferred
until after Phase 7. There is no public hosted RoomProof URL.** Local Versity and
fake-analyzer acceptance do not establish real AWS or deployed OpenAI operation.
The instructions below are for that future, explicitly authorized deployment.

## Architecture and Render settings

Browser → Render HTTPS → FastAPI + built React frontend, with Render PostgreSQL
for workflow state and private AWS S3 for evidence. Start with fake analysis.
This is a shared-password demo: all admitted visitors share inspection access.
Use synthetic or explicitly approved demo data, not private renter records.

Create one paid **native Python web service**, with the repository root as its
working directory, and a paid PostgreSQL database in the same Render region.
Use the committed `.python-version` and `.node-version`. No application disk or
separate frontend service is needed. Configure:

| Setting | Value |
| --- | --- |
| Build command | `sh backend/scripts/build_web.sh` |
| Pre-deploy command | `python -m alembic -c backend/alembic.ini upgrade head` |
| Start command | `sh backend/scripts/start_web.sh` |
| Health check path | `/healthz` |

The build creates `frontend/dist`; FastAPI serves it alongside `/api`. Render
terminates HTTPS; Uvicorn listens on `0.0.0.0:$PORT` with one worker. Do not upload
local TLS certificates or keys. `/healthz` reports process liveness, not full
storage readiness. Keep deployment manual until acceptance has passed.

Migrations run explicitly **before the new application starts**, never in worker
startup. Startup fails if the required schema or bucket is unavailable. Start
with a fresh managed database; do not copy local acceptance data. Use Render's
internal database hostname, change the URL scheme to `postgresql+psycopg`, and
request TLS with `sslmode=require`. Preserve encoded credentials when adapting
the URL. Restrict unnecessary external database access. Render documents the
[internal connection and TLS settings](https://render.com/docs/postgresql-creating-connecting)
and [paid-service pre-deploy commands](https://render.com/docs/deploys).

## Server-side environment

Enter values privately in Render's environment settings. Placeholders below are
not runnable values and must not be committed after replacement. Never put secrets
in `VITE_*`, frontend code, URLs shared with visitors, logs, or screenshots.

| Variable | Placeholder / required meaning |
| --- | --- |
| `ROOMPROOF_REPOSITORY` | `<repository-mode>` — select `postgresql` |
| `ROOMPROOF_DATABASE_URL` | `<private-psycopg-database-URL>` — internal hostname and TLS as above |
| `ROOMPROOF_IMAGE_STORAGE` | `<storage-mode>` — select `s3` |
| `ROOMPROOF_S3_BUCKET` | `<private-bucket-name>` |
| `ROOMPROOF_S3_REGION` | `<actual-bucket-region>` |
| `ROOMPROOF_ANALYZER` | `<analyzer-mode>` — initially `fake` |
| `ROOMPROOF_PUBLIC_ORIGIN` | `<exact-Render-HTTPS-origin>` — no trailing slash, path, query, or fragment |
| `ROOMPROOF_DEMO_PASSWORD` | `<random-demo-password>` — 24–256 characters |
| `ROOMPROOF_SESSION_SECRET` | `<independent-random-session-secret>` — 32–256 characters, different from password |
| `AWS_ACCESS_KEY_ID` | `<dedicated-application-access-key-ID>` |
| `AWS_SECRET_ACCESS_KEY` | `<dedicated-application-secret-access-key>` |

Leave `ROOMPROOF_S3_ENDPOINT_URL` **unset** for AWS S3. Do not carry over local
Versity settings, dummy credentials, or AWS profiles. Fake mode requires no
OpenAI key and performs no model calls. Do not enable real analysis as part of
initial deployment.

The public origin must exactly match the Render HTTPS URL used by visitors;
wrong origins cause mutation rejection. Keep the session secret and demo password
stable across redeploys to preserve sessions. Rotating either invalidates existing
signed sessions. Cookies remain Secure, HttpOnly, SameSite=Strict, and host-only.
Share demo access privately; the gate is not user accounts or tenant isolation.

## Private S3 and minimum adapter permissions

Use a dedicated general-purpose bucket with all Block Public Access settings on,
Bucket owner enforced ownership (ACLs disabled), and default SSE-S3 encryption.
Require HTTPS through bucket policy. Do not configure public website hosting,
public object URLs, or browser CORS: browsers retrieve evidence through the gated
application, which accesses S3 server-side.

Grant a dedicated application IAM identity only:

| Permission | Resource | Reason |
| --- | --- | --- |
| `s3:ListBucket` | `arn:aws:s3:::<bucket-name>` | Startup `HeadBucket`; correct missing-object responses |
| `s3:GetObject` | `arn:aws:s3:::<bucket-name>/v1/inspections/*` | Read evidence and verify duplicate writes |
| `s3:PutObject` | `arn:aws:s3:::<bucket-name>/v1/inspections/*` | Conditional immutable insertion |

Do not add a prefix condition to the bucket-level permission that would prevent
`HeadBucket`. No `ListAllMyBuckets`, bucket creation, ACL, object deletion, or
administrative permissions are needed by the app. SSE-S3 avoids extra KMS
permissions; this guide does not configure SSE-KMS. Store the dedicated access
key only in Render secrets; never use root credentials.

The adapter uses `If-None-Match: *` and never overwrites evidence. AWS documents
[conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html),
[HeadBucket permissions](https://docs.aws.amazon.com/AmazonS3/latest/API/API_HeadBucket.html),
and [GetObject permissions](https://docs.aws.amazon.com/AmazonS3/latest/API/API_GetObject.html).
Without `ListBucket`, missing objects may return 403 instead of 404, breaking the
intended missing-versus-unavailable distinction. Verify actual AWS permissions
manually after provisioning; no real AWS test has been performed by this guide.

## Deployed acceptance checklist

Use synthetic metadata and an approved demo image. Record results without secrets,
session values, private images, or generated PDFs entering Git.

- [ ] Public HTTPS loads with a valid certificate; unauthenticated UI/API are gated.
- [ ] Correct password unlocks; secure session cookie is present.
- [ ] Create an inspection and room; upload a JPEG/PNG and display its evidence.
- [ ] Fake analysis succeeds and is clearly synthetic, with no OpenAI call.
- [ ] Confirm/edit a finding and explicitly select reportability.
- [ ] Report preview contains only approved reportable content and evidence.
- [ ] PDF downloads with the expected approved content and evidence.
- [ ] `/healthz` remains public and returns only `{"status":"ok"}`.
- [ ] Logout clears the cookie, redirects to unlock, and protects subsequent access.
- [ ] Restart/redeploy only the application, preserving database, bucket, and secrets.
- [ ] Reopen the same inspection: photo bytes, analysis, review, report, and PDF
      remain usable without re-upload, re-analysis, or re-review.
- [ ] S3 Block Public Access remains enabled; anonymous access to a known demo
      object is denied while application evidence access succeeds.
- [ ] No credentials are committed, and GitHub CI is green for the deployed commit.

## Shutdown and cleanup

For a temporary pause, suspend the web service in Render and verify current billing
for every retained resource. Stopping the app does not remove database/object
storage charges. No automatic deletion or retention guarantee is configured.

For permanent removal, first decide whether any approved demo data must be retained
outside Git. Then deliberately delete the Render web service and database through
their dashboards. Using an administrator identity (not the app's limited key),
empty and delete the dedicated S3 bucket, including versions/delete markers if
versioning was enabled. Revoke/delete the application access key and unused IAM
identity/policy. Verify Render and AWS billing/resource lists for leftovers;
retained backups or exports can continue to occupy storage. Deletion is destructive.
Local PostgreSQL/Versity acceptance services are separate and are not cleaned up
by cloud removal. No cloud cleanup is performed by repository scripts.
