"""Deterministic Unicode character windows with preferred sentence boundaries."""
from hashlib import sha256

CHUNK_SIZE = 500
CHUNK_OVERLAP = 80
ALGORITHM_VERSION = "day12-char-v1"
_BOUNDARIES = frozenset("\n。！？；.!?;")


def make_chunks(knowledge_id, text):
    """Offsets are zero-based Unicode code points, end-exclusive."""
    if not text or not text.strip():
        return []
    rows = []
    start = 0
    while start < len(text):
        end = min(start + CHUNK_SIZE, len(text))
        if end < len(text):
            # Prefer the last sentence boundary in the second half of the window.
            for i in range(end - 1, start + CHUNK_SIZE // 2 - 1, -1):
                if text[i] in _BOUNDARIES:
                    end = i + 1
                    break
        content = text[start:end]
        index = len(rows)
        rows.append({
            "id": f"{knowledge_id}:chunk:{index:04d}",
            "knowledge_id": knowledge_id,
            "chunk_index": index,
            "start_offset": start,
            "end_offset": end,
            "content": content,
            "content_sha256": sha256(content.encode("utf-8")).hexdigest(),
            "algorithm_version": ALGORITHM_VERSION,
        })
        if end == len(text):
            break
        start = end - CHUNK_OVERLAP
    return rows


def read_chunks(conn, knowledge_id):
    return [dict(row) for row in conn.execute(
        "SELECT * FROM knowledge_chunks WHERE knowledge_id=? ORDER BY chunk_index",
        (knowledge_id,),
    )]


def sync_chunks(conn, knowledge_id, text):
    """Replace a missing/stale derived index atomically in the caller's transaction."""
    expected = make_chunks(knowledge_id, text)
    if read_chunks(conn, knowledge_id) == expected:
        return {"changed": False, "chunk_count": len(expected)}
    conn.execute("DELETE FROM knowledge_chunks WHERE knowledge_id=?", (knowledge_id,))
    conn.executemany(
        """INSERT INTO knowledge_chunks(id,knowledge_id,chunk_index,start_offset,end_offset,
           content,content_sha256,algorithm_version)
           VALUES(:id,:knowledge_id,:chunk_index,:start_offset,:end_offset,:content,
                  :content_sha256,:algorithm_version)""", expected,
    )
    return {"changed": True, "chunk_count": len(expected)}
