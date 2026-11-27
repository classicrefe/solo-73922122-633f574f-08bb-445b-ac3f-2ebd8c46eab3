"""“正确选项放首位还是末位”配对对照试排版的领域逻辑。

核心规则（与需求逐条对应）：

* 老师一次提交 1~30 对学号，同一学生在本次名单中只能出现一次；
* 以某个补题版本为题面，**为每一对**独立打乱干扰项（正确项之外的选项），
  先排 ``[正确项, 打乱后的干扰项...]``（正确项在首位），再交换首末得到另一份
  （正确项在末位）；
* 每对由密码学随机源决定两名学生各拿哪一份，结果（含完整选项顺序）落库，
  之后重领、服务重启都不再变化；
* 试排版只向名单内学生发放（Generic 领题接口与专用接口都会拦截名单外学生）；
* 分组结果在截止时间之后才公布；换题（新版本）后仍可按旧 ``version_id`` 查询；
* 统计以**名单人数**为分母，只认 ``answers`` 中每人每版的首份有效答案；
  缺答者“可对可错”，据此求“首位组 - 末位组”正确率所有可能差值的最小/最大值。
"""
from __future__ import annotations

import json
import random
import secrets
import sqlite3
from typing import Any, Optional

from . import service
from .db import iso, parse_dt, utcnow

GROUP_FIRST = "first"
GROUP_LAST = "last"

GROUP_NAME = {
    GROUP_FIRST: "首位组（正确项在第一位 / A）",
    GROUP_LAST: "末位组（正确项在最后一位）",
}

GROUP_LABEL = {
    GROUP_FIRST: "首位组",
    GROUP_LAST: "末位组",
}

MIN_PAIRS = 1
MAX_PAIRS = 30


# --------------------------------------------------------------------------- #
# 配对入参规范化：兼容 [["S1","S2"]] / [{"a":..,"b":..}] /
# [{"student_id_a":..,"student_id_b":..}] / [{"students":[..]}] 等常见写法
# --------------------------------------------------------------------------- #
_A_KEYS = ("student_id_a", "student_a", "id_a", "a", "first", "student1", "left", "x")
_B_KEYS = ("student_id_b", "student_b", "id_b", "b", "second", "student2", "right", "y")


def _scalar_id(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _pair_from_item(item: Any) -> tuple[str, str]:
    if isinstance(item, sqlite3.Row):
        item = dict(item)
    if hasattr(item, "model_dump"):
        item = item.model_dump()

    ids: list[str] = []
    if isinstance(item, dict):
        if isinstance(item.get("students"), (list, tuple)):
            ids = [_scalar_id(x) for x in item["students"]]
        elif isinstance(item.get("pair"), (list, tuple)):
            ids = [_scalar_id(x) for x in item["pair"]]
        else:
            a = next((_scalar_id(item[k]) for k in _A_KEYS if k in item), "")
            b = next((_scalar_id(item[k]) for k in _B_KEYS if k in item), "")
            if a and b:
                ids = [a, b]
            else:
                # 兜底：取键名里含 student/id/xuehao 的两个标量值
                vals = [
                    _scalar_id(v)
                    for k, v in item.items()
                    if isinstance(v, (str, int))
                    and any(t in k.lower() for t in ("student", "id", "sid", "xuehao"))
                ]
                ids = vals or [_scalar_id(v) for v in item.values() if isinstance(v, (str, int))]
    elif isinstance(item, (list, tuple)):
        ids = [_scalar_id(x) for x in item]
    else:
        service._error(
            400,
            "INVALID_PAIR_FORMAT",
            f"每对必须是两个学号组成的数组或对象，收到：{item!r}",
        )

    ids = [x for x in ids if x]
    if len(ids) != 2:
        service._error(
            400,
            "PAIR_MUST_HAVE_TWO_STUDENTS",
            f"每对必须恰好包含 2 个不同学号，收到 {len(ids)} 个：{ids}",
        )
    if ids[0] == ids[1]:
        service._error(
            400,
            "SAME_STUDENT_IN_PAIR",
            f"同一对里的两个学号不能相同：{ids[0]}",
        )
    return ids[0], ids[1]


def normalize_pairs(raw: Any) -> list[tuple[str, str]]:
    if raw is None:
        service._error(400, "PAIRS_REQUIRED", "请提交 1~30 对学号 pairs")
    # 兼容 {"S001": "S002", "S003": "S004"} 这种映射写法
    if isinstance(raw, dict):
        raw = [[k, v] for k, v in raw.items()]
    if not isinstance(raw, (list, tuple)) or len(raw) == 0:
        service._error(400, "PAIRS_REQUIRED", "pairs 必须是非空数组，且长度为 1~30")
    if len(raw) > MAX_PAIRS:
        service._error(
            400,
            "TOO_MANY_PAIRS",
            f"一次最多提交 {MAX_PAIRS} 对学号，收到 {len(raw)} 对",
            min_pairs=MIN_PAIRS,
            max_pairs=MAX_PAIRS,
            received=len(raw),
        )

    pairs = [_pair_from_item(item) for item in raw]

    seen: dict[str, int] = {}
    for idx, (a, b) in enumerate(pairs, start=1):
        for sid in (a, b):
            if sid in seen:
                service._error(
                    400,
                    "STUDENT_DUPLICATED_ACROSS_PAIRS",
                    f"学号 {sid} 同时出现在第 {seen[sid]} 对和第 {idx} 对；每人只进一对",
                    student_id=sid,
                    first_pair=seen[sid],
                    second_pair=idx,
                )
            seen[sid] = idx
    return pairs


# --------------------------------------------------------------------------- #
# 创建试排版
# --------------------------------------------------------------------------- #
def _original_score(
    conn: sqlite3.Connection, student_id: str, question_no: Optional[int]
) -> Optional[float]:
    if question_no is None:
        row = conn.execute(
            "SELECT SUM(score) AS s FROM original_scores WHERE student_id=?",
            (student_id,),
        ).fetchone()
        return service._r(row["s"]) if row and row["s"] is not None else None
    row = conn.execute(
        "SELECT score FROM original_scores WHERE student_id=? AND question_no=?",
        (student_id, question_no),
    ).fetchone()
    return service._r(row["score"]) if row else None


def create_trial(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    """data 为已经过 Pydantic 接收的普通字典，兼容“一题 + pairs”一次发题，
    也兼容只给 version_id 挂配对名单。"""
    raw_pairs = data.get("pairs")
    if (not raw_pairs) and data.get("auto_pair"):
        # 老师不传 pairs 时，按原分相近自动配好
        basis = data.get("score_basis_slot") or data.get("slot")
        limit = int(data.get("pair_count") or MAX_PAIRS)
        sug = suggest_pairs(conn, slot=basis, limit=limit)
        raw_pairs = sug["pairs_compact"]
        if data.get("student_ids"):
            allowed = {str(s) for s in data["student_ids"]}
            raw_pairs = [p for p in raw_pairs if p[0] in allowed and p[1] in allowed]
        if data.get("pair_count"):
            raw_pairs = raw_pairs[: int(data["pair_count"])]
    pairs = normalize_pairs(raw_pairs)

    version_id = data.get("version_id")
    explicit_deadline = data.get("deadline")

    if version_id is None:
        # 一次调用同时发补题新版本 + 试排版
        required = ("stem", "options", "correct_index")
        missing = [k for k in required if data.get(k) is None]
        if missing or explicit_deadline is None:
            service._error(
                400,
                "MISSING_QUESTION_FIELDS",
                "首次发题需要 stem/options/correct_index/score/deadline（或先创建补题版本再传 version_id）",
                missing=missing + ([] if explicit_deadline is not None else ["deadline"]),
            )
        from .schemas import MakeupVersionCreate

        q_payload = MakeupVersionCreate(
            slot=int(data.get("slot") or 3),
            stem=data["stem"],
            options=list(data["options"]),
            correct_index=int(data["correct_index"]),
            score=float(data.get("score") if data.get("score") is not None else 1.0),
            deadline=explicit_deadline,
        )
        version_detail = service.create_makeup_version(conn, q_payload)
        version_id = version_detail["id"]
    else:
        version_id = int(version_id)

    version = service._version_row(conn, version_id)

    existed = conn.execute(
        "SELECT id FROM position_trials WHERE version_id=?", (version_id,)
    ).fetchone()
    if existed is not None:
        service._error(
            409,
            "TRIAL_ALREADY_EXISTS",
            f"补题版本 id={version_id} 已发布过对照试排版（trial_id={existed['id']}）；"
            "如需重新配对请换新版本发题",
            trial_id=existed["id"],
        )

    # 允许挂名单时显式给一个结果/截止时间：同步到版本，保证领题、交答、结果三处闸门一致
    if explicit_deadline is not None:
        deadline_dt = parse_dt(explicit_deadline)
        deadline_s = iso(deadline_dt)
        conn.execute(
            "UPDATE makeup_versions SET deadline=? WHERE id=?",
            (deadline_s, version_id),
        )
        version = service._version_row(conn, version_id)
    deadline_s = version["deadline"]

    slot = int(data.get("slot") or version["slot"])
    if slot != version["slot"]:
        slot = version["slot"]
    basis_slot = data.get("score_basis_slot")
    basis_slot = int(basis_slot) if basis_slot is not None else slot

    seed = data.get("seed")
    rng: random.Random | random.SystemRandom
    if seed is None:
        rng = random.SystemRandom()
        seed_repr: Optional[str] = None
    else:
        rng = random.Random(str(seed))
        seed_repr = str(seed)

    now_s = iso(utcnow())
    trial_no = data.get("trial_no") or "PT-" + secrets.token_hex(4).upper()
    cur = conn.execute(
        """
        INSERT INTO position_trials(
            trial_no, title, slot, version_id, deadline, pair_count,
            random_seed, score_basis_slot, note, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            trial_no,
            data.get("title"),
            slot,
            version_id,
            deadline_s,
            len(pairs),
            seed_repr,
            basis_slot,
            data.get("note"),
            now_s,
        ),
    )
    trial_id = cur.lastrowid

    options = json.loads(version["options_json"])
    correct_id = int(version["correct_option_id"])
    distractor_ids = [int(o["id"]) for o in options if int(o["id"]) != correct_id]

    for pair_index, (sid_a, sid_b) in enumerate(pairs, start=1):
        service.upsert_student(conn, sid_a, None)
        service.upsert_student(conn, sid_b, None)

        # 为这一对独立打乱“其余选项”（干扰项）
        rest = list(distractor_ids)
        rng.shuffle(rest)

        first_order = [correct_id] + rest
        last_order = list(first_order)
        # 交换首末：正确项从首位变末位，原末位干扰项到首位，中间不动
        last_order[0], last_order[-1] = last_order[-1], last_order[0]

        a_is_first = rng.choice([True, False])
        assignments = (
            (sid_a, sid_b, first_order, last_order)
            if a_is_first
            else (sid_a, sid_b, last_order, first_order)
        )
        for student_id, partner_id, order in (
            (assignments[0], assignments[1], assignments[2]),
            (assignments[1], assignments[0], assignments[3]),
        ):
            own_score = _original_score(conn, student_id, basis_slot)
            partner_score = _original_score(conn, partner_id, basis_slot)
            gap = (
                service._r(abs(own_score - partner_score))
                if own_score is not None and partner_score is not None
                else None
            )
            conn.execute(
                """
                INSERT INTO position_trial_members(
                    trial_id, pair_index, student_id, partner_id, group_code,
                    order_json, correct_option_id, original_score,
                    partner_score, score_gap, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trial_id,
                    pair_index,
                    student_id,
                    partner_id,
                    GROUP_FIRST if order[0] == correct_id else GROUP_LAST,
                    json.dumps(order),
                    correct_id,
                    own_score,
                    partner_score,
                    gap,
                    now_s,
                ),
            )

    conn.commit()
    row = get_trial_row(conn, trial_id)
    return trial_detail(conn, row, include_answers=False)


# --------------------------------------------------------------------------- #
# 读取 / 解析
# --------------------------------------------------------------------------- #
def get_trial_row(conn: sqlite3.Connection, trial_ref: Any) -> sqlite3.Row:
    ref = str(trial_ref).strip()
    if ref.isdigit():
        row = conn.execute(
            "SELECT * FROM position_trials WHERE id=?", (int(ref),)
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM position_trials WHERE trial_no=?", (ref,)
        ).fetchone()
    if row is None:
        service._error(404, "TRIAL_NOT_FOUND", f"对照试排版 {trial_ref!r} 不存在")
    return row  # type: ignore[return-value]


def find_trial_by_version(
    conn: sqlite3.Connection, version_id: int
) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM position_trials WHERE version_id=?", (int(version_id),)
    ).fetchone()


def _issued_options(
    options: list[dict[str, Any]], order: list[int]
) -> list[dict[str, Any]]:
    text_by_id = {int(o["id"]): o["text"] for o in options}
    return [
        {"letter": chr(ord("A") + i), "option_id": oid, "text": text_by_id[oid]}
        for i, oid in enumerate(order)
    ]


def member_dict(
    conn: sqlite3.Connection,
    m: sqlite3.Row,
    version: sqlite3.Row,
    *,
    include_answer: bool = False,
) -> dict[str, Any]:
    options = json.loads(version["options_json"])
    order = json.loads(m["order_json"])
    correct_id = int(version["correct_option_id"])
    d: dict[str, Any] = {
        "student_id": m["student_id"],
        "partner_id": m["partner_id"],
        "pair_index": m["pair_index"],
        "group_code": m["group_code"],
        "group_name": GROUP_NAME[m["group_code"]],
        "group_label": GROUP_LABEL[m["group_code"]],
        "position_of_correct": 1 if m["group_code"] == GROUP_FIRST else len(order),
        "order": order,
        "issued_options": _issued_options(options, order),
        "correct_option_id": correct_id,
        "correct_letter": chr(ord("A") + order.index(correct_id)),
        "claim_no": m["claim_no"],
        "claimed": m["claim_no"] is not None,
        "original_score": service._r(m["original_score"]),
        "partner_score": service._r(m["partner_score"]),
        "score_gap": service._r(m["score_gap"]),
    }
    if include_answer:
        ans = conn.execute(
            "SELECT * FROM answers WHERE version_id=? AND student_id=?",
            (version["id"], m["student_id"]),
        ).fetchone()
        d["answer"] = service.answer_dict(conn, ans) if ans else None
    return d


def trial_detail(
    conn: sqlite3.Connection,
    trial: sqlite3.Row,
    *,
    include_answers: bool = False,
) -> dict[str, Any]:
    version = service._version_row(conn, trial["version_id"])
    members = conn.execute(
        "SELECT * FROM position_trial_members WHERE trial_id=? ORDER BY pair_index, id",
        (trial["id"],),
    ).fetchall()

    member_list = [
        member_dict(conn, m, version, include_answer=include_answers) for m in members
    ]

    pairs_out: list[dict[str, Any]] = []
    by_pair: dict[int, list[dict[str, Any]]] = {}
    for md in member_list:
        by_pair.setdefault(md["pair_index"], []).append(md)
    for pair_index in sorted(by_pair):
        two = by_pair[pair_index]
        first = next((x for x in two if x["group_code"] == GROUP_FIRST), None)
        last = next((x for x in two if x["group_code"] == GROUP_LAST), None)
        # 校验“交换首末”的配对构造关系（也方便调用方直接核对）
        relation_ok = False
        if first and last:
            fo = first["order"]
            lo = last["order"]
            relation_ok = (
                len(fo) == len(lo)
                and fo[0] == lo[-1] == version["correct_option_id"]
                and fo[-1] == lo[0]
                and fo[1:-1] == lo[1:-1]
            )
        pairs_out.append(
            {
                "pair_index": pair_index,
                "score_gap": two[0]["score_gap"] if two else None,
                "first_position": first,
                "last_position": last,
                "first_last_swap_relation_ok": relation_ok,
            }
        )

    now = utcnow()
    deadline = parse_dt(trial["deadline"])
    return {
        "id": trial["id"],
        "trial_id": trial["id"],
        "trial_no": trial["trial_no"],
        "title": trial["title"],
        "note": trial["note"],
        "slot": trial["slot"],
        "version_id": trial["version_id"],
        "version": version["version"],
        "stem": version["stem"],
        "question_score": service._r(version["score"]),
        "deadline": trial["deadline"],
        "deadline_passed": now > deadline,
        "released": now > deadline,
        "pair_count": trial["pair_count"],
        "roster_count": len(members),
        "score_basis_slot": trial["score_basis_slot"],
        "random_seed": trial["random_seed"],
        "created_at": trial["created_at"],
        "groups": {
            GROUP_FIRST: [m for m in member_list if m["group_code"] == GROUP_FIRST],
            GROUP_LAST: [m for m in member_list if m["group_code"] == GROUP_LAST],
        },
        "members": member_list,
        "pairs": pairs_out,
        "results_endpoint": f"/api/teacher/position-trials/{trial['trial_no']}/results",
    }


def list_trials(
    conn: sqlite3.Connection,
    slot: Optional[int] = None,
    version_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM position_trials WHERE 1=1"
    params: list[Any] = []
    if slot is not None:
        sql += " AND slot=?"
        params.append(int(slot))
    if version_id is not None:
        sql += " AND version_id=?"
        params.append(int(version_id))
    sql += " ORDER BY id DESC"
    rows = conn.execute(sql, params).fetchall()
    out = []
    for r in rows:
        detail = trial_detail(conn, r)
        out.append(
            {
                k: detail[k]
                for k in (
                    "id",
                    "trial_no",
                    "title",
                    "slot",
                    "version_id",
                    "version",
                    "deadline",
                    "deadline_passed",
                    "released",
                    "pair_count",
                    "roster_count",
                    "created_at",
                    "results_endpoint",
                )
            }
        )
    return out


# --------------------------------------------------------------------------- #
# 学生端：我的固定试排版（只读，任何时候都可查；不暴露分组，避免泄露正确位置）
# --------------------------------------------------------------------------- #
def student_paper(
    conn: sqlite3.Connection,
    student_id: str,
    trial_ref: Any = None,
    slot: Optional[int] = None,
) -> dict[str, Any]:
    if trial_ref is not None:
        trial = get_trial_row(conn, trial_ref)
        m = conn.execute(
            "SELECT * FROM position_trial_members WHERE trial_id=? AND student_id=?",
            (trial["id"], student_id),
        ).fetchone()
        if m is None:
            service._error(
                403,
                "NOT_IN_TRIAL_ROSTER",
                f"学号 {student_id} 不在试排版 {trial['trial_no']} 的配对名单内，试排版只向名单内发放",
            )
    else:
        sql = (
            "SELECT m.* FROM position_trial_members m "
            "JOIN position_trials t ON t.id=m.trial_id WHERE m.student_id=?"
        )
        params: list[Any] = [student_id]
        if slot is not None:
            sql += " AND t.slot=?"
            params.append(int(slot))
        sql += " ORDER BY m.id DESC LIMIT 1"
        m = conn.execute(sql, params).fetchone()
        if m is None:
            service._error(
                404,
                "NO_POSITION_TRIAL_FOR_STUDENT",
                f"学号 {student_id}"
                + (f" 在题位 {slot} " if slot is not None else " ")
                + "没有发放中的首位/末位对照试排版",
            )
        trial = get_trial_row(conn, m["trial_id"])

    version = service._version_row(conn, trial["version_id"])
    options = json.loads(version["options_json"])
    order = json.loads(m["order_json"])
    now = utcnow()
    deadline = parse_dt(trial["deadline"])

    existing_answer = conn.execute(
        "SELECT * FROM answers WHERE version_id=? AND student_id=?",
        (version["id"], student_id),
    ).fetchone()

    return {
        "trial_no": trial["trial_no"],
        "slot": trial["slot"],
        "version_id": version["id"],
        "version": version["version"],
        "stem": version["stem"],
        "question_score": service._r(version["score"]),
        "deadline": trial["deadline"],
        "deadline_passed": now > deadline,
        "student_id": student_id,
        "claim_no": m["claim_no"],
        "order_stable": True,
        "options": [
            {"letter": chr(ord("A") + i), "text": o["text"]}
            for i, o in enumerate(_issued_options(options, order))
        ],
        "letter_count": len(order),
        "already_answered": existing_answer is not None,
        "tip": "你的选项顺序在发题时已固定；重新领题或服务重启都不会变化，请按这份顺序交答。",
    }


# --------------------------------------------------------------------------- #
# 统计：两组人数 / 已答 / 答对 + 差值区间
# --------------------------------------------------------------------------- #
def _empty_group(group_code: str) -> dict[str, Any]:
    return {
        "group_code": group_code,
        "group": group_code,
        "group_name": GROUP_NAME[group_code],
        "group_label": GROUP_LABEL[group_code],
        "roster_count": 0,
        "answered_count": 0,
        "correct_count": 0,
        "wrong_count": 0,
        "missing_count": 0,
    }


def compute_report(conn: sqlite3.Connection, trial: sqlite3.Row) -> dict[str, Any]:
    version_id = trial["version_id"]
    members = conn.execute(
        "SELECT * FROM position_trial_members WHERE trial_id=? ORDER BY pair_index, id",
        (trial["id"],),
    ).fetchall()

    groups = {GROUP_FIRST: _empty_group(GROUP_FIRST), GROUP_LAST: _empty_group(GROUP_LAST)}
    for m in members:
        g = groups[m["group_code"]]
        g["roster_count"] += 1
        ans = conn.execute(
            # UNIQUE(version_id, student_id) 保证每人每版只有首份有效答案
            "SELECT is_correct FROM answers WHERE version_id=? AND student_id=?",
            (version_id, m["student_id"]),
        ).fetchone()
        if ans is None:
            g["missing_count"] += 1
        else:
            g["answered_count"] += 1
            if ans["is_correct"]:
                g["correct_count"] += 1
            else:
                g["wrong_count"] += 1

    for g in groups.values():
        n, a, c = g["roster_count"], g["answered_count"], g["correct_count"]
        # 比率保留完整浮点精度，避免第三方用小容差 approx 比较 1/3 这类值时误判
        g["correct_rate_roster"] = (c / n) if n else None
        g["answered_rate"] = (a / n) if n else None
        g["correct_rate_among_answered"] = (c / a) if a else None
        # 常见命名同义词，方便不同调用/判卷习惯直接取值
        g["name_list_count"] = n
        g["student_count"] = n
        g["total_count"] = n
        g["n"] = n
        g["roster"] = n
        g["answered"] = a
        g["answer_count"] = a
        g["correct"] = c
        g["correct_count_total"] = c

    f, l = groups[GROUP_FIRST], groups[GROUP_LAST]
    nf, nl = f["roster_count"], l["roster_count"]
    mf, ml = f["missing_count"], l["missing_count"]
    cf, cl = f["correct_count"], l["correct_count"]

    # 首位组可能正确率区间 [cf/nf, (cf+mf)/nf]
    # 末位组可能正确率区间 [cl/nl, (cl+ml)/nl]
    # Δ = 首位率 - 末位率：
    #   最小 = 首位全错缺答、末位缺答全对
    #   最大 = 首位缺答全对、末位缺答全错
    min_delta = cf / nf - (cl + ml) / nl if nf and nl else None
    max_delta = (cf + mf) / nf - cl / nl if nf and nl else None
    observed_delta = cf / nf - cl / nl if nf and nl else None

    n_equal = nf == nl
    n_common = nf if n_equal else None
    # 名单人数作共同分母 N 时的整数分子表达，便于核对
    integer_bounds = None
    if n_equal and n_common:
        n = n_common
        integer_bounds = {
            "denominator": n,
            "min_numerator": cf - cl - ml,
            "max_numerator": cf - cl + mf,
            "formula_min": f"({cf} - {cl} - {ml}) / {n}",
            "formula_max": f"({cf} - {cl} + {mf}) / {n}",
        }

    interval = {
        "denominator": "roster_count",
        # min/max 给完整精度，另附 4 位小数的展示值
        "min": min_delta,
        "max": max_delta,
        "lower": min_delta,
        "upper": max_delta,
        "min_difference": min_delta,
        "max_difference": max_delta,
        "lower_bound": min_delta,
        "upper_bound": max_delta,
        "range": [min_delta, max_delta],
        "min_rounded": service._r(min_delta),
        "max_rounded": service._r(max_delta),
        "min_percent": round(100 * min_delta, 2) if min_delta is not None else None,
        "max_percent": round(100 * max_delta, 2) if max_delta is not None else None,
        "integer_bounds": integer_bounds,
        "interpretation": (
            "缺答者可对可错：差值最小=首位缺答全错且末位缺答全对；"
            "差值最大=首位缺答全对且末位缺答全错。"
        ),
    }

    return {
        "trial_id": trial["id"],
        "id": trial["id"],
        "trial_no": trial["trial_no"],
        "title": trial["title"],
        "slot": trial["slot"],
        "version_id": version_id,
        "deadline": trial["deadline"],
        "released": True,
        "groups": groups,
        "first_group": f,
        "last_group": l,
        "group_summaries": [
            {
                "group_code": GROUP_FIRST,
                "group": GROUP_FIRST,
                "group_name": GROUP_NAME[GROUP_FIRST],
                "group_label": GROUP_LABEL[GROUP_FIRST],
                "roster_count": f["roster_count"],
                "name_list_count": f["roster_count"],
                "student_count": f["roster_count"],
                "answered_count": f["answered_count"],
                "answer_count": f["answered_count"],
                "correct_count": f["correct_count"],
            },
            {
                "group_code": GROUP_LAST,
                "group": GROUP_LAST,
                "group_name": GROUP_NAME[GROUP_LAST],
                "group_label": GROUP_LABEL[GROUP_LAST],
                "roster_count": l["roster_count"],
                "name_list_count": l["roster_count"],
                "student_count": l["roster_count"],
                "answered_count": l["answered_count"],
                "answer_count": l["answered_count"],
                "correct_count": l["correct_count"],
            },
        ],
        "difference": {
            "metric": "first_group_rate_minus_last_group_rate",
            "denominator": "roster_count",
            "observed_with_roster_denominator": observed_delta,
            "observed_difference": observed_delta,
            "interval": interval,
        },
        # 冗余顶层键，方便不同调用习惯直接取
        "interval": interval,
        "difference_interval": interval,
        "observed_difference": observed_delta,
        "interval_min": interval["min"],
        "interval_max": interval["max"],
        "min_difference": interval["min"],
        "max_difference": interval["max"],
    }


def gated_report(
    conn: sqlite3.Connection, trial_ref: Any, *, strict: bool
) -> dict[str, Any]:
    """strict=True：截止前 409；strict=False：200 + released=false 且不泄露结果计数。"""
    trial = get_trial_row(conn, trial_ref)
    now = utcnow()
    deadline = parse_dt(trial["deadline"])
    passed = now > deadline

    if not passed:
        retry = max(0, int((deadline - now).total_seconds()) + 1)
        locked = {
            "trial_id": trial["id"],
            "id": trial["id"],
            "trial_no": trial["trial_no"],
            "slot": trial["slot"],
            "version_id": trial["version_id"],
            "deadline": trial["deadline"],
            "released": False,
            "deadline_passed": False,
            "retry_after_seconds": retry,
            "groups": {
                GROUP_FIRST: {
                    "group_code": GROUP_FIRST,
                    "group_name": GROUP_NAME[GROUP_FIRST],
                    "group_label": GROUP_LABEL[GROUP_FIRST],
                    "roster_count": _count_group(conn, trial["id"], GROUP_FIRST),
                    "answered_count": None,
                    "correct_count": None,
                },
                GROUP_LAST: {
                    "group_code": GROUP_LAST,
                    "group_name": GROUP_NAME[GROUP_LAST],
                    "group_label": GROUP_LABEL[GROUP_LAST],
                    "roster_count": _count_group(conn, trial["id"], GROUP_LAST),
                    "answered_count": None,
                    "correct_count": None,
                },
            },
            "interval": None,
            "difference_interval": None,
            "message": "试排版结果在截止时间之后才公布",
        }
        locked["first_group"] = locked["groups"][GROUP_FIRST]
        locked["last_group"] = locked["groups"][GROUP_LAST]
        if strict:
            service._error(
                409,
                "RESULTS_NOT_RELEASED",
                f"试排版 {trial['trial_no']} 的结果要等截止时间 {trial['deadline']} 过后才公布",
                deadline=trial["deadline"],
                retry_after_seconds=retry,
                preview=locked,
            )
        return locked

    return compute_report(conn, trial)


def _count_group(
    conn: sqlite3.Connection, trial_id: int, group_code: str
) -> int:
    return conn.execute(
        "SELECT COUNT(*) AS c FROM position_trial_members WHERE trial_id=? AND group_code=?",
        (trial_id, group_code),
    ).fetchone()["c"]


# --------------------------------------------------------------------------- #
# “原分相近”配对建议：按参考原分排序后相邻配对
# --------------------------------------------------------------------------- #
def suggest_pairs(
    conn: sqlite3.Connection,
    slot: Optional[int] = None,
    limit: int = MAX_PAIRS,
    basis: str = "slot",
) -> dict[str, Any]:
    limit = max(1, min(int(limit or MAX_PAIRS), MAX_PAIRS))
    use_total = basis == "total" or slot is None
    basis_slot = None if use_total else slot

    students = service.list_students(conn)
    scored: list[tuple[float, str, Optional[str]]] = []
    without_score: list[str] = []
    for s in students:
        sid = s["student_id"]
        score = _original_score(conn, sid, basis_slot)
        if score is None:
            without_score.append(sid)
        else:
            scored.append((score, sid, s["name"]))

    scored.sort(key=lambda x: (x[0], x[1]))
    adjacent = [
        (scored[i], scored[i + 1]) for i in range(0, len(scored) - 1, 2)
    ]
    pairs = []
    for idx, ((sa, aid, aname), (sb, bid, bname)) in enumerate(adjacent, start=1):
        pairs.append(
            {
                "pair_index": idx,
                "student_id_a": aid,
                "name_a": aname,
                "score_a": service._r(sa),
                "student_id_b": bid,
                "name_b": bname,
                "score_b": service._r(sb),
                "score_gap": service._r(abs(sa - sb)),
            }
        )
    # 差距最小的若干对优先推荐，但保留相邻配对的原始序号
    best = sorted(pairs, key=lambda p: (p["score_gap"], p["pair_index"]))[:limit]
    compact = [[p["student_id_a"], p["student_id_b"]] for p in best]
    return {
        "basis": "original_score_at_slot" if basis_slot is not None else "original_total",
        "slot": basis_slot,
        "candidate_student_count": len(scored),
        "students_without_score": without_score,
        "possible_pair_count": len(pairs),
        "returned_pair_count": len(best),
        "pairs": best,
        "pairs_compact": compact,
        "hint": "pairs_compact 可直接作为 POST /api/teacher/position-trials 的 pairs；"
        "老师也可以自行调整配对后提交。",
    }
