# Deployment notes

The supported persistent review workflow runs locally with `python -m testkart_intelligence.cli serve`. Back up the runtime database and downloaded documents together.

The existing `api/index.py` and `vercel.json` remain available for a serverless preview. Vercel uses temporary storage under `/tmp/data`; that state is ephemeral and a fresh instance starts empty. No production database or downloaded-document cache is bundled in Git. Background scanning is disabled in this environment.

`.vercelignore` excludes benchmarks, documentation, examples and runtime data from uploads. Python wheels include the SQL schema, source registry and templates required by the application.

Live publishing and email delivery remain disabled.
