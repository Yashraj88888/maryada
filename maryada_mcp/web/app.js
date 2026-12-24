'use strict';

const byId = (id) => document.getElementById(id);
let operatorToken = '';
let toastTimer;
let refreshInFlight;
let authEpoch = 0;
let suspended = false;

const stageDetails = {
  consent: ['Signed scope', 'The signed consent limits who can request financial data, for which purpose and dates.'],
  vault: ['Vaulted identifiers', 'ReBIT XML is validated and out-of-window rows are dropped. Common Indian identifiers in remarks are masked.'],
  quarantine: ['Bounded extraction', 'Bank-format rules run locally. Ambiguous remarks are batched to a tool-free classifier. Unverified rows are withheld.'],
  approval: ['Human confirmation', 'The request pauses until an operator confirms the signed purpose and exact date window.'],
  receipt: ['Signed decision', 'A tamper-evident receipt is committed before a result can leave the gateway.']
};
const info = {
  hero: ['Consent gateway', 'Maryada sits between an authorized Account Aggregator workflow and Claude. This console shows gateway activity and operator decisions.'],
  overview: ['Gateway overview', 'These counters are read from gateway state and its signed ledger. A dash means the console is disconnected.'],
  statements: ['Available statements', 'The count covers statement partitions still inside their working retention deadline. Live consent is checked again for every read.'],
  pending: ['Pending approvals', 'Claude requests income evidence, then an operator reviews the clipped scope. Approval is single-use and expires.'],
  denied: ['Recorded denials', 'Audit receipts record denial codes for guarded operations. Authentication failures are kept outside this ledger.'],
  flow: ['Consent path', 'Follow the checks applied to a signed deposit statement and a Claude request. The interactive diagram describes the pipeline.'],
  review: ['Human review', 'Review the effective window and purpose. Accepting permits one matching request from the same MCP session.'],
  intake: ['Signed intake', 'Submit the compact JWS produced by your AA or FIU integration. The gateway checks trusted keys, consent scope and payload limits.'],
  receipts: ['Processing receipts', 'Receipts contain decision codes and timing. Verify checks the chain on this gateway. A separately stored head detects a missing tail.']
};
const messages = {
  INVALID_SIGNATURE: 'The signature or signing key could not be verified.',
  INVALID_XML: 'The deposit XML did not pass schema or value checks.',
  INVALID_INPUT: 'Check the payload format and required fields.',
  UNAUTHENTICATED: 'The operator token was rejected.',
  SCOPE_DENIED: 'This operation is outside the consent scope.',
  CONSENT_UNAVAILABLE: 'The referenced consent is unavailable.',
  CONSENT_EXPIRED: 'The consent or approval window has expired.',
  CONSENT_REVOKED: 'The consent is paused or revoked.',
  STALE_STATUS: 'A fresh signed consent status is required.',
  FETCH_AUTHORIZATION_REQUIRED: 'A signed fetch authorization is required before delivering a statement.',
  GATEWAY_SUSPENDED: 'Financial releases and new fetches are paused.',
  MODE_UNSUPPORTED: 'This consent mode is unavailable for stored evidence.',
  NOT_CONFIGURED: 'Configure a live quarantine provider before importing statements.',
  FETCH_LIMIT: 'The consent has reached its fetch limit.',
  CONFLICT: 'This overlaps with a previously registered operation.',
  APPROVAL_DENIED: 'This approval can no longer be changed.',
  LIMIT_EXCEEDED: 'The request exceeded a gateway limit.',
  STORAGE_UNAVAILABLE: 'Gateway storage is unavailable.'
};

function toast(message) {
  const node = byId('toast');
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, 4000);
}

async function api(url, options = {}, token = operatorToken) {
  const response = await fetch(url, {
    ...options,
    headers: { ...options.headers, Authorization: 'Bearer ' + token },
    signal: AbortSignal.timeout(15000),
    cache: 'no-store'
  });
  if (!response.ok) {
    const fault = await response.json().catch(() => ({}));
    throw new Error(messages[fault.error] || 'The gateway could not complete the request.');
  }
  return response.json();
}

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

const time = new Intl.DateTimeFormat('en-IN', {dateStyle:'medium', timeStyle:'short', timeZone:'Asia/Kolkata'});
const number = new Intl.NumberFormat('en-IN');

function timeLabel(value) {
  return time.format(new Date(value)) + ' IST';
}

const flowLabels = {
  'income-verification': 'Income verification',
  'personal-finance': 'Personal finance',
  'wealth-overview': 'Wealth cash flow',
  'repayment-monitoring': 'Repayment monitoring',
  'account-verification': 'Account verification',
  'msme-cashflow': 'MSME cash-flow evidence'
};

function render(data) {
  suspended = Boolean(data.suspended);
  byId('suspend').textContent = suspended ? 'Resume releases' : 'Pause releases';
  byId('available').textContent = number.format(data.available_statements);
  byId('pending').textContent = number.format(data.approvals.length);
  byId('denied').textContent = number.format(data.totals.deny || 0);
  byId('overview-status').textContent = (suspended ? 'Releases paused · ' : '') + 'Updated ' + timeLabel(Date.now()) + ' · ' +
    ({anthropic: 'Claude API', bedrock: 'Bedrock India', unconfigured: 'Provider setup required'}[data.provider] || 'Gateway connected');
  const eventList = byId('events');
  eventList.replaceChildren();
  for (const receipt of data.events) {
    const row = node('tr');
    const outcome = node('td');
    outcome.append(node('span', receipt.outcome, 'badge ' + receipt.outcome));
    if (receipt.reason) outcome.append(document.createTextNode('  ' + receipt.reason));
    row.append(node('td', '#' + receipt.sequence), node('td', receipt.operation), outcome, node('td', timeLabel(receipt.timestamp)));
    eventList.append(row);
  }
  if (!data.events.length) {
    const empty = node('td', 'No decisions have been recorded.', 'empty');
    empty.colSpan = 4;
    const row = node('tr');
    row.append(empty);
    eventList.append(row);
  }
  const approvals = byId('approvals');
  approvals.replaceChildren();
  for (const challenge of data.approvals) {
    const panel = node('article', undefined, 'approval');
    panel.append(node('h3', flowLabels[challenge.purpose] || 'Scope review'), node('p', timeLabel(challenge.start) + ' – ' + timeLabel(challenge.end)));
    panel.append(node('p', 'Approval expires ' + timeLabel(challenge.expires_at)));
    const buttons = node('div', undefined, 'approval-actions');
    const accept = node('button', 'Approve once', 'button button-primary');
    const deny = node('button', 'Decline', 'button button-outline');
    for (const [button, decision] of [[accept, true], [deny, false]]) {
      button.addEventListener('click', async () => {
        accept.disabled = deny.disabled = true;
        try {
          await api('/api/approvals/' + encodeURIComponent(challenge.id), {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({approved: decision})
          });
          toast(decision ? 'Approved. Retry the same request in Claude.' : 'Request declined.');
          await refresh();
        } catch (error) {
          toast(error.message);
          accept.disabled = deny.disabled = false;
        }
      });
    }
    buttons.append(accept, deny);
    panel.append(buttons);
    approvals.append(panel);
  }
  if (!data.approvals.length) approvals.append(node('p', 'No requests are waiting for approval.', 'empty'));
}

function setConnected(value) {
  byId('connect-button').classList.toggle('connected', value);
  byId('connect-label').textContent = value ? 'Disconnect' : 'Connect gateway';
  for (const id of ['refresh', 'verify', 'intake-submit', 'suspend']) byId(id).disabled = !value;
  if (!value) {
    for (const id of ['available', 'pending', 'denied']) byId(id).textContent = '—';
    byId('overview-status').textContent = 'Connect to see live gateway activity.';
    byId('ledger-summary').textContent = 'Recent decisions from the audit ledger.';
    byId('approvals').replaceChildren(node('p', 'Connect to see requests that need approval.', 'empty'));
    const row = node('tr');
    const empty = node('td', 'Connect to see signed receipts.', 'empty');
    empty.colSpan = 4;
    row.append(empty);
    byId('events').replaceChildren(row);
  }
}

async function refresh(showError = true) {
  if (!operatorToken) return;
  if (refreshInFlight) return refreshInFlight;
  const epoch = authEpoch;
  refreshInFlight = api('/api/activity').then((data) => {
    if (epoch === authEpoch) render(data);
  }).catch((error) => {
    if (showError && epoch === authEpoch) toast(error.message);
  }).finally(() => { refreshInFlight = undefined; });
  return refreshInFlight;
}

byId('connect-button').addEventListener('click', () => {
  if (operatorToken) {
    authEpoch++;
    operatorToken = '';
    setConnected(false);
    toast('Disconnected.');
  } else {
    byId('connect-dialog').showModal();
    byId('operator-token').focus();
  }
});

byId('connect-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const input = byId('operator-token');
  const token = input.value.trim();
  byId('connect-submit').disabled = true;
  byId('connect-error').textContent = '';
  try {
    const data = await api('/api/activity', {}, token);
    if (!byId('connect-dialog').open) return;
    authEpoch++;
    operatorToken = token;
    setConnected(true);
    render(data);
    byId('connect-dialog').close();
  } catch (error) {
    byId('connect-error').textContent = error.message;
  } finally {
    input.value = '';
    byId('connect-submit').disabled = false;
  }
});

byId('suspend').addEventListener('click', () => {
  byId('suspension-title').textContent = suspended ? 'Resume releases' : 'Pause releases';
  byId('suspension-copy').textContent = suspended
    ? 'Resume consent checks. Paused requests still require fresh approval.'
    : 'Block financial releases and new fetches immediately. Pending approvals will be cleared.';
  byId('suspension-dialog').showModal();
});

byId('suspension-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const action = byId('suspension-submit');
  action.disabled = true;
  try {
    const result = await api('/api/control/suspension', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({suspended: !suspended})
    });
    byId('suspension-dialog').close();
    toast(result.suspended ? 'Financial releases paused.' : 'Financial releases resumed.');
    await refresh();
  } catch (error) {
    toast(error.message);
  } finally {
    action.disabled = false;
  }
});

byId('refresh').addEventListener('click', () => refresh());
byId('verify').addEventListener('click', async () => {
  const epoch = authEpoch;
  try {
    const result = await api('/api/ledger/verify', {method:'POST'});
    if (authEpoch === epoch) {
      byId('ledger-summary').textContent = result.valid ?
        'Local chain verified · ' + number.format(result.entries) + ' receipts' : 'Receipt chain verification failed.';
    }
  } catch (error) { toast(error.message); }
});

byId('intake').addEventListener('submit', async (event) => {
  event.preventDefault();
  const file = byId('intake-file').files[0];
  if (!file) return;
  if (file.size > 8 * 1024 * 1024) {
    toast(messages.LIMIT_EXCEEDED);
    return;
  }
  const submit = byId('intake-submit');
  submit.disabled = true;
  try {
    const response = await api(byId('intake-type').value, {method:'POST', headers:{'Content-Type':'application/jose'}, body:file});
    toast(response.status === 'accepted' ? 'Signed payload accepted.' : 'This payload was already recorded.');
    byId('intake-file').value = '';
    await refresh();
  } catch (error) { toast(error.message); }
  finally { submit.disabled = !operatorToken; }
});

document.querySelectorAll('[data-close]').forEach((button) => {
  button.addEventListener('click', () => byId(button.dataset.close).close());
});
document.querySelectorAll('[data-info]').forEach((button) => {
  button.addEventListener('click', () => {
    const [title, body] = info[button.dataset.info];
    byId('info-title').textContent = title;
    byId('info-description').textContent = body;
    byId('info-dialog').showModal();
  });
});
document.querySelectorAll('.step').forEach((button) => {
  button.addEventListener('click', () => {
    document.querySelectorAll('.step').forEach((candidate) => candidate.setAttribute('aria-pressed', String(candidate === button)));
    const [title, body] = stageDetails[button.dataset.stage];
    byId('stage-title').textContent = title;
    byId('stage-copy').textContent = body;
  });
});
setInterval(() => { if (!document.hidden) void refresh(false); }, 8000);
