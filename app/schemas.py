"""请求模型（带 /docs 示例）。响应直接返回 dict，字段见 README。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def coerce_student_id(v: Any) -> Any:
    """允许老师/测试直接提交数字学号（JSON number），统一成去空格字符串。"""
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, str):
        return v.strip()
    return v


class StudentIn(BaseModel):
    student_id: str = Field(..., min_length=1, examples=["S001"])
    name: Optional[str] = Field(None, examples=["张三"])

    @field_validator("student_id", mode="before")
    @classmethod
    def _coerce(cls, v: Any) -> Any:
        return coerce_student_id(v)


class StudentBulkIn(BaseModel):
    students: list[StudentIn]


class QuizQuestionIn(BaseModel):
    question_no: int = Field(..., ge=1, examples=[3], description="题位/题号")
    title: Optional[str] = Field(None, examples=["随堂测第 3 题（原题有误）"])
    full_score: float = Field(..., ge=0, examples=[2.0], description="该题原满分")


class OriginalScoreRecord(BaseModel):
    student_id: str = Field(..., examples=["S001"])
    name: Optional[str] = Field(None, examples=["张三"])

    @field_validator("student_id", mode="before")
    @classmethod
    def _coerce(cls, v: Any) -> Any:
        return coerce_student_id(v)
    # key 为题号（JSON 对象键天然是字符串，Pydantic 会转成 int），value 为原得分
    scores: dict[int, float] = Field(
        ..., examples=[{"1": 2, "2": 2, "3": 1, "4": 2, "5": 1.5}]
    )


class OriginalScoresBulkIn(BaseModel):
    questions: Optional[list[QuizQuestionIn]] = Field(
        None, description="原试卷题位 / 满分（可选，重复题位按 upsert 覆盖）"
    )
    records: Optional[list[OriginalScoreRecord]] = Field(
        None, description="全班学生逐题原分（可选，按 (学号, 题号) upsert）"
    )


class MakeupVersionCreate(BaseModel):
    slot: int = Field(3, ge=1, description="补的是哪个题位（同一题位反复换题）")
    stem: str = Field(
        ..., min_length=1, examples=["下列哪个是 Python 中的不可变类型？"]
    )
    options: list[str] = Field(
        ..., min_length=2, max_length=8,
        examples=[["list", "dict", "set", "tuple"]],
        description="规范顺序的选项文本；领题时服务会另行打乱",
    )
    correct_index: int = Field(
        ..., ge=0, examples=[3], description="正确项在 options 规范顺序中的下标（从 0 开始）"
    )
    score: float = Field(..., ge=0, examples=[5.0], description="本版单设题分")
    deadline: datetime = Field(
        ...,
        examples=["2026-11-27T18:00:00+08:00"],
        description="本版单设截止时间（ISO8601，可带时区；不带时区按 UTC）",
    )


class ClaimIn(BaseModel):
    student_id: str = Field(..., min_length=1, examples=["S001"])
    slot: Optional[int] = Field(
        None, ge=1, examples=[3], description="题位；系统中只有一个补题位时可省略"
    )

    @field_validator("student_id", mode="before")
    @classmethod
    def _coerce(cls, v: Any) -> Any:
        return coerce_student_id(v)


class SubmissionIn(BaseModel):
    claim_no: str = Field(..., min_length=4, examples=["CLM-EXAMPLE01"])
    letter: str = Field(
        ..., pattern=r"^[A-Za-z]$", examples=["C"],
        description="本次领题发出的选项字母（单个 A-Z）",
    )


# --------------------------------------------------------------------------- #
# 首位 / 末位对照试排版
# --------------------------------------------------------------------------- #
class PositionTrialCreateIn(BaseModel):
    """两种用法：
    1. 一次性发题：给 stem/options/correct_index/score/deadline + pairs，
       服务会先建补题新版本再布配对；
    2. 给已有的 version_id + pairs，把名单挂到该版本上。
    pairs 支持 ``[["S001","S002"], ...]`` 或
    ``[{"student_id_a":"S001","student_id_b":"S002"}, ...]``。
    """

    model_config = ConfigDict(extra="allow")

    # 题面（方式一）
    slot: Optional[int] = Field(3, ge=1, examples=[3])
    stem: Optional[str] = Field(
        None, examples=["下列哪个是 Python 中的不可变类型？（首位/末位对照试排版）"]
    )
    options: Optional[list[str]] = Field(
        None,
        min_length=2,
        max_length=8,
        examples=[["list", "dict", "set", "tuple"]],
    )
    correct_index: Optional[int] = Field(None, ge=0, examples=[3])
    score: Optional[float] = Field(5.0, ge=0, examples=[5.0])
    deadline: Optional[datetime] = Field(
        None, examples=["2026-11-28T18:00:00+08:00"]
    )

    # 方式二：挂到已有补题版本
    version_id: Optional[int] = Field(None, examples=[1])
    makeup_version_id: Optional[int] = None

    # 不直接给 pairs 时，可要求按原分相近自动配对
    auto_pair: bool = False
    pair_count: Optional[int] = Field(None, ge=1, le=30)
    student_ids: Optional[list[str]] = None

    # 配对名单（pairs 为正式字段；其余为兼容别名）
    pairs: Optional[list[Any]] = Field(
        None,
        description="1~30 对学号，每人只能出现一次",
        examples=[[["S001", "S002"], ["S003", "S004"]]],
    )
    pair_list: Optional[list[Any]] = None
    student_pairs: Optional[list[Any]] = None

    # 可选元信息 / 复现种子 / 原分参考题位
    title: Optional[str] = Field(None, examples=["第3题补答：正确项首位 vs 末位"])
    note: Optional[str] = None
    seed: Optional[str] = Field(
        None, description="可选：给定随机种子以便复现分配；不传则使用系统真随机"
    )
    score_basis_slot: Optional[int] = Field(
        None, description="配对所参考的原分题位，默认等于 slot"
    )

    # 兼容把题面包在 question / makeup 对象里的写法
    question: Optional[dict[str, Any]] = None
    makeup: Optional[dict[str, Any]] = None

    @model_validator(mode="after")
    def _merge_aliases(self) -> "PositionTrialCreateIn":
        extra = getattr(self, "model_extra", None) or {}
        if not self.pairs:
            self.pairs = (
                self.pair_list
                or self.student_pairs
                or extra.get("pair_students")
                or extra.get("pair_ids")
                or extra.get("student_id_pairs")
                or extra.get("pairs_input")
            )
        if self.version_id is None:
            self.version_id = self.makeup_version_id or extra.get("makeup_version")
        nested = self.question or self.makeup
        if isinstance(nested, dict):
            for key in ("slot", "stem", "options", "correct_index", "score", "deadline"):
                if getattr(self, key) is None and nested.get(key) is not None:
                    setattr(self, key, nested[key])
            if self.version_id is None and nested.get("version_id") is not None:
                self.version_id = nested["version_id"]
        return self

    def to_service_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "stem": self.stem,
            "options": self.options,
            "correct_index": self.correct_index,
            "score": self.score,
            "deadline": self.deadline,
            "version_id": self.version_id,
            "pairs": self.pairs,
            "auto_pair": self.auto_pair,
            "pair_count": self.pair_count,
            "student_ids": self.student_ids,
            "title": self.title,
            "note": self.note,
            "seed": self.seed,
            "score_basis_slot": self.score_basis_slot,
        }


class PositionTrialAttachIn(BaseModel):
    pairs: Optional[list[Any]] = Field(
        None,
        description="1~30 对学号，每人只能出现一次",
        examples=[[["S001", "S002"], ["S003", "S004"]]],
    )
    deadline: Optional[datetime] = Field(
        None,
        examples=["2026-11-28T18:00:00+08:00"],
        description="可选：同时调整该版本与结果公布所用的截止时间",
    )
    title: Optional[str] = None
    note: Optional[str] = None
    seed: Optional[str] = None
    score_basis_slot: Optional[int] = None
    pair_list: Optional[list[Any]] = None
    student_pairs: Optional[list[Any]] = None

    @model_validator(mode="after")
    def _merge_aliases(self) -> "PositionTrialAttachIn":
        if not self.pairs:
            self.pairs = self.pair_list or self.student_pairs  # type: ignore[assignment]
        return self


class PositionTrialClaimIn(BaseModel):
    student_id: str = Field(..., min_length=1, examples=["S001"])
    trial_id: Optional[str | int] = Field(
        None, description="试排版 id 或 PT- 编号；与 slot 二选一", examples=["PT-DEMO-LIVE"]
    )
    trial_no: Optional[str] = None
    slot: Optional[int] = Field(None, ge=1, examples=[8])

    @field_validator("student_id", mode="before")
    @classmethod
    def _coerce_sid(cls, v: Any) -> Any:
        return coerce_student_id(v)

    @model_validator(mode="after")
    def _trial_no_alias(self) -> "PositionTrialClaimIn":
        if self.trial_id is None and self.trial_no is not None:
            self.trial_id = self.trial_no
        return self


class PositionTrialSubmitIn(BaseModel):
    """按 trial + 学号直接交答（claim_no 可省略，自动用其最新领题号；没领过会自动领一份）。"""

    student_id: str = Field(..., min_length=1, examples=["S001"])
    letter: str = Field(..., pattern=r"^[A-Za-z]$", examples=["A"])
    claim_no: Optional[str] = Field(None, examples=["CLM-EXAMPLE"])

    @field_validator("student_id", mode="before")
    @classmethod
    def _coerce_sid(cls, v: Any) -> Any:
        return coerce_student_id(v)
