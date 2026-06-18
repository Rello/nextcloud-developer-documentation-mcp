from __future__ import annotations

import json
import subprocess
import sys
import threading
from typing import Iterable, Literal

TransportMode = Literal["jsonl", "content-length"]


def _iter_client_messages(stdin_buffer) -> Iterable[tuple[TransportMode, dict[str, object]]]:
    # Determine framing from the first non-empty line we actually receive.
    while True:
        first_line = stdin_buffer.readline()
        if not first_line:
            return
        if not first_line.strip():
            continue

        if first_line.lstrip().lower().startswith(b"content-length:"):
            mode: TransportMode = "content-length"
            pending_line: bytes | None = first_line
            break

        mode = "jsonl"
        pending_line = first_line
        break

    if mode == "jsonl":
        while True:
            line = pending_line if pending_line is not None else stdin_buffer.readline()
            pending_line = None
            if not line:
                return
            payload = line.strip()
            if not payload:
                continue
            try:
                message = json.loads(payload.decode("utf-8"))
            except json.JSONDecodeError:
                continue
            if isinstance(message, dict):
                yield mode, message
        return

    pending_header = pending_line
    while True:
        headers: dict[str, str] = {}
        while True:
            line = pending_header if pending_header is not None else stdin_buffer.readline()
            pending_header = None
            if not line:
                return
            if line in (b"\r\n", b"\n"):
                break

            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            key, sep, value = text.partition(":")
            if not sep:
                continue
            headers[key.lower().strip()] = value.strip()

        length_raw = headers.get("content-length")
        if not length_raw:
            continue

        try:
            length = int(length_raw)
        except ValueError:
            continue
        if length <= 0:
            continue

        body = stdin_buffer.read(length)
        if len(body) != length:
            return

        try:
            message = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError:
            continue
        if isinstance(message, dict):
            yield mode, message


class _ClientWriter:
    def __init__(self, stdout_buffer):
        self._stdout_buffer = stdout_buffer
        self._mode: TransportMode | None = None
        self._lock = threading.Lock()
        self._mode_ready = threading.Event()

    def set_mode(self, mode: TransportMode) -> None:
        with self._lock:
            if self._mode is None:
                self._mode = mode
                self._mode_ready.set()

    def send(self, message: dict[str, object]) -> None:
        if not self._mode_ready.wait(timeout=30):
            return

        payload = json.dumps(message, separators=(",", ":")).encode("utf-8")
        with self._lock:
            if self._mode == "jsonl":
                self._stdout_buffer.write(payload + b"\n")
            else:
                header = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii")
                self._stdout_buffer.write(header + payload)
            self._stdout_buffer.flush()


def _child_to_client(child_stdout, writer: _ClientWriter) -> None:
    while True:
        line = child_stdout.readline()
        if not line:
            return

        payload = line.strip()
        if not payload:
            continue

        try:
            message = json.loads(payload.decode("utf-8"))
        except json.JSONDecodeError:
            continue

        if isinstance(message, dict):
            writer.send(message)


def main() -> int:
    child = subprocess.Popen(
        [sys.executable, "-m", "nextcloud_docs_mcp.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=sys.stderr,
        text=False,
    )

    if child.stdin is None or child.stdout is None:
        return 1

    writer = _ClientWriter(sys.stdout.buffer)
    pump_thread = threading.Thread(
        target=_child_to_client,
        args=(child.stdout, writer),
        daemon=True,
    )
    pump_thread.start()

    try:
        for mode, message in _iter_client_messages(sys.stdin.buffer):
            writer.set_mode(mode)
            encoded = json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"
            child.stdin.write(encoded)
            child.stdin.flush()
    finally:
        try:
            child.stdin.close()
        except Exception:
            pass

    pump_thread.join(timeout=1.0)

    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)

    return int(child.returncode or 0)


if __name__ == "__main__":
    raise SystemExit(main())
