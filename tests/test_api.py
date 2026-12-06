"""API 端到端测试：登记、退回、重拍、重规划、无解与现场保留。"""
from tests.conftest import SOLVABLE_SCROLL, UNSOLVABLE_SCROLL


def _create(client, payload):
    r = client.post("/api/scrolls", json=payload)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_health_and_docs(client):
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/docs").status_code == 200
    spec = client.get("/openapi.json").json()
    assert "/api/scrolls" in spec["paths"]


def test_create_scroll_rejects_uncovered_initial_state(client):
    bad = {
        "name": "初始失压",
        "regions": ["r1"],
        "fixed_points": ["p1", "p2"],
        "slots": [
            {"code": "a", "presses": ["p1"], "covers": [], "start_position": "0"},
            {"code": "b", "presses": [], "covers": [], "start_position": "1"},
        ],
        "initial_occupied": ["a", "b"],
    }
    r = client.post("/api/scrolls", json=bad)
    assert r.status_code == 422
    assert "失压" in r.json()["detail"] or "固定点" in r.json()["detail"]


def test_capacity_validation(client):
    too_many = {
        "name": "超量",
        "regions": [f"r{i}" for i in range(9)],
        "fixed_points": ["p1"],
        "slots": [
            {"code": "a", "presses": ["p1"], "covers": [], "start_position": "0"}
        ],
        "initial_occupied": ["a"],
    }
    assert client.post("/api/scrolls", json=too_many).status_code == 422


def test_plan_minimum_moves_and_full_workflow(client):
    sid = _create(client, SOLVABLE_SCROLL)

    plan = client.get(f"/api/scrolls/{sid}/plan").json()
    assert plan["solvable"] is True
    assert plan["moves"] == 2
    # 初始全部区域中 r3 露出，r1/r2 被遮
    assert plan["currently_visible"] == ["r3"]

    # 按方案执行第一步
    first = plan["steps"][0]
    r = client.post(
        f"/api/scrolls/{sid}/moves",
        json={"from_slot": first["bar_from"], "to_slot": first["to_slot"]},
    )
    assert r.status_code == 201, r.text

    detail = client.get(f"/api/scrolls/{sid}").json()
    assert set(detail["occupied"]) == set(first["occupied"])

    # 登记拍清：被遮住的 r1 退回
    blocked = client.post(
        f"/api/scrolls/{sid}/shots/clear", json={"region": "r1"}
    )
    assert blocked.status_code == 409
    assert "遮住" in blocked.json()["detail"]

    # 执行第二步，r1/r2 同时露出
    second = client.get(f"/api/scrolls/{sid}/plan").json()["steps"][0]
    r = client.post(
        f"/api/scrolls/{sid}/moves",
        json={"from_slot": second["bar_from"], "to_slot": second["to_slot"]},
    )
    assert r.status_code == 201
    assert set(r.json()["visible_regions"]) == {"r1", "r2", "r3"}

    for region in ("r1", "r2", "r3"):
        r = client.post(
            f"/api/scrolls/{sid}/shots/clear", json={"region": region}
        )
        assert r.status_code == 201, r.text

    # 全部拍清后方案为空操作
    plan = client.get(f"/api/scrolls/{sid}/plan").json()
    assert plan["solvable"] is True
    assert plan["moves"] == 0
    assert plan["remaining_regions"] == []

    # 流水两条
    moves = client.get(f"/api/scrolls/{sid}/moves").json()
    assert [m["seq"] for m in moves] == [1, 2]


def test_rejudge_reset_reopens_region_in_plan(client):
    sid = _create(client, SOLVABLE_SCROLL)
    # 两步走到位
    for _ in range(2):
        plan = client.get(f"/api/scrolls/{sid}/plan").json()
        st = plan["steps"][0]
        client.post(
            f"/api/scrolls/{sid}/moves",
            json={"from_slot": st["bar_from"], "to_slot": st["to_slot"]},
        )

    client.post(f"/api/scrolls/{sid}/shots/clear", json={"region": "r1"})
    client.post(f"/api/scrolls/{sid}/shots/clear", json={"region": "r2"})
    client.post(f"/api/scrolls/{sid}/shots/clear", json={"region": "r3"})
    # 未拍清的区不能重拍（先把 r2 改判重拍再试一次需要 pending，这里直接验证 r3 已 cleared）
    # r1 改判重拍：重新进入待拍；因当前仍露出，方案 0 步但仍包含 r1
    r = client.post(f"/api/scrolls/{sid}/shots/reset", json={"region": "r1"})
    assert r.status_code == 200
    plan = client.get(f"/api/scrolls/{sid}/plan").json()
    assert plan["remaining_regions"] == ["r1"]
    assert plan["moves"] == 0

    # 对已 pending 的 r1 再次判重拍应退回
    r = client.post(f"/api/scrolls/{sid}/shots/reset", json={"region": "r1"})
    assert r.status_code == 409

    # 挪动压条重新遮住 r1 后（e->a：a 重新在位，与 b 一起挡住 r1），方案再次需要挪动
    client.post(f"/api/scrolls/{sid}/moves", json={"from_slot": "e", "to_slot": "a"})
    plan = client.get(f"/api/scrolls/{sid}/plan").json()
    assert plan["solvable"] is True
    assert plan["moves"] >= 1
    assert "r1" in plan["remaining_regions"]


def test_illegal_move_lifting_unprotected_bar_is_rejected_and_state_kept(client):
    sid = _create(client, UNSOLVABLE_SCROLL)
    before = client.get(f"/api/scrolls/{sid}").json()

    # a 是 p1 的唯一压条，拿起即失压
    r = client.post(
        f"/api/scrolls/{sid}/moves", json={"from_slot": "a", "to_slot": "d"}
    )
    assert r.status_code == 409
    assert "失压" in r.json()["detail"]

    # 挪到占用落点也退回（b 当前被占用）
    r = client.post(
        f"/api/scrolls/{sid}/moves", json={"from_slot": "c", "to_slot": "b"}
    )
    assert r.status_code == 409

    # 空起点退回
    r = client.post(
        f"/api/scrolls/{sid}/moves", json={"from_slot": "d", "to_slot": "a"}
    )
    assert r.status_code == 409

    after = client.get(f"/api/scrolls/{sid}").json()
    assert after["occupied"] == before["occupied"]
    assert client.get(f"/api/scrolls/{sid}/moves").json() == []


def test_unsolvable_plan_reports_no_solution_and_preserves_reality(client):
    sid = _create(client, UNSOLVABLE_SCROLL)
    before = client.get(f"/api/scrolls/{sid}").json()

    plan = client.get(f"/api/scrolls/{sid}/plan").json()
    assert plan["solvable"] is False
    assert plan["moves"] is None
    assert plan["steps"] == []
    assert "r1" in plan["remaining_regions"]

    # 报无解不改实况
    after = client.get(f"/api/scrolls/{sid}").json()
    assert after["occupied"] == before["occupied"]

    # 唯一合法挪动 c->d 仍可登记，登记后依旧无解且实况被保留
    r = client.post(
        f"/api/scrolls/{sid}/moves", json={"from_slot": "c", "to_slot": "d"}
    )
    assert r.status_code == 201
    plan = client.get(f"/api/scrolls/{sid}/plan").json()
    assert plan["solvable"] is False
    detail = client.get(f"/api/scrolls/{sid}").json()
    assert set(detail["occupied"]) == {"a", "b", "d"}


def test_duplicate_clear_and_unknown_entities(client):
    sid = _create(client, SOLVABLE_SCROLL)
    r = client.post(f"/api/scrolls/{sid}/shots/clear", json={"region": "rx"})
    assert r.status_code == 404
    r = client.get(f"/api/scrolls/9999/plan")
    assert r.status_code == 404

    # r3 初始就露出，拍清后重复登记退回
    assert client.post(
        f"/api/scrolls/{sid}/shots/clear", json={"region": "r3"}
    ).status_code == 201
    r = client.post(f"/api/scrolls/{sid}/shots/clear", json={"region": "r3"})
    assert r.status_code == 409
