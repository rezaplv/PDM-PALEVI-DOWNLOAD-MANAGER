"""Pembatas laju unduh berbagi antar thread (token bucket)."""

from __future__ import annotations

import threading
import time


class RateLimiter:
    """Token bucket sederhana, aman dipakai banyak thread sekaligus.

    `limit_bps` = 0 berarti tanpa batas. Batas bisa diubah saat unduhan jalan.
    """

    def __init__(self, limit_bps: int = 0, burst_seconds: float = 0.5) -> None:
        self._lock = threading.Lock()
        self._limit = max(0, int(limit_bps))
        self._burst_seconds = burst_seconds
        self._tokens = self._capacity()
        self._last = time.monotonic()

    @property
    def limit(self) -> int:
        return self._limit

    def set_limit(self, limit_bps: int) -> None:
        with self._lock:
            self._limit = max(0, int(limit_bps))
            self._tokens = min(self._tokens, self._capacity())
            self._last = time.monotonic()

    def _capacity(self) -> float:
        return self._limit * self._burst_seconds if self._limit else 0.0

    def acquire(self, amount: int, stop: threading.Event | None = None) -> None:
        """Tahan pemanggil sampai `amount` byte boleh dikirim."""
        if amount <= 0:
            return
        while True:
            with self._lock:
                if self._limit <= 0:
                    return
                now = time.monotonic()
                cap = max(float(amount), self._capacity())
                self._tokens = min(
                    cap, self._tokens + (now - self._last) * self._limit
                )
                self._last = now
                if self._tokens >= amount:
                    self._tokens -= amount
                    return
                deficit = amount - self._tokens
                wait = min(deficit / self._limit, 0.25)
            if stop is not None and stop.wait(wait):
                return
            if stop is None:
                time.sleep(wait)


class SpeedMeter:
    """Perkiraan kecepatan dengan exponential moving average."""

    def __init__(self, half_life: float = 1.5) -> None:
        self._half_life = half_life
        self._speed = 0.0
        self._last_bytes = 0
        self._last_time: float | None = None

    def update(self, total_bytes: int) -> float:
        now = time.monotonic()
        if self._last_time is None:
            self._last_time = now
            self._last_bytes = total_bytes
            return 0.0
        dt = now - self._last_time
        if dt < 1e-3:
            return self._speed
        instant = max(0, total_bytes - self._last_bytes) / dt
        alpha = 1.0 - 0.5 ** (dt / self._half_life)
        self._speed += alpha * (instant - self._speed)
        self._last_time = now
        self._last_bytes = total_bytes
        return self._speed

    def reset(self, total_bytes: int = 0) -> None:
        self._speed = 0.0
        self._last_bytes = total_bytes
        self._last_time = None

    @property
    def speed(self) -> float:
        return self._speed
