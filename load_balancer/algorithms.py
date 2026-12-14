"""
Load-balancing algorithm implementations.

Round Robin remains in proxy.py for backward compatibility.
This module provides Weighted Round Robin and Least Connections.
"""

import threading
from typing import Dict, List, Optional, Tuple

from backend_servers.config import ServerConfig


class WeightedRoundRobinSelector:
    """
    Thread-safe Smooth Weighted Round Robin selector.

    A server with weight 3 receives approximately three times
    as many requests as a server with weight 1.
    """

    def __init__(self, servers: List[ServerConfig]) -> None:
        if not servers:
            raise ValueError("At least one backend server is required.")

        self._servers = list(servers)
        self._current_weights: Dict[str, int] = {
            server.server_id: 0 for server in servers
        }
        self._pool_signature: Optional[Tuple[str, ...]] = None
        self._lock = threading.Lock()

        for server in servers:
            if server.weight <= 0:
                raise ValueError(
                    f"Server {server.server_id} must have a positive weight."
                )

    def next(
        self, available: Optional[List[ServerConfig]] = None
    ) -> ServerConfig:
        """Return the next server according to its configured weight."""

        pool = list(available) if available is not None else self._servers

        if not pool:
            raise RuntimeError("No healthy backends available.")

        if any(server.weight <= 0 for server in pool):
            raise ValueError("Backend weights must be positive.")

        with self._lock:
            signature = tuple(server.server_id for server in pool)

            # Reset scheduling scores when the healthy pool changes.
            if signature != self._pool_signature:
                self._current_weights = {
                    server.server_id: 0 for server in pool
                }
                self._pool_signature = signature

            total_weight = sum(server.weight for server in pool)

            for server in pool:
                self._current_weights[server.server_id] = (
                    self._current_weights.get(server.server_id, 0)
                    + server.weight
                )

            selected = max(
                pool,
                key=lambda server: self._current_weights[server.server_id],
            )

            self._current_weights[selected.server_id] -= total_weight

            return selected

    @property
    def server_count(self) -> int:
        return len(self._servers)


class LeastConnectionsSelector:
    """
    Thread-safe Least Connections selector.

    Selects the backend with the fewest currently active requests.
    active_counts is a dictionary mapping server IDs to active request
    counts, supplied by the ConnectionManager.
    """

    def __init__(self, servers: List[ServerConfig]) -> None:
        if not servers:
            raise ValueError("At least one backend server is required.")

        self._servers = list(servers)
        self._last_selected: Optional[str] = None
        self._lock = threading.Lock()

    def next(
        self,
        available: Optional[List[ServerConfig]] = None,
        active_counts: Optional[Dict[str, int]] = None,
    ) -> ServerConfig:
        """Return the healthy backend with the fewest active requests."""

        pool = list(available) if available is not None else self._servers

        if not pool:
            raise RuntimeError("No healthy backends available.")

        counts = active_counts or {}

        with self._lock:
            minimum = min(
                max(0, counts.get(server.server_id, 0))
                for server in pool
            )

            candidates = [
                server for server in pool
                if max(0, counts.get(server.server_id, 0)) == minimum
            ]

            # Rotate between equally loaded backends to avoid
            # consistently favouring the first server.
            selected = candidates[0]

            if self._last_selected is not None:
                for index, server in enumerate(candidates):
                    if server.server_id == self._last_selected:
                        selected = candidates[(index + 1) % len(candidates)]
                        break

            self._last_selected = selected.server_id
            return selected

    @property
    def server_count(self) -> int:
        return len(self._servers)
