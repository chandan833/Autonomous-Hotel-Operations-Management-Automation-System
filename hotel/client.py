from __future__ import annotations
import logging, time
from typing import Any
import httpx
from .config import Config
from .ratelimit import RateLimiter

log = logging.getLogger("hotel.api")
GET_PATHS = {"/status", "/rooms", "/bookings", "/events"}
POST_PATHS = {"/assign", "/clean", "/repair", "/reply"}


class ApiError(Exception):
    def __init__(self, status: int | None, message: str):
        super().__init__(f"{status}: {message}")
        self.status, self.message = status, message


class DayOver(ApiError):
    """HTTP 410: the hotel day is finished."""


class UncertainPost(ApiError):
    """A POST failed without a definitive answer; outcome must be verified, never blindly retried."""


class HotelClient:
    def __init__(self, cfg: Config, limiter: RateLimiter | None = None,
                 http: httpx.Client | None = None, retries: int = 3, backoff: float = 0.5,
                 sleep=time.sleep, on_error=None):
        self.limiter = limiter or RateLimiter(cfg.max_rps)
        self.http = http or httpx.Client(base_url=cfg.base_url, timeout=cfg.timeout,
                                         headers={"Authorization": f"Bearer {cfg.api_key}"})
        self.retries, self.backoff, self._sleep, self.on_error = retries, backoff, sleep, on_error

    def _record(self, path, status, msg):
        log.warning("API error %s %s: %s", path, status, msg)
        if self.on_error:
            self.on_error(path, status, msg)

    def _parse(self, path: str, r: httpx.Response) -> Any:
        if r.status_code == 410:
            raise DayOver(410, "hotel day over")
        if r.status_code >= 400:
            raise ApiError(r.status_code, r.text[:200])
        try:
            data = r.json()
        except ValueError as e:
            raise ApiError(r.status_code, f"invalid JSON: {e}")
        if not isinstance(data, (dict, list)):
            raise ApiError(r.status_code, "unexpected JSON type")
        return data

    def get(self, path: str, **params) -> Any:
        if path not in GET_PATHS:
            raise ValueError(f"Undocumented GET endpoint: {path}")
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            self.limiter.acquire()
            try:
                r = self.http.get(path, params=params or None)
                if r.status_code in (429, 500, 502, 503, 504):
                    raise ApiError(r.status_code, "retryable")
                return self._parse(path, r)
            except DayOver:
                raise
            except (httpx.TransportError, ApiError) as e:
                if isinstance(e, ApiError) and e.status and e.status < 500 and e.status != 429:
                    raise
                last = e
                self._record(path, getattr(e, "status", None), str(e))
                if attempt < self.retries:
                    self._sleep(self.backoff * 2 ** attempt)
        raise ApiError(None, f"GET {path} failed after retries: {last}")

    def post(self, path: str, payload: dict) -> Any:
        """Single attempt only. Network failures raise UncertainPost so the caller verifies state."""
        if path not in POST_PATHS:
            raise ValueError(f"Undocumented POST endpoint: {path}")
        self.limiter.acquire()
        try:
            r = self.http.post(path, json=payload)
        except httpx.TransportError as e:
            self._record(path, None, str(e))
            raise UncertainPost(None, str(e))
        if r.status_code >= 500:
            self._record(path, r.status_code, r.text[:200])
            raise UncertainPost(r.status_code, r.text[:200])
        try:
            return self._parse(path, r)
        except ApiError as e:
            self._record(path, e.status, e.message)
            raise
