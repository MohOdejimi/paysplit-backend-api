# Tool Choices

PaySplit is built to the brief's constraints: free tiers only, real provider sandboxes (no mocks for external services), and no real money movement. Every vendor sits behind a provider interface (`PaymentProvider`, `VerificationProvider`, `EmailProvider`), so the split engine, ledger and API never import vendor code, and a provider can be swapped by adding an adapter.

## Summary

| Concern | Choice | Main reason | Alternatives considered |
|---|---|---|---|
| Language / framework | Python 3.14 + FastAPI | Typed request/response models, async I/O for provider calls, OpenAPI spec generated from code | Django REST Framework, Node/NestJS |
| ORM / migrations | SQLAlchemy 2.0 + Alembic | Explicit transactions and row locks needed for the ledger and split execution | Django ORM, raw SQL |
| Database | PostgreSQL on Supabase (free tier) | ACID transactions, unique constraints for idempotency, `SELECT … FOR UPDATE`; existing account | Neon, Railway Postgres |
| Payments (salary account, pay-ins, payouts) | Flutterwave (test mode) | Only tested provider whose sandbox allowed both virtual accounts and payouts on this account | Paystack (blocked, see below), Korapay (signup under review) |
| Identity / KYC | Smile ID (sandbox) | Nigerian BVN/NIN lookup + selfie match + liveness in one Biometric KYC job, signed webhooks, deterministic test identities | Dojah (signup failed), Prembly |
| Transactional email | Gmail API over HTTPS (in use); Mailjet Send API v3.1 once its business review clears; generic SMTP adapter for local/paid hosts | Sends to any recipient from a validated single sender without owning a domain | Brevo (account suspended, see below), Resend (without a verified domain it only sends to the account owner), Mailgun and Amazon SES (sandbox only reaches pre-approved recipients) |
| Hosting | Render (free web service) | Git-push deploys, HTTPS, env-var secrets, published outbound IPs (needed for Flutterwave IP whitelisting) | Railway, Fly.io |
| Scheduler | External cron (GitHub Actions every 5 min; cron-job.org for 1-min runs) calling `POST /internal/jobs/{name}` with `X-Job-Secret` | Render free tier sleeps and has no free cron; jobs are idempotent HTTP calls | Render Cron (paid), APScheduler in-process (lost when instance sleeps) |
| Error monitoring | Sentry (free tier) + JSON logs with request ids | Exception tracking with `send_default_pii=False`; logs redact emails, ID/account numbers and tokens | Logs only, Better Stack |
| PDFs | ReportLab | Pure Python (no system libraries on Render), receipts and statements generated on request | WeasyPrint (needs Pango/Cairo), wkhtmltopdf |
| Auth | Own implementation: Argon2 password hashing, short-lived JWT access tokens, rotating hashed refresh tokens, email verification codes by email | Full control over sessions, revocation, rate limiting and audit logs, and over the separation between authentication and KYC | Supabase Auth, Auth0 |
| Testing | pytest | Unit tests for the pure split engine and ledger invariants; integration tests for auth, authorisation/IDOR, webhooks and idempotency | — |

## Payments: why Flutterwave

The PRD needs three things from the payment provider: a dedicated collection account per user, notification of confirmed pay-ins, and payouts to external bank accounts with success or failure reporting. Each candidate was tested against those three before any code was written.

**Paystack (first choice, rejected).** Paystack's test mode blocked both required features for an unregistered ("starter") business:

```
POST /dedicated_account -> 403
{"status": false, "message": "Dedicated NUBAN is not available for your business",
 "code": "feature_unavailable"}

POST /transfer -> 400
{"status": false, "message": "You cannot initiate third party payouts as a starter business",
 "code": "transfer_unavailable"}
```

Paystack's documentation also says Dedicated Virtual Accounts are only available to registered businesses that have completed go-live, and that test transfers always succeed, which would have left the failure path untestable.

**Korapay (second choice, pending).** Its sandbox documentation covers virtual accounts, a sandbox credit endpoint and payouts with failure test accounts. Account access was still under business review at decision time.

**Flutterwave (selected).** Verified in test mode:

- `POST /v3/virtual-account-numbers` with `is_permanent: true` created a static NGN virtual account (Mock Bank). This is the user's salary collection account.
- `POST /v3/transfers` queued payouts. Flutterwave's documented reference suffixes produce real sandbox outcomes: `_PMCKDU_1` settled `SUCCESSFUL` and `_PMCK_ST_FDU_1` settled `FAILED`. Both were confirmed by `GET /v3/transfers/{id}` and by webhooks. This lets the transfer state machine, ledger reversal and notifications be exercised against the provider instead of only through fixtures.
- Webhooks are authenticated with the `verif-hash` header (a shared secret, compared in constant time) and retried up to 3 times.

Trade-offs:

- Flutterwave does not document a way to credit a test virtual account. The admin pay-in endpoint (`POST /admin/payins`) therefore sends a synthetic `charge.completed` event through the **same** webhook verification, deduplication and ledger pipeline as a real pay-in. Only the source of the event differs.
- Flutterwave requires IP whitelisting for transfers. Render's outbound IPs are added to the whitelist.
- Webhook payload shapes vary: the documentation shows `{"event": "transfer.completed", "data": {...}}`, while the sandbox delivered `{"event.type": "Transfer", "transfer": {...}}`. The adapter normalises both into one internal event, and every event is re-verified with a status API call before it changes state.
- Flutterwave amounts are naira decimals. The adapter converts at the boundary, and the ledger stores integer kobo everywhere.

## KYC: why Smile ID

The PRD requires Nigerian BVN or NIN verification plus liveness before any financial action. Dojah, the provider suggested in the scope documents, could not be used because account signup failed. Smile ID's Biometric KYC covers the whole requirement in one asynchronous job: ID authority lookup (BVN / NIN_V2), selfie-to-ID face match, and liveness and anti-spoofing.

- The sandbox (`testapi.smileidentity.com`) returns deterministic outcomes for documented test identities (`clear`, `attention`, `block`, `error`), so every KYC status can be demonstrated.
- The verdict is accepted **only** from the signed webhook (`Response-Signature`, HMAC-SHA256), never from client callbacks. The API key stays server-side; clients receive only short-lived tokens.
- Smile ID's webhook signature authenticates the sender but does not cover the payload, so the job result is re-fetched from Smile ID before KYC state changes.
- Verified in sandbox: all four outcomes (clear, attention, block, error) were submitted with the NIN (`NATIONAL_ID`) type and delivered as signed webhooks.

## Email: from Brevo to Mailjet

Email verification and password reset must reach arbitrary test users during the demo. Resend's free tier, without a verified domain, only delivers to the account owner's address, so Brevo was chosen first: its free tier delivers to any recipient from a single verified sender.

On 2026-12-05, shortly after the first live sends, Brevo suspended the account: "After reviewing recent activity on your account, we found that it doesn't meet our Terms of Use and Anti-Spam Policy. As a result, your account can no longer send emails through Brevo." Brevo gave no specific reason; the most likely cause is a new free account sending from a free-mail address without SPF/DKIM for a domain we own.

Email now goes through Mailjet's Send API v3.1 (`POST https://api.mailjet.com/v3.1/send`, HTTP basic auth with the API key and secret). Like Brevo, Mailjet sends from a validated single sender (the signup address is validated automatically), so no domain is needed. Mailgun and Amazon SES were ruled out because their sandboxes only deliver to pre-approved recipients. Because the same spam review can happen again, a provider-neutral `SmtpEmailProvider` stays as a fallback: if Mailjet keys are absent, setting `SMTP_*` variables (for example Gmail with an app password) switches email with no code change. With neither configured, development prints emails to the console and production logs a warning and sends nothing.

Mailjet then held the account for business review (ticket 4368338), and Gmail SMTP turned out to work locally but not on Render: Render's free web services "can't send outbound network traffic on ports 25, 465, or 587" (`OSError` in the logs). So a third adapter, `GmailApiEmailProvider`, sends through the Gmail API (`POST https://gmail.googleapis.com/gmail/v1/users/me/messages/send`) over HTTPS on port 443, using an OAuth refresh token with only the `gmail.send` scope (obtained once with `scripts/gmail_oauth.py`). It sends from the same Gmail account and gets Google's DKIM signing and reputation. Selection order is Mailjet, then Gmail API, then SMTP, then console, so approval of the Mailjet account switches providers by adding two environment variables.

## Database and money handling

- PostgreSQL provides transactions, unique constraints and row-level locking. These are what make split execution and webhook processing idempotent under retries and concurrency: a unique pay-in reference, one split execution per pay-in, and a unique transfer reference per allocation.
- Money is stored as integer kobo with an explicit currency, and there is no floating-point arithmetic anywhere.
- Every money movement is a double-entry journal entry whose postings sum to zero. Balances are derived from postings, and entries are never updated, only reversed.
- Supabase is used purely as managed Postgres through its connection pooler. Supabase Auth, its auto-generated APIs and storage are not used.

## Scheduler: why an external cron

Render's free web service sleeps after 15 minutes without traffic and has no free cron jobs. An in-process scheduler
(APScheduler, Celery beat) would stop whenever the instance sleeps, so scheduled work would silently not happen.
Instead each job is a protected, idempotent HTTP endpoint. A GitHub Actions workflow wakes the service through
`/health` and calls every job; `job_runs` (unique on job, period and subject) makes repeated or overlapping calls
harmless, so any number of cron providers can call the same URLs.

## Observability

Every request gets an `X-Request-ID` (or keeps a valid one sent by the client), which appears on every JSON log
line and in 500 responses. Logs redact emails, 10–11 digit numbers, JWTs and Flutterwave keys before they are
written. Sentry receives unhandled exceptions without request bodies or user PII. `/health` is liveness;
`/ready` checks the database (503 when down) and reports whether Flutterwave and Smile ID are reachable.

## Known limitations

- Pay-ins to the test virtual account are simulated through the admin pay-in endpoint (see Payments).
- The free hosting tier sleeps when idle, so the first request after idle is slow. External cron calls keep scheduled work running.
- Mailjet's free tier has daily and monthly sending limits, and emails from a free-mail sender may land in spam; production would use a verified domain with SPF/DKIM.
