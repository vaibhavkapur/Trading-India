"""A very small Prometheus text-format registry (counters and one histogram).

Labels are fixed, low-cardinality values chosen by code. No request text,
identifier or credential is ever used as a label.
"""

from __future__ import annotations

import threading

_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], int] = {}
        self._buckets = [0] * (len(_BUCKETS) + 1)
        self._sum = 0.0
        self._count = 0

    def inc(self, name: str, **labels: str) -> None:
        key = (name, tuple(sorted(labels.items())))
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + 1

    def observe_intent_seconds(self, seconds: float) -> None:
        with self._lock:
            self._sum += seconds
            self._count += 1
            for i, bound in enumerate(_BUCKETS):
                if seconds <= bound:
                    self._buckets[i] += 1
                    return
            self._buckets[-1] += 1

    def render(self) -> str:
        with self._lock:
            lines: list[str] = []
            seen: set[str] = set()
            for (name, labels), value in sorted(self._counters.items()):
                if name not in seen:
                    seen.add(name)
                    lines.append(f"# TYPE {name} counter")
                rendered = ",".join(f'{k}="{v}"' for k, v in labels)
                lines.append(f"{name}{{{rendered}}} {value}" if rendered else f"{name} {value}")
            lines.append("# TYPE agent_intent_duration_seconds histogram")
            running = 0
            for bound, count in zip(_BUCKETS, self._buckets, strict=False):
                running += count
                lines.append(f'agent_intent_duration_seconds_bucket{{le="{bound}"}} {running}')
            lines.append(f'agent_intent_duration_seconds_bucket{{le="+Inf"}} {self._count}')
            lines.append(f"agent_intent_duration_seconds_sum {self._sum:.6f}")
            lines.append(f"agent_intent_duration_seconds_count {self._count}")
            return "\n".join(lines) + "\n"
