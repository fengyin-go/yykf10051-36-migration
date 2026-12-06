"""车辙单位迁移接口：迁移、回执找回、模式切换（上线/回滚）、新读数登记、凭据立项确认。

所有路径都在 ``/api/rut-migration`` 下，并在主应用中先于通用资源路由注册，
避免被 ``/api/{module}/{entry_id}`` 的整数路径参数抢先匹配。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query

from app.services.rut_migration import MigrationError, migration_service

router = APIRouter(prefix="/api/rut-migration", tags=["车辙单位迁移"])


def _raise_migration_error(exc: MigrationError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={"ok": False, "code": exc.code, "message": exc.message, "details": exc.details},
    ) from exc


def _body_dict(payload: Any) -> dict[str, Any]:
    if payload is None:
        return {}
    if isinstance(payload, dict):
        # 兼容 {"values": {...}} 与扁平 JSON 两种请求体。
        values = payload.get("values")
        if isinstance(values, dict) and not any(k in payload for k in ("references", "original_no")):
            merged = dict(values)
            for key in ("actor",):
                if key in payload:
                    merged[key] = payload[key]
            return merged
        return payload
    return {}


@router.get("/state")
def get_state() -> dict[str, Any]:
    """当前存储模式（legacy/mixed/new）、规则版本与台账计数。"""
    return {"ok": True, "state": migration_service.get_state()}


@router.get("/scenario")
def scenario_overview() -> dict[str, Any]:
    """题目场景基准数据与核对映射（1.5 cm == 15 mm；裸 15 未核定；22 mm 新记录）。"""
    return {"ok": True, "scenario": migration_service.scenario_overview()}


@router.post("/switch")
def switch_mode(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """切换存储入口：new=新存储上线；legacy=恢复旧入口（回滚）；mixed=混用。"""
    try:
        return migration_service.switch_mode(
            str(payload.get("mode") or "").strip(),
            actor=payload.get("actor"),
            reason=payload.get("reason"),
        )
    except MigrationError as exc:
        _raise_migration_error(exc)


@router.post("/migrate-one")
def migrate_one(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """按原编号（车辙编号或旧整数 id）迁移单笔旧车辙记录；重复调用复用回执。"""
    try:
        return migration_service.migrate_source(
            original_no=payload.get("original_no") or payload.get("source_no"),
            source_id=payload.get("source_id"),
            actor=payload.get("actor") or "migration",
        )
    except MigrationError as exc:
        _raise_migration_error(exc)


@router.post("/migrate")
def migrate_batch(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """批量 / 续跑迁移。``stop_after`` 可模拟中断点；再次调用跳过已迁移记录。"""
    try:
        return migration_service.migrate_all(
            original_nos=payload.get("original_nos") or None,
            stop_after=payload.get("stop_after"),
            run_id=payload.get("run_id"),
            actor=payload.get("actor") or "migration",
        )
    except MigrationError as exc:
        _raise_migration_error(exc)


@router.get("/receipts")
def list_receipts(
    original_no: str | None = Query(default=None),
    kind: str | None = Query(default=None),
) -> dict[str, Any]:
    """回执清单，可按原编号 / 类型过滤。"""
    return {"ok": True, **migration_service.list_receipts(original_no=original_no, kind=kind)}


@router.get("/receipts/lookup")
def lookup_receipt(original_no: str = Query(..., description="原编号：车辙编号 / 旧记录 id / 回执编号")) -> dict[str, Any]:
    """按原编号找回该次迁移 / 确认的成功回执。"""
    receipt = migration_service.lookup_receipt(original_no)
    if receipt is None:
        raise HTTPException(status_code=404,
                            detail={"ok": False, "code": "RECEIPT_NOT_FOUND",
                                    "message": f"未找到原编号 {original_no} 对应的迁移回执"})
    return {"ok": True, "receipt": receipt}


@router.get("/receipts/{receipt_no}")
def get_receipt(receipt_no: str) -> dict[str, Any]:
    receipt = migration_service.get_receipt(receipt_no)
    if receipt is None:
        raise HTTPException(status_code=404,
                            detail={"ok": False, "code": "RECEIPT_NOT_FOUND",
                                    "message": f"回执不存在：{receipt_no}"})
    return {"ok": True, "receipt": receipt}


@router.get("/records")
def list_records() -> dict[str, Any]:
    """新存储中的车辙记录（原文 + 毫米值 + 核定状态 + 凭据编号）。"""
    return {"ok": True, **migration_service.list_records()}


@router.get("/records/{record_no}")
def get_record(record_no: str) -> dict[str, Any]:
    record = migration_service.get_record(record_no)
    if record is None:
        raise HTTPException(status_code=404,
                            detail={"ok": False, "code": "RECORD_NOT_FOUND",
                                    "message": f"新存储中没有车辙记录：{record_no}"})
    return {"ok": True, "record": record}


@router.get("/credentials/{credential_id}")
def get_credential(credential_id: str) -> dict[str, Any]:
    """读取车辙单位换算凭据并实时复验完整性。"""
    credential = migration_service.get_credential(credential_id)
    if credential is None:
        raise HTTPException(status_code=404,
                            detail={"ok": False, "code": "CREDENTIAL_NOT_FOUND",
                                    "message": f"换算凭据不存在：{credential_id}"})
    return {"ok": True, "credential": credential}


@router.post("/readings")
def register_reading(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """新入口确认一条车辙读数（如切换时新确认的 22 mm），即时换算并签发凭据 + 回执。"""
    body = _body_dict(payload)
    try:
        return migration_service.register_reading(body, actor=body.get("actor"))
    except MigrationError as exc:
        _raise_migration_error(exc)


@router.post("/repair-plans")
def create_repair_plan(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """凭换算凭据创建养护方案并落入 ``repair`` 待审清单。

    请求体示例::

        {"方案编号": "REPA-NEW-22",
         "references": [{"original_no": "RUT-SC-NEW-22", "field": "车辙深度"}],
         "负责人": "工程师"}

    引用无单位 / 凭据无效的读数时返回 422，方案不会落库。
    """
    try:
        return migration_service.create_repair_plan(payload)
    except MigrationError as exc:
        _raise_migration_error(exc)


@router.post("/repair-plans/{repair_id}/confirm")
def confirm_repair_plan(repair_id: int, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """工程师按车辙单位换算凭据确认修补条件（复验凭据后流转为已确认）。"""
    result = migration_service.confirm_repair_plan(repair_id, actor=payload.get("actor"))
    if not result["ok"]:
        raise HTTPException(status_code=409,
                            detail={"ok": False, "code": "CONFIRM_BLOCKED",
                                    "message": result["message"], "entry": result["entry"]})
    return result


@router.get("/review-list")
def review_list() -> dict[str, Any]:
    """养护方案待审清单（迁移凭据视角）+ 已换算 / 未核定读数汇总。"""
    return {"ok": True, **migration_service.review_list()}


@router.get("/events")
def events(limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
    """迁移切换 / 回执 / 确认审计事件。"""
    return {"ok": True, "items": migration_service.events(limit)}
