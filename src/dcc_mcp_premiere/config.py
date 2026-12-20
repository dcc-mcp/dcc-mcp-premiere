"""Runtime configuration for the adobepy-backed Premiere adapter."""

from __future__ import annotations

import os
from dataclasses import dataclass

_UNSET = object()


def _positive_float(name: str, default: str, minimum: float) -> float:
    try:
        value = float(os.getenv(name, default))
    except ValueError as error:
        raise ValueError(f"{name} must be numeric") from error
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def _positive_int(name: str, default: str | None = None) -> int | None:
    raw = os.getenv(name, default)
    if raw is None or not raw.strip():
        return None
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")
    return value


@dataclass(frozen=True)
class PremiereConfig:
    broker_url: str | None = None
    token: str | None = None
    broker_path: str | None = None
    target: str = "default"
    dcc_pid: int | None = None
    dcc_window_title: str | None = None
    dcc_window_handle: int | None = None
    timeout: float = 5.0
    poll_interval: float = 2.0

    def __post_init__(self) -> None:
        for name, value in (
            ("dcc_pid", self.dcc_pid),
            ("dcc_window_handle", self.dcc_window_handle),
        ):
            if value is None:
                continue
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.dcc_pid == os.getpid():
            raise ValueError("dcc_pid must identify Premiere, not the adapter process")

    @classmethod
    def from_env(
        cls,
        *,
        dcc_pid: int | None | object = _UNSET,
        dcc_window_handle: int | None | object = _UNSET,
        dcc_window_title: str | None | object = _UNSET,
    ) -> "PremiereConfig":
        return cls(
            broker_url=os.getenv("ADOBEPY_BROKER_URL"),
            token=os.getenv("ADOBEPY_TOKEN"),
            broker_path=os.getenv("ADOBEPY_BROKER_PATH"),
            target=os.getenv("ADOBEPY_TARGET", "default"),
            dcc_pid=(_positive_int("DCC_MCP_PREMIERE_DCC_PID") if dcc_pid is _UNSET else dcc_pid),
            dcc_window_title=(
                os.getenv("DCC_MCP_PREMIERE_DCC_WINDOW_TITLE")
                if dcc_window_title is _UNSET
                else dcc_window_title
            ),
            dcc_window_handle=(
                _positive_int("DCC_MCP_PREMIERE_DCC_WINDOW_HANDLE")
                if dcc_window_handle is _UNSET
                else dcc_window_handle
            ),
            timeout=_positive_float("DCC_MCP_PREMIERE_BROKER_TIMEOUT_SECS", "5", 0.1),
            poll_interval=_positive_float("DCC_MCP_PREMIERE_BRIDGE_POLL_SECS", "2", 0.25),
        )


__all__ = ["PremiereConfig"]
