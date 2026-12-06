"""请求与响应模型。"""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

MAX_SLOTS = 8
MAX_REGIONS = 8
MAX_POINTS = 8


class SlotIn(BaseModel):
    code: str = Field(..., min_length=1, max_length=32, description="落点编码，如 s1")
    presses: list[str] = Field(
        default_factory=list, description="该落点压住的固定点编码"
    )
    covers: list[str] = Field(
        default_factory=list, description="该落点遮住的待拍区编码"
    )
    start_position: str = Field(
        ..., min_length=1, max_length=128, description="压条起始位置（现场坐标/描述）"
    )

    @field_validator("code", "start_position")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("不能为空字符串")
        return v

    @field_validator("presses", "covers")
    @classmethod
    def _unique(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("列表内编码不能重复")
        return v


class ScrollCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128, description="长卷名称")
    regions: list[str] = Field(..., description="待拍区编码，至多 8 个")
    fixed_points: list[str] = Field(..., description="必须压住的固定点编码，至多 8 个")
    slots: list[SlotIn] = Field(..., description="压条落点，至多 8 个")
    initial_occupied: list[str] = Field(
        ..., description="初始在位压条所在落点编码"
    )

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("名称不能为空")
        return v

    @field_validator("regions", "fixed_points", "initial_occupied")
    @classmethod
    def _unique_list(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("列表内编码不能重复")
        return v


class MoveRegister(BaseModel):
    from_slot: str = Field(..., min_length=1, description="压条当前所在落点")
    to_slot: str = Field(..., min_length=1, description="挪往的空落点")
    note: str | None = Field(default=None, max_length=256)


class MarkShot(BaseModel):
    region: str = Field(..., min_length=1, description="要登记的待拍区")
    note: str | None = Field(default=None, max_length=256)


class SlotOut(BaseModel):
    code: str
    presses: list[str]
    covers: list[str]
    start_position: str


class MoveOut(BaseModel):
    seq: int
    id: int
    from_slot: str
    to_slot: str
    note: str | None
    created_at: str


class ShotOut(BaseModel):
    region: str
    status: str
    updated_at: str | None


class ScrollOut(BaseModel):
    id: int
    name: str
    regions: list[str]
    fixed_points: list[str]
    slots: list[SlotOut]
    initial_occupied: list[str]
    occupied: list[str]
    shots: list[ShotOut]
    created_at: str


class PlanStep(BaseModel):
    seq: int
    bar_from: str
    to_slot: str
    occupied: list[str]
    visible_regions: list[str]
    newly_visible: list[str]


class PlanOut(BaseModel):
    scroll_id: int
    solvable: bool
    moves: int | None
    states_explored: int
    reachable_states: int
    remaining_regions: list[str]
    currently_visible: list[str]
    steps: list[PlanStep]


class ErrorOut(BaseModel):
    detail: str
