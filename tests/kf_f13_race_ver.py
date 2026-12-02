"""kilnfire-13 争用失败测 · 两路抢「版本入仓互斥」。

锁册另起的占位键为字面键 ``版本入仓互斥``（见 docs/kf_f13_锁册.md）。
事故形态：两个会话（chief / inspector）并发对同一版本-入仓临界区发起双请，
旧锁服务的 acquire 是「先 SELECT 再 UPSERT」的check-then-act，存在 TOCTOU
窗口；货位仓路径又根本不校验该键 —— 于是无锁双成：两次入仓都落 formal 行、
容量加两遍，正式货位册出现第二笔。

目标契约（甲路径 + 原子租约）：
  - 抢锁必须原子：并发两路恰好一路 won(200)、一路 lost(409)，
    败方只在 contention_traces 留 lost 痕；
  - 端到端并发入仓：败方不得写正式货位册，warehouse_puts 恰一笔、
    货位 used 只加一次；
  - 锁键名必须就是锁册占位键「版本入仓互斥」。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import kf_f13_support as kf

MUTEX_KEY = kf.MUTEX_KEY  # 「版本入仓互斥」


def _two_session_headers(client):
    return {
        "chief": kf.auth_headers(client, "chief"),
        "inspector": kf.auth_headers(client, "inspector"),
    }


def test_mutex_key_is_the_ledger_placeholder(client):
    """锁册占位键必须可直接用字面中文键抢锁并落痕。"""
    h = kf.auth_headers(client, "chief")
    r = kf.acquire_mutex(client, h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lock_key"] == "版本入仓互斥"
    holder = kf.db_one("SELECT * FROM lock_holders WHERE lock_key=?", (MUTEX_KEY,))
    assert holder is not None and holder["holder"] == "chief"


def test_concurrent_acquire_two_parties_exactly_one_winner_one_loser_trace(client):
    """并发双请抢同一把锁：原子占位，恰好一胜一败，败方只留争用痕。"""
    heads = _two_session_headers(client)
    barrier = threading.Barrier(2)
    outcomes: list[dict] = []
    lock = threading.Lock()

    def grab(actor: str) -> dict:
        barrier.wait()
        r = client.post(
            "/api/locks/acquire",
            headers=heads[actor],
            json={"lock_key": MUTEX_KEY, "ttl_seconds": 60},
        )
        with lock:
            outcomes.append({"actor": actor, "status": r.status_code, "body": r.json() if r.content else {}})
        return r.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(grab, ["chief", "inspector"]))

    assert sorted(statuses) == [200, 409], f"必须恰好一路持锁成功一路 409，实际 {statuses} / {outcomes}"
    loser = next(o for o in outcomes if o["status"] == 409)
    assert "锁" in str(loser["body"].get("detail", ""))

    traces = kf.db_rows(
        "SELECT actor, result FROM contention_traces WHERE lock_key=? ORDER BY id",
        (MUTEX_KEY,),
    )
    won = [t for t in traces if t["result"] == "won"]
    lost = [t for t in traces if t["result"] == "lost"]
    assert len(won) == 1, f"恰好一条 won 痕: {traces}"
    assert len(lost) == 1, f"败方只留一条 lost 争用痕: {traces}"
    assert lost[0]["actor"] != won[0]["actor"]

    holders = kf.db_rows("SELECT holder FROM lock_holders WHERE lock_key=?", (MUTEX_KEY,))
    assert len(holders) == 1 and holders[0]["holder"] == won[0]["actor"]


def test_concurrent_dual_puts_never_land_second_formal_row(client):
    """双会话并发入仓：抢锁败方不写正式；formal 货位册禁第二笔。"""
    h_chief = kf.auth_headers(client, "chief")
    h_insp = kf.auth_headers(client, "inspector")

    fid, seal_v1 = kf.create_sealed_firing(client, h_chief, "KF13-R-RACE-01")
    lot = kf.create_inspect_lot(
        client, h_chief, fid, qty=5, seal_version_id=seal_v1["id"],
        note="并发双请争用批次",
    )
    lot_id = lot["id"]

    barrier = threading.Barrier(2)
    results: list[dict] = []
    rlock = threading.Lock()

    def session_put(actor: str, h: dict) -> dict:
        barrier.wait()
        # 页面路径：先抢「版本入仓互斥」；败方不得继续写入
        acq = client.post(
            "/api/locks/acquire",
            headers=h,
            json={"lock_key": MUTEX_KEY, "ttl_seconds": 60},
        )
        put_status = None
        put_body = None
        if acq.status_code == 200:
            pr = client.post(
                "/api/warehouse/puts",
                headers=h,
                json={
                    "inspect_lot_id": lot_id,
                    "bay_code": kf.EMPTY_BAY,
                    "qty": 5,
                    "lock_key": MUTEX_KEY,
                },
            )
            put_status = pr.status_code
            put_body = pr.json() if pr.content else {}
        with rlock:
            results.append({"actor": actor, "acquire": acq.status_code, "put": put_status, "put_body": put_body})
        return results[-1]

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda a_h: session_put(*a_h), [("chief", h_chief), ("inspector", h_insp)]))

    acquires = sorted(r["acquire"] for r in results)
    assert acquires == [200, 409], f"并发抢锁必须一胜一败: {results}"
    put_ok = [r for r in results if r["put"] == 200]
    assert len(put_ok) == 1, f"恰有一路正式入仓成功: {results}"
    assert all(r["put"] is None or r["put"] == 409 for r in results if r["acquire"] == 409)

    puts = kf.db_rows(
        "SELECT id, seal_version_id, qty FROM warehouse_puts WHERE inspect_lot_id=?",
        (lot_id,),
    )
    assert len(puts) == 1, f"正式货位册不得有第二笔，实际 {puts}"
    assert puts[0]["qty"] == 5
    assert puts[0]["seal_version_id"] == seal_v1["id"], "唯一入仓行必须钉住当前新版外键"

    bay = kf.db_one("SELECT used FROM warehouse_slots WHERE bay_code=?", (kf.EMPTY_BAY,))
    assert bay["used"] == 5, f"容量只能加一次 5，实际 used={bay['used']}"

    lost = kf.db_rows(
        "SELECT actor, result FROM contention_traces WHERE lock_key=? AND result='lost'",
        (MUTEX_KEY,),
    )
    assert len(lost) == 1, f"败方只留版本争用痕: {lost}"


def test_race_traces_survive_but_formal_book_has_no_loser_row(client):
    """败方即便直接打入仓端点（绕过页面抢锁），服务端 require_holder 也拒，零落笔。"""
    h_insp = kf.auth_headers(client, "inspector")
    h_chief = kf.auth_headers(client, "chief")
    fid, seal_v1 = kf.create_sealed_firing(client, h_chief, "KF13-R-BYPASS-01")
    lot = kf.create_inspect_lot(client, h_chief, fid, qty=4, seal_version_id=seal_v1["id"])

    # chief 持有锁（模拟胜方临界区在途）
    acq = kf.acquire_mutex(client, h_chief)
    assert acq.status_code == 200

    # inspector 未持锁直接打正式入仓路径
    pr = client.post(
        "/api/warehouse/puts",
        headers=h_insp,
        json={"inspect_lot_id": lot["id"], "bay_code": kf.EMPTY_BAY, "qty": 4, "lock_key": MUTEX_KEY},
    )
    assert pr.status_code == 409, pr.text
    assert kf.db_rows("SELECT * FROM warehouse_puts WHERE inspect_lot_id=?", (lot["id"],)) == []
