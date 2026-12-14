"""
tests/test_health_monitor.py

Tests for Phase 3 — dynamic health monitoring and automatic failover.

Test classes
------------
TestHealthMonitorUnit      — pure unit tests (no real sockets needed)
TestHealthMonitorIntegration — real TCP servers; tests actual probes,
                               failover, and recovery over live sockets
TestProxyWithHealthMonitor — integration: proxy + monitor + backends
TestAllBackendsDown        — edge-case: all backends offline
TestPhase1Regression       — regression guard for Phase 1 (backend servers)
TestPhase2Regression       — regression guard for Phase 2 (proxy RR, counters)
"""

import json
import socket
import threading
import time
import unittest

from backend_servers.config import ENCODING, LINE_TERMINATOR, ServerConfig
from backend_servers.server import BackendServer
from load_balancer.connection_manager import ConnectionManager
from load_balancer.health_monitor import (
    DEFAULT_FAIL_THRESHOLD,
    DEFAULT_RECOVER_THRESHOLD,
    HEALTH_CHECK_MSG,
    HealthMonitor,
    ServerState,
)
from load_balancer.proxy import ProxyServer, RoundRobinSelector


# ── Helper ────────────────────────────────────────────────────────────────────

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


def _wait_for(condition, timeout=8.0, interval=0.1) -> bool:
    """Poll *condition()* until True or *timeout* seconds elapse."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(interval)
    return False


def _make_server_config(port: int, server_id: str = None) -> ServerConfig:
    return ServerConfig(
        server_id=server_id or f"test-{port}",
        host="127.0.0.1",
        port=port,
        weight=1,
    )


# ── Unit tests (no sockets) ───────────────────────────────────────────────────

class TestHealthMonitorUnit(unittest.TestCase):
    """Pure unit tests that exercise state-machine logic without real sockets."""

    def _monitor(self, ports=(19500,), **kwargs):
        cfgs = [_make_server_config(p) for p in ports]
        defaults = dict(
            interval=0.05,
            down_interval=0.05,
            probe_timeout=0.5,
            fail_threshold=2,
            recover_threshold=2,
        )
        defaults.update(kwargs)
        return HealthMonitor(cfgs, **defaults), cfgs

    def test_initial_state_is_healthy(self):
        m, cfgs = self._monitor()
        self.assertEqual(m.server_state(cfgs[0].server_id), ServerState.HEALTHY)

    def test_all_down_false_initially(self):
        m, _ = self._monitor(ports=(19501, 19502))
        self.assertFalse(m.all_down())

    def test_snapshot_shape(self):
        m, cfgs = self._monitor()
        snap = m.snapshot()
        self.assertIn(cfgs[0].server_id, snap)
        entry = snap[cfgs[0].server_id]
        for key in ("state", "consecutive_failures", "consecutive_successes",
                    "total_checks", "total_failures", "last_state_change"):
            self.assertIn(key, entry)

    def test_snapshot_initial_state_value(self):
        m, cfgs = self._monitor()
        snap = m.snapshot()
        self.assertEqual(snap[cfgs[0].server_id]["state"], "HEALTHY")

    def test_healthy_servers_returns_all_initially(self):
        m, cfgs = self._monitor(ports=(19503, 19504, 19505))
        # All start HEALTHY so healthy_servers() must return all 3
        healthy = m.healthy_servers()
        self.assertEqual(len(healthy), 3)

    def test_stop_idempotent(self):
        m, _ = self._monitor()
        m.stop()
        m.stop()   # second call must not raise

    def test_enter_exit(self):
        m, _ = self._monitor()
        with m:
            self.assertTrue(m._running)
        self.assertFalse(m._running)

    def test_state_change_callback_fires(self):
        events = []
        cfgs   = [_make_server_config(19506)]
        m = HealthMonitor(
            cfgs,
            interval=0.05, down_interval=0.05, probe_timeout=0.3,
            fail_threshold=1, recover_threshold=1,
            on_state_change=lambda sid, old, new: events.append((sid, old, new)),
        )
        # Manually trigger a transition by calling _transition directly
        with m._lock:
            record = m._health[cfgs[0].server_id]
            m._transition(record, ServerState.DOWN)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][2], ServerState.DOWN)

    def test_all_down_true_when_all_marked_down(self):
        cfgs = [_make_server_config(p) for p in (19507, 19508)]
        m = HealthMonitor(cfgs, interval=60, down_interval=60, probe_timeout=0.1)
        with m._lock:
            for record in m._health.values():
                m._transition(record, ServerState.DOWN)
        self.assertTrue(m.all_down())


# ── Integration: real probes against live BackendServer ──────────────────────

class TestHealthMonitorIntegration(unittest.TestCase):
    """
    Starts real BackendServer instances and verifies that the monitor
    correctly detects up/down transitions.
    """

    # Ports chosen to avoid clashing with other test classes
    PORT_A = 19600
    PORT_B = 19601

    def setUp(self):
        self.cfg_a = _make_server_config(self.PORT_A, "hm-a")
        self.cfg_b = _make_server_config(self.PORT_B, "hm-b")

        self.srv_a = BackendServer(self.cfg_a)
        self.srv_b = BackendServer(self.cfg_b)
        self.srv_a.start()
        self.srv_b.start()
        time.sleep(0.05)

        self.monitor = HealthMonitor(
            [self.cfg_a, self.cfg_b],
            interval          = 0.3,
            down_interval     = 0.2,
            probe_timeout     = 1.0,
            fail_threshold    = 2,
            recover_threshold = 2,
        )
        self.monitor.start()

    def tearDown(self):
        self.monitor.stop()
        self.srv_a.stop()
        self.srv_b.stop()

    # ── Healthy detection ─────────────────────────────────────────────────────

    def test_both_servers_healthy_initially(self):
        ok = _wait_for(lambda: len(self.monitor.healthy_servers()) == 2)
        self.assertTrue(ok, "Both servers should be HEALTHY after first probe cycle")

    def test_healthy_state_reported_correctly(self):
        _wait_for(lambda: self.monitor.server_state("hm-a") == ServerState.HEALTHY)
        self.assertEqual(self.monitor.server_state("hm-a"), ServerState.HEALTHY)
        self.assertEqual(self.monitor.server_state("hm-b"), ServerState.HEALTHY)

    def test_health_check_message_accepted_by_backend(self):
        """The backend server must reply to the __health_check__ sentinel."""
        resp = _send_recv("127.0.0.1", self.PORT_A, HEALTH_CHECK_MSG)
        self.assertIn("server_id", resp)

    # ── Failure detection ─────────────────────────────────────────────────────

    def test_server_marked_down_after_stop(self):
        # Wait for initial healthy state
        _wait_for(lambda: self.monitor.server_state("hm-a") == ServerState.HEALTHY)
        self.srv_a.stop()

        ok = _wait_for(
            lambda: self.monitor.server_state("hm-a") == ServerState.DOWN,
            timeout=5.0,
        )
        self.assertTrue(ok, "Server 'hm-a' should be marked DOWN after stopping")

    def test_down_server_excluded_from_healthy_pool(self):
        _wait_for(lambda: len(self.monitor.healthy_servers()) == 2)
        self.srv_a.stop()
        _wait_for(lambda: self.monitor.server_state("hm-a") == ServerState.DOWN)

        healthy = self.monitor.healthy_servers()
        ids = [c.server_id for c in healthy]
        self.assertNotIn("hm-a", ids)
        self.assertIn("hm-b", ids)

    def test_other_server_stays_healthy_during_failover(self):
        """Stopping one server must not affect the other."""
        _wait_for(lambda: len(self.monitor.healthy_servers()) == 2)
        self.srv_a.stop()
        _wait_for(lambda: self.monitor.server_state("hm-a") == ServerState.DOWN)
        self.assertEqual(self.monitor.server_state("hm-b"), ServerState.HEALTHY)

    # ── Recovery ──────────────────────────────────────────────────────────────

    def test_server_recovers_after_restart(self):
        _wait_for(lambda: len(self.monitor.healthy_servers()) == 2)
        self.srv_a.stop()
        _wait_for(lambda: self.monitor.server_state("hm-a") == ServerState.DOWN)

        # Restart server A
        self.srv_a = BackendServer(self.cfg_a)
        self.srv_a.start()

        ok = _wait_for(
            lambda: self.monitor.server_state("hm-a") == ServerState.HEALTHY,
            timeout=8.0,
        )
        self.assertTrue(ok, "Server 'hm-a' should return to HEALTHY after restart")

    def test_recovering_state_seen_before_healthy(self):
        """
        With recover_threshold=2, the server should pass through RECOVERING
        (1 success out of 2) before reaching HEALTHY.
        We capture state-change events to verify the sequence.
        """
        states = []
        cfgs   = [_make_server_config(19602, "rc-srv")]
        srv    = BackendServer(cfgs[0])
        srv.start()
        time.sleep(0.05)

        m = HealthMonitor(
            cfgs,
            interval=0.2, down_interval=0.15, probe_timeout=1.0,
            fail_threshold=2, recover_threshold=2,
            on_state_change=lambda sid, old, new: states.append(new),
        )
        m.start()
        # Let it confirm healthy
        _wait_for(lambda: m.server_state("rc-srv") == ServerState.HEALTHY, timeout=3)

        # Kill server → DOWN
        srv.stop()
        _wait_for(lambda: m.server_state("rc-srv") == ServerState.DOWN, timeout=5)

        # Restart → RECOVERING → HEALTHY
        srv2 = BackendServer(cfgs[0])
        srv2.start()
        _wait_for(lambda: m.server_state("rc-srv") == ServerState.HEALTHY, timeout=8)
        m.stop()
        srv2.stop()

        # We should have seen RECOVERING in the transition sequence
        self.assertIn(ServerState.RECOVERING, states,
                      f"Expected RECOVERING in state transitions, got: {states}")
        self.assertIn(ServerState.HEALTHY, states)
        self.assertIn(ServerState.DOWN, states)

    # ── Thread safety ─────────────────────────────────────────────────────────

    def test_concurrent_snapshot_calls(self):
        """Call snapshot() from many threads simultaneously — must not raise."""
        errors = []

        def reader():
            for _ in range(50):
                try:
                    self.monitor.snapshot()
                except Exception as exc:
                    errors.append(exc)

        threads = [threading.Thread(target=reader) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])

    def test_concurrent_healthy_servers_calls(self):
        errors = []

        def reader():
            for _ in range(50):
                try:
                    self.monitor.healthy_servers()
                except Exception as exc:
                    errors.append(exc)

        threads = [threading.Thread(target=reader) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])


# ── Proxy + HealthMonitor integration ────────────────────────────────────────

class TestProxyWithHealthMonitor(unittest.TestCase):
    """
    Starts three BackendServers + a HealthMonitor + a ProxyServer.
    Verifies that:
      - traffic flows normally to all three servers
      - stopping one backend causes the proxy to route around it
      - restarting the backend restores full distribution
    """

    BPORTS = [19700, 19701, 19702]
    PPORT  = 19750

    @classmethod
    def setUpClass(cls):
        cls.backend_cfgs = [
            _make_server_config(p, f"ph3-s{i+1}")
            for i, p in enumerate(cls.BPORTS)
        ]
        cls.backends = [BackendServer(c) for c in cls.backend_cfgs]
        for b in cls.backends:
            b.start()
        time.sleep(0.05)

        cls.monitor = HealthMonitor(
            cls.backend_cfgs,
            interval=0.3, down_interval=0.2,
            probe_timeout=1.0,
            fail_threshold=2, recover_threshold=2,
        )
        cls.monitor.start()

        cls.proxy = ProxyServer(
            host="127.0.0.1", port=cls.PPORT,
            servers=cls.backend_cfgs,
            health_monitor=cls.monitor,
        )
        cls.proxy.start()

        # Wait for monitor to confirm all healthy
        _wait_for(lambda: len(cls.monitor.healthy_servers()) == 3, timeout=5)

    @classmethod
    def tearDownClass(cls):
        cls.proxy.stop()
        cls.monitor.stop()
        for b in cls.backends:
            b.stop()

    def test_all_backends_reachable_via_proxy(self):
        seen = set()
        for _ in range(9):
            resp = _send_recv("127.0.0.1", self.PPORT, "probe")
            seen.add(resp["server_id"])
        self.assertEqual(seen, {"ph3-s1", "ph3-s2", "ph3-s3"})

    def test_failover_excludes_stopped_backend(self):
        # Stop backend 0 (ph3-s1)
        self.backends[0].stop()
        ok = _wait_for(
            lambda: self.monitor.server_state("ph3-s1") == ServerState.DOWN,
            timeout=5,
        )
        self.assertTrue(ok, "ph3-s1 should be DOWN")

        # Send 10 requests — none should go to ph3-s1
        for _ in range(10):
            resp = _send_recv("127.0.0.1", self.PPORT, "failover")
            self.assertNotEqual(
                resp.get("server_id"), "ph3-s1",
                "Stopped server ph3-s1 must not receive traffic"
            )

    def test_recovery_restores_backend(self):
        # Ensure ph3-s1 is still stopped from previous test
        _wait_for(
            lambda: self.monitor.server_state("ph3-s1") == ServerState.DOWN,
            timeout=3,
        )

        # Restart it
        self.backends[0] = BackendServer(self.backend_cfgs[0])
        self.backends[0].start()

        ok = _wait_for(
            lambda: self.monitor.server_state("ph3-s1") == ServerState.HEALTHY,
            timeout=8,
        )
        self.assertTrue(ok, "ph3-s1 should return to HEALTHY after restart")

        # Verify it starts receiving traffic again
        seen = set()
        for _ in range(15):
            resp = _send_recv("127.0.0.1", self.PPORT, "post-recovery")
            seen.add(resp["server_id"])
        self.assertIn("ph3-s1", seen, "Recovered server should receive traffic")

    def test_proxy_stats_include_health(self):
        s = self.proxy.stats()
        self.assertIn("health", s)
        for cfg in self.backend_cfgs:
            self.assertIn(cfg.server_id, s["health"])

    def test_proxy_stats_health_has_state_field(self):
        s = self.proxy.stats()
        for entry in s["health"].values():
            self.assertIn("state", entry)


# ── All backends DOWN ────────────────────────────────────────────────────────

class TestAllBackendsDown(unittest.TestCase):
    """
    Verify the proxy sends a graceful error response when no healthy
    backends are available, and does not crash.
    """

    PORT  = 19800
    PPORT = 19850

    def setUp(self):
        self.cfg = _make_server_config(self.PORT, "all-down-s1")
        self.backend = BackendServer(self.cfg)
        self.backend.start()
        time.sleep(0.05)

        self.monitor = HealthMonitor(
            [self.cfg],
            interval=0.2, down_interval=0.15,
            probe_timeout=0.5,
            fail_threshold=2, recover_threshold=2,
        )
        self.monitor.start()
        _wait_for(lambda: self.monitor.server_state("all-down-s1") == ServerState.HEALTHY)

        self.proxy = ProxyServer(
            host="127.0.0.1", port=self.PPORT,
            servers=[self.cfg],
            health_monitor=self.monitor,
        )
        self.proxy.start()

    def tearDown(self):
        self.proxy.stop()
        self.monitor.stop()
        self.backend.stop()

    def test_error_response_when_all_down(self):
        """Stop the only backend; proxy must return an error JSON, not crash."""
        self.backend.stop()
        _wait_for(
            lambda: self.monitor.server_state("all-down-s1") == ServerState.DOWN,
            timeout=5,
        )

        NL = LINE_TERMINATOR.encode(ENCODING)
        with socket.create_connection(("127.0.0.1", self.PPORT), timeout=5) as sock:
            sock.sendall(b"hello\n")
            data = b""
            # Give it up to 3 s to get a response
            sock.settimeout(3.0)
            try:
                while NL not in data:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
            except socket.timeout:
                pass

        line = data.split(NL)[0].decode(ENCODING) if NL in data else data.decode(ENCODING)
        resp = json.loads(line)
        self.assertIn("error", resp)
        self.assertIn("unavailable", resp["error"])

    def test_proxy_does_not_crash_all_down(self):
        """The proxy process must remain alive after all-backends-down."""
        self.backend.stop()
        _wait_for(lambda: self.monitor.all_down(), timeout=5)
        # Send a request — expect error response or connection
        try:
            with socket.create_connection(("127.0.0.1", self.PPORT), timeout=3):
                pass  # connection accepted = proxy still alive
        except (ConnectionRefusedError, OSError):
            self.fail("Proxy is no longer accepting connections after all backends down")
        self.assertTrue(self.proxy._running)


# ── Regression: Phase 1 ───────────────────────────────────────────────────────

class TestPhase1Regression(unittest.TestCase):

    PORT = 19900

    def setUp(self):
        self.cfg = _make_server_config(self.PORT, "reg-srv")
        self.server = BackendServer(self.cfg)
        self.server.start()
        time.sleep(0.05)

    def tearDown(self):
        self.server.stop()

    def test_server_accepts_and_responds(self):
        resp = _send_recv("127.0.0.1", self.PORT, "regression")
        self.assertEqual(resp["server_id"], "reg-srv")
        self.assertEqual(resp["echo"], "regression")

    def test_request_counter(self):
        for _ in range(3):
            _send_recv("127.0.0.1", self.PORT, "count")
        time.sleep(0.05)
        self.assertEqual(self.server.total_requests, 3)

    def test_health_check_msg_accepted(self):
        resp = _send_recv("127.0.0.1", self.PORT, HEALTH_CHECK_MSG)
        self.assertEqual(resp["server_id"], "reg-srv")
        self.assertEqual(resp["echo"], HEALTH_CHECK_MSG)


# ── Regression: Phase 2 ───────────────────────────────────────────────────────

class TestPhase2Regression(unittest.TestCase):

    BPORTS = [19950, 19951, 19952]
    PPORT  = 19960

    @classmethod
    def setUpClass(cls):
        cls.backend_cfgs = [
            _make_server_config(p, f"reg2-s{i+1}")
            for i, p in enumerate(cls.BPORTS)
        ]
        cls.backends = [BackendServer(c) for c in cls.backend_cfgs]
        for b in cls.backends:
            b.start()
        # No health monitor — Phase 2 mode
        cls.proxy = ProxyServer(
            host="127.0.0.1", port=cls.PPORT,
            servers=cls.backend_cfgs,
        )
        cls.proxy.start()
        time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.proxy.stop()
        for b in cls.backends:
            b.stop()

    def test_round_robin_distributes_evenly(self):
        before = self.proxy.manager.per_server_requests()
        for _ in range(9):
            _send_recv("127.0.0.1", self.PPORT, "rr")
        time.sleep(0.05)
        after = self.proxy.manager.per_server_requests()
        for cfg in self.backend_cfgs:
            delta = after[cfg.server_id] - before[cfg.server_id]
            self.assertEqual(delta, 3, f"{cfg.server_id} got {delta} instead of 3")

    def test_concurrent_clients(self):
        results, errors = [], []

        def worker():
            try:
                results.append(_send_recv("127.0.0.1", self.PPORT, "concurrent"))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 5)

    def test_total_request_counter(self):
        before = self.proxy.manager.total_requests
        for _ in range(6):
            _send_recv("127.0.0.1", self.PPORT, "count")
        time.sleep(0.05)
        self.assertEqual(self.proxy.manager.total_requests - before, 6)

    def test_connection_manager_active_conns_zero_at_rest(self):
        time.sleep(0.2)
        self.assertEqual(self.proxy.manager.active_connections, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

