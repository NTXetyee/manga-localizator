// Manga Localizator UI - vanilla JS, no build step.
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const h = (tag, attrs = {}, ...kids) => {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "html") el.innerHTML = v;
    else if (v !== undefined && v !== null && v !== false) el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false) el.append(kid instanceof Node ? kid : document.createTextNode(kid));
  return el;
};

async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers = { "Content-Type": "application/json" };
    delete init.json;
  }
  const r = await fetch(path, init);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  const ct = r.headers.get("content-type") || "";
  return ct.includes("json") ? r.json() : r;
}

function toast(msg, err = false) {
  const t = h("div", { class: "toast" + (err ? " err" : "") }, msg);
  document.body.append(t);
  setTimeout(() => t.remove(), err ? 6000 : 2500);
}
const guard = (fn) => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message, true); } };

const ENGINE_LABEL = { api: "Claude API", claude_code: "Claude Code (auto)", session: "Connected session" };
let SETTINGS = null;
let pollTimer = null;

async function loadSettings() {
  SETTINGS = await api("/api/settings");
  $("#engine-badge").textContent = "Engine: " + ENGINE_LABEL[SETTINGS.engine];
}

// ------------------------------------------------------------------ router

window.addEventListener("hashchange", route);
async function route() {
  clearInterval(pollTimer);
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  const view = $("#view");
  view.innerHTML = "";
  try {
    if (parts[0] === "p" && parts[2] === "c") await chapterView(view, parts[1], parts[3]);
    else if (parts[0] === "p") await projectView(view, parts[1]);
    else await homeView(view);
  } catch (e) {
    view.append(h("div", { class: "page-wrap" }, h("p", { class: "muted" }, e.message)));
  }
}

function crumbs(...items) {
  const c = $("#crumbs");
  c.innerHTML = "";
  items.forEach(([label, href], i) => {
    c.append(" / ", href ? h("a", { href }, label) : label);
  });
}

// ------------------------------------------------------------------ home

async function homeView(view) {
  crumbs();
  const projects = await api("/api/projects");
  const wrap = h("div", { class: "page-wrap" });
  const form = h("form", { class: "panel row", onsubmit: guard(async (e) => {
    e.preventDefault();
    const p = await api("/api/projects", { method: "POST", json: { name: e.target.name.value, description: e.target.desc.value } });
    location.hash = `#/p/${p.id}`;
  }) },
    h("input", { name: "name", placeholder: "Series name (e.g. the title in English or romaji)", required: true }),
    h("input", { name: "desc", placeholder: "Optional: one line about it (genre, tone, audience)" }),
    h("button", { style: "flex:none" }, "New series"));
  wrap.append(h("h1", {}, "Series"), form);
  const cards = h("div", { class: "cards" });
  for (const p of projects) {
    const done = p.chapters.filter((c) => c.status === "done").length;
    cards.append(h("a", { class: "card", href: `#/p/${p.id}` },
      h("h3", {}, p.name),
      h("div", { class: "muted" }, `${p.chapters.length} chapter(s) · ${done} done · ${p.characters.length} characters · ${p.glossary.length} glossary terms`)));
  }
  if (!projects.length) cards.append(h("p", { class: "muted" }, "No series yet. Create one, then upload a chapter (images, .zip or .cbz)."));
  wrap.append(cards);
  view.append(wrap);
}

// ------------------------------------------------------------------ project

async function projectView(view, pid) {
  let p = await api(`/api/projects/${pid}`);
  crumbs([p.name]);
  const wrap = h("div", { class: "page-wrap" });
  view.append(wrap);
  let tab = sessionStorage.getItem("ptab") || "chapters";

  const render = () => {
    wrap.innerHTML = "";
    wrap.append(h("div", { class: "row", style: "align-items:center;margin-bottom:12px" },
      h("h1", { style: "margin:0" }, p.name),
      h("div", { class: "spacer" }),
      h("button", { class: "danger small", style: "flex:none", onclick: guard(async () => {
        if (!confirm(`Delete "${p.name}" and all its chapters?`)) return;
        await api(`/api/projects/${pid}`, { method: "DELETE" });
        location.hash = "#/";
      }) }, "Delete series")));
    const tabs = h("div", { class: "tabs" });
    for (const [k, label] of [["chapters", "Chapters"], ["background", "Background"], ["characters", "Characters"], ["glossary", "Glossary"], ["style", "Style notes"]]) {
      tabs.append(h("button", { class: tab === k ? "on" : "", onclick: () => { tab = k; sessionStorage.setItem("ptab", k); render(); } }, label));
    }
    wrap.append(tabs);
    ({ chapters: chaptersTab, background: backgroundTab, characters: charactersTab, glossary: glossaryTab, style: styleTab })[tab]();
  };

  const save = guard(async (patch) => {
    p = await api(`/api/projects/${pid}`, { method: "PATCH", json: patch });
    toast("Saved");
    render();
  });

  function chaptersTab() {
    const list = h("table", {}, h("tr", {}, h("th", {}, "#"), h("th", {}, "Chapter"), h("th", {}, "Pages"), h("th", {}, "Status"), h("th", {})));
    for (const c of p.chapters) {
      list.append(h("tr", {},
        h("td", {}, c.number ?? ""),
        h("td", {}, h("a", { href: `#/p/${pid}/c/${c.id}` }, c.title), c.has_summary ? h("span", { class: "muted", title: "Has a summary for later chapters" }, " ✓ summary") : null),
        h("td", {}, String(c.pages)),
        h("td", {}, h("span", { class: "status " + c.status }, c.running ? c.status + " …" : c.status), c.error ? h("div", { class: "muted", style: "font-size:12px" }, c.error) : null),
        h("td", { style: "text-align:right" }, h("a", { href: `/api/projects/${pid}/chapters/${c.id}/export.cbz` }, "CBZ"))));
    }
    if (!p.chapters.length) list.append(h("tr", {}, h("td", { colspan: 5, class: "muted" }, "No chapters yet.")));
    const busy = p.series_running || p.chapters.some((c) => c.running || c.status === "waiting_for_session");
    wrap.append(h("div", { class: "panel" },
      h("div", { class: "row", style: "align-items:center;margin-bottom:10px" },
        h("p", { class: "muted", style: "margin:0;flex:3" }, "Chapters run in chapter-number order. Each chapter's summary (written when it's translated) goes into the next chapter's context, together with the characters, glossary and background."),
        busy
          ? h("button", { class: "danger", style: "flex:none", onclick: guard(async () => { await api(`/api/projects/${pid}/cancel`, { method: "POST" }); p = await api(`/api/projects/${pid}`); render(); }) }, "Stop series run")
          : h("button", { style: "flex:none", disabled: !p.chapters.some((c) => c.status !== "done"), onclick: guard(async () => {
              const r = await api(`/api/projects/${pid}/run`, { method: "POST" });
              toast(r.engine === "session" ? "All pending chapters queued for your connected session" : "Localizing pending chapters in order");
              p = await api(`/api/projects/${pid}`); render();
            }) }, "▶ Localize series")),
      list));

    // upload
    const files = [];
    const fileInfo = h("div", { class: "muted" }, "Drop page images, a .zip or a .cbz here, or click to choose");
    const input = h("input", { type: "file", multiple: true, accept: "image/*,.zip,.cbz", style: "display:none", onchange: (e) => add(e.target.files) });
    const add = (list) => { files.push(...list); fileInfo.textContent = `${files.length} file(s): ` + files.map((f) => f.name).slice(0, 6).join(", ") + (files.length > 6 ? " …" : ""); };
    const dz = h("div", { class: "dropzone", onclick: () => input.click(),
      ondragover: (e) => { e.preventDefault(); dz.classList.add("over"); },
      ondragleave: () => dz.classList.remove("over"),
      ondrop: (e) => { e.preventDefault(); dz.classList.remove("over"); add(e.dataTransfer.files); } }, fileInfo, input);
    const form = h("form", { onsubmit: guard(async (e) => {
      e.preventDefault();
      if (!files.length) return toast("Choose some pages first", true);
      const fd = new FormData();
      files.forEach((f) => fd.append("files", f));
      fd.append("title", e.target.title.value);
      fd.append("number", e.target.number.value);
      e.submitter.disabled = true;
      e.submitter.textContent = "Uploading…";
      const ch = await api(`/api/projects/${pid}/chapters`, { method: "POST", body: fd });
      location.hash = `#/p/${pid}/c/${ch.id}`;
    }) },
      h("h2", {}, "Add a chapter"),
      h("div", { class: "row" },
        h("label", { style: "flex:none;width:110px" }, "Number", h("input", { name: "number", type: "number", step: "0.1" })),
        h("label", {}, "Title", h("input", { name: "title", placeholder: "Chapter 1: ..." }))),
      dz,
      h("div", { class: "actions" }, h("div", { class: "spacer" }), h("button", {}, "Upload")));
    wrap.append(h("div", { class: "panel" }, form));
  }

  function backgroundTab() {
    const ta = h("textarea", { style: "min-height:260px" }, p.background || "");
    const desc = h("input", { value: p.description || "", placeholder: "Original title (Japanese), author, or anything that helps identify the series" });
    const btn = h("button", { class: "ghost", onclick: guard(async () => {
      btn.disabled = true; btn.textContent = "Researching… (this can take a minute)";
      try {
        p = await api(`/api/projects/${pid}/research`, { method: "POST" });
        toast("Background updated");
        render();
      } finally { btn.disabled = false; btn.textContent = "Research series on the web"; }
    }) }, "Research series on the web");
    wrap.append(h("div", { class: "panel" },
      h("p", { class: "muted" }, "Background on the series (author, genre, tags, status, premise, main cast, official English names). Claude reads this before every chapter. Research fills it from a web search; edit freely."),
      h("label", {}, "Identifying info", desc),
      h("label", {}, "Background", ta),
      p.background_sources?.length ? h("details", {}, h("summary", { class: "muted" }, `${p.background_sources.length} source(s)`), ...p.background_sources.map((u) => h("div", {}, h("a", { href: u, target: "_blank", rel: "noopener" }, u)))) : null,
      h("div", { class: "actions" }, btn, h("div", { class: "spacer" }),
        h("button", { onclick: () => save({ background: ta.value, description: desc.value }) }, "Save"))));
  }

  function editableTable(key, cols, blank) {
    const rows = structuredClone(p[key]);
    const table = h("table", {}, h("tr", {}, ...cols.map(([, label]) => h("th", {}, label)), h("th", {})));
    rows.forEach((r, i) => {
      table.append(h("tr", {},
        ...cols.map(([f, , big]) => h("td", {}, big
          ? h("textarea", { oninput: (e) => (r[f] = e.target.value) }, r[f] || "")
          : h("input", { value: r[f] || "", oninput: (e) => (r[f] = e.target.value) }))),
        h("td", {}, h("button", { class: "ghost small", onclick: () => { rows.splice(i, 1); p[key] = rows; render(); } }, "×"))));
    });
    wrap.append(h("div", { class: "panel" }, table,
      h("div", { class: "actions" },
        h("button", { class: "ghost", onclick: () => { p[key] = [...rows, { ...blank }]; render(); } }, "+ Add"),
        h("div", { class: "spacer" }),
        h("button", { onclick: () => save({ [key]: rows }) }, "Save"))));
  }

  function charactersTab() {
    wrap.append(h("p", { class: "muted" }, "Claude adds characters as it meets them. The voice notes keep each character sounding the same from chapter to chapter."));
    editableTable("characters", [["name_jp", "Japanese"], ["name_en", "English"], ["description", "Who", true], ["voice", "How they talk", true]], { name_jp: "", name_en: "", description: "", voice: "" });
  }
  function glossaryTab() {
    wrap.append(h("p", { class: "muted" }, "Names, places, techniques, catchphrases: always translated the same way."));
    editableTable("glossary", [["jp", "Japanese"], ["en", "English"], ["note", "Note"]], { jp: "", en: "", note: "" });
  }
  function styleTab() {
    const ta = h("textarea", { style: "min-height:200px", placeholder: "e.g. Keep 'onii-chan' as 'big bro'. Narration in past tense. Kansai dialect -> Southern US flavor, lightly." }, p.style_notes || "");
    wrap.append(h("div", { class: "panel" },
      h("p", { class: "muted" }, "Your rules for this series. They override the default style guide."),
      ta, h("div", { class: "actions" }, h("div", { class: "spacer" }), h("button", { onclick: () => save({ style_notes: ta.value }) }, "Save"))));
  }

  render();

  // While chapters are being processed, refresh the chapter list.
  pollTimer = setInterval(guard(async () => {
    if (tab !== "chapters") return;
    const busy = p.series_running || p.chapters.some((c) => c.running || ["waiting_for_session", "reading", "translating", "rendering"].includes(c.status));
    if (!busy) return;
    const fresh = await api(`/api/projects/${pid}`);
    const sig = (x) => JSON.stringify([x.series_running, x.chapters.map((c) => [c.status, c.running, c.has_summary])]);
    if (sig(fresh) !== sig(p)) { p = fresh; render(); }
  }), 4000);
}

// ------------------------------------------------------------------ chapter editor

async function chapterView(view, pid, cid) {
  const project = await api(`/api/projects/${pid}`);
  let ch = await api(`/api/projects/${pid}/chapters/${cid}`);
  crumbs([project.name, `#/p/${pid}`], [ch.title]);

  let pageIdx = Number(sessionStorage.getItem(`page:${pid}/${cid}`) || 0);
  if (pageIdx >= ch.pages.length) pageIdx = 0;
  let mode = "source"; // source | clean | out
  let selected = null;
  let sideTab = "text";
  let drawing = false;
  let bust = Date.now();

  const editor = h("div", { class: "editor" });
  view.append(editor);
  view.style.overflow = "hidden";
  window.addEventListener("hashchange", () => (view.style.overflow = ""), { once: true });

  const strip = h("div", { class: "strip" });
  const stage = h("div", { class: "stage" });
  const side = h("div", { class: "side" });
  editor.append(strip, stage, side);

  const imgUrl = (i, kind) => `/api/projects/${pid}/chapters/${cid}/pages/${i}/${kind}.png?v=${bust}`;
  const page = () => ch.pages[pageIdx];

  async function reload() {
    ch = await api(`/api/projects/${pid}/chapters/${cid}`);
    bust = Date.now();
    draw();
  }

  // --- toolbar
  const run = (stages) => guard(async () => {
    const r = await api(`/api/projects/${pid}/chapters/${cid}/run`, { method: "POST", json: { stages } });
    toast(r.engine === "session" ? "Queued for your connected Claude session" : `Started (${ENGINE_LABEL[r.engine]})`);
    sideTab = "log";
    await reload();
  });

  function toolbar() {
    const running = ch.running;
    const seg = h("div", { class: "seg" },
      ...[["source", "Original"], ["clean", "Cleaned"], ["out", "Lettered"]].map(([k, l]) =>
        h("button", { class: mode === k ? "on" : "", onclick: () => { mode = k; draw(); } }, l)));
    return h("div", { class: "toolbar" },
      h("button", { onclick: run(["read", "translate", "render"]), disabled: running }, "▶ Localize chapter"),
      h("button", { class: "ghost", onclick: run(["read"]), disabled: running, title: "Detect + transcribe Japanese on every page" }, "1 Read"),
      h("button", { class: "ghost", onclick: run(["translate"]), disabled: running, title: "Translate the whole chapter in one pass" }, "2 Translate"),
      h("button", { class: "ghost", disabled: running, onclick: guard(async () => {
        const r = await api(`/api/projects/${pid}/chapters/${cid}/render`, { method: "POST", json: {} });
        const n = Object.values(r.overflow).flat().length;
        toast(`Rendered${n ? `, ${n} block(s) overflow` : ""}`);
        mode = "out"; await reload();
      }) }, "3 Render"),
      (running || ch.status === "waiting_for_session") ? h("button", { class: "danger", onclick: guard(async () => { await api(`/api/projects/${pid}/chapters/${cid}/cancel`, { method: "POST" }); await reload(); }) }, "Cancel") : null,
      h("span", { class: "status " + ch.status }, running ? ch.status + " …" : ch.status),
      h("div", { class: "spacer" }),
      seg,
      h("a", { class: "ghost", href: `/api/projects/${pid}/chapters/${cid}/export.cbz` }, h("button", { class: "ghost" }, "Export CBZ")));
  }

  // --- page strip
  function drawStrip() {
    strip.innerHTML = "";
    ch.pages.forEach((pg, i) => {
      const dot = pg.overflow?.length ? "overflow" : pg.rendered ? "rendered" : pg.read ? "read" : "";
      strip.append(h("div", { class: "thumb" + (i === pageIdx ? " on" : ""), onclick: () => { pageIdx = i; selected = null; sessionStorage.setItem(`page:${pid}/${cid}`, i); draw(); } },
        h("img", { src: imgUrl(i, pg.rendered ? "out" : "source"), loading: "lazy" }),
        h("span", {}, String(i + 1)), h("i", { class: dot })));
    });
  }

  // --- page canvas
  function drawCanvas() {
    const pg = page();
    const kind = mode === "source" || (mode === "out" && pg.rendered) || (mode === "clean" && pg.rendered) ? mode : "source";
    const img = h("img", { src: imgUrl(pageIdx, kind), draggable: "false" });
    const box = h("div", { class: "pagebox" + (drawing ? " drawing" : "") }, img);
    const canvas = h("div", { class: "canvas" }, box);
    if (kind === "source") {
      const sx = 100 / pg.width, sy = 100 / pg.height;
      for (const b of pg.blocks) {
        const [x0, y0, x1, y1] = b.box;
        box.append(h("div", {
          class: `ov ${b.kind}${b.skip ? " skip" : ""}${selected === b.id ? " sel" : ""}${pg.overflow?.includes(b.id) ? " over" : ""}`,
          style: `left:${x0 * sx}%;top:${y0 * sy}%;width:${(x1 - x0) * sx}%;height:${(y1 - y0) * sy}%`,
          title: b.en || b.jp,
          onclick: (e) => { e.stopPropagation(); selected = b.id; sideTab = "text"; draw(); $(`#blk-${b.id}`)?.scrollIntoView({ block: "nearest" }); },
        }, h("b", {}, String(b.order + 1))));
      }
      if (drawing) enableDraw(box, img, pg);
    }
    return canvas;
  }

  function enableDraw(box, img, pg) {
    let start = null, rubber = null;
    const pt = (e) => { const r = img.getBoundingClientRect(); return [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height]; };
    box.addEventListener("mousedown", (e) => { start = pt(e); rubber = h("div", { class: "rubber" }); box.append(rubber); });
    box.addEventListener("mousemove", (e) => {
      if (!start) return;
      const [x, y] = pt(e);
      Object.assign(rubber.style, { left: Math.min(x, start[0]) * 100 + "%", top: Math.min(y, start[1]) * 100 + "%", width: Math.abs(x - start[0]) * 100 + "%", height: Math.abs(y - start[1]) * 100 + "%" });
    });
    box.addEventListener("mouseup", guard(async (e) => {
      if (!start) return;
      const [x, y] = pt(e);
      const bx = [Math.min(x, start[0]) * pg.width, Math.min(y, start[1]) * pg.height, Math.max(x, start[0]) * pg.width, Math.max(y, start[1]) * pg.height].map(Math.round);
      start = null;
      drawing = false;
      if (bx[2] - bx[0] < 6 || bx[3] - bx[1] < 6) return draw();
      const b = await api(`/api/projects/${pid}/chapters/${cid}/blocks`, { method: "POST", json: { page_index: pageIdx, box: bx } });
      selected = b.id;
      await reload();
    }));
  }

  // --- side panel
  const patch = (id, body) => api(`/api/projects/${pid}/chapters/${cid}/blocks/${id}`, { method: "PATCH", json: body });

  function blockCard(b) {
    const pg = page();
    const sel = (field, opts) => h("select", { onchange: guard(async (e) => { await patch(b.id, { [field]: e.target.value }); b[field] = e.target.value; draw(); }) },
      ...opts.map((o) => h("option", { selected: b[field] === o }, o)));
    return h("div", { class: "blk" + (selected === b.id ? " sel" : ""), id: `blk-${b.id}`, onclick: () => { if (selected !== b.id) { selected = b.id; drawCanvasOnly(); markSel(); } } },
      h("header", {}, h("b", {}, `#${b.order + 1}`), b.speaker ? `· ${b.speaker}` : "", h("div", { class: "spacer" }),
        h("label", { style: "margin:0;display:flex;gap:4px;align-items:center" }, h("input", { type: "checkbox", style: "width:auto", checked: b.skip, onchange: guard(async (e) => { await patch(b.id, { skip: e.target.checked }); b.skip = e.target.checked; draw(); }) }), "skip"),
        h("button", { class: "ghost small", title: "Delete block", onclick: guard(async () => { await api(`/api/projects/${pid}/chapters/${cid}/blocks/${b.id}`, { method: "DELETE" }); await reload(); }) }, "×")),
      h("div", { class: "jp", contenteditable: "plaintext-only", onblur: guard(async (e) => { const v = e.target.textContent; if (v !== b.jp) { await patch(b.id, { jp: v }); b.jp = v; } }) }, b.jp || "—"),
      h("textarea", { class: "en", placeholder: "English", onchange: guard(async (e) => { await patch(b.id, { en: e.target.value }); b.en = e.target.value; toast("Saved — re-render the page to see it"); }) }, b.en || ""),
      h("div", { class: "meta" },
        sel("kind", ["speech", "thought", "narration", "sfx", "sign", "other"]),
        sel("emphasis", ["normal", "shout", "whisper"]),
        h("input", { type: "number", placeholder: "size", title: "Font size override", value: b.font_size ?? "", onchange: guard(async (e) => { const v = e.target.value ? Number(e.target.value) : null; await patch(b.id, { font_size: v }); }) })),
      pg.overflow?.includes(b.id) ? h("div", { class: "warn" }, "Doesn't fit the bubble: shorten it or set a size") : null,
      b.note ? h("div", { class: "note" }, "TL note: " + b.note) : null);
  }

  function markSel() {
    side.querySelectorAll(".blk").forEach((el) => el.classList.toggle("sel", el.id === `blk-${selected}`));
  }

  let logTimer = null;
  function drawSide() {
    clearInterval(logTimer);
    side.innerHTML = "";
    const tabs = h("div", { class: "tabs" },
      ...[["text", `Text (${page().blocks.length})`], ["log", "Log"], ["notes", "Chapter"]].map(([k, l]) =>
        h("button", { class: sideTab === k ? "on" : "", onclick: () => { sideTab = k; drawSide(); } }, l)));
    const body = h("div", { class: "side-body" });
    side.append(tabs, body);

    if (sideTab === "text") {
      body.append(h("div", { class: "row", style: "margin-bottom:8px" },
        h("button", { class: "ghost small", onclick: () => { drawing = !drawing; mode = "source"; draw(); } }, drawing ? "Drag on the page…" : "+ Add box"),
        h("button", { class: "small", onclick: guard(async () => {
          const r = await api(`/api/projects/${pid}/chapters/${cid}/render`, { method: "POST", json: { pages: [pageIdx] } });
          mode = "out"; await reload();
          const n = (r.overflow[pageIdx] || []).length;
          toast(n ? `${n} block(s) still overflow` : "Page rendered");
        }) }, "Render this page")));
      if (!page().blocks.length) body.append(h("p", { class: "muted" }, "No text yet. Run Read (or Localize) for the chapter."));
      for (const b of [...page().blocks].sort((a, c) => a.order - c.order)) body.append(blockCard(b));
    } else if (sideTab === "log") {
      const pre = h("div", { class: "log" });
      body.append(pre);
      const tick = async () => {
        const { lines } = await api(`/api/projects/${pid}/chapters/${cid}/log`);
        pre.innerHTML = "";
        for (const l of lines) pre.append(h("div", { class: /ERROR|warning/.test(l) ? "err" : "" }, l));
        body.scrollTop = body.scrollHeight;
      };
      tick();
      logTimer = setInterval(tick, 2000);
    } else {
      const ta = h("textarea", { style: "min-height:160px" }, ch.summary || "");
      body.append(
        h("label", {}, "Chapter summary (fed to later chapters for continuity)", ta),
        h("button", { class: "small", onclick: guard(async () => { await api(`/api/projects/${pid}/chapters/${cid}`, { method: "PATCH", json: { summary: ta.value } }); toast("Saved"); }) }, "Save"),
        ch.error ? h("p", { class: "warn" }, ch.error) : null,
        h("h3", {}, "Danger"),
        h("button", { class: "danger small", onclick: guard(async () => {
          if (!confirm("Delete this chapter?")) return;
          await api(`/api/projects/${pid}/chapters/${cid}`, { method: "DELETE" });
          location.hash = `#/p/${pid}`;
        }) }, "Delete chapter"));
    }
  }

  let canvasEl = null;
  function drawCanvasOnly() {
    const c = drawCanvas();
    canvasEl.replaceWith(c);
    canvasEl = c;
  }
  function draw() {
    stage.innerHTML = "";
    canvasEl = drawCanvas();
    stage.append(toolbar(), canvasEl);
    drawStrip();
    drawSide();
  }
  draw();

  // Poll while a job runs or a session is working on it.
  let wasBusy = ch.running || ch.status === "waiting_for_session";
  pollTimer = setInterval(guard(async () => {
    const fresh = await api(`/api/projects/${pid}/chapters/${cid}`);
    const busy = fresh.running || ["waiting_for_session", "reading", "translating", "rendering"].includes(fresh.status);
    const changed = JSON.stringify(fresh.pages.map((p) => [p.read, p.rendered, p.blocks.length])) !== JSON.stringify(ch.pages.map((p) => [p.read, p.rendered, p.blocks.length]));
    if (fresh.status !== ch.status || fresh.running !== ch.running || changed) {
      const keepTab = sideTab;
      ch = fresh; bust = Date.now();
      if (!busy && wasBusy && ch.pages.some((p) => p.rendered)) mode = "out";
      sideTab = keepTab;
      draw();
    }
    wasBusy = busy;
  }), 3000);
}

// ------------------------------------------------------------------ settings + connect

function fillSettingsForm() {
  const f = $("#settings-form");
  for (const el of f.elements) {
    if (!el.name || !(el.name in SETTINGS)) continue;
    if (el.type === "radio") el.checked = SETTINGS[el.name] === el.value;
    else if (el.name === "honorifics") el.value = SETTINGS.honorifics.join(", ");
    else if (el.type === "checkbox") el.checked = !!SETTINGS[el.name];
    else el.value = SETTINGS[el.name] ?? "";
  }
  syncEngineFieldsets();
}
function syncEngineFieldsets() {
  const engine = $("#settings-form").querySelector("input[name=engine]:checked")?.value;
  document.querySelectorAll("fieldset[data-engine]").forEach((fs) => (fs.style.display = fs.dataset.engine === engine ? "" : "none"));
}
function readSettingsForm() {
  const f = $("#settings-form");
  const out = {};
  for (const el of f.elements) {
    if (!el.name) continue;
    if (el.type === "radio") { if (el.checked) out[el.name] = el.value; continue; }
    if (el.name === "honorifics") out.honorifics = el.value.split(",").map((s) => s.trim().replace(/^-/, "")).filter(Boolean);
    else if (el.type === "number") out[el.name] = Number(el.value);
    else if (el.type === "checkbox") out[el.name] = el.checked;
    else out[el.name] = el.value;
  }
  return out;
}

$("#btn-settings").onclick = () => { fillSettingsForm(); $("#check-result").textContent = ""; $("#dlg-settings").showModal(); };
$("#settings-form").addEventListener("change", (e) => { if (e.target.name === "engine") syncEngineFieldsets(); });
$("#btn-save-settings").onclick = guard(async () => {
  SETTINGS = await api("/api/settings", { method: "PUT", json: readSettingsForm() });
  await loadSettings();
  toast("Settings saved");
});
$("#btn-check").onclick = guard(async () => {
  SETTINGS = await api("/api/settings", { method: "PUT", json: readSettingsForm() });
  await loadSettings();
  $("#check-result").textContent = "Checking…";
  $("#check-result").textContent = (await api("/api/settings/check", { method: "POST" })).message;
});
$("#btn-connect").onclick = guard(async () => {
  const c = await api("/api/connect");
  $("#cmd-claude").textContent = c.claude_code;
  $("#cmd-prompt").textContent = c.prompt;
  $("#cmd-stdio").textContent = c.stdio;
  $("#cmd-url").textContent = c.mcp_url;
  $("#dlg-connect").showModal();
});

loadSettings().then(route).catch((e) => toast(e.message, true));
