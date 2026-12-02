"""成品货位入仓：检选批次驱动。

kilnfire-13（甲写法，唯一选定路径，见 docs/kf_f13_取舍册.md）：
版本对齐与正式入仓在同一事务内判定。检选批次钉住的封存版本
（inspect_lots.seal_version_id → curve_seals.id）必须等于窑次现行封存版本；
新版外键缺失或串版（旧版号）一律 409，事务回滚 —— warehouse_puts 零落笔、
warehouse_slots.used 不动。合规入仓行把 warehouse_puts.seal_version_id
钉到现行新版外键。临界区持锁册占位键「版本入仓互斥」（locks_svc）。
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend import auth, db
from backend import locks_svc

router = APIRouter(prefix="/api/warehouse", tags=["warehouse"])


class BayIn(BaseModel):
    bay_code: str
    capacity: int = Field(gt=0, le=100000)


class PutIn(BaseModel):
    inspect_lot_id: int
    bay_code: str
    qty: int = Field(gt=0)
    lock_key: str = locks_svc.ENTRY_MUTEX_KEY  # 「版本入仓互斥」


@router.get("")
def overview(_user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        return {
            "bays": db.rows(conn, "SELECT * FROM warehouse_slots ORDER BY bay_code"),
            "puts": db.rows(
                conn,
                """
                SELECT p.*,
                       s.version_no  AS seal_version_no,
                       s.is_current  AS seal_version_is_current,
                       l.grade       AS lot_grade,
                       l.firing_id   AS lot_firing_id,
                       f.run_no      AS run_no
                FROM warehouse_puts p
                LEFT JOIN curve_seals s ON s.id = p.seal_version_id
                LEFT JOIN inspect_lots l ON l.id = p.inspect_lot_id
                LEFT JOIN firings f ON f.id = l.firing_id
                ORDER BY p.id DESC
                LIMIT 100
                """,
            ),
        }
    finally:
        conn.close()


@router.post("/bays")
def create_bay(body: BayIn, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        cur = conn.execute(
            "INSERT INTO warehouse_slots(bay_code, capacity, used) VALUES (?,?,0)",
            (body.bay_code, body.capacity),
        )
        db.audit(conn, user["username"], "warehouse.bay", f"bay:{body.bay_code}", body.model_dump())
        conn.commit()
        return db.one(conn, "SELECT * FROM warehouse_slots WHERE id=?", (cur.lastrowid,))
    finally:
        conn.close()


def _record_version_block(user: dict, lot: dict, body: PutIn, reason: str) -> None:
    """串版阻断留独立审计痕：阻断请求自身事务将回滚，故用独立连接落痕。"""
    trace_conn = db.connect()
    try:
        db.audit(
            trace_conn,
            user["username"],
            "warehouse.put.blocked",
            f"lot:{lot['id']}",
            {
                "reason": "seal_version_mismatch",
                "detail": reason,
                "inspect_lot_id": lot["id"],
                "firing_id": lot["firing_id"],
                "lot_seal_version_id": lot.get("seal_version_id"),
                "bay_code": body.bay_code,
                "qty": body.qty,
                "lock_key": body.lock_key,
            },
        )
        trace_conn.commit()
    finally:
        trace_conn.close()


@router.post("/puts")
def put_stock(body: PutIn, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        # 路径上先验锁：未持「版本入仓互斥」租约不得写正式货位册
        locks_svc.require_holder(conn, body.lock_key, user["username"])

        lot = db.one(conn, "SELECT * FROM inspect_lots WHERE id=?", (body.inspect_lot_id,))
        if not lot:
            raise HTTPException(status_code=404, detail="检选批次不存在")
        if not lot["aligned_seal"]:
            raise HTTPException(status_code=409, detail="未对齐封存的检选禁止入仓")

        # —— 甲路径核心：版本对齐与正式入仓同一事务内终判 ——
        current = db.one(
            conn,
            "SELECT * FROM curve_seals WHERE firing_id=? AND is_current=1 "
            "ORDER BY version_no DESC, id DESC",
            (lot["firing_id"],),
        )
        if current is None:  # 兼容无 is_current 标记的旧库卷行
            current = db.one(
                conn,
                "SELECT * FROM curve_seals WHERE firing_id=? ORDER BY version_no DESC, id DESC LIMIT 1",
                (lot["firing_id"],),
            )

        pin_id = lot["seal_version_id"] if "seal_version_id" in lot.keys() else None
        block_reason: str | None = None
        if current is None:
            block_reason = "窑次缺少现行封存版本，账实不齐"
        elif pin_id is None:
            block_reason = (
                f"检选批次 L{lot['id']} 缺封存版本外键（新版外键缺失），"
                f"现行封存为 V{int(current['version_no'])}（seal#{current['id']}）"
            )
        else:
            pinned = db.one(conn, "SELECT * FROM curve_seals WHERE id=?", (pin_id,))
            if pinned is None or pinned["firing_id"] != lot["firing_id"]:
                block_reason = (
                    f"检选批次钉的封存版本 seal#{pin_id} 不存在或不属于窑次 "
                    f"firing:{lot['firing_id']}"
                )
            elif pinned["id"] != current["id"]:
                block_reason = (
                    f"串版：检选读旧封存版 V{int(pinned['version_no'])}"
                    f"（seal#{pinned['id']}），现行已升 V{int(current['version_no'])}"
                    f"（seal#{current['id']}）；请按现行新版重新检选对齐后入仓"
                )

        if block_reason is not None:
            # 独立连接留阻断审计；本连接尚未写业务行，关闭即回滚 → 正式货位零落笔
            _record_version_block(user, lot, body, block_reason)
            raise HTTPException(status_code=409, detail=f"串版检选禁入仓：{block_reason}")

        bay = db.one(conn, "SELECT * FROM warehouse_slots WHERE bay_code=?", (body.bay_code,))
        if not bay:
            raise HTTPException(status_code=404, detail="货位不存在")
        if bay["used"] + body.qty > bay["capacity"]:
            raise HTTPException(status_code=409, detail="货位容量不足")

        now = datetime.now(timezone.utc).isoformat()
        # 正式入仓行钉死现行新版外键（升版后入仓钉新版外键）
        conn.execute(
            """
            INSERT INTO warehouse_puts(inspect_lot_id, bay_code, qty, created_at, seal_version_id)
            VALUES (?,?,?,?,?)
            """,
            (body.inspect_lot_id, body.bay_code, body.qty, now, current["id"]),
        )
        conn.execute(
            "UPDATE warehouse_slots SET used=used+? WHERE bay_code=?",
            (body.qty, body.bay_code),
        )
        db.audit(
            conn,
            user["username"],
            "warehouse.put",
            f"bay:{body.bay_code}",
            {
                **body.model_dump(),
                "seal_version_id": current["id"],
                "seal_version_no": int(current["version_no"]),
                "lot_seal_version_id": pin_id,
                "aligned": True,
            },
        )
        conn.commit()
        return {
            "ok": True,
            "seal_version_id": current["id"],
            "seal_version_no": int(current["version_no"]),
        }
    finally:
        conn.close()
