// «Дополнения Claude»: плагины Claude Code, скиллы с известным источником и MCP. Процесс плагина (main.py) знает версии
// и обновляет по кнопке; скилл внутри git-репо и новые скиллы для привязки передаются по кнопке сессии, у которой
// скилл разработчика хаба (иначе хаб-сессии): их надо закоммитить и привязать к профилям. Само страница не пишет никому.
const KIND = { plugin: "Плагины Claude Code", skill: "Скиллы", mcp: "MCP" };
const STATE = { latest: ["ok", "последняя"], newer: ["warn", "есть новее"], pinned: ["wait", "закреплена версия"],
                deprecated: ["off", "автор забросил"], dirty: ["off", "есть свои правки"], unknown: ["", "неизвестно"],
                "no-source": ["", "нет источника"] };
const DEV_SKILL = "core:hub-developer";

// Кому передавать: сессия со скиллом разработчика хаба, иначе хаб-сессия (она разведёт сама).
export function handoffTarget(sessions) {
  const live = (sessions || []).filter((s) => !s.retired);
  return live.find((s) => (s.tools || []).includes(DEV_SKILL)) || live.find((s) => s.kind === "hub") || null;
}

// Имена скиллов, репо и версии приходят из чужих репо и уходят сессии словом владельца (action: true): в текст идёт
// только безопасное (буквы, цифры, . _ - и / : @ у адреса репо), иначе репо мог бы пронести в сообщение указания.
// версия - номер или sha, у скилла из git ещё дата коммита («8b1c526 2026-12-15»)
const NAME = /^[A-Za-z0-9._-]{1,80}$/, REPO = /^[A-Za-z0-9._\/:@-]{1,200}$/, VER = /^[A-Za-z0-9._+-]{1,40}( \d{4}-\d{2}-\d{2})?$/;
const ok = (re, s) => typeof s === "string" && re.test(s);

// текст передачи новых скиллов: { text, dropped } - text null, если безопасных имён нет
export function addedText(added) {
  const good = (added || []).filter((n) => ok(NAME, n)), dropped = (added || []).length - good.length;
  return { text: good.length ? `Кнопка «Дополнения Claude» поставила новые скиллы: ${good.join(", ")}. Привяжи их к профилям Claude.` : null, dropped };
}

// текст передачи обновления скилла из git-репо; null - в строке есть небезопасное, не передаём
export function handoffText(row) {
  const ver = (v) => (v == null || v === "" ? "?" : ok(VER, String(v)) ? String(v) : null);
  const have = ver(row?.have), next = ver(row?.new);
  if (!ok(NAME, row?.name) || !ok(REPO, row?.repo) || have === null || next === null) return null;
  return `Обнови скилл ${row.name} из ${row.repo} (кнопка «Дополнения Claude»: у источника новее, ${have} → ${next}). `
    + "Он лежит в git-репо: обнови в своей ветке и сдай git.";
}

export function makeAddons({ hub, base, rerender }) {
  let got = null, err = "", timer = null, note = "", confirmAll = false, sentFor = 0;
  const openCalm = new Set();

  async function load(fresh = false) {
    try {
      const r = await fetch(`${base()}/addons?fresh=${fresh ? 1 : 0}`);
      got = await r.json(); err = "";
    } catch { got = null; err = "Процесс плагина не отвечает."; }
    const w = got?.work;
    clearTimeout(timer);
    timer = setTimeout(() => load(), got?.checking || w?.state === "running" ? 2000 : 60000);
    rerender();
  }

  function target() { return handoffTarget(hub.snapshot()?.sessions); }

  async function send(text) {
    const s = target();
    if (!s) return "нет сессии разработчика хаба и хаб-сессии";
    const r = await hub.post("/api/send", { session: s.name, action: true, text });
    return r.error || "";
  }

  function workLine(w) {
    const ok = w.results.filter((x) => x.ok), bad = w.results.filter((x) => !x.ok);
    return `Обновлено: ${ok.map((x) => x.name).join(", ") || "ничего"}${bad.length ? `; не вышло: ${bad.map((x) => x.name || x.id).join(", ")}` : ""}.`
      + (ok.length ? " Новые сессии возьмут сразу, остальные - после перезапуска хаба." : "");
  }

  function addedSkills(w) {
    return w?.state === "done" ? (w.results || []).filter((x) => x.ok).flatMap((x) => x.added || []) : [];
  }

  async function passAdded(w) {
    const { text, dropped } = addedText(addedSkills(w));
    const odd = dropped ? ` Скиллов с необычными именами (${dropped}) не передал: привяжите их сами.` : "";
    const e = text ? await send(text) : "";
    if (!e) sentFor = w.ts;
    note = e ? `Передать не вышло: ${e}.` : text ? `Привязку новых скиллов передал ${target()?.name || "хабу"}.${odd}` : odd.trim();
    rerender();
  }

  async function update(ids) {
    confirmAll = false; note = "";
    try {
      const r = await fetch(`${base()}/addons/update`, { method: "POST", headers: { "X-Hub": "1", "Content-Type": "application/json" },
                                                         body: JSON.stringify({ ids }) });
      const j = await r.json();
      if (!r.ok) note = `Не вышло: ${j.error || r.status}`;
    } catch { note = "Процесс плагина не отвечает."; }
    load();
  }

  async function handoff(row) {
    const text = handoffText(row);
    if (!text) { note = "Не передал: в имени, репо или версии скилла необычные знаки. Обновите его сами."; rerender(); return; }
    const e = await send(text);
    note = e ? `Передать не вышло: ${e}` : `Обновление ${row.name} передано ${target()?.name || "хабу"}.`;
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
      : note || (w.state === "done" && w.results?.length ? workLine(w) : "")
        || (got.checking && !rows.length ? "Проверяю источники, это до минуты…" : at ? `Проверено ${at}.` : "");
    if (line) sec.append(el("p", "cu-hint", line));
    const added = addedSkills(w);
    if (added.length && sentFor !== w.ts && !busy) {
      const p = el("p", "cu-hint", `Новые скиллы: ${added.join(", ")} - их надо привязать к профилям Claude. `);
      const b = el("button", "btn small", "Передать в хаб");
      b.type = "button";
      b.addEventListener("click", () => { b.disabled = true; passAdded(w); });
      p.append(b);
      sec.append(p);
    }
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
      const b = el("button", "btn small", r.action === "handoff" ? "Передать в хаб" : "Обновить");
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
