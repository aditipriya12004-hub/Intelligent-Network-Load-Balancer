# health_monitor.py
# Periodically probes each registered backend server and marks it
# healthy or unhealthy. Triggers failover when a server goes down.
# Implementation pending.
"""
load_balancer/health_monitor.py

Periodic TCP health-check monitor with automatic failover.

Design
------
One background daemon thread per backend server probes it on a fixed
interval. The probe opens a real TCP connection (no HTTP) to the backend
port and sends a __health_check__ sentinel message, then reads the
response. A configurable number of consecutive failures marks the server
DOWN; a configurable number of consecutive successes marks it HEALTHY again.

States
------
  HEALTHY    — accepting traffic, included in the proxy's active pool
  DOWN       — excluded from traffic; probe continues at reduced interval
  RECOVERING — optional intermediate: N-1 of N_recovery successes seen
               (exposed in snapshots but treated the same as DOWN by proxy)

Thread safety
-------------
All state reads/writes go through a single RLock per server entry.
The proxy reads ``healthy_servers()`` before every backend selection;
the monitor writes state from its probe threads.  No shared mutable
state is modified outside a lock.
"""

import logging
import socket
import threading
import time
from enum import Enum
from typing import Callable, Dict, List, Optional

from backend_servers.config import (
    ENCODING,
    LINE_TERMINATOR,
    ServerConfig,
)

logger = logging.getLogger("health_monitor")

# ── Sentinel message sent during health probes ────────────────────────────────
HEALTH_CHECK_MSG = "__health_check__"

# ── Default thresholds ────────────────────────────────────────────────────────
DEFAULT_INTERVAL_S       = 5.0   # seconds between probes (healthy server)
DEFAULT_DOWN_INTERVAL_S  = 3.0   # seconds between probes (DOWN server)
DEFAULT_PROBE_TIMEOUT_S  = 2.0   # TCP connect + response timeout
DEFAULT_FAIL_THRESHOLD   = 2     # consecutive failures → DOWN
DEFAULT_RECOVER_THRESHOLD = 2    # consecutive successes → HEALTHY again


# ── State enum ────────────────────────────────────────────────────────────────

class ServerState(Enum):
    HEALTHY    = "HEALTHY"
    DOWN       = "DOWN"
    RECOVERING = "RECOVERING"


# ── Per-server health record ──────────────────────────────────────────────────

class _ServerHealth:
    """
    Internal mutable record for one backend server's health state.
    All attribute access must be guarded by the caller's lock.
    """

    __slots__ = (
        "config",
        "state",
        "consecutive_failures",
        "consecutive_successes",
        "last_check_time",
        "last_state_change",
        "total_checks",
        "total_failures",
    )

    def __init__(self, config: ServerConfig) -> None:
        self.config               = config
        self.state                = ServerState.HEALTHY
        self.consecutive_failures = 0
        self.consecutive_successes = 0
        self.last_check_time      = 0.0
        self.last_state_change    = time.time()
        self.total_checks         = 0
        self.total_failures       = 0


# ── Health monitor ────────────────────────────────────────────────────────────

class HealthMonitor:
    """
    Runs one probe-thread per registered backend server.

    Parameters
    ----------
    servers           : list of ServerConfig to monitor
    interval          : probe interval while server is HEALTHY (seconds)
    down_interval     : probe interval while server is DOWN (seconds)
    probe_timeout     : TCP connect + read timeout per probe (seconds)
    fail_threshold    : consecutive failures before marking DOWN
    recover_threshold : consecutive successes before marking HEALTHY
    on_state_change   : optional callback(server_id, old_state, new_state)
    """

    def __init__(
        self,
        servers:            List[ServerConfig],
        interval:           float = DEFAULT_INTERVAL_S,
        down_interval:      float = DEFAULT_DOWN_INTERVAL_S,
        probe_timeout:      float = DEFAULT_PROBE_TIMEOUT_S,
        fail_threshold:     int   = DEFAULT_FAIL_THRESHOLD,
        recover_threshold:  int   = DEFAULT_RECOVER_THRESHOLD,
        on_state_change:    Optional[Callable[[str, ServerState, ServerState], None]] = None,
    ) -> None:
        self._interval          = interval
        self._down_interval     = down_interval
        self._probe_timeout     = probe_timeout
        self._fail_threshold    = fail_threshold
        self._recover_threshold = recover_threshold
        self._on_state_change   = on_state_change

        # One RLock + health record per server
        self._lock  = threading.RLock()
        self._health: Dict[str, _ServerHealth] = {
            cfg.server_id: _ServerHealth(cfg) for cfg in servers
        }

        self._running        = False
        self._probe_threads: List[threading.Thread] = []

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self) -> None:
        """Launch one daemon probe thread per backend."""
        if self._running:
            logger.warning("HealthMonitor already running.")
            return
        self._running = True
        for sid, record in self._health.items():
            t = threading.Thread(
                target=self._probe_loop,
                args=(record,),
                name=f"health-{sid}",
                daemon=True,
            )
            self._probe_threads.append(t)
            t.start()
        logger.info(
            "HealthMonitor started — monitoring %d server(s) every %.1fs",
            len(self._health), self._interval,
        )

    def stop(self) -> None:
        """Signal all probe threads to exit and wait for them."""
        if not self._running:
            return
        self._running = False
        for t in self._probe_threads:
            t.join(timeout=max(self._interval, self._down_interval) + 1.0)
        self._probe_threads.clear()
        logger.info("HealthMonitor stopped.")

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.stop()

    # ── Public queries ────────────────────────────────────────────────────────

    def healthy_servers(self) -> List[ServerConfig]:
        """Return configs of all currently HEALTHY servers (safe to call from any thread)."""
        with self._lock:
            return [
                h.config for h in self._health.values()
                if h.state == ServerState.HEALTHY
            ]

    def server_state(self, server_id: str) -> ServerState:
        """Return the current state of a named server."""
        with self._lock:
            return self._health[server_id].state

    def snapshot(self) -> Dict[str, dict]:
        """
        Return a point-in-time snapshot of all servers' health data.
        Safe to call from any thread.
        """
        with self._lock:
            return {
                sid: {
                    "server_id":             sid,
                    "address":               h.config.address,
                    "state":                 h.state.value,
                    "consecutive_failures":  h.consecutive_failures,
                    "consecutive_successes": h.consecutive_successes,
                    "total_checks":          h.total_checks,
                    "total_failures":        h.total_failures,
                    "last_check_time":       h.last_check_time,
                    "last_state_change":     h.last_state_change,
                }
                for sid, h in self._health.items()
            }

    def all_down(self) -> bool:
        """Return True if every registered server is currently DOWN or RECOVERING."""
        with self._lock:
            return all(
                h.state != ServerState.HEALTHY
                for h in self._health.values()
            )

    # ── Probe loop ────────────────────────────────────────────────────────────

    def _probe_loop(self, record: _ServerHealth) -> None:
        """Run forever (until _running is False), probing one backend."""
        while self._running:
            success = self._probe(record.config)

            with self._lock:
                record.total_checks  += 1
                record.last_check_time = time.time()

                if success:
                    record.consecutive_failures  = 0
                    self._handle_success(record)
                else:
                    record.total_failures        += 1
                    record.consecutive_successes  = 0
                    self._handle_failure(record)

            # Sleep between probes; use shorter interval while DOWN
            with self._lock:
                is_down = record.state != ServerState.HEALTHY
            interval = self._down_interval if is_down else self._interval

            # Interruptible sleep: check _running every 0.1 s
            deadline = time.time() + interval
            while self._running and time.time() < deadline:
                time.sleep(0.1)

    # ── State-transition logic (called under lock) ────────────────────────────

    def _handle_success(self, record: _ServerHealth) -> None:
        """Process a successful probe result (lock already held)."""
        if record.state == ServerState.HEALTHY:
            record.consecutive_successes += 1
            return  # Already healthy — nothing to do

        # DOWN or RECOVERING
        record.consecutive_successes += 1

        if record.state == ServerState.DOWN:
            if record.consecutive_successes >= self._recover_threshold:
                self._transition(record, ServerState.HEALTHY)
            else:
                self._transition(record, ServerState.RECOVERING)

        elif record.state == ServerState.RECOVERING:
            if record.consecutive_successes >= self._recover_threshold:
                self._transition(record, ServerState.HEALTHY)

    def _handle_failure(self, record: _ServerHealth) -> None:
        """Process a failed probe result (lock already held)."""
        if record.state == ServerState.DOWN:
            record.consecutive_failures += 1
            return  # Already down

        record.consecutive_failures += 1

        if record.consecutive_failures >= self._fail_threshold:
            self._transition(record, ServerState.DOWN)

    def _transition(
        self, record: _ServerHealth, new_state: ServerState
    ) -> None:
        """Perform a state transition and fire the callback (lock already held)."""
        old_state = record.state
        if old_state == new_state:
            return

        record.state              = new_state
        record.last_state_change  = time.time()

        # Reset streak counters on transition
        if new_state == ServerState.HEALTHY:
            record.consecutive_failures  = 0
        elif new_state == ServerState.DOWN:
            record.consecutive_successes = 0

        # Log the transition
        if new_state == ServerState.DOWN:
            logger.warning(
                "⚠ FAILOVER: %s marked DOWN after %d consecutive failures",
                record.config.server_id, record.consecutive_failures,
            )
        elif new_state == ServerState.HEALTHY:
            logger.info(
                "✓ RECOVERY: %s is HEALTHY again after %d consecutive successes",
                record.config.server_id, record.consecutive_successes,
            )
        elif new_state == ServerState.RECOVERING:
            logger.info(
                "↑ RECOVERING: %s — %d/%d successes",
                record.config.server_id,
                record.consecutive_successes,
                self._recover_threshold,
            )

        # Fire the user callback (outside the lock? No — keep under lock
        # to guarantee ordering, but guard against exceptions)
        if self._on_state_change:
            try:
                self._on_state_change(
                    record.config.server_id, old_state, new_state
                )
            except Exception as exc:  # noqa: BLE001
                logger.error("on_state_change callback raised: %s", exc)

    # ── TCP probe ─────────────────────────────────────────────────────────────

    def _probe(self, config: ServerConfig) -> bool:
        """
        Attempt a TCP connection to *config*, send the health-check sentinel,
        and read a response line. Returns True if the exchange succeeds.
        """
        NL = LINE_TERMINATOR.encode(ENCODING)
        try:
            with socket.create_connection(
                (config.host, config.port), timeout=self._probe_timeout
            ) as sock:
                sock.settimeout(self._probe_timeout)
                sock.sendall((HEALTH_CHECK_MSG + LINE_TERMINATOR).encode(ENCODING))
                data = b""
                while NL not in data:
                    chunk = sock.recv(1024)
                    if not chunk:
                        break
                    data += chunk
                    if len(data) > 8192:
                        break   # Unexpected large response — still counts as alive
            # Got a response — server is reachable
            logger.debug("Probe OK: %s", config.server_id)
            return True

        except (OSError, socket.timeout, ConnectionRefusedError) as exc:
            logger.debug("Probe FAIL: %s — %s", config.server_id, exc)
            return False
