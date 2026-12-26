from typing import Literal

from pydantic import BaseModel, Field, field_validator


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000, description="用户的客服问题")

    @field_validator("message")
    @classmethod
    def message_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("message 不能为空")
        return value


class OrderQueryResponse(BaseModel):
    id: str
    user_id: str
    amount: float
    status: str
    payment_status: str
    shipment_status: str
    tracking_no: str | None = None
    product_type: str
    created_at: str
    delivered_at: str | None = None


class MockCaseRequest(BaseModel):
    case_key: str


class ApprovalDecision(BaseModel):
    status: Literal["approved", "rejected"]
    approver_user_id: str | None = Field(default=None, max_length=128)
    comment: str = Field(min_length=1, max_length=500)

    @field_validator("comment")
    @classmethod
    def comment_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("请填写审批意见")
        return value


class BadCaseCreate(BaseModel):
    trace_id: str | None = None
    query: str
    error_type: str
    root_cause: str = ""
    expected_result: dict = Field(default_factory=dict)


class TicketCreateRequest(BaseModel):
    """Customer self-service ticket creation payload."""

    order_id: str | None = Field(
        default=None,
        pattern=r"^O\d{5}$",
        description="可选订单编号，例如 O10001；不关联订单时可不填写",
    )
    category: Literal[
        "logistics_abnormal",
        "refund_review",
        "complaint",
        "refund_duplicate",
        "after_sales",
        "payment_issue",
        "other",
    ] = Field(description="工单分类")
    description: str = Field(min_length=5, max_length=1000, description="问题描述")

    @field_validator("description")
    @classmethod
    def description_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 5:
            raise ValueError("问题描述至少需要 5 个字符")
        return value


class TicketItem(BaseModel):
    id: str
    tenant_id: str
    user_id: str
    order_id: str | None = None
    category: str
    priority: str
    status: str
    description: str
    assigned_group: str
    sla_due_at: str
    source: str
    created_at: str


class TicketCreateResponse(BaseModel):
    created: bool
    ticket: TicketItem


class TicketStatusRequest(BaseModel):
    expected_status: Literal["open", "in_progress", "resolved", "closed", "cancelled"]
    status: Literal["open", "in_progress", "resolved", "closed", "cancelled"]


class TicketStatusResponse(BaseModel):
    changed: bool
    ticket: TicketItem


class LogisticsSnapshot(BaseModel):
    order_id: str
    status: str
    last_event: str | None = None
    last_update_hours: int | None = None
    updated_at: str | None = None


class LogisticsAssessment(BaseModel):
    classification: Literal["normal", "abnormal", "not_shipped", "delivered", "unknown"]
    reason_code: str
    threshold_hours: int
    message: str


class LogisticsQueryResponse(BaseModel):
    order_id: str
    shipment_status: str
    tracking_no: str | None = None
    logistics: LogisticsSnapshot | None = None
    assessment: LogisticsAssessment


class RefundEligibility(BaseModel):
    eligible: bool
    reason: str
    message: str


class RefundRisk(BaseModel):
    score: int = Field(ge=0, le=100)
    risk_level: Literal["low", "medium", "high"]
    reasons: list[str]


class RefundAssessment(BaseModel):
    order_id: str
    amount: float | None
    policy_version: str
    eligibility: RefundEligibility
    risk: RefundRisk
    decision: Literal["auto_refund", "human_approval", "manual_review", "duplicate_blocked"]
    approval_chain: list[str]


class RefundItem(BaseModel):
    id: str
    tenant_id: str
    user_id: str
    order_id: str
    idempotency_key: str | None = None
    amount: float
    status: str
    external_refund_id: str | None = None
    reason: str | None = None
    created_at: str | None = None


class RefundStatusRequest(BaseModel):
    expected_status: Literal["accepted", "processing", "succeeded", "failed"]
    status: Literal["accepted", "processing", "succeeded", "failed"]
    comment: str = Field(default="", max_length=500)


class RefundStatusResponse(BaseModel):
    changed: bool
    refund: RefundItem


class ComplaintAssessment(BaseModel):
    order_id: str | None
    policy_version: str
    score: int = Field(ge=0, le=100)
    risk_level: Literal["critical", "high", "medium", "low"]
    recommended_priority: Literal["P0", "P1", "P2", "P3"]
    assigned_group: str
    sla_minutes: int
    reasons: list[str]
    signals: dict[str, bool]


class ComplaintEscalationRequest(BaseModel):
    expected_priority: Literal["P0", "P1", "P2", "P3"]
    priority: Literal["P0", "P1", "P2", "P3"]
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def reason_is_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("请输入升级原因")
        return value


class ComplaintEscalationResponse(BaseModel):
    changed: bool
    ticket: TicketItem
