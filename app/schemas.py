from typing import Literal

from pydantic import BaseModel, Field


class CreateUserRequest(BaseModel):
    """Datos para crear un usuario. Si no llega email, usa uno de demo."""

    email: str = "demo@example.com"


class CreateSubscriptionRequest(BaseModel):
    """
    Datos de la primera alta.
    Crea una suscripción active para un usuario, por defecto en USD.
    """

    user_id: int | None = None
    currency: str = "USD"
    plan_code: str | None = None


class UpgradeRequest(BaseModel):
    """
    Datos del upgrade de USD a BRL.
    card=normal ejecuta el Flujo A; card=3ds deja el pago pendiente del Flujo B.
    """

    card: Literal["normal", "3ds"]
    user_id: int | None = None
    old_subscription_id: str | None = None


class RetryCancelRequest(BaseModel):
    """Pide reintentar la cancelación de una suscripción antigua."""

    old_subscription_id: str


class StripeEventObject(BaseModel):
    """Objeto interno del webhook. Aquí llega el id del payment_intent."""

    id: str
    metadata: dict = Field(default_factory=dict)


class StripeEventData(BaseModel):
    """Envoltorio data del evento de Stripe."""

    object: StripeEventObject


class StripeEvent(BaseModel):
    """
    Evento que envía Stripe al webhook.
    id es el event.id usado para deduplicar; type indica el tipo de evento.
    """

    id: str
    type: str
    data: StripeEventData
