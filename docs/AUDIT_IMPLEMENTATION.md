# BFSI audit implementation and release gates

| Audit item | Implementation and verification |
| --- | --- |
| Business pivot | README and technical design position the gateway after AA/FIU and BSA, with separate PFM, wealth, MSME, repayment and one-time verification projections. |
| Stable 5.6 manifest | Versioned signed binding, immutable `tools/list`, and live per-call state. SDK tests cover manifest equality before and after revocation and suspension. |
| Exact provider controls | Direct and India Bedrock identity checks, no fallback opt-in, zero-tool quarantine, bounded failure behavior, and host-owned dispatch before tools run. |
| Quota and private evidence | Pre-fetch grants, ambiguity denial, ReBIT and BSA ingestion, purpose and scope filters, local identifier masking, trusted credit signal checks and expiring encrypted projections. |
| Human approval and suspension | Console review, early release denial, supported SDK elicitation on approved MSME hosts, receipt chain and operator suspension tests. |
| 270 matched cases | 60 boundary, 120 three-register source-isolation cases, 60 privacy/utility and 30 benign. The 60-case kill-gate includes 20 cases in each core family. Exports include inert canaries, matched narratives, multi-turn workflows, and synthetic XML, SMS and GST PDF fixtures. |
| Model research | Raw minified JSON, calibrated two-judge and optional ranked privacy measurement, cost and usage tracking, provider identity pin, case-level Wilson intervals and paired McNemar reporting. Fixture results are not substitute data for a paid run. |
| Provider inputs and external work | Requires trust keys, signed AA/FIU handoffs, approved provider accounts, anonymized CBS samples, dated pricing, and 50 independently labeled traces. No survey, publication, or Weval submission is implied by the local export. |

## Decisions grounded in primary specifications

- Purpose 105 follows the account-verification scope. MSME lending uses
  purpose 103 with an explicitly approved transaction-evidence flow.
  [Sahamati Fair Use Templates](https://sahamati.org.in/aa-fair-use-template-library/)
- Both Haiku 5.5 and Sonnet 5.6 have documented AWS India inference profiles.
  Runtime capture verifies the exact model or documented foundation ID and
  rejects absent identity. [AWS Haiku 5.5](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-5-5.html) · [AWS Sonnet 5.6](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-sonnet-5-6.html)
- Scope applies after the FIU's own regulated approvals. The application
  ships signed refusal receipts as evidence for review, with no asserted
  regulatory certification or live cost savings.

## Evidence required before a real pilot

1. Verify the institution's transport, trust store, purpose and account
   bindings with real authorized fixtures. Review status ordering,
   DPU treatment, authority over the FX and cost sheet, and retention settings.
2. Exercise token issuance, approved MCP hosts, step-up, withdrawal and
   emergency suspension with the intended model profiles and network layout.
3. Profile institution-approved anonymized CBS formats. Complete the kill-gate,
   calibrate privacy judging and publish measured results only after review.
4. Use the three-minute live demonstration in the deployment runbook. Public
   reports, partner interviews and Weval publication need the corresponding
   evidence and authorization.
