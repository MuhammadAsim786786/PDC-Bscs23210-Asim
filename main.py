# Part 3: Circuit Breaker implementation

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from circuit_breaker import CircuitBreaker, CircuitBreakerConfig, CircuitBreakerOpenError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
logger = logging.getLogger(__name__)

STUDENT_ID = "BSCS23210"

llm_breaker = CircuitBreaker(
    name="llm-api",
    config=CircuitBreakerConfig(
        failure_threshold=3,
        recovery_timeout=15.0,
        call_timeout=5.0,
    ),
)

_llm_is_broken: bool = False


async def _call_llm(prompt: str) -> str:
    if _llm_is_broken:
        logger.warning("LLM is broken, simulating 60s hang")
        await asyncio.sleep(60)
        raise RuntimeError("LLM unreachable")

    await asyncio.sleep(0.3)
    return f"AI study summary for: '{prompt}'"


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("StudySync starting (student: %s)", STUDENT_ID)
    yield
    logger.info("StudySync shutting down")


app = FastAPI(
    title="StudySync API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def add_student_id_header(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Student-ID"] = STUDENT_ID
    return response


class GenerateRequest(BaseModel):
    prompt: str


class GenerateResponse(BaseModel):
    result: str
    source: str
    circuit_state: str


class CircuitStatusResponse(BaseModel):
    name: str
    state: str
    failure_count: int
    failure_threshold: int
    call_timeout_seconds: float
    recovery_timeout_seconds: float
    llm_broken: bool


@app.get("/")
async def root():
    return {"status": "ok", "student_id": STUDENT_ID}


@app.post("/generate", response_model=GenerateResponse)
async def generate(body: GenerateRequest):
    try:
        result = await llm_breaker.call(_call_llm, body.prompt)
        return GenerateResponse(result=result, source="llm", circuit_state=llm_breaker.state)

    except CircuitBreakerOpenError:
        return GenerateResponse(
            result="AI assistant is temporarily unavailable, please try again shortly.",
            source="fallback",
            circuit_state=llm_breaker.state,
        )

    except asyncio.TimeoutError:
        return GenerateResponse(
            result="AI assistant timed out, please try again.",
            source="fallback",
            circuit_state=llm_breaker.state,
        )

    except Exception as e:
        logger.error("Unexpected error in /generate: %s", e)
        return GenerateResponse(
            result="An unexpected error occurred.",
            source="fallback",
            circuit_state=llm_breaker.state,
        )


@app.get("/circuit-status", response_model=CircuitStatusResponse)
async def circuit_status():
    return CircuitStatusResponse(**llm_breaker.get_status(), llm_broken=_llm_is_broken)


@app.post("/toggle-llm-failure")
async def toggle_llm_failure():
    global _llm_is_broken
    _llm_is_broken = not _llm_is_broken
    state = "broken" if _llm_is_broken else "healthy"
    logger.warning("LLM mock toggled to: %s", state)
    return {"llm_broken": _llm_is_broken, "message": f"LLM is now {state}"}


@app.post("/reset-breaker")
async def reset_breaker():
    from circuit_breaker import CircuitState
    async with llm_breaker._lock:
        llm_breaker._state = CircuitState.CLOSED
        llm_breaker._failure_count = 0
        llm_breaker._last_failure_time = 0.0
    return {"message": "breaker reset", "state": llm_breaker.state}