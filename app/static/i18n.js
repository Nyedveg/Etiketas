// The app's own words in English or Lithuanian. English is written in app.js and is also the key, so a string
// with no translation yet simply shows in English. The language belongs to this PC, like dark mode, and changing
// it reloads the page, so even text built when the page loads comes out in the new language.
(function () {
  const KEY = 'etiketas.uiLanguage';
  let lang = 'en';
  try { if (localStorage.getItem(KEY) === 'lt') lang = 'lt'; } catch { /* storage unavailable: stays English */ }
  document.documentElement.lang = lang;

  const LT = window.I18N_LT || {};
  const missing = new Set();          // for checking a translation: what was asked for and had none

  const fill = (text, args) => args.length ? text.replace(/\{(\d+)\}/g, (m, i) => { const v = args[+i]; return v == null ? '' : v; }) : text;
  // Keys are looked up without the spaces around them: a piece of a sentence keeps the ones it came with.
  const lookup = key => {
    if (lang === 'en') return key;
    const m = /^(\s*)([\s\S]*?)(\s*)$/.exec(key);
    const hit = LT[m[2]];
    if (hit == null) { if (m[2]) missing.add(m[2]); return key; }
    return m[1] + hit + m[3];
  };
  // Lithuanian has three forms: 1, 21 "failas"; 2, 22 "failai"; 0, 10-20, 30 "failų".
  const ltForm = n => {
    const a = Math.abs(n), t = a % 10, h = a % 100;
    if (!Number.isInteger(a)) return 1;
    if (t === 1 && h !== 11) return 0;
    if (t >= 2 && h >= 11 && h <= 19) return 2;
    return t >= 2 ? 1 : 2;
  };

  window.tx = (text, ...args) => fill(lookup(text), args);
  // The same for a sentence with elements inside it: what comes back can be rendered, in the sentence's order.
  window.txj = (text, ...nodes) => {
    const parts = lookup(text).split(/\{(\d+)\}/);
    return React.createElement(React.Fragment, null, ...parts.map((p, i) => i % 2 ? nodes[+p] : p));
  };
  // A sentence with a count: {0} is the count, {1} and on are the rest.
  window.txn = (n, one, other, ...args) => {
    const all = [n, ...args];
    if (lang === 'en') return fill(n === 1 ? one : other, all);
    const key = `${one}|${other}`, hit = LT[key];
    if (hit == null) { missing.add(key); return fill(n === 1 ? one : other, all); }
    return fill(Array.isArray(hit) ? hit[ltForm(n)] : hit, all);
  };

  // Messages the server sends are English sentences, some with a name or path in them.
  const SERVER = [
    [/^(\d+)-language layout matches$/, '{0}-language layout matches'],
    [/^Layout: (.+) vs (.+) langs$/, 'Layout: {0} vs {1} langs'],
    [/^Product: (.+)$/, 'Product: {0}'],
    [/^Qty matches: (.+)$/, 'Qty matches: {0}'],
    [/^Qty: (.+)$/, 'Qty: {0}'],
    [/^Size: (.+)$/, 'Size: {0}'],
    [/^Category: (.+)$/, 'Category: {0}'],
    [/^File already exists: (.+)$/, 'File already exists: {0}'],
    [/^File not found: (.+)$/, 'File not found: {0}'],
    [/^Folder not found: (.+)$/, 'Folder not found: {0}'],
    [/^Product not found: (.+)$/, 'Product not found: {0}'],
    [/^No dimensions for (.+)$/, 'No dimensions for {0}'],
    [/^Could not read (.+) or (.+)$/, 'Could not read {0} or {1}'],
    [/^There is no mockup picture for (.+) yet\.$/, 'There is no mockup picture for {0} yet.'],
    [/^(.+) is already on the SKU list$/, '{0} is already on the SKU list'],
    [/^(.+) isn't on the SKU list$/, "{0} isn't on the SKU list"],
    [/^"(.*)" isn't a product or version code$/, '"{0}" isn\'t a product or version code'],
    [/^(.+) is already on (.+)$/, '{0} is already on {1}'],
    [/^(.+) isn't one of the Packaging choices yet\. Add it to the column's choices in SharePoint first\.$/, "{0} isn't one of the Packaging choices yet. Add it to the column's choices in SharePoint first."],
    [/^SharePoint can't be reached: (.+)$/, "SharePoint can't be reached: {0}"],
    [/^SharePoint refused this for your account: (.+)$/, 'SharePoint refused this for your account: {0}'],
    [/^(.+) has no column called (.+)$/, '{0} has no column called {1}'],
    [/^There is no (.+) in the Configurations folder$/, 'There is no {0} in the Configurations folder'],
    [/^(.+) isn't synced to this PC, so the shared settings can't be saved$/, "{0} isn't synced to this PC, so the shared settings can't be saved"],
    [/^Nothing was saved, because the lists changed after this page read them: (.+)\. Their changes are shown now; make yours again\.$/, 'Nothing was saved, because the lists changed after this page read them: {0}. Their changes are shown now; make yours again.'],
    [/^(\d+) of (\d+) changes were saved, then: (.+) The lists are shown as they are now\.$/, '{0} of {1} changes were saved, then: {2} The lists are shown as they are now.'],
    [/^No label library holds SKUs starting with (.+)$/, 'No label library holds SKUs starting with {0}'],
    [/^(.+) isn't synced to this PC\. Sync it in Application settings → General\.$/, "{0} isn't synced to this PC. Sync it in Application settings → General."],
    [/^OneDrive syncs (.+) read-only on this PC, so no new file can be saved in it\. A library syncs read-only while it has a required column\.$/, 'OneDrive syncs {0} read-only on this PC, so no new file can be saved in it. A library syncs read-only while it has a required column.'],
    [/^(.+) has no folder for (.+) on this PC yet\. Its document set is made when the SKU is added to SKU Master; wait for OneDrive to bring it, then try again\.$/, '{0} has no folder for {1} on this PC yet. Its document set is made when the SKU is added to SKU Master; wait for OneDrive to bring it, then try again.'],
    [/^(.+) still shows version (.+) to readers: it has a newer draft, and only a published newest version can be taken out of publication\.$/, '{0} still shows version {1} to readers: it has a newer draft, and only a published newest version can be taken out of publication.'],
    [/^(.+) now shows its earlier version (.+) to readers\.$/, '{0} now shows its earlier version {1} to readers.'],
    [/^Readers now see its earlier version (.+)\.$/, 'Readers now see its earlier version {0}.'],
  ];
  window.txs = message => {
    if (!message || lang === 'en') return message;
    for (const [re, key] of SERVER) {
      const m = re.exec(message);
      if (m) return fill(lookup(key), m.slice(1));
    }
    return lookup(message);
  };

  window.UI_LANG = lang;
  window.UI_LOCALE = lang === 'lt' ? 'lt-LT' : 'en-US';
  window.I18N_MISSING = missing;
  window.setUiLanguage = next => {
    try { localStorage.setItem(KEY, next); } catch { /* stays as it is */ }
    location.reload();
  };
})();
