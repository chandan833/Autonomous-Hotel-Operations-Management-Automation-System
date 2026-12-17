"""Mocked hotel API (httpx.MockTransport). Shapes follow hotel.adapter.ASSUMPTIONS. Never touches the network."""
import json, httpx
from hotel.client import HotelClient
from hotel.config import Config
from hotel.ratelimit import RateLimiter


def hhmm(m): return f"{m // 60:02d}:{m % 60:02d}"


class FakeHotel:
    def __init__(self, now=8 * 60):
        self.now = now; self.finished = False
        self.rooms = {f * 100 + i: {"number": f * 100 + i, "status": "clean"} for f in range(1, 5) for i in range(1, 6)}
        self.bookings = []; self.events = []; self.posts = []; self.fail_post = None; self.fail_next_get = 0

    def add_event(self, type_, **data):
        self.events.append({"id": len(self.events) + 1, "type": type_, "hotel_time": hhmm(self.now), **data})
        return len(self.events)

    def set_room(self, n, status): self.rooms[n]["status"] = status

    def handler(self, req: httpx.Request):
        path = req.url.path.replace("/api/hotel/v1", "") or req.url.path
        if req.method == "GET":
            if self.fail_next_get: self.fail_next_get -= 1; return httpx.Response(503)
            if self.finished and path != "/status": return httpx.Response(410, json={"error": "The hotel day is over."})
            if path == "/status": return httpx.Response(200, json={"finished": self.finished, "ends_at": "22:00", "hotel_time": hhmm(self.now)})
            if path == "/rooms": return httpx.Response(200, json={"rooms": list(self.rooms.values())})
            if path == "/bookings": return httpx.Response(200, json={"bookings": self.bookings})
            if path == "/events":
                after = int(req.url.params.get("after", 0))
                return httpx.Response(200, json={"events": [e for e in self.events if not str(e["id"]).isdigit() or int(e["id"]) > after]})
        body = json.loads(req.content or b"{}")
        self.posts.append((path, body))
        if self.fail_post:
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(200, json={"ok": True})

    def posts_to(self, path): return [b for p, b in self.posts if p == path]


def make_client(hotel: FakeHotel):
    cfg = Config(api_key="k", base_url="http://fake")
    http = httpx.Client(base_url="http://fake", transport=httpx.MockTransport(hotel.handler))
    return HotelClient(cfg, limiter=RateLimiter(100000), http=http, sleep=lambda s: None)
