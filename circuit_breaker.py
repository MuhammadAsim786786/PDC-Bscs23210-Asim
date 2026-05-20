import asyncio
import time
import logging
from enum import Enum
from dataclasses import dataclass

logger = logging.getLogger(__name__)


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreakerOpenError(Exception):
    pass


@dataclass
class CircuitBreakerConfig:
    failure_threshold: int = 5
    recovery_timeout: float = 30.0
    call_timeout: float = 8.0
    half_open_max_calls: int = 1


class CircuitBreaker:
    def __init__(self, name: str, config: CircuitBreakerConfig | None = None):
        self.name = name
        self.config = config or CircuitBreakerConfig()
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._last_failure_time: float = 0.0
        self._half_open_calls = 0
        self._lock = asyncio.Lock()

    @property
    def state(self) -> CircuitState:
        return self._state

    @property
    def failure_count(self) -> int:
        return self._failure_count

    def _should_attempt_reset(self) -> bool:
        return (time.monotonic() - self._last_failure_time) >= self.config.recovery_timeout

    async def _transition(self, new_state: CircuitState) -> None:
        old = self._state
        self._state = new_state
        logger.warning("[%s] %s -> %s (failures=%d)", self.name, old, new_state, self._failure_count)

    async def call(self, func, *args, **kwargs):
        async with self._lock:
            if self._state == CircuitState.OPEN:
                if self._should_attempt_reset():
                    await self._transition(CircuitState.HALF_OPEN)
                    self._half_open_calls = 0
                else:
                    raise CircuitBreakerOpenError(f"Circuit '{self.name}' is OPEN.")

            if self._state == CircuitState.HALF_OPEN:
                if self._half_open_calls >= self.config.half_open_max_calls:
                    raise CircuitBreakerOpenError(f"Circuit '{self.name}' is HALF_OPEN, probe in flight.")
                self._half_open_calls += 1

        try:
            result = await asyncio.wait_for(func(*args, **kwargs), timeout=self.config.call_timeout)
        except (asyncio.TimeoutError, Exception) as exc:
            await self._record_failure(exc)
            raise

        await self._record_success()
        return result

    async def _record_failure(self, exc: Exception) -> None:
        async with self._lock:
            self._failure_count += 1
            self._last_failure_time = time.monotonic()
            logger.error("[%s] failure #%d: %s", self.name, self._failure_count, exc)
            if self._state == CircuitState.HALF_OPEN:
                await self._transition(CircuitState.OPEN)
            elif self._failure_count >= self.config.failure_threshold:
                await self._transition(CircuitState.OPEN)

    async def _record_success(self) -> None:
        async with self._lock:
            if self._state == CircuitState.HALF_OPEN:
                logger.info("[%s] probe succeeded, resetting to CLOSED", self.name)
                self._failure_count = 0
                await self._transition(CircuitState.CLOSED)
            elif self._state == CircuitState.CLOSED:
                self._failure_count = 0

    def get_status(self) -> dict:
        return {
            "name": self.name,
            "state": self._state,
            "failure_count": self._failure_count,
            "failure_threshold": self.config.failure_threshold,
            "call_timeout_seconds": self.config.call_timeout,
            "recovery_timeout_seconds": self.config.recovery_timeout,
        }