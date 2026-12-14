"""
tests/test_proxy.py

Integration tests for Phase 2 — TCP reverse proxy.

Each test class that makes real TCP connections starts:
  • three BackendServer instances (on ports 19301, 19302, 19303)
  • one ProxyServer instance (on port 19400)

All ports are well clear of the production range (8001–8003 / 9000)
so tests can run independently of a live deployment.
"""

import json
import socket
import threading
import time
import unittest

from backend_servers.config import ENCODING, LINE_TERMINATOR, ServerConfig
from backend_servers.server import BackendServer
from load_balancer.connection_manager import ConnectionManager
from load_balancer.proxy import ProxyServer, RoundRobinSelector


# ── Helpers ───────────────────────────────────────────────────────────────────

def _send_recv(host: str, port: int, message: str, timeout: float = 5.0) -> dict:
    NL = LINE_TERMINATOR.encode(ENCODING)
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.sendall((message + LINE_TERMINATOR).encode(ENCODING))
        data = b""
        while NL not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        return json.loads(data.split(NL)[0].decode(ENCODING))


def _send_recv_raw(host: str, port: int, message: str, timeout: float = 5.0) -> str:
    """Return the raw response string (not parsed as JSON)."""
    NL = LINE_TERMINATOR.encode(ENCODING)
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.sendall((message + LINE_TERMINATOR).encode(ENCODING))
        data = b""
        while NL not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        return data.split(NL)[0].decode(ENCODING)


# ── ConnectionManager unit tests ──────────────────────────────────────────────

class TestConnectionManager(unittest.TestCase):

    def _mgr(self):
        return ConnectionManager(["s1", "s2", "s3"])

    def test_initial_state(self):
        m = self._mgr()
        self.assertEqual(m.total_requests, 0)
        self.assertEqual(m.active_connections, 0)

    def test_connection_lifecycle(self):
        m = self._mgr()
        m.connection_opened()
        m.connection_opened()
        self.assertEqual(m.active_connections, 2)
        m.connection_closed()
        self.assertEqual(m.active_connections, 1)
        m.connection_closed()
        self.assertEqual(m.active_connections, 0)

    def test_connection_closed_never_goes_negative(self):
        m = self._mgr()
        m.connection_closed()   # should not raise or go below 0
        self.assertEqual(m.active_connections, 0)

    def test_record_request(self):
        m = self._mgr()
        m.record_request("s1")
        m.record_request("s1")
        m.record_request("s2")
        self.assertEqual(m.total_requests, 3)
        ps = m.per_server_requests()
        self.assertEqual(ps["s1"], 2)
        self.assertEqual(ps["s2"], 1)
        self.assertEqual(ps["s3"], 0)

    def test_record_unknown_server_does_not_crash(self):
        m = self._mgr()
        m.record_request("unknown")   # should not raise
        self.assertEqual(m.total_requests, 1)

    def test_per_server_requests_is_copy(self):
        m = self._mgr()
        ps = m.per_server_requests()
        ps["s1"] = 9999
        self.assertEqual(m.per_server_requests()["s1"], 0)

    def test_snapshot_shape(self):
        m = self._mgr()
        s = m.snapshot()
        for key in ("total_requests", "active_conns",
                    "per_server_reqs", "uptime_seconds"):
            self.assertIn(key, s)

    def test_thread_safe_counters(self):
        m = self._mgr()
        N = 100

        def worker():
            for _ in range(N):
                m.record_request("s1")

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(m.total_requests, 5 * N)
        self.assertEqual(m.per_server_requests()["s1"], 5 * N)


# ── RoundRobinSelector unit tests ─────────────────────────────────────────────

class TestRoundRobinSelector(unittest.TestCase):

    def _selector(self, n=3):
        servers = [
            ServerConfig(server_id=f"s{i}", host="127.0.0.1",
                         port=9000 + i, weight=1)
            for i in range(1, n + 1)
        ]
        return RoundRobinSelector(servers)

    def test_cycles_through_all_servers(self):
        sel = self._selector(3)
        seen = [sel.next().server_id for _ in range(6)]
        self.assertEqual(seen, ["s1", "s2", "s3", "s1", "s2", "s3"])

    def test_single_server_always_returned(self):
        sel = self._selector(1)
        for _ in range(5):
            self.assertEqual(sel.next().server_id, "s1")

    def test_empty_raises(self):
        with self.assertRaises(ValueError):
            RoundRobinSelector([])

    def test_thread_safe_distribution(self):
        """Under concurrent access the distribution must stay balanced."""
        sel = self._selector(3)
        counts = {"s1": 0, "s2": 0, "s3": 0}
        lock   = threading.Lock()
        N      = 300

        def worker():
            for _ in range(N // 3):
                sid = sel.next().server_id
                with lock:
                    counts[sid] += 1

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        total = sum(counts.values())
        self.assertEqual(total, N)
        # Each server should have received exactly N/3 requests
        for sid, cnt in counts.items():
            self.assertEqual(cnt, N // 3, f"{sid} got {cnt}, expected {N // 3}")


# ── Full integration: backends + proxy ────────────────────────────────────────

BPORTS = [19301, 19302, 19303]   # test backend ports
PPORT  = 19400                   # test proxy port


def _make_test_servers():
    cfgs = [
        ServerConfig(server_id=f"test-s{i+1}", host="127.0.0.1",
                     port=BPORTS[i], weight=3 - i)
        for i in range(3)
    ]
    return [BackendServer(c) for c in cfgs], cfgs


class TestProxyIntegration(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.backend_servers, cls.backend_cfgs = _make_test_servers()
        for s in cls.backend_servers:
            s.start()

        cls.proxy = ProxyServer(
            host="127.0.0.1",
            port=PPORT,
            servers=cls.backend_cfgs,
        )
        cls.proxy.start()
        time.sleep(0.1)   # let all threads come up

    @classmethod
    def tearDownClass(cls):
        cls.proxy.stop()
        for s in cls.backend_servers:
            s.stop()

    # ── Proxy lifecycle ───────────────────────────────────────────────────────

    def test_proxy_is_running(self):
        self.assertTrue(self.proxy._running)

    def test_proxy_accepts_connection(self):
        with socket.create_connection(("127.0.0.1", PPORT), timeout=3):
            pass

    # ── Single request round-trip ─────────────────────────────────────────────

    def test_single_request_returns_json(self):
        resp = _send_recv("127.0.0.1", PPORT, "hello-proxy")
        self.assertIsInstance(resp, dict)

    def test_response_contains_server_id(self):
        resp = _send_recv("127.0.0.1", PPORT, "ping")
        self.assertIn("server_id", resp)
        self.assertTrue(resp["server_id"].startswith("test-s"))

    def test_echo_field_survives_proxy(self):
        msg  = "unique-proxy-message"
        resp = _send_recv("127.0.0.1", PPORT, msg)
        self.assertEqual(resp["echo"], msg)

    # ── Round Robin distribution ──────────────────────────────────────────────

    def test_round_robin_cycles_all_backends(self):
        """
        Send 9 requests and verify each backend received exactly 3.
        Uses per-server delta (before/after) to be independent of prior tests.
        """
        before = self.proxy.manager.per_server_requests()

        ids = []
        for _ in range(9):
            resp = _send_recv("127.0.0.1", PPORT, "rr-test")
            ids.append(resp["server_id"])

        time.sleep(0.05)
        after = self.proxy.manager.per_server_requests()

        for cfg in self.backend_cfgs:
            delta = after.get(cfg.server_id, 0) - before.get(cfg.server_id, 0)
            self.assertEqual(
                delta, 3,
                f"{cfg.server_id} received {delta} requests (expected 3).\n"
                f"Sequence observed: {ids}"
            )

    def test_round_robin_strict_order(self):
        """
        9 sequential requests must cycle through all 3 backends in a consistent
        repeating pattern — regardless of which server the cycle starts on
        (the selector carries state across the class's other tests).
        """
        ids = [
            _send_recv("127.0.0.1", PPORT, f"order-{i}")["server_id"]
            for i in range(9)
        ]
        cycle = [c.server_id for c in self.backend_cfgs]

        # Determine which offset into the cycle the selector is currently at
        # by finding where ids[0] sits in the cycle list.
        start = cycle.index(ids[0])
        expected = [(cycle[(start + i) % 3]) for i in range(9)]
        self.assertEqual(
            ids, expected,
            f"Round Robin broken.\nExpected: {expected}\nGot:      {ids}"
        )

    # ── Request counter ───────────────────────────────────────────────────────

    def test_total_request_counter(self):
        before = self.proxy.manager.total_requests
        N = 6
        for _ in range(N):
            _send_recv("127.0.0.1", PPORT, "count")
        time.sleep(0.05)
        after = self.proxy.manager.total_requests
        self.assertEqual(after - before, N)

    # ── Concurrent connections ────────────────────────────────────────────────

    def test_concurrent_connections(self):
        """Five simultaneous client connections must all receive valid responses."""
        results = []
        errors  = []

        def worker(msg):
            try:
                r = _send_recv("127.0.0.1", PPORT, msg)
                results.append(r)
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(f"concurrent-{i}",))
            for i in range(5)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        self.assertEqual(len(errors), 0, f"Worker errors: {errors}")
        self.assertEqual(len(results), 5)
        for r in results:
            self.assertIn("server_id", r)

    # ── Multi-message on one persistent connection ────────────────────────────

    def test_multiple_messages_same_connection(self):
        """Send 3 messages on one connection and verify each gets a response."""
        NL = LINE_TERMINATOR.encode(ENCODING)
        with socket.create_connection(("127.0.0.1", PPORT), timeout=10) as sock:
            for i in range(3):
                sock.sendall(f"msg-{i}\n".encode(ENCODING))
                data = b""
                while NL not in data:
                    data += sock.recv(4096)
                resp = json.loads(data.split(NL)[0])
                self.assertEqual(resp["echo"], f"msg-{i}")

    # ── Stats ─────────────────────────────────────────────────────────────────

    def test_stats_shape(self):
        s = self.proxy.stats()
        for key in ("total_requests", "active_conns", "per_server_reqs",
                    "proxy_address", "backends"):
            self.assertIn(key, s)

    def test_stats_proxy_address(self):
        self.assertEqual(self.proxy.stats()["proxy_address"], "127.0.0.1:19400")


if __name__ == "__main__":
    unittest.main(verbosity=2)
