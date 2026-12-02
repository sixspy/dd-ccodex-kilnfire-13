# kilnfire-13 锁册 · 版本入仓互斥

锁册另起，登记本轮新增的互斥锁占位键与争用留痕规则。运行期载体为现网既有
`lock_holders`（`lock_key` 主键）与 `contention_traces`（争用痕）两张表，
未新造锁表、未改鉴权。

## 锁键登记

| 项 | 值 |
| --- | --- |
| 占位键（字面） | **`版本入仓互斥`** |
| 代码常量 | `backend/locks_svc.py :: ENTRY_MUTEX_KEY = "版本入仓互斥"` |
| 锁类型 | 数据库原子租约（SQLite `BEGIN IMMEDIATE` 占位 + TTL），跨用户互斥、同用户重入接管 |
| 临界区 | ① 测温曲线「细项封存升版」`POST /api/curves/{firing_id}/seal-upgrade`；② 货位仓「版本对齐 + 正式入仓」`POST /api/warehouse/puts` |
| 持锁方式 | 页面/脚本先 `POST /api/locks/acquire {"lock_key":"版本入仓互斥"}`，业务端点内 `locks_svc.require_holder(conn, key, user)` 验租约 |
| TTL | 页面 180s；并发测试/双会话脚本 60s；缺省 120s |
| 释放 | `POST /api/locks/release?lock_key=版本入仓互斥`（仅持锁人）；异常/过期由 TTL 兜底 |

## 争用语义（败方规则）

1. 并发双请同一键时，抢锁动作在 `BEGIN IMMEDIATE` 原子临界区内完成：
   恰好一路 `200`（写 `contention_traces.result='won'`，upsert `lock_holders`），
   另一路 `409`（写一条 `result='lost'` 争用痕后提交）。
2. **败方只留版本争用痕**：不得继续执行正式写入；`warehouse_puts` 正式货位册
   禁出现第二笔，`warehouse_slots.used` 不得重复累加。
3. 即便败方绕过页面直接打 `/api/warehouse/puts`，服务端 `require_holder` 仍以
   `409 未持锁不得写正式` 拒绝且零落笔（见 `tests/kf_f13_race_ver.py::
   test_race_traces_survive_but_formal_book_has_no_loser_row`）。
4. 版本错位（持锁成功但钉版 != 现行版）不属于锁争用，走 `warehouse.put.blocked`
   审计 + `409 串版检选禁入仓`，事务回滚保证正式货位零落笔。

## 与既有锁键的关系（不混用、不替换）

- `curve-seal`：首次曲线封存的既有锁，测温曲线页沿用。
- `inspect-write`：正式检选登记的既有锁，出窑检选页沿用。
- `版本入仓互斥`：kilnfire-13 新增，专管「封存版本升版 ↔ 检选入仓」的版本错位临界区。
- 三个键各司其职；甲路径的版本对齐终判在货位仓事务内，锁只负责把并发临界区序列化。

## 验证留痕

- `tests/kf_f13_race_ver.py` 4 项全绿（含真实线程并发与 TestClient 双会话）。
- `scripts/kf_f13_race_dual.py` 对真实 uvicorn 双会话执行，
  日志 `docs/kf_f13_evidence/race_dual_after.log`：
  `A1~A6` 与 `B1~B7` 共 13 项 PASS，`KF13_DUAL_VERDICT=OK`。
- 红相（旧码无原子占位，并发两路均 200 双成）：
  `docs/kf_f13_evidence/pytest_red.log` 中
  `test_concurrent_acquire_two_parties_...` 实际输出 `[200, 200]`、
  `test_concurrent_dual_puts_...` 两路 `put=200 {"ok":true}`。
