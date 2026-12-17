# Autonomous Hotel Operations & Management Automation System

Python 3.12 agent that polls the hotel simulation API and autonomously handles room allocation, housekeeping,
maintenance, guest messages and unexpected notices. Persistent (SQLite), idempotent, restart-safe.

## Tech stack
| Technology | Used for |
|---|---|
| Python 3.12 | The whole application |
| FastAPI + Uvicorn | Web API to start, stop and monitor the agent |
| httpx | Calls to the hotel REST API |
| SQLite (`sqlite3`, WAL mode) | Saved state: event dedup, cursor, action ledger |
| python-dotenv | Loading API keys and settings from `.env` |
| dataclasses | Data models and configuration |
| argparse | Command-line interface (`preflight`, `practice`, `final`) |
| logging | Log files in `logs/` |
| pytest | Test suite against a fake hotel API |

Decisions are rule-based (allocation rules, keyword message classification, reply templates, priority levels).
No AI/LLM model is used.

## Status (read this first)
The real API response/request schemas were **not observable** when this was built (the practice day was already
finished: `/status` returned `finished: true`, other GETs returned 410). All schema guesses are isolated in
`hotel/adapter.py` (`ASSUMPTIONS` list + POST body builders). **Validate them against a live practice day
before trusting any score.** The mocked test-suite proves the logic, not the real API shapes.

## Install
```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # set API_KEY (practice). Never commit .env
```
## Run
```
.venv/bin/python run.py preflight                      # readiness report, read-only GETs
.venv/bin/python run.py practice --confirm-practice    # runs against the ACTIVE practice day
.venv/bin/python run.py final --confirm-final "RUN FINAL"   # disabled unless explicitly confirmed; uses FINAL_API_KEY
.venv/bin/pytest -v                                    # mocked API only; never touches the network
```
`practice` without `--confirm-practice` stops after the readiness report. The app never resets or restarts a day
(there is no such call in the code).

## Web API (FastAPI)
```
.venv/bin/uvicorn hotel.api:app            # http://127.0.0.1:8000, interactive docs at /docs
```
| Endpoint | Purpose |
|---|---|
| `GET /health` | Server is up |
| `GET /preflight` | Readiness report (read-only) |
| `POST /agent/start` | Start the practice agent; body `{"confirm_practice": true}` |
| `POST /agent/stop` | Stop the agent |
| `GET /agent/status` | Running flag, rooms, recent decisions, errors |
| `GET /dashboard` | Text dashboard |

The API has no authentication, so keep it on 127.0.0.1. It runs practice mode only; the final run is CLI-only.
Do not run the CLI agent and the API agent at the same time. Logs go to `logs/api.log`.

## Architecture
| Module | Role |
|---|---|
| `client.py` | httpx wrapper. Whitelisted endpoints only. GET retried with exponential backoff; POST sent once (network/5xx -> `UncertainPost`, checked later, see Recovery). 410 -> `DayOver`. |
| `ratelimit.py` | Shared 5 req/s limiter. |
| `adapter.py` | Only place that knows API shapes (assumed). |
| `db.py` | SQLite (WAL). Event dedup, persisted cursor (advanced atomically with event effects), action ledger written *before* every POST. |
| `engine.py` | Tick: status -> events (batches of 50) -> rooms/bookings -> merge (events override stale report) -> notices -> verify -> act in priority order. |
| `rooms.py` | Allocation rules and the reason string shown on the dashboard. |
| `messages.py` | Topic classifier, safe reply templates, deadlines (2h / 30min safety). |
| `notices.py` | Generic free-text notice analysis: deadline, rooms/floors, supported actions (clean/repair), unsupported actions logged, never invented. |
| `priority.py`, `resources.py` | Deadline-aware priority (1 safety ... 5 routine); worker pools (2 cleaners x 30 min, 1 repairer x 45 min). |
| `api.py` | FastAPI endpoints; runs the engine in a background thread. |
| `dashboard.py`, `cli.py` | Terminal dashboard with decision reasons; modes and safeguards. |

Priority order inside each tick: safety work -> safety replies -> arriving guests -> urgent repairs/notice work -> messages -> routine cleaning. A busy worker pool never blocks higher-priority items because each is evaluated independently and higher ones claim workers first.

## Recovery behaviour
- A POST the API rejects with 4xx is resent on later ticks, at most 3 sends in total. Network errors and 5xx get no
  immediate resend; they are checked on later ticks:
  - assignment: looked up in `/bookings`; resent once if missing.
  - cleaning / repair: checked against room status; requeued if the room did not change.
  - reply: cannot be looked up. Safety and refund replies are resent once (a guest may get two); others are not.
  - anything still unsettled is listed as "Unconfirmed" on the dashboard and in `/agent/status`.
- Dirty or damaged rooms in `/rooms` get a job even when no event announced them.
- Unreadable records are logged and skipped.
- If hotel time goes backwards (new day), the database is copied to `*.prev-<n>.db` and cleared. A new day first
  seen at a later hotel time than the old one ended is not detected (a finished day ends at 22:00, so this needs an
  interrupted run): delete `hotel_practice.db` in that case.

## Known limitations
- API schemas and POST bodies are assumptions (see above); event-type names are matched by substring.
- The workers are tracked locally (`/clean` and `/repair` are assumed to start a job immediately with no worker id).
- Replies are template-based; topic classification is keyword-based and may mislabel unusual wording.
- Repair/cleaning is non-preemptive: a started routine repair is not interrupted by a later safety repair.
- Comment preferences understood: quiet / high floor / low floor / near lift; other comments are not interpreted.
- Not yet validated against a live day, so no score claims.
