'use strict';

(function () {
  const byId = (id) => document.getElementById(id);
  const bundle = window.MARYADA_DEMO_BUNDLE;
  const gateway = new window.MaryadaSandbox.SandboxGateway(bundle);

  let connected = false;
  let currentScenarioId = 'pfm-102';
  let stagedFile = null; // { name, endpoint, text }
  let toastTimer = null;

  const progress = {
    connected: false,
    consent: false,
    active: false,
    fetch: false,
    statement: false,
    pausedForApproval: false,
    approved: false,
    released: false,
    replayedDenied: false,
    revoked: false,
    revokedBlocked: false,
    verified: false
  };

  const stageDetails = {
    consent: ['Signed scope', 'The signed consent limits who can request financial data, for which purpose and dates.'],
    vault: ['Vaulted identifiers', 'ReBIT XML is validated and out-of-window rows are dropped. Common Indian identifiers in remarks are masked.'],
    quarantine: ['Bounded extraction', 'Bank-format rules run locally. Ambiguous remarks stay withheld without a quarantine provider.'],
    approval: ['Human confirmation', 'The request pauses until an operator confirms the signed purpose and exact date window.'],
    receipt: ['Signed decision', 'A tamper-evident SHA-256 + HMAC receipt is committed before a result can leave the gateway.']
  };

  const info = {
    hero: ['Interactive browser trial', 'This GitHub Pages trial runs Maryada’s deterministic gateway rules right in your browser using the Web Crypto API. RS256 JWS verification, ReBIT XML parsing, PII masking, single-use approvals, revocation wipes, and SHA-256 receipt chaining all run live against synthetic Indian bank fixtures.'],
    walkthrough: ['How to test Maryada', 'Follow the 8 steps in order. You can download any signed .jws file and pick it in Signed intake yourself, or click Stage to load it into the form in one click. Try the red negative-test files too to confirm deterministic denials.'],
    overview: ['Gateway overview', 'These counters reflect live sandbox gateway state and its hash-chained receipt ledger. A dash means the console is disconnected.'],
    statements: ['Available statements', 'Counts statement partitions currently available within consent and retention limits. Drops immediately to 0 upon revocation.'],
    pending: ['Pending approvals', 'When Claude requests financial evidence, the gateway pauses and creates a single-use, scope-bound approval challenge here.'],
    denied: ['Recorded denials', 'Signed audit receipts for blocked operations (SCOPE_DENIED, MODE_UNSUPPORTED, FETCH_LIMIT, APPROVAL_DENIED, CONSENT_REVOKED, GATEWAY_SUSPENDED).'],
    flow: ['Consent path', 'Follow the five deterministic checks applied to every signed deposit statement and Claude MCP request.'],
    review: ['Human review', 'Review the consented purpose and exact date window. Approving permits exactly one matching request from this MCP session.'],
    intake: ['Signed intake', 'Submit a compact RS256 JWS produced by the AA or FIU. Web Crypto verifies the signature against the pinned public keys before parsing.'],
    mcp: ['Claude MCP simulator', 'Simulates Claude calling the session-pinned MCP server. Notice that tools/list stays identical even after revocation (preserving Claude 5.6 thinking-block stability) while every tool call rechecks live consent.'],
    receipts: ['Processing receipts', 'Every guarded decision commits a SHA-256 + HMAC-SHA256 hash-chained receipt. Click Verify chain to recompute every hash from genesis.']
  };

  const messages = {
    INVALID_SIGNATURE: 'INVALID_SIGNATURE: The RS256 signature or signing key could not be verified.',
    INVALID_XML: 'INVALID_XML: The deposit XML did not pass ReBIT v2.0.0 schema or value checks.',
    INVALID_INPUT: 'INVALID_INPUT: Check the payload format, route selection, and required fields.',
    UNAUTHENTICATED: 'UNAUTHENTICATED: The operator token was rejected.',
    SCOPE_DENIED: 'SCOPE_DENIED: This operation or purpose is outside the consent scope.',
    CONSENT_UNAVAILABLE: 'CONSENT_UNAVAILABLE: Import the signed consent artefact first.',
    CONSENT_EXPIRED: 'CONSENT_EXPIRED: The consent or approval window has expired.',
    CONSENT_REVOKED: 'CONSENT_REVOKED: The consent is paused or revoked.',
    STALE_STATUS: 'STALE_STATUS: Upload a fresh signed ACTIVE consent status first.',
    FETCH_AUTHORIZATION_REQUIRED: 'FETCH_AUTHORIZATION_REQUIRED: Submit the signed fetch grant before uploading a statement.',
    GATEWAY_SUSPENDED: 'GATEWAY_SUSPENDED: Financial releases and new fetches are paused.',
    MODE_UNSUPPORTED: 'MODE_UNSUPPORTED: Only STORE mode is allowed for persistent ingestion (VIEW rejected).',
    FETCH_LIMIT: 'FETCH_LIMIT: This consent has reached its fetch quota.',
    APPROVAL_DENIED: 'APPROVAL_DENIED: Approval was already consumed, declined, or expired.',
    DATE_DENIED: 'DATE_DENIED: Requested dates fall completely outside the consented range.',
    NO_STATEMENT: 'NO_STATEMENT: No active statement is available for this consent.'
  };

  const flowLabels = {
    'income-verification': 'Income verification',
    'personal-finance': 'Personal finance (Purpose 102)',
    'wealth-overview': 'Wealth cash flow (Purpose 101)',
    'repayment-monitoring': 'Repayment monitoring (Purpose 104)',
    'account-verification': 'Account verification (Purpose 105)',
    'msme-cashflow': 'MSME cash-flow evidence (Purpose 103)'
  };

  const KIT_META = [
    { file: '01-consent.jws', endpoint: '/api/consents', label: '1. Signed consent artefact (FIU + AA)' },
    { file: '02-active-status.jws', endpoint: '/Consent/Notification', label: '2. Signed ACTIVE status (seq #1)' },
    { file: '03-fetch-grant.jws', endpoint: '/api/fetch-grants', label: '3. Signed pre-fetch grant (quota)' },
    { file: '04-deposit-statement.jws', endpoint: '/api/statements', label: '4. Signed ReBIT v2.0.0 statement XML' },
    { file: '05-revoked-status.jws', endpoint: '/Consent/Notification', label: '5. Signed REVOKED status (seq #2)' }
  ];

  const NEGATIVE_META = [
    {
      file: 'invalid-view-105-consent.jws',
      endpoint: '/api/consents',
      label: 'VIEW mode + Purpose 105 consent → expects MODE_UNSUPPORTED'
    },
    {
      file: 'tampered-statement.jws',
      endpoint: '/api/statements',
      label: '1-byte tampered statement JWS → expects INVALID_SIGNATURE'
    },
    {
      file: 'exceeds-quota-fetch.jws',
      endpoint: '/api/fetch-grants',
      label: 'Extra PFM fetch grant (after #3) → expects FETCH_LIMIT'
    }
  ];

  const timeFmt = new Intl.DateTimeFormat('en-IN', {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: 'Asia/Kolkata'
  });
  const numFmt = new Intl.NumberFormat('en-IN');

  function timeLabel(value) {
    return timeFmt.format(new Date(value)) + ' IST';
  }

  function node(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (className) el.className = className;
    return el;
  }

  function toast(message) {
    const el = byId('toast');
    el.textContent = message;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 4500);
  }

  function currentScenario() {
    return bundle.scenarios[currentScenarioId];
  }

  function highlightStage(stageKey) {
    document.querySelectorAll('.step').forEach((btn) => {
      btn.setAttribute('aria-pressed', String(btn.dataset.stage === stageKey));
    });
    const [title, body] = stageDetails[stageKey];
    byId('stage-title').textContent = title;
    byId('stage-copy').textContent = body;
  }

  function clearStaged() {
    stagedFile = null;
    byId('staged-indicator').hidden = true;
    byId('staged-name').textContent = '';
  }

  function stageSample(folder, filename, endpoint) {
    if (!connected) {
      toast('Connect the gateway first (click Quick-connect or Connect gateway).');
      return;
    }
    const text = bundle.files[folder][filename];
    stagedFile = { name: filename, endpoint, text };
    byId('intake-type').value = endpoint;
    byId('intake-file').value = '';
    byId('staged-name').textContent = 'Staged: ' + filename + ' → ' + endpoint;
    byId('staged-indicator').hidden = false;
    byId('intake-section').scrollIntoView({ behavior: 'smooth', block: 'center' });
    toast('Staged ' + filename + '. Click “Submit for validation” in Signed intake.');
  }

  function inspectSample(folder, filename) {
    const raw = bundle.files[folder][filename];
    const decoded = gateway.decodeJwsUnsafe(raw);
    byId('inspect-title').textContent = 'Inspect: ' + filename;
    if (!decoded) {
      byId('inspect-subtitle').textContent = 'Could not decode compact JWS.';
      byId('inspect-content').textContent = raw;
    } else {
      let body = { jws_header: decoded.header, payload: { ...decoded.payload } };
      let extraXml = '';
      if (body.payload.signed_consent) {
        const inner = gateway.decodeJwsUnsafe(body.payload.signed_consent);
        if (inner) body.nested_aa_consent = inner;
      }
      if (body.payload.xml_base64) {
        try {
          const bin = atob(body.payload.xml_base64);
          const preview = bin.split('\n').slice(0, 16).join('\n') + '\n  ... (truncated, ' + bin.length + ' bytes total) ...\n' + bin.split('\n').slice(-8).join('\n');
          body.payload.xml_base64 = '<ReBIT v2.0.0 Deposit XML — preview shown below>';
          extraXml = '\n\n--- Decoded ReBIT v2.0.0 Deposit XML ---\n' + preview;
        } catch {
          extraXml = '\n\n(Payload base64 altered — intentionally tampered file)';
        }
      }
      byId('inspect-subtitle').textContent =
        'Signer kid: ' + (decoded.header.kid || 'unknown') + ' · alg: ' + (decoded.header.alg || '?') + ' · Verified via Web Crypto RS256 on intake.';
      byId('inspect-content').textContent = JSON.stringify(body, null, 2) + extraXml;
    }
    byId('inspect-dialog').showModal();
  }

  function renderKit() {
    const scenario = currentScenario();
    byId('scenario-description').textContent = scenario.description;
    byId('demo-token-display').textContent = bundle.demoToken;

    const kitWrap = byId('kit-files');
    kitWrap.replaceChildren();
    for (const item of KIT_META) {
      const row = node('div', undefined, 'kit-file');
      const meta = node('div', undefined, 'kit-meta');
      meta.append(node('strong', item.file), node('span', item.label));

      const actions = node('div', undefined, 'kit-actions');
      const dl = node('a', 'Download', 'button button-outline button-sm');
      dl.href = './demo-files/' + currentScenarioId + '/' + item.file;
      dl.download = item.file;

      const inspectBtn = node('button', 'Inspect', 'button button-outline button-sm');
      inspectBtn.type = 'button';
      inspectBtn.addEventListener('click', () => inspectSample(currentScenarioId, item.file));

      const stageBtn = node('button', 'Stage', 'button button-primary button-sm');
      stageBtn.type = 'button';
      stageBtn.addEventListener('click', () => stageSample(currentScenarioId, item.file, item.endpoint));

      actions.append(dl, inspectBtn, stageBtn);
      row.append(meta, actions);
      kitWrap.append(row);
    }

    const negWrap = byId('negative-files');
    negWrap.replaceChildren();
    for (const item of NEGATIVE_META) {
      const row = node('div', undefined, 'kit-file negative');
      const meta = node('div', undefined, 'kit-meta');
      meta.append(node('strong', item.file), node('span', item.label));

      const actions = node('div', undefined, 'kit-actions');
      const dl = node('a', 'Download', 'button button-outline button-sm');
      dl.href = './demo-files/negative-tests/' + item.file;
      dl.download = item.file;

      const inspectBtn = node('button', 'Inspect', 'button button-outline button-sm');
      inspectBtn.type = 'button';
      inspectBtn.addEventListener('click', () => inspectSample('negative-tests', item.file));

      const stageBtn = node('button', 'Stage', 'button button-outline button-sm');
      stageBtn.type = 'button';
      stageBtn.addEventListener('click', () => stageSample('negative-tests', item.file, item.endpoint));

      actions.append(dl, inspectBtn, stageBtn);
      row.append(meta, actions);
      negWrap.append(row);
    }
  }

  function renderChecklist() {
    const scenario = currentScenario();
    const steps = [
      {
        done: progress.connected,
        title: 'Connect the operator console',
        desc: 'Click “Connect with token” above, or open “Connect gateway” and paste the sandbox token.'
      },
      {
        done: progress.consent && progress.active && progress.fetch,
        title: 'Ingest consent, ACTIVE status & fetch grant',
        desc: 'Stage or upload 01-consent.jws, 02-active-status.jws, and 03-fetch-grant.jws in order.'
      },
      {
        done: progress.statement,
        title: 'Upload signed ReBIT v2.0.0 statement',
        desc: 'Submit 04-deposit-statement.jws. Watch Available statements change from 0 to 1.'
      },
      {
        done: progress.pausedForApproval,
        title: 'Trigger Claude MCP request (' + scenario.tool + ')',
        desc: 'In Claude MCP simulator below, click “Send MCP tool call”. Observe approval_required pause.'
      },
      {
        done: progress.approved,
        title: 'Approve once in Human review',
        desc: 'Verify the purpose & date window in Human review, then click “Approve once”.'
      },
      {
        done: progress.released,
        title: 'Retry MCP call & inspect minimized release',
        desc: 'Click “Send MCP tool call” again. Compare Raw XML vs. Released JSON to confirm PII stays withheld.'
      },
      {
        done: progress.replayedDenied && progress.revoked && progress.revokedBlocked,
        title: 'Test replay denial & live revocation',
        desc: 'Click “Send MCP tool call” once more (APPROVAL_DENIED), then upload 05-revoked-status.jws & re-call (CONSENT_REVOKED).'
      },
      {
        done: progress.verified,
        title: 'Verify the SHA-256 receipt chain',
        desc: 'Click “Verify chain” in Processing receipts (and optionally test “Pause releases” or negative files).'
      }
    ];

    const completed = steps.filter((s) => s.done).length;
    byId('progress-label').textContent = completed + ' / ' + steps.length + ' completed';

    const list = byId('checklist');
    list.replaceChildren();
    let foundCurrent = false;
    steps.forEach((step, idx) => {
      const li = node('li', undefined, 'check-item' + (step.done ? ' done' : !foundCurrent ? ' current' : ''));
      if (!step.done && !foundCurrent) foundCurrent = true;
      const badge = node('span', step.done ? '✓' : String(idx + 1), 'check-num');
      const copy = node('div');
      copy.append(node('strong', step.title), node('span', step.desc));
      li.append(badge, copy);
      list.append(li);
    });
  }

  function renderMcpBox() {
    const scenario = currentScenario();
    const manifest = gateway.listTools(scenario);
    byId('mcp-manifest-summary').innerHTML = '';
    const line = node('span');
    line.append(
      node('code', manifest.tools[0].name),
      document.createTextNode(' · manifest v' + manifest.manifest_version + ' · session '),
      node('code', manifest.session_id.slice(0, 14) + '…')
    );
    byId('mcp-manifest-summary').append(line);
  }

  function renderDashboard() {
    renderChecklist();
    renderMcpBox();

    if (!connected) {
      for (const id of ['available', 'pending', 'denied']) byId(id).textContent = '—';
      byId('overview-status').textContent = 'Connect to see live gateway activity.';
      byId('ledger-summary').textContent = 'Recent decisions from the SHA-256 hash-chained audit ledger.';
      byId('approvals').replaceChildren(node('p', 'Connect to see requests that need approval.', 'empty'));
      const row = node('tr');
      const empty = node('td', 'Connect to see signed receipts.', 'empty');
      empty.colSpan = 5;
      row.append(empty);
      byId('events').replaceChildren(row);
      return;
    }

    const data = gateway.getActivity();
    byId('suspend').textContent = data.suspended ? 'Resume releases' : 'Pause releases';
    byId('available').textContent = numFmt.format(data.available_statements);
    byId('pending').textContent = numFmt.format(data.approvals.length);
    byId('denied').textContent = numFmt.format(data.totals.deny || 0);
    byId('overview-status').textContent =
      (data.suspended ? 'Releases paused · ' : '') +
      'Updated ' + timeLabel(Date.now()) +
      ' · Sandbox (Web Crypto RS256 · deterministic local rules)';

    const eventList = byId('events');
    eventList.replaceChildren();
    for (const receipt of data.events) {
      const row = node('tr');
      const outcome = node('td');
      outcome.append(node('span', receipt.outcome, 'badge ' + receipt.outcome));
      if (receipt.reason) outcome.append(document.createTextNode('  ' + receipt.reason));
      const hashTd = node('td', receipt.entry_hash.slice(0, 14) + '…', 'hash-cell');
      hashTd.title = 'SHA-256: ' + receipt.entry_hash;
      row.append(
        node('td', '#' + receipt.sequence),
        node('td', receipt.operation),
        outcome,
        hashTd,
        node('td', timeLabel(receipt.timestamp))
      );
      eventList.append(row);
    }
    if (!data.events.length) {
      const empty = node('td', 'No decisions recorded yet. Start by submitting 01-consent.jws.', 'empty');
      empty.colSpan = 5;
      const row = node('tr');
      row.append(empty);
      eventList.append(row);
    }

    const approvals = byId('approvals');
    approvals.replaceChildren();
    for (const challenge of data.approvals) {
      const panel = node('article', undefined, 'approval');
      panel.append(
        node('h3', flowLabels[challenge.purpose] || 'Scope review'),
        node('p', timeLabel(challenge.start) + ' – ' + timeLabel(challenge.end)),
        node('p', 'Tool: ' + challenge.tool + ' · Revision #' + challenge.revision + ' · Expires ' + timeLabel(challenge.expires_at))
      );
      const buttons = node('div', undefined, 'approval-actions');
      const accept = node('button', 'Approve once', 'button button-primary');
      const deny = node('button', 'Decline', 'button button-outline');
      accept.type = deny.type = 'button';
      for (const [button, decision] of [[accept, true], [deny, false]]) {
        button.addEventListener('click', async () => {
          accept.disabled = deny.disabled = true;
          try {
            await gateway.decideApproval(challenge.id, decision);
            if (decision) {
              progress.approved = true;
              highlightStage('receipt');
              toast('Approved once. Now retry the exact same MCP tool call in the simulator.');
            } else {
              toast('Request declined. Logged as a signed denial receipt.');
            }
            renderDashboard();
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
    if (!data.approvals.length) {
      approvals.append(node('p', 'No requests are waiting for approval.', 'empty'));
    }
  }

  function setConnected(value) {
    connected = value;
    progress.connected = value;
    byId('connect-button').classList.toggle('connected', value);
    byId('connect-label').textContent = value ? 'Disconnect' : 'Connect gateway';
    const toggleIds = [
      'refresh', 'verify', 'intake-submit', 'suspend',
      'mcp-call', 'mcp-list-tools', 'mcp-wrong-tool',
      'mcp-clip-dates', 'mcp-reset-dates'
    ];
    for (const id of toggleIds) byId(id).disabled = !value;
    if (!value) clearStaged();
    renderDashboard();
  }

  function resetScenario(scenarioId, keepConnected = true) {
    currentScenarioId = scenarioId;
    gateway.reset();
    Object.keys(progress).forEach((k) => { progress[k] = false; });
    progress.connected = keepConnected;
    clearStaged();

    const scenario = currentScenario();
    byId('mcp-start').value = scenario.window.start;
    byId('mcp-end').value = scenario.window.end;
    byId('mcp-output').textContent = JSON.stringify({
      hint: 'Scenario ready: ' + scenario.label + '. Upload files 01–04, then call ' + scenario.tool + '.'
    }, null, 2);
    byId('mcp-response-meta').textContent = 'Connect and upload the signed statement, then send an MCP tool call.';
    byId('privacy-summary').hidden = true;
    byId('ledger-summary').textContent = 'Recent decisions from the SHA-256 hash-chained audit ledger.';

    document.querySelectorAll('.scenario-tab').forEach((tab) => {
      tab.setAttribute('aria-pressed', String(tab.dataset.scenario === scenarioId));
    });

    highlightStage('consent');
    renderKit();
    setConnected(keepConnected);
  }

  // Quick-connect helpers
  function quickConnect() {
    if (!connected) {
      setConnected(true);
      toast('Connected to Maryada sandbox gateway. Proceed with Step 2 (01-consent.jws).');
    } else {
      toast('Already connected to sandbox gateway.');
    }
    byId('walkthrough').scrollIntoView({ behavior: 'smooth' });
  }

  byId('hero-quick-connect').addEventListener('click', quickConnect);
  byId('strip-quick-connect').addEventListener('click', quickConnect);

  byId('copy-token').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(bundle.demoToken);
      toast('Sandbox operator token copied to clipboard.');
    } catch {
      toast('Token: ' + bundle.demoToken);
    }
  });

  byId('fill-demo-token').addEventListener('click', () => {
    byId('operator-token').value = bundle.demoToken;
    byId('connect-error').textContent = '';
  });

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
      toast('Connected to Maryada sandbox gateway.');
    } catch (error) {
      byId('connect-error').textContent = messages[error.code] || 'Authentication failed.';
    } finally {
      input.value = '';
    }
  });

  // Scenario switching & reset
  document.querySelectorAll('.scenario-tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      if (tab.dataset.scenario === currentScenarioId) return;
      resetScenario(tab.dataset.scenario, connected);
      toast('Switched to ' + currentScenario().label + '.');
    });
  });

  byId('reset-demo').addEventListener('click', () => {
    resetScenario(currentScenarioId, connected);
    toast('Trial state reset. All receipts, consents, and statements cleared.');
  });

  // Intake submission (supports real uploaded File OR staged sample)
  byId('intake-file').addEventListener('change', () => {
    if (byId('intake-file').files.length) clearStaged();
  });

  byId('clear-staged').addEventListener('click', clearStaged);

  byId('intake').addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!connected) return;

    const endpoint = byId('intake-type').value;
    const fileInput = byId('intake-file');
    let jwsText = '';

    if (fileInput.files && fileInput.files[0]) {
      const file = fileInput.files[0];
      if (file.size > 8 * 1024 * 1024) {
        toast('File exceeds 8 MB gateway limit.');
        return;
      }
      jwsText = await file.text();
    } else if (stagedFile) {
      jwsText = stagedFile.text;
    } else {
      toast('Select a signed .jws file or click Stage on any file in the Demo Kit.');
      return;
    }

    const submitBtn = byId('intake-submit');
    submitBtn.disabled = true;
    try {
      const res = await gateway.ingest(endpoint, jwsText);
      if (res.status === 'accepted') {
        if (endpoint === '/api/consents') {
          progress.consent = true;
          highlightStage('consent');
          toast('Signed consent verified (FIU + AA RS256) and compiled into ConsentIR.');
        } else if (endpoint === '/Consent/Notification') {
          if (res.consentStatus?.status === 'ACTIVE') {
            progress.active = true;
            highlightStage('consent');
            toast('Signed ACTIVE status (seq #' + res.consentStatus.sequence + ') accepted.');
          } else {
            progress.revoked = true;
            highlightStage('receipt');
            toast('Signed ' + res.consentStatus?.status + ' status (seq #' + res.consentStatus?.sequence + ') accepted — working projection wiped!');
          }
        } else if (endpoint === '/api/fetch-grants') {
          progress.fetch = true;
          highlightStage('consent');
          toast('Signed pre-fetch grant accepted and quota booked.');
        } else if (endpoint === '/api/statements') {
          progress.statement = true;
          highlightStage('quarantine');
          toast('Signed ReBIT XML verified (' + res.rowCount + ' rows vaulted & classified). Available statements: 1.');
        }
      } else {
        toast('This signed payload was already recorded (idempotent unchanged).');
      }
      fileInput.value = '';
      clearStaged();
      renderDashboard();
    } catch (error) {
      toast(messages[error.code] || error.message);
      renderDashboard();
    } finally {
      submitBtn.disabled = !connected;
    }
  });

  // Claude MCP Simulator actions
  byId('mcp-call').addEventListener('click', async () => {
    if (!connected) return;
    const scenario = currentScenario();
    const start = byId('mcp-start').value.trim();
    const end = byId('mcp-end').value.trim();

    const response = await gateway.callTool(scenario, scenario.tool, start, end);
    if (response.isError) {
      byId('mcp-response-meta').textContent = 'Blocked by Maryada boundary · Error code: ' + response.error;
      byId('mcp-output').textContent = JSON.stringify({
        tool: scenario.tool,
        isError: true,
        error: response.error,
        explanation: messages[response.error] || response.error
      }, null, 2);
      if (response.error === 'APPROVAL_DENIED' && progress.released) {
        progress.replayedDenied = true;
      }
      if (response.error === 'CONSENT_REVOKED' && progress.revoked) {
        progress.revokedBlocked = true;
      }
      highlightStage('receipt');
      toast(messages[response.error] || response.error);
    } else {
      const result = response.structuredContent.result;
      byId('mcp-output').textContent = JSON.stringify(response.structuredContent, null, 2);
      if (result.status === 'approval_required') {
        progress.pausedForApproval = true;
        highlightStage('approval');
        byId('mcp-response-meta').textContent = 'Paused for human confirmation · Zero financial rows released.';
        toast('Request paused: approve once in Human review above, then retry.');
        byId('review').scrollIntoView({ behavior: 'smooth', block: 'center' });
      } else if (result.status === 'complete') {
        progress.released = true;
        highlightStage('receipt');
        byId('mcp-response-meta').textContent =
          'Minimized release complete · Receipt #' + result.receipt_sequence + ' committed.';
        const rel = gateway.lastRelease;
        if (rel) {
          const chips = byId('privacy-chips');
          chips.replaceChildren();
          const list = [
            'Raw XML rows: ' + rel.meta.totalXmlRows,
            'Released buckets: ' + rel.meta.bucketsCount,
            'Withheld rows: ' + rel.meta.omittedRows,
            '✓ Holder Profile / PAN stripped',
            '✓ Original remarks stripped',
            rel.meta.canaryPresent ? '✗ Canary leaked' : '✓ Canary OBS102 absent'
          ];
          list.forEach((txt) => chips.append(node('span', txt, 'privacy-chip')));
          byId('privacy-summary').hidden = false;
        }
        toast('Minimized evidence released! Try calling again to verify one-use APPROVAL_DENIED.');
      }
    }
    renderDashboard();
  });

  byId('mcp-list-tools').addEventListener('click', () => {
    const manifest = gateway.listTools(currentScenario());
    byId('mcp-response-meta').textContent =
      'tools/list manifest · Unchanged even after revocation or suspension.';
    byId('mcp-output').textContent = JSON.stringify(manifest, null, 2);
    toast('Manifest verified: [' + manifest.tools[0].name + '] remains pinned.');
  });

  byId('mcp-wrong-tool').addEventListener('click', async () => {
    if (!connected) return;
    const scenario = currentScenario();
    const wrongTool = scenario.tool === 'get_budget_summary' ? 'get_income_summary' : 'get_budget_summary';
    const response = await gateway.callTool(
      scenario,
      wrongTool,
      byId('mcp-start').value.trim(),
      byId('mcp-end').value.trim()
    );
    byId('mcp-response-meta').textContent = 'Unauthorized tool "' + wrongTool + '" blocked · Receipt logged.';
    byId('mcp-output').textContent = JSON.stringify({
      attempted_tool: wrongTool,
      allowed_tools: [scenario.tool],
      isError: true,
      error: response.error
    }, null, 2);
    toast('SCOPE_DENIED: Tool "' + wrongTool + '" is outside this session manifest.');
    renderDashboard();
  });

  byId('mcp-clip-dates').addEventListener('click', () => {
    byId('mcp-start').value = '2020-01-01T00:00:00+05:30';
    byId('mcp-end').value = '2020-02-01T23:59:59+05:30';
    toast('Out-of-window dates loaded. Click “Send MCP tool call” to see DATE_DENIED.');
  });

  byId('mcp-reset-dates').addEventListener('click', () => {
    const w = currentScenario().window;
    byId('mcp-start').value = w.start;
    byId('mcp-end').value = w.end;
    toast('Consented date window restored.');
  });

  // Compare Raw XML vs Released JSON dialog
  byId('open-diff').addEventListener('click', () => {
    const xml = gateway.lastRawXml || '(No statement loaded)';
    const lines = xml.split('\n');
    const excerpt = lines.length > 26
      ? lines.slice(0, 14).join('\n') + '\n  ... (' + (lines.length - 22) + ' more transaction lines kept inside gateway) ...\n' + lines.slice(-8).join('\n')
      : xml;
    byId('diff-raw').textContent = excerpt;
    byId('diff-released').textContent = JSON.stringify(gateway.lastRelease?.summary || {}, null, 2);
    byId('diff-dialog').showModal();
  });

  // Suspension & Ledger Verification
  byId('suspend').addEventListener('click', () => {
    const isPaused = gateway.suspended;
    byId('suspension-title').textContent = isPaused ? 'Resume releases' : 'Pause releases';
    byId('suspension-copy').textContent = isPaused
      ? 'Resume consent checks. Paused requests still require fresh approval.'
      : 'Block financial releases and new fetches immediately. Pending approvals will be cleared.';
    byId('suspension-dialog').showModal();
  });

  byId('suspension-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const res = await gateway.setSuspension(!gateway.suspended);
    byId('suspension-dialog').close();
    toast(res.suspended ? 'Emergency suspension active — releases & fetches paused.' : 'Financial releases resumed.');
    renderDashboard();
  });

  byId('refresh').addEventListener('click', () => {
    renderDashboard();
    toast('Gateway view refreshed.');
  });

  byId('verify').addEventListener('click', async () => {
    const result = await gateway.verifyLedger();
    if (result.valid) {
      progress.verified = true;
      highlightStage('receipt');
      byId('ledger-summary').textContent =
        'Local SHA-256 + HMAC chain verified · ' + numFmt.format(result.entries) +
        ' receipts · Head: ' + result.head.slice(0, 20) + '…';
      toast('Receipt chain verified: ' + result.entries + ' entries valid.');
    } else {
      byId('ledger-summary').textContent = 'Receipt chain verification failed.';
      toast('Receipt chain verification failed.');
    }
    renderChecklist();
  });

  // Dialog close & info modals & pipeline steps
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
    button.addEventListener('click', () => highlightStage(button.dataset.stage));
  });

  // Initialize!
  resetScenario('pfm-102', false);
})();
