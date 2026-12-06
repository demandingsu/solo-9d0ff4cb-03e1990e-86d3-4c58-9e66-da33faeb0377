"""并发登记与一致性测试：交错挪动、拍清/重拍与取景快照。

核心不变量：从初始落点顺着挪动流水重放，每一步都合规，且终点等于
库里当前在位落点——流水与实况永不脱节。
"""
import random
import threading

from app.planner import Planner, Slot
from tests.conftest import SOLVABLE_SCROLL


def _create(client, payload):
    r = client.post("/api/scrolls", json=payload)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _planner_from(payload) -> Planner:
    return Planner(
        slots=[
            Slot(code=s["code"], presses=frozenset(s["presses"]), covers=frozenset(s["covers"]))
            for s in payload["slots"]
        ],
        fixed_points=payload["fixed_points"],
        regions=payload["regions"],
        initial_occupied=payload["initial_occupied"],
    )


def _assert_replayable(planner, initial, moves, final_occupied):
    """顺着流水从初始落点重放：每笔在重放到的实况下都必须合规，
    且重放终点与库中当前在位落点一致。"""
    mask = planner._codes_to_mask(initial)
    for m in moves:
        assert planner.legal_after(mask, m["from_slot"], m["to_slot"]), (
            f"流水第 {m['seq']} 笔 {m['from_slot']}->{m['to_slot']} 在重放时不合规"
        )
        f = planner.code_to_idx[m["from_slot"]]
        t = planner.code_to_idx[m["to_slot"]]
        mask = (mask ^ (1 << f)) | (1 << t)
    assert set(planner._mask_to_codes(mask)) == set(final_occupied), (
        "重放终点与当前在位落点不一致"
    )


def _fire(client, calls):
    """并发发出若干请求：所有线程在栅栏处就绪后同时放行。"""
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def worker(i, method, path, body):
        barrier.wait(timeout=10)
        r = getattr(client, method)(path, json=body) if body is not None else getattr(client, method)(path)
        results[i] = r

    threads = [
        threading.Thread(target=worker, args=(i, method, path, body))
        for i, (method, path, body) in enumerate(calls)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert all(r is not None for r in results), "有请求未在限时内返回（疑似死锁）"
    return results


def _state(client, sid):
    detail = client.get(f"/api/scrolls/{sid}").json()
    moves = client.get(f"/api/scrolls/{sid}/moves").json()
    return detail, moves


# 失压交错专用布局：p1 由 a/c 压、p2 由 b/c 压。
# c->d 先入账则 a->e 拿起时 p1 失压；a->e 先入账则 c->d 拿起时 p1 失压。
PRESSURE_SCROLL = {
    "name": "并发-失压交错",
    "regions": ["r1"],
    "fixed_points": ["p1", "p2"],
    "slots": [
        {"code": "a", "presses": ["p1"], "covers": [], "start_position": "0cm"},
        {"code": "b", "presses": ["p2"], "covers": [], "start_position": "10cm"},
        {"code": "c", "presses": ["p1", "p2"], "covers": [], "start_position": "20cm"},
        {"code": "d", "presses": [], "covers": [], "start_position": "30cm"},
        {"code": "e", "presses": [], "covers": [], "start_position": "40cm"},
    ],
    "initial_occupied": ["a", "b", "c"],
}

# 挪动遮区交错专用布局：r1 初始露出，a->c 入账后 r1 被 c 遮住。
COVER_SCROLL = {
    "name": "并发-挪动遮区",
    "regions": ["r1"],
    "fixed_points": ["p1"],
    "slots": [
        {"code": "a", "presses": ["p1"], "covers": [], "start_position": "0cm"},
        {"code": "b", "presses": ["p1"], "covers": [], "start_position": "10cm"},
        {"code": "c", "presses": ["p1"], "covers": ["r1"], "start_position": "20cm"},
    ],
    "initial_occupied": ["a", "b"],
}


def test_interleaved_moves_to_same_empty_slot_exactly_one_recorded(client):
    sid = _create(client, SOLVABLE_SCROLL)
    # 两笔对初始实况都合规，但目标都是空落点 d：串行后第二笔必须 409
    r1, r2 = _fire(client, [
        ("post", f"/api/scrolls/{sid}/moves", {"from_slot": "c", "to_slot": "d"}),
        ("post", f"/api/scrolls/{sid}/moves", {"from_slot": "b", "to_slot": "d"}),
    ])
    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [201, 409], f"应一笔入账一笔退回，实际 {statuses}"

    detail, moves = _state(client, sid)
    assert len(moves) == 1 and moves[0]["seq"] == 1
    _assert_replayable(_planner_from(SOLVABLE_SCROLL), ["a", "b", "c"], moves, detail["occupied"])


def test_interleaved_pressure_loss_second_rejected(client):
    sid = _create(client, PRESSURE_SCROLL)
    # 无论谁先入账，后一笔拿起时都会让 p1 失压
    r1, r2 = _fire(client, [
        ("post", f"/api/scrolls/{sid}/moves", {"from_slot": "c", "to_slot": "d"}),
        ("post", f"/api/scrolls/{sid}/moves", {"from_slot": "a", "to_slot": "e"}),
    ])
    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [201, 409], f"应一笔入账一笔退回，实际 {statuses}"
    loser = r1 if r1.status_code == 409 else r2
    assert "失压" in loser.json()["detail"]

    detail, moves = _state(client, sid)
    assert len(moves) == 1, "退回的那笔不能进流水"
    _assert_replayable(_planner_from(PRESSURE_SCROLL), ["a", "b", "c"], moves, detail["occupied"])


def test_interleaved_both_valid_moves_all_recorded_and_replayable(client):
    sid = _create(client, SOLVABLE_SCROLL)
    # a->f 与 c->e 无论谁先谁后都合规（拿起后 b 始终压住全部固定点）：都应入账
    r1, r2 = _fire(client, [
        ("post", f"/api/scrolls/{sid}/moves", {"from_slot": "a", "to_slot": "f"}),
        ("post", f"/api/scrolls/{sid}/moves", {"from_slot": "c", "to_slot": "e"}),
    ])
    assert r1.status_code == 201 and r2.status_code == 201, (
        f"两笔都合规应都入账，实际 {r1.status_code}/{r2.status_code}"
    )

    detail, moves = _state(client, sid)
    assert [m["seq"] for m in moves] == [1, 2]
    assert set(detail["occupied"]) == {"b", "e", "f"}
    _assert_replayable(_planner_from(SOLVABLE_SCROLL), ["a", "b", "c"], moves, detail["occupied"])


def test_interleaved_move_and_clear_is_a_valid_serialization(client):
    sid = _create(client, COVER_SCROLL)
    # a->c 会让 r1 被遮；与 clear r1 交错，结果必须等于某种先后串行：
    # clear 先则 201（r1 cleared），move 先则 clear 409（r1 仍 pending）
    r_move, r_clear = _fire(client, [
        ("post", f"/api/scrolls/{sid}/moves", {"from_slot": "a", "to_slot": "c"}),
        ("post", f"/api/scrolls/{sid}/shots/clear", {"region": "r1"}),
    ])
    assert r_move.status_code == 201  # 挪动本身无论先后都合规

    detail, moves = _state(client, sid)
    shot = next(s for s in detail["shots"] if s["region"] == "r1")
    if r_clear.status_code == 201:
        assert shot["status"] == "cleared", "拍清入账则实况必须是 cleared"
    else:
        assert r_clear.status_code == 409
        assert "遮住" in r_clear.json()["detail"]
        assert shot["status"] == "pending", "拍清退回则实况必须保持 pending"
    assert set(detail["occupied"]) == {"b", "c"}
    _assert_replayable(_planner_from(COVER_SCROLL), ["a", "b"], moves, detail["occupied"])


def test_plan_snapshot_stays_wellformed_during_reset_storm(client):
    """重拍/拍清高频交替时持续取景：每次响应都必须自洽、无 5xx。"""
    sid = _create(client, SOLVABLE_SCROLL)
    # r3 无遮挡，先拍清，之后 reset/clear 交替都有得做
    assert client.post(f"/api/scrolls/{sid}/shots/clear", json={"region": "r3"}).status_code == 201

    stop = threading.Event()
    errors = []

    def flipper():
        while not stop.is_set():
            client.post(f"/api/scrolls/{sid}/shots/reset", json={"region": "r3"})
            client.post(f"/api/scrolls/{sid}/shots/clear", json={"region": "r3"})

    def planner_reader():
        try:
            for _ in range(60):
                r = client.get(f"/api/scrolls/{sid}/plan")
                assert r.status_code == 200, f"取景返回 {r.status_code}"
                plan = r.json()
                # 本次取景自洽性：r1/r2 从未拍清，必在待拍清单；r3 无遮挡必在露出清单
                assert {"r1", "r2"} <= set(plan["remaining_regions"])
                assert "r3" in plan["currently_visible"]
                assert plan["solvable"] is True
                assert isinstance(plan["moves"], int)
        except AssertionError as exc:  # 记录后由主线程抛出
            errors.append(exc)

    readers = [threading.Thread(target=planner_reader) for _ in range(3)]
    flip = threading.Thread(target=flipper)
    for t in readers + [flip]:
        t.start()
    for t in readers:
        t.join(timeout=60)
    stop.set()
    flip.join(timeout=60)
    assert not errors, f"重拍风暴中取景出现不自洽: {errors[0]}"


def test_stress_interleaved_registrations_keep_log_replayable(client):
    """多线程混杂登记（挪动/拍清/重拍/取景）后，流水必须可重放还原实况。"""
    sid = _create(client, SOLVABLE_SCROLL)
    problems = []

    def worker(seed):
        rng = random.Random(seed)
        try:
            for _ in range(15):
                plan = client.get(f"/api/scrolls/{sid}/plan").json()
                action = rng.random()
                if action < 0.5 and plan["steps"]:
                    st = plan["steps"][0]
                    # 按取景建议登记挪动；交错下被退回是预期行为
                    client.post(
                        f"/api/scrolls/{sid}/moves",
                        json={"from_slot": st["bar_from"], "to_slot": st["to_slot"]},
                    )
                elif action < 0.75 and plan["currently_visible"]:
                    region = rng.choice(plan["currently_visible"])
                    client.post(f"/api/scrolls/{sid}/shots/clear", json={"region": region})
                else:
                    detail = client.get(f"/api/scrolls/{sid}").json()
                    cleared = [s["region"] for s in detail["shots"] if s["status"] == "cleared"]
                    if cleared:
                        client.post(
                            f"/api/scrolls/{sid}/shots/reset",
                            json={"region": rng.choice(cleared)},
                        )
        except Exception as exc:  # noqa: BLE001 - 汇总后统一失败
            problems.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert not problems, f"并发登记出现异常: {problems[0]}"

    detail, moves = _state(client, sid)
    assert [m["seq"] for m in moves] == list(range(1, len(moves) + 1)), "流水序号必须连续无缺"
    _assert_replayable(
        _planner_from(SOLVABLE_SCROLL), ["a", "b", "c"], moves, detail["occupied"]
    )
    # 压力过后服务仍健康，取景正常
    assert client.get(f"/api/scrolls/{sid}/plan").status_code == 200
