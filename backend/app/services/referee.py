"""裁判调度领域服务：安排执裁时记录可执裁时段，供场次编排校验。

赛项生效条件统一交给 ``app.verification`` 判定：
* 裁判资料登记属于「登记受理」，允许引用尚未确认但已存在的赛项；
* 安排执裁属于「实际执行」，要求赛项当前有效确认，并把当时的赛项确认
  依据写入执裁核验结果，供场次发布确认实际排班资格。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store
from app.verification import verification


class RefereeService(BaseModuleService):
    MODULE = "referee"
    ENTITY = "裁判"
    OPERATION_TERM = "安排执裁"
    ACTION_HOLD = None
    LIST_FIELDS = ["裁判姓名", "执裁项目", "资格等级", "可执裁时段", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["裁判姓名", "执裁项目", "资格等级"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"安排执裁": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _cross_create_validate(self, values: dict[str, Any]) -> str | None:
        # 登记受理口径：赛项已存在即可，允许引用尚未确认的已存在赛项
        event_name = (values.get("执裁项目") or "").strip()
        if event_name:
            ok, error = verification.check_for_registration(event_name)
            if not ok:
                return error

        # 校验资格等级
        level = (values.get("资格等级") or "").strip()
        valid_levels = ["国家级", "国际级", "一级", "二级", "三级"]
        if level and level not in valid_levels:
            return f"资格等级「{level}」不合法（可选：{'、'.join(valid_levels)}）"

        # 校验可执裁时段格式
        time_slots = (values.get("可执裁时段") or "").strip()
        if time_slots:
            parts = [p.strip() for p in time_slots.replace("、", ",").split(",") if p.strip()]
            for part in parts:
                if not self._validate_time_format(part):
                    return f"可执裁时段「{part}」格式不正确"

        return None

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "安排执裁":
            # 实际执行口径：与场次发布共用同一生效判定
            event_name = (entry.get("执裁项目") or "").strip()
            if event_name:
                _judgment, error = verification.evaluate_assignment(event_name)
                if error:
                    return error

            # 检查判决是否有可执裁时段
            time_slots = (entry.get("可执裁时段") or "").strip()
            if not time_slots:
                return "裁判必须指定可执裁时段"

        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        """裁判确认后写入执裁核验结果，并通知赛项裁判数量是否满足需求。"""
        if action == "安排执裁":
            event_name = (entry.get("执裁项目") or "").strip()
            if event_name:
                # 与动作校验同一判定：再次取当前生效依据落痕
                judgment = verification.judge_event(event_name)
                if judgment.effective:
                    verification.record_assignment(entry, judgment)

                event = verification.find_event(event_name)
                if event:
                    referees = store.read_current("referee")
                    qualified = [
                        r for r in referees
                        if r.get("status") == "已确认"
                        and (r.get("执裁项目") or "").strip() == event_name
                    ]
                    required_str = (event.get("裁判人数") or "").strip()
                    try:
                        required = int(required_str)
                        if len(qualified) < required:
                            event["备注说明"] = f"裁判不足：需要{required}名，当前{len(qualified)}名"
                            event["abnormal"] = True
                        else:
                            event["备注说明"] = f"裁判组已满足需求（{len(qualified)}/{required}）"
                            event["abnormal"] = False
                    except ValueError:
                        pass

    @staticmethod
    def _validate_time_format(time_str: str) -> bool:
        """简单校验时间段格式。"""
        import re
        patterns = [
            r'^\d{4}-\d{2}-\d{2}$',
            r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$',
            r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$',
        ]
        return any(re.match(p, time_str) for p in patterns)
