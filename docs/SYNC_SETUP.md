# Sharing the labels folder over SharePoint / OneDrive

Etiketas always reads and writes to a fixed local folder:
`Documents\Etiketas` (specifically `%USERPROFILE%\Documents\Etiketas`).

To share that folder with colleagues, we don't change the app at all.
Instead, we make `Documents\Etiketas` a **directory junction** — an
NTFS-level alias — pointing into a OneDrive-synced copy of a shared
SharePoint folder. The app keeps reading/writing the same path it
always has; OneDrive does the actual syncing to SharePoint in the
background, same as it does for any other file on your machine.

Once this is set up, the topbar in the app shows a small status dot
telling you whether the link is in place and whether OneDrive is
currently able to sync it — see **Reading the status indicator** below.

## Prerequisite: the SharePoint folder must already be synced to your PC

This is a one-time step per person, done through OneDrive itself (not Etiketas):

1. Open the SharePoint site (or the relevant Teams channel's Files tab) in your browser.
2. Find the shared folder (e.g. "Marketing - Etiketas").
3. Click **Sync** (or, if it was shared with you rather than owned by your team, **Add shortcut to OneDrive**).
4. Wait for OneDrive to finish its initial sync. You should end up with a real folder at:
   `%USERPROFILE%\OneDrive - Nando, UAB\Marketing - Etiketas`
   (Check in File Explorer — it should show a green checkmark/cloud icon once synced.)

Everyone who wants to share the same library needs to do this once. The
folder name after `OneDrive - Nando, UAB\` must be the same for everyone
syncing the same library, but the `OneDrive - Nando, UAB` part itself is
already consistent per Microsoft 365 tenant, and `%USERPROFILE%`
automatically resolves to each person's own home folder — so nobody
needs to type their own username anywhere.

### The label libraries

The label files themselves (print PDFs and InDesign working files) are on the
products site, in its label libraries, one folder (a document set) for each SKU.
`sharepoint.json` in the labels folder names the libraries (`labelLibraries`).
Sync each library to the PC: in Etiketas, **Application settings → General →
Label libraries → Sync**, or the library's own **Sync** button in the browser.
Etiketas finds the synced copy by itself, wherever OneDrive puts it. Whether a
print file is published is read from SharePoint: a published file is a major
version, the one people who only read the library see.

Since the label files moved there, `Documents\Etiketas` holds only the shared
settings and lists; the old label files in it are an archive the app no longer lists.

### The shared label resources folder

Templates, QR codes, logos and translations come from a second shared folder,
**"Marketing - Label Resources"**. Sync it the same way, so it ends up at
`%USERPROFILE%\OneDrive - Nando, UAB\Marketing - Label Resources`, with these
folders in it:

| Folder | Holds |
|---|---|
| `Templates` | the IDML label templates |
| `QR Codes` | `{product}_QR.png` |
| `Logos` | `{product}_LOGO.*` |
| `QR Info and Translations\Translations` | the translation JSON files |

Unlike "Marketing - Etiketas", this one isn't required to install: the
installer warns if the folder, or one of the folders in it, is missing, and
carries on. Etiketas finds it on each PC by itself, under the person's own
OneDrive folder. Until it is synced, the app has no templates, QR codes, logos
or translations.

To use other folders instead, set them in **Settings → Paths**. Those
settings are stored with the labels, so they apply to everyone. Use `~` for
the person's own home folder (for example `~\OneDrive - Nando, UAB\...`), not
a path with your own username in it. Leaving a field blank goes back to the
shared folder.

### The shipping data and SKUs

The shipping data and the SKUs are kept in SharePoint lists, not in this folder. `sharepoint.json`,
next to the file map, says which site and which lists, by each list's id, so renaming a list in
SharePoint doesn't lose it. This repository is public, so that file is never committed.

When Etiketas opens it asks each person to sign in with their Microsoft work account, once per PC;
the sign-in is kept, encrypted for that Windows user, until Microsoft lets it run out. The lists are
read and saved as that person, so their own rights on the lists decide what they can see and change.
Without signing in, or without a connection, the app shows the copy it last read on that PC and
nothing can be saved.

- **Shipping Products** and **Shipping Packs**: a profile per shipping product, and its packs, which
  pick a pallet, container and box from **Shipping Packaging**, where the weights are.
  **Shipping Tables** holds the reference tables and **Shipping Settings** the truck limits. They are
  edited in **Editor → Shipping**, and a product's profile also shows on its **Information** page.
  Order lines on the Shipment page are not shared: they stay in each person's browser.
- **Data Sheets**: one per TDS document. A new label takes its shelf life and storage temperatures
  from the product's data sheet, in the label's language, whatever the translation file says;
  **New Label** shows them before anything is created. A product with no data sheet keeps its
  translation's text.
- **Safety Data**: each label product's CLP pictograms, signal word, H codes, UFI and UN code, read
  from its SDS and edited in **Editor → Safety**.
- **SKU Master** and the six SKU code lists: found and made on the **SKU** page, their rules edited in
  **Editor → SKU**. A SKU on a label or packing list is still typed by the person making it, never
  filled in for them: the field opens with the product's SKU code and the pack's code (`P0401M5-`).

Saving writes only what changed. If someone else changed the same item after the page read it,
nothing is saved and the page shows their version, so no one's work is overwritten. Removed items
go to the site's recycle bin.

### Language codes in file names

Label files use ISO 639-1 codes. A file made by a copy of the app that hasn't been updated
may still say `EE`, `CZ`, `GR`, `UA`, `KR` or `BL`; the app reads those as the right language
anyway. Three languages use their three-letter ISO 639-2 codes, because their two-letter ones
mean something else on labels: Ewe (`EWE`, not `EE`), Kanuri (`KAU`, not `KR`) and Chechen
(`CHE`, not `CE`).

## One-time setup: if you already have Etiketas data (do this once)

You have real files sitting in `Documents\Etiketas` already. **Move**
them into the OneDrive folder, then link the old location to the new one.

Open Command Prompt (not PowerShell) and run:

```bat
robocopy "%USERPROFILE%\Documents\Etiketas" "%USERPROFILE%\OneDrive - Nando, UAB\Marketing - Etiketas" /E /MOVE
mklink /J "%USERPROFILE%\Documents\Etiketas" "%USERPROFILE%\OneDrive - Nando, UAB\Marketing - Etiketas"
```

- `robocopy /MOVE` copies everything into the shared folder, then deletes it from the old location once the copy succeeds.
- `mklink /J` creates the junction. No administrator rights needed — junctions (unlike symlinks) don't require elevation or Developer Mode.

## One-time setup: colleagues with no existing Etiketas data

Just the link — nothing to move:

```bat
mklink /J "%USERPROFILE%\Documents\Etiketas" "%USERPROFILE%\OneDrive - Nando, UAB\Marketing - Etiketas"
```

This exact command works unmodified on every machine, because
`%USERPROFILE%` resolves per-user automatically.

> **If `Documents\Etiketas` already exists as a folder** (e.g. Etiketas
> was run once and auto-created it), `mklink` will refuse to overwrite
> it. Delete the empty auto-created folder first (check it's actually
> empty!), then run the command above.

## Updating and uninstalling

When you open Etiketas and a newer version is on GitHub, a popup offers to install it or
remind you in 1 hour, 6 hours, 1 day, 3 days or 1 week. Every new commit on `main` counts as
a new version. To install sooner than you asked to be reminded, use **Settings → General →
Check for updates**.

Installing does the same as running `install.bat` again, which also still works: a clean
reinstall from GitHub. The new version is downloaded and checked first (a failed download
changes nothing), the running app is stopped, the old folder is replaced completely, and the
app starts again by itself. If anything goes wrong the popup says what, the previous version
is kept, and the details are in `%TEMP%\etiketas_update.log`. Your labels and settings live in
the shared folder, not in the app folder, so they aren't affected. Anything you put in the
app's `translations` folder is carried over.

A copy installed before this feature existed needs one more manual `install.bat` to get it.
Copies run from a git checkout never offer updates.

To remove Etiketas, run `uninstall.bat` (or `install.bat uninstall`). It deletes the app
folder and the Desktop shortcut after asking you to confirm. It does **not** touch:

- your labels or the shared OneDrive folder, and the `Documents\Etiketas` link to it
  (the junction is left in place -- deleting a junction in File Explorer is safe too, it
  only removes the link, never the folder it points to);
- the Python packages (Pillow, PyMuPDF, numpy, msal) -- other tools may use them.

Add `-Yes` to either command to skip the confirmation questions.

## Reading the status indicator

Once linked, the topbar of the app shows a small dot + label reflecting
what it can detect on disk. It cannot show live upload/download
progress — Windows doesn't expose that without much deeper integration
with OneDrive's internals — but it reliably tells you whether the link
itself is healthy:

| Dot | Label | Meaning | What to do |
|---|---|---|---|
| ⚪ Gray | **Not shared** | `Documents\Etiketas` is a normal local folder, not linked to anything. | Follow the setup steps above if you want this device to share the library. |
| 🔴 Red | **Shared link broken** | It's linked, but the target folder doesn't exist anymore (moved, renamed, or unsynced). | Re-check the OneDrive folder path and re-run the `mklink` step. |
| 🔴 Red | **Labels folder missing** | Nothing exists at the expected path at all. | Restart the app (it recreates the folder) or restore the link. |
| 🟡 Amber | **OneDrive not running** | The link is fine and points at a real OneDrive folder, but OneDrive itself isn't running right now. | Changes will just sit locally until OneDrive starts again (sign back in, or just wait if it's still loading). Nothing is lost. |
| 🟢 Green | **OneDrive active** | Linked, and OneDrive is running. | Normal operation — changes will sync automatically. |

Hover over the dot for the resolved folder path and link target.

## Things to know before relying on this

- **This is file sync, not a shared database.** If two people use the
  app at the exact same moment and both trigger a save (creating a
  label, deleting a file, changing settings), whichever change OneDrive
  finishes uploading *last* wins for the shared metadata files
  (`labels_map.json`, `app_config.json`, `colors_config.json`,
  `creation_history.json` — each is rewritten in full on every save, not merged).
  The actual label files themselves aren't affected by this — only the app's own
  bookkeeping about them. Clicking **Rescan** in the app rebuilds the file map from
  what's actually on disk, so it self-heals if this ever happens. The shipping data
  and SKUs are in SharePoint lists, saved item by item, so this doesn't apply to them.
- **Files On-Demand**: if a colleague's OneDrive frees up space by
  making files cloud-only, the app may hit a placeholder file that
  needs to download before it can be read. Right-click the synced
  folder in File Explorer and choose "Always keep on this device" to
  avoid this.
- **Windows only.** Junctions are an NTFS feature. A Mac user would
  need a symlink (`ln -s`) to their local OneDrive sync path instead —
  same idea, different command.
