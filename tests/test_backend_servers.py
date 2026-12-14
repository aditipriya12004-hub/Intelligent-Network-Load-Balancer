"""
tests/test_backend_servers.py

Unit tests for Phase 1 — backend TCP servers.
Tests cover:
  - ServerConfig construction and helpers (config.py)
  - BackendServer lifecycle (start / stop)
  - Single-request round-trip over a real TCP socket
  - Concurrent connections
  - Response JSON structure
  - Request counter accuracy
  - Active-connection counter
  - Clean shutdown
"""

import json
import socket
import threading
import time
import unittest

from backend_servers.config import (
    BACKEND_SERVERS,
    ENCODING,
    LINE_TERMINATOR,
    ServerConfig,
    get_all_configs,
    get_server_config,
)
from backend_servers.server import BackendServer, create_all_servers


# ── Helpers ───────────────────────────────────────────────────────────────────

def _send_recv(host: str, port: int, message: str, timeout: float = 5.0) -> dict:
    """
    Open a TCP connection, send *message* (newline-terminated),
    read the response line, and return the parsed JSON dict.
    """
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.sendall((message + LINE_TERMINATOR).encode(ENCODING))
        data = b""
        while LINE_TERMINATOR.encode(ENCODING) not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        line = data.split(LINE_TERMINATOR.encode(ENCODING))[0]
        return json.loads(line.decode(ENCODING))


# ── Config tests ──────────────────────────────────────────────────────────────

class TestServerConfig(unittest.TestCase):

    def test_three_servers_defined(self):
        self.assertEqual(len(BACKEND_SERVERS), 3)

    def test_server_ids(self):
        ids = [cfg.server_id for cfg in BACKEND_SERVERS]
        self.assertEqual(ids, ["server-1", "server-2", "server-3"])

    def test_ports(self):
        ports = [cfg.port for cfg in BACKEND_SERVERS]
        self.assertEqual(ports, [8001, 8002, 8003])

    def test_weights(self):
        weights = [cfg.weight for cfg in BACKEND_SERVERS]
        self.assertEqual(weights, [3, 2, 1])

    def test_host_is_loopback(self):
        for cfg in BACKEND_SERVERS:
            self.assertEqual(cfg.host, "127.0.0.1")

    def test_address_derived(self):
        cfg = ServerConfig(server_id="x", host="127.0.0.1", port=9999, weight=1)
        self.assertEqual(cfg.address, "127.0.0.1:9999")

    def test_get_server_config_ok(self):
        cfg = get_server_config("server-2")
        self.assertEqual(cfg.port, 8002)
        self.assertEqual(cfg.weight, 2)

    def test_get_server_config_missing(self):
        with self.assertRaises(KeyError):
            get_server_config("does-not-exist")

    def test_get_all_configs_returns_copy(self):
        a = get_all_configs()
        b = get_all_configs()
        self.assertEqual(len(a), 3)
        # Modifying the returned list must not corrupt the module state
        a.clear()
        self.assertEqual(len(get_all_configs()), 3)

    def test_create_all_servers_count(self):
        servers = create_all_servers()
        self.assertEqual(len(servers), 3)
        for srv in servers:
            self.assertIsInstance(srv, BackendServer)


# ── BackendServer unit tests (no network) ────────────────────────────────────

class TestBackendServerUnit(unittest.TestCase):

    def setUp(self):
        cfg = ServerConfig(server_id="test-srv", host="127.0.0.1", port=19001, weight=1)
        self.server = BackendServer(cfg)

    def test_initial_counters(self):
        self.assertEqual(self.server.total_requests, 0)
        self.assertEqual(self.server.active_connections, 0)

    def test_not_running_initially(self):
        self.assertFalse(self.server._running)

    def test_stats_shape(self):
        s = self.server.stats()
        for key in ("server_id", "address", "weight", "running",
                    "total_requests", "active_conns"):
            self.assertIn(key, s)

    def test_repr(self):
        r = repr(self.server)
        self.assertIn("test-srv", r)

    def test_double_stop_is_safe(self):
        # stop() on a never-started server must not raise
        self.server.stop()
        self.server.stop()


# ── Integration tests (real TCP sockets, ephemeral ports) ─────────────────────

class TestBackendServerIntegration(unittest.TestCase):

    PORT = 19100   # Ephemeral test port, away from production 8001-8003

    def setUp(self):
        cfg = ServerConfig(
            server_id="integ-srv", host="127.0.0.1",
            port=self.PORT, weight=2
        )
        self.server = BackendServer(cfg)
        self.server.start()
        # Give the accept thread a moment to be ready
        time.sleep(0.05)

    def tearDown(self):
        self.server.stop()

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def test_server_is_running(self):
        self.assertTrue(self.server._running)

    def test_server_accepts_connection(self):
        with socket.create_connection(("127.0.0.1", self.PORT), timeout=3):
            pass  # Just connecting must not raise

    # ── Single request round-trip ─────────────────────────────────────────────

    def test_single_request_response_shape(self):
        resp = _send_recv("127.0.0.1", self.PORT, "hello")
        self.assertEqual(resp["server_id"], "integ-srv")
        self.assertEqual(resp["echo"], "hello")
        self.assertEqual(resp["weight"], 2)
        self.assertIn("request_number", resp)
        self.assertIn("timestamp", resp)
        self.assertIn("client", resp)

    def test_request_counter_increments(self):
        _send_recv("127.0.0.1", self.PORT, "ping")
        _send_recv("127.0.0.1", self.PORT, "ping")
        _send_recv("127.0.0.1", self.PORT, "ping")
        # Give the server a tick to record the last request
        time.sleep(0.05)
        self.assertEqual(self.server.total_requests, 3)

    def test_response_is_valid_json(self):
        resp = _send_recv("127.0.0.1", self.PORT, "json-check")
        self.assertIsInstance(resp, dict)

    def test_echo_field_matches_message(self):
        msg = "unique-message-xyz"
        resp = _send_recv("127.0.0.1", self.PORT, msg)
        self.assertEqual(resp["echo"], msg)

    def test_multiple_messages_same_connection(self):
        """Send two messages on one persistent connection."""
        with socket.create_connection(("127.0.0.1", self.PORT), timeout=5) as sock:
            for i in range(2):
                sock.sendall(f"msg-{i}\n".encode(ENCODING))
                data = b""
                while b"\n" not in data:
                    data += sock.recv(4096)
                resp = json.loads(data.split(b"\n")[0])
                self.assertEqual(resp["echo"], f"msg-{i}")

    # ── Concurrent connections ────────────────────────────────────────────────

    def test_concurrent_connections(self):
        """
        Open N simultaneous connections, send one request each, and verify
        all responses come back with the correct server_id.
        """
        N = 5
        results = []
        errors  = []

        def worker():
            try:
                r = _send_recv("127.0.0.1", self.PORT, "concurrent")
                results.append(r)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(N)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        self.assertEqual(len(errors), 0, f"Errors in workers: {errors}")
        self.assertEqual(len(results), N)
        for r in results:
            self.assertEqual(r["server_id"], "integ-srv")

    def test_total_requests_after_concurrent(self):
        N = 4
        threads = [
            threading.Thread(
                target=_send_recv,
                args=("127.0.0.1", self.PORT, "conc")
            )
            for _ in range(N)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        time.sleep(0.1)
        self.assertEqual(self.server.total_requests, N)

    # ── Shutdown ──────────────────────────────────────────────────────────────

    def test_stop_sets_running_false(self):
        self.server.stop()
        self.assertFalse(self.server._running)

    def test_port_free_after_stop(self):
        """After stop(), the port must be reusable immediately."""
        self.server.stop()
        time.sleep(0.1)
        # If SO_REUSEADDR is set correctly this should not raise
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", self.PORT))


# ── Context-manager tests ────────────────────────────────────────────────────

class TestBackendServerContextManager(unittest.TestCase):

    PORT = 19200

    def test_context_manager_starts_and_stops(self):
        cfg = ServerConfig(
            server_id="ctx-srv", host="127.0.0.1",
            port=self.PORT, weight=1
        )
        with BackendServer(cfg) as srv:
            self.assertTrue(srv._running)
            resp = _send_recv("127.0.0.1", self.PORT, "ctx-test")
            self.assertEqual(resp["server_id"], "ctx-srv")
        self.assertFalse(srv._running)


if __name__ == "__main__":
    unittest.main(verbosity=2)

