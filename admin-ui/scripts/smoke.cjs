require.extensions[".css"] = () => {};
const store = {};
global.sessionStorage = {
  getItem: (k) => store[k] ?? null,
  setItem: (k, v) => (store[k] = v),
  removeItem: (k) => delete store[k],
};
const React = require("react");
const { renderToString } = require("react-dom/server");
const assert = require("assert");
const h = React.createElement;
const _r = renderToString;
const renderToStringClean = (e) => _r(e).replace(/<!-- -->/g, "");

const { App, route } = require("../.smoke/App");
const { OverviewView } = require("../.smoke/pages/Overview");
const { KeysTable, toForm, diffTeam } = require("../.smoke/pages/TeamDetail");
const { AuditTable } = require("../.smoke/pages/Audit");
const { Models } = require("../.smoke/pages/Models");
const { inr } = require("../.smoke/format");

// routing
assert.deepStrictEqual(route("#/teams/team_abc123"), {
  page: "team",
  id: "team_abc123",
});
assert.deepStrictEqual(route("#/models"), { page: "models" });
assert.deepStrictEqual(route("#/nope"), { page: "overview" });

// logged out -> login screen
let html = renderToStringClean(h(App));
assert(html.includes("Admin token") && html.includes("Sign in"), "login");

// overview with data
const team = {
  id: "team_1",
  name: "refund",
  policy: "best_quality",
  rpm: 60,
  budget_inr: 500,
  token_budget: 100000,
  blocked_topics: ["gambling"],
  allowed_models: null,
  route_policies: { triage: "fastest" },
  disabled: false,
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
};
const usage = {
  month: "202612",
  spent_inr: 450,
  tokens: 12345,
  budget_inr: 500,
  token_budget: 100000,
  budget_used_pct: 90,
};
html = renderToStringClean(
  h(OverviewView, {
    data: {
      teams: [{ ...team, active_keys: 2, usage }],
      providers: [
        { provider: "openai", circuit: "open", open_until: 1 },
        { provider: "anthropic", circuit: "closed", open_until: null },
      ],
      total_spent_inr: 450,
    },
    onOpen: () => {},
  }),
);
assert(
  html.includes("refund") &&
    html.includes("Best quality") &&
    html.includes("circuit open"),
  "overview",
);
assert(html.includes("fill bad"), "90% budget shows red");

// keys table never shows full key
html = renderToStringClean(
  h(KeysTable, {
    keys: [
      {
        id: "key_1",
        team_id: "team_1",
        prefix: "tmt_AbCdEf",
        label: "default",
        rpm: null,
        created_at: "2026-12-01T00:00:00Z",
        revoked_at: null,
      },
      {
        id: "key_2",
        team_id: "team_1",
        prefix: "tmt_ZzZzZz",
        label: null,
        rpm: 5,
        created_at: "2026-12-01T00:00:00Z",
        revoked_at: "2026-12-02T00:00:00Z",
      },
    ],
    onRevoke: () => {},
  }),
);
assert(
  html.includes("tmt_AbCdEf…") &&
    html.includes("Revoke") &&
    html.includes("revoked"),
  "keys",
);

// diffTeam only sends changed fields
const f = toForm(team);
assert.deepStrictEqual(diffTeam(team, f), {}, "no changes");
f.rpm = "120";
f.blocked_topics = "Gambling, weapons";
f.restrictModels = true;
f.allowed_models = ["gpt-4o-mini"];
f.routes.push({ route: "", policy: "cheapest" }); // blank route ignored
assert.deepStrictEqual(diffTeam(team, f), {
  rpm: 120,
  blocked_topics: ["gambling", "weapons"],
  allowed_models: ["gpt-4o-mini"],
});
f.token_budget = "";
assert.strictEqual(
  diffTeam(team, f).token_budget,
  null,
  "empty token budget -> unlimited",
);

// audit + models initial render
html = renderToStringClean(
  h(AuditTable, {
    rows: [
      {
        id: 1,
        at: "2026-12-01T00:00:00Z",
        actor: "admin",
        action: "update",
        entity: "team",
        entity_id: "team_1",
        detail: { rpm: { from: 60, to: 120 } },
      },
    ],
  }),
);
assert(html.includes("update") && html.includes("120"), "audit");
html = renderToStringClean(h(Models));
assert(html.includes("Model catalog"), "models");

// logged in shell
sessionStorage.setItem("tomato_admin_token", "x");
global.window = {
  location: { hash: "#/audit" },
  addEventListener() {},
  removeEventListener() {},
};
html = renderToStringClean(h(App));
assert(
  html.includes("Resync") && html.includes('aria-current="page">Audit log'),
  "shell",
);
assert.strictEqual(inr(1234.5), "₹1,234.50");
console.log("admin-ui smoke: all checks passed");
