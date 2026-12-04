"""審核階段的資料格式：欄位值、規則、審核結果。

移植自 form-review（jordan9412/form-review，cdef95f）的 schemas.py，格式維持不變，
方便和 form-review 交換規則檔與表單。和建立階段 FormSchema 的轉換見 template_from_schema。
"""
from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator

if TYPE_CHECKING:
    from ..schema import FormSchema


# ---------- 欄位值（組員的擷取結果） ----------
class FieldValue(BaseModel):
    id: str = Field(description="欄位 ID，和規則的 fields 用同一套")
    label: str = Field(default="", description="表單上的欄位名稱，給 AI 和人看")
    type: Literal["text", "choice", "multi_choice", "checkbox", "number", "date", "table"] = "text"
    value: Any = Field(default=None, description="擷取到的值；空白為 None 或空字串；table 為 list[dict]")
    raw_text: str = Field(default="", description="原文（AI 引用證據時拿來比對）；空白時用 value 轉成文字")

    def is_empty(self) -> bool:
        v = self.value
        if v is None:
            return True
        if isinstance(v, str):
            return v.strip() == ""
        if isinstance(v, (list, dict)):
            return len(v) == 0
        return False

    def text(self) -> str:
        """給 AI 看、也拿來驗證證據的文字。"""
        if self.raw_text:
            return self.raw_text
        v = self.value
        if v is None:
            return ""
        if isinstance(v, list):
            if v and isinstance(v[0], dict):
                return "\n".join("、".join(f"{k}:{x}" for k, x in row.items()) for row in v)
            return "、".join(str(x) for x in v)
        return str(v)


class FilledForm(BaseModel):
    doc_id: str
    form_type: str
    fields: list[FieldValue]

    @model_validator(mode="after")
    def _unique_ids(self):
        seen, dup = set(), set()
        for f in self.fields:
            (dup if f.id in seen else seen).add(f.id)
        if dup:
            raise ValueError(f"欄位 ID 重複：{'、'.join(sorted(dup))}")
        return self

    def field(self, fid: str) -> Optional[FieldValue]:
        return next((f for f in self.fields if f.id == fid), None)


# ---------- 欄位定義檔（組員擷取空白表單的結果） ----------
class TemplateField(BaseModel):
    id: str = Field(description="欄位 ID，建好規則後不要再改")
    label: str = Field(default="", description="表單上的欄位名稱")
    type: Literal["text", "choice", "multi_choice", "checkbox", "number", "date", "table"] = "text"
    options: list[str] = Field(default_factory=list, description="choice／multi_choice 的選項")
    columns: list[str] = Field(default_factory=list, description="table 的欄名")


class FormTemplate(BaseModel):
    form_type: str
    version: str = ""
    fields: list[TemplateField]

    def ids(self) -> set[str]:
        return {f.id for f in self.fields}


def template_from_schema(schema: "FormSchema", form_type: str | None = None) -> FormTemplate:
    """建立階段覆核完成的 FormSchema（欄位樹）→ 審核用的欄位定義檔。

    form_type 預設用表單種類名稱；規則檔的 form_type 要和它一致。
    欄位 ID 用欄位的流水號（f01、f02…，同名欄位也分得開）；label 是路徑文字（例如「收件者／公司名稱」），畫面顯示用。
    群組不是欄位；明細表底下的欄位屬於明細表。
    型別對應：可複選的 choice → multi_choice；
    detail_table → table（欄名取明細表內的路徑文字，整張表是一個欄位值 list[dict]）。
    """
    from ..schema import detail_columns
    fields = []
    for f, label in schema.value_fields():
        if f.type == "detail_table":
            fields.append(TemplateField(id=f.id, label=label, type="table",
                                        columns=[name for _, name in detail_columns(f)]))
        elif f.type == "choice":
            fields.append(TemplateField(id=f.id, label=label, type="multi_choice" if f.multiple else "choice",
                                        options=list(f.options)))
        else:
            fields.append(TemplateField(id=f.id, label=label, type=f.type))
    return FormTemplate(form_type=form_type or schema.name, fields=fields)


# ---------- 規則（組員的建規則結果） ----------
class Severity(str, Enum):
    MUST = "must"        # 必須補
    SUGGEST = "suggest"  # 建議補


class ProgramCheck(BaseModel):
    """程式規則的檢查方式。kind 見 review/program.py 的 CHECKS。"""
    kind: str
    params: dict[str, Any] = Field(default_factory=dict)


class Fact(BaseModel):
    """ai_facts 規則用：問 AI 一個「原文有沒有明確寫到」的是／否事實。"""
    id: str
    question: str


class DeriveRow(BaseModel):
    """查表的一列：when 裡的事實都答 yes/no 吻合時，推出 value。由上往下，第一列吻合的勝出。"""
    when: dict[str, Literal["yes", "no"]]
    value: Any


class Compare(BaseModel):
    """推出的值要怎麼和表單比對。kind 見 review/facts.py 的 COMPARES。"""
    kind: str
    fields: list[str]
    params: dict[str, Any] = Field(default_factory=dict)


class Rule(BaseModel):
    id: str
    form_type: str
    fields: list[str] = Field(min_length=1, description="這條規則用到的欄位 ID")
    text: str = Field(description="使用者在對話中確認的規則原文")
    executor: Literal["program", "ai", "ai_facts"]
    check: Optional[ProgramCheck] = None      # executor=program 用
    question: Optional[str] = None            # executor=ai 用：答「是」代表符合規則
    # executor=ai_facts 用：AI 只回答事實（附證據），程式查表推出值，再和表單比對
    facts: list[Fact] = Field(default_factory=list)
    derive: list[DeriveRow] = Field(default_factory=list)
    compare: Optional[Compare] = None
    on_unsure: Literal["ask_human", "fail"] = "ask_human"  # 事實抽不到時：交給人，或直接提示申請人補
    unsure_message: str = ""
    good_examples: list[str] = Field(default_factory=list)  # 符合規則的寫法（選填）
    bad_examples: list[str] = Field(default_factory=list)   # 不符合的寫法（選填）
    severity: Severity = Severity.SUGGEST
    message: str = Field(default="", description="不通過時給申請人看的提示")
    source: str = ""
    enabled: bool = True

    @model_validator(mode="after")
    def _check_executor(self):
        if self.executor == "program" and self.check is None:
            raise ValueError(f"{self.id}: program 規則要有 check")
        if self.executor == "ai" and not self.question:
            raise ValueError(f"{self.id}: ai 規則要有 question")
        if self.executor == "ai_facts" and not (self.facts and self.derive and self.compare):
            raise ValueError(f"{self.id}: ai_facts 規則要有 facts、derive、compare")
        return self


class RuleSet(BaseModel):
    form_type: str
    version: str = ""
    rules: list[Rule]


# ---------- 審核結果（審核模組輸出） ----------
class Status(str, Enum):
    PASS = "pass"            # 通過
    FAIL = "fail"            # 不通過
    UNSURE = "unsure"        # AI 不確定，或證據對不上 → 請人看
    AI_FAILED = "ai_failed"  # AI 未完成（逾時、格式錯、模型沒開）
    SKIPPED = "skipped"      # 不用檢查（例如欄位空白，已由程式規則處理）
    RULE_ERROR = "rule_error"  # 規則本身寫錯（欄位 ID 對不上、參數缺漏），要修規則檔


STATUS_ZH = {Status.PASS: "通過", Status.FAIL: "不通過", Status.UNSURE: "請人確認",
             Status.AI_FAILED: "AI 未完成", Status.SKIPPED: "略過", Status.RULE_ERROR: "規則設定錯誤"}
SEVERITY_ZH = {Severity.MUST: "必須補", Severity.SUGGEST: "建議補"}


class RuleResult(BaseModel):
    rule_id: str
    executor: Literal["program", "ai", "ai_facts"]
    status: Status
    severity: Optional[Severity] = None   # 只有 fail 才有
    message: str = ""
    evidence: str = ""
    reason: str = ""
    latency_ms: int = 0
    facts: dict[str, str] = Field(default_factory=dict)  # ai_facts：每個事實的答案（yes/no/unsure）
    derived: Any = None                                   # ai_facts：程式推出的值


class ReviewResult(BaseModel):
    doc_id: str
    form_type: str
    model: str = ""
    ruleset_version: str = ""                       # 用哪一版規則審的
    prompt_versions: dict[str, str] = Field(default_factory=dict)  # 用哪一版 prompt
    reviewed_at: str = ""                           # 審核時間（ISO 格式）
    results: list[RuleResult]
    total_ms: int = 0

    def count(self, status: Status, severity: Severity | None = None) -> int:
        return sum(1 for r in self.results
                   if r.status == status and (severity is None or r.severity == severity))
