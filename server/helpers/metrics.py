import contextvars
import functools
import json
import logging
import time
from dataclasses import dataclass, field
from helpers.logger import get_logger

logger = get_logger(__name__, logging.INFO)


@dataclass
class _CallMetrics:
    es_took_ms: int | float | None = None
    hit_count: int | None = None
    clamped_keys: set[str] = field(default_factory=set)


_current_call: contextvars.ContextVar[_CallMetrics | None] = contextvars.ContextVar("tool_metrics_call", default=None)


def log_tool(function):
    """Log one query-free metrics record for each registered tool invocation."""

    @functools.wraps(function)
    async def wrapped(*args, **kwargs):
        metrics = _CallMetrics()
        token = _current_call.set(metrics)
        started = time.perf_counter()
        error_code = None
        try:
            return await function(*args, **kwargs)
        except Exception as error:
            error_code = _error_code(error)
            raise
        finally:
            elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
            record = {
                "tool": function.__name__,
                "latency_ms": elapsed_ms,
                "es_took_ms": metrics.es_took_ms,
                "hit_count": metrics.hit_count,
                "clamped_keys": sorted(metrics.clamped_keys),
                "error_code": error_code,
                "zero_hits": metrics.hit_count == 0 if metrics.hit_count is not None else None,
            }
            logger.info("tool_metrics %s", json.dumps(record, separators=(",", ":"), sort_keys=True))
            _current_call.reset(token)

    return wrapped


def record_es_request(clamps: dict) -> None:
    metrics = _current_call.get()
    if metrics is not None:
        _collect_clamped_keys(clamps, metrics.clamped_keys)


def record_es_response(data: dict) -> None:
    metrics = _current_call.get()
    if metrics is None:
        return

    took = data.get("took")
    if isinstance(took, (int, float)):
        metrics.es_took_ms = (metrics.es_took_ms or 0) + took
    hits = data.get("hits")
    if not isinstance(hits, dict):
        return
    total = hits.get("total")
    count = total.get("value") if isinstance(total, dict) else total
    if isinstance(count, int) and not isinstance(count, bool):
        metrics.hit_count = (metrics.hit_count or 0) + count


def log_tool_feedback(tool: str, expected: str, observed: str) -> None:
    # TODO: create issue on github instead ?
    record = {
        "reported_tool": tool,
        "expected": expected,
        "observed": observed,
    }
    logger.info("tool_feedback %s", json.dumps(record, separators=(",", ":"), sort_keys=True))


def _collect_clamped_keys(value, keys: set[str], prefix: str = "") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else key
            if isinstance(child, dict):
                _collect_clamped_keys(child, keys, path)
            elif child is not None:
                keys.add(path)


def _error_code(error: Exception) -> str:
    for candidate in (*error.args, getattr(error, "message", None)):
        if isinstance(candidate, dict) and isinstance(candidate.get("error"), str):
            return candidate["error"]
    return type(error).__name__
