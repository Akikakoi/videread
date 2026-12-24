/* ── 主题三挡 + 皮肤五套 ──
   主题：自动（跟随系统） / 浅色 / 深色。「自动」按 prefers-color-scheme 实时解析，
   系统外观变化时立即跟随；页头滑块（工单页保留）点一下从当前解析结果切到相反的
   显式档位；设置弹窗的分段钮经 window.videreadTheme.get()/set() 复用。
   皮肤：晨刊 / 青花 / 竹苔 / 牛皮纸 / 烟紫，只换 base.css 里的纸墨令牌，不改版式。
   存 localStorage 的 videread.skin；页头按钮（#skin-toggle）展开色卡浮层（#skin-pick），
   点选立即生效并关闭。深色覆盖皮肤（一律显示深夜印刷间），皮肤选择保留，
   深色下点皮肤会顺手切回浅色让所选皮肤可见。
   页头没有 #theme-toggle / #skin-toggle 时所有 DOM 操作安全跳过。 */
(function(){
  const LABEL = {light:"浅色",dark:"深色"};
  const SKINS = [
    {id:"morning", name:"晨刊"},
    {id:"cobalt", name:"青花"},
    {id:"moss", name:"竹苔"},
    {id:"kraft", name:"牛皮纸"},
    {id:"plum", name:"烟紫"},
  ];
  const SKIN_IDS = SKINS.map((s) => s.id);
  const DEFAULT_SKIN = "morning";
  const system = matchMedia("(prefers-color-scheme: dark)");
  function stored(){
    try{
      const t = localStorage.getItem("videread.theme");
      return (t === "light" || t === "dark" || t === "auto") ? t : null;
    }catch(e){ return null; }
  }
  function storedSkin(){
    try{
      const s = localStorage.getItem("videread.skin");
      return SKIN_IDS.indexOf(s) >= 0 ? s : null;
    }catch(e){ return null; }
  }
  /* 无存储视为「自动」并写回，之后系统换外观无需再猜 */
  let pref = stored();
  if(!pref){
    pref = "auto";
    try{ localStorage.setItem("videread.theme", pref); }catch(e){}
  }
  /* 皮肤缺省或非法值回落晨刊并写回 */
  let skin = storedSkin();
  if(!skin){
    skin = DEFAULT_SKIN;
    try{ localStorage.setItem("videread.skin", skin); }catch(e){}
  }
  const btn = document.getElementById("theme-toggle");
  const labelEl = btn ? btn.querySelector(".theme-label") : null;
  const skinBtn = document.getElementById("skin-toggle");
  const skinNameEl = skinBtn ? skinBtn.querySelector(".skin-name") : null;
  const skinPick = document.getElementById("skin-pick");
  const skinHint = document.getElementById("skin-hint");
  const resolved = () => (pref === "auto" ? (system.matches ? "dark" : "light") : pref);
  const skinLabel = (id) => {
    for(let i = 0; i < SKINS.length; i++) if(SKINS[i].id === id) return SKINS[i].name;
    return SKINS[0].name;
  };

  /* 色卡选项由脚本生成，避免三个页面各写一份名单；三色样用的是该皮肤自己的令牌 */
  function buildSkinOptions(){
    if(!skinPick) return;
    SKINS.forEach((s) => {
      const opt = document.createElement("button");
      opt.type = "button";
      opt.className = "skin-opt";
      opt.dataset.skin = s.id;
      opt.setAttribute("role", "option");
      opt.setAttribute("aria-selected", "false");
      opt.innerHTML =
        '<span class="skin-chip" aria-hidden="true">' +
          '<i class="sw-paper"></i><i class="sw-ink"></i><i class="sw-accent"></i>' +
        '</span>' +
        '<span class="skin-opt-name">' + s.name + '</span>' +
        '<span class="skin-opt-mark" aria-hidden="true">✓</span>';
      opt.addEventListener("click", () => { applySkin(s.id); setSkinOpen(false); });
      skinPick.appendChild(opt);
    });
  }

  let skinOpen = false;
  /* 浮层默认右缘贴按钮；窄屏报头折行后按钮变靠左时把浮层夹回视口内（坐标相对 .skin-wrap） */
  function placePanel(){
    if(!skinBtn || !skinPick) return;
    skinPick.style.left = "";
    skinPick.style.right = "";
    const b = skinBtn.getBoundingClientRect ? skinBtn.getBoundingClientRect() : null;
    const p = skinPick.getBoundingClientRect ? skinPick.getBoundingClientRect() : null;
    if(!b || !p || !p.width) return;
    const vw = window.innerWidth || document.documentElement.clientWidth || 0;
    if(!vw) return;
    const gap = 12;
    const wrap = skinBtn.closest ? skinBtn.closest(".skin-wrap") : null;
    const wrapLeft = wrap && wrap.getBoundingClientRect ? wrap.getBoundingClientRect().left : 0;
    let vpLeft = b.right - p.width;
    if(vpLeft < gap) vpLeft = gap;
    if(vpLeft + p.width > vw - gap) vpLeft = Math.max(gap, vw - gap - p.width);
    skinPick.style.left = (vpLeft - wrapLeft) + "px";
    skinPick.style.right = "auto";
  }
  function setSkinOpen(open){
    skinOpen = !!open;
    if(skinPick) skinPick.classList.toggle("open", skinOpen);
    if(skinBtn) skinBtn.setAttribute("aria-expanded", skinOpen ? "true" : "false");
    if(skinOpen) placePanel();
  }
  function render(){
    const r = resolved();
    document.documentElement.dataset.theme = r;
    document.documentElement.dataset.skin = skin;
    if(btn){
      btn.dataset.appearance = r;
      if(labelEl) labelEl.textContent = LABEL[r];
      btn.setAttribute("aria-label", "主题：" + LABEL[r] + (pref === "auto" ? "（跟随系统）" : ""));
    }
    if(skinBtn){
      if(skinNameEl) skinNameEl.textContent = skinLabel(skin);
      skinBtn.setAttribute("aria-label", "皮肤：" + skinLabel(skin));
    }
    /* 深色覆盖皮肤，浮层里给一句提示；浅色时收起 */
    if(skinHint) skinHint.hidden = r !== "dark";
    if(skinPick){
      const opts = skinPick.children || [];
      for(let i = 0; i < opts.length; i++){
        const on = opts[i].dataset.skin === skin;
        opts[i].classList.toggle("on", on);
        opts[i].setAttribute("aria-selected", on ? "true" : "false");
      }
    }
  }
  let switchTimer = null;
  /* 禁过渡窗口要盖住最长的 --t-slow=.8s，否则切换瞬间恰有 reveal 在播会被截断加速 */
  function flashSwitch(){
    document.documentElement.classList.add("theme-switching");
    clearTimeout(switchTimer);
    switchTimer = setTimeout(() => document.documentElement.classList.remove("theme-switching"), 850);
  }
  function apply(t){
    if((t !== "auto" && t !== "light" && t !== "dark") || t === pref) return;
    pref = t;
    try{ localStorage.setItem("videread.theme", pref); }catch(e){}
    flashSwitch();
    render();
  }
  /* 深色下点皮肤：皮肤照存，同时把主题切到显式浅色；浅色下选同一套不做事 */
  function applySkin(next){
    if(SKIN_IDS.indexOf(next) < 0) return;
    const wasDark = resolved() === "dark";
    if(next === skin && !wasDark) return;
    skin = next;
    try{ localStorage.setItem("videread.skin", skin); }catch(e){}
    if(wasDark){
      pref = "light";
      try{ localStorage.setItem("videread.theme", pref); }catch(e){}
      flashSwitch();
    }
    render();
  }

  buildSkinOptions();
  render();
  if(btn) btn.addEventListener("click", () => apply(resolved() === "dark" ? "light" : "dark"));
  if(skinBtn && skinPick){
    skinBtn.addEventListener("click", () => setSkinOpen(!skinOpen));
    /* 点浮层与按钮以外的区域收起；Esc 收起并还焦点 */
    document.addEventListener("click", (e) => {
      if(!skinOpen) return;
      const t = /** @type {Node} */ (e.target);
      if(t && (skinBtn.contains(t) || skinPick.contains(t))) return;
      setSkinOpen(false);
    });
    document.addEventListener("keydown", (e) => {
      if(skinOpen && (e.key === "Escape" || e.key === "Esc")){
        setSkinOpen(false);
        if(skinBtn.focus) skinBtn.focus();
      }
    });
  }
  /* 自动挡下系统外观切换实时跟随；显式挡不监听 */
  const onSystemChange = () => { if(pref === "auto") render(); };
  if(system.addEventListener) system.addEventListener("change", onSystemChange);
  else if(system.addListener) system.addListener(onSystemChange); /* 旧 Safari/Edge 兜底 */
  window.videreadTheme = { get: () => pref, set: apply };
  window.videreadSkin = { get: () => skin, set: applySkin };
})();
