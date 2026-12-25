"""Simulación local de Stripe. No usa red ni credenciales reales."""

from datetime import datetime, timedelta, timezone


class FakeStripe:
    """
    Simula Stripe en memoria.
    Crea suscripciones, cambia estados, cancela con idempotency_key
    y cuenta cuántas cancelaciones efectivas ocurrieron.
    No usa red ni credenciales reales.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.subscriptions: dict[str, dict] = {}
        # Cache de Stripe: la misma idempotency_key devuelve la misma respuesta.
        self.idempotency_cache: dict[str, dict] = {}
        # Cuántas veces se canceló de verdad cada suscripción.
        self.effective_cancel_count: dict[str, int] = {}
        # Historial de llamadas a cancel, para comprobar la clave usada.
        self.cancel_calls: list[dict] = []
        self._counters: dict[str, int] = {}

    def _next_id(self, prefix: str) -> str:
        self._counters[prefix] = self._counters.get(prefix, 0) + 1
        return f"{prefix}_{self._counters[prefix]}"

    def create_subscription(self, currency: str, status: str = "active") -> dict:
        sub_id = self._next_id("sub")
        now = datetime.now(timezone.utc)
        sub = {
            "id": sub_id,
            "currency": currency,
            "status": status,
            "init_date": now.isoformat(),
            "active_until": (now + timedelta(days=30)).isoformat()
            if status == "active"
            else None,
        }
        self.subscriptions[sub_id] = sub
        self.effective_cancel_count[sub_id] = 0
        return dict(sub)

    def retrieve_subscription(self, sub_id: str) -> dict:
        sub = self.subscriptions.get(sub_id)
        if sub is None:
            raise KeyError(f"Suscripción no encontrada: {sub_id}")
        return dict(sub)

    def set_status(self, sub_id: str, status: str) -> dict:
        sub = self.subscriptions[sub_id]
        sub["status"] = status
        if status == "active" and sub.get("active_until") is None:
            now = datetime.now(timezone.utc)
            sub["active_until"] = (now + timedelta(days=30)).isoformat()
        return self.retrieve_subscription(sub_id)

    def create_payment_intent(self, requires_3ds: bool) -> dict:
        pi_id = self._next_id("pi")
        status = "requires_action" if requires_3ds else "succeeded"
        return {"id": pi_id, "status": status}

    def cancel_subscription(self, sub_id: str, idempotency_key: str) -> dict:
        self.cancel_calls.append(
            {"subscription_id": sub_id, "idempotency_key": idempotency_key}
        )

        # Si Stripe ya vio esta clave, no vuelve a aplicar el efecto.
        if idempotency_key in self.idempotency_cache:
            cached = dict(self.idempotency_cache[idempotency_key])
            cached["idempotent_replay"] = True
            return cached

        sub = self.subscriptions[sub_id]
        if sub["status"] != "canceled":
            sub["status"] = "canceled"
            self.effective_cancel_count[sub_id] = (
                self.effective_cancel_count.get(sub_id, 0) + 1
            )

        result = {
            "id": sub_id,
            "status": "canceled",
            "idempotent_replay": False,
        }
        self.idempotency_cache[idempotency_key] = {
            "id": sub_id,
            "status": "canceled",
        }
        return result


# Instancia única usada por la API y por los tests.
stripe = FakeStripe()
