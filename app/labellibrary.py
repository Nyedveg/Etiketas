"""The label files: print PDFs and working files on the products site, each in its SKU's document set, in one of
the libraries sharepoint.json names (the repo is public, so the site is not written here):

    "labelLibraries": [{"title": "MO products", "site": "https://…/sites/products", "path": "mo", "skuLetters": "MNU"}, …]

A SKU's first letter says which library has its set; the set is a folder named after the SKU.

The files are worked on in OneDrive's synced copy of each library on this PC, since InDesign needs a file to open
and what it saves goes back by itself. Whether a file is published is read from SharePoint: a published file is
a major version (1.0, 2.0), the one people who only read the library see; the minor versions in between (1.1) are
drafts only editors see. Only print files are published. Publishing a print sets its Status to Approved, and takes
the older print of the same kind (label or box) in the same set out of publication, with Status Draft.

SharePoint refuses changes to the columns of a published version, so Status is always set while the file is a
draft: before publishing, after unpublishing. Unpublishing 2.0 goes back to 1.0, which readers then see again;
unpublishing a first 1.0 leaves nothing published."""
import os
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urlencode, urlparse

import sharepoint
from labelnames import is_box, label_kind

def libraries(settings):
    """The label libraries from sharepoint.json, each with its server-relative path and web address."""
    out = []
    for lib in (settings or {}).get("labelLibraries") or []:
        if not all(lib.get(k) for k in ("title", "site", "path", "skuLetters")):
            raise sharepoint.SharePointError("sharepoint.json: each of labelLibraries needs title, site, path and skuLetters")
        site = lib["site"].rstrip("/")
        out.append({**lib, "site": site, "server": f"{urlparse(site).path}/{lib['path'].strip('/')}",
                    "url": f"{site}/{lib['path'].strip('/')}"})
    return out

def library_for_sku(libs, sku):
    """The library that holds this SKU's set, or None."""
    sku = (sku or "").strip().upper()
    return next((lib for lib in libs if sku and sku[0] in lib["skuLetters"].upper()), None)

def synced_folders(libs):
    """{title: folder on this PC} for each library OneDrive syncs here, read from its registrations. A library
    synced in part (one folder of it) doesn't count."""
    if os.name != "nt" or not libs:
        return {}
    import winreg
    want = {lib["url"].lower(): lib["title"] for lib in libs}
    found = {}
    try:
        engines = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\SyncEngines\Providers\OneDrive")
    except OSError:
        return {}
    with engines:
        n = 0
        while True:
            try:
                name = winreg.EnumKey(engines, n)
            except OSError:
                break
            n += 1
            try:
                with winreg.OpenKey(engines, name) as key:
                    values = {}
                    for v in ("UrlNamespace", "MountPoint", "IsFolderScope"):
                        try:
                            values[v] = winreg.QueryValueEx(key, v)[0]
                        except OSError:
                            pass
            except OSError:
                continue
            title = want.get(unquote(str(values.get("UrlNamespace") or "")).rstrip("/").lower())
            mount = values.get("MountPoint")
            if title and mount and not values.get("IsFolderScope") and Path(mount).is_dir():
                found[title] = Path(mount)
    return found

# ── SharePoint ──────────────────────────────────────────────────────────────────
def _sp(settings, lib):
    """The products site, read with the app's own sign-in (the same tenant)."""
    return sharepoint.Lists({"siteUrl": lib["site"]}, token=sharepoint.session(settings).token)

def _q(server_path):
    return quote(server_path.replace("'", "''"), safe="/")

def _file(server_path):
    return f"web/GetFileByServerRelativePath(decodedurl='{_q(server_path)}')"

# A file's version and publication, as list item columns: much quicker to read than the files themselves.
COLUMNS = "FileLeafRef,FileRef,FSObjType,Status,Documenttype,OData__UIVersionString,OData__Level,CheckoutUserId"

def _record(item):
    """What the app shows of a file's publication. published: the version readers see, or None; current: whether
    that is also the newest version."""
    version = item.get("OData__UIVersionString") or ""
    major = int(version.split(".")[0]) if version.split(".")[0].isdigit() else 0
    return {"version": version or None, "published": f"{major}.0" if major else None,
            "current": item.get("OData__Level") == 1, "checkedOut": bool(item.get("CheckoutUserId")),
            "status": item.get("Status"), "type": item.get("Documenttype")}

def publication(settings, libs):
    """{(title, "set/file name" in lower case): record} for every file in the libraries."""
    out = {}
    for lib in libs:
        sp = _sp(settings, lib)
        url = f"web/GetList('{_q(lib['server'])}')/items?$top=5000&$select={COLUMNS}"
        while url:
            page = sp._call("GET", url)
            for item in page["value"]:
                if item.get("FSObjType") == 0:
                    out[(lib["title"], item["FileRef"][len(lib["server"]) + 1:].lower())] = _record(item)
            url = page.get("odata.nextLink")
    return out

def _read(sp, server_path):
    return _record(sp._call("GET", f"{_file(server_path)}/ListItemAllFields?$select={COLUMNS}"))

def _set(sp, server_path, values):
    """Columns of the file's current version, without making a new one. Only works on a draft."""
    body = {"formValues": [{"FieldName": k, "FieldValue": v} for k, v in values.items()], "bNewDocumentUpdate": True}
    r = sp._call("POST", f"{_file(server_path)}/ListItemAllFields/ValidateUpdateListItem()", body)
    bad = [x.get("ErrorMessage") for x in (r or {}).get("value", []) if x.get("HasException")]
    if bad:
        raise sharepoint.SharePointError("; ".join(filter(None, bad)) or "SharePoint refused the change")

def _print_kind(name):
    """'label' or 'box' for a print file's name, None for any other file."""
    p = PurePosixPath(name)
    if label_kind(p.suffix, p.stem) != "print":
        return None
    return "box" if is_box(p.stem) else "label"

def _set_records(sp, folder):
    """{file name: record} for the files in one set, as they are now."""
    cols = ",".join("ListItemAllFields/" + c for c in COLUMNS.split(","))
    files = sp._call("GET", f"web/GetFolderByServerRelativePath(decodedurl='{_q(folder)}')/Files?$select=Name,{cols}&$expand=ListItemAllFields")["value"]
    return {f["Name"]: _record(f.get("ListItemAllFields") or {}) for f in files}

def _locate(libs, title, rel):
    lib = next((l for l in libs if l["title"] == title), None)
    parts = PurePosixPath(rel.replace("\\", "/")).parts
    if lib is None or len(parts) < 2 or ".." in parts:
        raise ValueError("Only files in a SKU's folder of a label library can be published")
    return lib, f"{lib['server']}/{'/'.join(parts)}", f"{lib['server']}/{'/'.join(parts[:-1])}", parts[-1]

def _comment(text):
    """A version comment, as the string argument of Publish/UnPublish in a REST address."""
    return quote(text.replace("'", "''"), safe="")

def _not_there(e):
    return isinstance(e, sharepoint.SharePointError) and not isinstance(e, sharepoint.Offline) and "not found" in str(e).lower()

def publish(settings, libs, title, rel):
    """Publishes one print file, and takes the older published print of its kind in the set out of publication.
    Returns ({file name: record} for the set, [notes on what couldn't be done])."""
    lib, path, folder, name = _locate(libs, title, rel)
    kind = _print_kind(name)
    if kind is None:
        raise ValueError("Only print files (the +2mm PDFs) are published")
    sp = _sp(settings, lib)
    try:
        rec = _read(sp, path)
    except sharepoint.SharePointError as e:
        if _not_there(e):
            raise sharepoint.SharePointError("This file isn't on SharePoint yet. Wait for OneDrive to upload it, then try again.")
        raise
    if rec["checkedOut"]:
        raise sharepoint.SharePointError("The file is checked out in SharePoint, so it can't be published until it is checked in.")
    notes = []
    if not rec["current"]:
        _set(sp, path, {"Status": "Approved", "Documenttype": "Label"})
        sp._call("POST", f"{_file(path)}/Publish('{_comment('Published in Etiketas')}')")
    for other, rec in _set_records(sp, folder).items():
        if other == name or _print_kind(other) != kind or not rec["published"]:
            continue
        if not rec["current"]:
            notes.append(f"{other} still shows version {rec['published']} to readers: it has a newer draft, and only a published newest version can be taken out of publication.")
            continue
        other_path = f"{folder}/{other}"
        sp._call("POST", f"{_file(other_path)}/UnPublish('{_comment('Replaced by ' + name + ' (Etiketas)')}')")
        _set(sp, other_path, {"Status": "Draft"})
        still = _read(sp, other_path)["published"]
        if still:
            notes.append(f"{other} now shows its earlier version {still} to readers.")
    return _set_records(sp, folder), notes

def unpublish(settings, libs, title, rel):
    """Takes one print file out of publication. Returns ({file name: record} for the set, [notes])."""
    lib, path, folder, name = _locate(libs, title, rel)
    if _print_kind(name) is None:
        raise ValueError("Only print files are published")
    sp = _sp(settings, lib)
    rec = _read(sp, path)
    if not rec["current"]:
        raise sharepoint.SharePointError("Only a published newest version can be taken out of publication, and this file has a newer draft." if rec["published"]
                                         else "This file isn't published.")
    sp._call("POST", f"{_file(path)}/UnPublish('{_comment('Unpublished in Etiketas')}')")
    _set(sp, path, {"Status": "Draft"})
    still = _read(sp, path)["published"]
    return _set_records(sp, folder), [f"Readers now see its earlier version {still}."] if still else []

def sync_link(settings, lib, email):
    """The odopen:// address that asks OneDrive on this PC to sync the library, as the library's Sync button does."""
    sp = _sp(settings, lib)
    site = sp._call("GET", "site?$select=Id")["Id"]
    web = sp._call("GET", "web?$select=Id,Title,Url")
    lst = sp._call("GET", f"web/GetList('{_q(lib['server'])}')?$select=Id,Title")
    return "odopen://sync/?" + urlencode({
        "siteId": "{" + site + "}", "webId": "{" + web["Id"] + "}", "webTitle": web["Title"],
        "listId": "{" + lst["Id"].upper() + "}", "listTitle": lst["Title"], "userEmail": email,
        "listTemplateTypeId": "101", "webUrl": web["Url"], "scope": "OPENLIST"}, quote_via=quote)
