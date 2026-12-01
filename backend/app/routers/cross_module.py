"""跨模块协同路由：查询灾害事件影响链、物资储量检查、联动结果凭证等跨模块功能。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.services.orchestrator import (
    check_material_stock,
    get_event_impact,
    get_linkage_receipts,
    terminate_linkage_receipt,
)

router = APIRouter(prefix="/api/cross-module", tags=["跨模块协同"])


@router.get("/event-impact/{event_id}")
def read_event_impact(event_id: int) -> dict:
    """查询灾害事件对所有关联模块的影响。

    返回该灾害事件在队伍调度、物资调配、搜救跟踪、
    损失评估、恢复重建、避难场所等所有模块中的关联记录。
    """
    result = get_event_impact(event_id)
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.get("/stock-check")
def read_stock_check(
    material_name: str = Query(..., description="物资名称"),
    quantity: int = Query(..., ge=0, description="需求数量"),
) -> dict:
    """检查物资储备站储量是否满足调配需求。

    物资调配消费物资储备数据：汇总所有已启用储备站中
    匹配物资的储量总量，判断是否满足调配需求。
    """
    return check_material_stock(material_name, quantity)


@router.get("/linkage-receipts")
def read_linkage_receipts(
    source_module: str = Query(..., description="来源模块，如 disaster_event / damage"),
    source_id: int = Query(..., ge=1, description="来源记录id"),
) -> dict:
    """查询某条业务记录的联动结果凭证。

    灾害事件与损失评估共用同一份联动结果凭证：接班人可查出原办理
    已写了什么、还能继续怎样办（从调配审批还是方案动工继续）。
    """
    items = get_linkage_receipts(source_module, source_id)
    return {"items": items, "total": len(items)}


@router.post("/linkage-receipts/{receipt_id}/terminate")
def terminate_linkage_receipt_route(receipt_id: int) -> dict:
    """值班员终止仍未执行的挂起联动。

    已办部分保留、原应急单仍可追查；已终止步骤不能通过旧回包恢复。
    """
    receipt = terminate_linkage_receipt(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail="联动结果凭证不存在")
    return {"ok": True, "message": "未办联动已终止", "receipt": receipt}