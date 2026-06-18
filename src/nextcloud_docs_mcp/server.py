from __future__ import annotations

import logging
import os

from mcp.server.fastmcp import FastMCP

from .service import DocsService, ServiceError
from .settings import Settings


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("nextcloud_docs_mcp")


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


settings = Settings.from_env()
service = DocsService(settings)
mcp_transport = os.getenv("MCP_TRANSPORT", "streamable-http").strip().lower()
mcp_host = os.getenv("MCP_HOST", "0.0.0.0").strip() or "0.0.0.0"
mcp_port = _env_int("MCP_PORT", 8000)
mcp_streamable_http_path = (
    os.getenv("MCP_STREAMABLE_HTTP_PATH", "/nextcloud-developer-documentation-mcp").strip()
    or "/nextcloud-developer-documentation-mcp"
)

mcp = FastMCP(
    name="Nextcloud Developer Documentation MCP",
    instructions=(
        "Provides indexed documentation and API definitions from configured source URLs. "
        "Use search_docs for retrieval, get_doc for full chunks, and answer_docs for concise responses with references."
    ),
    host=mcp_host,
    port=mcp_port,
    streamable_http_path=mcp_streamable_http_path,
)


@mcp.tool()
def refresh_index() -> dict[str, object]:
    """Fetch latest OCP repo state and rebuild the documentation index."""
    return service.refresh_index(force_sync=True)


@mcp.tool()
def search_docs(query: str, top_k: int = 5) -> dict[str, object]:
    """Search indexed Nextcloud OCP docs and return top matches."""
    if not query.strip():
        return {"query": query, "count": 0, "matches": []}
    return service.search_docs(query=query, top_k=top_k)


@mcp.tool()
def get_doc(path: str, chunk: int | None = None, max_chars: int = 12_000) -> dict[str, object]:
    """Fetch one indexed document by path, optionally restricted to a single chunk."""
    return service.get_doc(path=path, chunk=chunk, max_chars=max_chars)


@mcp.tool()
def answer_docs(question: str, top_k: int = 6) -> dict[str, object]:
    """Answer a question using indexed OCP docs and include references."""
    if not question.strip():
        return {"question": question, "answer": "Question is empty.", "references": []}
    return service.answer_docs(question=question, top_k=top_k)


@mcp.tool()
def docs_health() -> dict[str, object]:
    """Return repository/index health and metadata."""
    return service.health()


@mcp.tool()
def list_indexed_files(
    limit: int = 200, offset: int = 0, prefix: str | None = None
) -> dict[str, object]:
    """List indexed files for validation, with pagination and optional path prefix filter."""
    return service.list_indexed_files(limit=limit, offset=offset, prefix=prefix)


def main() -> None:
    try:
        logger.info("Refreshing source URLs before MCP startup...")
        result = service.refresh_index(force_sync=True)
        logger.info(
            "Indexed files=%s chunks=%s commit=%s",
            result.get("indexed_files"),
            result.get("indexed_chunks"),
            result.get("repo_commit"),
        )
    except ServiceError as exc:
        logger.error("Startup refresh failed: %s", exc)
        raise SystemExit(1) from exc

    transport = mcp_transport
    if transport not in {"stdio", "sse", "streamable-http"}:
        transport = "streamable-http"
    mcp.run(transport=transport)


if __name__ == "__main__":
    main()
