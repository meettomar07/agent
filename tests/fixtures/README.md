# Regression fixtures

- `documents/`: archived PDF and HTML snapshots grouped by dataset.
- `manifests/`: recorded identities, hashes, source metadata and annotations for those datasets.
- `ground_truth/`: retained annotation sets used during evaluation.

These assets are test inputs, not a runtime document cache or current exam news. Historical labels are retained without claiming independent revalidation. The held-out matcher annotations preserve the original evaluation script's values, which differ from the frozen manifest in one notice.

Four Pilot Batch 2 HTML records retain their recorded source-byte hash alongside `repository_sha256` for the Git-normalized copy. Relocation updates paths without changing document bytes or recorded hashes.

The helper in `tests/support/held_out.py` loads annotations and pure matching functions. Importing it does not run an evaluation or write a CSV. Generated outputs belong outside the tracked tree.
