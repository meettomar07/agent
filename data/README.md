# Local runtime data

The agent creates its SQLite database, downloaded official documents and lock files here. These files are ignored by Git. Run `python -m testkart_intelligence.cli init` to initialise a fresh installation.

Existing users should back up their local database and documents before pulling the cleanup commit, since the previously bundled database has been removed from version control. Point `TESTKART_DATABASE_PATH` and `TESTKART_DOCUMENTS_DIR` at an existing backup to keep using it.

Stable test documents live under `tests/fixtures/`.
