"""FastAPI 入口：补答 / 原分 / 查分 API，Swagger 位于 /docs。"""
from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI

from . import service
from .config import DB_PATH, SEED_DEMO
from .db import get_conn, init_db, iso, utcnow
from .schemas import (
    ClaimIn,
    MakeupVersionCreate,
    OriginalScoresBulkIn,
    StudentBulkIn,
    SubmissionIn,
)
from .seed import seed_demo_if_empty
from .trial_api import extra_router, student_router, teacher_router

TAGS_METADATA = [
    {"name": "0-系统", "description": "健康检查与入口"},
    {"name": "1-老师-原分", "description": "名册与逐题原分录入 / 查询"},
    {"name": "2-老师-补题版本", "description": "同一题位反复换题、版本、留档查询"},
    {"name": "3-学生-领题交答", "description": "领题号、打乱选项、按当次顺序判分"},
    {"name": "4-学生-查分", "description": "保留其余题原分，补题按现版计分，待补 / 计零"},
    {"name": "5-老师-首位末位对照", "description": "1~30 对学号配对，正确项首位/末位两份试卷，截止后出差值区间"},
    {"name": "6-学生-对照试排版", "description": "名单内学生领取固定顺序试卷，重领/重启顺序不变"},
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    if SEED_DEMO:
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row
        try:
            seed_demo_if_empty(conn)
        finally:
            conn.close()
    yield


app = FastAPI(
    title="随堂测错题补答 API（含首位/末位对照试排版）",
    description=(
        "随堂测一道单选题有误，全班只补这一题。\n\n"
        "**基础补答**：老师录入逐题原分 → 同一题位反复发新版本 → 学生领题（普通版每次重新"
        "打乱、顺序落库）→ 凭领题号按当次顺序判分 → 查分/留档/截止计零。\n\n"
        "**首位 vs 末位对照试排版（新）**：`POST /api/teacher/position-trials` 提交 "
        "1~30 对学号 → 每对独立打乱干扰项，生成“正确项在首位”与“交换首末后正确项在末位”"
        "两份试卷并随机分给两人 → 顺序与稳定领题号落库，**重领/重启不变**，且**只向名单内"
        "发放** → 截止后 `GET /api/teacher/position-trials/{id}/results` 公布两组的名单人数/"
        "已答/答对，以及以名单人数为分母、缺答可对可错的“首位组−末位组”正确率**差值区间 "
        "[min, max]**；换题后仍可按旧 `version_id` 查旧版结果。\n\n"
        "Docker 演示数据含 `PT-DEMO-LIVE`（进行中，可演示重领/缺答）与 `PT-DEMO-DONE`"
        "（已截止，立即可查区间 [-0.5, 0]）。完整演示见 README。"
    ),
    version="1.1.0",
    openapi_tags=TAGS_METADATA,
    lifespan=lifespan,
)


Conn = sqlite3.Connection


@app.get("/", tags=["0-系统"], summary="服务信息与文档入口")
def root() -> dict:
    return {
        "service": "makeup-quiz-api",
        "docs": "/docs",
        "openapi": "/openapi.json",
        "health": "/health",
        "now": iso(utcnow()),
    }


@app.get("/health", tags=["0-系统"], summary="健康检查（含 SQLite 可写性）")
def health(conn: Conn = Depends(get_conn)) -> dict:
    row = conn.execute("SELECT 1 AS ok").fetchone()
    return {
        "status": "ok" if row["ok"] == 1 else "degraded",
        "db_path": str(DB_PATH),
        "now": iso(utcnow()),
    }


# --------------------------------------------------------------------------- #
# 老师：名册与逐题原分
# --------------------------------------------------------------------------- #
@app.post(
    "/api/teacher/students",
    tags=["1-老师-原分"],
    summary="批量建立/ upsert 学生名册",
)
def create_students(
    payload: StudentBulkIn, conn: Conn = Depends(get_conn)
) -> dict:
    return service.bulk_create_students(conn, payload)


@app.get(
    "/api/teacher/students",
    tags=["1-老师-原分"],
    summary="查看学生名册",
)
def list_students(conn: Conn = Depends(get_conn)) -> list[dict]:
    return service.list_students(conn)


@app.put(
    "/api/teacher/original-scores",
    tags=["1-老师-原分"],
    summary="录入逐题原分（题面满分 + 每个学生每题原始得分，整体 upsert）",
)
def put_original_scores(
    payload: OriginalScoresBulkIn, conn: Conn = Depends(get_conn)
) -> dict:
    return service.bulk_original_scores(conn, payload)


@app.get(
    "/api/teacher/original-scores",
    tags=["1-老师-原分"],
    summary="查看已录入的逐题原分",
)
def get_original_scores(conn: Conn = Depends(get_conn)) -> dict:
    return service.get_original_scores(conn)


# --------------------------------------------------------------------------- #
# 老师：补题版本
# --------------------------------------------------------------------------- #
@app.post(
    "/api/teacher/makeup-versions",
    tags=["2-老师-补题版本"],
    summary="发布补题新版本（同一 slot 反复换题；单设题分与截止时间）",
    status_code=201,
)
def create_version(
    payload: MakeupVersionCreate, conn: Conn = Depends(get_conn)
) -> dict:
    return service.create_makeup_version(conn, payload)


@app.get(
    "/api/teacher/makeup-versions",
    tags=["2-老师-补题版本"],
    summary="查看补题版本列表（可按 slot 过滤，含作答数/是否现版）",
)
def list_versions(
    slot: int | None = None, conn: Conn = Depends(get_conn)
) -> list[dict]:
    return service.list_versions(conn, slot)


@app.get(
    "/api/teacher/makeup-versions/{version_id}",
    tags=["2-老师-补题版本"],
    summary="查看单个版本详情（老师视角，含正确项与规范选项 id）",
)
def version_detail(version_id: int, conn: Conn = Depends(get_conn)) -> dict:
    return service.get_version_detail(conn, version_id)


@app.get(
    "/api/teacher/answers",
    tags=["2-老师-补题版本"],
    summary="查看作答留档（可按 slot / version_id 过滤，旧版作答也在）",
)
def list_answers(
    slot: int | None = None,
    version_id: int | None = None,
    conn: Conn = Depends(get_conn),
) -> list[dict]:
    return service.list_answers(conn, slot, version_id)


@app.get(
    "/api/teacher/claims/{claim_no}",
    tags=["2-老师-补题版本"],
    summary="核查领题号：当次发出的选项顺序与对应正确字母",
)
def claim_detail(claim_no: str, conn: Conn = Depends(get_conn)) -> dict:
    return service.claim_detail(conn, claim_no)


# --------------------------------------------------------------------------- #
# 学生：领题 / 交答
# --------------------------------------------------------------------------- #
@app.post(
    "/api/makeup/claims",
    tags=["3-学生-领题交答"],
    summary="领题：普通版重新打乱；配对试排版名单内永远返回同一固定顺序（每次新发领题号），名单外 403",
    status_code=201,
)
def create_claim(payload: ClaimIn, conn: Conn = Depends(get_conn)) -> dict:
    return service.issue_claim(conn, payload.student_id, payload.slot)


@app.post(
    "/api/makeup/submissions",
    tags=["3-学生-领题交答"],
    summary="凭领题号 + 所选字母交答（按当次发出顺序判分）",
    status_code=201,
)
def submit(payload: SubmissionIn, conn: Conn = Depends(get_conn)) -> dict:
    return service.submit_answer(conn, payload.claim_no, payload.letter)


# --------------------------------------------------------------------------- #
# 学生：查分
# --------------------------------------------------------------------------- #
@app.get(
    "/api/students/{student_id}/score",
    tags=["4-学生-查分"],
    summary="个人查分：其余题保留原分，补题按现版计分，含待补/计零状态",
)
def student_score(
    student_id: str, slot: int | None = None, conn: Conn = Depends(get_conn)
) -> dict:
    resolved = service.resolve_slot(conn, slot)
    return service.build_score(conn, student_id, resolved)


@app.get(
    "/api/students/{student_id}/makeup-archive",
    tags=["4-学生-查分"],
    summary="个人补答档案：每个版本的领题记录与作答（含被换掉的旧版）",
)
def student_archive(
    student_id: str, slot: int | None = None, conn: Conn = Depends(get_conn)
) -> dict:
    return service.student_archive(conn, student_id, slot)


@app.get(
    "/api/teacher/scores",
    tags=["4-学生-查分"],
    summary="全班查分表：逐人原分保留 + 现版补题状态/得分 + 待补人数统计",
)
def teacher_scores(
    slot: int | None = None, conn: Conn = Depends(get_conn)
) -> dict:
    return service.class_scores(conn, slot)


# --------------------------------------------------------------------------- #
# 首位 / 末位配对对照试排版
# --------------------------------------------------------------------------- #
app.include_router(extra_router)

# 主路径（出现在 /docs）
app.include_router(
    teacher_router,
    prefix="/api/teacher/position-trials",
    tags=["5-老师-首位末位对照"],
)
app.include_router(
    student_router,
    prefix="/api/position-trials",
    tags=["6-学生-对照试排版"],
)

# 常见命名别名（功能完全一致；为保持 /docs 整洁默认隐藏，README 中列出）
for alias_prefix in (
    "/api/teacher/position-experiments",
    "/api/teacher/position-experiment",
    "/api/teacher/position-trial",
    "/api/teacher/ab-trials",
    "/api/teacher/ab-test",
    "/api/teacher/ab-tests",
    "/api/teacher/pair-trials",
    "/api/teacher/paired-trials",
    "/api/teacher/option-position-trials",
    "/api/teacher/trials",
    "/api/teacher/experiments",
    "/api/trials",
):
    app.include_router(
        teacher_router, prefix=alias_prefix, include_in_schema=False
    )
for alias_prefix in (
    "/api/trials",
    "/api/position-experiments",
    "/api/ab-trials",
):
    app.include_router(
        student_router, prefix=alias_prefix, include_in_schema=False
    )
