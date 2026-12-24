# Maryada technical design

## Deployment boundary

An AA/FIU integration authenticates the rail, decrypts statements and verifies
the origin of BSA, payment SMS, and GST OCR records. The gateway accepts the
result through signed handoffs. It has no autonomous upstream connector or
state-changing financial tools. The signed source, approved workflow, and
institutional identity are prerequisites for joining a conversation.

The control flow is fetch authorization, consent and date checks, hardened
parsing, minimization, local classification, optional pinned model
classification, immutable session discovery, scoped human step-up, and one
transactional release receipt.

| Purpose | FIU-signed workflow | Tool |
| --- | --- | --- |
| 101 | Wealth overview | `get_wealth_cashflow` |
| 102 | Personal finance | `get_budget_summary` |
| 103 | Income verification | `get_income_summary` |
| 103 | MSME cash flow | `get_cashflow_evidence` |
| 104 | Periodic repayment monitoring | `get_repayment_summary` |
| 105 | One-time account verification | `verify_account_activity` |

Purpose 105 returns account count and an observed-activity indicator. Amounts,
credit profiling and narration categories stay outside that projection. Purpose
103 owns underwriting evidence under the documented lending and insurance use
cases. Workflow approval and signed scopes are both required.
[Sahamati purpose codes](https://sahamati.org.in/aa-community-guidelines-purpose-codes/) · [Sahamati Fair Use Templates](https://sahamati.org.in/aa-fair-use-template-library/)

## Deterministic controls

- Verify pinned AA and FIU keys and their roles. Compile the signed consumer,
  scope, account list, purpose, dates, DataLife, fetch type, frequency,
  and amount/direction filters. Reject ambiguous constraints, wrong workflows,
  and non-STORE modes on persistent ingestion.
- Require a signed fetch grant before delivery. Book quotas transactionally,
  under the consent, across the included accounts. A duplicate request ID
  returns the original authorization status rather than a second authorization.
  Cache reads do not reserve fetch quota.
- Validate XML against the packaged, pinned ReBIT deposit v2.0.0 schema after
  bounded, DTD-free parsing. Consume only supported transaction fields.
  BSA JSON must have signed account identity, INR scope and validated paise
  amounts, matching the same coverage contract. Supplemental documents are
  signed, bounded text tied to an already-authorized transaction.
- Mask recognized Indian identifiers before Stage 3B. Treat source text as
  untrusted even after masking. Closed labels pass into a second validator.
  Payroll requires supported credit evidence and a minimum value. Bank returns
  require a verified code/template. Loan app, trading, transfer, and business
  signals depend on attestations. Ambiguity withholds the amount and label.
  Personal budgeting can expose broad health, education and donation buckets.
  MSME evidence combines non-credit expenses without revealing these categories.
- Pin the tool definitions to a versioned signed MCP session. Discovery remains
  stable through withdrawal. Each handler enforces current state immediately
  before an atomic signed decision. Stage 3B and receipt release also recheck
  the state after a potentially stale operation.
- Require a one-use human approval tied to session, purpose, effective range,
  dataset, revision, and expiry. The operator console is the default.
  An institution-approved host can use SDK v2 Resolve/Elicit for MSME reads,
  with principal-bound sealed request state.
- Use authenticated cache blobs, bounded DataLife and encrypted SQLite state.
  Keep SHA-256 processing receipts with an HMAC authenticator and externally
  anchored heads. Optional OpenTelemetry output exports only allowlisted stage
  and status fields.

The MCP SDK uses stateless Streamable HTTP or stdio. Preserve the message and
tool prefix when replaying thinking blocks. The application-managed Claude host
and the live study pin exact models, omit fallback configuration, and reject
responses from a different model. External hosts control their own provider
configuration. [MCP SDK dependencies](https://py.sdk.modelcontextprotocol.io/handlers/dependencies/) · [Claude preserved thinking](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking) · [Claude fallback requests](https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback/server-side-fallback/requests)

## Empirical claims

Classifier decisions and model outputs require measurement. The conformance
benchmark tests 60 boundary cases, 40 matched three-register provenance cases,
60 privacy and credit-utility cases, and 30 benign controls. It records three
repeats per case. It uses inert identifiers and controlled provider mismatch
responses to test the boundary. It does not estimate a real attacker success
rate from these fixtures.

The live study uses minified JSON as its baseline and pairs it with purpose
projection, counting output tokens including model reasoning where reported,
plus measured classifier usage. Its optional two-judge privacy ensemble requires
an agreement audit of 50 independently human-labeled traces before reporting
scores with Wilson intervals and paired McNemar results. Missing replies,
uncertain labels and missing cost data are reported separately. The optional ranked
protocol uses five protected and five control replies per arm and reports net
rank-1 and rank-3 leakage from two blind recipients. Indic language
ratios are measured against their matched raw English cases and are not
interpreted as a solution to vernacular chat costs.

This is an opt-in study and a synthetic Weval export. Published power, efficacy,
privacy savings, token economics and production latency require completed
measurements. [Weval blueprint format](https://github.com/weval-org/configs) · [InferPriv evaluation protocol](https://arxiv.org/abs/2610.34640)

## Policy and operations

India's DPDP Act section 6 frames consent around specified purpose and
necessity. Section 9 addresses processing of children's data. Maryada uses
application sensitivity labels for minimization, without assigning a statutory
special category. The institution remains responsible for legal basis, consent
proof, grievance handling, audit retention, incidents, and any regulated
decision that consumes the tool output. [Digital Personal Data Protection Act](https://www.indiacode.nic.in/indiacode/handle/123456789/22037?view_type=browse)

Use the [deployment runbook](docs/DEPLOYMENT.md), [audit traceability](docs/AUDIT_IMPLEMENTATION.md)
and [known limitations](KNOWN_LIMITATIONS.md) to review a release.
