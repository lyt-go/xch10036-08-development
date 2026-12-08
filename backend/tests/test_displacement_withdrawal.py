"""位移复核撤回链路测试。

覆盖业务要求：
- 撤回单带复核依据和去向，只撤回本测点本轮已签结果，隔壁测点继续有效；
- 撤回结论落入报告待审清单，审稿员发布时可查明材料发布资格；
- 发布请求与撤回同时提交时两边都有可核对的办理去向；
- 网络中断后凭原撤回单重试，只记一次；
- X-5 场景：正式撤回已返回但待审清单变更失败，原材料仍在可选列表，
  从旧待审表点发布必须拒绝 X-5 带稿签发，另一测点仍可独立办理；
- 已签历史从原回执可追查，待确认结果不能当成正式依据。

种子数据对应关系：
- X-5 测点 = DISP-002（SENS-006，黄河大桥，阈值告警，本轮已签），
  WDRAW-002 已退回但清单变更失败，WDRAW-003 为网络中断后的待确认重试单；
- X-6 测点 = DISP-001（SENS-003，珠江跨海大桥，已核对），无撤回，按独立范围有效；
- DISP-003（SENS-003，已采集，未签）用于验证不能撤回未签结果；
- REPO-002 是待审核报告，撤回确认时应建立待审清单关联。
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
tmpdir = tempfile.mkdtemp(prefix="test_withdrawal_db_")
os.environ["WORKBENCH_DB"] = os.path.join(tmpdir, "workbench.sqlite3")

from app.store import store
from app.services.displacement_withdrawal import DisplacementWithdrawalService
from app.services.report_generate import ReportGenerateService

X5_POINT = "DISP-002"   # 黄河大桥，本轮已签，正式撤回 + 清单变更失败
X6_POINT = "DISP-001"   # 珠江跨海大桥，隔壁测点，无撤回
UNSIGNED_POINT = "DISP-003"  # 已采集未签字


def _reset_runtime_withdrawals():
    """删除测试运行中新建的撤回单（种子 id 1-4 保留），避免用例间相互污染。"""
    with store.edit("displacement_withdrawal"):
        rows = store.rows("displacement_withdrawal")
        rows[:] = [row for row in rows if row["id"] <= 4]


class TestWithdrawalTicketLifecycle:
    def setup_method(self):
        _reset_runtime_withdrawals()
        self.service = DisplacementWithdrawalService()

    def test_withdraw_only_signed_result_of_same_point(self):
        """只能撤回本测点本轮已签结果；未签测点被驳回，隔壁测点不受影响。"""
        # DISP-003 还是"已采集"，没有本轮签字，撤回必须驳回。
        entry, msg = self.service.submit_withdrawal({
            "撤回单编号": "WDRAW-T1",
            "测点编号": UNSIGNED_POINT,
            "复核依据": "不存在的签字回执",
            "撤回去向": "报告待审清单",
            "复核人": "钱工",
        })
        assert entry is not None and entry["status"] == "已驳回"
        assert "已签" in msg
        # 隔壁测点的复核结果原样有效。
        neighbor = store.find_by_field("displacement_data", "记录编号", X6_POINT)
        assert neighbor["status"] == "已核对"

        # 已签的 X-5 可以登记撤回，且只点名本测点。
        entry, msg = self.service.submit_withdrawal({
            "撤回单编号": "WDRAW-T2",
            "测点编号": X5_POINT,
            "复核依据": "X-5 本轮位移复核签字回执",
            "撤回去向": "报告待审清单",
            "复核人": "钱工",
        })
        assert entry is not None and entry["status"] == "待确认"
        assert X5_POINT in msg
        neighbor = store.find_by_field("displacement_data", "记录编号", X6_POINT)
        assert neighbor["status"] == "已核对", "隔壁测点 X-6 的复核必须继续有效"

    def test_retry_with_same_ticket_is_idempotent(self):
        """网络中断后用原撤回单重试，只登记一次、只办一次。"""
        values = {
            "撤回单编号": "WDRAW-IDEMPOTENT",
            "测点编号": X5_POINT,
            "复核依据": "X-5 本轮位移复核签字回执",
            "撤回去向": "报告待审清单",
            "复核人": "钱工",
        }
        first, _ = self.service.submit_withdrawal(values)
        assert first is not None
        before = len(store.rows("displacement_withdrawal"))

        # 模拟网络中断后的重试：同编号再交一次。
        second, msg2 = self.service.submit_withdrawal(values)
        after = len(store.rows("displacement_withdrawal"))
        assert after == before, "重试不得产生第二张撤回单"
        assert second["id"] == first["id"]
        assert "不重复办理" in msg2

        # 确认后再次确认（重发撤回）也只处理一次。
        confirmed, _ = self.service.confirm_withdrawal(first["id"])
        assert confirmed["status"] == "已退回"
        again, msg = self.service.confirm_withdrawal(first["id"])
        assert again["id"] == first["id"]
        assert "无需重复办理" in msg

    def test_confirm_withdrawal_lands_in_report_pending_list(self):
        """确认撤回后结论落入同桥报告待审清单，可通过跨模块关联核对去向。"""
        reports = ReportGenerateService()
        # 先准备一份黄河桥待审报告（DISP-002 属黄河桥），并确认长江桥待审报告不会被挂连。
        yellow, _ = reports.create_entry({
            "报告编号": "REPO-LINK-Y",
            "对应桥梁": "黄河大桥",
            "报告类型": "专项复核报告",
        })
        reports.run_action(yellow["id"], "提交审核")

        entry, _ = self.service.submit_withdrawal({
            "撤回单编号": "WDRAW-LINK",
            "测点编号": X5_POINT,
            "复核依据": "X-5 本轮位移复核签字回执",
            "撤回去向": "报告待审清单",
            "复核人": "钱工",
        })
        confirmed, msg = self.service.confirm_withdrawal(entry["id"])
        assert confirmed["status"] == "已退回"
        assert confirmed["清单变更结果"] == "变更成功"
        assert "报告待审清单" in msg

        refs = store.get_cross_refs("displacement_withdrawal", entry["id"])
        pending_refs = [
            r for r in refs["outgoing"]
            if r["module"] == "report_generate" and r["ref_type"] == "withdrawal_to_report_pending"
        ]
        assert pending_refs, "撤回结论必须关联到报告待审清单中的待审报告"
        linked_ids = {r["id"] for r in pending_refs}
        assert yellow["id"] in linked_ids
        # 种子 REPO-002 是长江桥待审报告，不能被黄河桥撤回单挂连。
        assert 2 not in linked_ids

    def test_seed_x5_withdrawal_effective_but_list_change_failed(self):
        """X-5 种子场景：正式撤回已退回，清单变更失败，原材料仍在可选列表。"""
        ticket = store.find_by_field("displacement_withdrawal", "撤回单编号", "WDRAW-002")
        assert ticket["status"] == "已退回"
        assert ticket["测点编号"] == X5_POINT
        assert ticket["清单变更结果"] == "变更失败"
        # 位移记录本身没有被删除或改状态——原材料仍挂在可选列表。
        x5 = store.find_by_field("displacement_data", "记录编号", X5_POINT)
        assert x5["status"] == "阈值告警"

    def test_pending_withdrawal_is_not_formal_basis(self):
        """待确认撤回单不能当成正式依据。"""
        pending = store.find_by_field("displacement_withdrawal", "撤回单编号", "WDRAW-003")
        assert pending["status"] == "待确认"
        # 黄河桥报告（种子里没有黄河报告，新建一份用于资格查询）。
        reports = ReportGenerateService()
        report, _ = reports.create_entry({
            "报告编号": "REPO-PENDING",
            "对应桥梁": "黄河大桥",
            "报告类型": "专项复核报告",
        })
        eligibility = self.service.report_evidence_eligibility(report["id"])
        x5 = next(m for m in eligibility["材料"] if m["测点编号"] == X5_POINT)
        # X-5 已被 WDRAW-002 正式拦截；待确认的 WDRAW-003 只挂提示，不被当成正式依据。
        assert x5["正式撤回单"] == "WDRAW-002"
        assert x5["待确认撤回"] == "WDRAW-003"
        assert x5["有发布资格"] is False
        # 待确认单自身没有正式撤回效力。
        assert all(
            not (row["撤回单编号"] == "WDRAW-003" and row["status"] == "已退回")
            for row in store.rows("displacement_withdrawal")
        )


class TestReportPublishGuard:
    def setup_method(self):
        _reset_runtime_withdrawals()
        self.reports = ReportGenerateService()
        self.withdrawals = DisplacementWithdrawalService()

    def _create_pending_report(self, report_no: str, bridge: str):
        report, missing = self.reports.create_entry({
            "报告编号": report_no,
            "对应桥梁": bridge,
            "报告类型": "专项复核报告",
        })
        assert report is not None, missing
        report, _ = self.reports.run_action(report["id"], "提交审核")
        assert report["status"] == "待审核"
        return report

    def test_publish_from_stale_pending_list_rejects_x5(self):
        """从旧待审表实际点发布：拒绝用 X-5 带稿签发，并说明另一测点可独立办理。"""
        report = self._create_pending_report("REPO-X5", "黄河大桥")

        # 旧待审清单里 X-5 原材料仍可选（清单变更失败），实际点发布必须被拒。
        published, msg = self.reports.run_action(report["id"], "审核发布")
        assert published is None
        assert "拒绝发布" in msg
        assert X5_POINT in msg, "消息须指明被撤回的 X-5 测点"
        assert "重审" in msg, "消息须指明报告需要重审"

        # 报告状态保持待审核，没有被带稿签发。
        assert store.find("report_generate", report["id"])["status"] == "待审核"

        eligibility = self.withdrawals.report_evidence_eligibility(report["id"])
        x5 = next(m for m in eligibility["材料"] if m["测点编号"] == X5_POINT)
        assert x5["有发布资格"] is False
        assert x5["清单变更结果"] == "变更失败"
        assert "仍挂在可选列表" in x5["说明"]
        # 黄河桥只有 DISP-002 一条位移种子材料，拒绝消息不再虚构其他测点。
        assert all(m["测点编号"] == X5_POINT for m in eligibility["材料"])

    def test_neighbor_point_x6_still_handled_independently(self):
        """另一测点 X-6 没有撤回，原发稿按独立范围继续有效，无须重新签字。"""
        # 珠江桥报告：X-6（DISP-001）没有任何撤回单，发布不得被拦截。
        report = self._create_pending_report("REPO-X6", "珠江跨海大桥")
        eligibility = self.withdrawals.report_evidence_eligibility(report["id"])
        x6 = next(m for m in eligibility["材料"] if m["测点编号"] == X6_POINT)
        assert x6["有发布资格"] is True
        assert x6["正式撤回单"] is None
        allowed, message, _ = self.withdrawals.guard_report_publish(report["id"])
        assert allowed is True

        published, msg = self.reports.run_action(report["id"], "审核发布")
        assert published is not None and published["status"] == "已发布", msg

    def test_publish_and_withdraw_concurrent_each_get_traceable_destination(self):
        """发布请求与撤回同时提交：两边各拿到可核对办理去向，历史可追查。"""
        report = self._create_pending_report("REPO-CONCURRENT", "黄河大桥")

        # 撤回侧：登记并确认，拿到指向报告待审清单的去向。
        ticket, _ = self.withdrawals.submit_withdrawal({
            "撤回单编号": "WDRAW-CONCURRENT",
            "测点编号": X5_POINT,
            "复核依据": "X-5 本轮位移复核签字回执",
            "撤回去向": "报告待审清单",
            "复核人": "钱工",
        })
        confirmed, withdraw_msg = self.withdrawals.confirm_withdrawal(ticket["id"])
        assert confirmed["status"] == "已退回"
        assert "报告待审清单" in withdraw_msg

        # 发布侧：被拒并给出可核对说明，凭两份回执可双向追查。
        published, publish_msg = self.reports.run_action(report["id"], "审核发布")
        assert published is None
        assert "拒绝发布" in publish_msg

        # 撤回单 -> 待审报告的去向可查。
        refs = store.get_cross_refs("displacement_withdrawal", ticket["id"])
        assert any(
            r["module"] == "report_generate" and r["ref_type"] == "withdrawal_to_report_pending"
            for r in refs["outgoing"]
        )
        # 已签历史仍可从原位移记录与原撤回回执追查，没有被物理删除。
        assert store.find_by_field("displacement_data", "记录编号", X5_POINT) is not None
        assert store.find("displacement_withdrawal", ticket["id"])["复核依据"] != ""

    def test_x5_scenario_two_receipts_identify_rework_item(self):
        """用两份回执（撤回单 + 发布回执消息）能查清报告还需重审哪一项。"""
        report = self._create_pending_report("REPO-REWORK", "黄河大桥")
        _, publish_msg = self.reports.run_action(report["id"], "审核发布")

        eligibility = self.withdrawals.report_evidence_eligibility(report["id"])
        # 回执一：撤回单 WDRAW-002 指明 X-5 录错并已正式撤回；
        # 回执二：发布拒绝消息指明须重审项。
        assert eligibility["失去发布资格"] == [X5_POINT]
        assert X5_POINT in publish_msg
        # 待确认重试单 WDRAW-003 可查，但不重复计数为新的正式撤回。
        pending_tickets = [
            row["撤回单编号"] for row in store.rows("displacement_withdrawal")
            if row["测点编号"] == X5_POINT and row["status"] == "待确认"
        ]
        assert "WDRAW-003" in pending_tickets
        assert all(
            m["正式撤回单"] in (None, "WDRAW-001", "WDRAW-002", "WDRAW-004",
                                "WDRAW-CONCURRENT", "WDRAW-IDEMPOTENT", "WDRAW-LINK")
            for m in eligibility["材料"]
        )

    def test_x6_report_unaffected_by_x5_withdrawal(self):
        """X-5 的撤回不连带 X-6：两份报告各按各的证据范围办理。"""
        yellow = self._create_pending_report("REPO-YELLOW-X5", "黄河大桥")
        pearl = self._create_pending_report("REPO-PEARL-X6", "珠江跨海大桥")

        blocked_yellow, yellow_msg, _ = self.withdrawals.guard_report_publish(yellow["id"])
        allowed_pearl, pearl_msg, _ = self.withdrawals.guard_report_publish(pearl["id"])
        assert blocked_yellow is False and X5_POINT in yellow_msg
        assert allowed_pearl is True and "通过" in pearl_msg

    def test_reject_message_names_neighbor_still_independent(self):
        """同桥两个测点时，拒绝消息须点名另一测点仍可独立办理、无须重新签字。"""
        # 珠江桥有 DISP-001（已核对）与 DISP-004（已处理）两条已签材料，
        # 对其中一条新建撤回，另一条必须在拒绝消息里被声明为仍可独立办理。
        ticket, _ = self.withdrawals.submit_withdrawal({
            "撤回单编号": "WDRAW-NEIGHBOR",
            "测点编号": "DISP-004",
            "复核依据": "DISP-004 本轮位移复核签字回执",
            "撤回去向": "报告待审清单",
            "复核人": "钱工",
        })
        self.withdrawals.confirm_withdrawal(ticket["id"])

        report = self._create_pending_report("REPO-NEIGHBOR", "珠江跨海大桥")
        published, msg = self.reports.run_action(report["id"], "审核发布")
        assert published is None
        assert "DISP-004" in msg and "拒绝发布" in msg
        assert "DISP-001" in msg, "另一测点 DISP-001 须被点名仍可独立办理"
        assert "无须重新签字" in msg


class TestWithdrawalViaResourceRouter:
    """通用资源路由也必须能办理撤回（动作接口统一返回 ok/message）。"""

    def setup_method(self):
        _reset_runtime_withdrawals()

    def test_router_create_and_action(self):
        # 环境未装 httpx，无法起 TestClient；直接调用路由处理函数验证分派链路。
        from app.routers.resource import create_entry as create_route
        from app.routers.resource import run_action as action_route
        from app.schemas import ActionPayload, EntryPayload

        created = create_route("displacement_withdrawal", EntryPayload(values={
            "撤回单编号": "WDRAW-API-1",
            "测点编号": X5_POINT,
            "复核依据": "API 办理的 X-5 签字回执",
            "撤回去向": "报告待审清单",
            "复核人": "钱工",
        }))
        assert created.ok is True
        ticket_id = created.entry["id"]

        # 同编号重试：仍然 ok，但不新增单据。
        total_before = len(store.rows("displacement_withdrawal"))
        retry = create_route("displacement_withdrawal", EntryPayload(values={
            "撤回单编号": "WDRAW-API-1",
            "测点编号": X5_POINT,
            "复核依据": "API 办理的 X-5 签字回执",
            "撤回去向": "报告待审清单",
            "复核人": "钱工",
        }))
        assert retry.ok is True
        assert len(store.rows("displacement_withdrawal")) == total_before

        confirmed = action_route(
            "displacement_withdrawal", ticket_id, ActionPayload(action="确认撤回"),
        )
        assert confirmed.ok is True and confirmed.entry["status"] == "已退回"

        # 黄河桥报告发布被路由层拦截，审稿员拿到明确拒绝说明。
        reports = ReportGenerateService()
        report, _ = reports.create_entry({
            "报告编号": "REPO-API-1",
            "对应桥梁": "黄河大桥",
            "报告类型": "专项复核报告",
        })
        reports.run_action(report["id"], "提交审核")
        publish = action_route(
            "report_generate", report["id"], ActionPayload(action="审核发布"),
        )
        assert publish.ok is False
        assert "拒绝发布" in publish.message

    def test_eligibility_endpoint(self):
        """审稿员通过关联接口查明材料发布资格与办理去向。"""
        from app.routers.cross_ref import report_evidence_eligibility

        reports = ReportGenerateService()
        report, _ = reports.create_entry({
            "报告编号": "REPO-ELIG-1",
            "对应桥梁": "黄河大桥",
            "报告类型": "专项复核报告",
        })
        reports.run_action(report["id"], "提交审核")
        payload = report_evidence_eligibility(report["id"])
        assert payload["放行发布"] is False
        assert X5_POINT in payload["失去发布资格"]
        assert "拒绝发布" in payload["办理去向说明"]
        x5 = next(m for m in payload["材料"] if m["测点编号"] == X5_POINT)
        assert x5["清单变更结果"] == "变更失败"
