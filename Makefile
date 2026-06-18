.PHONY: build test smoke protocol-smoke cl-protocol-smoke health sync search answer

build:
	docker compose build mcp

test:
	docker compose run --rm test

smoke:
	docker compose run --rm smoke

protocol-smoke:
	docker compose run --rm protocol-smoke

cl-protocol-smoke:
	docker compose run --rm cl-protocol-smoke

health:
	docker compose run --rm smoke python -m nextcloud_docs_mcp.cli health

sync:
	docker compose run --rm smoke python -m nextcloud_docs_mcp.cli sync

search:
	docker compose run --rm smoke python -m nextcloud_docs_mcp.cli search "IUser"

answer:
	docker compose run --rm smoke python -m nextcloud_docs_mcp.cli answer "How can I use IUser?"
