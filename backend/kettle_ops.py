"""分散釜投料与占用。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from backend.auth_session import require_user
from backend.cut_stubs.dual_feed_race import DualFeedRaceError, assert_single_channel_feed
from backend.cut_stubs.dual_grind_kettle_claim import KettleClaimError, assert_kettle_not_double_claimed
from backend.cut_stubs.feed_solvent_same_pen import SamePenAlignError, assert_wet_and_solvent_same_pen
from backend.cut_stubs.kettle_align_feed import KettleAlignError, assert_kettle_aligned_for_feed
from backend.cut_stubs.slurry_barrel_source import (
    BIND_LOCK,
    BarrelLabelFadedError,
    BarrelSourceError,
    BarrelUnknownError,
    active_edge_for_barrel,
    assert_barrel_bindable,
    lookup_barrel,
    open_suspect_ticket,
    relabel_barrel,
    write_formal_edge,
)
from backend.cut_stubs.solvent_valve_grind_timer import SolventValveTimerError, assert_valve_before_grind_timer
from backend.sqlite_boot import Database, fetch_all, fetch_one, get_database

router = APIRouter(tags=["kettles"])


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def kettle_dict(row: dict[str, Any] | None) -> dict[str, Any]:
    if not row:
        return {}
    return {
        "kettle_no": row["kettle_no"],
        "label": row["label"],
        "aligned": bool(row["aligned"]),
        "occupied_lot_id": row["occupied_lot_id"],
        "channel_a_open": bool(row["channel_a_open"]),
        "channel_b_open": bool(row["channel_b_open"]),
        "solvent_valve_ok": bool(row["solvent_valve_ok"]),
        "last_wash_hue": row["last_wash_hue"],
        "wash_complete": bool(row["wash_complete"]),
    }


@router.get("/api/kettles")
def list_kettles(
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    rows = fetch_all(db.conn, "SELECT * FROM kettle_units ORDER BY kettle_no")
    return {"kettles": [kettle_dict(r) for r in rows]}


@router.get("/api/kettles/{kettle_no}")
def get_kettle(
    kettle_no: int,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    row = fetch_one(db.conn, "SELECT * FROM kettle_units WHERE kettle_no=?", (kettle_no,))
    if not row:
        raise HTTPException(status_code=404, detail="釜不存在")
    feeds = fetch_all(
        db.conn,
        "SELECT * FROM feed_registrations WHERE kettle_no=? ORDER BY id DESC LIMIT 10",
        (kettle_no,),
    )
    return {"kettle": kettle_dict(row), "recent_feeds": feeds}


class FeedBody(BaseModel):
    lot_id: int
    channel: str = Field(pattern="^[ABab]$")
    wet_weight_g: float = Field(gt=0)
    solvent_reduction_g: float = Field(ge=0)
    same_pen_aligned: bool = True


@router.post("/api/kettles/{kettle_no}/feed")
def register_feed(
    kettle_no: int,
    body: FeedBody,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    kettle = fetch_one(db.conn, "SELECT * FROM kettle_units WHERE kettle_no=?", (kettle_no,))
    if not kettle:
        raise HTTPException(status_code=404, detail="釜不存在")
    lot = fetch_one(db.conn, "SELECT * FROM ink_lots WHERE id=?", (body.lot_id,))
    if not lot:
        raise HTTPException(status_code=404, detail="批次不存在")
    try:
        assert_kettle_aligned_for_feed(kettle)
        assert_single_channel_feed(kettle, body.channel)
        assert_wet_and_solvent_same_pen(
            body.wet_weight_g, body.solvent_reduction_g, body.same_pen_aligned
        )
        assert_kettle_not_double_claimed(kettle, body.lot_id)
    except (KettleAlignError, DualFeedRaceError, SamePenAlignError, KettleClaimError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    ch = body.channel.upper()
    ch_field = "channel_a_open" if ch == "A" else "channel_b_open"
    now = _now()
    db.conn.execute(
        """
        INSERT INTO feed_registrations(
            kettle_no,lot_id,channel,wet_weight_g,solvent_reduction_g,recorded_at,same_pen_aligned
        ) VALUES(?,?,?,?,?,?,?)
        """,
        (
            kettle_no,
            body.lot_id,
            ch,
            body.wet_weight_g,
            body.solvent_reduction_g,
            now,
            1 if body.same_pen_aligned else 0,
        ),
    )
    db.conn.execute(
        f"UPDATE kettle_units SET {ch_field}=0, occupied_lot_id=? WHERE kettle_no=?",
        (body.lot_id, kettle_no),
    )
    db.conn.execute(
        "UPDATE ink_lots SET kettle_no=?, updated_at=? WHERE id=?",
        (kettle_no, now, body.lot_id),
    )
    db.conn.commit()
    return {"status": "recorded", "kettle": kettle_dict(fetch_one(db.conn, "SELECT * FROM kettle_units WHERE kettle_no=?", (kettle_no,)))}


class BarrelBindBody(BaseModel):
    lot_id: int
    barrel_no: str = Field(min_length=2, max_length=40)
    base_ink_code: str = Field(min_length=2, max_length=40)
    expected_base_ink_code: str | None = None  # 兼容旧客户端;服务端以在籍内签为准


def bind_barrel_for_lot(
    db: Database, *, lot_id: int, barrel_no: str, claimed: str, actor: str
) -> dict[str, Any]:
    """分散釜绑桶写口(乙路径):查在籍内签,对得上才落正式溯源边。

    对不上就停,只落影子疑源单(写清两支批号),正式溯源边零增;
    同一桶两路抢绑,只许一边原子升正,另一边留在疑源单里。
    """
    now = _now()
    with BIND_LOCK:
        registry = lookup_barrel(db.conn, barrel_no)
        assert_barrel_bindable(registry, barrel_no)  # 不在籍/内签褪色:停
        lid = registry["base_ink_batch"]  # type: ignore[index]
        if claimed != lid:
            ticket_id = open_suspect_ticket(
                db.conn,
                barrel_no=barrel_no,
                lot_id=lot_id,
                claimed=claimed,
                lid=lid,
                reason="mismatch",
                actor=actor,
                now=now,
            )
            db.conn.commit()
            return {
                "status": "suspect",
                "reason": "mismatch",
                "ticket_id": ticket_id,
                "barrel_no": barrel_no,
                "claimed_base_ink_code": claimed,
                "lid_base_ink_batch": lid,
            }
        existing = active_edge_for_barrel(db.conn, barrel_no)
        if existing and not (existing["lot_id"] == lot_id and existing["base_ink_code"] == claimed):
            # 桶已被另一路占用:这路留在疑源单里
            ticket_id = open_suspect_ticket(
                db.conn,
                barrel_no=barrel_no,
                lot_id=lot_id,
                claimed=claimed,
                lid=lid,
                reason="race_conflict",
                actor=actor,
                now=now,
            )
            db.conn.commit()
            return {
                "status": "suspect",
                "reason": "race_conflict",
                "ticket_id": ticket_id,
                "barrel_no": barrel_no,
                "claimed_base_ink_code": claimed,
                "lid_base_ink_batch": lid,
            }
        if existing:
            return {"status": "bound", "binding": existing, "idempotent": True}
        try:
            edge_id = write_formal_edge(db.conn, barrel_no, claimed, lot_id, actor, now)
            db.conn.commit()
        except sqlite3.IntegrityError:
            # 唯一索引兜底:并发下另一路已升正,这路留在疑源单里
            db.conn.rollback()
            ticket_id = open_suspect_ticket(
                db.conn,
                barrel_no=barrel_no,
                lot_id=lot_id,
                claimed=claimed,
                lid=lid,
                reason="race_conflict",
                actor=actor,
                now=now,
            )
            db.conn.commit()
            return {
                "status": "suspect",
                "reason": "race_conflict",
                "ticket_id": ticket_id,
                "barrel_no": barrel_no,
                "claimed_base_ink_code": claimed,
                "lid_base_ink_batch": lid,
            }
        return {
            "status": "bound",
            "binding": active_edge_for_barrel(db.conn, barrel_no),
            "edge_id": edge_id,
        }


@router.post("/api/kettles/{kettle_no}/bind-barrel")
def bind_barrel_at_kettle(
    kettle_no: int,
    body: BarrelBindBody,
    response: Response,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    kettle = fetch_one(db.conn, "SELECT * FROM kettle_units WHERE kettle_no=?", (kettle_no,))
    if not kettle:
        raise HTTPException(status_code=404, detail="釜不存在")
    lot = fetch_one(db.conn, "SELECT * FROM ink_lots WHERE id=?", (body.lot_id,))
    if not lot:
        raise HTTPException(status_code=404, detail="批次不存在")
    if body.expected_base_ink_code is not None and body.expected_base_ink_code != body.base_ink_code:
        raise HTTPException(status_code=422, detail="自报基墨与期望基墨自相矛盾,停笔")
    try:
        result = bind_barrel_for_lot(
            db,
            lot_id=body.lot_id,
            barrel_no=body.barrel_no,
            claimed=body.base_ink_code,
            actor=user["username"],
        )
    except (BarrelUnknownError, BarrelLabelFadedError, BarrelSourceError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if result["status"] == "suspect":
        response.status_code = 202
    return result


class RelabelBody(BaseModel):
    base_ink_batch: str = Field(min_length=2, max_length=40)


@router.post("/api/kettles/barrels/{barrel_no}/relabel")
def relabel_barrel_lid(
    barrel_no: str,
    body: RelabelBody,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    """换签:桶盖内签褪色或字迹模糊时重贴,换签后再绑,不得凭记忆填写。"""
    barrel = relabel_barrel(db.conn, barrel_no, body.base_ink_batch, user["username"], _now())
    return {"barrel": barrel, "relabeled_by": user["username"]}


class AlignBody(BaseModel):
    aligned: bool


@router.post("/api/kettles/{kettle_no}/align")
def set_alignment(
    kettle_no: int,
    body: AlignBody,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    db.conn.execute(
        "UPDATE kettle_units SET aligned=? WHERE kettle_no=?",
        (1 if body.aligned else 0, kettle_no),
    )
    db.conn.commit()
    row = fetch_one(db.conn, "SELECT * FROM kettle_units WHERE kettle_no=?", (kettle_no,))
    return {"kettle": kettle_dict(row)}


class ValveBody(BaseModel):
    ok: bool


@router.post("/api/kettles/{kettle_no}/valve")
def set_valve(
    kettle_no: int,
    body: ValveBody,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    db.conn.execute(
        "UPDATE kettle_units SET solvent_valve_ok=? WHERE kettle_no=?",
        (1 if body.ok else 0, kettle_no),
    )
    db.conn.commit()
    return {"kettle": kettle_dict(fetch_one(db.conn, "SELECT * FROM kettle_units WHERE kettle_no=?", (kettle_no,)))}


@router.post("/api/kettles/{kettle_no}/grind-timer")
def start_grind_timer(
    kettle_no: int,
    lot_id: int,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    kettle = fetch_one(db.conn, "SELECT * FROM kettle_units WHERE kettle_no=?", (kettle_no,))
    lot = fetch_one(db.conn, "SELECT * FROM ink_lots WHERE id=?", (lot_id,))
    if not kettle or not lot:
        raise HTTPException(status_code=404, detail="釜或批次不存在")
    try:
        assert_valve_before_grind_timer(kettle)
    except SolventValveTimerError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.conn.execute(
        "UPDATE ink_lots SET grind_timer_started=1, updated_at=? WHERE id=?",
        (_now(), lot_id),
    )
    db.conn.commit()
    return {"lot_id": lot_id, "grind_timer_started": True}


@router.post("/api/kettles/{kettle_no}/release-channel")
def release_channel(
    kettle_no: int,
    channel: str,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    ch = channel.upper()
    field = "channel_a_open" if ch == "A" else "channel_b_open"
    db.conn.execute(f"UPDATE kettle_units SET {field}=1 WHERE kettle_no=?", (kettle_no,))
    db.conn.commit()
    return {"kettle": kettle_dict(fetch_one(db.conn, "SELECT * FROM kettle_units WHERE kettle_no=?", (kettle_no,)))}