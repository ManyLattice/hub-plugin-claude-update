"""Обновить Claude Code по слову владельца: процесс плагина знает версии и ставит новую, страница — кнопка
(«Настройки» → «Claude Code»); там же аккаунт Claude: кто вошёл, до какого числа, кто из сессий упал на входе. Говорит со страницей по HTTP на порту страницы + 11, только со своей страницы."""
import http.server
import json
import os
import subprocess
import threading
import time
from urllib.parse import parse_qs, urlparse

import addons
import claude_update as cu

WEB_PORT = int(os.environ.get("HUB_WEB_PORT", "8787"))
PORT = WEB_PORT + 11
ACCOUNT_S = 60
FRESH_S = 1800   # доступную версию спрашиваем не чаще раза в полчаса, «Проверить» — сразу
lock = threading.Lock()
known = {"available": None, "checked": 0}
acct = {"got": None, "at": 0}   # `claude auth status` starts a program: at most once a minute, «Проверить» asks at once
job = {"state": "idle", "from": None, "to": None, "tail": "", "ts": 0}   # idle | running | done | failed
ADDONS_S = 6 * 3600   # дополнения проверяем раз в 6 часов, «Проверить» - сразу
found = {"rows": [], "at": 0, "checking": False, "error": ""}
work = {"state": "idle", "now": None, "results": [], "ts": 0}   # обновление дополнений: idle | running | done


def info(fresh=False):
    path = cu.find_claude()
    chan = cu.channel()
    if fresh or time.time() - known["checked"] > FRESH_S:
        known.update(available=cu.available(chan), checked=time.time())
    how, cmd = cu.update_command(path, chan)
    have = cu.version(path)
    return {"path": path, "real": os.path.realpath(path), "method": how, "command": cmd, "channel": chan,
            "have": have, "available": known["available"], "checked": known["checked"],
            "newer": cu.newer(known["available"], have), "installed_at": cu.installed_at(path), "job": dict(job)}


def account_info(last, fresh=False):
    if fresh or not acct["got"] or time.time() - acct["at"] > ACCOUNT_S:
        acct.update(got=cu.account(cu.find_claude()), at=time.time())
    return {**acct["got"], "checked": acct["at"], "fallen": cu.fallen(last)}


def run_update():
    path = cu.find_claude()
    chan = cu.channel()
    how, cmd = cu.update_command(path, chan)
    before = cu.version(path)
    job.update(state="running", **{"from": before, "to": None, "tail": "", "ts": time.time()})
    if not cmd:
        job.update(state="failed", tail=f"не знаю, как обновить claude, поставленный так: {os.path.realpath(path)}")
        return
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, env=cu.clean_env(),
                           stdin=subprocess.DEVNULL)
        out, ok = (r.stdout + r.stderr).strip(), r.returncode == 0
    except (OSError, subprocess.SubprocessError) as e:
        out, ok = repr(e), False
    after = cu.version(path)
    known["checked"] = 0
    job.update(state="done" if ok and after else "failed", to=after, tail=out[-1500:], ts=time.time())


def check_addons(fetch=True):
    try:
        rows = addons.collect(cu.config_home(), addons.data_dir(), addons.hub_config(), fetch=fetch)
        found.update(rows=rows, at=time.time(), error="")
    except Exception as e:
        found.update(error=repr(e)[:300])
    finally:
        found["checking"] = False


def start_check(fetch=True):
    with lock:
        if found["checking"]:
            return
        found["checking"] = True
    threading.Thread(target=check_addons, args=(fetch,), daemon=True).start()


def addons_info(fresh=False):
    if not found["checking"] and work["state"] != "running" and (fresh or time.time() - found["at"] > ADDONS_S):
        start_check()
    return {**found, "work": work}


def _commands(row):
    if row["kind"] == "plugin":
        return addons.plugin_commands(cu.find_claude(), row)
    if row["kind"] == "mcp":
        return addons.mcp_commands(row)
    return None


def update_one(row):
    if row["kind"] == "skill":
        src = next((s for s in addons.skill_sources(addons.data_dir()) if f"skill:{s['id']}" == row["id"]), None)
        return addons.update_skill(addons.data_dir(), src) if src else (False, "источник скилла не найден")
    out = []
    for cmd, cwd in _commands(row) or []:
        code, text = addons._run(cmd, cwd=cwd, env=cu.clean_env(), timeout=600)
        out.append(text.strip())
        if code:
            return False, "\n".join(out)[-1500:]
    return True, "\n".join(out)[-1500:]


def run_addons(ids):
    rows = {r["id"]: r for r in found["rows"]}
    for i in ids:
        row = rows.get(i)
        work["now"] = i
        if not row or row.get("action") != "update" or row.get("state") != "newer":
            work["results"].append({"id": i, "ok": False, "text": "нечего обновлять"})
            continue
        try:
            ok, text = update_one(row)
        except Exception as e:
            ok, text = False, repr(e)[:500]
        work["results"].append({"id": i, "name": row["name"], "kind": row["kind"], "ok": ok, "text": text,
                                "added": list(row.get("added") or []) if ok else []})
    check_addons(fetch=False)
    work.update(state="done", now=None, ts=time.time())


CLAIMS_KEEP = 50


def claim(key):
    """Первый, кто спросил ключ, получает True: страница пишет сессиям по итогу работы плагина ровно один раз,
    сколько бы вкладок и устройств ни было открыто. Ключи лежат файлом в папке данных, переживают перезапуск."""
    path = os.path.join(addons.data_dir(), "claims.json")
    with lock:
        try:
            with open(path) as f:
                keys = json.load(f)
        except (OSError, ValueError):
            keys = []
        if not isinstance(keys, list):
            keys = []
        if key in keys:
            return False
        keys = (keys + [key])[-CLAIMS_KEEP:]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(keys, f)
        os.replace(tmp, path)
        return True


class Handler(http.server.BaseHTTPRequestHandler):
    def ours(self):
        origin = self.headers.get("Origin") or ""
        if origin in (f"http://127.0.0.1:{WEB_PORT}", f"http://localhost:{WEB_PORT}"):
            return origin
        self.reply(403, {"error": "только со страницы этого хаба"})
        return None

    def reply(self, code, body, origin=None):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Hub")
            self.send_header("Access-Control-Allow-Methods", "GET, POST")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        origin = self.ours()
        if origin:
            self.reply(200, {}, origin)

    def do_GET(self):
        origin = self.ours()
        if not origin:
            return
        url = urlparse(self.path)
        q = parse_qs(url.query)
        if url.path == "/addons":
            return self.reply(200, addons_info(q.get("fresh") == ["1"]), origin)
        if url.path == "/account":
            try:
                last = json.loads(q.get("last", ["[]"])[0])
            except ValueError:
                last = []
            return self.reply(200, account_info(last[:80] if isinstance(last, list) else [], q.get("fresh") == ["1"]), origin)
        body = info(fresh=q.get("fresh") == ["1"])
        try:
            sessions = json.loads(q.get("sessions", ["[]"])[0])
        except ValueError:
            sessions = []
        body["stale"] = cu.stale(sessions if isinstance(sessions, list) else [], body["installed_at"])
        self.reply(200, body, origin)

    def do_POST(self):
        origin = self.ours()
        if not origin:
            return
        path = urlparse(self.path).path
        if self.headers.get("X-Hub") != "1" or path not in ("/update", "/addons/update", "/claim"):
            return self.reply(400, {"error": "не то действие"}, origin)
        if path == "/claim":
            try:
                key = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}").get("key")
            except (ValueError, AttributeError):
                key = None
            if not isinstance(key, str) or not key or len(key) > 100:
                return self.reply(400, {"error": "нет ключа"}, origin)
            return self.reply(200, {"ok": claim(key)}, origin)
        if path == "/addons/update":
            try:
                ids = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}").get("ids")
            except (ValueError, AttributeError):
                ids = None
            if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
                return self.reply(400, {"error": "не названо, что обновлять"}, origin)
            with lock:
                if work["state"] == "running" or found["checking"]:
                    return self.reply(409, {"error": "идёт проверка или обновление"}, origin)
                work.update(state="running", now=None, results=[], ts=time.time())
            threading.Thread(target=run_addons, args=(ids[:100],), daemon=True).start()
            return self.reply(200, {"ok": True}, origin)
        with lock:
            if job["state"] == "running":
                return self.reply(409, {"error": "обновление уже идёт"}, origin)
            job["state"] = "running"
        threading.Thread(target=run_update, daemon=True).start()
        self.reply(200, {"ok": True}, origin)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print(f"claude-update: страница — 127.0.0.1:{PORT}", flush=True)
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
