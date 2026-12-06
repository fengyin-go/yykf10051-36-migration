"""养护方案领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

车辙单位迁移上线后，带 ``rut_migration`` 留痕的方案在执行「方案确认」时，
必须先通过车辙单位换算凭据复验（毫米值 / 完整性 / 原文可复算），
工程师据此确认修补条件；凭据失效或引用未核定读数时拒绝确认。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.store import store


class RepairService(BaseModuleService):
    MODULE = "repair"
    ENTITY = "养护方案"
    OPERATION_TERM = "方案确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["方案编号", "病害类型", "处置措施", "预估造价", "负责人", "附注"]
    REQUIRED_FIELDS = ["方案编号", "病害类型", "处置措施"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"方案确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _run_action(self, entry_id: int, action: str):
        if action == "方案确认":
            entry = store.find(self.MODULE, entry_id)
            if entry is not None and entry.get("rut_migration"):
                # 延迟导入，避免服务注册表与迁移服务之间的导入环。
                from app.services.rut_migration import migration_service

                valid, problems = migration_service.verify_plan_entry(entry)
                if not valid:
                    return None, (
                        "车辙单位换算凭据校验未通过，不能确认修补条件："
                        + "；".join(problems)
                    )
        return super()._run_action(entry_id, action)
