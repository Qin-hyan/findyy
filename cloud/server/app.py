"""Findy 云端服务（MVP）：FastAPI 应用与 ``/api/v1`` 路由。

安全与隐私边界（详见 ``cloud/README.md``）：

- 默认只监听 ``127.0.0.1``，不直接暴露公网；TLS 由外部反向代理终止；
- 设备注册由服务端签发 ``device_id`` 与一次性令牌，令牌只存哈希；
- 所有数据访问都按认证主体隔离：设备只能看自己的观测，用户只能看
  自己绑定设备的数据与自己创建的物品档案；
- 上报接口结构上不接受整张桌面图（请求模型 ``extra="forbid"``），
  ROI 仅接受归一化坐标元数据；
- 绑定设备即自动授予 ``observation.upload`` 授权，用户可随时撤销。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Response

from . import __version__
from .config import CloudSettings
from .db import init_db
from .deps import get_conn, get_settings, require_device, require_principal, require_user
from .errors import ApiError, install_error_handlers
from .repository import (
    backfill_profile_observations,
    bind_device,
    create_device,
    create_profile,
    create_user,
    create_user_log,
    delete_profile,
    find_profile_for_observation,
    get_device,
    get_profile_for_user,
    get_user_by_pk,
    get_user_log_by_client_id,
    insert_observation,
    latest_consent,
    list_consents_for_user,
    list_devices_for_user,
    list_observations_for_device,
    list_observations_for_user,
    list_profiles_for_user,
    list_user_logs,
    profile_stats,
    profile_timeline,
    record_consent,
    soft_delete_user_log,
    update_device_token,
)
from .schemas import (
    ConsentListResponse,
    ConsentOut,
    ConsentSetRequest,
    DeviceBindRequest,
    DeviceBindResponse,
    DeviceListResponse,
    DeviceOut,
    DeviceRegisterRequest,
    DeviceRegisterResponse,
    DeviceRotateTokenResponse,
    HealthResponse,
    MeResponse,
    ObjectCreateRequest,
    ObjectDeleteResponse,
    ObjectDetail,
    ObjectListResponse,
    ObjectOut,
    ObjectTimelineResponse,
    ObservationCreateRequest,
    ObservationListResponse,
    ObservationOut,
    UserCreateRequest,
    UserCreateResponse,
    UserLogCreateRequest,
    UserLogDeleteResponse,
    UserLogListResponse,
    UserLogOut,
)
from .security import (
    DEVICE_TOKEN_PREFIX,
    USER_TOKEN_PREFIX,
    hash_token,
    new_pairing_code,
    new_public_id,
    new_token,
    token_prefix,
)
from .util import to_iso, utc_now_iso

SERVICE_NAME = "findy-cloud"
CONSENT_SCOPE_UPLOAD = "observation.upload"
MAX_META_BYTES = 2048

router = APIRouter(prefix="/api/v1")


# ---------------------------------------------------------------------------
# 行 -> 响应模型
# ---------------------------------------------------------------------------


def _loads(raw: str | None, default: Any = None) -> Any:
    """安全解析数据库中的 JSON 文本列。"""
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:  # pragma: no cover - 数据库被手工改坏时
        return default


def _observation_out(row: sqlite3.Row, *, deduplicated: bool = False) -> ObservationOut:
    """把观测行转换为响应模型。"""
    return ObservationOut(
        observation_id=int(row["id"]),
        client_event_id=row["client_event_id"],
        device_id=row["device_id"],
        profile_id=row["profile_id"],
        category=row["category"],
        object_ref=row["object_ref"],
        confidence=float(row["confidence"]),
        region=row["region"],
        bbox=_loads(row["bbox_json"]),
        roi=_loads(row["roi_json"]),
        captured_at=row["captured_at"],
        received_at=row["received_at"],
        deduplicated=deduplicated,
    )


def _user_id_for_device(conn: sqlite3.Connection, user_pk: int | None) -> str | None:
    """把设备上的 ``user_pk`` 解析成公开 ``user_id``。"""
    if user_pk is None:
        return None
    user = get_user_by_pk(conn, int(user_pk))
    return user["user_id"] if user is not None else None


def _device_out(conn: sqlite3.Connection, row: sqlite3.Row) -> DeviceOut:
    """把设备行转换为公开信息（不含令牌/配对码）。"""
    return DeviceOut(
        device_id=row["device_id"],
        display_name=row["display_name"],
        model=row["model"],
        user_id=_user_id_for_device(conn, row["user_pk"]),
        bound_at=row["bound_at"],
        created_at=row["created_at"],
        last_seen_at=row["last_seen_at"],
        token_prefix=row["token_prefix"],
    )


def _device_public_id(conn: sqlite3.Connection, device_pk: int | None) -> str | None:
    """把设备内部主键解析成公开 ``device_id``。"""
    if device_pk is None:
        return None
    row = conn.execute(
        "SELECT device_id FROM devices WHERE id = ?", (int(device_pk),)
    ).fetchone()
    return row["device_id"] if row is not None else None


def _user_log_out(row: sqlite3.Row) -> UserLogOut:
    return UserLogOut(
        log_id=int(row["id"]),
        client_log_id=row["client_log_id"],
        object_ref=row["object_ref"],
        title=row["title"],
        body=row["body"],
        created_at=row["created_at"],
        received_at=row["received_at"],
    )


def _profile_out(conn: sqlite3.Connection, row: sqlite3.Row) -> ObjectOut:
    """把物品档案行转换为摘要（含观测计数与最近一次出现时间）。"""
    count, last_seen = profile_stats(conn, int(row["id"]))
    return ObjectOut(
        profile_id=row["profile_id"],
        name=row["name"],
        category=row["category"],
        device_id=_device_public_id(conn, row["device_pk"]),
        object_ref=row["object_ref"],
        notes=row["notes"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        observation_count=count,
        last_seen_at=last_seen,
    )


# ---------------------------------------------------------------------------
# 健康检查
# ---------------------------------------------------------------------------


@router.get("/health", response_model=HealthResponse, tags=["system"])
def health(conn: sqlite3.Connection = Depends(get_conn)) -> HealthResponse:
    """健康检查：确认进程存活且数据库可读。"""
    conn.execute("SELECT 1").fetchone()
    return HealthResponse(version=__version__, time=utc_now_iso())


# ---------------------------------------------------------------------------
# 用户
# ---------------------------------------------------------------------------


@router.post("/users", response_model=UserCreateResponse, status_code=201, tags=["users"])
def create_user_endpoint(
    payload: UserCreateRequest,
    conn: sqlite3.Connection = Depends(get_conn),
    settings: CloudSettings = Depends(get_settings),
) -> UserCreateResponse:
    """创建最小用户并签发用户令牌（令牌只返回一次）。

    说明：MVP 没有密码/邮箱/验证码，创建即生效；生产必须替换为真实
    账户体系（见 README「未实现项」）。
    """
    user_id = new_public_id("usr_")
    token = new_token(USER_TOKEN_PREFIX)
    now = utc_now_iso()
    row = create_user(
        conn,
        user_id=user_id,
        display_name=payload.display_name,
        token_hash=hash_token(token, settings.token_pepper),
        token_prefix=token_prefix(token),
        now=now,
    )
    return UserCreateResponse(
        user_id=row["user_id"],
        user_token=token,
        token_prefix=row["token_prefix"],
        created_at=row["created_at"],
    )


# ---------------------------------------------------------------------------
# 设备
# ---------------------------------------------------------------------------


@router.post(
    "/devices/register",
    response_model=DeviceRegisterResponse,
    status_code=201,
    tags=["devices"],
)
def register_device(
    payload: DeviceRegisterRequest,
    conn: sqlite3.Connection = Depends(get_conn),
    settings: CloudSettings = Depends(get_settings),
    x_provisioning_key: str | None = Header(default=None, alias="X-Provisioning-Key"),
) -> DeviceRegisterResponse:
    """注册设备：服务端签发 ``device_id``、一次性设备令牌与配对码。

    若配置了 ``CLOUD_PROVISIONING_KEY``，请求必须携带同值的
    ``X-Provisioning-Key`` 头。
    """
    if settings.provisioning_key is not None and x_provisioning_key != settings.provisioning_key:
        raise ApiError(
            403,
            "INVALID_PROVISIONING_KEY",
            "设备注册需要有效的 X-Provisioning-Key 请求头",
        )
    device_token = new_token(DEVICE_TOKEN_PREFIX)
    pairing_code = new_pairing_code()
    now = utc_now_iso()
    row = create_device(
        conn,
        device_id=new_public_id("dev_"),
        display_name=payload.display_name,
        model=payload.model,
        token_hash=hash_token(device_token, settings.token_pepper),
        token_prefix=token_prefix(device_token),
        pairing_code_hash=hash_token(pairing_code, settings.token_pepper),
        now=now,
    )
    return DeviceRegisterResponse(
        device_id=row["device_id"],
        device_token=device_token,
        token_prefix=row["token_prefix"],
        pairing_code=pairing_code,
        created_at=row["created_at"],
    )


@router.post(
    "/devices/rotate-token",
    response_model=DeviceRotateTokenResponse,
    tags=["devices"],
)
def rotate_device_token(
    conn: sqlite3.Connection = Depends(get_conn),
    settings: CloudSettings = Depends(get_settings),
    device: sqlite3.Row = Depends(require_device),
) -> DeviceRotateTokenResponse:
    """轮换当前设备的令牌；旧令牌立即失效。"""
    token = new_token(DEVICE_TOKEN_PREFIX)
    now = utc_now_iso()
    update_device_token(
        conn,
        int(device["id"]),
        token_hash=hash_token(token, settings.token_pepper),
        token_prefix=token_prefix(token),
    )
    return DeviceRotateTokenResponse(
        device_id=device["device_id"],
        device_token=token,
        token_prefix=token_prefix(token),
        rotated_at=now,
    )


@router.post("/devices/bind", response_model=DeviceBindResponse, tags=["devices"])
def bind_device_endpoint(
    payload: DeviceBindRequest,
    conn: sqlite3.Connection = Depends(get_conn),
    settings: CloudSettings = Depends(get_settings),
    user: sqlite3.Row = Depends(require_user),
) -> DeviceBindResponse:
    """用户凭一次性配对码绑定设备。

    绑定成功后自动写入一条 ``observation.upload`` 授权记录（用户可撤销）。
    已绑定到当前用户的设备再次调用为幂等成功；已绑定到其他用户返回 409。
    """
    device = get_device(conn, payload.device_id)
    if device is None:
        raise ApiError(404, "DEVICE_NOT_FOUND", "设备不存在")
    if device["revoked_at"]:
        raise ApiError(403, "DEVICE_REVOKED", "设备已被吊销")
    if device["user_pk"] == user["id"]:
        return DeviceBindResponse(
            device_id=device["device_id"],
            user_id=user["user_id"],
            bound_at=device["bound_at"] or utc_now_iso(),
        )
    if device["user_pk"] is not None:
        raise ApiError(409, "DEVICE_ALREADY_BOUND", "设备已绑定到其他用户")
    stored_hash = device["pairing_code_hash"]
    if not stored_hash:
        raise ApiError(409, "PAIRING_CODE_CONSUMED", "配对码已被使用，无法再次绑定")
    if hash_token(payload.pairing_code, settings.token_pepper) != stored_hash:
        raise ApiError(403, "INVALID_PAIRING_CODE", "配对码不正确")

    now = utc_now_iso()
    bind_device(conn, int(device["id"]), user_pk=int(user["id"]), now=now)
    record_consent(
        conn,
        user_pk=int(user["id"]),
        device_pk=int(device["id"]),
        scope=CONSENT_SCOPE_UPLOAD,
        granted=True,
        policy_version=settings.consent_policy_version,
        now=now,
        note="绑定设备时自动授权（MVP）；可调用 POST /api/v1/consents 撤销",
    )
    return DeviceBindResponse(
        device_id=device["device_id"],
        user_id=user["user_id"],
        bound_at=now,
    )


@router.get("/devices", response_model=DeviceListResponse, tags=["devices"])
def list_my_devices(
    conn: sqlite3.Connection = Depends(get_conn),
    user: sqlite3.Row = Depends(require_user),
) -> DeviceListResponse:
    """列出当前用户绑定的设备（不含任何令牌）。"""
    rows = list_devices_for_user(conn, int(user["id"]))
    items = [_device_out(conn, row) for row in rows]
    return DeviceListResponse(items=items, count=len(items))


@router.get("/me", response_model=MeResponse, tags=["system"])
def me(
    conn: sqlite3.Connection = Depends(get_conn),
    principal: tuple[str, sqlite3.Row] = Depends(require_principal),
) -> MeResponse:
    """返回当前令牌对应的主体（设备或用户）。"""
    kind, row = principal
    if kind == "device":
        return MeResponse(
            kind="device",
            id=row["device_id"],
            display_name=row["display_name"],
            created_at=row["created_at"],
            user_id=_user_id_for_device(conn, row["user_pk"]),
            bound_at=row["bound_at"],
        )
    return MeResponse(
        kind="user",
        id=row["user_id"],
        display_name=row["display_name"],
        created_at=row["created_at"],
    )


# ---------------------------------------------------------------------------
# 观测
# ---------------------------------------------------------------------------


@router.post(
    "/observations",
    response_model=ObservationOut,
    status_code=201,
    tags=["observations"],
)
def create_observation(
    payload: ObservationCreateRequest,
    response: Response,
    conn: sqlite3.Connection = Depends(get_conn),
    device: sqlite3.Row = Depends(require_device),
) -> ObservationOut:
    """设备上报一条观测（幂等）。

    - 身份：``Authorization: Bearer fdev_...``；
    - 已绑定设备须存在有效的 ``observation.upload`` 授权；
    - 同一设备重复上报相同 ``client_event_id`` 不会重复入库，返回 200 且
      ``deduplicated=true``；
    - 请求体不含图像字段，ROI 仅接受归一化坐标元数据。
    """
    device_pk = int(device["id"])
    if device["user_pk"] is not None:
        consent = latest_consent(conn, device_pk, CONSENT_SCOPE_UPLOAD)
        if consent is None or not consent["granted"]:
            raise ApiError(
                403,
                "CONSENT_REQUIRED",
                "用户未授权该设备上报观测（可在 POST /api/v1/consents 重新授权）",
            )

    meta_json: str | None = None
    if payload.meta is not None:
        meta_json = json.dumps(payload.meta, ensure_ascii=False, sort_keys=True)
        if len(meta_json.encode("utf-8")) > MAX_META_BYTES:
            raise ApiError(
                422,
                "META_TOO_LARGE",
                f"meta 序列化后不得超过 {MAX_META_BYTES} 字节",
            )

    profile_pk: int | None = None
    if device["user_pk"] is not None:
        profile = find_profile_for_observation(
            conn,
            user_pk=int(device["user_pk"]),
            category=payload.category,
            object_ref=payload.object_ref,
        )
        profile_pk = int(profile["id"]) if profile is not None else None

    row, deduplicated = insert_observation(
        conn,
        device_pk=device_pk,
        object_profile_pk=profile_pk,
        client_event_id=payload.client_event_id,
        category=payload.category,
        object_ref=payload.object_ref,
        confidence=payload.confidence,
        region=payload.region,
        bbox_json=json.dumps(payload.bbox) if payload.bbox is not None else None,
        roi_json=(
            json.dumps(payload.roi.model_dump(), ensure_ascii=False)
            if payload.roi is not None
            else None
        ),
        meta_json=meta_json,
        captured_at=to_iso(payload.captured_at),
        received_at=utc_now_iso(),
    )
    response.status_code = 200 if deduplicated else 201
    return _observation_out(row, deduplicated=deduplicated)


@router.get("/observations", response_model=ObservationListResponse, tags=["observations"])
def list_observations(
    conn: sqlite3.Connection = Depends(get_conn),
    principal: tuple[str, sqlite3.Row] = Depends(require_principal),
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None, ge=1),
) -> ObservationListResponse:
    """按时间倒序查询观测。

    - 设备令牌：只能看到本设备的观测；
    - 用户令牌：只能看到自己已绑定设备的观测。
    """
    kind, row = principal
    if kind == "device":
        rows = list_observations_for_device(conn, int(row["id"]), limit=limit, before_id=before_id)
    else:
        rows = list_observations_for_user(conn, int(row["id"]), limit=limit, before_id=before_id)
    items = [_observation_out(item) for item in rows]
    return ObservationListResponse(items=items, count=len(items))


# ---------------------------------------------------------------------------
# 物品档案
# ---------------------------------------------------------------------------


def _owned_profile_or_404(
    conn: sqlite3.Connection, profile_id: str, user_pk: int
) -> sqlite3.Row:
    """取当前用户的物品档案；不存在或属于他人时统一 404（不泄露存在性）。"""
    row = get_profile_for_user(conn, profile_id, user_pk)
    if row is None:
        raise ApiError(404, "PROFILE_NOT_FOUND", "物品档案不存在")
    return row


@router.post("/objects", response_model=ObjectOut, status_code=201, tags=["objects"])
def create_object_profile(
    payload: ObjectCreateRequest,
    conn: sqlite3.Connection = Depends(get_conn),
    user: sqlite3.Row = Depends(require_user),
) -> ObjectOut:
    """用户创建物品档案，可选绑定到自己的设备与设备侧 ``object_ref``。

    创建时会把设备上同 ``object_ref``（或同类别、且档案未指定
    ``object_ref``）且尚未关联的观测补挂到该档案。
    """
    device_pk: int | None = None
    if payload.device_id is not None:
        device = get_device(conn, payload.device_id)
        if device is None:
            raise ApiError(404, "DEVICE_NOT_FOUND", "设备不存在")
        if device["user_pk"] != user["id"]:
            raise ApiError(403, "DEVICE_NOT_BOUND", "该设备未绑定到当前用户")
        device_pk = int(device["id"])

    now = utc_now_iso()
    profile = create_profile(
        conn,
        profile_id=new_public_id("obj_"),
        user_pk=int(user["id"]),
        device_pk=device_pk,
        name=payload.name,
        category=payload.category,
        object_ref=payload.object_ref,
        notes=payload.notes,
        now=now,
    )
    if device_pk is not None:
        backfill_profile_observations(
            conn,
            profile_pk=int(profile["id"]),
            device_pk=device_pk,
            category=payload.category,
            object_ref=payload.object_ref,
        )
    return _profile_out(conn, profile)


@router.get("/objects", response_model=ObjectListResponse, tags=["objects"])
def list_object_profiles(
    conn: sqlite3.Connection = Depends(get_conn),
    user: sqlite3.Row = Depends(require_user),
) -> ObjectListResponse:
    """列出当前用户的物品档案（含观测计数与最近出现时间）。"""
    rows = list_profiles_for_user(conn, int(user["id"]))
    items = [_profile_out(conn, row) for row in rows]
    return ObjectListResponse(items=items, count=len(items))


@router.get("/objects/{profile_id}", response_model=ObjectDetail, tags=["objects"])
def get_object_profile(
    profile_id: str,
    conn: sqlite3.Connection = Depends(get_conn),
    user: sqlite3.Row = Depends(require_user),
    timeline_limit: int = Query(default=20, ge=1, le=200),
) -> ObjectDetail:
    """物品档案详情：摘要 + 最近观测时间线。"""
    profile = _owned_profile_or_404(conn, profile_id, int(user["id"]))
    summary = _profile_out(conn, profile)
    rows = profile_timeline(conn, int(profile["id"]), limit=timeline_limit, before_id=None)
    return ObjectDetail(
        **summary.model_dump(),
        timeline=[_observation_out(row) for row in rows],
    )


@router.get(
    "/objects/{profile_id}/timeline",
    response_model=ObjectTimelineResponse,
    tags=["objects"],
)
def get_object_timeline(
    profile_id: str,
    conn: sqlite3.Connection = Depends(get_conn),
    user: sqlite3.Row = Depends(require_user),
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None, ge=1),
) -> ObjectTimelineResponse:
    """物品档案时间线（按时间倒序，支持 ``before_id`` 翻页）。"""
    profile = _owned_profile_or_404(conn, profile_id, int(user["id"]))
    rows = profile_timeline(conn, int(profile["id"]), limit=limit, before_id=before_id)
    items = [_observation_out(row) for row in rows]
    return ObjectTimelineResponse(profile_id=profile["profile_id"], items=items, count=len(items))


@router.delete(
    "/objects/{profile_id}", response_model=ObjectDeleteResponse, tags=["objects"]
)
def delete_object_profile(
    profile_id: str,
    conn: sqlite3.Connection = Depends(get_conn),
    user: sqlite3.Row = Depends(require_user),
) -> ObjectDeleteResponse:
    """删除物品档案（硬删除）。

    语义：档案行删除；已关联到该档案的观测经外键 ``ON DELETE CASCADE``
    一并删除；未关联任何档案的设备观测保留。删除后查询返回 404。
    """
    profile = _owned_profile_or_404(conn, profile_id, int(user["id"]))
    deleted_observations = delete_profile(conn, int(profile["id"]))
    return ObjectDeleteResponse(
        deleted=True,
        profile_id=profile_id,
        deleted_observations=deleted_observations,
    )


# ---------------------------------------------------------------------------
# 授权（consent）
# ---------------------------------------------------------------------------
# 用户日志（仅文本，按用户隔离）


@router.post("/logs", response_model=UserLogOut, status_code=201, tags=["logs"])
def create_log(
    payload: UserLogCreateRequest,
    response: Response,
    conn: sqlite3.Connection = Depends(get_conn),
    user: sqlite3.Row = Depends(require_user),
) -> UserLogOut:
    """用户创建一条日志；``client_log_id`` 幂等，重复提交返回 200。"""
    user_pk = int(user["id"])
    existing = get_user_log_by_client_id(
        conn, user_pk=user_pk, client_log_id=payload.client_log_id
    )
    if existing is not None:
        response.status_code = 200
        return _user_log_out(existing)
    row = create_user_log(
        conn,
        user_pk=user_pk,
        client_log_id=payload.client_log_id,
        object_ref=payload.object_ref,
        title=payload.title,
        body=payload.body,
        created_at=to_iso(payload.created_at),
        received_at=utc_now_iso(),
    )
    return _user_log_out(row)


@router.get("/logs", response_model=UserLogListResponse, tags=["logs"])
def list_logs(
    conn: sqlite3.Connection = Depends(get_conn),
    user: sqlite3.Row = Depends(require_user),
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None, ge=1),
) -> UserLogListResponse:
    rows = list_user_logs(
        conn, user_pk=int(user["id"]), limit=limit, before_id=before_id
    )
    items = [_user_log_out(r) for r in rows]
    return UserLogListResponse(items=items, count=len(items))


@router.delete("/logs/{log_id}", response_model=UserLogDeleteResponse, tags=["logs"])
def delete_log(
    log_id: int,
    conn: sqlite3.Connection = Depends(get_conn),
    user: sqlite3.Row = Depends(require_user),
) -> UserLogDeleteResponse:
    deleted = soft_delete_user_log(conn, user_pk=int(user["id"]), log_id=log_id)
    if not deleted:
        raise ApiError(404, "LOG_NOT_FOUND", "日志不存在或已删除")
    return UserLogDeleteResponse(deleted=True, log_id=log_id)


# ---------------------------------------------------------------------------


@router.get("/consents", response_model=ConsentListResponse, tags=["consents"])
def list_consents(
    conn: sqlite3.Connection = Depends(get_conn),
    user: sqlite3.Row = Depends(require_user),
) -> ConsentListResponse:
    """列出当前用户设备上的授权记录（按时间倒序，最新一条生效）。"""
    rows = list_consents_for_user(conn, int(user["id"]))
    items = [
        ConsentOut(
            consent_id=int(row["id"]),
            device_id=row["device_id"],
            scope=row["scope"],
            granted=bool(row["granted"]),
            policy_version=row["policy_version"],
            recorded_at=row["recorded_at"],
            note=row["note"],
        )
        for row in rows
    ]
    return ConsentListResponse(items=items, count=len(items))


@router.post("/consents", response_model=ConsentOut, tags=["consents"])
def set_consent(
    payload: ConsentSetRequest,
    conn: sqlite3.Connection = Depends(get_conn),
    settings: CloudSettings = Depends(get_settings),
    user: sqlite3.Row = Depends(require_user),
) -> ConsentOut:
    """授予或撤销某项授权（追加一条记录，最新一条生效）。

    设备未绑定到当前用户时返回 403；撤销 ``observation.upload`` 后该设备
    的下一次上报会被拒绝（403 ``CONSENT_REQUIRED``）。
    """
    device = get_device(conn, payload.device_id)
    if device is None:
        raise ApiError(404, "DEVICE_NOT_FOUND", "设备不存在")
    if device["user_pk"] != user["id"]:
        raise ApiError(403, "DEVICE_NOT_BOUND", "该设备未绑定到当前用户")
    row = record_consent(
        conn,
        user_pk=int(user["id"]),
        device_pk=int(device["id"]),
        scope=payload.scope,
        granted=payload.granted,
        policy_version=settings.consent_policy_version,
        now=utc_now_iso(),
        note=payload.note,
    )
    return ConsentOut(
        consent_id=int(row["id"]),
        device_id=device["device_id"],
        scope=row["scope"],
        granted=bool(row["granted"]),
        policy_version=row["policy_version"],
        recorded_at=row["recorded_at"],
        note=row["note"],
    )


# ---------------------------------------------------------------------------
# 应用工厂
# ---------------------------------------------------------------------------


def create_app(settings: CloudSettings | None = None) -> FastAPI:
    """创建 FastAPI 应用（初始化数据库、注册路由与错误处理器）。

    Args:
        settings: 运行配置；``None`` 时从环境变量读取。
    """
    resolved = settings or CloudSettings.from_env()
    init_db(resolved.db_path)
    app = FastAPI(
        title="Findy Cloud (MVP)",
        description=(
            "Findy 最小云端服务骨架：设备注册与认证、物品档案、观测上报、"
            "时间线查询、授权记录与级联删除。"
        ),
        version=__version__,
        docs_url="/api/v1/docs",
        redoc_url=None,
        openapi_url="/api/v1/openapi.json",
    )
    app.state.settings = resolved
    install_error_handlers(app)
    app.include_router(router)
    return app


__all__ = ["create_app", "router", "SERVICE_NAME"]
