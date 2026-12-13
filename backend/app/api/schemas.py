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
    status: str
    approver_user_id: str = "agent-demo"
    comment: str = ""


class BadCaseCreate(BaseModel):
    trace_id: str | None = None
    query: str
    error_type: str
    root_cause: str = ""
    expected_result: dict = Field(default_factory=dict)
