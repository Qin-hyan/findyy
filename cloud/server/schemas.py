"""API 请求/响应模型（pydantic v2）。

隐私边界在这一层由类型强制：所有请求模型都设置 ``extra="forbid"``，
因此客户端如果夹带整张桌面图（如 ``image_base64``/``jpeg`` 字段）会直接
得到 422；ROI 只接受归一化坐标元数据，不接受图像字节。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _StrictModel(BaseModel):
    """禁止未声明字段的基类：结构上拒绝"整图上传"。"""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# 健康检查
# ---------------------------------------------------------------------------


class HealthResponse(BaseModel):
    """``GET /api/v1/health`` 响应。"""

    status: Literal["ok"] = "ok"
    service: str = "findy-cloud"
    version: str
    time: str
    db: Literal["ok"] = "ok"


# ---------------------------------------------------------------------------
# 用户
# ---------------------------------------------------------------------------


class UserCreateRequest(_StrictModel):
    """``POST /api/v1/users`` 请求。"""

    display_name: str | None = Field(default=None, max_length=64)


class UserCreateResponse(BaseModel):
    """用户创建响应；``user_token`` 只在此刻返回一次。"""

    user_id: str
    user_token: str
    token_prefix: str
    created_at: str


# ---------------------------------------------------------------------------
# 设备
# ---------------------------------------------------------------------------


class DeviceRegisterRequest(_StrictModel):
    """``POST /api/v1/devices/register`` 请求。"""

    display_name: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=64)


class DeviceRegisterResponse(BaseModel):
    """设备注册响应；令牌与配对码都只返回一次。"""

    device_id: str
    device_token: str
    token_prefix: str
    pairing_code: str
    created_at: str


class DeviceRotateTokenResponse(BaseModel):
    """设备令牌轮换响应。"""

    device_id: str
    device_token: str
    token_prefix: str
    rotated_at: str


class DeviceBindRequest(_StrictModel):
    """``POST /api/v1/devices/bind`` 请求。"""

    device_id: str = Field(min_length=1, max_length=64)
    pairing_code: str = Field(min_length=6, max_length=6)


class DeviceBindResponse(BaseModel):
    """设备绑定响应。"""

    device_id: str
    user_id: str
    bound_at: str


class DeviceOut(BaseModel):
    """设备公开信息（绝不含令牌与配对码）。"""

    device_id: str
    display_name: str | None
    model: str | None
    user_id: str | None
    bound_at: str | None
    created_at: str
    last_seen_at: str | None
    token_prefix: str


class DeviceListResponse(BaseModel):
    """``GET /api/v1/devices`` 响应。"""

    items: list[DeviceOut]
    count: int


class MeResponse(BaseModel):
    """``GET /api/v1/me`` 响应：当前令牌对应的主体。"""

    kind: Literal["device", "user"]
    id: str
    display_name: str | None
    created_at: str
    user_id: str | None = None
    bound_at: str | None = None


# ---------------------------------------------------------------------------
# 观测
# ---------------------------------------------------------------------------


class RoiMeta(_StrictModel):
    """ROI 元数据：只有归一化坐标与备注，不含图像。"""

    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)
    w: float = Field(gt=0.0, le=1.0)
    h: float = Field(gt=0.0, le=1.0)
    note: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def _check_bounds(self) -> "RoiMeta":
        """校验 ROI 不越界。"""
        if self.x + self.w > 1.0001 or self.y + self.h > 1.0001:
            raise ValueError("ROI 超出 [0,1] 归一化画面范围")
        return self


class ObservationCreateRequest(_StrictModel):
    """设备上报观测的请求体。

    只接受类别、置信度、位置、时间与可选 ROI 元数据；不包含任何图像字段。
    """

    client_event_id: str = Field(min_length=1, max_length=128)
    category: str = Field(min_length=1, max_length=64)
    confidence: float = Field(ge=0.0, le=1.0)
    captured_at: datetime
    object_ref: str | None = Field(default=None, max_length=128)
    region: str | None = Field(default=None, max_length=64)
    bbox: list[float] | None = None
    roi: RoiMeta | None = None
    meta: dict[str, Any] | None = None

    @field_validator("captured_at")
    @classmethod
    def _require_timezone(cls, value: datetime) -> datetime:
        """要求时间带时区，避免"本地时间当 UTC"的静默错误。"""
        if value.tzinfo is None:
            raise ValueError("captured_at 必须包含时区，例如 2026-11-16T01:00:00Z")
        return value

    @field_validator("bbox")
    @classmethod
    def _validate_bbox(cls, value: list[float] | None) -> list[float] | None:
        """bbox 必须是归一化到 [0,1] 的 4 个数字。"""
        if value is None:
            return None
        if len(value) != 4:
            raise ValueError("bbox 必须包含 4 个数字 [x1,y1,x2,y2]")
        for number in value:
            if not 0.0 <= number <= 1.0:
                raise ValueError("bbox 归一化坐标必须位于 [0,1]")
        return value


class ObservationOut(BaseModel):
    """单条观测的公开表示。"""

    observation_id: int
    client_event_id: str
    device_id: str
    profile_id: str | None
    category: str
    object_ref: str | None
    confidence: float
    region: str | None
    bbox: list[float] | None
    roi: dict[str, Any] | None
    captured_at: str
    received_at: str
    deduplicated: bool = False


class ObservationListResponse(BaseModel):
    """观测列表响应。"""

    items: list[ObservationOut]
    count: int


# ---------------------------------------------------------------------------
# 物品档案
# ---------------------------------------------------------------------------


class ObjectCreateRequest(_StrictModel):
    """``POST /api/v1/objects`` 请求。"""

    name: str = Field(min_length=1, max_length=80)
    category: str = Field(min_length=1, max_length=64)
    device_id: str | None = Field(default=None, max_length=64)
    object_ref: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=500)


class ObjectOut(BaseModel):
    """物品档案摘要。"""

    profile_id: str
    name: str
    category: str
    device_id: str | None
    object_ref: str | None
    notes: str | None
    created_at: str
    updated_at: str
    observation_count: int
    last_seen_at: str | None


class ObjectDetail(ObjectOut):
    """物品档案详情（附带最近观测时间线）。"""

    timeline: list[ObservationOut]


class ObjectListResponse(BaseModel):
    """物品档案列表响应。"""

    items: list[ObjectOut]
    count: int


class ObjectTimelineResponse(BaseModel):
    """物品档案时间线响应。"""

    profile_id: str
    items: list[ObservationOut]
    count: int


class ObjectDeleteResponse(BaseModel):
    """物品档案删除结果。

    删除语义为硬删除：档案行删除，已关联到该档案的观测由外键
    ``ON DELETE CASCADE`` 一并删除；未关联到任何档案的设备观测保留。
    """

    deleted: bool
    profile_id: str
    deleted_observations: int


# ---------------------------------------------------------------------------
# 授权（consent）
# ---------------------------------------------------------------------------


class ConsentSetRequest(_StrictModel):
    """``POST /api/v1/consents`` 请求：授予或撤销某项授权。"""

    device_id: str = Field(min_length=1, max_length=64)
    scope: Literal["observation.upload"] = "observation.upload"
    granted: bool
    note: str | None = Field(default=None, max_length=200)


class ConsentOut(BaseModel):
    """单条授权记录。"""

    consent_id: int
    device_id: str
    scope: str
    granted: bool
    policy_version: str
    recorded_at: str
    note: str | None


class ConsentListResponse(BaseModel):
    """授权记录列表响应。"""

    items: list[ConsentOut]
    count: int


# ---------------------------------------------------------------------------
# 用户日志（仅文本/时间，不接受图像）
# ---------------------------------------------------------------------------


class UserLogCreateRequest(_StrictModel):
    """用户日志创建请求；结构上禁止图像字段。"""

    client_log_id: str = Field(min_length=1, max_length=128)
    object_ref: str | None = Field(default=None, max_length=128)
    title: str | None = Field(default=None, max_length=100)
    body: str = Field(min_length=1, max_length=2000)
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def _require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("created_at 必须包含时区，例如 2026-11-16T01:00:00Z")
        return value


class UserLogOut(BaseModel):
    log_id: int
    client_log_id: str
    object_ref: str | None
    title: str | None
    body: str
    created_at: str
    received_at: str


class UserLogListResponse(BaseModel):
    items: list[UserLogOut]
    count: int


class UserLogDeleteResponse(BaseModel):
    deleted: bool
    log_id: int
