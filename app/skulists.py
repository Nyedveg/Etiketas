"""The SKU lists on SharePoint: what each part of a SKU can be, and the SKUs issued so far.

Which lists, on which site, is in sharepoint.json in the shared Configurations folder, by each list's id, so
renaming a list in SharePoint doesn't lose it.

Codes are the lists' titles, except on the SKU list, where the title is the name and the code has its own
column. A saved code is never changed from here, the same as in the Power App: what a code means can
change, but the code itself stays, since SKUs are made from it.

Products and their versions are on the SKU list too, as entries of their own: M01 is a product, M0100 its first
version. They aren't SKUs, so they aren't active. A SKU is active or not as the person making it chooses, and that
can be changed later (save).

The app's label products are the names of the active SKUs (label_products)."""
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from labelnames import norm_name
from sharepoint import Lists, SharePointError, Table, read_cached
from sharepoint import last_read as sharepoint_last_read

# Each list's columns by their SharePoint names: (column, key, kind), kinds as in sharepoint.KINDS.
TABLES = {
    "packs":     [("Title", "code", "trim"), ("Amount", "amount", "number")],
    "languages": [("Title", "code", "trim"), ("Language name", "name", "trim"), ("Label languages", "labels", "codes"), ("Note", "note", "trim")],
    "brands":    [("Title", "code", "trim"), ("Brand name", "name", "trim"), ("Kind", "kind", "trim"), ("Stands for", "product", "trim"), ("Note", "note", "trim")],
    "endings":   [("Title", "code", "trim"), ("Ending name", "name", "trim"), ("Note", "note", "trim")],
    "skus":      [("Title", "name", "trim"), ("SKU Code", "code", "trim"), ("Packaging", "packaging", "trim"), ("Note", "note", "trim"),
                  ("Active", "active", "bool")],
}
# The label product category a SKU code's first letter is for. The other letters (N, U) aren't label products.
CATEGORIES = {"M": "MO", "P": "PAM", "T": "CE"}
CODE_SHAPE = re.compile(r"^[A-Z0-9-]{1,20}$")
ROOT_SHAPE = re.compile(r"^[A-Z]\d{2}(\d{2})?$")       # a product (M22) or a version (M0103)

def settings_problem(settings):
    """What is missing from sharepoint.json, or None."""
    for key in ("tenantId", "clientId", "siteUrl", "skuLists"):
        if not settings.get(key):
            return f"sharepoint.json has no {key}"
    if any(not (settings["skuLists"].get(t) or {}).get("id") for t in TABLES):
        return "sharepoint.json: skuLists needs an id for each of " + ", ".join(TABLES)
    return None

def names(settings):
    return {t: v.get("name") or t for t, v in settings["skuLists"].items()}

def _ids(settings):
    return {t: settings["skuLists"][t]["id"] for t in TABLES}

def _table(sp, settings, table):
    found = settings["skuLists"][table]
    return Table(sp, found["id"], found.get("name") or table, TABLES[table])

def _page(r):
    """A read row as the page has it: the item's id and version tag, then its fields."""
    r = dict(r)
    return {"id": r.pop("_id"), "etag": r.pop("_etag"), **r}

def _row(t, item):
    return _page(t.row(item))

def _code(t, row):
    code = (row.get("code") or "").strip().upper()
    if not CODE_SHAPE.match(code):
        raise SharePointError(f"{t.name}: \"{code}\" isn't a code")
    return code

def _codes_now(t):
    """The codes on the list as it is now, not as a page loaded it."""
    return {r["code"] for r in t.items()}

def _packaging(t):
    pack = t.field("packaging")
    return {"choices": pack.get("choices") or [], "free": pack.get("type") != "Choice" or pack.get("fillIn")}

def last_read(settings, cache_file):
    """The lists as read() last read them on this PC, or None."""
    return sharepoint_last_read(cache_file, _ids(settings))

def label_products(rows):
    """The label products SKU Master's active SKUs are named for: [{name, categories, units}], one for each name
    however it is written (norm_name), spelled as most of its SKUs have it, with the categories its codes' letters
    give and the units its packaging gives, most first. A name with "/" in it is two products, so it is none."""
    found = {}
    for r in rows:
        category = CATEGORIES.get(r["code"][:1])
        if not (r.get("active") and "-" in r["code"] and category and r["name"] and "/" not in r["name"]):
            continue
        p = found.setdefault(norm_name(r["name"]), {"names": Counter(), "categories": Counter(), "units": Counter()})
        p["names"][r["name"]] += 1
        p["categories"][category] += 1
        unit = (r.get("packaging") or "").split()[-1:]
        if unit and unit[0] in ("L", "kg"):
            p["units"][unit[0]] += 1
    return sorted(({"name": p["names"].most_common(1)[0][0], **{k: [x for x, _ in p[k].most_common()] for k in ("categories", "units")}}
                   for p in found.values()), key=lambda p: p["name"].lower())

def read(settings, cache_file):
    """Every list, as rows (see sharepoint.read_cached for when SharePoint can't be reached)."""
    def fetch():
        sp = Lists(settings)
        def one(table):
            t = _table(sp, settings, table)
            return table, ([_page(r) for r in t.items()], t)
        with ThreadPoolExecutor(len(TABLES)) as pool:
            found = dict(pool.map(one, TABLES))
        return {"names": names(settings), "tables": {t: rows for t, (rows, _) in found.items()}, "packaging": _packaging(found["skus"][1])}
    return read_cached(fetch, cache_file, _ids(settings))

def add_sku(settings, code, name, packaging, active=True):
    """One new SKU on the list, active or not, unless the list already has it as it is now."""
    t = _table(Lists(settings), settings, "skus")
    code = _code(t, {"code": code})
    if code in _codes_now(t):
        raise SharePointError(f"{code} is already on the SKU list")
    pack = _packaging(t)
    if packaging and not pack["free"] and packaging not in pack["choices"]:
        raise SharePointError(f"{packaging} isn't one of the Packaging choices yet. Add it to the column's choices in SharePoint first.")
    return _row(t, t.sp.add(t.id, t.values({"code": code, "name": name, "packaging": packaging or None, "active": bool(active)})))

def add_root(settings, code, name, note=""):
    """A new product (M22, made with its first version, M2200) or version of a product (M0103) on the SKU list. The page
    numbers it; here it is only checked against the list as it is now, so two people can't both make the same one."""
    code = (code or "").strip().upper()
    if not ROOT_SHAPE.match(code):
        raise SharePointError(f"\"{code}\" isn't a product or version code")
    if not name:
        raise SharePointError("The new product or version needs a name")
    t = _table(Lists(settings), settings, "skus")
    codes = _codes_now(t)
    new = [code, code + "00"] if len(code) == 3 else [code]
    taken = [c for c in codes if c.startswith(code)] if len(code) == 3 else [c for c in new if c in codes]
    if taken:
        raise SharePointError(f"{code} is already on the SKU list")
    if len(code) == 5 and not any(c.startswith(code[:3]) for c in codes):
        raise SharePointError(f"{code[:3]} isn't on the SKU list")
    return [_row(t, t.sp.add(t.id, t.values({"code": c, "name": name, "note": note if c == code else "", "active": False})))
            for c in new]

def save(settings, changes):
    """Changes from Editor → SKU, in order: {table, op: add|update|remove, id, etag, row}. Each is sent on its
    own, and the first SharePoint refuses stops the rest, saying how many went in. Returns the rows as saved."""
    sp, tables, out = Lists(settings), {}, []
    for n, change in enumerate(changes):
        table, op = change.get("table"), change.get("op")
        if table not in TABLES or op not in ("add", "update", "remove"):
            raise SharePointError("Not a change to a SKU list")
        try:
            if table not in tables:
                tables[table] = _table(sp, settings, table)
            t = tables[table]
            row = change.get("row") or {}
            if op == "add":
                code = _code(t, row)
                if code in _codes_now(t):
                    raise SharePointError(f"{code} is already on {t.name}")
                out.append(_row(t, sp.add(t.id, t.values({**row, "code": code}))))
            elif op == "update":
                sp.update(t.id, change["id"], change["etag"], t.values(row, skip=("code",)))
                out.append(_row(t, sp.item(t.id, change["id"], [c for c, _, _ in t.columns])))
            else:
                sp.recycle(t.id, change["id"], change["etag"])
                out.append(None)
        except SharePointError as e:
            what = " ".join(filter(None, [tables[table].name if table in tables else table, (change.get("row") or {}).get("code")]))
            done = f"{n} of {len(changes)} changes were saved. " if n else "Nothing was saved. "
            raise SharePointError(f"{done}{what}: {e}")
    return out
