# Consent mapping for adjacent DPI rails

ReBIT v2.0 is the executable rail. The other mappings describe boundaries an
adapter must establish before it can issue a Maryada policy. They do not grant
those rails access to AA tools.

| Policy boundary | ReBIT AA | ABDM V3 consent | DigiLocker requester |
| --- | --- | --- | --- |
| Verified authority | AA-signed artefact plus FIU-signed workflow binding | Verify the HIE-CM permission grant and the HIU and HIP identities | Resolve authorized requester, issuer and subject through certified grant and document APIs |
| Purpose and data | Signed purpose code, consent types, accounts and data filters | Bind purpose and permitted `hiTypes` to the HIU workflow | Bind requester scope and exact document permissions to the approved use |
| Temporal limits | Effective dates, `FIDataRange`, `DataLife`, fetch frequency | Permission date range and `dataEraseAt` | Token expiry is distinct from document processing purpose and retention schedule |
| Withdrawal | Authenticated ordered AA status | Authenticated HIE-CM state and expiry | Requester-token and user-grant revocation |
| Output | Purpose-specific AA evidence | Define a separate approved health-tool manifest | Define a separate approved document-tool manifest |

[ABDM V3 consent API](https://docs.abdm.gov.in/docs/hiecm/v3/api/m3/endpoints/m3-callbacks/04-m3-post-v3-hiu-consent-on-fetch) · [DigiLocker requester resources](https://apisetu.gov.in/digilocker)
