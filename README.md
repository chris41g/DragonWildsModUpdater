# Dragonwilds Mod Updater: step-by-step guide

Dec 12, 2026 · @Chris41g

## What it does

Dragonwilds Mod Updater (dwmu) gets RuneScape: Dragonwilds mods working again after a game update. It checks UE4SS script mods for anything the update renamed or removed. It rebuilds pak mods so their changes sit on top of the updated game files. Then it writes a report on every mod. It runs on Windows from a simple menu, and it backs up anything it changes.

## What you need

- A Windows PC with the game installed through Steam.
- Python 3.9 or newer from python.org. In the installer, tick "Add python.exe to PATH".
- The .NET 8 Desktop Runtime from Microsoft. The asset tool dwmu uses needs it.
- UE4SS 4.0 for the updated game ("UE4SS for RSDragonwilds" on Nexus). With Vortex, install it as a Vortex mod and enable only that one copy of UE4SS.
- The DragonwildsModUpdater zip.
- An internet connection the first time, because setup downloads two free tools from GitHub.
- Optional but best: an **old game folder**. That's a copy of the game folder from before the update, with the version your mods were made for.

## One-time setup

Do this once, after the game has updated and UE4SS 4.0 is installed.

1. Extract the zip to a folder you can write to, such as `Downloads\DragonwildsModUpdater`.
2. Open that folder, right-click an empty spot and choose **Open in Terminal**. Type `./dwmu.bat` and press Enter. A numbered menu appears. Double-clicking `dwmu.bat` works too.
3. Choose **1. Set my 1.0 and 1.1 game folders**. Paste each folder when asked, then press Enter. Press Enter alone to skip one.
   - **Old game folder:** your copy from before the update, if you have one.
   - **New game folder:** the updated game, meaning the folder that contains the `RSDragonwilds` folder. To find it, right-click the game in Steam, choose **Manage**, then **Browse local files**.
   - **Vortex staging folder:** only if you use Vortex. It's filled in for you, usually `%APPDATA%\Vortex\runescapedragonwilds\mods`.
4. Run `./dwmu.bat` again and choose **3. First-time setup**. It downloads the tools and adds a small helper mod, DWMU\_Dumper, to UE4SS.
5. Start the game and load into a world. Wait about 20 seconds, until the UE4SS log says `[DWMU_Dumper] DONE`; the game may pause briefly. Then quit. This records how the updated game is laid out. The next update turns the helper off again.
6. Choose **2. Check my setup (doctor)**. Fix any FAIL line about UE4SS before going on, because a UE4SS problem makes every script mod look broken.

## Pick your path

Which steps you follow depends on two things: whether your mods are installed through Vortex, and whether you have an old game folder.

|  | Old game folder | No old game folder |
| --- | --- | --- |
| **Mods installed with Vortex** | Path A | Path B |
| **Mods installed by hand** | Path C | Path D |

An old game folder works best, because dwmu can see exactly what each mod changed and what the update changed. Without one, dwmu can use a snapshot it saved earlier, or download the old version from Steam.

## Path A: with Vortex and an old game folder

dwmu patches your mods inside Vortex's staging folder, where Vortex keeps every installed mod. Vortex then puts the patched versions into the game when you deploy.

1. In Vortex, make sure only one UE4SS is enabled: version 4.0. Disable any other UE4SS, such as "UE4SS Steam (latest)", which is version 3, and click **Deploy**.
2. Run `./dwmu.bat` and choose **1**. Set the old game folder, the new game folder and the Vortex staging folder.
3. Choose **4. Check and fix my mods for the new game (update)**. It can take several minutes. When it prints **Done**, it shows where the report is.
4. Open `report.html`. The **Vortex staging folder** section says what happens to each mod.
5. When asked **Write the patched mods into Vortex's staging folder now?**, close the game and type `y`. dwmu backs up every file before it changes it. Mods that are already enabled get patched too.
6. In Vortex, enable the mods you want: the patched ones and the ones marked "works as is". Leave mods that need their author disabled. Click **Deploy**.
7. Start the game and load into a world. If something doesn't work, run **2. Check my setup (doctor)**.

## Path B: with Vortex, no old game folder

You need one of two things in place of the old folder. Pick the first that applies, then follow Path A from step 3, skipping the old folder in step 2.

**You saved a snapshot before the update.** If you ran **6. Save a snapshot** while your mods still worked, dwmu uses it automatically. Nothing else to do.

**No snapshot: download the old version from Steam.** You need to own the game. This downloads the whole old version, several GB.

1. Run `./dwmu.bat setup --with-depotdownloader`. This adds DepotDownloader, the tool that downloads old game versions from Steam.
2. Run `py -3 -m pip install marauder`. dwmu uses it to read the old version's layouts.
3. On SteamDB, open depot 1374491's manifests page (steamdb.info/depot/1374491/manifests/). Copy the manifest ID dated just before the update.
4. Run `./dwmu.bat fetch-old --manifest <ID> --username <your Steam account name> --full`. DepotDownloader asks for your Steam password and Steam Guard code itself; dwmu never sees them.
5. When it finishes, it prints a `dwmu paths --old-game-dir ...` command. Run that command. You now have an old game folder, so you're on Path A.

**Neither?** You can still run the update. Mods that only change things the update didn't touch come out fine. The rest are less reliable: the report marks their edits "unverified", and some mods may not be readable at all.

## Path C: without Vortex, with an old game folder

Your mods sit in the game folders themselves: pak mods in `RSDragonwilds\Content\Paks\~mods`, script mods in `RSDragonwilds\Binaries\Win64\ue4ss\Mods`. dwmu takes them from the old game folder and installs the fixed versions into the new one.

1. Run `./dwmu.bat` and choose **1**. Set the old and new game folders. Leave the Vortex staging folder empty.
2. Choose **4. Check and fix my mods for the new game (update)**. When it prints **Done**, open `report.html`.
3. When asked **Install the results into the game folder now?**, close the game and type `y`. dwmu backs up anything it replaces in `workspace\backups`. If you said no, run the `dwmu apply` command at the end of the report later.
4. Mods dwmu couldn't fix are not copied into the new game folder.
5. Start the game and load into a world. If something doesn't work, run **2. Check my setup (doctor)**.

## Path D: without Vortex, no old game folder

Get the old version first, exactly as in Path B: use your snapshot, or download the old version from Steam. Then follow Path C.

Without an old folder, dwmu reads the mods from the new game folder, where they're still installed from before the update. If you have neither a snapshot nor a download, the update still runs with the same limits as in Path B.

## Reading the report

Each pak mod gets one status, and each script mod gets a count of errors and warnings.

| Status | What it means | What to do |
| --- | --- | --- |
| ok-as-is / works as is | The update didn't change anything this mod changes. | Nothing. Keep it enabled. |
| rebuilt / patched | Rebuilt on top of the updated game, with the mod's changes kept. | Install it (answer `y`, or deploy in Vortex). |
| rebuilt-partial | Built without the parts that couldn't be updated; those use the game's own version. | Install it; part of the mod's effect may be missing. |
| needs-author | Couldn't be updated safely, usually because the update rewrote game logic the mod changes. | Leave it disabled. See the next section. |
| skipped | Not something dwmu should patch: UE4SS itself, frameworks such as RuneSchema, mods uploaded after your game update, or mods already patched. | Nothing. |
| failed | Something went wrong; the report says what. | Run the update again; if it fails again, keep the report for whoever helps you. |

Inside a mod's details, **conflict** means the update also changed that value; the mod's value was used. **Unverified** means dwmu had no old version to compare against. A change to a Blueprint value shows the function and the call it sits in, such as `TryAddItemDataToPlayerInventory: AddItemByData() argument 2`.

**Not applied** lines say why a change was left out. Usually the mod was made for an older game version than your old copy, so that difference may be a leftover from that version. If such a mod seems to be missing its effect, run `./dwmu.bat update --keep-old-values` to apply those too. With Vortex, first undo the mod with `./dwmu.bat restore --only "<name>"`, because dwmu skips mods it has already patched.

For script mods, **errors** are things the mod uses that no longer exist, and **warnings** are risky patterns or game items that moved. **Auto-fixes** are renames dwmu could correct by itself.

## Mods that need their author

A "needs-author" mod changes a Blueprint's logic in a way dwmu can't safely carry over, or changes logic the update rewrote. dwmu already handles the simple cases itself. If a mod only changes a number inside a Blueprint function, such as an amount or a duration, dwmu puts that number into the updated Blueprint. If a mod was made for an even older game version, dwmu holds back its leftover differences. For the rest, try these in order.

1. **Check for an update.** Look at the mod's Nexus page (Files tab and changelog). In Vortex, the Mods page shows when an update is available. An author's update made for the new game version is always the best fix.
2. **Build what can be saved.** Run `./dwmu.bat update --partial`. The mod is built without the parts that can't be updated, so you keep the rest of its changes. The report lists what was left out.
3. **Ask the author.** Post on the mod's Posts tab with the game version and the line from the dwmu report.
4. **Force it, only if you accept the risk.** `./dwmu.bat update --allow-replace` puts the mod's old asset in whole. It replaces the update's version of that asset, so it can break that feature or crash the game. Undo it with the restore steps under Troubleshooting.

For script mods with errors dwmu can't fix, the fix also has to come from the author, unless you know Lua. `./dwmu.bat lookup <name>` shows what a class or function looks like in the updated game, which helps when rewriting one.

The dump `lookup` reads only includes Blueprints that were loaded in the game when it was made. If `lookup` finds nothing:

1. Run `./dwmu.bat dump`.
2. In the game, go to where that thing is used (to collect water, for example) and press Ctrl+F10.
3. Wait for `[DWMU_Dumper] DONE`, then quit.
4. Run the update once so it saves the new dump, then look it up again.

## When the mod author releases an update

**With Vortex:** update the mod as normal. Vortex gets each mod's version from Nexus, not from its files, so it still shows the old version number and offers the update. Installing the update replaces the folder dwmu patched with the author's new files. From then on dwmu leaves that mod alone, because it was uploaded after your game update. If you reinstall a mod in Vortex instead, its original files come back and you can run the update again.

**Without Vortex:** replace the mod's files in `~mods` or `ue4ss\Mods` with the author's new version, as you would normally.

Either way, nothing else needs to change. dwmu's backups of the old version simply stop applying, and `restore` skips mods that are gone.

## Troubleshooting and undo

Start with **2. Check my setup (doctor)**. It checks UE4SS, says whether UE4SS started in your last game session, and lists which mod files the game loaded.

| Problem | Fix |
| --- | --- |
| No script mods work | Only one UE4SS may be enabled, and it must be version 4.0. In Vortex, disable "UE4SS Steam (latest)" (version 3) and Deploy. |
| Vortex Deploy doesn't put mods into the game (`~mods` stays empty) | In Vortex, click **Purge Mods**, then **Deploy Mods**. Also check the game's location on Vortex's Games page; it must be the folder you play from. |
| A patched mod misbehaves (Vortex) | Close the game, run `./dwmu.bat restore --only "<part of the mod's name>"`, then Deploy in Vortex. |
| Undo everything from the last run (Vortex) | Menu **5. Undo the last write to Vortex's staging folder (restore)**, then Deploy. |
| Undo an older run (Vortex) | List the backups with `Get-ChildItem workspace\backups`; folder names are date and time. Run `./dwmu.bat restore "workspace\backups\<folder>"`, then Deploy. Each backup holds the original files of the mods that run changed; to undo several runs, restore each one. |
| Undo without Vortex | Copy the files back from `workspace\backups\<date and time>` into the game folder. |
| The game crashes at start | Disable the newest patched mods (or restore them), then check `UE4SS.log` and run doctor. |
| Rebuilt pak mods do nothing | Run **7. Verify UAssetGUI (selftest)**. |

**The UE4SS console** shows live messages from every script mod. Turn it on or off with menu **8**, or with `./dwmu.bat console on` and `./dwmu.bat console off`. When it's on, a console window and the UE4SS window open with the game; Ctrl+O hides or shows the UE4SS window. If that window is blank, run `./dwmu.bat console on --dx11`.

To follow the log without the console, run this in PowerShell, with your game folder:

```
Get-Content "<game folder>\RSDragonwilds\Binaries\Win64\ue4ss\UE4SS.log" -Wait -Tail 30
```

## Before the next game update

One step now saves most of the work later.

- [ ] While your mods work, run **6. Save a snapshot**. It stands in for an old game folder at the next update.
- [ ] Optional: in Steam, right-click the game, open **Properties**, then **Updates**, and set it to update only when you launch it. That gives you time to copy the game folder first.

After the game updates:

1. Run `./dwmu.bat dump` to turn the helper mod back on. The update turned it off once it had what it needed.
2. Start the game, load into a world, wait for `[DWMU_Dumper] DONE`, and quit.
3. Choose **4. Check and fix my mods for the new game (update)** and answer `y` when asked. With Vortex, then Deploy.
4. Once everything works again, save a new snapshot.

## All commands and switches

Run every command from the DragonwildsModUpdater folder as `./dwmu.bat <command> [switches]`, for example `./dwmu.bat update --partial`. With no command, `./dwmu.bat` opens the menu.

### Commands

| Command | Menu | What it does |
| --- | --- | --- |
| `paths` | 1 | Save or show the game folders, the Vortex staging folder and dump files dwmu uses |
| `doctor` | 2 | Check UE4SS, mods, logs and Vortex, and say what's wrong |
| `setup` | 3 | Download the tools and add the DWMU\_Dumper helper mod to UE4SS |
| `update` | 4 | Check and fix mods for the updated game, and write a report |
| `restore [backup folder]` | 5 (newest backup) | Put back the Vortex staging files an apply replaced |
| `snapshot` | 6 | Save what the next game update needs, while your mods work |
| `selftest` | 7 | Check that the asset tool rebuilds game files exactly |
| `console [on or off]` | 8 (switches it) | Turn the UE4SS console on or off; with nothing after it, show the current setting |
| `apply <output folder>` | Asked after an update | Install an update's results: into Vortex's staging folder, or into the game folder without Vortex |
| `dump` |  | Turn DWMU\_Dumper back on, to record a new game version |
| `lookup <name>` |  | Show a class, function or property from the game's reflection dump |
| `lua <mod folder> [more folders]` |  | Check one or more script mod folders |
| `fetch-old` |  | Download an older game version you own from Steam |

### Switches for one command

| Command | Switch | What it does |
| --- | --- | --- |
| `update` | `--partial` | Build a mod without the parts that can't be updated; those use the game's own version |
| `update` | `--keep-old-values` | For mods made for an older game version, also apply the differences dwmu holds back as likely leftovers |
| `update` | `--allow-replace` | Force a mod's old asset in whole where it can't be merged. Risky: it can break that feature |
| `update` | `--apply` | Install the results right away, without asking |
| `update` | `--only <name> [more names]` | Only these mods. With Vortex, part of the mod's name is enough |
| `update` | `--mods-from auto`, `vortex`, `old` or `new` | Where the mods come from. `auto`: Vortex's staging folder if found, else the old game folder if it has mods |
| `update` | `--from <build>` | Compare against this saved snapshot instead of the newest one (when no old game folder is set) |
| `update` | `--no-two-way` | Refuse to merge an asset when there's no old version of it to compare against |
| `update` | `--runeschema` | Also write RuneSchema patch files (experimental) |
| `apply` | `<output folder>` | Required: the update's output folder, shown at the end of the update |
| `apply` | `--force` | Without Vortex only: also overwrite files Vortex placed in the game folder. Not recommended |
| `restore` | `[backup folder]` | Which backup in `workspace\backups` to use; the newest if left out |
| `restore` | `--only <name> [more names]` | Only these mods; part of the name is enough, such as `--only RuneSchema` |
| `console` | `on` or `off` | Turn the console window and the UE4SS window on or off |
| `console` | `--dx11` | Also switch UE4SS's window to DirectX 11, which fixes a blank window |
| `lookup` | `<name>` | Required: part of the name to search for |
| `lua` | `--shared <folder>` | The `ue4ss\Mods\shared` folder, if it can't be found automatically |
| `setup` | `--force` | Download the tools again |
| `setup` | `--with-depotdownloader` | Also download DepotDownloader, which `fetch-old` needs |
| `paths` | `--clear-old` | Forget the old game folder and its dump files |
| `paths` | `--clear` | Forget every saved folder and file |
| `fetch-old` | `--manifest <ID>` | Required: the manifest ID from SteamDB's depot 1374491 manifests page |
| `fetch-old` | `--username <name>` | Required: your Steam account name. DepotDownloader asks for the password itself |
| `fetch-old` | `--full` | Download the whole game version, to use as the old game folder |

### Folder and file switches for any command

These work with every command. `paths` saves them, except `--workspace`, so you normally set them once.

| Switch | What it points to |
| --- | --- |
| `--game-dir <folder>` | The updated game: the folder that contains `RSDragonwilds` |
| `--old-game-dir <folder>` | A copy of the game version your mods were made for |
| `--vortex-staging <folder>` | Vortex's staging folder; found automatically when Vortex is installed |
| `--usmap <file>` and `--jmap <file>` | Dump files of the updated game, if not the ones DWMU\_Dumper made |
| `--old-usmap <file>` and `--old-jmap <file>` | Dump files of the old game version |
| `--workspace <folder>` | Where dwmu keeps its tools, saved data, results and backups; the `workspace` folder next to dwmu by default |
