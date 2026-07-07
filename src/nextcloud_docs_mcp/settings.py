from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import re
from urllib.parse import urlparse

DEFAULT_INCLUDE_EXTENSIONS = (
    ".md",
    ".php",
    ".rst",
    ".txt",
    ".yml",
    ".yaml",
    ".json",
    ".js",
    ".ts",
    ".vue",
    ".css",
    ".scss",
)
DEFAULT_MAX_FILE_BYTES = 3_000_000
DEFAULT_CHUNK_CHARS = 1_800
DEFAULT_CHUNK_OVERLAP_CHARS = 220


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _split_source_urls(raw: str) -> list[str]:
    lines = [line.strip() for line in raw.splitlines()]
    normalized = []
    for line in lines:
        if not line:
            continue
        normalized.extend(part.strip() for part in line.split(",") if part.strip())
    return normalized


def _sanitize_slug(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", value).strip("-._").lower()
    return slug or "source"


def _parse_source_url(url: str) -> tuple[str, str, str]:
    """
    Supports:
    - repository URL (indexes full repo recursively)
      https://github.com/org/repo
    - tree URL (indexes the tree subpath recursively)
      https://github.com/org/repo/tree/<ref>/<subpath>
    - blob URL (indexes a specific file)
      https://github.com/org/repo/blob/<ref>/<subpath>
    """
    parsed = urlparse(url)
    parts = [part for part in parsed.path.strip("/").split("/") if part]

    if len(parts) >= 5 and parts[2] in {"tree", "blob"}:
        repo_url = f"{parsed.scheme}://{parsed.netloc}/{parts[0]}/{parts[1]}"
        repo_ref = parts[3]
        repo_subpath = "/".join(parts[4:])
        return repo_url, repo_ref, repo_subpath

    return url, "", ""


@dataclass(frozen=True, slots=True)
class SourceTarget:
    source_url: str
    repo_url: str
    repo_ref: str
    repo_subpath: str
    repo_dir: Path
    path_prefix: str


@dataclass(slots=True)
class Settings:
    source_targets: tuple[SourceTarget, ...]
    index_db: Path
    include_extensions: tuple[str, ...]
    max_file_bytes: int
    chunk_chars: int
    chunk_overlap_chars: int
    auto_sync: bool
    preload_index: bool
    sync_interval_minutes: int

    @classmethod
    def from_env(cls) -> "Settings":
        index_db = Path(os.getenv("OCP_INDEX_DB", "/data/index.db"))
        source_base_dir = Path(os.getenv("DOC_SOURCE_BASE_DIR", "/data/sources"))

        raw_urls = os.getenv("DOC_SOURCE_URLS", "").strip()
        if not raw_urls:
            raise ValueError(
                "DOC_SOURCE_URLS is required. Configure source URLs in environment (for example via docker-compose)."
            )
        source_urls = _split_source_urls(raw_urls)

        include_extensions_raw = os.getenv("OCP_INCLUDE_EXTENSIONS")
        if include_extensions_raw:
            include_extensions = tuple(
                f".{token.strip().lower().lstrip('.')}"
                for token in include_extensions_raw.split(",")
                if token.strip()
            )
        else:
            include_extensions = DEFAULT_INCLUDE_EXTENSIONS

        targets: list[SourceTarget] = []
        repo_dir_cache: dict[tuple[str, str], Path] = {}
        used_prefixes: set[str] = set()

        for url in source_urls:
            repo_url, repo_ref, repo_subpath = _parse_source_url(url)
            key = (repo_url, repo_ref)
            if key not in repo_dir_cache:
                seed = f"{repo_url}::{repo_ref}"
                digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:10]
                parsed = urlparse(repo_url)
                repo_name = parsed.path.strip("/").split("/")[-1] if parsed.path else "repo"
                slug = _sanitize_slug(repo_name)
                repo_dir_cache[key] = source_base_dir / f"{slug}-{digest}"

            if repo_subpath:
                base_prefix = _sanitize_slug(repo_subpath.split("/")[-1])
            else:
                parsed_repo = urlparse(repo_url)
                base_prefix = _sanitize_slug(parsed_repo.path.strip("/").split("/")[-1])

            prefix = base_prefix
            n = 2
            while prefix in used_prefixes:
                prefix = f"{base_prefix}-{n}"
                n += 1
            used_prefixes.add(prefix)

            targets.append(
                SourceTarget(
                    source_url=url,
                    repo_url=repo_url,
                    repo_ref=repo_ref,
                    repo_subpath=repo_subpath,
                    repo_dir=repo_dir_cache[key],
                    path_prefix=prefix,
                )
            )

        if not targets:
            raise ValueError("DOC_SOURCE_URLS must contain at least one source URL")

        return cls(
            source_targets=tuple(targets),
            index_db=index_db,
            include_extensions=include_extensions,
            max_file_bytes=_env_int("OCP_MAX_FILE_BYTES", DEFAULT_MAX_FILE_BYTES),
            chunk_chars=_env_int("OCP_CHUNK_CHARS", DEFAULT_CHUNK_CHARS),
            chunk_overlap_chars=_env_int("OCP_CHUNK_OVERLAP_CHARS", DEFAULT_CHUNK_OVERLAP_CHARS),
            auto_sync=_env_bool("AUTO_SYNC", True),
            preload_index=_env_bool("PRELOAD_INDEX", True),
            sync_interval_minutes=_env_int("SYNC_INTERVAL_MINUTES", 360),
        )
