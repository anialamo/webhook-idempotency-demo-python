from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Cancellation,
    CancellationLog,
    ProcessedEvent,
    Subscription,
    User,
    utcnow,
)
from app.stripe_sim import FakeStripe

PLAN_BY_CURRENCY = {
    "USD": "plan_usd",
    "BRL": "plan_brl",
}


def build_cancel_key(old_sub_id: str) -> str:
    # Ambos flujos deben generar exactamente esta clave para la misma suscripción.
    return f"upgrade_cancel_old_v1_{old_sub_id}"


def parse_stripe_date(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


def subscription_to_dict(row: Subscription) -> dict:
    return {
        "id": row.id,
        "user_id": row.user_id,
        "stripe_subscription_id": row.stripe_subscription_id,
        "status": row.status,
        "plan_code": row.plan_code,
        "currency": row.currency,
        "payment_intent_id": row.payment_intent_id,
        "replaces_stripe_subscription_id": row.replaces_stripe_subscription_id,
        "init_date": row.init_date.isoformat() if row.init_date else None,
        "active_until": row.active_until.isoformat() if row.active_until else None,
        "canceled_at": row.canceled_at.isoformat() if row.canceled_at else None,
    }


def get_or_create_user(db: Session, user_id: int | None) -> User:
    if user_id is not None:
        user = db.get(User, user_id)
        if user is None:
            raise KeyError(f"Usuario no encontrado: {user_id}")
        return user

    user = User(email=f"user_{utcnow().timestamp()}@example.com")
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def get_subscription_by_stripe_id(db: Session, stripe_sub_id: str) -> Subscription:
    row = (
        db.query(Subscription)
        .filter(Subscription.stripe_subscription_id == stripe_sub_id)
        .first()
    )
    if row is None:
        raise KeyError(f"Suscripción local no encontrada: {stripe_sub_id}")
    return row


def get_current_subscription(db: Session, user_id: int) -> Subscription | None:
    """La suscripción actual del usuario es la que está active."""
    return (
        db.query(Subscription)
        .filter(Subscription.user_id == user_id, Subscription.status == "active")
        .order_by(Subscription.id.desc())
        .first()
    )


def sync_subscription_from_stripe(
    db: Session, stripe: FakeStripe, stripe_sub_id: str
) -> Subscription:
    local = get_subscription_by_stripe_id(db, stripe_sub_id)
    remote = stripe.retrieve_subscription(stripe_sub_id)
    local.status = remote["status"]
    local.active_until = parse_stripe_date(remote.get("active_until"))
    if remote["status"] == "canceled" and local.canceled_at is None:
        local.canceled_at = utcnow()
    db.commit()
    db.refresh(local)
    return local


def create_local_subscription(
    db: Session,
    user_id: int,
    stripe_sub: dict,
    plan_code: str,
    payment_intent_id: str | None = None,
    replaces_stripe_subscription_id: str | None = None,
) -> Subscription:
    row = Subscription(
        user_id=user_id,
        stripe_subscription_id=stripe_sub["id"],
        status=stripe_sub["status"],
        plan_code=plan_code,
        currency=stripe_sub["currency"],
        payment_intent_id=payment_intent_id,
        replaces_stripe_subscription_id=replaces_stripe_subscription_id,
        init_date=parse_stripe_date(stripe_sub.get("init_date")) or utcnow(),
        active_until=parse_stripe_date(stripe_sub.get("active_until")),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def log_cancel(
    db: Session,
    old_sub_id: str,
    key: str,
    source: str,
    result: str,
) -> None:
    db.add(
        CancellationLog(
            old_subscription_id=old_sub_id,
            idempotency_key=key,
            source=source,
            result=result,
        )
    )
    db.commit()


def already_cancelled(db: Session, old_sub_id: str) -> bool:
    return db.get(Cancellation, old_sub_id) is not None


def save_cancellation(db: Session, old_sub_id: str, key: str) -> bool:
    """Guarda el candado. Devuelve False si otra petición ya lo guardó."""
    try:
        db.add(
            Cancellation(
                old_stripe_subscription_id=old_sub_id,
                idempotency_key=key,
                cancelled_at=utcnow(),
            )
        )
        db.commit()
        return True
    except IntegrityError:
        # Carrera: otra petición concurrente insertó primero.
        db.rollback()
        return False


def cancel_old_subscription(
    db: Session,
    stripe: FakeStripe,
    old_sub_id: str,
    new_sub_id: str,
    source: str,
) -> dict:
    """
    Única puerta para cancelar la suscripción antigua.
    El Flujo A y el Flujo B llaman siempre a esta función.
    """
    key = build_cancel_key(old_sub_id)

    # Idempotencia de negocio: si ya está persistida, no volvemos a cancelar.
    if already_cancelled(db, old_sub_id):
        log_cancel(db, old_sub_id, key, source, "already_cancelled")
        return {"status": "already_cancelled", "idempotency_key": key}

    new_remote = stripe.retrieve_subscription(new_sub_id)
    if new_remote["status"] != "active":
        log_cancel(db, old_sub_id, key, source, "blocked_not_active")
        return {"status": "blocked_not_active", "idempotency_key": key}

    # Si Stripe ya activó la nueva, reflejamos ese estado en nuestra tabla.
    sync_subscription_from_stripe(db, stripe, new_sub_id)

    # Stripe usa la misma clave si la operación se reintenta.
    stripe.cancel_subscription(old_sub_id, idempotency_key=key)
    sync_subscription_from_stripe(db, stripe, old_sub_id)

    won = save_cancellation(db, old_sub_id, key)
    result = "cancelled" if won else "already_cancelled"
    log_cancel(db, old_sub_id, key, source, result)
    return {"status": result, "idempotency_key": key}


def create_first_subscription(
    db: Session,
    stripe: FakeStripe,
    user_id: int | None,
    currency: str,
    plan_code: str | None,
) -> dict:
    """Primera alta: un registro Subscription active para el usuario."""
    user = get_or_create_user(db, user_id)
    stripe_sub = stripe.create_subscription(currency=currency, status="active")
    row = create_local_subscription(
        db,
        user.id,
        stripe_sub,
        plan_code or PLAN_BY_CURRENCY.get(currency, f"plan_{currency.lower()}"),
    )
    return {
        "user_id": user.id,
        "subscription": subscription_to_dict(row),
        # Compatibilidad con los tests: el id de Stripe de la alta.
        "id": row.stripe_subscription_id,
        "status": row.status,
        "currency": row.currency,
    }


def start_upgrade(
    db: Session,
    stripe: FakeStripe,
    card: str,
    user_id: int | None,
    old_subscription_id: str | None,
) -> dict:
    if old_subscription_id:
        old_local = get_subscription_by_stripe_id(db, old_subscription_id)
    elif user_id:
        old_local = get_current_subscription(db, user_id)
        if old_local is None:
            raise KeyError("El usuario no tiene una suscripción active")
    else:
        # Si no llega usuario, creamos la primera alta USD y luego el upgrade.
        created = create_first_subscription(db, stripe, None, "USD", "plan_usd")
        old_local = get_subscription_by_stripe_id(db, created["id"])

    if old_local.status != "active":
        raise ValueError("La suscripción antigua debe estar active")

    existing_upgrade = (
        db.query(Subscription)
        .filter(
            Subscription.replaces_stripe_subscription_id
            == old_local.stripe_subscription_id
        )
        .first()
    )
    if existing_upgrade:
        raise ValueError("Ya existe una migración para esta suscripción antigua")

    requires_3ds = card == "3ds"
    # 3DS: la nueva queda incomplete (pendiente de autenticación).
    # Tarjeta normal: la nueva nace active.
    new_status = "incomplete" if requires_3ds else "active"
    new_stripe = stripe.create_subscription(currency="BRL", status=new_status)
    payment = stripe.create_payment_intent(requires_3ds=requires_3ds)

    new_local = create_local_subscription(
        db,
        old_local.user_id,
        new_stripe,
        "plan_brl",
        payment_intent_id=payment["id"],
        replaces_stripe_subscription_id=old_local.stripe_subscription_id,
    )

    cancel_result = None
    # Flujo A: el pago termina sin 3DS, la nueva queda active y se cancela la antigua.
    if card == "normal":
        cancel_result = cancel_old_subscription(
            db,
            stripe,
            old_local.stripe_subscription_id,
            new_local.stripe_subscription_id,
            source="flow_a",
        )
        db.refresh(old_local)
        db.refresh(new_local)

    current = get_current_subscription(db, old_local.user_id)
    return {
        "user_id": old_local.user_id,
        "old_subscription": subscription_to_dict(old_local),
        "new_subscription": subscription_to_dict(new_local),
        "payment_intent": payment,
        "current_stripe_subscription_id": current.stripe_subscription_id
        if current
        else None,
        "cancel": cancel_result,
    }


def claim_event(db: Session, event_id: str, event_type: str) -> bool:
    """
    Deduplicación de eventos.
    Devuelve False si este event.id ya se había visto.
    Distinto de la idempotencia de la cancelación.
    """
    try:
        db.add(
            ProcessedEvent(
                event_id=event_id,
                event_type=event_type,
                processed_at=utcnow(),
            )
        )
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False


def handle_payment_intent_succeeded(db: Session, stripe: FakeStripe, event: dict) -> dict:
    event_id = event["id"]
    payment_intent_id = event["data"]["object"]["id"]

    if not claim_event(db, event_id, event["type"]):
        return {"status": "duplicate_event", "event_id": event_id}

    new_local = (
        db.query(Subscription)
        .filter(Subscription.payment_intent_id == payment_intent_id)
        .first()
    )
    if new_local is None:
        return {"status": "subscription_not_found", "event_id": event_id}

    # Tras el 3DS, la nueva pasa de incomplete a active.
    stripe.set_status(new_local.stripe_subscription_id, "active")
    sync_subscription_from_stripe(db, stripe, new_local.stripe_subscription_id)

    old_sub_id = new_local.replaces_stripe_subscription_id
    if not old_sub_id:
        return {"status": "processed", "event_id": event_id, "cancel": None}

    # Flujo B: misma función y misma clave que el Flujo A.
    cancel_result = cancel_old_subscription(
        db,
        stripe,
        old_sub_id,
        new_local.stripe_subscription_id,
        source="flow_b",
    )
    return {
        "status": "processed",
        "event_id": event_id,
        "cancel": cancel_result,
    }


def retry_cancel(db: Session, stripe: FakeStripe, old_sub_id: str) -> dict:
    new_local = (
        db.query(Subscription)
        .filter(Subscription.replaces_stripe_subscription_id == old_sub_id)
        .first()
    )
    if new_local is None:
        raise KeyError("Migración no encontrada")

    return cancel_old_subscription(
        db,
        stripe,
        old_sub_id,
        new_local.stripe_subscription_id,
        source="retry",
    )


def get_upgrade_view(db: Session, old_sub_id: str) -> dict:
    old_local = get_subscription_by_stripe_id(db, old_sub_id)
    new_local = (
        db.query(Subscription)
        .filter(Subscription.replaces_stripe_subscription_id == old_sub_id)
        .first()
    )
    if new_local is None:
        raise KeyError("Migración no encontrada")

    current = get_current_subscription(db, old_local.user_id)
    return {
        "user_id": old_local.user_id,
        "old_subscription": subscription_to_dict(old_local),
        "new_subscription": subscription_to_dict(new_local),
        "current_stripe_subscription_id": current.stripe_subscription_id
        if current
        else None,
        "cancel_idempotency_key": build_cancel_key(old_sub_id),
    }


def list_user_subscriptions(db: Session, user_id: int) -> dict:
    user = db.get(User, user_id)
    if user is None:
        raise KeyError(f"Usuario no encontrado: {user_id}")

    rows = (
        db.query(Subscription)
        .filter(Subscription.user_id == user_id)
        .order_by(Subscription.id)
        .all()
    )
    current = get_current_subscription(db, user_id)
    return {
        "user_id": user_id,
        "current_stripe_subscription_id": current.stripe_subscription_id
        if current
        else None,
        "subscriptions": [subscription_to_dict(row) for row in rows],
    }
