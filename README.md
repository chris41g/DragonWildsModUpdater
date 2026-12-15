# Dragonwilds Mod Updater (dwmu)

Keeps pak mods and UE4SS mods working after RuneScape: Dragonwilds updates.

After a game update it:

1. **Checks UE4SS first.** A wrong UE4SS version or a broken install makes every mod look broken. Game 1.1 "Luminance" and RuneSchema 1.0 need **UE4SS 4.0+**, which moved everything into a `ue4ss\` folder next to the game exe.
2. **Checks every UE4SS Lua mod** against a reflection dump of the new build. It flags hooks, classes, properties and functions that were renamed or removed, and fixes confident renames in a copy of the mod. It also flags crash patterns seen in Dragonwilds crash dumps: `GetFullName()` inside `NotifyOnNewObject`, delayed callbacks without `IsValid()`, and missing `UEHelpers`.
3. **Rebuilds pak mods (.pak/.utoc/.ucas)** with a three-way merge by property name. It works out what the mod changed compared with the game version it was made for, then reapplies only those changes on top of the updated game asset. The update's own fixes and new content in those assets are kept. Old 1.0 paks broke in 1.1 because they replaced whole assets laid out for 1.0. This rebuilds them for the new layout.
4. Optionally writes the same value edits as **RuneSchema** JSON (`--runeschema`). RuneSchema applies edits by name while the game runs, so a mod in that form usually survives future patches with no rebuild.
5. Writes an HTML/Markdown report of every change and anything it couldn't do.

It never edits your installed mods in place. Results go to `workspace\output\<time>\`, and `dwmu apply` backs up whatever it replaces.

## Requirements

- Windows, Python 3.10+ (python.org, tick "Add python.exe to PATH")
- .NET 8 Desktop Runtime (UAssetGUI needs it)
- UE4SS 4.0+ for Dragonwilds ("UE4SS for RSDragonwilds" on Nexus)
- `dwmu setup` downloads **retoc** (trumank) and **UAssetGUI** (atenfyr) into `workspace\tools`.
- Optional: **DepotDownloader** (`dwmu setup --with-depotdownloader`) and **marauder** (`pip install marauder`) to get the previous build's data (see below).

## Using your own 1.0 and 1.1 folders (no Steam lookup)

If you kept a copy of the game from before the update, point dwmu at both folders. The copy is ideally the one your mods worked in, mods and all. Each path is the folder that *contains* `RSDragonwilds` (pointing at `RSDragonwilds` itself also works).

```
dwmu paths --old-game-dir "D:\Games\RSDW_1.0" --game-dir "D:\Games\RSDW_1.1"
```
Or double-click `dwmu.bat` and pick **Set my 1.0 and 1.1 game folders**. `dwmu paths` with no options shows what's saved, along with the build, UE4SS version and mod count it found in each folder. `--clear-old` / `--clear` forget them. Any command also accepts `--game-dir` / `--old-game-dir` for a one-off run.

Neither folder needs to be a Steam install. dwmu reads the build from Steam's manifest if one sits next to the folder, otherwise from the game exe. It refuses to run if both folders are the same build.

**1.1 folder (new):** install UE4SS 4.0+ there, then:
```
dwmu setup          (downloads tools, installs DWMU_Dumper into the 1.1 folder)
```
Start the 1.1 game, load into a world, wait for `[DWMU_Dumper] DONE`, quit.

**1.0 folder (old):** dwmu needs that version's mappings. It looks, in order, for:
1. `--old-usmap <file>` (and optionally `--old-jmap <file>`), also saved with `dwmu paths`
2. a `Mappings.usmap` / `*.jmap` already inside the 1.0 folder's `ue4ss` or `Binaries\Win64` folder, for example from an earlier UE4SS "Generate .usmap"
3. `pip install marauder`, which builds one from the 1.0 files without running the game

The `.jmap` is optional. With one, dwmu can suggest renames for Lua mods ("GetMaxStamina → GetBaseMaxStamina"); without one, Lua mods still get missing-name and crash-pattern checks.

Then:
```
dwmu doctor         (checks both folders)
dwmu update --runeschema
dwmu apply "workspace\output\<time>"
```
`update` takes the mods from the 1.0 folder if it has any (`--mods-from new` uses the 1.1 folder's instead). It extracts each pak against 1.0 and merges three-way against 1.1. `apply` installs the results into the 1.1 folder only; nothing is ever written to the 1.0 folder. A pak mod the update didn't affect is copied over as is. A Lua mod is copied (with fixes) only if no problems are left that dwmu can't fix. C++ mods, RuneSchema itself and the mods bundled with UE4SS are not copied; the report lists them so you can install their 1.1 versions. RuneSchema content mods are listed for you to copy by hand.

Before rebuilding anything, check Nexus and CurseForge: many authors already uploaded 1.1 versions.

## Using Vortex

When Vortex manages your mods, dwmu patches them **inside Vortex's staging folder**, where Vortex keeps every installed mod (by default `%APPDATA%\Vortex\runescapedragonwilds\mods`). Vortex then deploys the patched files the next time you click Deploy, with nothing to reinstall and no zips to drag in.

dwmu finds the staging folder from Vortex's deployment file or `%APPDATA%`. To set it yourself, use `dwmu paths --vortex-staging "<folder>"` or menu item 1.

1. `dwmu update`. It reads the mods from the staging folder and uses your 1.0 game folder as the base to compare against. The report's **Vortex staging folder** section says what happens to each mod: patched, works as is, needs the author, or skipped.
2. Close the game, then run `dwmu apply "<output folder>"` (or answer **y** when the menu asks). dwmu backs up every file it replaces, then writes the patched files into the staging folder.
3. In Vortex, enable the mods you want and click **Deploy**.

Mods that are already enabled get patched too. dwmu writes the new contents into the existing staging files instead of replacing them. Vortex deploys with hard links, so the game copy is the same file and changes at the same moment, and the link Vortex checks stays intact. Still click Deploy afterwards, because a rebuilt mod can gain a file (e.g. a `.pak` next to its `.utoc`), and only Vortex puts that into the game.

What dwmu leaves alone in the staging folder:
- UE4SS itself, and frameworks such as RuneSchema, including the pak files inside them (install their release for the new version through Vortex)
- mods installed from dwmu's own zips
- mods uploaded to Nexus after your game update, judged by the date in the Vortex folder name (`--only "<name>"` patches one anyway)
- mods it already patched for this game version: it records what it wrote in `workspace\vortex_patched.json`

If an earlier run patched something it now skips, the report says so and gives the command to undo it.

`dwmu restore` puts back the original files from the newest backup, or from the one you name. `dwmu restore --only RuneSchema` restores just that mod; part of the Vortex name is enough. Reinstalling the mod in Vortex does the same.

**When Deploy doesn't put mods into the game.** Vortex deploys incrementally: it only links what changed since its last deployment record. Files removed from the game folder without Vortex knowing (moved by hand, or by an older dwmu `apply`) stay "deployed" in that record, so Deploy skips them. `doctor` reads Vortex's records, including the copies in `%APPDATA%\Vortex\runescapedragonwilds\`. It says where Vortex deploys each kind of mod, and whether the files it lists are actually there. If they're missing, click **Purge Mods**, then **Deploy Mods**. If Vortex deploys to another copy of the game, set the game's location in Vortex.

**Only one UE4SS.** The Vortex extension can install its own UE4SS ("UE4SS Steam (latest)", a 3.x build) next to UE4SS 4.0. The two overwrite each other's `dwmapi.dll`, and if the 3.x one wins, no Lua mod loads on game 1.1. `update` and `doctor` warn when Vortex has more than one. `doctor` also compares UE4SS.log with the game's own log to tell whether UE4SS started in your last session, and lists which `~mods` containers the game log says it mounted.

`--mods-from old` goes back to taking mods from the old game folder. Results for game-folder installs are still packed as zips in `output\<time>\vortex\`.

## No 1.0 copy? Download it

You own the game, so you can download the old build from Steam:

1. Open steamdb.info → RuneScape: Dragonwilds → Depots → **1374491** → Manifests. Copy the manifest ID of the last build before the update.
2. Run:
   ```
   dwmu setup --with-depotdownloader
   dwmu fetch-old --manifest <ID> --username <your Steam login> --full
   dwmu paths --old-game-dir "workspace\oldbuilds\<ID>"
   dwmu update
   ```
   `--full` downloads the whole old build (about the size of your install). DepotDownloader asks for your password and Steam Guard code itself; dwmu never sees them.

Without any old build, dwmu reads the old paks with 1.1's mappings. That only works where the asset layout didn't change, and those edits are marked "unverified".

## Every update after that (the easy path)

```
dwmu snapshot       (run while your mods work; saves mappings, dumps and the game assets your paks replace)
... game updates ...
dwmu dump           (turns DWMU_Dumper back on; `update` turns it off once the dumps are saved)
(start the game, load a world, wait for "[DWMU_Dumper] DONE", quit)
dwmu update         (compares with the snapshot automatically; with Vortex, answer y to write into its staging folder)
dwmu apply "workspace\output\<time>"   (only if you didn't answer y; then Deploy in Vortex)
dwmu snapshot       (once everything works again)
```
Or keep doing it the folder way: copy the game folder before Steam updates it, then run `dwmu paths --old-game-dir <copy>` and `dwmu update`. A saved old folder takes priority over snapshots; `dwmu paths --clear-old` switches back to snapshots.

## Blueprint mods

Many Blueprint mods only change a number inside a function, like how much an action gives or how long it lasts. When the update left that function's logic alone, dwmu carries the new number into the updated Blueprint. If the update rewrote the function, or the mod changed the logic itself, the mod needs its author.

Some mods were made for a game version even older than your old copy. dwmu spots this when the mod lacks a function the game has had since. Its other differences may just be leftovers from that older version (collision settings, for example), so dwmu holds them back and lists them in the report. `--keep-old-values` applies them anyway.

## What it can't do automatically

- **Blueprint logic changes** (new nodes or graphs, UI widget layouts, mods that add components). Those must be re-cooked in the Unreal Editor 5.6 against the new game. dwmu detects them, doesn't rebuild that mod, and lists what changed. `--allow-replace` forces the old asset in anyway, which works sometimes and is risky.
- **C++ UE4SS mods** (`dlls\main.dll`): the author has to rebuild them for the UE4SS version.
- **Textures, meshes and sounds** whose game asset also changed: reported. `--allow-replace` uses the mod's version.
- Blueprint classes that weren't loaded when the dump ran show up as "can't verify", not as errors.

## Commands

| command | what it does |
|---|---|
| `dwmu` (or double-click `dwmu.bat`) | menu |
| `dwmu paths [--game-dir D] [--old-game-dir D] [--usmap/--jmap/--old-usmap/--old-jmap F] [--clear-old] [--clear]` | save/show the game folders and dump files |
| `dwmu setup [--with-depotdownloader] [--force]` | find the game, install tools and the dumper mod |
| `dwmu doctor` | diagnose UE4SS, mods, logs, crashes |
| `dwmu dump` | re-enable DWMU_Dumper (Ctrl+F10 in game dumps again) |
| `dwmu snapshot` | record the current build while mods work |
| `dwmu update [--apply] [--mods-from auto/vortex/old/new] [--from ID] [--runeschema] [--partial] [--only NAMES] [--allow-replace] [--no-two-way]` | check and rebuild mods for the new build; `--partial` builds a mod without the assets that can't be updated (those use the game's version) |
| `dwmu apply <output folder>` | write results into Vortex's staging folder (or the game folder); backs up first |
| `dwmu restore [backup] [--only NAMES]` | put back the Vortex staging files an apply replaced (newest backup by default) |
| `dwmu console on\|off [--dx11]` | turn UE4SS's console window and GUI on or off (menu item 8 toggles it); `--dx11` fixes a blank window |
| `dwmu update --keep-old-values` | for mods made for an older game version than your old copy, also apply their non-Blueprint differences (normally held back as likely leftovers) |
| `dwmu lookup <name>` | show a class, function or property from the game's reflection dump (for writing or fixing script mods) |
| `dwmu lua <mod folder> [--jmap new.jmap --old-jmap old.jmap]` | check one Lua mod |
| `dwmu fetch-old --manifest ID --username NAME [--full]` | download the previous build (then use it as the old folder) |
| `dwmu selftest` | confirm UAssetGUI converts a game asset to JSON and back byte-for-byte |

Without saved paths, the new game folder is found through Steam.

## How mods are matched and what happens to each asset

Mods are matched to game assets by **package ID** (a hash of the asset's real name, e.g. `/Game/UI/WBP_Foo`), not by the path written inside the mod. Many mods were packed with shortened paths like `Content/UI/...` or `Art/UI/...`. The game doesn't care, but matching by path would treat those assets as new instead of replacements. Rebuilt packages are always written under their real path. After repacking, dwmu lists the new container and checks it holds exactly the original's package IDs. If not, nothing is written for that mod.

For each asset in a pak mod:

| situation | result |
|---|---|
| the update didn't touch the game's version | the mod's asset is kept as is |
| the mod changes values (numbers, flags, table rows, Blueprint defaults) | three-way merge onto the new game asset |
| the mod replaces binary content (a texture, mesh or sound) | the mod's whole asset is used, re-saved for the new build (the update's changes to that one asset are lost) |
| the mod changes Blueprint logic, or adds/removes sub-objects | blocked: needs the author or a re-cook (`--allow-replace` forces it) |
| the asset exists only in the mod | re-saved with the new property layouts |

The report also warns when two mods replace the same asset (only one can win in game). With an old game folder, mods that already exist in the new folder (a Lua mod, or a pak installed after the update) are kept as they are and never overwritten with the old copy. `apply` moves stale duplicates of a rebuilt pak (the same file name in another `~mods` subfolder) into the backup.

## How it works

- `retoc list --path --hash` lists every package with a content hash, so dwmu knows exactly which assets an update changed. An asset the update didn't touch keeps the mod's version unchanged.
- `retoc to-legacy` extracts the mod's packages and the matching game packages. The game's containers are hard-linked into a temporary `dwmu_stage` folder so retoc can name imports. `retoc to-zen --version UE5_6` packs the result.
- `UAssetGUI tojson/fromjson` with the build's `.usmap` turns cooked assets into JSON by property name, and back.
- The merge compares exports by object path, properties by name, structs field by field, DataTable rows by row name and maps by key. Object references are compared by full path and remapped into the new asset's import table. Any new names go into its name map. Properties the new build no longer has (checked against the `.jmap`) are skipped and reported.
- `DWMU_Dumper` calls UE4SS's `DumpJMAP(true, true)` and `DumpUSMAP(true)` once you're in a world.

UAssetGUI's command line doesn't print errors; it copies them to the Windows clipboard and exits as if nothing went wrong. dwmu reads the clipboard right after a failed conversion, so the report shows the real reason.

Run `dwmu selftest` once per UAssetGUI version. If a game asset doesn't come back byte-identical, don't trust rebuilt paks. Try UAssetGUI's experimental build.

## Tests

`python -m pytest tests` covers the merge engine and the Lua analyzer. It also runs full snapshot → update → apply and old-folder → update → apply runs on fake installs with stand-in tools.
