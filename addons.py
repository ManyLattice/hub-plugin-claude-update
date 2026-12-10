"""Дополнения Claude: плагины Claude Code, скиллы с известным источником и MCP. Версия, есть ли новее, обновление.

Проверка ничего не ставит: свои клоны источников лежат в папке данных плагина (<state>/claude-update-plugin), клоны
Claude Code и папки скиллов не трогаются. Обновление - только по кнопке: плагин - `claude plugin update`, скилл -
копия из клона поверх папки (прежняя - архивом в папку данных), MCP из npm - пакет в кэш npx, MCP из своего git-репо -
`git pull --ff-only` и сборка, если она у репо есть. Скилл внутри git-репо плагин не ставит: его надо закоммитить, это
передаётся сессии (`handoff`)."""
import fnmatch
import glob
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
import urllib.request

GIT_TIMEOUT = 120
REGISTRY = "https://registry.npmjs.org/{}/latest"
SKIP = (".git", "__pycache__", ".DS_Store")


def data_dir(env=os.environ):
    return os.path.join(env.get("HUB_STATE_DIR") or os.path.expanduser("~/.hub-core"), "claude-update-plugin")


def hub_config(env=os.environ):
    return os.path.join(env.get("HUB_CONFIG_DIR") or os.path.expanduser("~/.config/hub-core"), "hub.json")


def _json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _run(cmd, cwd=None, env=None, timeout=GIT_TIMEOUT):
    try:
        r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return 1, repr(e)


def _git(args, cwd, env=None, timeout=GIT_TIMEOUT):
    code, out = _run(["git", *args], cwd=cwd, env={**(env or os.environ), "GIT_TERMINAL_PROMPT": "0"},
                     timeout=timeout)
    return code, out.strip()


def short(x):
    return x[:7] if isinstance(x, str) and re.fullmatch(r"[0-9a-f]{12,40}", x) else x


# --- плагины Claude Code -------------------------------------------------------------------------------------------

def _mp_url(src):
    if not isinstance(src, dict):
        return None
    if src.get("source") == "github" and src.get("repo"):
        return f"https://github.com/{src['repo']}.git"
    return src.get("url")


def mirror(path, url, env=None, fetch=True):
    """Свой клон каталога без файлов (история есть, содержимое - по запросу): путь или None."""
    if not os.path.isdir(os.path.join(path, "objects")):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        code, _ = _git(["clone", "--bare", "--filter=blob:none", "-q", url, path], None, env)
        return path if code == 0 else None
    if fetch:
        _git(["fetch", "-q", "--prune", "origin", "+refs/heads/*:refs/heads/*"], path, env)
    return path


def plugins(home, data, env=None, fetch=True):
    """Установленные плагины Claude Code профиля home -> строки."""
    known = _json(os.path.join(home, "plugins", "known_marketplaces.json")) or {}
    inst = (_json(os.path.join(home, "plugins", "installed_plugins.json")) or {}).get("plugins") or {}
    clones, rows = {}, []
    for key, entries in sorted(inst.items()):
        name, _, mp = key.partition("@")
        url = _mp_url((known.get(mp) or {}).get("source"))
        if mp not in clones:
            clones[mp] = mirror(os.path.join(data, "marketplaces", mp), url, env, fetch) if url else None
        repo = clones[mp]
        cat = None
        if repo:
            code, out = _git(["show", "HEAD:.claude-plugin/marketplace.json"], repo, env)
            try:
                cat = json.loads(out) if code == 0 else None
            except ValueError:
                cat = None
        entry = next((p for p in (cat or {}).get("plugins") or [] if p.get("name") == name), None)
        for e in entries:
            scope, where = e.get("scope") or "user", e.get("projectPath")
            row = {"id": f"plugin:{key}:{scope}:{where or ''}", "kind": "plugin", "name": name, "source": mp,
                   "scope": scope, "where": where, "have": short(e.get("version")) or short(e.get("gitCommitSha")),
                   "new": None, "state": "unknown", "action": "update"}
            if entry is None:
                row["state"] = "unknown" if repo else "no-source"
            else:
                _compare_plugin(row, e, entry, repo, env)
            rows.append(row)
    return rows


def _compare_plugin(row, e, entry, repo, env):
    src = entry.get("source")
    have_sha = e.get("gitCommitSha") or ""
    if isinstance(src, dict) and src.get("sha"):
        newer = not src["sha"].startswith(have_sha[:12]) if have_sha else True
        row["new"] = entry.get("version") or short(src["sha"])
        row["state"] = "newer" if newer else "latest"
        return
    path = (src if isinstance(src, str) else "").lstrip("./")
    if not have_sha:
        row["state"] = "unknown"
        return
    code, _ = _git(["diff", "--quiet", have_sha, "HEAD", "--", path or "."], repo, env)
    if code not in (0, 1):
        row["state"] = "unknown"
        return
    head = _git(["rev-parse", "HEAD"], repo, env)[1]
    ver = entry.get("version")
    if not ver and path:
        c, out = _git(["show", f"HEAD:{path}/.claude-plugin/plugin.json"], repo, env)
        try:
            ver = json.loads(out).get("version") if c == 0 else None
        except ValueError:
            ver = None
    # Claude Code сравнивает версию плагина, а коммит - только у плагина без версии: файлы сменились при той же
    # версии - `claude plugin update` ответит «already at the latest», кнопка ничего бы не дала
    versioned = isinstance(e.get("version"), str) and not re.fullmatch(r"[0-9a-f]{12,40}", e["version"])
    same_version = versioned and (ver or e["version"]) == e["version"]
    row["state"] = "newer" if code == 1 and not same_version else "latest"
    row["new"] = ver if ver and ver != row["have"] else short(head)


def plugin_commands(claude, row):
    key = f"{row['name']}@{row['source']}"
    return [([claude, "plugin", "marketplace", "update", row["source"]], None),
            ([claude, "plugin", "update", key, "--scope", row["scope"]], row.get("where") or None)]


# --- скиллы --------------------------------------------------------------------------------------------------------

def frontmatter_version(path):
    try:
        with open(os.path.join(path, "SKILL.md"), encoding="utf-8", errors="replace") as f:
            head = f.read(2000)
    except OSError:
        return None
    m = re.search(r"^version:\s*['\"]?([\w.\-]+)", head, re.M)
    return m.group(1) if m else None


def _excluded(rel, exclude):
    return any(rel == x or rel.startswith(x.rstrip("/") + "/") for x in exclude)


def same_tree(a, b, exclude=()):
    """Одинаковы ли две папки скилла (без .git, кэша питона и путей exclude)."""
    def files(root):
        out = {}
        for d, dirs, names in os.walk(root):
            dirs[:] = [x for x in dirs if x not in SKIP and not _excluded(os.path.relpath(os.path.join(d, x), root), exclude)]
            for n in names:
                p = os.path.join(d, n)
                rel = os.path.relpath(p, root)
                if n in SKIP or n.endswith(".pyc") or _excluded(rel, exclude):
                    continue
                out[rel] = p
        return out
    fa, fb = files(a), files(b)
    if fa.keys() != fb.keys():
        return False
    for rel, p in fa.items():
        with open(p, "rb") as x, open(fb[rel], "rb") as y:
            if x.read() != y.read():
                return False
    return True


def in_git(path):
    d = os.path.dirname(os.path.realpath(path)) or "/"
    while not os.path.isdir(d):
        d = os.path.dirname(d)
    code, out = _git(["rev-parse", "--show-toplevel"], d)
    return out if code == 0 else None


def skill_sources(data):
    """skills.json в папке данных: [{"id", "repo", "subdir"?, "match"?, "dest", "exclude"?}]. match - шаблон папок
    скиллов в subdir клона (каждая ставится в dest/<папка>); без match subdir - сам скилл, dest - его папка; exclude -
    пути внутри скилла, которые не ставятся и не сравниваются."""
    got = _json(os.path.join(data, "skills.json"))
    return [s for s in got if isinstance(s, dict) and s.get("id") and s.get("repo") and s.get("dest")] \
        if isinstance(got, list) else []


def _clone(path, url, env, fetch):
    if not os.path.isdir(os.path.join(path, ".git")):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        code, _ = _git(["clone", "-q", "--depth", "1", url, path], None, env)
        return code == 0
    if fetch:
        code, _ = _git(["fetch", "-q", "--depth", "1", "origin", "HEAD"], path, env)
        if code == 0:
            _git(["reset", "-q", "--hard", "FETCH_HEAD"], path, env)
    return True


def pairs(src, clone):
    """[(имя, папка в клоне, папка установки)] источника скиллов."""
    base = os.path.join(clone, src.get("subdir") or "")
    dest = os.path.expanduser(src["dest"])
    if src.get("match"):
        names = sorted(n for n in os.listdir(base) if fnmatch.fnmatch(n, src["match"])
                       and os.path.isfile(os.path.join(base, n, "SKILL.md"))) if os.path.isdir(base) else []
        return [(n, os.path.join(base, n), os.path.join(dest, n)) for n in names]
    return [(os.path.basename(dest), base, dest)]


def skills(data, env=None, fetch=True):
    rows = []
    for src in skill_sources(data):
        clone = os.path.join(data, "skills", src["id"])
        ok = _clone(clone, src["repo"], env, fetch)
        items = pairs(src, clone) if ok else []
        ex = src.get("exclude") or ()
        changed = [(n, a, b) for n, a, b in items if not os.path.isdir(b) or not same_tree(a, b, ex)]
        have = sorted({v for _, _, b in items if (v := frontmatter_version(b))})
        new = sorted({v for _, a, _ in items if (v := frontmatter_version(a))})
        added = [n for n, _, b in changed if not os.path.isdir(b)]
        dest = os.path.expanduser(src["dest"])
        row = {"id": f"skill:{src['id']}", "kind": "skill", "name": src.get("name") or src["id"],
               "count": len(items), "have": ", ".join(have) or None, "new": ", ".join(new) or None,
               "added": added, "state": "unknown" if not ok else ("newer" if changed else "latest"),
               "action": "handoff" if in_git(os.path.join(dest, "x")) else "update",
               "repo": src["repo"]}
        if row["state"] == "newer" and (not row["new"] or row["have"] == row["new"]):
            code, out = _git(["log", "-1", "--format=%h %cs"], clone, env)
            row["new"] = (out if code == 0 else None) or row["new"]
        rows.append(row)
    return rows


def _ignore(root, exclude):
    def skip(d, names):
        return [n for n in names if n in SKIP or n.endswith(".pyc")
                or _excluded(os.path.relpath(os.path.join(d, n), root), exclude)]
    return skip


def update_skill(data, src, env=None):
    """Ставит скиллы источника из клона; прежние папки - архивом в data/backups. -> (ok, текст)."""
    clone = os.path.join(data, "skills", src["id"])
    if not _clone(clone, src["repo"], env, True):
        return False, "не скачался источник"
    ex = src.get("exclude") or ()
    items = [(n, a, b) for n, a, b in pairs(src, clone) if not os.path.isdir(b) or not same_tree(a, b, ex)]
    if not items:
        return True, "уже последняя"
    os.makedirs(os.path.join(data, "backups"), exist_ok=True)
    arch = os.path.join(data, "backups", f"{src['id']}-{time.strftime('%Y%m%d-%H%M%S')}.tgz")
    with tarfile.open(arch, "w:gz") as t:
        for n, _, b in items:
            if os.path.isdir(b):
                t.add(b, arcname=n)
    for n, a, b in items:
        tmp = b + ".new"
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(a, tmp, ignore=_ignore(a, ex))
        if os.path.isdir(b):
            shutil.rmtree(b)
        os.replace(tmp, b)
    return True, f"обновлено: {', '.join(n for n, _, _ in items)}; прежние - {arch}"


# --- MCP -----------------------------------------------------------------------------------------------------------

def mcp_servers(home, cfg_path, env=os.environ):
    """{имя: config} из каталога хаба (hub.json mcp) и профиля Claude (.claude.json mcpServers); каталог хаба главнее."""
    out = {}
    base = env.get("CLAUDE_CONFIG_DIR") or env.get("HOME") or "~"
    prof = _json(os.path.join(os.path.expanduser(base), ".claude.json")) or {}
    for k, v in (prof.get("mcpServers") or {}).items():
        if isinstance(v, dict):
            out[k] = v
    for k, v in ((_json(cfg_path) or {}).get("mcp") or {}).items():
        s = v.get("server") if isinstance(v, dict) else None
        if isinstance(s, dict):
            out[k] = s
    return out


def npx_spec(server):
    cmd, args = server.get("command") or "", server.get("args") or []
    if os.path.basename(cmd) != "npx":
        return None
    spec = next((a for a in args if isinstance(a, str) and not a.startswith("-")), None)
    if not spec:
        return None
    m = re.fullmatch(r"(@?[^@\s]+)(?:@(\S+))?", spec)
    return (m.group(1), m.group(2)) if m else None


def npx_cached(name, home=None):
    vs = []
    for f in glob.glob(os.path.join(home or os.path.expanduser("~"), ".npm", "_npx", "*", "node_modules", name,
                                    "package.json")):
        v = (_json(f) or {}).get("version")
        if isinstance(v, str):
            vs.append(v)
    return max(vs, key=_vkey) if vs else None


def _vkey(v):
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.\-+]", v))


def npm_latest(name, fetch=None):
    try:
        if fetch:
            got = fetch(name)
        else:
            with urllib.request.urlopen(REGISTRY.format(name.replace("/", "%2F")), timeout=15) as r:
                got = json.load(r)
        return got.get("version"), bool(got.get("deprecated"))
    except (OSError, ValueError, AttributeError):
        return None, False


def git_root(server):
    for p in [server.get("command") or "", *(server.get("args") or [])]:
        if isinstance(p, str) and p.startswith("/") and os.path.exists(p):
            top = in_git(p)
            if top and top.startswith(os.path.expanduser("~")):
                return top
    return None


def mcps(home, cfg_path, env=os.environ, fetch=True, registry=None):
    rows = []
    for name, s in sorted(mcp_servers(home, cfg_path, env).items()):
        spec = npx_spec(s)
        if spec:
            pkg, pin = spec
            have = npx_cached(pkg, env.get("HOME"))
            latest, deprecated = npm_latest(pkg, registry) if fetch or registry else (None, False)
            pinned = pin not in (None, "latest")
            row = {"id": f"mcp:{name}", "kind": "mcp", "name": name, "source": f"npm {pkg}", "pkg": pkg,
                   "have": have, "new": latest, "action": "update"}
            if deprecated:
                row["state"] = "deprecated"
            elif not latest or not have:
                row["state"] = "unknown"
            elif _vkey(latest) > _vkey(have):
                row["state"] = "pinned" if pinned else "newer"
            else:
                row["state"] = "latest"
            rows.append(row)
            continue
        top = git_root(s)
        if top:
            if fetch:
                _git(["fetch", "-q"], top, env)
            have = _git(["rev-parse", "--short", "HEAD"], top, env)[1]
            code, behind = _git(["rev-list", "--count", "HEAD..@{u}"], top, env)
            new = _git(["rev-parse", "--short", "@{u}"], top, env)[1] if code == 0 else None
            dirty = bool(_git(["status", "--porcelain", "--untracked-files=no"], top, env)[1])
            state = "unknown" if code else ("newer" if behind.isdigit() and int(behind) else "latest")
            if state == "newer" and dirty:
                state = "dirty"
            rows.append({"id": f"mcp:{name}", "kind": "mcp", "name": name, "source": "git",
                         "repo": top, "have": have, "new": new, "state": state, "action": "update"})
    return rows


def mcp_commands(row):
    if row["source"].startswith("npm "):
        return [(["npm", "exec", "--yes", f"--package={row['pkg']}@{row['new']}", "--", "node", "-e", "0"], None)]
    cmds = [(["git", "pull", "--ff-only", "-q"], row["repo"])]
    pkg = _json(os.path.join(row["repo"], "package.json"))
    if isinstance(pkg, dict) and (pkg.get("scripts") or {}).get("build"):
        cmds += [(["npm", "install", "--no-audit", "--no-fund"], row["repo"]), (["npm", "run", "build"], row["repo"])]
    return cmds


def collect(home, data, cfg_path, env=os.environ, fetch=True):
    out = []
    for part in (lambda: plugins(home, data, env, fetch), lambda: skills(data, env, fetch),
                 lambda: mcps(home, cfg_path, env, fetch)):
        try:
            out += part()
        except Exception as e:   # одна часть не роняет остальные
            out.append({"id": f"error:{len(out)}", "kind": "error", "name": repr(e)[:200], "state": "unknown"})
    return out
