# Known limitations

- Live deployments need an institution-approved AA/FIU bridge. It must verify
  notifications, enforce pre-fetch issuance on its upstream connector, and
  attest the exact account, signed business workflow and BSA/OCR provenance.
  A grant cannot stop a separate FIU system that bypasses the gateway.
- Persistent ingestion supports STORE. VIEW, QUERY and STREAM are rejected
  because this deployment cannot enforce their processing semantics. Schemas
  for ABDM or DigiLocker appear only in the DPI mapping.
- The gateway accepts GST PDF text from the institution's bounded OCR or
  document extraction service. Native PDF parsing and OCR belong in that
  isolated upstream service. No invoice or SMS field can supply financial
  amounts or ledger identity.
- Recognized identifiers are masked. An unfamiliar name or indirectly
  identifying cue can still reach a configured quarantine provider. The
  institution decides what may leave its trust boundary and which provider,
  region, and retention policy are acceptable. Modern Claude thinking can
  remain in the authorized client's earlier history after consent withdrawal.
- Signed transaction evidence can still have source errors. Local templates
  cover narrow CBS formats. Three months of observed account activity, apparent
  payroll, and model categories are evidence, with no guarantee of attribution,
  income stability, product suitability, or a lending outcome.
- SQLite provides a local transactional authority. Keep this deployment on one
  shared durable host/volume. Multi-replica deployment requires an institution
  to supply a shared revocation and release transaction strategy. External
  audit head pinning, key rotation and legal retention are operator duties.
- Local tests prove protocol and policy behavior. Language survival, live
  provider availability, latency, over-refusal, token savings, calibrated
  privacy efficacy, and multi-model results need institution-approved live
  evidence. Both the three-repeat privacy measurement and optional five-reply ranked
  experiment require independent calibration labels and a live run.
