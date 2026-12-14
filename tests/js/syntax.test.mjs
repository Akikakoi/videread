import test from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";

import { createPage, readScript, settle } from "./harness.mjs";

const ALL_SCRIPTS = ["common.js", "theme.js", "index.js", "job.js", "reader.js"];

test("全部静态脚本语法可编译", () => {
  for (const name of ALL_SCRIPTS) {
    assert.doesNotThrow(
      () => new vm.Script(readScript(name), { filename: name }),
      `${name} 应能通过 V8 语法解析`,
    );
  }
});

test("reader.js 在缺少 run_id 时给出骨架提示而非抛错", () => {
  const page = createPage({
    scripts: ["common.js", "reader.js", "theme.js"],
    pathname: "/editorial/read",
  });
  assert.match(
    page.document.querySelector("#reader-page").innerHTML,
    /缺少 run_id/,
  );
  assert.ok(page.sandbox.videreadTheme);
});

test("job.js 首次加载使用工单页路由并接受空快照", async () => {
  const page = createPage({
    scripts: ["common.js", "job.js"],
    pathname: "/editorial/job/job-empty",
    fetch: async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        id: "job-empty",
        state: "queued",
        url: "",
        stage_index: 0,
        logs: [],
      }),
      text: async () => "",
    }),
  });
  await settle();
  assert.equal(page.eval("job_id"), "job-empty");
  assert.match(page.document.querySelector("#job-state").innerHTML, /排队中/);
});
