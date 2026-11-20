// The Ex-Files triage UI. File names and text come from the collection, so they are only
// ever inserted with textContent, never innerHTML.
(() => {
  const app = document.getElementById("app");
  const CID = app.dataset.cid, ROUND = +app.dataset.round;
  const CHOICES = JSON.parse(app.dataset.choices);
  const FLAGS = JSON.parse(app.dataset.flags);
  // arrow keys decide; Y/N/M still work too
  const KEYS = { arrowright: "keep", arrowleft: "discard", arrowdown: "maybe", y: "keep", n: "discard", m: "maybe" };
  const SHORT = { zero_byte: "Empty", duplicate: "Duplicate", junk: "System file", known_software: "Known software" };
  const ICONS = { image: "IMG", pdf: "PDF", audio: "AUD", video: "VID", text: "TXT", office: "DOC", other: "BIN" };

  const REDUCED_MOTION = matchMedia("(prefers-reduced-motion: reduce)").matches;
  // Discard animation timeline (ms). Each card remembers when its animation started, so
  // re-rendering mid-animation (e.g. you keep pressing keys) continues it instead of restarting.
  const T = { barStagger: 16, barMax: 160, bar: 180, stampAfterBars: 60, imageStamp: 40, leaveAt: 330, leave: 130 };
  const animStart = new Map();  // file id -> performance.now() when its decision animation began
  const elapsed = (id) => animStart.has(id) ? performance.now() - animStart.get(id) : Infinity;
  const animating = (id) => !REDUCED_MOTION && elapsed(id) < 900;
  const DOC_KINDS = new Set(["pdf", "office", "text"]);
  const lineCache = new Map();  // file id -> detected text lines

  // Find the lines of text in a document thumbnail: rows with dark pixels, grouped into lines.
  function findTextLines(img) {
    const w = img.naturalWidth, hgt = img.naturalHeight;
    if (!w || !hgt) return [];
    const c = document.createElement("canvas");
    c.width = w; c.height = hgt;
    const ctx = c.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(img, 0, 0);
    const px = ctx.getImageData(0, 0, w, hgt).data;
    const lum = new Float32Array(w * hgt);
    let total = 0;
    for (let i = 0; i < w * hgt; i++) {
      lum[i] = 0.299 * px[i * 4] + 0.587 * px[i * 4 + 1] + 0.114 * px[i * 4 + 2];
      total += lum[i];
    }
    const cutoff = Math.min(150, total / (w * hgt) - 55);  // darker than the page
    const rows = [];
    for (let y = 0; y < hgt; y++) {
      let n = 0, x0 = w, x1 = -1;
      for (let x = 0; x < w; x++) if (lum[y * w + x] < cutoff) { n++; if (x < x0) x0 = x; x1 = x; }
      rows.push(n > Math.max(1, w * 0.004) ? [x0, x1] : null);
    }
    if (rows.filter(Boolean).length > hgt * 0.7) return [];  // mostly dark: a picture, not a page
    const lines = [];
    let cur = null, gap = 0;
    for (let y = 0; y < hgt; y++) {
      const r = rows[y];
      if (r) {
        if (cur) { cur.y1 = y; cur.x0 = Math.min(cur.x0, r[0]); cur.x1 = Math.max(cur.x1, r[1]); }
        else cur = { y0: y, y1: y, x0: r[0], x1: r[1] };
        gap = 0;
      } else if (cur && ++gap > 1) { lines.push(cur); cur = null; }
    }
    if (cur) lines.push(cur);
    return lines
      .filter((l) => l.y1 - l.y0 >= 1 && l.y1 - l.y0 < hgt * 0.12 && l.x1 - l.x0 > w * 0.03)
      .map((l) => ({ top: (l.y0 - 1.5) / hgt * 100, height: (l.y1 - l.y0 + 4) / hgt * 100,
                     left: (l.x0 - 2) / w * 100, width: (l.x1 - l.x0 + 5) / w * 100 }));
  }

  function redactInto(wrap, img, id) {
    const draw = (lines) => {
      wrap.querySelectorAll(".bar-r, .stamp").forEach((b) => b.remove());
      const anim = animating(id), e = anim ? elapsed(id) : 0;
      lines.forEach((l, i) => wrap.append(h("span", {
        class: "bar-r", style: `top:${l.top}%;height:${l.height}%;left:${l.left}%;width:${l.width}%;` +
          (anim ? `animation-delay:${Math.min(i * T.barStagger, T.barMax) - e}ms` : "") })));
      const stampDelay = (lines.length ? Math.min(lines.length * T.barStagger, T.barMax) + T.stampAfterBars : T.imageStamp) - e;
      wrap.append(h("span", { class: "stamp", text: "Discarded", style: anim ? `animation-delay:${stampDelay}ms` : null }));
    };
    if (lineCache.has(id)) return draw(lineCache.get(id));
    const run = () => { let lines = []; try { lines = findTextLines(img); } catch {} lineCache.set(id, lines); draw(lines); };
    img.complete && img.naturalWidth ? run() : img.addEventListener("load", run, { once: true });
  }
  const state = { files: [], total: 0, focus: -1, selected: new Set(), lastClick: -1, leaving: new Set(),
                  filters: { status: "undecided", folder: "", kind: "", flag: "", q: "" } };
  const $ = (s) => document.querySelector(s);
  const grid = $("#grid"), preview = $("#preview");

  function h(tag, attrs = {}, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v);
    }
    for (const kid of kids.flat(Infinity)) if (kid != null) el.append(kid instanceof Node ? kid : document.createTextNode(kid));
    return el;
  }

  function query(extra = {}) {
    const p = new URLSearchParams({ ...state.filters, ...extra });
    return `/api/c/${CID}/round/${ROUND}/files?${p}`;
  }

  async function api(url, opts) {
    const r = await fetch(url, opts);
    if (r.status === 401) { location.href = "/login"; throw new Error("logged out"); }
    if (!r.ok) { const j = await r.json().catch(() => ({})); toast(j.detail || `Error ${r.status}`, true); throw new Error(r.status); }
    return r.json();
  }

  async function load(append = false) {
    const j = await api(query({ offset: append ? state.files.length : 0 }));
    state.files = append ? state.files.concat(j.files) : j.files;
    state.total = j.total;
    if (!append) { state.selected.clear(); state.focus = state.files.length ? 0 : -1; }
    renderFacets(j.facets);
    renderGrid();
    if (!append) showPreview();
  }

  // ---------- facets ----------
  function facetGroup(title, key, items, labelFn = (x) => x.name, countFn = (x) => x.total) {
    const box = h("div", { class: "facet" }, h("h3", { text: title }));
    const all = h("button", { class: state.filters[key] === "" ? "on" : "", onclick: () => setFilter(key, "") }, "All");
    box.append(all);
    for (const it of items) {
      const val = it.name;
      box.append(h("button", { class: state.filters[key] === val ? "on" : "", title: labelFn(it),
                               onclick: () => setFilter(key, val) },
        h("span", { class: "fname", text: labelFn(it) }),
        h("span", { class: "fcount", text: it.undecided !== undefined ? `${it.undecided}/${countFn(it)}` : countFn(it) })));
    }
    return box;
  }

  function renderFacets(f) {
    const el = $("#facets");
    el.replaceChildren();
    if (f.flags) el.append(facetGroup("Flag", "flag", f.flags.filter((x) => x.total), (x) => x.label));
    el.append(facetGroup("Folder / disc", "folder", f.folders));
    el.append(facetGroup("Type", "kind", f.kinds));
  }

  function setFilter(key, val) { state.filters[key] = val; load(); }

  // ---------- grid ----------
  function card(f, i) {
    let thumb = f.thumb
      ? h("img", { src: `/file/${f.id}/thumb`, loading: "lazy", alt: "" })
      : h("div", { class: `ficon k-${f.kind}`, text: ICONS[f.kind] || "BIN" });
    let stampIt = f.decision === "discard";
    if (f.decision === "discard" && f.thumb && DOC_KINDS.has(f.kind)) {
      const img = thumb;
      thumb = h("span", { class: "redact-wrap" }, img);
      redactInto(thumb, img, f.id);  // documents: bars over each line of text, then the stamp
      stampIt = false;
    }
    const anim = animating(f.id), e = anim ? elapsed(f.id) : 0;
    const leaveDelay = (f.decision === "discard" ? T.leaveAt : 0) - e;
    const flags = f.flags.map((fl) => h("span", { class: "chip", text: SHORT[fl] || fl }));
    const el = h("div", {
      class: ["card-f", f.decision ? `d-${f.decision}` : "", i === state.focus ? "focus" : "",
              state.selected.has(f.id) ? "sel" : "", anim ? "anim" : "",
              state.leaving.has(f.id) ? "leaving" : ""].join(" "),
      style: anim ? `--t:${-e}ms;--leave:${leaveDelay}ms` : null,
      "data-id": f.id,
      draggable: "true", "data-i": i,
      onclick: (e) => onCardClick(e, i),
      ondragstart: (e) => {
        if (!state.selected.has(f.id)) { state.selected.clear(); state.selected.add(f.id); renderGrid(); }
        e.dataTransfer.setData("text/plain", JSON.stringify([...state.selected]));
        e.dataTransfer.effectAllowed = "move";
      },
    },
      h("div", { class: "thumb" }, thumb,
        stampIt ? h("span", { class: "stamp", text: "Discarded", style: anim ? `animation-delay:${T.imageStamp - e}ms` : null })
          : f.decision && f.decision !== "discard" ? h("span", { class: "badge", text: f.decision }) : null),
      h("div", { class: "fmeta" },
        h("div", { class: "fn", title: f.path, text: f.name }),
        h("div", { class: "muted small", text: `${f.size_h} · ${f.format || f.kind}` }),
        flags.length ? h("div", { class: "chips" }, flags) : null));
    return el;
  }

  function renderGrid() {
    grid.replaceChildren(...state.files.map(card));
    $("#count").textContent = `${state.total} file${state.total === 1 ? "" : "s"}` +
      (state.files.length < state.total ? ` (showing ${state.files.length})` : "");
    $("#more").hidden = state.files.length >= state.total;
    const n = state.selected.size;
    $("#selbar").hidden = n === 0;
    $("#selcount").textContent = `${n} selected`;
    const fc = grid.querySelector(".focus");
    if (fc) fc.scrollIntoView({ block: "nearest" });
  }

  function onCardClick(e, i) {
    const id = state.files[i].id;
    if (e.shiftKey && state.lastClick >= 0) {
      const [a, b] = [Math.min(i, state.lastClick), Math.max(i, state.lastClick)];
      for (let k = a; k <= b; k++) state.selected.add(state.files[k].id);
    } else if (e.metaKey || e.ctrlKey) {
      state.selected.has(id) ? state.selected.delete(id) : state.selected.add(id);
    }
    state.lastClick = i;
    setFocus(i);
  }

  function setFocus(i) {
    if (!state.files.length) { state.focus = -1; renderGrid(); showPreview(); return; }
    i = Math.max(0, Math.min(i, state.files.length - 1));
    const dir = i >= state.focus ? 1 : -1;
    while (state.files[i] && state.leaving.has(state.files[i].id)) i += dir;  // skip cards on their way out
    if (!state.files[i]) i = Math.max(0, Math.min(state.focus, state.files.length - 1));
    state.focus = i;
    renderGrid();
    showPreview();
  }

  // Remove decided cards after their animation, sliding the rest smoothly into place.
  function flushLeaving(ids) {
    const before = new Map([...grid.querySelectorAll(".card-f")].map((el) => [el.dataset.id, el.getBoundingClientRect()]));
    const focusedId = state.files[state.focus]?.id;
    const n = state.files.length;
    state.files = state.files.filter((f) => !ids.has(f.id));
    state.total -= n - state.files.length;
    ids.forEach((id) => state.leaving.delete(id));
    const fi = state.files.findIndex((f) => f.id === focusedId);
    state.focus = fi >= 0 ? fi : Math.min(state.focus, state.files.length - 1);
    renderGrid();
    if (!REDUCED_MOTION) {
      for (const el of grid.querySelectorAll(".card-f")) {
        const old = before.get(el.dataset.id);
        if (!old) continue;
        const now = el.getBoundingClientRect();
        const dx = old.left - now.left, dy = old.top - now.top;
        if (!dx && !dy) continue;
        el.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "none" }],
                   { duration: 200, easing: "cubic-bezier(.2, .8, .2, 1)" });
      }
    }
    if (state.files.length === 0 && state.total > 0) load();
  }

  function cols() {
    const first = grid.querySelector(".card-f");
    if (!first) return 1;
    return Math.max(1, Math.floor(grid.clientWidth / first.offsetWidth));
  }

  // ---------- preview ----------
  let previewToken = 0;
  async function showPreview() {
    const f = state.files[state.focus];
    const token = ++previewToken;
    if (!f) { preview.replaceChildren(h("p", { class: "muted pad", text: "Nothing here. Try another filter." })); return; }
    const d = await api(`/api/file/${f.id}`);
    if (token !== previewToken) return;
    const src = `/file/${f.id}/original`;
    let viewer;
    if (d.kind === "image" && /jpeg|png|gif|webp|bmp/.test(d.mime)) viewer = h("img", { src, alt: "" });
    else if (d.kind === "image" && d.thumb) viewer = h("img", { src: `/file/${f.id}/thumb`, alt: "" });
    else if (d.kind === "pdf") viewer = h("iframe", { src, title: "PDF preview" });
    else if (d.has_preview) viewer = h("iframe", { src: `/file/${f.id}/preview`, title: "Preview" });
    else if (d.kind === "audio") viewer = h("div", {}, d.thumb ? h("img", { src: `/file/${f.id}/thumb`, alt: "" }) : null, h("audio", { src, controls: "" }));
    else if (d.kind === "video") viewer = h("video", { src, controls: "", preload: "metadata" });
    else if (d.thumb) viewer = h("img", { src: `/file/${f.id}/thumb`, alt: "" });
    else viewer = h("div", { class: `ficon big k-${d.kind}`, text: ICONS[d.kind] || "BIN" });

    const rows = [
      ["Path", d.path], ["Size", `${d.size_h} (${d.size.toLocaleString()} bytes)`],
      ["Format", [d.format, d.format_id].filter(Boolean).join(" · ") || d.mime], ["Type", d.mime],
      ["Modified", d.mtime ? new Date(d.mtime).toLocaleString() : "—"], ["SHA-256", d.sha256],
    ];
    const note = h("textarea", { id: "note", rows: "2", placeholder: "Note for this decision (optional)" });
    preview.replaceChildren(
      h("div", { class: `pv-viewer ${f.decision === "discard" ? "redacted" : ""}` }, viewer,
        f.decision === "discard" ? h("span", { class: "stamp big", text: "Discarded" }) : null),
      h("div", { class: "pad" },
        h("h2", { class: "pv-name", text: d.name }),
        d.flags.length ? h("div", { class: "chips" }, d.flags.map((x) => h("span", { class: "chip", text: FLAGS[x] || x }))) : null,
        h("div", { class: "decide" }, ["discard", "maybe", "keep"].filter((c) => CHOICES.includes(c)).map((c) =>
          h("button", { class: `d-${c} ${d.decision === c ? "on" : ""}`, onclick: () => decideFocused(c) }, c[0].toUpperCase() + c.slice(1)))),
        note,
        h("p", {}, h("a", { href: src, target: "_blank", rel: "noopener" }, "Open original"), " · ",
          h("a", { href: `${src}?download=1` }, "Download")),
        h("dl", { class: "meta" }, rows.map(([k, v]) => [h("dt", { text: k }), h("dd", { text: v })])),
        d.identical_copies.length ? h("details", {}, h("summary", { text: `${d.identical_copies.length} identical cop${d.identical_copies.length === 1 ? "y" : "ies"} elsewhere` }),
          h("ul", { class: "small" }, d.identical_copies.map((p) => h("li", { text: p })))) : null,
        d.text ? h("details", { open: d.kind !== "text" ? null : "" },
          h("summary", { text: `Text${d.text_source === "ocr" ? " (OCR)" : ""}` }), h("pre", { class: "text", text: d.text })) : null,
        h("h3", { text: "History" }),
        d.history.length ? h("ul", { class: "history small" }, d.history.map((x) =>
          h("li", { class: x.undone ? "undone" : "" }, h("b", { text: `R${x.round} ${x.decision}` }),
            ` by ${x.by}${x.bulk ? " (bulk)" : ""}${x.undone ? " · undone" : ""}, ${new Date(x.at).toLocaleString()}`,
            x.note ? h("div", { class: "muted", text: x.note }) : null)))
          : h("p", { class: "muted small", text: "No decisions yet." })));
    // the server returned the decision for this round only when listing; keep the list's value
    preview.querySelectorAll(".decide button").forEach((b) => b.classList.toggle("on", b.textContent.toLowerCase() === f.decision));
  }

  // ---------- deciding ----------
  async function decide(ids, decision, { bulk = false, note = "" } = {}) {
    if (!CHOICES.includes(decision) || !ids.length) return;
    // Save in the background; update the screen straight away so it stays snappy.
    const saving = api("/api/decide", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file_ids: ids, round: ROUND, decision, note, bulk }),
    });
    const idset = new Set(ids);
    const now = performance.now();
    for (const f of state.files) if (idset.has(f.id)) { f.decision = decision; animStart.set(f.id, now); }
    const removing = state.filters.status && state.filters.status !== decision;
    const focusedId = state.files[state.focus]?.id;
    if (removing) idset.forEach((id) => state.leaving.add(id));
    state.selected.clear();
    if (idset.has(focusedId)) setFocus(state.focus + 1); else { renderGrid(); showPreview(); }
    if (removing) {
      const wait = REDUCED_MOTION ? 0 : (decision === "discard" ? T.leaveAt : 0) + T.leave;
      setTimeout(() => flushLeaving(idset), wait);
    }
    try {
      const j = await saving;
      toast(`${j.updated.length} file${j.updated.length === 1 ? "" : "s"} → ${decision}`);
    } catch {
      load();  // the save failed (error already shown): reload the true state
    }
  }

  function decideFocused(c) {
    if (state.selected.size) return decide([...state.selected], c, { bulk: true });
    const f = state.files[state.focus];
    if (f) decide([f.id], c, { note: ($("#note")?.value || "").trim() });
  }

  // ---------- drag and drop onto buckets ----------
  document.querySelectorAll("[data-bucket]").forEach((b) => {
    b.addEventListener("dragover", (e) => { e.preventDefault(); b.classList.add("over"); });
    b.addEventListener("dragleave", () => b.classList.remove("over"));
    b.addEventListener("drop", (e) => {
      e.preventDefault(); b.classList.remove("over");
      try { const ids = JSON.parse(e.dataTransfer.getData("text/plain")); decide(ids, b.dataset.bucket, { bulk: ids.length > 1 }); } catch {}
    });
  });

  document.querySelectorAll("[data-bulk]").forEach((b) =>
    b.addEventListener("click", () => decide([...state.selected], b.dataset.bulk, { bulk: true })));
  document.querySelectorAll("[data-all]").forEach((b) => b.addEventListener("click", async () => {
    const { ids } = await api(query({ ids_only: 1 }));
    if (!ids.length) return;
    if (!confirm(`Mark all ${ids.length} files in this view as "${b.dataset.all}"?`)) return;
    await decide(ids, b.dataset.all, { bulk: true });
    load();
  }));

  // ---------- controls ----------
  $("#status-tabs").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    $("#status-tabs").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
    setFilter("status", b.dataset.status);
  });
  let qt;
  $("#q").addEventListener("input", (e) => { clearTimeout(qt); qt = setTimeout(() => setFilter("q", e.target.value.trim()), 300); });
  $("#more").addEventListener("click", () => load(true));
  $("#clearsel").addEventListener("click", () => { state.selected.clear(); renderGrid(); });
  $("#help-btn").addEventListener("click", () => $("#help").showModal());

  document.addEventListener("keydown", (e) => {
    if (e.target.matches("input, textarea, select") || e.metaKey || e.ctrlKey || e.altKey) {
      if (e.key === "Escape") e.target.blur();
      return;
    }
    const k = e.key.toLowerCase();
    const c = cols();
    if (e.shiftKey && k.startsWith("arrow")) {  // Shift + arrows: move around without deciding
      setFocus(state.focus + ({ arrowright: 1, arrowleft: -1, arrowdown: c, arrowup: -c })[k]);
    }
    else if (k === "j") setFocus(state.focus + 1);
    else if (k === "k") setFocus(state.focus - 1);
    else if (k === "arrowup") undo();
    else if (k === "arrowdown" && !CHOICES.includes("maybe")) setFocus(state.focus + 1);  // no maybe here: skip
    else if (KEYS[k] && CHOICES.includes(KEYS[k])) decideFocused(KEYS[k]);
    else if (k === "x" || k === " ") {
      const f = state.files[state.focus]; if (!f) return;
      state.selected.has(f.id) ? state.selected.delete(f.id) : state.selected.add(f.id);
      renderGrid();
    } else if (k === "a") { state.files.forEach((f) => state.selected.add(f.id)); renderGrid(); }
    else if (k === "escape") { state.selected.clear(); renderGrid(); }
    else if (k === "o") { const f = state.files[state.focus]; if (f) window.open(`/file/${f.id}/original`, "_blank", "noopener"); }
    else if (k === "/") { $("#q").focus(); }
    else if (k === "?") { $("#help").showModal(); }
    else return;
    e.preventDefault();
  });

  // Up arrow: undo your last decision (or last batch) in this round
  let undoing = false;
  async function undo() {
    if (undoing) return;
    undoing = true;
    try {
      const j = await api(`/api/undo`, { method: "POST", headers: { "Content-Type": "application/json" },
                                          body: JSON.stringify({ round: ROUND }) });
      if (!j.undone) { toast("Nothing of yours to undo in this round"); return; }
      j.file_ids.forEach((id) => animStart.delete(id));
      await load();
      const i = state.files.findIndex((f) => f.id === j.file_ids[0]);
      if (i >= 0) setFocus(i);
      toast(`Undone: ${j.decision} × ${j.file_ids.length}${j.name ? ` (${j.name})` : ""}`);
    } catch {} finally { undoing = false; }
  }

  let toastEl;
  function toast(msg, err = false) {
    toastEl?.remove();
    toastEl = h("div", { class: `toast ${err ? "err" : ""}`, text: msg });
    document.body.append(toastEl);
    setTimeout(() => toastEl?.remove(), 2200);
  }

  // pick up colleagues' decisions from the shared folder
  setInterval(async () => {
    if (document.hidden || state.selected.size) return;
    try {
      const j = await api("/api/sync");
      if (j.imported > 0 || j.imported < 0) {
        const keep = state.files[state.focus]?.id;
        await load();
        const i = state.files.findIndex((f) => f.id === keep);
        if (i >= 0) setFocus(i);
      }
    } catch {}
  }, 15000);

  load();
})();
