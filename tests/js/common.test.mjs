import test from "node:test";
import assert from "node:assert/strict";

import { createPage } from "./harness.mjs";

test("esc 转义 HTML 特殊字符并把空值归一为空串", () => {
  const page = createPage({ scripts: ["common.js"] });
  assert.equal(
    page.eval(`esc('<a href="x">&\\'</a>')`),
    "&lt;a href=&quot;x&quot;&gt;&amp;&#39;&lt;/a&gt;",
  );
  assert.equal(page.eval("esc(null)"), "");
  assert.equal(page.eval("esc(undefined)"), "");
  assert.equal(page.eval("esc(0)"), "0");
});

test("STAGES 与任务终态集合保持一致", () => {
  const page = createPage({ scripts: ["common.js"] });
  assert.deepEqual(Array.from(page.eval("STAGES")), [
    "下载",
    "音频处理",
    "转写",
    "规范化",
    "结构规划",
    "截图",
    "逐节写作",
    "渲染",
  ]);
  assert.equal(
    page.eval("[...JOB_TERMINAL].sort().join(',')"),
    "cancelled,done,error,failed",
  );
});

test("scrollBehavior 遵循 prefers-reduced-motion", () => {
  const normal = createPage({ scripts: ["common.js"], preferReduce: false });
  assert.equal(normal.eval("scrollBehavior()"), "smooth");
  const reduced = createPage({ scripts: ["common.js"], preferReduce: true });
  assert.equal(reduced.eval("scrollBehavior()"), "auto");
});

test("renderStepper 区分已完成 / 进行中 / 未达并复用 pop 标记", () => {
  const page = createPage({ scripts: ["common.js"] });
  page.eval("renderStepper(1, new Set([0]))");
  const stepper = page.document.querySelector("#stepper");
  assert.equal((stepper.innerHTML.match(/<li[ >]/g) || []).length, 8);
  assert.match(stepper.innerHTML, /<li class="done"><span class="no">01<\/span>/);
  assert.match(stepper.innerHTML, /<li class="cur"><span class="no">02<\/span>/);
  assert.match(stepper.innerHTML, /<li><span class="no">03<\/span>/);
});

test("renderStepper 第二次渲染时只为新完成的阶段加 pop", () => {
  const page = createPage({ scripts: ["common.js"] });
  page.eval("renderStepper(1, new Set([0]))");
  page.eval("renderStepper(2, new Set([0, 1]))");
  const stepper = page.document.querySelector("#stepper");
  const doneItems = stepper.innerHTML.match(/<li class="done[^"]*"/g) || [];
  assert.equal(doneItems.length, 2);
  assert.equal(doneItems[0], '<li class="done"');
  assert.equal(doneItems[1], '<li class="done pop"');
});
