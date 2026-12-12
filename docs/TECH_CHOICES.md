# PaySplit Technology Choices

## 1. Python

Python provides a mature ecosystem for API development, data validation, provider integrations, and automated testing. Its readable syntax also keeps business rules around money movement reviewable.

Financial amounts are represented as integer kobo to avoid floating-point rounding errors.

## 2. FastAPI

FastAPI provides typed request and response validation, dependency injection for authentication and database sessions, and automatically generated OpenAPI documentation.

It was selected for building the project's REST API and making endpoint contracts discoverable through Swagger UI at `/docs`.

## 3. PostgreSQL

PostgreSQL is the deployment database selected for the project. It supports transactional financial writes, row-level locking, foreign keys, unique indexes, and database constraints needed for financial data integrity.

SQLite is used for the automated test suite, but SQLite tests do not establish PostgreSQL migration or concurrency behaviour.

## 4. SQLAlchemy

SQLAlchemy maps the application's domain models and provides explicit transaction and session control.

The ledger service records debit and credit entries, while ownership-scoped query patterns help protect user data. Database constraints complement application-level validation.

## 5. Alembic

Alembic manages database schema changes through versioned migrations and maintains a revision history.

The migration chain was successfully rehearsed against a separate PostgreSQL rehearsal database. No production database migration was performed.

## 6. Paystack

Paystack provides payment and transfer API capabilities suitable for a Nigerian fintech application.

The integration supports payment-related workflows, transfer initiation, provider verification, and webhook handling.

Signed webhooks are treated as event notifications. The backend independently verifies provider state before updating relevant payment or transfer records.

Uncertain transfer outcomes remain reserved and are not blindly retried. Test-mode credentials are used for assessment purposes; no real-money transactions are intended.

## 7. Bytid

Bytid is the external KYC provider selected for BVN/NIN identity-verification workflows.

The backend provides an integration boundary for identity verification and uses KYC status to enforce eligibility restrictions.

External provider behaviour is not claimed to have been fully verified end to end. Provider credentials and real identity data must only be used through an approved secure environment.

## 8. SQLAlchemy, Pydantic and JWT Authentication

Pydantic validates incoming request data and structures API responses.

JWT supports authenticated API access, while the authentication and authorization mechanisms help ensure that users can access only permitted resources.

## 9. SMTP Email Service

SMTP is used for account-related email delivery, including email verification and password-reset messages.

Email delivery is synchronous. The application does not currently include a durable email queue or background email worker.

## 10. Render and Neon

### Render

Render was selected to host the live FastAPI application and make the API accessible online.

### Neon

Neon provides the hosted PostgreSQL database environment used by the project.

A separate PostgreSQL rehearsal database was used for migration verification without performing a production database migration.

### Scheduled salary processing

Salary receipts are normally allocated synchronously after a successfully verified Paystack webhook. A separate Render Cron Job can run `python -m app.services.salary_scheduler` on `*/5 * * * *` (UTC) to recover verified receipts left pending and unfinished transfer records. It uses persisted receipt evidence, existing row locks, unique execution constraints, and the existing transfer verification path; no in-process scheduler or additional dependency is required. Configure it as a separate Cron service against the same application release and database, not as startup work in every web instance. No Render deployment manifest is committed.

## 11. Testing and API Documentation

### Pytest

Pytest was selected for automated testing of application functionality, validation, and business logic.

The automated test suite uses SQLite for its database test environment. This does not replace PostgreSQL-specific integration testing.

### OpenAPI and Swagger UI

FastAPI automatically generates the OpenAPI specification. Swagger UI provides an interactive interface for exploring the API endpoints.

### Postman and cURL

A Postman collection and cURL examples are provided to help reviewers explore and interact with the API.

## 12. Git and GitHub

Git provides version control and a record of project changes. GitHub hosts the public source-code repository, making the implementation available for review.

## 13. Operational Trade-offs and Limitations

- Email verification and password recovery use synchronous SMTP delivery; there is no durable email queue or worker.
- No general API rate-limiting service or notification center is included.
- CSV wallet statements are bounded to 10,000 ledger lines per request; date filters can be used for larger histories.
- SQLite tests do not prove PostgreSQL row-locking, trigger, partial-index, or concurrency behaviour.
- The Alembic migration chain was rehearsed against a separate PostgreSQL database, but no production database migration was performed.
- External KYC and payment behaviour is not claimed to have been fully verified end to end. Automated tests use mocked provider interactions.

## 14. Development Approach

The technology choices were made to provide a maintainable, documented, and deployable backend while keeping development within the assessment's free-tool and no-real-money constraints.
