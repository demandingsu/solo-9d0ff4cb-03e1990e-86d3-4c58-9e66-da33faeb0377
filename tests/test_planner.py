"""规划器单元测试：最短序列、失压约束、无解判定。"""
import pytest

from app.planner import InfeasibleSetup, Planner, Slot


def _slot(code, presses, covers):
    return Slot(code=code, presses=frozenset(presses), covers=frozenset(covers))


def make_solvable():
    return Planner(
        slots=[
            _slot("a", ["p1"], ["r1", "r2"]),
            _slot("b", ["p1", "p2"], ["r1", "r2"]),
            _slot("c", ["p2"], []),
            _slot("d", ["p1"], ["r2"]),
            _slot("e", ["p2"], []),
            _slot("f", ["p1"], []),
        ],
        fixed_points=["p1", "p2"],
        regions=["r1", "r2", "r3"],
        initial_occupied=["a", "b", "c"],
    )


def test_initial_layout_must_cover_all_fixed_points():
    with pytest.raises(InfeasibleSetup):
        Planner(
            slots=[_slot("a", ["p1"], []), _slot("b", [], [])],
            fixed_points=["p1", "p2"],
            regions=["r1"],
            initial_occupied=["a", "b"],  # p2 无人压
        )


def test_bfs_returns_shortest_sequence_and_visibility():
    planner = make_solvable()
    mask = planner._codes_to_mask(["a", "b", "c"])
    result = planner.solve(mask, cleared_mask=0)
    assert result["solvable"] is True
    # 最短 2 步：a->f 与 b->e（顺序可交换），r1/r2 同时露出
    assert result["moves"] == 2
    final = result["steps"][-1]
    assert set(final.occupied) == {"c", "e", "f"}
    assert set(final.visible_regions) == {"r1", "r2", "r3"}
    # 每一步都必须保持固定点全覆盖
    for st in result["steps"]:
        m = planner._codes_to_mask(list(st.occupied))
        assert planner.is_safe(m)


def test_lifting_unprotected_bar_is_not_a_legal_move():
    planner = make_solvable()
    mask = planner._codes_to_mask(["a", "b", "c"])
    moves = {planner.slots[f].code for f, _ in planner.legal_moves(mask)}
    # a 拿起后 p1 仍有 b 压；b 拿起后 p2 剩 c、p1 剩 a；c 拿起后 p2 仍有 b
    assert set(moves) == {"a", "b", "c"}

    # 无解场景里 a、b 分别是 p1、p2 的唯一压条，拿起即失压，只有不压点的 c 能动
    stuck = Planner(
        slots=[
            _slot("a", ["p1"], ["r1"]),
            _slot("b", ["p2"], ["r1"]),
            _slot("c", [], []),
            _slot("d", [], ["r2"]),
        ],
        fixed_points=["p1", "p2"],
        regions=["r1", "r2"],
        initial_occupied=["a", "b", "c"],
    )
    smask = stuck._codes_to_mask(["a", "b", "c"])
    assert {stuck.slots[f].code for f, _ in stuck.legal_moves(smask)} == {"c"}


def test_unsolvable_reported_without_mutating_state():
    stuck = Planner(
        slots=[
            _slot("a", ["p1"], ["r1"]),
            _slot("b", ["p2"], ["r1"]),
            _slot("c", [], []),
            _slot("d", [], ["r2"]),
        ],
        fixed_points=["p1", "p2"],
        regions=["r1", "r2"],
        initial_occupied=["a", "b", "c"],
    )
    smask = stuck._codes_to_mask(["a", "b", "c"])
    result = stuck.solve(smask, cleared_mask=0)
    assert result["solvable"] is False
    assert result["moves"] is None
    assert result["steps"] == []
    # 规划是纯函数，调用前后状态一致
    assert stuck._mask_to_codes(smask) == ("a", "b", "c")


def test_cleared_regions_are_removed_from_goal():
    planner = make_solvable()
    mask = planner._codes_to_mask(["a", "b", "c"])
    cleared = 1 << planner.regions.index("r1")  # r1 已拍清
    result = planner.solve(mask, cleared)
    assert result["solvable"] is True
    # r2 同时被 a、b 遮挡，至少要腾出这两个落点，最短 2 步；
    # r1 已拍清，即使终局仍被 d 之类落点遮挡也不影响达标
    assert result["moves"] == 2
    final_visible = set(result["steps"][-1].visible_regions)
    assert "r2" in final_visible and "r3" in final_visible
    assert "r1" not in result["remaining_regions"]


def test_legal_after_gate_for_registration():
    planner = make_solvable()
    mask = planner._codes_to_mask(["a", "b", "c"])
    assert planner.legal_after(mask, "c", "d") is True
    assert planner.legal_after(mask, "a", "b") is False  # 落点被占
    assert planner.legal_after(mask, "d", "e") is False  # 起点空
    assert planner.legal_after(mask, "a", "zz") is False  # 落点不存在


def test_capacity_limits():
    slots = [_slot(f"s{i}", ["p1"], []) for i in range(9)]
    with pytest.raises(ValueError):
        Planner(slots=slots, fixed_points=["p1"], regions=["r1"], initial_occupied=["s0"])
