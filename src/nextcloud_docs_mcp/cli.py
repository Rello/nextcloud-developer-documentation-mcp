from __future__ import annotations

import argparse
import json
import sys

from .service import DocsService
from .settings import Settings


def _print_json(value: dict[str, object]) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nextcloud OCP docs index CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="Show index health")
    sub.add_parser("sync", help="Sync repo and rebuild index")

    search = sub.add_parser("search", help="Search indexed docs")
    search.add_argument("query")
    search.add_argument("--top-k", type=int, default=5)

    get_doc = sub.add_parser("get", help="Get an indexed document path")
    get_doc.add_argument("path")
    get_doc.add_argument("--chunk", type=int)
    get_doc.add_argument("--max-chars", type=int, default=12000)

    answer = sub.add_parser("answer", help="Answer a docs question")
    answer.add_argument("question")
    answer.add_argument("--top-k", type=int, default=6)

    smoke = sub.add_parser("smoke", help="Run an end-to-end smoke test")
    smoke.add_argument("--query", default="IUser")

    list_files = sub.add_parser("list", help="List indexed file paths")
    list_files.add_argument("--limit", type=int, default=200)
    list_files.add_argument("--offset", type=int, default=0)
    list_files.add_argument("--prefix", default="")

    args = parser.parse_args(argv)

    settings = Settings.from_env()
    service = DocsService(settings)

    if args.command == "health":
        _print_json(service.health())
        return 0

    if args.command == "sync":
        _print_json(service.refresh_index(force_sync=True))
        return 0

    if args.command == "search":
        _print_json(service.search_docs(args.query, top_k=args.top_k))
        return 0

    if args.command == "get":
        _print_json(service.get_doc(args.path, chunk=args.chunk, max_chars=args.max_chars))
        return 0

    if args.command == "answer":
        _print_json(service.answer_docs(args.question, top_k=args.top_k))
        return 0

    if args.command == "list":
        _print_json(
            service.list_indexed_files(
                limit=args.limit,
                offset=args.offset,
                prefix=args.prefix,
            )
        )
        return 0

    if args.command == "smoke":
        sync_info = service.refresh_index(force_sync=True)
        result = service.search_docs(args.query, top_k=3)
        if result.get("count", 0) <= 0:
            print("Smoke test failed: no search results", file=sys.stderr)
            return 1

        first_path = str(result["matches"][0]["path"])
        doc_info = service.get_doc(first_path, chunk=0, max_chars=1200)
        if not doc_info.get("found"):
            print("Smoke test failed: get_doc did not return content", file=sys.stderr)
            return 1

        answer = service.answer_docs(args.query, top_k=3)
        if not answer.get("references"):
            print("Smoke test failed: answer_docs returned no references", file=sys.stderr)
            return 1

        _print_json(
            {
                "sync": sync_info,
                "search_count": result.get("count"),
                "first_doc": first_path,
                "answer_preview": str(answer.get("answer", ""))[:220],
            }
        )
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
