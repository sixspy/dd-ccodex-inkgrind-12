"""色浆桶号绑错基墨致错源 — R12 裁切口(乙路径)。

正确性口径(择乙,不并行甲):
- 桶身漆号与桶盖内签的基墨批号对不上就停,正式溯源边零增,只落一张影子疑源单;
- 影子疑源单写清两支基墨各自的批号,复核更正后原子升正替换溯源边,
  升正只保留复核选定的那一支,另一支留在疑源单里;
- 绝不在正式链上涂桶号又留一张影子单:同一笔绑定要么落正式边,要么落疑源单。
"""

from __future__ import annotations

import sqlite3
import threading
from typing import Any

# 进程内串行化「查档 + 落笔」临界区;数据库唯一索引 uq_slurry_active_barrel 兜底。
BIND_LOCK = threading.Lock()


class BarrelSourceError(RuntimeError):
    pass


class BarrelUnknownError(BarrelSourceError):
    """桶不在籍:桶身漆号查无此桶。"""


class BarrelLabelFadedError(BarrelSourceError):
    """桶盖内签褪色或字迹模糊:须换签再绑,不得凭记忆填写。"""


class TicketClosedError(BarrelSourceError):
    """疑源单已结,不得重复升正。"""


class TicketChoiceError(BarrelSourceError):
    """升正选定的基墨不在疑源单两支批号之内。"""


def assert_barrel_base_ink_matches(expected_base: str, bound_base: str, barrel_no: str) -> None:
    if expected_base != bound_base:
        raise BarrelSourceError(f"桶 {barrel_no} 绑定基墨 {bound_base} 与配方源 {expected_base} 不一致")


def binding_record(barrel_no: str, base_ink_code: str, lot_id: int) -> dict[str, Any]:
    return {"barrel_no": barrel_no, "base_ink_code": base_ink_code, "lot_id": lot_id}


# ---------------------------------------------------------------- 在籍桶档(桶盖内签)

def lookup_barrel(conn: sqlite3.Connection, barrel_no: str) -> dict[str, Any] | None:
    cur = conn.execute("SELECT * FROM barrel_registry WHERE barrel_no=?", (barrel_no,))
    row = cur.fetchone()
    return {k: row[k] for k in row.keys()} if row else None


def assert_barrel_bindable(registry: dict[str, Any] | None, barrel_no: str) -> None:
    """桶身漆的桶号和桶盖内签的基墨批号对不上就停。"""
    if registry is None:
        raise BarrelUnknownError(f"桶 {barrel_no} 不在籍,桶身漆号查无此桶,停")
    if registry.get("label_state") != "clear":
        raise BarrelLabelFadedError(
            f"桶 {barrel_no} 桶盖内签褪色或字迹模糊,须换签再绑,不得凭记忆填写基墨批号"
        )


def relabel_barrel(
    conn: sqlite3.Connection, barrel_no: str, base_ink_batch: str, actor: str, now: str
) -> dict[str, Any]:
    """换签:重贴桶盖内签后再绑。对在籍桶换新签;不在籍桶登记入籍。"""
    conn.execute(
        """
        INSERT INTO barrel_registry(barrel_no,base_ink_batch,label_state,updated_by,updated_at)
        VALUES(?,?,?,?,?)
        ON CONFLICT(barrel_no) DO UPDATE SET
            base_ink_batch=excluded.base_ink_batch,
            label_state='clear',
            updated_by=excluded.updated_by,
            updated_at=excluded.updated_at
        """,
        (barrel_no, base_ink_batch, "clear", actor, now),
    )
    conn.commit()
    return lookup_barrel(conn, barrel_no)  # type: ignore[return-value]


# ---------------------------------------------------------------- 正式溯源边

def active_edge_for_barrel(conn: sqlite3.Connection, barrel_no: str) -> dict[str, Any] | None:
    cur = conn.execute(
        "SELECT * FROM slurry_bindings WHERE barrel_no=? AND active=1", (barrel_no,)
    )
    row = cur.fetchone()
    return {k: row[k] for k in row.keys()} if row else None


def active_edge_for_lot(conn: sqlite3.Connection, lot_id: int) -> dict[str, Any] | None:
    cur = conn.execute(
        "SELECT * FROM slurry_bindings WHERE lot_id=? AND active=1 ORDER BY id DESC LIMIT 1",
        (lot_id,),
    )
    row = cur.fetchone()
    return {k: row[k] for k in row.keys()} if row else None


def write_formal_edge(
    conn: sqlite3.Connection, barrel_no: str, base_ink_code: str, lot_id: int, actor: str, now: str
) -> int:
    """落正式溯源边。同一桶在册边唯一(唯一索引兜底),撞约束由调用方转疑源单。"""
    cur = conn.execute(
        """
        INSERT INTO slurry_bindings(barrel_no,base_ink_code,lot_id,bound_at,bound_by,active)
        VALUES(?,?,?,?,?,1)
        """,
        (barrel_no, base_ink_code, lot_id, now, actor),
    )
    return cur.lastrowid or 0


# ---------------------------------------------------------------- 影子疑源单

def open_suspect_ticket(
    conn: sqlite3.Connection,
    *,
    barrel_no: str,
    lot_id: int,
    claimed: str,
    lid: str,
    reason: str,
    actor: str,
    now: str,
) -> int:
    """错绑只落影子疑源单,写清两支基墨各自的批号,不碰正式链。"""
    cur = conn.execute(
        """
        INSERT INTO suspect_source_tickets(
            barrel_no,lot_id,claimed_base_ink_code,lid_base_ink_batch,
            reason,status,opened_by,opened_at
        ) VALUES(?,?,?,?,?,'open',?,?)
        """,
        (barrel_no, lot_id, claimed, lid, reason, actor, now),
    )
    return cur.lastrowid or 0


def fetch_ticket(conn: sqlite3.Connection, ticket_id: int) -> dict[str, Any] | None:
    cur = conn.execute("SELECT * FROM suspect_source_tickets WHERE id=?", (ticket_id,))
    row = cur.fetchone()
    return {k: row[k] for k in row.keys()} if row else None


def open_tickets_for_lot(conn: sqlite3.Connection, lot_id: int) -> list[dict[str, Any]]:
    cur = conn.execute(
        "SELECT * FROM suspect_source_tickets WHERE lot_id=? AND status='open' ORDER BY id",
        (lot_id,),
    )
    return [{k: r[k] for k in r.keys()} for r in cur.fetchall()]


def lot_has_open_ticket(conn: sqlite3.Connection, lot_id: int) -> bool:
    cur = conn.execute(
        "SELECT COUNT(*) AS c FROM suspect_source_tickets WHERE lot_id=? AND status='open'",
        (lot_id,),
    )
    row = cur.fetchone()
    return bool(row and row["c"])


def list_tickets(conn: sqlite3.Connection, status: str | None = None) -> list[dict[str, Any]]:
    if status:
        cur = conn.execute(
            "SELECT * FROM suspect_source_tickets WHERE status=? ORDER BY id DESC", (status,)
        )
    else:
        cur = conn.execute("SELECT * FROM suspect_source_tickets ORDER BY id DESC")
    return [{k: r[k] for k in r.keys()} for r in cur.fetchall()]


def promote_ticket(
    conn: sqlite3.Connection, ticket_id: int, chosen: str, actor: str, now: str
) -> dict[str, Any]:
    """复核更正后原子升正:替换溯源边 + 结单,同一事务,要么全成要么全不成。

    升正只保留复核选定的那一支进正式链;另一支留在疑源单里留档。
    调用方须持 BIND_LOCK;唯一索引兜底,撞约束抛 sqlite3.IntegrityError。
    """
    ticket = fetch_ticket(conn, ticket_id)
    if ticket is None:
        raise BarrelSourceError(f"疑源单 {ticket_id} 不存在")
    if ticket["status"] != "open":
        raise TicketClosedError(f"疑源单 {ticket_id} 已结({ticket['status']}),不得重复升正")
    if chosen not in (ticket["claimed_base_ink_code"], ticket["lid_base_ink_batch"]):
        raise TicketChoiceError(
            f"升正只能选定单上两支之一:{ticket['claimed_base_ink_code']} 或 {ticket['lid_base_ink_batch']}"
        )
    # 同一事务:旧边失效(该桶与该批的在册边都换下)→ 新边落笔 → 疑源单结单
    conn.execute(
        "UPDATE slurry_bindings SET active=0 WHERE active=1 AND (barrel_no=? OR lot_id=?)",
        (ticket["barrel_no"], ticket["lot_id"]),
    )
    edge_id = write_formal_edge(
        conn, ticket["barrel_no"], chosen, ticket["lot_id"], actor, now
    )
    conn.execute(
        """
        UPDATE suspect_source_tickets
        SET status='promoted', resolved_by=?, resolved_at=?, chosen_base_ink_code=?
        WHERE id=?
        """,
        (actor, now, chosen, ticket_id),
    )
    conn.commit()
    return {
        "ticket": fetch_ticket(conn, ticket_id),
        "edge_id": edge_id,
        "binding": active_edge_for_lot(conn, ticket["lot_id"]),
    }


def reject_ticket(conn: sqlite3.Connection, ticket_id: int, actor: str, now: str) -> dict[str, Any]:
    """驳回疑源单:结单不动正式链,用墨栏保持上一笔对得上的绑定。"""
    ticket = fetch_ticket(conn, ticket_id)
    if ticket is None:
        raise BarrelSourceError(f"疑源单 {ticket_id} 不存在")
    if ticket["status"] != "open":
        raise TicketClosedError(f"疑源单 {ticket_id} 已结({ticket['status']})")
    conn.execute(
        "UPDATE suspect_source_tickets SET status='rejected', resolved_by=?, resolved_at=? WHERE id=?",
        (actor, now, ticket_id),
    )
    conn.commit()
    return fetch_ticket(conn, ticket_id)  # type: ignore[return-value]


# ---------------------------------------------------------------- 来源显示(已核对只认正式边)

def source_display(conn: sqlite3.Connection, lot_id: int) -> dict[str, Any]:
    """色样实验室来源栏:有待复核单即待复核;已核对只认在册正式溯源边。"""
    edge = active_edge_for_lot(conn, lot_id)
    tickets = open_tickets_for_lot(conn, lot_id)
    if tickets:
        status, verified = "待复核", False
    elif edge:
        status, verified = "已核对", True
    else:
        status, verified = "未绑定", False
    return {
        "lot_id": lot_id,
        "status": status,
        "verified": verified,
        "active_binding": edge,
        "open_tickets": tickets,
    }
