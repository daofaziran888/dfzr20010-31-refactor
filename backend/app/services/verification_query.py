"""执裁核验留痕只读服务：把 verification 模块接入统一资源接口供查询追查。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class VerificationQueryService(BaseModuleService):
    MODULE = "verification"
    ENTITY = "执裁核验"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "核验编号", "核验用途", "核验结果", "裁判姓名", "赛项",
        "确认序号", "关联模块", "关联记录", "来源核验", "核验时间", "备注说明",
    ]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER: list[str] = []
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def create_entry(self, values):
        return None, ["执裁核验记录由安排执裁与场次发布动作自动留痕，不接受手工登记"]

    def run_action(self, entry_id: int, action: str):
        return None, "执裁核验记录为系统留痕，不支持动作办理"
