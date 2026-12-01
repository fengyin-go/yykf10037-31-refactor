"""损失评估领域服务：字段、状态和动作来自业务配置，含跨模块联动。

数据流：损失评估 完成汇总 → 驱动恢复重建方案创建
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.orchestrator import on_damage_summarized


class DamageService(BaseModuleService):
    MODULE = "damage"
    ENTITY = "损失单"
    OPERATION_TERM = "采集上报"
    LIST_FIELDS = ["评估区域", "评估对象", "损失类型", "损失程度", "评估人员", "评估日期", "评估状态", "备注说明"]
    REQUIRED_FIELDS = ["评估区域", "评估对象", "损失类型"]
    STATUS_ORDER = ["草稿", "待上报", "已评估", "已汇总"]
    ACTION_RULES = {"采集上报": "已评估", "补充取证": "待上报", "完成汇总": "已汇总"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry, message = super().run_action(entry_id, action)
        if entry is None:
            return entry, message

        # 跨模块联动：完成汇总时自动创建恢复重建方案
        if action == "完成汇总":
            result = on_damage_summarized(entry_id)
            created = result.get("created_restore", 0)
            if created:
                message += f"；已自动创建恢复重建方案（编号{result.get('方案编号', '')}）"
            else:
                message += f"；{result.get('message', '已存在关联恢复方案')}"
        return entry, message