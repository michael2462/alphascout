"""Shared API status vocabulary (kept separate to avoid import cycles)."""

from typing import Literal

from pydantic import BaseModel

ComponentState = Literal["ok", "not_configured", "not_implemented", "unavailable", "degraded"]
DataSource = Literal["live", "delayed", "historical", "mock", "unavailable"]


class Component(BaseModel):
    status: ComponentState
    detail: str
    data_source: DataSource | None = None
