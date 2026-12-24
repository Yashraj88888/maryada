'use strict';

const byId = (id) => document.getElementById(id);
const bundle = window.MARYADA_DEMO_BUNDLE;
const gateway = new window.MaryadaSandbox.SandboxGateway(bundle);

let connected = false;
let toastTimer;

const stageDetails = {
  consent: ['Signed scope', 'The signed consent limits who can request financial data, for which purpose and dates.'],
  vault: ['Vaulted identifiers', 'ReBIT XML is validated and out-of-window rows are dropped. Common Indian identifiers in remarks are masked.'],
  quarantine: ['Bounded extraction', 'Bank-format rules run locally. Ambiguous remarks are batched to a tool-free classifier. Unverified rows are withheld.'],
  approval: ['Human confirmation', 'The request pauses until an operator confirms the signed purpose and exact date window.'],
  receipt: ['Signed decision', 'A tamper-evident receipt is committed before a result can leave the gateway.']
};
const info = {
  hero: ['Consent gateway', 'Maryada sits between an authorized Account Aggregator workflow and Claude. This console runs locally in your browser using Web Crypto RS256 and SHA-256 verification.'],
  overview: ['Gateway overview', 'These counters are read from gateway state and its signed ledger. A dash means the console is disconnected.'],
  statements: ['Available statements', 'The count covers statement partitions still inside their working retention deadline. Live consent is checked again for every read.'],
  pending: ['Pending approvals', 'Claude requests financial evidence, then an operator reviews the clipped scope. Approval is single-use and expires.'],
  denied: ['Recorded denials', 'Audit receipts record denial codes for guarded operations. Authentication failures are kept outside this ledger.'],
  flow: ['Consent path', 'Follow the checks applied to a signed deposit statement and a Claude request. The interactive diagram describes the pipeline.'],
  review: ['Human review', 'Review the effective window and purpose. Accepting permits one matching request from the same MCP session.'],
  intake: ['Signed intake', 'Submit the compact JWS produced by your AA or FIU integration. The gateway checks trusted keys, consent scope and payload limits.'],
  receipts: ['Processing receipts', 'Receipts contain decision codes and timing. Verify checks the SHA-256 + HMAC chain on this gateway.']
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
  DATE_DENIED: 'Requested dates fall outside the consented range.',
  NO_STATEMENT: 'Upload a signed deposit statement before testing a Claude read.',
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

function activeScenario() {
  if (gateway.consents.has('demo-msme-103-consent') && !gateway.consents.has('demo-pfm-102-consent')) {
    return bundle.scenarios['msme-103'];
  }
  return bundle.scenarios['pfm-102'];
}

function render() {
  if (!connected) return;
  const data = gateway.getActivity();
  byId('suspend').textContent = data.suspended ? 'Resume releases' : 'Pause releases';
  byId('available').textContent = number.format(data.available_statements);
  byId('pending').textContent = number.format(data.approvals.length);
  byId('denied').textContent = number.format(data.totals.deny || 0);
  byId('overview-status').textContent = (data.suspended ? 'Releases paused · ' : '') + 'Updated ' + timeLabel(Date.now()) + ' · Gateway connected';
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
    accept.type = deny.type = 'button';
    for (const [button, decision] of [[accept, true], [deny, false]]) {
      button.addEventListener('click', async () => {
        accept.disabled = deny.disabled = true;
        try {
          await gateway.decideApproval(challenge.id, decision);
          toast(decision ? 'Approved. Click “Test Claude read” again to retry.' : 'Request declined.');
          render();
        } catch (error) {
          toast(messages[error.code] || error.message);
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
  connected = value;
  byId('connect-button').classList.toggle('connected', value);
  byId('connect-label').textContent = value ? 'Disconnect' : 'Connect gateway';
  for (const id of ['refresh', 'verify', 'intake-submit', 'suspend', 'simulate-mcp']) byId(id).disabled = !value;
  if (!value) {
    for (const id of ['available', 'pending', 'denied']) byId(id).textContent = '—';
    byId('overview-status').textContent = 'Connect to see live gateway activity.';
    byId('ledger-summary').textContent = 'Recent decisions from the audit ledger.';
    byId('approvals').replaceChildren(node('p', 'Connect to see requests that need approval.', 'empty'));
    byId('mcp-result').hidden = true;
    const row = node('tr');
    const empty = node('td', 'Connect to see signed receipts.', 'empty');
    empty.colSpan = 4;
    row.append(empty);
    byId('events').replaceChildren(row);
  } else {
    render();
  }
}

byId('modal-token').textContent = bundle.demoToken;

byId('fill-demo-token').addEventListener('click', () => {
  byId('operator-token').value = bundle.demoToken;
  byId('connect-error').textContent = '';
});

byId('copy-token').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(bundle.demoToken);
    toast('Demo operator token copied.');
  } catch {
    toast(bundle.demoToken);
  }
});

for (const id of ['open-downloads', 'intake-downloads']) {
  byId(id).addEventListener('click', () => byId('downloads-dialog').showModal());
}

byId('connect-button').addEventListener('click', () => {
  if (connected) {
    setConnected(false);
    toast('Disconnected.');
  } else {
    byId('connect-error').textContent = '';
    byId('connect-dialog').showModal();
    byId('operator-token').focus();
  }
});

byId('connect-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const input = byId('operator-token');
  const token = input.value.trim();
  try {
    gateway.checkAuth(token);
    setConnected(true);
    byId('connect-dialog').close();
  } catch (error) {
    byId('connect-error').textContent = messages[error.code] || 'The operator token was rejected.';
  } finally {
    input.value = '';
  }
});

byId('suspend').addEventListener('click', () => {
  byId('suspension-title').textContent = gateway.suspended ? 'Resume releases' : 'Pause releases';
  byId('suspension-copy').textContent = gateway.suspended
    ? 'Resume consent checks. Paused requests still require fresh approval.'
    : 'Block financial releases and new fetches immediately. Pending approvals will be cleared.';
  byId('suspension-dialog').showModal();
});

byId('suspension-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const result = await gateway.setSuspension(!gateway.suspended);
  byId('suspension-dialog').close();
  toast(result.suspended ? 'Financial releases paused.' : 'Financial releases resumed.');
  render();
});

byId('refresh').addEventListener('click', () => render());

byId('verify').addEventListener('click', async () => {
  const result = await gateway.verifyLedger();
  byId('ledger-summary').textContent = result.valid
    ? 'Local chain verified · ' + number.format(result.entries) + ' receipts · head ' + result.head.slice(0, 16) + '…'
    : 'Receipt chain verification failed.';
});

byId('simulate-mcp').addEventListener('click', async () => {
  if (!connected) return;
  const scenario = activeScenario();
  const res = await gateway.callTool(scenario, scenario.tool, scenario.window.start, scenario.window.end);
  const box = byId('mcp-result');
  box.hidden = false;
  if (res.isError) {
    box.textContent = JSON.stringify({ tool: scenario.tool, error: res.error }, null, 2);
    toast(res.error + ': ' + (messages[res.error] || 'Request blocked.'));
  } else {
    box.textContent = JSON.stringify(res.structuredContent.result, null, 2);
    const status = res.structuredContent.result.status;
    toast(status === 'approval_required'
      ? 'Approval required — review and click “Approve once” above.'
      : 'Minimized evidence released (' + res.structuredContent.result.omitted_rows + ' rows withheld).');
  }
  render();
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
    const text = await file.text();
    const response = await gateway.ingest(byId('intake-type').value, text);
    toast(response.status === 'accepted' ? 'Signed payload accepted.' : 'This payload was already recorded.');
    byId('intake-file').value = '';
    render();
  } catch (error) {
    toast((error.code ? error.code + ': ' : '') + (messages[error.code] || error.message));
    render();
  } finally {
    submit.disabled = !connected;
  }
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
