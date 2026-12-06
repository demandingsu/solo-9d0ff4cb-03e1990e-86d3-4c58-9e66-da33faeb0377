"""最少挪动规划器（纯函数，不接触数据库）。

问题模型
--------
- 长卷被划分为若干待拍区（region），每区的归属关系由各压条落点（slot）的
  ``covers`` 推导：一个区被且仅被所有声明覆盖它的落点遮住。
- 每个落点还压住若干固定点（fixed point）。任何时刻，所有固定点都必须
  至少被一根在位压条压住。
- 一次操作只能把一根压条从一个已占用落点挪到一个空落点；拿起压条后，
  留在原落点以外的压条仍须压住全部固定点，否则该挪动非法。
- 目标：从当前在位落点集合出发，用最少的合法挪动，让所有仍待拍的区
  （未拍清 / 被判重拍）同时露出，逐区拍摄。

规划
----
压条彼此不可区分，因此状态就是"在位落点集合"的位掩码。合法状态数最多
2^8 = 256，直接 BFS 即可保证最短序列；按落点编码字典序展开，结果确定。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Slot:
    """一个压条落点。"""

    code: str
    presses: frozenset[str]
    covers: frozenset[str]


@dataclass(frozen=True)
class Step:
    """方案中的一步挪动及其拍摄窗口。"""

    seq: int
    bar_from: str
    to_slot: str
    occupied: tuple[str, ...]
    visible_regions: tuple[str, ...]
    newly_visible: tuple[str, ...]


class InfeasibleSetup(ValueError):
    """长卷布局本身不合规（例如初始状态失压）。"""


class Planner:
    def __init__(
        self,
        slots: list[Slot],
        fixed_points: list[str],
        regions: list[str],
        initial_occupied: list[str],
    ):
        if not 1 <= len(slots) <= 8:
            raise ValueError("压条落点数量必须在 1~8 之间")
        if not 1 <= len(fixed_points) <= 8:
            raise ValueError("固定点数量必须在 1~8 之间")
        if not 1 <= len(regions) <= 8:
            raise ValueError("待拍区数量必须在 1~8 之间")

        codes = [s.code for s in slots]
        if len(set(codes)) != len(codes):
            raise ValueError("落点编码不能重复")
        unknown = set(initial_occupied) - set(codes)
        if unknown:
            raise ValueError(f"初始落点不存在: {sorted(unknown)}")

        self.fixed_points = tuple(fixed_points)
        self.regions = tuple(regions)
        # 按编码排序保证 BFS 展开顺序确定
        self.slots = tuple(sorted(slots, key=lambda s: s.code))
        self.code_to_idx = {s.code: i for i, s in enumerate(self.slots)}
        self.n = len(self.slots)
        self.all_mask = (1 << self.n) - 1

        self.press_masks = [
            self._refs_to_mask(s.presses, fixed_points, "压住的固定点", s.code)
            for s in self.slots
        ]
        self.cover_masks = [
            self._refs_to_mask(s.covers, regions, "遮住的区", s.code)
            for s in self.slots
        ]
        self.all_points_mask = (1 << len(fixed_points)) - 1
        self.all_regions_mask = (1 << len(regions)) - 1

        # 区 -> 遮住它的落点掩码
        self.region_blockers: list[int] = [0] * len(regions)
        for i, cm in enumerate(self.cover_masks):
            for r in range(len(regions)):
                if cm & (1 << r):
                    self.region_blockers[r] |= 1 << i

        self.initial_mask = self._codes_to_mask(initial_occupied)
        if not self.is_safe(self.initial_mask):
            missing = self._uncovered_points(self.initial_mask)
            raise InfeasibleSetup(
                f"初始压条布置未压住全部固定点，缺少: {missing}"
            )

    # ------------------------------------------------------------------ 工具
    def _refs_to_mask(
        self,
        refs: frozenset[str],
        universe: list[str],
        label: str,
        slot_code: str,
    ) -> int:
        u = set(universe)
        bad = set(refs) - u
        if bad:
            raise ValueError(
                f"落点 {slot_code} 的{label}引用了不存在的对象: {sorted(bad)}"
            )
        idx = {code: i for i, code in enumerate(universe)}
        mask = 0
        for ref in refs:
            mask |= 1 << idx[ref]
        return mask

    def _codes_to_mask(self, codes: list[str]) -> int:
        mask = 0
        for code in codes:
            mask |= 1 << self.code_to_idx[code]
        return mask

    def _mask_to_codes(self, mask: int) -> tuple[str, ...]:
        return tuple(
            self.slots[i].code for i in range(self.n) if mask & (1 << i)
        )

    def is_safe(self, occupied_mask: int) -> bool:
        """当前在位压条是否压住全部固定点。"""
        covered = 0
        for i in range(self.n):
            if occupied_mask & (1 << i):
                covered |= self.press_masks[i]
        return covered == self.all_points_mask

    def _uncovered_points(self, occupied_mask: int) -> list[str]:
        covered = 0
        for i in range(self.n):
            if occupied_mask & (1 << i):
                covered |= self.press_masks[i]
        missing = []
        for i, point in enumerate(self.fixed_points):
            if not covered & (1 << i):
                missing.append(point)
        return missing

    def legal_moves(self, occupied_mask: int) -> list[tuple[int, int]]:
        """返回 (from_idx, to_idx) 列表，按编码字典序。

        拿起 from 落点的压条后剩余压条仍须全覆盖固定点；to 必须是空落点。
        """
        moves: list[tuple[int, int]] = []
        empty = self.all_mask ^ occupied_mask
        for f in range(self.n):
            if not occupied_mask & (1 << f):
                continue
            held = occupied_mask ^ (1 << f)
            if not self.is_safe(held):
                continue  # 拿起即失压，该压条此时不能动
            for t in range(self.n):
                if empty & (1 << t):
                    moves.append((f, t))
        return moves

    def visible_regions(self, occupied_mask: int) -> tuple[str, ...]:
        """当前没有任何在位压条遮挡的区，即露出可拍的区。"""
        visible = []
        for r, blockers in enumerate(self.region_blockers):
            if occupied_mask & blockers:
                continue
            visible.append(self.regions[r])
        return tuple(visible)

    def legal_after(self, occupied_mask: int, from_code: str, to_code: str) -> bool:
        """登记接口用：校验一次具体挪动是否合规。"""
        f = self.code_to_idx.get(from_code)
        t = self.code_to_idx.get(to_code)
        if f is None or t is None:
            return False
        if not occupied_mask & (1 << f):
            return False  # 起点没有压条
        if occupied_mask & (1 << t):
            return False  # 落点已被占用
        held = occupied_mask ^ (1 << f)
        return self.is_safe(held)

    # ------------------------------------------------------------------ 规划
    def solve(
        self, current_mask: int, cleared_mask: int
    ) -> dict:
        """BFS 求从 current_mask 到"所有未拍清区同时露出"的最短挪动序列。

        ``cleared_mask`` 中已拍清的区不再要求露出，但方案每一步仍会报告
        当时露出的全部区域，便于馆员顺带补拍。
        """
        if not self.is_safe(current_mask):
            raise InfeasibleSetup("当前压条状态已失压，无法规划")

        target_mask = self.all_regions_mask & ~cleared_mask
        initial_visible = self._visible_mask(current_mask)

        def is_goal(mask: int) -> bool:
            return self._visible_mask(mask) & target_mask == target_mask

        if is_goal(current_mask):
            return {
                "solvable": True,
                "moves": 0,
                "steps": [],
                "states_explored": 1,
                "reachable_states": 1,
                "remaining_regions": list(
                    self.regions[r]
                    for r in range(len(self.regions))
                    if target_mask & (1 << r)
                ),
            }

        # BFS：parent[state] = (上一状态, from_idx, to_idx)
        parent: dict[int, tuple[int, int, int]] = {}
        queue = [current_mask]
        head = 0
        goal: int | None = None
        while head < len(queue):
            state = queue[head]
            head += 1
            for f, t in self.legal_moves(state):
                nxt = (state ^ (1 << f)) | (1 << t)
                if nxt in parent or nxt == current_mask:
                    continue
                parent[nxt] = (state, f, t)
                if is_goal(nxt):
                    goal = nxt
                    break
                queue.append(nxt)
            if goal is not None:
                break

        reachable = 1 + len(parent)

        if goal is None:
            return {
                "solvable": False,
                "moves": None,
                "steps": [],
                "states_explored": reachable,
                "reachable_states": reachable,
                "remaining_regions": list(
                    self.regions[r]
                    for r in range(len(self.regions))
                    if target_mask & (1 << r)
                ),
            }

        # 回溯路径
        chain: list[tuple[int, int, int]] = []
        node = goal
        while node != current_mask:
            prev, f, t = parent[node]
            chain.append((prev, f, t))
            node = prev
        chain.reverse()

        steps: list[Step] = []
        state = current_mask
        prev_visible = initial_visible
        for seq, (_, f, t) in enumerate(chain, start=1):
            state = (state ^ (1 << f)) | (1 << t)
            vis = self._visible_mask(state)
            newly = vis & ~prev_visible
            steps.append(
                Step(
                    seq=seq,
                    bar_from=self.slots[f].code,
                    to_slot=self.slots[t].code,
                    occupied=self._mask_to_codes(state),
                    visible_regions=tuple(
                        self.regions[r]
                        for r in range(len(self.regions))
                        if vis & (1 << r)
                    ),
                    newly_visible=tuple(
                        self.regions[r]
                        for r in range(len(self.regions))
                        if newly & (1 << r)
                    ),
                )
            )
            prev_visible = vis

        return {
            "solvable": True,
            "moves": len(steps),
            "steps": steps,
            "states_explored": reachable,
            "reachable_states": reachable,
            "remaining_regions": list(
                self.regions[r]
                for r in range(len(self.regions))
                if target_mask & (1 << r)
            ),
        }

    def _visible_mask(self, occupied_mask: int) -> int:
        mask = 0
        for r, blockers in enumerate(self.region_blockers):
            if not occupied_mask & blockers:
                mask |= 1 << r
        return mask
