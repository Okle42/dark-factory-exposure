"""GET /dashboard: one self-contained page (inline style and script, nothing from another
host) that reads GET /summary and GET /exposures with the ops token typed into it."""

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Exposure — operations dashboard</title>
<style>
  :root {
    --ink: #1d2330; --muted: #5b6475; --line: #d9dde5; --bg: #f5f6f8; --card: #ffffff;
    --accent: #2457c5; --bad: #a3221b; --bad-bg: #fdecea; --warn: #8a5a00; --warn-bg: #fff4dc;
    --ok: #1f6b3a; --ok-bg: #e6f4ea;
    --s1: 4px; --s2: 8px; --s3: 16px; --s4: 24px;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font: 15px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
         color: var(--ink); background: var(--bg); }
  main { max-width: 1100px; margin: 0 auto; padding: var(--s4) var(--s3); }
  h1 { font-size: 22px; margin: 0 0 var(--s1); }
  h2 { font-size: 16px; margin: 0 0 var(--s2); }
  .lead { color: var(--muted); margin: 0 0 var(--s4); }
  .card { background: var(--card); border: 1px solid var(--line); border-radius: 8px;
          padding: var(--s3); margin-bottom: var(--s3); }
  .row { display: flex; flex-wrap: wrap; gap: var(--s2); align-items: flex-end; }
  label { display: block; font-size: 13px; color: var(--muted); margin-bottom: var(--s1); }
  .grow { flex: 1 1 220px; min-width: 0; }
  input, select, button { font: inherit; border-radius: 6px; border: 1px solid var(--line);
                          padding: var(--s2) var(--s3); background: #fff; color: var(--ink); }
  input { width: 100%; }
  button { background: var(--accent); color: #fff; border-color: var(--accent); cursor: pointer; }
  button.secondary { background: #fff; color: var(--accent); }
  button:disabled { opacity: .6; cursor: default; }
  .status { margin: var(--s2) 0 0; color: var(--muted); font-size: 14px; min-height: 1.45em; }
  .error { background: var(--bad-bg); color: var(--bad); border: 1px solid #f0b8b3;
           border-radius: 6px; padding: var(--s2) var(--s3); margin-top: var(--s2); }
  .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
           gap: var(--s2); margin: 0; }
  .stat { border: 1px solid var(--line); border-radius: 6px; padding: var(--s2) var(--s3); }
  .stat dt { font-size: 13px; color: var(--muted); }
  .stat dd { margin: 0; font-size: 22px; font-variant-numeric: tabular-nums; font-weight: 600;
             overflow-wrap: anywhere; }
  .toolbar { display: flex; flex-wrap: wrap; gap: var(--s2); align-items: flex-end;
             justify-content: space-between; margin-bottom: var(--s2); }
  .scroll { overflow-x: auto; border: 1px solid var(--line); border-radius: 6px; }
  table { border-collapse: collapse; width: 100%; }
  th, td { text-align: left; padding: var(--s2) var(--s3); border-bottom: 1px solid var(--line);
           white-space: nowrap; }
  th { font-size: 13px; color: var(--muted); font-weight: 600; background: #fafbfc; }
  td.num { text-align: right; font-variant-numeric: tabular-nums; }
  th.num { text-align: right; }
  tbody tr:last-child td { border-bottom: 0; }
  .state { display: inline-block; padding: 0 var(--s2); border-radius: 999px; font-size: 13px;
           font-weight: 600; }
  .state-exploited { background: var(--bad-bg); color: var(--bad); }
  .state-overdue { background: var(--warn-bg); color: var(--warn); }
  .state-open { background: var(--ok-bg); color: var(--ok); }
  .empty { color: var(--muted); padding: var(--s3); margin: 0; }
  .note { color: var(--muted); font-size: 13px; margin: var(--s2) 0 0; }
  @media (max-width: 700px) {
    .scroll { overflow-x: visible; border: 0; }
    table, tbody, tr, td { display: block; width: 100%; }
    thead { display: none; }
    tbody tr { border: 1px solid var(--line); border-radius: 6px; margin-bottom: var(--s2);
               padding: var(--s1) 0; background: #fff; }
    td { display: flex; justify-content: space-between; gap: var(--s3); white-space: normal;
         border-bottom: 0; padding: var(--s1) var(--s3); text-align: right; }
    td.num { text-align: right; }
    td::before { content: attr(data-label); color: var(--muted); font-size: 13px;
                 text-align: left; flex: 0 0 auto; }
    td > * { min-width: 0; overflow-wrap: anywhere; }
  }
  [hidden] { display: none !important; }
</style>
</head>
<body>
<main>
  <h1>Exposure — operations dashboard</h1>
  <p class="lead">The fleet's open exposures and risk as of the latest accepted day, read with
    the operations token.</p>

  <section class="card" aria-labelledby="access-title">
    <h2 id="access-title">Access</h2>
    <div class="row">
      <div class="grow">
        <label for="token">Ops token</label>
        <input id="token" data-testid="dashboard-token" type="password" autocomplete="off"
               placeholder="Paste the ops token">
      </div>
      <button id="open" data-testid="dashboard-open" type="button">Open</button>
      <button id="refresh" data-testid="dashboard-refresh" type="button" class="secondary"
              disabled>Refresh</button>
    </div>
    <p id="status" class="status" role="status">Enter the ops token and choose Open to load
      the fleet.</p>
    <div id="error" data-testid="dashboard-error" class="error" role="alert" hidden></div>
  </section>

  <div id="fleet" hidden>
    <section class="card" aria-labelledby="summary-title">
      <h2 id="summary-title">Summary</h2>
      <dl class="stats">
        <div class="stat"><dt>Day</dt><dd data-testid="summary-day"></dd></div>
        <div class="stat"><dt>Open exposures</dt><dd data-testid="summary-open-exposures"></dd></div>
        <div class="stat"><dt>Overdue</dt><dd data-testid="summary-overdue"></dd></div>
        <div class="stat"><dt>Exploited and open</dt><dd data-testid="summary-exploited-open"></dd></div>
        <div class="stat"><dt>Risk</dt><dd data-testid="summary-risk"></dd></div>
      </dl>
    </section>

    <section class="card" aria-labelledby="exposures-title">
      <div class="toolbar">
        <h2 id="exposures-title">Open exposures</h2>
        <div>
          <label for="ecosystem">Ecosystem</label>
          <select id="ecosystem" data-testid="exposures-ecosystem">
            <option value="">All ecosystems</option>
            <option value="plain">plain</option>
            <option value="wren">wren</option>
            <option value="heron">heron</option>
            <option value="crane">crane</option>
          </select>
        </div>
      </div>
      <div class="scroll">
        <table>
          <thead><tr><th>Deployment</th><th>Advisory</th><th>Package</th><th>Version</th>
            <th class="num">Due (fix-by day)</th><th>State</th></tr></thead>
          <tbody data-testid="exposures" id="rows"></tbody>
        </table>
        <p id="empty" class="empty" hidden>No open exposures in this ecosystem.</p>
      </div>
      <p class="note" id="count"></p>
    </section>
  </div>
</main>
<script>
(function () {
  "use strict";
  var LIMIT = 50;
  var tokenInput = document.getElementById("token");
  var openButton = document.getElementById("open");
  var refreshButton = document.getElementById("refresh");
  var select = document.getElementById("ecosystem");
  var statusLine = document.getElementById("status");
  var errorBox = document.getElementById("error");
  var fleet = document.getElementById("fleet");
  var rows = document.getElementById("rows");
  var empty = document.getElementById("empty");
  var count = document.getElementById("count");
  var token = null;          // the token the fleet was opened with
  var shown = false;         // the last answer put the fleet on screen
  var serial = 0;            // answers of an older read are dropped

  function get(path) {
    return fetch(path, {headers: {"Authorization": "Bearer " + token}, cache: "no-store"})
      .then(function (resp) {
        return resp.json().catch(function () { return null; }).then(function (body) {
          return {status: resp.status, body: body};
        });
      });
  }

  function fail(message) {
    fleet.hidden = true;
    shown = false;
    rows.textContent = "";
    errorBox.textContent = message;
    errorBox.hidden = false;
    statusLine.textContent = "Nothing is shown until the fleet loads.";
    refreshButton.disabled = token === null;
  }

  function cell(tr, label, testid, text, cls) {
    var td = document.createElement("td");
    td.setAttribute("data-label", label);
    if (cls) td.className = cls;
    var span = document.createElement("span");
    if (testid) span.setAttribute("data-testid", testid);
    span.textContent = text;
    td.appendChild(span);
    tr.appendChild(td);
    return td;
  }

  function render(summary, list) {
    var fields = ["day", "open_exposures", "overdue", "exploited_open", "risk"];
    fields.forEach(function (name) {
      document.querySelector('[data-testid="summary-' + name.replace(/_/g, "-") + '"]')
        .textContent = String(summary[name]);
    });
    rows.textContent = "";
    list.exposures.forEach(function (e) {
      var id = "exposure-" + e.deployment_id + "/" + e.advisory_id;
      var tr = document.createElement("tr");
      tr.setAttribute("data-testid", id);
      cell(tr, "Deployment", null, e.deployment_id);
      cell(tr, "Advisory", null, e.advisory_id);
      cell(tr, "Package", id + "-package", e.ecosystem + " " + e.package);
      cell(tr, "Version", id + "-version", e.version);
      cell(tr, "Due (fix-by day)", id + "-due", String(e.fix_by), "num");
      var state = e.exploited ? "exploited" : (e.overdue ? "overdue" : "open");
      var badge = cell(tr, "State", id + "-state", state).firstChild;
      badge.className = "state state-" + state;
      rows.appendChild(tr);
    });
    empty.hidden = list.exposures.length > 0;
    count.textContent = list.exposures.length === 0 ? "" :
      "Showing the first " + list.exposures.length +
      (list.has_more ? " (more exist; the list shows at most " + LIMIT + ")." : ".");
    errorBox.hidden = true;
    errorBox.textContent = "";
    fleet.hidden = false;
    shown = true;
    refreshButton.disabled = false;
    statusLine.textContent = "Loaded: day " + summary.day + (select.value ?
      ", ecosystem " + select.value : ", all ecosystems") + ".";
  }

  function load() {
    var mine = ++serial;
    var query = "?limit=" + LIMIT + (select.value ? "&ecosystem=" + encodeURIComponent(select.value) : "");
    errorBox.hidden = true;          // nothing from the last answer stays up while loading
    errorBox.textContent = "";
    fleet.hidden = true;
    statusLine.textContent = "Loading…";
    openButton.disabled = refreshButton.disabled = true;
    Promise.all([get("/summary"), get("/exposures" + query)]).then(function (got) {
      if (mine !== serial) return;
      openButton.disabled = false;
      var summary = got[0], list = got[1];
      if (summary.status === 401 || summary.status === 403) {
        fail("This token is not the operations token, so the fleet cannot be shown.");
      } else if (summary.status !== 200 || list.status !== 200) {
        fail("The service answered " + (summary.status !== 200 ? summary.status : list.status) +
             "; the fleet could not be loaded. Try Refresh.");
      } else {
        render(summary.body, list.body);
      }
    }, function () {
      if (mine !== serial) return;
      openButton.disabled = false;
      fail("The service could not be reached. Try Refresh.");
    });
  }

  openButton.addEventListener("click", function () {
    token = tokenInput.value.trim();
    if (!token) {
      token = null;
      fail("Enter the operations token first.");
      return;
    }
    load();
  });
  tokenInput.addEventListener("keydown", function (event) {
    if (event.key === "Enter") openButton.click();
  });
  refreshButton.addEventListener("click", function () { if (token !== null) load(); });
  select.addEventListener("change", function () { if (token !== null && shown) load(); });
})();
</script>
</body>
</html>
"""
