<p align="center">
  <img src="custom_components/notes_vault/brand/icon.png" width="128" alt="">
</p>

<h1 align="center">Notes Vault for Home Assistant</h1>

<p align="center">
  A full notes app for your home, inside Home Assistant, with a note on every entity, device and area.<br>
  Built so your AI assistant writes down what it learns about your house, and reads it back next time.
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=Cyborgy321&repository=ha-notes-vault&category=integration">
    <img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open this repository in HACS">
  </a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/HACS-custom-41BDF5.svg" alt="HACS custom repository">
  <img src="https://img.shields.io/badge/Home%20Assistant-2026.8%2B-41BDF5" alt="Home Assistant 2026.8+">
  <img src="https://img.shields.io/badge/status-beta-yellow" alt="Status: beta">
  <img src="https://img.shields.io/badge/config-no%20YAML-brightgreen" alt="No YAML">
  <img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT">
</p>

---

Every home has facts that live nowhere: which breaker the boiler is on, when the smoke detector battery was replaced, why that automation waits 40 seconds. An AI assistant working on Home Assistant has it worse: it spends an hour working out why the heat pump ignores the thermostat, fixes it, and the next session starts from zero.

Notes Vault gives Home Assistant a notes vault, with a generated note for every entity, device, area and integration. You write in it from the Home Assistant UI, your assistant reads and writes it through Home Assistant actions, and because it's a plain Obsidian-format folder you can open it in Obsidian too.

- [What you get](#what-you-get)
- [Install](#install)
- [Reading and editing](#reading-and-editing)
- [For your AI assistant](#for-your-ai-assistant)
- [The vault](#the-vault)
- [The log of changes](#the-log-of-changes)
- [Templates](#templates)
- [Obsidian](#obsidian)
- [Options](#options)
- [Limitations](#limitations)

## What you get

<p align="center">
  <img src="docs/images/editor.webp" alt="Writing in the Notes panel. The Heat pump note is open, rendered like a document. A new line in its maintenance log is typed: after two square brackets a list suggests the Yearly maintenance note, and picking it turns it into a link. A task with a bold word is added below; once the cursor leaves the line it becomes a checkbox, which is then ticked and struck through, and the note shows Saved.">
  <br><em>The Notes panel: Markdown renders as you write it, links complete as you type, and every change saves itself.</em>
</p>

<table>
  <tr>
    <td width="60%"><img src="docs/images/device-page.png" alt="The Heat pump device page in Home Assistant with a Notes card under Device info, showing where the unit is and its purchase and warranty details, with links to the Garden area and the Yearly maintenance note."></td>
    <td width="40%"><img src="docs/images/more-info.png" alt="The more-info dialog of the Outside Temperature sensor, with a Notes section under the history graph saying it feeds the weather curve of the Heat pump, which is a link."></td>
  </tr>
  <tr>
    <td><em>A Notes card on every device and area page.</em></td>
    <td><em>A Notes section in every entity's more-info dialog.</em></td>
  </tr>
</table>

- **A Notes panel** in the sidebar: the whole vault as a tree, with search, backlinks, and folders you can create, rename, move, [export](#exporting) and delete. Move your own notes and folders with **Rename or move**, or drag them onto a folder with a mouse. Administrators only, since the vault can hold anything.
- **Notes where you need them:** in every entity's more-info dialog, on device and area pages, and in the automation, script and scene editors. Wikilinks open the entity, device, area or note they point at.
- **An editor like Obsidian's.** Markdown renders as you write it, and the syntax shows only on the line you're editing. Type `[[` to link a note, an entity, a device or an area.
- **Reading first.** Every note opens in a reading view, with **Edit** at the top. There are [two ways to write](#reading-and-editing).
- **A generated note for everything**, linked to its device, area, integration and whatever it's built from, so Obsidian's graph and backlinks show how your home fits together.
- **Templates**, so a light's note asks for the bulb and the breaker and a battery device's for a replacement log.
- **Actions for AI and automations**, plus a skill that teaches assistants to use them.
- **WebDAV sync** with Obsidian and any other WebDAV client.
- **[A log of every change](#the-log-of-changes)**, in a local Git repository.
- **A dashboard card**, `custom:notes-vault-card`, for the note of one entity, device or area.

## Install

Click the badge above (or add this repository to HACS as a custom **Integration**), install, restart, then add **Notes Vault** from **Settings → Devices & services**.

Setup asks for one thing: the folder that holds the vault, relative to the config directory (default `notes_vault`). It's created if missing and included in backups. The first sync writes the generated notes once Home Assistant has started.

To rename that folder later, open **Settings → Devices & services → Notes Vault**, then **⋮ → Reconfigure**. The folder itself is renamed, so your notes, pictures and settings stay as they are.

## Reading and editing

Every note opens in a reading view. For administrators, **Edit** at the top starts editing. In the panel the note saves as you type and **Done** returns you to reading; elsewhere you **Save** or **Cancel**.

The editor has two modes, remembered per browser:

- **Formatted:** a live preview with a toolbar, and Ctrl/Cmd+B, I and K. Tables stay drawn as tables: click a cell to edit it, move on with Tab and Enter, and add or remove rows and columns below the table.
- **Markdown:** the plain source.

**Pictures** can be pasted, dropped in, or picked with the toolbar, in the text or in a table cell. They're stored in the vault's hidden `.images/` folder and written as `![[name.png]]`; `![[name.png|300]]` sets a width. In Formatted mode, click a picture to select it: drag its corner to resize it, or drag the picture to another line or table cell. The toolbar then has buttons for its size, moving it up or down, and deleting it. On a phone, tap a picture in a note you're reading to see it full screen, with a button to download it. A picture no note has used for 5 days goes to the recycle bin, and old versions in the trash don't count. Obsidian doesn't see hidden folders, so these pictures only show in Home Assistant.

**Files** of any kind, up to 1 GB each, attach the same way: drop or paste them, or use the paperclip in the toolbar. The note shows a box with the name and size, and clicking it downloads the file. They're stored in the vault's hidden `.files/` folder and written as `![[name.pdf|Boiler manual.pdf]]`, where the part after the `|` is the name shown and downloaded. In Formatted mode, Backspace after a box takes it out of the note, and a file no note has used for 5 days goes to the recycle bin. A picture added with the paperclip is attached as a file instead of shown.

- Only administrators can attach files. Anyone who can sign in to Home Assistant can download one if they have its link, so don't attach anything secret.
- Files are part of every Home Assistant backup, so large ones make backups larger.
- A proxy or tunnel in front of Home Assistant can have a lower limit than 1 GB. On your home network there's only this one.

**Callouts** are coloured boxes for warnings, tips and the like, written the way Obsidian does: `> [!warning] Turn off the mains first`. The callout button in the toolbar puts the selected lines in one, and clicking its icon in the editor picks another kind. `> [!tip]-` starts folded in the reading view, and `> [!tip]+` starts open.

**Diagrams** are [Mermaid](https://mermaid.js.org/intro/) code blocks, drawn in your theme's colours. The diagram button starts one. In Formatted mode, click a diagram to edit its text, with the drawing below keeping up as you type.

The width button at the top of the panel switches between a normal, a wide and a full-width note. Your choice is remembered per browser.

In the reading view you can copy code blocks and table cells. Administrators can also tick tasks, and follow a link to a missing note to create it.

The version of a note from before each edit session is kept in the vault's `.trash/` folder for 30 days. If you close a dialog with unsaved text, it is kept until you reload the page, and you're offered the chance to resume.

### Pictures and files

The picture button at the top of the Notes panel lists every picture and attached file in the vault, with its name, its size and the notes it's in. Click a picture to see it whole, or a note to open it. **Download** saves the picture or file. **Only unused** leaves the ones no note uses, and says how long they have left.

After 5 days without a note they go to the **Recycle bin** tab, which is the vault's hidden `.unused/` folder. Nothing there is deleted until you do it. **Restore** puts one back, for another 5 days or for as long as a note uses it. One that a note uses again still shows, and is put back by itself. Pictures have the name they were stored under; files have the name the note gives them, or else the stored one. Administrators only.

### Exporting

**Export** downloads a copy of your notes from the panel:

- **On a note**, at the bottom: the note as a `.md` file, or a `.zip` if it has pictures or files attached.
- **On a folder**: a `.zip` of everything in it, with all the folders below it.
- **The download button at the top of the panel**: a `.zip` of the whole vault, generated notes included.

Attached pictures and files are put in an `attachments` folder in the zip, where Obsidian finds them. Hidden folders, such as the trash and the recycle bin, are left out, and so is the log of changes. Administrators only.

## For your AI assistant

Assistants that work on Home Assistant are good at reading the current state and bad at remembering anything else. The registries say a device exists; they don't say it's in the attic, that a firmware update bricked it once, or that you already tried lowering the flow temperature. The vault is where that goes.

They don't take notes unless they're told to, so the repository ships a skill that tells them when to read a note, what's worth writing down, and how to start from a template.

**Claude Code:**

```bash
claude plugin marketplace add Cyborgy321/ha-notes-vault
claude plugin install ha-notes-vault@ha-notes-vault
```

**Claude.ai and Claude Desktop:** download [`ha-notes-vault-skill.zip`](https://github.com/Cyborgy321/ha-notes-vault/releases/latest/download/ha-notes-vault-skill.zip) and upload it in **Settings → Capabilities → Skills**.

**Cursor, Codex, OpenCode, Gemini CLI and other agents that read skills:**

```bash
npx skills add Cyborgy321/ha-notes-vault
```

The assistant needs a Home Assistant MCP server that can call actions with response data. These are the actions:

| Action | Does |
| --- | --- |
| `get_note` / `set_note` | Read, replace or append to the note of an entity, device or area |
| `search` | Find notes containing every word of a query |
| `get_template` / `list_templates` | The template that fits something, or all of them |
| `read_file` / `write_file` / `delete_file` / `list_files` | Any file in the vault |
| `add_image` / `get_image` | Add a picture, or get a temporary address to view one |
| `sync` | Regenerate the notes now |

`get_note`, `get_template` and `list_templates` work for every user; the rest need an administrator. Every write to a note or file fires a `notes_vault_updated` event, so you can automate on an assistant writing something.

For an assistant without skills, the gist of it fits in its instructions:

```markdown
Home Assistant has a notes vault, through the notes_vault actions.
- Before working on an entity, device or area, read its note with get_note.
- Before asking me something about the house, search the vault.
- When you learn something Home Assistant doesn't know, append it to the note
  with set_note and append: true.
```

## The vault

```
notes_vault/
├── Home Assistant/
│   ├── Areas/  Devices/  Entities/  Integrations/
│   ├── Automations/  Scripts/  Scenes/
│   ├── Bases/        Obsidian views, and a page per room
│   ├── Templates/
│   ├── Rooms.md  Devices.md  Automations.md  …
│   └── Index.md
└── anything else you write
```

A generated note, trimmed:

```markdown
---
entity_id: light.kitchen_ceiling
name: Ceiling lamp
integration: hue
device: '[[Home Assistant/Devices/Ceiling lamp|Ceiling lamp]]'
area: '[[Home Assistant/Areas/Kitchen|Kitchen]]'
tags:
- Home-Assistant/Entity/Light
---
Bulb is an E27, 2700K. Replaced 2026-01-10.
```

- **The frontmatter is Home Assistant's, the body is yours.** Keys and tags you add are kept. A note is only rewritten when its metadata changes, which keeps sync conflicts rare.
- **Everything is linked.** Entities to their device and area, devices to their area and integration, automations, scripts and scenes to everything they touch (templates included), and helpers to what they're built from. A helper left on its own in the graph is one nothing uses.
- **Renames follow.** Renaming an entity ID renames its note and rewrites every link to it.
- **Removing something keeps what you wrote.** Its note stays, marked `ha_removed: true`. Only notes nobody wrote in are deleted.
- **`Index.md` lists every note with something written in it**, the quickest way to see what you or an assistant have written down, and links the views and templates at the top. It's regenerated; don't edit it.
- **Everything outside `Home Assistant/` is yours** and never touched.
- **Nothing is lost by accident.** Deleted notes and folders go to `.trash/`, the same folder Obsidian uses, and stay there for 30 days. So does the old version of anything an assistant replaces, and the version of a note from before you edited it. A save based on an outdated version (you had the note open while an assistant or Obsidian changed it) is refused instead of overwriting the newer change.

## The log of changes

Every change to a note is recorded in a Git repository on your Home Assistant, whoever made it: you, an assistant, Obsidian, or Home Assistant itself. It's never sent anywhere.

- A change is in the log within about a minute, and one made to the files directly within ten. Autosaves during that minute become one entry.
- It holds the text of the vault: notes, Bases, canvases and `.txt` files. Pictures, attached files, the trash, the recycle bin and Obsidian's settings are left out.
- It's in `.storage/notes_vault.git` in the config directory, next to the vault rather than in it, so sync clients can't see it. It's part of your backups.
- **Deleted text stays in the log.** To erase it all, delete that folder; a new log starts with the next change.
- It doesn't say which person made a change, only what changed and when.

**History**, at the bottom of a note, lists its versions. Open one to see what changed in it: added lines are green, removed lines are red, and the edited words in a line are marked. **Show whole note** shows the note as it was, and **Restore this version** brings its text back. That's a change like any other: the text it replaces stays in the log and goes to the trash too, and properties and links in other notes stay as they are. It goes back up to 200 entries, and past renames. Administrators only, since a version can hold something that was taken out for a reason. For a deleted note, look in `.trash/` or use the terminal.

You can also read it from a terminal on Home Assistant, such as the Terminal & SSH app:

```bash
cd /config
alias notes='git --git-dir=.storage/notes_vault.git --work-tree=notes_vault'
notes log --stat                  # every change, newest first
notes log -p -- "Router.md"       # what changed in one note
notes show HEAD~3:"Router.md"     # a note as it was three entries ago
```

It needs Git, which Home Assistant's own installations include. Without it, a warning in the log says so and everything else works. Turn it off in the [options](#options).

## Templates

Every generated note starts out holding the template that fits it, and counts as empty until you write in it. **Add note** in Home Assistant starts from the same template, with a dropdown to pick another or a blank note.

<p align="center">
  <img src="docs/images/template.png" width="420" alt="Starting a note on the Ceiling Lights entity: the Template dropdown is set to Light, and the editor holds its headings: Fixture with bulb, socket, wattage, wall switch and circuit breaker, then Replacement log and Quirks.">
</p>

| Template | For |
| --- | --- |
| Device, Entity, Area | The fallbacks: location, purchase and warranty, what it's for, breakers |
| Appliance | Climate, water heater, vacuum, fan, humidifier or mower devices: consumables |
| Battery device | Devices with a battery sensor: battery type and replacement log |
| Network device | UniFi, FRITZ!Box, Omada, OpenWrt and similar: IP, VLAN, firmware log |
| Light | Bulb, socket, wattage, wall switch, breaker |
| Sensor | Placement, calibration |
| Automation | Automations and scripts: why it exists, how it works, decisions |
| Scene | When it's used, what it sets |
| Lock and security | Where codes and keys are kept (never the codes) |

Templates are notes in `Home Assistant/Templates/`, so you edit them like any other. Your edits stick, a template you delete stays deleted, and editing one updates every note still holding the old version. [Writing your own](docs/templates.md) covers matching and placeholders.

## Obsidian

The vault is in the Obsidian format, so Obsidian works on it, and so does anything else that opens an Obsidian vault (Foam, Zettlr). Home Assistant serves it over WebDAV:

| Setting | Value |
| --- | --- |
| Address | `https://<your Home Assistant>/api/notes_vault/dav` |
| Username | anything |
| Password | a long-lived access token of an **administrator** |

In Obsidian, sync with [remotely-save](https://github.com/remotely-save/remotely-save): pick **WebDAV**, use the settings above, set **Auth type** to `basic`, **Depth header** to `only supports depth='1'`, and **Change the remote base directory** to `vault`. Start from an empty Obsidian vault the first time.

### Views

Notes Vault adds a set of [Bases](https://obsidian.md/help/bases), Obsidian's database views, each in a note next to the index that says what it's for:

| Note | Shows |
| --- | --- |
| Rooms | A card per room, each opening that room's page: its devices, entities, automations, scripts and scenes |
| Devices | Every device by room, by integration, or all together |
| Automations | Every automation and script, the ones with no description, and the most connected |
| Integrations | Every entity grouped by its integration, and integrations by size |
| Batteries | Every battery sensor, by room |
| Recently changed | What changed lately, yours or generated |
| Cleanup | Notes about removed things, devices with no room, and helpers to check |

They're written once and then yours: change a view, delete one, and an update won't bring it back. Delete the `Bases` folder to get every default back. The room pages are the exception: Notes Vault keeps one per area and rewrites them, so write about a room in its own note. Views only show in Obsidian; the Notes panel in Home Assistant says so where one is embedded.

[Obsidian tips](docs/obsidian.md) covers showing names instead of entity IDs, a cleaner graph, Dataview queries and Obsidian-side MCP servers.

## Options

**Settings → Devices & services → Notes Vault → Configure.**

| Option | Default | |
| --- | --- | --- |
| Folder for generated notes | `Home Assistant` | Inside the vault |
| Generate entity / device / area / integration notes | on | |
| Add Obsidian views | on | The Bases above, and a page per room |
| Include diagnostic / configuration entities | off | A large share of most installs |
| Include hidden / disabled | off | |
| Skip these domains | `geo_location` | Feeds create and drop these by the minute |
| Skip these integrations, labels, devices, entities | none | Skipping a device skips its entities |
| Serve the vault over WebDAV | on | |
| Keep a log of changes | on | See [The log of changes](#the-log-of-changes) |

Filters only stop *empty* notes from being generated. Anything you've written in keeps its file.

## Limitations

- **Agents only take notes if you ask them to.** Install the skill or put it in their instructions.
- **Two-way sync can conflict** if you edit a note in Obsidian while Home Assistant rewrites its frontmatter. Rare, since it only writes when metadata changes.
- **Deleting a generated note doesn't stick.** It comes back at the next sync. Exclude it in the options instead.
- **Notes carry metadata, not live state**, so files don't churn with every sensor update.
- **WebDAV needs an administrator token.** Use HTTPS from outside your network.
- **The UI is injected into the frontend.** Home Assistant has no extension point for the more-info dialog or device page, so a frontend update can move things. If it does, the notes stop showing there; the panel, card and actions keep working.

## License

MIT.
