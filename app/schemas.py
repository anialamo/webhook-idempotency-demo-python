from typing import Literal

from pydantic import BaseModel, Field


class CreateUserRequest(BaseModel):
    email: str = "demo@example.com"


class CreateSubscriptionRequest(BaseModel):
    user_id: int | None = None
    currency: str = "USD"
    plan_code: str | None = None


class UpgradeRequest(BaseModel):
    card: Literal["normal", "3ds"]
    user_id: int | None = None
    old_subscription_id: str | None = None


class RetryCancelRequest(BaseModel):
    old_subscription_id: str


class StripeEventObject(BaseModel):
    id: str
    metadata: dict = Field(default_factory=dict)


class StripeEventData(BaseModel):
    object: StripeEventObject


class StripeEvent(BaseModel):
    id: str
    type: str
    data: StripeEventData
