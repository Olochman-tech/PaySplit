# PaySplit technology choices

## Python

Python provides a mature ecosystem for API development, data validation, provider integrations, and automated testing. Its readable syntax also keeps the business rules around money movement reviewable. Financial amounts are represented as integer kobo to avoid floating-point rounding.

## FastAPI

FastAPI provides typed request/response validation, dependency injection for authentication and database sessions, and generated OpenAPI documentation. It suits the project's HTTP API and makes route contracts discoverable through `/docs`.

## PostgreSQL

PostgreSQL is the intended deployment database. It supports transactional financial writes, row-level locking, foreign keys, unique indexes, and database constraints needed for concurrent idempotent processing. SQLite is used for the automated test suite, but SQLite tests do not establish PostgreSQL migration or concurrency behavior.

## SQLAlchemy

SQLAlchemy maps the domain models and provides explicit transaction/session control. The ledger service records balanced debit/credit entries, while ownership-scoped query patterns protect user data. Database constraints complement application validation for integrity rules.

## Alembic

Alembic versions schema changes and maintains a revision history. The current project migrations target PostgreSQL; before release, rehearse the chain and downgrades against disposable PostgreSQL with representative data. Do not infer migration safety from SQLite metadata tests.

## Paystack

Paystack provides sandbox checkout, transaction verification, transfer recipients, transfer initiation, and transfer status verification. Signed webhooks are treated as event notifications; the backend independently verifies provider state before posting salary receipts or marking a beneficiary transfer successful. Uncertain transfer outcomes remain reserved and are not blindly retried. Use test-mode credentials for assessment only.

## Bytid

Bytid is the external KYC provider boundary for BVN/NIN verification. The backend starts a verification session and accepts provider status callbacks only through its verification mechanism. KYC approval gates salary collection. Provider credentials and real identity data belong only in a managed secret store and approved sandbox account.

## Operational trade-offs and open limitations

- Email verification and password recovery use synchronous SMTP delivery; there is no durable email queue/worker.
- No general API rate-limiting service or notification center is included.
- CSV wallet statements are bounded to 10,000 ledger lines per request; use date filters for larger histories.
- SQLite tests do not prove PostgreSQL row-locking, trigger, partial-index, or Alembic DDL behavior. The migration chain still requires disposable PostgreSQL rehearsal before deployment.
- External KYC and payment behavior requires sandbox credentials and provider webhooks, which automated tests mock rather than call.
