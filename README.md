# stripe-subscription-migration-demo

Demo técnica de migración de una suscripción USD a BRL, con cancelación idempotente de la suscripción antigua.

No usa credenciales reales ni se conecta a Stripe.

## Caso

Un usuario hace upgrade de USD a BRL.

- **Flujo A:** tarjeta normal. El pago termina sin 3DS, la nueva suscripción queda `active` y se cancela la antigua.
- **Flujo B:** tarjeta 3DS. Stripe envía `payment_intent.succeeded`, se comprueba que la nueva está `active` y se cancela la antigua.

La cancelación puede pedirse varias veces (reintentos, eventos duplicados, ambos flujos). Siempre se usa la misma clave:

```text
upgrade_cancel_old_v1_{old_sub_id}
```

Hay dos protecciones distintas:

1. **Deduplicación de eventos:** el mismo `event.id` de webhook se procesa una vez.
2. **Idempotencia de la operación:** `cancel_old_subscription()` cancela la antigua una sola vez, aunque lleguen el Flujo A, el Flujo B o un reintento.

## Cómo ejecutar

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Tests:

```bash
pytest -q
```

## Endpoints

La tabla principal es `subscriptions`: cada alta o upgrade crea un registro nuevo para el mismo `user_id`. `cancellations` solo sirve como candado de idempotencia.

| Método | Ruta | Uso |
|---|---|---|
| `POST` | `/users` | Crea un usuario |
| `POST` | `/subscriptions` | Primera alta: Subscription `active` |
| `GET` | `/users/{user_id}/subscriptions` | Historial y `stripe_subscription_id` actual |
| `POST` | `/upgrades` | Upgrade (`card`: `normal` o `3ds`) |
| `POST` | `/webhooks/stripe` | Recibe `payment_intent.succeeded` |
| `POST` | `/cancellations/retry` | Reintenta la cancelación |
| `GET` | `/migrations/{old_subscription_id}` | Estado del upgrade |
| `GET` | `/logs` | Intentos de cancelación |
