"""Persist immutable source bytes in the shared database; /tmp is only a cache."""

import hashlib
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from testkart_intelligence.config import settings


CHUNK_SIZE = 512 * 1024


def archive_document(conn, content, document_type):
    digest = hashlib.sha256(content).hexdigest()
    if len(content) > settings.MAX_DOCUMENT_SIZE_BYTES:
        raise ValueError('Document exceeds archive size limit')
    if conn.execute('SELECT 1 FROM document_archives WHERE document_hash = ?', (digest,)).fetchone():
        return
    conn.execute('INSERT INTO document_archives (document_hash, document_type, size_bytes, created_at) VALUES (?, ?, ?, ?)',
                 (digest, document_type, len(content), datetime.now(timezone.utc).isoformat()))
    conn.executemany('INSERT INTO document_chunks (document_hash, chunk_number, content) VALUES (?, ?, ?)',
                     [(digest, i // CHUNK_SIZE, content[i:i + CHUNK_SIZE]) for i in range(0, len(content), CHUNK_SIZE)])


def restore_document(conn, digest):
    if not re.fullmatch(r'[a-f0-9]{64}', digest):
        raise ValueError('Invalid document hash')
    metadata = conn.execute('SELECT document_type, size_bytes FROM document_archives WHERE document_hash = ?', (digest,)).fetchone()
    if not metadata:
        return None
    if metadata['document_type'] not in ('PDF', 'HTML') or not 0 <= metadata['size_bytes'] <= settings.MAX_DOCUMENT_SIZE_BYTES:
        raise ValueError('Invalid archived document metadata')
    chunks = conn.execute('SELECT chunk_number, content FROM document_chunks WHERE document_hash = ? ORDER BY chunk_number', (digest,)).fetchall()
    if [r['chunk_number'] for r in chunks] != list(range(len(chunks))):
        raise ValueError('Archived document chunks are incomplete')
    if sum(len(r['content']) for r in chunks) != metadata['size_bytes']:
        raise ValueError('Archived document size mismatch')
    content = b''.join(r['content'] for r in chunks)
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError('Archived document hash mismatch')
    settings.DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)
    target = settings.DOCUMENTS_DIR / f"{digest}.{metadata['document_type'].lower()}"
    with tempfile.NamedTemporaryFile(dir=settings.DOCUMENTS_DIR, delete=False) as output:
        output.write(content)
        temporary = output.name
    try:
        os.replace(temporary, target)
    finally:
        if Path(temporary).exists():
            Path(temporary).unlink()
    return target
