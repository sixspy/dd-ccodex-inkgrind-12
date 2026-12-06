"""inkgrind-12 乙路径口径:影子疑源单不得当成已核对来源。

错绑期间色样实验室来源栏显示待复核;看板用墨栏保持上一笔对得上的绑定;
错源缸不能进调度队列;复核更正后原子升正替换溯源边,疑源单留档两支批号。
"""

import backend.sqlite_boot as boot


def test_suspect_ticket_is_not_a_verified_source(client, auth_headers):
    """错绑期间:来源栏待复核,疑源单不算已核对,用墨栏保持上一笔。"""
    ok = client.post(
        "/api/kettles/2/bind-barrel",
        headers=auth_headers,
        json={"lot_id": 2, "barrel_no": "SLURRY-11", "base_ink_code": "BASE-CYN-01"},
    )
    assert ok.status_code == 200, f"先落一笔对得上的绑定,实际 {ok.status_code}: {ok.text}"

    bad = client.post(
        "/api/lab/bind-barrel",
        headers=auth_headers,
        json={
            "lot_id": 2,
            "barrel_no": "SLURRY-12",
            "base_ink_code": "BASE-BK-900",  # 错认;内签实为 BASE-CYN-02
            "expected_base_ink_code": "BASE-BK-900",
        },
    )
    assert bad.status_code == 202, f"错绑只落疑源单,实际 {bad.status_code}: {bad.text}"

    src = client.get("/api/lab/source/2", headers=auth_headers).json()
    assert src["status"] == "待复核", "错绑期间来源栏必须显示待复核"
    assert src["verified"] is False, "影子疑源单不能当成已核对来源"
    assert src["active_binding"]["barrel_no"] == "SLURRY-11"
    assert src["active_binding"]["base_ink_code"] == "BASE-CYN-01"
    assert len(src["open_tickets"]) == 1
    ticket = src["open_tickets"][0]
    assert ticket["claimed_base_ink_code"] == "BASE-BK-900"
    assert ticket["lid_base_ink_batch"] == "BASE-CYN-02"

    card = client.get("/api/lots/2", headers=auth_headers).json()
    assert card["source_status"] == "待复核"
    assert card["ink_usage"]["barrel_no"] == "SLURRY-11", "复核前用墨栏保持上一笔对得上的绑定"
    assert card["ink_usage"]["base_ink_code"] == "BASE-CYN-01"


def test_pending_review_lot_stays_out_of_dispatch(client, auth_headers):
    """错源缸不能进调度队列,调度卡片连草稿色号也不接收。"""
    queue_before = client.get("/api/dispatch/queue", headers=auth_headers).json()["queue"]
    assert any(item["lot_id"] == 4 for item in queue_before), "IG-2400-Z 本在可调度队列"

    bad = client.post(
        "/api/lab/bind-barrel",
        headers=auth_headers,
        json={
            "lot_id": 4,
            "barrel_no": "SLURRY-12",
            "base_ink_code": "BASE-BK-900",  # 错认;内签实为 BASE-CYN-02
            "expected_base_ink_code": "BASE-BK-900",
        },
    )
    assert bad.status_code == 202, f"错绑只落疑源单,实际 {bad.status_code}: {bad.text}"

    queue_after = client.get("/api/dispatch/queue", headers=auth_headers).json()["queue"]
    assert all(item["lot_id"] != 4 for item in queue_after), "待复核的缸不能进调度队列"

    retail = client.post(
        "/api/dispatch/mark-retail",
        headers=auth_headers,
        json={"lot_id": 4, "sale_color_code": "CYN-02", "mark_retail": True},
    )
    assert retail.status_code == 422, "调度卡片不接收待复核的缸,连草稿色号也不显示"


def test_review_promotes_ticket_atomically_replacing_edge(client, auth_headers):
    """复核更正后原子升正替换溯源边;疑源单留档两支批号,只选定那支进正式链。"""
    ok = client.post(
        "/api/kettles/1/bind-barrel",
        headers=auth_headers,
        json={"lot_id": 1, "barrel_no": "SLURRY-07", "base_ink_code": "BASE-BK-900"},
    )
    assert ok.status_code == 200

    bad = client.post(
        "/api/lab/bind-barrel",
        headers=auth_headers,
        json={
            "lot_id": 1,
            "barrel_no": "SLURRY-11",
            "base_ink_code": "BASE-MAG-12",  # 错认;内签实为 BASE-CYN-01
            "expected_base_ink_code": "BASE-MAG-12",
        },
    )
    assert bad.status_code == 202
    ticket_id = bad.json()["ticket_id"]

    card = client.get("/api/lots/1", headers=auth_headers).json()
    assert card["source_status"] == "待复核"
    assert card["ink_usage"]["barrel_no"] == "SLURRY-07", "复核前用墨栏保持上一笔"

    promote = client.post(
        f"/api/lab/source-tickets/{ticket_id}/promote",
        headers=auth_headers,
        json={"chosen_base_ink_code": "BASE-CYN-01"},  # 复核选定内签那支
    )
    assert promote.status_code == 200, f"升正须成功,实际 {promote.status_code}: {promote.text}"

    src = client.get("/api/lab/source/1", headers=auth_headers).json()
    assert src["status"] == "已核对"
    assert src["verified"] is True
    assert src["active_binding"]["barrel_no"] == "SLURRY-11"
    assert src["active_binding"]["base_ink_code"] == "BASE-CYN-01"
    assert src["open_tickets"] == []

    db = boot.get_database()
    edges = db.conn.execute(
        "SELECT * FROM slurry_bindings WHERE lot_id=1 AND active=1"
    ).fetchall()
    assert len(edges) == 1, "原子升正后只留一条在册溯源边"
    assert edges[0]["barrel_no"] == "SLURRY-11"
    assert edges[0]["base_ink_code"] == "BASE-CYN-01"
    assert edges[0]["bound_by"] == "mixer01"

    ticket = db.conn.execute(
        "SELECT * FROM suspect_source_tickets WHERE id=?", (ticket_id,)
    ).fetchone()
    assert ticket["status"] == "promoted"
    assert ticket["chosen_base_ink_code"] == "BASE-CYN-01", "升正只保留复核选定的那一支"
    assert ticket["claimed_base_ink_code"] == "BASE-MAG-12", "另一支留在疑源单里"
    assert ticket["lid_base_ink_batch"] == "BASE-CYN-01"

    again = client.post(
        f"/api/lab/source-tickets/{ticket_id}/promote",
        headers=auth_headers,
        json={"chosen_base_ink_code": "BASE-CYN-01"},
    )
    assert again.status_code == 422, "已结单不得重复升正"
