import test from "node:test";
import assert from "node:assert/strict";

import { createPage } from "./harness.mjs";

test("无存储时默认 auto 并写回 localStorage，按系统外观解析", () => {
  const page = createPage({ scripts: ["theme.js"], prefersDark: true });
  assert.equal(page.storage.getItem("videread.theme"), "auto");
  assert.equal(page.document.documentElement.dataset.theme, "dark");
  assert.equal(page.eval("videreadTheme.get()"), "auto");

  const light = createPage({ scripts: ["theme.js"], prefersDark: false });
  assert.equal(light.document.documentElement.dataset.theme, "light");
});

test("已有显式存储时直接应用且不覆盖", () => {
  const storage = {
    getItem: () => "dark",
    setItem() {
      throw new Error("不应重写已存在的偏好");
    },
    removeItem() {},
  };
  const page = createPage({ scripts: ["theme.js"], storage, prefersDark: false });
  assert.equal(page.eval("videreadTheme.get()"), "dark");
  assert.equal(page.document.documentElement.dataset.theme, "dark");
});

test("set 持久化并立即更新主题，非法档位被忽略", () => {
  const page = createPage({ scripts: ["theme.js"], prefersDark: true });
  page.eval('videreadTheme.set("light")');
  assert.equal(page.storage.getItem("videread.theme"), "light");
  assert.equal(page.document.documentElement.dataset.theme, "light");
  assert.equal(
    page.document.documentElement.classList.contains("theme-switching"),
    true,
  );

  page.eval('videreadTheme.set("purple")');
  assert.equal(page.eval("videreadTheme.get()"), "light");
  assert.equal(page.document.documentElement.dataset.theme, "light");
});

test("auto 挡跟随系统外观切换，显式挡位不跟随", () => {
  const page = createPage({ scripts: ["theme.js"], prefersDark: false });
  const systemDark = page.mediaQueries.find((mq) =>
    mq.media.includes("prefers-color-scheme: dark"),
  );
  assert.ok(systemDark);

  systemDark.emitChange(true);
  assert.equal(page.document.documentElement.dataset.theme, "dark");

  page.eval('videreadTheme.set("light")');
  systemDark.emitChange(false);
  systemDark.emitChange(true);
  assert.equal(page.document.documentElement.dataset.theme, "light");
});

test("页头按钮点击从当前解析结果切到相反的显式挡位", () => {
  const page = createPage({ scripts: ["theme.js"], prefersDark: true });
  const button = page.document.getElementById("theme-toggle");
  button.dispatch("click");
  assert.equal(page.eval("videreadTheme.get()"), "light");
  assert.equal(page.document.documentElement.dataset.theme, "light");

  button.dispatch("click");
  assert.equal(page.eval("videreadTheme.get()"), "dark");
});
