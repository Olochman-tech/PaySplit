# PaySplit API

PaySplit is a FastAPI backend for receiving salary pay-ins, applying user-defined allocation rules, crediting internal wallets through a double-entry ledger, and initiating verified Paystack beneficiary transfers.

## Requirements

- Python 3.11 or newer
- PostgreSQL for deployments (SQLite is used by the automated test suite)
- A Paystack **test-mode** account for sandbox integration
- A Bytid KYC account for KYC integration
- An SMTP relay for email verification and password recovery

## Local setup

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Configure the environment variable names below in your local environment. The repository does not provide a template file; do not commit `.env` or credentials. Apply migrations only to the intended local/development database, then run `uvicorn app.main:app --reload`.

The project currently has no committed `.env.example`, Docker image, or deployment manifest. Use your deployment platform's secret manager and build process rather than committing local configuration.

## Configuration

Required application variables:

- `DATABASE_URL` â€” PostgreSQL connection URL in deployment; tests override it with SQLite.
- `SECRET_KEY` â€” long random signing key for JWTs.
- `PAYSTACK_SECRET_KEY` â€” Paystack test-mode secret key for sandbox use.
- `PAYSTACK_MODE` â€” set to `test` for the Talent Nation assessment or `live` for production. The mode validates the key prefix; when unset, legacy key handling is preserved.
- `BYTID_API_KEY` â€” Bytid API credential.
- `BYTID_WEBHOOK_SECRET` â€” Bytid webhook signature secret.
- `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM_EMAIL` â€” SMTP relay settings.

Optional email variables:

- `SMTP_USERNAME`, `SMTP_PASSWORD` â€” SMTP authentication when required.
- `SMTP_USE_SSL` â€” optional; defaults to `false` (STARTTLS is used). Enable only when the SMTP relay expects implicit TLS.

Do not use live Paystack credentials during assessment or sandbox validation. Provider API calls were not made as part of local implementation or test runs.

## API overview

Interactive OpenAPI documentation is served at `/docs`; the schema is at `/openapi.json`. All application routes are under `/api/v1`.

| Area | Endpoints |
| --- | --- |
| Authentication | `POST /auth/register`, `POST /auth/login`, `GET/PATCH /auth/me`, `POST /auth/password/change` |
| Email verification | `POST /auth/email-verification/request`, `POST /auth/email-verification/confirm` |
| Password reset | `POST /auth/password-reset/request`, `POST /auth/password-reset/confirm` |
| KYC | `GET /kyc/me`, `POST /kyc/submit`; Bytid callbacks at `/webhooks/bytid` |
| Wallets | `POST/GET /wallets`, `GET /wallets/{wallet_id}/balance`, `GET /wallets/{wallet_id}/transactions`, `GET /wallets/{wallet_id}/statement.csv` |
| Beneficiaries | `POST/GET /beneficiaries`, `GET /beneficiaries/{beneficiary_id}/transfers` |
| Split rules | `POST/GET /split-rules`, `PATCH /split-rules/{rule_id}`, `PATCH /split-rules/{rule_id}/status`, `POST /split-rules/preview` |
| Salary | `POST /salary/payments`, `GET /salary/receipts` (including `eligible_only=true`), `GET /salary/receipts/{receipt_id}`, `POST /salary/receipts/{receipt_id}/run-now` |
| Paystack callbacks | `/webhooks/paystack` |
| Administration | `GET /admin/summary`, `GET /admin/users`, `GET /admin/salary-receipts`, `GET /admin/transfers`; verified receipt recovery at `POST /salary/admin/receipts/{receipt_id}/reprocess` |

History endpoints accept bounded `limit` and `offset` pagination. Supported history endpoints also accept status/type or time filters where applicable. Customer history is scoped to the authenticated user; administrative endpoints require the `admin` role. Account numbers are returned masked; transfer history omits provider recipient credentials. CSV wallet statements contain posted/reversed ledger lines only, are owner-scoped, omit account/provider secrets, and are capped at 10,000 rows per request. Use date filters for a smaller export.

Example allocation preview (amounts are integer kobo):

```json
{
  "salary_kobo": 25000000
}
```

Preview applies active rules in priority order and does not create ledger entries, allocations, or transfers.

## Financial status meanings

- **Allocated** means a split rule assigned an amount; it does not itself mean funds were paid.
- **Wallet success** means a balanced ledger journal credited the owned wallet.
- **Beneficiary pending/processing** means salary is reserved while Paystack transfer status is unresolved.
- **Beneficiary success** is recorded only after provider verification confirms the reference, amount, currency, status, and recipient identity.
- **Uncertain** means Paystack acceptance cannot be ruled out. The application verifies the same deterministic reference and does not blindly initiate a second transfer.
- Paystack transfers requiring OTP remain uncertain and reserved. This version does not accept, store, or finalize OTPs; resolve those through Paystack operations and a subsequently verified status.

Paystack transfer functionality requires Transfers to be enabled and webhook events for `transfer.success`, `transfer.failed`, and `transfer.reversed`. Use only test-mode credentials for sandbox validation.

## Database migrations

Migrations are PostgreSQL-targeted. The Alembic migration chain has been successfully rehearsed against a separate PostgreSQL rehearsal database. Review the revision history and apply migrations through a controlled deployment step, never at application startup. Back up the database before any production migration. SQLite metadata tests do not prove PostgreSQL migration behavior.

Useful local commands:

```text
alembic heads
alembic history
alembic upgrade head
```

## Tests

Run the suite with dotenv disabled and a local SQLite URL:

```powershell
$env:PYTHON_DOTENV_DISABLED = '1'
$env:DATABASE_URL = 'sqlite://'
$env:SECRET_KEY = 'test-only-key-long-enough-for-tests'
python -m pytest -q
```

Tests use isolated SQLite schemas and mocked email/provider calls. They do not validate PostgreSQL locking, Alembic DDL execution, or real provider configuration.

## Deployment checklist

1. Configure PostgreSQL, strong JWT signing key, SMTP, Bytid, and Paystack test-mode secrets in the deployment secret manager.
2. Validate the complete Alembic chain and rehearse it against disposable PostgreSQL with representative data.
3. Configure Bytid and Paystack webhook URLs and verify signatures using provider test events.
4. Start the service with `uvicorn app.main:app --host 0.0.0.0 --port <platform-port>` behind HTTPS and a managed process supervisor.
5. Configure a separate Render Cron Job using the same application release and PostgreSQL `DATABASE_URL`, with command `python -m app.services.salary_scheduler` and schedule `*/5 * * * *` (UTC). Do not start this job in each web worker or at web-service startup. Configure Paystack credentials through Render's secret manager; use test mode for assessment.
6. Confirm `/health`, email delivery, database connectivity, and sandbox-only provider behavior before assessment demonstration.

The scheduled salary job is an external Render Cron process, not an in-process scheduler. It polls only provider-verified, unallocated receipts and uses the existing receipt locks and unique execution constraint, so overlapping/restarted jobs do not create a second allocation. It also recovers persisted unfinished transfers through the existing verify-before-retry flow. Configure the Cron Job separately; this repository does not include a Render deployment manifest. There is no built-in notification center, email queue/worker, or general API rate limiter. Email verification and reset messages are sent synchronously through SMTP; production deployments should account for SMTP latency and availability. PostgreSQL-specific locking behavior and real provider transactions have not been verified end to end. The Alembic migration chain was successfully rehearsed against a separate PostgreSQL rehearsal database; no production database migration was performed.

## Assessment deliverables

- [3â€“5 minute demonstration script](docs/DEMO.md)
- [cURL endpoint examples](docs/CURL_EXAMPLES.md)
- [Technology choices and limitations](docs/TECH_CHOICES.md)
- [Postman sandbox workflow collection](postman/PaySplit.postman_collection.json)

The Postman collection contains empty local variables for secrets. Populate only a private Postman environment with sandbox credentials; never export or share those values. Its salary and webhook requests must be used only with a real Paystack sandbox checkout and matching sandbox webhook, never to fabricate a successful payment.
