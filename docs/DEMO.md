# PaySplit assessment demo (3–5 minutes)

## Before the recording

- Run the API against a disposable local database after reviewing the migration chain. Use sandbox Paystack/Bytid configuration only; never put credentials in the recording or collection export.
- Configure SMTP so the verification message reaches a test inbox. Prepare a regular test user and a separate administrator account. If Bytid sandbox is unavailable, show the clear provider boundary/error and explain that approval is provider-controlled; do not edit KYC state directly.
- Open `/docs` and the Postman collection. Keep the API logs and any account numbers, tokens, and credentials out of the recording.

## Script

### 0:00–0:40 — API and account security

1. Open `/docs` and point out the versioned FastAPI routes and generated OpenAPI schema.
2. In Postman, register a test user with `POST /api/v1/auth/register`.
3. Show that login is gated until email verification. Retrieve the one-time link from the test inbox, set `verificationToken` locally, and call `POST /api/v1/auth/email-verification/confirm`.
4. Log in, save the bearer token, and show `GET /api/v1/auth/me`. Do not reveal the token.

### 0:40–1:20 — Identity, wallet, and beneficiary setup

1. Submit BVN or NIN using `POST /api/v1/kyc/submit`. Explain that Bytid owns the verification decision and salary pay-ins require approved KYC.
2. Create a wallet using `POST /api/v1/wallets`, then show its owner-scoped balance endpoint.
3. Create a beneficiary using a sandbox/test bank account. Explain that the API stores a masked account number and a provider recipient reference, not the full account number in history responses.

### 1:20–2:00 — Allocation rules

1. Create a percentage rule for the wallet and a fixed rule for the beneficiary.
2. Explicitly activate each rule with `PATCH /api/v1/split-rules/{rule_id}/status`.
3. Call `POST /api/v1/split-rules/preview` with a salary in integer kobo. Point out priority ordering, percentage calculation against original salary, and the remaining amount. Preview is read-only; it creates no journal or transfer.

### 2:00–3:20 — Sandbox salary pay-in and processing

1. Call `POST /api/v1/salary/payments` with a sandbox amount. This initializes a Paystack checkout; complete checkout only with sandbox instruments if this demo environment is configured for it.
2. Show the pending receipt and explain that a signed `charge.success` webhook alone is insufficient: the backend verifies the transaction with Paystack before recording the receipt and balanced salary journal.
3. Allow the configured Paystack sandbox webhook to arrive. Do not manually mark a payment successful. A successful receipt triggers persisted allocations; internal wallet credits use the ledger, while beneficiary transfers remain pending/uncertain until provider verification.

### 3:20–4:20 — History and authorization

1. Show `GET /api/v1/salary/receipts`, filter with `eligible_only=true`, and use `POST /api/v1/salary/receipts/{receipt_id}/run-now` for a verified pending receipt. Repeat the request to demonstrate that it does not allocate twice. Then show receipt detail, wallet transaction history, and the CSV statement.
2. Show beneficiary transfer history. Explain that `allocated` is an assignment, `pending`/`uncertain` is reserved but unresolved, and only verified transfer success is fulfilment.
3. Try `GET /api/v1/admin/summary` with the customer token (expect 403), then log in with the separate admin test account and show the summary and paginated views.

### 4:20–5:00 — Close

Summarize the controls: ownership-scoped queries, explicit split activation, idempotent receipt/transfer references, balanced double-entry journals, verified provider outcomes, and append-only posted-ledger protections. State clearly that local SQLite tests do not prove PostgreSQL locking or migration behavior.

## Demo safety

Use a disposable local database and provider sandbox only. Never use live payment instruments, production credentials, real customer data, or direct database edits to manufacture success. Do not claim an external beneficiary was paid unless Paystack verification confirms it.
