"""共用执裁核验服务。

把比赛项目（sport_event）生效条件的反复取数收拢为一处判定，并让裁判安排
（referee）与场次编排（match_slot）两个执行入口共用同一套核验逻辑：

* 登记受理（裁判资料登记、场次草稿登记）只要求赛项已存在，允许引用尚未确认
  的赛项；
* 实际执行（安排执裁、发布赛程）要求赛项当前处于有效确认，并以「确认序号」
  作为当时确认依据的一部分留痕；赛项撤回后再次确认会推进确认序号，此前
  发出的执裁依据随即失效。

每次安排执裁与场次发布都会在 verification 模块留下核验记录（含当时的赛项
确认依据快照），重启后仍可追查；裁判记录上的「执裁核验结果」是场次发布
确认实际排班资格的唯一依据，存量记录在发布时按同一判定补核留痕。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.store import store

VERIFICATION_MODULE = "verification"
CONFIRMED_STATUS = "已确认"
PURPOSE_ASSIGNMENT = "安排执裁"
PURPOSE_PUBLISH = "场次发布"
BACKFILL_NOTE = "存量记录发布时按当前生效判定补核"


@dataclass
class EventJudgment:
    """一次赛项生效判定的结果与依据快照。"""

    event_name: str
    found: bool
    effective: bool
    event: dict[str, Any] | None
    epoch: int
    basis: dict[str, Any]


class VerificationService:
    """赛项生效判定与执裁核验留痕的统一入口。"""

    # ------------------------------------------------------------------
    # 共用赛项判定
    # ------------------------------------------------------------------
    def find_event(self, event_name: str) -> dict[str, Any] | None:
        """按项目名称取赛项；走事务内连接，保证与写操作看到同一份数据。"""
        event_name = (event_name or "").strip()
        if not event_name:
            return None
        rows = store.read_current("sport_event")
        return next(
            (e for e in rows if (e.get("项目名称") or "").strip() == event_name),
            None,
        )

    @staticmethod
    def event_epoch(event: dict[str, Any] | None) -> int:
        if not event:
            return 0
        try:
            return int(event.get("确认序号") or 0)
        except (TypeError, ValueError):
            return 0

    def event_basis(self, event: dict[str, Any] | None, event_name: str) -> dict[str, Any]:
        """生成可持久化的赛项确认依据快照。"""
        if event is None:
            return {"赛项": event_name, "赛项记录": None, "确认状态": "不存在", "确认序号": 0}
        return {
            "赛项": (event.get("项目名称") or "").strip(),
            "赛项记录": event.get("id"),
            "登记编号": event.get("登记编号") or "",
            "生效版本": event.get("生效版本") or "",
            "确认状态": event.get("status"),
            "确认序号": self.event_epoch(event),
        }

    def judge_event(self, event_name: str) -> EventJudgment:
        """统一赛项生效判定：登记受理与实际执行共用这一份取数结果。"""
        event_name = (event_name or "").strip()
        event = self.find_event(event_name)
        if event is None:
            return EventJudgment(event_name, False, False, None, 0,
                                 self.event_basis(None, event_name))
        epoch = self.event_epoch(event)
        effective = event.get("status") == CONFIRMED_STATUS
        return EventJudgment(
            event_name, True, effective, event, epoch,
            self.event_basis(event, event_name),
        )

    def check_for_registration(self, event_name: str) -> tuple[bool, str | None]:
        """登记受理口径：赛项已存在即可，尚未确认也允许引用。"""
        judgment = self.judge_event(event_name)
        if not judgment.found:
            return False, f"执裁项目「{event_name}」不存在于比赛项目列表中"
        return True, None

    def check_for_execution(
        self, event_name: str, missing_message: str
    ) -> tuple[EventJudgment | None, str | None]:
        """实际执行口径：必须存在且当前有效确认，否则返回原文案错误。"""
        judgment = self.judge_event(event_name)
        if not judgment.found:
            return None, f"执裁项目「{event_name}」不存在于比赛项目列表中"
        if not judgment.effective:
            return None, missing_message
        return judgment, None

    # ------------------------------------------------------------------
    # 裁判 / 核验记录取数
    # ------------------------------------------------------------------
    def find_referee(self, referee_name: str) -> dict[str, Any] | None:
        referee_name = (referee_name or "").strip()
        if not referee_name:
            return None
        rows = store.read_current("referee")
        return next(
            (r for r in rows if (r.get("裁判姓名") or "").strip() == referee_name),
            None,
        )

    def _records(self) -> list[dict[str, Any]]:
        return store.read_current(VERIFICATION_MODULE)

    def list_records(self) -> list[dict[str, Any]]:
        """查询全部执裁核验记录（跨连接只读，供重启后追查）。"""
        return store.cross_read(VERIFICATION_MODULE)

    def get_record(self, verification_id: str) -> dict[str, Any] | None:
        return next(
            (r for r in self._records() if r.get("核验编号") == verification_id),
            None,
        )

    def latest_record(self, referee_name: str, purpose: str | None = None) -> dict[str, Any] | None:
        referee_name = (referee_name or "").strip()
        matched = [
            r for r in self._records()
            if r.get("裁判姓名") == referee_name
            and (purpose is None or r.get("核验用途") == purpose)
        ]
        return matched[-1] if matched else None

    @staticmethod
    def _now_text() -> str:
        return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")

    def _next_id(self) -> int:
        return max((int(r.get("id", 0)) for r in self._records()), default=0) + 1

    def _new_record(
        self,
        *,
        purpose: str,
        referee: dict[str, Any] | None,
        referee_name: str,
        judgment: EventJudgment,
        result: str,
        module: str,
        entry_id: int | None,
        source_id: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        record_id = self._next_id()
        return {
            "id": record_id,
            "核验编号": f"VRFY-{record_id:04d}",
            "核验用途": purpose,
            "核验结果": result,
            "裁判姓名": referee_name,
            "裁判记录": (referee or {}).get("id"),
            "赛项": judgment.event_name,
            "赛项确认依据": dict(judgment.basis),
            "确认序号": judgment.epoch,
            "关联模块": module,
            "关联记录": entry_id,
            "来源核验": source_id,
            "核验时间": self._now_text(),
            "备注说明": note,
        }

    def _append_record(self, record: dict[str, Any]) -> dict[str, Any]:
        rows = self._records()
        rows.append(record)
        store.write_to_module(VERIFICATION_MODULE, rows)
        return record

    # ------------------------------------------------------------------
    # 安排执裁（referee 执行入口）
    # ------------------------------------------------------------------
    def evaluate_assignment(self, event_name: str) -> tuple[EventJudgment | None, str | None]:
        """安排执裁前的生效校验，只读取数、不落库，通过后由调用方办理。"""
        return self.check_for_execution(
            event_name, f"赛项「{event_name}」尚未确认，无法安排裁判执裁"
        )

    def record_assignment(
        self, referee: dict[str, Any], judgment: EventJudgment, *, backfill: bool = False
    ) -> dict[str, Any]:
        """安排执裁成功后写入执裁核验结果，并把紧凑依据挂到裁判记录上。"""
        record = self._append_record(self._new_record(
            purpose=PURPOSE_ASSIGNMENT,
            referee=referee,
            referee_name=(referee.get("裁判姓名") or "").strip(),
            judgment=judgment,
            result="通过",
            module="referee",
            entry_id=referee.get("id"),
            note=BACKFILL_NOTE if backfill else "安排执裁时赛项处于有效确认",
        ))
        referee["执裁核验结果"] = self.compact_result(record)
        return record

    @staticmethod
    def compact_result(record: dict[str, Any]) -> dict[str, Any]:
        """挂到业务记录上的紧凑核验结果，完整依据以核验编号留档可查。"""
        return {
            "核验编号": record.get("核验编号"),
            "核验用途": record.get("核验用途"),
            "核验结果": record.get("核验结果"),
            "赛项": record.get("赛项"),
            "确认序号": record.get("确认序号"),
            "赛项确认依据": dict(record.get("赛项确认依据") or {}),
            "核验时间": record.get("核验时间"),
        }

    # ------------------------------------------------------------------
    # 场次发布（match_slot 执行入口）
    # ------------------------------------------------------------------
    def basis_still_effective(
        self, stored_basis: dict[str, Any], judgment: EventJudgment
    ) -> bool:
        """此前行使的执裁资格，其当时的赛项确认依据此刻是否仍然有效。"""
        if not judgment.found or not judgment.effective:
            return False
        if judgment.epoch != int(stored_basis.get("确认序号") or 0):
            return False
        if stored_basis.get("赛项记录") != (judgment.event or {}).get("id"):
            return False
        return True

    def evaluate_slot_publish(
        self, referee_name: str, event_name: str
    ) -> tuple[dict[str, Any] | None, str | None, EventJudgment, dict[str, Any] | None]:
        """场次发布前核验裁判的实际排班资格（只读取数）。

        返回 (核验结论, 错误文案, 赛项判定, 裁判记录)。核验结论包含：
        mode=stored  使用裁判已持有的有效执裁依据；
        mode=backfill 存量裁判没有留痕依据，按当前生效判定现场补核。
        """
        judgment = self.judge_event(event_name)
        referee = self.find_referee(referee_name)
        if referee is None:
            return None, f"裁判「{referee_name}」不存在", judgment, None
        if referee.get("status") != CONFIRMED_STATUS:
            return None, f"裁判「{referee_name}」尚未确认", judgment, referee
        if (referee.get("执裁项目") or "").strip() != event_name:
            return None, (
                f"裁判「{referee_name}」的执裁项目为「{(referee.get('执裁项目') or '').strip()}」，"
                f"不匹配赛项「{event_name}」"
            ), judgment, referee

        stored = referee.get("执裁核验结果") or {}
        if stored:
            if (stored.get("赛项") or "").strip() != event_name:
                return None, (
                    f"裁判「{referee_name}」持有的执裁核验依据属于其他赛项"
                    f"「{stored.get('赛项')}」，不得带入赛项「{event_name}」的场次发布"
                ), judgment, referee
            if not self.basis_still_effective(stored.get("赛项确认依据") or {}, judgment):
                return None, (
                    f"裁判「{referee_name}」的执裁核验依据已失效"
                    f"（赛项「{event_name}」当前确认状态："
                    f"{judgment.basis.get('确认状态')}、确认序号：{judgment.epoch}），"
                    f"请重新安排执裁后再发布"
                ), judgment, referee
            return {
                "mode": "stored",
                "source_verdict": stored.get("核验编号"),
                "basis": dict(judgment.basis),
            }, None, judgment, referee

        # 存量裁判：此前没有留痕，按同一判定现场核验并在办理成功后补录
        if not judgment.effective:
            return None, (
                f"赛项「{event_name}」尚未确认，无法发布赛程"
            ), judgment, referee
        return {
            "mode": "backfill",
            "source_verdict": None,
            "basis": dict(judgment.basis),
        }, None, judgment, referee

    def record_slot_publish(
        self,
        slot: dict[str, Any],
        referee: dict[str, Any],
        judgment: EventJudgment,
        verdict: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """场次发布成功后留痕：必要时先补录安排执裁依据，再写发布核验记录。"""
        source_id = verdict.get("source_verdict") or ""
        if verdict.get("mode") == "backfill":
            assignment_record = self.record_assignment(referee, judgment, backfill=True)
            source_id = assignment_record["核验编号"]
            # 裁判记录属于另一模块，嵌套写需立即落盘，避免外层提交时被旧快照覆盖
            store.save_nested("referee")
        publish_record = self._append_record(self._new_record(
            purpose=PURPOSE_PUBLISH,
            referee=referee,
            referee_name=(referee.get("裁判姓名") or "").strip(),
            judgment=judgment,
            result="通过",
            module="match_slot",
            entry_id=slot.get("id"),
            source_id=source_id,
            note="场次发布时确认实际排班资格",
        ))
        slot["执裁核验结果"] = self.compact_result(publish_record)
        return publish_record, self.get_record(source_id) if source_id else {}


verification = VerificationService()
