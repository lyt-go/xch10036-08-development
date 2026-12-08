"""位移复核撤回单领域服务。

业务规则：
1. 撤回单带复核依据和撤回去向，只撤回本测点本轮已签（已核对/已处理）的位移复核结果，
   隔壁支座、其他测点的复核继续有效。
2. 撤回结论落入报告待审清单；报告审核发布时据此查明哪些材料仍有发布资格，
   待确认的撤回结果不能当成正式依据。
3. 同一份报告的发布请求与撤回同时提交时，两边各自拿到可核对的办理去向。
4. 网络中断后凭原撤回单重试，只记一次（按撤回单编号幂等）。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 位移复核"本轮已签"的状态：核对后流转出的状态都视为已签结果，允许被撤回。
SIGNED_REVIEW_STATUSES = ("已核对", "阈值告警", "已处理")
# 撤回单已正式生效（撤回已退回）的状态。
EFFECTIVE_WITHDRAWAL_STATUSES = ("已退回",)
# 撤回结论落入报告待审清单的去向名称。
REPORT_PENDING_DESTINATION = "报告待审清单"


class DisplacementWithdrawalService(BaseModuleService):
    MODULE = "displacement_withdrawal"
    ENTITY = "位移复核撤回单"
    OPERATION_TERM = "提交撤回"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "撤回单编号", "测点编号", "复核依据", "撤回原因", "撤回去向",
        "复核人", "撤回时间", "处理时间", "清单变更结果", "备注说明",
    ]
    REQUIRED_FIELDS = ["撤回单编号", "测点编号", "复核依据", "撤回去向", "复核人"]
    STATUS_ORDER = ["待确认", "已退回", "已驳回"]
    ACTION_RULES = {"确认撤回": "已退回", "驳回撤回": "已驳回"}
    NEGATIVE_ACTIONS = ["驳回撤回"]

    # ---- 通用路由入口 ----

    def create_entry(self, values: dict[str, Any]):
        """通用资源路由契约：返回 (撤回单或None, 缺失字段列表[, 办理说明])。

        登记成功（含被驳回的撤回单）都会落单并返回条目；
        只有必填字段缺失时才返回 (None, missing)，由路由层统一组装消息。
        同编号重试按幂等处理，直接返回原单。
        """
        with store.edit(self.MODULE):
            entry, message = self._submit_withdrawal(values)
            if entry is None:
                # 消息格式固定为"缺少必填字段：..."，拆回字段列表交给路由契约。
                return None, message.replace("缺少必填字段：", "").split("、")
            return entry, [], message

    def run_action(self, entry_id: int, action: str):
        with store.edit(self.MODULE):
            return self._run_action(entry_id, action)

    def _run_action(self, entry_id: int, action: str):
        if action == "确认撤回":
            return self._confirm_withdrawal(entry_id)
        if action == "驳回撤回":
            entry = store.find(self.MODULE, entry_id)
            if entry is not None and entry.get("status") == "已退回":
                return None, (
                    f"撤回单 {entry['撤回单编号']} 已正式退回并落入报告待审清单，"
                    "不能再驳回"
                )
        return super()._run_action(entry_id, action)

    # ---- 撤回办理（幂等） ----

    def submit_withdrawal(
        self,
        values: dict[str, Any],
        *,
        operator: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """登记或重试一张撤回单（自带事务）。"""
        with store.edit(self.MODULE):
            return self._submit_withdrawal(values, operator=operator)

    def _submit_withdrawal(
        self,
        values: dict[str, Any],
        *,
        operator: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """登记或重试一张撤回单。

        网络中断后用同一张撤回单（相同撤回单编号）重试时直接返回原单，
        不重复登记、不重复办理，保证"原撤回单只记一次"。
        调用时须已持有本模块的写事务。
        """
        ticket_no = str(values.get("撤回单编号") or "").strip()
        point_no = str(values.get("测点编号") or "").strip()
        destination = str(values.get("撤回去向") or "").strip()
        reviewer = str(operator or values.get("复核人") or "").strip()

        existing = store.find_by_field(self.MODULE, "撤回单编号", ticket_no) if ticket_no else None
        if existing is not None:
            # 幂等：同一撤回单的重试只返回原办理去向，不产生第二张单。
            return existing, (
                f"撤回单 {ticket_no} 已登记（状态：{existing['status']}），"
                "重试不重复办理，沿用原撤回单去向"
            )

        payload = {**values, "撤回去向": destination or REPORT_PENDING_DESTINATION}
        if reviewer:
            payload["复核人"] = reviewer
        entry, missing = self._create_entry(payload)
        if missing:
            return None, f"缺少必填字段：{'、'.join(missing)}"

        # 撤回范围校验：只能撤回本测点本轮已签的位移复核结果。
        target = self._find_signed_displacement(point_no)
        if target is None:
            entry["status"] = "已驳回"
            entry["pending"] = False
            entry["abnormal"] = True
            entry["清单变更结果"] = "不适用"
            entry["备注说明"] = (
                f"测点 {point_no} 没有本轮已签（已核对/已处理）的位移复核结果，"
                "撤回被驳回；其他测点的复核不受影响"
            )
            return entry, (
                f"测点 {point_no} 不存在本轮已签的位移复核结果，不能撤回；"
                "隔壁测点的复核继续有效"
            )

        return entry, (
            f"撤回单 {ticket_no} 已登记待确认，撤回去向：{entry['撤回去向']}；"
            f"仅撤回测点 {point_no} 本轮已签结果，其他测点不受影响"
        )
    def confirm_withdrawal(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """确认撤回（自带事务）：正式退回，并把撤回结论落到报告待审清单。"""
        with store.edit(self.MODULE):
            return self._confirm_withdrawal(entry_id)

    def _confirm_withdrawal(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """确认撤回的事务内实现，调用时须已持有本模块写事务。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry["status"] == "已退回":
            # 已正式退回的撤回单再次确认属于重试，保持只办一次。
            return entry, f"撤回单 {entry['撤回单编号']} 已正式退回，无需重复办理"
        if entry["status"] == "已驳回":
            return None, f"撤回单 {entry['撤回单编号']} 已驳回，不能确认"

        target = self._find_signed_displacement(entry["测点编号"])
        if target is None:
            entry["status"] = "已驳回"
            entry["pending"] = False
            entry["abnormal"] = True
            return None, (
                f"测点 {entry['测点编号']} 已无本轮已签复核结果，撤回被驳回；"
                "其他测点的复核继续有效"
            )

        entry["status"] = "已退回"
        entry["pending"] = False
        entry["abnormal"] = False
        # 落清单结果由调用方/补登记决定；未显式给出时默认变更成功。
        if not entry.get("清单变更结果"):
            entry["清单变更结果"] = "变更成功"

        # 撤回结论落入报告待审清单：建立到待审报告的可核对关联。
        self._link_to_report_pending(entry)
        return entry, (
            f"撤回单 {entry['撤回单编号']} 已正式退回，撤回结论已落入"
            f"{entry['撤回去向']}；测点 {entry['测点编号']} 的位移复核不再具备报告发布资格"
        )

    # ---- 报告发布资格 ----

    def report_evidence_eligibility(self, report_id: int) -> dict[str, Any]:
        """审稿员审核发布报告时，查明该报告引用的位移材料是否仍有发布资格。

        证据范围按报告所属桥梁界定（位移记录经传感器安装位置归属桥梁）：
        - 已退回且清单变更成功的撤回单：对应测点材料失去发布资格；
        - 已退回但清单变更失败（如 X-5）：撤回同样正式生效、材料失去资格，
          并显式提示"原材料仍在可选列表"的清单不一致；
        - 待确认的撤回单：不能当成正式依据，材料暂保持资格并挂待确认提示；
        - 没有撤回单的测点：按其独立范围继续有效，无须重新签字。
        """
        report = store.find("report_generate", report_id)
        if report is None:
            return {"ok": False, "message": f"评估报告 {report_id} 不存在"}

        bridge_name = report.get("对应桥梁", "")
        materials = []
        for row in store.rows("displacement_data"):
            if self._bridge_of_displacement(row) != bridge_name:
                continue
            point_no = row.get("记录编号", "")
            ticket = self._effective_withdrawal_for(point_no)
            all_effective = [
                t["撤回单编号"]
                for t in self._withdrawals_for(point_no)
                if t.get("status") in EFFECTIVE_WITHDRAWAL_STATUSES
            ]
            pending = self._pending_withdrawal_for(point_no)
            eligible = ticket is None
            reasons: list[str] = []
            if ticket is not None:
                reasons.append(
                    f"撤回单 {ticket['撤回单编号']} 已正式退回"
                    f"（复核依据：{ticket.get('复核依据', '')}，去向：{ticket.get('撤回去向', '')}）"
                )
                if ticket.get("清单变更结果") == "变更失败":
                    reasons.append(
                        "报告待审清单变更失败，原材料仍挂在可选列表，须先修正清单才能发布"
                    )
            if pending is not None and eligible:
                reasons.append(
                    f"撤回单 {pending['撤回单编号']} 仍为待确认，不能作为正式撤回依据，"
                    "发布前须等待确认结果"
                )
            materials.append({
                "测点编号": point_no,
                "位移记录id": row["id"],
                "当前状态": row.get("status"),
                "有发布资格": eligible,
                "待确认撤回": pending["撤回单编号"] if pending else None,
                "正式撤回单": ticket["撤回单编号"] if ticket else None,
                "历次正式撤回单": all_effective,
                "清单变更结果": ticket.get("清单变更结果") if ticket else None,
                "说明": "；".join(reasons) if reasons else "无撤回记录，按本测点独立范围继续有效",
            })

        # 撤回单点名了但本桥位移记录里找不到的材料（如历史录错后已删行），单列供追查。
        known_points = {m["测点编号"] for m in materials}
        orphan_tickets = [
            {
                "测点编号": row.get("测点编号"),
                "撤回单编号": row.get("撤回单编号"),
                "状态": row.get("status"),
                "清单变更结果": row.get("清单变更结果"),
            }
            for row in store.rows(self.MODULE)
            if row.get("测点编号") not in known_points
        ]

        blocked = [m for m in materials if not m["有发布资格"]]
        pending_only = [m for m in materials if m["有发布资格"] and m["待确认撤回"]]
        return {
            "ok": True,
            "报告编号": report.get("报告编号"),
            "对应桥梁": bridge_name,
            "报告状态": report.get("status"),
            "材料": materials,
            "失去发布资格": [m["测点编号"] for m in blocked],
            "待确认材料": [m["测点编号"] for m in pending_only],
            "无位移记录的撤回单": orphan_tickets,
            "可发布": not blocked,
            "提示": (
                "存在已正式撤回的位移证据，报告须重审相应项后才能发布"
                if blocked
                else "无正式撤回拦截；待确认撤回项须在发布前办结"
                if pending_only
                else "全部位移材料具备发布资格"
            ),
        }

    def guard_report_publish(self, report_id: int) -> tuple[bool, str, dict[str, Any]]:
        """报告审核发布前的撤回拦截：返回(是否放行, 说明, 资格明细)。"""
        eligibility = self.report_evidence_eligibility(report_id)
        if not eligibility.get("ok"):
            return False, eligibility["message"], eligibility
        if not eligibility["可发布"]:
            blocked = "、".join(eligibility["失去发布资格"])
            valid = [m["测点编号"] for m in eligibility["材料"] if m["有发布资格"]]
            message = (
                f"拒绝发布：测点 {blocked} 的位移复核已被正式撤回，不能带稿签发。"
                + (
                    f"另一测点 {'、'.join(valid)} 无撤回记录，可按其独立范围继续办理，"
                    "无须重新签字。"
                    if valid else
                    "该报告当前没有可独立办理的位移材料，须先完成重审。"
                )
            )
            if eligibility.get("待确认材料"):
                message += (
                    f"另有测点 {'、'.join(eligibility['待确认材料'])} 的撤回单仍为待确认，"
                    "待确认结果不能当成正式依据，发布前须办结。"
                )
            return False, message, eligibility
        if eligibility.get("待确认材料"):
            return True, (
                "无正式撤回拦截；但测点 "
                f"{'、'.join(eligibility['待确认材料'])} 的撤回单待确认，"
                "待确认结果不能当成正式依据，发布前须办结。"
            ), eligibility
        return True, "位移证据发布资格校验通过", eligibility

    # ---- 内部辅助 ----

    def _find_signed_displacement(self, point_no: str) -> dict[str, Any] | None:
        """找该测点本轮已签的位移复核结果；按记录编号或传感器编号匹配。"""
        for row in store.rows("displacement_data"):
            if row.get("记录编号") != point_no and row.get("传感器编号") != point_no:
                continue
            if row.get("status") in SIGNED_REVIEW_STATUSES:
                return row
        return None

    def _withdrawals_for(self, point_no: str) -> list[dict[str, Any]]:
        return [
            row for row in store.rows(self.MODULE)
            if row.get("测点编号") == point_no
        ]

    def _effective_withdrawal_for(self, point_no: str) -> dict[str, Any] | None:
        effective = [
            row for row in self._withdrawals_for(point_no)
            if row.get("status") in EFFECTIVE_WITHDRAWAL_STATUSES
        ]
        return effective[-1] if effective else None

    def _pending_withdrawal_for(self, point_no: str) -> dict[str, Any] | None:
        pending = [
            row for row in self._withdrawals_for(point_no)
            if row.get("status") == "待确认"
        ]
        return pending[-1] if pending else None

    def _bridge_of_displacement(self, row: dict[str, Any]) -> str:
        """位移记录经传感器安装位置归属到桥梁。"""
        sensor_no = row.get("传感器编号", "")
        sensor = store.find_by_field("sensor_deploy", "传感器编号", sensor_no)
        position = (sensor or {}).get("安装位置", "")
        for bridge in store.rows("bridge_register"):
            name = bridge.get("桥梁名称", "")
            if name and name in position:
                return name
        return ""

    def _link_to_report_pending(self, entry: dict[str, Any]) -> None:
        """把撤回结论关联到同桥报告待审清单中的报告，供审稿员核对办理去向。

        撤回只作用于本测点所属桥梁，其他桥的待审报告不挂本撤回单。
        """
        target = self._find_signed_displacement(entry["测点编号"])
        bridge_name = self._bridge_of_displacement(target) if target else ""
        for report in store.rows("report_generate"):
            if report.get("status") != "待审核":
                continue
            if bridge_name and report.get("对应桥梁") != bridge_name:
                continue
            store.add_cross_ref(
                self.MODULE, entry["id"],
                "report_generate", report["id"],
                "withdrawal_to_report_pending",
            )
