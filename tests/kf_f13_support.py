"""kilnfire-13 三红测共享夹具与构造器。

工单题号：kilnfire-13
能力主链：检选串版封存禁入仓
选定写法：甲（版本对齐与正式入仓同事务；串版则正式货位零落笔），见
``docs/kf_f13_取舍册.md`` 与 ``docs/kf_f13_锁册.md``。

本模块不匹配 pytest 的 ``test_*.py`` 收集规则，只提供夹具与助手。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

#: 锁册另起的占位键（字面中文键，运行期落 lock_holders/contention_traces）
MUTEX_KEY = "版本入仓互斥"
CURVE_LOCK_KEY = "curve-seal"
INSPECT_LOCK_KEY = "inspect-write"

SEED_BAY = "W-A1"  # 种子货位，容量 500、初始 used=40
EMPTY_BAY = "W-A2"  # 种子货位，容量 500、初始 used=0


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """每个测试独立临时库卷；不触碰现网 data/kilnfire.db。"""
    dbfile = tmp_path / "kf_f13_test.db"
    monkeypatch.setenv("KILNFIRE_DB", str(dbfile))

    from backend import auth, db
    from app import create_app, seed_if_empty

    conn = db.connect()
    db.init_schema(conn)
    auth.ensure_users(conn)
    seed_if_empty(conn)
    conn.commit()
    conn.close()

    application = create_app()
    with TestClient(application) as c:
        yield c


def auth_headers(client: TestClient, username: str = "chief") -> dict[str, str]:
    r = client.post(
        "/api/login",
        json={"username": username, "password": "kiln-demo"},
    )
    assert r.status_code == 200, f"login {username} failed: {r.text}"
    return {"Authorization": f"Bearer {r.json()['token']}"}


def create_sealed_firing(
    client: TestClient,
    h: dict[str, str],
    run_no: str,
    *,
    points: list[tuple[int, float]] | None = None,
    kiln_id: int = 1,
    cart_id: int = 1,
    glaze_batch_id: int = 1,
    target_peak_c: float = 1260.0,
) -> tuple[int, dict]:
    """建窑次 → 写点 → 抢 curve-seal 锁 → 封存，返回 (firing_id, seal_v1 行)。"""
    fr = client.post(
        "/api/firings",
        headers=h,
        json={
            "kiln_id": kiln_id,
            "cart_id": cart_id,
            "glaze_batch_id": glaze_batch_id,
            "run_no": run_no,
            "target_peak_c": target_peak_c,
            "note": "kf_f13 fixture",
        },
    )
    assert fr.status_code == 200, fr.text
    fid = fr.json()["id"]
    for minute, temp in points or [(0, 28), (120, 610), (360, 1262), (480, 910)]:
        pr = client.post(
            f"/api/curves/{fid}/points",
            headers=h,
            json={"minute_offset": minute, "temp_c": temp},
        )
        assert pr.status_code == 200, pr.text
    acq = client.post(
        "/api/locks/acquire",
        headers=h,
        json={"lock_key": CURVE_LOCK_KEY, "ttl_seconds": 180},
    )
    assert acq.status_code == 200, acq.text
    sr = client.post(
        f"/api/curves/{fid}/seal",
        headers=h,
        json={"lock_key": CURVE_LOCK_KEY},
    )
    assert sr.status_code == 200, sr.text
    return fid, sr.json()


def create_inspect_lot(
    client: TestClient,
    h: dict[str, str],
    firing_id: int,
    *,
    qty: int = 12,
    grade: str = "优等",
    seal_version_id: int | None = None,
    lock_key: str = INSPECT_LOCK_KEY,
    note: str = "kf_f13 检选",
) -> dict:
    """登记正式检选批次；seal_version_id 模拟检选页读到的封存版本号。"""
    acq = client.post(
        "/api/locks/acquire",
        headers=h,
        json={"lock_key": lock_key, "ttl_seconds": 180},
    )
    assert acq.status_code == 200, acq.text
    body: dict = {
        "firing_id": firing_id,
        "grade": grade,
        "qty": qty,
        "mode": "formal",
        "lock_key": lock_key,
        "note": note,
    }
    if seal_version_id is not None:
        body["seal_version_id"] = seal_version_id
    ir = client.post("/api/inspect", headers=h, json=body)
    assert ir.status_code == 200, ir.text
    return ir.json()


def upgrade_seal(
    client: TestClient,
    h: dict[str, str],
    firing_id: int,
    *,
    change_note: str = "细项封存升版 kf_f13",
    lock_key: str = MUTEX_KEY,
) -> tuple[int, "httpx.Response"]:  # type: ignore[name-defined]
    """抢「版本入仓互斥」锁并把封存升到下一版本，返回 (status_code, response)。"""
    acq = client.post(
        "/api/locks/acquire",
        headers=h,
        json={"lock_key": lock_key, "ttl_seconds": 180},
    )
    acq_status = acq.status_code
    ur = client.post(
        f"/api/curves/{firing_id}/seal-upgrade",
        headers=h,
        json={"lock_key": lock_key, "change_note": change_note},
    )
    return acq_status, ur


def acquire_mutex(client: TestClient, h: dict[str, str], key: str = MUTEX_KEY) -> object:
    return client.post(
        "/api/locks/acquire",
        headers=h,
        json={"lock_key": key, "ttl_seconds": 120},
    )


def put_stock(
    client: TestClient,
    h: dict[str, str],
    inspect_lot_id: int,
    *,
    bay_code: str = SEED_BAY,
    qty: int = 12,
    lock_key: str = MUTEX_KEY,
    acquire: bool = True,
):
    """货位仓页面路径：先抢版本入仓互斥锁，再带 lock_key 提交正式入仓。"""
    acq = None
    if acquire:
        acq = acquire_mutex(client, h, lock_key)
    pr = client.post(
        "/api/warehouse/puts",
        headers=h,
        json={
            "inspect_lot_id": inspect_lot_id,
            "bay_code": bay_code,
            "qty": qty,
            "lock_key": lock_key,
        },
    )
    return acq, pr


def db_rows(sql: str, args: tuple = ()) -> list[dict]:
    from backend import db

    conn = db.connect()
    try:
        return db.rows(conn, sql, args)
    finally:
        conn.close()


def db_one(sql: str, args: tuple = ()) -> dict | None:
    from backend import db

    conn = db.connect()
    try:
        return db.one(conn, sql, args)
    finally:
        conn.close()


def db_exec(sql: str, args: tuple = ()) -> int:
    from backend import db

    conn = db.connect()
    try:
        cur = conn.execute(sql, args)
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def read_repo_file(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")
