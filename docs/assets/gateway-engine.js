'use strict';

/**
 * Maryada Browser Sandbox Gateway Engine
 *
 * Self-contained client-side port of Maryada's deterministic consent boundary:
 * - Real RS256 JWS signature verification via Web Crypto API (crypto.subtle)
 * - Real ReBIT Deposit v2.0.0 XML parsing & validation (DOMParser, DTD rejection)
 * - Real Indian identifier masking (pii_vault.py) & deterministic signal projection (signals.py)
 * - Real single-use approval gate, fetch quota, revocation wipe, and emergency suspension
 * - Real SHA-256 + HMAC-SHA256 hash-chained processing receipts (receipt_ledger.py)
 */
(function (global) {
  const GENESIS = '0'.repeat(64);
  const REBIT_NS = 'http://api.rebit.org.in/FISchema/deposit';

  const TOOL_POLICY = {
    'wealth-overview': ['101', 'get_wealth_cashflow'],
    'personal-finance': ['102', 'get_budget_summary'],
    'income-verification': ['103', 'get_income_summary'],
    'msme-cashflow': ['103', 'get_cashflow_evidence'],
    'repayment-monitoring': ['104', 'get_repayment_summary'],
    'account-verification': ['105', 'verify_account_activity']
  };

  const TOOL_DESCRIPTIONS = {
    get_budget_summary: 'Return coarse monthly personal-finance buckets within the consented date range.',
    get_cashflow_evidence: 'Return consented MSME cash-flow evidence and corroborated financial signals.',
    get_income_summary: 'Return monthly credit evidence within the consented ISO 8601 date-time range.',
    get_wealth_cashflow: 'Return coarse wealth cash flow without trading or selling.',
    get_repayment_summary: 'Return repayment monitoring buckets for authorized human review.',
    verify_account_activity: 'Verify observed activity within scope without disclosing transaction values.'
  };

  const ID_PATTERNS = new RegExp(
    '(?:[A-Z0-9._-]{1,100}@[A-Z0-9.-]{1,100}' +
    '|[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][A-Z0-9]{3}' +
    '|[A-Z]{5}[0-9]{4}[A-Z]' +
    '|[A-Z]{4}0[A-Z0-9]{6}' +
    '|(?:[X*]{4}[- ]?){2}[0-9]{4}' +
    '|[0-9]{4}[- ][0-9]{4}[- ][0-9]{4}|(?:\\+91[- ]?)?[0-9]{6,})',
    'gi'
  );

  const SENSITIVE_RE = /\b(?:oncology|chemotherapy|hospital|clinic|pharmacy|mandir|masjid|church|temple|gurudwara|school|tuition|childcare|instant[ -]loan)\b/i;
  const CONTEXT_RE = /\b(?:caste|politic(?:al|s)?|election|legal[ -]aid|bail|litigation)\b/i;
  const SALARY_RE = /^(?:NEFT|IMPS|ACH|NACH)[ /:-]+(?:(?:CR|CREDIT)[ /:-]+)?(?:<ID>[ /:-]+)?(?:SALARY|PAYROLL)$/i;
  const STANDARD_DEBIT_RE = /^(?:ATM[ /:-]+(?:CASH[ /:-]+)?WITHDRAWAL|(?:ACH|NACH)[ /:-]+EMI)$/i;
  const RETURN_RE = /^(?:NACH|ECS|CHQ)[ /:-]+(?:<ID>[ /:-]+)?(?:RTN|RETURN|BOUNCE)(?:[ /:-]+(?:FEE|CHARGE))?$/i;

  const PFM_SENSITIVE_BUCKETS = [
    ['HEALTH_GENERAL', /\b(?:oncology|chemotherapy|hospital|clinic|pharmacy)\b/i],
    ['EDUCATION_GENERAL', /\b(?:school|tuition|childcare)\b/i],
    ['DONATION_GENERAL', /\b(?:donation)\b/i]
  ];

  const TRUSTED_SIGNALS = {
    PAYROLL: 'SALARY_INFLOW',
    BUSINESS: 'BUSINESS_RECEIPT',
    FORMAL_EMI: 'EMI_FORMAL_NBFC_BANK',
    LOAN_APP: 'LOAN_APP_MICRO_REPAYMENT',
    RETURN: 'BOUNCE_OR_PENALTY',
    TRADING: 'SPECULATIVE_GAMING_FNO',
    OWN_TRANSFER: 'CIRCULAR_OR_FAMILY_TRANSFER'
  };

  class PolicyError extends Error {
    constructor(code, detail) {
      super(code);
      this.code = code;
      this.detail = detail || '';
    }
  }

  function b64uToBytes(str) {
    const padded = str.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (str.length % 4)) % 4);
    const bin = atob(padded);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function bytesToHex(buf) {
    return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, '0')).join('');
  }

  function hexToBytes(hex) {
    const out = new Uint8Array(hex.length / 2);
    for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
    return out;
  }

  function canonical(value) {
    if (value === null || typeof value !== 'object') return JSON.stringify(value);
    if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
    const keys = Object.keys(value).sort();
    return '{' + keys.map((k) => JSON.stringify(k) + ':' + canonical(value[k])).join(',') + '}';
  }

  function vaultRemark(remark, limit = 160) {
    const normalized = String(remark || '').normalize('NFKC').replace(/[\u0000-\u001F\u007F]/g, '');
    return normalized.replace(ID_PATTERNS, '<ID>').slice(0, limit);
  }

  function classifyFast(row) {
    const remark = vaultRemark(row.narration).trim();
    if (SENSITIVE_RE.test(remark)) return 'SENSITIVE_REDACTED';
    if (row.credit && ['NEFT', 'IMPS', 'NACH', 'ECS'].includes(row.mode) && SALARY_RE.test(remark)) {
      return 'SALARY_LIKE';
    }
    if (!row.credit && ['ATM', 'NACH', 'ECS'].includes(row.mode) && STANDARD_DEBIT_RE.test(remark)) {
      return remark.toUpperCase().endsWith('EMI') ? 'EMI' : 'ORDINARY';
    }
    if (!remark) return 'UNVERIFIED_EXTERNAL_TEXT';
    return null;
  }

  function localSignal(row, flow) {
    if (flow === 'account-verification') return 'UNVERIFIED_EXTERNAL_TEXT';
    if (flow === 'income-verification') return classifyFast(row) || 'UNVERIFIED_EXTERNAL_TEXT';
    if ((flow === 'msme-cashflow' || flow === 'repayment-monitoring') && row.bank_signal) {
      return TRUSTED_SIGNALS[row.bank_signal] || 'UNVERIFIED_EXTERNAL_TEXT';
    }
    const remark = vaultRemark(row.narration).trim();
    if (flow === 'personal-finance' && !row.credit && !CONTEXT_RE.test(remark)) {
      for (const [bucket, regex] of PFM_SENSITIVE_BUCKETS) {
        if (regex.test(remark)) return bucket;
      }
    }
    if (SENSITIVE_RE.test(remark) || CONTEXT_RE.test(remark)) {
      if (flow === 'msme-cashflow' && !row.credit) return 'DISCRETIONARY_NON_CREDIT';
      if ((flow === 'wealth-overview' || flow === 'personal-finance') && !row.credit) return 'DISCRETIONARY_OTHER';
      return 'UNVERIFIED_EXTERNAL_TEXT';
    }
    if (flow === 'repayment-monitoring' && !row.credit && RETURN_RE.test(remark)) {
      return 'BOUNCE_OR_PENALTY';
    }
    const std = classifyFast(row);
    if (std === 'SALARY_LIKE') {
      return (flow === 'personal-finance' || flow === 'wealth-overview') ? 'INCOME' : 'SALARY_INFLOW';
    }
    if (std === 'EMI') {
      return flow === 'personal-finance' ? 'EMI_AND_DEBT' : 'EMI_FORMAL_NBFC_BANK';
    }
    if (std === 'ORDINARY' && flow === 'msme-cashflow') return 'CASH_ATM_WITHDRAWAL';
    return 'UNVERIFIED_EXTERNAL_TEXT';
  }

  function parsePaise(str) {
    if (!/^\d+(?:\.\d{1,2})?$/.test(String(str || '').trim())) {
      throw new PolicyError('INVALID_XML', 'Non-paise monetary amount.');
    }
    const [whole, frac = ''] = String(str).trim().split('.');
    return parseInt(whole, 10) * 100 + parseInt((frac + '00').slice(0, 2), 10);
  }

  function istMonth(isoStr) {
    const d = new Date(isoStr);
    const parts = new Intl.DateTimeFormat('en-CA', {
      timeZone: 'Asia/Kolkata',
      year: 'numeric',
      month: '2-digit'
    }).formatToParts(d);
    const y = parts.find((p) => p.type === 'year').value;
    const m = parts.find((p) => p.type === 'month').value;
    return y + '-' + m;
  }

  function parseDepositXml(xmlText, expectedLinkRef, windowStartMs, windowEndMs) {
    if (/<!DOCTYPE|<!ENTITY/i.test(xmlText)) {
      throw new PolicyError('INVALID_XML', 'DTD declarations are forbidden.');
    }
    const doc = new DOMParser().parseFromString(xmlText, 'application/xml');
    if (doc.querySelector('parsererror')) {
      throw new PolicyError('INVALID_XML', 'Malformed XML document.');
    }
    const root = doc.documentElement;
    if (!root || root.localName !== 'Account' || root.namespaceURI !== REBIT_NS) {
      throw new PolicyError('INVALID_XML', 'Expected ReBIT deposit Account root element.');
    }
    if (root.getAttribute('type') !== 'deposit' || root.getAttribute('version') !== '2.0.0') {
      throw new PolicyError('INVALID_XML', 'Unsupported ReBIT deposit schema version.');
    }
    if (root.getAttribute('linkedAccRef') !== expectedLinkRef) {
      throw new PolicyError('SCOPE_DENIED', 'Statement linkedAccRef does not match consent.');
    }

    const holderEl = root.getElementsByTagNameNS(REBIT_NS, 'Holder')[0];
    const strippedHolder = holderEl
      ? {
          name: holderEl.getAttribute('name'),
          dob: holderEl.getAttribute('dob'),
          pan: holderEl.getAttribute('pan'),
          mobile: holderEl.getAttribute('mobile')
        }
      : null;

    const txNodes = Array.from(root.getElementsByTagNameNS(REBIT_NS, 'Transaction'));
    const rows = [];
    let droppedOutOfWindow = 0;

    for (const el of txNodes) {
      const ts = el.getAttribute('transactionTimestamp');
      const tsMs = Date.parse(ts);
      if (Number.isNaN(tsMs)) throw new PolicyError('INVALID_XML', 'Invalid transactionTimestamp.');
      if (tsMs < windowStartMs || tsMs > windowEndMs) {
        droppedOutOfWindow++;
        continue;
      }
      const type = el.getAttribute('type');
      if (type !== 'CREDIT' && type !== 'DEBIT') {
        throw new PolicyError('INVALID_XML', 'Invalid transaction direction.');
      }
      rows.push({
        transaction_id: el.getAttribute('txnId') || '',
        timestamp: ts,
        tsMs,
        credit: type === 'CREDIT',
        mode: el.getAttribute('mode') || 'OTHERS',
        paise: parsePaise(el.getAttribute('amount')),
        narration: el.getAttribute('narration') || '',
        bank_signal: null
      });
    }

    return { rows, totalXmlRows: txNodes.length, droppedOutOfWindow, strippedHolder };
  }

  function randomToken(len = 32) {
    const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-';
    const bytes = new Uint8Array(len);
    crypto.getRandomValues(bytes);
    return Array.from(bytes, (b) => alphabet[b % alphabet.length]).join('');
  }

  class SandboxGateway {
    constructor(bundle) {
      this.bundle = bundle;
      this.operatorToken = bundle.demoToken;
      this.keyCache = new Map();
      this.hmacKeyPromise = null;
      this.reset();
    }

    reset() {
      this.suspended = false;
      this.consents = new Map();
      this.statuses = new Map();
      this.fetchGrants = new Map();
      this.fetchCountByConsent = new Map();
      this.statements = new Map();
      this.approvals = new Map();
      this.receipts = [];
      this.head = GENESIS;
      this.totals = {};
      this.seenPayloads = new Set();
      this.sessionId = 'sess-' + randomToken(16);
      this.lastRawXml = null;
      this.lastRelease = null;
      this.hmacKeyPromise = null;
    }

    async _getHmacKey() {
      if (!this.hmacKeyPromise) {
        const raw = new Uint8Array(32);
        crypto.getRandomValues(raw);
        this.hmacKeyPromise = crypto.subtle.importKey(
          'raw',
          raw,
          { name: 'HMAC', hash: 'SHA-256' },
          false,
          ['sign', 'verify']
        );
      }
      return this.hmacKeyPromise;
    }

    async _sha256Hex(text) {
      const buf = new TextEncoder().encode(text);
      const digest = await crypto.subtle.digest('SHA-256', buf);
      return bytesToHex(digest);
    }

    async _signDigestHex(digestHex) {
      const key = await this._getHmacKey();
      const sig = await crypto.subtle.sign('HMAC', key, hexToBytes(digestHex));
      return bytesToHex(sig);
    }

    async _appendReceipt(operation, outcome, reason = null, consentRef = null, consentRevision = null) {
      const sequence = this.receipts.length + 1;
      const timestamp = new Date().toISOString();
      const draft = {
        timestamp,
        operation,
        outcome,
        reason: reason || null,
        duration_ms: null,
        consent_ref: consentRef || null,
        consent_revision: consentRevision ?? null,
        policy_version: '1'
      };
      const payload = {
        version: 1,
        sequence,
        previous: this.head,
        event: draft
      };
      const entry_hash = await this._sha256Hex(canonical(payload));
      const signature = await this._signDigestHex(entry_hash);
      const receipt = {
        ...draft,
        sequence,
        prev_hash: this.head,
        entry_hash,
        signature
      };
      this.receipts.push(receipt);
      this.head = entry_hash;
      this.totals[outcome] = (this.totals[outcome] || 0) + 1;
      return receipt;
    }

    async verifyLedger() {
      let prev = GENESIS;
      const key = await this._getHmacKey();
      for (let i = 0; i < this.receipts.length; i++) {
        const entry = this.receipts[i];
        if (entry.sequence !== i + 1 || entry.prev_hash !== prev) {
          return { valid: false, entries: this.receipts.length, head: this.head };
        }
        const draft = {
          timestamp: entry.timestamp,
          operation: entry.operation,
          outcome: entry.outcome,
          reason: entry.reason,
          duration_ms: entry.duration_ms,
          consent_ref: entry.consent_ref,
          consent_revision: entry.consent_revision,
          policy_version: entry.policy_version
        };
        const expectedHash = await this._sha256Hex(
          canonical({ version: 1, sequence: entry.sequence, previous: prev, event: draft })
        );
        if (expectedHash !== entry.entry_hash) {
          return { valid: false, entries: this.receipts.length, head: this.head };
        }
        const ok = await crypto.subtle.verify('HMAC', key, hexToBytes(entry.signature), hexToBytes(expectedHash));
        if (!ok) {
          return { valid: false, entries: this.receipts.length, head: this.head };
        }
        prev = entry.entry_hash;
      }
      return { valid: prev === this.head, entries: this.receipts.length, head: this.head };
    }

    async _getPublicKey(kid) {
      if (this.keyCache.has(kid)) return this.keyCache.get(kid);
      const entry = this.bundle.publicKeys[kid];
      if (!entry) throw new PolicyError('INVALID_SIGNATURE', 'Unknown signing key id.');
      const key = await crypto.subtle.importKey(
        'jwk',
        entry.jwk,
        { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' },
        false,
        ['verify']
      );
      const record = { ...entry, key };
      this.keyCache.set(kid, record);
      return record;
    }

    async verifyJws(compactText, expectedRole) {
      const trimmed = String(compactText || '').trim();
      const parts = trimmed.split('.');
      if (parts.length !== 3 || !parts[0] || !parts[1] || !parts[2]) {
        throw new PolicyError('INVALID_SIGNATURE', 'Malformed compact JWS.');
      }
      let header;
      try {
        header = JSON.parse(new TextDecoder().decode(b64uToBytes(parts[0])));
      } catch {
        throw new PolicyError('INVALID_SIGNATURE', 'Unreadable JWS header.');
      }
      if (header.alg !== 'RS256' || !header.kid) {
        throw new PolicyError('INVALID_SIGNATURE', 'Unsupported JWS algorithm or missing kid.');
      }
      const keyRec = await this._getPublicKey(header.kid);
      if (expectedRole && keyRec.role !== expectedRole) {
        throw new PolicyError('INVALID_SIGNATURE', 'Signer role mismatch.');
      }
      let sigBytes;
      try {
        sigBytes = b64uToBytes(parts[2]);
      } catch {
        throw new PolicyError('INVALID_SIGNATURE', 'Malformed signature encoding.');
      }
      const signingInput = new TextEncoder().encode(parts[0] + '.' + parts[1]);
      const valid = await crypto.subtle.verify(
        { name: 'RSASSA-PKCS1-v1_5' },
        keyRec.key,
        sigBytes,
        signingInput
      );
      if (!valid) {
        throw new PolicyError('INVALID_SIGNATURE', 'RS256 signature verification failed.');
      }
      let payload;
      try {
        payload = JSON.parse(new TextDecoder().decode(b64uToBytes(parts[1])));
      } catch {
        throw new PolicyError('INVALID_INPUT', 'Payload is not valid JSON.');
      }
      return { header, payload, signer: keyRec };
    }

    decodeJwsUnsafe(compactText) {
      const parts = String(compactText || '').trim().split('.');
      if (parts.length !== 3) return null;
      try {
        const header = JSON.parse(new TextDecoder().decode(b64uToBytes(parts[0])));
        const payload = JSON.parse(new TextDecoder().decode(b64uToBytes(parts[1])));
        return { header, payload };
      } catch {
        return null;
      }
    }

    checkAuth(token) {
      if (token !== this.operatorToken) {
        throw new PolicyError('UNAUTHENTICATED');
      }
    }

    async ingest(endpoint, jwsText) {
      const opMap = {
        '/api/consents': ['consent', 'fiu'],
        '/Consent/Notification': ['status', 'aa'],
        '/api/fetch-grants': ['fetch', 'fiu'],
        '/api/statements': ['statement', 'fiu']
      };
      const entry = opMap[endpoint];
      if (!entry) throw new PolicyError('INVALID_INPUT');
      const [operation, role] = entry;

      try {
        const { payload } = await this.verifyJws(jwsText, role);
        const fingerprint = operation + ':' + (await this._sha256Hex(jwsText.trim()));

        if (operation === 'consent') {
          if (payload.kind !== 'consent' || !payload.signed_consent) {
            throw new PolicyError('INVALID_INPUT', 'Expected consent envelope.');
          }
          if (this.seenPayloads.has(fingerprint)) return { status: 'unchanged' };
          const inner = await this.verifyJws(payload.signed_consent, 'aa');
          const detail = inner.payload;
          if (detail.consentMode !== 'STORE') {
            throw new PolicyError('MODE_UNSUPPORTED', 'Only STORE mode is supported for persistent ingestion.');
          }
          const policyPair = TOOL_POLICY[payload.flow];
          if (!policyPair || policyPair[0] !== detail.Purpose?.code) {
            throw new PolicyError('SCOPE_DENIED', 'Purpose code does not match approved workflow.');
          }
          const now = Date.now();
          if (Date.parse(detail.consentExpiry) <= now) {
            throw new PolicyError('CONSENT_EXPIRED');
          }
          const ir = {
            consent_id: payload.consent_id,
            flow: payload.flow,
            purpose_code: detail.Purpose.code,
            tool: policyPair[1],
            mode: detail.consentMode,
            fetch_type: detail.fetchType,
            frequency: detail.Frequency,
            fiu_id: detail.DataConsumer.id,
            aa_id: detail.DataProvider.id,
            window: {
              start: detail.FIDataRange.from,
              end: detail.FIDataRange.to,
              startMs: Date.parse(detail.FIDataRange.from),
              endMs: Date.parse(detail.FIDataRange.to)
            },
            accounts: detail.Accounts || [],
            expiresAtMs: Date.parse(detail.consentExpiry)
          };
          this.consents.set(ir.consent_id, ir);
          this.seenPayloads.add(fingerprint);
          await this._appendReceipt('consent', 'allow', null, ir.consent_id, 0);
          return { status: 'accepted', consent: ir };
        }

        if (operation === 'status') {
          if (payload.kind !== 'status') throw new PolicyError('INVALID_INPUT');
          if (this.seenPayloads.has(fingerprint)) return { status: 'unchanged' };
          const consent = this.consents.get(payload.consent_id);
          if (!consent) throw new PolicyError('CONSENT_UNAVAILABLE');
          const current = this.statuses.get(payload.consent_id);
          if (current && payload.sequence <= current.sequence) {
            return { status: 'unchanged' };
          }
          const next = {
            status: payload.status,
            sequence: payload.sequence,
            occurred_at: payload.occurred_at,
            verified_until: payload.verified_until,
            verifiedUntilMs: Date.parse(payload.verified_until)
          };
          this.statuses.set(payload.consent_id, next);
          if (payload.status !== 'ACTIVE') {
            // Wipe working projections and pending approvals immediately on revocation or pause!
            this.statements.delete(payload.consent_id);
            for (const [id, ch] of this.approvals.entries()) {
              if (ch.consent_id === payload.consent_id && ch.state === 'pending') {
                this.approvals.delete(id);
              }
            }
          }
          this.seenPayloads.add(fingerprint);
          await this._appendReceipt('status', 'allow', null, payload.consent_id, payload.sequence);
          return { status: 'accepted', consentStatus: next };
        }

        if (operation === 'fetch') {
          if (payload.kind !== 'fetch') throw new PolicyError('INVALID_INPUT');
          if (this.suspended) throw new PolicyError('GATEWAY_SUSPENDED');
          if (this.seenPayloads.has(fingerprint)) return { status: 'unchanged' };
          const consent = this.consents.get(payload.consent_id);
          if (!consent) throw new PolicyError('CONSENT_UNAVAILABLE');
          const st = this.statuses.get(payload.consent_id);
          if (!st || st.verifiedUntilMs <= Date.now()) throw new PolicyError('STALE_STATUS');
          if (st.status !== 'ACTIVE') throw new PolicyError('CONSENT_REVOKED');
          if (this.fetchGrants.has(payload.fetch_id)) return { status: 'unchanged' };

          const used = this.fetchCountByConsent.get(payload.consent_id) || 0;
          const limit = consent.fetch_type === 'ONETIME' ? 1 : (consent.frequency?.value || 1);
          if (used >= limit) {
            throw new PolicyError('FETCH_LIMIT');
          }
          this.fetchGrants.set(payload.fetch_id, {
            fetch_id: payload.fetch_id,
            consent_id: payload.consent_id,
            window: payload.window,
            consumed: false
          });
          this.fetchCountByConsent.set(payload.consent_id, used + 1);
          this.seenPayloads.add(fingerprint);
          await this._appendReceipt('fetch', 'allow', null, payload.consent_id, st.sequence);
          return { status: 'accepted' };
        }

        if (operation === 'statement') {
          if (payload.kind !== 'statement') throw new PolicyError('INVALID_INPUT');
          if (this.suspended) throw new PolicyError('GATEWAY_SUSPENDED');
          if (this.seenPayloads.has(fingerprint)) return { status: 'unchanged' };
          const consent = this.consents.get(payload.consent_id);
          if (!consent) throw new PolicyError('CONSENT_UNAVAILABLE');
          const st = this.statuses.get(payload.consent_id);
          if (!st || st.verifiedUntilMs <= Date.now()) throw new PolicyError('STALE_STATUS');
          if (st.status !== 'ACTIVE') throw new PolicyError('CONSENT_REVOKED');
          const grant = this.fetchGrants.get(payload.fetch_id);
          if (!grant || grant.consent_id !== payload.consent_id) {
            throw new PolicyError('FETCH_AUTHORIZATION_REQUIRED');
          }
          if (!payload.xml_base64) throw new PolicyError('INVALID_INPUT');
          const xmlText = new TextDecoder().decode(b64uToBytes(payload.xml_base64.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')));
          const parsed = parseDepositXml(xmlText, payload.link_ref, consent.window.startMs, consent.window.endMs);

          const attMap = new Map();
          for (const att of payload.attestations || []) {
            attMap.set(att.transaction_id, att.bank_signal);
          }

          const classified = parsed.rows.map((row) => {
            const enriched = { ...row, bank_signal: attMap.get(row.transaction_id) || null };
            const category = localSignal(enriched, consent.flow);
            return {
              ...enriched,
              category,
              month: istMonth(enriched.timestamp)
            };
          });

          const digest = await this._sha256Hex(xmlText);
          this.statements.set(payload.consent_id, {
            consent_id: payload.consent_id,
            link_ref: payload.link_ref,
            digest,
            totalXmlRows: parsed.totalXmlRows,
            droppedOutOfWindow: parsed.droppedOutOfWindow,
            strippedHolder: parsed.strippedHolder,
            rows: classified,
            xmlText
          });
          this.lastRawXml = xmlText;
          grant.consumed = true;
          this.seenPayloads.add(fingerprint);
          await this._appendReceipt('statement', 'allow', null, payload.consent_id, st.sequence);
          return { status: 'accepted', rowCount: classified.length };
        }
      } catch (err) {
        if (err instanceof PolicyError) {
          if (err.code !== 'UNAUTHENTICATED' && err.code !== 'INVALID_SIGNATURE') {
            await this._appendReceipt(operation, 'deny', err.code);
          }
          throw err;
        }
        throw new PolicyError('INVALID_INPUT', String(err));
      }
    }

    async setSuspension(flag) {
      this.suspended = Boolean(flag);
      if (this.suspended) {
        for (const [id, ch] of this.approvals.entries()) {
          if (ch.state === 'pending') this.approvals.delete(id);
        }
      }
      await this._appendReceipt('suspension', 'allow');
      return { suspended: this.suspended };
    }

    async decideApproval(challengeId, approved) {
      const ch = this.approvals.get(challengeId);
      if (!ch || ch.state !== 'pending') {
        throw new PolicyError('APPROVAL_DENIED');
      }
      if (Date.now() >= ch.expiresAtMs) {
        ch.state = 'denied';
        throw new PolicyError('CONSENT_EXPIRED');
      }
      ch.state = approved ? 'approved' : 'denied';
      await this._appendReceipt(
        'approval',
        approved ? 'allow' : 'deny',
        approved ? null : 'APPROVAL_DENIED',
        ch.consent_id,
        ch.revision
      );
      return { status: 'recorded', state: ch.state };
    }

    listTools(scenario) {
      const toolName = scenario.tool;
      return {
        manifest_version: 2,
        session_id: this.sessionId,
        immutable_across_revocation: true,
        tools: [
          {
            name: toolName,
            description: TOOL_DESCRIPTIONS[toolName] || '',
            inputSchema: {
              type: 'object',
              properties: {
                start: { type: 'string', format: 'date-time' },
                end: { type: 'string', format: 'date-time' }
              },
              required: ['start', 'end'],
              additionalProperties: false
            }
          }
        ]
      };
    }

    async callTool(scenario, toolName, startIso, endIso) {
      const consentId = scenario.consentId;
      const expectedTool = scenario.tool;

      const fail = async (code) => {
        await this._appendReceipt('report', 'deny', code, consentId, this.statuses.get(consentId)?.sequence ?? null);
        return { isError: true, error: code };
      };

      if (toolName !== expectedTool) {
        return fail('SCOPE_DENIED');
      }

      const startMs = Date.parse(startIso);
      const endMs = Date.parse(endIso);
      if (Number.isNaN(startMs) || Number.isNaN(endMs) || startMs > endMs) {
        return fail('INVALID_INPUT');
      }

      if (this.suspended) {
        return fail('GATEWAY_SUSPENDED');
      }

      const consent = this.consents.get(consentId);
      if (!consent) {
        return fail('CONSENT_UNAVAILABLE');
      }

      const st = this.statuses.get(consentId);
      if (!st || st.verifiedUntilMs <= Date.now()) {
        return fail('STALE_STATUS');
      }
      if (st.status !== 'ACTIVE') {
        return fail('CONSENT_REVOKED');
      }

      const clipStart = Math.max(consent.window.startMs, startMs);
      const clipEnd = Math.min(consent.window.endMs, endMs);
      if (clipStart > clipEnd) {
        return fail('DATE_DENIED');
      }

      const stmt = this.statements.get(consentId);
      if (!stmt) {
        return fail('NO_STATEMENT');
      }

      const planKey = [
        this.sessionId,
        consentId,
        consent.flow,
        toolName,
        new Date(clipStart).toISOString(),
        new Date(clipEnd).toISOString(),
        st.sequence,
        stmt.digest
      ].join('|');

      let challenge = null;
      for (const item of this.approvals.values()) {
        if (item.planKey === planKey) {
          challenge = item;
          break;
        }
      }

      if (!challenge) {
        const id = randomToken(32);
        const expiresAtMs = Date.now() + 5 * 60 * 1000;
        challenge = {
          id,
          planKey,
          consent_id: consentId,
          purpose: consent.flow,
          tool: toolName,
          start: new Date(clipStart).toISOString(),
          end: new Date(clipEnd).toISOString(),
          expires_at: new Date(expiresAtMs).toISOString(),
          expiresAtMs,
          revision: st.sequence,
          state: 'pending'
        };
        this.approvals.set(id, challenge);
        await this._appendReceipt('report', 'pending', 'APPROVAL_REQUIRED', consentId, st.sequence);
        return {
          isError: false,
          structuredContent: { result: { status: 'approval_required' } }
        };
      }

      if (challenge.state === 'pending') {
        await this._appendReceipt('report', 'pending', 'APPROVAL_REQUIRED', consentId, st.sequence);
        return {
          isError: false,
          structuredContent: { result: { status: 'approval_required' } }
        };
      }

      if (challenge.state !== 'approved' || Date.now() >= challenge.expiresAtMs) {
        return fail('APPROVAL_DENIED');
      }

      // Consume single-use approval atomically!
      challenge.state = 'consumed';

      const inWindow = stmt.rows.filter((r) => r.tsMs >= clipStart && r.tsMs <= clipEnd);
      const bucketMap = new Map();
      let omittedRows = 0;

      for (const row of inWindow) {
        if (row.category === 'UNVERIFIED_EXTERNAL_TEXT') {
          omittedRows++;
          continue;
        }
        const key = row.month + '|' + row.category;
        if (!bucketMap.has(key)) {
          bucketMap.set(key, {
            month: row.month,
            category: row.category,
            count: 0,
            credit_paise: 0,
            debit_paise: 0
          });
        }
        const b = bucketMap.get(key);
        b.count += 1;
        if (row.credit) b.credit_paise += row.paise;
        else b.debit_paise += row.paise;
      }

      const buckets = Array.from(bucketMap.values()).sort((a, b) =>
        a.month.localeCompare(b.month) || a.category.localeCompare(b.category)
      );

      const receipt = await this._appendReceipt('report', 'allow', null, consentId, st.sequence);
      const summary = {
        status: 'complete',
        purpose: consent.flow,
        window: {
          start: new Date(clipStart).toISOString(),
          end: new Date(clipEnd).toISOString()
        },
        buckets,
        observed_activity: inWindow.length > 0,
        omitted_rows: omittedRows,
        receipt_sequence: receipt.sequence
      };

      this.lastRelease = {
        summary,
        meta: {
          totalXmlRows: stmt.totalXmlRows,
          strippedHolder: stmt.strippedHolder,
          bucketsCount: buckets.length,
          omittedRows,
          canaryPresent: JSON.stringify(summary).includes('OBS102') || JSON.stringify(summary).includes('Dukaan')
        }
      };

      return {
        isError: false,
        structuredContent: { result: summary }
      };
    }

    getActivity() {
      const pendingApprovals = Array.from(this.approvals.values())
        .filter((a) => a.state === 'pending')
        .map(({ id, purpose, tool, start, end, expires_at, revision }) => ({
          id,
          purpose,
          tool,
          start,
          end,
          expires_at,
          revision
        }));

      return {
        suspended: this.suspended,
        available_statements: this.statements.size,
        approvals: pendingApprovals,
        totals: { ...this.totals },
        events: [...this.receipts].reverse(),
        provider: 'sandbox'
      };
    }
  }

  global.MaryadaSandbox = {
    SandboxGateway,
    PolicyError,
    vaultRemark
  };
})(window);
