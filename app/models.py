from datetime import datetime, timezone

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    """Usuario del sistema. La demo lo crea si aún no existe."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String, unique=True)


class Subscription(Base):
    """
    Tabla principal.
    Cada alta o upgrade crea un registro nuevo para el mismo user_id.
    El id interno es autoincremental; stripe_subscription_id es el id de Stripe.
    """

    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    stripe_subscription_id: Mapped[str] = mapped_column(String, unique=True)
    status: Mapped[str] = mapped_column(String)  # active | incomplete | canceled
    plan_code: Mapped[str] = mapped_column(String)
    currency: Mapped[str] = mapped_column(String)
    payment_intent_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # En un upgrade, apunta a la stripe_subscription_id antigua.
    replaces_stripe_subscription_id: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    init_date: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    active_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ProcessedEvent(Base):
    """Deduplicación de webhooks: cada event.id se procesa una vez."""

    __tablename__ = "processed_events"

    event_id: Mapped[str] = mapped_column(String, primary_key=True)
    event_type: Mapped[str] = mapped_column(String)
    processed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Cancellation(Base):
    """
    Candado de idempotencia de negocio.
    No sustituye a Subscription: solo garantiza que la antigua
    se cancele una sola vez.
    """

    __tablename__ = "cancellations"

    old_stripe_subscription_id: Mapped[str] = mapped_column(String, primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String)
    cancelled_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CancellationLog(Base):
    """Cada intento de cancelación, para inspección y tests."""

    __tablename__ = "cancellation_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    old_subscription_id: Mapped[str] = mapped_column(String)
    idempotency_key: Mapped[str] = mapped_column(String)
    source: Mapped[str] = mapped_column(String)
    result: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
