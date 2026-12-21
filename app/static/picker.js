/* Icon library picker, shared by the badge/model page and the name-tag page.
   iconPicker(box, {file: File => ..., icon: name => ... (optional), names: () => [Material icon names]})
   box stays hidden when this server has no icon library and the page takes no Material icons. */
window.iconPicker = async function (box, opt) {
  const E = (tag, props, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
  if (!document.getElementById("pickcss")) document.head.append(E("style", {id: "pickcss", textContent: `
    @font-face{font-family:"Material Icons";src:url(/fonts/MaterialIcons-Regular.ttf);font-display:block}
    .pk-packs{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0}
    .pk-packs button{padding:7px 11px;font-size:14px}
    .pk-packs button.on{background:var(--acc);border-color:var(--acc);color:#fff}
    .pk-q{font:inherit;width:100%;padding:9px 10px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink)}
    .pk-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(76px,1fr));gap:6px;max-height:330px;overflow:auto;margin-top:8px}
    .pk-grid button{padding:6px 4px;display:flex;flex-direction:column;align-items:center;gap:4px;min-width:0}
    .pk-grid button.on{outline:3px solid var(--acc);outline-offset:-2px}
    .pk-grid img{width:44px;height:44px;object-fit:contain;background:#e9ebf0;border-radius:6px;padding:3px;image-rendering:pixelated}
    .pk-grid i{font:normal 44px/1 "Material Icons";font-feature-settings:"liga";width:44px;height:44px;overflow:hidden;white-space:nowrap}
    .pk-grid span{font-size:11px;line-height:1.2;max-width:100%;overflow:hidden;text-overflow:ellipsis;color:var(--mute);overflow-wrap:anywhere;max-height:2.4em}
    .pk-note{color:var(--mute);font-size:14px;margin-top:6px}`}));
  const get = async p => { const r = await fetch(p).catch(() => null); if (!r) throw new Error("The server didn't answer. Check the connection and try again."); if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "The icon library didn't answer."); return r; };
  const M = "material", STEP = 120;
  let packs = [], trouble = "";
  try { packs = await (await get("/api/library")).json(); } catch (e) { trouble = e.message; }
  if (!packs.length && !opt.icon && !trouble) { box.hidden = true; return; }
  const all = [...packs, ...(opt.icon ? [{id: M, name: "Simple icons"}] : [])];
  const chips = E("div", {className: "pk-packs"}), q = E("input", {className: "pk-q", type: "search", placeholder: "Search all icons (camera, usb, folder…)"});
  q.setAttribute("aria-label", "Search all icons");
  const grid = E("div", {className: "pk-grid"}), note = E("div", {className: "pk-note", textContent: trouble}), more = E("button", {type: "button", textContent: "Show more", hidden: true});
  more.style.marginTop = "8px";
  box.replaceChildren(q, chips, grid, note, more);
  let list = [], shown = 0, asked = 0, taps = 0, timer;
  const material = words => (opt.names?.() || []).filter(n => words.every(w => n.includes(w))).map(n => ({id: n, name: n.replaceAll("_", " "), icon: true}));
  /* Only pictures in view are asked for, and one that scrolls away (or is replaced) before it arrived is dropped:
     a pack can hold 1,700 of them, and the page's own requests would wait behind the queue. */
  const eye = new IntersectionObserver(es => es.forEach(({target: i, isIntersecting}) => {
    if (isIntersecting) { if (!i.src) i.src = i.dataset.src; } else if (i.src && !i.complete) i.removeAttribute("src");
  }), {root: grid, rootMargin: "120px"});
  const seen = (i, src) => { i.dataset.src = src; eye.observe(i); return i; };
  const clear = () => { grid.querySelectorAll("img").forEach(i => { eye.unobserve(i); if (!i.complete) i.removeAttribute("src"); }); grid.replaceChildren(); };
  function tile(it) {
    const b = E("button", {type: "button", title: it.name + (it.pack ? ` (${it.pack})` : "")},
      it.icon ? E("i", {textContent: it.id}) : seen(E("img", {alt: "", fetchPriority: "low"}), "/api/library/picture?id=" + encodeURIComponent(it.id)), E("span", {textContent: it.name}));
    if (it.icon) b.firstChild.setAttribute("aria-hidden", "true");
    b.onclick = async () => {
      const mine = ++taps;
      grid.querySelectorAll(".on").forEach(x => x.classList.remove("on")); b.classList.add("on");
      if (it.icon) return opt.icon(it.id);
      try {
        note.textContent = "";
        const png = await (await get("/api/library/picture?px=1024&id=" + encodeURIComponent(it.id))).blob();
        if (mine !== taps) return;           /* another one was tapped while this loaded */
        await opt.file(new File([png], it.name.replace(/[^\w -]+/g, "") + ".png", {type: "image/png"}));
      } catch (e) { note.textContent = e.message; }
    };
    return b;
  }
  const grow = () => { grid.append(...list.slice(shown, shown + STEP).map(tile)); shown = Math.min(list.length, shown + STEP); more.hidden = shown >= list.length;
    note.textContent = !list.length ? "Nothing found. Try another word." : more.hidden ? "" : `${shown} of ${list.length}`; };
  async function show(load, chip) {
    const n = ++asked;
    chips.querySelectorAll("button").forEach(c => { c.classList.toggle("on", c === chip); c.setAttribute("aria-pressed", String(c === chip)); });
    note.textContent = "Loading…";
    try { const l = await load(); if (n !== asked) return; list = l; shown = 0; clear(); grid.scrollTop = 0; grow(); }
    catch (e) { if (n === asked) { clear(); more.hidden = true; note.textContent = e.message; } }
  }
  const openPack = (p, chip) => { q.value = ""; return show(async () => p.id === M ? material([]) : (await get("/api/library?pack=" + encodeURIComponent(p.id))).json(), chip); };
  for (const p of all) { const c = E("button", {type: "button", textContent: p.name}); c.onclick = () => openPack(p, c); chips.append(c); }
  more.onclick = grow;
  q.oninput = () => { clearTimeout(timer); timer = setTimeout(() => {
    const words = q.value.trim().toLowerCase().split(/[\s_-]+/).filter(Boolean);
    if (!words.length) return openPack(all[0], chips.firstChild);
    show(async () => [...(packs.length ? await (await get("/api/library?q=" + encodeURIComponent(words.join(" ")))).json() : []), ...(opt.icon ? material(words) : [])]);
  }, 250); };
  if (all.length) openPack(all[0], chips.firstChild);
};
