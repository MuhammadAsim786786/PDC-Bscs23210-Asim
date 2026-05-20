import asyncio
import time
import sys
import httpx
import pytest

BASE_URL = "http://127.0.0.1:8000"
STUDENT_ID = "BSCS23210"


async def post(client, path, json=None):
    return await client.post(f"{BASE_URL}{path}", json=json, timeout=30.0)

async def get(client, path):
    return await client.get(f"{BASE_URL}{path}", timeout=10.0)

def check(label, condition):
    icon = "PASS" if condition else "FAIL"
    print(f"  [{icon}] {label}")
    assert condition, f"Failed: {label}"


async def run_demo():
    async with httpx.AsyncClient() as client:

        print("\n--- verifying server ---")
        r = await get(client, "/")
        check("server responds 200", r.status_code == 200)
        check(f"X-Student-ID header is {STUDENT_ID}", r.headers.get("x-student-id") == STUDENT_ID)

        await post(client, "/reset-breaker")
        r = await get(client, "/circuit-status")
        if r.json()["llm_broken"]:
            await post(client, "/toggle-llm-failure")

        # Phase 1: LLM broken, requests hit the timeout
        print("\n--- phase 1: llm down, requests block until timeout fires ---")
        await post(client, "/toggle-llm-failure")
        print("  LLM set to broken (60s hang). call_timeout=5s will cut each request short.")

        times = []
        for i in range(1, 4):
            t0 = time.perf_counter()
            r = await post(client, "/generate", {"prompt": f"prompt {i}"})
            elapsed = time.perf_counter() - t0
            body = r.json()
            times.append(elapsed)
            print(f"  req {i}: {elapsed:.2f}s  source={body['source']}  circuit={body['circuit_state']}")

        print(f"  avg: {sum(times)/len(times):.2f}s per request (without a breaker this would be ~60s each)")

        # Phase 2: Circuit is now OPEN, fallback is instant
        print("\n--- phase 2: circuit open, fallback served instantly ---")
        fast_times = []
        for i in range(1, 6):
            t0 = time.perf_counter()
            r = await post(client, "/generate", {"prompt": f"prompt {i}"})
            elapsed = time.perf_counter() - t0
            body = r.json()
            fast_times.append(elapsed)
            print(f"  req {i}: {elapsed*1000:.1f}ms  source={body['source']}  circuit={body['circuit_state']}")

        avg_fast = sum(fast_times) / len(fast_times)
        print(f"  avg: {avg_fast*1000:.1f}ms")
        check("all requests returned under 200ms", avg_fast < 0.2)

        fallback_sources = []
        for _ in range(5):
            resp = await post(client, "/generate", {"prompt": "x"})
            fallback_sources.append(resp.json()["source"])
        check("all requests returned fallback", all(s == "fallback" for s in fallback_sources))

        # Phase 3: Non-LLM routes still work
        print("\n--- phase 3: non-llm routes unaffected ---")
        r = await get(client, "/")
        check("GET / returns 200 while circuit is open", r.status_code == 200)
        r = await get(client, "/circuit-status")
        check("GET /circuit-status returns 200", r.status_code == 200)
        check("circuit state is OPEN", r.json()["state"] == "OPEN")
        print(f"  circuit status: {r.json()}")

        # Phase 4: LLM recovers, circuit resets
        print("\n--- phase 4: recovery ---")
        await post(client, "/toggle-llm-failure")
        print("  LLM set back to healthy. waiting 15s for cooldown...")
        await asyncio.sleep(16)

        r = await post(client, "/generate", {"prompt": "recovery probe"})
        body = r.json()
        print(f"  result: source={body['source']}  circuit={body['circuit_state']}")
        check("circuit back to CLOSED", body["circuit_state"] == "CLOSED")
        check("response from LLM, not fallback", body["source"] == "llm")

        print("\nall checks passed")


# Unit tests (no server needed)

from circuit_breaker import CircuitBreaker, CircuitBreakerConfig, CircuitBreakerOpenError, CircuitState


@pytest.mark.asyncio
async def test_circuit_opens_after_threshold():
    cb = CircuitBreaker("test", CircuitBreakerConfig(failure_threshold=3, call_timeout=1.0))

    async def failing():
        raise RuntimeError("boom")

    for _ in range(3):
        with pytest.raises((RuntimeError, CircuitBreakerOpenError)):
            await cb.call(failing)

    assert cb.state == CircuitState.OPEN


@pytest.mark.asyncio
async def test_open_circuit_short_circuits():
    cb = CircuitBreaker("test", CircuitBreakerConfig(failure_threshold=1, call_timeout=1.0))

    async def failing():
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await cb.call(failing)

    assert cb.state == CircuitState.OPEN

    t0 = time.perf_counter()
    with pytest.raises(CircuitBreakerOpenError):
        await cb.call(failing)

    assert (time.perf_counter() - t0) < 0.05


@pytest.mark.asyncio
async def test_timeout_enforced():
    cb = CircuitBreaker("test", CircuitBreakerConfig(failure_threshold=5, call_timeout=0.5))

    async def slow():
        await asyncio.sleep(60)

    t0 = time.perf_counter()
    with pytest.raises(Exception):
        await cb.call(slow)

    assert (time.perf_counter() - t0) < 1.0


@pytest.mark.asyncio
async def test_circuit_recovers_after_cooldown():
    cb = CircuitBreaker("test", CircuitBreakerConfig(failure_threshold=1, call_timeout=1.0, recovery_timeout=0.1))

    async def failing():
        raise RuntimeError("boom")

    async def healthy():
        return "ok"

    with pytest.raises(RuntimeError):
        await cb.call(failing)

    assert cb.state == CircuitState.OPEN

    await asyncio.sleep(0.15)

    result = await cb.call(healthy)
    assert result == "ok"
    assert cb.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_x_student_id_header_present():
    from httpx import AsyncClient, ASGITransport
    from main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.get("/")
        assert r.headers.get("x-student-id") == STUDENT_ID

        r2 = await client.post("/generate", json={"prompt": "test"})
        assert r2.headers.get("x-student-id") == STUDENT_ID


@pytest.mark.asyncio
async def test_fallback_when_circuit_open():
    from httpx import AsyncClient, ASGITransport
    from main import app, llm_breaker

    async with llm_breaker._lock:
        llm_breaker._state = CircuitState.OPEN
        llm_breaker._failure_count = 99
        llm_breaker._last_failure_time = time.monotonic()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.post("/generate", json={"prompt": "hello"})
        assert r.status_code == 200
        body = r.json()
        assert body["source"] == "fallback"
        assert body["circuit_state"] == "OPEN"

    async with llm_breaker._lock:
        llm_breaker._state = CircuitState.CLOSED
        llm_breaker._failure_count = 0


if __name__ == "__main__":
    print(f"StudySync circuit breaker demo | student: {STUDENT_ID}")
    print("server must be running: uvicorn main:app --reload\n")

    try:
        asyncio.run(run_demo())
    except httpx.ConnectError:
        print("could not connect to server at http://127.0.0.1:8000")
        print("start it first: uvicorn main:app --reload")
        sys.exit(1)