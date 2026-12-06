#!/usr/bin/env python3
"""车辙读数单位迁移 —— 端到端验收脚本（纯标准库，自管 uvicorn 进程）。

它按题目给出的核对顺序驱动真实 HTTP 服务，并在 22 mm 新记录确认后**强杀服务进程
模拟中断**，再用同一 SQLite 库重启，验证：

  1. 1.5 cm 与 15 mm 分别迁移，参与新方案时均采用 15 毫米；
  2. 仅写 15 的读数留为未核定，新方案不把它当作 15 mm；旧方案回查原输入 15；
  3. 切换时新确认 22 mm，中断恢复旧入口后，成功回执能按原编号找回且无重复迁移；
  4. 再次进入新存储，可用 22 mm 的有效换算凭据办理新养护确认并保留原写法；
  5. 回滚后历史养护方案仍有原先采用的记录与对应字段。

用法：
    cd backend
    .venv/bin/python scripts/accept_rut_migration.py
    # 或：bash scripts/run_acceptance.sh

退出码 0 表示全部核对点通过。
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

BACKEND = Path(__file__).resolve().parent.parent
BASE_URL = "http://127.0.0.1:8000"

# 验收驱动本身只用标准库；被拉起的 uvicorn 优先使用项目虚拟环境，
# 这样无论用系统 python3 还是 .venv/bin/python 启动本脚本都能找到 fastapi/uvicorn。
_VENV_PY = BACKEND / ".venv" / "bin" / "python"
SERVER_PY = str(_VENV_PY) if _VENV_PY.exists() else sys.executable

CM_NO = "RUT-SC-CM-01"
MM_NO = "RUT-SC-MM-01"
NA_NO = "RUT-SC-NA-01"
NEW22_NO = "RUT-SC-NEW-22"
HIST_NA = "REPA-HIST-15"
HIST_CM = "REPA-HIST-CM"

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    CHECKS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" —— {detail}" if detail and not ok else ""))
    return bool(ok)


def request(method: str, path: str, body: dict[str, Any] | None = None,
            params: dict[str, Any] | None = None, timeout: float = 20) -> tuple[int, dict[str, Any]]:
    if params:
        separator = "&" if "?" in path else "?"
        path = f"{path}{separator}{urlencode(params)}"
    data = None
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE_URL + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"_raw": raw}


def wait_health(timeout: float = 45) -> None:
    deadline = time.time() + timeout
    last_error = ""
    while time.time() < deadline:
        try:
            status, body = request("GET", "/api/health", timeout=5)
            if status == 200 and body.get("ok"):
                return
            last_error = f"status={status} body={body}"
        except Exception as exc:  # 服务尚未起来
            last_error = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"后端在 {timeout}s 内未就绪：{last_error}")


class Server:
    def __init__(self, db_path: Path, log_path: Path):
        self.db_path = db_path
        self.log_path = log_path
        self.proc: subprocess.Popen | None = None
        self.log_file = None

    def start(self) -> None:
        env = os.environ.copy()
        env["WORKBENCH_DB"] = str(self.db_path)
        env["RUT_SCENARIO_BOOTSTRAP"] = "1"
        self.log_file = open(self.log_path, "wb")
        self.proc = subprocess.Popen(
            [SERVER_PY, "-m", "uvicorn", "app.main:app",
             "--host", "127.0.0.1", "--port", "8000"],
            cwd=str(BACKEND), env=env, stdout=self.log_file,
            stderr=subprocess.STDOUT, start_new_session=True,
        )
        wait_health()
        print(f"  · 服务已启动（pid={self.proc.pid}，DB={self.db_path}，日志={self.log_path}）")

    def kill_hard(self) -> None:
        """模拟中断：SIGKILL 整个进程组，不做优雅收尾。"""
        if self.proc is None:
            return
        try:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        if self.log_file:
            self.log_file.close()
        self.proc = None
        print("  · 服务已被强杀（模拟迁移切换中断）")

    def stop(self) -> None:
        if self.proc is None:
            return
        try:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        except Exception:
            self.kill_hard()
        if self.log_file:
            self.log_file.close()
        self.proc = None


def find_item(items: list[dict[str, Any]], key: str, value: str) -> dict[str, Any] | None:
    return next((it for it in items if str(it.get(key)) == value), None)


def main() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="rut-accept-"))
    db_path = workdir / "workbench.sqlite3"
    log_path = workdir / "server.log"
    print(f"== 车辙单位迁移端到端验收 ==\n工作目录：{workdir}\n")

    server = Server(db_path, log_path)
    try:
        server.start()

        # ---- 阶段 0：旧库场景现状 ---------------------------------------
        print("\n[阶段0] 核对旧数据库中的三笔同路段读数与历史方案")
        _, rut_page = request("GET", "/api/rut?size=200")
        rut_items = rut_page.get("items", [])
        cm_row = find_item(rut_items, "车辙编号", CM_NO)
        mm_row = find_item(rut_items, "车辙编号", MM_NO)
        na_row = find_item(rut_items, "车辙编号", NA_NO)
        check("旧库存在 1.5 cm 记录且原文未改写", cm_row and cm_row.get("车辙深度") == "1.5 cm",
              str(cm_row and cm_row.get("车辙深度")))
        check("旧库存在 15 mm 记录且原文未改写", mm_row and mm_row.get("车辙深度") == "15 mm",
              str(mm_row and mm_row.get("车辙深度")))
        check("旧库存在仅写 15 的无单位记录", na_row and na_row.get("车辙深度") == "15",
              str(na_row and na_row.get("车辙深度")))

        _, repair_page = request("GET", "/api/repair?size=200")
        repair_items = repair_page.get("items", [])
        hist_na = find_item(repair_items, "方案编号", HIST_NA)
        hist_cm = find_item(repair_items, "方案编号", HIST_CM)
        check("历史方案 REPA-HIST-15 引用裸 15 并留存采用原写法",
              hist_na and hist_na.get("采用原写法") == "15"
              and hist_na.get("引用车辙编号") == NA_NO and hist_na.get("status") == "已确认",
              str(hist_na))
        check("历史方案 REPA-HIST-CM 引用 1.5 cm 并留存采用原写法",
              hist_cm and hist_cm.get("采用原写法") == "1.5 cm"
              and hist_cm.get("引用车辙编号") == CM_NO, str(hist_cm))

        _, state_body = request("GET", "/api/rut-migration/state")
        check("初始存储模式为 legacy（旧入口）", state_body["state"]["mode"] == "legacy",
              state_body["state"]["mode"])

        # ---- 阶段 1：分别迁移 1.5 cm 与 15 mm ----------------------------
        print("\n[阶段1] 分别迁移 1.5 cm 与 15 mm，核对均为 15 毫米")
        s, cm_mig = request("POST", "/api/rut-migration/migrate-one",
                            body={"original_no": CM_NO, "actor": "验收-迁移员"})
        check("迁移 1.5 cm 返回 200", s == 200, f"{s} {cm_mig}")
        cm_rec = cm_mig.get("record", {})
        cm_receipt = cm_mig.get("receipt", {})
        check("1.5 cm 换算结果 = 15 mm", cm_rec.get("depth_mm") == "15"
              and cm_rec.get("depth_status") == "converted", str(cm_rec.get("depth_mm")))
        check("1.5 cm 迁移保留录入原文", cm_rec.get("depth_raw") == "1.5 cm")
        cm_cred_id = cm_rec.get("depth_credential_id")
        s, cm_cred = request("GET", f"/api/rut-migration/credentials/{cm_cred_id}")
        check("1.5 cm 换算凭据有效且可复验",
              s == 200 and cm_cred.get("credential", {}).get("valid") is True
              and cm_cred.get("credential", {}).get("mm_value") == "15", str(cm_cred)[:200])

        s, mm_mig = request("POST", "/api/rut-migration/migrate-one",
                            body={"original_no": MM_NO, "actor": "验收-迁移员"})
        check("迁移 15 mm 返回 200", s == 200, f"{s} {mm_mig}")
        mm_rec = mm_mig.get("record", {})
        check("15 mm 换算结果 = 15 mm", mm_rec.get("depth_mm") == "15"
              and mm_rec.get("depth_status") == "converted", str(mm_rec.get("depth_mm")))
        mm_cred_id = mm_rec.get("depth_credential_id")
        s, mm_cred = request("GET", f"/api/rut-migration/credentials/{mm_cred_id}")
        check("15 mm 换算凭据有效",
              s == 200 and mm_cred.get("credential", {}).get("valid") is True, str(mm_cred)[:200])
        check("明确 cm 与 mm 同值折算为相同毫米值（15 == 15）",
              cm_rec.get("depth_mm") == mm_rec.get("depth_mm") == "15")
        check("两笔迁移各有独立回执编号",
              cm_receipt.get("receipt_no") and mm_mig["receipt"]["receipt_no"]
              and cm_receipt["receipt_no"] != mm_mig["receipt"]["receipt_no"])

        # ---- 阶段 2：裸 15 留未核定，新方案拒绝，旧方案回查 --------------
        print("\n[阶段2] 仅写 15 留为未核定；新方案不得当作 15 mm；旧方案回查原文")
        s, na_mig = request("POST", "/api/rut-migration/migrate-one",
                            body={"original_no": NA_NO})
        na_new = na_mig.get("record", {})
        check("裸 15 迁移后状态为 unverified（未核定）",
              s == 200 and na_new.get("depth_status") == "unverified",
              f"{s} status={na_new.get('depth_status')}")
        check("裸 15 不产生毫米值且原文保留",
              na_new.get("depth_mm") is None and na_new.get("depth_raw") == "15",
              f"mm={na_new.get('depth_mm')!r} raw={na_new.get('depth_raw')!r}")

        s, bad_plan = request("POST", "/api/rut-migration/repair-plans", body={
            "方案编号": "REPA-ACCEPT-BAD15",
            "references": [{"original_no": NA_NO, "field": "车辙深度"}],
            "负责人": "工程师",
        })
        detail = bad_plan.get("detail", {})
        check("新方案引用裸 15 被拒绝（422 READING_NOT_ELIGIBLE）",
              s == 422 and detail.get("code") == "READING_NOT_ELIGIBLE"
              and "未核定" in detail.get("message", ""), f"{s} {detail}")

        # 旧入口回查原输入
        s, rut_page2 = request("GET", "/api/rut?size=200")
        na_old = find_item(rut_page2.get("items", []), "车辙编号", NA_NO)
        check("旧入口（/api/rut）回查裸 15 原输入仍为字符串 15",
              na_old and na_old.get("车辙深度") == "15", str(na_old and na_old.get("车辙深度")))
        hist_na_id = hist_na["id"]
        s, hist_na_detail = request("GET", f"/api/repair/{hist_na_id}")
        check("历史养护方案详情可查到实际采用原写法 15 及对应引用字段",
              s == 200 and hist_na_detail.get("采用原写法") == "15"
              and hist_na_detail.get("引用车辙编号") == NA_NO
              and hist_na_detail.get("历史方案版本") == "legacy-v1", str(hist_na_detail)[:300])

        # ---- 阶段 3：两笔 15mm 凭据分别办理新养护方案并进入待审清单 -------
        print("\n[阶段3] 用两笔 15 mm 凭据分别创建新养护方案，落入待审清单并确认")
        s, plan_cm = request("POST", "/api/rut-migration/repair-plans", body={
            "方案编号": "REPA-ACCEPT-CM15",
            "病害类型": "车辙新决策核对（cm 来源 1.5 cm）",
            "处置措施": "按 15 mm 换算凭据执行中度车辙修补",
            "references": [{"original_no": CM_NO}],
            "负责人": "工程师甲",
        })
        check("基于 1.5 cm 凭据创建新养护方案成功", s == 200 and plan_cm.get("ok"), f"{s} {plan_cm}")
        pcm = plan_cm.get("entry", {})
        check("新方案采用毫米值为 15", plan_cm.get("adoptions", [{}])[0].get("mm_value") == "15")
        check("新方案保留原写法 1.5 cm", pcm.get("采用原写法") == "1.5 cm")
        check("新方案初始状态为待确认（进入待审清单）", pcm.get("status") == "待确认")
        check("凭据给出修补条件评估（15mm 达阈值）",
              "15" in plan_cm.get("condition", {}).get("condition", ""),
              str(plan_cm.get("condition")))

        s, plan_mm = request("POST", "/api/rut-migration/repair-plans", body={
            "方案编号": "REPA-ACCEPT-MM15",
            "references": [{"original_no": MM_NO}],
            "负责人": "工程师甲",
        })
        pmm = plan_mm.get("entry", {})
        check("基于 15 mm 凭据创建新养护方案，采用值同样为 15",
              s == 200 and plan_mm.get("adoptions", [{}])[0].get("mm_value") == "15"
              and pmm.get("采用原写法") == "15 mm")

        s, pending = request("GET", "/api/repair", params={"status": "待确认", "size": 200})
        pending_nos = {it.get("方案编号") for it in pending.get("items", [])}
        check("两笔换算结果均出现在养护方案待审清单",
              "REPA-ACCEPT-CM15" in pending_nos and "REPA-ACCEPT-MM15" in pending_nos,
              str(sorted(pending_nos)))

        # 工程师按凭据确认：一笔走通用动作路由（含凭据复验钩子），一笔走迁移专用确认
        s, act_cm = request("POST", f"/api/repair/{pcm['id']}/actions",
                            body={"action": "方案确认", "remark": "凭据核对无误"})
        check("工程师经通用动作接口确认 CM 方案（凭据钩子复验通过）",
              s == 200 and act_cm.get("ok") and act_cm["entry"]["status"] == "已确认",
              str(act_cm)[:200])
        s, act_mm = request("POST", f"/api/rut-migration/repair-plans/{pmm['id']}/confirm",
                           body={"actor": "工程师甲"})
        check("工程师经迁移确认接口确认 MM 方案",
              s == 200 and act_mm.get("ok") and act_mm["entry"]["status"] == "已确认",
              str(act_mm)[:200])

        # ---- 阶段 4：切换到新存储，另一位检测员新确认 22 mm --------------
        print("\n[阶段4] 迁移切换到新存储，新检测员确认 22 mm 记录")
        s, sw = request("POST", "/api/rut-migration/switch",
                        body={"mode": "new", "actor": "切换指挥员", "reason": "新格式上线切换"})
        check("切换到 new 模式成功", s == 200 and sw["state"]["mode"] == "new", str(sw)[:200])

        s, reg22 = request("POST", "/api/rut-migration/readings", body={"values": {
            "车辙编号": NEW22_NO,
            "车辙深度": "22 mm",
            "车辙宽度": "180 mm",
            "测量日期": "2026-12-06",
            "负责人": "陈一（另一位检测员）",
            "数据来源": "切换窗口人工复核",
            "路段编号": "SG-RUT-01",
            "附注": "迁移切换时新确认的 22 mm",
        }})
        check("22 mm 新记录登记成功", s == 200 and reg22.get("ok"), f"{s} {reg22}")
        rec22 = reg22.get("record", {})
        receipt22 = reg22.get("receipt", {})
        check("22 mm 换算为 22 毫米且原文保留",
              rec22.get("depth_mm") == "22" and rec22.get("depth_raw") == "22 mm",
              f"mm={rec22.get('depth_mm')} raw={rec22.get('depth_raw')!r}")
        check("22 mm 成功回执编号可由原编号派生（RCPT-RUT-SC-NEW-22）",
              receipt22.get("receipt_no") == f"RCPT-{NEW22_NO}", receipt22.get("receipt_no"))
        cred22_id = rec22.get("depth_credential_id")
        s, cred22 = request("GET", f"/api/rut-migration/credentials/{cred22_id}")
        check("22 mm 换算凭据有效",
              s == 200 and cred22.get("credential", {}).get("valid") is True
              and cred22.get("credential", {}).get("mm_value") == "22")
        s, looked = request("GET", f"/api/rut-migration/receipts/lookup?original_no={NEW22_NO}")
        check("切换当时即可按原编号找回 22 mm 回执",
              s == 200 and looked["receipt"]["receipt_no"] == receipt22["receipt_no"])

        # ---- 阶段 5：中断（强杀）后重启，恢复旧入口 ----------------------
        print("\n[阶段5] 强杀服务模拟中断，重启后恢复旧入口并校验回执 / 幂等")
        server.kill_hard()
        server.start()  # 同一 DB 文件重启

        s, looked2 = request("GET", f"/api/rut-migration/receipts/lookup?original_no={NEW22_NO}")
        check("中断重启后 22 mm 回执仍可按原编号找回且编号不变",
              s == 200 and looked2["receipt"]["receipt_no"] == receipt22["receipt_no"],
              f"{s} {looked2}")
        s, rcpts = request("GET", f"/api/rut-migration/receipts?original_no={NEW22_NO}")
        check("22 mm 回执只有一条（没有重复迁移）", rcpts.get("total") == 1,
              f"total={rcpts.get('total')}")
        s, rec22b = request("GET", f"/api/rut-migration/records/{NEW22_NO}")
        check("重启后新存储中 22 mm 记录与凭据仍在",
              s == 200 and rec22b["record"]["depth_mm"] == "22"
              and rec22b["record"]["depth_credential_id"] == cred22_id)

        s, sw_back = request("POST", "/api/rut-migration/switch",
                             body={"mode": "legacy", "actor": "值班工程师", "reason": "中断后恢复旧入口/回滚"})
        check("已恢复旧入口（legacy 模式）", s == 200 and sw_back["state"]["mode"] == "legacy")

        s, rut_after = request("GET", "/api/rut?size=200")
        items_after = rut_after.get("items", [])
        cm_after = find_item(items_after, "车辙编号", CM_NO)
        na_after = find_item(items_after, "车辙编号", NA_NO)
        check("回滚后旧入口仍可读写且 1.5 cm 原文未被迁移改写",
              cm_after and cm_after.get("车辙深度") == "1.5 cm")
        check("回滚后旧入口裸 15 原输入仍在",
              na_after and na_after.get("车辙深度") == "15")
        s, hist_na_after = request("GET", f"/api/repair/{hist_na_id}")
        check("回滚后历史方案 REPA-HIST-15 仍有原先采用的记录及对应字段",
              s == 200 and hist_na_after.get("采用原写法") == "15"
              and hist_na_after.get("引用车辙编号") == NA_NO
              and hist_na_after.get("status") == "已确认")
        hist_cm_id = hist_cm["id"]
        s, hist_cm_after = request("GET", f"/api/repair/{hist_cm_id}")
        check("回滚后历史方案 REPA-HIST-CM 仍可查到原写法 1.5 cm",
              s == 200 and hist_cm_after.get("采用原写法") == "1.5 cm")

        s, batch = request("POST", "/api/rut-migration/migrate", body={
            "original_nos": [CM_NO, MM_NO, NA_NO], "actor": "验收-幂等复核"})
        check("对三笔场景记录再次迁移：新迁移 0、跳过 3（无重复迁移）",
              s == 200 and batch["counts"]["migrated"] == 0
              and batch["counts"]["skipped"] == 3, str(batch.get("counts")))
        s, cm_rcpts = request("GET", f"/api/rut-migration/receipts?original_no={CM_NO}")
        check("1.5 cm 回执仍只有一条", cm_rcpts.get("total") == 1, f"total={cm_rcpts.get('total')}")

        # ---- 阶段 6：再次进入新存储，用 22mm 凭据办理新养护确认 -----------
        print("\n[阶段6] 再次进入新存储，凭 22 mm 有效凭据办理新养护确认并保留原写法")
        s, sw_new2 = request("POST", "/api/rut-migration/switch",
                              body={"mode": "new", "actor": "续办工程师", "reason": "回滚核验后重新进入新存储"})
        check("再次进入新存储（new 模式）", s == 200 and sw_new2["state"]["mode"] == "new")

        s, cred22b = request("GET", f"/api/rut-migration/credentials/{cred22_id}")
        cred22b_view = cred22b.get("credential", {})
        check("22 mm 换算凭据在重进新存储后仍为有效凭据",
              s == 200 and cred22b_view.get("valid") is True
              and str(cred22b_view.get("verify_message", "")).startswith("凭据有效")
              and cred22b_view.get("mm_value") == "22",
              str(cred22b)[:200])

        s, plan22 = request("POST", "/api/rut-migration/repair-plans", body={
            "方案编号": "REPA-ACCEPT-22",
            "病害类型": "车辙新记录 22 mm 养护确认",
            "处置措施": "按 22 mm 凭据执行铣刨重铺",
            "references": [{"original_no": NEW22_NO, "field": "车辙深度"}],
            "负责人": "续办工程师",
        })
        check("用 22 mm 凭据创建新养护方案成功", s == 200 and plan22.get("ok"), f"{s} {plan22}")
        p22 = plan22.get("entry", {})
        check("22 mm 新方案采用值 22 且保留原写法 22 mm",
              plan22.get("adoptions", [{}])[0].get("mm_value") == "22"
              and p22.get("采用原写法") == "22 mm"
              and p22.get("换算后毫米值") == "22",
              f"raw={p22.get('采用原写法')!r} mm={p22.get('换算后毫米值')!r}")
        check("22 mm 方案进入待审清单", p22.get("status") == "待确认")

        s, pending2 = request("GET", "/api/repair", params={"status": "待确认", "size": 200})
        check("待审清单包含 REPA-ACCEPT-22",
              find_item(pending2.get("items", []), "方案编号", "REPA-ACCEPT-22") is not None)

        s, confirm22 = request("POST", f"/api/rut-migration/repair-plans/{p22['id']}/confirm",
                               body={"actor": "续办工程师"})
        check("工程师凭 22 mm 凭据确认修补条件成功",
              s == 200 and confirm22.get("ok") and confirm22["entry"]["status"] == "已确认",
              str(confirm22)[:200])

        s, plan22_detail = request("GET", f"/api/repair/{p22['id']}")
        meta = plan22_detail.get("rut_migration", {})
        ref0 = (meta.get("references") or [{}])[0]
        check("已确认方案中仍保留 22 mm 原写法与凭据编号",
              plan22_detail.get("status") == "已确认"
              and plan22_detail.get("采用原写法") == "22 mm"
              and ref0.get("raw_text") == "22 mm" and ref0.get("mm_value") == "22"
              and str(ref0.get("credential_id", "")).startswith("CRED-RUT-"),
              str(plan22_detail)[:400])

        s, review = request("GET", "/api/rut-migration/review-list")
        review_plan = find_item(review.get("items", []), "方案编号", "REPA-ACCEPT-22")
        check("迁移待审清单视图显示该方案凭据全部有效",
              s == 200 and review_plan is not None and review_plan.get("credentials_valid") is True
              and not review_plan.get("verify_problems"))

        # ---- 阶段 7：最终回滚位终检 --------------------------------------
        print("\n[阶段7] 最终回滚位：旧入口与历史方案字段终检")
        request("POST", "/api/rut-migration/switch", body={"mode": "legacy", "reason": "验收结束保持回滚位"})
        s, final_hist = request("GET", f"/api/repair/{hist_na_id}")
        check("终检：历史方案原采用记录与字段在回滚位完整可查",
              final_hist.get("采用原写法") == "15"
              and final_hist.get("rut_migration") is None)  # 历史方案是旧格式行，未被迁移改造
        s, events = request("GET", "/api/rut-migration/events?limit=20")
        check("迁移审计事件链可查（切换/迁移/确认）", s == 200 and len(events.get("items", [])) >= 5)

    except Exception as exc:  # 脚本自身异常也算失败
        check(f"验收脚本执行异常：{exc!r}", False)
        import traceback
        traceback.print_exc()
    finally:
        server.stop()

    passed = sum(1 for _, ok, _ in CHECKS if ok)
    failed = sum(1 for _, ok, _ in CHECKS if not ok)
    print(f"\n== 验收结果：{passed} 通过 / {failed} 失败 ==")
    print(f"验收数据库与服务日志保留在：{workdir}")
    if failed:
        print("失败项：")
        for name, ok, detail in CHECKS:
            if not ok:
                print(f"  - {name} {detail}")
        return 1
    print("全部核对点通过：1.5 cm 与 15 mm 均迁移为 15 mm；裸 15 未核定且旧方案可回查；"
          "22 mm 回执中断后可按原编号找回且无重复迁移；新存储凭据可办理养护确认并保留原写法；"
          "回滚后历史方案字段完整。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
