"""Validated settings and run requests."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .domains import DomainError, normalize_name
from .endpoints import MAX_NAME_LEN, EndpointError, endpoint_from_dict
from .plan import MAX_SERVERS, PROFILES

MAX_ENDPOINTS = 64
MAX_CUSTOM_TEXT = 200_000


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EndpointIn(_Strict):
    id: Annotated[str, Field(max_length=32)] | None = None
    name: Annotated[str, Field(max_length=MAX_NAME_LEN)] = ""
    ip: Annotated[str, Field(max_length=80)]
    port: Annotated[int, Field(ge=1, le=65535)] = 53
    enabled: bool = True
    preset: Annotated[str, Field(max_length=32)] | None = None


def _zone(v: str | None) -> str | None:
    if v is None or not v.strip():
        return None
    try:
        return normalize_name(v)
    except DomainError as exc:
        raise ValueError(f"invalid test zone: {exc}") from exc


QType = Literal["A", "AAAA"]
Region = Literal["dk", "nordic", "global"]


def _default_qtypes() -> list[QType]:
    return ["A"]


def _default_regions() -> list[Region]:
    return ["dk", "nordic", "global"]


class Settings(_Strict):
    endpoints: list[dict[str, Any]] = Field(default_factory=list, max_length=MAX_ENDPOINTS)
    profile: Literal["quick", "standard", "extended"] = "standard"
    qtypes: list[QType] = Field(default_factory=_default_qtypes)
    transport: Literal["udp", "tcp"] = "udp"
    regions: list[Region] = Field(default_factory=_default_regions)
    use_builtin: bool = True
    use_custom: bool = False
    custom_domains: Annotated[str, Field(max_length=MAX_CUSTOM_TEXT)] = ""
    negative_enabled: bool = False
    negative_zone: str | None = None
    retention: Annotated[int, Field(ge=1, le=500)] = 30

    @field_validator("qtypes")
    @classmethod
    def _qtypes(cls, v: list[QType]) -> list[QType]:
        order: tuple[QType, ...] = ("A", "AAAA")
        out = [t for t in order if t in v]
        if not out:
            raise ValueError("choose A, AAAA or both")
        return out

    @field_validator("regions")
    @classmethod
    def _regions(cls, v: list[Region]) -> list[Region]:
        order: tuple[Region, ...] = ("dk", "nordic", "global")
        return [r for r in order if r in v]

    @field_validator("negative_zone")
    @classmethod
    def _neg(cls, v: str | None) -> str | None:
        return _zone(v)

    @field_validator("endpoints")
    @classmethod
    def _eps(cls, v: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()
        for raw in v:
            item = EndpointIn.model_validate(raw)
            try:
                ep = endpoint_from_dict(item.model_dump())
            except EndpointError as exc:
                raise ValueError(str(exc)) from exc
            if ep.key in seen:
                raise ValueError(f"duplicate endpoint {ep.display}")
            seen.add(ep.key)
            out.append(
                {
                    "id": ep.id,
                    "name": ep.name,
                    "ip": ep.ip,
                    "port": ep.port,
                    "enabled": ep.enabled,
                    "preset": ep.preset,
                }
            )
        return out


class RunRequest(_Strict):
    """Overrides for one run; anything omitted comes from the saved settings."""

    profile: Literal["quick", "standard", "extended"] | None = None
    name_count: Annotated[int, Field(ge=1, le=1000)] | None = None
    accept_smaller: bool = False
    endpoint_ids: list[Annotated[str, Field(max_length=32)]] | None = Field(
        default=None, max_length=MAX_SERVERS * 4
    )
    consent_custom_public: bool = False
    seed: Annotated[int, Field(ge=0, lt=2**53)] | None = None  # tests / reproducibility


class ReplayRequest(_Strict):
    consent_custom_public: bool = False


class EndpointImport(_Strict):
    text: Annotated[str, Field(max_length=100_000)]


class DomainCheck(_Strict):
    text: Annotated[str, Field(max_length=MAX_CUSTOM_TEXT)]


def profile_size(profile: str) -> int:
    return PROFILES[profile]
