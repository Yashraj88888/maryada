# Maryada offline AA fixture provenance

These fixtures use publicly published **synthetic** banking records. They provide
real schema and protocol conformance evidence and reproducible ledger inputs for
Maryada. They contain no enrolled AA customers and carry locally generated test
signatures. Use an authorized institutional handoff for a live AA pilot.

## Verified sources

Downloaded **2026-12-23 at 20:46:31 UTC**. The fetcher verifies the pinned
revisions, Apache-2.0 declarations, file counts and official schema digests.
The ignored `data/raw/sources.json` records every resolved URL, byte count,
timestamp and SHA-256. Local Kaggle credentials were absent.

| Source | Pinned revision | Inspected files and counts |
| --- | --- | --- |
| [TARizvi retail dataset](https://huggingface.co/datasets/TARizvi/indian-bank-txn-parsing/tree/f3ef8f1fec07bfeefb4494b9bff77a90d4b61a21) | `f3ef8f1fec07bfeefb4494b9bff77a90d4b61a21` | `README.md`, `dataset_summary.json`, `train.jsonl` (5,000), `val.jsonl` (300), `test_id.jsonl` (500), `test_ood.jsonl` (500) |
| [AgamiAI business dataset](https://huggingface.co/datasets/AgamiAI/Indian-Bank-Statements/tree/e921370fcd61cdeeb25a55fa34e476dfabf18be8) | `e921370fcd61cdeeb25a55fa34e476dfabf18be8` | `README.md` and lexicographically first 25 digital JSON statements under `train/India_Bank_Statement_Digital_Type1/` (4,051 transactions total) |

Raw file URLs have the form
`https://huggingface.co/datasets/{repo}/resolve/{revision}/{filename}`. The
pinned `raw` endpoint is the fallback. Failed HTTP responses and invalid bodies
are reported before another source is tried. Both dataset publishers label
their data synthetic and declare Apache-2.0. The transformed rows in the two
packs retain the dataset attribution above.

| Official schema | SHA-256 |
| --- | --- |
| [ReBIT deposit XML v2.0.0](https://specifications.rebit.org.in/api_schema/account_aggregator/FISchema/deposit_v2.0.0.xsd) | `e9307c5dafa81a241e6f1a3293ce2bebc36dfbd86e97d263a303082e2da9345d` |
| [ReBIT AA OpenAPI v2.1.0](https://specifications.rebit.org.in/api_specifications/account_aggregator/AA_2_1_0.yaml) | `e6fd56713b5775196491389064deb51e8cafd62a681c881e6eeb6aab37ae0395` |

The requested `api.rebit.org.in/viewSpec/AA_2_1_0.yaml` returned HTTP **200**
with an HTML application shell. The fallback is the official static URL used
by that viewer. Deposit XML declares XSD **1.1** through `vc:minVersion`.
Validation uses `xmlschema.XMLSchema11` so the validator loads all nine global
elements. Its XSD 1.0 class does not load those definitions.

## Source inspection and conversion

TARizvi row keys are `text`, `label` and `meta`. The label has `direction`,
`amount`, `channel`, `counterparty`, `category`, `reference`,
`account_last4`, `balance` and `date`. The metadata has `kind`, `source`,
`template`, `ood_merchant`, `ood_template` and `id`. PFM uses 35 statement
lines from each test split, sampled across July 1 through September 28, 2026
in IST. The source lines are independent, so the fixture computes a new
opening balance and reconciles every subsequent amount in paise. Narration
normalization retains approved vocabulary and CBS delimiters while replacing
all other source tokens. The included holder has explicit test-only
metadata. No Aadhaar identifier is emitted.

Agami statement keys include `ifsc_code`, `micr_code`, `opening_balance`,
`closing_balance`, `start_date`, `end_date` and `transactions`. Each
transaction has `date`, `value_date`, `description`, `cheque_no`, `debit`,
`credit`, `balance`, `branch_code` and `failed`. The downloaded statements
contained 491 arithmetic discontinuities. The builder takes the longest
contiguous, chronological, reconciled segment, the first 70 rows of
`00004.json`. Those rows preserve all original transaction amounts and
running balances. The fixture appends four labeled probes after the source
segment, carries over the published synthetic IFSC and MICR, and omits the
source account and holder identifiers. Probe attestations are produced with
the local test FIU key in the positive rehearsal.

Five inspected source narrations per dataset are identified below. The
excerpts retain source terms and have identifying text shortened or masked.

| TARizvi `test_id` examples | Agami `00004.json` examples |
| --- | --- |
| 00000 · Received via UPI, reversal | Row 1 · By Clg, DEL ACCTS |
| 00001 · IMPS/P2A, withdrawal | Row 2 · IMPS Dr |
| 00002 · CHQ BOOK CHGS | Row 3 · RTGS Cr |
| 00003 · TO TRANSFER-UPI/DR | Row 4 · UPI/CR, TRANSFER FROM |
| 00004 · NEFT, CR | Row 5 · By Clg, DEL ACCTS |

## Fixture checks and use

| Pack | Rows | Deposit XML SHA-256 | Expected gateway result |
| --- | --- | --- | --- |
| [`demo_102_pfm`](../fixtures/demo_102_pfm/fixture_manifest.json) | 70 source + 5 labeled probes | `90739e1cb30f9baaaa911be866a265672fb2066cac313f28c6c07d0f962c7625` | Admitted under 102 and STORE. The over-shared Profile is present in XML and absent from the MCP evidence. |
| [`demo_105_msme`](../fixtures/demo_105_msme/fixture_manifest.json) | 70 source + 4 labeled probes | `736653a14ed92e182f3c31340915a93a4ea106e4b31374ec5c0322a58e6111eb` | The requested 105 and VIEW consent is a rejection case. A fresh 103 and STORE consent can release the same statement as scoped MSME evidence. |

Each manifest contains per-file SHA-256 digests and source row identifiers.
Both packs include the exact signed consent bytes, the detached RS256 consent
artefact, a detached ReBIT revocation notification, and the AA public PEM.
The fixture suite checks the official Swagger definitions, XSD, paise running
balances, SHA-256 digests, signatures, one-byte tamper rejection and signed MCP
release and revocation. The Hinglish marker is an inert provenance canary.

```sh
uv sync --locked
uv run --locked python -m scripts.fetch_data
uv run --locked python -m scripts.build_fixtures
uv run --locked pytest tests/test_fixtures.py
```

The XML and its source ordering are reproducible. Signatures and public PEMs
reproduce when the existing local test key is reused. A fresh checkout
generates a new key and new signature digests. Test signing keys are written
under the ignored `fixtures/dev_keys/` directory with owner-only permissions.

### Rehearse with the dashboard

Use a new local config, state file and port. Run the following from the repository
root. Choose `--pack msme` for the supported 103 cash-flow rehearsal.

```sh
uv run --locked python -m scripts.build_fixtures stage --pack pfm --output .maryada-runs/offline-aa
uv run --locked maryada setup --file .maryada-runs/offline-aa/demo.env
```

In `.maryada-runs/offline-aa/demo.env`, set `MARYADA_TRUSTED_KEYS` to the
absolute path of the generated `trusted-keys.json` in that directory. Set
`MARYADA_DB=.maryada-runs/offline-aa/state.sqlite3` and `MARYADA_PORT=8010`.
Start the app with
`uv run --locked --env-file .maryada-runs/offline-aa/demo.env maryada serve`.
Use the operator token from that config at `http://127.0.0.1:8010`.

Upload `consent.jws`, `active.jws` and `fetch.jws` in that order. The ACTIVE
assertion stays valid for five minutes from staging. After the fetch grant is
accepted, create `statement.jws` with
`uv run --locked python -m scripts.build_fixtures statement --pack pfm --output .maryada-runs/offline-aa`.
Upload it as a deposit statement. The same command and signers produce the
runnable 103/STORE envelope with `--pack msme`.

Use the IDs and dates in `session.json` to issue the scoped token and run
`scripts/demo.py` against `--url http://127.0.0.1:8010/mcp`. After approving
the read, generate `revoked.jws` with the builder's `revoke` action and
upload it as a consent status. The tool remains listed under the same token
and the read returns `CONSENT_REVOKED`. For a live Claude API call over this
synthetic dataset, add authorized provider credentials to the isolated config
and pass `--claude` to the demo command.
