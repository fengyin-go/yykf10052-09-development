"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    detail: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None

    def all_values(self) -> dict[str, Any]:
        flat = {key: value for key, value in (self.model_extra or {}).items()}
        flat.update(self.values)
        return flat


class ActionPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    action: str
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None

    def all_values(self) -> dict[str, Any]:
        """values 之外的顶层参数也并入动作参数，兼容旧式平铺请求。"""
        flat = {key: value for key, value in (self.model_extra or {}).items()}
        flat.update(self.values)
        return flat
