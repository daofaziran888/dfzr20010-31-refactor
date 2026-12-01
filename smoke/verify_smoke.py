"""手工冒烟：验证共用执裁核验的完整链路（含并发在途与重启追查）。"""
import os
import sys
import tempfile
import threading
from unittest.mock import patch

sys.path.insert(0, "/workspace/backend")

with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"WORKBENCH_DB": f"{tmp}/smoke.sqlite3"}):
    import app.store as mod_store
    from app.services.sport_event import SportEventService
    from app.services.referee import RefereeService
    from app.services.match_slot import MatchSlotService
    from app.verification import verification

    event_svc = SportEventService()
    referee_svc = RefereeService()
    slot_svc = MatchSlotService()

    # 1. 全新赛项（草稿），裁判登记允许引用尚未确认的已存在赛项
    ev, errs = event_svc.create_entry({
        "项目名称": "测试跨栏", "组别分类": "成年组",
        "场地需求": "主体育场",
    })
    print("create event:", ev["id"], ev["status"], errs)

    ref, errs = referee_svc.create_entry({
        "裁判姓名": "新裁判", "执裁项目": "测试跨栏",
        "资格等级": "国家级", "可执裁时段": "2026-09-10",
    })
    print("register referee on unconfirmed event:", ref is not None, errs)
    assert ref is not None

    # 2. 未确认赛项上安排执裁必须驳回（执行口径）
    r2, msg = referee_svc.run_action(ref["id"], "安排执裁")
    print("assign on unconfirmed ->", r2 is None, "|", msg)
    assert r2 is None and "尚未确认" in msg

    # 3. 确认赛项，再安排 -> 写入执裁核验结果（带当时确认依据）
    e2, _ = event_svc.run_action(ev["id"], "登记赛项")
    print("confirm event: epoch=", e2.get("确认序号"))
    assert e2["确认序号"] == 1

    r3, msg = referee_svc.run_action(ref["id"], "安排执裁")
    print("assign after confirm ->", r3["status"], "|", msg)
    assert r3["执裁核验结果"]["确认序号"] == 1
    first_verdict_id = r3["执裁核验结果"]["核验编号"]

    # 4. 场次发布据执裁核验结果确认排班资格
    slot, _ = slot_svc.create_entry({
        "所属赛项": "测试跨栏", "比赛时间": "2026-09-10",
        "对阵双方": "甲 vs 乙", "场地名称": "主体育场", "裁判安排": "新裁判",
    })
    pub, pmsg = slot_svc.run_action(slot["id"], "发布赛程")
    print("publish:", pub["status"], "|", pmsg)
    assert pub["status"] == "已确认"
    assert pub["执裁核验结果"]["核验编号"] != first_verdict_id

    # 5. 确认之后再办理的请求仍核对生效状态：重复发布（赛项仍有效，应成功并再次留痕）
    pub_again, _ = slot_svc.run_action(slot["id"], "发布赛程")
    print("re-publish while effective:", pub_again is not None)
    assert pub_again is not None

    # 6. 撤回赛项 -> 再办理立即被拒
    wd, wmsg = event_svc.run_action(ev["id"], "撤回记录")
    print("withdraw event:", wd["status"], "|", wmsg)
    pub_wd, pmsg_wd = slot_svc.run_action(slot["id"], "发布赛程")
    print("publish after withdraw ->", pub_wd is None, "|", pmsg_wd)
    assert pub_wd is None and "尚未确认" in pmsg_wd

    # 7. 重新确认推进序号 -> 旧执裁依据失效；重新安排后才能发布
    ev3, _ = event_svc.run_action(ev["id"], "登记赛项")
    print("re-confirm epoch:", ev3.get("确认序号"))
    assert ev3["确认序号"] == 2
    pub_stale, pmsg_stale = slot_svc.run_action(slot["id"], "发布赛程")
    print("publish with stale verdict ->", pub_stale is None, "|", pmsg_stale)
    assert pub_stale is None and "已失效" in pmsg_stale

    r4, _ = referee_svc.run_action(ref["id"], "安排执裁")
    print("re-assign epoch:", r4["执裁核验结果"]["确认序号"])
    assert r4["执裁核验结果"]["确认序号"] == 2
    pub_ok, pmsg_ok = slot_svc.run_action(slot["id"], "发布赛程")
    print("publish after re-assign:", pub_ok["status"], "|", pmsg_ok)
    assert pub_ok["status"] == "已确认"

    # 8. 其他项目的执裁依据不得被同一裁判带进场次发布
    ref2, _ = referee_svc.create_entry({
        "裁判姓名": "异项裁判", "执裁项目": "男子100米",
        "资格等级": "一级", "可执裁时段": "2026-09-12",
    })
    referee_svc.run_action(ref2["id"], "安排执裁")
    slot3, _ = slot_svc.create_entry({
        "所属赛项": "测试跨栏", "比赛时间": "2026-09-12",
        "对阵双方": "戊 vs 己", "场地名称": "田径场沙坑", "裁判安排": "异项裁判",
    })
    pub_x, pmsg_x = slot_svc.run_action(slot3["id"], "发布赛程")
    print("cross-event referee ->", pub_x is None, "|", pmsg_x)
    assert pub_x is None and "不匹配" in pmsg_x

    # 9. 存量裁判（seed 中无核验结果）发布时按同一判定补核留痕
    slot4, _ = slot_svc.create_entry({
        "所属赛项": "男子100米", "比赛时间": "2026-09-01",
        "对阵双方": "庚 vs 辛", "场地名称": "主体育场", "裁判安排": "周裁判",
    })
    pub6, pmsg6 = slot_svc.run_action(slot4["id"], "发布赛程")
    print("legacy referee backfill:", pub6["status"], "|", pmsg6)
    assert pub6["status"] == "已确认"
    zhou = verification.find_referee("周裁判")
    assert zhou["执裁核验结果"]["核验编号"]

    # 10. 并发在途：安排执裁已读依据未写回时，赛项撤回与场次发布同时介入
    # 预先登记另一日期的场次草稿（赛项此时仍有效），发布动作只参与锁竞争
    slot5, _ = slot_svc.create_entry({
        "所属赛项": "测试跨栏", "比赛时间": "2026-09-13",
        "对阵双方": "壬 vs 癸", "场地名称": "田径场沙坑", "裁判安排": "新裁判",
    })
    # 测试内直接调整裁判可执裁日，避开同日同时段冲突的既有规则
    with mod_store.store.edit("referee"):
        next(r for r in mod_store.store.rows("referee")
             if r["裁判姓名"] == "新裁判")["可执裁时段"] = "2026-09-13"

    gate = threading.Event()
    original_record = verification.record_assignment

    def delayed_record(referee, judgment, *, backfill=False):
        gate.wait(5)
        return original_record(referee, judgment, backfill=backfill)

    verification.record_assignment = delayed_record
    inflight_result = {}

    def inflight_assign():
        # 先把裁判撤回成草稿，再让安排动作在事务中途挂起
        referee_svc.run_action(ref["id"], "撤回记录")
        inflight_result["entry"], inflight_result["msg"] = referee_svc.run_action(
            ref["id"], "安排执裁"
        )

    t_assign = threading.Thread(target=inflight_assign)
    t_withdraw = {}
    t_publish = {}

    t_assign.start()
    # 等在途事务真正进入挂起点（已读取确认依据、尚未写回）
    threading.Event().wait(0.5)

    def do_withdraw():
        t_withdraw["entry"], t_withdraw["msg"] = event_svc.run_action(
            ev["id"], "撤回记录"
        )

    def do_publish():
        t_publish["entry"], t_publish["msg"] = slot_svc.run_action(
            slot5["id"], "发布赛程"
        )

    t_w = threading.Thread(target=do_withdraw)
    t_p = threading.Thread(target=do_publish)
    t_w.start()
    t_p.start()
    threading.Event().wait(0.3)
    print("withdraw blocked while assignment in-flight:",
          "entry" not in t_withdraw, "| publish blocked:", "entry" not in t_publish)
    assert "entry" not in t_withdraw and "entry" not in t_publish
    gate.set()
    t_assign.join(timeout=10)
    t_w.join(timeout=10)
    t_p.join(timeout=10)
    verification.record_assignment = original_record

    print("in-flight assignment finished:", inflight_result["entry"] is not None,
          "| epoch:", inflight_result["entry"]["执裁核验结果"]["确认序号"])
    print("withdraw completed after lock release:", t_withdraw["entry"]["status"])
    print("publish outcome ->", "rejected" if t_publish["entry"] is None else "confirmed",
          "|", t_publish["msg"])
    # 在途执裁在自己的有效时点收尾成功；撤回随后完成；
    # 发布与撤回竞争写锁，两种排序都合法，结果必须与办理时点一致
    assert inflight_result["entry"] is not None
    assert t_withdraw["entry"]["status"] == "已撤回"
    if t_publish["entry"] is None:
        assert "尚未确认" in t_publish["msg"]
        # 发布端按原规则重新办理：再确认 + 重新安排后可发布
        event_svc.run_action(ev["id"], "登记赛项")
        referee_svc.run_action(ref["id"], "安排执裁")
        pub_retry, retry_msg = slot_svc.run_action(slot5["id"], "发布赛程")
        print("re-process publish per original rule:", pub_retry is not None, "|", retry_msg)
        assert pub_retry is not None
    else:
        assert t_publish["entry"]["status"] == "已确认"
        blocked, blocked_msg = slot_svc.run_action(slot5["id"], "发布赛程")
        print("re-process after withdraw blocked:", blocked is None, "|", blocked_msg)
        assert blocked is None and "尚未确认" in blocked_msg

    # 11. 重启后追查已成功操作用过的判定依据
    store2 = mod_store.Store()
    persisted = store2.cross_read("verification")
    print(f"records traceable after restart: {len(persisted)}")
    inflight_verdict = next(
        r for r in persisted
        if r["核验用途"] == "安排执裁" and r["裁判姓名"] == "新裁判"
        and r["关联记录"] == ref["id"]
    )
    print("in-flight verdict basis after restart:", inflight_verdict["赛项确认依据"])
    assert inflight_verdict["赛项确认依据"]["确认状态"] == "已确认"
    publish_records = [r for r in persisted if r["核验用途"] == "场次发布"]
    assert all(r["来源核验"] for r in publish_records), "发布记录必须引用安排依据"
    backfill = next(r for r in persisted if "补核" in r["备注说明"])
    print("backfill record:", backfill["核验编号"], "->", backfill["赛项"])

print("SMOKE OK")
