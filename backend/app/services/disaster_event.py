"""灾害事件领域服务：字段、状态和动作来自业务配置，含跨模块联动。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.linkage import RECEIPT_PARTIAL, RECEIPT_TERMINATED, STEP_DONE
from app.services.orchestrator import on_disaster_event_confirmed


class DisasterEventService(BaseModuleService):
    MODULE = "disaster_event"
    ENTITY = "灾害"
    OPERATION_TERM = "确认响应"
    LIST_FIELDS = ["灾害名称", "灾害类型", "发生地点", "发生时间", "影响范围", "预警等级", "事件状态", "备注说明"]
    REQUIRED_FIELDS = ["灾害名称", "灾害类型", "发生地点"]
    STATUS_ORDER = ["草稿", "待响应", "处置中", "已解除"]
    ACTION_RULES = {"确认响应": "处置中", "升级等级": "待响应", "解除灾害": "已解除"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry, message = super().run_action(entry_id, action)
        if entry is None:
            return entry, message

        # 跨模块联动：确认响应时自动创建队伍调度和物资调配
        if action == "确认响应":
            result = on_disaster_event_confirmed(entry_id)
            triggered = result.get("triggered_deploys", 0) + result.get("triggered_allocs", 0)
            if triggered > 0:
                message += f"；同时触发了{triggered}条跨模块联动记录"
            # 联动结果凭证：只完成部分联动时不返回全部完成
            receipt = result.get("receipt") or {}
            status = receipt.get("status")
            if status == RECEIPT_PARTIAL:
                unfinished = "、".join(
                    step["label"] for step in receipt.get("steps", [])
                    if step["status"] != STEP_DONE
                )
                message += f"；联动未全部完成（{unfinished}），详见联动结果凭证"
            elif status == RECEIPT_TERMINATED:
                message += "；跨模块联动已终止，不再恢复"
        return entry, message