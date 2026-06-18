from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import sqlite3


@dataclass(slots=True)
class IndexStats:
    indexed_at: str
    indexed_files: int
    indexed_chunks: int
    repo_commit: str


@dataclass(slots=True)
class IndexSource:
    root_dir: Path
    source_subpath: str = ""
    path_prefix: str = ""


def _split_chunks(text: str, chunk_chars: int, overlap_chars: int) -> list[str]:
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    if len(text) <= chunk_chars:
        return [text]

    chunks: list[str] = []
    start = 0
    min_break = max(120, chunk_chars // 3)

    while start < len(text):
        end = min(start + chunk_chars, len(text))
        if end < len(text):
            window_start = min(len(text), start + min_break)
            candidates = [
                text.rfind("\n\n", window_start, end),
                text.rfind("\n", window_start, end),
                text.rfind(" ", window_start, end),
            ]
            split_at = max(candidates)
            if split_at > window_start:
                end = split_at

        part = text[start:end].strip()
        if part:
            chunks.append(part)

        if end == len(text):
            break
        start = max(0, end - overlap_chars)

    return chunks


def _is_indexable(path: Path, include_extensions: tuple[str, ...], max_file_bytes: int) -> bool:
    if not path.is_file():
        return False
    if path.suffix.lower() not in include_extensions:
        return False
    if any(part.startswith(".") and part != "." for part in path.parts):
        if ".git" in path.parts:
            return False
    try:
        if path.stat().st_size > max_file_bytes:
            return False
    except OSError:
        return False
    return True


def _read_text(path: Path, max_file_bytes: int) -> str:
    data = path.read_bytes()
    if len(data) > max_file_bytes:
        return ""
    if b"\x00" in data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("utf-8", errors="ignore")


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;
        DROP TABLE IF EXISTS docs;
        DROP TABLE IF EXISTS meta;
        DROP TABLE IF EXISTS docs_fts;

        CREATE TABLE docs (
            id INTEGER PRIMARY KEY,
            path TEXT NOT NULL,
            title TEXT NOT NULL,
            chunk INTEGER NOT NULL,
            content TEXT NOT NULL,
            char_count INTEGER NOT NULL,
            UNIQUE(path, chunk)
        );

        CREATE VIRTUAL TABLE docs_fts USING fts5(
            path UNINDEXED,
            title,
            content,
            content='docs',
            content_rowid='id',
            tokenize='porter unicode61'
        );

        CREATE TRIGGER docs_ai AFTER INSERT ON docs BEGIN
            INSERT INTO docs_fts(rowid, path, title, content)
            VALUES (new.id, new.path, new.title, new.content);
        END;

        CREATE TRIGGER docs_ad AFTER DELETE ON docs BEGIN
            INSERT INTO docs_fts(docs_fts, rowid, path, title, content)
            VALUES('delete', old.id, old.path, old.title, old.content);
        END;

        CREATE TRIGGER docs_au AFTER UPDATE ON docs BEGIN
            INSERT INTO docs_fts(docs_fts, rowid, path, title, content)
            VALUES('delete', old.id, old.path, old.title, old.content);
            INSERT INTO docs_fts(rowid, path, title, content)
            VALUES (new.id, new.path, new.title, new.content);
        END;

        CREATE TABLE meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """
    )


def _write_meta(conn: sqlite3.Connection, values: dict[str, str]) -> None:
    conn.executemany(
        "INSERT INTO meta(key, value) VALUES(?, ?)",
        values.items(),
    )


def rebuild_index(
    *,
    repo_dir: Path,
    index_db: Path,
    include_extensions: tuple[str, ...],
    max_file_bytes: int,
    chunk_chars: int,
    chunk_overlap_chars: int,
    repo_url: str,
    repo_ref: str,
    repo_commit: str,
    sources: list[IndexSource] | None = None,
    extra_meta: dict[str, str] | None = None,
) -> IndexStats:
    index_db.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = index_db.with_suffix(index_db.suffix + ".tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    conn = sqlite3.connect(tmp_path)
    try:
        _create_schema(conn)
        indexed_files = 0
        indexed_chunks = 0

        active_sources = sources or [IndexSource(root_dir=repo_dir)]
        for source in active_sources:
            source_base = source.root_dir
            if source.source_subpath:
                source_base = source_base / source.source_subpath
            if not source_base.exists():
                continue

            source_base_is_file = source_base.is_file()
            if source_base_is_file:
                files = [source_base]
            else:
                files = sorted(source_base.rglob("*"))
            for file_path in files:
                if not _is_indexable(file_path, include_extensions, max_file_bytes):
                    continue
                text = _read_text(file_path, max_file_bytes)
                if not text.strip():
                    continue

                if source_base_is_file:
                    rel_path = file_path.name
                else:
                    rel_path = file_path.relative_to(source_base).as_posix()
                if source.path_prefix:
                    rel_path = f"{source.path_prefix}/{rel_path}"

                chunks = _split_chunks(text, chunk_chars, chunk_overlap_chars)
                if not chunks:
                    continue

                indexed_files += 1
                for chunk_index, chunk in enumerate(chunks):
                    conn.execute(
                        """
                        INSERT INTO docs(path, title, chunk, content, char_count)
                        VALUES(?, ?, ?, ?, ?)
                        """,
                        (
                            rel_path,
                            rel_path,
                            chunk_index,
                            chunk,
                            len(chunk),
                        ),
                    )
                    indexed_chunks += 1

        indexed_at = datetime.now(timezone.utc).isoformat()
        meta_values = {
            "indexed_at": indexed_at,
            "indexed_files": str(indexed_files),
            "indexed_chunks": str(indexed_chunks),
            "repo_url": repo_url,
            "repo_ref": repo_ref,
            "repo_commit": repo_commit,
        }
        if extra_meta:
            meta_values.update(extra_meta)

        _write_meta(conn, meta_values)
        conn.commit()
    finally:
        conn.close()

    tmp_path.replace(index_db)

    return IndexStats(
        indexed_at=indexed_at,
        indexed_files=indexed_files,
        indexed_chunks=indexed_chunks,
        repo_commit=repo_commit,
    )


def read_meta(index_db: Path) -> dict[str, str]:
    if not index_db.exists():
        return {}
    conn = sqlite3.connect(index_db)
    try:
        rows = conn.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.Error:
        return {}
    finally:
        conn.close()
    return {str(k): str(v) for k, v in rows}


def to_fts_query(query: str) -> str:
    tokens = [token.strip().lower() for token in query.replace("\n", " ").split(" ")]
    cleaned: list[str] = []
    for token in tokens:
        token = "".join(ch for ch in token if ch.isalnum() or ch in {"_", "-"})
        if len(token) < 2:
            continue
        cleaned.append(token)

    if not cleaned:
        return ""

    unique_tokens = list(dict.fromkeys(cleaned))
    return " OR ".join(f'"{token}"*' for token in unique_tokens)


def search_index(index_db: Path, query: str, top_k: int) -> list[dict[str, object]]:
    fts_query = to_fts_query(query)
    if not fts_query:
        return []

    conn = sqlite3.connect(index_db)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT
                d.path,
                d.title,
                d.chunk,
                snippet(docs_fts, 2, '[', ']', '...', 28) AS snippet,
                bm25(docs_fts) AS score
            FROM docs_fts
            JOIN docs d ON d.id = docs_fts.rowid
            WHERE docs_fts MATCH ?
            ORDER BY score
            LIMIT ?
            """,
            (fts_query, top_k),
        ).fetchall()
    finally:
        conn.close()

    return [
        {
            "path": row["path"],
            "title": row["title"],
            "chunk": int(row["chunk"]),
            "snippet": row["snippet"],
            "score": float(row["score"]),
        }
        for row in rows
    ]


def fetch_doc(index_db: Path, path: str, chunk: int | None, max_chars: int) -> dict[str, object]:
    conn = sqlite3.connect(index_db)
    conn.row_factory = sqlite3.Row
    try:
        if chunk is None:
            rows = conn.execute(
                """
                SELECT path, title, chunk, content
                FROM docs
                WHERE path = ?
                ORDER BY chunk
                """,
                (path,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT path, title, chunk, content
                FROM docs
                WHERE path = ? AND chunk = ?
                """,
                (path, chunk),
            ).fetchall()
    finally:
        conn.close()

    if not rows:
        return {"found": False, "path": path, "message": "Document not found in index."}

    total_chunks = len(rows)
    output_chunks: list[dict[str, object]] = []
    total_chars = 0
    truncated = False

    for row in rows:
        content = str(row["content"])
        remaining = max_chars - total_chars
        if remaining <= 0:
            truncated = True
            break

        if len(content) > remaining:
            content = content[:remaining]
            truncated = True

        output_chunks.append(
            {
                "chunk": int(row["chunk"]),
                "content": content,
            }
        )
        total_chars += len(content)

        if truncated:
            break

    return {
        "found": True,
        "path": rows[0]["path"],
        "title": rows[0]["title"],
        "requested_chunk": chunk,
        "returned_chunks": len(output_chunks),
        "total_chunks": total_chunks,
        "truncated": truncated,
        "max_chars": max_chars,
        "chunks": output_chunks,
    }


def list_indexed_files(
    index_db: Path,
    *,
    limit: int,
    offset: int,
    prefix: str | None = None,
) -> dict[str, object]:
    conn = sqlite3.connect(index_db)
    conn.row_factory = sqlite3.Row
    try:
        if prefix:
            like_prefix = f"{prefix.rstrip('/')}/%"
            total = conn.execute(
                """
                SELECT COUNT(*) AS c
                FROM (SELECT DISTINCT path FROM docs WHERE path LIKE ?)
                """,
                (like_prefix,),
            ).fetchone()["c"]
            rows = conn.execute(
                """
                SELECT
                    path,
                    COUNT(*) AS chunk_count,
                    SUM(char_count) AS total_chars
                FROM docs
                WHERE path LIKE ?
                GROUP BY path
                ORDER BY path
                LIMIT ? OFFSET ?
                """,
                (like_prefix, limit, offset),
            ).fetchall()
        else:
            total = conn.execute(
                """
                SELECT COUNT(*) AS c
                FROM (SELECT DISTINCT path FROM docs)
                """
            ).fetchone()["c"]
            rows = conn.execute(
                """
                SELECT
                    path,
                    COUNT(*) AS chunk_count,
                    SUM(char_count) AS total_chars
                FROM docs
                GROUP BY path
                ORDER BY path
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
    finally:
        conn.close()

    return {
        "total_files": int(total),
        "limit": int(limit),
        "offset": int(offset),
        "prefix": prefix or "",
        "files": [
            {
                "path": row["path"],
                "chunk_count": int(row["chunk_count"]),
                "total_chars": int(row["total_chars"] or 0),
            }
            for row in rows
        ],
    }
