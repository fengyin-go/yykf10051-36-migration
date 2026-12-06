"""车辙读数单位迁移服务：旧库原文 -> 新存储毫米值 + 换算凭据 + 迁移回执。

设计要点（对应迁移验收要求）：

1. **旧入口不动**：旧车辙 / 养护方案仍保存在通用 ``modules`` 表的 ``rut`` / ``repair``
   JSON 行里，字段始终是录入原文（如 ``1.5 cm``、``15``）。迁移只**读取**旧数据，
   绝不改写旧字段，因此旧版部署直接回滚仍可读写。
2. **新存储独立**：迁移产物落在同一 SQLite 库的新增表
   （``rut_new_records`` / ``rut_credentials`` / ``rut_migration_receipts`` /
   ``rut_repair_links`` / ``rut_migration_state`` / ``rut_migration_runs`` /
   ``rut_migration_events``），新格式可独立上线。
3. **幂等 + 回执可按原编号找回**：每条旧记录以 ``legacy-rut:<整数id>`` 为幂等键，
   新登记记录以 ``new-rut:<车辙编号>`` 为幂等键；重复迁移 / 中断重跑只复用原回执，
   不产生第二条迁移。回执同时索引 ``source_no``（车辙编号，即“原编号”）。
4. **无单位不决策**：仅写 ``15`` 的读数在新存储中为 ``unverified``、毫米值为空、
   原文留存；养护方案引用它时被拒绝（422），不能被默认成 15 mm。
5. **历史方案留痕**：场景内置两笔切换前已确认的历史养护方案，快照“引用车辙编号 +
   采用原写法”；回滚到旧入口后这些字段随旧 ``repair`` 行原样可查。
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from app.services.rut_units import (
    FIELD_KEYS,
    RULE_CODE,
    RULE_NAME,
    assess_repair_condition,
    build_credential,
    parse_reading,
    verify_credential,
)
from app.store import Store, store

# ---------------------------------------------------------------------------
# 场景常量：同一路段 SG-RUT-01 的三个不同来源读数 + 两笔历史养护方案
# ---------------------------------------------------------------------------

SCENARIO_SEGMENT_NO = "SG-RUT-01"
SCENARIO_CM_NO = "RUT-SC-CM-01"   # 1.5 cm
SCENARIO_MM_NO = "RUT-SC-MM-01"   # 15 mm
SCENARIO_NA_NO = "RUT-SC-NA-01"   # 仅 15（无单位）
SCENARIO_NEW_22_NO = "RUT-SC-NEW-22"  # 切换时另一位检测员新确认 22 mm

SCENARIO_RUT_ROWS: list[dict[str, Any]] = [
    {
        "车辙编号": SCENARIO_CM_NO,
        "车辙深度": "1.5 cm",
        "车辙宽度": "12 cm",
        "测量日期": "2026-11-21",
        "负责人": "林屿（车载激光检测车）",
        "数据来源": "车载激光检测车",
        "路段编号": SCENARIO_SEGMENT_NO,
        "桩号范围": "K12+200~K12+400",
        "附注": "同一路段不同来源读数：明确 cm 的深度与宽度",
        "status": "已确认",
        "pending": False,
        "abnormal": False,
    },
    {
        "车辙编号": SCENARIO_MM_NO,
        "车辙深度": "15 mm",
        "车辙宽度": "120 mm",
        "测量日期": "2026-11-22",
        "负责人": "周敏（人工量测）",
        "数据来源": "人工量尺复核",
        "路段编号": SCENARIO_SEGMENT_NO,
        "桩号范围": "K12+200~K12+400",
        "附注": "同一路段不同来源读数：明确 mm 的深度与宽度",
        "status": "已确认",
        "pending": False,
        "abnormal": False,
    },
    {
        "车辙编号": SCENARIO_NA_NO,
        "车辙深度": "15",
        "车辙宽度": "120 mm",
        "测量日期": "2026-11-18",
        "负责人": "赵衡（旧台账转录）",
        "数据来源": "旧数据库无单位台账",
        "路段编号": SCENARIO_SEGMENT_NO,
        "桩号范围": "K12+200~K12+400",
        "附注": "同一路段不同来源读数：深度仅写 15，无明确单位，需保留原文待核定",
        "status": "待确认",
        "pending": True,
        "abnormal": False,
    },
]

SCENARIO_REPAIR_ROWS: list[dict[str, Any]] = [
    {
        "方案编号": "REPA-HIST-15",
        "病害类型": "车辙病害（SG-RUT-01，引用无单位原始读数 15）",
        "处置措施": "按历史台账原记录立项：车辙铣刨 4cm + AC-13 回铺",
        "预估造价": "86000",
        "负责人": "陈工（续办工程师）",
        "附注": "切换前已确认的历史养护方案，引用仅写「15」的旧读数",
        "status": "已确认",
        "pending": False,
        "abnormal": False,
        "路段编号": SCENARIO_SEGMENT_NO,
        "引用车辙编号": SCENARIO_NA_NO,
        "引用字段": "车辙深度",
        "采用原写法": "15",
        "采用读数状态": "无单位·未核定（旧版按录入原文采用，未做单位换算）",
        "历史方案版本": "legacy-v1",
    },
    {
        "方案编号": "REPA-HIST-CM",
        "病害类型": "车辙病害（SG-RUT-01，引用 cm 来源读数 1.5 cm）",
        "处置措施": "按历史方案原文采用 1.5 cm 深度，铣刨罩面",
        "预估造价": "72000",
        "负责人": "陈工（续办工程师）",
        "附注": "切换时已确认的历史方案，引用 1.5 cm 这笔；续办人可从此字段查到实际采用原写法",
        "status": "已确认",
        "pending": False,
        "abnormal": False,
        "路段编号": SCENARIO_SEGMENT_NO,
        "引用车辙编号": SCENARIO_CM_NO,
        "引用字段": "车辙深度",
        "采用原写法": "1.5 cm",
        "采用读数状态": "明确单位（旧版原文留档，新迁移规则折算为 15 mm）",
        "历史方案版本": "legacy-v1",
    },
]

MODES = ("legacy", "mixed", "new")
MODE_LABELS = {
    "legacy": "旧入口（旧版部署 / 回滚位，/api/rut 原文读写）",
    "mixed": "混用期（旧入口继续登记，迁移增量追平新存储）",
    "new": "新存储（/api/rut-migration 为主入口，毫米值 + 凭据决策）",
}


class MigrationError(Exception):
    """业务校验失败；router 翻译为 HTTP 错误。"""

    def __init__(self, message: str, *, code: str = "migration_error",
                 status_code: int = 400, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.details = details or {}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


class MigrationLedger:
    """迁移台账的 SQLite 持久化层（与业务库同文件、新增独立表）。"""

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS rut_migration_state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        mode TEXT NOT NULL,
        rule_code TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        actor TEXT,
        reason TEXT,
        detail TEXT
    );
    CREATE TABLE IF NOT EXISTS rut_migration_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        kind TEXT NOT NULL,
        detail TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS rut_credentials (
        credential_id TEXT PRIMARY KEY,
        record_no TEXT NOT NULL,
        field TEXT NOT NULL,
        raw_text TEXT NOT NULL,
        mm_value TEXT,
        credential_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS rut_new_records (
        record_no TEXT PRIMARY KEY,
        source_id INTEGER,
        origin TEXT NOT NULL,
        segment_no TEXT,
        depth_raw TEXT, depth_mm TEXT, depth_status TEXT, depth_credential_id TEXT,
        width_raw TEXT, width_mm TEXT, width_status TEXT, width_credential_id TEXT,
        measured_at TEXT, inspector TEXT, remark TEXT,
        mode_at_create TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        payload TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS rut_migration_receipts (
        receipt_no TEXT PRIMARY KEY,
        idempotency_key TEXT UNIQUE,
        kind TEXT NOT NULL,
        source_module TEXT,
        source_id INTEGER,
        source_no TEXT,
        segment_no TEXT,
        record_status TEXT,
        status TEXT NOT NULL,
        message TEXT,
        receipt_json TEXT NOT NULL,
        run_id TEXT,
        actor TEXT,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_rut_receipts_source_no ON rut_migration_receipts(source_no);
    CREATE INDEX IF NOT EXISTS idx_rut_receipts_source_id ON rut_migration_receipts(source_id);
    CREATE TABLE IF NOT EXISTS rut_repair_links (
        link_id TEXT PRIMARY KEY,
        repair_id INTEGER NOT NULL,
        repair_no TEXT,
        record_no TEXT NOT NULL,
        source_no TEXT NOT NULL,
        field TEXT NOT NULL,
        raw_text TEXT NOT NULL,
        mm_value TEXT,
        credential_id TEXT,
        credential_json TEXT,
        condition_json TEXT,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_rut_links_repair ON rut_repair_links(repair_id);
    CREATE TABLE IF NOT EXISTS rut_migration_runs (
        run_id TEXT PRIMARY KEY,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        status TEXT NOT NULL,
        trigger TEXT,
        scanned INTEGER DEFAULT 0,
        migrated INTEGER DEFAULT 0,
        skipped INTEGER DEFAULT 0,
        failed INTEGER DEFAULT 0,
        stop_after INTEGER,
        checkpoint TEXT,
        summary_json TEXT
    );
    """

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.executescript(self.SCHEMA)

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    # ---- state / events -------------------------------------------------

    def get_state_row(self) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT mode, rule_code, updated_at, actor, reason, detail "
                "FROM rut_migration_state WHERE id=1"
            ).fetchone()
        if not row:
            return None
        return {
            "mode": row[0], "rule_code": row[1], "updated_at": row[2],
            "actor": row[3], "reason": row[4], "detail": _loads(row[5], {}),
        }

    def put_state(self, state: dict[str, Any]) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO rut_migration_state(id, mode, rule_code, updated_at, actor, reason, detail) "
                "VALUES (1, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET mode=excluded.mode, rule_code=excluded.rule_code, "
                "updated_at=excluded.updated_at, actor=excluded.actor, reason=excluded.reason, "
                "detail=excluded.detail",
                (state["mode"], state["rule_code"], state["updated_at"], state.get("actor"),
                 state.get("reason"), _dumps(state.get("detail") or {})),
            )

    def add_event(self, kind: str, detail: dict[str, Any]) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO rut_migration_events(at, kind, detail) VALUES (?, ?, ?)",
                (_now(), kind, _dumps(detail)),
            )

    def list_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT at, kind, detail FROM rut_migration_events ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [{"at": r[0], "kind": r[1], "detail": _loads(r[2], {})} for r in rows]

    # ---- credentials ----------------------------------------------------

    def upsert_credential(self, credential: dict[str, Any], record_no: str, field: str,
                          raw_text: str, mm_value: str | None) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO rut_credentials(credential_id, record_no, field, raw_text, mm_value, "
                "credential_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(credential_id) DO UPDATE SET record_no=excluded.record_no, "
                "field=excluded.field, raw_text=excluded.raw_text, mm_value=excluded.mm_value, "
                "credential_json=excluded.credential_json",
                (credential["credential_id"], record_no, field, raw_text, mm_value,
                 _dumps(credential), credential.get("issued_at") or _now()),
            )

    def get_credential_row(self, credential_id: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT credential_id, record_no, field, raw_text, mm_value, credential_json "
                "FROM rut_credentials WHERE credential_id=?",
                (credential_id,),
            ).fetchone()
        if not row:
            return None
        return {
            "credential_id": row[0], "record_no": row[1], "field": row[2],
            "raw_text": row[3], "mm_value": row[4], "credential": _loads(row[5], {}),
        }

    # ---- new records ----------------------------------------------------

    def upsert_record(self, record: dict[str, Any]) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO rut_new_records(record_no, source_id, origin, segment_no, "
                "depth_raw, depth_mm, depth_status, depth_credential_id, "
                "width_raw, width_mm, width_status, width_credential_id, "
                "measured_at, inspector, remark, mode_at_create, created_at, updated_at, payload) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(record_no) DO UPDATE SET source_id=excluded.source_id, "
                "origin=excluded.origin, segment_no=excluded.segment_no, "
                "depth_raw=excluded.depth_raw, depth_mm=excluded.depth_mm, "
                "depth_status=excluded.depth_status, depth_credential_id=excluded.depth_credential_id, "
                "width_raw=excluded.width_raw, width_mm=excluded.width_mm, "
                "width_status=excluded.width_status, width_credential_id=excluded.width_credential_id, "
                "measured_at=excluded.measured_at, inspector=excluded.inspector, remark=excluded.remark, "
                "mode_at_create=excluded.mode_at_create, updated_at=excluded.updated_at, "
                "payload=excluded.payload",
                (
                    record["record_no"], record.get("source_id"), record["origin"],
                    record.get("segment_no"),
                    record.get("depth_raw"), record.get("depth_mm"), record.get("depth_status"),
                    record.get("depth_credential_id"),
                    record.get("width_raw"), record.get("width_mm"), record.get("width_status"),
                    record.get("width_credential_id"),
                    record.get("measured_at"), record.get("inspector"), record.get("remark"),
                    record.get("mode_at_create"), record["created_at"], record["updated_at"],
                    _dumps(record),
                ),
            )

    def get_record_row(self, record_no: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT payload FROM rut_new_records WHERE record_no=?", (record_no,)
            ).fetchone()
        return _loads(row[0]) if row else None

    def list_record_rows(self) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT payload FROM rut_new_records ORDER BY rowid"
            ).fetchall()
        return [_loads(r[0], {}) for r in rows]

    # ---- receipts -------------------------------------------------------

    def insert_receipt(self, receipt: dict[str, Any]) -> bool:
        """插入回执；幂等键冲突时返回 False（调用方改取原回执）。"""
        with closing(self.connect()) as db, db:
            cur = db.execute(
                "INSERT OR IGNORE INTO rut_migration_receipts(receipt_no, idempotency_key, kind, "
                "source_module, source_id, source_no, segment_no, record_status, status, message, "
                "receipt_json, run_id, actor, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    receipt["receipt_no"], receipt["idempotency_key"], receipt["kind"],
                    receipt.get("source_module"), receipt.get("source_id"), receipt.get("source_no"),
                    receipt.get("segment_no"), receipt.get("record_status"), receipt["status"],
                    receipt.get("message"), _dumps(receipt), receipt.get("run_id"),
                    receipt.get("actor"), receipt["created_at"],
                ),
            )
            return cur.rowcount > 0

    def get_receipt_by_idem(self, idempotency_key: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT receipt_json FROM rut_migration_receipts WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
        return _loads(row[0]) if row else None

    def get_receipt(self, receipt_no: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT receipt_json FROM rut_migration_receipts WHERE receipt_no=?",
                (receipt_no,),
            ).fetchone()
        return _loads(row[0]) if row else None

    def find_receipt_by_original(self, original_no: str) -> dict[str, Any] | None:
        """按原编号找回：回执编号 / 车辙编号 / 旧整数 id 均可。"""
        key = str(original_no).strip()
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT receipt_json FROM rut_migration_receipts "
                "WHERE receipt_no=? OR source_no=? OR CAST(source_id AS TEXT)=? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (key, key, key),
            ).fetchone()
        return _loads(row[0]) if row else None

    def list_receipts(self, original_no: str | None = None,
                      kind: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT receipt_json FROM rut_migration_receipts WHERE 1=1"
        params: list[Any] = []
        if original_no:
            key = str(original_no).strip()
            sql += " AND (receipt_no=? OR source_no=? OR CAST(source_id AS TEXT)=?)"
            params.extend([key, key, key])
        if kind:
            sql += " AND kind=?"
            params.append(kind)
        sql += " ORDER BY rowid"
        with closing(self.connect()) as db:
            rows = db.execute(sql, params).fetchall()
        return [_loads(r[0], {}) for r in rows]

    # ---- repair links ---------------------------------------------------

    def insert_link(self, link: dict[str, Any]) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO rut_repair_links(link_id, repair_id, repair_no, record_no, "
                "source_no, field, raw_text, mm_value, credential_id, credential_json, "
                "condition_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    link["link_id"], link["repair_id"], link.get("repair_no"), link["record_no"],
                    link["source_no"], link["field"], link["raw_text"], link.get("mm_value"),
                    link.get("credential_id"), _dumps(link.get("credential") or {}),
                    _dumps(link.get("condition") or {}), link["created_at"],
                ),
            )

    def list_links(self, repair_id: int | None = None) -> list[dict[str, Any]]:
        sql = ("SELECT link_id, repair_id, repair_no, record_no, source_no, field, raw_text, "
               "mm_value, credential_id, credential_json, condition_json, created_at "
               "FROM rut_repair_links")
        params: list[Any] = []
        if repair_id is not None:
            sql += " WHERE repair_id=?"
            params.append(repair_id)
        sql += " ORDER BY rowid"
        with closing(self.connect()) as db:
            rows = db.execute(sql, params).fetchall()
        cols = ["link_id", "repair_id", "repair_no", "record_no", "source_no", "field",
                "raw_text", "mm_value", "credential_id", "credential_json",
                "condition_json", "created_at"]
        result = []
        for r in rows:
            item = dict(zip(cols, r))
            item["credential"] = _loads(item.pop("credential_json"), {})
            item["condition"] = _loads(item.pop("condition_json"), {})
            result.append(item)
        return result

    # ---- migration runs -------------------------------------------------

    def create_run(self, run_id: str, trigger: str, stop_after: int | None) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO rut_migration_runs(run_id, started_at, status, trigger, stop_after) "
                "VALUES (?, ?, 'running', ?, ?)",
                (run_id, _now(), trigger, stop_after),
            )

    def finish_run(self, run_id: str, status: str, counts: dict[str, int],
                    checkpoint: str | None, summary: dict[str, Any]) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "UPDATE rut_migration_runs SET finished_at=?, status=?, scanned=?, migrated=?, "
                "skipped=?, failed=?, checkpoint=?, summary_json=? WHERE run_id=?",
                (_now(), status, counts.get("scanned", 0), counts.get("migrated", 0),
                 counts.get("skipped", 0), counts.get("failed", 0), checkpoint,
                 _dumps(summary), run_id),
            )


class RutMigrationService:
    """车辙单位迁移编排：旧库读取、新存储写入、回执、切换、凭据立项与确认。"""

    def __init__(self, legacy_store: Store | None = None, db_path: Path | str | None = None,
                 *, bootstrap: bool = True):
        self.legacy = legacy_store or store
        self.db_path = Path(db_path) if db_path else Path(self.legacy.path)
        self.ledger = MigrationLedger(self.db_path)
        if bootstrap and os.environ.get("RUT_SCENARIO_BOOTSTRAP", "1") != "0":
            self.bootstrap_scenario()
        if self.ledger.get_state_row() is None:
            self._persist_mode("legacy", actor="system",
                               reason="初始状态：旧入口为准，迁移台账已就绪")

    # ------------------------------------------------------------------
    # 场景数据初始化（幂等）
    # ------------------------------------------------------------------

    def bootstrap_scenario(self) -> dict[str, Any]:
        """把题目场景所需的旧库数据写入旧 ``rut`` / ``repair`` 模块（幂等）。

        仅当对应业务编号不存在时追加；已有数据（含验收脚本自行登记的数据）不受影响。
        """
        added_rut: list[str] = []
        added_repair: list[str] = []
        with self.legacy.edit("rut"):
            rows = self.legacy.rows("rut")
            existing = {str(r.get("车辙编号")) for r in rows}
            next_id = max((int(r.get("id", 0)) for r in rows), default=0)
            for spec in SCENARIO_RUT_ROWS:
                if spec["车辙编号"] in existing:
                    continue
                next_id += 1
                entry = {"id": next_id}
                entry.update(spec)
                rows.append(entry)
                existing.add(spec["车辙编号"])
                added_rut.append(spec["车辙编号"])
        with self.legacy.edit("repair"):
            rows = self.legacy.rows("repair")
            existing = {str(r.get("方案编号")) for r in rows}
            next_id = max((int(r.get("id", 0)) for r in rows), default=0)
            for spec in SCENARIO_REPAIR_ROWS:
                if spec["方案编号"] in existing:
                    continue
                next_id += 1
                entry = {"id": next_id}
                entry.update(spec)
                rows.append(entry)
                existing.add(spec["方案编号"])
                added_repair.append(spec["方案编号"])
        if added_rut or added_repair:
            self.ledger.add_event("scenario_bootstrap", {
                "added_rut": added_rut, "added_repair": added_repair,
                "segment": SCENARIO_SEGMENT_NO,
            })
        return {"added_rut": added_rut, "added_repair": added_repair}

    # ------------------------------------------------------------------
    # 模式切换（上线 / 回滚）
    # ------------------------------------------------------------------

    def _persist_mode(self, mode: str, *, actor: str | None, reason: str | None) -> dict[str, Any]:
        state = {
            "mode": mode,
            "mode_label": MODE_LABELS[mode],
            "rule_code": RULE_CODE,
            "rule_name": RULE_NAME,
            "updated_at": _now(),
            "actor": actor or "operator",
            "reason": reason or "",
            "detail": {
                "legacy_entry": "GET/POST /api/rut（通用资源路由，旧格式原文）",
                "new_entry": "/api/rut-migration/records 与 /readings",
                "repair_review": "GET /api/repair（status=待确认）与 /api/rut-migration/review-list",
            },
        }
        self.ledger.put_state(state)
        return state

    def get_state(self) -> dict[str, Any]:
        row = self.ledger.get_state_row() or self._persist_mode("legacy", actor="system", reason="")
        counts = self.counts()
        return {**row, "mode_label": MODE_LABELS.get(row["mode"], row["mode"]), "counts": counts}

    def switch_mode(self, mode: str, *, actor: str | None = None, reason: str | None = None) -> dict[str, Any]:
        if mode not in MODES:
            raise MigrationError(f"未知存储模式：{mode}，可选 {', '.join(MODES)}",
                                code="INVALID_MODE", status_code=422)
        previous = (self.ledger.get_state_row() or {}).get("mode", "legacy")
        state = self._persist_mode(mode, actor=actor, reason=reason)
        self.ledger.add_event("switch_mode", {"from": previous, "to": mode,
                                               "actor": actor or "operator", "reason": reason or ""})
        return {"ok": True, "previous_mode": previous, "state": state,
                "message": f"存储入口已切换为「{MODE_LABELS[mode]}」"}

    def counts(self) -> dict[str, int]:
        records = self.ledger.list_record_rows()
        receipts = self.ledger.list_receipts()
        links = self.ledger.list_links()
        return {
            "new_records": len(records),
            "converted_depth": sum(1 for r in records if r.get("depth_status") == "converted"),
            "unverified_depth": sum(1 for r in records if r.get("depth_status") == "unverified"),
            "receipts": len(receipts),
            "repair_links": len(links),
        }

    # ------------------------------------------------------------------
    # 旧记录定位与字段状态
    # ------------------------------------------------------------------

    def _find_legacy_rut(self, original_no: str | int | None,
                         source_id: int | None) -> dict[str, Any] | None:
        rows = self.legacy.rows("rut")
        if source_id is not None:
            for row in rows:
                if int(row.get("id", -1)) == int(source_id):
                    return row
        if original_no is not None and str(original_no).strip():
            key = str(original_no).strip()
            for row in rows:
                if str(row.get("车辙编号") or "") == key:
                    return row
            if key.isdigit():
                for row in rows:
                    if int(row.get("id", -1)) == int(key):
                        return row
        return None

    @staticmethod
    def _field_state(field_cn: str, parsed) -> dict[str, Any]:
        cred = build_credential(field_cn, parsed) if parsed.status == "converted" else None
        return {
            "field": field_cn,
            "field_key": FIELD_KEYS[field_cn],
            "raw_text": parsed.raw,
            "status": parsed.status,
            "value": parsed.value_text,
            "unit": parsed.unit,
            "unit_label": parsed.unit_label,
            "factor_to_mm": parsed.factor_to_mm,
            "mm_value": parsed.mm_value,
            "reason": parsed.reason,
            "credential_id": cred["credential_id"] if cred else None,
            "credential": cred,
        }

    @staticmethod
    def _aggregate_status(states: list[dict[str, Any]]) -> str:
        statuses = {s["status"] for s in states}
        if statuses == {"converted"}:
            return "converted"
        if "converted" in statuses:
            return "partial_converted"
        if statuses == {"unverified"} or (statuses & {"unverified"} and not (statuses & {"invalid"})):
            return "unverified"
        if statuses & {"unverified"}:
            return "partial_unverified"
        return "invalid"

    # ------------------------------------------------------------------
    # 迁移：单条 / 批量（幂等、可续跑）
    # ------------------------------------------------------------------

    def migrate_source(self, *, original_no: str | int | None = None,
                       source_id: int | None = None,
                       actor: str = "migration", run_id: str | None = None) -> dict[str, Any]:
        row = self._find_legacy_rut(original_no, source_id)
        if row is None:
            raise MigrationError(
                f"未找到旧车辙记录：original_no={original_no!r} source_id={source_id!r}",
                code="SOURCE_NOT_FOUND", status_code=404,
            )
        sid = int(row["id"])
        sno = str(row.get("车辙编号") or f"RUT-LEG-{sid}")
        idem_key = f"legacy-rut:{sid}"

        existing = self.ledger.get_receipt_by_idem(idem_key)
        if existing is not None:
            record = self.ledger.get_record_row(sno)
            return {
                "ok": True, "duplicate": True, "already_migrated": True,
                "receipt": existing, "record": record,
                "message": f"旧记录 {sno} 已迁移，回执 {existing.get('receipt_no')} 按原编号复用，未重复迁移",
            }

        depth_state = self._field_state("车辙深度", parse_reading(row.get("车辙深度")))
        width_state = self._field_state("车辙宽度", parse_reading(row.get("车辙宽度")))
        states = [depth_state, width_state]
        aggregate = self._aggregate_status(states)
        created_at = _now()
        credentials = [s["credential"] for s in states if s["credential"]]

        record = {
            "record_no": sno,
            "source_id": sid,
            "origin": "legacy_migration",
            "segment_no": row.get("路段编号") or "",
            "depth_raw": depth_state["raw_text"],
            "depth_mm": depth_state["mm_value"],
            "depth_status": depth_state["status"],
            "depth_credential_id": depth_state["credential_id"],
            "width_raw": width_state["raw_text"],
            "width_mm": width_state["mm_value"],
            "width_status": width_state["status"],
            "width_credential_id": width_state["credential_id"],
            "measured_at": row.get("测量日期", ""),
            "inspector": row.get("负责人", ""),
            "data_source": row.get("数据来源", ""),
            "remark": row.get("附注", ""),
            "mode_at_create": (self.ledger.get_state_row() or {}).get("mode", "legacy"),
            "created_at": created_at,
            "updated_at": created_at,
            "fields": {FIELD_KEYS["车辙深度"]: depth_state, FIELD_KEYS["车辙宽度"]: width_state},
            "credentials": credentials,
            "legacy_snapshot": {
                "id": sid,
                "车辙编号": sno,
                "车辙深度": row.get("车辙深度"),
                "车辙宽度": row.get("车辙宽度"),
            },
        }
        receipt_no = f"RCPT-RUT-{sid:06d}"
        status_text = {
            "converted": "迁移成功：深度/宽度均有明确单位并折算毫米",
            "partial_converted": "迁移完成：部分字段已换算毫米，其余字段状态见明细",
            "unverified": "迁移完成：存在无单位读数，已保留原文并标记未核定",
            "partial_unverified": "迁移完成：含无单位/不可识别读数，已逐字段留痕",
            "invalid": "迁移完成：原文无法识别单位，已原样留存待人工处理",
        }[aggregate]
        receipt = {
            "receipt_no": receipt_no,
            "idempotency_key": idem_key,
            "kind": "legacy_migration",
            "source_module": "rut",
            "source_id": sid,
            "source_no": sno,
            "segment_no": record["segment_no"],
            "record_status": aggregate,
            "status": "migrated",
            "message": status_text,
            "run_id": run_id,
            "actor": actor,
            "created_at": created_at,
            "original_no": sno,
            "adopted": {
                "车辙深度": {"raw": depth_state["raw_text"], "mm": depth_state["mm_value"],
                            "status": depth_state["status"],
                            "credential_id": depth_state["credential_id"]},
                "车辙宽度": {"raw": width_state["raw_text"], "mm": width_state["mm_value"],
                            "status": width_state["status"],
                            "credential_id": width_state["credential_id"]},
            },
            "credentials": credentials,
        }

        self.ledger.upsert_record(record)
        for cred in credentials:
            self.ledger.upsert_credential(cred, sno, cred["field"],
                                          cred["source_text"], cred["mm_value"])
        inserted = self.ledger.insert_receipt(receipt)
        if not inserted:  # 极端并发 / 中断重入：复用已落库回执
            existing = self.ledger.get_receipt_by_idem(idem_key)
            return {"ok": True, "duplicate": True, "already_migrated": True,
                    "receipt": existing, "record": self.ledger.get_record_row(sno),
                    "message": "回执已存在，复用原回执，未重复迁移"}
        self.ledger.add_event("migrate_one", {
            "source_no": sno, "source_id": sid, "record_status": aggregate,
            "receipt_no": receipt_no, "run_id": run_id,
            "depth_mm": depth_state["mm_value"], "width_mm": width_state["mm_value"],
        })
        return {"ok": True, "duplicate": False, "already_migrated": False,
                "receipt": receipt, "record": record, "message": status_text}

    def migrate_all(self, *, original_nos: list[str] | None = None,
                    stop_after: int | None = None,
                    run_id: str | None = None, actor: str = "migration") -> dict[str, Any]:
        run_id = run_id or f"RUN-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"
        self.ledger.create_run(run_id, trigger="batch", stop_after=stop_after)

        targets = list(self.legacy.rows("rut"))
        if original_nos:
            wanted = {str(n) for n in original_nos}
            targets = [r for r in targets
                       if str(r.get("车辙编号") or "") in wanted
                       or str(r.get("id")) in wanted]
        targets.sort(key=lambda r: int(r.get("id", 0)))

        counts = {"scanned": len(targets), "migrated": 0, "skipped": 0, "failed": 0}
        receipts: list[dict[str, Any]] = []
        checkpoint: str | None = None
        interrupted = False
        new_done = 0
        for row in targets:
            sno = str(row.get("车辙编号") or f"RUT-LEG-{row.get('id')}")
            checkpoint = sno
            try:
                result = self.migrate_source(source_id=int(row["id"]), actor=actor, run_id=run_id)
            except MigrationError as exc:
                counts["failed"] += 1
                receipts.append({"source_no": sno, "ok": False, "message": exc.message})
                continue
            receipts.append(result["receipt"])
            if result.get("already_migrated"):
                counts["skipped"] += 1
            else:
                counts["migrated"] += 1
                new_done += 1
            if stop_after is not None and new_done >= stop_after:
                interrupted = True
                break

        status = "interrupted" if interrupted else "completed"
        summary = {"counts": counts, "interrupted": interrupted,
                   "stop_after": stop_after, "receipt_nos": [r.get("receipt_no") for r in receipts if r]}
        self.ledger.finish_run(run_id, status, counts, checkpoint, summary)
        self.ledger.add_event("migrate_all", {"run_id": run_id, "status": status, **counts})
        return {
            "ok": True, "run_id": run_id, "status": status, "interrupted": interrupted,
            "counts": counts, "checkpoint": checkpoint, "receipts": receipts,
            "message": (f"迁移批次{ '中断（可续跑）' if interrupted else '完成' }："
                        f"扫描 {counts['scanned']}，新迁移 {counts['migrated']}，"
                        f"已存在跳过 {counts['skipped']}，失败 {counts['failed']}"),
        }

    # ------------------------------------------------------------------
    # 回执 / 新存储查询
    # ------------------------------------------------------------------

    def list_receipts(self, original_no: str | None = None, kind: str | None = None) -> dict[str, Any]:
        items = self.ledger.list_receipts(original_no=original_no, kind=kind)
        return {"items": items, "total": len(items)}

    def lookup_receipt(self, original_no: str) -> dict[str, Any] | None:
        return self.ledger.find_receipt_by_original(original_no)

    def get_receipt(self, receipt_no: str) -> dict[str, Any] | None:
        return self.ledger.get_receipt(receipt_no)

    def list_records(self) -> dict[str, Any]:
        items = self.ledger.list_record_rows()
        return {"items": items, "total": len(items)}

    def get_record(self, record_no: str) -> dict[str, Any] | None:
        return self.ledger.get_record_row(record_no)

    def get_credential(self, credential_id: str) -> dict[str, Any] | None:
        row = self.ledger.get_credential_row(credential_id)
        if row is None:
            return None
        valid, reason = verify_credential(row["credential"])
        return {**row, "valid": valid, "verify_message": reason}

    # ------------------------------------------------------------------
    # 新入口登记（切换时另一位检测员确认 22 mm 走这里）
    # ------------------------------------------------------------------

    def register_reading(self, values: dict[str, Any], *, actor: str | None = None) -> dict[str, Any]:
        values = values or {}
        record_no = str(values.get("车辙编号") or "").strip()
        depth_raw = values.get("车辙深度")
        if depth_raw is None or not str(depth_raw).strip():
            raise MigrationError("新登记车辙记录缺少必填字段：车辙深度",
                                 code="MISSING_FIELD", status_code=422)
        if not record_no:
            record_no = f"RUT-NEW-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"

        # 幂等：同一原编号的确认回执只发一次（中断后重试 / 重复提交复用）。
        existing_record = self.ledger.get_record_row(record_no)
        if existing_record is not None:
            existing_receipt = self.ledger.find_receipt_by_original(record_no)
            return {"ok": True, "duplicate": True, "replay": True,
                    "record": existing_record, "receipt": existing_receipt,
                    "message": f"车辙编号 {record_no} 已确认登记，回执按原编号复用，未重复迁移"}

        depth_state = self._field_state("车辙深度", parse_reading(depth_raw))
        width_raw = values.get("车辙宽度")
        width_state = (self._field_state("车辙宽度", parse_reading(width_raw))
                       if width_raw is not None and str(width_raw).strip()
                       else {"field": "车辙宽度", "field_key": "width", "raw_text": "",
                             "status": "missing", "mm_value": None, "credential": None,
                             "credential_id": None, "reason": "未填写宽度"})
        states = [depth_state, width_state]
        aggregate = self._aggregate_status(states) if width_state["status"] != "missing" else depth_state["status"]
        created_at = _now()
        mode = (self.ledger.get_state_row() or {}).get("mode", "legacy")
        credentials = [s["credential"] for s in states if s.get("credential")]

        record = {
            "record_no": record_no,
            "source_id": None,
            "origin": "new_inspection",
            "segment_no": str(values.get("路段编号") or ""),
            "depth_raw": depth_state["raw_text"],
            "depth_mm": depth_state["mm_value"],
            "depth_status": depth_state["status"],
            "depth_credential_id": depth_state["credential_id"],
            "width_raw": width_state.get("raw_text", ""),
            "width_mm": width_state.get("mm_value"),
            "width_status": width_state["status"],
            "width_credential_id": width_state.get("credential_id"),
            "measured_at": str(values.get("测量日期") or ""),
            "inspector": str(values.get("负责人") or actor or ""),
            "data_source": str(values.get("数据来源") or "新存储入口"),
            "remark": str(values.get("附注") or ""),
            "mode_at_create": mode,
            "created_at": created_at,
            "updated_at": created_at,
            "fields": {FIELD_KEYS["车辙深度"]: depth_state, FIELD_KEYS["车辙宽度"]: width_state},
            "credentials": credentials,
        }
        safe_no = record_no.replace(" ", "-")
        receipt_no = f"RCPT-{safe_no}" if all(c.isalnum() or c in "-_." for c in safe_no) else \
            f"RCPT-NEW-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8].upper()}"
        receipt = {
            "receipt_no": receipt_no,
            "idempotency_key": f"new-rut:{record_no}",
            "kind": "new_confirm",
            "source_module": "rut_new",
            "source_id": None,
            "source_no": record_no,
            "segment_no": record["segment_no"],
            "record_status": aggregate,
            "status": "confirmed",
            "message": f"新车辙读数 {record_no} 确认成功并完成单位换算留痕",
            "actor": actor or record["inspector"],
            "created_at": created_at,
            "original_no": record_no,
            "adopted": {
                "车辙深度": {"raw": depth_state["raw_text"], "mm": depth_state["mm_value"],
                            "status": depth_state["status"],
                            "credential_id": depth_state["credential_id"]},
                "车辙宽度": {"raw": width_state.get("raw_text", ""), "mm": width_state.get("mm_value"),
                            "status": width_state["status"],
                            "credential_id": width_state.get("credential_id")},
            },
            "credentials": credentials,
        }
        self.ledger.upsert_record(record)
        for cred in credentials:
            self.ledger.upsert_credential(cred, record_no, cred["field"],
                                          cred["source_text"], cred["mm_value"])
        inserted = self.ledger.insert_receipt(receipt)
        if not inserted:
            existing = self.ledger.find_receipt_by_original(record_no)
            return {"ok": True, "duplicate": True, "replay": True,
                    "record": self.ledger.get_record_row(record_no), "receipt": existing,
                    "message": "确认回执已存在，按原编号找回，未重复迁移"}
        self.ledger.add_event("new_reading_confirmed", {
            "record_no": record_no, "receipt_no": receipt_no, "mode": mode,
            "depth_raw": depth_state["raw_text"], "depth_mm": depth_state["mm_value"],
            "actor": receipt["actor"],
        })
        return {"ok": True, "duplicate": False, "replay": False,
                "record": record, "receipt": receipt,
                "message": f"车辙记录 {record_no} 已确认：{depth_state['raw_text']} → "
                           f"{depth_state['mm_value']} mm（凭据 {depth_state['credential_id']}）"}

    # ------------------------------------------------------------------
    # 凭据驱动的养护方案（待审清单 -> 工程师确认）
    # ------------------------------------------------------------------

    def _resolve_adoption(self, ref: dict[str, Any]) -> dict[str, Any]:
        """把一个方案引用解析为可决策的毫米采用项；不合法则抛出带原因的错误。"""
        credential_id = ref.get("credential_id") or ref.get("credential")
        original_no = str(ref.get("original_no") or ref.get("record_no")
                          or ref.get("车辙编号") or ref.get("source_no") or "").strip()
        field_cn = str(ref.get("field") or ref.get("引用字段") or "车辙深度").strip()
        if field_cn not in FIELD_KEYS:
            raise MigrationError(f"引用字段不支持：{field_cn}（仅车辙深度/车辙宽度）",
                                 code="BAD_FIELD", status_code=422)
        field_key = FIELD_KEYS[field_cn]

        credential: dict[str, Any] | None = None
        record: dict[str, Any] | None = None
        if credential_id:
            crow = self.ledger.get_credential_row(str(credential_id))
            if crow is None:
                raise MigrationError(f"换算凭据不存在：{credential_id}",
                                     code="CREDENTIAL_NOT_FOUND", status_code=404)
            credential = crow["credential"]
            record = self.ledger.get_record_row(crow["record_no"])
            original_no = original_no or crow["record_no"]
            if credential.get("field") != field_cn:
                raise MigrationError(
                    f"凭据 {credential_id} 属于「{credential.get('field')}」，不能用于「{field_cn}」",
                    code="FIELD_MISMATCH", status_code=422)
        elif original_no:
            record = self.ledger.get_record_row(original_no)
            if record is None:
                # 兼容直接传旧编号但尚未迁移的情况：即时迁移一次再解析。
                migrated = self.migrate_source(original_no=original_no, actor="repair-plan")
                record = migrated.get("record")
            state = (record or {}).get("fields", {}).get(field_key)
            if state is None:
                raise MigrationError(f"新存储中缺少读数 {original_no} 的 {field_cn} 状态",
                                     code="RECORD_FIELD_MISSING", status_code=422)
            if state.get("credential"):
                credential = state["credential"]
        else:
            raise MigrationError("养护方案引用必须提供 original_no（车辙原编号）或 credential_id",
                                 code="BAD_REFERENCE", status_code=422)

        state = (record or {}).get("fields", {}).get(field_key) or {}
        raw_text = state.get("raw_text") or (credential or {}).get("source_text") or ""
        mm_value = state.get("mm_value") or (credential or {}).get("mm_value")
        status = state.get("status") or ("converted" if credential else "missing")

        if status != "converted" or not credential or mm_value is None:
            reason = state.get("reason") or "该读数没有有效单位换算凭据"
            raise MigrationError(
                f"读数「{raw_text or original_no}」状态为{status}（{reason}），"
                f"无有效毫米换算凭据，不能按默认单位参加新养护决策；请先核定单位",
                code="READING_NOT_ELIGIBLE", status_code=422,
                details={"original_no": original_no, "field": field_cn,
                         "raw_text": raw_text, "status": status, "reason": reason},
            )
        valid, verify_msg = verify_credential(credential)
        if not valid:
            raise MigrationError(f"换算凭据校验未通过：{verify_msg}",
                                 code="CREDENTIAL_INVALID", status_code=422,
                                 details={"credential_id": credential.get("credential_id")})

        condition = assess_repair_condition(mm_value)
        return {
            "original_no": original_no,
            "record_no": (record or {}).get("record_no", original_no),
            "field": field_cn,
            "raw_text": raw_text,
            "mm_value": mm_value,
            "status": "converted",
            "credential_id": credential["credential_id"],
            "credential": credential,
            "credential_valid": True,
            "verify_message": verify_msg,
            "condition": condition,
            "segment_no": (record or {}).get("segment_no", ""),
        }

    def create_repair_plan(self, payload: dict[str, Any]) -> dict[str, Any]:
        payload = payload or {}
        refs_in = payload.get("references")
        if not refs_in:
            legacy_ref = payload.get("引用车辙编号") or payload.get("rut_no") or payload.get("original_no")
            if legacy_ref:
                refs_in = [{"original_no": legacy_ref,
                           "field": payload.get("引用字段") or payload.get("field") or "车辙深度"}]
        if not isinstance(refs_in, list) or not refs_in:
            raise MigrationError("养护方案至少需要一个车辙引用 references=[{original_no, field}]",
                                 code="NO_REFERENCE", status_code=422)

        # 先全部解析 / 校验，任一引用不合格则整单拒绝（不产生待审方案）。
        adoptions = [self._resolve_adoption(ref if isinstance(ref, dict) else {"original_no": ref})
                     for ref in refs_in]
        mm_values = sorted({a["mm_value"] for a in adoptions})
        condition = assess_repair_condition(max((Decimal_safe(a["mm_value"]) for a in adoptions), default=None))

        plan_no = str(payload.get("方案编号") or payload.get("plan_no")
                      or f"REPA-MIG-{datetime.now().strftime('%Y%m%d%H%M%S')}").strip()
        disease = str(payload.get("病害类型") or "车辙病害（按毫米换算凭据立项）")
        action_text = str(payload.get("处置措施")
                          or "；".join(dict.fromkeys(a["condition"]["suggested_action"] for a in adoptions if a["condition"].get("suggested_action")))
                          or "按车辙毫米值实施养护处置")
        cost = str(payload.get("预估造价") or payload.get("cost") or "")
        owner = str(payload.get("负责人") or payload.get("engineer") or "工程师待指派")
        remark = str(payload.get("附注") or payload.get("remark") or "")
        segment = next((a["segment_no"] for a in adoptions if a.get("segment_no")),
                       payload.get("路段编号", ""))
        raw_originals = "；".join(a["raw_text"] for a in adoptions)
        credential_ids = "、".join(a["credential_id"] for a in adoptions)
        adopted_mm_text = "、".join(mm_values)

        created_at = _now()
        plan_row: dict[str, Any] = {}
        with self.legacy.edit("repair"):
            rows = self.legacy.rows("repair")
            repair_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            plan_row = {
                "id": repair_id,
                # 通用养护方案 LIST_FIELDS（旧版前端 / 旧部署可直接读取）
                "方案编号": plan_no,
                "病害类型": disease,
                "处置措施": action_text,
                "预估造价": cost,
                "负责人": owner,
                "附注": remark or f"依据车辙单位换算凭据 {credential_ids} 立项",
                # 迁移留痕字段（追加字段，旧版代码会原样忽略 / 透传）
                "status": "待确认",
                "pending": True,
                "abnormal": False,
                "路段编号": segment,
                "引用车辙编号": "、".join(a["original_no"] for a in adoptions),
                "引用字段": "、".join(a["field"] for a in adoptions),
                "采用原写法": raw_originals,
                "换算后毫米值": adopted_mm_text,
                "换算凭据编号": credential_ids,
                "单位迁移规则": RULE_CODE,
                "修补条件评估": condition.get("condition", ""),
                "rut_migration": {
                    "rule_code": RULE_CODE,
                    "created_at": created_at,
                    "adopted_mm": mm_values,
                    "condition": condition,
                    "references": [
                        {k: a[k] for k in ("original_no", "record_no", "field", "raw_text",
                                           "mm_value", "credential_id", "credential_valid")}
                        for a in adoptions
                    ],
                },
            }
            rows.append(plan_row)

        for idx, a in enumerate(adoptions, start=1):
            link_id = f"LINK-REPAIR-{plan_row['id']:06d}-{idx:02d}"
            self.ledger.insert_link({
                "link_id": link_id,
                "repair_id": plan_row["id"],
                "repair_no": plan_no,
                "record_no": a["record_no"],
                "source_no": a["original_no"],
                "field": a["field"],
                "raw_text": a["raw_text"],
                "mm_value": a["mm_value"],
                "credential_id": a["credential_id"],
                "credential": a["credential"],
                "condition": a["condition"],
                "created_at": created_at,
            })
        self.ledger.add_event("repair_plan_created", {
            "repair_id": plan_row["id"], "repair_no": plan_no,
            "references": [{"no": a["original_no"], "raw": a["raw_text"], "mm": a["mm_value"]}
                           for a in adoptions],
        })
        return {
            "ok": True,
            "message": f"养护方案 {plan_no} 已落入待审清单，采用毫米值 {adopted_mm_text} mm，"
                       f"可凭换算凭据由工程师确认修补条件",
            "entry": plan_row,
            "plan": plan_row,
            "adoptions": [{k: v for k, v in a.items() if k != "credential"} |
                          {"credential_id": a["credential_id"]} for a in adoptions],
            "condition": condition,
        }

    def verify_plan_entry(self, entry: dict[str, Any]) -> tuple[bool, list[str]]:
        """工程师执行「方案确认」前复验方案携带的全部换算凭据。"""
        meta = entry.get("rut_migration")
        if not meta:
            return True, []
        problems: list[str] = []
        for ref in meta.get("references", []):
            cred_id = ref.get("credential_id")
            if not cred_id:
                problems.append(f"{ref.get('original_no')} 缺少换算凭据编号")
                continue
            crow = self.ledger.get_credential_row(cred_id)
            if crow is None:
                problems.append(f"凭据 {cred_id} 已不存在")
                continue
            valid, reason = verify_credential(crow["credential"])
            if not valid:
                problems.append(f"{ref.get('original_no')}：{reason}")
            elif str(crow["mm_value"]) != str(ref.get("mm_value")):
                problems.append(
                    f"{ref.get('original_no')} 凭据毫米值 {crow['mm_value']} 与方案采用值 {ref.get('mm_value')} 不一致")
        return (not problems), problems

    def confirm_repair_plan(self, repair_id: int, *, actor: str | None = None) -> dict[str, Any]:
        """凭据-aware 确认：委托通用养护方案服务执行状态流转（其动作钩子也会复验凭据）。"""
        from app.services import SERVICES

        repair_service = SERVICES["repair"]
        entry, message = repair_service.run_action(int(repair_id), "方案确认")
        ok = entry is not None and entry.get("status") == "已确认"
        self.ledger.add_event("repair_confirmed", {
            "repair_id": repair_id, "ok": ok, "message": message, "actor": actor or "工程师"})
        return {"ok": ok, "message": message, "entry": entry}

    def review_list(self) -> dict[str, Any]:
        """养护方案待审清单（迁移凭据视角）：未确认且带车辙引用的方案 + 已换算读数。"""
        plans = []
        for row in self.legacy.rows("repair"):
            meta = row.get("rut_migration")
            if not meta:
                continue
            valid, problems = self.verify_plan_entry(row)
            plans.append({
                "id": row.get("id"),
                "方案编号": row.get("方案编号"),
                "status": row.get("status"),
                "pending": bool(row.get("pending")),
                "病害类型": row.get("病害类型"),
                "处置措施": row.get("处置措施"),
                "负责人": row.get("负责人"),
                "采用原写法": row.get("采用原写法"),
                "换算后毫米值": row.get("换算后毫米值"),
                "换算凭据编号": row.get("换算凭据编号"),
                "修补条件评估": row.get("修补条件评估"),
                "credentials_valid": valid,
                "verify_problems": problems,
                "references": meta.get("references", []),
            })
        converted = [
            {"record_no": r.get("record_no"), "segment_no": r.get("segment_no"),
             "depth_raw": r.get("depth_raw"), "depth_mm": r.get("depth_mm"),
             "depth_status": r.get("depth_status"),
             "depth_credential_id": r.get("depth_credential_id"),
             "width_raw": r.get("width_raw"), "width_mm": r.get("width_mm"),
             "width_status": r.get("width_status")}
            for r in self.ledger.list_record_rows()
            if r.get("depth_status") == "converted" or r.get("width_status") == "converted"
        ]
        unverified = [
            {"record_no": r.get("record_no"), "depth_raw": r.get("depth_raw"),
             "depth_status": r.get("depth_status"), "depth_mm": r.get("depth_mm")}
            for r in self.ledger.list_record_rows()
            if r.get("depth_status") == "unverified"
        ]
        return {"items": plans, "total": len(plans),
                "converted_readings": converted, "unverified_readings": unverified}

    def events(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.ledger.list_events(limit)

    def scenario_overview(self) -> dict[str, Any]:
        """返回题目场景的基准数据与当前迁移状态，方便验收脚本 / 续办人核对。"""
        rut_rows = [r for r in self.legacy.rows("rut")
                    if r.get("车辙编号") in {SCENARIO_CM_NO, SCENARIO_MM_NO, SCENARIO_NA_NO, SCENARIO_NEW_22_NO}]
        repair_rows = [r for r in self.legacy.rows("repair")
                       if r.get("方案编号") in {"REPA-HIST-15", "REPA-HIST-CM"}]
        return {
            "segment_no": SCENARIO_SEGMENT_NO,
            "expected_equivalence": [
                {"code": SCENARIO_CM_NO, "raw": "1.5 cm", "expected_mm": "15"},
                {"code": SCENARIO_MM_NO, "raw": "15 mm", "expected_mm": "15"},
            ],
            "unitless": {"code": SCENARIO_NA_NO, "raw": "15", "expected_status": "unverified"},
            "new_confirmation": {"code": SCENARIO_NEW_22_NO, "raw": "22 mm", "expected_mm": "22"},
            "historical_plans": [
                {"方案编号": "REPA-HIST-15", "引用": SCENARIO_NA_NO, "采用原写法": "15"},
                {"方案编号": "REPA-HIST-CM", "引用": SCENARIO_CM_NO, "采用原写法": "1.5 cm"},
            ],
            "legacy_rut_rows": rut_rows,
            "legacy_repair_rows": repair_rows,
            "state": self.get_state(),
        }


def Decimal_safe(value: str | None):
    from decimal import Decimal

    return Decimal(str(value)) if value is not None else None


# 进程内单例：路由与 RepairService 钩子共用同一台账。
migration_service = RutMigrationService()
