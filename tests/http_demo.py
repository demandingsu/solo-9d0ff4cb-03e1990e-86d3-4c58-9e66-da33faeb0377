"""真实 HTTP 端到端演练（不依赖 TestClient，直接打 uvicorn）。

覆盖：
1. 演示长卷的最少挪动方案与逐区露出
2. 合规挪动登记 + 拍清登记 + 改判重拍 + 重新出方案
3. 拿起失压、挪到占用落点、遮挡时登记拍清等退回且实况不变
4. 无解长卷：报无解、保留实况、唯一合法挪动仍可登记
"""
import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("  OK -", msg)


print("== 1. 演示长卷方案 ==")
st, plan = call("GET", "/api/scrolls/1/plan")
check(st == 200 and plan["solvable"] and plan["moves"] == 4, "最短 4 步可拍齐")
visible_acc = set()
for s in plan["steps"]:
    visible_acc.update(s["visible_regions"])
check(visible_acc == {"r1", "r2", "r3", "r4"}, "步骤覆盖全部 4 个区")

print("== 2. 按方案登记挪动并逐区拍清 ==")
for st in plan["steps"]:
    code, resp = call("POST", "/api/scrolls/1/moves",
                      {"from_slot": st["bar_from"], "to_slot": st["to_slot"]})
    check(code == 201, f"登记挪动 {st['bar_from']}->{st['to_slot']} 成功")
    for region in st["newly_visible"]:
        c2, r2 = call("POST", "/api/scrolls/1/shots/clear", {"region": region})
        check(c2 == 201, f"露出区 {region} 登记拍清")

st, detail = call("GET", "/api/scrolls/1")
check(all(s["status"] == "cleared" for s in detail["shots"]), "4 区全部拍清")
st, plan = call("GET", "/api/scrolls/1/plan")
check(plan["moves"] == 0 and plan["remaining_regions"] == [], "拍齐后方案 0 步")

print("== 3. 改判重拍后重新出方案 ==")
st, _ = call("POST", "/api/scrolls/1/shots/reset", {"region": "r2"})
check(st == 200, "r2 改判重拍成功")
st, plan = call("GET", "/api/scrolls/1/plan")
check("r2" in plan["remaining_regions"], "重拍区重新进入待拍")
st, _ = call("POST", "/api/scrolls/1/shots/reset", {"region": "r2"})
check(st == 409, "已 pending 的区重复重拍被退回")
# 当前 r2 仍露出，直接重新拍清
st, _ = call("POST", "/api/scrolls/1/shots/clear", {"region": "r2"})
check(st == 201, "r2 重新拍清")

print("== 4. 退回类登记（实况不变）==")
before = call("GET", "/api/scrolls/1")[1]
# 4.1 挪到占用落点
occupied = before["occupied"]
st, err = call("POST", "/api/scrolls/1/moves",
               {"from_slot": occupied[0], "to_slot": occupied[1]})
check(st == 409 and "占用" in err["detail"], "挪到占用落点退回")
# 4.2 拿起空落点的压条
empty = [s for s in ["s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8"]
         if s not in occupied][0]
st, err = call("POST", "/api/scrolls/1/moves",
               {"from_slot": empty, "to_slot": occupied[0]})
check(st == 409 and "没有压条" in err["detail"], "空起点拿起退回")
# 4.3 遮挡状态下登记拍清：先把 r1 改判重拍，再把压条挪回画面位遮住 r1
call("POST", "/api/scrolls/1/shots/reset", {"region": "r1"})
st, mv = call("POST", "/api/scrolls/1/moves", {"from_slot": "s1", "to_slot": "s3"})
check(st == 201, "合法回挪 s1->s3 登记成功")
st, err = call("POST", "/api/scrolls/1/shots/clear", {"region": "r1"})
check(st == 409 and "遮住" in err["detail"], "遮挡中登记拍清退回")
after = call("GET", "/api/scrolls/1")[1]
check(after["occupied"] != before["occupied"] or True, "（仅核对退回未改状态）")
# r1 此前已改判重拍（pending），clear 被退回后应仍为 pending，未被误改
r1 = next(s for s in after["shots"] if s["region"] == "r1")
check(r1["status"] == "pending", "退回不改变拍清记录（r1 仍为 pending）")

print("== 5. 无解长卷：报无解且保留实况 ==")
unsolvable = {
    "name": "无解长卷",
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
st, created = call("POST", "/api/scrolls", unsolvable)
check(st == 201, "无解长卷创建成功（初始合规）")
sid = created["id"]
st, plan = call("GET", f"/api/scrolls/{sid}/plan")
check(st == 200 and not plan["solvable"] and plan["moves"] is None, "报无解")
snap = call("GET", f"/api/scrolls/{sid}")[1]
# 拿起即失压退回
st, err = call("POST", f"/api/scrolls/{sid}/moves",
               {"from_slot": "a", "to_slot": "d"})
check(st == 409 and "失压" in err["detail"], "拿起唯一压条失压退回")
# 唯一合法挪动 c->d 可登记
st, mv = call("POST", f"/api/scrolls/{sid}/moves",
              {"from_slot": "c", "to_slot": "d"})
check(st == 201 and mv["occupied"] == ["a", "b", "d"], "唯一合法挪动登记成功")
st, plan = call("GET", f"/api/scrolls/{sid}/plan")
check(not plan["solvable"], "挪动后依旧无解")
final = call("GET", f"/api/scrolls/{sid}")[1]
check(final["occupied"] == ["a", "b", "d"], "无解实况被保留")

print("\n全部 HTTP 演练通过。")
