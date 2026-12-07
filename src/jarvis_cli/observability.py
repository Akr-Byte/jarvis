"""Local telemetry and empirical route calibration for Jarvis CLI."""

from __future__ import annotations

from jarvis_cli import config as jarvis_config

from jarvis_core import configure_otel as _core_configure_otel
from jarvis_core.calibration import RouteObservation as _CoreRouteObservation

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
import json
import os
from pathlib import Path
from statistics import fmean
from time import perf_counter, time
from typing import Any, Iterator
import uuid


def configure_otel(service: str = "jarvis-cli") -> None:
    """Configure an SDK/OTLP exporter only when the user supplied an endpoint.

    Delegates to jarvis_core.telemetry.configure_otel (the local copy
    latched its configured flag even with no endpoint, permanently
    disabling later configuration; Core leaves it unset so a later call
    with an endpoint can still succeed).
    """
    endpoint = jarvis_config.getenv("JARVIS_OTEL_ENDPOINT") or jarvis_config.getenv(
        "OTEL_EXPORTER_OTLP_ENDPOINT"
    )
    _core_configure_otel(service, endpoint=endpoint or None)


# RouteObservation is Core's calibration type (quality replaces the former
# local `score` field; CalibrationStore.load migrates legacy rows).
RouteObservation = _CoreRouteObservation

_CORE_OBSERVATION_FIELDS = {field.name for field in fields(_CoreRouteObservation)}


def _observation_from_row(row: Any) -> RouteObservation:
    """Build a Core RouteObservation from a stored row, tolerating the
    legacy local format (``score`` instead of ``quality``, possible
    unknown keys from older writers)."""
    data = dict(row)
    if "quality" not in data and "score" in data:
        data["quality"] = data.pop("score")
    return _CoreRouteObservation(
        **{k: v for k, v in data.items() if k in _CORE_OBSERVATION_FIELDS}
    )


class CalibrationStore:
    def __init__(self, path: str | Path | None = None) -> None:
        configured = path or jarvis_config.getenv("JARVIS_CALIBRATION_FILE")
        self.path = (
            Path(configured).expanduser()
            if configured
            else Path.home() / ".config/jarvis/route-observations.json"
        )

    def load(self) -> list[RouteObservation]:
        if not self.path.is_file():
            return []
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
            return [_observation_from_row(row) for row in rows]
        except (OSError, ValueError, TypeError):
            return []

    def record(self, observation: RouteObservation) -> None:
        rows = self.load()
        rows.append(observation)
        rows = rows[-5000:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps([asdict(row) for row in rows], indent=2), encoding="utf-8"
        )
        temporary.replace(self.path)

    def utility(self, route: str, category: str) -> tuple[float, int] | None:
        rows = [
            row
            for row in self.load()
            if row.route == route and row.category in {category, "general", "*"}
        ]
        if not rows:
            return None
        success = fmean(1.0 if row.success else 0.0 for row in rows)
        quality = fmean(max(0.0, min(1.0, row.quality)) for row in rows)
        incorrect = fmean(1.0 if row.incorrect_completion else 0.0 for row in rows)
        latency = fmean(max(0.0, row.latency_ms) for row in rows)
        failures = fmean(max(0, row.tool_failures) for row in rows)
        utility = (
            success * 55
            + quality * 35
            - incorrect * 50
            - min(latency / 1000, 30) * 0.2
            - failures * 2
        )
        if len(rows) < 3:
            utility -= (3 - len(rows)) * 4
        return utility, len(rows)

    def leaderboard(self, category: str) -> list[dict[str, Any]]:
        routes = sorted({row.route for row in self.load()})
        values: list[dict[str, Any]] = []
        for route in routes:
            scored = self.utility(route, category)
            if scored:
                values.append(
                    {"route": route, "utility": scored[0], "samples": scored[1]}
                )
        return sorted(
            values,
            key=lambda item: (item["utility"], item["samples"]),
            reverse=True,
        )


class Telemetry:
    def __init__(self, service: str = "jarvis-cli") -> None:
        self.service = service
        configure_otel(service)
        path = jarvis_config.getenv("JARVIS_OTEL_JSONL")
        self.path = (
            Path(path).expanduser()
            if path
            else Path.home() / ".local/state/jarvis/telemetry.jsonl"
        )
        self._tracer = None
        try:
            from opentelemetry import trace  # type: ignore

            self._tracer = trace.get_tracer(service)
        except Exception:
            self._tracer = None

    @contextmanager
    def span(self, name: str, **attributes: Any) -> Iterator[dict[str, Any]]:
        record = {
            "service": self.service,
            "name": name,
            "trace_id": uuid.uuid4().hex,
            "span_id": uuid.uuid4().hex[:16],
            "started_at": time(),
            "attributes": attributes,
            "status": "ok",
        }
        started = perf_counter()
        cm = self._tracer.start_as_current_span(name) if self._tracer else None
        native = cm.__enter__() if cm else None
        if native is not None:
            for key, value in attributes.items():
                try:
                    native.set_attribute(key, value)
                except Exception:
                    pass
        error_info = (None, None, None)
        try:
            yield record
        except BaseException as exc:
            record["status"] = "error"
            record["error"] = str(exc)[:4000]
            error_info = (type(exc), exc, exc.__traceback__)
            if native is not None:
                try:
                    native.record_exception(exc)
                except Exception:
                    pass
            raise
        finally:
            record["duration_ms"] = (perf_counter() - started) * 1000
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            if cm:
                cm.__exit__(*error_info)


def install_calibrated_routing() -> None:
    """No-op compatibility shim.

    Measured routing now lives directly in ``profiles.select_calibrated``
    (collapsed from the former profiles -> observability -> routing_v07
    wrapper stack in the 0.23 adoption wave); nothing left to install.
    """
    return None
