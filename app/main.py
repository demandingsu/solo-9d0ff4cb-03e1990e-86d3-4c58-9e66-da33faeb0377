"""FastAPI 入口：长卷压条取景调度服务。

- 长卷/落点/固定点建模，现场挪动与拍清记录落 SQLite
- BFS 输出最少挪动方案；按当前实况重新规划，拍不齐报无解且不改动实况
- 现场登记（挪动/拍清/重拍）在写事务内完成“读实况 → 校验 → 入账”：
  并发登记被串行化，不合规登记退回时实况与流水都不变
- 取景/详情读取同一时刻的一致性快照；求解期间现场仍可登记
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import JSONResponse

from . import __version__, db
from .planner import InfeasibleSetup, Planner, Slot
from .schemas import (
    MAX_POINTS,
    MAX_REGIONS,
    MAX_SLOTS,
    MarkShot,
    MoveRegister,
    PlanOut,
    PlanStep,
    ScrollCreate,
    ScrollOut,
    ShotOut,
    SlotOut,
)

DB_PATH = Path(os.environ.get("SCROLL_DB", "/data/scrolls.db"))


def get_db() -> db.sqlite3.Connection:
    conn = db.get_conn(DB_PATH)
    try:
        yield conn
    finally:
        conn.close()


# --------------------------------------------------------------- 演示数据
# 8 个落点 / 4 根压条 / 2 个固定点 / 4 个待拍区。
# 每个固定点配两个不遮画面的安全停放位和两个画面落点：
#   p1：安全位 s1/s2，画面位 s3(遮r1)/s4(遮r2)
#   p2：安全位 s5/s6，画面位 s7(遮r3)/s8(遮r4)
# 初始 4 根压条都在画面落点上、安全位全空；逐根挪回安全位，每步露出一个新区。
DEMO_SCROLL = {
    "name": "示范长卷《溪山行旅》",
    "regions": ["r1", "r2", "r3", "r4"],
    "fixed_points": ["p1", "p2"],
    "slots": [
        {"code": "s1", "presses": ["p1"], "covers": [], "start_position": "p1安全位A(0cm)"},
        {"code": "s2", "presses": ["p1"], "covers": [], "start_position": "p1安全位B(30cm)"},
        {"code": "s3", "presses": ["p1"], "covers": ["r1"], "start_position": "画面落点C(70cm)"},
        {"code": "s4", "presses": ["p1"], "covers": ["r2"], "start_position": "画面落点D(110cm)"},
        {"code": "s5", "presses": ["p2"], "covers": [], "start_position": "p2安全位E(150cm)"},
        {"code": "s6", "presses": ["p2"], "covers": [], "start_position": "p2安全位F(180cm)"},
        {"code": "s7", "presses": ["p2"], "covers": ["r3"], "start_position": "画面落点G(210cm)"},
        {"code": "s8", "presses": ["p2"], "covers": ["r4"], "start_position": "画面落点H(250cm)"},
    ],
    "initial_occupied": ["s3", "s4", "s7", "s8"],
}


def _seed_demo() -> None:
    conn = db.get_conn(DB_PATH)
    try:
        if conn.execute("SELECT COUNT(*) AS n FROM scrolls").fetchone()["n"]:
            return
        db.create_scroll(conn, DEMO_SCROLL)
    finally:
        conn.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db(DB_PATH)
    if os.environ.get("SEED_DEMO", "0") == "1":
        _seed_demo()
    yield


app = FastAPI(
    title="长卷取景压条调度服务",
    version=__version__,
    description=(
        "拍摄长卷时压条会遮住部分画面。本服务维护固定点、压条落点与待拍区，"
        "约束每次只能把一根压条挪到空落点且拿起后固定点仍全部受压，"
        "并用 BFS 求最少挪动的拍摄方案；现场登记不合规即退回。"
    ),
    lifespan=lifespan,
)


# ------------------------------------------------------------------ 辅助
def _validate_caps(payload: ScrollCreate) -> None:
    if not 1 <= len(payload.regions) <= MAX_REGIONS:
        raise HTTPException(422, f"待拍区数量须在 1~{MAX_REGIONS} 之间")
    if not 1 <= len(payload.fixed_points) <= MAX_POINTS:
        raise HTTPException(422, f"固定点数量须在 1~{MAX_POINTS} 之间")
    if not 1 <= len(payload.slots) <= MAX_SLOTS:
        raise HTTPException(422, f"压条落点数量须在 1~{MAX_SLOTS} 之间")
    if not payload.initial_occupied:
        raise HTTPException(422, "至少要有一根在位压条")
    slot_codes = {s.code for s in payload.slots}
    bad = set(payload.initial_occupied) - slot_codes
    if bad:
        raise HTTPException(422, f"初始在位落点不存在: {sorted(bad)}")
    region_set = set(payload.regions)
    point_set = set(payload.fixed_points)
    for s in payload.slots:
        unknown_p = set(s.presses) - point_set
        unknown_r = set(s.covers) - region_set
        if unknown_p:
            raise HTTPException(422, f"落点 {s.code} 压住了不存在的固定点: {sorted(unknown_p)}")
        if unknown_r:
            raise HTTPException(422, f"落点 {s.code} 遮住了不存在的区: {sorted(unknown_r)}")


def _build_planner(payload: ScrollCreate) -> Planner:
    try:
        return Planner(
            slots=[
                Slot(
                    code=s.code,
                    presses=frozenset(s.presses),
                    covers=frozenset(s.covers),
                )
                for s in payload.slots
            ],
            fixed_points=payload.fixed_points,
            regions=payload.regions,
            initial_occupied=payload.initial_occupied,
        )
    except InfeasibleSetup as exc:
        raise HTTPException(422, f"布局不合规：{exc}") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _scroll_out(data: dict) -> dict:
    return {
        "id": data["id"],
        "name": data["name"],
        "regions": data["regions"],
        "fixed_points": data["fixed_points"],
        "slots": [
            SlotOut(
                code=s["code"],
                presses=s["presses"],
                covers=s["covers"],
                start_position=s["start_position"],
            ).model_dump()
            for s in data["slots"]
        ],
        "initial_occupied": data["initial_occupied"],
        "occupied": data["occupied"],
        "shots": [ShotOut(**s).model_dump() for s in data["shots"]],
        "created_at": data["created_at"],
    }


def _require_scroll(planner_data: tuple | None) -> tuple[Planner, dict]:
    if planner_data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "长卷不存在")
    return planner_data


# ------------------------------------------------------------------ 路由
@app.get("/health", tags=["系统"])
def health() -> dict:
    return {"status": "ok", "version": __version__}


@app.post(
    "/api/scrolls",
    response_model=ScrollOut,
    status_code=201,
    tags=["长卷建模"],
    summary="录入长卷：待拍区、固定点、压条落点与起始位置",
)
def create_scroll(payload: ScrollCreate, conn=Depends(get_db)) -> dict:
    _validate_caps(payload)
    _build_planner(payload)  # 仅做合规校验，初始状态必须压住全部固定点
    scroll_id = db.create_scroll(conn, payload.model_dump())
    data = db.get_scroll(conn, scroll_id)
    return _scroll_out(data)


@app.get("/api/scrolls", tags=["长卷建模"], summary="列出所有长卷")
def list_scrolls(conn=Depends(get_db)) -> list[dict]:
    return db.list_scrolls(conn)


@app.get(
    "/api/scrolls/{scroll_id}",
    response_model=ScrollOut,
    tags=["长卷建模"],
    summary="查看长卷布局、当前压条与拍清实况",
)
def read_scroll(scroll_id: int, conn=Depends(get_db)) -> dict:
    with db.read_tx(conn):  # 布局、在位落点、拍清记录取同一时刻的快照
        data = db.get_scroll(conn, scroll_id)
    if data is None:
        raise HTTPException(404, "长卷不存在")
    return _scroll_out(data)


@app.get(
    "/api/scrolls/{scroll_id}/plan",
    response_model=PlanOut,
    tags=["拍摄方案"],
    summary="按当前压条与拍清记录重新出最少挪动方案",
)
def get_plan(scroll_id: int, conn=Depends(get_db)) -> dict:
    # 同一读事务内取在位落点与拍清状态：取景用的是同一时刻的快照。
    # 快照取出后即释放读事务，BFS 求解期间现场仍可正常登记。
    with db.read_tx(conn):
        planner_data = db.load_planner(conn, scroll_id)
        if planner_data is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "长卷不存在")
        planner, _ = planner_data
        occupied_mask, cleared_mask = db.current_masks(conn, scroll_id, planner)
    result = planner.solve(occupied_mask, cleared_mask)
    return {
        "scroll_id": scroll_id,
        "solvable": result["solvable"],
        "moves": result["moves"],
        "states_explored": result["states_explored"],
        "reachable_states": result["reachable_states"],
        "remaining_regions": result["remaining_regions"],
        "currently_visible": list(planner.visible_regions(occupied_mask)),
        "steps": [
            PlanStep(
                seq=st.seq,
                bar_from=st.bar_from,
                to_slot=st.to_slot,
                occupied=list(st.occupied),
                visible_regions=list(st.visible_regions),
                newly_visible=list(st.newly_visible),
            ).model_dump()
            for st in result["steps"]
        ],
    }


@app.post(
    "/api/scrolls/{scroll_id}/moves",
    status_code=201,
    tags=["现场登记"],
    summary="登记一次实际挪动（不合规退回，实况不改变）",
)
def register_move(scroll_id: int, payload: MoveRegister, conn=Depends(get_db)) -> dict:
    # 整个“读实况 → 校验 → 入账”在同一写事务内完成：并发登记被串行化，
    # 校验看到的是前一笔生效后的实况；校验失败抛 409 即整体回滚，
    # 实况与流水都不因这次退回而改变。
    with db.immediate_tx(conn):
        planner, _ = _require_scroll(db.load_planner(conn, scroll_id))
        occupied_mask, _ = db.current_masks(conn, scroll_id, planner)

        if payload.from_slot == payload.to_slot:
            raise HTTPException(409, "起点与落点相同，不构成挪动")
        f_idx = planner.code_to_idx.get(payload.from_slot)
        t_idx = planner.code_to_idx.get(payload.to_slot)
        if f_idx is None or t_idx is None:
            raise HTTPException(409, "起点或落点不存在")
        if not occupied_mask & (1 << f_idx):
            raise HTTPException(409, f"落点 {payload.from_slot} 上没有压条，无法拿起")
        if occupied_mask & (1 << t_idx):
            raise HTTPException(409, f"落点 {payload.to_slot} 已被压条占用，一次只能挪到空落点")
        held = occupied_mask ^ (1 << f_idx)
        if not planner.is_safe(held):
            missing = planner._uncovered_points(held)
            raise HTTPException(
                409,
                f"拿起 {payload.from_slot} 的压条将导致固定点失压: {missing}，登记退回",
            )

        new_mask = held | (1 << t_idx)
        new_occupied = list(planner._mask_to_codes(new_mask))
        log = db.append_move(
            conn, scroll_id, payload.from_slot, payload.to_slot, new_occupied, payload.note
        )
    return {
        "registered": True,
        "move": log,
        "occupied": new_occupied,
        "visible_regions": list(planner.visible_regions(new_mask)),
    }


@app.post(
    "/api/scrolls/{scroll_id}/shots/clear",
    status_code=201,
    tags=["现场登记"],
    summary="把当前露出的区登记为拍清",
)
def mark_cleared(scroll_id: int, payload: MarkShot, conn=Depends(get_db)) -> dict:
    # 与挪动登记相同：校验（区存在、未拍清、当前露出）与写入同事务，
    # 前一笔挪动若刚遮住该区，本笔校验即看到被遮实况并 409 回滚。
    with db.immediate_tx(conn):
        planner, data = _require_scroll(db.load_planner(conn, scroll_id))
        if payload.region not in planner.regions:
            raise HTTPException(404, f"待拍区 {payload.region} 不存在")
        shot = next(s for s in data["shots"] if s["region"] == payload.region)
        if shot["status"] == "cleared":
            raise HTTPException(409, f"区 {payload.region} 已拍清，无需重复登记；如需返工请走重拍接口")
        occupied_mask, _ = db.current_masks(conn, scroll_id, planner)
        if payload.region not in planner.visible_regions(occupied_mask):
            raise HTTPException(
                409,
                f"区 {payload.region} 当前被压条遮住，不能登记拍清，登记退回",
            )
        updated = db.set_shot_status(conn, scroll_id, payload.region, "cleared")
    return {"registered": True, "shot": updated}


@app.post(
    "/api/scrolls/{scroll_id}/shots/reset",
    status_code=200,
    tags=["现场登记"],
    summary="把已拍清的区改判为重拍（重新进入待拍）",
)
def reset_shot(scroll_id: int, payload: MarkShot, conn=Depends(get_db)) -> dict:
    # 改判重拍同样按生效前实况校验：校验与写入同一写事务，退回即回滚。
    with db.immediate_tx(conn):
        planner, data = _require_scroll(db.load_planner(conn, scroll_id))
        if payload.region not in planner.regions:
            raise HTTPException(404, f"待拍区 {payload.region} 不存在")
        shot = next(s for s in data["shots"] if s["region"] == payload.region)
        if shot["status"] != "cleared":
            raise HTTPException(409, f"区 {payload.region} 尚未拍清，不能改判重拍")
        updated = db.set_shot_status(conn, scroll_id, payload.region, "pending")
    return {"registered": True, "shot": updated, "note": "已改判重拍，方案将重新包含该区"}


@app.get(
    "/api/scrolls/{scroll_id}/moves",
    tags=["现场登记"],
    summary="查看该长卷的实际挪动流水",
)
def read_moves(scroll_id: int, conn=Depends(get_db)) -> list[dict]:
    with db.read_tx(conn):  # 存在性判断与流水读取保持同一快照
        exists = db.get_scroll(conn, scroll_id) is not None
        moves = db.list_moves(conn, scroll_id) if exists else []
    if not exists:
        raise HTTPException(404, "长卷不存在")
    return moves


@app.exception_handler(500)
def _internal(_request, exc):  # pragma: no cover - 兜底
    return JSONResponse(status_code=500, content={"detail": f"服务器内部错误: {exc}"})
