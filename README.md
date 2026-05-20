Muhammad Asim | BSCS23210

# PDC-Sp24-BSCS23210 — Building Resilient Distributed Systems

**Course:** Parallel and Distributed Computing (PDC) — Assignment 4  
**Student ID:** BSCS23210  
**Part Implemented:** Part 3 — Fault Tolerance (Circuit Breaker for LLM API)

---

## What This Implements

A FastAPI backend that wraps an external LLM API call inside a **Circuit Breaker** pattern, solving the single-point-of-failure problem described in Problem 3 of the assignment.

### The Bug (Without Fix)

The LLM API occasionally hangs for 60 seconds. Because FastAPI awaits the call synchronously, every worker slot fills up waiting on the dead provider. The entire application stops responding for all users — even those not using the AI feature.

### The Fix (Circuit Breaker)

Every LLM call passes through three defensive layers:

1. **Hard timeout** (`asyncio.wait_for`, 5 s) — no call ever hangs longer than 5 seconds.
2. **Circuit Breaker** — after 3 consecutive failures, the breaker trips to **OPEN**. All subsequent LLM calls are short-circuited instantly (no network call) and return a graceful fallback message in < 5 ms.
3. **Automatic recovery** — after 15 s cool-down the breaker moves to **HALF_OPEN**, sends one probe request, and resets to **CLOSED** on success.

Non-LLM routes (`/`, `/circuit-status`, etc.) remain fully available throughout the outage.

---

## Project Structure

```
PDC-Sp24-BSCS23210/
├── main.py              # FastAPI app — routes + X-Student-ID middleware
├── circuit_breaker.py   # Reusable async Circuit Breaker (CLOSED/OPEN/HALF_OPEN)
├── test_simulation.py   # Integration demo + pytest unit tests
├── requirements.txt
└── README.md
```

---

## How to Run

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Start the server

```bash
uvicorn main:app --reload
```

The API is now available at `http://127.0.0.1:8000`.  
Interactive docs: `http://127.0.0.1:8000/docs`

### 3. Run the integration demo (requires server running)

Open a **second terminal** and run:

```bash
python test_simulation.py
```

This will:

- Phase 1: Break the mock LLM and fire 3 requests → watch them timeout (5 s each)
- Phase 2: Fire 5 more requests → all return instantly from fallback (circuit is OPEN)
- Phase 3: Hit `/` and `/circuit-status` — they work fine (isolation proof)
- Phase 4: Restore the LLM, wait for cool-down, verify circuit resets to CLOSED

### 4. Run unit tests (no server needed)

```bash
pytest test_simulation.py -v
```

Tests cover:

- Circuit opens after threshold failures
- Open circuit short-circuits instantly (< 50 ms)
- Timeout is enforced (60-second hang cancelled in < 1 s)
- Circuit recovers after cool-down
- `X-Student-ID` header present on every response
- Fallback returned (not HTTP 500) when circuit is OPEN

---

## Key API Endpoints

| Method | Path                  | Description                                  |
| ------ | --------------------- | -------------------------------------------- |
| GET    | `/`                   | Health check                                 |
| POST   | `/generate`           | LLM call (protected by Circuit Breaker)      |
| GET    | `/circuit-status`     | Inspect breaker state                        |
| POST   | `/toggle-llm-failure` | Demo: flip mock LLM between healthy / broken |
| POST   | `/reset-breaker`      | Demo: force-reset breaker to CLOSED          |

---

## Custom Header Verification

Every response includes:

```
X-Student-ID: BSCS23210
```

You can verify this with:

```bash
curl -I http://127.0.0.1:8000/
# → X-Student-ID: BSCS23210
```

---

## Demo Video Script

1. Show the server running and `X-Student-ID` header in browser dev tools.
2. Hit `/generate` while LLM is healthy → instant AI response.
3. Toggle LLM to broken (`POST /toggle-llm-failure`).
4. Fire 3 requests to `/generate` → each takes ~5 s (timeout), circuit opens.
5. Fire more requests → instant fallback (< 5 ms), circuit state = OPEN.
6. Hit `/` → still 200 OK (other routes unaffected).
7. Restore LLM, wait 15 s, hit `/generate` again → circuit resets, real response returns.
