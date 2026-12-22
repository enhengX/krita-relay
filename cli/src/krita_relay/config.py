from __future__ import annotations

import tomllib
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from krita_relay.contract.wire.protocol import INVALID_PARAMS, OpError, config_dir


class CanvasConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    view_max_size: int = Field(1024, ge=64, le=8192)
    view_ttl_seconds: int = Field(3600, ge=0)
    view_max_files: int = Field(100, ge=1)


class RequestConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    default_timeout_seconds: float = Field(60, gt=0, allow_inf_nan=False)
    bridge_queue_limit: int = Field(8, ge=1)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    canvas: CanvasConfig = Field(default_factory=CanvasConfig)
    request: RequestConfig = Field(default_factory=RequestConfig)


def load_config() -> dict:
    path = config_dir() / "config.toml"
    try:
        data = tomllib.loads(path.read_text("utf-8")) if path.exists() else {}
        return Config.model_validate(data).model_dump()
    except (OSError, ValueError, ValidationError) as exc:
        raise OpError(INVALID_PARAMS, f"Invalid configuration: {exc}") from None
