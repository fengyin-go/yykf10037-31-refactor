"""跨模块协同编排：灾害事件触发队伍调度、物资调配等联动。

数据流：
- 灾害事件 确认响应 → 自动关联 队伍调度、物资调配
- 损失评估 完成汇总 → 驱动 恢复重建 方案创建
- 预警发布 已发布 → 影响 避难场所 启用状态
- 物资调配 消费物资储备储量数据

灾害事件与损失评估的联动结果统一写入 linkage 模块的联动结果凭证：
两处共用同一份凭证说明已经办成什么，支持中断恢复、部分失败如实
返回与终止挂起联动；物资调配、恢复重建仍沿各自已有的办理动作
（审批调配 / 审批动工等）核对真实结果。
"""
from __future__ import annotations

from typing import Any

from app.services.linkage import (
    STEP_DONE,
    STEP_TERMINATED,
    receipt_view,
    receipts_for,
    run_linkage,
    terminate_receipt,
)
from app.store import store


def _next_id(module: str) -> int:
    rows = store.rows(module)
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def _create_team_deploy(event: dict[str, Any]) -> dict[str, Any]:
    """联动步骤：为灾害事件创建关联的队伍调度单。"""
    deploy_id = _next_id("team_deploy")
    deploy = {
        "id": deploy_id,
        "disaster_event_id": event["id"],
        "队伍名称": f"应急响应队-{event.get('灾害名称', '')}",
        "出动人数": 30,
        "装备清单": "标准应急救援装备",
        "出动时间": event.get("发生时间", ""),
        "目标区域": event.get("发生地点", ""),
        "负责人": "自动调度",
        "调度状态": "草稿",
        "status": "草稿",
        "pending": True,
        "abnormal": False,
    }
    store.rows("team_deploy").append(deploy)
    return {
        "record_id": deploy_id,
        "created": True,
        "detail": f"已创建队伍调度单（id={deploy_id}）",
    }


def _create_material_alloc(event: dict[str, Any]) -> dict[str, Any]:
    """联动步骤：为灾害事件创建关联的物资调配单。"""
    alloc_id = _next_id("material_alloc")
    alloc = {
        "id": alloc_id,
        "disaster_event_id": event["id"],
        "物资名称": "应急物资包",
        "调配数量": 500,
        "来源站点": "就近储备站",
        "目标地点": event.get("发生地点", ""),
        "调配时间": event.get("发生时间", ""),
        "接收单位": "应急管理局",
        "调配状态": "草稿",
        "status": "草稿",
        "pending": True,
        "abnormal": False,
    }
    store.rows("material_alloc").append(alloc)
    return {
        "record_id": alloc_id,
        "created": True,
        "detail": f"已创建物资调配单（id={alloc_id}）",
    }


def _create_restore(damage: dict[str, Any]) -> dict[str, Any]:
    """联动步骤：为损失单创建恢复重建方案。

    保留原有去重规则：损失单已有关联方案时不新建第二份。
    """
    damage_id = damage["id"]
    existing = [r for r in store.rows("restore") if r.get("damage_id") == damage_id]
    if existing:
        return {
            "record_id": existing[0]["id"],
            "created": False,
            "detail": f"已存在关联恢复重建方案（id={existing[0]['id']}）",
        }

    scheme_no = f"REST-AUTO-{damage_id:04d}"
    restore_id = _next_id("restore")
    restore = {
        "id": restore_id,
        "disaster_event_id": damage.get("disaster_event_id"),
        "damage_id": damage_id,
        "方案编号": scheme_no,
        "重建区域": damage.get("评估区域", ""),
        "重建内容": f"修复{damage.get('评估对象', '受灾')}的{damage.get('损失类型', '基础设施')}",
        "预计周期": "3个月",
        "责任人": "自动分配",
        "实施情况": "方案待审批",
        "方案状态": "草稿",
        "status": "草稿",
        "pending": True,
        "abnormal": False,
    }
    store.rows("restore").append(restore)
    return {
        "record_id": restore_id,
        "created": True,
        "detail": f"已自动创建恢复重建方案（编号{scheme_no}）",
    }


def on_disaster_event_confirmed(event_id: int) -> dict[str, Any]:
    """灾害事件确认响应后的跨模块联动。

    1. 创建关联的队伍调度单
    2. 创建关联的物资调配单

    联动结果写入共享凭证：中断后恢复不重复创建，部分失败如实返回。
    """
    event = store.find("disaster_event", event_id)
    if event is None:
        return {"triggered_deploys": 0, "triggered_allocs": 0, "error": "灾害事件不存在"}

    receipt, _ran = run_linkage(
        source_module="disaster_event",
        source_id=event_id,
        action="确认响应",
        step_specs=[
            {
                "key": "team_deploy",
                "module": "team_deploy",
                "label": "队伍调度",
                "next_action": "确认出动",
                "execute": lambda: _create_team_deploy(event),
            },
            {
                "key": "material_alloc",
                "module": "material_alloc",
                "label": "物资调配",
                "next_action": "审批调配",
                "execute": lambda: _create_material_alloc(event),
            },
        ],
    )
    steps = {step["key"]: step for step in receipt["steps"]}
    return {
        "triggered_deploys": 1 if steps["team_deploy"]["status"] == STEP_DONE else 0,
        "triggered_allocs": 1 if steps["material_alloc"]["status"] == STEP_DONE else 0,
        "receipt": receipt_view(receipt),
    }


def on_damage_summarized(damage_id: int) -> dict[str, Any]:
    """损失评估完成汇总后驱动恢复重建方案创建。

    基于损失评估的区域和类型自动创建对应的恢复重建方案；
    损失单已有关联方案时不新建第二份（保留原有去重规则）。
    """
    damage = store.find("damage", damage_id)
    if damage is None:
        return {"created_restore": 0, "error": "损失单不存在"}

    receipt, ran = run_linkage(
        source_module="damage",
        source_id=damage_id,
        action="完成汇总",
        step_specs=[
            {
                "key": "restore",
                "module": "restore",
                "label": "恢复重建",
                "next_action": "审批动工",
                "execute": lambda: _create_restore(damage),
            },
        ],
    )
    step = receipt["steps"][0]
    result: dict[str, Any] = {"created_restore": 0, "receipt": receipt_view(receipt)}
    just_ran = ran.get("restore")
    if just_ran and just_ran.get("created"):
        restore = store.find("restore", int(just_ran["record_id"]))
        result.update(
            {
                "created_restore": 1,
                "restore_id": just_ran["record_id"],
                "方案编号": (restore or {}).get("方案编号", ""),
            }
        )
    elif step["status"] == STEP_DONE:
        # 本次未新创建：损失单已有关联方案（去重规则）或此前办理已写入
        result["message"] = f"已存在关联恢复重建方案（id={step['record_id']}）"
    elif step["status"] == STEP_TERMINATED:
        result["message"] = "恢复重建联动已终止，不再创建方案"
    else:
        result["message"] = step.get("detail") or "恢复重建联动未办结"
    return result


def get_linkage_receipts(source_module: str, source_id: int) -> list[dict[str, Any]]:
    """查出某条业务记录的联动办理事实：已写了什么、还能继续怎样办。"""
    return receipts_for(source_module, source_id)


def terminate_linkage_receipt(receipt_id: int) -> dict[str, Any] | None:
    """值班员终止仍未执行的挂起联动；已终止步骤不能通过旧回包恢复。"""
    return terminate_receipt(receipt_id)


def on_warning_published(warning_id: int) -> dict[str, Any]:
    """预警发布后影响避难场所启用状态。

    找到同灾害事件的避难场所，将其状态从草稿推进为待准备。
    """
    warning = store.find("warning", warning_id)
    if warning is None:
        return {"affected_shelters": 0, "error": "预警不存在"}

    disaster_id = warning.get("disaster_event_id")
    if disaster_id is None:
        return {"affected_shelters": 0, "error": "预警未关联灾害事件"}

    affected = 0
    for shelter in store.rows("shelter"):
        if shelter.get("disaster_event_id") == disaster_id and shelter.get("status") == "草稿":
            shelter["status"] = "待准备"
            shelter["pending"] = True
            shelter["warning_id"] = warning_id
            affected += 1

    return {"affected_shelters": affected, "预警编号": warning.get("预警编号")}


def check_material_stock(material_name: str, quantity: int) -> dict[str, Any]:
    """检查物资储备站储量是否满足调配需求。

    物资调配消费物资储备数据：计算可用储量总和。
    """
    available = 0
    stations = []
    for station in store.rows("supply_station"):
        if station.get("status") == "已启用" and material_name and material_name in str(station.get("物资品类", "")):
            stock = int(station.get("现存数量", 0))
            available += stock
            stations.append({
                "站点名称": station.get("站点名称"),
                "现存数量": stock,
            })

    sufficient = available >= quantity
    return {
        "请求数量": quantity,
        "可用储量": available,
        "是否充足": sufficient,
        "匹配站点": stations,
        "短缺数量": max(0, quantity - available) if not sufficient else 0,
    }


def get_event_impact(event_id: int) -> dict[str, Any]:
    """查询灾害事件对整个系统的影响范围。

    返回所有关联模块的数据摘要：队伍调度、物资调配、搜救跟踪、
    损失评估、恢复重建等。
    """
    event = store.find("disaster_event", event_id)
    if event is None:
        return {"error": "灾害事件不存在"}

    modules = [
        ("team_deploy", "队伍调度", "队伍名称"),
        ("material_alloc", "物资调配", "物资名称"),
        ("search_rescue", "搜救跟踪", "搜救区域"),
        ("first_aid", "医疗救治", "伤者姓名"),
        ("comm_tower", "通信保障", "站点位置"),
        ("affiliate", "灾民安置", "安置点名称"),
        ("damage", "损失评估", "评估区域"),
        ("restore", "恢复重建", "重建区域"),
        ("volunteer", "志愿者调配", "姓名"),
        ("warning", "预警发布", "预警类型"),
        ("patrol", "区域巡逻", "巡逻区域"),
        ("donation", "社会捐赠", "捐赠方"),
        ("shelter", "避难场所", "场所名称"),
        ("transport", "交通调度", "车辆编号"),
        ("aftermath", "善后工作", "涉及家庭"),
        ("training", "演练管理", "演练主题"),
        ("tech_support", "技术支撑", "技术类型"),
        ("liaison", "对外联络", "联络对象"),
    ]

    result: dict[str, Any] = {
        "灾害事件": event.get("灾害名称"),
        "事件状态": event.get("status"),
        "发生地点": event.get("发生地点"),
        "影响范围": event.get("影响范围"),
        "关联模块": [],
    }

    for module_key, module_name, label_field in modules:
        related = []
        for row in store.rows(module_key):
            if row.get("disaster_event_id") == event_id:
                related.append({
                    "id": row.get("id"),
                    "模块": module_name,
                    "标识": row.get(label_field),
                    "状态": row.get("status"),
                    "待处理": row.get("pending"),
                    "异常": row.get("abnormal"),
                })
        if related:
            result["关联模块"].append({
                "module": module_name,
                "count": len(related),
                "entries": related,
            })

    result["总关联记录数"] = sum(m["count"] for m in result["关联模块"])
    return result