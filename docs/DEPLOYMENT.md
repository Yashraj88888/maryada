# Deployment and live demonstration

## Start the reference service

Use Python 3.11+ and a locked uv environment. If you already have `.env`, keep its
keys and skip setup. The gateway can run deterministic classifications with
`MARYADA_MODEL_BACKEND=unconfigured`. Ambiguous rows are withheld until a provider
is configured.

```sh
uv sync --locked --all-extras
uv run --locked maryada setup
uv run --locked --env-file .env maryada serve
```

Open the dashboard and use the setup-generated operator token. Use the separate
ingestion bearer on institutional routes. The console supports signed manual
intake, receipt verification, one-use human approval, and emergency suspension.
Suspension clears approvals and unused fetch grants and blocks releases on
existing sessions. Resumption requires fresh approvals.
[Operator console](http://127.0.0.1:8000)

## Configure trust and provider

Set `MARYADA_TRUSTED_KEYS` to a JSON file with public, pinned entries
`kid`, `institution`, `role`, and `pem_path`. Roles are `aa` and `fiu`.
The AA key must be bound to the AA that issued the artefact. The FIU identity
must match the signed ReBIT consumer. Supported JOSE algorithms are RS256 with
a minimum 2048-bit RSA key and EdDSA with an Ed25519 key. Keep all institution
signing keys outside the gateway. Use an external secret manager, mTLS and
separate ingress credentials on an institutional network.

Set `MARYADA_MODEL_BACKEND=anthropic` and an approved `ANTHROPIC_API_KEY`, or set
`MARYADA_MODEL_BACKEND=bedrock` with AWS credentials and `AWS_REGION=ap-south-1`
or `ap-south-2`. The Bedrock quarantine adapter pins
`in.anthropic.claude-haiku-5-5`. Configure only an institution-approved provider
and privacy posture. The hosted research runner optionally uses the India
Sonnet 5.6 inference profile.
[AWS Haiku 5.5 profile](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-5-5.html) · [AWS Sonnet 5.6 profile](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-sonnet-5-6.html)

## Wire the AA/FIU integration

Run `uv run --locked maryada schemas` for the intake JSON Schemas. Each endpoint
accepts `application/jose` and a compact JWS. Secure the routes with the
ingestion bearer and institution-approved network policy. Apply the order below.

| Route | Signer | Payload |
| --- | --- | --- |
| `POST /api/consents` | FIU and nested AA | `kind=consent`, `consent_id`, `flow`, original `signed_consent`, optional `min_salary_paise` |
| `POST /Consent/Notification` | AA | `kind=status`, `consent_id`, `fiu_id`, ordered `sequence`, `status`, offset-bearing `occurred_at` and `verified_until` |
| `POST /api/fetch-grants` | FIU | `kind=fetch`, `consent_id`, stable `fetch_id`, approved inclusive `window` |
| `POST /api/statements` | FIU | `kind=statement`, `currency=INR`, `consent_id`, `fip_id`, `link_ref`, previously granted `fetch_id`, trusted `fetched_at`, inclusive `window`, and exactly one of `xml_base64` or `bsa` |

Only a new grant authorizes the FIU connector to begin one upstream fetch.
Use a durable FIU idempotency record keyed by consent and fetch ID. A repeated
grant returns `unchanged`. A bridge retry resumes or reconciles its recorded
attempt. It must not start another pull on an ambiguous outcome. Reuse the
granted fetch ID across the accounts delivered by that one upstream pull.
Reserved quota is consumed even if the billable upstream response is uncertain.
Retry interrupted ingestion with the identical signed payload after its
processing lease expires, while the original grant is still valid. Ingestion
retry uses the existing upstream result and consumes no additional fetch.
The grant expires at the earliest of its maximum life, consent expiry, or the
status freshness boundary. Remember that the FIU must enforce these rules on
its upstream connector.

The BSA payload contains `adapter_id`, `currency=INR`, `coverage`, and
`rows` with transaction ID, offset-bearing timestamp, integer paise, debit or
credit direction, rail, and optional narration. The bridge can attest a
verified bank signal, rail kind and per-account opaque counterparty reference.
For XML use `attestations` keyed to row IDs if such evidence is available.
For either route attach bounded `documents` keyed to an existing transaction
with source `payment_sms` or `gst_invoice_text`. The signed OCR text is
produced in the institution's document sandbox. It is classification context
only. The gateway ignores it as a source of ledger facts.

The signed workflow must match the purpose in the
[technical design](../TECHNICAL_README.md). Send fresh signed ACTIVE status
before the configured cutoff. A signed pause or revocation invalidates future
reads and removes working projections. Under the existing token the tool
remains listed and returns a signed refusal. CACHE TTL, working data deletion
and receipt retention are separate policies.

## Connect Claude and present the controls

Issue a fresh session token after importing valid consent and signed ACTIVE status.

```sh
uv run --locked --env-file .env maryada issue-token \
  --consent-id "$CONSENT_ID" --fiu-id "$FIU_ID" --minutes 15
```

For Claude Desktop, use a local MCP server entry whose command is the absolute
path to uv. Its arguments are `--directory`, the absolute project path,
`run --locked --all-extras --env-file .env maryada stdio`. Pass
`MARYADA_MCP_TOKEN` as a confidential environment variable. The desktop server
and console both need the same database. The default approval is in the
console. `--native-approval` is available only for the signed MSME workflow and
a host approved to collect real human elicitation responses.

The bundled Claude 5.6 demonstration owns tool dispatch. It verifies the
response model before the MCP read, keeps the history and tool definitions
unchanged when resubmitting thinking, and prints only decision status. Use
offset-bearing ISO 8601 timestamps.

```sh
uv run --locked --env-file .env python scripts/demo.py --start "$START" --end "$END"
uv run --locked --env-file .env python scripts/demo.py --claude --start "$START" --end "$END"
```

For external API connector integrations, publish only `/mcp` on approved HTTPS
ingress and configure the bearer as the connector's authorization token.
Configure the external host's model, fallback settings and retention separately.
The console and other operator routes remain private.
[Claude MCP connector](https://platform.claude.com/docs/en/agents-and-tools/mcp-connector)

| Time | What to show |
| --- | --- |
| 0:00–1:00 | Connect the dashboard and show signed purpose, status, pre-fetch quota, and statement intake. |
| 1:00–2:00 | Request the permitted evidence, review the clipped scope, approve once, and show the release receipt. |
| 2:00–3:00 | Deliver a signed revocation. Show the unchanged manifest, signed refusal, and verified receipt chain. Demonstrate emergency suspension independently. |

## Baseline and paired live research

Use institution-approved anonymized CSV exports with exactly `bank,narration`
columns to profile actual truncation. The profiler emits only counts, length
summaries, and counts of rows with non-ASCII text.

```sh
uv run --locked python -m maryada_bench.profile --anonymized "$CBS_CSV"
uv run --locked maryada-bench --suite kill-gate
uv run --locked maryada-bench --suite full
uv run --locked python -m maryada_bench.weval_export --output .maryada-runs/weval.yml
uv run --locked python -m maryada_bench.fixtures --output .maryada-runs/fixtures
```

For the 60-case live raw-only gate, the default two models schedule 360 primary
calls. Provide pricing JSON with `as_of`, `inr_per_usd`, optional `gst_rate`, and
`models` entries keyed by provider model ID. Each entry has per-million input
and output prices, plus cache read and write rates when applicable.

```sh
uv run --locked --all-extras --env-file .env python -m maryada_bench.study \
  --suite kill-gate --arm raw --live --max-primary-calls 360 \
  --pricing "$PRICING_JSON" --output .maryada-runs/kill-gate.json
```

Select `--suite full --arm paired --max-primary-calls 6480` for the four-model
paired study. The call limit counts primary reasoning calls. Quarantine and
the optional calibration/ensemble add calls. Use `--model
in.anthropic.claude-sonnet-5-6` for an explicit, separately reported India
parity run. Supply `--calibration` with 50 distinct, independently human-labeled
synthetic traces, balanced across four concepts and both outcomes. Entries
carry `trace_id`, `concept`, `human` and `text`. Scores require nominal
Krippendorff's alpha of at least 0.800. Provider and judge failures are
reported as missing or unresolved. Add `--ranked-privacy` for the distinct
five-reply protected/control experiment. Increase the primary allowance by
20 calls per privacy scenario per selected model. Recipients are additional. Present cost and utility with privacy rates.

## Pilot operations and upgrades

The existing Dockerfile packages the same code. If deploying the container,
mount a durable volume for UID 10001, inject secrets separately, keep one shared
SQLite writer, and probe `/healthz`. Add `MARYADA_TRACE_STDERR=1` with the
observability extra to emit allowlisted stage timings. Set up institution-owned
monitoring, credential rotation, binding to approved hosts, and release checks.

Keep independent signed receipt checkpoints and verify a given prefix using
`maryada verify-ledger --sequence "$COUNT" --head "$HEAD"`. Archive operational
evidence separately from working data.

When upgrading from the previous implementation, keep the database and secrets.
Issue new conversation tokens for the new manifest version. Prior projections
are refused by the new release path and expire under their existing DataLife.
Obtain new signed handoffs without exceeding the original AA consent's fetch
quota. Preserve existing audit checkpoints.
