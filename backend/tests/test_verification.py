"""共用执裁核验测试：登记/执行两阶段判定、确认依据留痕、失效与隔离、
存量补核、并发在途冲突以及重启后追查。"""
from __future__ import annotations

import importlib
import os
import sys
import threading
from unittest.mock import patch

import pytest


@pytest.fixture
def fresh_store(tmp_path):
    """为每个测试创建独立的临时数据库。"""
    db_path = str(tmp_path / "test.sqlite3")

    for key in list(sys.modules):
        if key.startswith("app.") or key == "app":
            del sys.modules[key]

    with patch.dict(os.environ, {"WORKBENCH_DB": db_path}):
        import app.store as mod_store
        mod_store.store = mod_store.Store()

        import app.services.base
        import app.services

        names = [
            "athlete", "award", "certificate", "contingency", "equipment",
            "legacy", "match_slot", "media_broadcast", "protest", "ranking",
            "referee", "score_entry", "sport_event", "summary", "team_roster",
            "timeline", "venue_plan", "volunteer", "verification_query",
        ]
        for n in names:
            importlib.reload(importlib.import_module(f"app.services.{n}"))
        importlib.reload(importlib.import_module("app.services"))

        yield mod_store.store


def _make_event(event_svc, name, venue="主体育场"):
    entry, _ = event_svc.create_entry({
        "项目名称": name, "组别分类": "成年组", "场地需求": venue,
    })
    return entry


def _make_referee(referee_svc, name, event_name, slot="2026-09-10"):
    entry, _ = referee_svc.create_entry({
        "裁判姓名": name, "执裁项目": event_name,
        "资格等级": "国家级", "可执裁时段": slot,
    })
    return entry


class TestSharedEventJudgment:

    def test_01_registration_accepts_unconfirmed_existing_event(self, fresh_store):
        """登记受理：引用尚未确认的已存在赛项应允许。"""
        from app.services.sport_event import SportEventService
        from app.services.referee import RefereeService

        event_svc = SportEventService()
        referee_svc = RefereeService()
        event = _make_event(event_svc, "测试跨栏")
        assert event["status"] == "草稿"

        referee, errors = referee_svc.create_entry({
            "裁判姓名": "新裁判", "执裁项目": "测试跨栏",
            "资格等级": "国家级", "可执裁时段": "2026-09-10",
        })
        assert referee is not None and errors == []

    def test_02_registration_rejects_missing_event(self, fresh_store):
        from app.services.referee import RefereeService

        referee_svc = RefereeService()
        entry, errors = referee_svc.create_entry({
            "裁判姓名": "马裁判", "执裁项目": "不存在的赛项",
            "资格等级": "一级",
        })
        assert entry is None
        assert "不存在于比赛项目列表中" in errors[0]

    def test_03_execution_requires_effective_confirmation(self, fresh_store):
        """实际执行：赛项未确认时安排执裁与发布都必须驳回，文案照旧。"""
        from app.services.sport_event import SportEventService
        from app.services.referee import RefereeService
        from app.services.match_slot import MatchSlotService

        event_svc = SportEventService()
        referee_svc = RefereeService()
        slot_svc = MatchSlotService()

        event = _make_event(event_svc, "测试跨栏")
        referee = _make_referee(referee_svc, "新裁判", "测试跨栏")

        result, msg = referee_svc.run_action(referee["id"], "安排执裁")
        assert result is None
        assert msg == "赛项「测试跨栏」尚未确认，无法安排裁判执裁"

        event_svc.run_action(event["id"], "登记赛项")
        result, msg = referee_svc.run_action(referee["id"], "安排执裁")
        assert result is not None and result["status"] == "已确认"
        assert msg == "裁判已安排执裁"

    def test_04_assignment_writes_verification_result_with_basis(self, fresh_store):
        """安排执裁写入执裁核验结果，携带当时的赛项确认依据。"""
        from app.services.sport_event import SportEventService
        from app.services.referee import RefereeService
        from app.verification import verification

        event_svc = SportEventService()
        referee_svc = RefereeService()

        event = _make_event(event_svc, "测试跨栏")
        referee = _make_referee(referee_svc, "新裁判", "测试跨栏")
        event_svc.run_action(event["id"], "登记赛项")
        result, _ = referee_svc.run_action(referee["id"], "安排执裁")

        verdict = result["执裁核验结果"]
        assert verdict["核验用途"] == "安排执裁"
        assert verdict["核验结果"] == "通过"
        assert verdict["赛项"] == "测试跨栏"
        assert verdict["确认序号"] == 1
        assert verdict["赛项确认依据"]["确认状态"] == "已确认"
        assert verdict["赛项确认依据"]["赛项记录"] == event["id"]

        records = verification.list_records()
        assert any(r["核验编号"] == verdict["核验编号"] for r in records)

    def test_05_publish_consumes_stored_verification_result(self, fresh_store):
        """场次发布以裁判安排写入的核验结果确认实际排班资格并留痕。"""
        from app.services.sport_event import SportEventService
        from app.services.referee import RefereeService
        from app.services.match_slot import MatchSlotService
        from app.verification import verification

        event_svc = SportEventService()
        referee_svc = RefereeService()
        slot_svc = MatchSlotService()

        event = _make_event(event_svc, "测试跨栏")
        referee = _make_referee(referee_svc, "新裁判", "测试跨栏")
        event_svc.run_action(event["id"], "登记赛项")
        assigned, _ = referee_svc.run_action(referee["id"], "安排执裁")
        assignment_id = assigned["执裁核验结果"]["核验编号"]

        slot, _ = slot_svc.create_entry({
            "所属赛项": "测试跨栏", "比赛时间": "2026-09-10",
            "对阵双方": "甲 vs 乙", "场地名称": "主体育场", "裁判安排": "新裁判",
        })
        published, msg = slot_svc.run_action(slot["id"], "发布赛程")
        assert published is not None and msg == "场次已发布赛程"
        publish_verdict = published["执裁核验结果"]
        assert publish_verdict["核验用途"] == "场次发布"

        publish_record = verification.latest_record("新裁判", "场次发布")
        assert publish_record["来源核验"] == assignment_id
        assert publish_record["赛项确认依据"]["确认序号"] == 1

    def test_06_repeated_request_rechecks_current_effective_state(self, fresh_store):
        """确认之后再次办理的请求仍要核对当前生效状态。"""
        from app.services.sport_event import SportEventService
        from app.services.referee import RefereeService
        from app.services.match_slot import MatchSlotService

        event_svc = SportEventService()
        referee_svc = RefereeService()
        slot_svc = MatchSlotService()

        event = _make_event(event_svc, "测试跨栏")
        referee = _make_referee(referee_svc, "新裁判", "测试跨栏")
        event_svc.run_action(event["id"], "登记赛项")
        referee_svc.run_action(referee["id"], "安排执裁")
        slot, _ = slot_svc.create_entry({
            "所属赛项": "测试跨栏", "比赛时间": "2026-09-10",
            "对阵双方": "甲 vs 乙", "场地名称": "主体育场", "裁判安排": "新裁判",
        })
        ok, _ = slot_svc.run_action(slot["id"], "发布赛程")
        assert ok is not None

        event_svc.run_action(event["id"], "撤回记录")
        blocked, msg = slot_svc.run_action(slot["id"], "发布赛程")
        assert blocked is None
        assert msg == "所属赛项「测试跨栏」尚未确认，无法发布赛程"

    def test_07_withdraw_reconfirm_invalidates_old_basis(self, fresh_store):
        """撤回后再确认推进确认序号，旧依据失效，重新安排后才能发布。"""
        from app.services.sport_event import SportEventService
        from app.services.referee import RefereeService
        from app.services.match_slot import MatchSlotService

        event_svc = SportEventService()
        referee_svc = RefereeService()
        slot_svc = MatchSlotService()

        event = _make_event(event_svc, "测试跨栏")
        referee = _make_referee(referee_svc, "新裁判", "测试跨栏")
        event_svc.run_action(event["id"], "登记赛项")
        referee_svc.run_action(referee["id"], "安排执裁")
        slot, _ = slot_svc.create_entry({
            "所属赛项": "测试跨栏", "比赛时间": "2026-09-10",
            "对阵双方": "甲 vs 乙", "场地名称": "主体育场", "裁判安排": "新裁判",
        })
        slot_svc.run_action(slot["id"], "发布赛程")

        event_svc.run_action(event["id"], "撤回记录")
        reconfirmed, _ = event_svc.run_action(event["id"], "登记赛项")
        assert reconfirmed["确认序号"] == 2

        stale, msg = slot_svc.run_action(slot["id"], "发布赛程")
        assert stale is None and "执裁核验依据已失效" in msg

        reassigned, _ = referee_svc.run_action(referee["id"], "安排执裁")
        assert reassigned["执裁核验结果"]["确认序号"] == 2
        republished, _ = slot_svc.run_action(slot["id"], "发布赛程")
        assert republished is not None and republished["status"] == "已确认"

    def test_08_other_event_basis_cannot_be_carried_into_publish(self, fresh_store):
        """其他项目的执裁依据不得被同一裁判带进场次发布。"""
        from app.services.sport_event import SportEventService
        from app.services.referee import RefereeService
        from app.services.match_slot import MatchSlotService

        event_svc = SportEventService()
        referee_svc = RefereeService()
        slot_svc = MatchSlotService()

        event = _make_event(event_svc, "测试跨栏")
        event_svc.run_action(event["id"], "登记赛项")
        referee = _make_referee(referee_svc, "异项裁判", "男子100米", "2026-09-12")
        referee_svc.run_action(referee["id"], "安排执裁")

        slot, _ = slot_svc.create_entry({
            "所属赛项": "测试跨栏", "比赛时间": "2026-09-12",
            "对阵双方": "戊 vs 己", "场地名称": "田径场沙坑", "裁判安排": "异项裁判",
        })
        result, msg = slot_svc.run_action(slot["id"], "发布赛程")
        assert result is None and "不匹配赛项" in msg

    def test_09_legacy_referee_backfilled_on_publish(self, fresh_store):
        """先前已安排的存量记录没有核验留痕时，发布按同一判定补核。"""
        from app.services.match_slot import MatchSlotService
        from app.verification import verification

        slot_svc = MatchSlotService()
        # 周裁判是 seed 中已确认但无执裁核验结果的存量裁判
        assert not verification.find_referee("周裁判").get("执裁核验结果")

        slot, _ = slot_svc.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-01",
            "对阵双方": "庚 vs 辛", "场地名称": "主体育场", "裁判安排": "周裁判",
        })
        published, msg = slot_svc.run_action(slot["id"], "发布赛程")
        assert published is not None and msg == "场次已发布赛程"

        referee = verification.find_referee("周裁判")
        assert referee["执裁核验结果"]["核验编号"]
        backfill = verification.latest_record("周裁判", "安排执裁")
        assert "补核" in backfill["备注说明"]
        publish_record = verification.latest_record("周裁判", "场次发布")
        assert publish_record["来源核验"] == backfill["核验编号"]

    def test_10_verification_records_survive_restart(self, tmp_path, monkeypatch):
        """重启后按原动作关联记录仍能追查使用的判定依据。"""
        db_path = str(tmp_path / "restart.sqlite3")
        for key in list(sys.modules):
            if key.startswith("app.") or key == "app":
                del sys.modules[key]
        with patch.dict(os.environ, {"WORKBENCH_DB": db_path}):
            import app.store as mod_store
            mod_store.store = mod_store.Store()
            for n in ["sport_event", "referee", "match_slot"]:
                importlib.import_module(f"app.services.{n}")
            from app.services.sport_event import SportEventService
            from app.services.referee import RefereeService
            from app.services.match_slot import MatchSlotService

            event_svc, referee_svc, slot_svc = (
                SportEventService(), RefereeService(), MatchSlotService()
            )
            event = _make_event(event_svc, "测试跨栏")
            referee = _make_referee(referee_svc, "新裁判", "测试跨栏")
            event_svc.run_action(event["id"], "登记赛项")
            referee_svc.run_action(referee["id"], "安排执裁")
            slot, _ = slot_svc.create_entry({
                "所属赛项": "测试跨栏", "比赛时间": "2026-09-10",
                "对阵双方": "甲 vs 乙", "场地名称": "主体育场", "裁判安排": "新裁判",
            })
            slot_svc.run_action(slot["id"], "发布赛程")

        # 模拟重启：清掉模块缓存后用同一数据库重新初始化
        for key in list(sys.modules):
            if key.startswith("app.") or key == "app":
                del sys.modules[key]
        with patch.dict(os.environ, {"WORKBENCH_DB": db_path}):
            import app.store as mod_store
            mod_store.store = mod_store.Store()
            import app.verification as mod_verification

            records = mod_store.store.cross_read("verification")
            assert len(records) == 2
            assignment = next(r for r in records if r["核验用途"] == "安排执裁")
            publish = next(r for r in records if r["核验用途"] == "场次发布")
            assert assignment["赛项确认依据"]["确认状态"] == "已确认"
            assert assignment["赛项确认依据"]["确认序号"] == 1
            assert publish["来源核验"] == assignment["核验编号"]
            assert mod_verification.verification.get_record(
                assignment["核验编号"]
            )["关联记录"] == referee["id"]

    def test_11_inflight_assignment_vs_withdraw_and_publish(self, fresh_store):
        """在途执裁、赛项撤回与场次发布竞争：在途事务收尾后撤回才完成，
        发布端拿不到有效依据时按原规则被拒，重新办理可成功。"""
        import app.store as mod_store
        from app.services.sport_event import SportEventService
        from app.services.referee import RefereeService
        from app.services.match_slot import MatchSlotService
        from app.verification import verification

        event_svc = SportEventService()
        referee_svc = RefereeService()
        slot_svc = MatchSlotService()

        event = _make_event(event_svc, "测试跨栏")
        referee = _make_referee(referee_svc, "新裁判", "测试跨栏", "2026-09-13")
        event_svc.run_action(event["id"], "登记赛项")

        # 另一日期场次草稿提前登记，发布时只参与事务锁竞争
        slot, _ = slot_svc.create_entry({
            "所属赛项": "测试跨栏", "比赛时间": "2026-09-13",
            "对阵双方": "壬 vs 癸", "场地名称": "田径场沙坑", "裁判安排": "新裁判",
        })

        gate = threading.Event()
        original_record = verification.record_assignment

        def delayed_record(entry, judgment, *, backfill=False):
            gate.wait(5)
            return original_record(entry, judgment, backfill=backfill)

        verification.record_assignment = delayed_record
        inflight: dict = {}

        def inflight_assign():
            referee_svc.run_action(referee["id"], "撤回记录")
            inflight["entry"], inflight["msg"] = referee_svc.run_action(
                referee["id"], "安排执裁"
            )

        t_assign = threading.Thread(target=inflight_assign)
        withdraw_result: dict = {}
        publish_result: dict = {}

        t_assign.start()
        threading.Event().wait(0.5)

        def do_withdraw():
            withdraw_result["entry"], withdraw_result["msg"] = event_svc.run_action(
                event["id"], "撤回记录"
            )

        def do_publish():
            publish_result["entry"], publish_result["msg"] = slot_svc.run_action(
                slot["id"], "发布赛程"
            )

        t_w = threading.Thread(target=do_withdraw)
        t_p = threading.Thread(target=do_publish)
        t_w.start()
        t_p.start()
        threading.Event().wait(0.3)
        # 写锁被在途安排事务持有，撤回与发布都不能提前完成
        assert "entry" not in withdraw_result
        assert "entry" not in publish_result

        gate.set()
        t_assign.join(timeout=10)
        t_w.join(timeout=10)
        t_p.join(timeout=10)
        verification.record_assignment = original_record

        # 在途执裁在自己的有效办理时点成功，依据已落痕
        assert inflight["entry"] is not None
        assert inflight["entry"]["执裁核验结果"]["赛项确认依据"]["确认状态"] == "已确认"
        # 撤回随后完成
        assert withdraw_result["entry"]["status"] == "已撤回"
        # 发布与撤回竞争同一写锁，两种排序都合法，但结果必须与办理时点一致：
        # 撤回先拿到锁 -> 发布被原规则驳回；发布先拿到锁 -> 在有效时点成功
        if publish_result["entry"] is None:
            assert "尚未确认" in publish_result["msg"]
            # 重新确认并重新安排后，发布端按原规则重新办理成功
            event_svc.run_action(event["id"], "登记赛项")
            referee_svc.run_action(referee["id"], "安排执裁")
            retried, msg = slot_svc.run_action(slot["id"], "发布赛程")
            assert retried is not None and msg == "场次已发布赛程"
        else:
            assert publish_result["entry"]["status"] == "已确认"
            # 发布在撤回落锁前的有效窗口内完成，依据对应当前确认序号
            assert publish_result["entry"]["执裁核验结果"]["确认序号"] in (1, 2)
            # 撤回完成后，再次办理必须重新核对到失效状态
            blocked, msg = slot_svc.run_action(slot["id"], "发布赛程")
            assert blocked is None and "尚未确认" in msg

        # 在途成功操作的判定依据重启视角仍可追查（同一持久化模块）
        persisted = mod_store.store.cross_read("verification")
        inflight_verdict = next(
            r for r in persisted
            if r["核验用途"] == "安排执裁" and r["裁判姓名"] == "新裁判"
            and r["关联记录"] == referee["id"]
        )
        assert inflight_verdict["赛项确认依据"]["确认状态"] == "已确认"
