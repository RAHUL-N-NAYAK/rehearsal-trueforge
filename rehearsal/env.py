"""Simulated environments: a deterministic model of a FastAPI app + PostgreSQL under load.

The model is deliberately simple (Little's law for connection demand plus a pool-wait
approximation) so the demo is reproducible on any laptop. To use real infrastructure,
replace Environment.run_load() with a real load test (k6 / locust) against Docker Compose
or a Daytona sandbox, and read config from the real services.
"""
from __future__ import annotations

import copy
import json
import random
import zlib
from dataclasses import dataclass


@dataclass
class Workload:
    rate_per_replica: float = 150.0   # requests/s reaching each app replica
    query_ms: float = 50.0            # time the database actually spends per request
    linger_ms: float = 100.0          # app bug: connection stays checked out (idle in transaction)
    pool_timeout_ms: float = 3000.0   # how long a request waits for a pool connection


class Environment:
    def __init__(self, name: str, config: dict, workload: Workload | None = None):
        self.name = name
        self.config = copy.deepcopy(config)
        self.workload = copy.deepcopy(workload) if workload else Workload()

    def snapshot(self) -> dict:
        return copy.deepcopy(self.config)

    def apply(self, change: dict) -> None:
        for key, value in change.items():
            self.config[key] = value

    def run_load(self) -> dict:
        """Return p95 latency, error rate and the dominant error signature."""
        c, w = self.config, self.workload
        linger = w.linger_ms
        if c.get("idle_tx_timeout_ms"):
            linger = min(linger, c["idle_tx_timeout_ms"])
        hold_ms = w.query_ms + linger
        needed = w.rate_per_replica * hold_ms / 1000.0          # concurrent conns per replica
        pool = c["pool_size"]
        utilisation = needed / pool

        opened = min(needed, pool)
        demand = c["replicas"] * opened                          # total DB connections wanted
        refused = max(0.0, (demand - c["db_max_connections"]) / demand) if demand else 0.0

        if utilisation >= 1:
            pool_timeouts = (needed - pool) / needed
            p95 = w.pool_timeout_ms
        else:
            pool_timeouts = 0.0
            p95 = min(w.query_ms + 3 * hold_ms * utilisation ** 10 / (1 - utilisation),
                      w.pool_timeout_ms)

        error_rate = 1 - (1 - pool_timeouts) * (1 - refused)
        seed = zlib.crc32(json.dumps([c, w.__dict__], sort_keys=True).encode())
        p95 *= 1 + random.Random(seed).uniform(-0.03, 0.03)     # small, reproducible noise

        if pool_timeouts == 0 and refused == 0:
            signature = "none"
        else:
            signature = "pool_timeout" if pool_timeouts >= refused else "db_refused"

        return {
            "p95_ms": round(p95, 1),
            "error_rate": round(error_rate, 4),
            "signature": signature,
            "pool_utilisation": round(utilisation, 2),
            "db_connections_used": round(min(demand, c["db_max_connections"]), 1),
        }
