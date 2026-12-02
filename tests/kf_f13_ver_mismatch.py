"""kilnfire-13 失败测甲 · 版本错位的正式入仓行盯防。

工单：检选分级读到旧封存版本号，货位仓仍按旧版写入正式入仓。
夹具「检选读旧封存版仍正式入仓」时间线：
  封存 V1 → 检选页读 V1 登记批次 L（钉 seal_version_id=V1）
  → 细项封存升版 V2（现行）→ 货位仓对 L 发起正式入仓。

甲写法（本枪唯一选定路径，见 docs/kf_f13_取舍册.md）：
  版本对齐与正式入仓在货位仓同一事务内判定；串版/新版外键缺失时
  直接 409 回滚 —— warehouse_puts 零落笔、warehouse_slots.used 不动。
  合规入仓行必须钉死现行新版 curve_seals.id 外键。

红相：现码无版本模型、无升版端点、入仓只看 aligned_seal 布尔，
本文件在修复前全部见红（见 docs/kf_f13_evidence/pytest_red.log）。
"""
from __future__ import annotations

import kf_f13_support as kf

MUTEX_KEY = kf.MUTEX_KEY


def test_fixture_stale_seal_read_still_formal_put_incident_is_blocked(client):
    """夹具「检选读旧封存版仍正式入仓」：升版后旧批入仓必须零落笔。"""
    h = kf.auth_headers(client, "chief")

    fid, seal_v1 = kf.create_sealed_firing(client, h, "KF13-A-STALE-01")
    v1_id = seal_v1["id"]
    lot = kf.create_inspect_lot(
        client, h, fid, qty=12, seal_version_id=v1_id,
        note="检选页读到旧封存版本 V1 后登记",
    )
    lot_id = lot["id"]

    # 细项封存升版 → V2 成为现行版本
    acq_status, up = kf.upgrade_seal(client, h, fid, change_note="细项复核升版 V2")
    assert acq_status == 200, f"升版前抢锁失败: {acq_status}"
    assert up.status_code == 200, f"升版端点缺失或失败: {up.status_code} {up.text}"
    seal_v2 = up.json()
    v2_id = seal_v2["id"]
    assert v2_id != v1_id
    assert seal_v2["version_no"] == 2
    assert seal_v2["is_current"] == 1

    # 升版后检选页若仍拿旧版批次去货位仓正式入仓 —— 甲路径必须同事务拒掉
    bay_before = kf.db_one("SELECT used FROM warehouse_slots WHERE bay_code=?", (kf.SEED_BAY,))
    acq_put, pr = kf.put_stock(client, h, lot_id, bay_code=kf.SEED_BAY, qty=12)
    assert acq_put.status_code == 200, f"入仓前抢版本互斥锁失败: {acq_put.text}"
    assert pr.status_code == 409, f"串版入仓必须 409，实际 {pr.status_code}: {pr.text}"
    detail = pr.json().get("detail", "")
    assert "串版" in detail or "版本" in detail, f"拒因必须点明版本错位: {detail}"

    # 正式货位册：该批次零入仓行（盯 formal 入仓行不得插入）
    rows = kf.db_rows(
        "SELECT * FROM warehouse_puts WHERE inspect_lot_id=?", (lot_id,)
    )
    assert rows == [], f"串版批次不得产生正式入仓行，实际: {rows}"

    # 货位容量不得有任何增减（与入仓行同事务回滚）
    bay_after = kf.db_one("SELECT used FROM warehouse_slots WHERE bay_code=?", (kf.SEED_BAY,))
    assert bay_after["used"] == bay_before["used"] == 40, (
        f"串版拒入后货位 used 必须不变，before={bay_before} after={bay_after}"
    )

    # 阻断必须留审计痕（操作审计页可追），且动作名可识别
    blocked = kf.db_rows(
        "SELECT * FROM audit_events WHERE action='warehouse.put.blocked' ORDER BY id DESC LIMIT 1"
    )
    assert blocked, "串版阻断必须写 warehouse.put.blocked 审计"
    assert str(lot_id) in blocked[0]["entity"] or blocked[0]["entity"].endswith(f"lot:{lot_id}")


def test_missing_new_version_fk_means_zero_formal_write(client):
    """升版入仓专核：新版外键缺失（历史/脏数据批次）则正式货位零落笔。"""
    h = kf.auth_headers(client, "chief")
    fid, seal_v1 = kf.create_sealed_firing(client, h, "KF13-A-NOFK-01")

    # 直接构造一条缺封存版本外键的正式检选批次（模拟旧库卷/外键缺失）
    lot_id = kf.db_exec(
        """
        INSERT INTO inspect_lots(firing_id, grade, qty, aligned_seal, seal_version_id,
                                 created_at, operator, note)
        VALUES (?, '合格', 5, 1, NULL, '2026-12-02T08:00:00+00:00', 'inspector', '旧版外键缺失')
        """,
        (fid,),
    )

    _, pr = kf.put_stock(client, h, lot_id, bay_code=kf.EMPTY_BAY, qty=5)
    assert pr.status_code == 409, f"新版外键缺失必须拒入: {pr.status_code} {pr.text}"
    assert "外键" in pr.json()["detail"] or "版本" in pr.json()["detail"]

    rows = kf.db_rows("SELECT * FROM warehouse_puts WHERE inspect_lot_id=?", (lot_id,))
    assert rows == [], "外键缺失时正式货位零落笔"
    bay = kf.db_one("SELECT used FROM warehouse_slots WHERE bay_code=?", (kf.EMPTY_BAY,))
    assert bay["used"] == 0


def test_current_version_lot_put_pins_new_version_fk(client):
    """升版后按现行新版检选入仓：正式行必须钉新版外键且容量同事务更新。"""
    h = kf.auth_headers(client, "chief")
    fid, seal_v1 = kf.create_sealed_firing(client, h, "KF13-A-ALIGNED-01")
    old_lot = kf.create_inspect_lot(client, h, fid, qty=3, seal_version_id=seal_v1["id"])

    _, up = kf.upgrade_seal(client, h, fid)
    assert up.status_code == 200, up.text
    v2 = up.json()

    # 检选页刷新后读到现行 V2，按新版登记批次
    new_lot = kf.create_inspect_lot(client, h, fid, qty=7, seal_version_id=v2["id"])
    assert new_lot["seal_version_id"] == v2["id"]

    acq_put, pr = kf.put_stock(client, h, new_lot["id"], bay_code=kf.EMPTY_BAY, qty=7)
    assert acq_put.status_code == 200, acq_put.text
    assert pr.status_code == 200, f"对齐新版的入仓应成功: {pr.status_code} {pr.text}"

    rows = kf.db_rows(
        "SELECT * FROM warehouse_puts WHERE inspect_lot_id=?", (new_lot["id"],)
    )
    assert len(rows) == 1, f"合规入仓应恰好一行 formal put，实际 {rows}"
    put_row = rows[0]
    assert put_row["seal_version_id"] == v2["id"], (
        f"正式入仓行必须钉现行新版外键 {v2['id']}，实际 {put_row.get('seal_version_id')}"
    )

    bay = kf.db_one("SELECT used FROM warehouse_slots WHERE bay_code=?", (kf.EMPTY_BAY,))
    assert bay["used"] == 7, f"容量应随入仓同事务 +7，实际 {bay['used']}"

    aud = kf.db_one(
        "SELECT detail FROM audit_events WHERE action='warehouse.put' ORDER BY id DESC LIMIT 1"
    )
    assert aud and str(v2["id"]) in aud["detail"], f"入仓审计必须带新版外键: {aud}"

    # 旧版批次 old_lot 即便在新版生效后尝试入仓，仍被堵（同一条路径）
    _, pr_old = kf.put_stock(client, h, old_lot["id"], bay_code=kf.EMPTY_BAY, qty=3)
    assert pr_old.status_code == 409
    assert len(kf.db_rows("SELECT * FROM warehouse_puts WHERE inspect_lot_id=?", (old_lot["id"],))) == 0


def test_put_without_version_mutex_lease_is_rejected(client):
    """货位仓路径必须持「版本入仓互斥」锁才准写正式（锁册键在路径上生效）。"""
    h = kf.auth_headers(client, "chief")
    fid, seal_v1 = kf.create_sealed_firing(client, h, "KF13-A-NOLOCK-01")
    lot = kf.create_inspect_lot(client, h, fid, qty=2, seal_version_id=seal_v1["id"])

    pr = client.post(
        "/api/warehouse/puts",
        headers=h,
        json={
            "inspect_lot_id": lot["id"],
            "bay_code": kf.EMPTY_BAY,
            "qty": 2,
            "lock_key": MUTEX_KEY,
        },
    )
    assert pr.status_code == 409, f"未持互斥锁不得写正式入仓: {pr.status_code} {pr.text}"
    assert kf.db_rows("SELECT * FROM warehouse_puts WHERE inspect_lot_id=?", (lot["id"],)) == []


def test_warehouse_page_wires_mutex_and_version_pin(client):
    """页面侧盯防：货位仓页必须走「版本入仓互斥」锁并携带 lock_key（禁只改检选页版本字）。"""
    src = kf.read_repo_file("frontend/js/views/warehouse_bay.js")
    assert "版本入仓互斥" in src, "货位仓页入仓前必须抢锁册键 版本入仓互斥"
    assert "lock_key" in src, "货位仓页入仓请求必须带 lock_key"
    assert "seal_version" in src or "封存版本" in src, "货位仓页必须展示入仓行钉住的封存版本"


def test_curve_page_exposes_upgrade_and_versions(client):
    """测温曲线页必须能触发升版并展示版本序列（升版动作的页面入口在曲线页）。"""
    src = kf.read_repo_file("frontend/js/views/curve_seal.js")
    assert "seal-upgrade" in src, "测温曲线页必须有升版调用"
    assert "seal_versions" in src or "version_no" in src, "测温曲线页必须展示封存版本号/序列"
    assert "版本入仓互斥" in src, "升版必须抢同一把 版本入仓互斥 锁"
