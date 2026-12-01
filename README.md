# 体育赛事编排调度服务

赛程主管、裁判组和代表队通过调度服务管理比赛项目、场次编排、成绩录入和排名计算，确保每个赛项的赛程不冲突、成绩可溯源。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 执裁核验

比赛项目（sport_event）的生效条件由 `app/verification.py` 统一判定，裁判安排（referee）与场次编排（match_slot）两个执行入口共用同一份核验逻辑：

- 登记受理（裁判资料登记、场次草稿登记）只要求赛项已存在，允许引用尚未确认的赛项；
- 实际执行（安排执裁、发布赛程）要求赛项当前处于有效确认；赛项每次确认都会推进「确认序号」，撤回后重新确认会使此前发出的执裁依据自动失效，须重新安排执裁；
- 安排执裁成功后把「执裁核验结果」（含当时的赛项确认依据快照）写入裁判记录，并在 `verification` 模块留痕；场次发布以该结果确认实际排班资格，属于其他赛项或已失效的依据一律驳回；
- 先前已安排、没有核验留痕的存量裁判，在首次场次发布时按同一判定补核留痕；
- 所有核验记录随业务库持久化，重启后可经 `GET /api/verification` 按原动作关联记录追查使用过的判定依据；核验记录只由系统动作写入，不接受手工登记。
