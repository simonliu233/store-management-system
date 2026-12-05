from datetime import timezone
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints, field_validator

UtcTime = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(timezone.utc))]
Reference = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Amount = Annotated[StrictInt, Field(gt=0, le=1_000_000_000)]
Quantity = Annotated[StrictInt, Field(ge=0, le=100_000)]
Embedding = Annotated[list[Annotated[float, Field(strict=True, ge=-10, le=10, allow_inf_nan=False)]],
                      Field(min_length=128, max_length=128)]
MemberCode = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{24,80}$")]
ModelVersion = Literal["dlib-128-v1"]
ChangeKind = Literal["footfall.adjust", "pos.order_paid", "pos.refund_issued", "pos.return_recorded"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Credentials(Input):
    username: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.@-]{1,64}$")]
    password: Annotated[str, StringConstraints(min_length=1, max_length=256, strip_whitespace=False)]


class Event(Input):
    event_id: UUID
    type: str = Field(min_length=1, max_length=40)
    occurred_at: UtcTime
    payload: dict[str, Any]


class Batch(Input):
    schema_version: Annotated[StrictInt, Field(ge=1, le=1)]
    events: list[Any] = Field(min_length=1, max_length=100)


class Crossing(Input):
    direction: Literal["in", "out"]
    counter_revision: Annotated[StrictInt, Field(ge=1, le=2_147_483_647)]


class Coverage(Input):
    revision: Annotated[StrictInt, Field(ge=1, le=2_147_483_647)] = 1
    minute_start_utc: UtcTime
    processed_seconds: Annotated[StrictInt, Field(ge=0, le=60)]
    expected_in: Quantity
    expected_out: Quantity


class Visit(Input):
    member_check_id: UUID


class Payment(Input):
    pos_order_no: Reference
    member_check_id: UUID | None = None
    currency: Currency
    amount_minor: Amount


class Refund(Input):
    pos_order_no: Reference
    pos_refund_no: Reference
    currency: Currency
    amount_minor: Amount


class MerchandiseReturn(Input):
    pos_order_no: Reference
    pos_return_no: Reference
    quantity: Annotated[StrictInt, Field(ge=1, le=100_000)]


class CountAdjustment(Input):
    in_delta: Annotated[StrictInt, Field(ge=-100_000, le=100_000)]
    out_delta: Annotated[StrictInt, Field(ge=-100_000, le=100_000)]


class Change(Input):
    request_id: UUID
    kind: ChangeKind
    effective_at: UtcTime | None = None
    payload: dict[str, Any]
    reason: str = Field(min_length=1, max_length=500)


class QueuedChange(Input):
    grant_id: UUID
    change: Change


EVENT_MODELS = {
    "footfall.crossed": Crossing,
    "footfall.coverage_minute": Coverage,
    "member.visit_confirmed": Visit,
    "pos.order_paid": Payment,
    "pos.refund_issued": Refund,
    "ops.change_requested": QueuedChange,
}
CHANGES = {
    "footfall.adjust": CountAdjustment,
    "pos.order_paid": Payment,
    "pos.refund_issued": Refund,
    "pos.return_recorded": MerchandiseReturn,
}


class Decision(Input):
    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=500)


class Heartbeat(Input):
    camera_state: Literal["running", "paused", "error"]
    last_processed_at: UtcTime | None = None
    sent_at: UtcTime
    outbox_depth: Annotated[StrictInt, Field(ge=0, le=2_147_483_647)]
    version: str = Field(min_length=1, max_length=40)


class NewMember(Input):
    request_id: UUID | None = None
    display_name: str = Field(min_length=1, max_length=80)
    member_no: Reference
    phone_last4: Annotated[str, Field(pattern=r"^[0-9]{4}$")]


class ReissueCode(NewMember):
    request_id: UUID
    identity_verified: StrictBool

    @field_validator("identity_verified")
    @classmethod
    def require_verification(cls, value):
        if not value:
            raise ValueError("In-person identity verification is required")
        return value


class FaceSample(Input):
    model_version: ModelVersion
    embedding: Embedding


class Enrollment(FaceSample):
    member_code: MemberCode
    consent_version: Literal["1"]
    consent_given: StrictBool

    @field_validator("consent_given")
    @classmethod
    def explicit_consent(cls, value):
        if not value:
            raise ValueError("Member consent is required")
        return value


class Revocation(Input):
    member_code: MemberCode


class CheckRequest(Input):
    check_request_id: UUID
    member_code: MemberCode
    candidate_token: MemberCode | None = None
