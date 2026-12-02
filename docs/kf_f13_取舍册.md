# kilnfire-13 取舍册 · 检选串版封存禁入仓

- 题号：**kilnfire-13**
- 能力主链：**检选串版封存禁入仓**
- 领域：其它垂类 · 工艺窑业（陶瓷窑炉烧成与出窑检选）
- 状态：**已选定甲写法并落地；当轮锁死，不混搭乙写法，不开旁门**
- 鉴权：沿用 `backend/auth.py` 现网会话令牌（chief / firer / inspector，`kiln-<user>`），未改。
- 库卷：沿用 `data/kilnfire.db`（docker 挂载卷 `./data:/data`），仅做无损增量迁移；
  迁移前原件备份于 `docs/kf_f13_evidence/kilnfire.db.prekf13.bak`。

## 1. 事故（先用夹具复现，再动库码）

夹具「**检选读旧封存版仍正式入仓**」时间线：

1. 窑次写测温点 → 持 `curve-seal` 锁封存，得封存版本 **V1**（`curve_seals.id=2`）；
2. 出窑检选页读到 V1，登记正式检选批次 `L=1`（旧码无版本列，`seal_version_id` 字段被忽略，
   `inspect_lots.aligned_seal=1` 即被视为对齐）；
3. 细项封存升版，现行换发 **V2**；
4. 货位仓 `POST /api/warehouse/puts` 只校验 `aligned_seal` 布尔，不比对版本 ——
   旧码返回 `200 {"ok":true}`，插入正式入仓行 `warehouse_puts.id=1`（无版本外键），
   `W-A1.used 40→52`。

红相证据：`docs/kf_f13_evidence/repro_before.log`
（`KF13_REPRO_VERDICT=INCIDENT_REPRODUCED`）。
三测红相：`docs/kf_f13_evidence/pytest_red.log`（13 failed / 1 passed；
竞态当场捕获并发抢锁 `[200,200]`、双入仓均 `ok:true` 的无锁双成）。

## 2. 两路写法与取舍

| 路 | 机制 | 串版时正式货位 | 本轮裁决 |
| --- | --- | --- | --- |
| **甲** | 版本对齐与正式入仓在**同一事务**内判定；锁册键 `版本入仓互斥` 原子租约护临界区；串版/新版外键缺失即 409 回滚 | **零落笔**（无 `warehouse_puts` 行、`used` 不动） | **选定** |
| 乙 | 串版沉影子入仓草案（新影子表），正式货位升正前不动，对齐后原子迁入 | 先零正式行，后补迁移 | **本轮不选** |

取舍理由（正文）：

- 工单能力钉名是「**禁入仓**」，语义是硬闸而非缓办；甲路径把正确性钉在入仓落库路径本身，
  与「入仓落库正确性钉在路径」「盯点落在封存版本与入仓行错位」完全同构。
- 甲不需要新增影子入仓草案表与二次迁入状态机，避免在同一服务里叠床架屋；
  既有 `shadow_inspect` / `shadow_curve_edits` 是曲线纠错与检选旁路的旧通道，
  本轮**不**把串版入仓改走影子，也**不**新增 `shadow_warehouse_puts` 之类的乙路径构件，
  以满足「只能走其中一路禁止混搭」。
- 甲的失败语义是整笔事务回滚，天然保证「正式货位册禁第二笔」与容量不重复加；
  配合原子锁，并发双请时败方只留 `contention_traces(lost)` 争用痕。
- 乙的「影子草案 + 对齐后原子迁入」作为另一条枪的备选保留在 `fixtures/process_notes.md`
  的总口径里，本轮不实现、不预埋旁路入口。

## 3. 落地契约（甲路径）

### 3.1 库卷版本化（`backend/db.py`，无损迁移）

- `curve_seals` 由「一窑次一行、`firing_id UNIQUE`」升级为版本序列：
  `(firing_id, version_no) UNIQUE`，新增 `version_no / change_note / is_current / superseded_at`；
  旧行迁为 `version_no=1, is_current=1`，`id` 与 `seal_token` 不变。
- `inspect_lots` 增 `seal_version_id INTEGER REFERENCES curve_seals(id)`：
  检选批次钉住「页面读到的封存版本号」。
- `warehouse_puts` 增 `seal_version_id INTEGER REFERENCES curve_seals(id)`：
  **正式入仓行钉死现行新版外键**。
- `connect()` 增 `busy_timeout=8000`，并发写等待而非立刻 BUSY。

### 3.2 曲线封存服务（`backend/curve_svc.py`）

- 首封写入 `version_no=1, is_current=1`；`GET /api/curves/{id}` 返回 `seal`（现行）
  与 `seal_versions`（完整版本序列）。
- 新增 `POST /api/curves/{id}/seal-upgrade`（细项封存升版）：
  必须持锁册键 `版本入仓互斥` 租约；同事务插入 `version_no+1` 现行行、
  旧行置 `is_current=0, superseded_at`；写 `curve.seal.upgrade` 审计（含 from/to seal id）。

### 3.3 出窑检选服务（`backend/inspect_svc.py`，联改端一）

- `InspectIn` 增 `seal_version_id`（检选页读到的版本号；缺省钉现行）。
- 正式检选落 `inspect_lots.seal_version_id`，审计记录 `pinned/current/cross_version`。
  记录「当时读到哪一版」的事实，不把旧版粉饰成现行。
- `GET /api/inspect` 每行输出 `seal_version_no / current_seal_id / current_version_no /
  version_aligned / enterable`：`aligned_seal=1`（历史对齐事实）不再等同于可入仓；
  只有钉版 == 现行版时 `enterable=1`。这是破「假绿」的读模型契约。

### 3.4 货位仓服务（`backend/warehouse_svc.py`，联改端二 · 硬闸）

- `PutIn` 增 `lock_key`，默认锁册占位键 `版本入仓互斥`；入口先 `locks_svc.require_holder`。
- 入仓事务内终判：现行封存 `current`；批次钉版 `pin`。
  - 无现行封存 / `seal_version_id` 缺失（新版外键缺失）/ 钉版行不存在或跨窑 /
    `pin.id != current.id`（串版）→ 经**独立连接**写 `warehouse.put.blocked` 审计后
    抛 `409 串版检选禁入仓：…V旧#…→现行V新#…`；本连接无业务写入，关闭即回滚
    → `warehouse_puts` 零落笔、`warehouse_slots.used` 不动。
  - 通过则同事务插入 `warehouse_puts(..., seal_version_id=current.id)`（**钉新版外键**）、
    增量更新 `used`、写 `warehouse.put` 审计（含 `seal_version_id/version_no`），一起提交。
- `GET /api/warehouse` 的 puts 联表返回 `seal_version_no/run_no/lot_grade`，供货位页核版本。

### 3.5 锁争用服务（`backend/locks_svc.py`）

- 新增常量 `ENTRY_MUTEX_KEY = "版本入仓互斥"`（锁册占位键）。
- `/api/locks/acquire` 改为 `BEGIN IMMEDIATE` 原子临界区：跨用户且租约未过期时
  写 `contention_traces(result=lost)` 并 409；同用户重入接管（保持旧页面行为）。
  消除旧「先 SELECT 再 UPSERT」在并发下两路均 200 的 TOCTOU 双成。

### 3.6 页面（五页按序通读后联动）

- 测温曲线页 `curve_seal.js`：版本序列/现行 V 展示、「封存升版」按钮（抢同一互斥键）。
- 出窑检选页 `inspect_desk.js`：提交携带 `seal_version_id`（翻窑次/提交前刷新现行版）；
  列表按 `enterable/version_aligned` 渲染，旧版显式「串版 V旧→现V新·禁入仓」红标，
  删除只按 `aligned_seal` 染绿的旧写法。
- 货位仓页 `warehouse_bay.js`：入仓前抢 `版本入仓互斥`、请求带 `lock_key`；
  正式入仓记录表展示钉住的封存版本（缺外键标红）。
- 窑次看板页 `firing_board.js` + `firing_svc`：封存列显示现行版本号 `已封 Vn`。
- 操作审计页 `audit_log.js`：新动作中文标签（封存升版 / 串版入仓阻断 / 正式入仓钉新版外键）。

## 4. 验证（红 → 绿 全流程留痕）

- 三红测文件（指定文件名，已加入 `pytest.ini` 的 `python_files`）：
  - `tests/kf_f13_ver_mismatch.py`（6 项，失败测甲：串版仍插 formal 入仓行盯防 + 新 FK 缺失零落笔 + 新版钉 FK + 无锁拒入 + 页面契约）
  - `tests/kf_f13_mirage_ver.py`（4 项，失败测乙：旧版不得映成可入仓假绿 + 版本序列 + 检选页源码契约 + 审计）
  - `tests/kf_f13_race_ver.py`（4 项，争用：占位键 + 并发一胜一败一 lost 痕 + 双请入仓仅一笔 + 绕页直打被拒）
- 红相：`docs/kf_f13_evidence/pytest_red.log`（13 failed / 1 passed，修复前）。
- 绿相：`docs/kf_f13_evidence/pytest_green.log`（**14 passed**）；全量 `pytest` **19 passed**
  （含 `tests/test_smoke.py` 既有 5 项，鉴权/封存/检选旧契约不回归）。
- 事故夹具前后对比：`repro_before.log` = `INCIDENT_REPRODUCED`（200 + 1 正式行 + 容量+12）；
  `repro_after.log` = `BLOCKED_ZERO_WRITE`（409 串版点名 V1#2→V2#3，0 行，容量 40 不变）。
- 双会话并发脚本（真实 uvicorn + 临时库卷，另跑）：
  `scripts/kf_f13_race_dual.py` → `race_dual_after.log`，`KF13_DUAL_VERDICT=OK`，13 项 PASS；
  两轮运行胜方分别为 chief / inspector，证明竞态真实而不变量稳定。
- 现网库卷迁移副本演练 + 默认路径服务冒烟通过（`/tmp/smoke_mig.log`、`/tmp/smoke_live.log`）；
  八个静态资源与五页 JS 均 200，无令牌访问 `/api/inspect` 仍 401。

## 5. 本轮边界（不做的事）

- 不改 `backend/auth.py` 的账号/令牌模型；不换库、不重置种子。
- 不实现乙路径的影子入仓草案与迁入流程；不新增旁路端点让串版请求「先落正式以外的仓」。
- 不用「只改检选页版本字/徽章颜色」单点抹绿；红绿判定来自服务端版本对齐字段与货位事务硬闸。
- 其它垂类（gridclear / seedtrial / oreassay / bridgeguard）与本枪无关，未触碰。
