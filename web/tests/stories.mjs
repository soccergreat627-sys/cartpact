import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const ts = createRequire(import.meta.url)("typescript");
const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const { outputText, diagnostics } = ts.transpileModule(read("../src/stories.ts"), {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
  reportDiagnostics: true,
});
assert.deepEqual(diagnostics, []);
const { stories } = await import(
  "data:text/javascript;base64," + Buffer.from(outputText).toString("base64")
);
const pair = JSON.parse(read("../../reports/archive/plan-v10-cents.json"));
const traces = JSON.parse(read("../../reports/archive/plan-v10-traces.json"));

// The public traces use an empty order alias for the account's default address.
const actions = {
  30: { C: "cancel", B: "return", A: "return" },
  87: { A: "modify_address", B: "modify_address", C: "modify_address", ACCOUNT: "modify_user_address" },
  86: { A: "modify_items", ACCOUNT: "modify_user_address" },
  95: { A: "exchange", B: "exchange" },
};

test("curated cases use the cents comparison", () => {
  assert.deepEqual(pair.arms, ["full94", "full102"]);
  assert.deepEqual(
    stories.map((s) => s.id).sort((a, b) => a - b),
    Object.keys(actions).map(Number),
  );
});

for (const { id, goals, refs, baseline, current } of stories) {
  const record = pair.cases.find((row) => row.task === id);
  const event = (key) => [actions[id][key], key === "ACCOUNT" ? "" : key];
  for (const [arm, run] of [
    ["full94", baseline],
    ["full102", current],
  ]) {
    test(`case ${id}, ${arm} matches the public score and every turn`, () => {
      const score = record[arm];
      assert.equal(refs, record.refs);
      assert.deepEqual(
        goals.map((goal) => goal.key),
        Object.keys(actions[id]),
      );
      assert.deepEqual(
        [run.pass, run.db, run.nl, run.matched, run.unmatched, run.turns.length],
        [score.success, score.db === "pass", score.nl, score.matched, score.unmatched, score.turns],
      );
      const committed = new Set();
      const rows = run.turns.map((turn, index) => {
        assert.equal(turn.turn, index + 1);
        turn.commits.forEach((key) => committed.add(key));
        assert.deepEqual(
          turn.states.map((state) => state === "已提交"),
          goals.map((goal) => committed.has(goal.key)),
          `turn ${turn.turn} must mark only recorded commits`,
        );
        return [turn.route, turn.slot, turn.active, turn.previews.map(event), turn.commits.map(event)];
      });
      assert.deepEqual(rows, traces[id][arm]);
      assert.equal(run.turns.flatMap((turn) => turn.commits).length, score.written);
    });
  }
}

test("an approval applies to one order and a later refusal preserves the previous write", async () => {
  const result = ts.transpileModule(read("../src/consentTrials.ts"), {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
    reportDiagnostics: true,
  });
  assert.deepEqual(result.diagnostics, []);
  const { trials } = await import(
    "data:text/javascript;base64," + Buffer.from(result.outputText).toString("base64")
  );
  const first = "#W5183325",
    chair = "#W8770097";
  assert.deepEqual(
    trials.yes.slice(0, 2).map((r) => r.message),
    trials.no.slice(0, 2).map((r) => r.message),
  );
  for (const [branch, rows] of Object.entries(trials)) {
    const approve = branch === "yes";
    assert.equal(rows.length, 3);
    assert.deepEqual(
      rows.map((row) => row.writes),
      [[], [first], approve ? [chair] : []],
    );
    const order = (i, id) => rows[i].orders.find((r) => r.order === id);
    assert.equal(order(0, first).actionStatus, "displayed");
    assert.equal(order(0, first).operation, order(1, first).operation);
    assert.notEqual(order(1, first).operation, order(1, chair).operation);
    assert.equal(order(1, chair).actionStatus, "displayed");
    assert.equal(order(1, chair).refund, 0);
    assert.equal(order(1, chair).operation, order(2, chair).operation);
    assert.equal(order(2, chair).actionStatus, approve ? "consumed" : "cancelled");
    assert.equal(order(2, chair).status, approve ? "cancelled" : "pending");
    assert.equal(order(2, chair).refund, approve ? 544.29 : 0);
    assert.deepEqual(order(1, first), order(2, first));
    assert.equal(order(2, first).refund, 316.6);
  }
});

const flowSrc = ts.transpileModule(read("../src/workflow.ts"), {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
  reportDiagnostics: true,
});
assert.deepEqual(flowSrc.diagnostics, []);
const { steps, rows, examples } = await import(
  "data:text/javascript;base64," + Buffer.from(flowSrc.outputText).toString("base64")
);
test("each turn is in exactly one labelled step and only committed rows look complete", () => {
  for (const story of stories) {
    assert.ok(story.current.turns[examples[story.id].start - 1]);
    for (const run of [story.baseline, story.current]) {
      const milestones = steps(story, run);
      const written = new Set();
      for (const turn of run.turns) {
        const active = milestones.filter((s) => turn.turn >= s.from && turn.turn <= s.to);
        assert.equal(active.length, 1);
        assert.ok(active[0].name && active[0].brief);
        for (const k of turn.commits) written.add(k);
        const rendered = rows(story, run, turn);
        assert.equal(rendered.length, story.goals.length);
        for (const item of rendered) {
          assert.ok(item.note && item.request && item.label);
          assert.equal(item.tone === "complete", written.has(item.key));
          if (turn.previews.includes(item.key)) assert.equal(item.label, "待确认");
        }
      }
    }
  }
});
test("case 30 revises only the tablet while retaining the earlier cancellation", () => {
  const story = stories.find((s) => s.id === 30);
  const at = (n) => rows(story, story.current, story.current.turns[n - 1]);
  assert.equal(at(5).find((r) => r.key === "A").request, "换新");
  assert.equal(at(6).find((r) => r.key === "A").request, "退货");
  for (const n of [5, 6, 7, 9, 12]) assert.equal(at(n).find((r) => r.key === "C").label, "已取消");
  assert.equal(at(6).find((r) => r.key === "B").label, "待选退款方式");
  assert.equal(at(12).filter((r) => r.tone === "complete").length, 3);
  assert.equal(
    rows(story, story.baseline, story.baseline.turns.at(-1)).filter((r) => r.tone === "complete").length,
    0,
  );
});
