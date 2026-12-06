# 车辙读数单位迁移验收测试（题目场景的可执行固化）
#
# 覆盖题目全部核对点：
# 1. 1.5 cm 与 15 mm 分别迁移，新方案均采用 15 mm；
# 2. 裸写 15 留为未核定，新方案不得当作 15 mm，旧方案可回查原输入 15；
# 3. 切换时新确认 22 mm，中断（重开台账）后回执按原编号找回且无重复迁移；
# 4. 再进新存储可用 22 mm 有效凭据办理新养护确认并保留原写法；
# 5. 回滚旧入口后历史方案仍保留原先采用的记录与字段。
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import SERVICES
from app.services.rut_migration import (
    SCENARIO_CM_NO,
    SCENARIO_MM_NO,
    SCENARIO_NA_NO,
    MigrationError,
    RutMigrationService,
    migration_service,
)
from app.services.rut_units import (
    RULE_CODE,
    build_credential,
    parse_reading,
    verify_credential,
)
from app.store import store


# ---------------------------------------------------------------------------
# 纯规则层
# ---------------------------------------------------------------------------

class TestUnitRules:
    def test_cm_and_mm_converge_to_same_mm(self):
        cm = parse_reading("1.5 cm")
        mm = parse_reading("15 mm")
        assert cm.status == "converted"
        assert mm.status == "converted"
        assert cm.mm_value == "15"
        assert mm.mm_value == "15"
        # 不同原文签发不同凭据编号，但毫米值可比、相同。
        cred_cm = build_credential("车辙深度", cm)
        cred_mm = build_credential("车辙深度", mm)
        assert cred_cm["credential_id"] != cred_mm["credential_id"]
        assert cred_cm["mm_value"] == cred_mm["mm_value"] == "15"
        assert verify_credential(cred_cm)[0]
        assert verify_credential(cred_mm)[0]

    @pytest.mark.parametrize("raw", ["1.5CM", "15MM", "15 毫米", "1.5 厘米", "1m"])
    def test_unit_aliases(self, raw):
        parsed = parse_reading(raw)
        assert parsed.status == "converted", raw
        assert parsed.mm_value is not None

    def test_bare_number_is_unverified_and_keeps_raw(self):
        bare = parse_reading("15")
        assert bare.status == "unverified"
        assert bare.mm_value is None
        assert bare.raw == "15"  # 录入原文不得被规范化改写

    def test_22mm(self):
        parsed = parse_reading("22 mm")
        assert parsed.status == "converted"
        assert parsed.mm_value == "22"

    def test_garbage_is_invalid_not_guessed(self):
        parsed = parse_reading("车辙测量样例1")
        assert parsed.status == "invalid"
        assert parsed.mm_value is None

    def test_credential_tamper_detected(self):
        cred = build_credential("车辙深度", parse_reading("1.5 cm"))
        cred["mm_value"] = "99"  # 篡改换算结果但不改哈希
        ok, reason = verify_credential(cred)
        assert ok is False
        assert "哈希" in reason or "不一致" in reason


# ---------------------------------------------------------------------------
# 场景编排层（共享 conftest 的临时库 + 单例服务）
# ---------------------------------------------------------------------------

class TestMigrationScenario:
    def test_01_legacy_scenario_and_historical_plans_present(self):
        rut = {r["车辙编号"]: r for r in store.rows("rut")}
        assert rut[SCENARIO_CM_NO]["车辙深度"] == "1.5 cm"
        assert rut[SCENARIO_MM_NO]["车辙深度"] == "15 mm"
        assert rut[SCENARIO_NA_NO]["车辙深度"] == "15"  # 旧库原文

        repairs = {r["方案编号"]: r for r in store.rows("repair")}
        hist_na = repairs["REPA-HIST-15"]
        hist_cm = repairs["REPA-HIST-CM"]
        # 切换前已确认的历史方案：引用与实际采用原写法随方案行留存
        assert hist_na["status"] == "已确认"
        assert hist_na["引用车辙编号"] == SCENARIO_NA_NO
        assert hist_na["采用原写法"] == "15"
        assert hist_cm["引用车辙编号"] == SCENARIO_CM_NO
        assert hist_cm["采用原写法"] == "1.5 cm"

    def test_02_migrate_cm_and_mm_separately_both_15mm(self):
        r_cm = migration_service.migrate_source(original_no=SCENARIO_CM_NO)
        r_mm = migration_service.migrate_source(original_no=SCENARIO_MM_NO)
        assert r_cm["duplicate"] is False
        assert r_mm["duplicate"] is False
        rec_cm = r_cm["record"]
        rec_mm = r_mm["record"]
        assert rec_cm["depth_mm"] == "15"
        assert rec_mm["depth_mm"] == "15"
        assert rec_cm["depth_status"] == "converted"
        assert rec_mm["depth_status"] == "converted"
        # 回执按原编号可分别找回
        assert migration_service.lookup_receipt(SCENARIO_CM_NO)["receipt_no"] == \
            r_cm["receipt"]["receipt_no"]
        assert migration_service.lookup_receipt(SCENARIO_MM_NO)["receipt_no"] == \
            r_mm["receipt"]["receipt_no"]

    def test_03_bare_15_left_unverified(self):
        r_na = migration_service.migrate_source(original_no=SCENARIO_NA_NO)
        rec = r_na["record"]
        assert rec["depth_status"] == "unverified"
        assert rec["depth_mm"] is None
        assert rec["depth_raw"] == "15"
        assert rec["depth_credential_id"] is None
        # 回执仍留痕：深度采用项为未核定（该行宽度 120 mm 有单位，故行级为部分换算）
        receipt = migration_service.lookup_receipt(SCENARIO_NA_NO)
        assert receipt["adopted"]["车辙深度"]["status"] == "unverified"
        assert receipt["adopted"]["车辙深度"]["mm"] is None
        assert receipt["record_status"] in (
            "unverified", "partial_unverified", "partial_converted")

    def test_04_new_plans_adopt_15mm_from_both_sources(self):
        plan_cm = migration_service.create_repair_plan({
            "方案编号": "REPA-PY-CM-15",
            "references": [{"original_no": SCENARIO_CM_NO, "field": "车辙深度"}],
            "负责人": "工程师甲",
        })
        plan_mm = migration_service.create_repair_plan({
            "方案编号": "REPA-PY-MM-15",
            "references": [{"original_no": SCENARIO_MM_NO, "field": "车辙深度"}],
        })
        assert plan_cm["adoptions"][0]["mm_value"] == "15"
        assert plan_mm["adoptions"][0]["mm_value"] == "15"
        assert plan_cm["entry"]["status"] == "待确认"  # 落入待审清单
        assert plan_cm["entry"]["采用原写法"] == "1.5 cm"
        assert plan_mm["entry"]["采用原写法"] == "15 mm"
        assert plan_cm["condition"]["level"].startswith("中度")  # 15mm 达修补阈值
        # 待审清单（通用 repair 模块按状态过滤）能查到
        items, total = SERVICES["repair"].list_entries(status="待确认", size=200)
        codes = {r["方案编号"] for r in items}
        assert "REPA-PY-CM-15" in codes and "REPA-PY-MM-15" in codes

    def test_05_unitless_reference_rejected_for_new_decision(self):
        with pytest.raises(MigrationError) as exc:
            migration_service.create_repair_plan({
                "方案编号": "REPA-PY-BAD-15",
                "references": [{"original_no": SCENARIO_NA_NO}],
            })
        assert exc.value.code == "READING_NOT_ELIGIBLE"
        assert exc.value.status_code == 422
        assert "未核定" in exc.value.message
        # 被拒绝的方案不得落库
        repair_nos = {r.get("方案编号") for r in store.rows("repair")}
        assert "REPA-PY-BAD-15" not in repair_nos

    def test_06_receipt_idempotent_no_duplicate_migration(self):
        first = migration_service.migrate_source(original_no=SCENARIO_CM_NO)
        second = migration_service.migrate_source(original_no=SCENARIO_CM_NO)
        assert second["already_migrated"] is True
        assert second["receipt"]["receipt_no"] == first["receipt"]["receipt_no"]
        items = migration_service.list_receipts(original_no=SCENARIO_CM_NO)["items"]
        assert len(items) == 1
        # 批量重跑对已迁移记录全部跳过
        batch = migration_service.migrate_all(
            original_nos=[SCENARIO_CM_NO, SCENARIO_MM_NO, SCENARIO_NA_NO])
        assert batch["counts"]["migrated"] == 0
        assert batch["counts"]["skipped"] == 3

    def test_07_switch_new_register_22_interrupt_reopen_receipt_survives(self, tmp_path):
        migration_service.switch_mode("new", actor="pytest", reason="切换到新存储")
        reg = migration_service.register_reading({
            "车辙编号": "RUT-PY-NEW-22",
            "车辙深度": "22 mm",
            "车辙宽度": "180 mm",
            "测量日期": "2026-12-06",
            "负责人": "陈一（另一位检测员）",
            "路段编号": "SG-RUT-01",
        })
        receipt_no = reg["receipt"]["receipt_no"]
        cred_id = reg["record"]["depth_credential_id"]
        assert reg["record"]["depth_mm"] == "22"
        assert reg["record"]["depth_raw"] == "22 mm"

        # 模拟中断后新进程重开同一台账库（不做任何内存状态复用）
        reopened = RutMigrationService(db_path=migration_service.db_path, bootstrap=False)
        found = reopened.lookup_receipt("RUT-PY-NEW-22")
        assert found is not None
        assert found["receipt_no"] == receipt_no
        assert len(reopened.list_receipts(original_no="RUT-PY-NEW-22")["items"]) == 1
        cred = reopened.get_credential(cred_id)
        assert cred["valid"] is True and cred["mm_value"] == "22"

        # 重复确认同一编号 -> 复用回执，不产生重复迁移
        replay = migration_service.register_reading({"车辙编号": "RUT-PY-NEW-22", "车辙深度": "22 mm"})
        assert replay["duplicate"] is True
        assert replay["receipt"]["receipt_no"] == receipt_no
        assert len(migration_service.list_receipts(original_no="RUT-PY-NEW-22")["items"]) == 1

    def test_08_22mm_credential_drives_new_repair_confirmation_keeping_raw(self):
        plan = migration_service.create_repair_plan({
            "方案编号": "REPA-PY-22",
            "references": [{"original_no": "RUT-PY-NEW-22"}],
            "负责人": "工程师乙",
        })
        pid = plan["entry"]["id"]
        assert plan["entry"]["采用原写法"] == "22 mm"  # 原写法保留
        assert plan["entry"]["换算后毫米值"] == "22"
        result = migration_service.confirm_repair_plan(pid, actor="工程师乙")
        assert result["ok"] is True
        assert result["entry"]["status"] == "已确认"
        link = [l for l in migration_service.ledger.list_links(pid) if l["field"] == "车辙深度"][0]
        assert link["raw_text"] == "22 mm"
        assert link["mm_value"] == "22"
        assert link["credential_id"].startswith("CRED-RUT-")

    def test_09_rollback_legacy_entry_still_has_original_records(self):
        migration_service.switch_mode("legacy", actor="pytest", reason="中断后恢复旧入口/回滚")
        assert migration_service.get_state()["mode"] == "legacy"
        # 旧通用入口原样返回录入原文
        na = store.find("rut", next(r["id"] for r in store.rows("rut")
                                     if r["车辙编号"] == SCENARIO_NA_NO))
        assert na["车辙深度"] == "15"
        cm = next(r for r in store.rows("rut") if r["车辙编号"] == SCENARIO_CM_NO)
        assert cm["车辙深度"] == "1.5 cm"
        # 历史方案对应字段仍在
        hist = next(r for r in store.rows("repair") if r["方案编号"] == "REPA-HIST-15")
        assert hist["采用原写法"] == "15" and hist["引用车辙编号"] == SCENARIO_NA_NO

    def test_10_confirm_hook_blocks_plan_with_bad_credential(self):
        # 直接构造一笔携带失效凭据引用的方案，通用动作钩子必须拦截
        with store.edit("repair"):
            rows = store.rows("repair")
            bad_id = max(int(r.get("id", 0)) for r in rows) + 1
            rows.append({
                "id": bad_id, "方案编号": "REPA-PY-TAMPER", "病害类型": "x",
                "处置措施": "x", "status": "待确认", "pending": True, "abnormal": False,
                "rut_migration": {"rule_code": RULE_CODE, "references": [{
                    "original_no": SCENARIO_CM_NO, "field": "车辙深度",
                    "raw_text": "1.5 cm", "mm_value": "15",
                    "credential_id": "CRED-RUT-DEADBEEFDEADBEEF"}]},
            })
        entry, message = SERVICES["repair"].run_action(bad_id, "方案确认")
        assert entry is None
        assert "凭据" in message
        assert store.find("repair", bad_id)["status"] == "待确认"


# ---------------------------------------------------------------------------
# HTTP 契约层（TestClient 走完整 FastAPI 路由）
# ---------------------------------------------------------------------------

class TestHttpContract:
    def test_full_http_scenario(self):
        client = TestClient(app)
        with client:
            assert client.get("/api/health").json()["ok"] is True

            r = client.get("/api/rut-migration/state")
            assert r.status_code == 200 and r.json()["state"]["mode"] in {"legacy", "new"}

            r = client.post("/api/rut-migration/migrate-one",
                             json={"original_no": SCENARIO_CM_NO})
            assert r.status_code == 200 and r.json()["record"]["depth_mm"] == "15"

            r = client.post("/api/rut-migration/migrate-one",
                             json={"original_no": SCENARIO_MM_NO})
            assert r.json()["record"]["depth_mm"] == "15"

            # 回执按原编号找回
            r = client.get("/api/rut-migration/receipts/lookup",
                           params={"original_no": SCENARIO_MM_NO})
            assert r.status_code == 200 and r.json()["receipt"]["source_no"] == SCENARIO_MM_NO

            # 无单位引用 -> 422
            r = client.post("/api/rut-migration/repair-plans",
                            json={"方案编号": "REPA-HTTP-BAD",
                                  "references": [{"original_no": SCENARIO_NA_NO}]})
            assert r.status_code == 422
            assert r.json()["detail"]["code"] == "READING_NOT_ELIGIBLE"

            # 新 22mm 登记 + 凭据查询
            r = client.post("/api/rut-migration/readings", json={"values": {
                "车辙编号": "RUT-PYHTTP-22", "车辙深度": "22 mm", "车辙宽度": "180 mm"}})
            assert r.status_code == 200
            cred_id = r.json()["record"]["depth_credential_id"]
            r = client.get(f"/api/rut-migration/credentials/{cred_id}")
            assert r.json()["credential"]["valid"] is True

            # 凭据立项 -> 待审清单 -> 迁移专用确认接口
            r = client.post("/api/rut-migration/repair-plans", json={
                "方案编号": "REPA-PYHTTP-22",
                "references": [{"original_no": "RUT-PYHTTP-22"}]})
            assert r.status_code == 200
            pid = r.json()["entry"]["id"]
            assert r.json()["entry"]["status"] == "待确认"
            r = client.post(f"/api/rut-migration/repair-plans/{pid}/confirm", json={})
            assert r.status_code == 200 and r.json()["ok"] is True
            assert r.json()["entry"]["status"] == "已确认"
            assert r.json()["entry"]["采用原写法"] == "22 mm"

            # 通用养护方案列表（待审清单）与旧车辙原文接口仍然可用
            r = client.get("/api/repair", params={"size": 200})
            assert r.status_code == 200 and "items" in r.json()
            r = client.get("/api/rut", params={"size": 200})
            na = next(x for x in r.json()["items"] if x["车辙编号"] == SCENARIO_NA_NO)
            assert na["车辙深度"] == "15"

            # 回滚切换
            r = client.post("/api/rut-migration/switch", json={"mode": "legacy"})
            assert r.json()["state"]["mode"] == "legacy"
            r = client.get("/api/rut-migration/review-list")
            assert r.status_code == 200 and "unverified_readings" in r.json()
