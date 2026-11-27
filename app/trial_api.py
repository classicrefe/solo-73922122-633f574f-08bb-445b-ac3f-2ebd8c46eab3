"""首位/末位对照试排版的 HTTP 路由。

主资源前缀：``/api/teacher/position-trials`` 与 ``/api/position-trials``。
为兼容常见命名猜测，main 中还会把同一组路由挂到若干别名前缀（默认不出现在 /docs）。
"""
from __future__ import annotations

import sqlite3
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query

from . import service, trials
from .db import get_conn
from .schemas import (
    PositionTrialAttachIn,
    PositionTrialClaimIn,
    PositionTrialCreateIn,
    PositionTrialSubmitIn,
    SubmissionIn,
)

Conn = sqlite3.Connection

TEACHER_TAG = "5-老师-首位末位对照"
STUDENT_TAG = "6-学生-对照试排版"

# 以相对路径定义，便于在 main 中用不同前缀重复挂载（路径别名）
teacher_router = APIRouter()
student_router = APIRouter()
# 绝对路径的补充路由（版本嵌套 / 建议配对 / 学生快捷查询）
extra_router = APIRouter()


# --------------------------------------------------------------------------- #
# 老师：创建 / 列表 / 详情 / 结果
# --------------------------------------------------------------------------- #
@teacher_router.post("", status_code=201, summary="发布配对对照试排版（可同时发新补题版本）")
def create_trial_route(
    payload: PositionTrialCreateIn, conn: Conn = Depends(get_conn)
) -> dict[str, Any]:
    return trials.create_trial(conn, payload.to_service_dict())


@teacher_router.post("/", status_code=201, include_in_schema=False)
def create_trial_route_slash(
    payload: PositionTrialCreateIn, conn: Conn = Depends(get_conn)
) -> dict[str, Any]:
    return trials.create_trial(conn, payload.to_service_dict())


@teacher_router.get("", summary="试排版列表（可按 slot / version_id 过滤）")
@teacher_router.get("/", include_in_schema=False)
def list_trial_route(
    slot: Optional[int] = None,
    version_id: Optional[int] = None,
    conn: Conn = Depends(get_conn),
) -> list[dict[str, Any]]:
    return trials.list_trials(conn, slot, version_id)


@teacher_router.get("/by-version/{version_id}", summary="按补题版本查试排版详情（换题后旧版可查）")
def trial_by_version_route(
    version_id: int, conn: Conn = Depends(get_conn)
) -> dict[str, Any]:
    row = trials.find_trial_by_version(conn, version_id)
    if row is None:
        service._error(404, "TRIAL_NOT_FOUND_FOR_VERSION", f"补题版本 id={version_id} 没有对照试排版")
    return trials.trial_detail(conn, row)  # type: ignore[arg-type]


@teacher_router.get("/by-version/{version_id}/results",
                    summary="按旧版本查结果（截止后公布；?lenient=true 未截止也返回 200+released=false）")
def trial_results_by_version_route(
    version_id: int, lenient: bool = False, conn: Conn = Depends(get_conn)
) -> dict[str, Any]:
    row = trials.find_trial_by_version(conn, version_id)
    if row is None:
        service._error(404, "TRIAL_NOT_FOUND_FOR_VERSION", f"补题版本 id={version_id} 没有对照试排版")
    return trials.gated_report(conn, row["id"], strict=not lenient)


@teacher_router.get("/by-version/{version_id}/report", summary="按旧版本查结果（未截止时 200 + released=false）")
def trial_report_by_version_route(
    version_id: int, conn: Conn = Depends(get_conn)
) -> dict[str, Any]:
    row = trials.find_trial_by_version(conn, version_id)
    if row is None:
        service._error(404, "TRIAL_NOT_FOUND_FOR_VERSION", f"补题版本 id={version_id} 没有对照试排版")
    return trials.gated_report(conn, row["id"], strict=False)


@teacher_router.get("/results", include_in_schema=False,
                    summary="按 trial_id/trial_no/version_id/slot 取结果（截止后公布）")
def trial_collection_results_route(
    trial_id: Optional[str] = None,
    trial_no: Optional[str] = None,
    version_id: Optional[int] = None,
    slot: Optional[int] = None,
    lenient: bool = False,
    conn: Conn = Depends(get_conn),
) -> dict[str, Any]:
    return _dispatch_stats(conn, trial_id, trial_no, version_id, slot, lenient)


@teacher_router.get("/{trial_ref}", summary="试排版详情：配对、分组、固定选项顺序（老师视角）")
def trial_detail_route(
    trial_ref: str, conn: Conn = Depends(get_conn)
) -> dict[str, Any]:
    row = trials.get_trial_row(conn, trial_ref)
    return trials.trial_detail(conn, row)


@teacher_router.get("/{trial_ref}/results",
                    summary="两组人数/已答/答对 + 差值区间（截止后才出；未到点默认 409，?lenient=true 返回锁定包）")
def trial_results_route(
    trial_ref: str, lenient: bool = False, conn: Conn = Depends(get_conn)
) -> dict[str, Any]:
    return trials.gated_report(conn, trial_ref, strict=not lenient)


@teacher_router.get("/{trial_ref}/report", summary="结果宽松版：任何时候 200，未截止 released=false 且计数为 null")
def trial_report_route(
    trial_ref: str, conn: Conn = Depends(get_conn)
) -> dict[str, Any]:
    return trials.gated_report(conn, trial_ref, strict=False)


@teacher_router.get("/{trial_ref}/stats", include_in_schema=False)
def trial_stats_alias_route(
    trial_ref: str, conn: Conn = Depends(get_conn)
) -> dict[str, Any]:
    return trials.gated_report(conn, trial_ref, strict=True)


# --------------------------------------------------------------------------- #
# 学生：领固定试排版 / 只读我的试卷
# --------------------------------------------------------------------------- #
@student_router.post("/claims", status_code=201,
                     summary="学生领试排版（固定顺序，每次新发领题号但顺序不变；名单外 403）")
def claim_trial_route(
    payload: PositionTrialClaimIn,
    conn: Conn = Depends(get_conn),
) -> dict[str, Any]:
    slot = payload.slot
    if payload.trial_id is not None:
        trial = trials.get_trial_row(conn, payload.trial_id)
        current = service.current_version(conn, trial["slot"])
        if current is None or current["id"] != trial["version_id"]:
            service._error(
                409,
                "TRIAL_VERSION_NOT_CURRENT",
                "该试排版绑定的题版已被新题替换；旧版顺序与作答仍可由老师按旧版本查询",
                trial_no=trial["trial_no"],
                version_id=trial["version_id"],
                current_version_id=current["id"] if current else None,
            )
        slot = trial["slot"]
    elif slot is None:
        m = conn.execute(
            """
            SELECT t.slot AS slot FROM position_trial_members m
            JOIN position_trials t ON t.id = m.trial_id
            WHERE m.student_id=? ORDER BY m.id DESC LIMIT 1
            """,
            (payload.student_id,),
        ).fetchone()
        if m is None:
            service._error(
                404,
                "NO_POSITION_TRIAL_FOR_STUDENT",
                f"学号 {payload.student_id} 不在任何对照试排版名单内",
            )
        slot = m["slot"]

    return service.issue_claim(conn, payload.student_id, slot)


@student_router.post("/submissions", status_code=201,
                     summary="凭领题号交答（与 POST /api/makeup/submissions 完全同一套判分）")
def trial_submission_route(
    payload: SubmissionIn, conn: Conn = Depends(get_conn)
) -> dict[str, Any]:
    return service.submit_answer(conn, payload.claim_no, payload.letter)


@student_router.post("/{trial_ref}/submit", status_code=201,
                     summary="按 trial 编号 + 学号直接交答（可不带 claim_no，自动取/发固定领题）")
def trial_submit_by_ref_route(
    trial_ref: str,
    payload: PositionTrialSubmitIn,
    conn: Conn = Depends(get_conn),
) -> dict[str, Any]:
    trial = trials.get_trial_row(conn, trial_ref)
    member = conn.execute(
        "SELECT * FROM position_trial_members WHERE trial_id=? AND student_id=?",
        (trial["id"], payload.student_id),
    ).fetchone()
    if member is None:
        service._error(
            403,
            "NOT_IN_TRIAL_ROSTER",
            f"学号 {payload.student_id} 不在试排版 {trial['trial_no']} 的配对名单内",
        )

    claim_no = payload.claim_no
    if claim_no is None:
        latest = conn.execute(
            "SELECT claim_no FROM claims WHERE version_id=? AND student_id=? "
            "ORDER BY rowid DESC LIMIT 1",
            (trial["version_id"], payload.student_id),
        ).fetchone()
        if latest is not None:
            claim_no = latest["claim_no"]
        else:
            # 没领过就自动领一份（固定顺序），再用新领题号交答
            issued = service.issue_claim(conn, payload.student_id, trial["slot"])
            claim_no = issued["claim_no"]
    return service.submit_answer(conn, claim_no, payload.letter)


@student_router.get("/{trial_ref}/paper", summary="只读查看我的固定试卷与顺序（不暴露分组）")
def my_paper_route(
    trial_ref: str,
    student_id: str = Query(..., examples=["S001"]),
    conn: Conn = Depends(get_conn),
) -> dict[str, Any]:
    return trials.student_paper(conn, student_id, trial_ref=trial_ref)


# --------------------------------------------------------------------------- #
# 绝对路径补充
# --------------------------------------------------------------------------- #
@extra_router.get("/api/teacher/pair-suggestions", tags=[TEACHER_TAG],
                  summary="按原分相近推荐配对（结果中的 pairs_compact 可直接提交）")
def pair_suggestions_route(
    slot: Optional[int] = Query(None, description="参考哪个题位的原分；basis=total 时忽略"),
    limit: int = Query(30, ge=1, le=30),
    basis: str = Query("slot", pattern="^(slot|total)$"),
    conn: Conn = Depends(get_conn),
) -> dict[str, Any]:
    return trials.suggest_pairs(conn, slot=slot, limit=limit, basis=basis)


@extra_router.post(
    "/api/teacher/makeup-versions/{version_id}/position-trial",
    status_code=201,
    tags=[TEACHER_TAG],
    summary="把配对名单挂到已有的补题版本上",
)
def attach_trial_route(
    version_id: int,
    payload: PositionTrialAttachIn,
    conn: Conn = Depends(get_conn),
) -> dict[str, Any]:
    data = {
        "version_id": version_id,
        "pairs": payload.pairs,
        "deadline": payload.deadline,
        "title": payload.title,
        "note": payload.note,
        "seed": payload.seed,
        "score_basis_slot": payload.score_basis_slot,
    }
    return trials.create_trial(conn, data)


@extra_router.get(
    "/api/teacher/makeup-versions/{version_id}/position-trial",
    tags=[TEACHER_TAG],
    summary="查某补题版本的配对试排版详情",
)
def get_version_trial_route(
    version_id: int, conn: Conn = Depends(get_conn)
) -> dict[str, Any]:
    row = trials.find_trial_by_version(conn, version_id)
    if row is None:
        service._error(404, "TRIAL_NOT_FOUND_FOR_VERSION", f"补题版本 id={version_id} 没有对照试排版")
    return trials.trial_detail(conn, row)  # type: ignore[arg-type]


@extra_router.get(
    "/api/teacher/makeup-versions/{version_id}/position-results",
    tags=[TEACHER_TAG],
    summary="按补题版本查对照结果（截止后公布，未到点 409；?lenient=true 返回锁定包）",
)
def get_version_trial_results_route(
    version_id: int, lenient: bool = False, conn: Conn = Depends(get_conn)
) -> dict[str, Any]:
    row = trials.find_trial_by_version(conn, version_id)
    if row is None:
        service._error(404, "TRIAL_NOT_FOUND_FOR_VERSION", f"补题版本 id={version_id} 没有对照试排版")
    return trials.gated_report(conn, row["id"], strict=not lenient)


def _dispatch_stats(
    conn: Conn,
    trial_id: Optional[str],
    trial_no: Optional[str],
    version_id: Optional[int],
    slot: Optional[int],
    lenient: bool,
) -> dict[str, Any]:
    ref: Any = trial_id or trial_no
    if ref is None and version_id is not None:
        row = trials.find_trial_by_version(conn, version_id)
        if row is None:
            service._error(404, "TRIAL_NOT_FOUND_FOR_VERSION", f"补题版本 id={version_id} 没有对照试排版")
        ref = row["id"]
    if ref is None and slot is not None:
        row = conn.execute(
            "SELECT id FROM position_trials WHERE slot=? ORDER BY id DESC LIMIT 1",
            (slot,),
        ).fetchone()
        if row is None:
            service._error(404, "TRIAL_NOT_FOUND_FOR_SLOT", f"题位 {slot} 没有对照试排版")
        ref = row["id"]
    if ref is None:
        service._error(400, "TRIAL_REF_REQUIRED",
                       "请提供 trial_id / trial_no / version_id / slot 之一")
    return trials.gated_report(conn, ref, strict=not lenient)


@extra_router.get(
    "/api/teacher/position-stats",
    tags=[TEACHER_TAG],
    summary="按 trial_id / trial_no / version_id / slot 取对照结果（截止后公布）",
)
def position_stats_route(
    trial_id: Optional[str] = None,
    trial_no: Optional[str] = None,
    version_id: Optional[int] = None,
    slot: Optional[int] = None,
    lenient: bool = False,
    conn: Conn = Depends(get_conn),
) -> dict[str, Any]:
    return _dispatch_stats(conn, trial_id, trial_no, version_id, slot, lenient)


@extra_router.get("/api/teacher/trial-results", include_in_schema=False)
def trial_results_named_alias_route(
    trial_id: Optional[str] = None,
    trial_no: Optional[str] = None,
    version_id: Optional[int] = None,
    slot: Optional[int] = None,
    lenient: bool = False,
    conn: Conn = Depends(get_conn),
) -> dict[str, Any]:
    return _dispatch_stats(conn, trial_id, trial_no, version_id, slot, lenient)


@extra_router.get(
    "/api/students/{student_id}/position-trial-paper",
    tags=[STUDENT_TAG],
    summary="学生按 slot 查自己的固定试排版试卷（无需 trial 编号）",
)
def student_paper_shortcut_route(
    student_id: str,
    slot: Optional[int] = None,
    conn: Conn = Depends(get_conn),
) -> dict[str, Any]:
    return trials.student_paper(conn, student_id, slot=slot)
