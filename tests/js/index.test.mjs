import test from "node:test";
import assert from "node:assert/strict";

import { createPage, jsonResponse, settle } from "./harness.mjs";

async function makeIndexPage(options = {}) {
  const page = createPage({
    scripts: ["common.js", "index.js"],
    pathname: "/editorial",
    fetch: async (url) => {
      if (String(url).startsWith("/api/runs?")) {
        return jsonResponse({
          total: 0,
          page: 1,
          pages: 1,
          runs: [],
        });
      }
      return jsonResponse({});
    },
    ...options,
  });
  await settle();
  return page;
}

test("目录与展示辅助纯函数：结构名、时长、数字、标签", async () => {
  const page = await makeIndexPage();
  assert.equal(page.eval('structureZh("mechanism")'), "机理拆解");
  assert.equal(page.eval('structureZh("weird")'), "weird");
  assert.equal(page.eval("structureZh(null)"), "—");
  assert.equal(page.eval("fmtDur(0)"), "0 min");
  assert.equal(page.eval("fmtDur(90000)"), "2 min");
  assert.equal(page.eval("fmtDur(3600000)"), "1 h 0 min");
  assert.equal(page.eval("fmtNum(12345)"), "12,345");
  assert.equal(page.eval('langTagOf({lang: "zh"})'), "");
  assert.match(page.eval('langTagOf({lang: "en"})'), /EN/);
  assert.match(page.eval('langTagOf({lang: "ja"})'), /日本語/);
  assert.match(page.eval('langTagOf({lang: "<b>"})'), /&lt;B&gt;/);
  assert.match(page.eval("tagOf({has_report: false})"), /未完成/);
  assert.match(
    page.eval('tagOf({has_report: true, favorite: true, profile: "brief"})'),
    /^<span class="tag">/,
  );
  assert.match(
    page.eval('tagOf({has_report: true, favorite: false, profile: "brief"})'),
    /class="tag gray"/,
  );
});

test("videoAt 与 formSource：时间戳拼接、本地路径还原与非法输入", async () => {
  const page = await makeIndexPage();
  assert.equal(
    page.eval('videoAt("https://www.bilibili.com/video/BV1xx411c7mD", 12.6)'),
    "https://www.bilibili.com/video/BV1xx411c7mD?t=13",
  );
  assert.equal(
    page.eval('videoAt("https://example.com/v?p=2", -5)'),
    "https://example.com/v?p=2&t=0",
  );
  assert.equal(page.eval('videoAt("C:/videos/a.mp4", 10)'), "");
  assert.equal(
    page.eval('formSource("file:///D:/a%20b/%E8%A7%86%E9%A2%91.mp4")'),
    "D:/a b/视频.mp4",
  );
  assert.equal(
    page.eval('formSource("https://www.bilibili.com/video/BV1xx411c7mD")'),
    "https://www.bilibili.com/video/BV1xx411c7mD",
  );
  assert.equal(page.eval('formSource("")'), "");
});

test("批量导出：Markdown 下带截图报告在勾选阶段就被拦截并按格式剔除", async () => {
  const page = await makeIndexPage();
  page.eval("setBatchMode(true)");

  const framed = page.document.createElement("button");
  framed.dataset = { frames: "1", pickRun: "run-framed" };
  const plain = page.document.createElement("button");
  plain.dataset = { frames: "0", pickRun: "run-plain" };
  page.document.registerQueryAll("#toc-list .pick", [framed, plain]);

  page.eval(
    'pickFrames.set("run-framed", true); pickFrames.set("run-plain", false);' +
      'picked.add("run-framed"); picked.add("run-plain"); syncPicks();',
  );

  assert.equal(framed.disabled, true);
  assert.match(framed.title, /改用 PDF/);
  assert.equal(plain.disabled, false);
  // Markdown 下切 syncPicks 会先 pruneFramed，带截图的期数被移出勾选
  assert.equal(page.eval('picked.has("run-framed")'), false);
  assert.equal(page.eval('picked.has("run-plain")'), true);
  assert.equal(framed.getAttribute("aria-pressed"), "false");
  assert.equal(plain.getAttribute("aria-pressed"), "true");
  assert.match(page.document.querySelector("#batch-count").innerHTML, /1/);
  assert.equal(page.document.querySelector("#batch-run").disabled, false);

  // 切到 PDF 后带截图报告恢复可选
  page.eval('picked.add("run-framed"); setBatchFormat("pdf", "PDF")');
  assert.equal(framed.disabled, false);
  assert.equal(page.eval('picked.has("run-framed")'), true);
  assert.match(page.document.querySelector("#batch-note").textContent, /PDF/);

  // 从 PDF 切回 Markdown：带截图的已选项被移除并明确提示
  page.eval('setBatchFormat("md", "Markdown")');
  assert.equal(page.eval('picked.has("run-framed")'), false);
  assert.equal(page.eval('picked.has("run-plain")'), true);
  assert.match(page.document.querySelector("#toast").textContent, /已取消 1 期/);
});
