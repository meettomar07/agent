# Vercel deployment

The production dashboard requires a shared primary database. `/tmp/data` is a disposable document cache, not durable application storage.

## Shared storage

Connect a Turso libSQL database to the Vercel project and make these variables available to the deployment:

- `TURSO_DATABASE_URL`: the libSQL cloud URL.
- `TURSO_AUTH_TOKEN`: the integration-managed authentication token.

The application also accepts `TESTKART_DATABASE_URL` and `TESTKART_DATABASE_AUTH_TOKEN`. A configured URL selects a direct cloud connection for discovery, the catalog, evidence, article review, approvals and diagnostics. It does not read a local replica or fall back silently if the cloud connection fails. An explicitly supplied local database path still selects local SQLite for offline tools and tests.

Deploy after configuring the variables. The app creates its schema and official source registry automatically. New scans must be visible to another instance and after a reload; verify this through the catalog rather than the browser's scan counter alone.

Source documents are archived in immutable, hash-keyed database chunks. Downloads restore missing cache files from the shared archive and verify size and hash before serving them. Keep database backups: they contain notices, facts, review decisions and original source bytes.

Existing local databases can remain local. Previously unconfigured serverless `/tmp` databases are ephemeral and may not be recoverable across deployments; a new shared database starts empty and notices can be rediscovered. No migration is inferred from a temporary cache.

## OCR and execution

`requirements.txt` installs the `cloud` extra. Vercel uses Python 3.12 and packaged ONNX OCR models, so a system Tesseract executable is unnecessary. Low-confidence and unsupported-script output remains subject to human review. The bundled portable recognizer is intended for English notices; Hindi-only documents still need a compatible OCR engine or manual review.

Each scan request checks one official site. IPv4 transport is used on Vercel when no proxy is configured, and retries, source errors and timeouts remain explicit. A blocked or offline government site cannot be made reachable by the application. The function duration is set to 300 seconds for extraction and slow official portals; scanning still runs in small per-site requests.

`.vercelignore` excludes fixtures and runtime data. Wheels include the SQL schema, registry and templates. HTML and API responses disable browser/CDN caching so the dashboard reads current database state.

Background scheduling, live publishing and email dispatch remain disabled. The dashboard labels its actual storage mode instead of claiming a localhost-only deployment.
