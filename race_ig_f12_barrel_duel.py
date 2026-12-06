#!/usr/bin/env python3
"""inkgrind-12 并发双请求:同一色浆桶同时被绑向两支基墨。

验证争用口径:两路抢绑只许一边原子升正,另一边留在影子疑源单里;
同一桶在册正式溯源边恰为一条,疑源单写清两支基墨各自的批号。

用法:
  python3 race_ig_f12_barrel_duel.py            # 进程内 TestClient 起库即发
  INKGRIND_LIVE=http://127.0.0.1:13511 python3 race_ig_f12_barrel_duel.py  # 打活服务
退出码 0 = 口径成立;1 = 两路都写成正式溯源(或升正缺失)。
"""

from __future__ import annotations

import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

BARREL = "SLURRY-08"  # 在籍内签 BASE-BK-900
TRUE_INK = "BASE-BK-900"
WRONG_INK = "BASE-MAG-12"


def _login_and_headers(post):
    res = post("/api/auth/login", json={"username": "mixer01", "password": "mixer01"})
    assert res.status_code == 200, f"登录失败: {res.status_code} {res.text}"
    return {"Authorization": f"Bearer {res.json()['token']}"}


def _duel(post, headers):
    """两路并发:一路认对内签 BASE-BK-900 到批次 1,一路错认 BASE-MAG-12 到批次 2。"""
    barrier = Barrier(2)

    def fire(lot_id, ink):
        barrier.wait()
        return post(
            "/api/lab/bind-barrel",
            headers=headers,
            json={
                "lot_id": lot_id,
                "barrel_no": BARREL,
                "base_ink_code": ink,
                "expected_base_ink_code": ink,
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_true = pool.submit(fire, 1, TRUE_INK)
        f_wrong = pool.submit(fire, 2, WRONG_INK)
        return f_true.result(), f_wrong.result()


def _check(conn):
    edges = conn.execute(
        "SELECT barrel_no, base_ink_code, lot_id, bound_by FROM slurry_bindings"
        " WHERE barrel_no=? AND active=1",
        (BARREL,),
    ).fetchall()
    tickets = conn.execute(
        "SELECT claimed_base_ink_code, lid_base_ink_batch, reason, status, opened_by"
        " FROM suspect_source_tickets WHERE barrel_no=? AND status='open'",
        (BARREL,),
    ).fetchall()
    return edges, tickets


def main() -> int:
    live = os.environ.get("INKGRIND_LIVE")
    if live:
        import httpx

        client = httpx.Client(base_url=live, timeout=10.0)
        post = client.post
        conn = None
    else:
        fd, path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        os.environ["INKGRIND_DB"] = path
        from fastapi.testclient import TestClient

        from backend.main import app
        from backend.sqlite_boot import get_database

        client = TestClient(app)
        client.__enter__()
        post = client.post
        conn = get_database().conn

    try:
        headers = _login_and_headers(post)
        r_true, r_wrong = _duel(post, headers)
        print(f"认对内签一路: HTTP {r_true.status_code} {r_true.json()}")
        print(f"错认基墨一路: HTTP {r_wrong.status_code} {r_wrong.json()}")

        codes = sorted([r_true.status_code, r_wrong.status_code])
        ok = codes == [200, 202]
        print(f"响应码对: {codes} -> {'符合口径' if ok else '两路不得都成功'}")

        if conn is not None:
            edges, tickets = _check(conn)
            print(f"在册正式溯源边: {[dict(e) for e in edges]}")
            print(f"未决疑源单: {[dict(t) for t in tickets]}")
            ok = ok and len(edges) == 1 and edges[0][1] == TRUE_INK and edges[0][2] == 1
            ok = ok and len(tickets) == 1 and tickets[0][0] == WRONG_INK and tickets[0][1] == TRUE_INK
        else:
            print("(活服务模式跳过库内直查,以响应码为准)")

        print("判定:", "PASS 一边升正一边留疑源单" if ok else "FAIL 争用口径被破坏")
        return 0 if ok else 1
    finally:
        if not live:
            client.__exit__(None, None, None)
            os.unlink(path)


if __name__ == "__main__":
    sys.exit(main())
