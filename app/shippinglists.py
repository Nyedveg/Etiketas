"""The shipping data in SharePoint lists: the shipping products and their packs, the pallets, containers and
boxes they go in, the reference tables, the truck limits, the data sheets and the safety data. Which lists is
in sharepoint.json ("shippingLists"), by each list's id.

The page gets the data in the shape it has always had (products with their packs inside them, pallets,
containers and boxes, tables, tds, safety), plus "_sp": the version tag of every item it was given, by list and
key. Saving hands that back, and only what changed is written. An item someone else changed or removed since
is refused rather than overwritten, before anything is written; one someone else added is left alone.

Items keep their order by when they were made: a new product, pack or data sheet goes at the end, as in the app."""
import re
from concurrent.futures import ThreadPoolExecutor

from sharepoint import KINDS, Lists, SharePointError, Table, read_cached

# Each list: the field that is its key, then its columns by their SharePoint names: (column, field, kind).
LISTS = {
    "products": ("id", [
        ("Title", "name", "text"), ("Key", "id", "text"), ("Label products", "links", "lines"), ("Data sheets", "tds", "lines"),
        ("Unit", "unit", "text"), ("Group", "group", "text"), ("Subgroup", "subgroup", "text"), ("Density", "density", "number"),
        ("Strap weight (kg)", "strapWeight", "number"), ("Shelf life (months)", "shelfLifeMonths", "number"), ("Origin", "origin", "text"),
        ("Customs code", "customsCode", "text"), ("Storage min (°C)", "storageMin", "number"), ("Storage max (°C)", "storageMax", "number"),
        ("ADR class", "adrClass", "text"), ("Packing group", "packingGroup", "text"), ("Air transport", "airTransport", "bool"),
        ("SKU code", "skuCode", "text"), ("SKU code by name", "skuCodeFor", "pairs"), ("Note", "note", "text")]),
    "packs": ("id", [
        ("Title", "id", "text"), ("Product", "product", "text"), ("Pack size", "packSize", "number"), ("Pallet holds", "palletSize", "number"),
        ("Pallet", "palletId", "maybe"), ("Container", "containerId", "maybe"), ("Box", "boxId", "maybe"), ("Units per box", "unitsPerBox", "number")]),
    "packaging": ("id", [
        ("Title", "name", "text"), ("Key", "id", "text"), ("Type", "type", "text"), ("Weight (kg)", "weight", "number"),
        ("For pack size", "forSize", "number"), ("Width (cm)", "width", "number"), ("Length (cm)", "length", "number"), ("Height (cm)", "height", "number")]),
    "tables": ("id", [
        ("Title", "title", "text"), ("Key", "id", "text"), ("Note", "note", "maybe"), ("Columns", "columns", "json"), ("Rows", "rows", "json")]),
    "settings": ("name", [("Title", "name", "text"), ("Value", "value", "text")]),
    "sheets": ("id", [
        ("Title", "name", "text"), ("Key", "id", "text"), ("Label products", "labels", "lines"), ("TDS code", "code", "text"),
        ("TDS version", "version", "text"), ("Revised", "revised", "text"), ("TDS file", "file", "text"), ("TDS folder", "folder", "text"),
        ("Older version", "older", "bool"), ("Product type", "type", "text"), ("Application", "application", "text"), ("Form", "form", "text"),
        ("Colour", "colour", "text"), ("Odour", "odour", "text"), ("pH", "ph", "text"), ("Density", "density", "text"),
        ("Concentration", "concentration", "text"), ("Shelf life (months)", "shelfLifeMonths", "number"), ("Storage min (°C)", "storageMin", "number"),
        ("Storage max (°C)", "storageMax", "number"), ("Packaging", "packaging", "text"), ("Hazard", "hazard", "text"), ("Organic", "organic", "bool")]),
    "safety": ("name", [
        ("Title", "name", "text"), ("UFI", "ufi", "text"), ("UN code", "unCode", "text"), ("Pictograms", "pictograms", "words"),
        ("Signal word", "signalWord", "text"), ("H codes", "hazardCodes", "words"), ("SDS file", "file", "maybe"),
        ("SDS version", "version", "maybe"), ("SDS revised", "revised", "maybe")]),
}
SHIPPING = ("products", "packs", "packaging", "tables", "settings", "sheets")    # Editor → Shipping; safety saves on its own
SETTINGS = ("schemaVersion", "truckMaxKg", "truckMaxPallets", "truckPalletsRedAbove", "tdsReadOn")
TRUCK = ("truckMaxKg", "truckMaxPallets", "truckPalletsRedAbove")
SOURCE = ("file", "version", "revised")             # where a product's safety data was read from: its SDS

def settings_problem(settings):
    lists = settings.get("shippingLists") or {}
    missing = [name for name in LISTS if not (lists.get(name) or {}).get("id")]
    return f"sharepoint.json: shippingLists needs an id for each of {', '.join(missing)}" if missing else None

def _ids(settings):
    return {name: settings["shippingLists"][name]["id"] for name in LISTS}

def _tables(sp, settings, names):
    def one(name):
        found = settings["shippingLists"][name]
        return name, Table(sp, found["id"], found.get("name") or name, LISTS[name][1])
    with ThreadPoolExecutor(len(names)) as pool:
        return dict(pool.map(one, names))

def _rows(tables):
    with ThreadPoolExecutor(len(tables)) as pool:
        return dict(zip(tables, pool.map(lambda t: t.items(), tables.values())))

# ── The page's shape ───────────────────────────────────────────────────────────────
def _setting(text):
    """A setting's value: a whole number if it is one, otherwise the text (a date)."""
    return int(text) if re.fullmatch(r"-?\d+", text or "") else text

def _fields(row, *drop):
    return {k: v for k, v in row.items() if not k.startswith("_") and k not in drop}

def _safety(rows):
    return {r["name"]: {**_fields(r, "name", *SOURCE), **({"source": {k: r[k] for k in SOURCE if r[k]}} if r["file"] else {})} for r in rows}

def _shape(rows):
    """The lists' rows as the page has them."""
    packs = {}
    for k in rows["packs"]:
        packs.setdefault(k["product"], []).append(_fields(k, "product"))
    products = [{**_fields(p, "skuCodeFor"), "packs": packs.get(p["id"], []), **({"skuCodeFor": p["skuCodeFor"]} if p["skuCodeFor"] else {})}
                for p in rows["products"]]
    by_type = lambda *types: [r for r in rows["packaging"] if r["type"] in types]
    settings = {r["name"]: _setting(r["value"]) for r in rows["settings"]}
    return {
        "schemaVersion": settings.get("schemaVersion", 2),
        "products": products,
        "pallets": [{k: r[k] for k in ("id", "name", "weight", "height", "width", "length")} for r in by_type("Pallet")],
        "containers": [{**{k: r[k] for k in ("id", "name")}, "kind": r["type"].lower(), **{k: r[k] for k in ("weight", "forSize")}} for r in by_type("Container", "Bag")],
        "boxes": [{k: r[k] for k in ("id", "name", "weight")} for r in by_type("Box")],
        "tables": [{"id": r["id"], "title": r["title"], **({"note": r["note"]} if r["note"] is not None else {}), "columns": r["columns"], "rows": r["rows"]}
                   for r in rows["tables"]],
        **{k: settings[k] for k in TRUCK if k in settings},
        "tds": [_fields(r) for r in rows["sheets"]],
        "tdsReadOn": settings.get("tdsReadOn"),
        "safety": _safety(rows["safety"]),
        "_sp": {name: {r[LISTS[name][0]]: r["_etag"] for r in found} for name, found in rows.items()},
    }

def _desired(data):
    """The page's data as the rows each shipping list should hold."""
    products, packs = [], []
    for p in data.get("products") or []:
        products.append({**_fields(p, "packs"), "skuCodeFor": p.get("skuCodeFor") or {}})
        packs += [{**k, "product": p["id"]} for k in p.get("packs") or []]
    packaging = ([{**x, "type": "Pallet"} for x in data.get("pallets") or []]
                 + [{**x, "type": "Bag" if x.get("kind") == "bag" else "Container"} for x in data.get("containers") or []]
                 + [{**x, "type": "Box"} for x in data.get("boxes") or []])
    settings = [{"name": k, "value": str(data[k])} for k in SETTINGS if data.get(k) is not None]
    return {"products": products, "packs": packs, "packaging": packaging, "tables": data.get("tables") or [],
            "settings": settings, "sheets": data.get("tds") or []}

def _safety_desired(products):
    return [{"name": name, **r, **{k: (r.get("source") or {}).get(k) for k in SOURCE}} for name, r in (products or {}).items()]

# ── Reading and saving ─────────────────────────────────────────────────────────────
def read(settings, cache_file):
    """Every list, in the page's shape (see sharepoint.read_cached for when SharePoint can't be reached)."""
    return read_cached(lambda: _shape(_rows(_tables(Lists(settings), settings, list(LISTS)))), cache_file, _ids(settings))

def _norm(table, row):
    """A row as its list would give it back, so a change is told from the same thing written another way."""
    return {key: KINDS[kind][0](KINDS[kind][1](row.get(key))) for _, key, kind in table.columns}

def _plan(name, table, desired, current, base):
    key = LISTS[name][0]
    now = {r[key]: r for r in current}
    want = {}
    for r in desired:
        if r.get(key) in want:
            raise SharePointError(f"{table.name}: {r.get(key)} is there twice")
        want[r.get(key)] = r
    adds, updates, removes, clashes = [], [], [], []
    for k, r in want.items():
        cur = now.get(k)
        if cur is None:
            (clashes.append(f"{table.name}: someone else removed {k}") if k in base else adds.append(r))
        elif _norm(table, r) == _norm(table, cur):
            continue
        elif k in base and base[k] == cur["_etag"]:
            updates.append((cur, r))
        else:
            clashes.append(f"{table.name}: someone else changed {k}" if k in base else f"{table.name}: someone else added {k}")
    for k, cur in now.items():
        if k not in want and k in base:
            (removes.append(cur) if base[k] == cur["_etag"] else clashes.append(f"{table.name}: someone else changed {k}"))
    return adds, updates, removes, clashes

def _sync(settings, names, desired, base):
    """Writes what changed on these lists. Nothing is written if anything someone else changed would be overwritten."""
    sp = Lists(settings)
    tables = _tables(sp, settings, names)
    current = _rows(tables)
    plans = {n: _plan(n, tables[n], desired[n], current[n], base.get(n) or {}) for n in names}
    clashes = [c for n in names for c in plans[n][3]]
    if clashes:
        raise SharePointError("Nothing was saved, because the lists changed after this page read them: "
                              + "; ".join(clashes[:4]) + (f" and {len(clashes) - 4} more" if len(clashes) > 4 else "")
                              + ". Their changes are shown now; make yours again.")
    total = sum(len(a) + len(u) + len(r) for a, u, r, _ in plans.values())
    done = 0
    try:
        for n in names:
            t, (adds, updates, removes, _) = tables[n], plans[n]
            full = lambda r: {key: r.get(key) for _, key, _ in t.columns}
            for r in adds:
                sp.add(t.id, t.values(full(r))); done += 1
            for cur, r in updates:
                sp.update(t.id, cur["_id"], cur["_etag"], t.values(full(r))); done += 1
            for cur in removes:
                sp.recycle(t.id, cur["_id"], cur["_etag"]); done += 1
    except SharePointError as e:
        raise SharePointError(f"{done} of {total} changes were saved, then: {e} The lists are shown as they are now.")
    return done

def save(settings, data):
    """Editor → Shipping's data, written to the shipping lists."""
    return _sync(settings, SHIPPING, _desired(data), data.get("_sp") or {})

def save_safety(settings, products, base):
    """Editor → Safety's data, by label product, written to the safety list."""
    return _sync(settings, ("safety",), {"safety": _safety_desired(products)}, {"safety": base or {}})
