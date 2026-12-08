"""报告生成领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.displacement_withdrawal import DisplacementWithdrawalService
from app.services.domain import on_report_published
from app.store import store


class ReportGenerateService(BaseModuleService):
    MODULE = "report_generate"
    ENTITY = "评估报告"
    OPERATION_TERM = "提交审核"
    ACTION_HOLD = None
    LIST_FIELDS = ["报告编号", "对应桥梁", "报告类型", "评估等级", "主要结论", "编制人", "编制日期", "备注说明"]
    REQUIRED_FIELDS = ["报告编号", "对应桥梁", "报告类型"]
    STATUS_ORDER = ["编制中", "待审核", "已发布", "已归档"]
    ACTION_RULES = {"提交审核": "待审核", "审核发布": "已发布", "归档报告": "已归档"}
    NEGATIVE_ACTIONS = []

    def _run_action(self, entry_id: int, action: str):
        # 审核发布前先查位移复核撤回结论：已正式撤回的材料不能带稿签发。
        if action == "审核发布":
            entry = store.find(self.MODULE, entry_id)
            if entry is not None:
                withdrawal_service = DisplacementWithdrawalService()
                allowed, message, eligibility = withdrawal_service.guard_report_publish(entry_id)
                if not allowed:
                    # 发布请求拿到可核对的办理去向：拒绝原因 + 撤回单编号 + 仍可独立办理的测点。
                    return None, message
                entry["_withdrawal_eligibility"] = eligibility
        return super()._run_action(entry_id, action)

    def _post_action(self, entry, action):
        if action == "审核发布":
            eligibility = entry.pop("_withdrawal_eligibility", None)
            on_report_published(entry)
            # 发布与撤回同时提交时，给发布侧留下可核对的撤回核查去向。
            if eligibility is not None:
                for material in eligibility.get("材料", []):
                    ticket = material.get("正式撤回单") or material.get("待确认撤回")
                    if ticket:
                        withdrawal = store.find_by_field(
                            "displacement_withdrawal", "撤回单编号", ticket
                        )
                        if withdrawal is not None:
                            store.add_cross_ref(
                                self.MODULE, entry["id"],
                                "displacement_withdrawal", withdrawal["id"],
                                "report_withdrawal_check",
                            )
