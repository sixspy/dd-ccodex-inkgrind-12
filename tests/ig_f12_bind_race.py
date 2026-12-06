"""inkgrind-12 争用口径:两路抢绑同一桶,只许一边原子升正,另一边留在疑源单。

并发双请求同时把同一色浆桶绑向两支基墨,不得两路都写成正式溯源。
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import backend.sqlite_boot as boot


def _duel(auth_headers, jobs):
    """并发开火。jobs: [(lot_id, barrel_no, ink, kettle_no)];kettle_no 为 None 走实验室旧口。"""
    from fastapi.testclient import TestClient

    from backend.main import app

    barrier = Barrier(len(jobs))

    def fire(lot_id, barrel_no, ink, kettle_no):
        with TestClient(app) as tc:
            barrier.wait()
            if kettle_no is None:
                return tc.post(
                    "/api/lab/bind-barrel",
                    headers=auth_headers,
                    json={
                        "lot_id": lot_id,
                        "barrel_no": barrel_no,
                        "base_ink_code": ink,
                        "expected_base_ink_code": ink,
                    },
                )
            return tc.post(
                f"/api/kettles/{kettle_no}/bind-barrel",
                headers=auth_headers,
                json={"lot_id": lot_id, "barrel_no": barrel_no, "base_ink_code": ink},
            )

    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = [pool.submit(fire, *job) for job in jobs]
        return [f.result() for f in futures]


def test_duel_same_barrel_two_inks_only_one_promotes(client, auth_headers):
    """同一桶同时被绑向两支基墨:一边升正,另一边留在疑源单,不得两路都成功。"""
    responses = _duel(
        auth_headers,
        [
            (1, "SLURRY-08", "BASE-BK-900", None),  # 与内签一致
            (2, "SLURRY-08", "BASE-MAG-12", None),  # 错认
        ],
    )
    codes = sorted(r.status_code for r in responses)
    assert codes == [200, 202], f"两路抢绑须一边升正一边落疑源单,实际 {codes}"

    db = boot.get_database()
    edges = db.conn.execute(
        "SELECT * FROM slurry_bindings WHERE barrel_no='SLURRY-08' AND active=1"
    ).fetchall()
    assert len(edges) == 1, "同一桶只许一条在册正式溯源边"
    assert edges[0]["base_ink_code"] == "BASE-BK-900"
    assert edges[0]["lot_id"] == 1

    tickets = db.conn.execute(
        "SELECT * FROM suspect_source_tickets WHERE barrel_no='SLURRY-08' AND status='open'"
    ).fetchall()
    assert len(tickets) == 1, "另一路必须留在疑源单里"
    assert tickets[0]["claimed_base_ink_code"] == "BASE-MAG-12"
    assert tickets[0]["lid_base_ink_batch"] == "BASE-BK-900"


def test_duel_same_true_ink_two_lots_single_slot(client, auth_headers):
    """两路都认对内签、抢同一桶到不同批次:桶只占一路,另一路留疑源单。"""
    responses = _duel(
        auth_headers,
        [
            (1, "SLURRY-11", "BASE-CYN-01", 1),
            (2, "SLURRY-11", "BASE-CYN-01", 2),
        ],
    )
    codes = sorted(r.status_code for r in responses)
    assert codes == [200, 202], f"同一桶只许一边原子升正,实际 {codes}"

    db = boot.get_database()
    edges = db.conn.execute(
        "SELECT * FROM slurry_bindings WHERE barrel_no='SLURRY-11' AND active=1"
    ).fetchall()
    assert len(edges) == 1, "同一桶只能占一路"
    winner_lot = edges[0]["lot_id"]
    assert winner_lot in (1, 2)

    tickets = db.conn.execute(
        "SELECT * FROM suspect_source_tickets WHERE barrel_no='SLURRY-11' AND status='open'"
    ).fetchall()
    assert len(tickets) == 1, "没抢到的那一路留在疑源单里"
    assert tickets[0]["reason"] == "race_conflict"
    assert tickets[0]["lot_id"] != winner_lot
