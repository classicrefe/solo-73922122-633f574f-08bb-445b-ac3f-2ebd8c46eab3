"""首次启动时的可选演示数据（MAKEUP_SEED_DEMO=1）。"""
from __future__ import annotations

import sqlite3
from datetime import timedelta

from .db import iso, utcnow


def seed_demo_if_empty(conn: sqlite3.Connection) -> bool:
    count = conn.execute("SELECT COUNT(*) AS c FROM students").fetchone()["c"]
    if count:
        return False

    now = utcnow()
    now_s = iso(now)

    students = [
        ("S001", "张三"),
        ("S002", "李四"),
        ("S003", "王五"),
        ("S004", "赵六"),
    ]
    for sid, name in students:
        conn.execute(
            "INSERT INTO students(student_id, name, created_at) VALUES (?,?,?)",
            (sid, name, now_s),
        )

    # 5 道随堂测，每题原满分 2 分；第 3 题是发现有误的单选题
    titles = {
        1: "第 1 题",
        2: "第 2 题",
        3: "第 3 题（原题有误，安排补答）",
        4: "第 4 题",
        5: "第 5 题",
    }
    for qno in range(1, 6):
        conn.execute(
            "INSERT INTO quiz_questions(question_no, title, full_score, updated_at)"
            " VALUES (?,?,?,?)",
            (qno, titles[qno], 2.0, now_s),
        )

    original = {
        "S001": [2, 2, 1, 2, 2],
        "S002": [2, 1, 0, 2, 1],
        "S003": [1, 2, 2, 2, 0],
        "S004": [2, 2, 1, 1, 2],
    }
    for sid, scores in original.items():
        for qno, score in enumerate(scores, start=1):
            conn.execute(
                "INSERT INTO original_scores(student_id, question_no, score, updated_at)"
                " VALUES (?,?,?,?)",
                (sid, qno, float(score), now_s),
            )

    # 补题第 1 版，截止时间为启动后 3 小时，方便在 /docs 直接演示
    options = [
        {"id": 0, "text": "list"},
        {"id": 1, "text": "dict"},
        {"id": 2, "text": "set"},
        {"id": 3, "text": "tuple"},
    ]
    import json

    conn.execute(
        """
        INSERT INTO makeup_versions(
            slot, version, stem, options_json, correct_option_id,
            score, deadline, created_at)
        VALUES (3, 1, ?, ?, 3, 5.0, ?, ?)
        """,
        (
            "下列哪个是 Python 中的不可变类型？（补题 v1）",
            json.dumps(options, ensure_ascii=False),
            iso(now + timedelta(hours=3)),
            now_s,
        ),
    )

    # ------------------------------------------------------------------ #
    # 首位 / 末位对照试排版演示数据
    #
    # 复用 S001~S004（不新增全局学生，保证经典 slot=3 演示的人数/统计不变），
    # 放在独立题位 8/9，避免试排版的固定顺序与名单闸门影响 slot=3 的随机打乱演示。
    # ------------------------------------------------------------------ #
    from . import trials

    trial_options = ["list", "dict", "set", "tuple"]

    # 进行中的试排版：截止 +2 小时，尚无作答，方便在 /docs 演示“重领顺序不变 + 缺答”。
    # 配对参考他们 slot=3 的原有得分（1/1、2/1，分差都很小，算“原分相近”）。
    trials.create_trial(
        conn,
        {
            "trial_no": "PT-DEMO-LIVE",
            "title": "演示：首位 vs 末位（进行中，可重领/制造缺答）",
            "slot": 8,
            "stem": "下列哪个是 Python 中的不可变类型？（首位/末位对照）",
            "options": trial_options,
            "correct_index": 3,
            "score": 5.0,
            "deadline": now + timedelta(hours=2),
            "pairs": [["S001", "S002"], ["S003", "S004"]],
            "seed": "demo-live-fixed-seed",
            "score_basis_slot": 3,
        },
    )

    # 已截止的试排版（同一批学生在题位 9 的新一轮，跨题版允许再次配对）：
    # 种入已知作答，启动后立即可查差值区间
    done = trials.create_trial(
        conn,
        {
            "trial_no": "PT-DEMO-DONE",
            "title": "演示：首位 vs 末位（已截止，结果已公布）",
            "slot": 9,
            "stem": "下列哪个是 Python 中的不可变类型？（已截止演示）",
            "options": trial_options,
            "correct_index": 3,
            "score": 5.0,
            "deadline": now - timedelta(hours=1),
            "pairs": [["S001", "S002"], ["S003", "S004"]],
            "seed": "demo-done-fixed-seed",
            "score_basis_slot": 3,
        },
    )

    # 构造统计局面：
    #   首位组 2 人全答，1 对 1 错 -> roster2 / answered2 / correct1
    #   末位组 1 人答对、1 人缺答   -> roster2 / answered1 / correct1
    # 差值区间 = [(1-1-1)/2, (1+0-1)/2] = [-0.5, 0]
    done_row = trials.get_trial_row(conn, done["trial_no"])
    version_id = done_row["version_id"]
    version_row = conn.execute(
        "SELECT version FROM makeup_versions WHERE id=?", (version_id,)
    ).fetchone()
    members = conn.execute(
        "SELECT * FROM position_trial_members WHERE trial_id=? ORDER BY group_code, id",
        (done_row["id"],),
    ).fetchall()

    def _seed_answer(member: sqlite3.Row, *, correct: bool) -> None:
        order = json.loads(member["order_json"])
        correct_pos = order.index(3)
        if correct:
            pos = correct_pos
        else:
            pos = next(i for i in range(len(order)) if i != correct_pos)
        claim_no = "CLM-SEED-" + member["student_id"]
        submitted_s = iso(now - timedelta(minutes=30))
        conn.execute(
            """
            INSERT INTO claims(claim_no, slot, version_id, student_id, order_json, issued_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                claim_no,
                9,
                version_id,
                member["student_id"],
                member["order_json"],
                submitted_s,
            ),
        )
        conn.execute(
            "UPDATE position_trial_members SET claim_no=? WHERE id=?",
            (claim_no, member["id"]),
        )
        option_id = order[pos]
        conn.execute(
            """
            INSERT INTO answers(
                version_id, slot, version, student_id, claim_no,
                selected_letter, selected_option_id, is_correct, score, submitted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version_id,
                9,
                version_row["version"],
                member["student_id"],
                claim_no,
                chr(ord("A") + pos),
                option_id,
                1 if correct else 0,
                5.0 if correct else 0.0,
                submitted_s,
            ),
        )

    first_members = [m for m in members if m["group_code"] == "first"]
    last_members = [m for m in members if m["group_code"] == "last"]
    if len(first_members) == 2 and len(last_members) == 2:
        _seed_answer(first_members[0], correct=True)
        _seed_answer(first_members[1], correct=False)
        _seed_answer(last_members[0], correct=True)
        # last_members[1] 故意缺答，用于演示缺答带来的区间

    conn.commit()
    return True
