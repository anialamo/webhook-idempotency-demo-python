from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from sqlalchemy.orm import Session

from app.db import get_db, init_db
from app.models import CancellationLog, User
from app.schemas import (
    CreateSubscriptionRequest,
    CreateUserRequest,
    RetryCancelRequest,
    StripeEvent,
    UpgradeRequest,
)
from app.services import (
    create_first_subscription,
    get_subscription_by_stripe_id,
    get_upgrade_view,
    handle_payment_intent_succeeded,
    list_user_subscriptions,
    retry_cancel,
    start_upgrade,
    subscription_to_dict,
)
from app.stripe_sim import stripe


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="stripe-subscription-migration-demo",
    lifespan=lifespan,
)


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/users")
def create_user(body: CreateUserRequest, db: Session = Depends(get_db)):
    user = User(email=body.email)
    db.add(user)
    db.commit()
    db.refresh(user)
    return {"id": user.id, "email": user.email}


@app.post("/subscriptions")
def create_subscription(body: CreateSubscriptionRequest, db: Session = Depends(get_db)):
    try:
        return create_first_subscription(
            db, stripe, body.user_id, body.currency, body.plan_code
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/subscriptions/{stripe_subscription_id}")
def get_subscription(stripe_subscription_id: str, db: Session = Depends(get_db)):
    try:
        return subscription_to_dict(
            get_subscription_by_stripe_id(db, stripe_subscription_id)
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/users/{user_id}/subscriptions")
def get_user_subscriptions(user_id: int, db: Session = Depends(get_db)):
    try:
        return list_user_subscriptions(db, user_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/upgrades")
def create_upgrade(body: UpgradeRequest, db: Session = Depends(get_db)):
    try:
        return start_upgrade(
            db, stripe, body.card, body.user_id, body.old_subscription_id
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/webhooks/stripe")
def stripe_webhook(event: StripeEvent, db: Session = Depends(get_db)):
    if event.type != "payment_intent.succeeded":
        return {"status": "ignored", "event_id": event.id}

    payload = event.model_dump()
    return handle_payment_intent_succeeded(db, stripe, payload)


@app.post("/cancellations/retry")
def cancel_retry(body: RetryCancelRequest, db: Session = Depends(get_db)):
    try:
        return retry_cancel(db, stripe, body.old_subscription_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/migrations/{old_subscription_id}")
def read_migration(old_subscription_id: str, db: Session = Depends(get_db)):
    try:
        return get_upgrade_view(db, old_subscription_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/logs")
def list_logs(db: Session = Depends(get_db)):
    rows = db.query(CancellationLog).order_by(CancellationLog.id).all()
    return [
        {
            "id": row.id,
            "old_subscription_id": row.old_subscription_id,
            "idempotency_key": row.idempotency_key,
            "source": row.source,
            "result": row.result,
        }
        for row in rows
    ]


@app.get("/stripe/cancel-calls")
def list_cancel_calls():
    """Ayuda de demo: muestra las claves enviadas al Stripe simulado."""
    return {
        "calls": stripe.cancel_calls,
        "effective_cancel_count": stripe.effective_cancel_count,
    }
