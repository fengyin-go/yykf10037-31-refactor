"""联动结果凭证：灾害事件与损失评估共用的跨模块联动回执。

一次办理（确认响应 / 完成汇总）会触发若干下游联动。两处不再各写一份
办理结果，而是共用本模块的同一份凭证说明"已经办成什么"：

- 逐步落库：每办完一步就刷新凭证，答复中断后凭证仍在，接班人可查出
  原办理已写了什么、还能继续怎样办；
- 幂等恢复：恢复办理时已办步骤跳过，现有确认和审批入口不会为此重复
  创建下游记录；
- 如实汇总：只完成部分联动时凭证状态为部分完成，不返回全部完成；
- 可终止：值班员可终止仍未执行的挂起联动，此后旧回包不能恢复已终止
  的作业，原应急单仍可凭留存的凭证追查。
"""
from __future__ import annotations

from typing import Any

from app.store import store

# 步骤状态
STEP_PENDING = "挂起"
STEP_DONE = "已办"
STEP_FAILED = "失败"
STEP_TERMINATED = "已终止"

# 凭证整体状态
RECEIPT_DONE = "全部完成"
RECEIPT_PARTIAL = "部分完成"
RECEIPT_TERMINATED = "已终止"


def _receipts() -> list[dict[str, Any]]:
    return store.linkage_receipts()


def _next_receipt_id() -> int:
    return max((int(r.get("id", 0)) for r in _receipts()), default=0) + 1


def find_receipt(source_module: str, source_id: int, action: str) -> dict[str, Any] | None:
    """按办理来源（模块 + 记录 + 动作）查找已落库的联动凭证。"""
    for receipt in _receipts():
        if (
            receipt.get("source_module") == source_module
            and receipt.get("source_id") == source_id
            and receipt.get("action") == action
        ):
            return receipt
    return None


def _refresh_status(receipt: dict[str, Any]) -> None:
    """按各步骤状态汇总凭证整体状态，只完成部分联动时不报全部完成。"""
    statuses = [step["status"] for step in receipt["steps"]]
    if all(status == STEP_DONE for status in statuses):
        receipt["status"] = RECEIPT_DONE
    elif all(status == STEP_TERMINATED for status in statuses):
        receipt["status"] = RECEIPT_TERMINATED
    else:
        receipt["status"] = RECEIPT_PARTIAL


def run_linkage(
    *,
    source_module: str,
    source_id: int,
    action: str,
    step_specs: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """执行一次办理的跨模块联动，返回（联动凭证，本次新执行的步骤结果）。

    首次办理创建凭证并逐步执行；已有凭证时恢复办理：已办步骤跳过
    （不重复创建下游记录），挂起/失败步骤继续执行；已终止步骤保持
    终止，旧回包不能恢复已终止的作业。单项联动失败只标记该步骤，
    不拖垮整份凭证。
    """
    receipt = find_receipt(source_module, source_id, action)
    if receipt is None:
        receipt = {
            "id": _next_receipt_id(),
            "source_module": source_module,
            "source_id": source_id,
            "action": action,
            "status": RECEIPT_PARTIAL,
            "steps": [
                {
                    "key": spec["key"],
                    "module": spec["module"],
                    "label": spec["label"],
                    "next_action": spec.get("next_action"),
                    "status": STEP_PENDING,
                    "record_id": None,
                    "detail": "",
                }
                for spec in step_specs
            ],
        }
        _receipts().append(receipt)

    specs_by_key = {spec["key"]: spec for spec in step_specs}
    ran: dict[str, dict[str, Any]] = {}
    for step in receipt["steps"]:
        if step["status"] in (STEP_DONE, STEP_TERMINATED):
            continue
        spec = specs_by_key.get(step["key"])
        if spec is None:
            continue
        try:
            outcome = spec["execute"]()
        except Exception as exc:  # 单项联动失败不拖垮整份凭证
            step["status"] = STEP_FAILED
            step["detail"] = f"{step['label']}联动失败：{exc}"
            _refresh_status(receipt)
            continue
        step["status"] = STEP_DONE
        step["record_id"] = outcome.get("record_id")
        step["detail"] = outcome.get("detail", "")
        ran[step["key"]] = outcome
        _refresh_status(receipt)
    _refresh_status(receipt)
    return receipt, ran


def receipt_view(receipt: dict[str, Any]) -> dict[str, Any]:
    """凭证的对外视图：已办成什么、下游记录真实受理状态、还能继续怎样办。"""
    steps = []
    for step in receipt["steps"]:
        record = (
            store.find(step["module"], int(step["record_id"]))
            if step.get("record_id") is not None
            else None
        )
        if step["status"] == STEP_DONE:
            continue_with = step.get("next_action")  # 去下游模块继续办理
        elif step["status"] in (STEP_PENDING, STEP_FAILED):
            continue_with = receipt["action"]  # 恢复原办理动作
        else:
            continue_with = None  # 已终止不可恢复
        steps.append(
            {
                "key": step["key"],
                "module": step["module"],
                "label": step["label"],
                "status": step["status"],
                "record_id": step.get("record_id"),
                "record_status": record.get("status") if record else None,
                "next_action": continue_with,
                "detail": step.get("detail", ""),
            }
        )
    return {
        "id": receipt["id"],
        "source_module": receipt["source_module"],
        "source_id": receipt["source_id"],
        "action": receipt["action"],
        "status": receipt["status"],
        "steps": steps,
    }


def receipts_for(source_module: str, source_id: int) -> list[dict[str, Any]]:
    """查出某条业务记录的全部联动凭证（两个工作台看到的是同一份办理事实）。"""
    return [
        receipt_view(receipt)
        for receipt in _receipts()
        if receipt.get("source_module") == source_module
        and receipt.get("source_id") == source_id
    ]


def terminate_receipt(receipt_id: int) -> dict[str, Any] | None:
    """终止仍未执行的挂起联动：挂起/失败步骤标记为已终止。

    已办步骤与凭证本身保留，原应急单仍可追查；已终止步骤不再被恢复
    办理，旧回包不能恢复已终止的作业。
    """
    receipt = next(
        (r for r in _receipts() if int(r.get("id", 0)) == receipt_id),
        None,
    )
    if receipt is None:
        return None
    for step in receipt["steps"]:
        if step["status"] in (STEP_PENDING, STEP_FAILED):
            step["status"] = STEP_TERMINATED
            note = "值班员已终止未办联动"
            step["detail"] = f"{step['detail']}；{note}" if step.get("detail") else note
    _refresh_status(receipt)
    return receipt_view(receipt)
