"""inkgrind-12 甲路径口径:桶号与基墨不符,分散釜写口的正式溯源边零增。

错绑只许落影子疑源单,不得在正式链上涂桶号;内签褪色须换签再绑。
在籍桶档见 fixtures/seed_board.json:
  SLURRY-07/08 -> BASE-BK-900(clear),SLURRY-11 -> BASE-CYN-01(clear),
  SLURRY-12 -> BASE-CYN-02(clear),SLURRY-13 -> BASE-MAG-12(faded 内签褪色)。
"""

import backend.sqlite_boot as boot


def _edge_count(lot_id: int) -> int:
    db = boot.get_database()
    row = db.conn.execute(
        "SELECT COUNT(*) AS c FROM slurry_bindings WHERE lot_id=?", (lot_id,)
    ).fetchone()
    return row["c"]


def test_mismatched_bind_adds_no_formal_trace_edge(client, auth_headers):
    """甲口径:错绑时正式溯源边零增,只落一张写清两支批号的影子疑源单。"""
    before = _edge_count(1)
    r = client.post(
        "/api/lab/bind-barrel",
        headers=auth_headers,
        json={
            "lot_id": 1,
            "barrel_no": "SLURRY-11",
            "base_ink_code": "BASE-MAG-12",  # 凭记忆错认;内签实为 BASE-CYN-01
            "expected_base_ink_code": "BASE-MAG-12",
        },
    )
    assert r.status_code == 202, f"错绑须停笔落疑源单,实际 {r.status_code}: {r.text}"
    assert r.json()["status"] == "suspect"
    after = _edge_count(1)
    assert after == before, "桶号与基墨不符,正式溯源边必须零增"

    db = boot.get_database()
    tickets = db.conn.execute(
        "SELECT * FROM suspect_source_tickets WHERE lot_id=1 AND barrel_no='SLURRY-11'"
    ).fetchall()
    assert len(tickets) == 1, "错绑只落一张影子疑源单"
    ticket = tickets[0]
    assert ticket["claimed_base_ink_code"] == "BASE-MAG-12"  # 申请的那支
    assert ticket["lid_base_ink_batch"] == "BASE-CYN-01"  # 桶盖内签那支
    assert ticket["status"] == "open"
    assert ticket["opened_by"] == "mixer01"

    # 复核之前看板用墨栏保持上一笔(本例尚无正确绑定),来源栏显示待复核
    card = client.get("/api/lots/1", headers=auth_headers).json()
    assert card["source_status"] == "待复核"
    assert card["ink_usage"] is None


def test_kettle_bind_port_writes_edge_with_actor(client, auth_headers):
    """分散釜绑桶写口:认对内签才落正式边,记谁绑的桶,用墨栏能点回桶号。"""
    r = client.post(
        "/api/kettles/1/bind-barrel",
        headers=auth_headers,
        json={"lot_id": 1, "barrel_no": "SLURRY-07", "base_ink_code": "BASE-BK-900"},
    )
    assert r.status_code == 200, f"对得上内签须正常落笔,实际 {r.status_code}: {r.text}"
    assert r.json()["status"] == "bound"

    db = boot.get_database()
    edge = db.conn.execute(
        "SELECT * FROM slurry_bindings WHERE barrel_no='SLURRY-07' AND active=1"
    ).fetchone()
    assert edge["base_ink_code"] == "BASE-BK-900"
    assert edge["lot_id"] == 1
    assert edge["bound_by"] == "mixer01"  # 登录页身份:谁绑的桶

    card = client.get("/api/lots/1", headers=auth_headers).json()
    assert card["source_status"] == "已核对"
    assert card["ink_usage"]["barrel_no"] == "SLURRY-07"  # 用墨栏点回桶号
    assert card["ink_usage"]["base_ink_code"] == "BASE-BK-900"
    assert card["ink_usage"]["bound_by"] == "mixer01"


def test_faded_lid_label_must_be_relabelled_before_bind(client, auth_headers):
    """桶盖内签褪色须换签再绑,不得凭记忆填写基墨批号。"""
    r = client.post(
        "/api/kettles/1/bind-barrel",
        headers=auth_headers,
        json={"lot_id": 1, "barrel_no": "SLURRY-13", "base_ink_code": "BASE-MAG-12"},
    )
    assert r.status_code == 422, f"内签褪色必须停笔,实际 {r.status_code}: {r.text}"

    db = boot.get_database()
    row = db.conn.execute(
        "SELECT COUNT(*) AS c FROM slurry_bindings WHERE barrel_no='SLURRY-13'"
    ).fetchone()
    assert row["c"] == 0, "褪色内签不得落任何正式溯源边"

    relabel = client.post(
        "/api/kettles/barrels/SLURRY-13/relabel",
        headers=auth_headers,
        json={"base_ink_batch": "BASE-MAG-12"},
    )
    assert relabel.status_code == 200, f"换签须成功,实际 {relabel.status_code}: {relabel.text}"

    bound = client.post(
        "/api/kettles/1/bind-barrel",
        headers=auth_headers,
        json={"lot_id": 1, "barrel_no": "SLURRY-13", "base_ink_code": "BASE-MAG-12"},
    )
    assert bound.status_code == 200, f"换签后按新签绑定须落笔,实际 {bound.status_code}: {bound.text}"
    assert bound.json()["status"] == "bound"
