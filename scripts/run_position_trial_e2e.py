#!/usr/bin/env python3
"""“正确项首位 vs 末位”配对对照试排版 —— 端到端核验。

复用 run_e2e 的真实 uvicorn 子进程 / 临时 SQLite / 自退出重启钩子，覆盖：
  配对校验(1~30、重复、同对同人) -> 首位/末位构造与交换首末关系 ->
  随机分组 -> 重领同号同序 -> 名单外 403 -> 首份有效答案 ->
  截止前结果锁定 -> 截止后两组计数与差值区间 min/max ->
  两次真实重启持久化 -> 换题后按旧版本查结果 -> 30 对边界与路径别名。

用法：
    python scripts/run_position_trial_e2e.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WORKSPACE / "scripts"))

import run_e2e as base  # noqa: E402

check = base.check
section = base.section
http = base.http
expect_err_code = base.expect_err_code
Server = base.Server
DB = base.DB

PASS = 0  # 直接复用 base 的计数/失败表


def iso_future(seconds: float) -> str:
    return base.iso_future(seconds)


def signatures_match(claim_body: dict[str, Any], order: list[int]) -> bool:
    """响应 options 文本顺序由 e2e 外部用 DB 中的 order 核对（这里只比字母数与文本序列）。"""
    return [o["letter"] for o in claim_body["options"]] == [
        chr(65 + i) for i in range(len(order))
    ]


def main() -> int:
    import tempfile

    tmpdir = Path(tempfile.mkdtemp(prefix="position_trial_e2e_"))
    db_path = tmpdir / "trial.db"
    log_path = tmpdir / "uvicorn.log"
    db = DB(db_path)
    print(f"临时数据库: {db_path}")

    srv = Server(db_path, log_path, "trial-gen1")
    srv.start()
    B = srv.base

    deadline_s = iso_future(22)
    t0 = time.time()
    trial_id: Any = None
    trial_no = ""
    version_id: int = -1

    try:
        # --------------------------------------------------------------- #
        section("0. /docs 与 OpenAPI 含新路径")
        # --------------------------------------------------------------- #
        st, docs = http("GET", B, "/docs")
        check("GET /docs 200", st == 200 and "swagger" in str(docs).lower(), st)
        st, spec = http("GET", B, "/openapi.json")
        needed = [
            "/api/teacher/position-trials",
            "/api/teacher/position-trials/{trial_ref}/results",
            "/api/position-trials/claims",
            "/api/teacher/pair-suggestions",
        ]
        check(
            "openapi 含试排版关键路径",
            st == 200 and all(p in spec["paths"] for p in needed),
            [p for p in needed if p not in spec.get("paths", {})],
        )

        # --------------------------------------------------------------- #
        section("1. 原分录入 + 原分相近配对建议")
        # --------------------------------------------------------------- #
        scores_body = {
            "questions": [{"question_no": 7, "title": "第7题", "full_score": 2.0}],
            "records": [
                {"student_id": f"pair{i}", "name": f"配对生{i}",
                 "scores": {"7": sc}}
                for i, sc in enumerate([2.0, 1.5, 1.0, 1.0, 0.5, 0.0], start=1)
            ],
        }
        st, res = http("PUT", B, "/api/teacher/original-scores", scores_body)
        check("录入 6 名学生题7原分", st == 200 and res["saved_score_cells"] == 6, res)
        st, sug = http("GET", B, "/api/teacher/pair-suggestions?slot=7&limit=3")
        gaps = [p["score_gap"] for p in sug["pairs"]]
        check(
            "配对建议返回 3 对且每对原分差 <=0.5",
            st == 200 and sug["returned_pair_count"] == 3 and all(g <= 0.5 for g in gaps),
            sug,
        )
        check(
            "pairs_compact 可直接用于提交",
            all(len(p) == 2 for p in sug["pairs_compact"]),
            sug.get("pairs_compact"),
        )

        # --------------------------------------------------------------- #
        section("2. 配对名单校验：1~30 对、每人只进一对")
        # --------------------------------------------------------------- #
        qbody = {
            "slot": 21, "stem": "q", "options": ["a", "b", "c", "d"],
            "correct_index": 3, "score": 2, "deadline": iso_future(3600),
        }
        st, e1 = http("POST", B, "/api/teacher/position-trials", {**qbody})
        check("缺少 pairs -> 4xx", st in (400, 422), (st, e1))

        pairs31 = [[f"x{i:02d}a", f"x{i:02d}b"] for i in range(31)]
        st, e2 = http("POST", B, "/api/teacher/position-trials",
                      {**qbody, "pairs": pairs31})
        expect_err_code(st, e2, 400, "TOO_MANY_PAIRS", "31 对被拒（上限30）")

        st, e3 = http("POST", B, "/api/teacher/position-trials", {
            **qbody, "slot": 22,
            "pairs": [["d1", "d2"], ["d3", "d1"]],
        })
        expect_err_code(st, e3, 400, "STUDENT_DUPLICATED_ACROSS_PAIRS",
                        "同一学生跨对重复被拒")

        st, e4 = http("POST", B, "/api/teacher/position-trials", {
            **qbody, "slot": 23, "pairs": [["same", "same"]],
        })
        expect_err_code(st, e4, 400, "SAME_STUDENT_IN_PAIR", "同对同学号被拒")

        st, e5 = http("POST", B, "/api/teacher/position-trials", {
            **qbody, "slot": 24, "pairs": [["only-one"]],
        })
        check("单元素对被拒 4xx", st in (400, 422), (st, e5))

        # 挂到已有版本：创建普通版本 + attach + 重复 attach 冲突
        st, ver12 = http("POST", B, "/api/teacher/makeup-versions", {
            "slot": 12, "stem": "attach me", "options": ["o1", "o2", "o3"],
            "correct_index": 0, "score": 1, "deadline": iso_future(3600),
        })
        check("slot12 普通版本已建", st == 201 and ver12["version"] == 1, (st, ver12))
        st, at = http("POST", B, f"/api/teacher/makeup-versions/{ver12['id']}/position-trial",
                      {"pairs": [["att-a", "att-b"]]})
        check("挂名单到已有版本 201", st == 201 and at["pair_count"] == 1, (st, at))
        st, at2 = http("POST", B, f"/api/teacher/makeup-versions/{ver12['id']}/position-trial",
                       {"pairs": [["att-c", "att-d"]]})
        expect_err_code(st, at2, 409, "TRIAL_ALREADY_EXISTS", "同一版本重复试排版 409")
        st, gv = http("GET", B, f"/api/teacher/makeup-versions/{ver12['id']}/position-trial")
        check("版本嵌套 GET 能取回试排版", st == 200 and gv["version_id"] == ver12["id"], st)

        # --------------------------------------------------------------- #
        section("3. 正式创建 3 对试排版，核对首位/末位构造")
        # --------------------------------------------------------------- #
        body = {
            "slot": 11,
            "title": "E2E 对照",
            "stem": "immutable?",
            "options": ["list", "dict", "set", "tuple"],
            "correct_index": 3,
            "score": 5.0,
            "deadline": deadline_s,
            "seed": "e2e-fixed-seed",
            "pairs": [["pA1", "pA2"], ["pB1", "pB2"], ["pC1", "pC2"]],
        }
        st, trial = http("POST", B, "/api/teacher/position-trials", body)
        check("创建 3 对试排版 201", st == 201 and trial["pair_count"] == 3
              and trial["roster_count"] == 6, (st, trial))
        trial_id = trial["id"]
        trial_no = trial["trial_no"]
        version_id = trial["version_id"]

        construction_ok = True
        detail = trial
        for p in detail["pairs"]:
            f, l = p["first_position"], p["last_position"]
            construction_ok &= p["first_last_swap_relation_ok"]
            construction_ok &= f["order"][0] == 3 and f["correct_letter"] == "A"
            construction_ok &= l["order"][-1] == 3 and l["correct_letter"] == "D"
            construction_ok &= f["order"][1:-1] == l["order"][1:-1]
            construction_ok &= f["order"][-1] == l["order"][0]
        check("每对：一份正确项在首位(A)，交换首末得末位(D)，中段一致", construction_ok)

        group_counts = (len(detail["groups"]["first"]), len(detail["groups"]["last"]))
        check("随机分组后两组各 3 人", group_counts == (3, 3), group_counts)

        # 落库核对
        row = db.one("SELECT COUNT(*) c FROM position_trial_members WHERE trial_id=?",
                     (trial_id,))
        check("position_trial_members 落库 6 行", row["c"] == 6, row["c"])

        # --------------------------------------------------------------- #
        section("4. 重领同号同序；名单外 403")
        # --------------------------------------------------------------- #
        claim_map: dict[str, dict[str, Any]] = {}
        stable_ok = True
        statuses_ok = True
        new_no_ok = True
        for m in detail["members"]:
            sid = m["student_id"]
            st1, c1 = http("POST", B, "/api/makeup/claims", {"student_id": sid, "slot": 11})
            st2, c2 = http("POST", B, "/api/makeup/claims", {"student_id": sid, "slot": 11})
            st3, c3 = http("POST", B, "/api/position-trials/claims",
                           {"student_id": sid, "trial_id": trial_no})
            statuses_ok &= st1 == 201 and st2 == 201 and st3 == 201
            texts = lambda c: [o["text"] for o in c["options"]]
            same_order = (
                texts(c1) == texts(c2) == texts(c3)
                == [o["text"] for o in m["issued_options"]]
                and c1.get("order_stable") is True
            )
            # 系统惯例：每次领取新发 CLM 领题号；但 first_claim_no 始终是第一次的号
            new_no_ok &= len({c1["claim_no"], c2["claim_no"], c3["claim_no"]}) == 3
            stable_first = (
                c1["first_claim_no"] == c1["claim_no"]
                and c2["first_claim_no"] == c1["claim_no"]
                and c3["first_claim_no"] == c1["claim_no"]
            )
            stable_ok &= same_order and stable_first
            claim_map[sid] = {"claim_no": c1["claim_no"], "order": m["order"],
                              "correct_letter": m["correct_letter"], "group": m["group_code"]}
        check("三次领取均 201，每次发新领题号，但 first_claim_no 恒定为首领题号",
              statuses_ok and new_no_ok)
        check("6 名学生重领顺序与发题落库顺序完全一致（通用/重领/专用三入口）", stable_ok)

        # 落库的 member.claim_no 保存第一次领取的稳定领题号
        first_no_rows = {
            r["student_id"]: r["claim_no"]
            for r in db.all("SELECT student_id, claim_no FROM position_trial_members WHERE trial_id=?",
                            (trial_id,))
        }
        check("member.claim_no 等于各学生第一次领取的 CLM 号",
              all(first_no_rows[sid] == info["claim_no"] for sid, info in claim_map.items()),
              first_no_rows)

        st, out1 = http("POST", B, "/api/makeup/claims",
                        {"student_id": "outsider", "slot": 11})
        expect_err_code(st, out1, 403, "NOT_IN_TRIAL_ROSTER",
                        "名单外学生走通用领题被 403")
        st, out2 = http("POST", B, "/api/position-trials/claims",
                        {"student_id": "outsider", "trial_id": trial_id})
        expect_err_code(st, out2, 403, "NOT_IN_TRIAL_ROSTER",
                        "名单外学生走专用领题被 403")
        st, out3 = http("GET", B, f"/api/position-trials/{trial_no}/paper?student_id=outsider")
        expect_err_code(st, out3, 403, "NOT_IN_TRIAL_ROSTER", "名单外查看试卷被 403")

        some_sid = detail["members"][0]["student_id"]
        st, paper = http("GET", B,
                         f"/api/students/{some_sid}/position-trial-paper?slot=11")
        check("学生快捷试卷接口返回同一固定顺序",
              st == 200 and paper["order_stable"] is True
              and [o["text"] for o in paper["options"]]
              == [o["text"] for o in detail["members"][0]["issued_options"]],
              (st, paper))
        check("学生试卷不泄露分组/正确位置",
              "group_code" not in paper and "correct_letter" not in paper, paper.keys())

        # --------------------------------------------------------------- #
        section("5. 首份有效答案：2 对 1 错 / 末位 1 对 2 缺")
        # --------------------------------------------------------------- #
        first_members = detail["groups"]["first"]
        last_members = detail["groups"]["last"]

        def submit(sid: str, letter: str):
            return http("POST", B, "/api/makeup/submissions",
                        {"claim_no": claim_map[sid]["claim_no"], "letter": letter})

        # 首位组：0 对、1 错（首份即错，再交对也不覆盖）、2 对
        f0, f1, f2 = first_members[0], first_members[1], first_members[2]
        st, s = submit(f0["student_id"], f0["correct_letter"])
        check("首位 f0 答对 201", st == 201 and s["answer"]["is_correct"] is True, (st, s))
        wrong_letter = next(L for L in "ABCD" if L != f1["correct_letter"])
        st, s = submit(f1["student_id"], wrong_letter)
        check("首位 f1 首份答错 201/is_correct=false",
              st == 201 and s["answer"]["is_correct"] is False, (st, s))
        st, dup = submit(f1["student_id"], f1["correct_letter"])
        expect_err_code(st, dup, 409, "ALREADY_SUBMITTED", "f1 再交正确答案被首份唯一拒绝")
        st, s = submit(f2["student_id"], f2["correct_letter"])
        check("首位 f2 答对", st == 201 and s["answer"]["is_correct"] is True, (st, s))

        # 末位组：l0 答对；l1 越界字母不占资格，随后保持缺答；l2 完全缺答
        l0, l1 = last_members[0], last_members[1]
        st, s = submit(l0["student_id"], l0["correct_letter"])
        check("末位 l0 答对（正确字母为 D）",
              st == 201 and s["answer"]["is_correct"] is True
              and l0["correct_letter"] == "D", (st, s, l0["correct_letter"]))
        st, bad = submit(l1["student_id"], "E")
        expect_err_code(st, bad, 400, "INVALID_LETTER", "末位 l1 越界字母 E 被拒")
        n_bad = db.one("SELECT COUNT(*) c FROM answers WHERE version_id=? AND student_id=?",
                       (version_id, l1["student_id"]))["c"]
        check("无效字母未写答案，l1 计为缺答", n_bad == 0, n_bad)

        # --------------------------------------------------------------- #
        section("6. 截止前结果锁定")
        # --------------------------------------------------------------- #
        st, locked = http("GET", B, f"/api/teacher/position-trials/{trial_id}/results")
        expect_err_code(st, locked, 409, "RESULTS_NOT_RELEASED", "截止前 strict results 409")
        check("409 体含 retry_after_seconds 与名单人数预览",
              isinstance(locked, dict)
              and locked["detail"].get("retry_after_seconds", 0) > 0
              and locked["detail"]["preview"]["groups"]["first"]["roster_count"] == 3,
              locked)
        st, rep = http("GET", B, f"/api/teacher/position-trials/{trial_no}/report")
        check("截止前 lenient report 200/released=false/interval=null",
              st == 200 and rep["released"] is False and rep["interval"] is None
              and rep["groups"]["first"]["answered_count"] is None, rep)
        st, ps = http("GET", B, f"/api/teacher/position-stats?trial_no={trial_no}")
        check("position-stats 默认严格 -> 409", st == 409, st)
        st, ps2 = http("GET", B, f"/api/teacher/position-stats?trial_id={trial_id}&lenient=true")
        check("position-stats?lenient=true -> 200 locked",
              st == 200 and ps2["released"] is False, st)
        st, cr = http("GET", B,
                      f"/api/teacher/position-trials/results?trial_no={trial_no}&lenient=true")
        check("集合级 /position-trials/results 未被 /{trial_ref} 吞掉，lenient 200",
              st == 200 and cr.get("released") is False, (st, cr))

        # --------------------------------------------------------------- #
        section("7. 第一次真实重启：顺序 / 领题号不变")
        # --------------------------------------------------------------- #
        orders_before = {
            r["student_id"]: r["order_json"]
            for r in db.all("SELECT student_id, order_json FROM position_trial_members WHERE trial_id=?",
                            (trial_id,))
        }
        claims_before = {
            r["student_id"]: r["claim_no"]
            for r in db.all("SELECT student_id, claim_no FROM position_trial_members WHERE trial_id=?",
                            (trial_id,))
        }
        srv.stop()
        srv.start()
        B = srv.base  # 重启会更换随机端口，必须刷新 base
        orders_after = {
            r["student_id"]: r["order_json"]
            for r in db.all("SELECT student_id, order_json FROM position_trial_members WHERE trial_id=?",
                            (trial_id,))
        }
        check("重启前后成员 order_json 完全一致", orders_after == orders_before)
        st, det = http("GET", B, f"/api/teacher/position-trials/{trial_no}")
        api_claims = {m["student_id"]: m["claim_no"] for m in det["members"]}
        check("重启后详情中稳定领题号不变", st == 200 and api_claims == claims_before,
              (api_claims, claims_before))
        sid0 = det["members"][0]["student_id"]
        st, c_again = http("POST", B, "/api/makeup/claims",
                           {"student_id": sid0, "slot": 11})
        det_opts = next(m["issued_options"] for m in det["members"]
                        if m["student_id"] == sid0)
        check("重启后重领为 201 新领题号，但 first_claim_no 不变、选项顺序不变",
              st == 201
              and c_again["claim_no"] != claims_before[sid0]
              and c_again["first_claim_no"] == claims_before[sid0]
              and json.dumps([o["text"] for o in c_again["options"]], ensure_ascii=False)
              == json.dumps([o["text"] for o in det_opts], ensure_ascii=False),
              (st, c_again.get("claim_no"), c_again.get("first_claim_no")))

        # --------------------------------------------------------------- #
        section("8. 等截止 -> 两组计数 + 差值区间 [-1/3, 1/3]")
        # --------------------------------------------------------------- #
        elapsed = time.time() - t0
        wait_s = max(0.0, 23.0 - elapsed)
        print(f"  ...等待试排版截止（sleep {wait_s:.1f}s）")
        time.sleep(wait_s)

        st, rep = http("GET", B, f"/api/teacher/position-trials/{trial_id}/results")
        check("截止后 results 200/released=true",
              st == 200 and rep["released"] is True, (st, rep if st != 200 else ""))
        summ = {(g["group"]): (g["roster_count"], g["answered_count"], g["correct_count"])
                for g in rep["group_summaries"]}
        check("首位组 (名单3/已答3/答对2)，末位组 (3/1/1)",
              summ == {"first": (3, 3, 2), "last": (3, 1, 1)}, summ)
        iv = rep["interval"]
        approx = lambda x, y: isinstance(x, (int, float)) and abs(x - y) < 1e-9
        check(
            "差值区间 min=-1/3, max=+1/3（名单人数为分母，完整精度）",
            approx(iv["min"], -1 / 3) and approx(iv["max"], 1 / 3)
            and iv["integer_bounds"]["min_numerator"] == -1
            and iv["integer_bounds"]["max_numerator"] == 1
            and iv["integer_bounds"]["denominator"] == 3,
            iv,
        )
        check("百分比端点 -33.33% ~ 33.33%",
              iv["min_percent"] == -33.33 and iv["max_percent"] == 33.33,
              (iv["min_percent"], iv["max_percent"]))

        # 独立暴力枚举所有缺答对/错组合，验证 min/max 确实是所有可能差值的极值
        f_n, f_c, f_a = 3, 2, 3
        l_n, l_c, l_a = 3, 1, 1
        possible = set()
        for add_f in range(f_n - f_a + 1):
            for add_l in range(l_n - l_a + 1):
                possible.add((f_c + add_f) / f_n - (l_c + add_l) / l_n)
        check("暴力枚举的极值与接口一致",
              abs(min(possible) - iv["min"]) < 1e-3
              and abs(max(possible) - iv["max"]) < 1e-3,
              (min(possible), max(possible), sorted(possible)))

        # 第二次重启后结果不变
        srv.stop()
        srv.start()
        B = srv.base
        st, rep2 = http("GET", B, f"/api/teacher/position-stats?version_id={version_id}")
        check("二次重启后按 version_id 取结果，计数/区间不变",
              st == 200
              and [(g["roster_count"], g["answered_count"], g["correct_count"])
                   for g in rep2["group_summaries"]] == [(3, 3, 2), (3, 1, 1)]
              and abs(rep2["interval"]["min"] + 1 / 3) < 1e-9
              and abs(rep2["interval"]["max"] - 1 / 3) < 1e-9,
              st)

        # --------------------------------------------------------------- #
        section("9. 换题后仍可按旧版查；旧提交被 VERSION_SUPERSEDED")
        # --------------------------------------------------------------- #
        st, v2 = http("POST", B, "/api/teacher/makeup-versions", {
            "slot": 11, "stem": "brand new question",
            "options": ["uu", "vv", "ww", "xx"], "correct_index": 1,
            "score": 8, "deadline": iso_future(3600),
        })
        check("slot11 换 v2 成功", st == 201 and v2["version"] == 2, (st, v2))

        st, old_rep = http("GET", B,
                           f"/api/teacher/position-trials/by-version/{version_id}/results")
        check("换题后按旧 version_id 仍查到同样区间",
              st == 200 and abs(old_rep["interval"]["min"] + 1 / 3) < 1e-9
              and old_rep["version_id"] == version_id, st)
        st, nested = http("GET", B,
                          f"/api/teacher/makeup-versions/{version_id}/position-results")
        check("版本嵌套 position-results 旧版可查", st == 200, st)
        st, lst = http("GET", B, f"/api/teacher/position-trials?version_id={version_id}")
        check("列表按 version_id 过滤命中 1 条",
              st == 200 and len(lst) == 1 and lst[0]["version_id"] == version_id, lst)

        missing_sid = l1["student_id"]
        st, sup = http("POST", B, "/api/makeup/submissions",
                       {"claim_no": claim_map[missing_sid]["claim_no"], "letter": "A"})
        expect_err_code(st, sup, 409, "VERSION_SUPERSEDED",
                        "换题后旧试排版领题号提交被退回（旧答/名单仍留档）")

        st, new_guy = http("POST", B, "/api/makeup/claims",
                           {"student_id": "new-guy", "slot": 11})
        check("新版无试排版：名单外学生可正常领普通随机卷",
              st == 201 and new_guy["version"] == 2 and "order_stable" not in new_guy,
              (st, new_guy))

        # --------------------------------------------------------------- #
        section("10. 30 对边界 + 路径别名冒烟")
        # --------------------------------------------------------------- #
        pairs30 = [[f"m{i:02d}a", f"m{i:02d}b"] for i in range(30)]
        st, t30 = http("POST", B, "/api/teacher/position-trials", {
            "slot": 30, "stem": "big", "options": ["a", "b", "c"],
            "correct_index": 0, "score": 1, "deadline": iso_future(3600),
            "pairs": pairs30,
        })
        check("30 对（60 人）边界创建成功",
              st == 201 and t30["pair_count"] == 30 and t30["roster_count"] == 60,
              (st, t30 if st != 201 else "ok"))

        st, alias_list = http("GET", B, "/api/teacher/ab-trials?slot=30")
        check("别名 /api/teacher/ab-trials 列表可用",
              st == 200 and len(alias_list) >= 1, st)
        st, alias_claim = http("POST", B, "/api/trials/claims",
                               {"student_id": "m00a", "slot": 30})
        check("别名 /api/trials/claims 可领固定卷",
              st in (200, 201) and alias_claim.get("order_stable") is True, (st, alias_claim))

        # 按 trial 编号 + 学号直接交答（不带 claim_no，应自动取/发固定领题）
        st, d30 = http("GET", B, f"/api/teacher/position-trials/{t30['trial_no']}")
        mv = d30["members"][1]
        st, direct = http("POST", B,
                          f"/api/position-trials/{t30['trial_no']}/submit",
                          {"student_id": mv["student_id"], "letter": mv["correct_letter"]})
        check("POST /position-trials/{{ref}}/submit 免 claim_no 直接判对 201",
              st == 201 and direct["answer"]["is_correct"] is True, (st, direct))
        st, direct_out = http("POST", B,
                              f"/api/position-trials/{t30['trial_no']}/submit",
                              {"student_id": "not-in-pairs", "letter": "A"})
        expect_err_code(st, direct_out, 403, "NOT_IN_TRIAL_ROSTER",
                        "by-ref 交答同样拦截名单外学生")
        st, exp_alias = http("GET", B, "/api/teacher/position-experiments")
        check("别名 position-experiments 列表 200", st == 200 and isinstance(exp_alias, list), st)

        # 不传 pairs、auto_pair=true：按题7原分自动配成 3 对
        st, auto = http("POST", B, "/api/teacher/position-trials", {
            "slot": 7, "stem": "auto paired", "options": ["a", "b", "c", "d"],
            "correct_index": 2, "score": 2, "deadline": iso_future(3600),
            "auto_pair": True, "score_basis_slot": 7,
        })
        check("auto_pair 按原分相近自动生成 3 对",
              st == 201 and auto["pair_count"] == 3 and auto["roster_count"] == 6,
              (st, auto if st != 201 else auto.get("pair_count")))

    finally:
        section("清理")
        srv.stop()

    print("\n" + "=" * 64)
    if base.FAILURES:
        print(f"对照试排版 E2E 结果：{base.PASS_COUNT} PASS, {len(base.FAILURES)} FAIL")
        for name, detail in base.FAILURES:
            print(f"  - {name}\n      {detail}")
        print("=" * 64)
        return 1
    print(f"对照试排版 E2E 结果：全部 {base.PASS_COUNT} 项检查通过 ✅")
    print(f"（临时库与日志保留在 {tmpdir}）")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    sys.exit(main())
