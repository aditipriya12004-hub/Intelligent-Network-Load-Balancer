"""
backend_servers/server.py

A configurable, threaded TCP backend server.

Protocol (line-based):
  Client  →  <message text>\n
  Server  →  <JSON response>\n

Each client connection is handled in its own daemon thread.
The server tracks:
  - total requests handled (thread-safe)
  - active connection count (thread-safe)
  - per-connection logging
"""

import json
import logging
import socket
import threading
import time
from typing import Optional

from backend_servers.config import (
    BACKEND_SERVERS,
    ENCODING,
    LINE_TERMINATOR,
    MAX_MSG_BYTES,
    RECV_TIMEOUT,
    ServerConfig,
)

# ── Module-level logger ───────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)


# ── Backend server class ──────────────────────────────────────────────────────
class BackendServer:
    """
    A threaded TCP server that:
      • Binds to config.host:config.port
      • Accepts concurrent client connections (one thread each)
      • Reads newline-terminated messages
      • Replies with a JSON newline-terminated response
      • Tracks requests and active connections with thread-safe counters
      • Supports graceful shutdown via stop()
    """

    def __init__(self, config: ServerConfig) -> None:
        self.config   = config
        self.logger   = logging.getLogger(config.server_id)

        # Thread-safe counters
        self._lock             = threading.Lock()
        self._total_requests   = 0
        self._active_conns     = 0

        # Control flag
        self._running          = False
        self._server_socket: Optional[socket.socket] = None
        self._accept_thread: Optional[threading.Thread] = None

    # ── Public properties ─────────────────────────────────────────────────────

    @property
    def total_requests(self) -> int:
        with self._lock:
            return self._total_requests

    @property
    def active_connections(self) -> int:
        with self._lock:
            return self._active_conns

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self) -> None:
        """Bind the socket, start listening, and launch the accept loop thread."""
        if self._running:
            self.logger.warning("Server already running — ignoring start().")
            return

        self._server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # Allow quick restart without TIME_WAIT errors
        self._server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server_socket.bind((self.config.host, self.config.port))
        self._server_socket.listen(64)
        # Timeout lets the accept loop check _running regularly
        self._server_socket.settimeout(1.0)

        self._running = True
        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            name=f"{self.config.server_id}-accept",
            daemon=True,
        )
        self._accept_thread.start()
        self.logger.info(
            "Started — listening on %s (weight=%d)",
            self.config.address,
            self.config.weight,
        )

    def stop(self) -> None:
        """Signal the accept loop to exit and close the server socket."""
        if not self._running:
            return
        self._running = False
        if self._server_socket:
            try:
                self._server_socket.close()
            except OSError:
                pass
        if self._accept_thread:
            self._accept_thread.join(timeout=3.0)
        self.logger.info(
            "Stopped — served %d request(s) total.", self._total_requests
        )

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.stop()

    # ── Accept loop ───────────────────────────────────────────────────────────

    def _accept_loop(self) -> None:
        """Run in its own thread; accepts incoming connections."""
        while self._running:
            try:
                client_sock, addr = self._server_socket.accept()
            except socket.timeout:
                # Normal — lets us check _running periodically
                continue
            except OSError:
                # Socket was closed by stop()
                break

            self.logger.info("New connection from %s:%d", *addr)
            with self._lock:
                self._active_conns += 1

            t = threading.Thread(
                target=self._handle_client,
                args=(client_sock, addr),
                name=f"{self.config.server_id}-client-{addr[1]}",
                daemon=True,
            )
            t.start()

    # ── Client handler ────────────────────────────────────────────────────────

    def _handle_client(
        self, client_sock: socket.socket, addr: tuple
    ) -> None:
        """
        Serve a single client connection.

        Protocol:
          Receive a newline-terminated message (up to MAX_MSG_BYTES).
          Send a newline-terminated JSON response.
          Repeat until the client disconnects or times out.
        """
        client_sock.settimeout(RECV_TIMEOUT)
        buffer = b""

        try:
            while self._running:
                # ── Read until newline ─────────────────────────────────────
                try:
                    chunk = client_sock.recv(MAX_MSG_BYTES)
                except socket.timeout:
                    self.logger.debug(
                        "Connection from %s:%d timed out (idle > %.0fs).",
                        *addr, RECV_TIMEOUT,
                    )
                    break
                except OSError as exc:
                    self.logger.debug("Recv error from %s:%d — %s", *addr, exc)
                    break

                if not chunk:
                    # Client closed the connection
                    self.logger.info("Client %s:%d disconnected.", *addr)
                    break

                buffer += chunk

                # Process every complete line in the buffer
                while LINE_TERMINATOR.encode(ENCODING) in buffer:
                    line, buffer = buffer.split(
                        LINE_TERMINATOR.encode(ENCODING), 1
                    )
                    message = line.decode(ENCODING, errors="replace").strip()
                    if not message:
                        continue

                    self.logger.info(
                        "Request from %s:%d — %r", *addr, message
                    )
                    with self._lock:
                        self._total_requests += 1
                        req_number = self._total_requests

                    response = self._build_response(message, req_number, addr)
                    try:
                        client_sock.sendall(
                            (response + LINE_TERMINATOR).encode(ENCODING)
                        )
                    except OSError as exc:
                        self.logger.warning(
                            "Send error to %s:%d — %s", *addr, exc
                        )
                        return  # Exit handler on send failure

        finally:
            try:
                client_sock.close()
            except OSError:
                pass
            with self._lock:
                self._active_conns -= 1
            self.logger.info(
                "Handler closed for %s:%d — active=%d, total=%d",
                *addr,
                self._active_conns,
                self._total_requests,
            )

    # ── Response builder ──────────────────────────────────────────────────────

    def _build_response(
        self, message: str, req_number: int, addr: tuple
    ) -> str:
        """Return a JSON-encoded response string (no trailing newline)."""
        payload = {
            "server_id":       self.config.server_id,
            "address":         self.config.address,
            "weight":          self.config.weight,
            "request_number":  req_number,
            "echo":            message,
            "active_conns":    self.active_connections,
            "timestamp":       time.strftime("%Y-%m-%dT%H:%M:%S"),
            "client":          f"{addr[0]}:{addr[1]}",
        }
        return json.dumps(payload)

    # ── Stats ─────────────────────────────────────────────────────────────────

    def stats(self) -> dict:
        """Return a snapshot of the server's current statistics."""
        with self._lock:
            return {
                "server_id":      self.config.server_id,
                "address":        self.config.address,
                "weight":         self.config.weight,
                "running":        self._running,
                "total_requests": self._total_requests,
                "active_conns":   self._active_conns,
            }

    def __repr__(self) -> str:
        s = self.stats()
        return (
            f"BackendServer({s['server_id']!r}, {s['address']!r}, "
            f"running={s['running']}, reqs={s['total_requests']})"
        )


# ── Convenience factory ───────────────────────────────────────────────────────

def create_all_servers() -> list:
    """Instantiate a BackendServer for every entry in BACKEND_SERVERS."""
    return [BackendServer(cfg) for cfg in BACKEND_SERVERS]


# ── CLI entry-point ───────────────────────────────────────────────────────────

def _run_all() -> None:
    """
    Start all three backend servers and block until Ctrl-C.
    Usage:
        python -m backend_servers.server
    """
    servers = create_all_servers()
    for srv in servers:
        srv.start()

    print(
        "\n[backend_servers] All servers running. Press Ctrl-C to stop.\n"
        + "\n".join(f"  • {srv.config.server_id}  →  {srv.config.address}" for srv in servers)
        + "\n"
    )

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[backend_servers] Shutting down …")
    finally:
        for srv in servers:
            srv.stop()
        print("[backend_servers] All servers stopped.")


if __name__ == "__main__":
    _run_all()
