# SQS Job Queue Architecture

> This document addresses the job processing inefficiency identified in the current system.  
> The existing single-queue, single-consumer pattern is the root cause of payment delays and retry storms.

**Challenge link:** This design supports the **High-Concurrency Flash Sale** ([dev_docs/objective.txt](dev_docs/objective.txt)): it keeps the **storefront available** when the payment gateway is slow (async 202 + dedicated payment queue) and ensures **no double charge** on retries (FIFO dedup + idempotency keys). See [ARCHITECTURE.md](ARCHITECTURE.md) and [IDEMPOTENCY.md](IDEMPOTENCY.md).

---

## Current System — What's Wrong

```
[All Jobs] → [One SQS Queue] → [One Worker Pool]
```

**Problems observed:**
- A 10-second fulfillment export job blocks a 200ms payment job sitting behind it
- Retry storms: when payment gateway is slow, visibility timeouts expire, messages become visible again, workers re-process creating duplicate attempts
- No dead letter queue → failed jobs silently disappear
- Worker batch size = 1 → massive SQS API cost and low throughput
- No separation of concerns → a fulfillment bug takes down payment processing

---

## New Design

```
                         ┌─────────────────────────────┐
                         │      Order Service           │
                         └──────┬──────────┬────────────┘
                                │          │
              ┌─────────────────▼──┐    ┌──▼──────────────────┐
              │  payment_jobs.fifo │    │  fulfillment_jobs.fifo│
              │  (high priority)   │    │  (standard priority)  │
              └─────────┬──────────┘    └──────────┬────────────┘
                        │                           │
              ┌─────────▼──────────┐    ┌──────────▼────────────┐
              │  Payment Workers   │    │  Fulfillment Workers   │
              │  (auto-scale 1-20) │    │  (auto-scale 1-10)    │
              └─────────┬──────────┘    └──────────┬────────────┘
                        │                           │
              ┌─────────▼──────────┐    ┌──────────▼────────────┐
              │  payment_jobs_dlq  │    │  fulfillment_jobs_dlq  │
              │  (after 3 retries) │    │  (after 3 retries)    │
              └────────────────────┘    └───────────────────────┘
```

---

## Queue Configuration

### payment_jobs.fifo

```python
# Queue settings
{
    "QueueType": "FIFO",
    "VisibilityTimeout": 30,          # 2× p99 payment latency (12s) + buffer
    "MessageRetentionPeriod": 86400,  # 24 hours
    "ReceiveMessageWaitTimeSeconds": 20,  # long polling — reduce empty receives
    "RedrivePolicy": {
        "maxReceiveCount": 3,         # 3 attempts before DLQ
        "deadLetterTargetArn": "arn:...payment_jobs_dlq"
    }
}
```

**MessageDeduplicationId:** `order_id` — prevents double payment from at-least-once delivery  
**MessageGroupId:** `customer_id` — ensures order sequence per customer

### Why Visibility Timeout = 30s (Not Default 30s for Wrong Reasons)

The default 30s is correct here but for a specific reason: our p99 Stripe payment call is ~12s under load. We set visibility timeout to 2× p99 (24s) + 6s buffer = 30s.

If the worker crashes at second 25 while processing, the message becomes visible again at second 30 and is retried. The idempotency key on the Stripe call ensures no double charge.

If we had left this at the system default without tuning for our latency, a 15s payment call would expire the timeout and cause spurious retries.

---

## Worker Design

### Batch Processing (Not One-at-a-Time)

```python
# BAD — current pattern
while True:
    message = sqs.receive_message(MaxNumberOfMessages=1)
    process(message)
    sqs.delete_message(message)

# GOOD — new pattern
while True:
    messages = sqs.receive_message(MaxNumberOfMessages=10)  # batch of 10
    results = await asyncio.gather(*[process(m) for m in messages])
    # delete only successfully processed messages
    successful = [m for m, r in zip(messages, results) if r.success]
    sqs.delete_message_batch(successful)
```

**Impact:** 10× reduction in SQS API calls. Workers spend time processing, not polling.

### Dead Letter Queue Handling

```python
# DLQ consumer — runs separately, creates alerts
def handle_dlq_message(message):
    order = parse(message)
    
    # 1. Alert on-call engineer
    pagerduty.trigger(f"Payment job failed 3 times: order {order.id}")
    
    # 2. Mark order as requiring manual review
    db.update_order(order.id, status="PAYMENT_FAILED_MANUAL_REVIEW")
    
    # 3. Release inventory reservation
    redis.incr(f"inventory:{order.product_id}")
    
    # 4. Notify customer
    email.send(order.customer_email, template="payment_failed")
```

DLQ messages are **never silently dropped.** Every failed job has a defined resolution path.

---

## Retry Strategy

| Attempt | When | Action |
|---|---|---|
| 1st (original) | Immediately | Process normally |
| 2nd retry | After visibility timeout expires | Process, pass same idempotency key to Stripe |
| 3rd retry | After visibility timeout expires again | Process, Stripe returns cached result |
| → DLQ | After 3rd failure | Alert, manual review, inventory release |

The idempotency key means retries are safe — Stripe will never charge twice for the same key within 24 hours.

---

## Auto-Scaling Policy

Workers scale based on **SQS queue depth**, not CPU:

```python
# CloudWatch alarm triggers scale-out
{
    "MetricName": "ApproximateNumberOfMessagesVisible",
    "Threshold": 100,           # scale out when >100 messages waiting
    "ScaleOutCooldown": 60,     # add 2 workers every 60s while above threshold
    "ScaleInCooldown": 300,     # scale in slowly to avoid thrash
    "MinCapacity": 1,
    "MaxCapacity": 20
}
```

During a flash sale peak, queue depth spikes → workers scale to 20 within ~5 minutes. After the spike, they scale back to 1 over the next 15-20 minutes.

---

## Monitoring & Observability

Every queue operation emits structured logs:

```json
{
  "event": "payment_job_processed",
  "order_id": "ord_abc123",
  "customer_id": "cust_xyz",
  "attempt_number": 1,
  "duration_ms": 847,
  "payment_status": "succeeded",
  "queue": "payment_jobs.fifo",
  "worker_id": "worker-07"
}
```

**Key metrics to alert on:**
- `payment_jobs` queue depth > 500 → page on-call
- DLQ message count > 0 → page on-call
- Payment worker p99 latency > 20s → investigate gateway
- Message age (time in queue) > 5 minutes → scale issue

---

## What This Fixes vs. Current System

| Issue | Before | After |
|---|---|---|
| Payment blocked by fulfillment job | Yes | No — separate queues |
| Duplicate payments on retry | Yes | No — idempotency key |
| Failed jobs disappearing silently | Yes | No — DLQ with alerting |
| Batch size = 1 | Yes | No — batch of 10 |
| Manual scaling | Yes | No — queue-depth auto-scaling |
| No visibility timeout tuning | Yes | No — tuned to p99 latency |
