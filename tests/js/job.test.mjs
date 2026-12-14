import test from "node:test";
import assert from "node:assert/strict";

import { createPage, jsonResponse, settle } from "./harness.mjs";

const DONE_JOB = {
  id: "job-1",
  state: "done",
  url: "https://www.bilibili.com/video/BV1xx411c7mD",
  mode: "brief",
  stage_index: 8,
  run_id: "BV1xx411c7mD-aaaaaaaa",
  logs: ["[1/8] 下载 ✓ 完成", "[2/8] 音频处理 ✓ 完成"],
  queue_position: 0,
};

function makeJobPage(job = DONE_JOB) {
  return createPage({
    scripts: ["common.js", "job.js"],
    pathname: "/editorial/job/job-1",
    fetch: async () => jsonResponse(job),
  });
}

test("终态 done 的快照渲染：满进度、八步全完成、动作与日志齐全", async () => {
  const page = makeJobPage();
  await settle();

  assert.equal(page.document.querySelector("#job-state").innerHTML, "印毕");
  assert.equal(page.document.querySelector("#stepper-fill").style.width, "100%");
  const stepper = page.document.querySelector("#stepper").innerHTML;
  assert.equal((stepper.match(/<li class="done"/g) || []).length, 8);
  assert.equal(page.document.body.classList.contains("job-done"), true);
  assert.match(page.document.querySelector("#job-meta").innerHTML, /工单号 <b>job-1<\/b>/);
  assert.match(page.document.querySelector("#job-meta").innerHTML, /模式 <b>brief<\/b>/);

  const logLines = page.document.querySelector("#log").children;
  assert.deepEqual(
    logLines.map((el) => el.textContent),
    DONE_JOB.logs,
  );

  const actions = page.document.querySelector("#job-actions").children;
  assert.deepEqual(
    actions.map((el) => el.textContent),
    ["回到编辑部", "翻开全文 →"],
  );
  assert.equal(actions[1].href, "/read/BV1xx411c7mD-aaaaaaaa");
});

test("running 状态渲染当前阶段、进度比例与取消按钮", async () => {
  const page = makeJobPage(DONE_JOB);
  await settle();

  page.eval(
    `renderJob(${JSON.stringify({
      id: "job-2",
      state: "running",
      url: "https://example.invalid/v",
      stage_index: 3,
      logs: [],
    })})`,
  );

  assert.match(page.document.querySelector("#job-state").innerHTML, /印制中/);
  assert.match(page.document.querySelector("#job-state").innerHTML, /state-dots/);
  assert.equal(page.document.querySelector("#stepper-fill").style.width, "37.5%");
  const stepper = page.document.querySelector("#stepper").innerHTML;
  assert.equal((stepper.match(/<li class="done"/g) || []).length, 3);
  assert.equal((stepper.match(/<li class="cur"/g) || []).length, 1);
  assert.match(stepper, /mark dots/);
  assert.equal(page.document.body.classList.contains("job-running"), true);

  const cancel = page
    .document.querySelector("#job-actions")
    .children.find((el) => el.tagName === "BUTTON");
  assert.ok(cancel, "运行中应出现取消按钮");
  assert.equal(cancel.textContent, "取消投印");
  assert.equal(page.eval("stateZh('running')"), "印制中");
});

test("failed 状态展示错误与提示，日志追加错误行", async () => {
  const page = makeJobPage(DONE_JOB);
  await settle();

  page.eval(
    `renderJob(${JSON.stringify({
      id: "job-3",
      state: "failed",
      url: "https://example.invalid/v",
      stage_index: 4,
      logs: ["已有日志"],
      error: "boom",
      error_hint: "检查密钥",
    })})`,
  );

  assert.equal(
    page.document.querySelector("#job-err").textContent,
    "失败：boom · 检查密钥",
  );
  const lines = page.document.querySelector("#log").children;
  assert.equal(lines.at(-1).textContent, "[错误] boom");
  assert.match(lines.at(-1).className, /err/);
});

test("setProgress 把越界值钳制在 0..1", async () => {
  const page = makeJobPage();
  await settle();
  page.eval("setProgress(-1)");
  assert.equal(page.document.querySelector("#stepper-fill").style.width, "0%");
  page.eval("setProgress(2)");
  assert.equal(page.document.querySelector("#stepper-fill").style.width, "100%");
});

test("终态工单会清理 localStorage 中的进行中标记", async () => {
  const page = makeJobPage();
  await settle();
  page.storage.setItem("videread.activeJob", "job-1");
  page.eval(`renderJob(${JSON.stringify(DONE_JOB)})`);
  assert.equal(page.storage.getItem("videread.activeJob"), null);
});
