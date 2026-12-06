"""SQLite 存储层。现场记录（挪动、拍清/重拍）全部落库，不丢实况。"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from .planner import Planner, Slot

_write_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_conn(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(
        str(db_path),
        timeout=30,
        detect_types=sqlite3.PARSE_DECLTYPES,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS scrolls (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL,
    regions          TEXT NOT NULL,          -- JSON list
    fixed_points     TEXT NOT NULL,          -- JSON list
    initial_occupied TEXT NOT NULL,          -- JSON list
    occupied         TEXT NOT NULL,          -- JSON list，当前在位落点
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS slots (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    scroll_id      INTEGER NOT NULL REFERENCES scrolls(id) ON DELETE CASCADE,
    code           TEXT NOT NULL,
    presses        TEXT NOT NULL,            -- JSON list
    covers         TEXT NOT NULL,            -- JSON list
    start_position TEXT NOT NULL,
    UNIQUE(scroll_id, code)
);

CREATE TABLE IF NOT EXISTS moves (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    scroll_id  INTEGER NOT NULL REFERENCES scrolls(id) ON DELETE CASCADE,
    seq        INTEGER NOT NULL,
    from_slot  TEXT NOT NULL,
    to_slot    TEXT NOT NULL,
    note       TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(scroll_id, seq)
);

CREATE TABLE IF NOT EXISTS shots (
    scroll_id  INTEGER NOT NULL REFERENCES scrolls(id) ON DELETE CASCADE,
    region     TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('pending', 'cleared')),
    updated_at TEXT,
    PRIMARY KEY (scroll_id, region)
);
"""


def init_db(db_path: str | Path) -> None:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = get_conn(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------------------ 序列化
def _loads(row_value: str) -> list[str]:
    return json.loads(row_value)


def create_scroll(conn: sqlite3.Connection, payload: dict) -> int:
    """创建长卷，含落点与每区的初始 pending 记录。调用方需保证布局已通过
    Planner 校验（初始状态压住全部固定点）。"""
    with _write_lock:
        cur = conn.execute(
            "INSERT INTO scrolls(name, regions, fixed_points, initial_occupied,"
            " occupied, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                payload["name"],
                json.dumps(payload["regions"], ensure_ascii=False),
                json.dumps(payload["fixed_points"], ensure_ascii=False),
                json.dumps(payload["initial_occupied"], ensure_ascii=False),
                json.dumps(payload["initial_occupied"], ensure_ascii=False),
                _now(),
            ),
        )
        scroll_id = int(cur.lastrowid)
        conn.executemany(
            "INSERT INTO slots(scroll_id, code, presses, covers, start_position)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                (
                    scroll_id,
                    s["code"],
                    json.dumps(s["presses"], ensure_ascii=False),
                    json.dumps(s["covers"], ensure_ascii=False),
                    s["start_position"],
                )
                for s in payload["slots"]
            ],
        )
        conn.executemany(
            "INSERT INTO shots(scroll_id, region, status, updated_at)"
            " VALUES (?, ?, 'pending', NULL)",
            [(scroll_id, r) for r in payload["regions"]],
        )
        conn.commit()
        return scroll_id


def list_scrolls(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT id, name, created_at FROM scrolls ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def _fetch_scroll(conn: sqlite3.Connection, scroll_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM scrolls WHERE id = ?", (scroll_id,)
    ).fetchone()
    if row is None:
        return None
    data = dict(row)
    data["regions"] = _loads(data["regions"])
    data["fixed_points"] = _loads(data["fixed_points"])
    data["initial_occupied"] = _loads(data["initial_occupied"])
    data["occupied"] = _loads(data["occupied"])

    slot_rows = conn.execute(
        "SELECT code, presses, covers, start_position FROM slots"
        " WHERE scroll_id = ? ORDER BY id",
        (scroll_id,),
    ).fetchall()
    data["slots"] = [
        {
            "code": r["code"],
            "presses": _loads(r["presses"]),
            "covers": _loads(r["covers"]),
            "start_position": r["start_position"],
        }
        for r in slot_rows
    ]
    shot_rows = conn.execute(
        "SELECT region, status, updated_at FROM shots"
        " WHERE scroll_id = ? ORDER BY rowid",
        (scroll_id,),
    ).fetchall()
    data["shots"] = [dict(r) for r in shot_rows]
    return data


def get_scroll(conn: sqlite3.Connection, scroll_id: int) -> dict | None:
    return _fetch_scroll(conn, scroll_id)


def load_planner(conn: sqlite3.Connection, scroll_id: int) -> tuple[Planner, dict] | None:
    """根据库内布局构造 Planner，连同实况字典返回。"""
    data = _fetch_scroll(conn, scroll_id)
    if data is None:
        return None
    slots = [
        Slot(
            code=s["code"],
            presses=frozenset(s["presses"]),
            covers=frozenset(s["covers"]),
        )
        for s in data["slots"]
    ]
    planner = Planner(
        slots=slots,
        fixed_points=data["fixed_points"],
        regions=data["regions"],
        initial_occupied=data["initial_occupied"],
    )
    return planner, data


def current_masks(conn: sqlite3.Connection, scroll_id: int, planner: Planner) -> tuple[int, int]:
    """返回 (当前在位掩码, 已拍清区掩码)。"""
    row = conn.execute("SELECT occupied FROM scrolls WHERE id = ?", (scroll_id,)).fetchone()
    occupied = planner._codes_to_mask(json.loads(row["occupied"]))
    cleared = 0
    for r in conn.execute(
        "SELECT region FROM shots WHERE scroll_id = ? AND status = 'cleared'",
        (scroll_id,),
    ).fetchall():
        cleared |= 1 << planner.regions.index(r["region"])
    return occupied, cleared


def append_move(
    conn: sqlite3.Connection,
    scroll_id: int,
    from_slot: str,
    to_slot: str,
    new_occupied: list[str],
    note: str | None,
) -> dict:
    with _write_lock:
        next_seq = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS n FROM moves WHERE scroll_id = ?",
            (scroll_id,),
        ).fetchone()["n"]
        conn.execute(
            "INSERT INTO moves(scroll_id, seq, from_slot, to_slot, note, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (scroll_id, next_seq, from_slot, to_slot, note, _now()),
        )
        conn.execute(
            "UPDATE scrolls SET occupied = ? WHERE id = ?",
            (json.dumps(new_occupied, ensure_ascii=False), scroll_id),
        )
        conn.commit()
    row = conn.execute(
        "SELECT * FROM moves WHERE scroll_id = ? AND seq = ?",
        (scroll_id, next_seq),
    ).fetchone()
    return dict(row)


def set_shot_status(
    conn: sqlite3.Connection, scroll_id: int, region: str, status: str
) -> dict:
    with _write_lock:
        conn.execute(
            "UPDATE shots SET status = ?, updated_at = ?"
            " WHERE scroll_id = ? AND region = ?",
            (status, _now(), scroll_id, region),
        )
        conn.commit()
    row = conn.execute(
        "SELECT region, status, updated_at FROM shots"
        " WHERE scroll_id = ? AND region = ?",
        (scroll_id, region),
    ).fetchone()
    return dict(row)


def list_moves(conn: sqlite3.Connection, scroll_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM moves WHERE scroll_id = ? ORDER BY seq", (scroll_id,)
    ).fetchall()
    return [dict(r) for r in rows]
