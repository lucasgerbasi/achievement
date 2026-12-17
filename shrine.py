#!/usr/bin/env python3
"""
Shrine - personal gamer profile generator. Python 3.8+, standard library only.

  python shrine.py init       create profile.json (edit it by hand or in the app)
  python shrine.py inspect    show what's inside lymalink_database + asset folders
  python shrine.py games      list games with the keys you use in profile.json
  python shrine.py build      generate the static site into output_dir
  python shrine.py serve      open the Studio (live preview + editor) at http://localhost:8000
  python shrine.py export     build ONE self-contained shrine_export.html (images embedded)
  python shrine.py update     build + commit + push to GitHub Pages (same as publish; this is what update.bat runs)
  python shrine.py setup URL  one-time: turn this folder into a git repo that pushes to URL
"""
import base64, hashlib, html, http.server, json, mimetypes, os, re
import copy, shutil, sqlite3, subprocess, sys, tempfile, threading, time, urllib.parse, urllib.request
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "profile.json"
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"}
VIDEO_EXT = {".webm", ".mp4", ".ogv", ".mov", ".m4v"}
esc = html.escape

DEFAULT = {
    "lymalink_dir": "%APPDATA%/Lymalink",
    "output_dir": "docs",
    "profile": {"name": "Your Name", "title": "Gamer", "bio": "", "avatar": "", "links": [],
                "frame": {"style": "spin", "shape": "circle", "color": "", "image": ""}},
    "theme": {"background": "#0a0a0b", "card": "#111113", "text": "#f2f2f2", "muted": "#8a8a90", "accent": "#ffffff",
              "wallpaper": "", "wallpaper_dim": 65, "page_opacity": 0, "music": "",
              "font": "system-ui, -apple-system, 'Segoe UI', sans-serif", "radius": 4, "width": 1160, "scale": "auto", "font_name": "", "border_width": 1, "border_color": "", "shadow": "none", "bg_style": "solid"},
    "stat_overrides": {},
    "favorites": [],
    "favorites_config": {"title": "Favorite Games", "columns": 5, "max": 0, "crown_index": 0},
    "section_titles": {},
    "widget_config": {"recent_count": 5, "trophy_count": 30},
    "currently_playing": {"game": "", "note": ""},
    "showcase_achievements": [],
    "custom_achievements": [],
    "custom_games": [],
    "overrides": {},
    "setup": {"photo": "", "items": []},
    "widgets": [],
    "reviews": [],
    "lists": [],
    "layout": {"main": [], "side": [], "hidden": []},
    "site": {"url": "", "cname": "", "lang": "en", "noindex": False, "footer": True, "localize_images": True, "self_host_fonts": True},
    "db_mapping": {},
}


def is_video_path(p):
    if not p:
        return False
    s = str(p).strip().lower()
    if s.startswith("data:"):
        return s.startswith("data:video/")
    if s.startswith(("http://", "https://")):
        s = s.split("?")[0].split("#")[0]
    return Path(s).suffix in VIDEO_EXT


def merge(base, new):
    out = dict(base)
    for k, v in new.items():
        out[k] = merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load_cfg():
    if not CONFIG.exists():
        init()
    try:
        return merge(DEFAULT, json.loads(CONFIG.read_text(encoding="utf-8")))
    except ValueError as e:
        sys.exit(f"profile.json has a typo ({e}).\nFix it, or copy a recent file from the 'backups' folder over it, then run this again.")


def backup_cfg():
    """Keep rolling copies of profile.json (one every 2+ minutes while editing, newest 30)."""
    if not CONFIG.exists():
        return
    d = HERE / "backups"
    d.mkdir(exist_ok=True)
    fs = sorted(d.glob("profile-*.json"))
    if fs and time.time() - fs[-1].stat().st_mtime < 120:
        return
    shutil.copy2(CONFIG, d / f"profile-{datetime.now():%Y%m%d-%H%M%S}.json")
    for old in sorted(d.glob("profile-*.json"))[:-30]:
        old.unlink()


def save_cfg(new_cfg):
    backup_cfg()
    merged = merge(DEFAULT, new_cfg)
    CONFIG.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    return merged


def init():
    if CONFIG.exists():
        print("profile.json already exists, leaving it alone.")
        return
    CONFIG.write_text(json.dumps(DEFAULT, indent=2), encoding="utf-8")
    print(f"Created {CONFIG}. Edit it, then run: python shrine.py serve")


def lyma_dir(cfg):
    return Path(os.path.expandvars(cfg["lymalink_dir"]))


def pick(cols, names):
    low = {c.lower(): c for c in cols}
    return next((low[n] for n in names if n in low), None)


def norm_key(s):
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def open_db(cfg):
    d = lyma_dir(cfg)
    found = [p for p in d.rglob("lymalink_database*") if not p.name.endswith(("-wal", "-shm", "-journal"))]
    if not found:
        sys.exit(f"No lymalink_database found under {d}. Set lymalink_dir in profile.json.")
    src, tmp = found[0], Path(tempfile.mkdtemp())
    for suf in ("", "-wal", "-shm"):
        s = Path(str(src) + suf)
        if s.exists():
            shutil.copy2(s, tmp / s.name)
    con = sqlite3.connect(str(tmp / src.name))
    con.row_factory = sqlite3.Row
    return con


def schema(con):
    out = {}
    for (t,) in con.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'"):
        out[t] = [r[1] for r in con.execute(f'pragma table_info("{t}")')]
    return out


def truthy(v):
    return v is not None and str(v).strip().lower() not in ("", "0", "false", "none", "null")


def ts(v):
    if not truthy(v):
        return 0
    try:
        f = float(v)
        if f <= 0:
            return 0
        return f / 1000 if f > 1e11 else f
    except (TypeError, ValueError):
        try:
            return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
        except Exception:
            return 0


def fmt_date(v):
    t = ts(v)
    if t <= 0:
        return ""
    try:
        return datetime.fromtimestamp(t).strftime("%b %d, %Y")
    except Exception:
        return ""


def parse_num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


GRAY_MARK = ("_gray", "-gray", "_grey", "-grey", "gray", "grey", "_locked", "-locked", "locked", "_bw")


def strip_gray(stem):
    s = stem.lower()
    for m in GRAY_MARK:
        if m in s:
            return s.replace(m, "").strip("_-")
    return s


def resolve_icon(raw_icon, ach_id, ach_name, icon_files, game_base):
    def fix(p):
        stem = Path(p).stem
        if strip_gray(stem) != stem.lower():
            col = icon_files["exact"].get(strip_gray(stem))
            if col:
                return str(col)
        return str(p)

    if raw_icon:
        s = str(raw_icon).strip()
        if s.startswith(("http://", "https://", "data:")):
            return s
        p = Path(s)
        if p.is_file():
            return fix(p)
        if game_base and (game_base / s).is_file():
            return fix(game_base / s)
    cands = [(str(c).lower(), norm_key(c)) for c in (Path(raw_icon).stem if raw_icon else "", ach_id, ach_name) if c]
    for low_c, _ in cands:
        if low_c in icon_files["exact"]:
            return fix(icon_files["exact"][low_c])
    for _, norm_c in cands:
        if norm_c and norm_c in icon_files["norm"]:
            return fix(icon_files["norm"][norm_c])
    for _, norm_c in cands:
        if norm_c and len(norm_c) >= 3:
            for stem_norm, path in icon_files["norm"].items():
                if stem_norm.startswith(norm_c) or norm_c.startswith(stem_norm):
                    return fix(path)
    return ""


GAMES_LOCK, BUILD_LOCK = threading.RLock(), threading.RLock()
_GC = {"stamp": None, "games": None}
USED, _HC = set(), {}


def _fhash(f):
    st = f.stat()
    k = (str(f), st.st_mtime_ns, st.st_size)
    if k not in _HC:
        _HC[k] = hashlib.md5(f.read_bytes()).hexdigest()[:12]
    return _HC[k]


def _games_stamp(cfg):
    d = lyma_dir(cfg)
    fs = list(d.glob("lymalink_database*")) + list(d.glob("*/lymalink_database*"))
    parts = [json.dumps(cfg.get("db_mapping") or {}, sort_keys=True)]
    for f in sorted(fs):
        try:
            parts.append(f"{f.name}:{f.stat().st_mtime_ns}:{f.stat().st_size}")
        except OSError:
            pass
    return "|".join(parts)


def load_games(cfg, force=False):
    """Cached: only re-reads Lymalink when its database file changed (or force=True)."""
    with GAMES_LOCK:
        stamp = _games_stamp(cfg)
        if force or _GC["stamp"] != stamp or _GC["games"] is None:
            _GC["games"], _GC["stamp"] = _load_games_uncached(cfg), stamp
        return copy.deepcopy(_GC["games"])


def _load_games_uncached(cfg):
    con, m, d = open_db(cfg), cfg["db_mapping"], lyma_dir(cfg)
    T = schema(con)
    game_tables = [m["games_table"]] if m.get("games_table") else [
        t for t in T if "game" in t.lower() and "achiev" not in t.lower()
    ]
    ach_tables = [m["achievements_table"]] if m.get("achievements_table") else [
        t for t in T if "achiev" in t.lower()
    ]
    if not game_tables:
        sys.exit("Couldn't find any games table. Run `python shrine.py inspect` and set db_mapping.")

    games = {}
    for gt in game_tables:
        gc = T[gt]
        col = lambda k, names: m.get(k) or pick(gc, names)
        c_id = col("game_id", ["id", "appid", "app_id", "steam_appid", "steamid"])
        c_title = col("game_title", ["game_name", "name", "title"])
        c_time = col("game_playtime", ["total_seconds_played", "playtime_forever", "playtime",
                                       "play_time", "playtime_minutes", "minutes_played", "hours"])
        c_src = col("game_source", ["emulator_type", "source", "platform", "type", "store"])
        c_last = col("game_last_played", ["last_played_date", "last_played", "rtime_last_played",
                                          "last_played_at", "lastplayed"])
        default_src = "Emulator" if "emu" in gt.lower() else "Steam"

        for r in con.execute(f'select * from "{gt}"'):
            r = dict(r)
            gid = r.get(c_id) if c_id else None
            if not truthy(gid) and not truthy(r.get(c_title)):
                continue
            title = str(r.get(c_title) or gid)
            raw_time = parse_num(r.get(c_time))
            if m.get("playtime_unit") == "hours":
                hours = raw_time
            elif m.get("playtime_unit") == "minutes":
                hours = raw_time / 60.0
            elif c_time and "second" in c_time.lower():
                hours = raw_time / 3600.0
            else:
                hours = raw_time / 60.0

            key = str(gid if truthy(gid) else title)
            raw_src = str(r.get(c_src) or "").strip()
            src_label = raw_src if truthy(raw_src) else default_src
            last_val = r.get(c_last) if truthy(r.get(c_last)) else None

            if key not in games:
                games[key] = {
                    "key": key,
                    "appid": gid,
                    "title": title,
                    "source": src_label,
                    "hours": round(hours, 1),
                    "last": last_val,
                    "ach": [],
                    "cover": "",
                }
            else:
                if hours > games[key]["hours"]:
                    games[key]["hours"] = round(hours, 1)
                if ts(last_val) > ts(games[key]["last"]):
                    games[key]["last"] = last_val

    raw_ach_by_game = {k: [] for k in games}
    for at in ach_tables:
        ac = T[at]
        a = lambda k, names: m.get(k) or pick(ac, names)
        a_game = a("ach_game_id", ["id", "appid", "app_id", "game_id", "gameid"])
        a_name = a("ach_name", ["achievement_name", "display_name", "displayname", "name", "title"])
        a_key = a("ach_key", ["achievement_key", "api_name", "apiname", "achievement_id", "key", "id", "name"])
        a_desc = a("ach_desc", ["achievement_description", "description", "desc"])
        a_un = a("ach_unlocked", ["unlocked", "achieved", "is_unlocked", "earned"])
        a_time = a("ach_time", ["date_unlocked", "unlock_time", "unlocktime", "unlocked_at", "achieved_at"])
        a_icon = m.get("ach_icon") or next((c for c in ac if "icon" in c.lower() and not any(k in c.lower() for k in ("gray", "grey", "lock", "bw"))), None) or pick(ac, ["icon_path", "icon_name", "image"])

        for r in con.execute(f'select * from "{at}"'):
            r = dict(r)
            gkey = str(r.get(a_game)) if a_game else ""
            if gkey not in raw_ach_by_game:
                continue
            unlock_ts = r.get(a_time) if a_time and truthy(r.get(a_time)) and ts(r.get(a_time)) > 0 else None
            un = truthy(r.get(a_un)) if a_un else (unlock_ts is not None)
            raw_ach_by_game[gkey].append({
                "name": str(r.get(a_name) or r.get(a_key) or "?"),
                "desc": str(r.get(a_desc) or ""),
                "unlocked": un,
                "time": unlock_ts if un else None,
                "icon": str(r.get(a_icon) or ""),
                "id": str(r.get(a_key) or ""),
            })

    for g in games.values():
        game_base = None
        icon_files = {"exact": {}, "norm": {}}
        for src in ("Steam", "Emulator"):
            base = d / src / str(g["appid"])
            if not base.is_dir():
                continue
            if game_base is None:
                game_base = base
            covers_dir = base / "covers"
            if covers_dir.is_dir():
                covers = sorted(p for p in covers_dir.rglob("*") if p.is_file() and p.suffix.lower() in IMG_EXT)
                if covers and not g["cover"]:
                    g["cover"] = str(covers[0])
            icons_dir = base / "icons"
            if icons_dir.is_dir():
                for p in sorted(icons_dir.rglob("*")):
                    if p.is_file() and p.suffix.lower() in IMG_EXT:
                        icon_files["exact"].setdefault(p.stem.lower(), p)
                        nk = norm_key(p.stem)
                        if nk:
                            icon_files["norm"].setdefault(nk, p)

        for x in raw_ach_by_game.get(g["key"], []):
            x["icon_path"] = resolve_icon(x["icon"], x["id"], x["name"], icon_files, game_base)
            g["ach"].append(x)

    return games


def finalize(cfg, games):
    for k, v in cfg["custom_games"] and [(f"custom:{c['title']}", c) for c in cfg["custom_games"]] or []:
        games[k] = {
            "key": k,
            "appid": None,
            "title": v["title"],
            "source": v.get("source", ""),
            "hours": v.get("hours", 0),
            "last": None,
            "cover": v.get("cover", ""),
            "ach": [{
                "name": a["name"],
                "desc": a.get("desc", ""),
                "unlocked": True,
                "time": None,
                "icon_path": a.get("icon", ""),
            } for a in v.get("achievements", [])],
            "done": v.get("completed", False),
        }
        for f in ("cover_x", "cover_y"):
            if f in v:
                games[k][f] = v[f]
    for k, g in games.items():
        o = cfg["overrides"].get(k) or cfg["overrides"].get(g["title"]) or {}
        g.update({f: o[f] for f in ("title", "hours", "source", "cover", "cover_x", "cover_y") if f in o})
        g["tot"] = len(g["ach"])
        g["un"] = sum(1 for x in g["ach"] if x["unlocked"])
        g["done"] = o.get("completed", g.get("done", g["tot"] > 0 and g["un"] == g["tot"]))
    return games


def find(games, ref):
    ref = str(ref).strip().lower()
    clean = ref[7:] if ref.startswith("custom:") else ref
    return next((g for k, g in games.items()
                 if k.lower() == ref or g["title"].lower() == ref or g["title"].lower() == clean), None)


CSS = """
*{box-sizing:border-box}
html{scroll-behavior:smooth}
[hidden]{display:none!important}
body{margin:0;color:var(--text);font-family:var(--font);line-height:1.45;font-size:12px;-webkit-font-smoothing:antialiased;background:var(--bg)}
body.wp{background-image:var(--wp-ov,linear-gradient(rgba(0,0,0,.45),rgba(0,0,0,.7))),var(--wp);background-size:cover;background-attachment:fixed;background-position:center}
body.wp .page{background:var(--page-bg,var(--bg))}
body.wpv{background:transparent}
body.wpv .page{background:var(--page-bg,transparent)}
.wpbg{position:fixed;inset:0;z-index:-1;overflow:hidden;pointer-events:none;background:#000}
.wpbg video,.wpbg img{position:absolute;top:50%;left:50%;min-width:100%;min-height:100%;width:auto;height:auto;
  transform:translate(-50%,-50%);object-fit:cover;display:block}
.wpbg-ov{position:absolute;inset:0;background:var(--wp-ov,linear-gradient(rgba(0,0,0,.55),rgba(0,0,0,.85)))}
a{color:inherit;text-decoration:none}
button{font:inherit;color:inherit;cursor:pointer}
.page{max-width:var(--w);margin:0 auto;padding:62px 36px 100px;background:var(--bg);min-height:calc(100vh / var(--zoom,1));zoom:var(--zoom,1)}
h1,h2,h3{margin:0}
h2{font-size:12px;font-weight:700;margin:0 0 14px;letter-spacing:.01em}
.muted{color:var(--muted);font-size:11px}
@keyframes fade{from{opacity:0}}
@keyframes up{from{opacity:0;transform:translateY(14px) scale(.97)}}
@keyframes spin{to{transform:rotate(360deg)}}
@keyframes glow{0%,100%{filter:drop-shadow(0 0 2px rgba(255,255,255,.35))}50%{filter:drop-shadow(0 0 8px rgba(255,255,255,.95))}}
@keyframes ring{0%,100%{box-shadow:0 0 10px rgba(255,255,255,.1)}50%{box-shadow:0 0 24px rgba(255,255,255,.3)}}
@keyframes fill{from{transform:scaleX(0)}}
@keyframes ul{from{transform:scaleX(0)}}
@keyframes flash{0%,100%{background:transparent}50%{background:rgba(124,156,255,.15)}}
.js .rv-on:not(.in){opacity:0;transform:translateY(14px)}
.rv-on{transition:opacity .7s ease,transform .7s cubic-bezier(.2,.7,.2,1)}
.panel{animation:fade .4s ease}
.hd{display:flex;align-items:center;justify-content:space-between;gap:24px;flex-wrap:wrap}
.who{display:flex;align-items:center;gap:16px;min-width:0}
@property --a{syntax:"<angle>";inherits:false;initial-value:0deg}
@keyframes spinA{to{--a:360deg}}
@keyframes pulseF{0%,100%{box-shadow:0 0 6px var(--fcc)}50%{box-shadow:0 0 22px var(--fcc)}}
.avw{--fcc:var(--fc,var(--text));position:relative;flex:none;margin:7px;border-radius:50%}
.avw.s-rounded{border-radius:24%}.avw.s-square{border-radius:4px}
.avw::before,.avw::after{content:"";position:absolute;inset:-4px;border-radius:inherit;padding:2px;pointer-events:none;-webkit-mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);-webkit-mask-composite:xor;mask-composite:exclude}
.avw::before{background:conic-gradient(from var(--a),var(--fcc),transparent 45%,var(--fcc));animation:spinA 8s linear infinite}
.avw::after{display:none}
.avw.f-solid::before{background:var(--fcc);animation:none}
.avw.f-glow::before{background:var(--fcc);animation:none}.avw.f-glow{animation:pulseF 3s ease-in-out infinite}
.avw.f-rainbow::before{background:conic-gradient(from var(--a),#ff5f6d,#ffc371,#7bed9f,#70a1ff,#a29bfe,#ff5f6d);animation:spinA 5s linear infinite}
.avw.f-dual::after{display:block;inset:-9px;background:conic-gradient(from var(--a),var(--fcc),transparent 40%,var(--fcc));animation:spinA 12s linear infinite reverse}
.avw.f-none::before,.avw.f-none::after,.avw.f-image::before{display:none}
.frame-img{position:absolute;inset:-22%;width:144%;height:144%;max-width:none;object-fit:contain;pointer-events:none;z-index:2}
.av{width:80px;height:80px;border-radius:inherit;object-fit:cover;background:#000;display:block}
.av.ph-av{display:flex;align-items:center;justify-content:center;font-size:1.8rem;font-weight:800}
h1{font-size:20px;font-weight:700;display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.badge{font-size:9.5px;font-weight:600;padding:2px 8px;border-radius:3px;color:var(--accent);background:color-mix(in srgb,var(--accent) 12%,transparent);border:1px solid color-mix(in srgb,var(--accent) 28%,transparent)}
.links{display:flex;gap:12px;flex-wrap:wrap;color:var(--muted);margin-top:7px;font-size:11px}
.links a:hover{color:var(--text)}
.hs{display:flex}
.hs div{padding:0 16px;text-align:center;border-left:1px solid var(--line)}.hs div:first-child{border:0}.hs div:last-child{padding-right:0}
.hs b,.ov3 b{display:block;font-size:17px;font-weight:700;font-variant-numeric:tabular-nums;line-height:1.2}
.hs span,.ov3 span{font-size:10px;color:var(--muted)}
.tabs{display:flex;justify-content:center;border:1px solid var(--line);height:34px;margin-top:24px;overflow-x:auto;scrollbar-width:none}
.tabs::-webkit-scrollbar{display:none}
.tabs button{background:none;border:0;padding:0 13px;color:var(--muted);font-weight:500;font-size:11.5px;position:relative;transition:color .2s;white-space:nowrap;flex:none}
.tabs button:hover,.tabs button.on{color:var(--text)}
.tabs button.on::after{content:"";position:absolute;left:9px;right:9px;bottom:-1px;height:2px;background:var(--text);animation:ul .3s ease}
.tabs sup{font-size:8.5px;margin-left:3px;color:var(--muted)}
.two{display:grid;grid-template-columns:minmax(0,1fr) 200px;gap:50px;margin-top:24px;align-items:start}.two.one{grid-template-columns:1fr}
section{margin-bottom:26px}
.prose{white-space:pre-wrap;word-break:break-word;color:#cfcfd4;font-size:12px}.prose a{text-decoration:underline}
.g5,.g6{display:grid;gap:12px}
.g5{grid-template-columns:repeat(var(--cols,5),minmax(0,1fr))}.g6{grid-template-columns:repeat(6,minmax(0,1fr));gap:18px 12px}
.sb .g5{grid-template-columns:repeat(2,minmax(0,1fr))}
.g5.pt{padding-top:10px}
.gw{position:relative;min-width:0;animation:up .6s cubic-bezier(.2,.7,.2,1) both}
.g5 .gw:nth-child(2){animation-delay:.07s}.g5 .gw:nth-child(3){animation-delay:.14s}.g5 .gw:nth-child(4){animation-delay:.21s}
.g5 .gw:nth-child(5){animation-delay:.28s}.g6 .gw:nth-child(n+7){animation-delay:.3s}
.gc{position:relative;aspect-ratio:3/4;background:#000;border:var(--bw,1px) solid var(--bd,color-mix(in srgb,var(--text) 16%,transparent));border-radius:var(--r);overflow:hidden;
transition:transform .3s cubic-bezier(.2,.7,.2,1),box-shadow .3s,border-color .3s}
.gc.sq{aspect-ratio:1}
.gc img{width:100%;height:100%;object-fit:cover;display:block;transition:transform .6s cubic-bezier(.2,.7,.2,1)}
.gc::after{content:"";position:absolute;inset:0;pointer-events:none;background:linear-gradient(115deg,transparent 35%,rgba(255,255,255,.18) 50%,transparent 65%);transform:translateX(-130%);transition:transform .8s}
.gw:hover .gc{transform:translateY(-6px) scale(1.03);box-shadow:0 18px 40px rgba(0,0,0,.75);border-color:rgba(255,255,255,.5);z-index:3}
.gw:hover .gc img{transform:scale(1.06)}.gw:hover .gc::after{transform:translateX(130%)}
.gc.crown{border:2px solid var(--text);margin:-2px;animation:ring 3s ease-in-out infinite}
.crown-ic{position:absolute;top:-18px;left:50%;transform:translateX(-50%);width:17px;height:17px;fill:var(--text);
z-index:5;animation:glow 2.8s ease-in-out infinite;transition:transform .3s cubic-bezier(.2,.7,.2,1);pointer-events:none}
.gw:hover .crown-ic{transform:translateX(-50%) translateY(-3px) scale(1.15)}
.ph{width:100%;height:100%;display:flex;align-items:center;justify-content:center;text-align:center;padding:10px;color:#8a8a90;font-weight:600;background:linear-gradient(160deg,#16161a,#08080a)}
.ov,.cap{position:absolute;left:0;right:0;bottom:0;padding:28px 8px 7px;background:linear-gradient(transparent,rgba(0,0,0,.92));z-index:2;opacity:0;transform:translateY(8px);transition:opacity .25s,transform .25s;color:#fff}
.ov{display:flex;justify-content:space-between;gap:6px;font-size:10.5px;font-weight:600}.ov span{display:flex;align-items:center;gap:4px}
.gw:hover .ov,.gw:hover .cap{opacity:1;transform:none}
.cap b{display:block;font-size:12px}.cap span{font-size:10.5px;color:#c4c4ca}
.ic{width:11px;height:11px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;vertical-align:-2px}
.ok{color:var(--good)}
.edit{position:absolute;top:6px;right:6px;z-index:6;width:24px;height:24px;border-radius:50%;border:0;background:#fff;color:#000;opacity:0;transition:opacity .2s}
.gw:hover .edit{opacity:1}
.dt{text-align:center;color:var(--muted);font-size:10.5px;padding-top:6px}
.nm{padding-top:7px;font-size:11.5px;font-weight:600;line-height:1.25}

.car{position:relative}
.tps{overflow:hidden;padding:8px 0 6px}
.tps-track{display:flex;width:max-content;will-change:transform}
.tp{flex:none;width:54px;height:54px;margin-right:6px;border:var(--bw,1px) solid var(--bd,color-mix(in srgb,var(--text) 16%,transparent));border-radius:5px;background:#000;overflow:hidden;display:flex;align-items:center;justify-content:center;color:var(--muted);position:relative;
transition:transform .25s cubic-bezier(.2,.7,.2,1),box-shadow .25s,border-color .25s}
.tp:hover{transform:translateY(-4px) scale(1.12);box-shadow:0 10px 24px rgba(0,0,0,.7);border-color:rgba(255,255,255,.55);z-index:3}
.tp img{width:100%;height:100%;object-fit:cover;pointer-events:none;-webkit-user-drag:none}
.tt{position:fixed;top:0;left:0;background:#000;color:#fff;padding:6px 10px;border-radius:6px;font-size:11px;pointer-events:none;opacity:0;transition:opacity .12s;white-space:nowrap;border:1px solid rgba(255,255,255,.22);z-index:9999;box-shadow:0 8px 24px rgba(0,0,0,.55);max-width:280px}
.tt.on{opacity:1}
.tt b{display:block;font-weight:700;font-size:11.5px;color:#fff;overflow:hidden;text-overflow:ellipsis}
.tt-g{color:#8a8a90;font-size:10px;margin-top:2px;overflow:hidden;text-overflow:ellipsis}

.achs{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:10px;margin-top:24px}
.a{display:flex;gap:11px;align-items:center;padding:9px;min-height:66px;border:1px solid var(--line);border-radius:6px;transition:transform .2s,background .2s,border-color .2s;animation:up .5s both}
.a:hover{transform:translateY(-3px);background:rgba(255,255,255,.05);border-color:rgba(255,255,255,.3)}
.a img,.a .ai{width:48px;height:48px;border-radius:4px;object-fit:cover;flex:none;background:#000;display:flex;align-items:center;justify-content:center}
.a b{display:block;line-height:1.25}
.ach-group-h{font-size:12px;font-weight:700;margin:22px 0 10px;padding-bottom:7px;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;align-items:baseline;gap:8px;color:var(--text)}
.ach-group-h:first-child{margin-top:0}
.ach-group-h .muted{font-weight:400;font-size:10.5px;letter-spacing:0;text-transform:none}
.ach-group-h + .achs{margin-top:0}
.tools{display:flex;gap:10px;margin:24px 0 18px}
.tools input{flex:1}
.setimg{width:100%;border:1px solid var(--line);border-radius:var(--r);display:block}
.rv{display:flex;gap:14px;padding:14px 0;border-top:1px solid var(--line)}
.rv img{width:72px;height:96px;object-fit:cover;flex:none}
.stars{letter-spacing:2px}.rv h4{margin:4px 0;font-size:13px}
.sb{padding:20px 0;border-bottom:1px solid var(--line)}.sb:first-child{padding-top:0}.sb h3{font-size:12px;font-weight:700;margin-bottom:13px}
.ov3{display:flex;margin-bottom:13px}.ov3 div{flex:1;text-align:center;border-left:1px solid var(--line)}.ov3 div:first-child{border:0}.ov3 b{font-size:15px}
.sbtn{display:block;width:100%;border:1px solid var(--line);background:none;padding:7px;font-size:10.5px;transition:background .2s}.sbtn:hover{background:rgba(255,255,255,.06)}
.cp{display:flex;gap:10px;align-items:center}.cp img{width:42px;height:56px;object-fit:cover;flex:none}
.cp b{font-size:12px;display:block;line-height:1.25}
.bar{height:2px;background:var(--line);margin-top:13px;overflow:hidden}
.bar i{display:block;height:100%;background:var(--text);transform-origin:left;animation:fill 1.4s cubic-bezier(.2,.7,.2,1) both .3s}
.su{padding:9px 0;border-bottom:1px solid var(--line)}.su:last-child{border:0}.su b{display:block;font-size:12px}
audio{position:fixed;bottom:14px;left:14px;max-width:300px;z-index:40}
.upl{display:flex;gap:6px}.upl input{flex:1;min-width:0}.upl .btn{white-space:nowrap}
.lrow{display:flex;gap:6px;align-items:center;justify-content:space-between;background:#161924;border:1px solid rgba(255,255,255,.09);border-radius:8px;padding:6px 8px;min-width:0}
.lrow select{flex:1;min-width:0}.acts{display:flex;gap:4px;flex:none}.acts .btn{padding:4px 8px}
.studio-drawer input:not([type=checkbox]):not([type=file]),.studio-drawer select,.studio-drawer textarea{background:#181b26;color:#f3f5fa;border:1px solid rgba(255,255,255,.14);border-radius:8px;padding:7px 9px;font:inherit;font-size:12.5px}
.studio-drawer .btn{cursor:pointer}
#customGamesSection.flash{animation:flash 1.4s ease}

.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;margin-top:24px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:14px 12px;text-align:center}
.kpi b{display:block;font-size:20px;font-weight:800;font-variant-numeric:tabular-nums;line-height:1.2}
.kpi span{font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
.stats-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px;margin-top:16px}
.stat-card{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:16px}
.stat-card h3{font-size:10.5px;font-weight:700;margin-bottom:14px;color:var(--muted);text-transform:uppercase;letter-spacing:.06em}
.hbar{margin-bottom:10px}.hbar:last-child{margin-bottom:0}
.hbar-label{display:flex;justify-content:space-between;font-size:11px;margin-bottom:5px;gap:12px}
.hbar-label span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hbar-track{height:6px;background:var(--line);border-radius:3px;overflow:hidden}
.hbar-track i{display:block;height:100%;background:var(--text);border-radius:3px;transform-origin:left;animation:fill 1s cubic-bezier(.2,.7,.2,1) both}
@media(max-width:700px){.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}}

.tier-list{display:flex;flex-direction:column;gap:6px;margin-top:8px}
.tier-row{display:flex;align-items:stretch;background:var(--card);border:1px solid var(--line);border-radius:var(--r);overflow:hidden}
.tier-label{display:flex;align-items:center;justify-content:center;min-width:64px;padding:0 12px;font-weight:800;font-size:15px;letter-spacing:.02em;
  background:var(--tier-c);color:#0a0a0b;border-right:1px solid var(--line);text-shadow:0 1px 0 rgba(255,255,255,.25)}
.tier-items{display:flex;flex-wrap:wrap;gap:6px;padding:8px;flex:1;min-height:64px;align-items:center}
.tier-tile{width:48px;height:48px;border-radius:4px;overflow:hidden;background:#000;border:1px solid var(--line);
  transition:transform .2s cubic-bezier(.2,.7,.2,1),box-shadow .2s,border-color .2s}
.tier-tile:hover{transform:translateY(-3px) scale(1.1);box-shadow:0 8px 20px rgba(0,0,0,.6);border-color:rgba(255,255,255,.55);z-index:2;position:relative}
.tier-tile img{width:100%;height:100%;object-fit:cover;display:block}
.rank-grid{gap:14px}
.rank-item{position:relative}
.rank-num{position:absolute;top:-8px;left:-8px;z-index:5;width:26px;height:26px;border-radius:50%;
  background:var(--text);color:var(--bg);display:flex;align-items:center;justify-content:center;
  font-weight:800;font-size:11px;border:2px solid var(--bg);font-variant-numeric:tabular-nums}

::-webkit-scrollbar{width:10px;height:10px}
::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{background:color-mix(in srgb,var(--text) 20%,transparent);border-radius:5px;border:2px solid transparent;background-clip:padding-box}
::-webkit-scrollbar-thumb:hover{background:color-mix(in srgb,var(--text) 38%,transparent);background-clip:padding-box}
::-webkit-scrollbar-corner{background:transparent}
html{scrollbar-color:color-mix(in srgb,var(--text) 20%,transparent) transparent;scrollbar-width:thin}

.page input:not([type=file]):not([type=checkbox]):not([type=radio]):not([type=range]),
.page textarea{background:rgba(255,255,255,.04);border:1px solid var(--line);border-radius:var(--r);color:var(--text);padding:7px 11px;font:inherit;font-size:12px;transition:border-color .15s,background .15s;min-width:0;box-sizing:border-box}
.page input:not([type=file]):not([type=checkbox]):not([type=radio]):not([type=range]):focus,
.page textarea:focus{outline:0;border-color:color-mix(in srgb,var(--text) 55%,transparent);background:rgba(255,255,255,.06)}
.page input::placeholder,.page textarea::placeholder{color:var(--muted)}
.page input[type=checkbox]{appearance:none;-webkit-appearance:none;width:14px;height:14px;border:1px solid var(--line);border-radius:3px;background:var(--card);cursor:pointer;position:relative;vertical-align:-2px;transition:background .15s,border-color .15s}
.page input[type=checkbox]:hover{border-color:color-mix(in srgb,var(--text) 40%,transparent)}
.page input[type=checkbox]:checked{background:var(--text);border-color:var(--text)}
.page input[type=checkbox]:checked::after{content:"";position:absolute;left:3px;top:0;width:4px;height:8px;border:solid var(--bg);border-width:0 2px 2px 0;transform:rotate(45deg)}

.csel{position:relative;display:inline-block;min-width:140px;vertical-align:middle}
.csel-btn{display:block;width:100%;background:var(--card);border:1px solid var(--line);color:var(--text);
  padding:7px 30px 7px 11px;border-radius:var(--r);text-align:left;font:inherit;font-size:11.5px;cursor:pointer;position:relative;transition:border-color .15s;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.csel-btn:hover{border-color:color-mix(in srgb,var(--text) 32%,transparent)}
.csel.open .csel-btn{border-color:color-mix(in srgb,var(--text) 55%,transparent)}
.csel-btn::after{content:"";position:absolute;right:12px;top:50%;width:6px;height:6px;
  border-right:1.5px solid var(--muted);border-bottom:1.5px solid var(--muted);
  transform:translateY(-70%) rotate(45deg);transition:transform .2s}
.csel.open .csel-btn::after{transform:translateY(-20%) rotate(-135deg)}
.csel-pop{position:absolute;top:calc(100% + 6px);left:0;right:0;background:var(--card);
  border:1px solid var(--line);border-radius:var(--r);padding:5px;z-index:30;
  box-shadow:0 16px 40px rgba(0,0,0,.6);display:none;animation:fade .15s ease;
  max-height:320px;overflow-y:auto}
.csel.open .csel-pop{display:block}
.csel-opt{padding:7px 10px;border-radius:calc(var(--r) - 1px);cursor:pointer;font-size:11.5px;color:var(--muted);transition:background .12s,color .12s;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.csel-opt:hover{background:rgba(255,255,255,.08);color:var(--text)}
.csel-opt.sel{color:var(--text);font-weight:600}

.studio-drawer select{appearance:none;-webkit-appearance:none;
  background-image:url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='10' height='6' viewBox='0 0 10 6'><path fill='%238c93a6' d='M0 0l5 6 5-6z'/></svg>");
  background-repeat:no-repeat;background-position:right 9px center;padding-right:26px}
.studio-drawer input[type=checkbox]{accent-color:#7c9cff}
.studio-body::-webkit-scrollbar-thumb{background:rgba(255,255,255,.15);border:2px solid transparent;background-clip:padding-box}
.studio-body::-webkit-scrollbar-thumb:hover{background:rgba(255,255,255,.3);background-clip:padding-box}

img,video{max-width:100%}
::selection{background:var(--accent);color:var(--bg)}
html{scrollbar-color:color-mix(in srgb,var(--text) 28%,transparent) transparent;-webkit-tap-highlight-color:transparent}
h1,h2,h3{text-wrap:balance}.prose,.bio{text-wrap:pretty}
@media print{.tabs,audio,.wpbg,.gm,.edit,.foot{display:none!important}.page{zoom:1!important}}
.prose,.nm,.cap b,.cap span,.ga b,.a b,h1,.bio,.su b,.hl b{overflow-wrap:anywhere}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}.gw:focus-visible .gc{border-color:var(--accent)}.car:focus-within .tps-track{animation-play-state:paused}
.gw[data-gk]{cursor:pointer}
.foot{margin-top:50px;padding-top:18px;border-top:1px solid var(--line);color:var(--muted);font-size:10.5px;text-align:center}
.hl{display:flex;justify-content:space-between;gap:10px;padding:8px 0;border-bottom:1px solid var(--line);font-size:11.5px}.hl span{color:var(--muted)}
.bars{display:flex;align-items:flex-end;gap:3px;height:54px;margin:12px 0 8px}.bars i{flex:1;background:var(--text);opacity:.75;border-radius:2px 2px 0 0;min-height:3px;transition:opacity .2s}.bars i:hover{opacity:1}
.fchips{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:16px}
.fchips button,.gmf button{background:none;border:1px solid var(--line);color:var(--muted);padding:4px 11px;border-radius:999px;cursor:pointer;font-size:11px}
.fchips button.on,.gmf button.on{color:var(--text);border-color:var(--text)}.fchips .muted{margin-left:auto}
html.nosc{overflow:hidden}
.gm{position:fixed;inset:0;background:rgba(0,0,0,.72);display:flex;align-items:center;justify-content:center;z-index:200;animation:fade .2s}
.gmb{position:relative;width:min(720px,94vw);max-height:88vh;overflow:auto;background:var(--card);color:var(--text);border:var(--bw,1px) solid var(--bd,var(--line));border-radius:var(--r);padding:20px;animation:up .3s cubic-bezier(.2,.7,.2,1)}
.gmx{position:absolute;top:8px;right:12px;background:none;border:0;font-size:26px;line-height:1;color:var(--muted);cursor:pointer}
.gmh{display:flex;gap:16px;align-items:flex-start;margin-bottom:6px;padding-right:24px}.gmh img{width:96px;aspect-ratio:3/4;object-fit:cover;border-radius:var(--r);flex:none}
.gmh h3{font-size:18px;margin:0 0 4px}.gmp{height:4px;background:var(--line);border-radius:2px;margin:10px 0 6px;overflow:hidden}
.gmp i{display:block;height:100%;background:var(--text);transform-origin:left;animation:fill 1s cubic-bezier(.2,.7,.2,1) both}
.gmf{display:flex;gap:6px;margin:12px 0}.gml{display:grid;gap:8px}
.ga{display:flex;gap:10px;align-items:center;padding:8px;border:1px solid var(--line);border-radius:var(--r)}
.ga img,.ga .gi{width:44px;height:44px;border-radius:4px;object-fit:cover;flex:none;background:#000;display:flex;align-items:center;justify-content:center;color:var(--muted)}
.ga.lk{opacity:.55}.ga b{display:block;line-height:1.25}
.gc,.a,.tp,.tier-row{box-shadow:var(--sh,none)}
body.bgs-gradient .page{background-image:radial-gradient(900px 500px at 10% -10%,color-mix(in srgb,var(--accent) 16%,transparent),transparent 60%),radial-gradient(700px 400px at 100% 0,color-mix(in srgb,var(--accent) 10%,transparent),transparent 60%)}
body.bgs-grid .page{background-image:linear-gradient(color-mix(in srgb,var(--text) 5%,transparent) 1px,transparent 1px),linear-gradient(90deg,color-mix(in srgb,var(--text) 5%,transparent) 1px,transparent 1px);background-size:28px 28px}
body.bgs-dots .page{background-image:radial-gradient(color-mix(in srgb,var(--text) 10%,transparent) 1px,transparent 1px);background-size:18px 18px}
body.bgs-scan .page{background-image:repeating-linear-gradient(0deg,rgba(255,255,255,.03) 0 1px,transparent 1px 3px)}
@media(max-aspect-ratio:1/1){.wpbg video,.wpbg img{min-width:0;min-height:0;width:100%;height:auto;top:0;transform:translateX(-50%)}}
@media(max-width:900px){.two{grid-template-columns:1fr;gap:20px}.g5{--cols:3!important}.g6{grid-template-columns:repeat(3,minmax(0,1fr))}.hs{width:100%;justify-content:space-between}.hs div{padding:0 8px}.page{padding:36px 18px 80px}}
@media(max-width:560px){.hd{flex-direction:column;align-items:flex-start;gap:16px}.g6{grid-template-columns:repeat(2,minmax(0,1fr))}.page{padding:24px 14px 70px}h1{font-size:18px}.setimg{max-height:300px;object-fit:cover}.tabs{justify-content:flex-start}.achs{grid-template-columns:1fr}}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}.js .rv-on:not(.in){opacity:1!important;transform:none!important}}

.studio-btn{position:fixed;right:18px;bottom:18px;z-index:60;background:var(--accent);color:#090a0f;
border:0;border-radius:999px;padding:11px 18px;font-weight:800;font-size:.86rem;cursor:pointer;
box-shadow:0 10px 28px rgba(0,0,0,.55)}
.studio-btn:hover{filter:brightness(1.06)}
.studio-drawer{position:fixed;top:0;right:0;bottom:0;width:min(560px,100vw);z-index:70;
background:#10121a;color:#f3f5fa;border-left:1px solid rgba(255,255,255,.12);
box-shadow:-16px 0 40px rgba(0,0,0,.65);display:none;flex-direction:column}
.studio-drawer.open{display:flex}
.studio-top{display:flex;align-items:center;justify-content:space-between;padding:14px 16px;
border-bottom:1px solid rgba(255,255,255,.1);gap:8px}
.studio-tabs{display:flex;gap:4px;padding:8px 12px;border-bottom:1px solid rgba(255,255,255,.08);
overflow-x:auto;background:#0b0d13;scrollbar-width:none}
.studio-tabs::-webkit-scrollbar{display:none}
.studio-tabs button{background:transparent;color:#8c93a6;border:0;border-radius:8px;
padding:6px 10px;font-size:.78rem;font-weight:700;cursor:pointer;white-space:nowrap}
.studio-tabs button.active{background:rgba(255,255,255,.1);color:#fff}
.studio-body{padding:14px 16px;overflow-y:auto;overflow-x:hidden;display:grid;gap:12px;flex:1;min-width:0}
.studio-body > *{min-width:0;max-width:100%}
.studio-foot{display:flex;gap:8px;padding:12px 16px;border-top:1px solid rgba(255,255,255,.1);background:#0b0d13}
.fld{display:grid;gap:4px;font-size:.78rem;color:#b4bacb;min-width:0}
.fld input,.fld textarea,.fld select{width:100%;background:#181b26;color:#f3f5fa;
border:1px solid rgba(255,255,255,.14);border-radius:8px;padding:7px 9px;font-size:.82rem;font-family:inherit;min-width:0;box-sizing:border-box}
.fld textarea{min-height:72px;resize:vertical}
.row2{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.row2 > *{min-width:0}
.btn{background:#222636;color:#f3f5fa;border:1px solid rgba(255,255,255,.14);
border-radius:8px;padding:7px 11px;font-size:.8rem;font-weight:700;cursor:pointer}
.btn.pri{background:var(--accent);color:#090a0f;border:0;flex:1}
.mini-card{background:#161924;border:1px solid rgba(255,255,255,.09);border-radius:10px;
padding:10px;display:grid;gap:8px;min-width:0}
.mini-card > *{min-width:0;max-width:100%}
.studio-drawer .lrow > span:not(.acts){min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
.studio-status{font-size:.78rem;color:#7ee787;min-height:18px}
"""

STUDIO_JS = r"""
<script>
(()=>{
const api=(u,o={})=>fetch(u,{...o,headers:{...(o.headers||{}),"X-Shrine":"1"}});
const $=s=>document.querySelector(s),D=$("#studioDrawer"),B=$("#studioBody"),S=$("#studioStatus"),SEP="\u00a6";
let cfg=null,G=[],TT={},tab="profile",sel="",DEF={},ASSETS=null;
const E=v=>String(v??"").replace(/&/g,"&amp;").replace(/"/g,"&quot;").replace(/</g,"&lt;");
const get=(o,p)=>p.split(SEP).reduce((a,k)=>a==null?a:a[k],o);
const put=(o,p,v)=>{const k=p.split(SEP);let c=o;k.slice(0,-1).forEach(x=>{if(c[x]==null||typeof c[x]!=="object")c[x]={};c=c[x]});c[k[k.length-1]]=v};
const P=(...a)=>a.join(SEP);
const F=(l,p,t="text",ph="")=>`<label class="fld">${l}<input type="${t}" data-p="${E(p)}" value="${E(get(cfg,p))}" placeholder="${E(ph)}"${t==="color"?' style="height:34px;padding:2px"':""}></label>`;
const TA=(l,p)=>`<label class="fld">${l}<textarea data-p="${E(p)}">${E(get(cfg,p))}</textarea></label>`;
const IM=(l,p)=>`<div class="fld">${l}<div class="upl">${thumb(get(cfg,p))}<input data-p="${E(p)}" data-im="1" autocomplete="off" spellcheck="false" value="${E(get(cfg,p))}" placeholder="path, URL or upload"><button class="btn" type="button" data-act="browse" data-a="${E(p)}">Browse</button><label class="btn">Upload<input type="file" accept="image/*,audio/*,video/*" hidden data-up="${E(p)}"></label></div></div>`;
const mvb=(path,i)=>`<span class="acts">${btn("\u2191","mv",path+"|"+i+"|-1")}${btn("\u2193","mv",path+"|"+i+"|1")}</span>`;
const btn=(t,a,x="")=>`<button class="btn" type="button" data-act="${a}" data-a="${E(x)}">${t}</button>`;
const arr=v=>Array.isArray(v)?v:[];
const gAll=(cur,lib)=>{
  const custom = arr(cfg.custom_games).map(c=>({key:"custom:"+c.title,title:c.title}));
  const libG = G.filter(g=>!g.key.startsWith("custom:"));
  const all = libG.concat(custom);
  return all.filter(g=>!(lib&&g.key.startsWith("custom:")))
            .map(g=>`<option value="${E(g.key)}"${g.key===cur?" selected":""}>${E(g.title)}</option>`).join("");
};
const listTitle=k=>{const g=G.find(x=>x.key===k)||arr(cfg.custom_games).find(x=>"custom:"+x.title===k);return g?g.title:k};
const tri=(l,p)=>{const v=get(cfg,p);return `<label class="fld">${l}<select data-p="${E(p)}" data-tri="1"><option value="">Auto (from Lymalink)</option><option value="true"${v===true?" selected":""}>Yes</option><option value="false"${v===false?" selected":""}>No</option></select></label>`};
const chk=(l,p)=>`<label class="fld"><span><input type="checkbox" data-p="${E(p)}"${get(cfg,p)?" checked":""}> ${l}</span></label>`;
const R=(l,p,a,b,st=1,def)=>{const v=get(cfg,p),e=v===""||v==null;return `<label class="fld">${l}<span class="rng"><input type="range" min="${a}" max="${b}" step="${st}" data-p="${E(p)}" value="${E(e?(def??a):v)}"><output>${E(e?(def??""):v)}</output></span></label>`};
const O=(l,p,a)=>{const v=String(get(cfg,p)||a[0][0]);return `<label class="fld">${l}<select data-p="${E(p)}">${a.map(x=>`<option value="${x[0]}"${x[0]===v?" selected":""}>${x[1]}</option>`).join("")}</select></label>`};
const thumbSrc=v=>{v=String(v||"");if(!v)return"";if(/^(https?:|data:)/.test(v))return v;if(/^uploads\//.test(v))return "/"+v;if(/^([A-Za-z]:[\\/]|\/)/.test(v))return "/api/img?p="+encodeURIComponent(v);return ""};
const thumb=v=>{const s=thumbSrc(v);return s&&!/\.(webm|mp4|ogv|mov|m4v|mp3|wav|ogg)(\?|$)/i.test(String(v))?`<img class="thumb" src="${E(s)}" alt="">`:""};
const cfp=(px,py,src)=>{const x=get(cfg,px),y=get(cfg,py),s=thumbSrc(src),px_=x===""||x==null?50:x,py_=y===""||y==null?50:y;
  return `<div class="cfp-wrap"><div class="cfp">${s?`<img src="${E(s)}" alt="" style="object-position:${px_}% ${py_}%">`:'<span class="muted">No cover</span>'}</div><div>${R("Focus left / right (%)",px,0,100,1,50)}${R("Focus up / down (%)",py,0,100,1,50)}</div></div>`};
const FONTS=[["","Default (Inter)"],["Space Grotesk","Space Grotesk"],["DM Sans","DM Sans"],["Rajdhani","Rajdhani"],["Chakra Petch","Chakra Petch"],["JetBrains Mono","JetBrains Mono"],["Nunito","Nunito"],["Quicksand","Quicksand"],["Playfair Display","Playfair Display"],["Cinzel","Cinzel"],["Oswald","Oswald"],["Lora","Lora"]];
const PRE={
reference:{label:"Reference",background:"#0a0a0b",card:"#111113",text:"#f2f2f2",muted:"#8a8a90",accent:"#ffffff",font_name:"",radius:4,border_width:1,border_color:"",shadow:"none",bg_style:"solid"},
midnight:{label:"Midnight",background:"#0a0c14",card:"#10131d",text:"#e9edf7",muted:"#8791aa",accent:"#7c9cff",font_name:"Space Grotesk",radius:10,border_width:1,border_color:"",shadow:"soft",bg_style:"gradient"},
crimson:{label:"Crimson",background:"#0b0809",card:"#141011",text:"#f4eeee",muted:"#9a8a8d",accent:"#e5484d",font_name:"Rajdhani",radius:2,border_width:1,border_color:"#3a1a1c",shadow:"glow",bg_style:"gradient"},
neon:{label:"Neon",background:"#07070d",card:"#0d0d18",text:"#e6f7ff",muted:"#7a8aa0",accent:"#00f0ff",font_name:"Chakra Petch",radius:0,border_width:1,border_color:"#00f0ff",shadow:"glow",bg_style:"grid"},
paper:{label:"Paper",background:"#f5f4f0",card:"#ffffff",text:"#1a1a1c",muted:"#6b6b73",accent:"#2b59ff",font_name:"DM Sans",radius:12,border_width:1,border_color:"#d9d7cf",shadow:"soft",bg_style:"solid"},
forest:{label:"Forest",background:"#0b100d",card:"#111a14",text:"#e6f2ea",muted:"#7f9a89",accent:"#6ee7a0",font_name:"Nunito",radius:14,border_width:1,border_color:"",shadow:"soft",bg_style:"dots"},
terminal:{label:"Terminal",background:"#050805",card:"#0a120a",text:"#b6ffb6",muted:"#5f8f5f",accent:"#39ff6a",font_name:"JetBrains Mono",radius:0,border_width:1,border_color:"#1d4d1d",shadow:"none",bg_style:"scan"},
sakura:{label:"Sakura",background:"#140d12",card:"#1d121a",text:"#fbeaf2",muted:"#a88a99",accent:"#ff8fb8",font_name:"Quicksand",radius:18,border_width:1,border_color:"",shadow:"glow",bg_style:"gradient"}};

const T={
profile:()=>{
  const max=Math.max(0,Number((cfg.favorites_config||{}).max)||0);
  const crownIdx=Number((cfg.favorites_config||{}).crown_index)||0;
  return `${cfg.profile.name==="Your Name"?'<div class="tip">Welcome! Set your name and avatar, pick some favorite games, then press <b>Publish to site</b> at the top.</div>':""}${F("Display name",P("profile","name"))}${F("Title badge",P("profile","title"))}${TA("Bio",P("profile","bio"))}${IM("Avatar",P("profile","avatar"))}
<b>Avatar frame</b>
<div class="row2">${O("Style",P("profile","frame","style"),[["spin","Spinning ring"],["solid","Solid ring"],["glow","Pulsing glow"],["rainbow","Rainbow"],["dual","Double ring"],["none","No ring"],["image","Image frame only"]])}${O("Shape",P("profile","frame","shape"),[["circle","Circle"],["rounded","Rounded square"],["square","Square"]])}</div>
${F("Ring color (blank = theme text color)",P("profile","frame","color"),"color")}${IM("Frame image (transparent PNG drawn over the avatar)",P("profile","frame","image"))}
<b>Links</b>${arr(cfg.profile.links).map((l,i)=>`<div class="mini-card"><div class="row2">${F("Label",P("profile","links",i,"label"))}${F("URL",P("profile","links",i,"url"))}</div>${mvb(P("profile","links"),i)}${btn("Remove","dl",i)}</div>`).join("")}${btn("+ Link","al")}
<b>Header stats</b><div class="muted">Leave blank for automatic.</div><div class="row2">${F("Games",P("stat_overrides","games"))}${F("100%",P("stat_overrides","completed"))}${F("Achievements",P("stat_overrides","achievements"))}${F("Hours",P("stat_overrides","hours"))}</div>
<b>Currently playing</b><label class="fld">Game<select data-p="${P("currently_playing","game")}"><option value="">None</option>${gAll(cfg.currently_playing.game)}</select></label>${F("Note",P("currently_playing","note"))}
<b>Favorites display</b>
<div class="row2">${F("Section title",P("favorites_config","title"),"text","Favorite Games")}${F("Grid columns (1-10)",P("favorites_config","columns"),"number")}</div>
<div class="row2">${F("Max favorites (0 = no limit)",P("favorites_config","max"),"number")}${F("Crown index (0 = first, -1 = none)",P("favorites_config","crown_index"),"number")}</div>
<div class="muted" style="margin-top:-4px">Crown index: which favorite (0-based) gets the crown. -1 hides it entirely. Max: cap on how many favorites are shown (0 = show all).</div>
<b>Favorite games (${arr(cfg.favorites).length}${max>0?' / '+max:''})</b>
${arr(cfg.favorites).map((f,i)=>`<div class="lrow"${i===crownIdx?' style="border-color:rgba(255,200,0,.35)"':''}><span style="min-width:22px;text-align:right;color:#8c93a6;font-size:.72rem">${i+1}${i===crownIdx?' 👑':''}</span><select data-p="${P("favorites",i)}">${gAll(f)}</select><span class="acts">${btn("↑","fv",i+",-1")}${btn("↓","fv",i+",1")}${btn("✕","fv",i+",x")}</span></div>`).join("")}
<div class="lrow"><select id="favAdd"><option value="">Add a game...</option>${gAll("")}</select>${btn("Add","fa")}</div>
<b>Section titles</b>
<div class="muted" style="margin-top:-6px">Leave blank to use the default.</div>
<div class="row2">${F("Bio",P("section_titles","bio"),"text","Bio")}${F("Recent games",P("section_titles","recent"),"text","Recent Games")}</div>
<div class="row2">${F("Currently playing",P("section_titles","playing"),"text","Currently Playing")}${F("Reviews",P("section_titles","reviews"),"text","Reviews")}</div>
<div class="row2">${F("Setup",P("section_titles","setup_photo"),"text","Setup")}${F("Setup list",P("section_titles","setup_list"),"text","Setup")}</div>
<b>Widget counts</b>
<div class="row2">${F("Recent games shown",P("widget_config","recent_count"),"number")}${F("Trophies shown in carousel",P("widget_config","trophy_count"),"number")}</div>`;
},
theme:()=>`<b>Presets</b><div class="presets">${Object.keys(PRE).map(n=>{const p=PRE[n];return `<button type="button" class="pre" data-act="pre" data-a="${n}" style="background:${p.background};color:${p.text};border-color:${p.border_color||p.accent};border-radius:${Math.min(p.radius,14)}px"><span class="sw" style="background:${p.accent}"></span>${p.label}</button>`}).join("")}</div>${btn("Reset all theme settings","rt")}
<div class="row2">${F("Background",P("theme","background"),"color")}${F("Cards",P("theme","card"),"color")}${F("Text",P("theme","text"),"color")}${F("Accent",P("theme","accent"),"color")}</div>
${F("Muted text",P("theme","muted"),"color")}<b>Typography and style</b>${O("Font",P("theme","font_name"),FONTS)}${F("Or any Google Font name",P("theme","font_name"),"text","e.g. Space Grotesk")}<div class="row2">${R("Border width",P("theme","border_width"),0,6)}${F("Border color (blank = auto)",P("theme","border_color"),"color")}</div><div class="row2">${O("Shadow",P("theme","shadow"),[["none","None"],["soft","Soft"],["glow","Accent glow"],["hard","Hard offset"]])}${O("Background",P("theme","bg_style"),[["solid","Solid"],["gradient","Soft gradient"],["grid","Grid"],["dots","Dots"],["scan","Scanlines"]])}</div><div class="row2">${R("Corner radius (px)",P("theme","radius"),0,32)}${R("Page width (px)",P("theme","width"),800,2400,20)}</div><div class="row2">${O("Screen scale",P("theme","scale"),[["auto","Auto (fits your monitor)"],["75","75%"],["90","90%"],["100","100%"],["110","110%"],["125","125%"],["150","150%"],["175","175%"],["200","200%"]])}</div>
<b>Wallpaper</b>
${IM("Wallpaper — image, animated gif, or video (webm/mp4)",P("theme","wallpaper"))}
<div class="muted" style="margin-top:-4px">GIFs and images become the page background. WebM / MP4 videos autoplay muted and loop behind the whole page.</div>
<div class="row2">${R("Wallpaper dimming",P("theme","wallpaper_dim"),0,100)}${R("Center page opacity",P("theme","page_opacity"),0,100)}</div>
<div class="muted" style="margin-top:-4px"><b>Dimming</b> darkens the wallpaper overlay. <b>Center page opacity</b>: 0 = wallpaper shows through the content column, 100 = solid column (works for image, gif, and video wallpapers).</div>
${IM("Background music",P("theme","music"))}`,
layout:()=>{const L=cfg.layout||(cfg.layout={main:[],side:[],hidden:[]});["main","side","hidden"].forEach(k=>{if(!Array.isArray(L[k]))L[k]=[]});
 const zone=(k,n)=>`<div class="zone" data-l="${k}"><div class="zt">${n}</div>${L[k].map((id,i)=>`<div class="chip" draggable="true" data-l="${k}" data-i="${i}"><span class="grip">\u283f</span><span class="ct">${E(TT[id]||id)}</span></div>`).join("")||'<div class="muted zh">Drop sections here</div>'}</div>`;
 return `<div class="muted">Drag sections to reorder them, or drop them into another column. Drop on <b>Hidden</b> to hide a section.</div><input id="lf" class="cf" placeholder="Filter sections..." style="width:100%"><div class="lay"><div class="zwrap">${zone("main","Main column")}${zone("side","Side column")}</div>${zone("hidden","Hidden")}</div>${btn("Reset layout to default","lyreset")}`},
games:()=>{const g=G.find(x=>x.key===sel);
return `<div class="mini-card" data-keep="1"><strong>Edit a library game</strong><input id="gf" placeholder="Filter..."><select id="gsel" size="7">${G.filter(x=>!x.key.startsWith("custom:")).map(x=>`<option value="${E(x.key)}"${x.key===sel?" selected":""}>${E(x.title)}</option>`).join("")}</select></div>`
+(g?`<div class="mini-card" data-open="1"><strong>${E(g.title)}</strong>${F("Title",P("overrides",sel,"title"),"text",g.title)}${F("Hours",P("overrides",sel,"hours"),"number",g.hours)}${IM("Cover art",P("overrides",sel,"cover"))}${cfp(P("overrides",sel,"cover_x"),P("overrides",sel,"cover_y"),get(cfg,P("overrides",sel,"cover"))||(G.find(x=>x.key===sel)||{}).cover)}${tri("100% completed",P("overrides",sel,"completed"))}${chk("Hide from profile",P("overrides",sel,"hide"))}${btn("Reset to Lymalink","rs")}<div class="muted">Anything you set here is locked: Lymalink syncs never overwrite it.</div></div>`:'<div class="muted">Pick a game, or hover a poster on the page and click the pencil.</div>')
+`<b id="customGamesSection">Custom games</b><div class="muted" style="margin-top:-6px;margin-bottom:4px">Custom games show up in the library, favorites, and lists.</div>`
+arr(cfg.custom_games).map((c,i)=>`<div class="mini-card" data-cg="${i}">${F("Title",P("custom_games",i,"title"))}<div class="row2">${F("Hours",P("custom_games",i,"hours"),"number")}${F("Source",P("custom_games",i,"source"))}</div>${IM("Cover art",P("custom_games",i,"cover"))}${cfp(P("custom_games",i,"cover_x"),P("custom_games",i,"cover_y"),c.cover)}${chk("100% completed",P("custom_games",i,"completed"))}${mvb(P("custom_games"),i)}${btn("Remove","dc",i)}</div>`).join("")+btn("+ Custom game","ac")},
site:()=>`<div class="muted">Settings for the published website.</div>
<b>Address and search engines</b>${F("Site address",P("site","url"),"text","https://yourname.github.io/repo")}<div class="muted">Used for link previews (Discord, Twitter) and search engines.</div>${F("Custom domain (optional)",P("site","cname"),"text","profile.example.com")}${F("Language code",P("site","lang"),"text","en")}${chk("Ask search engines not to list my profile",P("site","noindex"))}
<b>Page</b>${chk('Show "Last updated" footer',P("site","footer"))}
<b>Reliability</b>${chk("Download remote images into the site so links can't break",P("site","localize_images"))}${chk("Self-host fonts (faster, no Google requests)",P("site","self_host_fonts"))}
<b>Backups</b><div class="muted">Your settings are backed up automatically every few minutes while you edit.</div>${btn("Restore a backup...","backups")}`,
assets:()=>{if(!ASSETS){loadAssets().then(draw);return '<div class="muted">Loading...</div>'}const used=JSON.stringify(cfg);
 return `<div class="adrop">Drop files here, or <label class="btn">Choose files<input type="file" multiple hidden data-multi="1"></label></div><div class="muted">Everything you have uploaded. Use the Browse button on any image field to reuse a file. Identical files are only stored once.</div>${btn("Delete all unused files","cleanup")}<div class="agrid">${ASSETS.map(a=>assetCard(a,used,false)).join("")||'<div class="muted">No uploads yet</div>'}</div>`},
lists:()=>{
  return `<div class="muted" style="margin-bottom:8px">Three modes: <b>Flat</b> (grid), <b>Ranked</b> (#1, #2, ...), <b>Tier list</b> (S/A/B rows with custom colors). Every list also appears in the <b>Lists</b> tab on the public site.</div>`
  + arr(cfg.lists).map((L,li)=>{
    const mode = L.mode || "flat";
    let content = "";
    if (mode === "tier") {
      content = arr(L.tiers).map((t,ti)=>{
        const items = arr(t.items).map((k,ki)=>`<div class="lrow"><span>${E(listTitle(k))}</span><span class="acts">${btn("↑","lti",`${li},${ti},${ki},-1`)}${btn("↓","lti",`${li},${ti},${ki},1`)}${btn("✕","lti",`${li},${ti},${ki},x`)}</span></div>`).join("");
        return `<div class="mini-card">
          <div class="row2">${F("Tier name",P("lists",li,"tiers",ti,"name"))}${F("Color",P("lists",li,"tiers",ti,"color"),"color")}</div>
          ${items || '<div class="muted">No games in this tier yet</div>'}
          <div class="lrow"><select><option value="">Add game...</option>${gAll("")}</select>${btn("Add","lat",`${li},${ti}`)}</div>
          ${btn("Remove tier","dti",`${li},${ti}`)}
        </div>`;
      }).join("");
      content += btn("+ Add tier","atier",li);
    } else {
      content = arr(L.items).map((k,ki)=>`<div class="lrow"><span>${E(listTitle(k))}</span><span class="acts">${btn("↑","li",`${li},${ki},-1`)}${btn("↓","li",`${li},${ki},1`)}${btn("✕","li",`${li},${ki},x`)}</span></div>`).join("");
      content += `<div class="lrow"><select><option value="">Add game...</option>${gAll("")}</select>${btn("Add","la",li)}</div>`;
    }
    return `<div class="mini-card" data-list="${li}">
      ${F("Title",P("lists",li,"title"))}
      ${TA("Description (optional)",P("lists",li,"description"))}
      <label class="fld">Display mode<select data-p="${P("lists",li,"mode")}">
        <option value="flat"${mode==="flat"?" selected":""}>Flat grid</option>
        <option value="ranked"${mode==="ranked"?" selected":""}>Ranked (#1, #2, ...)</option>
        <option value="tier"${mode==="tier"?" selected":""}>Tier list (S/A/B...)</option>
      </select></label>
      ${chk("Place in right column",P("lists",li,"side"))}
      ${content}
      ${btn("Delete list","dli",li)}
    </div>`;
  }).join("")
  + btn("+ New list","nl");
},
widgets:()=>`<b>Widgets</b>`+arr(cfg.widgets).map((w,wi)=>w.type==="text"?`<div class="mini-card">${F("Title",P("widgets",wi,"title"))}${TA("Text",P("widgets",wi,"text"))}${btn("Delete widget","dw",wi)}</div>`:
`<div class="mini-card">${F("Gallery title",P("widgets",wi,"title"))}${arr(w.items).map((it,ii)=>`<div class="mini-card">${IM("Image",P("widgets",wi,"items",ii,"image"))}${F("Caption (Name | subtitle)",P("widgets",wi,"items",ii,"caption"))}${chk("Crown",P("widgets",wi,"items",ii,"crown"))}${mvb(P("widgets",wi,"items"),ii)}${btn("Remove image","di",wi+","+ii)}</div>`).join("")}<div class="row2">${btn("+ Image","ai",wi)}${btn("Delete widget","dw",wi)}</div></div>`).join("")
+`<div class="row2">${btn("+ Gallery","ag")}${btn("+ Text block","at")}</div>
<b>Setup</b><div class="mini-card">${IM("Setup photo",P("setup","photo"))}${arr(cfg.setup&&cfg.setup.items).map((it,i)=>`<div class="row2">${F("Label",P("setup","items",i,"label"))}${F("Value",P("setup","items",i,"value"))}</div>${mvb(P("setup","items"),i)}${btn("Remove","ds",i)}`).join("")}${btn("+ Setup item","as")}</div>
<b>Custom trophies</b>${arr(cfg.custom_achievements).map((c,i)=>`<div class="mini-card">${F("Title",P("custom_achievements",i,"title"))}${F("Description",P("custom_achievements",i,"desc"))}${IM("Icon",P("custom_achievements",i,"icon"))}${mvb(P("custom_achievements"),i)}${btn("Remove","dt",i)}</div>`).join("")}${btn("+ Trophy","atr")}
<b>Reviews</b>${arr(cfg.reviews).map((r,i)=>`<div class="mini-card"><label class="fld">Game<select data-p="${P("reviews",i,"game")}">${gAll(r.game)}</select></label><div class="row2">${F("Rating (0-5)",P("reviews",i,"rating"),"number")}${F("Date",P("reviews",i,"date"))}</div>${F("Headline",P("reviews",i,"headline"))}${TA("Review",P("reviews",i,"text"))}${mvb(P("reviews"),i)}${btn("Remove","dr",i)}</div>`).join("")}${btn("+ Review","ar")}`
};
const nid=()=>"w"+Date.now().toString(36);
const nLid=()=>"L"+Date.now().toString(36)+Math.random().toString(36).slice(2,6);
const A={
mv(a){const[pp,i,d]=a.split("|"),arr=get(cfg,pp),n=+i,m=n+ +d;if(arr&&m>=0&&m<arr.length)[arr[n],arr[m]]=[arr[m],arr[n]]},
rt(){Object.assign(cfg.theme,DEF.theme||{});pushTheme()},lyreset(){cfg.layout={main:[],side:[],hidden:[]};relayout=true},
browse(p){openPicker(p)},backups(){openBackups()},
cleanup(){const used=JSON.stringify(cfg),un=(ASSETS||[]).filter(a=>!used.includes(a.path));if(!un.length){alert("No unused files.");return}if(!confirm("Delete "+un.length+" unused file(s)?"))return;
  Promise.all(un.map(a=>api("/api/asset-delete?name="+encodeURIComponent(a.name),{method:"POST"}))).then(()=>{ASSETS=null;draw()})},adel(path){if(!confirm("Delete this file? Anything using it will show a broken image."))return;api("/api/asset-delete?name="+encodeURIComponent(path.replace("uploads/","")),{method:"POST"}).then(()=>{ASSETS=null;draw()})},
al(){if(!cfg.profile)cfg.profile={};if(!Array.isArray(cfg.profile.links))cfg.profile.links=[];cfg.profile.links.push({label:"Link",url:"https://"})},dl(i){arr(cfg.profile.links).splice(+i,1)},
fa(){
  const v=$("#favAdd").value;if(!v)return;
  if(!Array.isArray(cfg.favorites))cfg.favorites=[];
  const max=Math.max(0,Number((cfg.favorites_config||{}).max)||0);
  if(max>0&&cfg.favorites.length>=max){
    S.textContent=`Max ${max} favorites reached`;setTimeout(()=>{S.textContent=''},2500);return;
  }
  cfg.favorites.push(v);
},
fv(a){const[i,d]=a.split(","),f=arr(cfg.favorites),n=+i;if(d==="x")f.splice(n,1);else{const m=n+ +d;if(m>=0&&m<f.length)[f[n],f[m]]=[f[m],f[n]]}},
pre(n){const o=Object.assign({},PRE[n]);delete o.label;Object.assign(cfg.theme,o);pushTheme()},
ly(a){const[l,i,op]=a.split(","),n=+i,L=cfg.layout;if(!L)return;if(!Array.isArray(L[l]))L[l]=[];const arr2=L[l];
if(op==="up"&&n>0)[arr2[n-1],arr2[n]]=[arr2[n],arr2[n-1]];else if(op==="down"&&n<arr2.length-1)[arr2[n+1],arr2[n]]=[arr2[n],arr2[n+1]];
else if(op==="move"){const dest=l==="main"?"side":"main";if(!Array.isArray(L[dest]))L[dest]=[];L[dest].push(arr2.splice(n,1)[0])}else if(op==="hide"){if(!Array.isArray(L.hidden))L.hidden=[];L.hidden.push(arr2.splice(n,1)[0])}else if(op==="show"){if(!Array.isArray(L.main))L.main=[];L.main.push(arr2.splice(n,1)[0])}},
rs(){delete cfg.overrides[sel]},
ac(){if(!Array.isArray(cfg.custom_games))cfg.custom_games=[];cfg.custom_games.push({title:"New game",hours:1,source:"Standalone",cover:"",completed:false,achievements:[]})},dc(i){arr(cfg.custom_games).splice(+i,1)},
ag(){if(!Array.isArray(cfg.widgets))cfg.widgets=[];const id=nid();cfg.widgets.push({id,type:"gallery",title:"New gallery",items:[{image:"",caption:""}]});if(!cfg.layout)cfg.layout={main:[],side:[],hidden:[]};if(!Array.isArray(cfg.layout.main))cfg.layout.main=[];cfg.layout.main.push(id)},
at(){if(!Array.isArray(cfg.widgets))cfg.widgets=[];const id=nid();cfg.widgets.push({id,type:"text",title:"New text block",text:""});if(!cfg.layout)cfg.layout={main:[],side:[],hidden:[]};if(!Array.isArray(cfg.layout.main))cfg.layout.main=[];cfg.layout.main.push(id)},
dw(i){arr(cfg.widgets).splice(+i,1)},ai(i){const w=cfg.widgets[+i];if(w){if(!Array.isArray(w.items))w.items=[];w.items.push({image:"",caption:""})}},di(a){const[w,i]=a.split(",");const W=cfg.widgets[+w];if(W&&Array.isArray(W.items))W.items.splice(+i,1)},
as(){if(!cfg.setup||typeof cfg.setup!=="object")cfg.setup={photo:"",items:[]};if(!Array.isArray(cfg.setup.items))cfg.setup.items=[];cfg.setup.items.push({label:"Item",value:""})},ds(i){arr(cfg.setup&&cfg.setup.items).splice(+i,1)},
atr(){if(!Array.isArray(cfg.custom_achievements))cfg.custom_achievements=[];cfg.custom_achievements.push({title:"New trophy",desc:"",icon:"",game:""})},dt(i){arr(cfg.custom_achievements).splice(+i,1)},
ar(){if(!Array.isArray(cfg.reviews))cfg.reviews=[];cfg.reviews.push({game:"",rating:5,headline:"",date:"",text:""})},dr(i){arr(cfg.reviews).splice(+i,1)},
nl(){
  if(!Array.isArray(cfg.lists))cfg.lists=[];
  const id=nLid();
  cfg.lists.push({id,title:"New list",description:"",mode:"flat",items:[],tiers:[],side:false});
  if(!cfg.layout)cfg.layout={main:[],side:[],hidden:[]};
  if(!Array.isArray(cfg.layout.main))cfg.layout.main=[];
  cfg.layout.main.push("list:"+id);
},
dli(li){
  const L=cfg.lists[+li];if(!L)return;
  const lid="list:"+L.id;
  cfg.lists.splice(+li,1);
  ["main","side","hidden"].forEach(k=>{
    const a=cfg.layout&&cfg.layout[k];
    if(Array.isArray(a)){const i=a.indexOf(lid);if(i>-1)a.splice(i,1)}
  });
},
la(li,selVal){const L=cfg.lists[+li];if(!L||!selVal)return;if(!Array.isArray(L.items))L.items=[];L.items.push(selVal)},
li(a){const[li,ii,op]=a.split(","),L=cfg.lists[+li];if(!L||!Array.isArray(L.items))return;const n=+ii;
  if(op==="x")L.items.splice(n,1);
  else{const m=n+(+op);if(m>=0&&m<L.items.length)[L.items[n],L.items[m]]=[L.items[m],L.items[n]]}},
atier(li){const L=cfg.lists[+li];if(!L)return;if(!Array.isArray(L.tiers))L.tiers=[];
  const names=["S","A","B","C","D","E","F","G"];
  const palette=["#ff6b6b","#ffa94d","#ffd43b","#69db7c","#4dabf7","#b197fc","#f783ac"];
  const n=L.tiers.length;L.tiers.push({name:names[n]||("T"+n),color:palette[n%palette.length],items:[]})},
dti(a){const[li,ti]=a.split(","),L=cfg.lists[+li];if(!L||!Array.isArray(L.tiers))return;L.tiers.splice(+ti,1)},
lat(a,selVal){const[li,ti]=a.split(","),L=cfg.lists[+li];if(!L||!selVal)return;if(!Array.isArray(L.tiers))L.tiers=[];
  const T=L.tiers[+ti];if(!T)return;if(!Array.isArray(T.items))T.items=[];T.items.push(selVal)},
lti(a){const[li,ti,ii,op]=a.split(","),L=cfg.lists[+li];if(!L||!Array.isArray(L.tiers))return;
  const T=L.tiers[+ti];if(!T||!Array.isArray(T.items))return;const n=+ii;
  if(op==="x")T.items.splice(n,1);
  else{const m=n+(+op);if(m>=0&&m<T.items.length)[T.items[n],T.items[m]]=[T.items[m],T.items[n]]}}
};

function draw(){if(!cfg)return;const y=B.scrollTop;
  arr(cfg.widgets).forEach(w=>TT[w.id]=w.title||"Widget");
  arr(cfg.lists).forEach(L=>{if(L.id)TT["list:"+L.id]=L.title||"List"});
  B.innerHTML=T[tab]();
  document.querySelectorAll("#studioTabs button").forEach(b=>b.classList.toggle("active",b.dataset.tab===tab));
  B.querySelectorAll("[data-p]").forEach(el=>el.oninput=()=>{
    let v=el.type==="checkbox"?el.checked:el.value;
    if(el.dataset.im)v=String(v).trim().replace(/^["']+|["']+$/g,"");if(el.type==="number"||el.type==="range")v=v===""?"":+v;
    if(el.dataset.tri)v=v==="true"?true:v==="false"?false:"";
    pushHist(el.dataset.p);put(cfg,el.dataset.p,v);{const w=el.closest(".cfp-wrap");if(w){const im=w.querySelector(".cfp img"),rs=w.querySelectorAll("input[type=range]");if(im&&rs.length>1)im.style.objectPosition=rs[0].value+"% "+rs[1].value+"%"}}{const pp=el.dataset.p.split(SEP);if(pp[0]==="theme"&&LIVE.has(pp[1])){pushTheme();queueSave(false)}else queueSave(true)}
    if(el.type==="range"&&el.nextElementSibling)el.nextElementSibling.textContent=el.value;
    const parts=el.dataset.p.split(SEP);
    if(parts[0]==="lists" && parts[2]==="side"){
      const L=cfg.lists[+parts[1]];if(L){const lid="list:"+L.id;
        if(!cfg.layout)cfg.layout={main:[],side:[],hidden:[]};
        ["main","side"].forEach(k=>{if(!Array.isArray(cfg.layout[k]))cfg.layout[k]=[]});
        const src=v?"main":"side", dst=v?"side":"main";
        const i=cfg.layout[src].indexOf(lid);if(i>-1)cfg.layout[src].splice(i,1);
        if(!cfg.layout[dst].includes(lid))cfg.layout[dst].push(lid);
      }
    }
    if(parts[parts.length-1]==="mode"||parts[parts.length-1]==="crown_index")draw();
  });
  B.querySelectorAll("[data-up]").forEach(el=>el.onchange=()=>{const f=el.files[0];if(f)upload(f,el.dataset.up)});
  B.querySelectorAll(".upl").forEach(box=>{box.ondragover=e=>{e.preventDefault();box.classList.add("drag")};box.ondragleave=()=>box.classList.remove("drag");
    box.ondrop=e=>{e.preventDefault();box.classList.remove("drag");const f=e.dataTransfer.files[0],i=box.querySelector("[data-p]");if(f&&i)upload(f,i.dataset.p)}});
  fold();cardify();addTools();resetBtns();assetDrop();layoutFilter();if(tab==="layout")bindDnD();
  const gs=$("#gsel");if(gs){gs.onchange=()=>{sel=gs.value;draw()};const gf=$("#gf");gf.oninput=()=>{const v=gf.value.toLowerCase();[...gs.options].forEach(o=>o.hidden=!o.text.toLowerCase().includes(v))}}
  B.scrollTop=y;
}
const NOHIST=new Set(["browse","adel","cleanup","backups"]),ADD=new Set(["al","ac","ag","at","atr","ar","nl","ai","atier"]);
B.onclick=e=>{
  const b=e.target.closest("[data-act]");if(!b)return;
  const act=b.dataset.act,row=b.closest(".lrow"),selEl=row?row.querySelector("select"):null;
  if(NOHIST.has(act)){A[act](b.dataset.a);return}
  const before=new Set([...B.querySelectorAll("details.cd")].map(x=>x.dataset.k));
  pushHist("a"+Math.random());
  A[act](b.dataset.a, selEl?selEl.value:"");
  draw();queueSave();
  if(ADD.has(act)){const nw=[...B.querySelectorAll("details.cd")].find(x=>!before.has(x.dataset.k));if(nw){nw.open=true;nw.scrollIntoView({block:"center",behavior:"smooth"})}}
};
async function load(){if(cfg)return;const j=await (await api("/api/state")).json();
  cfg=j.config;G=j.games;TT=j.titles;DEF=j.defaults||{};cfg.layout=j.layout||{main:[],side:[],hidden:[]};
  if(!Array.isArray(cfg.widgets))cfg.widgets=[];cfg.widgets.forEach((w,i)=>w.id=w.id||"w"+i);
  if(!Array.isArray(cfg.favorites))cfg.favorites=[];
  if(!Array.isArray(cfg.lists))cfg.lists=[];
  cfg.lists.forEach(L=>{if(!L.id)L.id=nLid();if(!Array.isArray(L.items))L.items=[];if(!Array.isArray(L.tiers))L.tiers=[];if(!L.mode)L.mode="flat"});
  cfg.favorites=cfg.favorites.map(r=>{const g=G.find(x=>x.key===r||x.title.toLowerCase()===String(r).toLowerCase());return g?g.key:r});
}
document.querySelectorAll("#studioTabs button").forEach(b=>b.onclick=()=>{tab=b.dataset.tab;localStorage.setItem("shrineStudioTab",tab);draw()});

const pv=$("#pv");let st=null,saving=false,dirty=false,needReload=false,relayout=false;
const closed=new Set(JSON.parse(localStorage.getItem("shrineClosed")||"[]"));
function fold(){let det=null;[...B.children].forEach(k=>{if(k.tagName==="B"){const key=tab+":"+k.textContent.trim();det=document.createElement("details");det.className="grp";det.open=!closed.has(key);
  if(k.id)det.id=k.id;const sm=document.createElement("summary");sm.textContent=k.textContent;det.appendChild(sm);
  det.ontoggle=()=>{det.open?closed.delete(key):closed.add(key);localStorage.setItem("shrineClosed",JSON.stringify([...closed]))};B.replaceChild(det,k)}else if(det)det.appendChild(k)})}
const LIVE=new Set(["background","card","text","muted","accent","radius","width","scale","border_width","border_color"]);
const openC=new Set(JSON.parse(localStorage.getItem("shrineOpenCards")||"[]"));
const undo=[],redo=[];try{undo.push(...JSON.parse(sessionStorage.getItem("shrineUndo")||"[]"))}catch(e){}
let lastK="",lastT=0,pickPath="";
function pushTheme(){try{pv.contentWindow.postMessage({shrineTheme:cfg.theme},"*")}catch(e){}}
function updUR(){$("#undoBtn").disabled=!undo.length;$("#redoBtn").disabled=!redo.length;try{sessionStorage.setItem("shrineUndo",JSON.stringify(undo.slice(-30)))}catch(e){}}
function pushHist(k){const n=Date.now();if(k===lastK&&n-lastT<1500){lastT=n;return}lastK=k;lastT=n;undo.push(JSON.stringify(cfg));if(undo.length>150)undo.shift();redo.length=0;updUR()}
function doUndo(){if(!undo.length)return;redo.push(JSON.stringify(cfg));cfg=JSON.parse(undo.pop());lastK="";draw();pushTheme();queueSave(true);updUR()}
function doRedo(){if(!redo.length)return;undo.push(JSON.stringify(cfg));cfg=JSON.parse(redo.pop());lastK="";draw();pushTheme();queueSave(true);updUR()}
$("#undoBtn").onclick=doUndo;$("#redoBtn").onclick=doRedo;
addEventListener("keydown",e=>{if(!(e.ctrlKey||e.metaKey))return;const t=e.target,txt=t&&(t.tagName==="TEXTAREA"||(t.tagName==="INPUT"&&/^(text|number|search|url)$/.test(t.type||"text")));
  if(txt)return;const k=e.key.toLowerCase();if(k==="z"&&!e.shiftKey){e.preventDefault();doUndo()}else if(k==="y"||(k==="z"&&e.shiftKey)){e.preventDefault();doRedo()}});
async function uploadRaw(f){const r=await api("/api/upload?name="+encodeURIComponent(f.name),{method:"POST",body:f});return (await r.json()).path}
async function upload(f,path){S.className="studio-status";S.textContent="Uploading...";
  try{const pth=await uploadRaw(f);pushHist("up"+path);put(cfg,path,pth);ASSETS=null;draw();queueSave()}
  catch(err){S.className="studio-status bad";S.textContent="Upload failed: "+err.message}}
async function loadAssets(){ASSETS=(await (await api("/api/assets")).json()).files||[]}
async function openBackups(){$("#ptitle").textContent="Restore a backup";$("#pgrid").className="alist";$("#pmodal").hidden=false;$("#pgrid").innerHTML='<div class="muted">Loading...</div>';
  const j=await (await api("/api/backups")).json();
  $("#pgrid").innerHTML=(j.files||[]).map(f=>`<button class="btn bkrow" type="button" data-bk="${E(f.name)}">${new Date(f.mtime*1000).toLocaleString()} \u00b7 ${Math.max(1,Math.round(f.size/1024))} KB</button>`).join("")||'<div class="muted">No backups yet. One is saved automatically every few minutes while you edit.</div>'}
async function restoreBk(n){if(!confirm("Restore this backup? Your current settings are saved as a backup first."))return;const j=await (await api("/api/restore?name="+encodeURIComponent(n),{method:"POST"})).json();if(j.ok)location.reload();else alert("Restore failed")}
function updPub(){let pend=false;try{pend=!!localStorage.getItem("shrinePending")}catch(e){}const b=$("#pubBtn");if(b&&!b.disabled){b.textContent="Publish to site"+(pend?" \u25cf":"");b.title=pend?"You have changes that are not on the live site yet":"Everything is published"}}
addEventListener("keydown",e=>{if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==="s"){e.preventDefault();clearTimeout(st);save()}if(e.key==="Escape"){$("#pmodal").hidden=true;$("#modal").hidden=true}});
function layoutFilter(){const lf=$("#lf");if(lf)lf.oninput=()=>B.querySelectorAll(".chip").forEach(c=>{c.hidden=!c.textContent.toLowerCase().includes(lf.value.toLowerCase())})}
const assetCard=(a,used,pick)=>{const n=used.split(a.path).length-1,nm=a.name.replace(/^[0-9a-f]{8}_/,""),kb=a.size>1048576?(a.size/1048576).toFixed(1)+" MB":Math.max(1,Math.round(a.size/1024))+" KB";
  const pr=a.kind==="image"?`<img src="/${E(a.path)}" loading="lazy" decoding="async" alt="">`:a.kind==="video"?`<video src="/${E(a.path)}" muted preload="metadata"></video>`:`<div class="aico">${a.kind==="audio"?"\u266a":"\u25a1"}</div>`;
  return `<div class="asset" data-path="${E(a.path)}" title="${E(nm)}">${pr}<div class="an">${E(nm)}</div><div class="am">${kb} \u00b7 ${n?"used "+n+"\u00d7":"unused"}</div>${pick?"":`<div>${btn("Delete","adel",a.path)}</div>`}</div>`};
async function openPicker(p){pickPath=p;$("#ptitle").textContent="Choose a file";$("#pgrid").className="agrid";$("#pmodal").hidden=false;$("#pgrid").innerHTML='<div class="muted">Loading...</div>';if(!ASSETS)await loadAssets();const used=JSON.stringify(cfg);
  $("#pgrid").innerHTML=ASSETS.map(a=>assetCard(a,used,true)).join("")||'<div class="muted">No uploads yet. Use Upload on the field first.</div>'}
$("#pclose").onclick=()=>{$("#pmodal").hidden=true};
$("#pgrid").onclick=e=>{const bk=e.target.closest("[data-bk]");if(bk){restoreBk(bk.dataset.bk);return}const a=e.target.closest(".asset");if(!a)return;pushHist("pick"+pickPath);put(cfg,pickPath,a.dataset.path);$("#pmodal").hidden=true;draw();queueSave()};
function assetDrop(){const run=async files=>{S.textContent="Uploading...";for(const f of files)await uploadRaw(f);ASSETS=null;S.textContent="Uploaded";draw()};
  B.querySelectorAll("[data-multi]").forEach(el=>el.onchange=()=>run([...el.files]));
  B.querySelectorAll(".adrop").forEach(z=>{z.ondragover=e=>{e.preventDefault();z.classList.add("drag")};z.ondragleave=()=>z.classList.remove("drag");z.ondrop=e=>{e.preventDefault();z.classList.remove("drag");run([...e.dataTransfer.files])}})}
const short=v=>{v=String(v||"").trim();if(/^(https?:|data:|[A-Za-z]:[\\/]|\/|uploads\/)/.test(v)){if(v.startsWith("data:"))return "(embedded image)";try{const u=new URL(v,location.href),f=decodeURIComponent(u.pathname.split("/").filter(Boolean).pop()||"");v=f||u.hostname}catch(e){v=v.split(/[\\/]/).pop()}}return v.length>48?v.slice(0,45)+"...":v};
function labelOf(c){return short(labelOf0(c))}
function labelOf0(c){const s=c.querySelector("strong");if(s&&s.textContent.trim())return s.textContent.trim();
  const i=c.querySelector('input[data-p][type=text],input[data-p]:not([type])');if(i&&(i.value||i.placeholder))return i.value||i.placeholder;
  const sl=c.querySelector("select[data-p]");if(sl&&sl.value&&sl.selectedOptions[0])return sl.selectedOptions[0].text;return "Item"}
function cardify(){B.querySelectorAll(".mini-card").forEach((c,n)=>{if(c.dataset.keep)return;const fp=c.querySelector("[data-p]"),key=tab+":"+(fp?fp.dataset.p:n);
  const d=document.createElement("details");d.className="cd";d.dataset.k=key;d.open=openC.has(key)||c.dataset.open==="1";
  const sm=document.createElement("summary"),st_=document.createElement("span");st_.className="st";st_.textContent=labelOf(c);sm.appendChild(st_);d.appendChild(sm);
  const body=document.createElement("div");body.className="cdb";while(c.firstChild)body.appendChild(c.firstChild);d.appendChild(body);
  d.ontoggle=()=>{d.open?openC.add(key):openC.delete(key);localStorage.setItem("shrineOpenCards",JSON.stringify([...openC]))};
  const ti=body.querySelector('input[data-p][type=text],input[data-p]:not([type])');if(ti)ti.addEventListener("input",()=>{st_.textContent=short(ti.value||ti.placeholder||"Item")});
  c.replaceWith(d)})}
function addTools(){[B,...B.querySelectorAll("details.grp")].forEach(c=>{const cards=[...c.children].filter(x=>x.matches("details.cd"));if(cards.length<4)return;
  const t=document.createElement("div");t.className="ctool";t.innerHTML='<input class="cf" placeholder="Filter '+cards.length+' items..."><button class="btn" type="button" data-x="c">Collapse all</button><button class="btn" type="button" data-x="e">Expand all</button>';
  cards[0].before(t);t.querySelector(".cf").oninput=ev=>{const v=ev.target.value.toLowerCase();cards.forEach(d=>d.hidden=!d.querySelector("summary").textContent.toLowerCase().includes(v))};
  t.querySelectorAll("[data-x]").forEach(b=>b.onclick=()=>cards.forEach(d=>{d.open=b.dataset.x==="e"}))})}
function resetBtns(){if(tab!=="profile"&&tab!=="theme")return;B.querySelectorAll("[data-p]").forEach(el=>{const p=el.dataset.p,dv=get(DEF,p),cv=get(cfg,p);
  if(dv===undefined||typeof dv==="object"||String(dv)===String(cv??""))return;const f=el.closest(".fld");if(!f||f.querySelector(".rs"))return;
  const b=document.createElement("button");b.type="button";b.className="rs";b.title="Reset to default";b.textContent="\u21ba";
  b.onclick=ev=>{ev.preventDefault();pushHist("rs"+p);put(cfg,p,dv);draw();pushTheme();queueSave(true)};f.appendChild(b)})}
function bindDnD(){let drag=null;
  const moveTo=(l,idx)=>{if(!drag)return;pushHist("dnd"+Math.random());const L=cfg.layout,it=L[drag.l].splice(drag.i,1)[0];if(drag.l===l&&drag.i<idx)idx--;L[l].splice(idx,0,it);drag=null;draw();queueSave(true)};
  const clear=()=>B.querySelectorAll(".over,.before,.after,.dragging").forEach(x=>x.classList.remove("over","before","after","dragging"));
  B.querySelectorAll(".chip").forEach(c=>{
    c.ondragstart=e=>{drag={l:c.dataset.l,i:+c.dataset.i};c.classList.add("dragging");e.dataTransfer.effectAllowed="move";e.dataTransfer.setData("text/plain","x")};
    c.ondragend=clear;
    c.ondragover=e=>{e.preventDefault();e.stopPropagation();const r=c.getBoundingClientRect(),after=e.clientY>r.top+r.height/2;c.classList.toggle("after",after);c.classList.toggle("before",!after)};
    c.ondragleave=()=>c.classList.remove("before","after");
    c.ondrop=e=>{e.preventDefault();e.stopPropagation();const r=c.getBoundingClientRect();moveTo(c.dataset.l,+c.dataset.i+(e.clientY>r.top+r.height/2?1:0))}});
  B.querySelectorAll(".zone").forEach(z=>{z.ondragover=e=>{e.preventDefault();z.classList.add("over")};z.ondragleave=()=>z.classList.remove("over");
    z.ondrop=e=>{e.preventDefault();moveTo(z.dataset.l,cfg.layout[z.dataset.l].length)}})}
function reloadPreview(){try{const w=pv.contentWindow,y=w.scrollY||0;pv.onload=()=>{try{pv.contentWindow.scrollTo({top:y,behavior:"instant"})}catch(e){}};w.location.reload()}catch(e){pv.src=pv.src}}
function queueSave(rl=true){dirty=true;if(rl)needReload=true;S.className="studio-status warn";S.textContent="Unsaved...";clearTimeout(st);st=setTimeout(save,700)}
async function save(){if(saving||!cfg)return;dirty=false;saving=true;S.className="studio-status";S.textContent="Saving...";
  try{const r=await api("/api/save",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(cfg)}),j=await r.json();
    if(j.ok){S.textContent="Saved \u2713 "+new Date().toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"});try{localStorage.setItem("shrinePending","1")}catch(e){}updPub();if(needReload){needReload=false;reloadPreview()}if(relayout){relayout=false;try{const s2=await (await api("/api/state")).json();cfg.layout=s2.layout;TT=s2.titles;draw()}catch(e){}}}else{S.className="studio-status bad";S.textContent="Error: "+(j.error||"unknown")}}
  catch(err){S.className="studio-status bad";S.textContent="Save failed: "+err.message}
  saving=false;if(dirty)queueSave()}
const showOut=t=>{$("#mout").textContent=t;$("#modal").hidden=false;const m=t.match(/Your site:\s*(\S+)/),a=$("#mlink");if(m){a.href=m[1];a.hidden=false}else a.hidden=true};
$("#mclose").onclick=()=>{$("#modal").hidden=true};
$("#pubBtn").onclick=async()=>{clearTimeout(st);if(dirty)await save();const b=$("#pubBtn");b.disabled=true;b.textContent="Publishing...";
  try{const r=await api("/api/publish",{method:"POST"}),j=await r.json();if(j.ok){try{localStorage.removeItem("shrinePending")}catch(e){}updPub()}showOut((j.ok?"Published!\n\n":"Publish failed.\n\n")+(j.output||""))}catch(err){showOut("Publish failed: "+err.message)}
  b.disabled=false;updPub()};
$("#rfBtn").onclick=async()=>{const b=$("#rfBtn");b.disabled=true;b.textContent="Refreshing...";
  try{const r=await api("/api/refresh",{method:"POST"}),j=await r.json();if(j.ok){G=j.games;reloadPreview();draw();S.className="studio-status";S.textContent="Lymalink data refreshed \u2713"}else{S.className="studio-status bad";S.textContent="Refresh failed: "+j.error}}
  catch(err){S.className="studio-status bad";S.textContent="Refresh failed"}b.disabled=false;b.textContent="Refresh Lymalink data"};
document.querySelectorAll("#dev button").forEach(b=>b.onclick=()=>{document.querySelectorAll("#dev button").forEach(x=>x.classList.toggle("on",x===b));pv.style.width=b.dataset.w});
window.addEventListener("message",async ev=>{const k=ev.data&&ev.data.shrineEdit;if(k===undefined)return;await load();tab="games";localStorage.setItem("shrineStudioTab",tab);
  if(k.startsWith("custom:")){sel="";draw();const el=document.getElementById("customGamesSection");if(el){el.open=true;el.scrollIntoView({behavior:"smooth",block:"start"});el.classList.remove("flash");void el.offsetWidth;el.classList.add("flash")}}
  else{sel=k;draw()}});
addEventListener("beforeunload",e=>{if(dirty||saving){e.preventDefault();e.returnValue=""}});
tab=localStorage.getItem("shrineStudioTab")||"profile";
load().then(()=>{draw();updUR();updPub();S.className="studio-status";S.textContent="Ready"}).catch(err=>{S.className="studio-status bad";S.textContent="Could not load: "+err.message});
})();
</script>
"""


SHELL_CSS = """
body.studio-shell{display:grid;grid-template-columns:minmax(0,1fr) 480px;height:100vh;overflow:hidden;background:#0a0a0b;font-size:13px;margin:0}
#stage{display:flex;flex-direction:column;min-width:0;height:100vh;background:#050506}
#bar{display:flex;gap:6px;align-items:center;padding:8px 12px;border-bottom:1px solid rgba(255,255,255,.1);background:#0b0d13}
#bar .grow{flex:1}#bar button,.studio-top .btn{background:#222636;color:#f3f5fa;border:1px solid rgba(255,255,255,.14);border-radius:8px;padding:6px 12px;font-weight:600;cursor:pointer}
#dev button.on{background:#f3f5fa;color:#0a0a0b}
#frameWrap{flex:1;display:flex;justify-content:center;overflow:hidden;background:#050506}
#pv{border:0;width:100%;height:100%;background:#0a0a0b;transition:width .25s}
.studio-shell .studio-drawer{position:static;display:flex;width:auto;height:100vh;z-index:auto;box-shadow:none;border-left:1px solid rgba(255,255,255,.12)}
.studio-top{gap:10px}.studio-top .studio-status{flex:1;text-align:right}
.studio-status.warn{color:#f5c542}.studio-status.bad{color:#ff6b6b}
.studio-top .btn.pri{background:#f3f5fa;color:#0a0a0b;border:0;flex:none}.studio-top .btn:disabled{opacity:.6;cursor:wait}
details.grp>summary{cursor:pointer;font-weight:700;padding:4px 0;list-style:none;user-select:none}
details.grp>summary::before{content:"\\25B8";display:inline-block;width:14px;transition:transform .15s}
details.grp[open]>summary::before{transform:rotate(90deg)}
details.grp>*:not(summary){margin-top:10px}
.thumb{width:34px;height:34px;object-fit:cover;border-radius:6px;border:1px solid rgba(255,255,255,.14);flex:none}
.upl.drag{outline:2px dashed #7c9cff;outline-offset:3px;border-radius:8px}
.rng{display:flex;gap:10px;align-items:center}.rng input{flex:1;padding:0}.rng output{min-width:34px;text-align:right;color:#f3f5fa}
#modal{position:fixed;inset:0;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center;z-index:99}
#modal .mbox{background:#10121a;border:1px solid rgba(255,255,255,.15);border-radius:12px;padding:18px;width:min(640px,92vw);display:grid;gap:12px}
#mout{white-space:pre-wrap;max-height:55vh;overflow:auto;margin:0;font-size:12px;color:#d6dae6}
.studio-shell,.studio-shell button,.studio-shell input,.studio-shell select,.studio-shell textarea{font-family:var(--font)}
.studio-drawer{font-size:13px;line-height:1.4}.fld{position:relative;font-size:12px;font-weight:500}
.rs{position:absolute;top:-2px;right:0;background:none;border:0;color:#8c93a6;cursor:pointer;font-size:14px;padding:0 4px}.rs:hover{color:#fff}
details.cd{background:#161924;border:1px solid rgba(255,255,255,.09);border-radius:10px}
details.cd>summary{padding:10px 12px;cursor:pointer;font-weight:600;list-style:none;display:flex;gap:8px;align-items:center;user-select:none;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
details.cd>summary::before{content:"\25B8";color:#8c93a6;transition:transform .15s;flex:none}details.cd[open]>summary::before{transform:rotate(90deg)}
details.cd>summary:hover{background:rgba(255,255,255,.04);border-radius:10px}
.cdb{padding:2px 12px 12px;display:grid;gap:10px}
.ctool{display:flex;gap:6px}.ctool .cf{flex:1;min-width:0}
.presets{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:8px}
.pre{display:flex;gap:8px;align-items:center;padding:10px;border:1px solid;cursor:pointer;text-align:left;font-weight:600}.pre:hover{transform:translateY(-2px)}.pre .sw{width:14px;height:14px;border-radius:50%;flex:none}
.lay .zwrap{display:grid;grid-template-columns:1fr 150px;gap:10px;margin-bottom:10px}
.zone{background:#12141d;border:1px dashed rgba(255,255,255,.16);border-radius:10px;padding:8px;min-height:80px;display:grid;gap:6px;align-content:start}
.zone.over{border-color:#7c9cff;background:#171b2b}.zt{font-size:10.5px;text-transform:uppercase;letter-spacing:.08em;color:#8c93a6}.zh{padding:6px 2px}
.chip{background:#1d2130;border:1px solid rgba(255,255,255,.12);border-radius:8px;padding:8px 10px;cursor:grab;display:flex;gap:8px;align-items:center;user-select:none;position:relative;font-weight:500}
.chip.dragging{opacity:.4}.chip.before::before,.chip.after::after{content:"";position:absolute;left:0;right:0;height:3px;background:#7c9cff;border-radius:2px}
.chip.before::before{top:-5px}.chip.after::after{bottom:-5px}.grip{opacity:.5}
.agrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:10px}
.asset{background:#161924;border:1px solid rgba(255,255,255,.1);border-radius:10px;padding:6px;display:grid;gap:4px;cursor:pointer;font-size:11px;min-width:0}
.asset:hover{border-color:#7c9cff}.asset img,.asset video,.aico{width:100%;aspect-ratio:1;object-fit:cover;border-radius:6px;background:#000;display:flex;align-items:center;justify-content:center;font-size:22px;color:#8c93a6}
.asset .an{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600}.asset .am{color:#8c93a6}
.adrop{border:2px dashed rgba(255,255,255,.18);border-radius:10px;padding:14px;text-align:center;color:#8c93a6}.adrop.drag{border-color:#7c9cff;color:#fff}
#pmodal{position:fixed;inset:0;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center;z-index:99}
#pmodal .mbox{background:#10121a;border:1px solid rgba(255,255,255,.15);border-radius:12px;padding:16px;width:min(760px,94vw);max-height:80vh;overflow:auto;display:grid;gap:12px}
.mh{display:flex;justify-content:space-between;align-items:center}
.cfp-wrap{display:grid;grid-template-columns:90px 1fr;gap:10px;align-items:center}
.cfp{aspect-ratio:3/4;background:#000;border-radius:6px;overflow:hidden;border:1px solid rgba(255,255,255,.14);display:flex;align-items:center;justify-content:center}.cfp img{width:100%;height:100%;object-fit:cover}
.alist{display:grid;gap:8px}.bkrow{text-align:left}
a.btn{display:inline-block;text-align:center;text-decoration:none;color:#f3f5fa}

.studio-tabs{flex-wrap:wrap;overflow:visible;gap:4px}.studio-tabs button{flex:1 1 auto;text-align:center}
.studio-body{contain:inline-size}
.studio-body .fld,.studio-body .mini-card,.studio-body .cdb,.studio-body details{display:grid;grid-template-columns:minmax(0,1fr);min-width:0;max-width:100%}
.studio-body details.grp,.studio-body details.cd{display:block}
.studio-body .row2{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}
.studio-body .upl{display:flex;flex-wrap:nowrap;min-width:0;width:100%}
.studio-body .upl>input[data-p]{flex:1 1 0;width:0;min-width:0}
.studio-body input[data-p],.studio-body textarea,.studio-body select{width:100%;max-width:100%;min-width:0}
.studio-body .upl .thumb,.studio-body .upl .btn{flex:none}
.tip{background:#161c33;border:1px solid #2c3a6b;border-radius:10px;padding:10px 12px;line-height:1.5}
.studio-drawer{min-width:0;overflow:hidden}.studio-body{overflow-x:hidden;grid-template-columns:minmax(0,1fr)}.studio-body *{min-width:0}
details.cd>summary{display:flex}details.cd>summary .st,.chip .ct{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;flex:1}
.fld input,.fld textarea,.fld select{max-width:100%;text-overflow:ellipsis}
.lay .zwrap{grid-template-columns:minmax(0,1fr) 150px}.chip{min-width:0}
.studio-top .studio-status{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#mout,.asset .am{word-break:break-all}
"""
SHELL_HTML = """
<main id="stage"><div id="bar"><span id="dev"><button type="button" class="on" data-w="100%">Desktop</button> <button type="button" data-w="820px">Tablet</button> <button type="button" data-w="400px">Phone</button></span>
<span class="grow"></span><button type="button" id="rfBtn">Refresh Lymalink data</button></div>
<div id="frameWrap"><iframe id="pv" src="/index.html" title="Live preview"></iframe></div></main>
<aside class="studio-drawer open" id="studioDrawer" aria-label="Shrine Studio">
  <div class="studio-top"><strong>Shrine Studio</strong><button class="btn" id="undoBtn" type="button" title="Undo (Ctrl+Z)" disabled>&#8630;</button><button class="btn" id="redoBtn" type="button" title="Redo (Ctrl+Y)" disabled>&#8631;</button><span class="studio-status" id="studioStatus" role="status" aria-live="polite">Loading...</span><button class="btn pri" id="pubBtn" type="button">Publish to site</button></div>
  <div class="studio-tabs" id="studioTabs">
    <button type="button" class="active" data-tab="profile">Profile</button><button type="button" data-tab="theme">Theme</button>
    <button type="button" data-tab="layout">Layout</button><button type="button" data-tab="games">Games</button>
    <button type="button" data-tab="lists">Lists</button><button type="button" data-tab="widgets">Widgets</button><button type="button" data-tab="assets">Assets</button><button type="button" data-tab="site">Site</button>
  </div>
  <div class="studio-body" id="studioBody"><div class="muted">Loading...</div></div>
</aside>
<div id="pmodal" hidden><div class="mbox wide"><div class="mh"><b id="ptitle">Choose a file</b><button class="btn" id="pclose" type="button">Close</button></div><div class="agrid" id="pgrid"></div></div></div>
<div id="modal" hidden><div class="mbox"><pre id="mout"></pre><div class="row2"><a id="mlink" class="btn" target="_blank" rel="noopener" hidden>Open your site</a><button class="btn" id="mclose" type="button">Close</button></div></div></div>
"""
STUDIO_SHELL = ('<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Shrine Studio</title><link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet"><style>'
                ':root{--bg:#0a0a0b;--text:#f2f2f2;--accent:#7c9cff;--muted:#8a8a90;--line:rgba(255,255,255,.12);--font:Inter,system-ui,-apple-system,Segoe UI,sans-serif}' + CSS + SHELL_CSS
                + '</style></head><body class="studio-shell">' + SHELL_HTML + STUDIO_JS + '</body></html>')
STUDIO_BRIDGE = ("<script>document.addEventListener('click',function(e){var b=e.target.closest('.edit');if(!b)return;e.preventDefault();e.stopPropagation();"
                 "parent.postMessage({shrineEdit:b.dataset.key||''},'*')},true);"
                 "addEventListener('message',function(e){var t=e.data&&e.data.shrineTheme;if(!t)return;var R=document.documentElement,s=R.style;"
                 "var m={background:'--bg',card:'--card',text:'--text',muted:'--muted',accent:'--accent'};for(var k in m)if(t[k])s.setProperty(m[k],t[k]);"
                 "s.setProperty('--r',(+t.radius||0)+'px');s.setProperty('--w',(+t.width||1160)+'px');"
                 "s.setProperty('--bw',(t.border_width===''||t.border_width==null?1:+t.border_width)+'px');"
                 "if(t.border_color)s.setProperty('--bd',t.border_color);else s.removeProperty('--bd');"
                 "s.setProperty('--line','color-mix(in srgb,'+(t.text||'#fff')+' 14%,transparent)');R.dataset.scale=t.scale||'auto';dispatchEvent(new Event('resize'))});</script>")
ZOOM_JS = ("<script>(function(){var d=document.documentElement;function f(){var s=d.dataset.scale||'auto',w=parseFloat(getComputedStyle(d).getPropertyValue('--w'))||1160,"
           "z=s==='auto'?Math.min(1.75,Math.max(1,innerWidth/(w+160))):(parseFloat(s)||100)/100;d.style.setProperty('--zoom',z.toFixed(3))}f();addEventListener('resize',f)})()</script>")


BUILTIN = {"activity": "Activity", "favorites": "Favorite Games", "trophies": "Trophy Showcase", "bio": "Bio", "setup_photo": "Setup Photo",
           "recent": "Recent Games", "reviews": "Reviews", "year": "Year Overview", "playing": "Currently Playing",
           "setup_list": "Setup List"}
CLOCK = '<svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>'
TROPHY = '<svg class="ic" viewBox="0 0 24 24"><path d="M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0zM17 5h3v2a3 3 0 0 1-3 3M7 5H4v2a3 3 0 0 0 3 3"/></svg>'
CROWN = '<svg class="crown-ic" viewBox="0 0 24 24"><path d="M3 7l4.5 4L12 4l4.5 7L21 7l-2 12H5z"/></svg>'

SCRIPT = """<script>(()=>{const d=document;d.documentElement.classList.add('js');
const tabs=[...d.querySelectorAll('[data-t]')],ps=[...d.querySelectorAll('.panel')];
const show=n=>{try{sessionStorage.setItem('shrineTab',n);window.__shrTab=n;history.replaceState(null,'',n==='profile'?location.pathname+location.search:'#'+n)}catch(e){};tabs.forEach(t=>{const on=t.dataset.t===n&&!!t.closest('.tabs');t.classList.toggle('on',on);if(t.closest('.tabs')){t.setAttribute('aria-selected',on);t.tabIndex=on?0:-1}});ps.forEach(p=>p.hidden=p.dataset.p!==n)};
tabs.forEach(t=>t.onclick=()=>{show(t.dataset.t);scrollTo({top:0,behavior:'smooth'})});
const tl=d.querySelector('.tabs');if(tl)tl.addEventListener('keydown',e=>{const bs=[...tl.querySelectorAll('[role=tab]')],i=bs.indexOf(d.activeElement);if(i<0)return;let j=-1;
if(e.key==='ArrowRight')j=(i+1)%bs.length;else if(e.key==='ArrowLeft')j=(i-1+bs.length)%bs.length;else if(e.key==='Home')j=0;else if(e.key==='End')j=bs.length-1;
if(j>=0){e.preventDefault();bs[j].focus();bs[j].click()}});
try{const hv=decodeURIComponent(location.hash.slice(1)),sv=ps.some(p=>p.dataset.p===hv)?hv:sessionStorage.getItem('shrineTab');if(sv&&ps.some(p=>p.dataset.p===sv))show(sv)}catch(e){}
const io=new IntersectionObserver(es=>es.forEach(e=>{if(e.isIntersecting){e.target.classList.add('in');io.unobserve(e.target)}}),{threshold:.05});
d.querySelectorAll('.rv-on').forEach(el=>io.observe(el));
d.querySelectorAll('[data-count]').forEach(el=>{const n=+el.dataset.count,t0=performance.now();(function s(t){const p=Math.min(1,(t-t0)/1000);
el.textContent=Math.round(n*(1-Math.pow(1-p,3))).toLocaleString();if(p<1)requestAnimationFrame(s)})(t0)});
const reduced=matchMedia('(prefers-reduced-motion: reduce)').matches;
if(reduced){d.querySelectorAll('.wpbg video').forEach(v=>{try{v.pause();v.removeAttribute('autoplay')}catch(e){}})}

/* ---- Trophy marquee ---- */
d.querySelectorAll('.car').forEach(car=>{
  const scroll=car.querySelector('.tps'),track=car.querySelector('.tps-track');
  if(!scroll||!track)return;
  const tip=document.createElement('div');tip.className='tt';document.body.appendChild(tip);
  let currentTp=null;
  const place=(cx,cy)=>{
    const w=tip.offsetWidth||0,h=tip.offsetHeight||0;
    let x=cx+14,y=cy+14;
    if(x+w>innerWidth-6) x=cx-w-14;
    if(y+h>innerHeight-6) y=cy-h-14;
    tip.style.left=x+'px';tip.style.top=y+'px';
  };
  scroll.addEventListener('mouseover',e=>{
    const tp=e.target.closest('.tp');
    if(!tp)return;
    if(tp.contains(e.relatedTarget))return;
    if(currentTp===tp)return;
    currentTp=tp;
    tip.innerHTML='';
    const name=tp.getAttribute('data-tt')||'';
    const game=tp.getAttribute('data-ts')||'';
    const b=document.createElement('b');b.textContent=name;tip.appendChild(b);
    if(game){const g=document.createElement('div');g.className='tt-g';g.textContent=game;tip.appendChild(g)}
    place(e.clientX,e.clientY);
    tip.classList.add('on');
  });
  scroll.addEventListener('mouseout',e=>{
    const tp=e.target.closest('.tp');
    if(!tp)return;
    if(tp.contains(e.relatedTarget))return;
    if(tp===currentTp){currentTp=null;tip.classList.remove('on')}
  });
  scroll.addEventListener('mousemove',e=>{if(currentTp)place(e.clientX,e.clientY)});
  const orig=track.innerHTML;
  track.innerHTML=orig+orig;
  let guard=0;
  while(track.scrollWidth < scroll.clientWidth*2 && guard<12){track.innerHTML+=orig;guard++}
  const firstTile=track.firstElementChild;if(!firstTile)return;
  const marginR=parseFloat(getComputedStyle(firstTile).marginRight)||0;
  const tileW=firstTile.getBoundingClientRect().width+marginR;
  const tilesPerCopy=(orig.match(/class="tp"/g)||[]).length;
  const copyWidth=tilesPerCopy*tileW;
  if(copyWidth<1)return;
  let x=-copyWidth,paused=false,last=performance.now();
  car.addEventListener('mouseenter',()=>paused=true);
  car.addEventListener('mouseleave',()=>paused=false);
  function tick(now){const dt=Math.min(64,now-last)/1000;last=now;
    if(!reduced && !paused){x+=22*dt;if(x>=0)x-=copyWidth}
    track.style.transform='translateX('+x.toFixed(2)+'px)';
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
});

/* ---- Achievements: grouped, JSON-backed rendering ---- */
const achDataEl=document.getElementById('achData');
const achData=achDataEl?JSON.parse(achDataEl.textContent):[];
const achg=document.getElementById('achg');
const achgrid=document.getElementById('achgrid');
const escH=s=>String(s??'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
function achRow(a){
  const pic=a.icon?`<img src="${escH(a.icon)}" alt="${escH(a.name)}" loading="lazy" decoding="async">`:'<div class="ai">&#9733;</div>';
  const dateMeta=a.date?` &middot; ${escH(a.date)}`:'';
  const desc=a.desc?`<div class="muted">${escH(a.desc)}</div>`:'';
  return `<div class="a">${pic}<div><b>${escH(a.name)}</b><div class="muted">${escH(a.game)}${dateMeta}</div>${desc}</div></div>`;
}
function renderAch(mode){
  if(!achgrid)return;
  if(!achData.length){
    achgrid.innerHTML='<div class="muted" style="padding:20px;text-align:center">No achievements unlocked yet.</div>';
    return;
  }
  let sorted=[...achData];
  if(mode==='dn')sorted.sort((a,b)=>b.ts-a.ts);
  else if(mode==='do')sorted.sort((a,b)=>a.ts-b.ts);
  else if(mode==='g')sorted.sort((a,b)=>a.game.localeCompare(b.game)||a.name.localeCompare(b.name));
  else if(mode==='n')sorted.sort((a,b)=>a.name.localeCompare(b.name));
  if(mode==='g'){
    const groups=new Map();
    for(const a of sorted){if(!groups.has(a.game))groups.set(a.game,[]);groups.get(a.game).push(a)}
    let html='';
    for(const [game,items] of groups){
      html+=`<h3 class="ach-group-h">${escH(game)}<span class="muted">${items.length} unlocked</span></h3>`;
      html+='<div class="achs">'+items.map(achRow).join('')+'</div>';
    }
    achgrid.innerHTML=html;
  } else if(mode==='dn'||mode==='do'){
    const groups=new Map();
    for(const a of sorted){
      const yr=a.ts>0?new Date(a.ts*1000).getFullYear().toString():'Unknown';
      if(!groups.has(yr))groups.set(yr,[]);
      groups.get(yr).push(a);
    }
    let html='';
    for(const [yr,items] of groups){
      html+=`<h3 class="ach-group-h">${escH(yr)}<span class="muted">${items.length} unlocked</span></h3>`;
      html+='<div class="achs">'+items.map(achRow).join('')+'</div>';
    }
    achgrid.innerHTML=html;
  } else {
    achgrid.innerHTML='<div class="achs">'+sorted.map(achRow).join('')+'</div>';
  }
}
if(achg&&achgrid){
  achg.addEventListener('change',()=>renderAch(achg.value));
  renderAch(achg.value);
}

/* ---- Custom <select> widget ---- */
const enhanceSelect=sel=>{
  if(!sel||sel.dataset.enhanced)return;
  sel.dataset.enhanced='1';
  const wrap=document.createElement('div');wrap.className='csel';
  const btn=document.createElement('button');btn.type='button';btn.className='csel-btn';
  const popup=document.createElement('div');popup.className='csel-pop';
  const sync=()=>{
    const opt=sel.options[sel.selectedIndex];
    btn.textContent=opt?opt.text:'';
    popup.querySelectorAll('.csel-opt').forEach((el,i)=>el.classList.toggle('sel',i===sel.selectedIndex));
  };
  [...sel.options].forEach((o,i)=>{
    const opt=document.createElement('div');opt.className='csel-opt';opt.textContent=o.text;
    opt.addEventListener('click',ev=>{
      ev.stopPropagation();
      sel.selectedIndex=i;
      sel.dispatchEvent(new Event('input',{bubbles:true}));
      sel.dispatchEvent(new Event('change',{bubbles:true}));
      sync();wrap.classList.remove('open');
    });
    popup.appendChild(opt);
  });
  btn.addEventListener('click',ev=>{ev.stopPropagation();wrap.classList.toggle('open')});
  d.addEventListener('click',e=>{if(!wrap.contains(e.target))wrap.classList.remove('open')});
  sel.style.display='none';
  sel.parentNode.insertBefore(wrap,sel);
  wrap.appendChild(btn);wrap.appendChild(popup);wrap.appendChild(sel);
  sel.addEventListener('change',sync);
  sync();
};
d.querySelectorAll('.page select').forEach(enhanceSelect);

const q=d.getElementById('q'),s=d.getElementById('srt'),g=d.getElementById('allg'),ch=d.getElementById('gchips');
if(q&&g){let st='all';const cnt=d.getElementById('gcount'),em=d.getElementById('gempty');
  const f=()=>{const v=q.value.toLowerCase().trim(),k=s.value;let n=0;
    [...g.children].sort((a,b)=>k==='n'?a.dataset.name.localeCompare(b.dataset.name):k==='c'?b.dataset.c-a.dataset.c:k==='r'?b.dataset.last-a.dataset.last:k==='a'?b.dataset.ua-a.dataset.ua:b.dataset.h-a.dataset.h)
    .forEach(i=>{const ok=i.dataset.name.includes(v)&&(st==='all'||i.dataset.st===st);i.hidden=!ok;if(ok)n++;g.appendChild(i)});
    if(cnt)cnt.textContent=n+' of '+g.children.length;if(em)em.hidden=n>0};
  q.oninput=f;s.onchange=f;
  if(ch)ch.addEventListener('click',e=>{const b=e.target.closest('button[data-st]');if(!b)return;st=b.dataset.st;ch.querySelectorAll('button').forEach(x=>x.classList.toggle('on',x===b));f()});
  f();
}

/* ---- Game details popup ---- */
let shrGD={};try{shrGD=JSON.parse(d.getElementById('gameData').textContent)}catch(e){}
const shrGm=d.createElement('div');shrGm.className='gm';shrGm.hidden=true;shrGm.setAttribute('role','dialog');shrGm.setAttribute('aria-modal','true');shrGm.setAttribute('aria-label','Game details');d.body.appendChild(shrGm);
let shrLast=null;
const shrEsc=x=>String(x).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function openGame(k){const g=shrGD[k];if(!g)return;shrLast=d.activeElement;try{history.replaceState(null,'','#game-'+encodeURIComponent(k))}catch(e){}const pct=g.n?Math.round(100*g.u/g.n):0;
  const rows=g.a.map(a=>`<div class="ga ${a[2]?'':'lk'}" data-s="${a[2]?'u':'l'}">${a[4]?`<img src="${shrEsc(a[4])}" alt="" loading="lazy" decoding="async" decoding="async">`:`<div class="gi">${a[2]?'&#9733;':'&#128274;'}</div>`}<div><b>${shrEsc(a[0])}</b><div class="muted">${shrEsc(a[1])}${a[3]?' &middot; '+shrEsc(a[3]):''}</div></div></div>`).join('');
  shrGm.innerHTML=`<div class="gmb"><button class="gmx" type="button" aria-label="Close">&times;</button><div class="gmh">${g.c?`<img src="${shrEsc(g.c)}" alt="">`:''}<div><h3>${shrEsc(g.t)}</h3><div class="muted">${shrEsc(g.h)} played${g.l?' &middot; last played '+shrEsc(g.l):''}${g.p?' &middot; +'+shrEsc(g.p)+' in 30 days':''}</div>${g.n?`<div class="gmp"><i style="width:${pct}%"></i></div><div class="muted">${g.u} / ${g.n} achievements (${pct}%)${g.d?' &middot; 100% complete':''}</div>`:'<div class="muted">No achievements tracked</div>'}</div></div>${g.n?'<div class="gmf"><button class="on" data-f="a" type="button">All</button><button data-f="u" type="button">Unlocked</button><button data-f="l" type="button">Locked</button></div>':''}<div class="gml">${rows}</div></div>`;
  shrGm.hidden=false;d.documentElement.classList.add('nosc');shrGm.querySelector('.gmx').focus();
  shrGm.querySelectorAll('.gmf button').forEach(b=>b.onclick=()=>{shrGm.querySelectorAll('.gmf button').forEach(x=>x.classList.toggle('on',x===b));shrGm.querySelectorAll('.ga').forEach(r=>r.hidden=b.dataset.f!=='a'&&r.dataset.s!==b.dataset.f)})}
function closeGame(){shrGm.hidden=true;try{const t=window.__shrTab;history.replaceState(null,'',t&&t!=='profile'?'#'+t:location.pathname+location.search)}catch(e){}d.documentElement.classList.remove('nosc');if(shrLast){try{shrLast.focus()}catch(e){}}}
shrGm.addEventListener('click',e=>{if(e.target===shrGm||e.target.closest('.gmx'))closeGame()});
shrGm.addEventListener('keydown',e=>{if(e.key!=='Tab')return;const f=[...shrGm.querySelectorAll('button')];if(!f.length)return;const a=f[0],z=f[f.length-1];
  if(e.shiftKey&&d.activeElement===a){e.preventDefault();z.focus()}else if(!e.shiftKey&&d.activeElement===z){e.preventDefault();a.focus()}});
d.addEventListener('keydown',e=>{if(e.key==='Escape'&&!shrGm.hidden)closeGame();
  if((e.key==='Enter'||e.key===' ')&&e.target.matches&&e.target.matches('.gw[data-gk]')){e.preventDefault();openGame(e.target.dataset.gk)}});
d.addEventListener('click',e=>{const w=e.target.closest('.gw[data-gk]');if(w&&!e.target.closest('.edit'))openGame(w.dataset.gk)});
try{if(location.hash.startsWith('#game-'))openGame(decodeURIComponent(location.hash.slice(6)))}catch(e){}
})();</script>"""


_FAIL = set()
_FONT_FAIL = [False]
HISTORY = HERE / "history.json"
NOSCRIPT = "<noscript><style>.panel[hidden]{display:block!important}.tabs{display:none}</style></noscript>"


def fetch_remote(url, download=True):
    """Download a remote image once into .cache/remote so the site never depends on someone else's server."""
    d = HERE / ".cache" / "remote"
    key = hashlib.md5(url.encode()).hexdigest()[:16]
    hit = next(iter(d.glob(key + ".*")), None) if d.is_dir() else None
    if hit:
        return hit
    if not download or url in _FAIL:
        return None
    ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
    if ext in (".webm", ".mp4", ".mov", ".m4v", ".ogv", ".mp3", ".ogg", ".wav"):
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Shrine)"})
        with urllib.request.urlopen(req, timeout=12) as r:
            ct = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if not ct.startswith("image/"):
                raise ValueError("not an image")
            data = r.read(25 * 1024 * 1024 + 1)
        if len(data) > 25 * 1024 * 1024:
            raise ValueError("too large")
        ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp",
               "image/svg+xml": ".svg", "image/avif": ".avif"}.get(ct, ".jpg")
        d.mkdir(parents=True, exist_ok=True)
        f = d / (key + ext)
        f.write_bytes(data)
        return f
    except Exception as e:
        _FAIL.add(url)
        print(f"  (could not download {url[:70]}: {e}; keeping the link)")
        return None


def self_host_fonts(families, out):
    """Download Google Fonts once; return @font-face CSS that points at local copies ('' if anything fails)."""
    if _FONT_FAIL[0]:
        return ""
    cd = HERE / ".cache" / "fonts"
    cd.mkdir(parents=True, exist_ok=True)
    ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
    css_all = ""
    for fam in families:
        slug = re.sub(r"[^a-z0-9]+", "-", fam.lower())
        cf = cd / f"{slug}.css"
        if not cf.exists():
            css = None
            for spec in (":wght@400..800", ":wght@400;500;600;700", ""):
                try:
                    u = "https://fonts.googleapis.com/css2?family=" + fam.replace(" ", "+") + spec + "&display=swap"
                    with urllib.request.urlopen(urllib.request.Request(u, headers=ua), timeout=12) as r:
                        css = r.read().decode("utf-8")
                    break
                except Exception:
                    continue
            if css is None:
                _FONT_FAIL[0] = True
                return ""

            def grab(m):
                fn = slug + "-" + hashlib.md5(m.group(1).encode()).hexdigest()[:10] + ".woff2"
                if not (cd / fn).exists():
                    with urllib.request.urlopen(urllib.request.Request(m.group(1), headers=ua), timeout=20) as r:
                        (cd / fn).write_bytes(r.read())
                return f"url(fonts/{fn})"
            try:
                css = re.sub(r"url\((https://fonts\.gstatic\.com/[^)]+)\)", grab, css)
            except Exception:
                _FONT_FAIL[0] = True
                return ""
            cf.write_text(css, encoding="utf-8")
        css_all += cf.read_text(encoding="utf-8")
    used = set(re.findall(r"url\(fonts/([^)]+)\)", css_all))
    fd = out / "fonts"
    fd.mkdir(parents=True, exist_ok=True)
    for fn in used:
        if not (fd / fn).exists() and (cd / fn).exists():
            shutil.copy2(cd / fn, fd / fn)
    for old in fd.iterdir():
        if old.is_file() and old.name not in used:
            old.unlink()
    return css_all


def load_history():
    try:
        h = json.loads(HISTORY.read_text(encoding="utf-8"))
        return h if isinstance(h, list) else []
    except (OSError, ValueError):
        return []


def record_snapshot(cfg):
    """Lymalink only stores totals, so every update saves a snapshot; that is what powers the Activity block."""
    games = load_games(cfg, force=True)
    snap = {"t": datetime.now().isoformat(timespec="seconds"), "g": {k: round(g["hours"], 1) for k, g in games.items()},
            "a": sum(1 for g in games.values() for x in g["ach"] if x["unlocked"])}
    h = load_history()
    if h:
        dh = sum(snap["g"].values()) - sum((h[-1].get("g") or {}).values())
        da = snap["a"] - (h[-1].get("a") or 0)
        if dh > 0.05 or da:
            print(f"Since last update: +{fmt_h(max(dh, 0))} played, {da:+d} achievements")
        else:
            print("No new playtime or achievements since the last update.")
    if h and h[-1].get("g") == snap["g"] and h[-1].get("a") == snap["a"]:
        return
    h.append(snap)
    HISTORY.write_text(json.dumps(h[-500:], separators=(",", ":")), encoding="utf-8")


def _days_ago(t):
    try:
        return (datetime.now() - datetime.fromisoformat(t)).total_seconds() / 86400
    except (ValueError, TypeError):
        return -1


def aria_tab(b):
    key = re.search(r'data-t="(\w+)"', b).group(1)
    on = 'class="on"' in b
    return b.replace("<button ", f'<button role="tab" id="tab-{key}" aria-controls="panel-{key}" aria-selected="{"true" if on else "false"}" tabindex="{0 if on else -1}" ', 1)


def publish_checks(out):
    big, warn = [], []
    for root in (out, HERE / "uploads"):
        if root.is_dir():
            for f in root.rglob("*"):
                if f.is_file():
                    mb = f.stat().st_size / 1048576
                    (big if mb >= 95 else warn if mb >= 50 else []).append((f, mb))
    for f, mb in warn:
        print(f"WARNING: {f.name} is {mb:.0f} MB. GitHub allows up to 100 MB and big files slow your page down.")
    if big:
        for f, mb in big:
            print(f"ERROR: {f} is {mb:.0f} MB. GitHub rejects files over 100 MB.")
        sys.exit("Shrink or remove those files (or paste a link to the video instead of uploading it), then run update again.")
    try:
        hits = sorted(set(re.findall(r'[A-Za-z]:(?:\\\\|/)Users(?:\\\\|/)[^\\/"]+', CONFIG.read_text(encoding="utf-8"))))
    except OSError:
        hits = []
    for h in hits:
        print(f"NOTE: profile.json contains a personal path ({h}). Your repo is public, so anyone can read it.")
    mark = HERE / ".shrine_public_notice"
    if not mark.exists():
        print("NOTE: your GitHub repo is public. Besides the website (docs/) it contains profile.json (your settings),\n"
              "      uploads/ (your uploaded originals) and history.json (your playtime history). Nothing secret by default.")
        mark.write_text("shown", encoding="utf-8")


def wid(cfg, i):
    return cfg["widgets"][i].get("id") or f"w{i}"


def block_titles(cfg):
    t = dict(BUILTIN)
    for k, v in (cfg.get("section_titles") or {}).items():
        if v:
            t[k] = v
    fc = cfg.get("favorites_config") or {}
    if fc.get("title"):
        t["favorites"] = fc["title"]
    for i, w in enumerate(cfg["widgets"]):
        t[wid(cfg, i)] = w.get("title") or "Widget"
    for L in cfg.get("lists", []):
        if L.get("id"):
            t["list:" + L["id"]] = L.get("title") or "List"
    return t


def effective_layout(cfg):
    lay, ws = cfg.get("layout") or {}, cfg["widgets"]
    pick_ = lambda typ, side: [wid(cfg, i) for i, w in enumerate(ws) if w.get("type") == typ and bool(w.get("side")) == side]
    dm = ["favorites"] + pick_("gallery", False) + ["trophies", "bio"] + pick_("text", False) + ["setup_photo", "recent", "reviews"]
    ds = ["year", "activity", "playing", "setup_list"] + pick_("gallery", True) + pick_("text", True)
    known = set(block_titles(cfg))
    mm = [i for i in lay.get("main", []) if i in known]
    ss = [i for i in lay.get("side", []) if i in known]
    hid = [i for i in lay.get("hidden", []) if i in known]
    seen = set(mm + ss + hid)
    return mm + [i for i in dm if i not in seen], ss + [i for i in ds if i not in seen], hid


def fmt_h(h):
    """Playtime: exact minutes only under 10h ("3h 24m", "42m"); from 10h up, whole hours ("124h")."""
    hh, mm = divmod(int(round(float(h or 0) * 60)), 60)
    if hh >= 10:
        return f"{hh + (1 if mm >= 30 else 0):,}h"
    if hh == 0:
        return f"{mm}m"
    return f"{hh}h {mm:02d}m" if mm else f"{hh}h"


def fmt_n(n):
    n = float(n)
    return (f"{n / 1000:.1f}".rstrip("0").rstrip(".") + "k") if n >= 1000 else f"{int(round(n)):,}"


def md(t):
    t = esc(str(t or ""))
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    return re.sub(r"(https?://[^\s<]+)", r'<a href="\1" rel="noopener noreferrer">\1</a>', t)


def _hbar(label, value, maxv, fmt_value):
    pct = (value / maxv * 100) if maxv else 0
    return (f'<div class="hbar"><div class="hbar-label"><span>{esc(str(label))}</span>'
            f'<span class="muted">{esc(fmt_value)}</span></div>'
            f'<div class="hbar-track"><i style="width:{pct:.1f}%"></i></div></div>')


def build_stats(allg, unlocked, n_ach, tot_h, done_n, tot_a):
    avg_h = tot_h / len(allg) if allg else 0
    perfect_pct = (done_n / len(allg) * 100) if allg else 0
    kpis = (f'<div class="kpi"><b>{len(allg):,}</b><span>Games</span></div>'
            f'<div class="kpi"><b>{fmt_h(tot_h)}</b><span>Total playtime</span></div>'
            f'<div class="kpi"><b>{n_ach:,}</b><span>Achievements</span></div>'
            f'<div class="kpi"><b>{done_n}</b><span>Perfect games</span></div>')

    src_hours = {}
    for g in allg:
        src_hours[g["source"] or "Unknown"] = src_hours.get(g["source"] or "Unknown", 0) + g["hours"]
    src_max = max(src_hours.values()) if src_hours else 1
    src_bars = "".join(_hbar(k, v, src_max, fmt_h(v)) for k, v in sorted(src_hours.items(), key=lambda x: -x[1]))

    buckets = [("0%", 0, 0), ("1-25%", 1, 25), ("26-50%", 26, 50),
               ("51-75%", 51, 75), ("76-99%", 76, 99), ("100%", 100, 100)]
    bc = {b[0]: 0 for b in buckets}
    for g in allg:
        pct = 100 if g["done"] else (g["un"] / g["tot"] * 100 if g["tot"] else 0)
        for name, lo, hi in buckets:
            if lo <= pct <= hi:
                bc[name] += 1
                break
    bc_max = max(bc.values()) if bc else 1
    comp_bars = "".join(_hbar(k, v, bc_max, str(v)) for k, v in bc.items())

    yr = Counter()
    for x, _gg in unlocked:
        t = ts(x.get("time"))
        if t > 0:
            yr[datetime.fromtimestamp(t).year] += 1
    yr_max = max(yr.values()) if yr else 1
    yr_bars = "".join(_hbar(y, n, yr_max, str(n)) for y, n in sorted(yr.items(), reverse=True))

    top_max = allg[0]["hours"] if allg else 1
    top_bars = "".join(_hbar(g["title"], g["hours"], top_max, fmt_h(g["hours"])) for g in allg[:10])

    avg_line = (f'<div class="hbar"><div class="hbar-label"><span>Average per game</span>'
                f'<span class="muted">{fmt_h(avg_h)}</span></div></div>'
                f'<div class="hbar"><div class="hbar-label"><span>Perfect-game rate</span>'
                f'<span class="muted">{perfect_pct:.1f}%</span></div></div>')

    no = '<div class="muted">No data yet.</div>'
    return (f'<div class="kpis">{kpis}</div>'
            f'<div class="stats-grid">'
            f'<div class="stat-card"><h3>Playtime by source</h3>{src_bars or no}</div>'
            f'<div class="stat-card"><h3>Completion breakdown</h3>{comp_bars or no}</div>'
            f'<div class="stat-card"><h3>Achievements by year</h3>{yr_bars or no}</div>'
            f'<div class="stat-card"><h3>Top 10 most played</h3>{top_bars or no}</div>'
            f'<div class="stat-card"><h3>Overview</h3>{avg_line}</div>'
            f'</div>')


def render(cfg, games, out, embed, studio=False):
    cache = {}
    SI0 = cfg.get("site") or {}

    def img(p):
        if not p:
            return ""
        p = str(p)
        if p.startswith("data:"):
            return p
        if p.startswith(("http://", "https://")):
            lp = fetch_remote(p, download=not studio) if SI0.get("localize_images", True) else None
            if not lp:
                return p
            p = str(lp)
        f = Path(p)
        f = f if f.is_absolute() else HERE / f
        if not f.is_file():
            return ""
        if f not in cache:
            if embed:
                mime = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                cache[f] = f"data:{mime};base64," + base64.b64encode(f.read_bytes()).decode()
            else:
                name = _fhash(f) + f.suffix.lower()
                dst = out / "assets" / name
                if not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, dst)
                USED.add(name)
                cache[f] = "assets/" + name
        return cache[f]

    P, T, S, ov = cfg["profile"], cfg["theme"], cfg["stat_overrides"], cfg["overrides"]
    ST = cfg.get("section_titles") or {}
    FC = cfg.get("favorites_config") or {}
    WC = cfg.get("widget_config") or {}
    try: fav_cols = max(1, min(10, int(FC.get("columns", 5))))
    except (TypeError, ValueError): fav_cols = 5
    try: fav_max = max(0, int(FC.get("max", 0)))
    except (TypeError, ValueError): fav_max = 0
    try: crown_idx = int(FC.get("crown_index", 0))
    except (TypeError, ValueError): crown_idx = 0
    try: recent_count = max(1, min(20, int(WC.get("recent_count", 5))))
    except (TypeError, ValueError): recent_count = 5
    try: trophy_count = max(1, min(200, int(WC.get("trophy_count", 30))))
    except (TypeError, ValueError): trophy_count = 30

    games = {k: g for k, g in games.items() if not (ov.get(k) or ov.get(g["title"]) or {}).get("hide")}
    allg = sorted(games.values(), key=lambda g: -g["hours"])
    blocks = {}

    def st(key, default):
        return ST.get(key) or default

    def add(bid, title, body):
        if body:
            blocks[bid] = (title, body)

    def gcard(g, crown=False, date=False, name=False, attrs="", eager=False):
        c = img(g["cover"])
        try:
            pos = (f' style="object-position:{float(g.get("cover_x", 50)):.0f}% {float(g.get("cover_y", 50)):.0f}%"'
                   if ("cover_x" in g or "cover_y" in g) else "")
        except (TypeError, ValueError):
            pos = ""
        pic = f'<img src="{c}"{pos} alt="{esc(g["title"])}" loading="{"eager" if eager else "lazy"}" decoding="async">' if c else f'<div class="ph">{esc(g["title"])}</div>'
        if g["done"]:
            right = f'<span class="ok">{TROPHY}100%</span>'
        elif g["tot"]:
            right = f'<span>{TROPHY}{g["un"]}/{g["tot"]}</span>'
        else:
            right = ""
        dt = f'<div class="dt">{esc(fmt_date(g["last"]).split(",")[0])}</div>' if date and g["last"] else ""
        nm = f'<div class="nm">{esc(g["title"])}</div>' if name else ""
        ed = f'<button class="edit" data-key="{esc(g["key"])}" type="button" title="Edit">&#9998;</button>' if studio else ""
        return (f'<div class="gw" data-gk="{esc(g["key"])}" tabindex="0" role="button" aria-label="{esc(g["title"])} details" {attrs}>{CROWN if crown else ""}<div class="{"gc crown" if crown else "gc"}">{pic}{ed}'
                f'<div class="ov"><span>{CLOCK}{fmt_h(g["hours"])}</span>{right}</div></div>{nm}{dt}</div>')

    def gal(i):
        im = img(i.get("image"))
        head, _, sub = (i.get("caption") or "").partition("|")
        cap = f'<div class="cap"><b>{esc(head.strip())}</b><span>{esc(sub.strip())}</span></div>' if head.strip() else ""
        crown = bool(i.get("crown"))
        return (f'<div class="gw">{CROWN if crown else ""}<div class="{"gc sq crown" if crown else "gc sq"}">'
                f'<img src="{im}" alt="{esc(head.strip())}" loading="lazy" decoding="async">{cap}</div></div>')

    def arow(n, ic, gt, dt, d, dts=0):
        i = img(ic)
        inner = f'<img src="{i}" alt="{esc(n)}" loading="lazy" decoding="async">' if i else '<div class="ai">&#9733;</div>'
        sub = esc(gt) + (" &middot; " + esc(dt) if dt else "")
        return (f'<div class="a">{inner}<div><b>{esc(n)}</b><div class="muted">{sub}</div>'
                f'{"<div class=muted>" + esc(d) + "</div>" if d else ""}</div></div>')

    cv = lambda g: 1.0 if g["done"] else (g["un"] / g["tot"] if g["tot"] else 0.0)
    done_n = sum(1 for g in allg if g["done"])
    n_ach = sum(g["un"] for g in allg)
    tot_h = sum(g["hours"] for g in allg)

    def stat(label, key, val):
        if key in S:
            return f'<div><b>{esc(str(S[key]))}</b><span>{label}</span></div>'
        if val < 1000:
            return f'<div><b data-count="{int(val)}">{int(val)}</b><span>{label}</span></div>'
        return f'<div><b>{fmt_n(val)}</b><span>{label}</span></div>'

    links = "".join(f'<a href="{esc(l["url"])}" rel="noopener noreferrer">{esc(l["label"])}</a>' for l in P["links"])
    av = img(P["avatar"])
    av_html = (f'<img class="av" src="{av}" fetchpriority="high" alt="{esc(P["name"])}">' if av
               else f'<div class="av ph-av">{esc((P["name"] or "?")[0].upper())}</div>')
    FR = P.get("frame") or {}
    avw_cls = "avw f-%s s-%s" % (esc(str(FR.get("style") or "spin")), esc(str(FR.get("shape") or "circle")))
    avw_style = f' style="--fc:{esc(str(FR["color"]))}"' if FR.get("color") else ""
    fimg = img(FR.get("image")) if FR.get("image") else ""
    frame_img = f'<img class="frame-img" src="{fimg}" alt="">' if fimg else ""
    hero = (f'<header class="hd"><div class="who"><div class="{avw_cls}"{avw_style}>{av_html}{frame_img}</div><div><h1>{esc(P["name"])}'
            f'<span class="badge">{esc(P["title"])}</span></h1><div class="links">{links}</div></div></div>'
            f'<div class="hs">{stat("Games", "games", len(allg))}{stat("100%", "completed", done_n)}'
            f'{stat("Achievements", "achievements", n_ach)}{stat("Hours", "hours", tot_h)}</div></header>')

    unlocked = sorted(((x, gg) for gg in allg for x in gg["ach"] if x["unlocked"]), key=lambda t: -ts(t[0]["time"]))

    # ---- Favorites ----
    favs = [f for f in (find(games, r) for r in cfg["favorites"]) if f]
    if not favs:
        favs = allg[:fav_max or 5]
    elif fav_max > 0:
        favs = favs[:fav_max]
    if favs:
        fav_title = FC.get("title") or st("favorites", "Favorite Games")
        grid_style = f'style="--cols:{fav_cols}"'
        cards = "".join(gcard(g, crown=(i == crown_idx and crown_idx >= 0), eager=True) for i, g in enumerate(favs))
        add("favorites", fav_title, f'<div class="g5 pt" {grid_style}>{cards}</div>')

    # ---- Trophies ----
    shown = []
    for ref in cfg["showcase_achievements"]:
        gk, _, an = ref.partition("|")
        gg = find(games, gk)
        x = next((x for x in gg["ach"] if x["name"].lower() == an.strip().lower()), None) if gg else None
        if x:
            shown.append((x["name"], x.get("icon_path"), gg["title"]))
    if not shown:
        shown = [(x["name"], x.get("icon_path"), gg["title"]) for x, gg in unlocked[:trophy_count]]
    for c in cfg["custom_achievements"]:
        if c.get("title"):
            shown.append((c["title"], c.get("icon"), c.get("game", "")))
    if shown:
        cells = ""
        for n, ic, gt in shown:
            i = img(ic)
            inner = f'<img src="{i}" alt="{esc(n)}" loading="lazy" decoding="async">' if i else "&#9733;"
            cells += f'<div class="tp" data-tt="{esc(n)}" data-ts="{esc(gt)}">{inner}</div>'
        dup = cells + cells
        add("trophies", st("trophies", "Trophy Showcase"),
            f'<div class="car"><div class="tps"><div class="tps-track">{dup}</div></div></div>')

    bio = P["bio"].strip()
    if bio and bio != "Write something about yourself.":
        add("bio", st("bio", "Bio"), f'<div class="prose">{md(bio)}</div>')
    stp = cfg.get("setup") or {}
    st_photo = stp.get("photo") or ""
    st_items = stp.get("items") or []
    if img(st_photo):
        add("setup_photo", st("setup_photo", "Setup"), f'<img class="setimg" src="{img(st_photo)}" alt="Setup">')

    # ---- Recent ----
    rec = sorted((g for g in allg if g["last"]), key=lambda g: -ts(g["last"]))[:recent_count]
    if rec:
        add("recent", st("recent", "Recent Games"), '<div class="g5">' + "".join(gcard(g, date=True) for g in rec) + "</div>")

    # ---- Reviews ----
    rv = ""
    for r in cfg.get("reviews", []):
        g = find(games, r.get("game", ""))
        c = img(g["cover"]) if g else img(r.get("cover"))
        n = max(0, min(5, int(r.get("rating") or 0)))
        pic = f'<img src="{c}" alt="">' if c else ""
        rv += (f'<article class="rv">{pic}<div><b>{esc(g["title"] if g else r.get("game", ""))}</b> '
               f'<span class="muted">{esc(r.get("date", ""))}</span>'
               f'<div class="stars">{"&#9733;" * n}{"&#9734;" * (5 - n)}</div><h4>{esc(r.get("headline", ""))}</h4>'
               f'<div class="prose">{md(r.get("text", ""))}</div></div></article>')
    add("reviews", st("reviews", "Reviews"), rv)

    # ---- Year ----
    yr = datetime.now().year
    played = sum(1 for g in allg if ts(g["last"]) > 0 and datetime.fromtimestamp(ts(g["last"])).year == yr)
    tot_a = sum(g["tot"] for g in allg)
    mini = lambda v, l: f'<div><b>{v}</b><span>{l}</span></div>'
    add("year", str(yr), '<div class="ov3">' + mini(played, "Played") + mini(fmt_n(tot_h / len(allg)) if allg else 0, "Avg. hours")
        + mini(f"{round(100 * n_ach / tot_a) if tot_a else 0}%", "Unlocked") + '</div>'
        '<button class="sbtn" data-t="games" type="button">Show games</button>')

    # ---- Currently Playing ----
    hist = [h_ for h_ in load_history() if isinstance(h_, dict) and h_.get("t")]
    try:
        if len(hist) >= 2:
            tot_ = lambda s_: sum((s_.get("g") or {}).values())
            cur_ = tot_(hist[-1])
            hl = lambda a, b: f'<div class="hl"><span>{a}</span><b>{b}</b></div>'
            rows_ = ""
            for days_, label_ in ((7, "Last 7 days"), (30, "Last 30 days")):
                ref_ = next((s_ for s_ in reversed(hist) if _days_ago(s_["t"]) >= days_), None)
                if ref_:
                    rows_ += hl(label_, "+" + fmt_h(max(0, cur_ - tot_(ref_))))
            if not rows_:
                rows_ = hl("Since " + hist[0]["t"][:10], "+" + fmt_h(max(0, cur_ - tot_(hist[0]))))
            wk = {}
            for a_, b_ in zip(hist, hist[1:]):
                d_ = datetime.fromisoformat(b_["t"]).date()
                k_ = d_ - timedelta(days=d_.weekday())
                wk[k_] = wk.get(k_, 0) + max(0, tot_(b_) - tot_(a_))
            wks = sorted(wk)[-12:]
            mx_ = max((wk[w_] for w_ in wks), default=0) or 1
            bars_ = "".join(f'<i style="height:{max(4, round(100 * wk[w_] / mx_))}%" title="Week of {w_:%b %d}: +{fmt_h(wk[w_])}"></i>' for w_ in wks)
            add("activity", "Activity", f'{rows_}<div class="bars">{bars_}</div><div class="muted">Hours per week, from your update history</div>')
    except (ValueError, KeyError, TypeError):
        pass
    cp = cfg["currently_playing"]
    g = find(games, cp["game"]) if cp["game"] else None
    if g:
        c = img(g["cover"])
        pct = int(100 * g["un"] / g["tot"]) if g["tot"] else 0
        tro = f'<div class="muted">{TROPHY} {g["un"]} / {g["tot"]}</div>' if g["tot"] else ""
        note = f'<div class="muted">{esc(cp.get("note", ""))}</div>' if cp.get("note") else ""
        pic = f'<img src="{c}" alt="">' if c else ""
        add("playing", st("playing", "Currently Playing"), f'<div class="cp">{pic}<div><b>{esc(g["title"])}</b>'
            f'<div class="muted">{CLOCK} {fmt_h(g["hours"])}</div>{tro}{note}</div></div>'
            + (f'<div class="bar"><i style="width:{pct}%"></i></div>' if g["tot"] else ""))

    add("setup_list", st("setup_list", "Setup"),
        "".join(f'<div class="su"><b>{esc(i.get("value",""))}</b><span class="muted">{esc(i.get("label",""))}</span></div>'
                for i in st_items))

    # ---- Widgets ----
    for i, w in enumerate(cfg["widgets"]):
        if w.get("type") == "text":
            add(wid(cfg, i), w.get("title", ""), f'<div class="prose">{md(w.get("text", ""))}</div>' if w.get("text") else "")
        elif w.get("type") == "gallery":
            items = [it for it in w.get("items", []) if img(it.get("image"))]
            add(wid(cfg, i), w.get("title", ""), '<div class="g5 pt">' + "".join(gal(it) for it in items) + "</div>" if items else "")

    # ---- Lists ----
    for L in cfg.get("lists", []):
        lid = L.get("id")
        if not lid:
            continue
        title = L.get("title") or "List"
        desc = (f'<div class="prose muted" style="margin-top:-6px;margin-bottom:14px">'
                f'{md(L.get("description",""))}</div>') if L.get("description") else ""
        mode = L.get("mode", "flat")
        if mode == "tier":
            tiers = L.get("tiers") or []
            if not tiers:
                continue
            rows = ""
            for t in tiers:
                color = t.get("color") or "#8a8a90"
                tiles = ""
                for k in t.get("items", []):
                    gg = find(games, k)
                    if not gg:
                        continue
                    c = img(gg["cover"])
                    pic = (f'<img src="{c}" alt="{esc(gg["title"])}" loading="lazy" decoding="async">'
                           if c else f'<div class="ph">{esc(gg["title"])}</div>')
                    tiles += f'<div class="tier-tile" title="{esc(gg["title"])}">{pic}</div>'
                rows += (f'<div class="tier-row">'
                         f'<div class="tier-label" style="--tier-c:{esc(color)}">{esc(t.get("name","?"))}</div>'
                         f'<div class="tier-items">{tiles or "<span class=muted>empty</span>"}</div>'
                         f'</div>')
            add("list:" + lid, title, desc + f'<div class="tier-list">{rows}</div>')
        elif mode == "ranked":
            keys = L.get("items") or []
            if not keys:
                continue
            cells = ""
            idx = 0
            for k in keys:
                gg = find(games, k)
                if not gg:
                    continue
                idx += 1
                cells += (f'<div class="rank-item">'
                          f'<div class="rank-num">{idx}</div>{gcard(gg)}</div>')
            add("list:" + lid, title, desc + f'<div class="g5 rank-grid">{cells}</div>')
        else:
            keys = L.get("items") or []
            if not keys:
                continue
            cells = "".join(gcard(gg) for gg in (find(games, k) for k in keys) if gg)
            add("list:" + lid, title, desc + f'<div class="g5">{cells}</div>')

    mm, ss, hid = effective_layout(cfg)

    def place(ids, side):
        o = ""
        for b in ids:
            if b in hid or b not in blocks:
                continue
            t, body = blocks[b]
            o += (f'<div class="sb rv-on"><h3>{esc(t)}</h3>{body}</div>' if side
                  else f'<section class="rv-on"><h2>{esc(t)}</h2>{body}</section>')
        return o

    main_html, side_html = place(mm, False), place(ss, True)

    lists_tab_html = ""
    for L in cfg.get("lists", []):
        lid = L.get("id")
        if not lid:
            continue
        key = "list:" + lid
        if key in blocks:
            t, body = blocks[key]
            lists_tab_html += f'<section class="rv-on"><h2>{esc(t)}</h2>{body}</section>'

    gst = lambda g: "done" if g["done"] else ("prog" if g["un"] > 0 else "none")
    # ---- Games tab ----
    all_cards = "".join(gcard(g, name=True, attrs=f'data-name="{esc(g["title"].lower())}" data-h="{g["hours"]}" '
                              f'data-c="{cv(g):.3f}" data-last="{int(ts(g["last"]))}" data-ua="{g["un"]}" data-st="{gst(g)}"') for g in allg)
    games_panel = ('<div class="tools"><input id="q" placeholder="Search games..." aria-label="Search games"><select id="srt" aria-label="Sort games">'
                   '<option value="h">Most played</option><option value="r">Recently played</option><option value="a">Most achievements</option>'
                   '<option value="n">Name</option><option value="c">Completion</option></select></div>'
                   '<div class="fchips" id="gchips"><button class="on" data-st="all" type="button">All</button><button data-st="done" type="button">100%</button>'
                   '<button data-st="prog" type="button">In progress</button><button data-st="none" type="button">Not started</button><span class="muted" id="gcount"></span></div>'
                   f'<div class="g6" id="allg">{all_cards}</div><div class="muted" id="gempty" hidden style="padding:30px;text-align:center">No games match.</div>')

    # ---- Achievements tab: JSON-backed for grouped rendering ----
    ach_limit = 2000
    ach_slice = unlocked[:ach_limit]
    truncated = len(unlocked) > ach_limit
    ach_data = []
    for x, gg in ach_slice:
        ach_data.append({
            "name": x["name"],
            "game": gg["title"],
            "desc": x.get("desc") or "",
            "ts": ts(x.get("time")),
            "icon": img(x.get("icon_path")),
            "date": fmt_date(x.get("time")),
        })
    ach_json = json.dumps(ach_data, ensure_ascii=False).replace("<", "\\u003c")
    fallback_rows = "".join(
        arow(x["name"], x.get("icon_path"), gg["title"], fmt_date(x.get("time")), x["desc"], ts(x.get("time")))
        for x, gg in ach_slice)
    fallback_html = (f'<div class="achs">{fallback_rows}</div>' if fallback_rows
                     else '<div class="muted" style="padding:20px;text-align:center">No achievements unlocked yet.</div>')
    count_text = f'{len(unlocked):,} unlocked' + (f' (showing {ach_limit:,})' if truncated else '')
    ach_panel = ('<div class="tools">'
                 '<select id="achg" aria-label="Group achievements">'
                 '<option value="dn">Newest first</option>'
                 '<option value="do">Oldest first</option>'
                 '<option value="g">By game</option>'
                 '<option value="n">By name</option>'
                 '</select>'
                 f'<span class="muted" style="align-self:center;margin-left:auto">{count_text}</span>'
                 '</div>'
                 f'<div id="achgrid">{fallback_html}</div>'
                 f'<script type="application/json" id="achData">{ach_json}</script>')

    stats_panel = build_stats(allg, unlocked, n_ach, tot_h, done_n, tot_a)

    tab_buttons = ['<button class="on" data-t="profile" type="button">Profile</button>',
                   f'<button data-t="games" type="button">Games<sup>{len(allg)}</sup></button>',
                   f'<button data-t="trophies" type="button">Achievements<sup>{n_ach:,}</sup></button>',
                   '<button data-t="stats" type="button">Stats</button>']
    if lists_tab_html:
        tab_buttons.append(f'<button data-t="lists" type="button">Lists<sup>{len(cfg.get("lists", []))}</sup></button>')
    tabs = '<nav class="tabs" role="tablist" aria-label="Profile sections">' + "".join(aria_tab(b) for b in tab_buttons) + '</nav>'

    lists_panel = f'<div class="panel" role="tabpanel" id="panel-lists" aria-labelledby="tab-lists" data-p="lists" hidden>{lists_tab_html}</div>' if lists_tab_html else ""

    # ---- Wallpaper ----
    wp_raw = T.get("wallpaper") or ""
    wp_is_video = bool(wp_raw) and is_video_path(wp_raw)
    wp = img(wp_raw) if wp_raw else ""
    try: dim = max(0, min(100, int(T.get("wallpaper_dim", 65))))
    except (TypeError, ValueError): dim = 65
    try: page_op = max(0, min(100, int(T.get("page_opacity", 0))))
    except (TypeError, ValueError): page_op = 0
    dim_lo = min(1.0, dim * 0.70 / 100.0)
    dim_hi = min(1.0, dim * 1.10 / 100.0)
    overlay_css = f"linear-gradient(rgba(0,0,0,{dim_lo:.3f}),rgba(0,0,0,{dim_hi:.3f}))"

    body_class = ("wpv" if wp_is_video and wp else ("wp" if wp else ""))
    if not wp and str(T.get("bg_style") or "solid") in ("gradient", "grid", "dots", "scan"):
        body_class = "bgs-" + str(T["bg_style"])
    wp_video_html = (f'<div class="wpbg" aria-hidden="true">'
                     f'<video autoplay muted loop playsinline preload="auto" src="{wp}"></video>'
                     f'<div class="wpbg-ov"></div></div>') if (wp_is_video and wp) else ""
    page_bg = f"color-mix(in srgb,var(--bg) {page_op}%,transparent)" if wp else "var(--bg)"
    music = img(T["music"])
    fam = re.sub(r"[^A-Za-z0-9 \-]", "", str(T.get("font_name") or "")).strip()
    fam_css = f'"{fam}",' if fam else ""
    fam_link = (f'<link href="https://fonts.googleapis.com/css2?family={fam.replace(" ", "+")}:wght@400;500;600;700&display=swap" rel="stylesheet">' if fam else "")
    font_css = self_host_fonts(["Inter"] + ([fam] if fam else []), out) if (SI0.get("self_host_fonts", True) and not embed) else ""
    font_tags = (f"<style>{font_css}</style>" if font_css else
                 '<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
                 '<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">' + fam_link)
    try:
        _h = str(T["background"]).lstrip("#")
        _h = "".join(c * 2 for c in _h) if len(_h) == 3 else _h
        scheme = "light" if (0.2126 * int(_h[0:2], 16) + 0.7152 * int(_h[2:4], 16) + 0.0722 * int(_h[4:6], 16)) / 255 > 0.55 else "dark"
    except (ValueError, IndexError, KeyError):
        scheme = "dark"
    bd = str(T.get("border_color") or "")
    bd_css = f"--bd:{esc(bd)};" if bd else ""
    sh = {"soft": "0 8px 24px rgba(0,0,0,.35)", "glow": "0 0 18px color-mix(in srgb,var(--accent) 38%,transparent)",
          "hard": "4px 4px 0 var(--accent)"}.get(str(T.get("shadow") or ""), "none")
    try:
        bw = max(0, min(8, int(float(T.get("border_width", 1)))))
    except (TypeError, ValueError):
        bw = 1
    vars_ = (f':root{{color-scheme:{scheme};--bg:{T["background"]};--card:{T["card"]};--text:{T["text"]};--muted:{T["muted"]};'
             f'--accent:{T["accent"]};--font:{fam_css}"Inter",{T["font"]};--bw:{bw}px;--sh:{sh};{bd_css}--r:{T.get("radius", 4)}px;--w:{T.get("width", 1160)}px;'
             f'--line:color-mix(in srgb,{T["text"]} 14%,transparent);--good:#3ddc84;'
             f'--wp-ov:{overlay_css};--page-bg:{page_bg};'
             + ((f'--wp:url("{wp}");') if wp and not wp_is_video else "") + "}")

    SI = cfg.get("site") or {}
    lang = re.sub(r"[^A-Za-z\\-]", "", str(SI.get("lang") or "en")) or "en"
    base = str(SI.get("url") or "").strip().rstrip("/")
    desc = P["bio"].strip().replace("\\n", " ")[:160] or f"{len(allg)} games, {n_ach:,} achievements, {fmt_n(tot_h)} hours played"
    og_img = av if av.startswith(("http://", "https://")) else (f"{base}/{av.lstrip('/')}" if (av and base and not av.startswith("data:")) else "")
    if av:
        icon_href = av
    else:
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="%s"/>'
               '<text x="32" y="45" font-size="36" text-anchor="middle" font-family="sans-serif" font-weight="700" fill="%s">%s</text></svg>'
               % (T["card"], T["accent"], esc((P["name"] or "?")[:1].upper())))
        icon_href = "data:image/svg+xml," + urllib.parse.quote(svg)
    og = (f'<meta name="description" content="{esc(desc)}">'
          f'<meta property="og:type" content="profile"><meta property="og:title" content="{esc(P["name"])} - gamer profile">'
          f'<meta property="og:description" content="{len(allg)} games &middot; {n_ach:,} achievements &middot; {fmt_n(tot_h)} hours">'
          + (f'<meta property="og:image" content="{esc(og_img)}">' if og_img else "")
          + (f'<meta property="og:url" content="{esc(base)}/"><link rel="canonical" href="{esc(base)}/">' if base else "")
          + ('<meta name="robots" content="noindex,nofollow">' if SI.get("noindex") else "")
          + f'<meta name="theme-color" content="{esc(T["background"])}"><link rel="icon" href="{esc(icon_href)}">')
    foot_html = (f'<footer class="foot">Last updated {datetime.now():%b %d, %Y} &middot; Made with Shrine</footer>' if SI.get("footer", True) else "")
    ov_ = cfg["overrides"]
    ref30 = next((x_ for x_ in reversed(hist) if _days_ago(x_["t"]) >= 30), None)
    gd = {}
    for g_ in allg:
        acts = [[(x["name"] or "")[:90], (x.get("desc") or "")[:140], 1 if x["unlocked"] else 0,
                 fmt_date(x.get("time")) if x["unlocked"] else "", img(x.get("icon_path")) if x["unlocked"] else ""] for x in g_["ach"]]
        pd_ = ""
        if ref30 and not (ov_.get(g_["key"]) or {}).get("hours") and g_["key"] in (ref30.get("g") or {}):
            dh = g_["hours"] - ref30["g"][g_["key"]]
            pd_ = fmt_h(dh) if dh >= 0.2 else ""
        gd[g_["key"]] = {"t": g_["title"], "h": fmt_h(g_["hours"]), "l": fmt_date(g_["last"]) if g_["last"] else "", "c": img(g_["cover"]),
                         "u": g_["un"], "n": g_["tot"], "d": bool(g_["done"]), "a": acts, "p": pd_}
    gd_json = json.dumps(gd, ensure_ascii=False, separators=(",", ":")).replace("<", "\\\\u003c")
    return (
        f'<!doctype html><html lang="{lang}" data-scale="{esc(str(T.get("scale", "auto")))}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'{font_tags}'
        f'<title>{esc(P["name"])} &middot; Game profile</title><style>{vars_}{CSS}</style>{ZOOM_JS}{og}{NOSCRIPT}</head>'
        f'<body class="{body_class}">{wp_video_html}<div class="page">{hero}{tabs}'
        f'<div class="panel" role="tabpanel" id="panel-profile" aria-labelledby="tab-profile" data-p="profile"><div class="two{"" if side_html else " one"}"><div>{main_html}</div>'
        f'{f"<aside>{side_html}</aside>" if side_html else ""}</div></div>'
        f'<div class="panel" role="tabpanel" id="panel-games" aria-labelledby="tab-games" data-p="games" hidden>{games_panel}</div>'
        f'<div class="panel" role="tabpanel" id="panel-trophies" aria-labelledby="tab-trophies" data-p="trophies" hidden>{ach_panel}</div>'
        f'<div class="panel" role="tabpanel" id="panel-stats" aria-labelledby="tab-stats" data-p="stats" hidden>{stats_panel}</div>'
        f'{lists_panel}{foot_html}'
        f'</div>'
        + (f'<audio controls loop src="{music}"></audio>' if music else "")
        + f'<script type="application/json" id="gameData">{gd_json}</script>' + SCRIPT + (STUDIO_BRIDGE if studio else "") + "</body></html>"
    )


def build(cfg, embed=False, dest=None, studio=False, out_dir=None):
    with BUILD_LOCK:
        games = finalize(cfg, load_games(cfg))
        out = Path(out_dir or cfg["output_dir"])
        out = out if out.is_absolute() else HERE / out
        if dest:
            doc = render(cfg, games, out, True, studio=False)
            dest.write_text(doc, encoding="utf-8")
            print(f"Wrote {dest} ({dest.stat().st_size // 1024} KB)")
            return out
        USED.clear()
        out.mkdir(parents=True, exist_ok=True)
        (out / "index.html").write_text(render(cfg, games, out, False, studio=studio), encoding="utf-8")
        (out / ".nojekyll").touch()
        SI_ = cfg.get("site") or {}
        rb, cn, dom = out / "robots.txt", out / "CNAME", str(SI_.get("cname") or "").strip()
        if SI_.get("noindex"):
            rb.write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
        elif rb.exists():
            rb.unlink()
        if dom:
            cn.write_text(dom + "\n", encoding="utf-8")
        elif cn.exists():
            cn.unlink()
        ad = out / "assets"
        if ad.is_dir():  # drop images nothing references any more
            for x in ad.iterdir():
                if x.is_file() and x.name not in USED:
                    x.unlink()
        print(f"Built {out / 'index.html'} ({len(games)} games)")
        return out


def games_summary(cfg):
    games = finalize(cfg, load_games(cfg))
    return [{"key": g["key"], "title": g["title"], "hours": g["hours"], "done": g["done"], "cover": g.get("cover", "")} for g in games.values()]


def clean(cfg):
    for k, o in list(cfg.get("overrides", {}).items()):
        o = {f: v for f, v in o.items() if v not in ("", None) and not (f == "hide" and v is False)}
        if o:
            cfg["overrides"][k] = o
        else:
            del cfg["overrides"][k]
    cfg["stat_overrides"] = {k: v for k, v in cfg.get("stat_overrides", {}).items() if v not in ("", None)}
    cfg["profile"]["links"] = [l for l in cfg["profile"].get("links", []) if l.get("url")]
    return cfg


def serve_studio():
    import urllib.parse, traceback, webbrowser
    PREVIEW, up = HERE / "preview", HERE / "uploads"
    build(load_cfg(), studio=True, out_dir=PREVIEW)

    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(PREVIEW), **k)

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            raw = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _json(self, code, payload):
            self._send(code, json.dumps(payload))

        def _guard(self, post=False):
            """Only this page may talk to the Studio: blocks other websites and DNS-rebinding tricks."""
            port = self.server.server_address[1]
            if self.headers.get("Host", "") not in (f"localhost:{port}", f"127.0.0.1:{port}"):
                self.send_error(403, "Bad host")
                return False
            if post:
                org = self.headers.get("Origin")
                if (org and org not in (f"http://localhost:{port}", f"http://127.0.0.1:{port}")) or self.headers.get("X-Shrine") != "1":
                    self.send_error(403, "Forbidden")
                    return False
            return True

        def do_GET(self):
            if not self._guard():
                return
            path = urllib.parse.urlparse(self.path).path
            if path in ("/", "/studio"):
                return self._send(200, STUDIO_SHELL, "text/html; charset=utf-8")
            if path == "/api/state":
                c = load_cfg()
                mm, ss, hid = effective_layout(c)
                return self._json(200, {"config": c, "games": games_summary(c), "titles": block_titles(c),
                                        "layout": {"main": mm, "side": ss, "hidden": hid}, "defaults": DEFAULT})
            if path == "/api/img":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                f = Path(q.get("p", [""])[0]).resolve()
                roots = [lyma_dir(load_cfg()).resolve(), HERE.resolve()]
                if f.is_file() and f.suffix.lower() in IMG_EXT and any(r == f or r in f.parents for r in roots):
                    return self._send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream")
                return self.send_error(404)
            if path == "/api/backups":
                bs = sorted((HERE / "backups").glob("profile-*.json"), key=lambda f: -f.stat().st_mtime) if (HERE / "backups").is_dir() else []
                return self._json(200, {"files": [{"name": f.name, "size": f.stat().st_size, "mtime": f.stat().st_mtime} for f in bs]})
            if path == "/api/assets":
                kinds = {"image": (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif", ".bmp"), "video": (".webm", ".mp4", ".mov", ".m4v", ".ogv"),
                         "audio": (".mp3", ".ogg", ".wav", ".m4a", ".flac")}
                fs = sorted((f for f in up.glob("*") if f.is_file()), key=lambda f: -f.stat().st_mtime) if up.is_dir() else []
                kind = lambda f: next((k for k, e in kinds.items() if f.suffix.lower() in e), "file")
                return self._json(200, {"files": [{"name": f.name, "path": "uploads/" + f.name, "size": f.stat().st_size, "kind": kind(f)} for f in fs]})
            if path.startswith("/uploads/"):
                f = (up / urllib.parse.unquote(path[len("/uploads/"):])).resolve()
                if f.is_file() and up.resolve() in f.parents:
                    return self._send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream")
                return self.send_error(404)
            return super().do_GET()

        def do_POST(self):
            if not self._guard(True):
                return
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                if self.path == "/api/save":
                    saved = save_cfg(clean(json.loads(raw.decode("utf-8"))))
                    build(saved, studio=True, out_dir=PREVIEW)
                    return self._json(200, {"ok": True})
                if self.path == "/api/refresh":
                    c = load_cfg()
                    load_games(c, force=True)
                    build(c, studio=True, out_dir=PREVIEW)
                    return self._json(200, {"ok": True, "games": games_summary(c)})
                if self.path == "/api/publish":
                    r = subprocess.run([sys.executable, str(HERE / "shrine.py"), "update"], cwd=str(HERE), stdin=subprocess.DEVNULL, capture_output=True,
                                       encoding="utf-8", errors="replace", timeout=900,
                                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                    return self._json(200, {"ok": r.returncode == 0, "output": (r.stdout + r.stderr).strip()})
                if self.path.startswith("/api/restore"):
                    q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    name = q.get("name", [""])[0]
                    src = HERE / "backups" / name
                    if not re.fullmatch(r"profile-\d{8}-\d{6}\.json", name) or not src.is_file():
                        return self._json(404, {"ok": False, "error": "no such backup"})
                    shutil.copy2(CONFIG, HERE / "backups" / f"profile-{datetime.now():%Y%m%d-%H%M%S}-before-restore.json")
                    shutil.copy2(src, CONFIG)
                    build(load_cfg(), studio=True, out_dir=PREVIEW)
                    return self._json(200, {"ok": True})
                if self.path.startswith("/api/asset-delete"):
                    q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    f = (up / q.get("name", [""])[0]).resolve()
                    if f.is_file() and up.resolve() in f.parents:
                        f.unlink()
                    return self._json(200, {"ok": True})
                if self.path.startswith("/api/upload"):
                    q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    name = re.sub(r"[^A-Za-z0-9._-]", "_", q.get("name", ["file"])[0])
                    up.mkdir(exist_ok=True)
                    fn = hashlib.md5(raw).hexdigest()[:8] + "_" + name
                    (up / fn).write_bytes(raw)
                    return self._json(200, {"path": "uploads/" + fn})
            except Exception as e:
                traceback.print_exc()
                return self._json(500, {"ok": False, "error": str(e)})
            self.send_error(404)

    srv = None
    for port in range(8000, 8011):
        try:
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
            break
        except OSError:
            continue
    if srv is None:
        sys.exit("Ports 8000-8010 are all busy. Close the other Shrine window (or whatever is using them) and try again.")
    url = f"http://localhost:{srv.server_address[1]}/studio"
    print(f"Shrine Studio at {url}  (Ctrl+C to stop)")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    srv.serve_forever()


def git(*args, live=False):
    if live:
        return subprocess.run(["git", *args], cwd=str(HERE)).returncode, ""
    r = subprocess.run(["git", *args], cwd=str(HERE), capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr).strip()


def repo_ok():
    """True only if THIS folder is the root of a git repo (not just inside some parent repo)."""
    rc, top = git("rev-parse", "--show-toplevel")
    return rc == 0 and Path(top).resolve() == HERE


def pages_url():
    rc, url = git("remote", "get-url", "origin")
    m = re.search(r"github\.com[:/]([^/]+)/(.+?)(?:\.git)?/?$", url) if rc == 0 else None
    if not m:
        return ""
    user, repo = m.group(1).lower(), m.group(2)
    return f"https://{user}.github.io/" + ("" if repo.lower() == f"{user}.github.io" else repo + "/")


GITIGNORE = "preview/\nsite/\n__pycache__/\n*.bak*\nshrine_export.html\n.cache/\nbackups/\n.shrine_public_notice\n"
NO_GIT = ("Git isn't installed (or not on PATH). Install it from https://git-scm.com/download/win, "
          "reopen the terminal, then run this again.")
NOT_REPO = ("This folder isn't a git repo yet. One-time fix:\n"
            "  1. On github.com create a NEW PUBLIC repo (leave README/.gitignore/license unchecked)\n"
            "  2. python shrine.py setup https://github.com/YOURNAME/YOURREPO.git\n"
            "  3. python shrine.py update")


def setup_repo(url=""):
    if shutil.which("git") is None:
        sys.exit(NO_GIT)
    if not repo_ok():
        git("init")
        git("symbolic-ref", "HEAD", "refs/heads/main")
        print("Created a new git repo in this folder.")
    if url:
        rc, _ = git("remote", "get-url", "origin")
        git("remote", "set-url" if rc == 0 else "add", "origin", url)
        print("Remote 'origin' ->", url)
    elif git("remote", "get-url", "origin")[0] != 0:
        sys.exit("No GitHub URL given. Usage: python shrine.py setup https://github.com/YOURNAME/YOURREPO.git")
    print("Done. Now run: python shrine.py update")


def publish(cfg):
    if shutil.which("git") is None:
        sys.exit(NO_GIT)
    if not repo_ok():
        sys.exit(NOT_REPO)
    if git("remote", "get-url", "origin")[0] != 0:
        sys.exit("No GitHub remote is set. Run: python shrine.py setup https://github.com/YOURNAME/YOURREPO.git")
    record_snapshot(cfg)
    out = build(cfg)
    publish_checks(out)
    ig = HERE / ".gitignore"
    have = ig.read_text(encoding="utf-8").splitlines() if ig.exists() else []
    add_ = [l for l in GITIGNORE.splitlines() if l not in have]
    if add_:
        ig.write_text("\n".join(have + add_) + "\n", encoding="utf-8")
    git("add", "-A")
    rc, msg = git("commit", "-m", "Update Shrine " + datetime.now().strftime("%Y-%m-%d %H:%M"))
    if rc != 0 and "nothing to commit" not in msg:
        print(msg)
        if "tell me who you are" in msg or "empty ident" in msg:
            print('\nGit needs to know who you are (one time). Run these, then update again:\n'
                  '  git config --global user.name "yourname"\n  git config --global user.email "you@example.com"')
        sys.exit(1)
    print("Committed the new build." if rc == 0 else "Nothing changed since the last update.")
    if git("push", "-u", "origin", "HEAD", live=True)[0] != 0:
        sys.exit("\nPush failed. If it says 'rejected', run: git pull --rebase   and then update again.\n"
                 "If it asked for a login and failed, sign in to GitHub when the popup appears.")
    url = pages_url()
    print("\nPushed! GitHub Pages takes ~1 minute to refresh." + (f"\nYour site: {url}" if url else ""))
    try:
        rel = out.resolve().relative_to(HERE)
        if str(rel) != "docs":
            print(f"NOTE: Pages must be set to serve the '{rel}' folder; GitHub only offers / (root) or /docs.")
    except ValueError:
        print("NOTE: output_dir is outside this repo, so nothing from it was pushed. Set output_dir to \"docs\".")


def inspect(cfg):
    d = lyma_dir(cfg)
    print("Lymalink dir:", d, "(exists)" if d.exists() else "(NOT FOUND)")
    for sub in ("Steam", "Emulator"):
        if (d / sub).is_dir():
            print(f"  {sub}: {len(list((d / sub).iterdir()))} app folders")
    con = open_db(cfg)
    for t, cols in schema(con).items():
        n = con.execute(f'select count(*) from "{t}"').fetchone()[0]
        print(f"\n[{t}] {n} rows\n  columns: {', '.join(cols)}")
        for r in con.execute(f'select * from "{t}" limit 2'):
            print("  e.g.", {k: (str(v)[:40]) for k, v in dict(r).items()})


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "init":
        return init()
    if cmd == "setup":
        return setup_repo(sys.argv[2] if len(sys.argv) > 2 else "")
    if cmd not in ("inspect", "games", "build", "serve", "export", "publish", "update"):
        return print(__doc__)
    cfg = load_cfg()
    if cmd == "inspect":
        inspect(cfg)
    elif cmd == "games":
        for k, g in finalize(cfg, load_games(cfg)).items():
            print(f"{k:>12}  {g['hours']:>8,.1f}h  {g['un']}/{g['tot']}  {g['title']}")
    elif cmd == "build":
        build(cfg)
    elif cmd == "export":
        build(cfg, dest=HERE / "shrine_export.html")
    elif cmd == "serve":
        serve_studio()
    elif cmd in ("publish", "update"):
        publish(cfg)


if __name__ == "__main__":
    main()