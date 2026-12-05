# PaySplit Privacy Policy

_Last updated: 5 December 2026_

PaySplit is a salary-splitting application currently in sandbox development as a technical assessment. It runs only against provider test environments; no real money is moved. This policy explains what personal data PaySplit handles and why.

Contact: moh.odejimi@gmail.com

## Data we collect

| Data | Why |
|---|---|
| First name, last name, email address | To create and identify your account |
| Password | Stored only as an Argon2id hash; never in plain text |
| Phone number and country (optional) | To complete your profile |
| IP address and device/browser (user agent) | To secure sessions, rate-limit abuse and keep a security audit log |
| Identity data for KYC: ID number (NIN or BVN), date of birth and a selfie | To verify your identity before financial features are enabled, as required for financial services in Nigeria |
| Bank account details of beneficiaries you add | To send the payouts you configure |
| Salary pay-ins, split rules, wallet balances and transaction history | To provide the service and your statements |

We do not buy, rent or import email lists, and we do not sell personal data.

## Email

We send transactional email only: verification codes, password reset codes, new-login security alerts, password-change notices and notifications about your own transactions. We do not send marketing email. Every address must be confirmed with a one-time code sent to that address.

## Service providers

We share only the data each provider needs to perform its function:

- **Smile ID**: identity verification and liveness checks.
- **Flutterwave**: virtual collection accounts and payouts.
- **Mailjet**: delivery of transactional email.
- **Supabase**: managed PostgreSQL database hosting.
- **Render**: application hosting.
- **Sentry**: error monitoring.

## Security

Passwords are hashed with Argon2id. Refresh tokens, verification codes and reset codes are stored only as hashes. Access tokens expire after 15 minutes. Provider credentials are kept server-side. Ledger records are append-only for auditability.

## Retention and your rights

Account data is kept while your account is active. Financial and audit records may be kept longer where needed for auditability. You can ask to access, correct or delete your personal data by emailing the contact address above. Because this is a sandbox assessment, test data may be deleted at any time.

## Changes

We will update the date at the top of this page when this policy changes.
