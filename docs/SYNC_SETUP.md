# Sharing Etiketas data over SharePoint / OneDrive

Everything Etiketas shares between people lives on SharePoint. OneDrive syncs two kinds of folder
to each PC, and the app finds them by itself, under the person's own OneDrive folder, so nobody
types their user name anywhere:

| What | Synced folder | Holds |
|---|---|---|
| The shared label resources | `OneDrive - Nando, UAB\Marketing - Label Resources` | the shared settings (`Configurations`), templates, QR codes, logos, translations |
| The label libraries | one folder per library, named by OneDrive | the label files, one folder (document set) per SKU |

The shipping data and the SKUs are SharePoint lists, read and saved over the network (see below).

## The shared label resources folder (required)

Sync **"Marketing - Label Resources"** to the PC before installing:

1. Open the Marketing SharePoint site's Labels library in your browser.
2. Open "Label Resources".
3. Click **Sync** (or, if it was shared with you rather than owned by your team, **Add shortcut to OneDrive**).
4. Wait for OneDrive to finish its first sync. You should end up with a real folder at
   `%USERPROFILE%\OneDrive - Nando, UAB\Marketing - Label Resources`
   (in File Explorer it shows a green checkmark or cloud icon once synced).

The installer stops if it can't find this folder, and warns if one of the folders in it is missing:

| Folder | Holds |
|---|---|
| `Configurations` | the shared settings and lists: `app_config.json`, `colors_config.json`, `icon_assignments.json`, `labels_map.json`, `creation_history.json`, `sharepoint.json` |
| `Templates` | the IDML label templates |
| `QR Codes` | `{product}_QR.png` |
| `Logos` | `{product}_LOGO.*` |
| `QR Info and Translations\Translations` | the translation JSON files |

To use other folders for the templates, QR codes, logos or translations, set them in
**Settings → Paths**. Those settings are kept per PC. Use `~` for the person's own home folder (for
example `~\OneDrive - Nando, UAB\...`), not a path with your own username in it. Leaving a field
blank goes back to the shared folder. The `Configurations` folder can't be moved this way: it is
what everyone shares.

Thumbnails and mockups are made on each PC and kept in `%LOCALAPPDATA%\Etiketas\cache`, which is
never synced.

Older versions kept the shared settings in `Documents\Etiketas`, a link to the synced
"Marketing - Etiketas" folder. The app no longer reads it; the old label files in it are an archive.

## The label libraries

The label files themselves (print PDFs and InDesign working files) are on the products site, in its
label libraries, one folder (a document set) for each SKU. `sharepoint.json` in `Configurations`
names the libraries (`labelLibraries`). Sync each library to the PC: in Etiketas, **Application
settings → General → Label libraries → Sync**, or the library's own **Sync** button in the browser.
Etiketas finds the synced copy by itself, wherever OneDrive puts it. Whether a print file is
published is read from SharePoint: a published file is a major version, the one people who only read
the library see.

A library with a required column syncs read-only: OneDrive then refuses new files in it, and New
Label says so. Keep the libraries' columns optional (give them a default instead).

## The shipping data and SKUs

The shipping data and the SKUs are kept in SharePoint lists. `sharepoint.json` says which site and
which lists, by each list's id, so renaming a list in SharePoint doesn't lose it. This repository is
public, so that file is never committed.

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
- **SKU Master** and the four SKU code lists (packs, languages, brands, other endings): found and made on
  the **SKU** page, their rules edited in **Editor → SKU**. Product versions (`M0100`) are entries of
  their own on SKU Master, with no name and not active, made on the SKU page with the next free number; a
  new product goes on as its first version (`M2200`). A SKU is made active or inactive as the person chooses. A SKU on a label or packing list is still typed by the person making it, never
  filled in for them: the field opens with the product's SKU code and the pack's code (`P0401M5-`).

Saving writes only what changed. If someone else changed the same item after the page read it,
nothing is saved and the page shows their version, so no one's work is overwritten. Removed items
go to the site's recycle bin.

## Language codes in file names

Label files use ISO 639-1 codes. A file made by a copy of the app that hasn't been updated
may still say `EE`, `CZ`, `GR`, `UA`, `KR` or `BL`; the app reads those as the right language
anyway. Three languages use their three-letter ISO 639-2 codes, because their two-letter ones
mean something else on labels: Ewe (`EWE`, not `EE`), Kanuri (`KAU`, not `KR`) and Chechen
(`CHE`, not `CE`).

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
the shared folders, not in the app folder, so they aren't affected. Anything you put in the
app's `translations` folder is carried over.

A copy installed before this feature existed needs one more manual `install.bat` to get it.
Copies run from a git checkout never offer updates.

To remove Etiketas, run `uninstall.bat` (or `install.bat uninstall`). It deletes the app
folder and the Desktop shortcut after asking you to confirm. It does **not** touch:

- the shared OneDrive folders, with the labels and the shared settings;
- the Python packages (Pillow, PyMuPDF, numpy, msal) -- other tools may use them.

Add `-Yes` to either command to skip the confirmation questions.

## Reading the status indicator

The topbar of the app shows a small dot + label for the shared settings folder. It cannot show
live upload/download progress -- Windows doesn't expose that without much deeper integration
with OneDrive's internals -- but it tells you whether the folder is there and OneDrive is running:

| Dot | Label | Meaning | What to do |
|---|---|---|---|
| 🔴 Red | **Shared settings missing** | There is no `Configurations` folder in this PC's "Marketing - Label Resources". | Sync "Marketing - Label Resources" (see above) and restart the app. |
| 🟡 Amber | **OneDrive not running** | The folder is there, but OneDrive isn't running right now. | Changes sit locally until OneDrive starts again (sign back in, or wait if it's still loading). Nothing is lost. |
| 🟢 Green | **OneDrive active** | The folder is there and OneDrive is running. | Normal operation -- changes sync automatically. |

Hover over the dot for the folder's path.

## Things to know before relying on this

- **This is file sync, not a shared database.** If two people use the app at the exact same
  moment and both trigger a save (creating a label, deleting a file, changing settings), whichever
  change OneDrive finishes uploading *last* wins for the shared files in `Configurations`
  (`labels_map.json`, `app_config.json`, `colors_config.json`, `creation_history.json` -- each is
  rewritten in full on every save, not merged). The label files themselves aren't affected by this --
  only the app's own bookkeeping about them. Clicking **Rescan** in the app rebuilds the file map
  from what's actually on disk, so it self-heals if this ever happens. The shipping data and SKUs
  are in SharePoint lists, saved item by item, so this doesn't apply to them.
- **Files On-Demand**: if OneDrive frees up space by making files cloud-only, the app may hit a
  placeholder file that needs to download before it can be read. Right-click the synced folder in
  File Explorer and choose "Always keep on this device" to avoid this.
- **Windows only.** The app finds the synced folders the way OneDrive for Windows records them.
