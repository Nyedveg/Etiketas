"""Label filename conventions, the one place that says what a name means:

    ProductName[_NEW]_Packaging_LANG1[_LANG2..]_WxH_YYYY_MM[_box][+2mm_bleeds].ext

A box label says _box. Files made before December 2026 said _deze (Lithuanian "dėžė"), and the old
labels library still does, so that is read as a box too.

Older files differ in small ways (language before the pack size, no pack size
at all, "0,25kg", "2025 11"). Those are understood too, but only with a
Catalogue -- the known products and languages -- to confirm the guess.
"""
import re
from collections import namedtuple
from pathlib import Path

RE_PACK     = re.compile(r'^\s*(\d+(?:[.,]\d+)?)\s*(kg|g|l|ml)\s*(?:x\s*(\d+))?\s*$', re.I)
RE_LANG     = re.compile(r'^[A-Z]{2}$')
RE_DIMS     = re.compile(r'^\d+x\d+$', re.I)
RE_YEAR     = re.compile(r'^(19|20)\d{2}$')
RE_MON      = re.compile(r'^(0[1-9]|1[0-2])$')
RE_BLEED    = re.compile(r'\+2mm', re.I)
BOX_WORDS   = ("box", "deze")
RE_SPACED_DATE = re.compile(r'(?<=_)((?:19|20)\d{2}) (0[1-9]|1[0-2])(?=_|$)')   # "2025 11" for "2025_11"

# Labels use ISO 639-1 codes. These are how they used to be written, which can still turn up: an old
# archive being read in, a colleague's older copy of the app.
# EE and KR are ISO codes of other languages (Ewe, Kanuri), which is why those two use their three-letter
# ISO 639-2 codes here: an old Estonian label must never be taken for an Ewe one.
LANG_ALIASES = {"BL": "BG", "KR": "HR", "CZ": "CS", "EE": "ET", "GR": "EL", "UA": "UK"}

def norm_name(s: str) -> str:
    """Case/space/punctuation-insensitive key, for matching product names to
    logo/QR files and catalogue entries ("Opti Oil" == "OptiOil")."""
    return re.sub(r'[^a-z0-9]', '', (s or '').lower())

# Data kept by product name (colours, icons, safety data, data sheets) may have it written as it was before SKU
# Master's spelling ("Lignum Plus" for "LignumPlus"): looked up through these, it is still found.
def by_name(mapping: dict, name: str, default=None):
    """mapping[name], or else the entry under the same name written another way."""
    if name in mapping:
        return mapping[name]
    key = norm_name(name)
    return next((v for k, v in mapping.items() if norm_name(k) == key), default)

def has_name(names, name: str) -> bool:
    key = norm_name(name)
    return any(norm_name(n) == key for n in names or ())

def respelled(mapping: dict, names) -> dict:
    """mapping with each key written as in names, where it is one of them written another way; a key already
    written so keeps its own entry."""
    spelled = {norm_name(n): n for n in names}
    out = {}
    for k, v in mapping.items():
        to = spelled.get(norm_name(k), k)
        if to not in mapping or to == k:
            out.setdefault(to, v)
        else:
            out[k] = v
    return out

# A pack as the app writes it: "250ml", "1L", "0,25kgx40". The unit is as written; count is how many go in a box,
# None outside one. Every module reads pack sizes through parse_pack, so they all accept the same spellings.
Pack = namedtuple("Pack", "amount unit count")

def parse_pack(packaging: str):
    """"0,25kgx40" -> Pack(0.25, "kg", 40); None if it isn't a pack."""
    m = RE_PACK.match(packaging or '')
    if not m:
        return None
    return Pack(float(m.group(1).replace(',', '.')), m.group(2), int(m.group(3)) if m.group(3) else None)

def pack_base(pack: Pack):
    """The pack's amount in kg or litres, and which: 250 ml -> (0.25, "l"), 50 g -> (0.05, "kg")."""
    unit = pack.unit.lower()
    return (pack.amount / 1000 if unit in ('g', 'ml') else pack.amount), ('l' if unit in ('l', 'ml') else 'kg')

class Catalogue:
    """The products and languages the app knows about. With one, a filename's
    product is matched to the catalogue spelling ("pH water power" -> "pH Water
    Power") and the looser older name layouts are accepted; without one only the
    strict current convention is read.

    `pack_for_dims(product_cfg, "150x141")` may be given to tell which pack size
    a label size belongs to for that product (None if it can't say)."""
    def __init__(self, products=(), languages=(), pack_for_dims=None):
        self._by_key = {norm_name(p["name"]): p for p in products}
        self.categories = {p["category"] for p in products}      # CE, MO, PAM: also written into names as a tag
        # A category tag in a name is never a language, even where ISO gives those letters to one (CE is Chechen).
        self.languages = ({l["code"] for l in languages} | set(LANG_ALIASES)) - self.categories
        self.pack_for_dims = pack_for_dims

    def product(self, name: str):
        return self._by_key.get(norm_name(name))

def take_date(parts: list, idx: int):
    """Read an optional YYYY[_MM] at parts[idx]. Returns ("YYYY-MM" | "YYYY" | None, next idx)."""
    if idx < len(parts) and RE_YEAR.match(parts[idx]):
        year = parts[idx]
        if idx + 1 < len(parts) and RE_MON.match(parts[idx + 1]):
            return f"{year}-{parts[idx + 1]}", idx + 2
        return year, idx + 1
    return None, idx

def _trailing_langs(tokens: list, cat: Catalogue):
    """Split off the run of known language codes at the end of `tokens`: (rest, langs)."""
    k = len(tokens)
    while k > 1 and tokens[k - 1] in cat.languages:
        k -= 1
    return tokens[:k], [LANG_ALIASES.get(l, l) for l in tokens[k:]]

def _without_category_tag(prod: list, cat: Catalogue):
    """Product words without a trailing category tag ("S power CE"), but only when the tag
    is the category the catalogue gives the product before it -- a CE tag on a PAM product
    is a contradiction that is left for a person to settle."""
    if cat and len(prod) > 1 and prod[-1] in cat.categories:
        base = cat.product(' '.join(prod[:-1]))
        if base and base["category"] == prod[-1]:
            return prod[:-1]
    return prod

def _parse_without_pack(parts: list, cat: Catalogue):
    """Product_LANG..._WxH[_YYYY[_MM]] with no pack size in the name. The pack size is
    taken from the label size, which for a known product points to exactly one."""
    if not cat.pack_for_dims:
        return None
    for j, token in enumerate(parts):
        if RE_DIMS.match(token):
            break
    else:
        return None
    prod, langs = _trailing_langs(parts[:j], cat)
    prod_cfg = cat.product(' '.join(_without_category_tag(prod, cat)))
    if not prod_cfg or not langs:
        return None
    packaging = cat.pack_for_dims(prod_cfg, token.lower())
    date, end = take_date(parts, j + 1)
    leftover = [p for p in parts[end:] if p.lower() != 'bleeds']   # "+2mm_bleeds" leaves a "bleeds"
    if not packaging or leftover:               # anything unexplained left over: don't guess
        return None
    return {"product": prod_cfg["name"], "packaging": packaging, "languages": langs,
            "dimensions": token, "date": date, "deze": False}

def parse_stem(stem: str, cat: Catalogue = None):
    """Split a label filename stem into its parts, or None if it doesn't follow the convention."""
    clean = RE_BLEED.sub('', stem)
    clean = RE_SPACED_DATE.sub(r'\1_\2', clean)
    clean = re.sub(r'_NEW_', '_', clean, flags=re.I)
    clean = re.sub(r'_NEW$', '',  clean, flags=re.I)
    clean = re.sub(r'^NEW_', '',  clean, flags=re.I)
    parts = [p for p in clean.strip('_+ ').split('_') if p]     # "Emundo__NEW" leaves an empty part
    if len(parts) < 3:
        return None
    idx = 0
    prod = []
    while idx < len(parts) and not RE_PACK.match(parts[idx]):
        prod.append(parts[idx]); idx += 1
    if idx >= len(parts):
        return _parse_without_pack(parts, cat) if cat else None
    if len(parts) < 4:
        return None
    packaging = parts[idx]; idx += 1
    langs = []
    while idx < len(parts) and (RE_LANG.match(parts[idx]) or (cat and parts[idx] in cat.languages)):   # a few codes have 3 letters
        langs.append(LANG_ALIASES.get(parts[idx], parts[idx])); idx += 1
    if not langs and cat:                        # older order: Product_LANG_Pack_...
        prod, langs = _trailing_langs(prod, cat)
        if not cat.product(' '.join(_without_category_tag(prod, cat))):   # a guess this loose is only trusted for a known product
            return None
    prod = _without_category_tag(prod, cat)
    if not prod or not langs:
        return None
    dims = None
    if idx < len(parts) and RE_DIMS.match(parts[idx]):
        dims = parts[idx]; idx += 1
    date, idx = take_date(parts, idx)
    deze = idx < len(parts) and parts[idx].lower() in BOX_WORDS
    product = ' '.join(prod)
    prod_cfg = cat.product(product) if cat else None
    return {"product": prod_cfg["name"] if prod_cfg else product, "packaging": packaging,
            "languages": langs, "dimensions": dims, "date": date, "deze": deze}

def is_box(stem: str) -> bool:
    """Whether a file name is a box label's: one of BOX_WORDS on its own between underscores, + or spaces."""
    return any(word in BOX_WORDS for word in re.split(r'[_+\s]+', stem.lower()))

def label_kind(extension: str, stem: str):
    """What a file is to the app: 'print' (a +2mm-bleed PDF), 'indd', 'idml', or None (ignored)."""
    ext = extension.lower()
    if ext == '.pdf':
        return 'print' if '2mm' in stem.lower() else None
    return {'.indd': 'indd', '.idml': 'idml'}.get(ext)

def label_entry(rel_path: str, filename: str, cat: Catalogue = None) -> dict:
    """The label-map record for one file (what /api/map serves and the UI lists)."""
    p = Path(filename)
    low = p.stem.lower()
    info = parse_stem(p.stem, cat) or {}
    return {
        "filename":   filename,
        "path":       rel_path,
        "extension":  p.suffix.lower(),
        "product":    info.get("product"),
        "packaging":  info.get("packaging"),
        "languages":  info.get("languages"),
        "dimensions": info.get("dimensions"),
        "date":       info.get("date"),
        "deze":       is_box(p.stem),
        "print_file": '2mm' in low,
        "sorted":     bool(info),
        "wip":        'WIP' in p.stem,
    }
