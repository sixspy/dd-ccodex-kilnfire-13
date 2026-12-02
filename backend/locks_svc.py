"""窑次写口争用锁。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend import auth, db

router = APIRouter(prefix="/api/locks", tags=["locks"])

#: kilnfire-13 锁册另起的占位键：封存版本升版 与 检选正式入仓 共用同一互斥临界区。
ENTRY_MUTEX_KEY = "版本入仓互斥"


class AcquireIn(BaseModel):
    lock_key: str
    ttl_seconds: int = 120


@router.get("")
def list_locks(_user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        return {
            "holders": db.rows(conn, "SELECT * FROM lock_holders"),
            "traces": db.rows(conn, "SELECT * FROM contention_traces ORDER BY id DESC LIMIT 50"),
        }
    finally:
        conn.close()


@router.post("/acquire")
def acquire(body: AcquireIn, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        now = datetime.now(timezone.utc)
        # 立即取 SQLite 写锁，把「查持锁 → 判活 → 占位」压成原子临界区，
        # 堵 kilnfire-13 并发双请时 check-then-act 的 TOCTOU「无锁双成」。
        conn.execute("BEGIN IMMEDIATE")
        holder = db.one(conn, "SELECT * FROM lock_holders WHERE lock_key=?", (body.lock_key,))
        if holder and holder["holder"] != user["username"]:
            exp = holder.get("expires_at")
            active = True
            if exp:
                try:
                    active = datetime.fromisoformat(exp) > now
                except ValueError:
                    active = True
            if active:
                conn.execute(
                    "INSERT INTO contention_traces(lock_key, actor, result, created_at) VALUES (?,?,?,?)",
                    (body.lock_key, user["username"], "lost", now.isoformat()),
                )
                conn.commit()
                raise HTTPException(
                    status_code=409,
                    detail=f"锁 {body.lock_key} 被 {holder['holder']} 持有，败方只留争用痕",
                )
        gen = (holder["generation"] + 1) if holder else 1
        expires = (now + timedelta(seconds=body.ttl_seconds)).isoformat()
        conn.execute(
            """
            INSERT INTO lock_holders(lock_key, holder, generation, expires_at)
            VALUES (?,?,?,?)
            ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder,
              generation=excluded.generation, expires_at=excluded.expires_at
            """,
            (body.lock_key, user["username"], gen, expires),
        )
        conn.execute(
            "INSERT INTO contention_traces(lock_key, actor, result, created_at) VALUES (?,?,?,?)",
            (body.lock_key, user["username"], "won", now.isoformat()),
        )
        conn.commit()
        return {"lock_key": body.lock_key, "holder": user["username"], "generation": gen, "expires_at": expires}
    finally:
        conn.close()


@router.post("/release")
def release(lock_key: str, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        holder = db.one(conn, "SELECT * FROM lock_holders WHERE lock_key=?", (lock_key,))
        if not holder:
            return {"ok": True}
        if holder["holder"] != user["username"]:
            raise HTTPException(status_code=403, detail="非持锁人")
        conn.execute("DELETE FROM lock_holders WHERE lock_key=?", (lock_key,))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def require_holder(conn, lock_key: str, username: str) -> dict:
    holder = db.one(conn, "SELECT * FROM lock_holders WHERE lock_key=?", (lock_key,))
    if not holder or holder["holder"] != username:
        raise HTTPException(status_code=409, detail="未持锁不得写正式")
    return holder
