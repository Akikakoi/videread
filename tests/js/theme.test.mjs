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

test("皮肤默认晨刊并写回，色卡生成五套选项", () => {
  const page = createPage({ scripts: ["theme.js"] });
  assert.equal(page.storage.getItem("videread.skin"), "morning");
  assert.equal(page.document.documentElement.dataset.skin, "morning");
  assert.equal(page.eval("videreadSkin.get()"), "morning");
  const options = page.document.getElementById("skin-pick").children;
  assert.deepEqual(
    options.map((opt) => opt.dataset.skin),
    ["morning", "cobalt", "moss", "kraft", "plum"],
  );
  assert.equal(options[0].classList.contains("on"), true);
  assert.equal(options[0].getAttribute("aria-selected"), "true");
});

test("已有合法皮肤直接应用，非法值被忽略", () => {
  const map = new Map([["videread.skin", "kraft"]]);
  const storage = {
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => map.set(key, value),
    removeItem: (key) => map.delete(key),
  };
  const page = createPage({ scripts: ["theme.js"], storage });
  assert.equal(page.document.documentElement.dataset.skin, "kraft");
  assert.equal(page.eval("videreadSkin.get()"), "kraft");

  page.eval('videreadSkin.set("plum")');
  assert.equal(page.document.documentElement.dataset.skin, "plum");
  assert.equal(page.storage.getItem("videread.skin"), "plum");

  page.eval('videreadSkin.set("neon")');
  assert.equal(page.eval("videreadSkin.get()"), "plum");
});

test("深色覆盖皮肤：皮肤保留，切回浅色恢复；深色下点皮肤切回浅色", () => {
  const page = createPage({ scripts: ["theme.js"], prefersDark: false });
  page.eval('videreadSkin.set("moss")');
  assert.equal(page.document.documentElement.dataset.skin, "moss");

  page.eval('videreadTheme.set("dark")');
  assert.equal(page.document.documentElement.dataset.theme, "dark");
  assert.equal(page.document.documentElement.dataset.skin, "moss");
  assert.equal(page.eval("videreadSkin.get()"), "moss");
  assert.equal(page.document.getElementById("skin-hint").hidden, false);

  page.eval('videreadTheme.set("light")');
  assert.equal(page.document.documentElement.dataset.theme, "light");
  assert.equal(page.document.documentElement.dataset.skin, "moss");
  assert.equal(page.document.getElementById("skin-hint").hidden, true);

  page.eval('videreadTheme.set("dark")');
  page.eval('videreadSkin.set("cobalt")');
  assert.equal(page.document.documentElement.dataset.theme, "light");
  assert.equal(page.document.documentElement.dataset.skin, "cobalt");
  assert.equal(page.storage.getItem("videread.theme"), "light");
  assert.equal(page.storage.getItem("videread.skin"), "cobalt");
});

test("页头皮肤按钮展开浮层，点选色卡即生效并收起", () => {
  const page = createPage({ scripts: ["theme.js"] });
  const btn = page.document.getElementById("skin-toggle");
  const pick = page.document.getElementById("skin-pick");
  const options = pick.children;
  assert.equal(options.length, 5);

  btn.dispatch("click");
  assert.equal(pick.classList.contains("open"), true);
  assert.equal(btn.getAttribute("aria-expanded"), "true");

  options[1].dispatch("click");
  assert.equal(page.eval("videreadSkin.get()"), "cobalt");
  assert.equal(page.document.documentElement.dataset.skin, "cobalt");
  assert.equal(pick.classList.contains("open"), false);
  assert.equal(btn.getAttribute("aria-expanded"), "false");
  assert.equal(options[1].classList.contains("on"), true);
  assert.equal(options[1].getAttribute("aria-selected"), "true");
  assert.equal(options[0].classList.contains("on"), false);
});
