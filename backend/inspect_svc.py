"""出窑检选：必须对齐已封存窑次。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend import auth, db
from backend import locks_svc

router = APIRouter(prefix="/api/inspect", tags=["inspect"])


class InspectIn(BaseModel):
    firing_id: int
    grade: str
    qty: int = Field(gt=0, le=100000)
    note: str = ""
    lock_key: str = "inspect-write"
    mode: str = "formal"  # formal | shadow
    # 检选页读到的封存版本号（curve_seals.id）；缺省由服务端钉现行版本。
    # kilnfire-13：串版判定与入仓外键都以该钉版为准，禁止只改页面版本字。
    seal_version_id: int | None = None


@router.get("")
def list_lots(_user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        items = db.rows(
            conn,
            """
            SELECT
              i.*,
              f.run_no,
              f.sealed,
              pinned.version_no      AS seal_version_no,
              pinned.is_current      AS seal_version_is_current,
              cur.id                 AS current_seal_id,
              cur.version_no         AS current_version_no,
              CASE
                WHEN i.seal_version_id IS NOT NULL AND i.seal_version_id = cur.id THEN 1
                ELSE 0
              END                    AS version_aligned,
              CASE
                WHEN i.aligned_seal = 1
                 AND i.seal_version_id IS NOT NULL
                 AND i.seal_version_id = cur.id THEN 1
                ELSE 0
              END                    AS enterable
            FROM inspect_lots i
            JOIN firings f ON f.id = i.firing_id
            LEFT JOIN curve_seals pinned ON pinned.id = i.seal_version_id
            LEFT JOIN curve_seals cur ON cur.firing_id = i.firing_id AND cur.is_current = 1
            ORDER BY i.id DESC
            """,
        )
        return {
            "items": items,
            "shadow": db.rows(conn, "SELECT * FROM shadow_inspect ORDER BY id DESC LIMIT 50"),
        }
    finally:
        conn.close()


@router.post("")
def create_lot(body: InspectIn, user=Depends(auth.current_user)):
    if body.grade not in {"优等", "合格", "次品", "废品"}:
        raise HTTPException(status_code=400, detail="非法等级")
    conn = db.connect()
    try:
        firing = db.one(conn, "SELECT * FROM firings WHERE id=?", (body.firing_id,))
        if not firing:
            raise HTTPException(status_code=404, detail="窑次不存在")
        now = datetime.now(timezone.utc).isoformat()
        if body.mode == "shadow":
            cur = conn.execute(
                "INSERT INTO shadow_inspect(firing_id, payload, created_at, status) VALUES (?,?,?,?)",
                (body.firing_id, json.dumps(body.model_dump(), ensure_ascii=False), now, "pending"),
            )
            db.audit(conn, user["username"], "inspect.shadow", f"firing:{body.firing_id}", body.model_dump())
            conn.commit()
            return {"shadow_id": cur.lastrowid, "status": "pending"}

        # formal path: must align sealed curve in same logical write
        locks_svc.require_holder(conn, body.lock_key, user["username"])
        if not firing["sealed"]:
            raise HTTPException(status_code=409, detail="窑次曲线未封存，正式检选禁止落库")
        current = db.one(
            conn,
            "SELECT * FROM curve_seals WHERE firing_id=? AND is_current=1 ORDER BY version_no DESC, id DESC",
            (body.firing_id,),
        )
        if current is None:
            current = db.one(
                conn,
                "SELECT * FROM curve_seals WHERE firing_id=? ORDER BY version_no DESC, id DESC LIMIT 1",
                (body.firing_id,),
            )
        if not current:
            raise HTTPException(status_code=409, detail="缺少封存戳，账实不齐")
        # 钉版：检选页读到哪个封存版本就钉哪个（串版事实留痕、列表据此标红）；
        # 缺省钉现行新版。是否允许正式入仓由 warehouse_svc 在入仓同事务终判（甲路径）。
        if body.seal_version_id is not None:
            pinned = db.one(
                conn,
                "SELECT * FROM curve_seals WHERE id=? AND firing_id=?",
                (body.seal_version_id, body.firing_id),
            )
            if not pinned:
                raise HTTPException(
                    status_code=400,
                    detail="检选页携带的封存版本号不存在或不属于该窑次",
                )
            pin_id = pinned["id"]
            pin_version = int(pinned["version_no"])
        else:
            pin_id = current["id"]
            pin_version = int(current["version_no"])
        cur = conn.execute(
            """
            INSERT INTO inspect_lots(firing_id, grade, qty, aligned_seal, seal_version_id,
                                     created_at, operator, note)
            VALUES (?,?,?,1,?,?,?,?)
            """,
            (body.firing_id, body.grade, body.qty, pin_id, now, user["username"], body.note),
        )
        lid = cur.lastrowid
        db.audit(
            conn,
            user["username"],
            "inspect.formal",
            f"lot:{lid}",
            {
                **body.model_dump(),
                "pinned_seal_id": pin_id,
                "pinned_version_no": pin_version,
                "current_seal_id": current["id"],
                "current_version_no": int(current["version_no"]),
                "cross_version": 1 if pin_id != current["id"] else 0,
            },
        )
        conn.commit()
        return db.one(conn, "SELECT * FROM inspect_lots WHERE id=?", (lid,))
    finally:
        conn.close()
