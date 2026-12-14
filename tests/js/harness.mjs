// 前端静态脚本的离线测试夹具：零依赖的最小 DOM / 浏览器 API 替身，
// 用 node:vm 在独立上下文里按模板顺序加载 classic script 并暴露内部函数。

import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const JS_DIR = path.resolve(
  HERE,
  "../../src/videread/web/static/editorial/js",
);

export function readScript(name) {
  return fs.readFileSync(path.join(JS_DIR, name), "utf8");
}

export function jsonResponse(data, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => data,
    text: async () => JSON.stringify(data),
    headers: { get: () => null },
    blob: async () => new Blob([]),
  };
}

export class FakeClassList {
  constructor(initial = []) {
    this._set = new Set(initial);
  }
  add(...names) {
    names.forEach((name) => this._set.add(name));
  }
  remove(...names) {
    names.forEach((name) => this._set.delete(name));
  }
  contains(name) {
    return this._set.has(name);
  }
  toggle(name, force) {
    if (force === undefined) {
      if (this._set.has(name)) {
        this._set.delete(name);
        return false;
      }
      this._set.add(name);
      return true;
    }
    if (force) {
      this._set.add(name);
      return true;
    }
    this._set.delete(name);
    return false;
  }
  toString() {
    return [...this._set].join(" ");
  }
}

export class FakeElement {
  constructor(tag = "div", doc = null) {
    this.tagName = String(tag).toUpperCase();
    this.ownerDocument = doc;
    this.children = [];
    this.parentElement = null;
    this.parentNode = null;
    this.attributes = new Map();
    this.dataset = {};
    this.style = {};
    this.classList = new FakeClassList();
    this.listeners = new Map();
    this._innerHTML = "";
    this._textContent = "";
    this._queries = new Map();
    this._queryAll = new Map();
    this.disabled = false;
    this.checked = false;
    this.value = "";
    this.href = "";
    this.src = "";
    this.title = "";
    this.id = "";
    this.offsetTop = 0;
    this.offsetWidth = 0;
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientHeight = 0;
  }
  get innerHTML() {
    return this._innerHTML;
  }
  set innerHTML(value) {
    this._innerHTML = String(value);
    this.children = [];
  }
  get textContent() {
    return this._textContent;
  }
  set textContent(value) {
    this._textContent = String(value);
  }
  get className() {
    return this.classList.toString();
  }
  set className(value) {
    this.classList = new FakeClassList(String(value).split(/\s+/).filter(Boolean));
  }
  setAttribute(name, value) {
    this.attributes.set(name, String(value));
  }
  getAttribute(name) {
    return this.attributes.has(name) ? this.attributes.get(name) : null;
  }
  removeAttribute(name) {
    this.attributes.delete(name);
  }
  hasAttribute(name) {
    return this.attributes.has(name);
  }
  appendChild(child) {
    child.parentElement = this;
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  append(...nodes) {
    nodes.forEach((node) => this.appendChild(node));
  }
  removeChild(child) {
    const index = this.children.indexOf(child);
    if (index >= 0) this.children.splice(index, 1);
    return child;
  }
  remove() {
    if (this.parentNode) this.parentNode.removeChild(this);
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  removeEventListener(type, fn) {
    const list = this.listeners.get(type) || [];
    const index = list.indexOf(fn);
    if (index >= 0) list.splice(index, 1);
  }
  dispatch(type, event = {}) {
    const ev = {
      type,
      target: this,
      currentTarget: this,
      preventDefault() {},
      stopPropagation() {},
      ...event,
    };
    (this.listeners.get(type) || []).slice().forEach((fn) => fn(ev));
    return ev;
  }
  dispatchEvent(event) {
    return this.dispatch(event.type, event);
  }
  setQuery(selector, element) {
    this._queries.set(selector, element);
  }
  setQueryAll(selector, elements) {
    this._queryAll.set(selector, elements);
  }
  querySelector(selector) {
    return this._queries.get(selector) || null;
  }
  querySelectorAll(selector) {
    return this._queryAll.get(selector) || [];
  }
  closest() {
    return null;
  }
  contains() {
    return false;
  }
  focus() {}
  click() {
    this.dispatch("click");
  }
  scrollIntoView() {}
  insertAdjacentHTML() {}
  getBoundingClientRect() {
    return { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 };
  }
}

class FakeDocument {
  constructor() {
    this.documentElement = new FakeElement("html", this);
    this.body = new FakeElement("body", this);
    this.title = "";
    this.listeners = new Map();
    this._selectors = new Map();
    this._queryAll = new Map();
  }
  querySelector(selector) {
    if (!this._selectors.has(selector)) {
      this._selectors.set(selector, new FakeElement("div", this));
    }
    return this._selectors.get(selector);
  }
  getElementById(id) {
    return this.querySelector("#" + id);
  }
  querySelectorAll(selector) {
    const registered = this._queryAll.get(selector);
    if (registered) return registered;
    return (this._selectors.get(selector) && [this._selectors.get(selector)]) || [];
  }
  registerQueryAll(selector, elements) {
    this._queryAll.set(selector, elements);
  }
  createElement(tag) {
    return new FakeElement(tag, this);
  }
  createDocumentFragment() {
    return new FakeElement("#fragment", this);
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  removeEventListener() {}
  dispatch(type, event = {}) {
    (this.listeners.get(type) || []).slice().forEach((fn) => fn({ type, ...event }));
  }
}

function createStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem(key) {
      return map.has(key) ? map.get(key) : null;
    },
    setItem(key, value) {
      map.set(String(key), String(value));
    },
    removeItem(key) {
      map.delete(key);
    },
    clear() {
      map.clear();
    },
  };
}

function createMediaQuery(query, env) {
  let matches = false;
  if (query.includes("prefers-color-scheme: dark")) matches = !!env.prefersDark;
  else if (query.includes("prefers-color-scheme: light")) matches = !env.prefersDark;
  else if (query.includes("prefers-reduced-motion: reduce")) matches = !!env.preferReduce;
  else if (query.includes("hover: hover") || query.includes("pointer: fine")) {
    matches = env.finePointer !== false;
  }
  const listeners = [];
  return {
    media: query,
    get matches() {
      return matches;
    },
    addEventListener(type, fn) {
      if (type === "change") listeners.push(fn);
    },
    removeEventListener(type, fn) {
      const index = listeners.indexOf(fn);
      if (index >= 0) listeners.splice(index, 1);
    },
    addListener(fn) {
      listeners.push(fn);
    },
    removeListener(fn) {
      const index = listeners.indexOf(fn);
      if (index >= 0) listeners.splice(index, 1);
    },
    emitChange(next) {
      matches = next;
      listeners.slice().forEach((fn) => fn({ matches: next }));
    },
  };
}

export function createPage({
  scripts = [],
  pathname = "/editorial",
  search = "",
  fetch: fetchImpl = async () => jsonResponse({}),
  storage = createStorage(),
  prefersDark = false,
  preferReduce = false,
  finePointer = true,
  location: locationOverride = {},
} = {}) {
  const document = new FakeDocument();
  const mediaQueries = [];
  const timers = new Map();
  const intervals = new Map();
  const rafQueue = [];
  const globalListeners = new Map();
  let timerSeq = 0;
  let rafSeq = 0;
  const state = {
    fetch: fetchImpl,
    eventSources: [],
    observers: [],
  };

  const location = {
    protocol: "http:",
    pathname,
    search,
    hash: "",
    href: "http://127.0.0.1:8765" + pathname + search,
    ...locationOverride,
  };

  const matchMedia = (query) => {
    const mq = createMediaQuery(query, { prefersDark, preferReduce, finePointer });
    mediaQueries.push(mq);
    return mq;
  };

  const sandbox = {
    console,
    CSS: { supports: () => true },
    Blob,
    URL,
    URLSearchParams,
    Date,
    Math,
    JSON,
    Map,
    Set,
    Promise,
    RegExp,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Error,
    TypeError,
    parseInt,
    parseFloat,
    isNaN,
    encodeURIComponent,
    decodeURIComponent,
    setTimeout(fn, delay, ...args) {
      const id = ++timerSeq;
      timers.set(id, { fn, delay, args });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    setInterval(fn, delay, ...args) {
      const id = ++timerSeq;
      intervals.set(id, { fn, delay, args });
      return id;
    },
    clearInterval(id) {
      intervals.delete(id);
    },
    requestAnimationFrame(fn) {
      const id = ++rafSeq;
      rafQueue.push({ id, fn });
      return id;
    },
    cancelAnimationFrame(id) {
      const index = rafQueue.findIndex((item) => item.id === id);
      if (index >= 0) rafQueue.splice(index, 1);
    },
    queueMicrotask,
    performance: { now: () => 0 },
    document,
    location,
    history: { scrollRestoration: "auto", pushState() {}, replaceState() {} },
    localStorage: storage,
    sessionStorage: createStorage(),
    matchMedia,
    navigator: { userAgent: "node-test" },
    fetch: (...args) => state.fetch(...args),
    addEventListener(type, fn) {
      if (!globalListeners.has(type)) globalListeners.set(type, []);
      globalListeners.get(type).push(fn);
    },
    removeEventListener() {},
    scrollTo() {},
    scrollY: 0,
    innerHeight: 800,
    innerWidth: 1280,
    open() {},
    alert() {},
    getComputedStyle() {
      return { getPropertyValue: () => "" };
    },
    IntersectionObserver: class {
      constructor(callback, options) {
        this.callback = callback;
        this.options = options;
        state.observers.push(this);
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    },
    EventSource: class {
      constructor(url) {
        this.url = url;
        this.listeners = new Map();
        this.closed = false;
        state.eventSources.push(this);
      }
      addEventListener(type, fn) {
        if (!this.listeners.has(type)) this.listeners.set(type, []);
        this.listeners.get(type).push(fn);
      }
      close() {
        this.closed = true;
      }
    },
  };

  const context = vm.createContext(sandbox);
  vm.runInContext("globalThis.window = globalThis; globalThis.self = globalThis;", context);

  for (const name of scripts) {
    new vm.Script(readScript(name), { filename: name }).runInContext(context);
  }

  return {
    context,
    sandbox,
    document,
    storage,
    location,
    mediaQueries,
    state,
    timers,
    intervals,
    rafQueue,
    globalListeners,
    eval(code) {
      return vm.runInContext(code, context);
    },
    setFetch(impl) {
      state.fetch = impl;
    },
    runTimers() {
      const pending = [...timers.entries()];
      timers.clear();
      pending.forEach(([, item]) => item.fn(...item.args));
    },
    runAnimationFrames() {
      const pending = rafQueue.splice(0);
      pending.forEach((item) => item.fn(0));
    },
    dispatchGlobal(type, event = {}) {
      (globalListeners.get(type) || []).slice().forEach((fn) => fn({ type, ...event }));
    },
  };
}

export async function settle() {
  for (let i = 0; i < 12; i++) {
    await Promise.resolve();
  }
  await new Promise((resolve) => setImmediate(resolve));
}
