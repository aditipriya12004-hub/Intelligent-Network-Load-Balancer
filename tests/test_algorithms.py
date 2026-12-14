
"""
Unit tests for Weighted Round Robin and Least Connections.
"""

import pytest

from backend_servers.config import BACKEND_SERVERS
from load_balancer.algorithms import (
    WeightedRoundRobinSelector,
    LeastConnectionsSelector,
)


class TestWeightedRoundRobin:

    def test_respects_server_weights(self):
        selector = WeightedRoundRobinSelector(BACKEND_SERVERS)

        counts = {server.server_id: 0 for server in BACKEND_SERVERS}

        for _ in range(60):
            selected = selector.next()
            counts[selected.server_id] += 1

        assert counts == {
            "server-1": 30,
            "server-2": 20,
            "server-3": 10,
        }

    def test_uses_only_healthy_servers(self):
        selector = WeightedRoundRobinSelector(BACKEND_SERVERS)
        healthy = BACKEND_SERVERS[:2]

        for _ in range(20):
            selected = selector.next(healthy)
            assert selected in healthy

    def test_empty_pool_raises(self):
        selector = WeightedRoundRobinSelector(BACKEND_SERVERS)

        with pytest.raises(RuntimeError):
            selector.next([])

    def test_empty_server_list_raises(self):
        with pytest.raises(ValueError):
            WeightedRoundRobinSelector([])

    def test_rejects_non_positive_weights(self):
        from backend_servers.config import ServerConfig

        invalid = ServerConfig(
            server_id="invalid",
            host="127.0.0.1",
            port=9999,
            weight=0,
        )

        with pytest.raises(ValueError):
            WeightedRoundRobinSelector([invalid])


class TestLeastConnections:

    def test_selects_server_with_fewest_active_requests(self):
        selector = LeastConnectionsSelector(BACKEND_SERVERS)

        counts = {
            "server-1": 5,
            "server-2": 1,
            "server-3": 3,
        }

        selected = selector.next(
            active_counts=counts
        )

        assert selected.server_id == "server-2"

    def test_uses_only_healthy_servers(self):
        selector = LeastConnectionsSelector(BACKEND_SERVERS)
        healthy = BACKEND_SERVERS[:2]

        selected = selector.next(
            available=healthy,
            active_counts={
                "server-1": 0,
                "server-2": 0,
                "server-3": 0,
            },
        )

        assert selected in healthy

    def test_rotates_between_equal_load_servers(self):
        selector = LeastConnectionsSelector(BACKEND_SERVERS)

        counts = {
            "server-1": 2,
            "server-2": 0,
            "server-3": 2,
        }

        first = selector.next(active_counts=counts)
        second = selector.next(active_counts=counts)

        assert first.server_id == "server-2"
        assert second.server_id == "server-2"

    def test_empty_pool_raises(self):
        selector = LeastConnectionsSelector(BACKEND_SERVERS)

        with pytest.raises(RuntimeError):
            selector.next([])

    def test_empty_server_list_raises(self):
        with pytest.raises(ValueError):
            LeastConnectionsSelector([])
