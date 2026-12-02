#!/usr/bin/env python3
"""kilnfire-13 双会话并发脚本（另跑，不走 pytest）。

起一个真实 uvicorn（临时库卷，不碰现网 data/kilnfire.db），用 chief /
inspector 两个已登录会话并发双请锁册占位键「版本入仓互斥」，胜方随即走
货位仓正式入仓路径，败方不得写正式货位册。结束后直查 SQLite 库卷核对：

  1. 并发抢锁恰好一路 200(won)、一路 409(lost)，contention_traces 各一条；
  2. 并发入仓后 warehouse_puts 对该批次恰一笔，warehouse_slots.used 只加一次；
  3. 串版场景（升版 V2 后用 V1 钉版批次入仓）HTTP 409 且零落笔，
     阻断审计 warehouse.put.blocked 可追。

用法：/workspace/.venv/bin/python scripts/kf_f13_race_dual.py
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs" / "kf_f13_evidence"
EVIDENCE.mkdir(parents=True, exist_ok=True)
MUTEX_KEY = "版本入仓互斥"

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")
    if not cond:
        failures.append(f"{name}: {detail}")


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_health(base: str, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base}/api/health", timeout=2.0)
            if r.status_code == 200 and r.json().get("ok"):
                return
            last = f"health HTTP {r.status_code}"
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)
        time.sleep(0.4)
    raise RuntimeError(f"uvicorn 未就绪: {last}")


def login(base: str, username: str) -> dict[str, str]:
    r = httpx.post(
        f"{base}/api/login",
        json={"username": username, "password": "kiln-demo"},
        timeout=10,
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def api(client: httpx.Client, method: str, path: str, **kwargs):
    r = client.request(method, path, timeout=15, **kwargs)
    try:
        body = r.json()
    except Exception:  # noqa: BLE001
        body = {"raw": r.text}
    return r.status_code, body


def db_query(db_path: Path, sql: str, args: tuple = ()) -> list[dict]:
    conn = sqlite3.connect(str(db_path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def setup_firing_seal(client: httpx.Client, h: dict, run_no: str) -> tuple[int, int]:
    sc, body = api(client, "POST", "/api/firings", headers=h, json={
        "kiln_id": 1, "cart_id": 1, "glaze_batch_id": 1,
        "run_no": run_no, "target_peak_c": 1260, "note": "kf_f13 dual race",
    })
    assert sc == 200, body
    fid = body["id"]
    for minute, temp in [(0, 28), (120, 610), (360, 1262), (480, 910)]:
        sc, body = api(client, "POST", f"/api/curves/{fid}/points", headers=h,
                       json={"minute_offset": minute, "temp_c": temp})
        assert sc == 200, body
    sc, _ = api(client, "POST", "/api/locks/acquire", headers=h,
                json={"lock_key": "curve-seal", "ttl_seconds": 180})
    assert sc == 200
    sc, seal = api(client, "POST", f"/api/curves/{fid}/seal", headers=h,
                   json={"lock_key": "curve-seal"})
    assert sc == 200, seal
    return fid, seal["id"]


def main() -> int:
    tmp_dir = Path(tempfile.mkdtemp(prefix="kf_f13_dual_"))
    db_path = tmp_dir / "dual.db"
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    server_log = open(EVIDENCE / "race_dual_server.log", "wb")  # noqa: SIM115

    env = {**os.environ, "KILNFIRE_DB": str(db_path), "PYTHONPATH": str(ROOT)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT), env=env, stdout=server_log, stderr=subprocess.STDOUT,
    )
    try:
        wait_health(base)
        print(f"[boot] uvicorn {base} 临时库卷 {db_path}")

        chief = httpx.Client(base_url=base)
        insp = httpx.Client(base_url=base)
        h_chief = login(base, "chief")
        h_insp = login(base, "inspector")
        print("[login] chief / inspector 双会话就绪")

        # ---------- Phase A：双会话并发抢锁 + 胜方正式入仓（现行版本批次） ----------
        fid_a, seal_v1 = setup_firing_seal(chief, h_chief, "KF13-DUAL-RACE-A")
        sc, lot = api(chief, "POST", "/api/locks/acquire", headers=h_chief,
                      json={"lock_key": "inspect-write", "ttl_seconds": 180})
        assert sc == 200
        sc, lot_body = api(chief, "POST", "/api/inspect", headers=h_chief, json={
            "firing_id": fid_a, "grade": "优等", "qty": 5,
            "mode": "formal", "lock_key": "inspect-write",
            "seal_version_id": seal_v1, "note": "双会话争用批次（现行 V1）",
        })
        assert sc == 200, lot_body
        lot_a = lot_body["id"]
        print(f"[setup-A] firing={fid_a} sealV1={seal_v1} lot={lot_a}")

        barrier = threading.Barrier(2)
        results: list[dict] = []
        rlock = threading.Lock()

        def dual_session(name: str, client: httpx.Client, h: dict) -> None:
            barrier.wait()
            sc_acq, acq_body = api(client, "POST", "/api/locks/acquire", headers=h,
                                   json={"lock_key": MUTEX_KEY, "ttl_seconds": 60})
            put_sc, put_body = (None, None)
            if sc_acq == 200:
                put_sc, put_body = api(client, "POST", "/api/warehouse/puts", headers=h, json={
                    "inspect_lot_id": lot_a, "bay_code": "W-A2", "qty": 5,
                    "lock_key": MUTEX_KEY,
                })
                # 胜方用完释放租约，便于下一阶段
                api(client, "POST", "/api/locks/release", headers=h,
                    params={"lock_key": MUTEX_KEY})
            with rlock:
                results.append({"session": name, "acquire": sc_acq, "acq": acq_body,
                                 "put": put_sc, "put_body": put_body})

        t1 = threading.Thread(target=dual_session, args=("chief", chief, h_chief))
        t2 = threading.Thread(target=dual_session, args=("inspector", insp, h_insp))
        t1.start(); t2.start(); t1.join(); t2.join()
        print("[race-A] 双请结果:")
        for r in results:
            print(f"  - {r['session']}: acquire={r['acquire']} ({r['acq'].get('holder')}) "
                  f"put={r['put']} {json.dumps(r['put_body'], ensure_ascii=False) if r['put_body'] else ''}")

        acq_status = sorted(r["acquire"] for r in results)
        check("A1 并发抢锁一胜一败", acq_status == [200, 409], f"statuses={acq_status}")
        winners = [r for r in results if r["acquire"] == 200]
        losers = [r for r in results if r["acquire"] == 409]
        check("A2 仅胜方执行入仓且成功", len(winners) == 1 and winners[0]["put"] == 200,
              f"winners={[(r['session'], r['put']) for r in winners]}")
        check("A3 败方未触达正式入仓", all(r["put"] is None for r in losers), "")

        puts = db_query(db_path, "SELECT id, qty, seal_version_id FROM warehouse_puts WHERE inspect_lot_id=?", (lot_a,))
        check("A4 正式货位册仅一笔（禁第二笔）", len(puts) == 1 and puts[0]["qty"] == 5
              and puts[0]["seal_version_id"] == seal_v1, f"puts={puts}")
        bay = db_query(db_path, "SELECT used FROM warehouse_slots WHERE bay_code='W-A2'")
        check("A5 货位容量只加一次 5", bay and bay[0]["used"] == 5, f"bay={bay}")
        traces = db_query(db_path,
                          "SELECT actor, result FROM contention_traces WHERE lock_key=? ORDER BY id",
                          (MUTEX_KEY,))
        check("A6 争用痕恰 won/lost 各一",
              sum(1 for t in traces if t["result"] == "won") == 1
              and sum(1 for t in traces if t["result"] == "lost") == 1,
              f"traces={traces}")

        # ---------- Phase B：升版后旧版钉版批次串版入仓（真实 HTTP 409 + 零落笔） ----------
        fid_b, seal_v1b = setup_firing_seal(chief, h_chief, "KF13-DUAL-STALE-B")
        sc, _ = api(chief, "POST", "/api/locks/acquire", headers=h_chief,
                    json={"lock_key": "inspect-write", "ttl_seconds": 180})
        assert sc == 200
        sc, lot_b = api(chief, "POST", "/api/inspect", headers=h_chief, json={
            "firing_id": fid_b, "grade": "合格", "qty": 8,
            "mode": "formal", "lock_key": "inspect-write",
            "seal_version_id": seal_v1b, "note": "串版旧版批次",
        })
        assert sc == 200, lot_b
        lot_b_id = lot_b["id"]

        sc, _ = api(chief, "POST", "/api/locks/acquire", headers=h_chief,
                    json={"lock_key": MUTEX_KEY, "ttl_seconds": 180})
        assert sc == 200
        sc, up = api(chief, "POST", f"/api/curves/{fid_b}/seal-upgrade", headers=h_chief,
                      json={"lock_key": MUTEX_KEY, "change_note": "双会话脚本升版 V2"})
        check("B1 升版 V2 成功", sc == 200 and up.get("version_no") == 2, f"status={sc} body={up}")
        v2_id = up.get("id")
        api(chief, "POST", "/api/locks/release", headers=h_chief, params={"lock_key": MUTEX_KEY})

        # chief 持锁走串版入仓：服务端同事务版本终判必须 409（双会话争用已在 Phase A 覆盖）
        def stale_put_session():
            sc_acq, _ = api(chief, "POST", "/api/locks/acquire", headers=h_chief,
                            json={"lock_key": MUTEX_KEY, "ttl_seconds": 60})
            sc_put, body_put = api(chief, "POST", "/api/warehouse/puts", headers=h_chief, json={
                "inspect_lot_id": lot_b_id, "bay_code": "W-A1", "qty": 8,
                "lock_key": MUTEX_KEY,
            })
            print(f"[stale-B] chief acquire={sc_acq} put={sc_put} "
                  f"{json.dumps(body_put, ensure_ascii=False)[:260]}")
            return sc_acq, sc_put, body_put

        sc_acq_b, sc_put_b, body_b = stale_put_session()
        check("B2 串版入仓被同事务拒 409", sc_put_b == 409 and "串版" in str(body_b.get("detail", "")),
              f"put={sc_put_b} body={body_b}")
        puts_b = db_query(db_path, "SELECT COUNT(*) AS c FROM warehouse_puts WHERE inspect_lot_id=?", (lot_b_id,))
        check("B3 串版批次正式货位零落笔", puts_b[0]["c"] == 0, f"count={puts_b}")
        bay_a1 = db_query(db_path, "SELECT used FROM warehouse_slots WHERE bay_code='W-A1'")
        check("B4 W-A1 容量保持种子值 40", bay_a1 and bay_a1[0]["used"] == 40, f"bay={bay_a1}")
        blocked = db_query(db_path,
                           "SELECT actor, action, entity FROM audit_events WHERE action='warehouse.put.blocked'")
        check("B5 阻断审计留痕", len(blocked) >= 1 and blocked[0]["entity"] == f"lot:{lot_b_id}",
              f"blocked={blocked}")
        upgraded = db_query(db_path,
                            "SELECT version_no, is_current FROM curve_seals WHERE firing_id=? ORDER BY version_no",
                            (fid_b,))
        check("B6 版本链 V1 取代/V2 现行",
              [tuple(r.values()) for r in upgraded] == [(1, 0), (2, 1)], f"versions={upgraded}")
        check("B7 新版外键 v2_id 存在且与旧版不同", isinstance(v2_id, int) and v2_id != seal_v1b, "")

        print("\n[summary] 直查库卷关键表:")
        order_by = {
            "lock_holders": "lock_key",
            "contention_traces": "id",
            "warehouse_puts": "id",
            "audit_events": "id",
        }
        for table in ["lock_holders", "contention_traces", "warehouse_puts", "audit_events"]:
            rows = db_query(db_path, f"SELECT * FROM {table} ORDER BY {order_by[table]} DESC LIMIT 8")
            print(f"  {table}: {len(rows)} shown(<=8)")
            for r in rows[:6]:
                print(f"    {json.dumps(r, ensure_ascii=False)[:220]}")

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        server_log.close()

    if failures:
        print(f"KF13_DUAL_VERDICT=FAILED {len(failures)} 项: {failures}")
        return 1
    print("KF13_DUAL_VERDICT=OK 双会话并发抢锁一胜一败、正式册禁第二笔、串版零落笔")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
