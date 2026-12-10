// «Дополнения Claude»: плагины Claude Code, скиллы с известным источником и MCP. Процесс плагина (main.py) знает версии
// и обновляет по кнопке; скилл внутри git-репо и новые скиллы для привязки передаются сессии hub-dev (их надо
// закоммитить и привязать к профилям).
const KIND = { plugin: "Плагины Claude Code", skill: "Скиллы", mcp: "MCP" };
const STATE = { latest: ["ok", "последняя"], newer: ["warn", "есть новее"], pinned: ["wait", "закреплена версия"],
                deprecated: ["off", "автор забросил"], dirty: ["off", "есть свои правки"], unknown: ["", "неизвестно"],
                "no-source": ["", "нет источника"] };
const HANDOFF = "hub-dev";

export function makeAddons({ hub, base, rerender }) {
  let got = null, err = "", timer = null, note = "", confirmAll = false;
  const openCalm = new Set();
  const sentKey = "claude-update.addons-sent";

  async function load(fresh = false) {
    try {
      const r = await fetch(`${base()}/addons?fresh=${fresh ? 1 : 0}`);
      got = await r.json(); err = "";
    } catch { got = null; err = "Процесс плагина не отвечает."; }
    const w = got?.work;
    if (w?.state === "done" && w.ts > (Number(localStorage.getItem(sentKey)) || 0)) await afterWork(w);
    clearTimeout(timer);
    timer = setTimeout(() => load(), got?.checking || w?.state === "running" ? 2000 : 60000);
    rerender();
  }

  function sessionNamed(name) {
    return (hub.snapshot()?.sessions || []).find((s) => s.name === name) || (hub.snapshot()?.sessions || []).find((s) => s.kind === "hub");
  }

  async function send(text) {
    const s = sessionNamed(HANDOFF);
    if (!s) return "нет сессии hub-dev и хаб-сессии";
    const r = await hub.post("/api/send", { session: s.name, action: true, text });
    return r.error || "";
  }

  async function afterWork(w) {
    localStorage.setItem(sentKey, String(w.ts));
    const ok = w.results.filter((x) => x.ok), bad = w.results.filter((x) => !x.ok);
    const added = (got.rows || []).filter((r) => r.kind === "skill" && ok.some((x) => x.id === r.id)).flatMap((r) => r.added_before || []);
    note = `Обновлено: ${ok.map((x) => x.name).join(", ") || "ничего"}${bad.length ? `; не вышло: ${bad.map((x) => x.name || x.id).join(", ")}` : ""}.`
      + (ok.length ? " Новые сессии возьмут сразу, остальные - после перезапуска хаба." : "");
    if (added.length) {
      const e = await send(`Кнопка «Дополнения Claude» поставила новые скиллы: ${added.join(", ")}. Привяжи их к профилям Claude.`);
      note += e ? ` Привязку новых скиллов передать не вышло: ${e}.` : " Привязку новых скиллов передал hub-dev.";
    }
  }

  async function update(ids) {
    confirmAll = false; note = "";
    const rows = (got?.rows || []).filter((r) => ids.includes(r.id));
    for (const r of rows) if (r.kind === "skill" && r.added?.length) r.added_before = r.added;
    try {
      const r = await fetch(`${base()}/addons/update`, { method: "POST", headers: { "X-Hub": "1", "Content-Type": "application/json" },
                                                         body: JSON.stringify({ ids }) });
      const j = await r.json();
      if (!r.ok) note = `Не вышло: ${j.error || r.status}`;
    } catch { note = "Процесс плагина не отвечает."; }
    load();
  }

  async function handoff(row) {
    const e = await send(`Обнови скилл ${row.name} из ${row.repo} (кнопка «Дополнения Claude»: у источника новее, `
      + `${row.have || "?"} → ${row.new || "?"}). Он лежит в git-репо: обнови в своей ветке и сдай git.`);
    note = e ? `Передать не вышло: ${e}` : `Обновление ${row.name} передано hub-dev.`;
    rerender();
  }

  function box() {
    const el = hub.el;
    const sec = el("div", "settings-sec cu-addons");
    const head = el("div", "cu-acts");
    head.append(el("p", "cu-sub", "Дополнения Claude"));
    const rows = got?.rows || [];
    const w = got?.work || {};
    const busy = got?.checking || w.state === "running";
    const ready = rows.filter((r) => r.state === "newer" && r.action === "update");
    const c = el("button", "btn small", got?.checking ? "Проверяю…" : "Проверить");
    c.type = "button"; c.disabled = busy;
    c.addEventListener("click", () => { note = ""; got = { ...(got || {}), checking: true }; rerender(); load(true); });
    head.append(c);
    if (ready.length && !busy) {
      const b = el("button", "btn small primary", confirmAll ? `Точно обновить ${ready.length}?` : `Обновить всё (${ready.length})`);
      b.type = "button";
      b.addEventListener("click", () => { if (confirmAll) update(ready.map((r) => r.id)); else { confirmAll = true; rerender(); } });
      head.append(b);
    }
    sec.append(head);
    if (!got) { sec.append(el("p", "hint", err || "Смотрю версии…")); return sec; }
    const at = got.at ? new Date(got.at * 1000).toLocaleString("ru", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "";
    const line = w.state === "running" ? `Обновляю${w.now ? " " + ((rows.find((r) => r.id === w.now) || {}).name || "") : ""}…`
      : note || (got.checking && !rows.length ? "Проверяю источники, это до минуты…" : at ? `Проверено ${at}.` : "");
    if (line) sec.append(el("p", "cu-hint", line));
    for (const kind of ["plugin", "skill", "mcp"]) {
      const list = rows.filter((r) => r.kind === kind);
      if (!list.length) continue;
      sec.append(el("p", "cu-group", KIND[kind]));
      const hot = list.filter((r) => r.state !== "latest"), calm = list.filter((r) => r.state === "latest");
      if (hot.length) {
        const t = el("div", "cu-list");
        for (const r of hot) t.append(rowEl(r, busy));
        sec.append(t);
      }
      if (calm.length) {
        const d = el("details", "cu-calm");
        d.open = openCalm.has(kind);
        d.addEventListener("toggle", () => { if (d.open) openCalm.add(kind); else openCalm.delete(kind); });
        d.append(el("summary", "cu-hint", `${hot.length ? "Остальные" : "Все"} ${calm.length} - последняя версия`));
        const t = el("div", "cu-list");
        for (const r of calm) t.append(rowEl(r, busy));
        d.append(t);
        sec.append(d);
      }
    }
    const fails = (w.results || []).filter((x) => !x.ok && x.text && x.text !== "нечего обновлять");
    for (const f of fails) sec.append(el("p", "cu-err", `${f.name || f.id}:`), el("pre", "cu-tail", f.text));
    sec.append(el("p", "cu-hint", "Проверка раз в 6 часов и по кнопке, само ничего не ставится. Обновлённое берут новые "
      + "сессии, остальные - после перезапуска хаба. Источники скиллов - skills.json в папке данных плагина."));
    return sec;
  }

  function rowEl(r, busy) {
    const el = hub.el;
    const row = el("div", "cu-item");
    const name = el("span", "cu-name", r.name);
    const sub = [r.kind === "plugin" ? r.source + (r.scope === "project" ? ` · проект ${String(r.where || "").split("/").pop()}` : "") : r.source,
                 r.kind === "skill" && r.count > 1 ? `${r.count} скиллов` : ""].filter(Boolean).join(" · ");
    if (sub) name.append(el("span", "cu-src", sub));
    const ver = el("span", "cu-ver", r.state === "newer" || r.state === "pinned" ? (r.have ? `${r.have} → ${r.new || "?"}` : `новое: ${r.new || "?"}`) : (r.have || "—"));
    const [s, label] = STATE[r.state] || STATE.unknown;
    const st = el("span", "cu-st");
    st.dataset.s = s;
    st.append(el("span", "cu-dot"), document.createTextNode(r.state === "newer" && r.action === "handoff" ? "есть новее, через git"
      : r.added?.length ? `${label}, новые: ${r.added.length}` : label));
    const act = el("span", "cu-act");
    if (r.state === "newer" && !busy) {
      const b = el("button", "btn small", r.action === "handoff" ? "Передать hub-dev" : "Обновить");
      b.type = "button";
      b.addEventListener("click", () => (r.action === "handoff" ? handoff(r) : update([r.id])));
      act.append(b);
    }
    const meta = el("span", "cu-meta");
    meta.append(ver, st);
    row.append(name, meta, act);
    return row;
  }

  return { load, box, loaded: () => !!got };
}
