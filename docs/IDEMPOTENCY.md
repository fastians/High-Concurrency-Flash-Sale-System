# Idempotency Design

> An operation is idempotent if performing it multiple times produces the same result as performing it once.
> 
> In a payment system, this is not optional — it is the difference between charging a customer once and charging them three times.

**Challenge link:** The flash-sale non-functional requirement **"Re-trying a payment must not charge the user twice"** ([dev_docs/objective.txt](dev_docs/objective.txt)) is addressed by the layers below. See also [DECISIONS.md](DECISIONS.md) ADR-003 and [ARCHITECTURE.md](ARCHITECTURE.md).

---

## Why Retries Are Inevitable

In any distributed system:
- Networks drop connections mid-request
- Servers crash between receiving a request and sending a response
- Message queues deliver the same message twice (SQS is "at-least-once")
- Users double-click "Buy"

Every one of these scenarios causes a retry. Without idempotency design, every retry is a potential duplicate charge.

---

## The Idempotency Key Pattern

```
┌─────────────┐      ┌──────────────────┐      ┌──────────────┐
│   Client    │      │   Order Service   │      │    Stripe    │
└──────┬──────┘      └────────┬─────────┘      └──────┬───────┘
       │                      │                        │
       │  1. Generate UUID    │                        │
       │  idempotency_key     │                        │
       │─────────────────────►│                        │
       │                      │  2. INSERT order with  │
       │                      │     idempotency_key    │
       │                      │     (UNIQUE constraint)│
       │                      │                        │
       │                      │  3. Enqueue payment    │
       │                      │     job to SQS with    │
       │                      │     dedup ID = order_id│
       │                      │                        │
       │◄─────────────────────│  4. Return 202         │
       │  "Order confirmed"   │                        │
       │                      │  5. Worker processes   │
       │                      │─────────────────────── ►│
       │                      │     Stripe-Idempotency- │
       │                      │     Key: {order_id}    │
       │                      │◄───────────────────────│
       │                      │  6. Payment result     │
       │                      │                        │
       │  7. Notify customer  │                        │
       │◄─────────────────────│                        │
```

---

## Layer 1 — Client Key Generation

The client (browser or mobile app) generates the idempotency key **before** making the first request:

```python
import uuid

# Generated once, stored in memory, reused on all retries of this operation
idempotency_key = str(uuid.uuid4())

response = requests.post("/orders", json={
    "product_id": "prod_123",
    "quantity": 1,
    "idempotency_key": idempotency_key
})
```

**Critical:** The key is generated before the request, not after. On timeout, the client retries the same request with the same key.

---

## Layer 2 — Database Unique Constraint

```sql
CREATE TABLE orders (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    idempotency_key UUID NOT NULL,
    customer_id     UUID NOT NULL,
    product_id      UUID NOT NULL,
    status          TEXT NOT NULL DEFAULT 'PENDING_PAYMENT',
    amount_cents    INTEGER NOT NULL,
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    
    CONSTRAINT uq_idempotency_key UNIQUE (idempotency_key)
);
```

If a duplicate request arrives (network retry, user double-click), the INSERT fails with a unique constraint violation. The service catches this and returns the **existing order** rather than creating a new one:

```python
async def create_order(payload: OrderRequest) -> Order:
    try:
        order = await db.insert_order(payload)
        return order
    except UniqueConstraintError:
        # Not an error — this is a retry. Return the existing order.
        existing = await db.get_order_by_idempotency_key(payload.idempotency_key)
        return existing
```

---

## Layer 3 — SQS Message Deduplication

SQS FIFO queues accept a `MessageDeduplicationId`. If the same ID is submitted within a 5-minute deduplication window, the second message is silently dropped:

```python
sqs.send_message(
    QueueUrl=PAYMENT_QUEUE_URL,
    MessageBody=json.dumps({"order_id": order.id}),
    MessageGroupId=str(order.customer_id),
    MessageDeduplicationId=str(order.id)  # order ID is stable and unique
)
```

This prevents the scenario where the order is created successfully but the SQS enqueue is retried, causing the payment job to be delivered twice.

---

## Layer 4 — Stripe Idempotency Key

```python
import stripe

async def process_payment(order: Order) -> PaymentResult:
    try:
        intent = stripe.PaymentIntent.create(
            amount=order.amount_cents,
            currency="usd",
            customer=order.stripe_customer_id,
            idempotency_key=str(order.id)  # Stripe caches this for 24 hours
        )
        return PaymentResult(success=True, intent_id=intent.id)
    except stripe.error.IdempotencyError:
        # Same key used with different parameters — programming error, alert
        raise
    except stripe.error.StripeError as e:
        # Transient error — will be retried via SQS
        raise
```

Stripe stores the result of any API call by idempotency key for 24 hours. Any retry with the same key returns the cached result — the charge is never executed twice.

---

## Failure Scenarios

| Scenario | What Happens |
|---|---|
| Client times out before receiving 202 | Client retries with same key → DB constraint returns existing order → same SQS dedup ID dropped → Stripe returns cached result |
| SQS delivers payment job twice | Second job hits Stripe with same idempotency key → Stripe returns cached result → order updated to same status |
| Worker crashes after charging Stripe but before updating DB | Worker restarts, re-processes message → Stripe returns cached success → DB update succeeds |
| User double-clicks Buy | Second request hits DB unique constraint → returns existing order to user |
| Two API servers receive the same request simultaneously | First INSERT wins → second gets constraint error → both return the same order |

---

## What Idempotency Does NOT Solve

- **Authorization failures** — if the card is declined, retrying will also decline (correct behavior)
- **Business rule changes** — if inventory sells out between retries, the retry will fail (correct behavior)  
- **Very long windows** — after 24 hours, Stripe's idempotency cache expires; retrying after this window could theoretically re-charge (handled by our DB constraint which has no expiry)
