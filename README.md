# The Ex-Files

*Trust no file.*

**Staged appraisal for digital collections — no server required.**

The Ex-Files helps library and archive staff work through large born-digital or digitised
collections — a box of CDs, a donated hard drive, a legacy file share — and decide what
is actually worth preserving, without needing specialist digital preservation skills.

It scans a folder, works out what everything is, clears the obvious junk automatically,
then lets a team whittle the rest down in rounds: a quick yes/no pass first, then
progressively more considered keep / maybe / discard decisions.

The Ex-Files is a desktop app. A team shares a **project folder** on an ordinary shared
network drive; there is no server to set up and nothing for IT to run.

> Status: early prototype (v0.4). Feedback and contributions welcome.

## How a project works

1. **Someone creates a project.** They choose the collection folder and a project folder
   on the shared drive, and pick a username and PIN. They become the project's **admin**
   and are shown a one-time **recovery code** in case they forget their PIN.
2. **The admin scans the collection.** The Ex-Files reads every file (never changing it),
   records checksums, identifies formats, makes thumbnails and OCRs scanned PDFs.
3. **The admin adds the team** under *People*, setting a username and PIN for each person.
4. **Everyone else opens the same project folder** in The Ex-Files on their own computer, logs
   in with the username and PIN the admin gave them, and starts triaging. Colleagues'
   decisions appear automatically.
5. **The admin signs off the export.** Once every file has a decision, the admin reviews
   the outcome and approves it with their PIN. The Ex-Files copies the kept files into a new
   folder with the original structure, verifies every copy against its checksum, and
   packages it as a BagIt bag with the appraisal report and an export record naming the
   approver.

| | Admin | Reviewer |
|---|---|---|
| Create the project, scan, OCR and previews | ✓ | |
| Add people, set and reset PINs | ✓ | |
| Triage in every round | ✓ | ✓ |
| Download the appraisal report | ✓ | ✓ |
| Approve and run the export | ✓ | |

```
Shared drive/CD project/
  exfiles-project.json     project details
  config.toml             rounds and rules (shared by the whole team)
  users.json              logins (PINs stored only as salted hashes)
  catalog.db              scan results
  derivatives/            thumbnails, previews, OCR text
  decisions/0001.jsonl    one append-only decision log per person
```

Each person only ever writes to their own decision log, which is what makes this safe on
network drives (where shared databases are unreliable). Each computer keeps a local
working copy and merges everyone's logs into it.

## Features

- **Read-only scanning** with SHA-256 and MD5 checksums
- **Format identification** with [Siegfried](https://github.com/richardlehane/siegfried)
  (PRONOM) when available, falling back to file signatures
- **Previews**: thumbnails for images, PDFs, text files and video, waveforms for audio, inline viewing
  of originals, optional Office → PDF via LibreOffice
- **OCR** of scanned PDFs with Tesseract, so their text is searchable
- **Round 0 automatic flags**: empty files, exact duplicates, system/temp files
  (`Thumbs.db`, `.DS_Store`, `~$` lock files…), and known software files from an optional
  hash list (e.g. NIST NSRL). Staff confirm or rescue them in bulk.
- **Configurable rounds** (default: keep/discard → keep/maybe/discard → keep/discard).
  Changing an earlier decision automatically re-flows a file.
- **Fast triage**: arrow keys (→ keep, ← discard, ↓ maybe, ↑ undo your last decision;
  Shift+arrows to move without deciding), drag and drop onto buckets, multi-select, and "apply to everything in this view" so a whole disc
  can be decided in one go. Filter by disc/folder, type and flag; search names and text.
- **Undo**: ↑ reverses your last decision (or last batch), step by step. Undos are recorded
  in the log like everything else, so the history shows what was undone; you can only undo
  your own decisions.
- **Discarded files look the part**: documents (PDFs, scans, text files) get black
  redaction bars over their actual lines of text, then a DISCARDED stamp; images get the stamp.
  File names stay readable. (No animation if your system has reduced motion turned on.)
- **Accountability**: every decision is recorded against the person who made it, with an
  optional note. The appraisal report (CSV) lists every file with checksums, format,
  flags and each round's decision, who made it and when.
- **Export with sign-off**: blocked until every file is decided; admin re-enters their PIN
  and confirms. Copies keep the original folder structure and modified dates, are
  SHA-256 verified, and never overwrite an earlier export. Optionally exports only one copy
  of identical files (listing the rest). The approval is recorded in the admin's
  tamper-evident log and in the export folder.
- **Tamper evidence**: each decision log line includes a hash of the line before it, so
  hand-edited or truncated logs are detected and flagged in the app.

## Security model — please read

Without a server, The Ex-Files can't *enforce* access the way a web system can:

- **Logins identify people; the shared drive's permissions protect the data.** Anyone
  who can write to the project folder could, in principle, edit files in it directly.
  Give the project folder the same access controls you'd give the collection.
- PINs are stored as salted scrypt hashes, never in plain text. Short PINs can still be
  guessed by someone with a copy of `users.json`, so use 6+ characters for admins.
- Edits to decision logs are **detected and reported**, not prevented.
- If the same person is logged in on two computers at once, their log may be flagged as
  altered. Log out of one first.

## Installing

1. Go to the **Releases** page and download the zip for your computer:
   - **Windows:** `The-Ex-Files-windows.zip`
   - **Mac with Apple Silicon** (M1 or later): `The-Ex-Files-mac-apple-silicon.zip`
   - **Older Intel Mac:** `The-Ex-Files-mac-intel.zip`
2. Unzip it anywhere. No installer and no admin rights are needed.
3. Open it. **Windows:** double-click `The-Ex-Files.exe` in the folder. **Mac:** double-click
   `The Ex-Files.app` (you can drag it into Applications first).
4. It opens in your web browser. A small window shows the running log; keep it open while
   you work and close it to quit.

Everything is included: Siegfried (format identification), Tesseract (OCR), ffmpeg (audio
and video previews) and a PDF renderer. LibreOffice isn't included; if it's installed,
The Ex-Files uses it for Word, Excel and PowerPoint previews.

**The first time you open it** you'll see a warning, because the app isn't code-signed yet:

- **Windows:** "Windows protected your PC" → click **More info** → **Run anyway**.
- **Mac:** "can't be opened because Apple cannot check it" → click **Done**, then go to
  **System Settings → Privacy & Security**, scroll down and click **Open Anyway**.

You only need to do this once. To check everything works on a computer, run the app from
a terminal with `self-test` (e.g. `The-Ex-Files.exe self-test`).

### Running from source (developers)

```bash
pip install -e .
exfiles            # opens in your browser
exfiles self-test  # checks OCR, previews and format identification
```

Scanning very large collections overnight from the command line:

```bash
exfiles scan "S:\Digital\CD project" --username orlando
```

### Logs and troubleshooting

The Terminal window shows a running log: projects opened, logins (including failed ones),
scan progress, OCR, every decision, colleagues' changes arriving, exports, and any errors,
including errors in the browser. For everything, including each page request, start it with:

```bash
exfiles --verbose
```

The same log, always in full detail with error tracebacks, is saved to
`~/.exfiles/logs/exfiles.log` on Mac (`%LOCALAPPDATA%\The Ex-Files\logs` on Windows). The
path is printed when the app starts. Include the last lines when reporting a problem.

### Building the desktop apps

GitHub Actions (`.github/workflows/build.yml`) builds three apps: Windows, Mac Apple
Silicon and Mac Intel. Builds run when you push a version tag
(`git tag v0.4.0 && git push --tags`), which also attaches the zips to a GitHub Release, or
on demand from the Actions tab (**Build desktop apps → Run workflow**).

Each build collects Siegfried and Tesseract (`scripts/bundle_tools.sh`), packages
everything with PyInstaller, then runs `self-test --strict` on the finished app, so a build
with a missing helper fails instead of being published.

Locally: `pip install -e ".[build]" && pyinstaller packaging/exfiles.spec`.

See `THIRD-PARTY-NOTICES.md` for the licences of the bundled programs.

## Roadmap

- Assigning discs/folders to specific people
- Resumable scans
- Code-signed installers
- Perceptual near-duplicate detection for images
- Sensitive-information scanning (bulk_extractor) for access restrictions
- Format risk flags and PREMIS event export
- Disc-image (ISO) aware ingest

## Licence

Copyright 2026 Orlando Blitz.

Licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE) and
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) for the bundled third-party software.

Headings use [Special Elite](https://fonts.google.com/specimen/Special+Elite) by Astigmatic,
Apache License 2.0 (`exfiles/static/fonts/SPECIAL-ELITE-LICENSE.txt`).

*The Ex-Files is an independent project and is not affiliated with or endorsed by the
owners of The X-Files.*
