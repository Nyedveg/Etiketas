#!/usr/bin/env python3
"""
Etiketas -- Label Manager
Run with:  python app/etiketas.py   (or double-click Etiketas.vbs / Start_Etiketas.bat)
Opens at:  http://127.0.0.1:7842
"""

import ctypes, io, json, mimetypes, os, re, shutil, socket, sys, tempfile, threading, time, traceback, webbrowser, subprocess, urllib.request, zipfile
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
from pathlib import Path
from urllib.parse import urlparse, parse_qs, quote, unquote

import labellibrary
import packing_list
import safety
import sharepoint
import shippinglists
import skulists
import stories
import wordfile
from labelnames import Catalogue, LANG_ALIASES, by_name, has_name, label_entry, label_kind, norm_name, pack_base, parse_pack, respelled, take_date
from pdfpage import MM_PER_PT, page_image, pymupdf

# ── Paths ──────────────────────────────────────────────────────────────────────
# Project layout: this file lives in app/ (code, default config, the web UI in app/static/);
# icons and mockup photos are in assets/. Templates, QR codes, logos and translations live in
# the shared "Marketing - Label Resources" OneDrive folder (see RESOURCE_DIRS), and the shared
# settings and lists in its Configurations folder (CONFIG_DIR). The label files are in the products
# site's libraries, synced by OneDrive (see labellibrary.py).
APP_DIR    = Path(__file__).parent
BASE_DIR   = APP_DIR.parent
ASSETS_DIR = BASE_DIR / "assets"
LOG_FILE   = APP_DIR / "etiketas.log"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
STATIC_DIR = APP_DIR / "static"
ICONS_DIR       = ASSETS_DIR / "icons"
GHS_DIR         = ASSETS_DIR / "GHS"
MOCKUP_DIR     = ASSETS_DIR / "mockups"
DEFAULT_CFG_FILE = APP_DIR / "default_config.json"

RESOURCES_FOLDER = "Marketing - Label Resources"

def shared_resources_dir() -> Path:
    """This PC's synced RESOURCES_FOLDER: under "OneDrive - Nando, UAB", else under any other
    OneDrive folder in the user profile; where it is expected if it isn't synced (yet). It is found
    per PC (the user name is in the path), the same way install.ps1 looks for it."""
    home = Path.home()
    expected = home / "OneDrive - Nando, UAB" / RESOURCES_FOLDER
    if expected.is_dir():
        return expected
    for onedrive in sorted(home.glob("OneDrive*")):
        if (onedrive / RESOURCES_FOLDER).is_dir():
            return onedrive / RESOURCES_FOLDER
    return expected

# The settings and lists everyone shares, synced by OneDrive with the label resources.
CONFIG_DIR   = shared_resources_dir() / "Configurations"
MAP_FILE     = CONFIG_DIR / "labels_map.json"
CFG_FILE     = CONFIG_DIR / "app_config.json"
COLORS_FILE  = CONFIG_DIR / "colors_config.json"
ICON_ASSIGN_FILE = CONFIG_DIR / "icon_assignments.json"
HISTORY_FILE = CONFIG_DIR / "creation_history.json"
# The SharePoint site, app registration, SKU lists and shipping lists: the company's, so never in the public repo.
SHAREPOINT_FILE = CONFIG_DIR / "sharepoint.json"
# One PC's own settings: outside the shared folders, which OneDrive syncs, and outside the install, which an update replaces.
LOCAL_FILE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Etiketas" / "settings.json"
# Thumbnails and mockups made on this PC: rebuilt when missing, so never synced.
CACHE_DIR = LOCAL_FILE.parent / "cache"
LOGO_THUMB_DIR = CACHE_DIR / "logo_thumbs"
FILE_THUMB_DIR = CACHE_DIR / "file_thumbs"
MOCKUP_CACHE_DIR = CACHE_DIR / "mockups"
# The SKU and shipping lists as last read, to show when SharePoint can't be reached.
SKU_CACHE_FILE = LOCAL_FILE.parent / "sku_lists.json"
SHIPPING_CACHE_FILE = LOCAL_FILE.parent / "shipping_lists.json"
PORT       = 7842


# ── JSON helpers ───────────────────────────────────────────────────────────────
def load_json(p, fallback=None):
    """Parsed JSON, or `fallback` if the file is missing or unreadable. A file that
    is momentarily locked (a writer swapping it in, OneDrive syncing it) is retried
    briefly first, so a transient failure isn't mistaken for "no data"."""
    p = Path(p)
    for attempt in range(4):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return fallback
        except (PermissionError, json.JSONDecodeError):
            time.sleep(0.03 * (attempt + 1))
        except Exception:
            return fallback
    return fallback

def save_json(p, data):
    """Write JSON atomically (temp file, then rename over the target): a crash --
    or the single-instance takeover force-killing this process -- mid-write can
    then never leave a truncated config behind."""
    p = Path(p)
    if p.parent == CONFIG_DIR and not CONFIG_DIR.parent.is_dir():   # never a stray local copy of the shared folder
        raise FileNotFoundError(f"{RESOURCES_FOLDER} isn't synced to this PC, so the shared settings can't be saved")
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        for attempt in range(8):
            try:
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, p)
                return
            except PermissionError:   # a reader / OneDrive / antivirus has a file open right now
                time.sleep(0.03 * (attempt + 1))
        # Still locked after ~1s: write in place rather than lose the save. Readers
        # retry a half-written file (see load_json), so this is safe, just not atomic.
        p.write_text(text, encoding="utf-8")
    finally:
        tmp.unlink(missing_ok=True)

def _upgrade_saved_config(cfg):
    """Bring a config saved by an earlier version up to date, however it is being read."""
    # Labels moved to ISO codes: an entry under an old code becomes today's, staying on or off as it was.
    languages = cfg.get("languages", [])
    have = {l["code"] for l in languages}
    cfg["languages"] = [{**l, "code": LANG_ALIASES.get(l["code"], l["code"])} for l in languages
                        if l["code"] not in LANG_ALIASES or LANG_ALIASES[l["code"]] not in have]
    return cfg

FOLDER_SETTINGS = ("templatesDir", "qrCodesDir", "logosDir", "translationsDir")

def load_local():
    return load_json(LOCAL_FILE, {}) or {}

def _with_local(cfg):
    """The shared config as this PC sees it. Folders only ever come from this PC: one in the shared file
    is someone's own path."""
    local = load_local()
    for key in FOLDER_SETTINGS:
        cfg[key] = local.get(key, "")
    return cfg

def save_config(cfg):
    """Splits what _with_local joined, so one PC's choices never reach anyone else's."""
    save_json(LOCAL_FILE, {**load_local(), **{k: cfg[k] for k in FOLDER_SETTINGS if k in cfg}})
    # The rules come from the code with each read (config_rules), so a page sending them back can't store them.
    shared = {k: v for k, v in cfg.items() if k not in FOLDER_SETTINGS and k != "rules"}
    if "products" in shared:
        shared["products"] = _stored_products(shared["products"])
    save_json(CFG_FILE, shared)

# ── Label products ─────────────────────────────────────────────────────────────
# The label products are SKU Master's: the names of its active SKUs (skulists.label_products), as this PC last read
# them. The config keeps each one's settings by name, matched however the name is written (norm_name), so a product
# renamed on SKU Master keeps them. Settings of a product no longer there stay stored, for if it comes back.
PRODUCT_SETTINGS = ("name", "category", "acidic", "enabled", "unit")

def sku_products():
    """skulists.label_products from the SKU lists as last read on this PC; [] until they have been read."""
    try:
        data = skulists.last_read(sharepoint_settings(), SKU_CACHE_FILE)
    except sharepoint.SharePointError:
        return []
    return skulists.label_products(data["tables"].get("skus") or []) if data else []

def _products(stored):
    """The label products, each with its stored settings: the category its SKUs' codes give (the stored one where
    they give more than one), the unit their packaging gives (the stored one where it gives none)."""
    saved = {norm_name(p["name"]): p for p in stored}
    products = []
    for found in sku_products():
        s = saved.get(norm_name(found["name"]), {})
        category = s.get("category") if s.get("category") in found["categories"] else found["categories"][0]
        unit = found["units"][0] if found["units"] else s.get("unit") or ("L" if category == "PAM" else "kg")
        products.append({"name": found["name"], "category": category, "categories": found["categories"],
                         "unitFixed": bool(found["units"]), "acidic": bool(s.get("acidic")), "enabled": s.get("enabled", True), "unit": unit})
    return products

def _stored_products(products):
    """The products' settings as the config keeps them: these, then those stored for products not among them."""
    mine = {norm_name(p["name"]): {k: p[k] for k in PRODUCT_SETTINGS if k in p} for p in products}
    stored = (load_json(CFG_FILE, {}) or {}).get("products", [])
    return list(mine.values()) + [p for p in stored if norm_name(p["name"]) not in mine]

def append_history(entry):
    history = load_json(HISTORY_FILE, None)
    if history is None:
        if HISTORY_FILE.exists():   # unreadable, not absent: don't replace 200 entries with 1
            return
        history = []
    history.insert(0, entry)
    save_json(HISTORY_FILE, history[:200])

def update_map(change):
    """Read-modify-write labels_map.json. If the map exists but can't be read it is
    left alone (a Rescan rebuilds it) rather than overwritten with a partial one."""
    data = load_json(MAP_FILE, None)
    if data is None:
        if MAP_FILE.exists():
            return
        data = {"files": []}
    change(data)
    save_json(MAP_FILE, data)

def get_icon_assignments(products: list) -> dict:
    """Live product -> [icon id] map (CONFIG_DIR/icon_assignments.json).
    Seeded once from icons/icons.json's products[].icons (matched to the
    current product list by normalized name/alias, best-effort -- names
    don't line up exactly, e.g. "Biotero" vs. "BioTero") so a fresh install
    starts with the catalogue's own trait mapping instead of empty."""
    assignments = load_json(ICON_ASSIGN_FILE, None)
    if assignments is not None:
        return assignments
    library = load_json(ICONS_DIR / "icons.json", {})
    by_norm = {}
    for lib_prod in library.get("products", []):
        icons = lib_prod.get("icons", [])
        for nm in [lib_prod.get("name", "")] + lib_prod.get("aliases", []):
            if nm:
                by_norm[norm_name(nm)] = icons
    assignments = {p["name"]: by_norm.get(norm_name(p["name"]), []) for p in products}
    if not ICON_ASSIGN_FILE.exists() and CONFIG_DIR.parent.is_dir():   # never overwrite a file that merely failed to read
        save_json(ICON_ASSIGN_FILE, assignments)
    return assignments

# The shipping data (shipping products and packs, packaging, reference tables, truck limits, data sheets, safety
# data) is in SharePoint lists: see shippinglists.py. Creating a label reads it twice in a moment, for the data
# sheet and for the safety data, so one read serves for a few seconds; a save starts afresh.
_shipping_read = {"at": 0.0, "data": None}

def load_shipping(fresh=False):
    """The shipping data as the page has it. Raises SharePointError when it can't be read at all."""
    if not fresh and _shipping_read["data"] and time.time() - _shipping_read["at"] < 10:
        return _shipping_read["data"]
    settings = sharepoint_settings()
    problem = shippinglists.settings_problem(settings)
    if problem:
        raise sharepoint.SharePointError(problem)
    data = {**shippinglists.read(settings, SHIPPING_CACHE_FILE),
            "_lists": {name: v.get("name") or name for name, v in settings["shippingLists"].items()}}
    _shipping_read.update(at=time.time(), data=data)
    return data

def shipping_or_none():
    """The shipping data, or None if it can't be read: what reads it on the way to something else does without."""
    try:
        return load_shipping()
    except (sharepoint.SharePointError, ImportError):
        return None

def save_shipping(data):
    _shipping_read["data"] = None
    shippinglists.save(sharepoint_settings(), data)

def save_safety(products, base):
    _shipping_read["data"] = None
    shippinglists.save_safety(sharepoint_settings(), products, base)

# ── SharePoint ─────────────────────────────────────────────────────────────────
# SKUs live in SharePoint lists, which sharepoint.json in CONFIG_DIR names. Without that file
# the app works as before and simply doesn't offer SKUs.
def sharepoint_settings():
    settings = load_json(SHAREPOINT_FILE)
    if not settings:
        raise sharepoint.SharePointError(f"There is no {SHAREPOINT_FILE.name} in the Configurations folder")
    problem = skulists.settings_problem(settings)
    if problem:
        raise sharepoint.SharePointError(problem)
    return settings

def sharepoint_status():
    if not SHAREPOINT_FILE.exists():
        return {"configured": False}
    try:
        settings = sharepoint_settings()
        signed = sharepoint.session(settings).status()
    except ImportError:
        return {"configured": False, "error": "Signing in needs the msal package. Run the installer again to add it."}
    except sharepoint.SharePointError as e:
        return {"configured": False, "error": str(e)}
    return {"configured": True, **signed, "names": skulists.names(settings)}

def _onedrive_running():
    """Whether OneDrive.exe is running, read from Windows' list of processes. That takes a few milliseconds;
    starting tasklist for it took a fifth of a second, every 30 seconds the page asks for the sync status."""
    if os.name != "nt":
        return False
    from ctypes import wintypes

    class Entry(ctypes.Structure):          # PROCESSENTRY32W
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]
    try:
        k32 = ctypes.WinDLL("kernel32")       # its own copy, so these signatures change nothing elsewhere
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)          # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return False
        try:
            entry = Entry(dwSize=ctypes.sizeof(Entry))
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if entry.szExeFile.lower() == "onedrive.exe":
                    return True
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
            return False
        finally:
            k32.CloseHandle(snap)
    except Exception:
        return False

def get_sync_status():
    """Whether the shared settings folder is on this PC, and whether OneDrive, which syncs it, is running.
    It can't see live upload/download progress: Windows doesn't expose that without deep Cloud Filter API
    integration."""
    state = "missing" if not CONFIG_DIR.is_dir() else "active" if _onedrive_running() else "onedrive_not_running"
    return {"state": state, "path": str(CONFIG_DIR)}

# ── Template filenames ─────────────────────────────────────────────────────────
# Label filenames are parsed by labelnames.py; only the
# template naming is specific to this module:
#   {MO|PAM|CE}[_PH]_TEMPLATE_{size}_{N}LANG_{WxH}[mm]_{YYYY}_{MM}[_BOX]
RE_DIMS_MM  = re.compile(r'^(\d+x\d+)(?:mm)?$', re.I)
RE_NLANG    = re.compile(r'^(\d+)LANG$', re.I)
RE_TMPL     = re.compile(r'^(MO|PAM|CE)(_PH)?_TEMPLATE_', re.I)

def parse_template_stem(stem):
    m = RE_TMPL.match(stem)
    if not m:
        return None
    category = m.group(1).upper()
    acidic   = m.group(2) is not None  # True when _PH_ present (e.g. PAM_PH_TEMPLATE_)
    rest = stem[m.end():]
    deze = rest.upper().endswith('_BOX')
    if deze:
        rest = rest[:-4]
    parts = rest.split('_')
    lang_idx = next((i for i, p in enumerate(parts) if RE_NLANG.match(p)), None)
    if lang_idx is None:
        return None
    packaging  = '_'.join(parts[:lang_idx]) or None  # empty = general/universal box template
    lang_count = int(RE_NLANG.match(parts[lang_idx]).group(1))
    idx = lang_idx + 1
    dims = None
    if idx < len(parts):
        dm = RE_DIMS_MM.match(parts[idx])
        if dm:
            dims = dm.group(1); idx += 1
    date, _ = take_date(parts, idx)
    return {"category": category, "acidic": acidic, "packaging": packaging,
            "lang_count": lang_count, "dimensions": dims, "date": date, "deze": deze}

def _norm_packaging(p: str) -> str:
    """Normalise packaging to kg/L so 250g==0.25kg, 500ml==0.5L, etc."""
    if not p:
        return ''
    pack = parse_pack(p)
    if not pack:
        return p.lower().strip()
    amount, unit = pack_base(pack)
    return f"{amount:g}{unit}"

def dim_key_for(prod_cfg: dict) -> str:
    """Which table of config['dimensions'] a product's label sizes come from."""
    category = prod_cfg["category"]
    unit = prod_cfg.get("unit", "L" if category == "PAM" else "kg")
    if category == "PAM":
        return "PAM_acidic" if prod_cfg.get("acidic", False) else "PAM_normal"
    if category == "CE":
        return "CE_solid" if unit == "kg" else "CE"
    return "MO_liquid" if (category == "MO" and unit == "L") else "MO"

def config_rules(cfg):
    """What the page decides the way the server does, sent along with the config so there is one copy of
    each rule: the old language codes, and the size table each product's labels come from. Never saved."""
    return {"langAliases": LANG_ALIASES,
            "dimKeys": {p["name"]: dim_key_for(p) for p in cfg.get("products", []) if p.get("category")}}

def scan_templates():
    """The IDML templates in the templates folder that follow the template naming convention."""
    templates = []
    template_dir = get_template_dir()
    if not template_dir.exists():
        return templates
    for root, dirs, fnames in os.walk(template_dir):
        dirs[:] = [d for d in dirs if not d.startswith('.')]
        for fname in fnames:
            if fname.startswith('.') or Path(fname).suffix.lower() != '.idml':
                continue
            info = parse_template_stem(Path(fname).stem)
            if not info:
                continue
            templates.append({
                "filename":   fname,
                "path":       str(Path(root) / fname),
                "extension":  ".idml",
                "product":    None,
                "packaging":  info["packaging"],
                "lang_count": info["lang_count"],
                "languages":  None,
                "dimensions": info["dimensions"],
                "date":       info["date"],
                "deze":       info["deze"],
                "acidic":     info["acidic"],
                "print_file": False,
                "category":   info["category"],
                "is_template": True,
                "sorted":     True,
                "wip":        False,
            })
    return templates

# ── Template scoring ───────────────────────────────────────────────────────────
def score_template_detail(entry, target, products):
    """Returns (score, reasons) where reasons=[{text,type}]. type: match/warn/info."""
    reasons = []
    if entry.get("extension") not in (".indd", ".idml"): return -1, []
    if entry.get("print_file"):           return -1, []
    if entry.get("deze") != target.get("deze", False): return -1, []
    is_box = target.get("deze", False)
    # A template's name says its category and whether it is acidic; an existing label's product says them.
    prod_cfg = {} if entry.get("is_template") else next((p for p in products if p["name"] == entry.get("product")), {})
    e_acidic = entry.get("acidic", False) if entry.get("is_template") else bool(prod_cfg.get("acidic"))
    if not is_box and e_acidic != target.get("acidic", False):
        return -1, []
    if not is_box and entry.get("dimensions") != target.get("dimensions"):
        return -1, []
    # For labels: reject if template packaging explicitly doesn't match (e.g. 5kg template ≠ 0.25kg request)
    if not is_box and entry.get("packaging") and target.get("packaging") and _norm_packaging(entry["packaging"]) != _norm_packaging(target["packaging"]):
        return -1, []
    s = 0
    # Templates store lang_count directly; regular files use len(languages)
    e_langs = entry.get("lang_count") or len(entry.get("languages") or [])
    t_langs = target.get("lang_count", 0)
    if e_langs == t_langs:
        s += 50
        reasons.append({"text": str(e_langs) + "-language layout matches", "type": "match"})
    else:
        reasons.append({"text": "Layout: " + str(e_langs) + " vs " + str(t_langs) + " langs", "type": "warn"})
    if entry.get("product") and entry.get("product") == target.get("product"):
        s += 25
        reasons.append({"text": "Same product", "type": "match"})
    elif entry.get("is_template"):
        reasons.append({"text": "Generic template", "type": "info"})
    else:
        reasons.append({"text": "Product: " + str(entry.get("product")), "type": "info"})
    if is_box:
        if entry.get("is_template") and not entry.get("packaging"):
            # Universal box template -- pack count gets swapped in at creation time,
            # so it outranks a same-size legacy template when both exist.
            s += 15
            reasons.append({"text": "Universal box template", "type": "match"})
        elif target.get("packaging") and entry.get("packaging") == target.get("packaging"):
            s += 10
            reasons.append({"text": "Qty matches: " + str(entry.get("packaging")), "type": "match"})
        elif target.get("packaging"):
            reasons.append({"text": "Qty: " + str(entry.get("packaging")), "type": "info"})
    else:
        s += 10
        reasons.append({"text": "Size: " + str(entry.get("dimensions")), "type": "match"})
    e_cat = entry.get("category") or prod_cfg.get("category")
    if e_cat and e_cat == target.get("category"):
        s += 5
        reasons.append({"text": "Category: " + str(e_cat), "type": "match"})
    # Template library priority: +100 when lang count AND category are a complete match
    if entry.get("is_template") and e_langs == t_langs and e_cat == target.get("category"):
        s += 100
        reasons.append({"text": "Template library — priority", "type": "match"})
    return (s if s > 0 else -1), reasons

def find_templates(files, target, products, n=3):
    """Return up to n best-scored templates as [(file, score, reasons), ...].
    Always merges the template library (priority over regular files on complete match)."""
    non_wip = [f for f in files if "WIP" not in f.get("filename", "")]
    pool = scan_templates() + (non_wip or files)
    scored = []
    for f in pool:
        s, r = score_template_detail(f, target, products)
        if s > 0:
            scored.append((f, s, r))
    scored.sort(key=lambda x: -x[1])
    return scored[:n]

def find_template(files, target, products):
    results = find_templates(files, target, products, 1)
    return (results[0][0], results[0][1]) if results else (None, 0)

# ── Directory scanner ──────────────────────────────────────────────────────────
def make_catalogue(cfg):
    """What the filename parser checks names against: the configured products and languages,
    and which pack size a label size means for a product (None unless it is unambiguous)."""
    def pack_for_dims(prod_cfg, wxh):
        table = cfg.get("dimensions", {}).get(dim_key_for(prod_cfg), {})
        packs = [pack for pack, dims in table.items() if dims.lower() == wxh]
        return packs[0] if len(packs) == 1 else None
    return Catalogue(cfg.get("products", []), cfg.get("languages", []), pack_for_dims)

# ── Label libraries ────────────────────────────────────────────────────────────
# A label file's path in the map starts with its library's title: "MO products\M0100M1-EN0\name.pdf".
# The rest is where it is in OneDrive's synced copy of that library on this PC.
_roots_read = {"at": 0.0, "roots": {}}

def label_libraries():
    """The label libraries sharepoint.json names ([] without one)."""
    try:
        return labellibrary.libraries(load_json(SHAREPOINT_FILE, {}) or {})
    except sharepoint.SharePointError:
        return []

def label_roots():
    """{library title: its synced folder on this PC}. Read again after a few seconds, so a library OneDrive has
    just started syncing shows up without restarting the app."""
    if time.time() - _roots_read["at"] > 5:
        _roots_read.update(at=time.time(), roots=labellibrary.synced_folders(label_libraries()))
    return _roots_read["roots"]

def library_state():
    """Each label library, its address, and where it is on this PC (None when OneDrive doesn't sync it here)."""
    roots = label_roots()
    return [{"title": lib["title"], "url": lib["url"], "skuLetters": lib["skuLetters"],
             "folder": str(roots[lib["title"]]) if lib["title"] in roots else None} for lib in label_libraries()]

def label_path(rel):
    """A map path as the file or folder on this PC, or None if its library isn't synced here or the path leads out of it."""
    parts = Path(rel or "").parts
    root = label_roots().get(parts[0]) if len(parts) > 1 else None
    return _inside(root, root.joinpath(*parts[1:])) if root else None

def scan_labels():
    """Every label file (InDesign, IDML, +bleed print PDF) in the SKU folders of the label libraries synced to this
    PC, as map entries, each with its library and the SKU of the folder it is in."""
    files = []
    cat = make_catalogue(load_config())
    for title, root in label_roots().items():
        for set_dir in os.scandir(root):
            if not set_dir.is_dir() or set_dir.name.startswith('.'):
                continue
            for folder, dirs, fnames in os.walk(set_dir.path):
                dirs[:] = [d for d in dirs if not d.startswith('.')]
                # Once per folder, as plain strings: Path.relative_to for each file was a third of the scan's time.
                rel_root = os.path.join(title, os.path.relpath(folder, root))
                for fname in fnames:
                    p = Path(fname)
                    if fname.startswith('.') or not label_kind(p.suffix, p.stem):
                        continue
                    files.append({**label_entry(os.path.join(rel_root, fname), fname, cat), "library": title, "sku": set_dir.name})
    return files

def _pub_key(entry):
    return entry["library"], "/".join(Path(entry["path"]).parts[1:]).lower()

def add_publication(files):
    """Puts each file's publication on SharePoint in it ("pub": None for one that isn't there yet). Returns why it
    couldn't be read, or None."""
    try:
        pub = labellibrary.publication(sharepoint_settings(), label_libraries())
    except ImportError:
        return "Signing in needs the msal package. Run the installer again to add it."
    except sharepoint.SharePointError as e:
        return str(e)
    for f in files:
        f["pub"] = pub.get(_pub_key(f))
    return None

def change_publication(publish, rel):
    """Publishes or unpublishes one print file, and puts what that changed in its set into the map.
    Returns {"files": {map path: record}, "notes": [...]}."""
    full = label_path(rel)
    if full is None or not full.is_file():
        raise ValueError("The file isn't in a label library on this PC")
    parts = Path(rel).parts
    records, notes = (labellibrary.publish if publish else labellibrary.unpublish)(
        sharepoint_settings(), label_libraries(), parts[0], "/".join(parts[1:]))
    folder = Path(*parts[:-1])
    by_lower = {str(folder / name).lower(): rec for name, rec in records.items()}
    changed = {}
    def put(map_data):
        for f in map_data.get("files", []):
            rec = by_lower.get(f.get("path", "").lower())
            if rec is not None:
                f["pub"] = changed[f["path"]] = rec
    with _WRITE_LOCK:
        update_map(put)
    return {"files": changed, "notes": notes}

# ── Brand color application ────────────────────────────────────────────────────

# ICC-based sRGB → CMYK transform (Coated FOGRA39, relative colorimetric).
# Built once at import time; falls back to None if Pillow/lcms2 is unavailable.
_ICC_TRANSFORM = None
def _get_icc_transform():
    global _ICC_TRANSFORM
    if _ICC_TRANSFORM is not None:
        return _ICC_TRANSFORM
    try:
        from PIL import ImageCms
        import os
        _PROFILE_DIRS = [
            r"C:\Windows\System32\spool\drivers\color",
            r"C:\Program Files\Common Files\Adobe\Color\Profiles\Recommended",
            r"C:\Program Files\Common Files\Adobe\Color\Profiles",
            r"C:\Program Files (x86)\Common Files\Adobe\Color\Profiles\Recommended",
            r"C:\Program Files (x86)\Common Files\Adobe\Color\Profiles",
        ]
        srgb_path  = next((os.path.join(d, f) for d in _PROFILE_DIRS
                           for f in ("sRGB Color Space Profile.icm", "sRGB.icc")
                           if os.path.exists(os.path.join(d, f))), None)
        fogra_path = next((os.path.join(d, "CoatedFOGRA39.icc") for d in _PROFILE_DIRS
                           if os.path.exists(os.path.join(d, "CoatedFOGRA39.icc"))), None)
        if srgb_path and fogra_path:
            _ICC_TRANSFORM = ImageCms.buildTransform(
                srgb_path, fogra_path, "RGB", "CMYK",
                renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC,
            )
    except Exception:
        pass
    return _ICC_TRANSFORM

def _hex_to_cmyk(hex_color: str):
    """Convert sRGB hex to CMYK using the Coated FOGRA39 ICC profile (the same
    profile InDesign uses by default for European print work).  This ensures
    the values round-trip correctly when InDesign converts the swatch back to
    RGB.  Falls back to a naive mathematical conversion if the ICC
    profiles are not available on the system."""
    h = hex_color.lstrip('#')
    r_int, g_int, b_int = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)

    transform = _get_icc_transform()
    if transform is not None:
        try:
            from PIL import Image, ImageCms
            img  = Image.new("RGB", (1, 1), (r_int, g_int, b_int))
            cmyk = ImageCms.applyTransform(img, transform).getpixel((0, 0))
            return tuple(round(v / 255 * 100, 2) for v in cmyk)
        except Exception:
            pass

    # Fallback: naive complement on gamma-encoded sRGB (no ICC profile available).
    # Do NOT linearize first — removing gamma before complementing crushes midtones
    # and dumps excess ink (especially K) into colors that shouldn't have any.
    r, g, b = r_int / 255.0, g_int / 255.0, b_int / 255.0
    c_raw, m_raw, y_raw = 1.0 - r, 1.0 - g, 1.0 - b
    k = min(c_raw, m_raw, y_raw)
    if k >= 1.0:
        return 0.0, 0.0, 0.0, 100.0
    d = 1.0 - k
    return (round((c_raw - k) / d * 100, 2),
            round((m_raw - k) / d * 100, 2),
            round((y_raw - k) / d * 100, 2),
            round(k * 100, 2))

def _update_graphic_xml(xml_text: str, colors: list) -> str:
    """Replace ColorValue/Space for Brand1–Brand6 swatches in Graphic.xml content."""
    def make_replacer(c, m, y, k):
        def replacer(match):
            s = match.group(0)
            s = re.sub(r'\bColorValue="[^"]*"', f'ColorValue="{c} {m} {y} {k}"', s)
            s = re.sub(r'\bSpace="[^"]*"', 'Space="CMYK"', s)
            return s
        return replacer
    for i, hex_color in enumerate(colors[:6], 1):
        try:
            c, m, y, k = _hex_to_cmyk(hex_color)
        except Exception:
            continue
        xml_text = re.sub(
            r'<Color\b[^>]*\bName="Brand' + str(i) + r'"[^>]*/?>',
            make_replacer(c, m, y, k),
            xml_text,
        )
    return xml_text

# ── IDML editing ───────────────────────────────────────────────────────────────
class IdmlPackage:
    """An IDML (a zip of XML parts) held in memory. Creating a label applies a
    dozen small edits (colours, QR, logo, translations, footer, icons); doing
    them all against one of these means the file is read once and written once.
    Parts that were not edited are written back byte-for-byte."""

    def __init__(self, path):
        self.path = Path(path)
        with zipfile.ZipFile(self.path) as z:
            self._infos = z.infolist()
            self._raw = {i.filename: z.read(i.filename) for i in self._infos}
        self._text = {}        # part name -> decoded text (cache; also holds edits)
        self._changed = set()
        self._titles = None

    def parts(self, prefix="", suffix=""):
        return [i.filename for i in self._infos
                if i.filename.startswith(prefix) and i.filename.endswith(suffix)]

    def text(self, name):
        if name not in self._text:
            self._text[name] = self._raw[name].decode("utf-8", errors="replace")
        return self._text[name]

    def set_text(self, name, text):
        if text != self.text(name):
            self._text[name] = text
            self._changed.add(name)

    def stories(self):
        """[(part name, StoryTitle)] -- the title is how templates label the text
        frames the app fills (LANG1_HEADER, SHARED_SKU, ...)."""
        if self._titles is None:
            self._titles = []
            for name in self.parts("Stories/"):
                m = re.search(r'StoryTitle="([^"]+)"', self.text(name))
                if m:
                    self._titles.append((name, m.group(1)))
        return self._titles

    def attempt(self, edit, *args):
        """Run one edit step. If it raises, the package is rolled back to how it
        was before the step and False is returned."""
        text, changed = dict(self._text), set(self._changed)
        try:
            return edit(self, *args)
        except Exception:
            self._text, self._changed = text, changed
            return False

    def save(self):
        """Write the package back (original part order and compression), only if something changed."""
        if not self._changed:
            return
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zout:
            for info in self._infos:
                name = info.filename
                zout.writestr(info, self._text[name].encode("utf-8") if name in self._changed else self._raw[name])
        self.path.write_bytes(buf.getvalue())
        self._changed.clear()

def _cut_block(text, start, end):
    """Remove text[start:end] along with its indentation and trailing newline."""
    while start > 0 and text[start - 1] in ' \t':
        start -= 1
    if text.startswith('\r\n', end):
        end += 2
    elif text.startswith('\n', end):
        end += 1
    return text[:start] + text[end:]

# -- Brand colours -------------------------------------------------------------
def apply_brand_colors(pkg, colors):
    """Rewrite the Brand1-Brand6 swatches."""
    if not colors:
        return False
    if 'Resources/Graphic.xml' in pkg.parts():
        pkg.set_text('Resources/Graphic.xml', _update_graphic_xml(pkg.text('Resources/Graphic.xml'), colors))
    return True

# -- Linked graphics (logo, QR) --------------------------------------------------
_LOGO_LINK_RE = re.compile(r'LinkResourceURI="[^"]*_LOGO\.[^"]*"', re.I)
_QR_LINK_RE   = re.compile(r'LinkResourceURI="[^"]*_QR[^"]*\.png"', re.I)

def _relink(pkg, marker, link_re, path):
    """Point every placed graphic whose link matches link_re at `path`. False if none matched."""
    repl = f'LinkResourceURI="{Path(path).as_uri()}"'
    patched = False
    for name in pkg.parts(suffix='.xml'):
        text = pkg.text(name)
        if marker not in text.lower():
            continue
        new = link_re.sub(lambda _m: repl, text)
        if new != text:
            pkg.set_text(name, new)
            patched = True
    return patched

def patch_logo_in_idml(pkg, logo_path):
    return _relink(pkg, '_logo', _LOGO_LINK_RE, logo_path)

def patch_qr_in_idml(pkg, qr_path):
    return _relink(pkg, '_qr', _QR_LINK_RE, qr_path)

# -- Text frames -----------------------------------------------------------------
_FIELD_KEYS = ['composition', 'carriers', 'form', 'usage', 'preparation', 'storage']

def _get_story_replacements(story_title, trans, sku=''):
    """Return ordered replacement strings for a story given its StoryTitle."""
    if story_title.endswith('_FIELDS'):     # all six fields flowing in one story, for narrow columns
        return [text for key in _FIELD_KEYS
                for text in (trans.get(key, {}).get('label', ''), trans.get(key, {}).get('value', ''))]
    if story_title.endswith('_HEADER'):
        header = trans.get('lang1', {}).get('header', '')
        if ' | ' in header:
            prefix, subtitle = header.split(' | ', 1)
            return [prefix + ' | ', subtitle]
        return [header, '']
    if story_title.endswith('_BOX_SECTION'):
        return [
            trans.get('box_section', {}).get('header', ''),
            trans.get('storage', {}).get('label', ''),
            trans.get('storage', {}).get('value', ''),
            trans.get('origin', {}).get('label', ''),
            trans.get('origin', {}).get('value', ''),
        ]
    for key in _FIELD_KEYS:
        if story_title.upper().endswith(f'_FIELD_{key.upper()}'):
            f = trans.get(key, {})
            return [f.get('label', ''), f.get('value', '')]
    for n in range(1, 5):
        if story_title.endswith(f'_BULLET{n}'):
            return [trans.get('lang1', {}).get(f'bullet{n}', '')]
    if story_title.endswith('_MORE_INFO'):
        return [trans.get('more_info', {}).get('label', '')]
    if story_title.endswith('_FOOTER_SKU_BLOCK'):
        f = trans.get('footer', {})
        return [
            f.get('sku_label', ''), sku,  # the SKU comes from the wizard, not the translation
            f.get('mfg_date_label', ''),
            f.get('batch_label', ''),
            f.get('exp_date_label', ''), f.get('exp_date_value', ''),
        ]
    if story_title.endswith('_FOOTER_PRODUCER_BLOCK'):
        f = trans.get('footer', {})
        return [
            f.get('manufacturer_label', ''),
            f.get('manufacturer_company', ''),
            f.get('manufacturer_address1', ''),
            f.get('manufacturer_address2', ''),
            f.get('manufacturer_phone', ''),
            f.get('manufacturer_email', ''),
            f.get('manufacturer_website', ''),
        ]
    if story_title.endswith('_BOX_DATES'):
        f = trans.get('footer', {})
        return [f.get('mfg_date_label', ''), f.get('batch_label', '')]
    return None

def apply_lang_translation(pkg, slot, trans, sku=''):
    """Replace the LANG{slot}_* stories' contents with translated text."""
    prefix = f'LANG{slot}_'
    for name, title in pkg.stories():
        if title.startswith(prefix):
            texts = _get_story_replacements(title, trans, sku)
            if texts is not None:
                pkg.set_text(name, stories.fill_runs(pkg.text(name), texts))
    return True

def _format_box_weight_text(box_mult: str) -> str:
    """Turn a boxMultiplier code like '1kgx10' into display text '1 kg x 10'."""
    pack = parse_pack(box_mult)
    if not pack or not pack.count:
        return box_mult or ''
    return f"{pack.amount:g} {pack.unit} x {pack.count}"

def apply_box_weight_text(pkg, box_mult):
    """Set the SHARED_WEIGHT story to this box's pack size and count. Not
    language-specific -- applied once per box file regardless of language slots."""
    weight_text = _format_box_weight_text(box_mult)
    for name, title in pkg.stories():
        if title == 'SHARED_WEIGHT':
            pkg.set_text(name, stories.fill_runs(pkg.text(name), [weight_text]))
    return True

# Many templates hold SKU/mfg-date/batch/shelf-life in one shared "SHARED_SKU"
# story (label text baked in once, not per language slot); others carry
# per-language footer stories (LANG{n}_FOOTER_SKU_BLOCK / _FOOTER_PRODUCER_BLOCK),
# which _get_story_replacements fills from the translation file and the
# wizard's SKU. This fills the shared one. Manufacturing date and batch
# number are stamped on later at the print line, so only their *labels* live
# in the template -- there is deliberately no value to write for those two.
# SKU code and shelf life ARE set at creation time -- SKU from the wizard (per
# label/batch), shelf life from the translation file (per product).
#
# InDesign frequently splits one logical run of text into several <Content>
# runs when formatting changes mid-run, so the number of runs per field
# varies between templates (a bare label may be 1 run; a label with a
# placeholder value after it may be 2-3). Rather than assume a fixed layout,
# this locates the mfg-date/batch-label runs by text and infers the
# SKU-value and shelf-life-value run spans around them.
_MFG_LABEL_MARKERS   = ['pagaminimo data', 'date of manufacture', 'manufacturing date']
_BATCH_LABEL_MARKERS = ['partijos numeris', 'batch number', 'batch no']
_SHELF_LABEL_MARKERS = ['galiojimo laikas', 'shelf life', 'best before', 'expiry']

def _find_run_index(contents, markers):
    for i, c in enumerate(contents):
        low = c.lower()
        if any(mk in low for mk in markers):
            return i
    return None

def _fill_shared_sku_xml(xml_text, sku_value, shelf_value):
    """Return updated XML for a SHARED_SKU story, or None if its structure
    wasn't recognized (left untouched rather than guessed at)."""
    contents = stories.contents(xml_text)
    if not contents:
        return None
    mfg_i = _find_run_index(contents, _MFG_LABEL_MARKERS)
    if mfg_i is None or mfg_i + 1 >= len(contents):
        return None
    batch_i = mfg_i + 1
    if not any(mk in contents[batch_i].lower() for mk in _BATCH_LABEL_MARKERS):
        return None
    shelf_label_i = batch_i + 1
    has_shelf_label = shelf_label_i < len(contents) and any(
        mk in contents[shelf_label_i].lower() for mk in _SHELF_LABEL_MARKERS)

    new_contents = list(contents)
    # SKU value lives in run(s) between the SKU label (run 0) and the
    # mfg-date label -- blank any separator runs, put the value in the last.
    if sku_value and mfg_i >= 2:
        for i in range(1, mfg_i):
            new_contents[i] = ''
        new_contents[mfg_i - 1] = sku_value
    # Shelf-life value lives in run(s) after the shelf-life label.
    if shelf_value and has_shelf_label and shelf_label_i + 1 < len(contents):
        for i in range(shelf_label_i + 1, len(contents)):
            new_contents[i] = ''
        new_contents[-1] = shelf_value

    if new_contents == contents:
        return None
    # Only the runs that changed are written: the others keep their text exactly as it stands in the XML.
    return stories.edit_contents(xml_text, lambda i, old: None if new_contents[i] == old else new_contents[i])

def apply_footer_content(pkg, translations, footer_values=None):
    """Fill the SHARED_SKU story's SKU-code and shelf-life values.
    translations: list of translation dicts (may contain None for skipped slots).
    footer_values: dict from the wizard, keyed 'sku'. SKU comes from here rather
    than the translation file -- the same translation can be reused across
    different markets/production batches, each with its own SKU, so SKU belongs
    to the label being created, not the shared translated text. Shelf life is the
    opposite: it's a property of the product, not the batch, so it comes through the
    translations (see apply_data_sheet), first non-blank one wins across the
    selected languages."""
    sku_value = (footer_values or {}).get('sku', '')
    shelf_value = next((t.get('footer', {}).get('exp_date_value', '')
                         for t in translations if t and t.get('footer', {}).get('exp_date_value')), '')
    if not sku_value and not shelf_value:
        return True  # nothing to write -- not an error
    for name, title in pkg.stories():
        if title == 'SHARED_SKU':
            new_xml = _fill_shared_sku_xml(pkg.text(name), sku_value, shelf_value)
            if new_xml is not None:
                pkg.set_text(name, new_xml)
    return True

# -- Trait icons -----------------------------------------------------------------
_TRAIT_SLOT_RE = re.compile(r'TRAIT_SLOT_(\d+)\.svg', re.IGNORECASE)
_TRAIT_URI_RE  = re.compile(r'(?<=")file:[^"]*?TRAIT_SLOT_\d+\.svg(?=")', re.IGNORECASE)

def _fill_trait_slots_xml(text: str, icon_uris: list):
    """Relink TRAIT_SLOT_n graphic frames to icon_uris[n-1] and delete the
    frames beyond len(icon_uris). Returns (new_text, slot_count)."""
    blocks, pos = [], 0
    while True:
        s = text.find('<Rectangle', pos)
        if s == -1:
            break
        e = text.find('</Rectangle>', s)
        if e == -1:
            break
        e += len('</Rectangle>')
        m = _TRAIT_SLOT_RE.search(text, s, e)
        if m and text[s + len('<Rectangle')] in ' \t\r\n>':
            blocks.append((s, e, int(m.group(1))))
        pos = e
    if not blocks:
        return text, 0
    # Slots live in an InDesign Flex container (right-anchored row); the same
    # container is dropped entirely if every slot ends up empty.
    fo_start = text.rfind('<FlexObject', 0, blocks[0][0])
    fo_close = text.find('</FlexObject>', blocks[-1][1])
    only_slots = (
        fo_start != -1 and fo_close != -1
        and text.count('<Rectangle', fo_start, fo_close) == len(blocks)
        and text.count('<FlexObject', fo_start, fo_close) == 1
    )
    for s, e, n in reversed(blocks):
        if n <= len(icon_uris):
            uri = icon_uris[n - 1]
            text = text[:s] + _TRAIT_URI_RE.sub(lambda _m: uri, text[s:e]) + text[e:]
        else:
            text = _cut_block(text, s, e)
    if only_slots and not icon_uris:
        # fo_start is before every deletion above, so it is still valid here.
        fo_close = text.find('</FlexObject>', fo_start)
        text = _cut_block(text, fo_start, fo_close + len('</FlexObject>'))
    return text, len(blocks)

def apply_safety(pkg, record, languages, pack):
    return safety.apply_to_label(pkg, record, languages, pack, GHS_DIR)

def apply_trait_icons(pkg, icon_paths):
    """Fill a template's TRAIT_SLOT_1..N icon frames with a product's trait
    icons (SVG files, in display order) by relinking each slot's graphic, the
    same way the logo/QR are swapped. Unused slots are removed.
    Returns None when the template has no TRAIT_SLOT frames (older templates),
    True on success, False if there are more icons than slots."""
    icon_uris = [Path(p).as_uri() for p in icon_paths]
    total_slots = 0
    for name in pkg.parts(suffix='.xml'):
        text = pkg.text(name)
        if 'TRAIT_SLOT_' not in text:
            continue
        new_text, slots = _fill_trait_slots_xml(text, icon_uris)
        if slots:
            total_slots += slots
            pkg.set_text(name, new_text)
    if not total_slots:
        return None
    return len(icon_uris) <= total_slots

# -- Applying everything to one new file -------------------------------------------
def fill_idml(path, *, is_label, is_template, colors, qr_path, logo_path, box_mult,
              translations, footer_values, trait_icons, safety_record=None, languages=(), pack=""):
    """Apply every edit a new label (is_label) or box file needs, with one read
    and one write of the IDML. Returns what the UI shows per step:
    True = done, False = failed, None = not applicable. Safety returns what it did, or False if it failed."""
    ops = {"colors": None, "qr": None, "logo": None, "translations": []}
    try:
        pkg = IdmlPackage(path)
    except Exception:          # unreadable template: every step that would have run fails
        pkg = None
    run = pkg.attempt if pkg else (lambda *_: False)
    if colors:
        ops["colors"] = run(apply_brand_colors, colors)
    if is_label and qr_path and is_template:
        ops["qr"] = run(patch_qr_in_idml, qr_path)
    if logo_path:
        ops["logo"] = run(patch_logo_in_idml, logo_path)
    if not is_label:
        ops["weight"] = run(apply_box_weight_text, box_mult)
    sku = (footer_values or {}).get('sku', '')
    for slot, trans in enumerate(translations, 1):
        ops["translations"].append(run(apply_lang_translation, slot, trans, sku) if trans else None)
    if is_label:
        ops["footer"] = run(apply_footer_content, translations, footer_values)
    ops["icons"] = run(apply_trait_icons, trait_icons)
    ops["safety"] = run(apply_safety, safety_record, list(languages), pack)
    if pkg:
        pkg.save()
    return ops

# Templates, QR codes, logos and translations come from the shared RESOURCES_FOLDER (see
# shared_resources_dir). A blank setting (Application settings -> File paths, kept per PC) means
# "this PC's copy of the shared folder".
RESOURCE_DIRS = {                   # config key -> folder inside RESOURCES_FOLDER
    "templatesDir":    "Templates",
    "qrCodesDir":      "QR Codes",
    "logosDir":        "Logos",
    "translationsDir": "QR Info and Translations/Translations",
}

def default_resource_dir(key: str) -> Path:
    return shared_resources_dir() / RESOURCE_DIRS[key]

def _resource_dir(key: str) -> Path:
    """The live folder for a RESOURCE_DIRS key: this PC's custom folder if it has one (~ and %VARS%
    are expanded), else the shared folder's."""
    override = (load_local().get(key) or "").strip()
    return Path(os.path.expandvars(override)).expanduser() if override else default_resource_dir(key)

def get_translations_dir() -> Path:
    return _resource_dir("translationsDir")

def get_template_dir() -> Path:
    return _resource_dir("templatesDir")

def get_qr_dir() -> Path:
    return _resource_dir("qrCodesDir")

def get_logo_dir() -> Path:
    return _resource_dir("logosDir")

def list_translations(translations_dir: Path = None):
    files = []
    translations_dir = translations_dir or get_translations_dir()
    if not translations_dir.exists():
        return files
    for f in sorted(translations_dir.rglob("*.json")):
        try:
            data = load_json(f, {})
            meta = data.get('meta', {})
            code = meta.get('code', f.stem)
            files.append({
                "filename": f.name,
                "path":     str(f),
                "code":     LANG_ALIASES.get(code, code),      # Etiketas+ writes these files; it may use the older codes
                "name":     meta.get('name', f.stem),
                "product":  meta.get('product', None),
                # Set by Etiketas+ when it authors a file. Missing/unknown status is
                # treated as draft -- conservative, since completeness is unverified.
                "status":   meta.get('status') or 'draft',
            })
        except Exception:
            files.append({"filename": f.name, "path": str(f), "code": LANG_ALIASES.get(f.stem, f.stem), "name": f.stem, "product": None, "status": "draft"})
    return files

# ── Shelf life from the data sheets ────────────────────────────────────────────
# A number of months, in every language with a translation file. Any other text is left as it is:
# PERIPLUS_LEAF_LT says "4 metai", and putting 36 in front of that would say 36 years.
_MONTHS = re.compile(r"(\d+)\s+((?:de\s+)?(?:months?|monate?|mois|meses|mesi|maand(?:en)?|měsíc\w*|mesiac\w*|mesec\w*|miesi\w*|mjesec\w*"
                     r"|mėn\w*|mēne\w*|kuud?|hónap\w*|luni|ay|месе\w*|місяц\w*|μήν\w*|ամիս\w*)(?!\w))", re.I)
# Two temperatures, however the language joins them: "+5 – +30 °C", "+5 °C a +30 °C", "+5 bis +30 °C".
_TEMPERATURES = re.compile(r"\+\d+((?:\s*°\s*C)?\s+\S+\s+)\+\d+(?=\s*°\s*C)")

def _counted(one, few, many):
    """Slavic counting: the word depends on how the number ends."""
    def form(n, word):
        if n % 10 == 1 and n % 100 != 11:
            return one
        return few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many
    return form

def _lithuanian(n, word):
    """A footer says "24 mėnesiai"; a storage sentence, "galima laikyti 24 mėnesius"."""
    if n % 10 == 0 or 11 <= n % 100 <= 19:
        return "mėnesių"
    if word in ("mėnesius", "mėnesį"):
        return "mėnesį" if n % 10 == 1 else "mėnesius"
    return "mėnuo" if n % 10 == 1 else "mėnesiai"

# The languages whose word changes between the numbers a shelf life can be. In the others, changing
# the number is enough from 6 months up.
_MONTH_FORMS = {
    "HR": _counted("mjesec", "mjeseca", "mjeseci"),
    "PL": _counted("miesiąc", "miesiące", "miesięcy"),
    "UK": _counted("місяць", "місяці", "місяців"),
    "LT": _lithuanian,
    "RO": lambda n, word: "luni" if 0 < n % 100 < 20 else "de luni",
}

def shelf_life_text(text, months, code):
    """`text` with the number of months it mentions changed to `months`, the rest staying: "24 mėnesiai"
    becomes "18 mėnesių". None if it mentions no number of months, so can't safely be changed."""
    m = _MONTHS.search(text or "")
    if not m:
        return None
    if int(m.group(1)) == months:
        return text
    form = _MONTH_FORMS.get(code)
    return f"{text[:m.start()]}{months} {form(months, m.group(2)) if form else m.group(2)}{text[m.end():]}"

def storage_text(text, sheet, code):
    """A translation's storage sentence, which states the shelf life and temperatures, saying the data sheet's."""
    text = shelf_life_text(text, sheet["shelfLifeMonths"], code) or text
    low, high = sheet.get("storageMin"), sheet.get("storageMax")
    if low is None or high is None:
        return text
    signed = lambda n: f"+{n}" if n > 0 else str(n)
    return _TEMPERATURES.sub(lambda m: f"{signed(low)}{m.group(1)}{signed(high)}", text, count=1)

def data_sheet_for_label(product, prod_cfg):
    """The data sheet that gives a label product its shelf life: its own, else that of the shipping
    product it shares (TerraFol has Periterra's). None if there is none, or its sheets disagree."""
    shipping = shipping_or_none() or {}
    sheets = shipping.get("tds") or []
    found = [t for t in sheets if has_name(t.get("labels"), product)]
    if not found:
        linked = {i for p in shipping.get("products") or [] if has_name(p.get("links"), product) for i in p.get("tds") or []}
        found = [t for t in sheets if t.get("id") in linked]
    # BioSplito has a powder's data sheet and a liquid's: the label product is one of them.
    powder = prod_cfg.get("unit") == "kg"
    found = [t for t in found if (t.get("form") or "").lower().startswith("powder") == powder] or found
    found = [t for t in found if t.get("shelfLifeMonths")]
    return found[0] if found and len({t["shelfLifeMonths"] for t in found}) == 1 else None

def apply_data_sheet(product, prod_cfg, lang_files, translations):
    """Puts the data sheet's shelf life and storage into the translations picked for a new label, each in
    its own language; everywhere a label shows them reads from there. Returns what it did, for the wizard."""
    sheet = data_sheet_for_label(product, prod_cfg)
    texts = []
    for path, trans in zip(lang_files, translations):
        if not trans:
            continue
        code = (trans.get("meta") or {}).get("code") or Path(path).stem.rsplit("_", 1)[-1]
        code = LANG_ALIASES.get(code, code)
        footer, storage = trans.get("footer") or {}, trans.get("storage") or {}
        value = footer.get("exp_date_value", "")
        text = shelf_life_text(value, sheet["shelfLifeMonths"], code) if sheet else None
        if text:
            footer["exp_date_value"] = text
        if sheet and storage.get("value"):
            storage["value"] = storage_text(storage["value"], sheet, code)
        texts.append({"code": code, "text": text or value, "kept": bool(sheet and not text)})
    return {"months": sheet["shelfLifeMonths"] if sheet else None, "sheet": sheet["name"] if sheet else None, "texts": texts,
            "storageMin": sheet.get("storageMin") if sheet else None, "storageMax": sheet.get("storageMax") if sheet else None}

# ── Label creation ─────────────────────────────────────────────────────────────
def _pick_template(explicit_path, skip, all_pool, files, target, prods):
    """(template entry or None, score) for one of the two files a label request creates."""
    if skip:
        return None, 0
    if explicit_path:
        return next((f for f in all_pool if f.get("path") == explicit_path), None), 0
    return find_template(files, target, prods)

def sku_folder(sku):
    """(library title, the SKU's folder on this PC) for a new label's files. Its document set is made on the
    products site when the SKU is added to SKU Master, and OneDrive brings it here."""
    sku = (sku or "").strip().upper()
    if not skulists.CODE_SHAPE.match(sku):
        raise ValueError("Type the label's SKU")
    lib = labellibrary.library_for_sku(label_libraries(), sku)
    if lib is None:
        raise ValueError(f"No label library holds SKUs starting with {sku[0]}")
    root = label_roots().get(lib["title"])
    if root is None:
        raise ValueError(f"{lib['title']} isn't synced to this PC. Sync it in Application settings → General.")
    folder = next((d for d in os.scandir(root) if d.is_dir() and d.name.upper() == sku), None)
    if folder is None:
        raise ValueError(f"{lib['title']} has no folder for {sku} on this PC yet. Its document set is made when the SKU is added to SKU Master; wait for OneDrive to bring it, then try again.")
    return lib["title"], Path(folder.path)

def create_label(product, languages, packaging_size, config, sku, label_template_path=None, box_template_path=None, lang_files=None, skip_label=False, skip_box=False):
    prods    = config.get("products", [])
    prod_cfg = next((p for p in prods if p["name"]==product), None)
    if not prod_cfg:
        raise ValueError(f"Product not found: {product}")
    library, set_dir = sku_folder(sku)
    footer_values = {"sku": set_dir.name}

    category = prod_cfg["category"]
    acidic   = prod_cfg.get("acidic", False)
    dim_key  = dim_key_for(prod_cfg)
    dims     = config["dimensions"].get(dim_key, {}).get(packaging_size)
    if not dims:
        raise ValueError(f"No dimensions for {dim_key}/{packaging_size}")

    box_mult  = config.get("boxMultipliers", {}).get(packaging_size, packaging_size)
    map_data  = load_json(MAP_FILE, {"files": []})
    all_files = map_data.get("files", [])

    # Resolve templates before computing names (templates may be absolute-path entries)
    all_pool = all_files + scan_templates()
    label_tmpl, label_score = _pick_template(label_template_path, skip_label, all_pool, all_files,
        {"product":product,"category":category,"dimensions":dims,
         "lang_count":len(languages),"deze":False,"packaging":packaging_size,
         "acidic":acidic}, prods)
    box_tmpl, box_score = _pick_template(box_template_path, skip_box, all_pool, all_files,
        {"product":product,"category":category,"dimensions":"180x180",
         "lang_count":len(languages),"deze":True,"packaging":box_mult}, prods)

    lang_str   = "_".join(languages)
    now        = datetime.now()
    date_str   = f"{now.year}_{now.month:02d}"
    ext_of     = lambda tmpl: tmpl.get("extension", ".idml") if tmpl else ".idml"

    prod_colors = by_name(load_json(COLORS_FILE, {}) or {}, product, [])
    qr_path     = find_qr_for_product(product)
    logo_path   = find_logo_for_product(product)
    icon_lib    = {ic["id"]: ic for ic in load_json(ICONS_DIR / "icons.json", {}).get("icons", [])}
    trait_icons = [ICONS_DIR / icon_lib[i]["svg"]
                   for i in by_name(get_icon_assignments(prods), product, [])
                   if i in icon_lib and (ICONS_DIR / icon_lib[i]["svg"]).is_file()]
    # Pre-load translation data for each slot (None = skip)
    translations = [load_json(lf) if lf else None for lf in (lang_files or [])]
    apply_data_sheet(product, prod_cfg, lang_files or [], translations)
    safety_record = by_name((shipping_or_none() or {}).get("safety") or {}, product)

    def start_file(dest_path, src=None):
        try:
            shutil.copy2(src, dest_path) if src else dest_path.write_bytes(b"")
        except PermissionError:
            # OneDrive syncs a library read-only while it has a required column; it then denies new files
            raise PermissionError(f"OneDrive syncs {library} read-only on this PC, so no new file can be saved in it. "
                                  "A library syncs read-only while it has a required column.") from None

    def make_file(tmpl, dest_dir, dest_name, is_label):
        dest_path = dest_dir / dest_name
        if dest_path.exists():
            raise FileExistsError(f"File already exists: {dest_path}")
        if not tmpl:
            start_file(dest_path)
            return dest_path, {"colors": None, "qr": None, "logo": None, "translations": []}
        src_p = tmpl.get("path", "")
        src = Path(src_p) if Path(src_p).is_absolute() else label_path(src_p)
        if src is None or not src.is_file():
            raise FileNotFoundError(f"File not found: {src_p}")
        start_file(dest_path, src)
        if dest_path.suffix.lower() != '.idml':
            return dest_path, {"colors": None, "qr": None, "logo": None, "translations": []}
        return dest_path, fill_idml(dest_path, is_label=is_label, is_template=bool(tmpl.get("is_template")),
                                    colors=prod_colors, qr_path=qr_path, logo_path=logo_path, box_mult=box_mult,
                                    translations=translations, footer_values=footer_values, trait_icons=trait_icons,
                                    safety_record=safety_record, languages=languages,
                                    pack=packaging_size if is_label else box_mult)

    # The packaging label (sized from the product) and its box label (always 180x180).
    specs = []
    if not skip_label:
        specs.append(dict(type="packaging_label", tmpl=label_tmpl, score=label_score, is_label=True,
                          name=f"{product}_{packaging_size}_{lang_str}_{dims}_{date_str}_WIP{ext_of(label_tmpl)}",
                          packaging=packaging_size, dims=dims))
    if not skip_box:
        specs.append(dict(type="box_label", tmpl=box_tmpl, score=box_score, is_label=False,
                          name=f"{product}_{box_mult}_{lang_str}_180x180_{date_str}_box_WIP{ext_of(box_tmpl)}",
                          packaging=box_mult, dims="180x180"))

    results, new_entries = [], []
    for s in specs:
        path, ops = make_file(s["tmpl"], set_dir, s["name"], s["is_label"])
        rel = os.path.join(library, set_dir.name, s["name"])
        results.append({
            "type":     s["type"],
            "path":     str(path),
            "rel_path": rel,
            "filename": s["name"],
            "template": s["tmpl"]["filename"] if s["tmpl"] else None,
            "score":    s["score"],
            "ops":      ops,
        })
        new_entries.append({
            "filename":  s["name"],
            "path":      rel,
            "extension": ext_of(s["tmpl"]),
            "product":   product,
            "packaging": s["packaging"],
            "languages": languages,
            "dimensions":s["dims"],
            "date":      date_str.replace("_","-"),
            "deze":      not s["is_label"],
            "print_file":False,
            "sorted":    True,
            "wip":       True,
            "library":   library,
            "sku":       set_dir.name,
            "pub":       None,
        })

    def add_new(map_data):
        by_path = {f["path"]: f for f in map_data.get("files", [])}
        by_path.update({e["path"]: e for e in new_entries})
        map_data["files"]     = sorted(by_path.values(), key=lambda x: x["path"])
        map_data["generated"] = datetime.now().isoformat()
    update_map(add_new)

    append_history({
        "timestamp":    datetime.now().isoformat(),
        "product":      product,
        "languages":    languages,
        "packagingSize": packaging_size,
        "sku":          set_dir.name,
        "files": [{"type": r["type"], "filename": r["filename"], "path": r["path"]} for r in results],
    })

    return {"results": results}

# ── Product assets: QR codes, logos, thumbnails ────────────────────────────────
def _first_by_key(files, key):
    index = {}
    for f in files:
        index.setdefault(key(f), f)
    return index

def _qr_index() -> dict:
    """norm_name(product) -> its {product}_QR.png in the QR codes folder."""
    qr_dir = get_qr_dir()
    if not qr_dir.exists():
        return {}
    return _first_by_key(sorted(qr_dir.glob("*_QR.png")),
                         lambda f: norm_name(re.sub(r'_qr$', '', f.stem, flags=re.I)))

def _logo_index() -> dict:
    """norm_name(file stem) -> the logo file ({product}_LOGO.*) in the logos folder."""
    logo_dir = get_logo_dir()
    if not logo_dir.exists():
        return {}
    return _first_by_key((f for f in sorted(logo_dir.iterdir()) if f.is_file()),
                         lambda f: norm_name(f.stem))

def find_qr_for_product(product_name):
    """The {product}_QR.png in the QR codes folder (case/space insensitive), or None."""
    return _qr_index().get(norm_name(product_name))

def find_logo_for_product(product_name):
    """The {product}_LOGO.* in the logos folder (case/space insensitive), or None."""
    return _logo_index().get(norm_name(product_name) + "logo")

def _trim_to_content(img):
    """Crop away transparent/white padding so a logo's real ink bounds fill the frame."""
    from PIL import Image, ImageChops
    bbox = img.split()[-1].getbbox()  # alpha-channel bbox — trims true transparency
    if bbox and (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) < 0.98 * img.width * img.height:
        return img.crop(bbox)
    # Page had an opaque (e.g. white) background instead of transparency — trim near-white margins.
    rgb = img.convert('RGB')
    diff = ImageChops.difference(rgb, Image.new('RGB', rgb.size, (255, 255, 255)))
    bbox = diff.getbbox()
    return img.crop(bbox) if bbox else img

def _render_pdf_png(pdf_path, page, size, min_zoom, alpha) -> bytes:
    """Rasterize one PDF page to a PNG fitting size x size. A zoom floor keeps
    small pages crisp to downsample from; the 3000px cap keeps oversized
    artboards (e.g. a die-line page mistakenly used as a logo source) under
    MuPDF's pixmap limit ("Overly large image"). With alpha, the result is a
    transparent PNG cropped to its ink -- that's the logo case; without, it's
    the whole page, which *is* the label's content."""
    from PIL import Image
    def frame(pg):
        dim = max(pg.rect.width, pg.rect.height, 1)
        return None, min(max(min_zoom, size / dim), 3000 / dim)
    img = page_image(pdf_path, page, frame, alpha)
    if alpha:
        img = _trim_to_content(img)
    img.thumbnail((size, size), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()

def _slug(s: str) -> str:
    return re.sub(r'[^a-zA-Z0-9]+', '_', s).strip('_')

def _cached_png(cache_dir: Path, slug: str, source: Path, variant: str, render):
    """PNG bytes cached on disk as {slug}_{source mtime}[_{variant}].png; render()
    produces them on a miss (None if it fails). Cached images made from an
    older version of the same source file are purged, but other variants of the
    current version (e.g. the other pages of a PDF) are kept."""
    mtime = str(int(source.stat().st_mtime))
    cache_file = cache_dir / (f"{slug}_{mtime}" + (f"_{variant}" if variant else "") + ".png")
    if cache_file.exists():
        return cache_file.read_bytes()
    try:
        data = render()
    except Exception:
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    older = re.compile(re.escape(slug) + r"_(\d+)(?:_p\d+)?\.png")
    for f in cache_dir.glob(f"{slug}_*.png"):
        m = older.fullmatch(f.name)
        if m and m.group(1) != mtime:
            f.unlink(missing_ok=True)
    cache_file.write_bytes(data)
    return data

def get_logo_thumbnail(product_name: str):
    """Cached PNG bytes of a product's logo (PDF), or None."""
    logo = find_logo_for_product(product_name)
    if not logo:
        return None
    return _cached_png(LOGO_THUMB_DIR, _slug(product_name), logo, "",
                       lambda: _render_pdf_png(logo, 0, 240, 4.0, True))

# ── File preview + metadata (Browse Files) ──────────────────────────────────────
# PDFs are rasterized. IDML/INDD can't be rendered without InDesign itself
# (PyMuPDF opens an IDML but reports 0 pages), so for those the preview is the
# thumbnail InDesign embeds in the file's XMP metadata, as of its last save.
_PREVIEW_EXTS = ('.pdf', '.idml', '.indd')

def _inside(base: Path, path):
    """path, resolved, if it is base or inside it; None if it leads anywhere else. Every path a client sends
    that must stay in one folder is checked here."""
    try:
        full = Path(path).resolve()
        full.relative_to(base.resolve())
        return full
    except (ValueError, OSError):
        return None

def _resolve_label_path(rel_path: str, exts=_PREVIEW_EXTS):
    """Validate a client-supplied map path as a file in a label library on this PC with
    one of the given extensions. Returns the resolved Path, or None."""
    if not rel_path or Path(rel_path).suffix.lower() not in exts:
        return None
    full = label_path(rel_path)
    return full if full and full.is_file() else None

_XMP_IMG_OPEN, _XMP_IMG_CLOSE = b"<xmpGImg:image>", b"</xmpGImg:image>"
_B64_RUN = re.compile(rb"(?:[A-Za-z0-9+/=\r\n ]|&#x[0-9A-Fa-f]+;)+")

def _xmp_images(buf: bytes) -> list:
    """Decode the xmpGImg thumbnails in an XMP text buffer, preferring the
    per-page ones (xmpTPg:PageNumber). An INDD can store one image body in
    several separate extents with binary junk between them, so after the opening
    tag this follows the long base64 runs in file order up to the closing tag.
    Every image must then decode completely or it is dropped -- a damaged read
    can never produce a broken preview -- and page thumbnails are only returned
    as an unbroken run from page 1, so a missing page can't shift the numbering."""
    import base64
    from PIL import Image
    pages, others, pos = {}, [], 0
    while True:
        i = buf.find(_XMP_IMG_OPEN, pos)
        if i < 0:
            break
        j = pos = i + len(_XMP_IMG_OPEN)
        parts = []
        for k, m in enumerate(_B64_RUN.finditer(buf, j, j + 600_000)):
            run, last = m.group(0), buf.startswith(_XMP_IMG_CLOSE, m.end())
            if k == 0 and m.start() != j:
                break                          # body must start right after the tag
            if k > 0 and len(run) < 200 and not last:
                continue                       # junk between extents
            parts.append(run)
            if last:
                break
        else:
            parts = []                         # never reached the closing tag
        b64 = re.sub(rb"[^A-Za-z0-9+/]", b"", re.sub(rb"&#x[0-9A-Fa-f]+;", b"", b"".join(parts)))
        if not b64:
            continue
        try:
            data = base64.b64decode(b64 + b"=" * (-len(b64) % 4))
            Image.open(io.BytesIO(data)).load()
        except Exception:
            continue
        num = re.findall(rb"<xmpTPg:PageNumber>(\d+)<", buf[max(0, i - 500):i])
        if num:
            pages.setdefault(int(num[-1]), data)
        else:
            others.append(data)
    if pages:
        run, n = [], 1
        while n in pages:
            run.append(pages[n])
            n += 1
        return run
    return others

def _indd_previews(data: bytes) -> list:
    """INDD is stored in 4096-byte pages whose last 144 bytes aren't payload,
    and every save appends a fresh XMP packet without erasing the old ones. So:
    drop the page tails, then use the page thumbnails of the packet(s) with the
    newest xmp:ModifyDate. The newest packet is often the one whose pages end up
    scattered and unreadable, but an older packet with the *same* ModifyDate is
    the same save (InDesign writes the metadata more than once per save), so
    that is an equally current preview. A packet from an earlier save never is
    used: no preview is better than an out-of-date one."""
    flat = b"".join(data[o:o + 3952] for o in range(0, len(data), 4096))
    begins = [m.start() for m in re.finditer(rb"<\?xpacket begin", flat)]
    packets = []
    for n, b in enumerate(begins):
        seg = flat[b:begins[n + 1] if n + 1 < len(begins) else len(flat)]
        mod = re.search(rb"<xmp:ModifyDate>([^<]*)</xmp:ModifyDate>", seg)
        packets.append((mod.group(1) if mod else b"", b, seg))
    if not packets:
        return []
    newest = max(p[0] for p in packets)
    for date, _, seg in sorted(packets, key=lambda p: p[1], reverse=True):
        if date == newest:
            imgs = _xmp_images(seg)
            if imgs:
                return imgs
    return []

_preview_cache = {}   # (path, mtime_ns) -> [jpeg bytes]

def embedded_previews(full: Path) -> list:
    """Page thumbnails InDesign embedded in an IDML/INDD file (JPEG bytes)."""
    key = (str(full), full.stat().st_mtime_ns)
    if key in _preview_cache:
        return _preview_cache[key]
    try:
        if full.suffix.lower() == '.idml':
            with zipfile.ZipFile(full) as z:
                previews = _xmp_images(z.read("META-INF/metadata.xml"))
        else:
            previews = _indd_previews(full.read_bytes())
    except Exception:
        previews = []
    if len(_preview_cache) >= 64:
        _preview_cache.pop(next(iter(_preview_cache)))
    _preview_cache[key] = previews
    return previews

def _idml_color_settings(full: Path) -> dict:
    """The document's CMYK/RGB working profiles, from designmap.xml."""
    with zipfile.ZipFile(full) as z:
        head = z.read("designmap.xml").decode("utf-8", "replace")
    doc = re.search(r"<Document\b[^>]*>", head)
    attrs = doc.group(0) if doc else ""
    get = lambda a: (re.search(rf'\b{a}="([^"]*)"', attrs) or [None, None])[1]
    return {"cmyk": get("CMYKProfile"), "rgb": get("RGBProfile")}

def _icc_space(p: bytes):
    if len(p) < 132 or p[36:40] != b"acsp":
        return None
    sig = p[16:20].decode("latin1").strip()
    return {"GRAY": "Gray"}.get(sig, sig)

def _icc_description(p: bytes):
    """Human-readable profile name from an ICC profile's 'desc' tag (v2 or v4)."""
    count = int.from_bytes(p[128:132], "big")
    for i in range(min(count, 64)):
        e = 132 + 12 * i
        if p[e:e + 4] != b"desc":
            continue
        off, size = int.from_bytes(p[e + 4:e + 8], "big"), int.from_bytes(p[e + 8:e + 12], "big")
        tag = p[off:off + size]
        if tag[:4] == b"desc":
            n = int.from_bytes(tag[8:12], "big")
            return tag[12:12 + n].split(b"\0")[0].decode("latin1").strip() or None
        if tag[:4] == b"mluc":
            ln, o = int.from_bytes(tag[20:24], "big"), int.from_bytes(tag[24:28], "big")
            return tag[o:o + ln].decode("utf-16-be", "replace").strip() or None
    return None

def _pdf_color_info(doc) -> dict:
    """Embedded ICC profiles and the output intent (if any) found in the PDF."""
    profiles, seen_refs, intent = [], set(), None
    for x in range(1, doc.xref_length()):
        try:
            obj = doc.xref_object(x)
        except Exception:
            continue
        for ref in re.findall(r"/ICCBased\s+(\d+)\s+0\s+R", obj):
            if ref in seen_refs:
                continue
            seen_refs.add(ref)
            try:
                prof = doc.xref_stream(int(ref))
            except Exception:
                continue
            space = _icc_space(prof)
            entry = {"space": space, "name": _icc_description(prof)} if space else None
            if entry and entry not in profiles:
                profiles.append(entry)
        if "/OutputConditionIdentifier" in obj and intent is None:
            m = re.search(r"/OutputConditionIdentifier\s*\(((?:\\.|[^\\)])*)\)", obj)
            intent = m.group(1) if m else None
    return {"profiles": profiles, "output_intent": intent}

def _pdf_size_mm(doc) -> list:
    """First page's size in mm as the PDF defines it (bleed included, if any)."""
    r = doc.load_page(0).rect
    return [round(r.width * MM_PER_PT, 1), round(r.height * MM_PER_PT, 1)]

def get_file_info(rel_path: str):
    """Metadata for the Browse Files preview panel, or None for a bad path.
    Deliberately no author and no filesystem/XMP dates: authors aren't recorded
    in these files, and dates inherited from templates or reset by OneDrive
    sync would mislead. 'rev' is only a cache-busting token for thumbnails."""
    full = _resolve_label_path(rel_path)
    if full is None:
        return None
    ext, st = full.suffix.lower(), full.stat()
    info = {"kind": ext[1:], "size_bytes": st.st_size, "rev": int(st.st_mtime), "page_count": 0}
    try:
        if ext == '.pdf':
            doc = pymupdf().open(str(full))
            try:
                info["page_count"] = doc.page_count
                if doc.page_count:
                    info["size_mm"] = _pdf_size_mm(doc)
                info["color"] = _pdf_color_info(doc)
            finally:
                doc.close()
        else:
            info["page_count"] = len(embedded_previews(full))
            if ext == '.idml':
                info["color"] = _idml_color_settings(full)
    except Exception:
        pass
    return info

def get_file_thumbnail(rel_path: str, page: int = 0):
    """(bytes, mime) for one page preview of a PDF (rendered, cached on disk),
    or of an IDML/INDD (InDesign's embedded thumbnail). None for anything that
    isn't a real, in-bounds file with a preview (also guards path traversal)."""
    full = _resolve_label_path(rel_path)
    if full is None:
        return None
    if full.suffix.lower() != '.pdf':
        previews = embedded_previews(full)
        return (previews[page], "image/jpeg") if 0 <= page < len(previews) else None
    data = _cached_png(FILE_THUMB_DIR, _slug(rel_path), full, f"p{page}",
                       lambda: _render_pdf_png(full, page, 320, 2.0, False))
    return (data, "image/png") if data else None

# ── Package mockups (Browse Files) ──────────────────────────────────────────────
# A label's print PDF shown on a photo of its package -- see mockups.py and
# assets/mockups/mockups.json. mockups needs numpy, so it is only imported here.
_MOCKUP_LOCK = threading.Lock()      # one render at a time: each holds a few 100 MB
_MOCKUP_PREVIEW, _MOCKUP_EXPORT = 900, 2000

def _mockups_module():
    try:
        import mockups
        return mockups, None
    except ImportError as exc:
        return None, f"Mockups need the {exc.name or 'numpy'} package (pip install numpy)."

def _label_pdf_for(full: Path):
    """The PDF a mockup is made from: the file itself, or for an .indd/.idml the PDF
    exported next to it under the same name (the +2mm print one first, then the newest)."""
    from glob import escape
    if full.suffix.lower() == ".pdf":
        return full
    twins = list(full.parent.glob(escape(full.stem) + "*.pdf"))
    return max(twins, key=lambda f: ("2mm" in f.name.lower(), f.stat().st_mtime)) if twins else None

def _mockup_plan(rel_path: str):
    """(plan, None) with what a label's mockup is made of, or (None, reason). None
    overall for a bad path."""
    full = _resolve_label_path(rel_path)
    if full is None:
        return None
    mk, missing = _mockups_module()
    if mk is None:
        return None, missing
    cfg = load_config()
    entry = label_entry(rel_path, full.name, make_catalogue(cfg))
    if entry["deze"]:
        return None, "Box labels have no mockup."
    prod = next((p for p in cfg.get("products", []) if p["name"] == entry["product"]), None)
    if prod is None:
        return None, "The label’s product isn’t known, so there is no picture to put it on."
    name, photo = mk.choose(MOCKUP_DIR, prod.get("category"), prod.get("acidic", False), entry["packaging"])
    if name is None:
        return None, photo
    pdf = _label_pdf_for(full)
    if pdf is None:
        return None, "A mockup is made from the label’s PDF, and there isn’t one next to this file."
    try:
        pages = len(mk.label_info(pdf, entry["dimensions"]))
    except Exception as exc:
        return None, f"Could not read the label’s PDF ({exc.__class__.__name__})."
    if not pages:
        return None, "The label’s PDF has no pages."
    # changes whenever the label, the photo or its settings change
    token = "|".join(str(int(f.stat().st_mtime)) for f in (pdf, MOCKUP_DIR / photo["photo"], MOCKUP_DIR / "mockups.json",
                                                           Path(mk.__file__)))
    return {"mk": mk, "name": name, "photo": photo, "pdf": pdf, "made_from": pdf.name if pdf != full else None,
            "dims": entry["dimensions"],
            "views": mk.views_for(photo, pages), "token": token}, None

def get_mockup_info(rel_path: str):
    """What the preview panel needs to offer a mockup, or None for a bad path."""
    got = _mockup_plan(rel_path)
    if got is None:
        return None
    plan, reason = got
    if plan is None:
        return {"available": False, "reason": reason}
    import hashlib
    return {"available": True, "photo": plan["name"], "views": plan["views"],
            "made_from": plan["made_from"],
            "rev": hashlib.sha1(plan["token"].encode()).hexdigest()[:10]}

def get_product_mockup(product: str):
    """The mockup for a product's page: its newest label that has a mockup picture (newest by the
    date in the file name -- file dates are reset by OneDrive sync; then finished before WIP, then
    most recently made by this app, then the print PDF), with that label's mockup info."""
    files = [f for f in load_json(MAP_FILE, {}).get("files", []) if f.get("product") == product and not f.get("deze")]
    if not files:
        return {"available": False, "reason": "There are no labels for this product yet."}
    made = {}                                    # file stem -> when this app made it
    for h in load_json(HISTORY_FILE, []) or []:
        for f in h.get("files", []):
            made.setdefault(Path(f.get("path", "")).stem.lower(), h.get("timestamp", ""))
    def made_at(f):                              # its print PDF is named after the InDesign file
        stem = Path(f["path"]).stem.lower()
        return max((t for s, t in made.items() if s and stem.startswith(s)), default="")
    files.sort(key=lambda f: (f.get("date") or "", not f.get("wip"), made_at(f), bool(f.get("print_file")),
                              f.get("extension") == ".pdf", f["path"]), reverse=True)
    first_reason, tried = None, set()
    for f in files:
        if f.get("packaging") in tried:          # same pack, same (missing) picture
            continue
        info = get_mockup_info(f["path"])
        if info and info.get("available"):
            return {**info, "path": f["path"], "filename": f["filename"], "date": f.get("date"),
                    "packaging": f.get("packaging")}
        if info and info.get("reason", "").startswith("There is no mockup picture"):
            tried.add(f.get("packaging"))
        first_reason = first_reason or (info or {}).get("reason")
    return {"available": False, "reason": first_reason or "None of this product’s labels can be shown as a mockup."}

def get_mockup(rel_path: str, view: str, export: bool):
    """(bytes, mime) of a label's mockup: a quick JPEG preview (cached on disk) or a
    full-size PNG to save. None if there is none."""
    got = _mockup_plan(rel_path)
    plan = got and got[0]
    if not plan or view not in plan["views"]:
        return None
    size, fmt, ext = (_MOCKUP_EXPORT, "PNG", "png") if export else (_MOCKUP_PREVIEW, "JPEG", "jpg")
    def make():
        with _MOCKUP_LOCK:
            return plan["mk"].render(MOCKUP_DIR, plan["photo"], plan["pdf"], plan["dims"], view, size, fmt)
    if export:                       # saved by the user anyway, and big: not worth keeping
        try:
            return make(), "image/png"
        except Exception:
            print(f"mockup export failed for {rel_path}", file=sys.stderr); traceback.print_exc()
            return None
    import hashlib
    slug = f"{_slug(rel_path)}_{view}{size}"
    key = hashlib.sha1(plan["token"].encode()).hexdigest()[:10]
    cache_file = MOCKUP_CACHE_DIR / f"{slug}_{key}.{ext}"
    if cache_file.exists():
        return cache_file.read_bytes(), "image/jpeg"
    try:
        data = make()
    except Exception:
        print(f"mockup failed for {rel_path}", file=sys.stderr); traceback.print_exc()
        return None
    MOCKUP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for f in MOCKUP_CACHE_DIR.glob(f"{slug}_*.{ext}"):        # made from an older label / photo
        if re.fullmatch(re.escape(slug) + r"_[0-9a-f]{10}\." + ext, f.name):
            f.unlink(missing_ok=True)
    cache_file.write_bytes(data)
    return data, "image/jpeg"

# ── Open file/folder in OS ─────────────────────────────────────────────────────
def open_path(p):
    if os.name == "nt":
        if Path(p).is_dir():
            subprocess.Popen(['explorer', str(p)])
        else:
            ctypes.windll.shell32.ShellExecuteW(0, "open", str(p), None, None, 1)
    elif os.uname().sysname == "Darwin":
        subprocess.Popen(["open", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)])

def reveal_path(p):
    if os.name == "nt":
        # ShellExecuteW activates and brings the window to the foreground
        ctypes.windll.shell32.ShellExecuteW(
            0, None, "explorer.exe", f'/select,"{p}"', None, 1
        )
    elif os.uname().sysname == "Darwin":
        subprocess.Popen(["open", "-R", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(Path(p).parent)])

def trash_path(p):
    """Move a file to the system Recycle Bin / Trash (non-destructive delete)."""
    path = Path(p)
    if not path.exists():
        raise FileNotFoundError(f"File not found: {p}")
    if os.name == "nt":
        # Use VB FileSystem via PowerShell — always available on Windows
        ps_cmd = (
            "Add-Type -AssemblyName Microsoft.VisualBasic; "
            f"[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile("
            f"'{str(path)}', 'OnlyErrorDialogs', 'SendToRecycleBin')"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True, text=True, creationflags=_NO_WINDOW
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "Trash failed")
    elif os.uname().sysname == "Darwin":
        subprocess.run(["osascript", "-e",
            f'tell app "Finder" to delete POSIX file "{path}"'], check=True)
    else:
        # freedesktop trash-cli fallback
        subprocess.run(["gio", "trash", str(path)], check=True)

# ── Updates ────────────────────────────────────────────────────────────────────
# An update is a run of the installer, the one place that knows how to replace this app safely.
# It records the commit it installed in VERSION_FILE; a copy without that record (a source
# checkout) never offers to update. Every new commit on the branch counts as an update, the
# same as running install.bat by hand.
UPDATE_REPO          = "Nyedveg/Etiketas"
UPDATE_BRANCH        = "main"
UPDATE_COMMITS_URL   = f"https://api.github.com/repos/{UPDATE_REPO}/commits?sha={UPDATE_BRANCH}&per_page=30"
UPDATE_INSTALLER_URL = f"https://raw.githubusercontent.com/{UPDATE_REPO}/{UPDATE_BRANCH}/install.ps1"
UPDATE_CHECK_TTL     = 600   # seconds; GitHub allows 60 anonymous requests an hour per network
VERSION_FILE         = BASE_DIR / "installed_version.txt"
# Outside the app folder, because they have to outlive the swap.
UPDATE_TEMP          = Path(tempfile.gettempdir())
UPDATE_SCRIPT        = UPDATE_TEMP / "etiketas_update.ps1"
UPDATE_STATUS_FILE   = UPDATE_TEMP / "etiketas_update_status.json"
UPDATE_LOG           = UPDATE_TEMP / "etiketas_update.log"
_BREAKAWAY           = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
_update_checked      = {"at": 0.0, "result": None}
_update_proc         = None

def _download(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Etiketas-updater"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read()

def installed_commit():
    try:
        text = VERSION_FILE.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None
    return text if re.fullmatch(r"[0-9a-f]{40}", text) else None

def check_for_update(force=False):
    """What GitHub has beyond the installed commit. Not being able to ask is not worth
    interrupting anyone for: there is just nothing to offer until the next check."""
    commit = installed_commit()
    if commit is None:
        return {"managed": False, "available": False}
    if not force and _update_checked["result"] and time.time() - _update_checked["at"] < UPDATE_CHECK_TTL:
        return _update_checked["result"]
    base = {"managed": True, "current": commit[:7]}
    try:
        commits = json.loads(_download(UPDATE_COMMITS_URL))
        shas = [c["sha"] for c in commits]
        new = commits[:shas.index(commit)] if commit in shas else commits
        result = {**base, "available": bool(new), "latest": shas[0][:7], "truncated": commit not in shas,
                  "changes": [{"message": c["commit"]["message"].partition("\n")[0],
                               "date": c["commit"]["committer"]["date"]} for c in new]}
    except Exception:
        return {**base, "available": False, "error": "Could not reach GitHub to check for updates."}
    _update_checked.update(at=time.time(), result=result)
    return result

def start_update():
    """Runs the latest installer, the same one install.bat fetches, on this copy of the app."""
    global _update_proc
    if installed_commit() is None:
        raise ValueError("This copy of Etiketas was not set up by the installer, so it cannot update itself.")
    if _update_proc and _update_proc.poll() is None:
        return
    script = _download(UPDATE_INSTALLER_URL)
    if b"Etiketas installer" not in script:     # a proxy's login page, say
        raise ValueError("The download from GitHub was not the Etiketas installer.")
    UPDATE_SCRIPT.write_bytes(script)
    save_json(UPDATE_STATUS_FILE, {"state": "running", "step": "Starting"})
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(UPDATE_SCRIPT),
           "Update", "-Yes", "-Relaunch", "-InstallDir", str(BASE_DIR), "-StatusFile", str(UPDATE_STATUS_FILE)]
    # Not started from the app folder: a process working in a folder stops it being moved.
    with open(UPDATE_LOG, "wb") as log:
        spawn = dict(cwd=UPDATE_TEMP, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        try:
            # The installer stops this server and must outlive it. Python's launchers can keep the
            # app in a job that dies with them, which would take the installer down too.
            _update_proc = subprocess.Popen(cmd, creationflags=_NO_WINDOW | _BREAKAWAY, **spawn)
        except OSError:     # this job doesn't allow leaving
            _update_proc = subprocess.Popen(cmd, creationflags=_NO_WINDOW, **spawn)

def update_progress():
    exited = _update_proc is not None and _update_proc.poll() is not None   # checked before reading the file
    try:
        status = json.loads(UPDATE_STATUS_FILE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {"state": "idle"}
    except (OSError, ValueError):   # being rewritten right now
        status = {"state": "running", "step": ""}
    if status.get("state") == "running" and exited:
        status = {"state": "failed", "error": "The installer stopped before it finished."}
    return {**status, "log": str(UPDATE_LOG)}

# ── Config merging ─────────────────────────────────────────────────────────────
def load_config():
    """The live config, completed with any languages and sizes new in the bundled default, and with SKU Master's
    products (_products). Not written back: saving does that. The one way the config is read, so the screens and
    label creation always see the same products, languages and sizes."""
    cfg = load_json(CFG_FILE)
    default = load_json(DEFAULT_CFG_FILE, {})
    if not cfg:
        if CONFIG_DIR.parent.is_dir() and (cfg is not None or not CFG_FILE.exists()):   # first run -- but never because a read failed
            save_json(CFG_FILE, default)
        return _with_local({**default, "products": _products(default.get("products", []))})
    _upgrade_saved_config(cfg)
    have_langs = {l["code"]: l for l in cfg["languages"]}
    for lang in default.get("languages", []):
        have = have_langs.get(lang["code"])
        if have is None:
            cfg["languages"].append(lang)
        else:       # saved before languages carried these
            for key in ("iso", "alt"):
                if key in lang:
                    have.setdefault(key, lang[key])
    for key in ("dimensions", "packagingSizes", "boxMultipliers"):
        for k, v in default.get(key, {}).items():
            if k not in cfg.get(key, {}):
                cfg.setdefault(key, {})[k] = v
    cfg["products"] = _products(cfg.get("products", []))
    return _with_local(cfg)

# ── HTTP handler ───────────────────────────────────────────────────────────────
# Reached via 127.0.0.1, not "localhost": browsers try the IPv6 address first,
# the server only listens on IPv4, and on Windows a refused ::1 connection takes
# seconds to fail -- measured at ~160 ms extra per request versus ~5 ms.
_LOCAL_HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
_WRITE_LOCK = threading.Lock()   # the server is threaded; serialize anything that writes files

def _abs_label_path(p):
    """A client-supplied path to open or show: a map path (in a label library), or already absolute."""
    if p and not Path(p).is_absolute():
        full = label_path(p)
        if full is None:
            raise FileNotFoundError(f"File not found: {p}")
        return str(full)
    return p

def _attachment(name):
    """The header that makes a response a download, with a plain name for anything that can't read the real one."""
    ascii_name = re.sub(r'[^A-Za-z0-9._ +()-]', '_', name)
    return {"Content-Disposition": f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(name)}'}

def _ok_json(fn):
    """POST handler -> {"ok": True, **returned} on success, {"ok": False, "error": ...} on any exception."""
    def wrapper(self, body):
        try:
            self.send_json({"ok": True, **(fn(self, body) or {})})
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)})
    return wrapper

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"   # keep-alive: _send gives every response a Content-Length
    timeout = 60                    # free the thread of a connection the browser abandoned

    def log_message(self, fmt, *args):
        pass  # silence request logs

    # -- responses ------------------------------------------------------------------
    def _send(self, status=200, body=b"", ctype=None, headers=None):
        self.send_response(status)
        if ctype:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def send_json(self, data, status=200):
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def send_404(self):
        self._send(404)

    def send_file(self, path, mime, cache="no-cache"):
        """Serve a file with an ETag, so an unchanged one costs a 304, not a re-download."""
        path = Path(path)
        try:
            st = path.stat()
            if not path.is_file():
                return self.send_404()
            etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", cache)
                return self.end_headers()
            self._send(200, path.read_bytes(), mime, {"ETag": etag, "Cache-Control": cache})
        except OSError:
            self.send_404()

    def send_under(self, base, rel):
        """Serve base/rel, refusing anything that resolves outside base."""
        full = _inside(base, base / unquote(rel))
        if full is None:
            return self.send_404()
        self.send_file(full, mimetypes.guess_type(full.name)[0] or "application/octet-stream")

    def send_image(self, data, mime):
        """A generated image (thumbnail); the URL changes when its source does, so cache hard."""
        self._send(200, data, mime, {"Cache-Control": "public, max-age=604800"})

    # -- request checks -----------------------------------------------------------------
    def _local_request(self):
        """False for requests that look like they come from a web page on another
        origin (the app is only ever used from its own page) or via a rebinding
        hostname. Without this, any website open in the browser could call the API."""
        origin = self.headers.get("Origin")
        return (self.headers.get("Host", "") in _LOCAL_HOSTS
                and (origin is None or urlparse(origin).netloc in _LOCAL_HOSTS))

    def _arg(self, name, default=None):
        return (self.query.get(name) or [default])[0]

    # -- GET ----------------------------------------------------------------------------
    def do_GET(self):
        url = urlparse(self.path)
        path, self.query = url.path, parse_qs(url.query)
        if not self._local_request():
            return self._send(403)

        if path == "/api/_shutdown":
            # Internal: a newer instance is asking this one to step aside.
            self._send(200, b"ok")
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        elif path in ("/", "/index.html"):
            if self.headers.get("Host", "").startswith("localhost"):
                self._send(302, headers={"Location": f"http://127.0.0.1:{PORT}/"})
            else:
                self.send_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
        elif path.startswith("/static/"):
            self.send_under(STATIC_DIR, path[len("/static/"):])
        elif path.startswith("/icons/"):
            self.send_under(ICONS_DIR, path[len("/icons/"):])
        elif path.startswith("/ghs/"):
            self.send_under(GHS_DIR, path[len("/ghs/"):])
        elif path in self.GET_ROUTES:
            getattr(self, self.GET_ROUTES[path])()
        else:
            self.send_404()

    GET_ROUTES = {
        "/api/config":          "api_config",
        "/api/map":             "api_map",
        "/api/scan":            "api_scan",
        "/api/pick_dir":        "api_pick_dir",
        "/api/resource_dirs":   "api_resource_dirs",
        "/api/sync_status":     "api_sync_status",
        "/api/libraries":       "api_libraries",
        "/api/templates":       "api_templates",
        "/api/translations":    "api_translations",
        "/api/history":         "api_history",
        "/api/colors":          "api_colors",
        "/api/icons":           "api_icons",
        "/api/icon_assignments":"api_icon_assignments",
        "/api/assets_check":    "api_assets_check",
        "/api/logo_thumb":      "api_logo_thumb",
        "/api/file_thumb":      "api_file_thumb",
        "/api/mockup_info":     "api_mockup_info",
        "/api/mockup":          "api_mockup",
        "/api/product_mockup":  "api_product_mockup",
        "/api/file_info":       "api_file_info",
        "/api/shipping":        "api_shipping",
        "/api/sharepoint":      "api_sharepoint",
        "/api/skus":            "api_skus",
        "/api/update/check":    "api_update_check",
        "/api/update/progress": "api_update_progress",
    }

    def api_sharepoint(self):
        self.send_json(sharepoint_status())

    def api_skus(self):
        """The SKU lists, or why they can't be read. signIn says signing in would fix it."""
        try:
            settings = sharepoint_settings()
            self.send_json(skulists.read(settings, SKU_CACHE_FILE))
        except ImportError:
            self.send_json({"error": "Signing in needs the msal package. Run the installer again to add it."})
        except sharepoint.SharePointError as e:
            self.send_json({"error": str(e), "signIn": isinstance(e, sharepoint.NotSignedIn)})

    def api_config(self):
        cfg = load_config()
        self.send_json({**cfg, "rules": config_rules(cfg)})

    def api_shipping(self):
        """The shipping data, or why it can't be read. signIn says signing in would fix it."""
        try:
            self.send_json(load_shipping(fresh=True))
        except ImportError:
            self.send_json({"error": "Signing in needs the msal package. Run the installer again to add it."})
        except sharepoint.SharePointError as e:
            self.send_json({"error": str(e), "signIn": isinstance(e, sharepoint.NotSignedIn)})

    def api_update_check(self):
        self.send_json(check_for_update(force=self._arg("force") == "1"))

    def api_update_progress(self):
        self.send_json(update_progress())

    def api_map(self):
        self.send_json({**load_json(MAP_FILE, {"generated": None, "files": []}), "libraries": library_state()})

    def api_scan(self):
        """The label files on this PC, with their publication as SharePoint has it now (read outside the lock: the
        network mustn't hold up saving files)."""
        files = scan_labels()
        problem = add_publication(files)
        with _WRITE_LOCK:
            map_data = {"generated": datetime.now().isoformat(), "files": files,
                        "publication": {"error": problem} if problem else {"readAt": datetime.now().isoformat(timespec="seconds")}}
            save_json(MAP_FILE, map_data)
        self.send_json({**map_data, "libraries": library_state()})

    def api_pick_dir(self):
        try:
            import tkinter as tk
            from tkinter import filedialog
            root_tk = tk.Tk(); root_tk.withdraw()
            root_tk.attributes('-topmost', True)
            selected = filedialog.askdirectory(title="Select folder to read")
            root_tk.destroy()
            self.send_json({"ok": True, "path": selected or None})
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)})

    def api_resource_dirs(self):
        live = {"logos": get_logo_dir(), "qrcodes": get_qr_dir(), "templates": get_template_dir(),
                "translations": get_translations_dir()}
        self.send_json({
            **{k: str(v) for k, v in live.items()},
            "defaults": {k: str(default_resource_dir(k)) for k in RESOURCE_DIRS},
            "missing": [k for k, v in live.items() if not v.is_dir()],
        })

    def api_sync_status(self):
        self.send_json(get_sync_status())

    def api_libraries(self):
        self.send_json({"libraries": library_state()})

    def api_templates(self):
        t = scan_templates()
        self.send_json({"templates": t, "count": len(t)})

    def api_translations(self):
        self.send_json({"files": list_translations(get_translations_dir())})

    def api_history(self):
        self.send_json({"history": load_json(HISTORY_FILE, [])})

    # Colours and icons are kept by product name. They go to the page under the names the products have now, so
    # saving them moves any kept under an older spelling (labelnames.respelled).
    def api_colors(self):
        names = [p["name"] for p in load_config().get("products", [])]
        self.send_json({"colors": {**{n: ["#808080"] * 6 for n in names}, **respelled(load_json(COLORS_FILE, {}) or {}, names)}})

    def api_icons(self):
        self.send_json(load_json(ICONS_DIR / "icons.json", {"icons": [], "products": []}))

    def api_icon_assignments(self):
        products = load_config().get("products", [])
        self.send_json({"assignments": respelled(get_icon_assignments(products), [p["name"] for p in products])})

    def api_assets_check(self):
        qr, logos = _qr_index(), _logo_index()
        self.send_json({
            p["name"]: {"qr": norm_name(p["name"]) in qr, "logo": norm_name(p["name"]) + "logo" in logos}
            for p in load_config().get("products", [])
        })

    def api_logo_thumb(self):
        product = self._arg("product")
        data = get_logo_thumbnail(product) if product else None
        if data:
            self.send_image(data, "image/png")
        else:
            self.send_404()

    def api_file_thumb(self):
        rel = self._arg("path")
        try:
            page = int(self._arg("page", "0"))
        except ValueError:
            page = 0
        result = get_file_thumbnail(rel, page) if rel else None
        if result:
            self.send_image(*result)
        else:
            self.send_404()

    def api_mockup_info(self):
        rel = self._arg("path")
        info = get_mockup_info(rel) if rel else None
        if info is not None:
            self.send_json(info)
        else:
            self.send_404()

    def api_product_mockup(self):
        product = self._arg("product")
        if product:
            self.send_json(get_product_mockup(product))
        else:
            self.send_404()

    def api_mockup(self):
        rel, view = self._arg("path"), self._arg("view", "front")
        export = self._arg("download") == "1"
        result = get_mockup(rel, view, export) if rel else None
        if not result:
            return self.send_404()
        if export:
            name = Path(rel).stem + ("_mockup_back" if view == "back" else "_mockup") + ".png"
            self._send(200, result[0], result[1], {**_attachment(name), "Cache-Control": "no-store"})
        else:
            self.send_image(*result)

    def api_file_info(self):
        rel = self._arg("path")
        info = get_file_info(rel) if rel else None
        if info is not None:
            self.send_json(info)
        else:
            self.send_404()

    # -- POST ---------------------------------------------------------------------------
    def do_POST(self):
        path = urlparse(self.path).path
        if not self._local_request():
            return self._send(403)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else {}
        except ValueError:
            return self._send(400)
        handler = self.POST_ROUTES.get(path)
        if handler is None:
            return self.send_404()
        if path in self.SHAREPOINT_ROUTES:      # nothing on disk to guard, and a slow network mustn't hold up saving files
            return getattr(self, handler)(body)
        with _WRITE_LOCK:
            getattr(self, handler)(body)

    SHAREPOINT_ROUTES = {"/api/sharepoint/sign_in", "/api/sharepoint/sign_out", "/api/skus/add", "/api/skus/root", "/api/skus/save",
                         "/api/shipping/save", "/api/safety/save", "/api/publish", "/api/unpublish", "/api/libraries/sync"}

    POST_ROUTES = {
        "/api/config/save":          "api_config_save",
        "/api/colors/save":          "api_colors_save",
        "/api/icon_assignments/save":"api_icon_assignments_save",
        "/api/shipping/save":        "api_shipping_save",
        "/api/shipping/packing_list":"api_packing_list",
        "/api/safety/save":          "api_safety_save",
        "/api/sharepoint/sign_in":   "api_sharepoint_sign_in",
        "/api/sharepoint/sign_out":  "api_sharepoint_sign_out",
        "/api/skus/add":             "api_skus_add",
        "/api/skus/root":            "api_skus_root",
        "/api/skus/save":            "api_skus_save",
        "/api/update/install":       "api_update_install",
        "/api/find_template":        "api_find_template",
        "/api/create":               "api_create",
        "/api/open":                 "api_open",
        "/api/reveal":               "api_reveal",
        "/api/trash":                "api_trash",
        "/api/publish":              "api_publish",
        "/api/unpublish":            "api_unpublish",
        "/api/libraries/sync":       "api_libraries_sync",
    }

    @_ok_json
    def api_config_save(self, body):
        save_config(body)

    @_ok_json
    def api_colors_save(self, body):
        save_json(COLORS_FILE, body)

    @_ok_json
    def api_icon_assignments_save(self, body):
        save_json(ICON_ASSIGN_FILE, body)

    def _saved_shipping(self, save):
        """Runs a save, then answers with the shipping data as it now is, whether or not the save went through:
        a save that stopped part way has still changed the lists, and the page carries on from what they hold."""
        try:
            save()
            out = {"ok": True}
        except (ValueError, ImportError, sharepoint.SharePointError) as e:
            out = {"ok": False, "error": str(e)}
        try:
            out["data"] = load_shipping(fresh=True)
        except (ImportError, sharepoint.SharePointError):
            pass
        self.send_json(out)

    def api_shipping_save(self, body):
        def save():
            if not all(isinstance(body.get(k), list) for k in ("products", "pallets", "containers", "boxes", "tables")):
                raise ValueError("Shipping data must have products, pallets, containers, boxes and tables")
            save_shipping(body)
        self._saved_shipping(save)

    def api_safety_save(self, body):
        def save():
            if not isinstance(body.get("products"), dict):
                raise ValueError("Safety data must have products")
            save_safety(body["products"], body.get("base"))
        self._saved_shipping(save)

    @_ok_json
    def api_sharepoint_sign_in(self, body):
        sharepoint.session(sharepoint_settings()).sign_in()

    @_ok_json
    def api_sharepoint_sign_out(self, body):
        sharepoint.session(sharepoint_settings()).sign_out()
        SKU_CACHE_FILE.unlink(missing_ok=True)      # what this account could read goes with it
        SHIPPING_CACHE_FILE.unlink(missing_ok=True)
        _shipping_read["data"] = None

    @_ok_json
    def api_skus_add(self, body):
        settings = sharepoint_settings()
        return {"sku": skulists.add_sku(settings, body.get("code"), (body.get("name") or "").strip(), body.get("packaging"),
                                        active=body.get("active") is not False)}

    @_ok_json
    def api_skus_root(self, body):
        settings = sharepoint_settings()
        return {"rows": skulists.add_root(settings, body.get("code"), (body.get("name") or "").strip(), (body.get("note") or "").strip())}

    @_ok_json
    def api_skus_save(self, body):
        if not isinstance(body.get("changes"), list):
            raise ValueError("Nothing to save")
        settings = sharepoint_settings()
        return {"rows": skulists.save(settings, body["changes"])}

    def api_packing_list(self, body):
        """The packing list the page laid out, as a Word document sent as a download."""
        try:
            # The logo as a browser draws its SVG, trimmed to its ink: MuPDF draws those styled paths all black.
            data = packing_list.build_docx(body, (STATIC_DIR / "img" / "Nando-color.png").read_bytes())
            name = packing_list.file_name(body)
        except Exception as e:
            print("packing_list failed", file=sys.stderr); traceback.print_exc()
            return self.send_json({"error": str(e)}, 500)
        self._send(200, data, wordfile.MIME, {**_attachment(name), "Cache-Control": "no-store"})

    @_ok_json
    def api_update_install(self, body):
        start_update()

    def api_find_template(self, body):
        cfg      = load_config()
        product  = body.get("product")
        languages= body.get("languages", [])
        size     = body.get("packagingSize")
        lang_files = body.get("langFiles") or []
        prods    = cfg.get("products", [])
        prod_cfg = next((p for p in prods if p["name"]==product), None)
        if not prod_cfg:
            return self.send_json({"labels":[],"boxes":[],"dimensions":None})
        category = prod_cfg["category"]
        dims     = cfg["dimensions"].get(dim_key_for(prod_cfg),{}).get(size)
        files    = load_json(MAP_FILE, {"files":[]}).get("files",[])
        box_mult = cfg.get("boxMultipliers", {}).get(size, size)
        label_results = find_templates(files,{"product":product,"category":category,"dimensions":dims,"lang_count":len(languages),"deze":False,"packaging":size,"acidic":prod_cfg.get("acidic",False)},prods)
        box_results   = find_templates(files,{"product":product,"category":category,"dimensions":"180x180","lang_count":len(languages),"deze":True,"packaging":box_mult},prods)
        self.send_json({
            "labels": [{"file":f,"score":s,"reasons":r} for f,s,r in label_results],
            "boxes":  [{"file":f,"score":s,"reasons":r} for f,s,r in box_results],
            "dimensions": dims,
            "shelfLife": apply_data_sheet(product, prod_cfg, lang_files, [load_json(lf) if lf else None for lf in lang_files]),
        })

    def api_create(self, body):
        try:
            result = create_label(body["product"], body["languages"], body["packagingSize"], load_config(), body.get("sku"),
                                  label_template_path=body.get("labelTemplatePath"),
                                  box_template_path=body.get("boxTemplatePath"),
                                  lang_files=body.get("langFiles"),
                                  skip_label=body.get("skipLabel", False),
                                  skip_box=body.get("skipBox", False))
            self.send_json({"success":True,**result})
        except Exception as e:
            self.send_json({"success":False,"error":str(e)})

    @_ok_json
    def api_open(self, body):
        open_path(_abs_label_path(body.get("path","")))

    @_ok_json
    def api_reveal(self, body):
        reveal_path(_abs_label_path(body.get("path","")))

    @_ok_json
    def api_trash(self, body):
        rel = body.get("path", "")
        full = label_path(rel)
        if full is None or not full.is_file():
            raise ValueError("Only files in a label library can be deleted")
        entry = next((f for f in load_json(MAP_FILE, {}).get("files", []) if f.get("path") == rel), None)
        if ((entry or {}).get("pub") or {}).get("published"):
            raise ValueError("This file is published. Unpublish it before deleting it.")
        trash_path(full)
        def drop(map_data):
            map_data["files"] = [f for f in map_data.get("files", []) if f.get("path") != rel]
        update_map(drop)

    @_ok_json
    def api_publish(self, body):
        return change_publication(True, body.get("path", ""))

    @_ok_json
    def api_unpublish(self, body):
        return change_publication(False, body.get("path", ""))

    @_ok_json
    def api_libraries_sync(self, body):
        """Asks OneDrive on this PC to sync a label library, as its Sync button in SharePoint does."""
        settings = sharepoint_settings()
        lib = next((l for l in label_libraries() if l["title"] == body.get("title")), None)
        if lib is None:
            raise ValueError("There is no such label library")
        account = sharepoint.session(settings).status().get("account")
        if not account:
            raise sharepoint.NotSignedIn("Sign in to Microsoft to use the SharePoint lists")
        os.startfile(labellibrary.sync_link(settings, lib, account))


# ── Single instance / windowless support ──────────────────────────────────────
def _redirect_output_if_windowless():
    """Under pythonw.exe there is no console: sys.stdout/stderr are None and any
    print() would crash. Send them to a fresh log file instead (truncated each
    launch so it never grows without bound)."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        f = open(LOG_FILE, "w", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = f
    except Exception:
        sys.stdout = sys.stderr = io.StringIO()

def _port_in_use(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.3)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    except OSError:
        return False
    finally:
        s.close()

def _pids_listening_on(port):
    try:
        out = subprocess.run(["netstat", "-a", "-n", "-o", "-p", "TCP"],
                             capture_output=True, text=True, creationflags=_NO_WINDOW).stdout
    except Exception:
        return set()
    pids = set()
    for line in out.splitlines():
        p = line.split()
        if len(p) >= 5 and p[0].upper() == "TCP" and p[1].endswith(f":{port}") and p[3].upper() == "LISTENING":
            if p[4].isdigit() and p[4] != "0" and int(p[4]) != os.getpid():
                pids.add(p[4])
    return pids

def _take_over_port(port):
    """The newest launch always wins: ask any running instance to quit, then
    force-kill it if it won't let go of the port."""
    if not _port_in_use(port):
        return
    print(f"Another instance holds port {port} -- taking over.")
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/_shutdown", timeout=2).read()
    except Exception:
        pass
    for _ in range(25):
        if not _port_in_use(port):
            return
        time.sleep(0.12)
    for pid in _pids_listening_on(port):
        subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True, creationflags=_NO_WINDOW)
    for _ in range(25):
        if not _port_in_use(port):
            return
        time.sleep(0.12)

# ── Server startup ─────────────────────────────────────────────────────────────
class _QuietHTTPServer(ThreadingMixIn, HTTPServer):
    # A plain HTTPServer handles one request at a time; a page that fires off
    # a burst of concurrent requests (e.g. 20 trait-icon <img> loads at once)
    # leaves the later ones queued behind the earlier ones and some time out.
    # request_queue_size is also bumped from socketserver's default of 5 --
    # too small a listen() backlog drops/resets connection attempts that
    # arrive before the accept loop has caught up, which threading alone
    # doesn't fix since the backlog is a kernel-level limit, not a Python one.
    daemon_threads = True
    request_queue_size = 128
    def handle_error(self, request, client_address):
        et = sys.exc_info()[0]
        if et and issubclass(et, ConnectionError):
            return  # client hung up mid-response -- normal, not a bug worth a traceback
        super().handle_error(request, client_address)

def start():
    _redirect_output_if_windowless()
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    if CONFIG_DIR.parent.is_dir():      # never a stray copy of the shared folder on a PC that doesn't sync it
        CONFIG_DIR.mkdir(exist_ok=True)
    _take_over_port(PORT)
    server = _QuietHTTPServer(("127.0.0.1", PORT), Handler)
    url    = f"http://127.0.0.1:{PORT}"
    print("Etiketas - Label Manager")
    print(f"  Running at {url}")
    print(f"  Shared settings: {CONFIG_DIR}")
    print("  Press Ctrl+C to stop\n")
    if not os.environ.get("ETIKETAS_NO_BROWSER"):   # set by the updater: the page is already open
        t = threading.Timer(0.8, lambda: webbrowser.open(url)); t.daemon = True; t.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")

if __name__ == "__main__":
    start()
