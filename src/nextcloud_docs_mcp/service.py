from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import json
import threading

from .indexer import (
    IndexSource,
    IndexStats,
    fetch_doc,
    list_indexed_files,
    read_meta,
    rebuild_index,
    search_index,
)
from .repo import RepoSyncError, current_commit, sync_repo
from .settings import Settings


class ServiceError(RuntimeError):
    pass


class DocsService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()

    def _index_exists(self) -> bool:
        return self.settings.index_db.exists()

    def _index_is_stale(self) -> bool:
        meta = read_meta(self.settings.index_db)
        indexed_at = meta.get("indexed_at")
        if not indexed_at:
            return True
        try:
            timestamp = datetime.fromisoformat(indexed_at)
        except ValueError:
            return True

        elapsed = datetime.now(timezone.utc) - timestamp
        return elapsed.total_seconds() >= self.settings.sync_interval_minutes * 60

    def ensure_index(self) -> None:
        if not self._index_exists():
            self.refresh_index(force_sync=self.settings.auto_sync)
            return

        if self.settings.auto_sync and self._index_is_stale():
            self.refresh_index(force_sync=True)

    def refresh_index(self, force_sync: bool = True) -> dict[str, object]:
        with self._lock:
            commit_by_target: dict[str, str] = {}
            seen_repos: dict[tuple[str, str], str] = {}

            for target in self.settings.source_targets:
                key = (target.repo_url, target.repo_ref)
                if key in seen_repos:
                    commit_by_target[target.path_prefix] = seen_repos[key]
                    continue

                if force_sync:
                    try:
                        sync_state = sync_repo(
                            repo_url=target.repo_url,
                            repo_ref=target.repo_ref,
                            repo_dir=target.repo_dir,
                        )
                    except RepoSyncError as exc:
                        raise ServiceError(str(exc)) from exc
                    commit = sync_state.commit
                else:
                    commit = current_commit(target.repo_dir)

                if not commit:
                    raise ServiceError(
                        f"Cannot build index because repository is missing at {target.repo_dir}"
                    )

                seen_repos[key] = commit
                commit_by_target[target.path_prefix] = commit

            sources: list[IndexSource] = []
            for target in self.settings.source_targets:
                sources.append(
                    IndexSource(
                        root_dir=target.repo_dir,
                        source_subpath=target.repo_subpath,
                        path_prefix=target.path_prefix,
                    )
                )

            primary = self.settings.source_targets[0]
            primary_commit = commit_by_target.get(primary.path_prefix, "")
            sources_meta = [
                {
                    "url": target.source_url,
                    "repo_url": target.repo_url,
                    "repo_ref": target.repo_ref,
                    "repo_subpath": target.repo_subpath,
                    "path_prefix": target.path_prefix,
                    "repo_commit": commit_by_target.get(target.path_prefix, ""),
                }
                for target in self.settings.source_targets
            ]

            stats: IndexStats = rebuild_index(
                repo_dir=primary.repo_dir,
                index_db=self.settings.index_db,
                include_extensions=self.settings.include_extensions,
                max_file_bytes=self.settings.max_file_bytes,
                chunk_chars=self.settings.chunk_chars,
                chunk_overlap_chars=self.settings.chunk_overlap_chars,
                repo_url=primary.repo_url,
                repo_ref=primary.repo_ref,
                repo_commit=primary_commit,
                sources=sources,
                extra_meta={
                    "source_urls": json.dumps([target.source_url for target in self.settings.source_targets]),
                    "source_targets": json.dumps(sources_meta),
                    "source_count": str(len(self.settings.source_targets)),
                },
            )

            return {
                "ok": True,
                "repo_commit": stats.repo_commit,
                "indexed_at": stats.indexed_at,
                "indexed_files": stats.indexed_files,
                "indexed_chunks": stats.indexed_chunks,
                "sources": sources_meta,
                "index_db": str(self.settings.index_db),
            }

    def search_docs(self, query: str, top_k: int = 5) -> dict[str, object]:
        self.ensure_index()
        top_k = max(1, min(int(top_k), 25))

        matches = search_index(self.settings.index_db, query, top_k)
        meta = read_meta(self.settings.index_db)
        return {
            "query": query,
            "top_k": top_k,
            "count": len(matches),
            "repo_commit": meta.get("repo_commit", ""),
            "indexed_at": meta.get("indexed_at", ""),
            "matches": matches,
        }

    def get_doc(self, path: str, chunk: int | None = None, max_chars: int = 12_000) -> dict[str, object]:
        self.ensure_index()
        bounded_max_chars = max(200, min(int(max_chars), 120_000))
        result = fetch_doc(
            index_db=self.settings.index_db,
            path=path,
            chunk=chunk,
            max_chars=bounded_max_chars,
        )
        meta = read_meta(self.settings.index_db)
        result["repo_commit"] = meta.get("repo_commit", "")
        result["indexed_at"] = meta.get("indexed_at", "")
        return result

    def answer_docs(self, question: str, top_k: int = 6) -> dict[str, object]:
        self.ensure_index()
        matches = search_index(self.settings.index_db, question, max(1, min(int(top_k), 10)))

        if not matches:
            return {
                "question": question,
                "answer": "No relevant documentation excerpts were found in the current index.",
                "references": [],
            }

        highlights = []
        for item in matches[:3]:
            snippet = str(item["snippet"]).replace("[", "").replace("]", "")
            highlights.append(
                f"{snippet} (source: {item['path']} chunk {item['chunk']})"
            )

        answer = (
            "Relevant excerpts were found. "
            "Use the references for exact API details and signatures.\n"
            + "\n".join(f"- {line}" for line in highlights)
        )

        meta = read_meta(self.settings.index_db)
        return {
            "question": question,
            "answer": answer,
            "repo_commit": meta.get("repo_commit", ""),
            "indexed_at": meta.get("indexed_at", ""),
            "references": [
                {
                    "path": item["path"],
                    "chunk": item["chunk"],
                    "score": item["score"],
                    "snippet": item["snippet"],
                }
                for item in matches
            ],
        }

    def list_indexed_files(
        self, limit: int = 200, offset: int = 0, prefix: str | None = None
    ) -> dict[str, object]:
        self.ensure_index()
        bounded_limit = max(1, min(int(limit), 2000))
        bounded_offset = max(0, int(offset))
        normalized_prefix = (prefix or "").strip()
        result = list_indexed_files(
            self.settings.index_db,
            limit=bounded_limit,
            offset=bounded_offset,
            prefix=normalized_prefix or None,
        )
        meta = read_meta(self.settings.index_db)
        result["repo_commit"] = meta.get("repo_commit", "")
        result["indexed_at"] = meta.get("indexed_at", "")
        return result

    def health(self) -> dict[str, object]:
        has_index = self._index_exists()
        meta = read_meta(self.settings.index_db) if has_index else {}
        source_urls_raw = meta.get("source_urls", "[]")
        try:
            source_urls = json.loads(source_urls_raw)
        except json.JSONDecodeError:
            source_urls = []

        return {
            "has_index": has_index,
            "source_count": len(self.settings.source_targets),
            "sources": [target.source_url for target in self.settings.source_targets],
            "indexed_source_urls": source_urls,
            "index_db": str(self.settings.index_db),
            "repo_commit": meta.get("repo_commit", ""),
            "indexed_at": meta.get("indexed_at", ""),
            "indexed_files": int(meta.get("indexed_files", "0")),
            "indexed_chunks": int(meta.get("indexed_chunks", "0")),
        }
