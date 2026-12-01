"""测试联动结果凭证：灾害事件与损失评估共用一份联动回执。

覆盖任务场景：
- 收拢前后成功消息与关联条数一致；
- 部分联动失败 / 答复中断后恢复，不重复创建下游记录；
- 接班人凭凭证核实从调配审批还是方案动工继续；
- 已办记录对应真实受理状态；
- 损失单去重规则保留；
- 值班员终止挂起联动，旧回包不能恢复已终止作业。
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.services import service_for
from app.services.linkage import (
    RECEIPT_DONE,
    RECEIPT_PARTIAL,
    RECEIPT_TERMINATED,
    STEP_DONE,
    STEP_FAILED,
    STEP_PENDING,
    STEP_TERMINATED,
)
from app.services.orchestrator import (
    get_event_impact,
    get_linkage_receipts,
    on_damage_summarized,
    on_disaster_event_confirmed,
    terminate_linkage_receipt,
)
from app.store import store

# 测试会往内存仓库追加记录；setUpModule 快照、tearDownModule 还原，
# 不影响其他测试文件对种子数据的断言。
_SNAPSHOT: dict[str, int] = {}


def setUpModule():
    _SNAPSHOT.clear()
    _SNAPSHOT.update({name: len(store.rows(name)) for name in store.module_names()})
    _SNAPSHOT["__receipts__"] = len(store.linkage_receipts())


def tearDownModule():
    for name, count in _SNAPSHOT.items():
        if name == "__receipts__":
            del store.linkage_receipts()[count:]
        else:
            del store.rows(name)[count:]


def _new_disaster_event(name: str = "联动凭证测试灾害") -> int:
    service = service_for("disaster_event")
    entry, missing = service.create_entry({
        "灾害名称": name,
        "灾害类型": "气象灾害",
        "发生地点": "测试市测试区",
    })
    assert not missing
    return int(entry["id"])


def _new_damage() -> int:
    service = service_for("damage")
    entry, missing = service.create_entry({
        "评估区域": "测试县测试镇",
        "评估对象": "居民房屋",
        "损失类型": "房屋损毁",
    })
    assert not missing
    return int(entry["id"])


def _receipt_of(source_module: str, source_id: int) -> dict:
    items = get_linkage_receipts(source_module, source_id)
    assert len(items) == 1, f"应只有一份联动凭证，实际 {len(items)} 份"
    return items[0]


class TestSharedReceiptShape(unittest.TestCase):
    """两处共用同一份联动结果凭证。"""

    def test_both_modules_use_same_receipt_shape(self):
        event_id = _new_disaster_event()
        damage_id = _new_damage()
        service_for("disaster_event").run_action(event_id, "确认响应")
        service_for("damage").run_action(damage_id, "完成汇总")

        event_receipt = _receipt_of("disaster_event", event_id)
        damage_receipt = _receipt_of("damage", damage_id)

        # 同一份凭证结构：顶层字段与步骤字段完全一致
        self.assertEqual(set(event_receipt), set(damage_receipt))
        self.assertEqual(
            set(event_receipt),
            {"id", "source_module", "source_id", "action", "status", "steps"},
        )
        event_step_keys = set(event_receipt["steps"][0])
        damage_step_keys = set(damage_receipt["steps"][0])
        self.assertEqual(event_step_keys, damage_step_keys)
        self.assertEqual(
            event_step_keys,
            {"key", "module", "label", "status", "record_id",
             "record_status", "next_action", "detail"},
        )
        self.assertEqual(event_receipt["status"], RECEIPT_DONE)
        self.assertEqual(damage_receipt["status"], RECEIPT_DONE)

        # 两份凭证落在同一个凭证表里，两个工作台打开的是同一办理事实
        receipts = store.linkage_receipts()
        ids = [r["id"] for r in receipts]
        self.assertIn(event_receipt["id"], ids)
        self.assertIn(damage_receipt["id"], ids)
        # 重复查询返回同一份凭证，不重复登记
        self.assertEqual(_receipt_of("disaster_event", event_id)["id"], event_receipt["id"])


class TestSuccessMessageUnchanged(unittest.TestCase):
    """比较收拢前后的成功消息和关联条数。"""

    def test_disaster_confirm_message_and_counts(self):
        event_id = _new_disaster_event()
        before_deploys = len(store.rows("team_deploy"))
        before_allocs = len(store.rows("material_alloc"))
        before_impact = get_event_impact(event_id)["总关联记录数"]

        entry, message = service_for("disaster_event").run_action(event_id, "确认响应")

        # 成功回执内容与收拢前一致
        self.assertEqual(message, "灾害已确认响应；同时触发了2条跨模块联动记录")
        self.assertEqual(entry["status"], "处置中")
        # 关联条数与收拢前一致：队伍调度 +1、物资调配 +1
        self.assertEqual(len(store.rows("team_deploy")), before_deploys + 1)
        self.assertEqual(len(store.rows("material_alloc")), before_allocs + 1)
        self.assertEqual(get_event_impact(event_id)["总关联记录数"], before_impact + 2)

    def test_damage_summary_message_and_counts(self):
        damage_id = _new_damage()
        before = len(store.rows("restore"))

        entry, message = service_for("damage").run_action(damage_id, "完成汇总")

        scheme_no = f"REST-AUTO-{damage_id:04d}"
        # 成功回执内容与收拢前一致
        self.assertEqual(message, f"损失单已完成汇总；已自动创建恢复重建方案（编号{scheme_no}）")
        self.assertEqual(entry["status"], "已汇总")
        self.assertEqual(len(store.rows("restore")), before + 1)
        new_restore = store.rows("restore")[-1]
        self.assertEqual(new_restore["damage_id"], damage_id)
        self.assertEqual(new_restore["方案编号"], scheme_no)

    def test_damage_dedup_message_unchanged(self):
        """损失单已有关联方案时仍不可新建第二份，回执措辞不变。"""
        before = len(store.rows("restore"))
        _entry, message = service_for("damage").run_action(1, "完成汇总")
        self.assertEqual(message, "损失单已完成汇总；已存在关联恢复重建方案（id=1）")
        self.assertEqual(len(store.rows("restore")), before)


class TestInterruptAndResume(unittest.TestCase):
    """第一次回执中断后恢复：查出原办理已写了什么，还能继续怎样办。"""

    def test_resume_after_interrupted_reply(self):
        event_id = _new_disaster_event()
        before_deploys = len(store.rows("team_deploy"))
        before_allocs = len(store.rows("material_alloc"))

        # 第一次办理：队伍调度已写入，物资调配前答复中断
        def _crash(event):
            raise KeyboardInterrupt("答复中断")

        with patch("app.services.orchestrator._create_material_alloc", side_effect=_crash):
            with self.assertRaises(KeyboardInterrupt):
                service_for("disaster_event").run_action(event_id, "确认响应")

        # 中断后凭证仍在：能查出原办理已写了什么
        self.assertEqual(len(store.rows("team_deploy")), before_deploys + 1)
        self.assertEqual(len(store.rows("material_alloc")), before_allocs)
        receipt = _receipt_of("disaster_event", event_id)
        self.assertEqual(receipt["status"], RECEIPT_PARTIAL)
        steps = {s["key"]: s for s in receipt["steps"]}
        self.assertEqual(steps["team_deploy"]["status"], STEP_DONE)
        self.assertEqual(steps["material_alloc"]["status"], STEP_PENDING)
        # 还能继续怎样办：已办步骤去下游模块办理，挂起步骤恢复原办理动作
        self.assertEqual(steps["team_deploy"]["next_action"], "确认出动")
        self.assertEqual(steps["material_alloc"]["next_action"], "确认响应")

        # 恢复办理：现有确认入口不重复创建下游记录
        entry, message = service_for("disaster_event").run_action(event_id, "确认响应")
        self.assertEqual(len(store.rows("team_deploy")), before_deploys + 1)
        self.assertEqual(len(store.rows("material_alloc")), before_allocs + 1)
        self.assertEqual(message, "灾害已确认响应；同时触发了2条跨模块联动记录")
        self.assertEqual(_receipt_of("disaster_event", event_id)["status"], RECEIPT_DONE)

    def test_resume_after_partial_failure(self):
        event_id = _new_disaster_event()
        before_deploys = len(store.rows("team_deploy"))
        before_allocs = len(store.rows("material_alloc"))

        def _boom(event):
            raise RuntimeError("调配通道异常")

        with patch("app.services.orchestrator._create_material_alloc", side_effect=_boom):
            entry, message = service_for("disaster_event").run_action(event_id, "确认响应")

        # 只完成部分联动时不能返回全部完成
        self.assertIn("同时触发了1条跨模块联动记录", message)
        self.assertNotIn("同时触发了2条", message)
        self.assertIn("联动未全部完成（物资调配）", message)
        receipt = _receipt_of("disaster_event", event_id)
        self.assertEqual(receipt["status"], RECEIPT_PARTIAL)
        steps = {s["key"]: s for s in receipt["steps"]}
        self.assertEqual(steps["material_alloc"]["status"], STEP_FAILED)
        self.assertIn("调配通道异常", steps["material_alloc"]["detail"])

        # 恢复后失败步骤重试成功，不重复创建队伍调度
        _entry, message = service_for("disaster_event").run_action(event_id, "确认响应")
        self.assertEqual(len(store.rows("team_deploy")), before_deploys + 1)
        self.assertEqual(len(store.rows("material_alloc")), before_allocs + 1)
        self.assertEqual(message, "灾害已确认响应；同时触发了2条跨模块联动记录")
        self.assertEqual(_receipt_of("disaster_event", event_id)["status"], RECEIPT_DONE)

    def test_damage_resume_after_failure(self):
        damage_id = _new_damage()
        before = len(store.rows("restore"))

        def _boom(damage):
            raise RuntimeError("方案库不可达")

        with patch("app.services.orchestrator._create_restore", side_effect=_boom):
            _entry, message = service_for("damage").run_action(damage_id, "完成汇总")
        self.assertIn("恢复重建联动失败", message)
        self.assertEqual(len(store.rows("restore")), before)

        # 恢复后完成联动，且再次办理命中去重、不新建第二份
        _entry, message = service_for("damage").run_action(damage_id, "完成汇总")
        self.assertEqual(len(store.rows("restore")), before + 1)
        self.assertIn("已自动创建恢复重建方案", message)
        restore_id = store.rows("restore")[-1]["id"]
        _entry, message = service_for("damage").run_action(damage_id, "完成汇总")
        self.assertEqual(len(store.rows("restore")), before + 1)
        self.assertEqual(message, f"损失单已完成汇总；已存在关联恢复重建方案（id={restore_id}）")


class TestSuccessorHandoff(unittest.TestCase):
    """接班人核实该从调配审批还是方案动工继续。"""

    def test_receipt_points_to_downstream_actions(self):
        event_id = _new_disaster_event()
        damage_id = _new_damage()
        service_for("disaster_event").run_action(event_id, "确认响应")
        service_for("damage").run_action(damage_id, "完成汇总")

        event_steps = {s["key"]: s for s in _receipt_of("disaster_event", event_id)["steps"]}
        self.assertEqual(event_steps["material_alloc"]["next_action"], "审批调配")
        damage_steps = {s["key"]: s for s in _receipt_of("damage", damage_id)["steps"]}
        self.assertEqual(damage_steps["restore"]["next_action"], "审批动工")

    def test_receipt_reflects_real_acceptance_status(self):
        """相关模块搜索到已办记录对应真实的受理状态。"""
        event_id = _new_disaster_event()
        damage_id = _new_damage()
        service_for("disaster_event").run_action(event_id, "确认响应")
        service_for("damage").run_action(damage_id, "完成汇总")

        # 物资调配、恢复重建沿各自已有的办理动作推进
        alloc_id = next(
            s["record_id"] for s in _receipt_of("disaster_event", event_id)["steps"]
            if s["key"] == "material_alloc"
        )
        restore_id = _receipt_of("damage", damage_id)["steps"][0]["record_id"]
        service_for("material_alloc").run_action(alloc_id, "审批调配")
        service_for("restore").run_action(restore_id, "审批动工")

        # 凭证视图如实反映下游记录的真实受理状态
        alloc_step = next(
            s for s in _receipt_of("disaster_event", event_id)["steps"]
            if s["key"] == "material_alloc"
        )
        self.assertEqual(alloc_step["record_status"], "运输中")
        restore_step = _receipt_of("damage", damage_id)["steps"][0]
        self.assertEqual(restore_step["record_status"], "施工中")
        # 与相关模块各自查到的记录是同一条
        self.assertEqual(store.find("material_alloc", alloc_id)["status"], "运输中")
        self.assertEqual(store.find("restore", restore_id)["status"], "施工中")


class TestTerminatePendingLinkage(unittest.TestCase):
    """值班员终止仍未执行的挂起联动。"""

    def test_terminate_pending_step(self):
        event_id = _new_disaster_event()
        before_deploys = len(store.rows("team_deploy"))
        before_allocs = len(store.rows("material_alloc"))

        # 办理中断：队伍调度已办，物资调配挂起
        def _crash(event):
            raise KeyboardInterrupt("答复中断")

        with patch("app.services.orchestrator._create_material_alloc", side_effect=_crash):
            with self.assertRaises(KeyboardInterrupt):
                service_for("disaster_event").run_action(event_id, "确认响应")

        receipt = _receipt_of("disaster_event", event_id)
        terminated = terminate_linkage_receipt(receipt["id"])
        self.assertIsNotNone(terminated)
        steps = {s["key"]: s for s in terminated["steps"]}
        self.assertEqual(steps["team_deploy"]["status"], STEP_DONE)
        self.assertEqual(steps["material_alloc"]["status"], STEP_TERMINATED)
        self.assertIsNone(steps["material_alloc"]["next_action"])

        # 旧回包不能恢复已终止的作业：再次办理不再创建物资调配单
        _entry, message = service_for("disaster_event").run_action(event_id, "确认响应")
        self.assertEqual(len(store.rows("team_deploy")), before_deploys + 1)
        self.assertEqual(len(store.rows("material_alloc")), before_allocs)
        self.assertIn("联动未全部完成（物资调配）", message)

        # 原应急单仍可追查：影响链与凭证都查得到
        impact = get_event_impact(event_id)
        self.assertNotIn("error", impact)
        self.assertEqual(impact["总关联记录数"], 1)
        kept = _receipt_of("disaster_event", event_id)
        self.assertEqual(kept["id"], receipt["id"])
        kept_steps = {s["key"]: s for s in kept["steps"]}
        self.assertEqual(kept_steps["material_alloc"]["status"], STEP_TERMINATED)

    def test_terminate_all_pending_then_receipt_closed(self):
        event_id = _new_disaster_event()
        before_deploys = len(store.rows("team_deploy"))
        before_allocs = len(store.rows("material_alloc"))

        # 第一步就中断：两个联动都挂起
        def _crash(event):
            raise KeyboardInterrupt("答复中断")

        with patch("app.services.orchestrator._create_team_deploy", side_effect=_crash):
            with self.assertRaises(KeyboardInterrupt):
                service_for("disaster_event").run_action(event_id, "确认响应")

        receipt = _receipt_of("disaster_event", event_id)
        self.assertTrue(all(s["status"] == STEP_PENDING for s in receipt["steps"]))

        terminated = terminate_linkage_receipt(receipt["id"])
        self.assertEqual(terminated["status"], RECEIPT_TERMINATED)

        # 旧回包不能恢复已终止的作业
        _entry, message = service_for("disaster_event").run_action(event_id, "确认响应")
        self.assertEqual(len(store.rows("team_deploy")), before_deploys)
        self.assertEqual(len(store.rows("material_alloc")), before_allocs)
        self.assertIn("跨模块联动已终止", message)
        self.assertEqual(_receipt_of("disaster_event", event_id)["status"], RECEIPT_TERMINATED)

    def test_terminate_damage_linkage(self):
        damage_id = _new_damage()
        before = len(store.rows("restore"))

        def _boom(damage):
            raise RuntimeError("方案库不可达")

        with patch("app.services.orchestrator._create_restore", side_effect=_boom):
            service_for("damage").run_action(damage_id, "完成汇总")

        receipt = _receipt_of("damage", damage_id)
        terminated = terminate_linkage_receipt(receipt["id"])
        self.assertEqual(terminated["status"], RECEIPT_TERMINATED)
        self.assertEqual(terminated["steps"][0]["status"], STEP_TERMINATED)

        # 终止后恢复重建联动不再创建方案
        _entry, message = service_for("damage").run_action(damage_id, "完成汇总")
        self.assertEqual(len(store.rows("restore")), before)
        self.assertIn("恢复重建联动已终止", message)

    def test_terminate_nonexistent_receipt(self):
        self.assertIsNone(terminate_linkage_receipt(999999))

    def test_done_receipt_not_affected_by_terminate(self):
        damage_id = _new_damage()
        service_for("damage").run_action(damage_id, "完成汇总")
        receipt = _receipt_of("damage", damage_id)
        terminated = terminate_linkage_receipt(receipt["id"])
        # 已办步骤保留，凭证仍是全部完成
        self.assertEqual(terminated["status"], RECEIPT_DONE)
        self.assertEqual(terminated["steps"][0]["status"], STEP_DONE)


class TestOrchestratorResultCompatibility(unittest.TestCase):
    """编排函数返回键保持兼容，供既有调用方与测试使用。"""

    def test_disaster_result_keys(self):
        event_id = _new_disaster_event()
        result = on_disaster_event_confirmed(event_id)
        self.assertEqual(result["triggered_deploys"], 1)
        self.assertEqual(result["triggered_allocs"], 1)
        self.assertEqual(result["receipt"]["status"], RECEIPT_DONE)

    def test_damage_result_keys(self):
        damage_id = _new_damage()
        result = on_damage_summarized(damage_id)
        self.assertEqual(result["created_restore"], 1)
        self.assertEqual(result["方案编号"], f"REST-AUTO-{damage_id:04d}")
        self.assertEqual(result["restore_id"], store.rows("restore")[-1]["id"])
        # 再次触发：去重规则保留，不新建第二份
        before = len(store.rows("restore"))
        again = on_damage_summarized(damage_id)
        self.assertEqual(again["created_restore"], 0)
        self.assertEqual(again["message"], f"已存在关联恢复重建方案（id={result['restore_id']}）")
        self.assertEqual(len(store.rows("restore")), before)

    def test_nonexistent_sources(self):
        self.assertIn("error", on_disaster_event_confirmed(999999))
        self.assertIn("error", on_damage_summarized(999999))


if __name__ == "__main__":
    unittest.main()
