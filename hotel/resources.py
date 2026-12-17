from __future__ import annotations


class ResourcePool:
    """N identical workers, each job takes `duration` minutes. Tracks availability."""

    def __init__(self, name: str, size: int, duration: int):
        self.name, self.size, self.duration = name, size, duration
        self.busy: list[tuple[str, int]] = []  # (job key, end time)

    def release(self, now: int) -> None:
        self.busy = [(k, e) for k, e in self.busy if e > now]

    def free(self, now: int) -> int:
        self.release(now)
        return self.size - len(self.busy)

    def claim(self, key: str, now: int) -> bool:
        if self.free(now) <= 0 or any(k == key for k, _ in self.busy): return False
        self.busy.append((key, now + self.duration))
        return True

    def restore(self, key: str, start: int) -> None:
        self.busy.append((key, start + self.duration))

    def next_free(self, now: int) -> int:
        self.release(now)
        return now if len(self.busy) < self.size else min(e for _, e in self.busy)
