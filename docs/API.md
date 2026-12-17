# API usage (documented endpoints only)
GET /status, /rooms, /bookings, /events?after=N; POST /assign, /clean, /repair, /reply.
Auth: `Authorization: Bearer <API_KEY>`. Limit: 5 req/s (shared limiter). Base: https://ai-interview.azzurrohotels.com/api/hotel/v1

Observed: `GET /status` -> `{"finished":true,"ends_at":"22:00","hotel_time":"22:00"}`; other GETs -> HTTP 410 `{"error":"The hotel day is over."}`.
Everything else is assumed; see `hotel/adapter.py::ASSUMPTIONS`.
