# Project Maryada

Maryada is a consent boundary for conversational financial AI in India. It sits
after the financial information user (FIU) and its Bank Statement Analyzer.
It controls what an MCP conversation can retrieve as consent, retention windows,
and verified financial evidence change.

The gateway supports personal financial management, wealth cash flow, income
verification, MSME cash-flow evidence, repayment monitoring, and one-time account
verification. These are evidence reads for an approved purpose. Product sales,
payments, portfolio orders, collections outreach, and credit decisions stay under
the institution's existing controls.

## What it delivers

- A fixed tool manifest per MCP conversation, with authorization rechecked on every
  call. Consent withdrawal, stale status, retention expiry, and operator suspension
  block new disclosure and produce auditable refusals.
- Signed FIU fetch authorization before retrieval, with shared quotas across accounts.
  Signed ReBIT deposit XML and normalized BSA JSON enter through the same policy gate.
- Purpose-specific categories, batched zero-tool extraction, and checks against
  trusted ledger evidence before financial signals become visible to Claude.
- An operator console for signed intake, human confirmation, release suspension,
  and receipt verification.
- A 270-case synthetic conformance suite and an opt-in paired live study against
  minified JSON. Live cost and privacy scores require a provider run and calibration.

## Interactive Console & Downloadable Test Pack

The static console in [`docs/index.html`](docs/index.html) preserves the exact
operator console UI and runs client-side via Web Crypto RS256 and SHA-256
verification. Click **Test files & PDFs** in the console to download the
Executive One-Pager PDF, Trial Guide PDF, Synthetic Bank Statement PDF, and
signed `.jws` payloads (including negative tamper/quota tests).

To publish on GitHub Pages after pushing this repository:

1. Open **Settings → Pages** in your GitHub repository.
2. Under **Build and deployment**, choose either:
   - **GitHub Actions** (uses [`.github/workflows/pages.yml`](.github/workflows/pages.yml) automatically on pushes to `main`), or
   - **Deploy from a branch** → branch `main`, folder `/docs`.

To preview the static trial locally without running Python dependencies:

```sh
python3 -m http.server 8080 --directory docs
```

## Run locally

Use Python 3.11+ and uv. Create local secrets once, then start the dashboard.

```sh
uv sync --locked --all-extras
uv run --locked maryada setup
uv run --locked --env-file .env maryada serve
```

Reuse the existing `.env` if it is already configured. Open the dashboard and
connect with its local operator token. Live data appears as signed records arrive.
[Local operator console](http://127.0.0.1:8000)

```sh
uv run --locked pytest
uv run --locked maryada-bench --suite kill-gate
uv run --locked maryada-bench --suite full
```

The technical design specifies what the gateway enforces and what needs
measurement. The deployment runbook covers institution onboarding, Claude setup,
the live research commands, and a three-minute demonstration.
[Technical design](TECHNICAL_README.md) · [Deployment runbook](docs/DEPLOYMENT.md) · [Audit traceability](docs/AUDIT_IMPLEMENTATION.md)

Use the signed ReBIT fixture packs for a local dashboard and MCP rehearsal.
[Source provenance and fixture setup](data/DATA_PROVENANCE.md)
