"""pytest 公共夹具：每个测试会话使用独立临时 SQLite。"""
import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="scroll-test-")
os.environ["SCROLL_DB"] = os.path.join(_tmp, "test.db")
os.environ["SEED_DEMO"] = "0"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture()
def client():
    # 进入上下文会触发 lifespan：建表（演示播种已通过环境变量关闭）
    with TestClient(app) as c:
        yield c


# 可解场景：6 落点 / 3 压条 / 2 固定点 / 3 待拍区
# r1 被 a、b 两个落点遮挡（都空才露出），r2 被 b、d 遮挡，r3 无遮挡。
SOLVABLE_SCROLL = {
    "name": "测试长卷-可解",
    "regions": ["r1", "r2", "r3"],
    "fixed_points": ["p1", "p2"],
    "slots": [
        {"code": "a", "presses": ["p1"], "covers": ["r1", "r2"], "start_position": "0cm"},
        {"code": "b", "presses": ["p1", "p2"], "covers": ["r1", "r2"], "start_position": "30cm"},
        {"code": "c", "presses": ["p2"], "covers": [], "start_position": "60cm"},
        {"code": "d", "presses": ["p1"], "covers": ["r2"], "start_position": "90cm"},
        {"code": "e", "presses": ["p2"], "covers": [], "start_position": "120cm"},
        {"code": "f", "presses": ["p1"], "covers": [], "start_position": "150cm"},
    ],
    "initial_occupied": ["a", "b", "c"],
}

# 无解场景：4 落点 / 3 压条。a、b 分别是 p1、p2 的唯一压条（拿起即失压），
# 只有不压固定点的 c 可挪到唯一空位 d；r1 永远被 a/b 遮挡，拍不齐。
UNSOLVABLE_SCROLL = {
    "name": "测试长卷-无解",
    "regions": ["r1", "r2"],
    "fixed_points": ["p1", "p2"],
    "slots": [
        {"code": "a", "presses": ["p1"], "covers": ["r1"], "start_position": "0cm"},
        {"code": "b", "presses": ["p2"], "covers": ["r1"], "start_position": "30cm"},
        {"code": "c", "presses": [], "covers": [], "start_position": "60cm"},
        {"code": "d", "presses": [], "covers": ["r2"], "start_position": "90cm"},
    ],
    "initial_occupied": ["a", "b", "c"],
}
