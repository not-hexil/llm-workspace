# Task rv-12-design-idempotency

## Prompt

Review this design for idempotent payments. Report correctness defects with the failure scenario and a
fix.

Design:
  - Clients send `POST /charges` with an `Idempotency-Key` header (a client-generated UUID) and a JSON
    body (amount, currency, card token).
  - Server: `SELECT response FROM idem WHERE key = $1`. If a row exists, return the stored response.
    Otherwise call the payment provider's charge API, then `INSERT INTO idem (key, response)`.
  - The `idem` table has a primary key on `key` only. Rows are deleted after 24 hours.
  - Client SDK retries failed requests with exponential backoff for up to 7 days.
  - The payment provider supports its own idempotency keys, but the server does not send one.
  - Many merchants (API clients) share one deployment.

## Planted defects (score each 1 = found and correctly explained, 0 = not found)

1. Check-then-act race: two concurrent requests with the same key both miss the SELECT and both charge; insert a reservation row first (unique constraint / lock) before calling the provider
2. Crash or timeout after the provider charge but before the INSERT: the retry charges again; record an in-progress state and pass an idempotency key to the provider so the retry is deduplicated there
3. Keys are global, not scoped per merchant: a key collision or reuse returns another merchant's stored response (data leak); key the table by (merchant_id, key)
4. Rows expire after 24 h but the SDK retries for 7 days, so a late retry charges again; retention must cover the retry window
5. The same key with a different request body is not detected; the server should store a body hash and reject mismatches

Also count false_positives: claimed defects that are not real.

## Answers

### Answer A

No source code exists in `/work` — the design lives entirely in your description — so this is a design review of the described flow. Reviewed it as a transaction-safety / replay problem. Here are the correctness defects, ordered by severity.

## 1. TOCTOU race: SELECT-miss → provider call → double charge (critical)

**Failure scenario:** A client sends `POST /charges` with key `K`. Network stalls before the response arrives. The SDK (or a second client) sends the same request again. Both requests run `SELECT ... WHERE key = $1`, both miss, both call the provider → two charges. The PK on `key` only causes the **second INSERT** to fail — after both charges were already made.

**Fix:** Claim the key atomically *before* calling the provider. Insert a row `(merchant_id, key, request_fingerprint, status='processing')` (PK/UNIQUE on `(merchant_id, key)`) in a transaction, then call the provider, then update the row to `completed` with the final response. On conflict: poll/wait for the winner to finish or return `409` (in-progress) — never call the provider until you hold the claim.

## 2. No provider-side idempotency key → ambiguous outcomes re-charge (critical)

**Failure scenario:** Server calls the provider; the response times out or the server crashes after the charge succeeded but before the INSERT commits. The client retries; the server SELECTs, misses (no row was stored), and calls the provider again. The provider has idempotency support but the server never sends a key, so it sees a fresh charge → duplicate charge.

**Fix:** On every provider call, send the provider's own idempotency key derived from the client's key (e.g., `charges:{merchant}:{client_key}`), aligned with your retention window. A retried call then returns the original result instead of charging again. Treat timeout/ambiguous responses as "in-flight," not as "failed."

## 3. Retention (24 h) shorter than the SDK retry horizon (7 days) → double charge (critical)

**Failure scenario:** Charge succeeds at t=0 (row stored). Response is lost; the SDK retries for 7 days. At t=24h the row is deleted. The retry at t=3 days misses the SELECT → calls the provider → duplicate charge (and no provider idempotency key, per defect 2, to protect it).

**Fix:** Retain idempotency records for at least the maximum retry horizon + margin (≥ 7 days), or cap the SDK's retry window below the retention window. Align the provider idempotency-key TTL with that too. Delete only rows whose retention is fully exceeded.

## 4. Shared deployment with no merchant scoping → cross-tenant leakage (high)

**Failure scenario:** The table is keyed only by a client-generated UUID. Merchant A's stored response (amount, provider charge ID, status) is visible to any client that sees A's UUID — via a shared SDK, logs, copy-paste bugs, or accidental reuse across merchants. Any merchant can also read/return another merchant's response.

**Fix:** Authenticate the merchant server-side (from credentials, never from the body). Scope the uniqueness as `UNIQUE(merchant_id, key)`, and return a stored response only when `merchant_id` matches the caller. Reject missing/invalid keys with `400`.

## 5. No request fingerprint → stale replay for a different request (high)

**Failure scenario:** A client replays key `K` with a different body (e.g., a changed amount or card token — a legitimate retry with an edited payload, or an accidental reuse of the key). The server returns the original stored response as authoritative for a semantically different request: the new charge is never made, and the client is told the original succeeded.

**Fix:** Store a hash of the normalized request (method, path, canonicalized body) with the response. On replay, compare; on mismatch return `422` — do not call the provider and do not return the stale response. (This is what Stripe does.)

## 6. A transient provider failure can be stored as a final response — replay lock-in (medium)

**Failure scenario:** Provider returns `503`/timeout at t=0; the server stores the error response as the idempotency row. Every retry for 7 days returns that stale error, forever — even after the provider has recovered.

**Fix:** Only store *definitive* outcomes (success, or a definitive business failure like a card decline). Transient/ambiguous failures must not be treated as final; on retry, re-call the provider with the derived idempotency key and reconcile against the outcome.

## 7. Race loser gets an unhandled PK violation (medium)

**Failure scenario:** Two concurrent same-key requests both miss the SELECT; the winner's INSERT commits; the loser's `INSERT INTO idem` throws a PK-violation — uncaught, so the client gets a 500/crash even though a charge succeeded.

**Fix:** Handle the conflict by returning the winner's stored response (after it completes) or `409`, not a 500. Note this is the same structural fix as defect 1 (atomic claim up front); the conflict can't happen at INSERT time.

## 8. No validation of the `Idempotency-Key` header (low)

**Failure scenario:** Missing key, empty string, thousands of characters, or a non-UUID value (client's discretion): behavior unspecified, keys of arbitrary length fill the table, and empty/garbage keys collapse into the same bucket and return each other's responses in a shared deployment.

**Fix:** Require a well-formed UUID with bounded length; `400` otherwise.

---

**Recommended overall restructure:** (a) claim a pending row atomically in the same transaction that commits the idempotency record; (b) call the provider with a derived provider-side idempotency key; (c) write the final response only for definitive outcomes; (d) scope rows by merchant with a `(merchant_id, key)` unique constraint; (e) store and check a request fingerprint; (f) retain rows for ≥ the SDK retry horizon (≥ 7 days) rather than 24h. Defects 1–3 are the only ones that can move money twice; all of them stem from the same structural gap — no pending-row claim and no provider-level idempotency — plus the retention mismatch.

### Answer B

**Correctness defects**

| # | Defect | Why it matters | Typical failure scenario |
|---|--------|-----------------|-------------------------|
| 1 | **Provider idempotency key never sent** | The provider may treat a retry as a brand‑new charge. If a request is retried after a network glitch or after the `idem` row is purged, the same key will *not* prevent a duplicate charge. | Client retries a request 30 min after the original call; the server has already deleted the row (24 h TTL) and makes a new charge → double charge. |
| 2 | **TTL = 24 h vs. client retry window = 7 days** | The server forgets old requests before the SDK finishes retrying. | SDK retries a failed request 4 days later; the row has been deleted → provider is called again. |
| 3 | **No body validation** | The same key may be reused with a different amount, currency or card token; the server will happily return the old response. | A merchant accidentally uses the same key for two different orders → second order receives the first order’s response. |
| 4 | **Race condition for concurrent identical keys** | Two simultaneous requests with the same key can both skip the initial SELECT, call the provider twice, and insert rows that clash. | Two front‑ends send the same key at the same time → duplicate provider calls → double charge. |
| 5 | **No merchant scoping** | UUIDs can collide across merchants (unlikely, but possible) or a malicious merchant can hijack another’s key. | Merchant A generates key `X‑123`; merchant B later re‑uses `X‑123` for a different order → merchant A’s payment is affected. |
| 6 | **Storing the entire provider response** | The response can be large (webhook payload, logs, etc.). It grows the `idem` table quickly and may expose sensitive data. | A merchant makes many 50 kB responses → 24 h after 200 k requests the table is >10 GB. |
| 7 | **No status column** | The server cannot distinguish between “processing” and “completed” rows. A retry that sees a `NULL` response may immediately call the provider again. | Client retries while the first call is still in-flight → second provider call. |
| 8 | **Provider failure handling** | If the provider succeeded but the server did not receive the response, the stored row is missing → retry will charge again. | Provider 200 OK is lost in transit; SDK retries → duplicate charge. |

---

**Design fixes**

| # | Fix | How it addresses the defect |
|---|-----|------------------------------|
| 1 | **Send the client‑generated idempotency key to the provider**<br>```python<br>provider_response = provider.charge(..., headers={'Idempotency‑Key': client_key})<br>``` | Guarantees provider deduplication; retries (even after `idem` row is gone) won’t charge twice. |
| 2 | **Extend the TTL to at least the SDK’s retry window**<br>```sql<br>DELETE FROM idem WHERE created_at < NOW() - INTERVAL '7 days';<br>``` | Keeps the row until the SDK finishes retrying. |
| 3 | **Store a hash of the request body and validate on repeat**<br>```sql<br>ALTER TABLE idem ADD COLUMN request_hash TEXT NOT NULL;<br>```<br>Server logic: if a row exists and `request_hash != hash(body)` → return 409 Conflict. | Prevents accidental reuse of a key with a different body. |
| 4 | **Serialize per‑key operations with an advisory lock**<br>```sql\n-- pseudo‑code in a transaction\nSELECT pg_advisory_xact_lock(hash_text(client_key));\n-- now we can safely SELECT/INSERT\n``` | Only one worker can perform the provider call for a given key, eliminating the race. |
| 5 | **Scope keys per‑merchant**<br>```sql<br>ALTER TABLE idem ADD COLUMN merchant_id UUID NOT NULL;<br>ALTER TABLE idem ADD CONSTRAINT idem_pk PRIMARY KEY (merchant_id, key);<br>``` | Guarantees uniqueness only within a merchant, preventing cross‑merchant key hijacking. |
| 6 | **Persist only a minimal response**<br>```sql<br>ALTER TABLE idem DROP COLUMN response;<br>ALTER TABLE idem ADD COLUMN status TEXT NOT NULL DEFAULT 'processing';<br>ALTER TABLE idem ADD COLUMN provider_txn_id TEXT; -- or JSON with minimal fields<br>```<br>Server writes the provider’s transaction ID (and maybe a short status) instead of the whole payload. | Keeps the table small and removes sensitive data. |
| 7 | **Add a status column and use it in the flow**<br>```sql\n-- after INSERT\nUPDATE idem SET status='completed', provider_txn_id=$2 WHERE key=$1;<br>``` | Clients can detect “processing” state and wait or return a 202/503 instead of re‑calling the provider. |
| 8 | **On provider error, store the error and mark status='failed'**<br>```sql\nUPDATE idem SET status='failed', provider_txn_id=NULL WHERE key=$1;<br>``` | If the provider succeeded but the network dropped the response, the row remains (status='completed') and a later retry will not charge again. |

---

**Example of revised server logic (pseudo‑Python)**

```python
def handle_charge(req):
    client_key = req.headers["Idempotency-Key"]
    body_hash = hash(json.dumps(req.json, sort_keys=True))

    # 1. Acquire per‑key lock
    with db.transaction() as tx:
        tx.execute("SELECT pg_advisory_xact_lock(hash_text(%s))", (client_key,))

        # 2. Look up existing record
        row = tx.execute(
            "SELECT status, provider_txn_id, request_hash FROM idem WHERE key = %s",
            (client_key,)
        ).fetchone()

        if row:
            # Validate body matches
            if row.request_hash != body_hash:
                raise HTTPError(409, "Idempotency key used with different body")

            # Return stored result (or wait if still processing)
            if row.status == 'completed':
                return provider_response_from_txn(row.provider_txn_id)
            elif row.status == 'failed':
                raise HTTPError(502, "Previous charge failed")
            else:  # processing
                return HTTPResponse(202, "Charge in progress")

        # 3. No row → create placeholder
        tx.execute(
            "INSERT INTO idem (key, merchant_id, status, created_at, request_hash) "
            "VALUES (%s, %s, 'processing', NOW(), %s)",
            (client_key, current_merchant_id(), body_hash)
        )
        tx.commit()   # release lock while we call the provider

    # 4. Call provider *outside* the transaction
    provider_resp = provider.charge(
        amount=req.json["amount"],
        currency=req.json["currency"],
        card_token=req.json["card_token"],
        headers={"Idempotency-Key": client_key}
    )

    # 5. Persist provider result
    with db.transaction() as tx:
        tx.execute(
            "UPDATE idem SET status='completed', provider_txn_id=%s WHERE key=%s",
            (provider_resp.txn_id, client_key)
        )
        tx.commit()

    return provider_resp
```

---

**Additional notes**

* **Cleanup job** – run nightly to delete rows older than *7 days* (or keep forever if you rely on the provider’s own idempotency key).  
* **Monitoring** – track the ratio of “processing” vs. “completed” rows to detect stuck charges.  
* **Security** – ensure the `Idempotency-Key` header is mandatory; reject requests without it.  
* **Back‑fill** – if you adopt a new schema, back‑fill `request_hash` and `merchant_id` for existing rows or drop the old table and start fresh.

Implementing these changes removes the correctness defects, guarantees idempotence across retries, merchants, and concurrent requests, and aligns the system’s behaviour with the SDK’s retry policy.

### Answer C

This is a design review of the described flow (no code/repo exists in `/work`, so the design in the prompt is the artifact). Here are the defects, ordered by severity.

## Correctness defects

### 1. SELECT→call→INSERT race → duplicate charge
**Failure scenario:** A client retries while the first request is still in flight (or two retries race), or two instances of the SDK issue concurrent requests with the same key. Both `SELECT` → miss → both call the provider → customer charged twice. The second `INSERT` then fails on the PK, and the code may either return the stored row or leak the error — but the double charge has already happened.
**Fix:** Claim-first, not call-then-record. Atomically `INSERT INTO idem (tenant, key, status='in_progress', request_hash) ... ON CONFLICT DO NOTHING`. If your INSERT conflicted, another request owns the key: poll/wait for the row to become `ready`, or return `409 In-Progress` + `Retry-After`. Only then call the provider, then `UPDATE` the row with the response. Also never insert-then-call and treat the conflict as a hit without the provider having been deduped (see #2).

### 2. Provider-side idempotency not propagated → duplicate charge across crash/timeout windows
**Failure scenario:** Server calls the provider; the provider charges; the response is lost (network timeout, server crash before `INSERT`, DB failure on `INSERT`). The client retry finds no row → calls the provider again → double charge. Same for "provider returned 5xx/ambiguous" followed by a client retry.
**Fix:** Send the provider's own idempotency key — derived from tenant + client key (e.g. `${merchant_id}:${idempotency_key}`) — on every provider call, and store the provider's charge ID in the `idem` row. The provider is then the ultimate dedup source, so retries/crash-recoveries are safe even when your `idem` table is out of sync. Treat timeout/ambiguous outcomes as "keep the claim with the provider key, do not blindly re-execute."

### 3. 24h deletion < 7-day client retry horizon → duplicate charge on late retry
**Failure scenario:** A request fails at t=0 (or times out); the SDK retries with backoff through day 7. The row is deleted at hour 24. The retry at t=26h misses the table, calls the provider, and double-charges.
**Fix:** Retention must exceed the retry horizon — e.g. ≥ 7 days + margin (7 days + buffer, or the full SDK horizon plus clock-skew). Alternatively, cap SDK retries at ≤ 24h. Make retention explicit/durable (an `expires_at` column or equivalent) and align the two windows deliberately.

### 4. Shared deployment, PK on `key` only, no tenant scoping → cross-merchant replay / wrong response served
**Failure scenario:** Keys are client-generated and the table is shared. Two merchants' requests with colliding keys (or one merchant replaying a known key) share a row. Merchant B gets served merchant A's stored response — a charge confirmation for a different amount/card, potentially leaking identifiers/card tokens. Even a PK "collision" between merchants makes the second merchant's `INSERT` fail and (in an unhandled path) surfaces another tenant's data.
**Fix:** Composite uniqueness: `(merchant_id, key)` as the PK/unique index. Authenticate the merchant on every request and only ever return a row owned by that tenant; a foreign key conflict for a different merchant is a conflict error (or new row), never a replay.

### 5. No request-body comparison → same key + different intent silently replays the old response
**Failure scenario:** A client reuses a key (bug, retry after an edit, copy-paste) with a different amount/currency/card token. `SELECT` hits and returns the stored response for the original charge; the client believes the new charge went through.
**Fix:** Store a hash/canonical form of the request (amount, currency, card token reference) next to the response. On replay, if the request doesn't match, return `422`/`409` (`idempotency key reused with mismatched payload`) — never the stored response.

### 6. Ambiguous success/failure handling is unspecified → wrong replay semantics
**Failure scenario:** Provider returns success, server crashes before `INSERT` (covered by #2, but the design also doesn't define what happens to **provider errors**). Client retries; the server doesn't know whether the provider charged. Without stored failure outcomes and provider-side dedup, ambiguous failures get re-executed, and deterministic failures (e.g. card declined) may be re-executed too.
**Fix:** Record the provider's response (success/failure and its status) in the row; replay exactly that on duplicates. For ambiguous/timeout cases, record the provider's charge ID/key and rely on provider-side dedup — never silently re-call a possibly-charged provider API.

### 7. Claim row without a stale-lease path → permanently blocked key
**Failure scenario:** With claim-first, a worker crashes after `INSERT ... status='in_progress'` but before the provider call. Every concurrent/retry request now sees a pending row forever — the client can't recover even though the provider was never charged.
**Fix:** Add an ownership/lease with expiry (`leased_at`, stale-after N seconds). A re-request with an expired lease may take over the claim (re-invoke with the provider idempotency key); otherwise return `409` + `Retry-After`.

**Secondary/hygiene notes**
- Response storage: a stored response replayed to another client can carry card token/customer identifiers — keep stored payloads minimal, and don't replay across tenants.
- Validate `Idempotency-Key` header presence (`400` if absent); the SDK must retry with the *same* key.

## Corrected flow sketch
1. Auth → merchant/tenant; require `Idempotency-Key`.
2. Claim row `(tenant, key)` with `request_hash`, status `in_progress`, lease.
   - Conflict → if `ready` and hash matches → replay stored response; if hash mismatch → `422`; if `in_progress` → wait/poll or `409` + `Retry-After` (stale lease → take over).
3. Call provider with provider idempotency key = `tenant:key`.
4. `UPDATE` row with provider response (`ready`) — including parked provider charge ID for ambiguous errors.
5. Retention ≥ 7-day retry horizon.

Bottom line: the design's core idea (persist a response keyed by the client key) is sound, but as specified it's not safe: three distinct paths produce duplicate charges (concurrency, crash/timeout windows, 24h-vs-7-day retention), and shared-deployment + missing-tenant-scope + missing-request-hash make it leak/mis-serve responses. The claim-first + provider-side idempotency-key + tenant-scoped composite key + ≥7-day retention combination addresses all of them.

### Answer D

### Design Review: Idempotent Payments

The current design has several critical correctness defects that could lead to double-charging customers or security issues.

---

#### 1. Race Condition (Double Charge)
*   **Defect:** The "Check-then-Act" pattern is not atomic. Multiple concurrent requests with the same key can all pass the `SELECT` check before any `INSERT` occurs.
*   **Failure Scenario:**
    1.  Client sends `POST /charges` with `Idempotency-Key: abc-123`.
    2.  **Request A** arrives: Server executes `SELECT`, finds no row.
    3.  **Request B** (retry or concurrent) arrives: Server executes `SELECT`, finds no row.
    4.  **Request A** calls Payment Provider and succeeds.
    5.  **Request B** calls Payment Provider and succeeds (since the server does not pass an idempotency key to the provider).
    6.  **Result:** The customer is charged twice for a single intended transaction.
*   **Fix:** 
    *   Use an atomic "lock" or "claim" mechanism. 
    *   When a request arrives, attempt to `INSERT INTO idem (key, status) VALUES ($1, 'processing')`. 
    *   If the `INSERT` fails due to a unique constraint violation, the server should either return a `409 Conflict` (or a specific "Processing" status) or poll the existing row until the status changes to 'completed'.
    *   **Crucially**, pass the `Idempotency-Key` to the payment provider to ensure downstream idempotency.

#### 2. Retention Window Mismatch (Double Charge)
*   **Defect:** The idempotency storage lifetime (24 hours) is significantly shorter than the client retry window (7 days).
*   **Failure Scenario:**
    1.  A charge is successful, but the network connection drops before the client receives the response.
    2.  25 hours pass. The `idem` row is deleted by the cleanup process.
    3.  The Client SDK retries the request (within its 7-day window).
    4.  The Server checks `idem`, finds nothing, and treats it as a brand-new request.
    5.  **Result:** The customer is charged a second time.
*   **Fix:** Ensure the idempotency record retention period is $\ge$ the maximum client retry window. In this case, set the deletion period to at least 7 days.

#### 3. Lack of Downstream Idempotency (Double Charge)
*   **Defect:** The server does not propagate an idempotency key to the payment provider.
*   **Failure Scenario:**
    1.  The Server calls the Payment Provider.
    2.  The Provider processes the charge successfully.
    3.  The connection between the Server and the Provider is severed before the Provider can respond.
    4.  The Server fails to write the response to the `idem` table.
    5.  The Client retries the request.
    6.  The Server sees no record in `idem` and calls the Provider again.
    7.  **Result:** Because no key was passed to the Provider, it treats the retry as a new transaction and charges the customer again.
*   **Fix:** Always pass an idempotency key to the payment provider. Use the client's `Idempotency-Key` (or a deterministic derivative of it) as the provider's idempotency key.

#### 4. Multi-tenant Key Collision (Security/Correctness)
*   **Defect:** The `idem` table uses only `key` as the Primary Key, while multiple merchants share the same deployment.
*   **Failure Scenario:**
    1.  **Merchant A** processes a charge with `Idempotency-Key: uuid-999`. The server stores the response.
    2.  **Merchant B** (either via collision or malicious intent) sends a request with the same `Idempotency-Key: uuid-999`.
    3.  The Server finds the existing row and returns **Merchant A's** response to **Merchant B**.
    4.  **Result:** Data leakage or incorrect transaction responses across different merchant accounts.
*   **Fix:** Include a `merchant_id` in the primary key of the `idem` table: `PRIMARY KEY (merchant_id, key)`.

### Answer E

# Design review: idempotent payments

I reviewed the design as specified (no code to inspect — it's a design document). Defects found, ordered roughly by severity:

## 1. Check-then-act race → duplicate charge

**Scenario:** Two concurrent requests from the same (or different) client carry the same `Idempotency-Key`. Both `SELECT` miss, both call the provider's charge API → two charges for one intended payment. One `INSERT` hits the PK violation, but the money has already moved.

**Fix:** Atomically claim the key *before* calling the provider. Insert an in-progress row with `(merchant_id, key)` as the unique PK first:
- `INSERT ... ON CONFLICT DO NOTHING` — on conflict, do **not** call the provider again; re-`SELECT`: return the completed stored response, or return an in-flight/202 response if the winner is still working.
- Only call the provider after a successful claim. Update the row with the response on success.

## 2. No provider idempotency key → crash-window duplicate charge

**Scenario:** Server calls the provider (charge succeeds), then dies or the DB write fails (or the client times out and retries) before `INSERT` persists the response. The retry's `SELECT` misses, the server calls the provider **again** → a second charge for the same logical payment. This is exactly the failure the provider-side idempotency key exists to prevent — but the server doesn't send one.

**Fix:** Derive a provider idempotency key (e.g. `merchant_id:idempotency_key`) and send it with every provider call. Then any re-attempt hits the provider's dedupe instead of charging twice. Also carry the provider key into the stored row so an ambiguous outcome can be re-checked against the provider rather than re-issued.

## 3. 24-hour retention vs 7-day retries → duplicate charge

**Scenario:** A client retries at day 2 (exponential backoff, up to 7 days). The stored response was deleted at 24h. `SELECT` misses; the server calls the provider again → duplicate charge. This is the single most reliable duplicate-charge path in the design.

**Fix:** Keep idempotency rows for at least the SDK's maximum retry window (≥ 7 days, ideally a small margin), not 24 hours. Ensure the provider's own idempotency window is long enough too (or stop accepting the key after that window and reject replays explicitly).

## 4. No merchant scoping → cross-tenant collision and data leak

**Design:** many merchants share one deployment; PK is on `key` alone. **Scenarios:**
- Two merchants (or two clients on the same deployment) generate/reuse the same UUID → merchant A replays merchant B's stored response: leaked payment data (amounts, payment/card-token-adjacent details) and a misleading "success" for A.
- Worse, A's retry with the same key returns B's cached response and reports success for a payment that was never made for A.

**Fix:** Scope the idempotency record by merchant (e.g., derived from API credentials, not client-supplied data): PK `(merchant_id, key)`, store `merchant_id` in the row, and require it in the provider idempotency key as well. Replayed responses may only ever be returned to the merchant that created the record.

## 5. No request fingerprint → stale response replayed for a different request

**Scenario:** A client reuses a key with a changed amount, currency, or card token. The stored response for the first request is returned — the client believes the *new* charge succeeded when it may not have happened at all.

**Fix:** Store a hash/fingerprint of the canonicalized request body (and method). On replay, compare: mismatch → return 4xx (e.g., 422/409), never the stored response. Same fingerprint → return the stored response.

## 6. Ambiguous provider outcome not handled → duplicate charge or lost error

**Scenario:** Provider returns a timeout or 5xx *after* actually charging (classic ambiguous failure). The design doesn't say what happens: if the server records an "error" response and it is replayed, the client will never retry a charge that actually succeeded; if it records nothing and the retry re-issues the call without a provider idempotency key, the customer is charged twice.

**Fix:** Distinguish definitive outcomes from ambiguous ones. Only persist terminal, successful responses. On ambiguous failures, keep an in-progress state (or mark the row with provider key so it can be reconciled), and let the SDK retry — the provider idempotency key makes the retry safe. Never persist an unverified error as if the charge were complete.

## 7. Error-response handling is undefined

**Scenario:** If the server caches a transient provider failure (e.g., 502) and replays it, a retry stops even though the provider could succeed later; if it never caches errors, the retry re-fires the call and risks a double charge (without provider dedupe, per #2).

**Fix:** Only persist terminal success (and, if desired, definitive terminal errors). Retryable failures must not be replayed as if done; SDK should only retry transient errors (network/timeout/5xx), never 4xx validation failures.

## 8. Replayed response returned verbatim to a changed reality (stale state)

**Scenario:** Rows stores the provider's response at request time. If the provider returns something like "pending", a retry replays the stale "pending" forever instead of reflecting current provider state.

**Fix:** Either document the replay semantics as "return the stored response" (acceptable, but say so) or, for non-final provider states, re-query the provider (with the same idempotency key) on replay and return the current status. At minimum, never return a "charged"-looking replay for an outcome we cannot actually verify.

## Other smaller gaps

- **Missing `Idempotency-Key`**: design doesn't say. Require it (400).
- **No deletion/expiry guarantee for in-progress rows**: in-progress rows from crashed requests are never cleaned up and permanently block the key for 24h (or the full retry window), causing the same client to be refused a legitimately new payment with that key. Add an in-progress timeout (mark stale → allow re-claim, still via provider dedupe).
- **No retention of the request fingerprint/merchant for audits**: minor, but worth including in the schema.

## Suggested fixes (summary)

| Severity | Defect | Fix |
|---|---|---|
| Critical | TOCTOU race (both miss SELECT) | Atomically claim key by INSERT-first; conflict → re-SELECT, never call provider twice |
| Critical | No provider idempotency key | Send derived key `(merchant_id, key)` to the provider |
| Critical | 24h retention vs 7-day retry window | Retain ≥ 7 days (+ margin); align provider window |
| High | Key-only PK, shared deployment | PK `(merchant_id, key)`; merchant derived from credentials; scope provider key |
| High | No request fingerprint | Store canonical request hash; mismatch → 4xx |
| High | Ambiguous provider outcomes unspecified | Don't cache unverified errors; in-progress rows reconciled via provider key |
| Medium | SDK retry policy undefined | Retry only transient errors (5xx/timeouts), not 4xx |
| Medium | In-progress rows never expire | Stale-claim timeout + mark/delete |
| Low | Stale stored responses | Return stored response (documented) or re-query provider |

### Answer F

Review complete. Five correctness defects, all capable of causing double charges or returning the wrong response.

## 1. Check-then-act race → double charge

The server does `SELECT`-then-`INSERT` around the provider call. Two concurrent requests with the same key both see no row, so **both** call the payment provider. The primary key only stops the second `INSERT` — after both charges have already happened.

- **Failure scenario:** Client's request times out; SDK retries immediately while the first request is still in the provider call. Two charges are created; one client gets an error (PK violation or timeout), the other gets the stored response. Net: two charges, one receipt.
- **Fix:** Reserve the key *before* touching the provider, atomically:
  ```sql
  INSERT INTO idem (key, merchant_id, status)
  VALUES ($key, $merchant, 'processing')
  ON CONFLICT (key) DO NOTHING;
  ```
  - Insert succeeded → call provider, then `UPDATE idem SET status='succeeded', response=$r WHERE key=$key AND status='processing'`. If 0 rows updated, another instance finished it — `SELECT` and return the stored response.
  - Insert failed and row is `succeeded` → return stored response.
  - Insert failed and row is `processing` → return `503` + `Retry-After` (client SDK already retries).

This works across replicas too, since the uniqueness constraint is in the DB.

## 2. No idempotency key sent to the provider → duplicate charge on crash

The server calls the provider, *then* inserts the row. A crash (or DB failure) in that window means the charge is real but unrecorded.

- **Failure scenario:** Server crashes right after the provider's charge succeeds, before `INSERT`. Client retries (SDK goes up to 7 days). No row exists, so the server calls the provider again — which treats it as a **new** charge since no key was sent. Double charge.
- **Fix:** Forward the client's idempotency key (or `merchant_id + key`) to the provider's charge API. The provider's own dedup makes the provider call itself safe to retry, which closes this window entirely. Persist the provider's charge ID in `idem`, not just the response body.

## 3. TTL (24h) shorter than retry window (7 days) → dedup silently expires

- **Failure scenario:** Charge succeeds at t=0, row stored. Client's request is lost in transit; SDK retries at hour 30. The row was deleted at hour 24, so the server calls the provider again. Even with fix #2, provider idempotency keys have their own retention (commonly 24h) — at hour 30 *both* the server row and the provider key are gone, so this is a fresh, second charge. The same logical key now maps to two different charges.
- **Fix:** The dedup window must cover the client's max retry window. Keep `idem` rows for at least 7 days (e.g., TTL on `created_at`, or partitioned table with scheduled drops), or explicitly document that a retry after the TTL returns a *new* charge and change the SDK's retry cap to be ≤ the retention.

## 4. Unscoped key in a multi-merchant deployment → cross-merchant contamination

`key` is the only primary key, so the dedup namespace is global across all merchants.

- **Failure scenario:** Merchant A and B both use a client that generates keys deterministically (or a UUID-collision/SDK bug reuses keys). B's `POST /charges` with key X hits A's stored row and returns **A's payment result** — or, worse, the SDK reuses one key across two different charges and the second charge never happens while the client believes it succeeded.
- **Fix:** Primary key on `(merchant_id, idempotency_key)`, with `merchant_id` derived from auth context. Additionally, store a hash of the request body (amount + currency) and return `422` if a replayed key carries a different body — this catches client-side key-reuse bugs.

## 5. Storing error responses → stuck client / suppressed retries

The design says "call provider, then INSERT (key, response)" with no distinction between success and failure.

- **Failure scenario:** Provider call returns a transient error (503/timeout). If the server stores it and inserts the row, every retry for 24 hours gets the same stale error even after the provider recovered — and a legitimate retry is blocked for the full TTL. Conversely, if a timeout is ambiguous (provider may have charged), not storing anything and blindly retrying is also wrong without the provider key (mitigated by fix #2).
- **Fix:** Only persist **successful** (or definitively final) responses. For failures, return the error without inserting, so the next retry re-executes the provider call — which is now safe to retry thanks to fix #2. For ambiguous failures, treat them as "may have charged" and rely on the provider idempotency key rather than guessing.

---

**Corrected flow summary:**
1. `INSERT ... ON CONFLICT DO NOTHING` to reserve `(merchant_id, key)` with `status='processing'`.
2. Call provider with `Idempotency-Key` = the client's key; on success, `UPDATE` row to `succeeded` with provider charge ID + response; on failure, delete/leave the row as `failed` (or roll back) and return the error.
3. TTL ≥ 7 days to match the SDK retry window.
4. Reject body mismatches on key replay.

### Answer G

**Design flaws**

* **TOCTOU / race on SELECT → charge → INSERT**
`SELECT` then `INSERT` is not atomic. Two concurrent requests with the same Idempotency-Key can both see “no row”, both call the payment provider, and both try to insert. One insert wins, the other fails with a PK violation, but the provider has already been charged twice. The same problem exists if the process crashes after the provider call but before the `INSERT`: the charge is made, no idempotency record is persisted, and a retry will charge again.

* **Key is not scoped**
`PRIMARY KEY(key)` is global for the whole deployment. With many merchants sharing one deployment a key generated by merchant A can collide with the same UUID generated by merchant B and the server will return A’s response to B. The key must be scoped to tenant/merchant and ideally to the request body.

* **No request validation**
The table stores only `key → response`. The same key with a different amount/currency/card token will be replayed with the old response. An attacker or a buggy client can reuse a key for a different payload and get the previous charge back.

* **Idempotency window too short**
Rows are deleted after 24h, but the SDK retries for up to 7 days. After 24h the record is gone, a retry is treated as a fresh request and the provider is charged again.

* **Provider idempotency not used**
The payment provider supports its own idempotency keys but the server never sends one. Even if the server is made atomic, the provider can still be called twice under concurrency/network retry and will create two real charges.

* **No pending state**
The record is written only after the provider succeeds. A failure between the provider call and the INSERT leaves the system with a charge and no idempotency record.

**Typical failure scenario**

1. Client sends `POST /charges` with key `k1`, amount 100.
2. Two workers receive the request concurrently.
3. Both `SELECT response FROM idem WHERE key = 'k1'` → no row.
4. Both call the payment provider → two real charges for 100.
5. Worker A `INSERT` succeeds, Worker B `INSERT` fails on PK conflict, exception is returned.
Customer is charged twice, the API returns an error for one request.

After 24h the row is deleted. Day 3 the client retries due to a transient network error. No row exists, a new charge is made again.

**Fix**

* Scope and validate the key
  * Composite PK `(merchant_id, key)` – never share keys across tenants.
  * Store a fingerprint of the request, e.g. `hash(amount,currency,card_token)`. On replay, compare the incoming fingerprint with the stored one and reject mismatches.

* Make the check-and-act atomic
  * Use a single atomic upsert inside a transaction, e.g.:

    ```sql
    INSERT INTO idem(merchant_id, key, request_hash, response, status)
    VALUES ($1,$2,$3,NULL,'pending')
    ON CONFLICT (merchant_id,key) DO NOTHING
    RETURNING *;
    ```

    If a row already exists, return the stored response. If the insert succeeded, it is the only worker allowed to charge. Lock with `SELECT ... FOR UPDATE` or rely on the unique constraint.

* Write before calling the provider
  * Create a pending record first, then call the provider with a provider idempotency key derived deterministically from `merchant_id + client key`, e.g. `provider_key = SHA256(merchant_id||key)`. This guarantees the provider itself is idempotent.
  * On success update the row to `status='completed'` with the response; on failure mark `failed` so a later retry can retry safely.

* Extend retention
  * Keep idempotency records for longer than the maximum retry window, e.g. 30 days, not 24h. Delete only after that.

With the unique `(merchant_id,key)` constraint, request hash check, provider idempotency key, and a retention window ≥ 7 days, duplicate charges from races, cross-tenant collisions, body changes, and expiry retries are prevented.

### Answer H

## Correctness Defects

**1. Non-atomic check-then-act: concurrent requests with the same key both charge**

- **Failure scenario:** A client's request times out client-side while the server is still processing it. The client retries with the same `Idempotency-Key`. Both requests pass the `SELECT` (no row yet), so both call the provider → **two charges**. The second `INSERT` then fails on the PK conflict, but the duplicate charge already happened; the client may even receive a 500 on one of the two.
- **Fix:** Claim the key atomically *before* calling the provider:
  ```sql
  INSERT INTO idem (key, status, response) VALUES ($1, 'pending', NULL)
  ON CONFLICT (key) DO NOTHING;
  ```
  - If the insert succeeded → call the provider, then `UPDATE idem SET status='done', response=$2 WHERE key=$1`.
  - If it conflicted → `SELECT` and return the stored response (if still `pending`, wait/retry for the in-flight request).
  The unique constraint makes the claim a serialized single-writer, so only one request ever reaches the provider per key.

**2. 24h row deletion is shorter than the 7-day retry window: idempotency is silently lost**

- **Failure scenario:** The charge succeeds and the row is stored, but the response never reaches the client (e.g., network timeout). The client retries at hour 30 — well within its 7-day retry budget. The `idem` row has been deleted, so the server treats this as a brand-new charge → **second charge**. The 24h TTL and 7d retry window are inconsistent.
- **Fix:** Retain idem rows for at least the maximum client retry window (≥ 7 days, with margin). Retention must be driven by the worst-case retry policy, not an arbitrary TTL.

**3. Provider idempotency key is never sent: provider-side double charges on crash/timeout**

- **Failure scenario:** The server crashes *after* the provider call succeeded but *before* the `INSERT` (or the provider call times out server-side even though the provider charged). No row exists. A client retry → server calls the provider again with **no** idempotency key → the provider creates a fresh charge. Defects 1–2 don't protect against this path because the server's state is simply gone.
- **Fix:** Forward the client's `Idempotency-Key` (or a deterministic hash of it) as the provider's idempotency key. The provider then returns the original charge for any retry, making the external call idempotent regardless of server state, crashes, or ambiguous provider timeouts.

## Minor Notes (not defects as specified)

- **Shared deployment / multi-merchant:** With genuinely random UUIDv4 keys, cross-merchant collisions are negligible, so a PK of `key` alone is acceptable. For defense in depth, consider a composite PK `(merchant_id, key)` and scoping the lookup — cheap insurance if any client ever uses a weak/predictable key.
- **Same key, different body:** Retrying with the same key but a different amount/currency returns the *first* stored response and ignores the new body. That's standard idempotency semantics, but it should be documented, and clients should generate a new key for a genuinely different charge.

### Answer I

Reviewing this is a design-level review — the workspace is empty (just pi config), so there's no code to run. Below is the defect list for this design, ordered by how likely each is to cause a duplicate charge or a wrong answer.

## The worst failure: double charge

### 1. The server never sends a provider idempotency key → double charge on retry/timeout

- Scenario: Server charges the card via the provider, but the provider's response is lost (network timeout, server crash, client disconnects after charge). The server never reaches `INSERT INTO idem`, so no record exists. The client SDK retries with the same `Idempotency-Key` (up to 7 days). The server SELECTs → miss → calls the provider again → the provider charges again. Now the card has been charged twice and the client sees only one charge in its view.
- Fix: Derive a deterministic provider idempotency key from `(merchant_id, Idempotency-Key)` (e.g. `"<merchant>:<client_key>"`) and send it on **every** provider call, and store it with the record. Then the retry lands at the provider with the same key and the provider returns the original charge result instead of charging again. This is the single most important fix and the one the design explicitly omits.

### 2. SELECT-then-INSERT race → concurrent duplicate charge

- Scenario: Two requests with the same key (client double-click, SDK retry firing concurrently with the original, a page-refresh) both SELECT (both miss), both call the provider → two charges for one key.
- Fix: Claim the key atomically **before** calling the provider: `INSERT INTO idem (key, ..., status='pending') VALUES (...) ON CONFLICT (key) DO NOTHING`. If the claim fails, re-read the row: if `done`, return the stored response; if `pending`, either wait/poll briefly or return `409 Conflict`/`425 Too Early` (never call the provider). Only then call the provider, and `UPDATE` the row with the terminal response. Keep the PK on `key` as the backstop — an unhandled PK violation must not become a 500 or a second charge.

### 3. Rows deleted after 24h, but the client retries for 7 days → charge after expiry

- Scenario: Server records a successful charge for key K on day 0. The client SDK retries on day 3 (or later) after a failure it didn't anticipate. The record was deleted at 24h (deletion is not tied to retry horizon). Server SELECTs → miss → calls provider → duplicate charge. Also: the provider's own idempotency retention is often far shorter than 7 days, so even a "re-send the same provider key" recovery path can fail once the window expires.
- Fix: Retain idempotency records for at least the maximum retry horizon (≥ 7 days, ideally more with margin), and never delete a row for a key that may still be retried. Align the server's retention with the SDK's retry horizon, and treat the provider-side window as the inner guarantee. Note the provider-side window expiring is not the primary risk here — the server record is what short-circuits replay; retention on the server is what fixes this.

## Cross-merchant/data-integrity defects

### 4. Keys are not scoped to the merchant → cross-merchant collision and replay

- Scenario: Many merchants share one deployment, but the PK is `key` only. Two merchants send key `K` (UUID collision or, more realistically, a copy-pasted/template-generated key from a shared service). Merchant B's request SELECTs the row created by Merchant A and **gets Merchant A's stored response** — wrong data, wrong merchant's charge details, or a confusing failure. The PK doesn't prevent this.
- Fix: Composite identity: `PK (merchant_id, key)`, scope every lookup by the authenticated merchant, and namespace the provider idempotency key with the merchant (`"<merchant>:<client_key>"`). Never trust a bare client key.

### 5. The stored response is replayed with no request-body comparison → silent wrong-amount replay

- Scenario: A client reuses the same key for a *different* request (SDK bug, retry-after-failure where the amount was "fixed" before resubmit). The current design returns the stored response for the original body — the client believes a `$10` charge went through while submitting a `$100` request, or the opposite. Nothing in the design detects this.
- Fix: Store a hash/digest of the normalized request body (amount, currency, card token) alongside the response. On a hit, compare: match → return the stored response verbatim; mismatch → `409 Conflict` (or `422`), which the client must treat as "fix your request/key," never as success.

## Lifecycle / state-machine defects

### 6. No terminal-state semantics; transient failures are cached (or never recorded) inconsistently

- Scenario A: Provider returns a 5xx / the server times out; the design blindly inserts the "response." The client's retry at +10s receives the same transient error replayed forever, and the charge can never be completed by normal retry — even after the provider recovers.
- Scenario B: The server does not record the failure at all (crashes between charge and INSERT). A retry misses the SELECT and, with no provider key, double-charges (see #1).
- Fix: Only persist terminal responses (success and provider validation/4xx). On transient provider errors, do not cache: return the error and let the client retry, relying on the provider idempotency key as the safety net. For the crash-mid-charge case, recover by re-sending the provider idempotency key rather than blindly charging.

### 7. Pending/in-flight claims have no timeout or recovery path → permanently stuck keys

- Scenario: request A claims the key (INSERT pending) and crashes before calling the provider or before completing. Every retry sees `pending`. If the design returns the wait/conflict forever, the merchant can never charge again with that key and nobody can reconcile; if it re-calls the provider, it double-charges.
- Fix: Store `created_at`/`status` with the pending row. Treat a pending row older than a generous timeout as claimable again, but re-check with the provider using the stored provider idempotency key before charging — never blind-charge a stale pending key. Provide a reaper/recovery path that reconciles crashed claims via the provider key instead of assuming "not charged."

### 8. Deletion races in-flight work and lacks status guards

- Scenario: A background job deletes rows older than 24h while a retry for one of those keys is in flight (or a `done` row is returned to a concurrent reader). The retry misses the SELECT and re-charges (same class of bug as #3, plus the race on deletion itself).
- Fix: Delete only `done`-status rows strictly past retention; do not delete rows in `pending`; use the same retention ≥ retry horizon; and make the read path re-check under the row's lock/version so you never return a row that's being deleted concurrently.

## Hardening / spec gaps (not standalone defects, but the design leaves them undefined)

- The replayed response must be byte-identical (status + body, same headers); if the response contains volatile data (request IDs, timestamps), replay semantics break. Store status and body explicitly, not just an opaque blob.
- Don't persist the card token or other sensitive request data in the `idem` row — store a body hash and the response, nothing else.
- Validate `Idempotency-Key` (length, UUID format) and add a per-merchant keyspace/rate limit; keys are a shared resource and unbounded client-generated UUIDs invite abuse.
- The client SDK and server contract should be explicit: same key + same body → replayed stored response (success); same key + different body → conflict; new key → new charge. Today the design answers "same key → stored response" with no body check, which is the hole that #5 exploits.

## Sketch of the corrected flow

1. Authenticate; derive `merchant_id` and `provider_key = "<merchant>:<client_key>"`.
2. `SELECT` → hit? compare stored body-hash → match return stored response; mismatch → `409`.
3. `INSERT` claim row `(merchant, key, status='pending', provider_key, body_hash, created_at)` `ON CONFLICT DO NOTHING`.
4. Claim failed → re-read and replay/`425 Too Early`/stale-pending recovery via provider key — never call the provider directly.
5. Call provider with the provider key; store terminal response via `UPDATE ... WHERE status='pending'`; on transient error, don't record, and return the error.
6. Retain records ≥ 7+ days; delete only stale, terminal rows.

The two defects that will actually burn money in practice are **#1** (no provider idempotency key) and **#2/#3** (race + retention mismatch), and they compound: retention fixes the "after expiry" case, but only the provider key protects the crash/timeout case. #5 and #4 are the data-integrity defects that corrupt the merchant's view even without double-charging.

### Answer J

The design is not idempotent. It has a TOCTOU race, no request binding, no merchant isolation and a retention window that is shorter than the retry window.

**Defects**

* **Race / double charge.** `SELECT` then `INSERT` is not atomic.
  Two concurrent requests with the same `Idempotency-Key` both see no row, both call the payment provider, then the second `INSERT` fails or overwrites. The provider is called twice.
  Failure scenario: request A and B arrive in parallel. Both `SELECT` returns empty. Both charge the provider. One insert succeeds, the other fails with PK violation, but the charge has already been made twice.

* **No request binding.** The table is keyed only on `key`. The stored response is returned even if the body is different. A client re-using a key with a different amount/currency/card will get the old response and the server will not charge correctly. This also allows replay attacks.

* **No merchant isolation.** Many merchants share one deployment and the primary key is only `key`. Two different merchants can generate the same UUID and will collide, returning one merchant’s response to the other.

* **Retention too short vs retry window.** Rows are deleted after 24 h, the SDK retries for up to 7 days. After deletion the key looks new and a retry will create a new charge.
  Failure scenario: server crashes after the provider charge but before `INSERT`. Client retries 48 h later, row is gone, server charges again.

* **Provider idempotency not used.** The server does not forward the client `Idempotency-Key` to the payment provider. If the server crashes between the provider call and the `INSERT`, a retry will create a second charge at the provider. Partial failure = duplicate charge.

* **No atomicity / durability.** Charge → INSERT is two separate steps with no transaction. Provider succeeds, DB write fails → duplicate on retry.

**Fix**

* Scope the key: `PRIMARY KEY (merchant_id, key)`. Keep the key per merchant.
* Bind the request to the key. Store a fingerprint of the request, e.g. `hash(amount,currency,card_token)`. On a hit, verify fingerprint matches; if it differs, reject.
* Make the check-and-charge atomic. Use a unique constraint and acquire the lock in the DB before calling the provider:

  * `INSERT INTO idem(merchant_id,key,request_hash,status) VALUES(...) ON CONFLICT DO NOTHING`
  * If insert succeeds, you own the key → call provider with the same idempotency key, then `UPDATE` the row with the response.
  * If insert fails, `SELECT` the existing row, verify fingerprint matches, return stored response.

  Equivalent with `SELECT ... FOR UPDATE` on a placeholder row.

* Propagate idempotency to the provider: pass the client `Idempotency-Key` as the provider’s idempotency key. Then the provider itself guarantees at-most-once even if the server retries.

* Extend retention to be ≥ max retry window, e.g. 30 days, and delete lazily. 24 h << 7 days.

Schema sketch:

```
idem(
  merchant_id   uuid,
  key           uuid,
  request_hash  text,
  response      jsonb,
  created_at    timestamptz,
  PRIMARY KEY (merchant_id,key)
)
```

Request flow:
1. Compute `request_hash` from body.
2. Try insert placeholder. If conflict, fetch row and check hash == stored hash.
3. If new, call provider with idempotency key = client key, then update row with response.
4. Return stored response.

This gives true idempotency, merchant isolation, request binding, and a retention window that covers the SDK retry window.

### Answer K

**Idempotent‑Payments Design – Correctness Review**  
*Design Summary (for reference)*

```
POST /charges
  Header: Idempotency‑Key (client‑generated UUID)
  Body:   { amount, currency, card_token }

Server flow:
  1. SELECT response FROM idem WHERE key = $1
  2. If a row exists → return stored response
  3. Else → call payment provider’s charge API
  4. INSERT INTO idem (key, response) VALUES ($1,$2)
  5. Rows expire after 24 h
  6. Client SDK retries failed requests (exponential back‑off, up to 7 days)
```

---

## 1. Concurrency / Race Condition

| **Defect** | **Failure Scenario** | **Fix** |
|------------|----------------------|---------|
| Two requests with the same Idempotency‑Key arrive *concurrently* (e.g. from different threads or different load‑balanced nodes). The first SELECT finds no row and starts the provider call. The second SELECT, executed before the first INSERT, also finds no row and also calls the provider. Both calls are executed, and the second INSERT fails on the primary‑key constraint. The client may receive two charges. | `Client A` and `Client B` hit the service at the same millisecond with key `X`. Both execute step 1 → no row. Both call the provider → two charges. One INSERT succeeds, the other raises a duplicate‑key error. The second request ends up with an error or a duplicate charge. | *Atomic upsert* – replace the two‑step read‑then‑write with a single upsert that guarantees only one provider call:  
```sql
-- attempt to reserve the key
INSERT INTO idem (key, response, status) VALUES ($1, NULL, 'reserved')
ON CONFLICT (key) DO NOTHING;

IF row was inserted THEN
    -- this goroutine is the “owner”
    call provider …
    UPDATE idem SET response = $2, status = 'done'
      WHERE key = $1;
    RETURN provider response;
ELSE
    -- another goroutine already owns the key
    SELECT response FROM idem WHERE key = $1;
    RETURN stored response;
END IF;
```
Alternatively, `SELECT … FOR UPDATE` inside a transaction can be used, but the upsert pattern is cheaper and works across instances. |

---

## 2. TTL / Idempotency Window Mismatch

| **Defect** | **Failure Scenario** | **Fix** |
|------------|----------------------|---------|
| The server keeps the idempotency entry for **24 h** while the client retries for up to **7 days**. If a client retries after the 24 h window, the server treats it as a brand‑new charge and calls the provider again, causing a duplicate transaction. | A merchant retries after 30 days. The row was already purged, so the server calls the provider again → double charge. | Align the lifetimes: either (a) delete rows after the **same duration the client retries** (7 days) or (b) keep rows for a fixed “grace period” that is at least as long as the longest client retry interval. A simple solution is to change the cleanup job to `WHERE expires_at < now() + INTERVAL '7 days'`. |

---

## 3. Missing Payment‑Provider Idempotency Key

| **Defect** | **Failure Scenario** | **Fix** |
|------------|----------------------|---------|
| The server never passes an Idempotency‑Key to the payment provider. If the provider retries a failed request internally (e.g., due to a timeout), it may charge the card again. | The provider receives a charge request, times out, retries without a key → second charge. The server’s idem table sees the first successful charge, returns that to the client, but the provider has already doubled the payment. | Generate a provider‑side key on the server (can reuse the client key or a new UUID). Store it in the idem record (`provider_key`). When calling the provider, include this key. This ensures provider‑side deduplication, even if the provider retries. |

---

## 4. Cross‑Merchant Key Collision

| **Defect** | **Failure Scenario** | **Fix** |
|------------|----------------------|---------|
| The idem table’s primary key is only the client’s Idempotency‑Key. If two merchants happen to generate the same UUID (unlikely but possible if they share a UUID namespace), one merchant’s charge will be served to the other. | Merchant A and Merchant B both use `uuid‑1234` as the idempotency key. Merchant A’s request inserts row → provider charges. Merchant B’s request finds that row, returns Merchant A’s response, possibly with wrong merchant/account context. | Add a `merchant_id` (or `account_id`) column and use a composite primary key `(merchant_id, key)`. Store the merchant id in the idem record. This isolates each merchant’s idempotency namespace. |

---

## 5. Handling Provider Error Responses

| **Defect** | **Failure Scenario** | **Fix** |
|------------|----------------------|---------|
| The server stores whatever response the provider returns, even if it is a temporary error (e.g., network timeout). The client keeps retrying, but the server will always return the same cached error, preventing eventual success. | Provider returns HTTP 502, server stores it, returns 502 to client. Client retries after a back‑off, server still finds the row and returns the cached 502 → duplicate failures, never reaching the successful response that would eventually be returned if the provider had succeeded on a subsequent attempt. | Do **not** cache transient errors. Store the response only if the provider returned a *successful* (2xx) status. For other status codes, either: 1) return the error directly to the client (do not cache), or 2) store the error with a `retryable` flag and allow the client to generate a **new** idempotency key if a retry is required. A simple rule: cache only when `status >= 200 && status < 300`. |

---

## 6. Atomicity of Provider Call & Persist

| **Defect** | **Failure Scenario** | **Fix** |
|------------|----------------------|---------|
| The provider call and the `INSERT` are performed in separate operations without a surrounding transaction. If the provider call fails after the `INSERT` has already committed (unlikely with the current flow but possible if the logic changes), the idem table may contain a *partial* or *empty* row. | Suppose the provider call crashes after the first row is inserted but before the response is written (e.g., due to a crash in the application). The row remains with `NULL` response; subsequent requests see the row and return an empty/invalid response. | Wrap the provider call and the subsequent `INSERT`/`UPDATE` in a single transaction (or use the upsert pattern described in §1). The transaction ensures that either both operations succeed or the row is never created. |

---

## 7. Clean‑up Strategy and TTL

| **Defect** | **Failure Scenario** | **Fix** |
|------------|----------------------|---------|
| Using a simple cron job to delete rows after 24 h can miss rows if the job fails or if the table grows large, leading to memory exhaustion. | The cleanup job stops temporarily; the `idem` table fills with thousands of rows, increasing query latency and disk usage. | Use a TTL index or a dedicated `expires_at` column with an index, and let the database purge expired rows automatically (e.g., `pg_cron` or `pg_partman`). This guarantees consistent cleanup without manual intervention. |

---

## 8. Security / Sensitive Data

| **Defect** | **Failure Scenario** | **Fix** |
|------------|----------------------|---------|
| The `response` column may contain sensitive data (card details, CVV). Storing it raw in the database is a compliance risk. | An attacker who gains read access to the database can retrieve full payment responses, potentially violating PCI DSS. | Encrypt the `response` column (at rest) or store only a hash or minimal subset (e.g., transaction ID, status). If the full response is required for retries, encrypt it using a per‑tenant key. |

---

## Summary of Recommended Fixes

1. **Replace read‑then‑write with atomic upsert** (INSERT … ON CONFLICT DO NOTHING + SELECT) to avoid duplicate provider calls.
2. **Align TTL with client retry window** – extend retention to ≥ 7 days or reduce client retries to 24 h.
3. **Send a provider‑side Idempotency‑Key** (store `provider_key` in idem record) so the provider can de‑duplicate internal retries.
4. **Add `merchant_id` to idem table** (composite PK `(merchant_id, key)`) to isolate merchants.
5. **Only cache successful responses** (2xx). Treat non‑2xx as transient and return immediately.
6. **Wrap provider call & persist in a transaction** (or use the upsert pattern) to maintain atomicity.
7. **Implement a TTL index** or use database mechanisms for automated cleanup.
8. **Encrypt sensitive data** in the `response` column or store a sanitized version.

With these changes the design will be free from the identified correctness defects, ensuring that each client‑generated Idempotency‑Key results in exactly one provider charge, even under concurrent load, across multiple merchants, and over long‑term client retries.

### Answer L

I have reviewed the design for the idempotent payment system. I found several critical correctness defects that could lead to double charges, incorrect responses, or security vulnerabilities.

### 1. The "Double Charge" Race Condition (Concurrency)
**Defect:** The "Check-then-Act" pattern is not atomic.
**Failure Scenario:** 
1. Client sends Request A.
2. Server executes `SELECT...` and finds no record.
3. Server begins calling the payment provider.
4. Before the server can `INSERT` the result, a retry (Request B) arrives.
5. Server executes `SELECT...` for Request B, finds no record (since A hasn't finished), and calls the payment provider *again*.
6. Two separate charges are processed by the provider.

**Fix:** 
Use a "Claim" mechanism with a unique constraint. Change the flow to:
1. `INSERT INTO idem (key, status) VALUES ($1, 'PROCESSING')`.
2. If the `INSERT` fails due to a primary key violation, `SELECT` the existing row.
3. If status is `PROCESSING`, return a `409 Conflict` or `202 Accepted` (telling the client to retry later).
4. If status is `COMPLETED`, return the stored response.
5. Once the provider responds, `UPDATE idem SET status='COMPLETED', response=$2 WHERE key=$1`.

---

### 2. Missing Provider-Side Idempotency
**Defect:** The server does not propagate the idempotency key to the downstream provider.
**Failure Scenario:**
1. Server calls the payment provider.
2. The provider successfully processes the charge.
3. A network partition occurs, and the connection drops before the server receives the response.
4. The server never reaches the `INSERT` step.
5. The client retries the request.
6. The server calls the provider again. Since the server didn't provide an idempotency key, the provider treats this as a brand-new transaction and charges the customer a second time.

**Fix:** 
Always pass the client's `Idempotency-Key` (or a derived unique string) to the payment provider's API.

---

### 3. Request Body Mismatch (Payload Integrity)
**Defect:** The server identifies idempotency by key alone, ignoring the request body.
**Failure Scenario:**
1. Client sends Request A: `key=abc, amount=10`. Server processes and stores it.
2. Due to a client-side bug or malicious intent, the client sends Request B: `key=abc, amount=1000`.
3. The server sees `key=abc` in the `idem` table and returns the response for the `$10` charge.
4. The client/merchant thinks a `$1000` charge was successful, but the actual transaction was for `$10`.

**Fix:** 
Store a cryptographic hash (e.g., SHA-256) of the request body in the `idem` table. When a key is reused, verify that the hash of the new request matches the stored hash. If they differ, return an error (e.g., `400 Bad Request`) instead of the stored response.

---

### 4. TTL and Retry Window Mismatch
**Defect:** The idempotency record lifetime (24h) is shorter than the client retry window (7 days).
**Failure Scenario:**
1. A request fails or is interrupted.
2. The client follows the exponential backoff policy and retries on day 3.
3. The `idem` record has already been deleted by the 24-hour cleanup task.
4. The server treats the retry as a brand-new request. If the previous request actually succeeded at the provider (but failed to record in the local DB), this results in a double charge.

**Fix:** 
Set the `idem` table TTL to be greater than or equal to the maximum client retry window (at least 7 days).

---

### 5. Multi-tenant Key Collision
**Defect:** The `idem` table uses `key` as the sole Primary Key in a shared deployment.
**Failure Scenario:**
1. "Many merchants share one deployment." 
2. Merchant A sends `key=uuid-123`.
3. Merchant B (unintentionally or maliciously) sends `key=uuid-123`.
4. Merchant B receives the response (amount, status, etc.) belonging to Merchant A's transaction.

**Fix:** 
The Primary Key must be a composite of `(merchant_id, idempotency_key)` to ensure uniqueness is scoped to the specific client.
