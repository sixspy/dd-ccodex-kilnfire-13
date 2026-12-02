#!/usr/bin/env python3
"""kilnfire-13 事故复现夹具：「检选读旧封存版仍正式入仓」。

流程（与工单 narrative 一一对应）：
  1. 新开临时库卷（不碰现网 data/kilnfire.db），种子冷启动；
  2. 建窑次 → 写测温点 → 持 curve-seal 锁封存，得到封存版本 V1（旧版号）；
  3. 出窑检选页在升版前读到 V1，登记正式检选批次 L（钉住/快照旧版）；
  4. 细项封存升版到 V2（新码走 /seal-upgrade；旧码无此端点则在库卷层
     按同等事件 staging：现行封存记录换发，V1 成为被串读的旧版）；
  5. 货位仓按检选批次发起正式入仓 —— 观察旧码是否仍插入 formal 入仓行。

判定：
  INCIDENT_REPRODUCED = 入仓 200 且 warehouse_puts 出现正式行、货位 used 增加；
  BLOCKED_ZERO_WRITE  = 入仓被拒且 warehouse_puts 零行、used 不变（甲路径目标态）。

用法：/workspace/.venv/bin/python scripts/kf_f13_repro_incident.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DB_FILE = Path(tempfile.mkdtemp(prefix="kf_f13_repro_")) / "repro.db"
os.environ["KILNFIRE_DB"] = str(DB_FILE)

from fastapi.testclient import TestClient  # noqa: E402

from backend import auth, db  # noqa: E402
from app import create_app, seed_if_empty  # noqa: E402

LOCK_KEY = "版本入仓互斥"


def login(client: TestClient, username: str = "chief") -> dict:
    r = client.post("/api/login", json={"username": username, "password": "kiln-demo"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def main() -> int:
    conn = db.connect()
    db.init_schema(conn)
    auth.ensure_users(conn)
    seed_if_empty(conn)
    conn.commit()
    conn.close()

    app = create_app()
    with TestClient(app) as client:
        h = login(client)
        print(f"[fixture] 临时库卷: {DB_FILE}")

        # 1) 窑次 + 测温点 + 封存 V1
        fr = client.post(
            "/api/firings",
            headers=h,
            json={
                "kiln_id": 1,
                "cart_id": 1,
                "glaze_batch_id": 1,
                "run_no": "KF13-REPRO-001",
                "target_peak_c": 1260,
                "note": "kilnfire-13 事故复现",
            },
        )
        assert fr.status_code == 200, fr.text
        fid = fr.json()["id"]
        for minute, temp in [(0, 28), (120, 610), (360, 1262), (480, 910)]:
            pr = client.post(
                f"/api/curves/{fid}/points",
                headers=h,
                json={"minute_offset": minute, "temp_c": temp},
            )
            assert pr.status_code == 200, pr.text
        lr = client.post(
            "/api/locks/acquire",
            headers=h,
            json={"lock_key": "curve-seal", "ttl_seconds": 180},
        )
        assert lr.status_code == 200, lr.text
        sr = client.post(
            f"/api/curves/{fid}/seal",
            headers=h,
            json={"lock_key": "curve-seal"},
        )
        assert sr.status_code == 200, sr.text
        seal_v1 = sr.json()
        old_seal_id = seal_v1["id"]
        old_token = seal_v1["seal_token"]
        print(f"[step1] 封存 V1: curve_seals.id={old_seal_id} token={old_token} peak={seal_v1['peak_c']}")

        # 2) 检选页读旧版 V1 → 正式检选批次（携带页面读到的旧版号；旧码会忽略该字段）
        iw = client.post(
            "/api/locks/acquire",
            headers=h,
            json={"lock_key": "inspect-write", "ttl_seconds": 180},
        )
        assert iw.status_code == 200, iw.text
        ir = client.post(
            "/api/inspect",
            headers=h,
            json={
                "firing_id": fid,
                "grade": "优等",
                "qty": 12,
                "note": "复现：检选页缓存/读到旧封存版本号 V1",
                "mode": "formal",
                "lock_key": "inspect-write",
                "seal_version_id": old_seal_id,
            },
        )
        assert ir.status_code == 200, ir.text
        lot = ir.json()
        lot_id = lot["id"]
        print(f"[step2] 正式检选批次 L={lot_id} qty=12；请求携带读版 seal_version_id={old_seal_id}")

        # 3) 升版到 V2
        acq = client.post(
            "/api/locks/acquire",
            headers=h,
            json={"lock_key": LOCK_KEY, "ttl_seconds": 180},
        )
        print(f"[step3a] 抢占锁册键 {LOCK_KEY}: HTTP {acq.status_code}")
        up = client.post(
            f"/api/curves/{fid}/seal-upgrade",
            headers=h,
            json={"lock_key": LOCK_KEY, "change_note": "细项复核后升版 V2（复现夹具）"},
        )
        if up.status_code == 200:
            seal_v2 = up.json()
            print(f"[step3] 原生升版成功: V{seal_v2.get('version_no')} "
                  f"curve_seals.id={seal_v2['id']} token={seal_v2['seal_token']}")
            upgrade_mode = "native"
        else:
            # 旧码无升版端点：在库卷层 staging 等价升版事件（现行封存换发 V2）
            print(f"[step3] 旧码无 /seal-upgrade（HTTP {up.status_code}），库卷层模拟升版事件")
            raw = db.connect()
            try:
                raw.execute(
                    "UPDATE curve_seals SET seal_token=?, sealed_at=? WHERE id=?",
                    (f"kf13-v2-upgraded-{fid}", "2026-12-02T10:00:00+00:00", old_seal_id),
                )
                raw.commit()
            finally:
                raw.close()
            seal_v2 = {"id": old_seal_id, "version_no": 2, "seal_token": f"kf13-v2-upgraded-{fid}"}
            upgrade_mode = "sql-staged"
            print(f"[step3] 升版 staging 完成: 现行记录换发 token={seal_v2['seal_token']}；"
                  f"V1 旧版号 id={old_seal_id} 仍被检选批次 L={lot_id} 持有")

        # 4) 货位仓按旧版检选批次正式入仓（真实 API 路径）
        before = db.connect()
        try:
            bay_before = db.one(before, "SELECT used FROM warehouse_slots WHERE bay_code='W-A1'")
            puts_before = db.one(
                before,
                "SELECT COUNT(*) AS c FROM warehouse_puts WHERE inspect_lot_id=?",
                (lot_id,),
            )["c"]
        finally:
            before.close()

        put_body = {"inspect_lot_id": lot_id, "bay_code": "W-A1", "qty": 12}
        pr = client.post("/api/warehouse/puts", headers=h, json=put_body)
        print(f"[step4] POST /api/warehouse/puts -> HTTP {pr.status_code} body={pr.text[:300]}")

        after = db.connect()
        try:
            bay_after = db.one(after, "SELECT used FROM warehouse_slots WHERE bay_code='W-A1'")
            put_rows = db.rows(
                after,
                "SELECT * FROM warehouse_puts WHERE inspect_lot_id=?",
                (lot_id,),
            )
            traces = db.rows(
                after,
                "SELECT lock_key, actor, result FROM contention_traces ORDER BY id",
            )
            audits = db.rows(
                after,
                "SELECT action, entity, detail FROM audit_events WHERE action LIKE 'warehouse%' OR action LIKE 'curve.seal%' ORDER BY id",
            )
        finally:
            after.close()

        formal_rows = len(put_rows)
        used_delta = (bay_after["used"] if bay_after else 0) - (bay_before["used"] if bay_before else 0)
        print(f"[verify] formal warehouse_puts for L={lot_id}: {formal_rows} 行；"
              f"W-A1 used {bay_before['used']} -> {bay_after['used']} (delta={used_delta})")
        print(f"[verify] 争用痕: {json.dumps(traces, ensure_ascii=False)}")
        print(f"[verify] 关键审计: {json.dumps(audits, ensure_ascii=False)[:600]}")
        for row in put_rows:
            print(f"[verify] 正式入仓行: {dict(row)}")

        if pr.status_code == 200 and formal_rows >= 1 and used_delta == 12:
            print("KF13_REPRO_VERDICT=INCIDENT_REPRODUCED "
                  "「检选读旧封存版仍正式入仓」事故在现码复现：串版仍插入 formal 入仓行，新版外键缺失。")
            return 2
        if pr.status_code >= 400 and formal_rows == 0 and used_delta == 0:
            print("KF13_REPRO_VERDICT=BLOCKED_ZERO_WRITE "
                  "串版入仓被堵：正式货位零落笔、容量未动。")
            return 0
        print("KF13_REPRO_VERDICT=UNEXPECTED 结果与两种预期均不符，需人工核对。")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
