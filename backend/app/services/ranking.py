"""排名计算领域服务：按积分/成绩排序，支持跨模块排名重算。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store
from app.verification import verification


class RankingService(BaseModuleService):
    MODULE = "ranking"
    ENTITY = "排名结果"
    OPERATION_TERM = "确认排名"
    ACTION_HOLD = None
    LIST_FIELDS = ["计算依据", "排名规则", "当前排名", "计算时间", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["计算依据", "排名规则", "当前排名"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认排名": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "确认排名":
            event_name = (entry.get("计算依据") or "").strip()
            if event_name:
                event = verification.find_event(event_name)
                if event is None:
                    return f"计算依据「{event_name}」对应的赛项不存在"

                # 检查是否有足够已确认的成绩记录
                scores = store.cross_read("score_entry")
                confirmed_scores = [
                    s for s in scores
                    if s.get("status") == "已确认"
                    and (s.get("对应场次") or "").strip() == event_name
                ]
                if not confirmed_scores:
                    return f"赛项「{event_name}」暂无已确认成绩，无法生成排名"
        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        """排名确认后通知奖项模块更新颁发对象。"""
        if action == "确认排名":
            event_name = (entry.get("计算依据") or "").strip()
            participant = (entry.get("排名规则") or "").strip()
            rank_str = (entry.get("当前排名") or "").strip()
            if event_name and rank_str:
                awards = store.cross_read("award")
                for award in awards:
                    award_obj = (award.get("颁发对象") or "").strip()
                    # 自动更新冠军/亚军等对应的颁发对象
                    if rank_str == "1" and "冠军" in str(award.get("奖项名称", "")):
                        if award_obj == "待定":
                            award["颁发对象"] = participant
                            award["pending"] = True
                    elif rank_str == "2" and "亚军" in str(award.get("奖项名称", "")):
                        if award_obj == "待定":
                            award["颁发对象"] = participant
                            award["pending"] = True
                    elif rank_str == "3" and "季军" in str(award.get("奖项名称", "")):
                        if award_obj == "待定":
                            award["颁发对象"] = participant
                            award["pending"] = True