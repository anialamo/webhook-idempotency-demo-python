from concurrent.futures import ThreadPoolExecutor

from app.stripe_sim import stripe


def _old_usd(client):
    """Crea la alta inicial: usuario + suscripción USD active."""
    response = client.post("/subscriptions", json={"currency": "USD"})
    assert response.status_code == 200
    body = response.json()
    return body["id"], body["user_id"]


def _webhook(event_id: str, payment_intent_id: str) -> dict:
    """Arma un evento payment_intent.succeeded como lo enviaría Stripe."""
    return {
        "id": event_id,
        "type": "payment_intent.succeeded",
        "data": {"object": {"id": payment_intent_id, "metadata": {}}},
    }


def test_upgrade_normal_card(client):
    """
    Flujo A: upgrade con tarjeta normal.
    Primero crea la alta USD, luego pide el upgrade.
    La nueva BRL queda active, la antigua canceled, y se cancela una sola vez.
    """
    old_id, user_id = _old_usd(client)
    response = client.post(
        "/upgrades", json={"card": "normal", "old_subscription_id": old_id}
    )
    body = response.json()
    user_subs = client.get(f"/users/{user_id}/subscriptions").json()

    assert response.status_code == 200
    assert body["new_subscription"]["status"] == "active"
    assert body["old_subscription"]["status"] == "canceled"
    assert body["cancel"]["status"] == "cancelled"
    assert body["cancel"]["idempotency_key"] == f"upgrade_cancel_old_v1_{old_id}"
    assert stripe.effective_cancel_count[old_id] == 1
    # Tras el Flujo A, la suscripción actual del usuario es la nueva en BRL.
    assert user_subs["current_stripe_subscription_id"] == body["new_subscription"][
        "stripe_subscription_id"
    ]
    assert len(user_subs["subscriptions"]) == 2


def test_upgrade_3ds_card(client):
    """
    Flujo B: upgrade con tarjeta 3DS.
    Al pedir el upgrade, la nueva queda incomplete y la antigua sigue active.
    Cuando llega payment_intent.succeeded, la nueva pasa a active y se cancela la antigua.
    """
    old_id, user_id = _old_usd(client)
    started = client.post(
        "/upgrades", json={"card": "3ds", "old_subscription_id": old_id}
    ).json()

    assert started["new_subscription"]["status"] == "incomplete"
    assert started["old_subscription"]["status"] == "active"
    assert started["cancel"] is None
    # Mientras el 3DS no termina, la actual sigue siendo la antigua.
    assert started["current_stripe_subscription_id"] == old_id

    webhook = client.post(
        "/webhooks/stripe",
        json=_webhook("evt_3ds_1", started["payment_intent"]["id"]),
    )
    body = webhook.json()
    migration = client.get(f"/migrations/{old_id}").json()
    user_subs = client.get(f"/users/{user_id}/subscriptions").json()

    assert webhook.status_code == 200
    assert body["status"] == "processed"
    assert body["cancel"]["status"] == "cancelled"
    assert migration["new_subscription"]["status"] == "active"
    assert migration["old_subscription"]["status"] == "canceled"
    assert stripe.effective_cancel_count[old_id] == 1
    assert user_subs["current_stripe_subscription_id"] == started["new_subscription"][
        "stripe_subscription_id"
    ]


def test_duplicate_payment_intent_succeeded_events(client):
    """
    Stripe puede enviar el mismo webhook más de una vez.
    Si llega el mismo event.id, se ignora.
    Si llega otro event.id del mismo pago, no se cancela otra vez.
    """
    old_id, _user_id = _old_usd(client)
    started = client.post(
        "/upgrades", json={"card": "3ds", "old_subscription_id": old_id}
    ).json()
    pi_id = started["payment_intent"]["id"]

    first = client.post("/webhooks/stripe", json=_webhook("evt_same", pi_id)).json()
    same_id = client.post("/webhooks/stripe", json=_webhook("evt_same", pi_id)).json()
    other_id = client.post("/webhooks/stripe", json=_webhook("evt_other", pi_id)).json()

    assert first["status"] == "processed"
    # Deduplicación de eventos: el mismo event.id no se vuelve a procesar.
    assert same_id["status"] == "duplicate_event"
    # Otro event.id sí entra, pero la cancelación ya estaba hecha.
    assert other_id["status"] == "processed"
    assert other_id["cancel"]["status"] == "already_cancelled"
    assert stripe.effective_cancel_count[old_id] == 1


def test_cancel_retries(client):
    """
    Después de un upgrade con tarjeta normal, se reintenta la cancelación.
    Los reintentos no vuelven a cancelar: responden already_cancelled
    y usan la misma idempotency_key.
    """
    old_id, _user_id = _old_usd(client)
    client.post("/upgrades", json={"card": "normal", "old_subscription_id": old_id})

    first = client.post(
        "/cancellations/retry", json={"old_subscription_id": old_id}
    ).json()
    second = client.post(
        "/cancellations/retry", json={"old_subscription_id": old_id}
    ).json()

    key = f"upgrade_cancel_old_v1_{old_id}"
    assert first["status"] == "already_cancelled"
    assert second["status"] == "already_cancelled"
    assert first["idempotency_key"] == key
    assert second["idempotency_key"] == key
    assert stripe.effective_cancel_count[old_id] == 1


def test_both_flows_same_old_subscription(client):
    """
    El Flujo A y el Flujo B pueden intentar cancelar la misma suscripción antigua.
    El primero cancela; el segundo ve que ya estaba hecha.
    Ambos usan la misma clave y la cancelación efectiva ocurre una sola vez.
    """
    old_id, _user_id = _old_usd(client)
    started = client.post(
        "/upgrades", json={"card": "3ds", "old_subscription_id": old_id}
    ).json()
    new_id = started["new_subscription"]["stripe_subscription_id"]
    pi_id = started["payment_intent"]["id"]

    # El pago ya autenticó: activamos la nueva y el reintento cancela.
    stripe.set_status(new_id, "active")
    flow_a_like = client.post(
        "/cancellations/retry", json={"old_subscription_id": old_id}
    ).json()

    # Después llega el webhook del Flujo B para la misma migración.
    flow_b = client.post(
        "/webhooks/stripe", json=_webhook("evt_both", pi_id)
    ).json()

    assert flow_a_like["status"] == "cancelled"
    assert flow_b["cancel"]["status"] == "already_cancelled"
    assert flow_a_like["idempotency_key"] == flow_b["cancel"]["idempotency_key"]
    assert stripe.effective_cancel_count[old_id] == 1


def test_concurrent_cancel_requests(client):
    """
    Dos peticiones piden la cancelación al mismo tiempo.
    Solo una debe cancelar de verdad; la otra queda como already_cancelled.
    """
    old_id, _user_id = _old_usd(client)
    started = client.post(
        "/upgrades", json={"card": "3ds", "old_subscription_id": old_id}
    ).json()
    stripe.set_status(started["new_subscription"]["stripe_subscription_id"], "active")

    def retry():
        return client.post(
            "/cancellations/retry", json={"old_subscription_id": old_id}
        ).json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: retry(), range(2)))

    statuses = sorted(item["status"] for item in results)
    keys = {item["idempotency_key"] for item in results}

    assert statuses == ["already_cancelled", "cancelled"]
    assert keys == {f"upgrade_cancel_old_v1_{old_id}"}
    assert stripe.effective_cancel_count[old_id] == 1


def test_new_subscription_not_active(client):
    """
    Si la nueva suscripción todavía no está active (3DS pendiente),
    no se cancela la antigua.
    """
    old_id, user_id = _old_usd(client)
    client.post("/upgrades", json={"card": "3ds", "old_subscription_id": old_id})

    blocked = client.post(
        "/cancellations/retry", json={"old_subscription_id": old_id}
    ).json()
    migration = client.get(f"/migrations/{old_id}").json()
    user_subs = client.get(f"/users/{user_id}/subscriptions").json()

    assert blocked["status"] == "blocked_not_active"
    assert migration["old_subscription"]["status"] == "active"
    assert migration["new_subscription"]["status"] == "incomplete"
    assert stripe.effective_cancel_count[old_id] == 0
    assert user_subs["current_stripe_subscription_id"] == old_id


def test_both_flows_use_same_idempotency_key(client):
    """
    El Flujo A y el Flujo B deben generar la misma clave
    para la misma suscripción antigua: upgrade_cancel_old_v1_{old_sub_id}.
    """
    old_a, _ = _old_usd(client)
    client.post("/upgrades", json={"card": "normal", "old_subscription_id": old_a})

    old_b, _ = _old_usd(client)
    started = client.post(
        "/upgrades", json={"card": "3ds", "old_subscription_id": old_b}
    ).json()
    client.post(
        "/webhooks/stripe",
        json=_webhook("evt_key_b", started["payment_intent"]["id"]),
    )

    logs = client.get("/logs").json()
    keys_a = {
        row["idempotency_key"]
        for row in logs
        if row["old_subscription_id"] == old_a
    }
    keys_b = {
        row["idempotency_key"]
        for row in logs
        if row["old_subscription_id"] == old_b
    }
    sources_a = {
        row["source"] for row in logs if row["old_subscription_id"] == old_a
    }
    sources_b = {
        row["source"] for row in logs if row["old_subscription_id"] == old_b
    }

    assert keys_a == {f"upgrade_cancel_old_v1_{old_a}"}
    assert keys_b == {f"upgrade_cancel_old_v1_{old_b}"}
    assert "flow_a" in sources_a
    assert "flow_b" in sources_b

    calls_a = [
        call for call in stripe.cancel_calls if call["subscription_id"] == old_a
    ]
    calls_b = [
        call for call in stripe.cancel_calls if call["subscription_id"] == old_b
    ]
    assert calls_a and all(
        call["idempotency_key"] == f"upgrade_cancel_old_v1_{old_a}" for call in calls_a
    )
    assert calls_b and all(
        call["idempotency_key"] == f"upgrade_cancel_old_v1_{old_b}" for call in calls_b
    )


def test_effective_cancel_happens_once(client):
    """
    Aunque se mezclen reintentos y webhooks duplicados,
    Stripe cancela de verdad una sola vez y en los logs
    solo hay un resultado cancelled.
    """
    old_id, _user_id = _old_usd(client)
    started = client.post(
        "/upgrades", json={"card": "3ds", "old_subscription_id": old_id}
    ).json()
    new_id = started["new_subscription"]["stripe_subscription_id"]
    pi_id = started["payment_intent"]["id"]

    stripe.set_status(new_id, "active")
    client.post("/cancellations/retry", json={"old_subscription_id": old_id})
    client.post("/cancellations/retry", json={"old_subscription_id": old_id})
    client.post("/webhooks/stripe", json=_webhook("evt_once_1", pi_id))
    client.post("/webhooks/stripe", json=_webhook("evt_once_1", pi_id))
    client.post("/webhooks/stripe", json=_webhook("evt_once_2", pi_id))

    migration = client.get(f"/migrations/{old_id}").json()
    logs = [
        row
        for row in client.get("/logs").json()
        if row["old_subscription_id"] == old_id
    ]
    cancelled_logs = [row for row in logs if row["result"] == "cancelled"]

    assert stripe.effective_cancel_count[old_id] == 1
    assert migration["old_subscription"]["status"] == "canceled"
    assert len(cancelled_logs) == 1
