"""Signing in to Microsoft, and reading and writing SharePoint lists.

Which site, which app registration and which lists come from sharepoint.json in the shared
Configurations folder, not from here: the repo is public. Each person signs in with their own account, so the lists
answer to that person's own SharePoint rights. The sign-in is kept on this PC, encrypted for this
Windows user, and isn't asked for again until Microsoft lets it run out.

Writes are careful by design: an edit or a removal sends the version of the item it was made from, and
SharePoint refuses it if someone has changed the item since. A removal goes to the site's recycle bin,
from where it can be restored."""
import ctypes, json, os, threading, time, urllib.error, urllib.request
from pathlib import Path
from urllib.parse import quote, urlparse

TOKEN_FILE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Etiketas" / "microsoft_sign_in.bin"

class SharePointError(Exception):
    """Something SharePoint or the sign-in said no to, in words that can be shown."""

class NotSignedIn(SharePointError):
    pass

class Offline(SharePointError):
    pass

# ── The sign-in, kept encrypted for this Windows user ──────────────────────────────
def _dpapi(data: bytes, protect: bool) -> bytes:
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buf = ctypes.create_string_buffer(data, len(data))
    out = Blob()
    if not fn(ctypes.byref(Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))), None, None, None, None, 0x1, ctypes.byref(out)):
        raise OSError("Windows could not encrypt or decrypt the sign-in")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)

class _Session:
    """One PC's sign-in for one site and app registration."""
    def __init__(self, settings):
        import msal
        self.settings = settings
        self.host = urlparse(settings["siteUrl"]).netloc
        self.scopes = [f"https://{self.host}/.default"]
        self.cache = msal.SerializableTokenCache()
        if os.name == "nt" and TOKEN_FILE.exists():
            try:
                self.cache.deserialize(_dpapi(TOKEN_FILE.read_bytes(), False).decode("utf-8"))
            except Exception:
                pass                    # another Windows user's or a broken file: sign in again
        self.app = msal.PublicClientApplication(settings["clientId"], token_cache=self.cache,
            authority=f"https://login.microsoftonline.com/{settings['tenantId']}")
        self.lock = threading.Lock()
        self.signing_in = False
        self.error = ""

    def _keep(self):
        if os.name == "nt" and self.cache.has_state_changed:
            TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
            TOKEN_FILE.write_bytes(_dpapi(self.cache.serialize().encode("utf-8"), True))
            self.cache.has_state_changed = False

    def account(self):
        accounts = self.app.get_accounts()
        return accounts[0] if accounts else None

    def token(self):
        with self.lock:
            account = self.account()
            result = self.app.acquire_token_silent(self.scopes, account=account) if account else None
            self._keep()
        if not result or "access_token" not in result:
            raise NotSignedIn("Sign in to Microsoft to use the SharePoint lists")
        return result["access_token"]

    def sign_in(self):
        """Opens Microsoft's sign-in in the browser. It runs on its own, and status() tells when it is done."""
        if self.signing_in:
            return
        self.signing_in, self.error = True, ""
        def run():
            try:
                result = self.app.acquire_token_interactive(self.scopes, prompt="select_account", timeout=600,
                    success_template="<html><body style='font-family:sans-serif;padding:40px'><h2>Etiketas is signed in.</h2><p>You can close this tab.</p></body></html>",
                    error_template="<html><body style='font-family:sans-serif;padding:40px'><h2>Etiketas could not sign in.</h2><p>$error: $error_description</p></body></html>")
                if "access_token" not in result:
                    self.error = result.get("error_description") or result.get("error") or "The sign-in did not finish"
                with self.lock:
                    self._keep()
            except Exception as e:
                self.error = str(e)
            finally:
                self.signing_in = False
        threading.Thread(target=run, daemon=True).start()

    def sign_out(self):
        with self.lock:
            for account in self.app.get_accounts():
                self.app.remove_account(account)
            self._keep()
        TOKEN_FILE.unlink(missing_ok=True)

    def status(self):
        account = self.account()
        return {"signedIn": bool(account), "account": account.get("username", "") if account else "",
                "signingIn": self.signing_in, "error": self.error}

_sessions = {}
_sessions_lock = threading.Lock()

def session(settings):
    """The sign-in for these settings, made once per site and app registration."""
    key = (settings["tenantId"], settings["clientId"], settings["siteUrl"])
    with _sessions_lock:
        if key not in _sessions:
            _sessions[key] = _Session(settings)
        return _sessions[key]

# ── Lists ────────────────────────────────────────────────────────────────────────
def _message(err: urllib.error.HTTPError):
    try:
        body = json.loads(err.read().decode("utf-8"))
        return (body.get("odata.error") or body.get("error") or {}).get("message", {}).get("value") or str(err)
    except Exception:
        return str(err)

class Lists:
    """The lists of one site, read and written as the signed-in person."""
    def __init__(self, settings, token=None):
        self.site = settings["siteUrl"].rstrip("/")
        self._token = token or session(settings).token

    def _call(self, method, path, body=None, headers=None):
        url = path if path.startswith("http") else f"{self.site}/_api/{path.replace(' ', '%20')}"
        head = {"Authorization": f"Bearer {self._token()}", "Accept": "application/json;odata=minimalmetadata"}
        if body is not None:
            head["Content-Type"] = "application/json;odata=nometadata"
        head.update(headers or {})
        data = json.dumps(body).encode("utf-8") if body is not None else (b"" if method == "POST" else None)
        for attempt in range(3):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=head), timeout=30) as r:
                    raw = r.read()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                if e.code in (429, 503) and attempt < 2:      # SharePoint asks to slow down
                    time.sleep(min(int(e.headers.get("Retry-After") or 2), 10))
                    continue
                if e.code == 412:
                    raise SharePointError("Someone has changed it since it was loaded. Reload, then make the change again.")
                if e.code in (401, 403):
                    raise SharePointError(f"SharePoint refused this for your account: {_message(e)}")
                raise SharePointError(_message(e))
            except urllib.error.URLError as e:
                raise Offline(f"SharePoint can't be reached: {e.reason}")
            except TimeoutError:
                raise Offline("SharePoint did not answer in time")

    @staticmethod
    def _list(list_id):
        return f"web/lists(guid'{quote(list_id)}')"

    def title(self, list_id):
        return self._call("GET", f"{self._list(list_id)}?$select=Title")["Title"]

    def fields(self, list_id):
        """The list's own columns, by the name people see: {name: {"internal", "type", "choices", "fillIn"}}."""
        found = self._call("GET", f"{self._list(list_id)}/fields?$filter=Hidden eq false and ReadOnlyField eq false")["value"]
        return {f["Title"]: {"internal": f["InternalName"], "type": f.get("TypeAsString"),
                             "choices": f.get("Choices") or [], "fillIn": bool(f.get("FillInChoice"))} for f in found}

    def items(self, list_id, internal_names):
        """Every item, with its Id, version tag and these columns."""
        select = ",".join(["Id", *internal_names])
        url, out = f"{self._list(list_id)}/items?$select={select}&$top=5000", []
        while url:
            page = self._call("GET", url)
            out.extend(page["value"])
            url = page.get("odata.nextLink")
        return out

    def item(self, list_id, item_id, internal_names):
        return self._call("GET", f"{self._list(list_id)}/items({int(item_id)})?$select={','.join(['Id', *internal_names])}")

    def add(self, list_id, values):
        return self._call("POST", f"{self._list(list_id)}/items", values)

    def update(self, list_id, item_id, etag, values):
        """Changes these columns, unless the item has changed since `etag` was read."""
        self._call("POST", f"{self._list(list_id)}/items({int(item_id)})", values, {"X-HTTP-Method": "MERGE", "IF-MATCH": etag})

    def recycle(self, list_id, item_id, etag):
        """Moves the item to the site's recycle bin, unless it has changed since `etag` was read."""
        now = self.item(list_id, item_id, [])
        if now.get("odata.etag") != etag:
            raise SharePointError("Someone has changed it since it was loaded. Reload, then make the change again.")
        self._call("POST", f"{self._list(list_id)}/items({int(item_id)})/recycle()")

def last_read(cache_file, ids):
    """What read_cached last kept in cache_file from these same lists (ids), or None."""
    try:
        kept = json.loads(cache_file.read_text(encoding="utf-8"))
    except Exception:
        return None
    return kept["data"] if isinstance(kept, dict) and kept.get("ids") == ids and isinstance(kept.get("data"), dict) else None

def read_cached(read, cache_file, ids):
    """read()'s answer, kept in cache_file. If SharePoint can't be reached or nobody is signed in, the last copy read
    on this PC from these same lists (ids), marked with why, so a page can show it but not change it."""
    from datetime import datetime
    try:
        data = {**read(), "readAt": datetime.now().isoformat(timespec="seconds")}
    except (NotSignedIn, Offline) as e:
        kept = last_read(cache_file, ids)
        if kept is not None:
            return {**kept, "offline": str(e), "signIn": isinstance(e, NotSignedIn)}
        raise
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps({"ids": ids, "data": data}, ensure_ascii=False), encoding="utf-8")
    return data

# ── Columns ──────────────────────────────────────────────────────────────────────
# How a value is kept in a SharePoint column, by kind: (read from SharePoint, written to it). Blank is None in
# SharePoint and "" (or an empty list) in the app.
def _number(v):
    return None if v is None else (int(v) if float(v).is_integer() else float(v))

KINDS = {
    "text":  (lambda v: v or "", lambda v: v or None),
    "trim":  (lambda v: (v or "").strip(), lambda v: (v or "").strip() or None),
    "maybe": (lambda v: v or None, lambda v: v or None),                       # blank stays None in the app too
    "number": (_number, lambda v: v),
    "bool":  (bool, bool),
    "lines": (lambda v: [l.strip() for l in (v or "").splitlines() if l.strip()], lambda v: "\n".join(v or []) or None),
    "words": (lambda v: (v or "").split(), lambda v: " ".join(v or []) or None),
    "codes": (lambda v: [c.strip().upper() for c in (v or "").split(",") if c.strip()],
              lambda v: ", ".join(c.strip().upper() for c in v or [] if c.strip()) or None),
    "pairs": (lambda v: dict(l.split(" = ", 1) for l in (v or "").splitlines() if " = " in l),     # "Splito = M0500" per line
              lambda v: "\n".join(f"{k} = {x}" for k, x in (v or {}).items()) or None),
    "json":  (lambda v: json.loads(v) if v else None, lambda v: None if v is None else json.dumps(v, ensure_ascii=False)),
}

class Table:
    """One list, its columns found by the names people see in SharePoint: [(column, key, kind)]. "Title" is the list's
    own title column, whatever it is called there. Rows come in the order the items were made, with _id and _etag."""
    def __init__(self, sp, list_id, name, columns):
        fields = sp.fields(list_id)
        missing = [c for c, _, _ in columns if c != "Title" and c not in fields]
        if missing:
            raise SharePointError(f"{name} has no column called {', '.join(missing)}")
        self.sp, self.id, self.name, self.fields = sp, list_id, name, fields
        self.columns = [("Title" if c == "Title" else fields[c]["internal"], key, kind) for c, key, kind in columns]

    def field(self, key):
        """The SharePoint field behind a key: its type, choices, and whether other values may be typed in."""
        internal = next(i for i, k, _ in self.columns if k == key)
        return next((f for f in self.fields.values() if f["internal"] == internal), {})

    def row(self, item):
        return {"_id": item["Id"], "_etag": item.get("odata.etag"),
                **{key: KINDS[kind][0](item.get(internal)) for internal, key, kind in self.columns}}

    def values(self, row, skip=()):
        """The columns to write for a row: those of its keys this list has, but not the ones in skip."""
        return {internal: KINDS[kind][1](row[key]) for internal, key, kind in self.columns if key in row and key not in skip}

    def items(self):
        return sorted((self.row(i) for i in self.sp.items(self.id, [c for c, _, _ in self.columns])), key=lambda r: r["_id"])
