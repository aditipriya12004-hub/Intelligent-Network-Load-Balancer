
"""
load_balancer/connection_manager.py

Thread-safe metrics tracker for the TCP load balancer.

Tracks:
- total_requests: all requests forwarded since startup
- active_conns: currently open client-to-proxy sessions
- per_server_reqs: total requests handled by each backend
- active_requests: requests currently being processed by each backend
"""

import threading
import time
from typing import Dict, List


class ConnectionManager:
    """Thread-safe store for load-balancer metrics."""

    def __init__(self, server_ids: List[str]) -> None:
        self._lock = threading.Lock()
        self._total_requests = 0
        self._active_conns = 0
        self._per_server_reqs: Dict[str, int] = {
            sid: 0 for sid in server_ids
        }
        self._active_requests: Dict[str, int] = {
            sid: 0 for sid in server_ids
        }
        self._start_time = time.time()

    # Connection lifecycle

    def connection_opened(self) -> None:
        with self._lock:
            self._active_conns += 1

    def connection_closed(self) -> None:
        with self._lock:
            self._active_conns = max(0, self._active_conns - 1)

    # Backend request lifecycle

    def request_started(self, server_id: str) -> None:
        """Record that a request has started on a backend."""
        with self._lock:
            if server_id in self._active_requests:
                self._active_requests[server_id] += 1

    def request_finished(self, server_id: str) -> None:
        """Record that a backend request has finished."""
        with self._lock:
            if server_id in self._active_requests:
                self._active_requests[server_id] = max(
                    0, self._active_requests[server_id] - 1
                )

    def active_requests(self) -> Dict[str, int]:
        """Return a thread-safe snapshot of active backend requests."""
        with self._lock:
            return dict(self._active_requests)

    # Request recording

    def record_request(self, server_id: str) -> None:
        """Record a successfully forwarded request."""
        with self._lock:
            self._total_requests += 1
            if server_id in self._per_server_reqs:
                self._per_server_reqs[server_id] += 1

    # Read-only properties

    @property
    def total_requests(self) -> int:
        with self._lock:
            return self._total_requests

    @property
    def active_connections(self) -> int:
        with self._lock:
            return self._active_conns

    def per_server_requests(self) -> Dict[str, int]:
        with self._lock:
            return dict(self._per_server_reqs)

    # Snapshot

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "total_requests": self._total_requests,
                "active_conns": self._active_conns,
                "per_server_reqs": dict(self._per_server_reqs),
                "active_requests": dict(self._active_requests),
                "uptime_seconds": round(time.time() - self._start_time, 1),
            }

    def __repr__(self) -> str:
        s = self.snapshot()
        return (
            f"ConnectionManager("
            f"total={s['total_requests']}, "
            f"active={s['active_conns']}, "
            f"per_server={s['per_server_reqs']})"
        )
