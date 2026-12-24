"use strict";

/* ================= 环境 ================= */
const API = (location.protocol === "file:") ? "http://127.0.0.1:8765" : "";
/* outline.profile 是结构规划选出的信息结构（机器字段），五种合法值见 report/outline.py */
const STRUCTURE_ZH = {mechanism:"机理拆解",procedure:"步骤流程",evidence:"论据实证",argument:"观点论述",narrative:"叙事纪事"};
const structureZh = p => STRUCTURE_ZH[p] || (p ? p : "—");
let OFFLINE = false;

let indexToastH = null, indexToastOutH = null;
function toast(msg){
  const t = $("#toast");
  t.textContent = msg;
  clearTimeout(indexToastH);
  clearTimeout(indexToastOutH);
  t.classList.remove("out");
  t.style.display = "block";
  void t.offsetWidth; /* 强制重排，保证连续触发时入场动画重播 */
  indexToastH = setTimeout(() => {
    t.classList.add("out"); /* 上浮 + 淡出退场 */
    indexToastOutH = setTimeout(() => {
      t.style.display = "none";
      t.classList.remove("out");
    }, 280);
  }, 3600);
}

/* ================= 确认弹窗（替代原生 confirm） ================= */
let dlgResolve = null;
let dlgKind = "run";
/* 同一个 #veil 承担整期删除、来信删除与重复投印确认，文案随场景切换 */
const DLG_COPY = {
  run: {title: "撕掉这一期？", body: "该期的转写缓存、正文报告与问答历史将一并清除，删除后不可恢复。", confirm: "确认删除", cancel: "已取消删除，这一期先留着"},
  letter: {title: "撕掉这封来信？", body: "这封来信与编辑部的回信将从本期档案中移除，删除后不可恢复。", confirm: "确认删除", cancel: "已取消删除，这封来信先留着"},
  reprint: {
    title: "覆盖原来的视频报告？",
    body: "报告库里已有这个视频的解析记录。覆盖会用当前设置重新转写、重新写作，替换原来的报告、转写缓存、逐节正文、问答历史与截图，且不可恢复；可能产生额外调用费用。只想重看的话，点「查看上次报告」就好。",
    confirm: "覆盖重印",
    cancel: "已保留原报告，本次没有投印",
    cancelBtn: "保留原报告"
  }
};
function askConfirm(kind, subject, reportUrl){
  const copy = DLG_COPY[kind] || DLG_COPY.run;
  dlgKind = DLG_COPY[kind] ? kind : "run";
  $("#dlg-title").textContent = copy.title;
  $("#dlg-body").textContent = copy.body;
  $("#dlg-confirm").textContent = copy.confirm || "确认删除";
  $("#dlg-cancel").textContent = copy.cancelBtn || "先留着";
  const view = /** @type {HTMLAnchorElement} */ ($("#dlg-view"));
  if(reportUrl){
    view.href = reportUrl;
    view.style.display = "";
  }else{
    view.removeAttribute("href");
    view.style.display = "none";
  }
  /* 弹窗里只示视频标题 / 来信问题，run_id 仅作兜底 */
  $("#dlg-run").textContent = subject || "";
  $("#veil").classList.add("open");
  $("#veil").setAttribute("aria-hidden", "false");
  $("#dlg-confirm").focus();
  return new Promise(res => { dlgResolve = res; });
}
function closeDlg(v, cancelMsg){
  const veil = $("#veil");
  if(!veil.classList.contains("open")) return;
  veil.classList.remove("open");
  veil.setAttribute("aria-hidden", "true");
  if(dlgResolve){ dlgResolve(v); dlgResolve = null; }
  if(!v) toast(cancelMsg || (DLG_COPY[dlgKind] || DLG_COPY.run).cancel);
}
$("#dlg-cancel").addEventListener("click", () => closeDlg(false));
$("#dlg-confirm").addEventListener("click", () => closeDlg(true));
/* 先去看旧报告：链接本身在新标签打开，这里只收掉弹窗并放弃本次投印 */
$("#dlg-view").addEventListener("click", () => {
  closeDlg(false, "已打开上次的报告，这次没有投印");
});
/* 仅当「按下」也发生在遮罩上才关闭：按住弹窗内文本拖到弹窗外松开时，
   click 会被派发到按下/松开点的公共祖先（遮罩），不做此判断弹窗会被误关 */
let veilPressed = false;
$("#veil").addEventListener("mousedown", e => { veilPressed = (e.target === e.currentTarget); });
$("#veil").addEventListener("click", e => {
  if(/** @type {HTMLElement} */ (e.target).id === "veil" && veilPressed) closeDlg(false);
  veilPressed = false;
});
addEventListener("keydown", e => { if(e.key === "Escape") closeDlg(false); });

async function jfetch(path, opts){
  try{
    const r = await fetch(API + path, opts);
    if(!r.ok){
      let detail = String(r.status);
      try{ const j = await r.json(); if(j && j.detail) detail = String(j.detail); }catch(e){}
      /** @type {Error & {status?: number}} */
      const err = new Error(detail);
      err.status = r.status;
      throw err;
    }
    if(OFFLINE){ OFFLINE = false; $("#offline").style.display = "none"; refreshAll(); }
    return await r.json();
  }catch(err){
    if(!OFFLINE && (err instanceof TypeError || (typeof err.message === "string" && err.message === "Failed to fetch"))){
      OFFLINE = true;
      $("#offline").style.display = "block";
      $("#hl-api").textContent = "演示数据（离线）";
    }
    throw err;
  }
}
const post = (path, body) => jfetch(path, {
  method: "POST",
  headers: {"Content-Type": "application/json"},
  body: JSON.stringify(body || {})
});
const del = path => jfetch(path, {method: "DELETE"});

/* ================= 演示数据（离线兜底） ================= */
const SAMPLE = {
  total: 4, pages: 1,
  runs: [
    {run_id:"BV1xx411c7mD", title:"一场关于深度阅读的漫谈", uploader:"不非常读书俱乐部", bvid:"BV1xx411c7mD",
     duration_text:"47:12", profile:"standard", sections:6, has_report:true, has_frames:false,
     generated_at:"2026-10-16 14:02", favorite:true, cursor:"a"},
    {run_id:"BV1ab411c2Ef", title:"从零理解扩散模型", uploader:"极客厨房", bvid:"BV1ab411c2Ef",
     duration_text:"32:40", profile:"deep", sections:5, has_report:true, has_frames:false,
     generated_at:"2026-10-15 21:47", favorite:false, cursor:"b"},
    {run_id:"BV1cd411c3Gh", title:"城市漫步指南：老城区的声音地图", uploader:"街角录音室", bvid:"BV1cd411c3Gh",
     duration_text:"58:03", profile:"standard", sections:7, has_report:true, has_frames:true,
     generated_at:"2026-10-14 10:31", favorite:false, cursor:"c"},
    {run_id:"BV1ef411c4Ij", title:"十分钟看懂央行利率", uploader:"经济小灶", bvid:"BV1ef411c4Ij",
     duration_text:"12:18", profile:"brief", sections:3, has_report:true, has_frames:false,
     generated_at:"2026-10-12 19:20", favorite:false, cursor:"d"}
  ],
  details: {
    "BV1xx411c7mD": {lead:"整理这件事，从来不是删繁就简那么简单。本期特稿从一段四十七分钟的访谈开始：语音转写、语义切分、要点提炼、引文回链，四个环节全部由流水线自动完成。",
      sections_detail:[
        {id:1, heading:"开场：我们为什么害怕长视频", time_range:"00:00 - 08:14", intent:"引入", units:34},
        {id:2, heading:"转写的艺术：从声音到文字", time_range:"08:14 - 19:16", intent:"讲解", units:58},
        {id:3, heading:"速度与深度：一对老冤家", time_range:"19:16 - 39:03", intent:"论述", units:76},
        {id:4, heading:"工具与方法", time_range:"39:03 - 43:22", intent:"讲解", units:22},
        {id:5, heading:"回答听众来信", time_range:"43:22 - 45:40", intent:"问答", units:12},
        {id:6, heading:"尾声：阅读的下一站", time_range:"45:40 - 47:12", intent:"收束", units:9}]},
    "BV1ab411c2Ef": {lead:"把扩散模型拆成三件事：加噪、学逆、采样。本期用极客厨房式的比喻把数学直觉讲透。",
      sections_detail:[
        {id:1, heading:"噪声与噪声的反对者", time_range:"00:00 - 07:10", intent:"引入", units:26},
        {id:2, heading:"前向过程：一步一步弄脏它", time_range:"07:10 - 14:52", intent:"讲解", units:41},
        {id:3, heading:"反向过程：把直觉还给概率", time_range:"14:52 - 24:05", intent:"论述", units:52},
        {id:4, heading:"采样与加速", time_range:"24:05 - 30:18", intent:"讲解", units:33},
        {id:5, heading:"尾声与延伸阅读", time_range:"30:18 - 32:40", intent:"收束", units:10}]},
    "BV1cd411c3Gh": {lead:"戴上耳机走过一条老街，你会发现城市的声音和它的砖墙一样有年代。",
      sections_detail:[
        {id:1, heading:"清晨的菜市场", time_range:"00:00 - 09:30", intent:"叙事", units:40},
        {id:2, heading:"修车铺的节奏", time_range:"09:30 - 19:12", intent:"叙事", units:44},
        {id:3, heading:"午后茶馆", time_range:"19:12 - 31:45", intent:"叙事", units:52},
        {id:4, heading:"黄昏的桥洞", time_range:"31:45 - 44:20", intent:"叙事", units:48},
        {id:5, heading:"夜市开场", time_range:"44:20 - 52:00", intent:"叙事", units:36},
        {id:6, heading:"收音师访谈", time_range:"52:00 - 55:30", intent:"问答", units:18},
        {id:7, heading:"尾声", time_range:"55:30 - 58:03", intent:"收束", units:8}]},
    "BV1ef411c4Ij": {lead:"加息、降息与你的钱包，十二分钟讲清楚传导链条。",
      sections_detail:[
        {id:1, heading:"利率是什么", time_range:"00:00 - 04:02", intent:"讲解", units:16},
        {id:2, heading:"传导链条", time_range:"04:02 - 08:44", intent:"论述", units:22},
        {id:3, heading:"总结", time_range:"08:44 - 12:18", intent:"收束", units:9}]}
  },
  statsDays: [
    {date:"2026-10-16", runs:1, total_ms:412000, tokens:84210},
    {date:"2026-10-15", runs:2, total_ms:926000, tokens:173400},
    {date:"2026-10-14", runs:1, total_ms:1043000, tokens:210800},
    {date:"2026-10-12", runs:1, total_ms:233000, tokens:39500}
  ],
  statsOverview: {
    runs:5, duration_seconds:9013, tokens:507910, total_ms:2614000,
    avg_ms:522800, subtitle_first_runs:3, subtitle_share:0.6
  },
  qa: {
    "BV1xx411c7mD": {history:[
      {question:"嘉宾提到的「三遍阅读法」具体是哪三遍？",
       answer:"嘉宾把三遍概括为：第一遍通读抓结构，第二遍带问题精读并做标注，第三遍只读自己标注的部分串联成自己的话。他强调第三遍不是重复，而是输出。",
       cites:"转写稿 19:16 - 24:05"}]}
  }
};

function sampleQa(runId){ return SAMPLE.qa[runId] || {history: []}; }

/* ================= 首屏统计 ================= */
function fmtDur(ms){
  const s = Math.round(ms / 1000);
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return h ? h + " h " + m + " min" : m + " min";
}
function fmtNum(n){ return Number(n || 0).toLocaleString("en-US"); }

async function loadHero(){
  try{
    const r = await jfetch("/api/runs?page=1&page_size=50");
    const total = r.total != null ? r.total : (r.runs ? r.runs.length : 0);
    $("#hl-total").textContent = fmtNum(total) + " 期";
    const first = r.runs && r.runs[0];
    $("#hl-last").textContent = first ? (first.generated_at || "—") : "暂无";
    if(!OFFLINE) $("#hl-api").textContent = (location.protocol === "file:" ? API || "同源" : "同源") + " /api/runs";
    $("#vol").textContent = "LIVE — 在库 " + fmtNum(total) + " 期";
  }catch(e){
    $("#hl-total").textContent = fmtNum(SAMPLE.total) + " 期";
    $("#hl-last").textContent = SAMPLE.runs[0].generated_at;
    $("#hl-api").textContent = "演示数据（离线）";
  }
  const d = new Date();
  const week = "日一二三四五六"[d.getDay()];
  $("#kicker-date").textContent = d.getFullYear() + " 年 " + (d.getMonth() + 1) + " 月 " + d.getDate() + " 日 · 星期" + week;
}

/* ================= 特稿 ================= */
let currentRunId = null;
let currentVideoUrl = "";

function showFeatureEmpty(message){
  currentRunId = null;
  currentVideoUrl = "";
  const hint = $("#feature-hint");
  if(hint){ hint.textContent = ""; hint.title = ""; }
  $("#feature-body").innerHTML = '<p class="skeleton">' + esc(message) + '</p>';
  syncFeatureMarks();
}

async function openFeature(runId){
  currentRunId = runId;
  const body = $("#feature-body");
  body.innerHTML = '<p class="skeleton">正在装订这一期…</p>';
  const fhint = $("#feature-hint");
  if(fhint) fhint.textContent = "";
  let d;
  try{
    d = await jfetch("/api/runs/" + encodeURIComponent(runId));
  }catch(e){
    if(!OFFLINE){ showFeatureEmpty("这一期暂时读不出来（" + e.message + "）。回目录看看其它期。"); return; }
    const s = SAMPLE.runs.find(x => x.run_id === runId);
    d = Object.assign({}, s, SAMPLE.details[runId] || {sections_detail: []});
  }
  const qa = sampleQa(runId);
  try{
    const h = await jfetch("/api/runs/" + encodeURIComponent(runId) + "/qa");
    if(h && h.history) qa.history = h.history;
  }catch(e){ if(OFFLINE) qa.history = sampleQa(runId).history; }

  const sections = d.sections_detail || [];
  currentVideoUrl = d.url || "";
  body.innerHTML =
    '<article class="article">' +
      '<header class="art-head">' +
        '<h2>' + esc(d.title_full || d.title) + '</h2>' +
        (d.subtitle ? '<div class="art-sub">' + esc(d.subtitle) + '</div>' : "") +
        '<div class="art-byline">' +
          (d.uploader ? '<span>文 / <a href="' + (d.uploader_id ? "https://space.bilibili.com/" + esc(d.uploader_id) : "https://search.bilibili.com/upuser?keyword=" + encodeURIComponent(d.uploader)) + '" target="_blank" rel="noopener">' + esc(d.uploader) + '</a></span>' : "") +
          (d.bvid ? '<span><a href="' + esc(currentVideoUrl || ("https://www.bilibili.com/video/" + d.bvid)) + '" target="_blank" rel="noopener">' + esc(d.bvid) + '</a></span>' : "") +
          (d.duration_text ? '<span>' + esc(d.duration_text) + '</span>' : "") +
          (d.generated_at ? '<span>刊于 ' + esc(String(d.generated_at).split(" ")[0]) + '</span>' : "") +
        '</div>' +
      '</header>' +
      '<p class="lead' + ((d.has_report && d.lead) ? "" : " empty") + '">' +
        esc(d.has_report ? (d.lead || "") : "这一期还没有生成报告：点「继续解析」会沿用已完成的转写与大纲缓存，从断点继续。") +
      '</p>' +
      (sections.length ?
        '<ul class="chapters">' + sections.map((s, i) =>
          '<li data-sec="' + (i + 1) + '" style="cursor:pointer" title="翻开这一章">' +
          '<span class="no">' + String(i + 1).padStart(2, "0") + '</span>' +
          '<div class="crow"><span class="t">' + esc(s.heading) + '</span>' +
          '<span class="dur">' + esc((s.time_range || "").replace("-", " – ")) + '</span></div>' +
          (s.intent ? '<div class="desc">' + esc(s.intent) + '</div>' : "") +
          '</li>').join("") + '</ul>' : "") +
      '<div class="actions">' +
        (!d.has_report && d.url ? '<button class="act" id="btn-resume" data-url="' + esc(d.url) + '" data-mode="' + esc(d.mode || "") + '" title="沿用已完成的转写与大纲缓存继续解析">继续解析<span>→</span></button>' : "") +
        (d.has_report ? '<button class="act" id="btn-read" data-run="' + esc(runId) + '">翻开全文<span>→</span></button>' : "") +
        (d.has_report ? '<a class="act" href="' + API + '/report/' + encodeURIComponent(runId) + '" target="_blank" rel="noopener">原样打开</a>' : "") +
        (d.has_report && !d.has_frames ? '<a class="act" href="' + API + '/api/runs/' + encodeURIComponent(runId) + '/markdown">导出 MD</a>' : "") +
        (d.has_report ? '<a class="act" href="' + API + '/api/runs/' + encodeURIComponent(runId) + '/pdf">导出 PDF</a>' : "") +
        (d.has_report ? '<a class="act" href="' + API + '/api/runs/' + encodeURIComponent(runId) + '/png">导出 PNG</a>' : "") +
        '<button class="act" id="btn-rename" data-run="' + esc(runId) + '">改名</button>' +
        '<button class="act" id="btn-fav" data-fav="' + (d.favorite ? 1 : 0) + '">收藏本文<span id="fav-mark">' + (d.favorite ? "★" : "☆") + '</span></button>' +
      '</div>' +
      '<div class="letters">' +
        '<h4>LETTERS · 致编辑部</h4>' +
        '<div id="letters-list">' + (qa.history.length ? qa.history.map(renderLetter).join("") : LETTERS_EMPTY) + '</div>' +
        '<div class="askline"><input type="text" id="ask-input" placeholder="就本期内容提问，答案只依据转写稿…" aria-label="提问"><button id="btn-ask">寄出 →</button></div>' +
      '</div>' +
    '</article>';

  const favBtn = $("#btn-fav");
  favBtn.addEventListener("click", () => toggleFav(runId, favBtn));
  const renameBtn = $("#btn-rename");
  if(renameBtn) renameBtn.addEventListener("click", () => startRename(runId));
  const readBtn = $("#btn-read");
  if(readBtn) readBtn.addEventListener("click", () => openReaderPage(runId));
  const resumeBtn = $("#btn-resume");
  if(resumeBtn) resumeBtn.addEventListener("click", () => resumeRun(resumeBtn.dataset.url, resumeBtn.dataset.mode));
  $$("#feature-body .chapters li[data-sec]").forEach(li => {
    li.addEventListener("click", () => {
      if(d.has_report) openReaderPage(runId, parseInt(li.dataset.sec, 10));
      else toast("这一期还没有生成报告，点「继续解析」继续");
    });
  });
  const askBtn = $("#btn-ask");
  /* 事件委托：ask() 只重绘 #letters-list 内部，容器上的监听不会失效 */
  $("#letters-list").addEventListener("click", e => {
    const btn = targetClosest(e, ".l-del");
    if(btn) deleteLetter(runId, btn);
  });
  askBtn.addEventListener("click", () => ask(runId, askBtn));
  $("#ask-input").addEventListener("keydown", e => { if(e.key === "Enter") ask(runId, askBtn); });
  /* 板块标题旁标注正在展示的是哪一期；目录里同步「本期特稿」标记 */
  const hint = $("#feature-hint");
  if(hint){
    hint.textContent = "正在展示 · " + (d.title_full || d.title || "");
    hint.title = hint.textContent;
  }
  syncFeatureMarks();
}

const LETTERS_EMPTY = '<p class="letters-empty">还没有来信。就这一期提个问题吧。</p>';

/* 视频链接追加 t= 秒数；本地文件不是 http(s)，不生成跳转 */
function videoAt(url, seconds){
  if(!/^https?:/i.test(url || "")) return "";
  const t = Math.max(0, Math.round(Number(seconds) || 0));
  return url + (url.indexOf("?") >= 0 ? "&" : "?") + "t=" + t;
}

/* 未完成的一期续跑：把 meta 里的来源写回投印表单并切回原模式。
   file:// URI 转成本地路径（Windows 去掉 /D: 前的斜杠），其余原样。 */
function formSource(url){
  if(!url) return "";
  if(url.indexOf("file://") === 0){
    try{
      let path = decodeURIComponent(new URL(url).pathname);
      if(/^\/[A-Za-z]:/.test(path)) path = path.slice(1);
      return path;
    }catch(e){ return ""; }
  }
  return url;
}

function resumeRun(url, runMode){
  const source = formSource(url);
  if(!source){ toast("这一期没有可用的来源地址，请重新粘贴视频链接或本地文件路径"); return; }
  $input("#url").value = source;
  if(runMode){
    setReadMode(runMode);
  }
  /* 旧输入对应的分P / 已解析提示可能失效：强制重新预检 */
  lastProbedUrl = null; probeOk = false; probeBlocked = false; probeBlockMsg = "";
  probedExisting = null; probedTitle = "";
  doProbe();
  $("#submit").scrollIntoView({behavior: scrollBehavior(), block: "start"});
  toast("已填入投印区，确认后点「投印 →」续跑");
}

/* 答案引用：§N 跳阅读页对应章节，▶ 时间戳跳原视频；摘要作为悬停提示 */
function renderCitations(l){
  const list = Array.isArray(l.citations) ? l.citations : [];
  if(!list.length) return "";
  return '<div class="cites">' + list.map(c => {
    const idx = Number(c.section_index);
    const sec = Number.isFinite(idx) && idx > 0 && currentRunId
      ? '<a class="cite-sec" href="' + API + '/read/' + encodeURIComponent(currentRunId) +
        '?sec=' + idx + '" target="_blank" rel="noopener" title="' +
        esc(c.snippet || "") + '">§' + idx + '</a>'
      : "";
    const href = videoAt(currentVideoUrl, c.seconds);
    const label = "▷ " + esc(c.time_text || "");
    const when = c.time_text
      ? (href
          ? '<a class="cite-ts" href="' + esc(href) + '" target="_blank" rel="noopener" title="' +
            esc(c.snippet || "") + '">' + label + '</a>'
          : '<span class="cite-ts">' + label + '</span>')
      : "";
    return '<span class="cite">' + sec + when +
      '<small>' + esc(c.snippet || "") + '</small></span>';
  }).join("") + '</div>';
}

function renderLetter(l, i){
  /* 下标即 GET /qa 返回 history 的顺序，删除接口按同一下标定位；
     离线演示插入的记录没有真实下标，不渲染删除钮 */
  const del = Number.isInteger(i)
    ? '<button class="l-del" data-letter="' + i + '" title="删除这封来信" aria-label="删除这封来信">✕</button>'
    : "";
  return '<div class="letter">' +
    '<div class="l-head"><p class="q">' + esc(l.question || "") + '</p>' + del + '</div>' +
    /* 与原控制台同口径：answer_html 由服务端 sanitize_section_html 清洗后走 innerHTML */
    '<div class="a">' + (l.answer_html || "") + '</div>' +
    renderCitations(l) +
    '</div>';
}

async function deleteLetter(runId, btn){
  if(OFFLINE){ toast("离线演示模式，暂不支持删除"); return; }
  const index = Number(btn.dataset.letter);
  const letter = btn.closest(".letter");
  const question = letter && letter.querySelector(".q") ? letter.querySelector(".q").textContent : "";
  const ok = await askConfirm("letter", question);
  if(!ok) return;
  btn.disabled = true;
  try{
    await del("/api/runs/" + encodeURIComponent(runId) + "/qa/" + index);
    if(letter) letter.remove();
    const list = $("#letters-list");
    if(list && !list.querySelector(".letter")) list.innerHTML = LETTERS_EMPTY;
    /* 服务端已重排下标；剩下的来信按 DOM 顺序回填，避免下一次删错条目 */
    else if(list) $$(".l-del", list).forEach((b, i) => { b.dataset.letter = String(i); });
    toast("已撕掉这封来信");
  }catch(err){
    btn.disabled = false;
    toast("删除失败：" + err.message);
  }
}

async function toggleFav(runId, btn){
  const on = btn.dataset.fav === "1";
  try{
    if(on) await del("/api/runs/" + encodeURIComponent(runId) + "/favorite");
    else await post("/api/runs/" + encodeURIComponent(runId) + "/favorite");
    btn.dataset.fav = on ? "0" : "1";
    $("#fav-mark").textContent = on ? "☆" : "★";
    toast(on ? "已取消收藏" : "已收藏");
    loadRuns(state.page, true);
  }catch(e){
    toast(OFFLINE ? "离线演示模式，暂不支持收藏" : "操作失败：" + e.message);
  }
}

let asking = false;
async function ask(runId, btn){
  const input = $input("#ask-input");
  const q = (input.value || "").trim();
  if(!q || asking) return;
  asking = true; btn.disabled = true; btn.textContent = "回信中…";
  try{
    await post("/api/runs/" + encodeURIComponent(runId) + "/qa", {question: q});
    const h = await jfetch("/api/runs/" + encodeURIComponent(runId) + "/qa");
    const list = $("#letters-list");
    const prev = list.querySelectorAll(".letter").length;
    list.innerHTML = (h.history || []).map(renderLetter).join("") || list.innerHTML;
    /* 只给新到的那封一次性入场（历史回放不重播）；历史追加在尾部，新信即最后一封 */
    const fresh = list.querySelectorAll(".letter");
    if(fresh.length > prev) fresh[fresh.length - 1].classList.add("enter");
    input.value = "";
    toast("编辑部已回信");
  }catch(e){
    if(OFFLINE){
      const list = $("#letters-list");
      if(list.querySelector("p")) list.innerHTML = "";
      list.insertAdjacentHTML("afterbegin", renderLetter({question: q, answer_html: "（演示模式）这里会显示只依据转写稿生成的回答，并附上可点击的章节定位与时间戳引文。"}));
      list.firstElementChild.classList.add("enter");
      input.value = "";
    }else{
      toast("提问失败：" + e.message);
    }
  }finally{
    asking = false; btn.disabled = false; btn.textContent = "寄出 →";
  }
}

/* ================= 目录（报告库） ================= */
const state = {page: 1, pages: 1, q: "", fav: false, full: false, scrollAfterLoad: false};

/* ================= 批量导出（目录勾选） ================= */
let batchMode = false;
let batchFormat = "md";
/* 跨页保留勾选：翻页只是换了一屏，用户不必重新点一遍已选中的期 */
const picked = new Set();
/* run_id → 是否带视频截图：Markdown 不含图片，带截图的期在勾选阶段就禁用 */
const pickFrames = new Map();

function pruneFramed(){
  if(batchFormat !== "md") return 0;
  let removed = 0;
  for(const id of [...picked]){
    if(pickFrames.get(id)){ picked.delete(id); removed++; }
  }
  return removed;
}
function syncBatchNote(){
  const note = $("#batch-note");
  if(note) note.textContent = batchFormat === "md"
    ? "Markdown 不含图片 · 带截图报告不可选"
    : batchFormat === "png"
      ? "PNG 长图含截图 · 全部报告可选"
      : "PDF 含视频截图 · 全部报告可选";
}
function syncPicks(){
  pruneFramed();
  $$("#toc-list .pick").forEach(b => {
    const blocked = batchFormat === "md" && b.dataset.frames === "1";
    /** @type {HTMLButtonElement} */ (b).disabled = blocked;
    b.title = blocked ? "带视频截图的报告不支持 Markdown 导出，请改用 PDF" : "选中这一期";
    const on = picked.has(b.dataset.pickRun);
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
    const li = b.closest("li");
    if(li) li.classList.toggle("picked", on);
  });
  $("#batch-count").innerHTML = "已选 <b>" + picked.size + "</b> 期";
  $button("#batch-run").disabled = picked.size === 0;
  syncBatchNote();
}
function setBatchMode(on){
  if(on === batchMode) return;
  batchMode = on;
  $("#toc").classList.toggle("batch", on);
  const toggle = $("#batch-toggle");
  toggle.classList.toggle("on", on);
  toggle.textContent = on ? "退出批量" : "批量导出";
  if(!on) picked.clear();
  if(!on) closeFmtPick();
  syncPicks();
}
function togglePick(runId){
  if(!runId) return;
  if(picked.has(runId)) picked.delete(runId);
  else picked.add(runId);
  syncPicks();
}
function closeFmtPick(){
  const pick = $("#batch-format");
  if(!pick || !pick.classList.contains("open")) return;
  pick.classList.remove("open");
  $("#batch-fmt-btn").setAttribute("aria-expanded", "false");
}
function setBatchFormat(fmt, label){
  if(fmt === batchFormat){ closeFmtPick(); return; }
  batchFormat = fmt;
  const btn = $("#batch-fmt-btn");
  btn.dataset.fmt = fmt;
  btn.textContent = "格式 · " + (label || fmt);
  $$(".fmt-item", $("#batch-format")).forEach(x => {
    const on = x.dataset.fmt === fmt;
    x.classList.toggle("on", on);
    x.setAttribute("aria-selected", on ? "true" : "false");
  });
  const removed = pruneFramed();
  syncPicks();
  if(removed) toast("已取消 " + removed + " 期带视频截图的报告：Markdown 不含图片，可改用 PDF / PNG");
  closeFmtPick();
}

function zipStamp(){
  const d = new Date(), p = n => String(n).padStart(2, "0");
  return d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + "-" + p(d.getHours()) + p(d.getMinutes());
}

async function batchExport(){
  if(OFFLINE){ toast("离线演示模式，暂不支持批量导出"); return; }
  if(!picked.size){ toast("先勾选要导出的期数"); return; }
  const btn = $button("#batch-run");
  const ids = [...picked];
  btn.disabled = true;
  btn.textContent = batchFormat === "pdf" ? "正在打印…"
    : batchFormat === "png" ? "正在截长图…"
    : "正在打包…";
  try{
    const r = await fetch(API + "/api/runs/export", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({run_ids: ids, format: batchFormat})
    });
    if(!r.ok){
      let detail = String(r.status);
      try{ const j = await r.json(); if(j && j.detail) detail = String(j.detail); }catch(e){}
      throw new Error(detail);
    }
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "videread-" + batchFormat + "-" + zipStamp() + ".zip";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
    const exported = Number(r.headers.get("X-Exported") || ids.length) || ids.length;
    toast("已导出 " + exported + " 期");
    setBatchMode(false);
  }catch(e){
    toast("批量导出失败：" + e.message);
  }finally{
    btn.textContent = "导出 ZIP →";
    btn.disabled = picked.size === 0;
  }
}

$("#batch-toggle").addEventListener("click", () => setBatchMode(!batchMode));
$("#batch-all").addEventListener("click", () => {
  $$("#toc-list .pick:not(:disabled)").forEach(b => picked.add(b.dataset.pickRun));
  syncPicks();
});
$("#batch-clear").addEventListener("click", () => { picked.clear(); syncPicks(); });
$("#batch-fmt-btn").addEventListener("click", e => {
  e.stopPropagation();
  const pick = $("#batch-format");
  const open = pick.classList.toggle("open");
  $("#batch-fmt-btn").setAttribute("aria-expanded", open ? "true" : "false");
});
$("#batch-format").addEventListener("click", e => {
  const item = targetClosest(e, ".fmt-item[data-fmt]");
  if(item) setBatchFormat(item.dataset.fmt, item.dataset.label);
});
addEventListener("keydown", e => { if(e.key === "Escape") closeFmtPick(); });
$("#batch-run").addEventListener("click", batchExport);

/* 语言徽标：中文（默认）不标，其余语种标缩写，悬停看全名 */
const LANG_TAG = {en: {label: "EN", name: "English"}, ja: {label: "JA", name: "日本語"}};
function langTagOf(item){
  const lang = (item.lang || "").trim().toLowerCase();
  if(!lang || lang === "zh" || lang === "zh-cn" || lang === "zh-hans") return "";
  const info = LANG_TAG[lang];
  return '<span class="tag" title="这一期以 ' + esc(info ? info.name : lang) + ' 印制">' +
    esc(info ? info.label : lang.toUpperCase()) + '</span>';
}

function tagOf(item){
  /* 收藏期数：类型标签转朱红描边，与红星呼应；未收藏为灰描边 */
  if(!item.has_report) return '<span class="tag gray" title="这一期还没有生成报告，打开特稿可「继续解析」">未完成</span>';
  return '<span class="tag' + (item.favorite ? "" : " gray") + '">' + esc(structureZh(item.profile)) + '</span>';
}

/* ================= 往期目录 · 跟手预览 =================
   悬停目录行时，在指针旁浮出一张「校样卡」：期号、标题、导语、前四节与页脚元信息。
   卡片固定定位且 pointer-events:none，不挡行内的收藏 / 删除 / 勾选；指针初次进入
   目录直接钉在指针旁（不从屏幕角落飞入），行与行之间才做平滑跟随。
   reduced-motion 下不跟手，钉在悬停行右侧；触屏设备由 CSS 整体隐藏。 */
const TP_GAP = 22, TP_EDGE = 12;
const TP_FINE = matchMedia("(hover:hover) and (pointer:fine)");
const TP_REDUCE = matchMedia("(prefers-reduced-motion: reduce)");
const tocIndex = new Map();   /* run_id → 列表项，预览直接读这份快照 */
const tocDetail = new Map();  /* run_id → /api/runs/{run_id} 详情缓存 */
let tpEl = null, tpRow = null, tpTimer = 0, tpHeight = 240, tpWidth = 300, tpScrollAt = 0;
let tpX = 0, tpY = 0, tpTx = 0, tpTy = 0, tpRaf = 0, tpLast = 0;
let tpEnabled = true;
let coversEnabled = true;  /* 目录封面缩略图开关；存 videread.defaults.covers */

const tpCard = () => tpEl || (tpEl = $("#toc-preview"));

function tocPreviewHide(){
  clearTimeout(tpTimer);
  tpTimer = 0;
  cancelAnimationFrame(tpRaf);
  tpRaf = 0;
  tpRow = null;
  if(tpEl) tpEl.classList.remove("on");
}

function tpPlace(x, y){
  const card = tpCard();
  let left = x + TP_GAP;
  /* 指针贴近视口右缘时翻到左侧，上下再钳进视口，保证整张卡可见 */
  if(left + tpWidth > innerWidth - TP_EDGE) left = x - tpWidth - TP_GAP;
  left = Math.max(TP_EDGE, Math.min(left, innerWidth - tpWidth - TP_EDGE));
  const top = Math.max(TP_EDGE, Math.min(y - 26, innerHeight - tpHeight - TP_EDGE));
  card.style.translate = Math.round(left) + "px " + Math.round(top) + "px";
}

function tpPin(row){
  const card = tpCard();
  const r = row.getBoundingClientRect();
  let left = r.right + 16;
  if(left + tpWidth > innerWidth - TP_EDGE) left = r.left - tpWidth - 16;
  left = Math.max(TP_EDGE, Math.min(left, innerWidth - tpWidth - TP_EDGE));
  const top = Math.max(TP_EDGE, Math.min(r.top + r.height / 2 - tpHeight / 2, innerHeight - tpHeight - TP_EDGE));
  card.style.translate = Math.round(left) + "px " + Math.round(top) + "px";
}

function tpSettle(){
  tpHeight = tpCard().offsetHeight || tpHeight;
  if(tpRow && TP_REDUCE.matches) tpPin(tpRow);
  else tpPlace(tpX, tpY);
}

function tpTick(now){
  tpRaf = 0;
  /* 后台标签页回来时 dt 会很大，封顶防止卡片瞬移 */
  const dt = Math.min(Math.max(now - tpLast, 1), 64);
  tpLast = now;
  const k = 1 - Math.pow(1 - 0.2, dt / 16.7);
  tpX += (tpTx - tpX) * k;
  tpY += (tpTy - tpY) * k;
  tpPlace(tpX, tpY);
  if(Math.abs(tpTx - tpX) + Math.abs(tpTy - tpY) > 0.5) tpRaf = requestAnimationFrame(tpTick);
}

function tpAim(e, snap){
  tpTx = e.clientX;
  tpTy = e.clientY;
  if(snap){
    tpX = tpTx;
    tpY = tpTy;
    tpPlace(tpX, tpY);
    return;
  }
  if(!tpRaf){
    tpLast = performance.now();
    tpRaf = requestAnimationFrame(tpTick);
  }
}

function tpFill(row, item){
  const no = row.querySelector(".no");
  $("#tp-kicker").textContent = "PROOF · No." + (no ? no.textContent : "");
  const feature = item.run_id === currentRunId;
  const mark = $("#tp-mark");
  mark.textContent = feature ? "本期特稿" : (item.has_report ? "" : "未完成");
  mark.classList.toggle("hot", feature);
  $("#tp-title").textContent = item.title || item.run_id;
  const lead = $("#tp-lead");
  /* 详情未回来前先立骨架；未完成的期不请求详情，直接给一句去处 */
  lead.textContent = item.has_report ? "" : "这一期还没有生成报告，点开特稿可「继续解析」。";
  lead.hidden = !lead.textContent;
  $("#tp-sections").innerHTML = "";
  $("#tp-meta").textContent = [
    item.sections ? item.sections + " 节" : "",
    item.duration_text || "",
    structureZh(item.profile),
    item.generated_at || ""
  ].filter(Boolean).join(" · ");
}

function tpFillDetail(d){
  const lead = $("#tp-lead");
  const text = (d.lead || d.subtitle || "").trim();
  lead.textContent = text;
  lead.hidden = !text;
  const secs = d.sections_detail || [];
  const shown = secs.slice(0, 4);
  $("#tp-sections").innerHTML = shown.map((s, i) =>
    '<li><span class="tp-sec-no">' + String(i + 1).padStart(2, "0") + '</span>' +
    '<span class="tp-sec-h">' + esc(s.heading || "") + '</span>' +
    '<span class="tp-sec-time">' + esc(s.time_range || "") + '</span></li>').join("") +
    (secs.length > shown.length ? '<li class="tp-sec-more">另 ' + (secs.length - shown.length) + ' 节 …</li>' : "");
}

function tpLoad(runId, item){
  clearTimeout(tpTimer);
  if(!item.has_report){ tpSettle(); return; }
  const cached = tocDetail.get(runId);
  if(cached){
    tpFillDetail(cached);
    tpSettle();
    return;
  }
  /* 120ms 防抖：快速扫过整列时，只有真正停留的那一行才会发请求 */
  tpTimer = setTimeout(async () => {
    let d = null;
    if(OFFLINE){
      d = SAMPLE.details[runId] || null;
    }else{
      try{ d = await jfetch("/api/runs/" + encodeURIComponent(runId)); }
      catch(err){ d = null; }
    }
    if(!d) return;
    tocDetail.set(runId, d);
    if(!tpRow || tpRow.dataset.run !== runId) return; /* 指针已换行或离场 */
    tpFillDetail(d);
    tpSettle();
  }, 120);
}

function tocPreviewShow(e, row, item){
  const fresh = !tpRow;
  tpRow = row;
  tpFill(row, item);
  const card = tpCard();
  card.classList.add("on");
  tpWidth = card.offsetWidth || tpWidth;
  tpHeight = card.offsetHeight || tpHeight;
  if(TP_REDUCE.matches) tpPin(row);
  else tpAim(e, fresh);
  tpLoad(row.dataset.run, item);
}

function tocPreviewOver(e){
  if(!tpEnabled || !TP_FINE.matches){ tocPreviewHide(); return; }
  /* 滚轮滑过整列时行会从指针下经过并触发 pointerover，刚滚过就不要再浮出 */
  if(performance.now() - tpScrollAt < 150) return;
  const row = targetClosest(e, "#toc-list a[data-run]");
  if(!row || targetClosest(e, ".fav, .del, .pick")){ tocPreviewHide(); return; }
  const item = tocIndex.get(row.dataset.run);
  if(!item){ tocPreviewHide(); return; }
  if(row === tpRow) return;
  tocPreviewShow(e, row, item);
}

/* 指针在同一行里移动时 pointerover 不会再触发；跟随目标交给 pointermove 持续更新。
   卡片收起后 pointermove 也负责在滚动停稳后把预览重新叫回来。 */
function tocPreviewMove(e){
  if(!tpEnabled || !TP_FINE.matches) return;
  if(tpRow){
    if(!TP_REDUCE.matches) tpAim(e, false);
    return;
  }
  if(performance.now() - tpScrollAt < 150) return;
  const row = targetClosest(e, "#toc-list a[data-run]");
  if(!row || targetClosest(e, ".fav, .del, .pick")) return;
  const item = tocIndex.get(row.dataset.run);
  if(item) tocPreviewShow(e, row, item);
}

(function wireTocPreview(){
  const list = $("#toc-list");
  if(!list || !tpCard()) return;
  list.addEventListener("pointerover", tocPreviewOver);
  list.addEventListener("pointermove", tocPreviewMove);
  list.addEventListener("pointerleave", tocPreviewHide);
  /* 滚动时行位置与固定卡片脱节，直接收起；下次指针扫过再浮出 */
  addEventListener("scroll", () => {
    tpScrollAt = performance.now();
    if(tpRow) tocPreviewHide();
  }, {passive: true});
  addEventListener("resize", () => { if(tpRow) tocPreviewHide(); }, {passive: true});
  addEventListener("blur", () => { if(tpRow) tocPreviewHide(); });
})();

/* 设置 · 通用页签里的「目录悬停预览」开关；关掉时立即收卡并不再响应悬停 */
function setTocPreviewEnabled(on){
  tpEnabled = !!on;
  if(!tpEnabled) tocPreviewHide();
}

/* 封面开关：立即收起 / 恢复已有缩略图，并让后续重绘按新状态渲染。
   关掉时把 img 的 src 摘掉，避免继续挂着已发出的请求；重新打开再按 run_id 补回。 */
function setCoversEnabled(on){
  coversEnabled = !!on;
  document.documentElement.classList.toggle("no-covers", !coversEnabled);
  const rows = $$("#toc-list a[data-run]");
  if(coversEnabled && rows.length && !document.querySelector("#toc-list .cover-img")){
    /* 页面本就是在关闭状态下载入的，目录里根本没有缩略图节点，重绘一次补上 */
    loadRuns(null, true);
    return;
  }
  rows.forEach(a => {
    const img = /** @type {HTMLImageElement | null} */ (a.querySelector(".cover-img"));
    if(!img) return;
    if(coversEnabled){
      if(!img.getAttribute("src")){
        img.src = "/api/runs/" + encodeURIComponent(a.dataset.run) + "/cover";
      }
    }else{
      img.removeAttribute("src");
    }
  });
}

function setPager(page, pages, total, enabled){
  $("#pg-pages").textContent = pages;
  $("#pg-total").textContent = total;
  const jump = $input("#jump-page");
  jump.value = page;
  jump.max = pages;
  jump.disabled = !enabled;
}

async function loadRuns(page, silent){
  if(page) state.page = page;
  const list = $("#toc-list");
  tocPreviewHide();
  tocIndex.clear();
  if(!silent) list.innerHTML = '<li><p class="skeleton">正在翻检档案…</p></li>';

  const note = $("#search-note");
  if(state.full && state.q.trim().length >= 2){
    /* 全文检索结果是另一种行结构：批量勾选在这里收起，避免两套入口打架 */
    $button("#batch-toggle").disabled = true;
    if(batchMode) setBatchMode(false);
    let res;
    try{ res = await jfetch("/api/search?q=" + encodeURIComponent(state.q.trim())); }
    catch(e){ if(!OFFLINE){ toast("检索失败：" + e.message); return; } res = null; }
    let results = res ? res.results : [];
    if(OFFLINE){
      note.style.display = "block";
      note.innerHTML = "演示模式 · 全文检索在启动本地服务后可用";
      list.innerHTML = SAMPLE.runs.map((r, i) => rowOf(r, i)).join("");
      SAMPLE.runs.forEach(x => tocIndex.set(x.run_id, x));
      $("#toc-hint").textContent = "共 " + SAMPLE.runs.length + " 期";
      setPager(1, 1, SAMPLE.runs.length, false);
      $button("#prev-page").disabled = $button("#next-page").disabled = true;
      bindToc();
      syncPicks();
      return;
    }
    note.style.display = "block";
    note.innerHTML = results.length
      ? '在 <b>' + results.length + '</b> 期的转写稿里找到「' + esc(state.q.trim()) + '」'
      : '转写稿里没有找到「' + esc(state.q.trim()) + '」，试试更短的关键词';
    list.innerHTML = results.length ? results.map((r, i) =>
      '<li><a href="#" data-run="' + esc(r.run_id) + '">' +
        '<span class="no">' + String(i + 1).padStart(2, "0") + '</span>' +
        '<span class="t">' + esc(r.title || r.run_id) +
          (r.count != null ? '<small>命中 ' + r.count + ' 处 · ' + esc(r.uploader || "") + '</small>' : "") +
        '</span><span class="dots"></span>' +
        (r.snippet ? '<span class="dur" style="max-width:340px;white-space:normal">' + esc(r.snippet) + '</span>' : "") +
      '</a></li>').join("") :
      '<li><p class="skeleton">没有匹配的期数</p></li>';
    $("#toc-hint").textContent = "全文检索";
    setPager("", "—", "—", false);
    $button("#prev-page").disabled = $button("#next-page").disabled = true;
    $button("#jump-page").disabled = true;
    bindToc();
    syncPicks();
    return;
  }
  note.style.display = "none";
  $button("#batch-toggle").disabled = false;

  let r;
  try{
    r = await jfetch("/api/runs?page=" + state.page + "&page_size=10&q=" + encodeURIComponent(state.q) + (state.fav ? "&fav=1" : ""));
  }catch(e){
    if(!OFFLINE){ toast("读取目录失败：" + e.message); return; }
    let rows = SAMPLE.runs;
    if(state.fav) rows = rows.filter(x => x.favorite);
    if(state.q) rows = rows.filter(x => (x.title + x.uploader + x.bvid).toLowerCase().includes(state.q.toLowerCase()));
    list.innerHTML = rows.length ? rows.map((x, i) => rowOf(x, i)).join("") : '<li><p class="skeleton">没有匹配的期数</p></li>';
    rows.forEach(x => tocIndex.set(x.run_id, x));
    $("#toc-hint").textContent = "演示数据";
    setPager(1, 1, rows.length, false);
    $button("#prev-page").disabled = $button("#next-page").disabled = true;
    $button("#jump-page").disabled = true;
    bindToc();
    syncPicks();
    return;
  }
  const runs = r.runs || [];
  runs.forEach(x => tocIndex.set(x.run_id, x));
  list.innerHTML = runs.length ? runs.map((x, i) => rowOf(x, i)).join("") :
    '<li><p class="skeleton">' + (state.fav ? "还没有收藏任何一期" : "报告库还是空的，先去「投印新篇」解析一个视频") + '</p></li>';
  $("#toc-hint").textContent = "共 " + fmtNum(r.total) + " 期";
  setPager(r.page, r.pages, fmtNum(r.total), true);
  $button("#prev-page").disabled = r.page <= 1;
  $button("#next-page").disabled = r.page >= r.pages;
  state.pages = r.pages;
  bindToc();
  syncPicks();
  if(state.scrollAfterLoad){
    state.scrollAfterLoad = false;
    /* 翻页后回到目录板块顶部，让新列表从头看起 */
    requestAnimationFrame(() => document.getElementById("toc").scrollIntoView({behavior: scrollBehavior(), block: "start"}));
  }
}

function rowOf(item, i){
  /* 期号跨页连续：第 N 页从 (N-1)*10+1 续编，而不是每页都从 01 重来 */
  const no = (state.page - 1) * 10 + i + 1;
  /* 正在作为「本期特稿」展示的那一期：行加标记类 + 实心徽标，方便一眼定位 */
  const isFeature = item.run_id === currentRunId;
  if(item.has_report) pickFrames.set(item.run_id, !!item.has_frames);
  /* 封面按行懒加载：服务端首次请求时抓 B 站封面并落盘，失败由 error 事件隐去 */
  const cover = (OFFLINE || !coversEnabled) ? "" :
    '<span class="cover" aria-hidden="true"><img class="cover-img" src="/api/runs/' +
    encodeURIComponent(item.run_id) + '/cover" alt="" loading="lazy" decoding="async" ' +
    'title="B 站视频封面"></span>';
  return '<li' + (isFeature ? ' class="feature-now"' : "") + '><a href="#" data-run="' + esc(item.run_id) + '">' +
    (item.has_report ? '<button class="pick" type="button" data-pick-run="' + esc(item.run_id) + '" data-frames="' + (item.has_frames ? "1" : "0") + '" aria-pressed="false" aria-label="选中这一期" title="选中这一期"></button>' : "") +
    cover +
    '<span class="no">' + String(no).padStart(2, "0") + '</span>' +
    '<span class="t">' + esc(item.title) + '<small>' + esc(item.uploader || "—") + ' · ' + esc(item.generated_at || "") + '</small></span>' +
    '<span class="dots"></span>' +
    '<span class="dur">' + esc(item.duration_text || "—") + '</span>' +
    (isFeature ? '<span class="tag hot" title="这一期正在下方特稿区展示">本期特稿</span>' : "") +
    langTagOf(item) +
    (item.has_frames ? '<span class="tag gray" title="报告内嵌视频截图">带截图</span>' : "") +
    tagOf(item) +
    '<button class="fav' + (item.favorite ? " on" : "") + '" data-fav-run="' + esc(item.run_id) + '" data-on="' + (item.favorite ? 1 : 0) + '" title="收藏">' + (item.favorite ? "★" : "☆") + '</button>' +
    '<button class="del" data-del-run="' + esc(item.run_id) + '" data-del-title="' + esc(item.title || item.run_id) + '" title="删除这一期">✕</button>' +
    '</a></li>';
}

/* 特稿切换后同步目录标记：只动现有 DOM（行类与徽标），不重新拉列表。
   openFeature 初次渲染时 loadRuns 可能尚未完成或已用旧 currentRunId 画过，
   统一在这里收口，保证目录里「本期特稿」永远指向当前展示的那一期。 */
function syncFeatureMarks(){
  $$("#toc-list a[data-run]").forEach(a => {
    const isFeature = a.dataset.run === currentRunId;
    const li = a.closest("li");
    if(li) li.classList.toggle("feature-now", isFeature);
    const tag = a.querySelector(".tag.hot");
    if(isFeature && !tag){
      const fresh = document.createElement("span");
      fresh.className = "tag hot";
      fresh.title = "这一期正在下方特稿区展示";
      fresh.textContent = "本期特稿";
      const dots = a.querySelector(".dots");
      if(dots) dots.insertAdjacentElement("afterend", fresh);
      else a.appendChild(fresh);
    }else if(!isFeature && tag){
      tag.remove();
    }
  });
}

/* 删除退场动画，对应确认弹窗的文案「撕掉这一期？」，两条 WAAPI 串行（约 1.1s）：
   1) 0–0.40s  CSS .removing 类：3px 朱红横线从左向右划掉整行（勾销感），
               同时 fade 拍把整行褪成 35% 弱化态；
   2) 0.42–0.78s 撕落：整行逆时针倾斜 1.8°、向下脱落 8px、淡出——纸页被撕掉；
   3) 0.80–1.10s 收拢：行高与底线收到 0，后续行自然上移补位。
   拆成两条动画是因为单条多关键帧会把 transform/height 的插值摊满全时段
   （实测倾斜从 0.2s 就开始爬），串行执行每拍边界才干净。
   遵守 prefers-reduced-motion：命中时返回 null，调用方走瞬时重绘。 */
function collapseRow(row){
  if(!row || !row.animate || matchMedia("(prefers-reduced-motion: reduce)").matches) return null;
  row.style.overflow = "hidden";
  const link = row.querySelector("a");
  const ease = "cubic-bezier(.22,.61,.36,1)";
  const fade = row.animate(
    [{opacity: 1}, {opacity: .35}],
    {duration: 400, easing: ease, fill: "forwards"}
  );
  const tear = row.animate(
    [{opacity: .35, transform: "none"}, {opacity: 0, transform: "rotate(-1.8deg) translateY(8px)"}],
    {duration: 360, delay: 420, easing: ease, fill: "forwards"}
  );
  const collapse = row.animate(
    [
      {height: row.offsetHeight + "px", borderBottomColor: getComputedStyle(row).borderBottomColor},
      {height: "0px", borderBottomColor: "transparent"}
    ],
    {duration: 320, delay: 800, easing: ease, fill: "forwards"}
  );
  if(link){
    link.classList.add("removing");
    const unstyle = () => link.classList.remove("removing");
    fade.oncancel = unstyle;
    tear.oncancel = unstyle;
    collapse.oncancel = unstyle;
  }
  /* 返回带 finished/cancel 的薄封装：调用方 await finished、失败时 cancel 全部 */
  return {
    finished: Promise.all([fade.finished, tear.finished, collapse.finished]).then(() => {}),
    cancel(){
      for(const a of [fade, tear, collapse]) a.cancel();
    },
  };
}

function bindToc(){
  $$("#toc-list a[data-run]").forEach(a => {
    a.addEventListener("click", e => {
      if(targetClosest(e, ".fav") || targetClosest(e, ".del")) return;
      e.preventDefault();
      if(batchMode){
        const pick = /** @type {HTMLButtonElement | null} */ (a.querySelector(".pick"));
        if(pick && pick.disabled){
          toast("这一期带视频截图，Markdown 不含图片；请改用 PDF 导出");
        }else if(pick){
          togglePick(a.dataset.run);
        }
        return;
      }
      openFeature(a.dataset.run);
      document.getElementById("feature").scrollIntoView({behavior: scrollBehavior()});
    });
  });
  $$("#toc-list .pick").forEach(b => {
    b.addEventListener("click", e => {
      e.preventDefault();
      e.stopPropagation();
      togglePick(b.dataset.pickRun);
    });
  });
  $$("#toc-list .fav").forEach(b => {
    b.addEventListener("click", async e => {
      e.preventDefault();
      const runId = b.dataset.favRun, on = b.dataset.on === "1";
      try{
        if(on) await del("/api/runs/" + encodeURIComponent(runId) + "/favorite");
        else await post("/api/runs/" + encodeURIComponent(runId) + "/favorite");
        b.dataset.on = on ? "0" : "1";
        b.textContent = on ? "☆" : "★";
        b.classList.toggle("on", !on);
        if(OFFLINE){ toast(on ? "已取消收藏（演示）" : "已收藏（演示）"); return; }
        toast(on ? "已取消收藏" : "已收藏");
        if(currentRunId === runId) openFeature(runId);
        loadRuns(null, true);
      }catch(err){ toast("操作失败：" + err.message); }
    });
  });
  $$("#toc-list .del").forEach(b => {
    b.addEventListener("click", async e => {
      e.preventDefault();
      const runId = b.dataset.delRun;
      const title = b.dataset.delTitle || runId;
      if(OFFLINE){ toast("离线演示模式，暂不支持删除"); return; }
      const ok = await askConfirm("run", title);
      if(!ok) return;
      const fade = collapseRow(b.closest("li"));
      try{
        /* 接口与退场动画并行：网络再快动画也完整走完，慢了也不额外等待 */
        await Promise.all([del("/api/runs/" + encodeURIComponent(runId)), fade ? fade.finished : Promise.resolve()]);
        toast("已删除：" + title);
        picked.delete(runId);
        /* 报告删掉后，预检里的「已解析」提示作废，下次投印重新核对 */
        probeOk = false; lastProbedUrl = null; probedExisting = null; probedTitle = "";
        if(currentRunId === runId){
          currentRunId = null;
          try{
            const r = await jfetch("/api/runs?page=1&page_size=1");
            if(r.runs && r.runs[0]) openFeature(r.runs[0].run_id);
            else showFeatureEmpty("这一期已删除，报告库暂时是空的。先去「投印新篇」解析一个视频吧。");
          }catch(err2){
            showFeatureEmpty("这一期已删除。");
          }
        }
        loadRuns(null, true);
      }catch(err){
        /* 删除失败：撤销动画，行原样恢复 */
        if(fade) fade.cancel();
        toast("删除失败：" + err.message);
      }
    });
  });
}

/* ================= 投印（提交任务） ================= */
let mode = "standard";

/* 投印栏的阅读模式下拉：与语言 / 写作模型同款纸底细线触发钮。
   resumeRun / 默认设置回填也走这里，保证按钮、列表与提交变量一致。 */
function setReadMode(value){
  const pick = $("#read-mode-pick"), btn = $("#read-mode-btn");
  if(!pick || !btn) return false;
  const item = /** @type {HTMLElement | null} */ (pick.querySelector('.read-mode-item[data-mode="' + value + '"]'));
  if(!item) return false;
  $$(".read-mode-item", pick).forEach(x => x.classList.toggle("on", x === item));
  btn.dataset.mode = item.dataset.mode;
  btn.dataset.label = item.dataset.label;
  btn.textContent = "阅读模式 · " + item.dataset.label;
  mode = item.dataset.mode;
  return true;
}

(function wireReadModePick(){
  const btn = document.getElementById("read-mode-btn");
  const pick = document.getElementById("read-mode-pick");
  if(!btn || !pick) return;
  btn.addEventListener("click", e => {
    e.stopPropagation();
    const open = pick.classList.toggle("open");
    btn.setAttribute("aria-expanded", open ? "true" : "false");
  });
  pick.addEventListener("click", e => {
    const item = targetClosest(e, ".read-mode-item");
    if(!item) return;
    e.stopPropagation();
    setReadMode(item.dataset.mode);
    pick.classList.remove("open");
    btn.setAttribute("aria-expanded", "false");
  });
})();

let probeTimer = null;
$("#url").addEventListener("blur", e => {
  /* 焦点移入预检行（如点分P 下拉）时不预检，避免下拉被重绘打断 */
  const rt = /** @type {HTMLElement | null} */ (e.relatedTarget);
  if(rt && rt.closest && rt.closest("#probeline")) return;
  doProbe();
});
$("#url").addEventListener("input", () => {
  clearTimeout(probeTimer);
  probeTimer = setTimeout(doProbe, 900);
});

let probePages = [];   /* 预检拿到的分P列表（多P 视频才有值） */
let probeBlocked = false; /* 预检判定不可投印（付费内容或超长）时禁用投递 */
let probeBlockMsg = "";   /* 对应的阻止原因，提交时提示用户 */
let probeLimitSeconds = 7200; /* 预检返回的时长上限，供切换分P时就地判断 */
let probeLimitText = "2 小时";
let pageSelKey = null; /* 分P 列表对应的输入源，换源即失效 */

let selPageNum = null; /* 当前选中的分P（null = P1/未选） */
function selectedPage(){ return selPageNum || 1; }

/* 多P 切换后按所选分P 的时长重新判定是否超限，避免拿整包/上一P 的结论卡住 */
function updatePageBlock(item){
  const tooLong = !!(item && item.duration > probeLimitSeconds);
  probeBlocked = tooLong;
  probeBlockMsg = tooLong
    ? "所选分P 时长 " + (item.duration_text || "") + " 超过 " + probeLimitText + "，暂不支持解析"
    : "";
  $button("#btn-submit").disabled = tooLong;
  const warn = document.getElementById("page-warn");
  if(warn) warn.textContent = tooLong ? " · 超过 " + probeLimitText + " 上限，暂不支持投印" : "";
}

/* 分P 自绘下拉：触发钮 + 浮层（样式与搜索历史下拉同源） */
function renderPPick(){
  const cur = probePages.find(x => x.page === selPageNum) || probePages[0];
  const btn = '<button type="button" id="page-btn" class="ppick-btn" aria-haspopup="listbox" aria-expanded="false">' +
    'P' + cur.page + ' · ' + esc(cur.duration_text) + ' ▾</button>';
  const items = probePages.map(it =>
    '<button type="button" class="pp-item' + (it.page === selPageNum ? " on" : "") + '" data-page="' + it.page + '">' +
    '<span class="pp-no">P' + it.page + '</span>' +
    '<span class="pp-t">' + esc((it.title || "").slice(0, 30)) + '</span>' +
    '<span class="pp-d">' + esc(it.duration_text) + '</span></button>').join("");
  return btn + '<span class="ppick" id="page-pick">' + items + '</span>';
}
function wirePPick(){
  const btn = document.getElementById("page-btn");
  const pick = document.getElementById("page-pick");
  if(!btn || !pick) return;
  btn.addEventListener("click", e => {
    e.stopPropagation();
    pick.classList.toggle("open");
    btn.setAttribute("aria-expanded", pick.classList.contains("open") ? "true" : "false");
  });
  $$(".pp-item", pick).forEach(it => it.addEventListener("click", () => {
    selPageNum = parseInt(it.dataset.page, 10) || 1;
    const item = probePages.find(x => x.page === selPageNum) || probePages[0];
    btn.innerHTML = "P" + item.page + " · " + esc(item.duration_text) + ' ▾';
    $$(".pp-item", pick).forEach(x => x.classList.toggle("on", Number(x.dataset.page) === selPageNum));
    pick.classList.remove("open");
    btn.setAttribute("aria-expanded", "false");
    updatePageBlock(item);
  }));
}
document.addEventListener("click", e => {
  const pick = document.getElementById("page-pick");
  if(pick && pick.classList.contains("open") && !targetClosest(e, ".ppick-wrap")) pick.classList.remove("open");
  const langPick = document.getElementById("lang-pick");
  if(langPick && langPick.classList.contains("open") && !targetClosest(e, ".lang-wrap")){
    langPick.classList.remove("open");
    document.getElementById("lang-btn").setAttribute("aria-expanded", "false");
  }
  const modelPick = document.getElementById("model-pick");
  if(modelPick && modelPick.classList.contains("open") && !targetClosest(e, ".model-wrap")){
    modelPick.classList.remove("open");
    document.getElementById("model-btn").setAttribute("aria-expanded", "false");
  }
  const modePick = document.getElementById("read-mode-pick");
  if(modePick && modePick.classList.contains("open") && !targetClosest(e, ".mode-wrap")){
    modePick.classList.remove("open");
    document.getElementById("read-mode-btn").setAttribute("aria-expanded", "false");
  }
  const fmtPick = document.getElementById("batch-format");
  if(fmtPick && fmtPick.classList.contains("open") && !targetClosest(e, ".batch-fmt")) closeFmtPick();
});

/* 语言自绘下拉：触发钮复用 .mode 胶囊（与模式按钮同一套样式），浮层同分P 选择器 */
(function wireLangPick(){
  const btn = document.getElementById("lang-btn");
  const pick = document.getElementById("lang-pick");
  if(!btn || !pick) return;
  btn.addEventListener("click", e => {
    e.stopPropagation();
    const open = pick.classList.toggle("open");
    btn.setAttribute("aria-expanded", open ? "true" : "false");
  });
  $$(".lang-item", pick).forEach(it => it.addEventListener("click", () => {
    $$(".lang-item", pick).forEach(x => x.classList.toggle("on", x === it));
    btn.dataset.lang = it.dataset.lang;
    btn.dataset.label = it.dataset.label;
    btn.textContent = "语言 · " + it.dataset.label;
    pick.classList.remove("open");
    btn.setAttribute("aria-expanded", "false");
  }));
})();

/* 写作模型二级下拉：默认 / 厂商 → 该厂商可用模型。
   选中后只作用于本次投印（随任务提交端点与模型名），不改动设置页保存的模型；
   Key 留在服务端按端点解析，前端只拿脱敏信息。 */
let submitDefaultModel = "";
let submitDefaultBase = "";
let submitVendorModels = {};
let submitVendorNotes = {};
let submitVendorSeq = {};
let submitVendorLoading = {};
let submitSettingsLoaded = false;
let submitKeyedEndpoints = [];

/* /v1/models 会把语音 / 向量 / 已下架文本模型一并返回，写作下拉只留文本生成模型。
   小米 2026-10-21 下线的是 mimo-v2.5 / v2.5-pro 两个文本 ID；v2.5 的 ASR / TTS
   仍在售，但它们不是 chat 模型，同样不该出现在写作模型里。 */
const NON_WRITING_MODEL_RE = /(?:asr|tts|voice|whisper|transcribe|embedding|rerank|image|video|omni)/i;
const DEPRECATED_WRITING_MODELS = new Set(["mimo-v2.5", "mimo-v2.5-pro"]);
function isWritingModel(model){
  const id = String(model || "").trim();
  return !!id
    && !NON_WRITING_MODEL_RE.test(id)
    && !DEPRECATED_WRITING_MODELS.has(id.toLowerCase());
}

function modelNote(text){
  const el = document.createElement("div");
  el.className = "model-note";
  el.textContent = text;
  return el;
}
function submitVendorLabel(key){
  const opt = document.querySelector('#st-preset option[value="' + key + '"]');
  return opt ? opt.textContent.trim() : key;
}
function submitEndpointHasKey(base){
  /* 服务端给出的可用端点含 .env 配好的厂商；旧版后端没有该字段时退回本地判断 */
  if(submitKeyedEndpoints.includes(baseUrlKey(base))) return true;
  return !!savedKeyFor(base)
    || (baseUrlKey(base) === baseUrlKey(stEffectiveBaseUrl) && stHasActiveKey);
}
function submitVendorList(){
  /* 只列已经填过 Key 的厂商：没配 Key 的厂商选了也提交不了 */
  const list = Object.entries(LLM_PRESETS)
    .filter(([_key, p]) => submitEndpointHasKey(p.base_url))
    .map(([key, p]) => ({key, label: submitVendorLabel(key), base: p.base_url}));
  /* 自定义网关不在预设里：额外给一项「当前网关」，同样要求已保存 Key */
  if(submitDefaultBase
     && submitEndpointHasKey(submitDefaultBase)
     && !list.some(v => baseUrlKey(v.base) === baseUrlKey(submitDefaultBase))){
    list.unshift({key: "current", label: "当前网关（跟随设置）", base: submitDefaultBase});
  }
  return list;
}
function renderSubmitVendors(){
  const box = $("#model-vendors"), btn = $("#model-btn");
  if(!box) return;
  const currentBase = btn ? (btn.dataset.base || "") : "";
  box.textContent = "";
  const vendors = submitVendorList();
  if(!vendors.length){
    box.appendChild(modelNote("还没有已保存 API Key 的厂商，请先在「设置 → 写作模型」里填一次"));
    return;
  }
  vendors.forEach(v => {
    const group = document.createElement("span");
    group.className = "model-group";
    const head = document.createElement("button");
    head.type = "button";
    head.className = "lang-item model-vendor";
    head.dataset.vendor = v.key;
    head.dataset.base = v.base;
    head.setAttribute("aria-expanded", "false");
    head.textContent = v.label;
    if(currentBase && baseUrlKey(currentBase) === baseUrlKey(v.base)) head.classList.add("on");
    const panel = document.createElement("span");
    panel.className = "model-models";
    panel.dataset.base = v.base;
    group.appendChild(head);
    group.appendChild(panel);
    box.appendChild(group);
    if(submitVendorModels[baseUrlKey(v.base)]) renderVendorModels(v.base, panel);
  });
}
function renderVendorModels(base, panel){
  const models = submitVendorModels[baseUrlKey(base)] || [];
  const btn = $("#model-btn");
  const currentBase = btn ? (btn.dataset.base || "") : "";
  const currentModel = btn ? (btn.dataset.model || "") : "";
  panel.textContent = "";
  if(!models.length){
    panel.appendChild(modelNote(submitVendorNotes[baseUrlKey(base)] || "该服务未返回模型"));
    return;
  }
  models.slice(0, 200).forEach(model => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "lang-item model-item";
    if(baseUrlKey(currentBase) === baseUrlKey(base) && currentModel === model){
      item.classList.add("on");
    }
    item.dataset.model = model;
    item.dataset.base = base;
    item.dataset.label = model;
    item.textContent = model;
    panel.appendChild(item);
  });
}
async function loadVendorModels(base, panel){
  const key = baseUrlKey(base);
  if(submitVendorModels[key]){ renderVendorModels(base, panel); return; }
  if(OFFLINE){ panel.textContent = ""; panel.appendChild(modelNote("离线演示模式，启动本地服务后可拉取模型列表")); return; }
  if(submitVendorLoading[key]) return;
  submitVendorLoading[key] = true;
  const seq = submitVendorSeq[key] = (submitVendorSeq[key] || 0) + 1;
  panel.textContent = "";
  panel.appendChild(modelNote("正在拉取该服务可用模型…"));
  try{
    const r = await post("/api/settings/models", {base_url: base, api_key: ""});
    if(seq !== submitVendorSeq[key]) return;
    const models = (r.models || []).map(String).filter(isWritingModel);
    submitVendorModels[key] = models;
    submitVendorNotes[key] = models.length
      ? ""
      : "该服务没有可用于写作的文本模型（已过滤语音 / 下架模型）";
    renderVendorModels(base, panel);
  }catch(e){
    if(seq !== submitVendorSeq[key]) return;
    submitVendorNotes[key] = "拉取失败：" + (e.message || "未知错误");
    panel.textContent = "";
    panel.appendChild(modelNote(submitVendorNotes[key]));
  }finally{
    submitVendorLoading[key] = false;
  }
}
function resetSubmitModels(){
  /* 设置页换了端点 / Key 后，各厂商模型列表要重新拉 */
  submitVendorModels = {};
  submitVendorNotes = {};
  submitVendorSeq = {};
  submitVendorLoading = {};
  renderSubmitVendors();
}
function applySubmitSettings(s){
  /* 与设置弹窗共用同一份脱敏 Key 表；端点归属判断保持一致 */
  stSavedKeys = s.saved_keys || stSavedKeys;
  stEffectiveBaseUrl = s.base_url || stEffectiveBaseUrl;
  stHasActiveKey = !!s.has_key;
  stActiveMasked = s.api_key_masked || "";
  stKeySource = s.source || "env";
  submitDefaultBase = (s.base_url || "").trim();
  submitKeyedEndpoints = (s.available_endpoints || []).map(baseUrlKey);
  submitSettingsLoaded = true;
}
async function loadSubmitSettings(){
  if(OFFLINE) return;
  try{
    applySubmitSettings(await jfetch("/api/settings"));
    renderSubmitVendors();
  }catch(e){
    /* 拉取失败不影响投印：厂商列表仍按内置预设渲染 */
  }
}

(function wireModelPick(){
  const btn = document.getElementById("model-btn");
  const pick = document.getElementById("model-pick");
  if(!btn || !pick) return;
  btn.addEventListener("click", e => {
    e.stopPropagation();
    const open = pick.classList.toggle("open");
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    if(open){
      if(!submitSettingsLoaded) loadSubmitSettings();
      renderSubmitVendors();
    }
  });
  pick.addEventListener("click", e => {
    const vendor = targetClosest(e, ".model-vendor");
    if(vendor){
      e.stopPropagation();
      const panel = vendor.parentElement.querySelector(".model-models");
      const open = panel.classList.toggle("open");
      vendor.classList.toggle("open", open);
      vendor.setAttribute("aria-expanded", open ? "true" : "false");
      if(open) loadVendorModels(vendor.dataset.base, panel);
      return;
    }
    const item = targetClosest(e, ".model-item");
    if(!item) return;
    e.stopPropagation();
    $$(".model-item", pick).forEach(x => x.classList.toggle("on", x === item));
    btn.dataset.model = item.dataset.model || "";
    btn.dataset.base = item.dataset.base || "";
    btn.dataset.label = item.dataset.label || "默认";
    btn.textContent = "写作模型 · " + btn.dataset.label;
    btn.title = btn.dataset.model
      ? "写作模型：" + (btn.dataset.base ? btn.dataset.base + " / " : "") + btn.dataset.model
      : "写作模型：跟随设置" + (submitDefaultModel ? "（" + submitDefaultModel + "）" : "");
    pick.classList.remove("open");
    btn.setAttribute("aria-expanded", "false");
  });
})();

/* 把所选分P 写进提交链接：P1 保持裸链接（与裸 BV 提交同目录），
   其他分P 追加 ?p=N；已有 p 参数则替换。裸 BV 号先补全成标准链接。 */
function withPage(source, page){
  const url = /^BV[0-9A-Za-z]{10}$/i.test(source)
    ? "https://www.bilibili.com/video/" + source
    : source;
  const queryAt = url.indexOf("?");
  if(queryAt < 0) return page > 1 ? url + "?p=" + page : url;
  const base = url.slice(0, queryAt);
  const params = url.slice(queryAt + 1).split("&").filter(pair => pair.split("=")[0] !== "p");
  if(page > 1) params.push("p=" + page);
  return params.length ? base + "?" + params.join("&") : base;
}

let lastProbedUrl = null; /* 已预检过的输入：blur 重复触发同一输入时直接跳过 */
let probedExisting = null; /* 与 lastProbedUrl 对应的已有报告 */
let probedTitle = "";
let probeOk = false;

async function doProbe(){
  const url = $input("#url").value.trim();
  if(url === lastProbedUrl) return; /* 同一输入不重复预检（点分P 下拉触发 blur 的场景） */
  const line = $("#probeline");
  if(!url){
    probePages = []; pageSelKey = null; lastProbedUrl = null; probeBlocked = false;
    probeBlockMsg = ""; probedExisting = null; probedTitle = ""; probeOk = false;
    $button("#btn-submit").disabled = false; line.innerHTML = ""; return;
  }
  line.innerHTML = "预检中…";
  try{
    const p = await post("/api/probe", {url});
    lastProbedUrl = url;
    probedExisting = p.existing_run || null;
    probedTitle = p.title || "";
    probeOk = true;
    /* 付费内容：禁用投递按钮，提示暂不支持（流水线侧同样会拒绝） */
    if(p.paywalled){
      probeBlocked = true;
      probeBlockMsg = p.message || "这类付费视频暂不支持解析";
      $button("#btn-submit").disabled = true;
      line.innerHTML = '<span class="warn">' + esc(p.message) + '</span>';
      return;
    }
    /* 超长视频流水线侧同样会拒绝；预检就地禁用，避免用户空等一次提交 */
    probeBlocked = !!p.too_long;
    probeBlockMsg = p.too_long
      ? "视频时长 " + (p.duration_text || "") + " 超过 " + (p.limit_text || "上限") + "，暂不支持解析"
      : "";
    $button("#btn-submit").disabled = probeBlocked;
    /* 同一输入的重复预检保留用户已选的分P */
    const keepPage = (pageSelKey === url) ? selectedPage() : null;
    let html = "预检 · <b>" + esc(p.title || "未知标题") + "</b>";
    probeLimitSeconds = Number(p.limit_seconds) || 7200;
    probeLimitText = p.limit_text || "2 小时";
    if(p.pages && p.pages.length > 1){
      /* 多P：时长/超长判定跟随所选分P（选项里带各P时长），不显示整包时长 */
      probePages = p.pages; pageSelKey = url;
      selPageNum = keepPage || (p.current_page > 1 ? p.current_page : 1);
      html += ' · 分P <span class="ppick-wrap">' + renderPPick() + '</span>' +
        '<span id="page-warn" class="warn"></span>';
    } else {
      probePages = []; pageSelKey = url; selPageNum = null;
      html += " · 时长 <b>" + esc(p.duration_text || "—") + "</b>";
    }
    if(p.uploader) html += " · " + esc(p.uploader);
    if(p.too_long && probePages.length <= 1) html += ' · <span class="warn">超过 ' + esc(p.limit_text || "") + ' 上限，暂不支持投印</span>';
    if(p.existing_run) html += ' · <span class="warn">已解析过（' + esc(p.existing_run.generated_at) + '）</span> · <a href="' + p.existing_run.report_url + '" target="_blank" rel="noopener">查看上次报告</a>';
    line.innerHTML = html;
    wirePPick();
    if(probePages.length > 1){
      updatePageBlock(probePages.find(x => x.page === selectedPage()));
    }
  }catch(e){
    probePages = []; pageSelKey = null; /* 预检失败放行原文，过期分P一并失效 */
    lastProbedUrl = url; probeBlocked = false; probeBlockMsg = "";
    probedExisting = null; probedTitle = ""; probeOk = false;
    $button("#btn-submit").disabled = false;
    /* 付费内容类拒绝是确定性的（流水线会再次拦截），不追加「仍可提交」 */
    const rejected = String(e.message || "").indexOf("已拒绝解析") >= 0;
    line.innerHTML = OFFLINE ? "演示模式 · 预检在启动本地服务后可用"
      : rejected ? '<span class="warn">' + esc(e.message) + '</span>'
      : '<span class="warn">预检失败：' + esc(e.message) + '（仍可提交）</span>';
  }
}

function resetSubmitState(){
  const btn = $button("#btn-submit");
  btn.disabled = probeBlocked;
  btn.textContent = "投印 →";
  $("#submeta").innerHTML = "";
}

function beginSubmit(){
  const btn = $button("#btn-submit");
  btn.disabled = true;
  btn.textContent = "排片中…";
  $("#submeta").innerHTML = "";
}

/* 投印前确认是否已有解析记录：预检结果对应当前链接就直接用，
   否则补查一次（分P 改写链接、或用户没等预检完就点了投印）。 */
async function existingRunFor(target){
  if(probeOk && target === lastProbedUrl){
    return probedExisting ? { ...probedExisting, title: probedTitle } : null;
  }
  try{
    const p = await post("/api/probe", {url: target});
    if(p.existing_run) return { ...p.existing_run, title: p.title || "" };
  }catch(e){ /* 补查失败不阻断投印，按「没有记录」继续 */ }
  return null;
}

async function submitJob(){
  const url = $input("#url").value.trim();
  if(!url){ toast("先填一个 B 站链接或 BV 号"); return; }
  if(probeBlocked){ toast(probeBlockMsg || "预检未通过，暂不能投印"); return; }
  /* 多P 视频：仅当分P 列表仍对应当前输入时才改写链接，避免过期分P 误选 */
  const target = (probePages.length && pageSelKey === url) ? withPage(url, selectedPage()) : url;
  const btn = $button("#btn-submit");
  beginSubmit();
  try{
    let overwrite = false;
    const existing = await existingRunFor(target);
    if(existing){
      resetSubmitState();
      const subject = (existing.title ? "《" + existing.title + "》" : "")
        + (existing.generated_at ? " · 上次解析 " + existing.generated_at : "");
      const ok = await askConfirm("reprint", subject, existing.report_url);
      if(!ok) return;
      overwrite = true;
      beginSubmit();
    }
    const frames = $input("#frames-switch") ? !!$input("#frames-switch").checked : false;
    const langBtn = $("#lang-btn");
    const lang = langBtn ? (langBtn.dataset.lang || null) : null;
    const modelBtn = $("#model-btn");
    const modelWrite = modelBtn ? (modelBtn.dataset.model || null) : null;
    const modelBase = modelBtn ? (modelBtn.dataset.base || null) : null;
    /* 投印策略：命中历史记录并确认覆盖时忽略缓存全量重跑；否则沿用已有产物，
       让取消后的重投从断点续跑，避免重复付费。转写引擎按 .env 配置。 */
    const job = await post("/api/jobs", {url: target, mode, frames, lang, model_write: modelWrite, llm_base_url: modelBase, no_cache: overwrite, keep_audio: false});
    localStorage.setItem("videread.activeJob", job.job_id);
    /* 工单页在新标签打开：主页留在原地给出工单入口，并轮询终态刷新目录 */
    const win = window.open("/editorial/job/" + encodeURIComponent(job.job_id), "_blank");
    if(win) win.opener = null;
    showJobline(job.job_id);
    resetSubmitState();
    watchActiveJob();
    toast(win ? "已投递，工单页已在新标签打开" : "已投递；浏览器拦截了新标签，请点上方工单链接进入");
  }catch(e){
    $("#submeta").innerHTML = '<span style="color:var(--accent)">' + (OFFLINE ? "演示模式 · 提交任务在启动本地服务后可用" : "提交失败：" + esc(e.message)) + '</span>';
    toast(OFFLINE ? "离线演示模式，暂不支持提交" : "提交失败：" + e.message);
    btn.disabled = false; btn.textContent = "投印 →";
  }
}
$("#btn-submit").addEventListener("click", submitJob);
$("#url").addEventListener("keydown", e => { if(e.key === "Enter") submitJob(); });
/* 页面从 bfcache 恢复时脚本不重跑：提交锁可能停在“排片中…”。
   恢复时还原投印区，并按 localStorage 重新核对进行中的工单。 */
window.addEventListener("pageshow", e => {
  if(!e.persisted) return;
  resetSubmitState();
  checkActiveJob();
});

/* 行内改名：标题原地变输入框，回车保存 / Esc 或失焦取消 */
function startRename(runId){
  const h2 = /** @type {HTMLElement | null} */ (document.querySelector("#feature-body .article h2"));
  if(!h2 || h2.dataset.renaming) return;
  const current = h2.textContent;
  h2.dataset.renaming = "1";
  const input = document.createElement("input");
  input.className = "rename-input";
  input.value = current;
  input.maxLength = 200;
  h2.innerHTML = "";
  h2.appendChild(input);
  input.focus(); input.select();
  let settled = false;
  const finish = save => {
    if(settled) return;
    settled = true;
    delete h2.dataset.renaming;
    const val = input.value.trim();
    if(!save || !val || val === current){ h2.textContent = current; return; }
    h2.textContent = val; /* 乐观更新，失败回滚 */
    post("/api/runs/" + encodeURIComponent(runId) + "/title", {title: val})
      .then(() => { toast("已改名"); loadRuns(state.page); })
      .catch(err => { h2.textContent = current; toast("改名失败：" + err.message); });
  };
  input.addEventListener("keydown", e => {
    if(e.key === "Enter"){ e.preventDefault(); finish(true); }
    if(e.key === "Escape"){ e.preventDefault(); finish(false); }
  });
  input.addEventListener("blur", () => finish(false));
}

/* ================= 印务统计 ================= */
/* 累计指标带：回答"这一库一共多大、多贵、多省"。
   span 用「h/m」拆分，token 与期数走千分位。 */
function kpiCell(label, value, unit){
  return '<li><span class="k">' + esc(label) + '</span><span class="v">' + value +
    (unit ? '<i>' + esc(unit) + '</i>' : '') + '</span></li>';
}
function spanText(sec){
  const s = Math.max(0, Math.round(sec || 0));
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return h ? h + '<i>h</i>' + String(m).padStart(2, "0") + '<i>m</i>' : m + '<i>m</i>';
}
function statsBand(ov){
  const share = Math.round((ov.subtitle_share || 0) * 100);
  return '<ul class="stats-kpi">' +
    kpiCell("在库", fmtNum(ov.runs), "期") +
    kpiCell("视频总长", spanText(ov.duration_seconds)) +
    kpiCell("累计 TOKEN", fmtNum(ov.tokens)) +
    kpiCell("平均每期", spanText((ov.avg_ms || 0) / 1000)) +
    kpiCell("字幕优先", share + "%") +
    '</ul>';
}
async function loadStats(){
  const body = $("#stats-body");
  let overview = null, days;
  try{
    const r = await jfetch("/api/stats");
    overview = r.overview || null;
    days = r.days || [];
  }catch(e){
    if(!OFFLINE){ body.innerHTML = '<p class="skeleton">统计读取失败</p>'; return; }
    overview = SAMPLE.statsOverview;
    days = SAMPLE.statsDays;
  }
  /* days 由后端按日期倒序返回：取前 7 个才是最近 7 天，再翻回时间正序展示 */
  const recent = days.slice(0, 7).reverse();
  if(!recent.length){
    body.innerHTML = '<p class="skeleton">还没有台账记录，投印第一期后这里会出现累计概览与按日台账。</p>';
    return;
  }
  body.innerHTML =
    (overview ? statsBand(overview) : "") +
    '<table class="stats-table"><thead><tr>' +
    '<th>日期</th><th>期数</th><th>总耗时</th><th>TOKEN</th></tr></thead><tbody>' +
    recent.map(d =>
      '<tr><td><span class="d">' + esc(d.date) + '</span></td>' +
      '<td class="num">' + d.runs + '</td>' +
      '<td class="num">' + fmtDur(d.total_ms || 0) + '</td>' +
      '<td class="num">' + fmtNum(d.tokens || 0) + '</td></tr>').join("") +
    '</tbody></table>';
}

/* ================= 翻阅全文（新标签页打开） ================= */
function openReaderPage(runId, sec){
  const u = API + "/read/" + encodeURIComponent(runId) + (sec ? "?sec=" + sec : "");
  window.open(u, "_blank");
}

/* ================= 搜索历史（localStorage + 自定义下拉） ================= */
const HIST_KEY = "videread.searchHistory";
const HIST_MAX = 8;

function loadHist(){
  try{
    const v = JSON.parse(localStorage.getItem(HIST_KEY) || "[]");
    return Array.isArray(v) ? v.slice(0, HIST_MAX) : [];
  }catch(e){ return []; }
}
function saveHist(q){
  q = (q || "").trim();
  if(q.length < 2) return;
  const list = loadHist().filter(x => x.q !== q);
  list.unshift({q: q, t: new Date().toISOString().slice(0, 10)});
  try{ localStorage.setItem(HIST_KEY, JSON.stringify(list.slice(0, HIST_MAX))); }catch(e){}
}
function renderHist(){
  const box = $("#hist");
  const list = loadHist();
  box.innerHTML =
    '<div class="h-head"><span>RECENT · 最近搜索</span>' +
    (list.length ? '<button id="hist-clear">清空</button>' : "") + '</div>' +
    (list.length
      ? '<ul>' + list.map((x, i) =>
          '<li class="h-row">' +
          '<button class="h-item" data-i="' + i + '">' +
          '<span>' + esc(x.q) + '</span><span class="h-time">' + esc(x.t || "") + '</span>' +
          '</button>' +
          '<button class="h-del" data-i="' + i + '" title="删除这条记录">✕</button>' +
          '</li>').join("") + '</ul>'
      : '<p style="padding:12px 14px;font-size:12.5px;color:var(--faint);margin:0;">暂无搜索记录</p>');
  box.classList.add("open");
  box.setAttribute("aria-hidden", "false");
  $$(".h-item", box).forEach(b => b.addEventListener("click", () => {
    const list = loadHist();
    $input("#q").value = list[Number(b.dataset.i)].q;
    state.q = $input("#q").value;
    closeHist();
    loadRuns(1);
  }));
  $$(".h-del", box).forEach(b => b.addEventListener("click", e => {
    e.stopPropagation();
    const list = loadHist();
    list.splice(Number(b.dataset.i), 1);
    try{ localStorage.setItem(HIST_KEY, JSON.stringify(list)); }catch(err){}
    renderHist(); /* 重渲染保持面板展开 */
  }));
  const clear = $("#hist-clear");
  if(clear) clear.addEventListener("click", () => {
    try{ localStorage.removeItem(HIST_KEY); }catch(e){}
    renderHist();
  });
}
function closeHist(){
  $("#hist").classList.remove("open");
  $("#hist").setAttribute("aria-hidden", "true");
}
$("#q").addEventListener("focus", renderHist);
$("#q").addEventListener("keydown", e => { if(e.key === "Escape") closeHist(); });
document.addEventListener("click", e => {
  if(!targetClosest(e, ".qwrap")) closeHist();
});

/* ================= 其它 ================= */
let qTimer = null;
let qComposing = false;
$("#q").addEventListener("compositionstart", () => { qComposing = true; });
$("#q").addEventListener("compositionend", () => {
  /* 拼音上屏才算一次真正的输入：立即搜索并写入历史 */
  qComposing = false;
  state.q = $input("#q").value;
  saveHist(state.q);
  loadRuns(1);
});
$("#q").addEventListener("input", e => {
  /* 输入法组合中（拼音未上屏）跳过，避免 s'c 这类中间串混进历史 */
  if(qComposing || /** @type {InputEvent} */ (e).isComposing) return;
  clearTimeout(qTimer);
  qTimer = setTimeout(() => {
    state.q = $input("#q").value;
    saveHist(state.q);
    loadRuns(1);
  }, 350);
});
$("#fav-switch").addEventListener("change", e => { state.fav = /** @type {HTMLInputElement} */ (e.target).checked; loadRuns(1); });
$("#full-switch").addEventListener("change", e => {
  state.full = /** @type {HTMLInputElement} */ (e.target).checked;
  $input("#q").placeholder = state.full ? "在所有转写稿里搜关键词（至少 2 个字）…" : "按标题 / UP主 / BV 号过滤，或切到「全文」搜转写稿…";
  loadRuns(1);
});
$("#prev-page").addEventListener("click", () => { state.scrollAfterLoad = true; loadRuns(state.page - 1); });
$("#next-page").addEventListener("click", () => { state.scrollAfterLoad = true; loadRuns(state.page + 1); });

/* 封面取不到（本地文件、视频下架、离线演示）就收起缩略图，行高与其余条目一致。
   error 不冒泡，用捕获挂在列表容器上一次即可，翻页重绘也不必重绑。 */
$("#toc-list").addEventListener("error", e => {
  const img = /** @type {HTMLElement} */ (e.target);
  if(img && img.classList && img.classList.contains("cover-img") && img.parentElement){
    img.parentElement.classList.add("failed");
  }
}, true);

/* 跳页输入框：回车执行，change 时夹回有效范围 */
$("#jump-page").addEventListener("keydown", e => {
  if(e.key !== "Enter") return;
  const input = /** @type {HTMLInputElement} */ (e.target);
  const v = parseInt(input.value, 10);
  if(!Number.isFinite(v)) return;
  input.blur();
  state.scrollAfterLoad = true;
  loadRuns(Math.min(Math.max(1, v), state.pages));
});
$("#jump-page").addEventListener("change", e => {
  const input = /** @type {HTMLInputElement} */ (e.target);
  const v = parseInt(input.value, 10);
  if(Number.isFinite(v)) input.value = String(Math.min(Math.max(1, v), state.pages));
});

let progTicking = false;
function updateProgress(){
  const h = document.documentElement;
  $("#progress").style.width = (h.scrollTop / (h.scrollHeight - h.clientHeight) * 100) + "%";
  progTicking = false;
}
addEventListener("scroll", () => {
  if(progTicking) return;
  progTicking = true;
  requestAnimationFrame(updateProgress);
}, {passive: true});

/* ================= 右侧悬浮目录（scrollspy） ================= */
const spyIds = ["submit", "feature", "toc", "stats"];
const spyEls = spyIds.map(id => document.getElementById(id));
const sideTop = $("#side-top");
const SIDE_TOP_AT = 240;
function updateSpy(){
  const doc = document.documentElement;
  let cur = "";
  const pos = scrollY + innerHeight * 0.35;
  spyEls.forEach(s => { if(s && s.offsetTop <= pos) cur = s.id; });
  /* 页面已滚到底时，最后一个区块可能够不到判定线（下方空间不足），
     直接点亮末项，保证「印务统计」可高亮可定位。 */
  if(scrollY + innerHeight >= doc.scrollHeight - 4) cur = spyIds[spyIds.length - 1];
  $$(".side-nav a[data-spy]").forEach(a =>
    a.classList.toggle("on", a.dataset.spy === cur));
  /* 回到顶部：滑过一段距离才淡入，停在页首时不占视线（用 visibility 保留占位，目录不跳动） */
  sideTop.classList.toggle("show", scrollY > SIDE_TOP_AT);
}
addEventListener("scroll", updateSpy, {passive: true});
addEventListener("resize", updateSpy);
updateSpy();
/* 悬浮目录里的回到顶部：不用锚点，避免把 #top 写进地址栏影响刷新定位 */
sideTop.addEventListener("click", () => scrollTo({top: 0, behavior: scrollBehavior()}));

const io = new IntersectionObserver(es => {
  es.forEach(e => { if(e.isIntersecting){ e.target.classList.add("in"); io.unobserve(e.target); } });
}, {threshold: .1});
$$(".reveal").forEach(el => io.observe(el));

function refreshAll(){
  loadHero(); loadRuns(1, true); loadStats();
  if(currentRunId) openFeature(currentRunId);
  updateConfFootnote();
}

/* 页脚版权页的转写/执笔两行（模型设置保存后也要即时刷新） */
function updateConfFootnote(){
  jfetch("/api/config").then(c => {
    const asr = $("#conf-asr");
    if(asr) asr.textContent = (c.asr_backend || "—") + (c.asr_model ? " · " + c.asr_model : "");
    const llm = $("#conf-llm");
    if(llm){
      const models = Array.from(new Set([c.llm_model_plan, c.llm_model_write].filter(Boolean)));
      llm.textContent = models.length ? models.join(" / ") : "—";
    }
    /* 写作模型「默认」项带出当前生效模型名；已选具体模型时不覆盖按钮 */
    submitDefaultModel = (c.llm_model_write || "").trim();
    const defaultItem = $('#model-pick .model-item[data-model=""]');
    if(defaultItem){
      defaultItem.textContent = submitDefaultModel
        ? "默认（跟随设置：" + submitDefaultModel + "）"
        : "默认（跟随设置）";
    }
    const modelBtn = $("#model-btn");
    if(modelBtn && !modelBtn.dataset.model){
      modelBtn.title = "写作模型：跟随设置" + (submitDefaultModel ? "（" + submitDefaultModel + "）" : "");
    }
    /* 本地没保存过「默认带截图」时，投印开关跟随服务端 .env 的 FRAMES；
       用户改过默认值或手动拨过开关后不再覆盖 */
    if(!framesDefaultApplied && typeof c.frames === "boolean"){
      framesDefaultApplied = true;
      const fs = $input("#frames-switch");
      if(fs) fs.checked = c.frames;
    }
  }).catch(() => {
    const asr = $("#conf-asr"), llm = $("#conf-llm");
    if(asr) asr.textContent = "—";
    if(llm) llm.textContent = "—";
  });
}

/* 有进行中的工单时，在投印区给一个进入工单页的入口（终态/不存在则清标记） */
function showJobline(id){
  $("#jobline").innerHTML = '投印中 · 工单 <b>' + esc(id) + '</b> · <a href="/editorial/job/' + encodeURIComponent(id) + '" target="_blank" rel="noopener">进入工单页盯进度 →</a>';
}
function clearJobline(){
  localStorage.removeItem("videread.activeJob");
  $("#jobline").innerHTML = "";
}
/* 提交后留在主页的代价是主页不知道工单何时终态——15s 轻量轮询兜底：
   终态即清行，完成时 toast + 刷新目录（工单页才有的实时反馈，这里只要个结果） */
let jobPoll = null;
function watchActiveJob(){
  if(jobPoll) return;
  jobPoll = setInterval(async () => {
    const id = localStorage.getItem("videread.activeJob");
    if(!id){ clearInterval(jobPoll); jobPoll = null; $("#jobline").innerHTML = ""; return; }
    try{
      const job = await jfetch("/api/jobs/" + encodeURIComponent(id));
      if(JOB_TERMINAL.has(job.state)){
        clearJobline();
        clearInterval(jobPoll); jobPoll = null;
        if(job.state === "done"){
          toast("新的一期印好了");
          loadRuns(1, true);
          if(job.run_id) openFeature(job.run_id);
        }
      }
    }catch(e){
      /* 工单已被清理（重启后只恢复 queued/running）时停止轮询，别一直打 404 */
      if(e && e.status === 404){
        clearJobline();
        clearInterval(jobPoll); jobPoll = null;
      }
    }
  }, 15000);
}
async function checkActiveJob(){
  const id = localStorage.getItem("videread.activeJob");
  if(!id){ $("#jobline").innerHTML = ""; return; }
  try{
    const job = await jfetch("/api/jobs/" + encodeURIComponent(id));
    if(JOB_TERMINAL.has(job.state)){
      clearJobline();
      return;
    }
    showJobline(id);
    watchActiveJob();
  }catch(err){
    /* 404 = 工单确实没了才清标记；服务暂时下线时保留 */
    if(err && err.status === 404){
      localStorage.removeItem("videread.activeJob");
      $("#jobline").innerHTML = "";
    }
  }
}

/* ================= 模型设置（自定义 API Key / 模型） ================= */
const LLM_PRESETS = {
  deepseek:   {base_url: "https://api.deepseek.com/v1", plan: "deepseek-chat", write: "deepseek-chat"},
  xiaomi:     {base_url: "https://api.xiaomimimo.com/v1", plan: "mimo-v2.6-flash", write: "mimo-v2.6-flash"},
  dashscope:  {base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", plan: "qwen-plus", write: "qwen-max"},
  moonshot:   {base_url: "https://api.moonshot.cn/v1", plan: "moonshot-v1-8k", write: "moonshot-v1-32k"},
  openai:     {base_url: "https://api.openai.com/v1", plan: "gpt-4o-mini", write: "gpt-4o"},
  openrouter: {base_url: "https://openrouter.ai/api/v1", plan: "openai/gpt-4o-mini", write: "openai/gpt-4o"},
  ollama:     {base_url: "http://127.0.0.1:11434/v1", plan: "qwen2.5", write: "qwen2.5"}
};

function openSettings(){
  if(OFFLINE){ toast("离线演示模式，暂不支持设置"); return; }
  $("#settings-veil").classList.add("open");
  $("#settings-veil").setAttribute("aria-hidden", "false");
  setStNote("");
  syncGeneralPane(); /* 通用页签：主题与投印默认值随开随显 */
  jfetch("/api/settings").then(s => {
    stEffectiveBaseUrl = s.base_url || "";
    $input("#st-base-url").value = s.base_url || "";
    $input("#st-model-plan").value = s.model_plan || "";
    $input("#st-model-write").value = s.model_write || "";
    /* 转写引擎：页面选项即事实源。打开时预选当前生效的后端
       （用户覆盖过用覆盖值，否则用 .env 的值兜底），保存即以页面所选为准；
       生效值不在选项里（罕见别名）时动态补一项，保证回显不丢 */
    const asrSel = $select("#st-asr");
    const asrNow = s.asr_backend_custom || s.asr_backend || "funasr";
    if(!asrSel.querySelector('option[value="' + asrNow + '"]')){
      asrSel.add(new Option(asrNow + "（当前生效）", asrNow));
    }
    asrSel.value = asrNow;
    stSavedKeys = s.saved_keys || {};
    stHasActiveKey = !!s.has_key;
    stActiveMasked = s.api_key_masked || "";
    stKeySource = s.source || "env";
    const keyInput = $input("#st-api-key");
    keyInput.value = "";
    /* 当前端点能对上预设就选中它（用户只见 Key 输入框）；
       对不上说明是自定义网关，才露出 Base URL 一栏 */
    const preset = detectPreset(s.base_url || "");
    $select("#st-preset").value = preset;
    setBaseVisible(preset === "custom");
    updateKeyPlaceholder();
    fetchModels(); /* 该端点保存过 Key 时，打开即带出可选模型 */
  }).catch(e => { closeSettings(); toast("读取设置失败：" + e.message); });
}
function closeSettings(){
  const veil = $("#settings-veil");
  if(!veil.classList.contains("open")) return;
  veil.classList.remove("open");
  veil.setAttribute("aria-hidden", "true");
}
function setStNote(html, ok){
  const note = $("#st-note");
  note.innerHTML = html;
  note.classList.toggle("ok", ok === true);
  note.classList.toggle("bad", ok === false);
}
function settingsForm(){
  return {
    api_key: $input("#st-api-key").value.trim(),
    base_url: $input("#st-base-url").value.trim(),
    model_plan: $input("#st-model-plan").value.trim(),
    model_write: $input("#st-model-write").value.trim()
  };
}

function setAsrNote(html, ok){
  const note = $("#st-asr-note");
  if(!note) return;
  note.innerHTML = html;
  note.classList.toggle("ok", ok === true);
  note.classList.toggle("bad", ok === false);
}

$("#st-asr-save").addEventListener("click", async () => {
  const btn = $button("#st-asr-save");
  const backend = $select("#st-asr").value;
  if(!backend){ setAsrNote("请选择一个转写引擎", false); return; }
  btn.disabled = true;
  try{
    await post("/api/settings/asr", {backend});
    setAsrNote("已保存，之后投印的报告都会用它转写", true);
    toast("转写引擎已切换：" + backend);
    updateConfFootnote();
  }catch(e){
    setAsrNote("保存失败：" + esc(e.message), false);
  }finally{
    btn.disabled = false;
  }
});

/* 按当前 Key / 网关拉取可用模型列表；模型输入框点开即出下拉面板 */
let stModelCache = [];      /* 最近一次拉到的模型 id */
let stModelsSeq = 0;        /* 请求序号：快速切换厂商时丢弃过期响应 */
let stSuggestFor = null;    /* 当前展开建议面板的输入框 id */
let stEffectiveBaseUrl = "";/* 打开弹窗时的生效端点（判断回退 Key 是否匹配） */
let stTypedQuery = false;   /* 本次聚焦后用户是否输入过；没输入过则展开全部、不过滤 */
let stSavedKeys = {};       /* 端点 → 脱敏 Key；切换服务商时据此沿用之前填过的 Key */
let stHasActiveKey = false; /* 当前生效端点是否有 Key（含 .env 回退） */
let stActiveMasked = "";
let stKeySource = "env";

function baseUrlKey(url){ return (url || "").trim().replace(/\/+$/, ""); }
function savedKeyFor(base){ return stSavedKeys[baseUrlKey(base)] || ""; }
function activeEndpointHasKey(){
  const base = $input("#st-base-url").value.trim() || stEffectiveBaseUrl;
  return !!savedKeyFor(base)
    || (baseUrlKey(base) === baseUrlKey(stEffectiveBaseUrl) && stHasActiveKey);
}
/* 切换服务商/端点时更新 Key 输入框提示：已保存过就提示留空沿用 */
function updateKeyPlaceholder(){
  const base = $input("#st-base-url").value.trim() || stEffectiveBaseUrl;
  const saved = savedKeyFor(base);
  const input = $input("#st-api-key");
  if(saved){
    input.placeholder = "已保存 " + saved + "（留空保持不变）";
  }else if(baseUrlKey(base) === baseUrlKey(stEffectiveBaseUrl) && stHasActiveKey){
    input.placeholder = (stKeySource === "custom" ? "已保存 " : ".env 中的 Key ")
      + stActiveMasked + "（留空保持不变）";
  }else{
    input.placeholder = "该端点还没有保存 Key（无需 Key 的网关可留空）";
  }
}

function fetchModels(){
  const form = settingsForm();
  if(!form.base_url) return;
  /* 没填 Key 且该端点也没保存过：回退的旧 Key 对新厂商必然失败，别浪费这次请求 */
  if(!form.api_key && !activeEndpointHasKey()){
    setStNote("填好该服务的 API Key 后会自动拉取模型列表");
    return;
  }
  const seq = ++stModelsSeq;
  setStNote("正在拉取可用模型列表…");
  post("/api/settings/models", {api_key: form.api_key, base_url: form.base_url}).then(r => {
    if(seq !== stModelsSeq) return;
    stModelCache = (r.models || []).map(String).filter(isWritingModel);
    setStNote("拉到 " + stModelCache.length + " 个可用模型：点模型栏直接选择，也可手动输入", true);
    applySuggest();
  }).catch(e => {
    if(seq !== stModelsSeq) return;
    stModelCache = [];
    applySuggest();
    setStNote("模型列表拉取失败（不影响保存，可手动填模型名）：" + esc(e.message), false);
  });
}
$("#st-api-key").addEventListener("blur", fetchModels);
$("#st-base-url").addEventListener("change", () => { updateKeyPlaceholder(); fetchModels(); });
$("#st-base-url").addEventListener("input", updateKeyPlaceholder);

/* Key 输入框显示/隐藏；不支持 CSS 遮罩的浏览器（Firefox）退回 type=password */
if(!CSS.supports("-webkit-text-security", "disc")){
  $input("#st-api-key").type = "password";
}
$("#st-key-toggle").addEventListener("click", () => {
  const input = $input("#st-api-key");
  const masked = input.classList.toggle("st-key-masked");
  $("#st-key-toggle").textContent = masked ? "显示" : "隐藏";
});

function applySuggest(){
  /* 渲染建议面板。过滤只对「用户本次聚焦后输入的内容」生效：
     打开面板时输入框里的值多半是预设/已保存的模型名，拿它过滤会把
     刚拉到的列表滤成空（面板看起来「什么都没有」）——所以未输入前
     一律展开全部，输入后才按内容过滤 */
  $$(".st-suggest").forEach(panel => {
    const input = $input("#" + panel.dataset.target);
    if(!input) return;
    const q = stTypedQuery ? input.value.trim().toLowerCase() : "";
    const hits = stModelCache.filter(m => !q || m.toLowerCase().includes(q)).slice(0, 200);
    panel.innerHTML = hits.length
      ? hits.map(m => '<button type="button" class="st-opt" data-v="' + esc(m) + '">' + esc(m) + '</button>').join("")
      : '<div class="st-empty">' + (stModelCache.length ? "无匹配项" : "（未拉到模型列表，手动输入即可）") + '</div>';
    panel.style.display = (stSuggestFor === input.id) ? "block" : "none";
  });
}
function openSuggest(input){
  stSuggestFor = input.id;
  stTypedQuery = false; /* 重新展开 = 回到「显示全部」状态 */
  if(!stModelCache.length) fetchModels(); /* 缓存为空则现场拉取 */
  applySuggest();
}
function closeSuggest(){
  stSuggestFor = null;
  applySuggest();
}

["st-model-plan", "st-model-write"].forEach(id => {
  const input = /** @type {HTMLInputElement} */ (document.getElementById(id));
  /* mousedown 先于 focus：已聚焦时再点击也能重新展开面板 */
  input.addEventListener("mousedown", () => {
    if(stSuggestFor !== input.id) openSuggest(input);
  });
  input.addEventListener("focus", () => { input.select(); openSuggest(input); });
  input.addEventListener("input", () => { stTypedQuery = true; applySuggest(); });
  /* blur 先于选项 click 触发，延迟收起让点击能落上；
     收起前确认面板没有被另一个输入框重新打开（切栏时旧定时器会迟到） */
  input.addEventListener("blur", () => {
    const from = id;
    setTimeout(() => { if(stSuggestFor === from) closeSuggest(); }, 150);
  });
});
/* mousedown 抢在 blur 之前完成选中；preventDefault 避免焦点闪烁 */
document.addEventListener("mousedown", e => {
  const opt = targetClosest(e, ".st-opt");
  if(!opt) return;
  e.preventDefault();
  const panel = /** @type {HTMLElement | null} */ (opt.closest(".st-suggest"));
  const input = $input("#" + panel.dataset.target);
  if(input){
    input.value = opt.dataset.v;
    input.dispatchEvent(new Event("input"));
  }
  closeSuggest();
});

function detectPreset(base){
  /* 当前 Base URL 对上哪家预设就显示哪家；对不上 = 自定义网关 */
  for(const [key, p] of Object.entries(LLM_PRESETS)){
    if(p.base_url === base) return key;
  }
  return "custom";
}
function setBaseVisible(show){
  $("#st-base-field").style.display = show ? "" : "none";
}

$("#nav-settings").addEventListener("click", e => { e.preventDefault(); openSettings(); });
/* 同 #veil：按下在弹窗内、拖出遮罩松开的 click 不应关闭（详见上方注释） */
let stVeilPressed = false;
$("#settings-veil").addEventListener("mousedown", e => { stVeilPressed = (e.target === e.currentTarget); });
$("#settings-veil").addEventListener("click", e => {
  if(/** @type {HTMLElement} */ (e.target).id === "settings-veil" && stVeilPressed) closeSettings();
  stVeilPressed = false;
});
addEventListener("keydown", e => { if(e.key === "Escape") closeSettings(); });

$("#st-preset").addEventListener("change", e => {
  const v = /** @type {HTMLSelectElement} */ (e.target).value;
  const p = LLM_PRESETS[v];
  if(p){
    /* 选预设 = Base URL 与模型名自动带出，用户只填 Key */
    $input("#st-base-url").value = p.base_url;
    $input("#st-model-plan").value = p.plan;
    $input("#st-model-write").value = p.write;
    setBaseVisible(false);
    updateKeyPlaceholder(); /* 这家之前保存过 Key 就提示「留空保持不变」 */
    fetchModels(); /* 换厂商后按新端点刷新模型列表 */
  }else{
    /* 自定义网关或未选：露出 Base URL 手动填 */
    setBaseVisible(true);
    updateKeyPlaceholder();
  }
});

$("#st-save").addEventListener("click", async () => {
  const btn = $button("#st-save");
  const form = settingsForm();
  if(!form.base_url){ setStNote("Base URL 不能为空", false); return; }
  btn.disabled = true;
  try{
    const saved = await post("/api/settings", form);
    /* 用返回值刷新「端点 → Key」缓存：刚填的 Key 已记在当前端点名下 */
    applySubmitSettings(saved);
    updateKeyPlaceholder();
    setStNote("已保存，之后投印的报告都会用这套模型；Key 已按服务商记住，切换回来留空即可", true);
    toast("模型设置已保存");
    updateConfFootnote();
    resetSubmitModels();
    setTimeout(closeSettings, 700);
  }catch(e){
    setStNote("保存失败：" + esc(e.message), false);
  }finally{
    btn.disabled = false;
  }
});

$("#st-test").addEventListener("click", async () => {
  const btn = $button("#st-test");
  btn.disabled = true; btn.textContent = "测试中…";
  setStNote("正在向 " + esc($input("#st-base-url").value.trim() || "当前网关") + " 发送测试请求…");
  try{
    const r = await post("/api/settings/test", settingsForm());
    setStNote(r.note
      ? "连接成功 · " + esc(r.model) + "：" + esc(r.note)
      : "连接成功 · " + esc(r.model) + " 回复：" + esc(r.reply || "（空）"), true);
  }catch(e){
    setStNote("连接失败：" + esc(e.message), false);
  }finally{
    btn.disabled = false; btn.textContent = "测试连接";
  }
});

$("#st-reset").addEventListener("click", async () => {
  try{
    await del("/api/settings");
    toast("已恢复默认（.env / 内置配置）");
    updateConfFootnote();
    resetSubmitModels();
    loadSubmitSettings();
    openSettings(); /* 重新拉取回填 */
  }catch(e){
    setStNote("恢复失败：" + esc(e.message), false);
  }
});

/* ================= 设置弹窗：页签 ================= */
$$(".st-tab").forEach(tab => {
  tab.addEventListener("click", () => {
    $$(".st-tab").forEach(x => x.classList.toggle("on", x === tab));
    $$(".st-pane").forEach(p => p.classList.toggle("on", p.id === "st-pane-" + tab.dataset.tab));
  });
});

/* ================= 设置 · 通用页签（主题 + 投印默认值） ================= */
/* 投印默认值存 localStorage，打开页面时套用到投印表单；表单里仍可按次覆盖 */
function storedDefaults(){
  try{ return JSON.parse(localStorage.getItem("videread.defaults") || "{}") || {}; }
  catch(e){ return {}; }
}

let framesDefaultApplied = false;

function applyDefaultsToForm(){
  const d = storedDefaults();
  if(d.mode){
    setReadMode(d.mode);
  }
  if(typeof d.lang === "string"){
    const btn = $("#lang-btn"), pick = $("#lang-pick");
    /* 历史默认值里的空串（旧「跟随配置」）统一视作中文 */
    const item = pick ? /** @type {HTMLElement | null} */ (pick.querySelector('.lang-item[data-lang="' + (d.lang || "zh") + '"]')) : null;
    if(btn && item){
      $$(".lang-item", pick).forEach(x => x.classList.toggle("on", x === item));
      btn.dataset.lang = item.dataset.lang;
      btn.dataset.label = item.dataset.label;
      btn.textContent = "语言 · " + item.dataset.label;
    }
  }
  if(typeof d.frames === "boolean"){
    framesDefaultApplied = true;
    const fs = $input("#frames-switch");
    if(fs) fs.checked = d.frames;
  }
  /* 未保存过默认值时保持开启，与旧版行为一致 */
  setTocPreviewEnabled(d.preview !== false);
  setCoversEnabled(d.covers !== false);
}

function syncThemeSeg(){
  const t = (window.videreadTheme ? window.videreadTheme.get() : document.documentElement.dataset.theme) || "light";
  $$("#st-theme-seg .mode").forEach(x => x.classList.toggle("on", x.dataset.theme === t));
}

function syncGeneralPane(){
  syncThemeSeg();
  const d = storedDefaults();
  $$("#st-mode-seg .mode").forEach(x => x.classList.toggle("on", (x.dataset.dmode || "") === (d.mode || "standard")));
  $$("#st-lang-seg .mode").forEach(x => x.classList.toggle("on", (x.dataset.dlang || "") === (d.lang || "zh")));
  const fs = $input("#st-def-frames");
  if(fs) fs.checked = !!d.frames;
  const pv = $input("#st-def-preview");
  if(pv) pv.checked = d.preview !== false;
  const cv = $input("#st-def-covers");
  if(cv) cv.checked = d.covers !== false;
  const note = $("#st-gen-note");
  if(note){ note.textContent = ""; note.className = "st-note"; }
}

/* 主题分段钮：点击立即生效并持久化（与旧页头滑块同语义），不用等保存 */
$$("#st-theme-seg .mode").forEach(b => {
  b.addEventListener("click", () => {
    if(window.videreadTheme) window.videreadTheme.set(b.dataset.theme);
    syncThemeSeg();
  });
});

/* 默认模式 / 默认语言分段钮：组内单选，点选后待保存 */
$$("#st-mode-seg, #st-lang-seg").forEach(seg => {
  $$(".mode", seg).forEach(b => {
    b.addEventListener("click", () => {
      $$(".mode", seg).forEach(x => x.classList.toggle("on", x === b));
    });
  });
});

$("#st-gen-save").addEventListener("click", () => {
  const mb = $("#st-mode-seg .mode.on");
  const lb = $("#st-lang-seg .mode.on");
  const d = {
    mode: mb ? mb.dataset.dmode : "standard",
    lang: lb ? lb.dataset.dlang : "zh",
    label: lb ? (lb.dataset.dlabel || "中文") : "中文",
    frames: !!($input("#st-def-frames") && $input("#st-def-frames").checked),
    preview: !!($input("#st-def-preview") && $input("#st-def-preview").checked),
    covers: !!($input("#st-def-covers") && $input("#st-def-covers").checked),
  };
  try{ localStorage.setItem("videread.defaults", JSON.stringify(d)); }catch(e){}
  applyDefaultsToForm();
  const note = $("#st-gen-note");
  if(note){ note.textContent = "已保存，投印表单、目录预览与封面缩略图已套用"; note.className = "st-note ok"; }
  toast("设置已保存");
});

applyDefaultsToForm(); /* 打开页面即套用保存的默认值 */
loadSubmitSettings();  /* 取脱敏端点 / Key 表，供写作模型二级菜单按厂商拉列表 */

refreshAll();
checkActiveJob();
jfetch("/api/runs?page=1&page_size=1").then(r => {
  if(r.runs && r.runs[0]) openFeature(r.runs[0].run_id);
  else showFeatureEmpty("报告库还是空的：先在「投印新篇」提交一个 B 站链接或本地文件。");
}).catch(() => {
  if(OFFLINE) openFeature(SAMPLE.runs[0].run_id);
  else showFeatureEmpty("暂时读不到报告库，请稍后刷新。");
});
