---
name: Flash Sale High-Level Architecture
overview: A high-level architecture for a flash-sale backend that meets strict inventory consistency, high availability despite payment lag, and idempotent payments, derived only from the stated functional and non-functional requirements.
todos: []
isProject: false
---

# High-Level Architecture: High-Concurrency Flash Sale System

## 1. Requirements Summary (from [objective.txt](objective.txt))


| Type                   | Requirement                                                              |
| ---------------------- | ------------------------------------------------------------------------ |
| **Scale**              | 100,000 users try to buy 1,000 units of one item at the same second      |
| **Product Catalog**    | Browse items; check **real-time** availability                           |
| **Shopping Cart**      | Manage **transient** state for users                                     |
| **Inventory**          | **Exactly-once** deduction; no overselling (cannot sell 101 if only 100) |
| **Order Processing**   | Handle payments; transition to fulfillment                               |
| **Strict consistency** | Inventory must not use eventual consistency                              |
| **High availability**  | Storefront must stay up even if payment gateway is lagging               |
| **Idempotency**        | Retrying a payment must not charge the user twice                        |


---

## 2. Recommended High-Level Architecture

```mermaid
flowchart TB
    subgraph clients [Clients]
        Users[100k users]
    end

    subgraph storefront [Storefront - must stay up]
        API[API Gateway]
        Catalog[Product Catalog Service]
        Cart[Cart Service]
        Checkout[Checkout Service]
    end

    subgraph inventory_domain [Strict consistency boundary]
        Inventory[Inventory Service]
        InvStore[(Inventory Store)]
    end

    subgraph payments_domain [Decoupled - lag must not block storefront]
        OrderQueue[Order Queue]
        OrderProcessor[Order Processor]
        PaymentGateway[Payment Gateway]
        Fulfillment[Fulfillment]
    end

    Users --> API
    API --> Catalog
    API --> Cart
    API --> Checkout
    Checkout --> Inventory
    Inventory --> InvStore
    Checkout -->|"Reserve + idempotency key"| OrderQueue
    OrderQueue --> OrderProcessor
    OrderProcessor --> PaymentGateway
    OrderProcessor --> Fulfillment
    OrderProcessor -->|"Confirm or release"| Inventory
```



### 2.1 Component Roles (requirements-driven)

- **Product Catalog Service**  
Serves browse and **real-time availability**. Availability comes from the same authority as inventory (see below); catalog can cache non-availability data (e.g. product metadata) but “check real-time availability” implies reading from the strict-consistency source or a synchronous check at read time.
- **Cart Service**  
Manages **transient** state only. No requirement for strong consistency with inventory until checkout; can use cache/session storage with TTL. No oversell risk at cart stage.
- **Inventory Service**  
Single authority for stock. **Exactly-once deduction** and **strict consistency** imply:
  - All deductions and availability checks go through this service.
  - Deductions are serialized (e.g. single writer, or consensus) so that 100k concurrent requests for 1k units result in exactly 1k successful deductions.
- **Checkout Service**  
Orchestrates: validate cart, **reserve** inventory (strict path), then enqueue order with an **idempotency key** so that retries do not double-charge (idempotency requirement). It does **not** wait on payment gateway success for the HTTP response, so payment lag does not take down the storefront (high availability).
- **Order Queue + Order Processor**  
Decouple “order accepted” from “payment and fulfillment”. Storefront returns “order accepted” after reserve + enqueue; payment and fulfillment run asynchronously. If payment is slow or down, storefront stays up; processor retries with same idempotency key (no double charge).
- **Payment Gateway**  
External; called by Order Processor with idempotency key so that retries do not charge twice.
- **Fulfillment**  
Post-payment; triggered after successful payment; “transition to fulfillment” is satisfied by this step.

---

## 3. Critical Design Choices, Evidence, and Tradeoffs

### 3.1 Inventory: strict consistency and exactly-once at 100k concurrent requests

- **Requirement**: Strict consistency; cannot sell 101 if you have 100; exactly-once deduction.
- **Implication**: Allocate and deduct in one place; no eventual consistency for stock.

**Recommended approach: reserve-then-confirm with a single source of truth**

- **Reserve**: At checkout, inventory service performs a **conditional decrement** (e.g. “decrement by 1 if current value ≥ 1”) in a single atomic operation (e.g. single DB row update or compare-and-swap). Success → create reservation (e.g. order ID + quantity); failure → “sold out”.
- **Confirm or release**: Order processor confirms reservation on successful payment (finalize deduction); on payment failure or timeout, release reservation (increment back).

**Evidence**: Conditional decrement (e.g. `UPDATE inventory SET qty = qty - 1 WHERE id = ? AND qty >= 1`) is a standard way to get exactly-once deduction in SQL; single row (or single partition) avoids distributed consensus for the hot path. Reserve-then-confirm is a common e‑commerce pattern to avoid overselling while allowing async payment.

**Tradeoffs**:

- **Single-writer / single row**: Throughput is limited by one row or one partition. For “1,000 units at the same second”, 1k successful operations per second on one row is at the edge of what a single node can do; sharding by product or pre-partitioning (e.g. 1k “slots”) can spread load if needed. Recommendation stays: one strict-consistency authority (single product or sharded by product), no eventual consistency.
- **Reserve timeout**: Reservations must have a TTL; expired reserves are released. This adds complexity but is necessary so that abandoned checkouts do not hold stock forever.

---

### 3.2 High availability: storefront up when payment gateway is lagging

- **Requirement**: Storefront must stay up even if payment gateway is lagging.
- **Implication**: Storefront must not **synchronously** depend on payment gateway for the user-facing response.

**Recommended approach: asynchronous payment**

- Checkout flow: validate cart → reserve inventory → enqueue order (with idempotency key) → return “Order accepted” to the user.
- A separate Order Processor consumes the queue, calls payment gateway, then confirms or releases inventory and triggers fulfillment. Payment latency or outages affect the processor, not the HTTP path of the storefront.

**Evidence**: Decoupling request handling from external service calls via queues is a standard HA pattern (e.g. “stability patterns”, circuit breakers, and async processing in resilience engineering). The requirement explicitly calls out “payment gateway lagging”, so decoupling is directly aligned.

**Tradeoffs**:

- **User experience**: User sees “Order accepted” before payment is confirmed. Requirement does not ask for “synchronous payment confirmation on the same request”; if that were required later, it would be a different tradeoff (e.g. polling or WebSocket for status).
- **Temporary oversell risk on reserve**: If many users get reserves and payment is slow, you could have more reserves than units. Mitigation: reserve only what you have (atomic decrement); release on failure; optional limit on “pending” reserves per SKU so that not all 1k units are reserved with no payments completing.

---

### 3.3 Idempotency: retrying payment must not charge twice

- **Requirement**: Re-trying a payment must not charge the user twice.
- **Implication**: Every payment attempt must be tied to a stable key; duplicate attempts with the same key must be detected and not sent to the gateway again (or gateway must be called with same idempotency key).

**Recommended approach: client- or system-generated idempotency key**

- Each checkout attempt gets a unique idempotency key (e.g. client sends it, or server generates one per “checkout session” and returns it). Order is enqueued with this key.
- Order Processor: before calling payment gateway, check if this idempotency key already succeeded; if yes, skip payment and only re-apply side effects (e.g. confirm reservation, trigger fulfillment) if needed. When calling the gateway, pass the same idempotency key so the gateway can deduplicate.

**Evidence**: Idempotency keys are the standard (e.g. Stripe, many payment APIs) to make payment retries safe. Storing “key → outcome” in a durable store (DB or consistent cache) is the usual implementation.

**Tradeoffs**:

- **Key scope**: Per checkout attempt is sufficient for “retry must not charge twice”. Key lifetime and cleanup (e.g. 24h) are operational details not specified in the requirements.

---

## 4. Data Flow (critical path)

1. **Browse / check availability**: Catalog (and availability) → read from Inventory Service or a real-time availability view fed by it (no eventual consistency for “in stock”).
2. **Cart**: Cart Service maintains transient state; no inventory deduction.
3. **Checkout**: Checkout Service → Inventory Service (reserve via atomic decrement) → on success, enqueue order with idempotency key → return 202 Accepted (or equivalent).
4. **Order Processor**: Dequeue → if idempotency key already processed, skip payment; else call Payment Gateway with idempotency key → on success, confirm reservation and trigger Fulfillment; on failure/timeout, release reservation.

---

## 5. What is explicitly out of scope (no assumptions)

- Specific technology (DB, language, queue implementation): not in requirements.
- Auth, multi-tenancy, multiple products: not in requirements; design focuses on one flash-sale item and the stated scale.
- “Real-time” for catalog beyond “check real-time availability”: interpreted as “availability check is consistent with inventory”; no assumption on WebSocket or push.
- Fulfillment details: only “transition to fulfillment” is required; no internal design specified.

---

## 6. Summary


| Requirement                      | Architectural response                                                                                                    |
| -------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| Strict consistency / no oversell | Single inventory authority; atomic reserve (conditional decrement); reserve-then-confirm with release on payment failure. |
| High availability vs payment lag | Async order processing via queue; storefront returns after reserve + enqueue; payment runs in Order Processor.            |
| Idempotency                      | Idempotency key per checkout; Order Processor and Payment Gateway use it to avoid double charge.                          |
| Real-time availability           | Availability read from same inventory authority (or synchronous check).                                                   |
| Transient cart                   | Dedicated Cart Service; cache/session storage; no strict consistency with inventory until checkout.                       |
| Order processing                 | Checkout orchestrates reserve + enqueue; Order Processor handles payment and fulfillment.                                 |


This plan stays within the four functional and three non-functional requirements, uses reserve-then-confirm and async payment with idempotency as the main mechanisms, and documents tradeoffs (single-writer throughput, reserve timeout, async UX) and evidence (atomic SQL updates, decoupling for HA, idempotency keys) without introducing unstated assumptions.