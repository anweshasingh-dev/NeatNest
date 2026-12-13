<p align="center">
  <img src="static/images/bluebird-nest-logo.png" alt="Bluebird Nest logo" width="112">
</p>

<h1 align="center">NeatNest</h1>

<p align="center">
  A calmer place for your files.<br>
  <strong>Windows &middot; Python + Flask &middot; Local AI with Ollama</strong>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> &middot;
  <a href="#how-it-works">How it works</a> &middot;
  <a href="#screenshots">Screenshots</a> &middot;
  <a href="#running-tests">Tests</a>
</p>

![NeatNest dashboard with the Bluebird Nest logo, personal welcome card, scan summary, and local organizer](docs/screenshots/dashboard.png)

NeatNest turns a cluttered folder into a reviewable plan, then sorts the files you select into category folders. Filenames stay intact, existing files are never overwritten, and AI suggestions run through your local Ollama server.

| Explore | Review | Organize |
| --- | --- | --- |
| Scan immediate files without changing them. | See each original filename and proposed destination. | Move selected files with one explicit action. |

## Quick start

### 1. Run the app

Install Python with the Windows launcher (`py`). Open PowerShell in this project folder and run:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Open **[http://127.0.0.1:5000/](http://127.0.0.1:5000/)**. Press `Ctrl+C` in the server terminal to stop it. To launch it again, run the last command above; activating the virtual environment is optional.

Scanning works immediately. To generate categories and organize files, enable local AI next. Flask is the only direct Python dependency in `requirements.txt`; the Ollama client uses Python's standard library. Ollama itself is installed separately, and its Python package is not required.

### 2. Enable local AI

Install [Ollama for Windows](https://docs.ollama.com/windows), then download the default model:

```powershell
ollama pull qwen2.5:3b
```

The model download needs internet access; NeatNest does not download models automatically.

For local-only inference, quit Ollama from the Windows tray. In a separate PowerShell terminal, run the following and leave it open:

```powershell
$env:OLLAMA_HOST = "127.0.0.1:11434"
$env:OLLAMA_NO_CLOUD = "1"
ollama serve
```

If the port is already in use, quit the existing Ollama process first. See Ollama's [cloud feature controls](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features) for details.

### 3. Organize a folder

1. Paste a folder path and choose **Scan Folder**.
2. Choose **Suggest Organization** to generate categories locally.
3. Review the open **Organize Files** preview. Deselect anything you want to keep in place, or use **Select all files**.
4. Choose **Organize Selected**. NeatNest creates the needed category folders, moves your selection, and shows the results.

The selected count and folder totals update as you change the checkboxes. Scanning, generating suggestions, and editing your selection leave files unchanged. Only **Organize Selected** applies the plan.


### Undo an organization

After sorting, choose **Undo organization** on the results receipt to return successfully moved files to their original paths. NeatNest checks the original folder, category folders, and each file's identity, size, and modification time. Files that changed, disappeared, or have an occupied original path are skipped and reported individually. Existing files are never overwritten. Empty category folders are kept.

Open **Recent organizations** on the dashboard to revisit the latest 20 receipts. Receipts survive app restarts in the same browser; the browser identity lasts for 30 days of inactivity. Each completed operation permits one undo attempt, including when some files cannot be restored. Clearing browser cookies removes access to that browser's receipts.

NeatNest saves a local SQLite journal before moving files and checkpoints each result. After an interrupted sort or undo, restart the app, open the receipt, and choose **Undo organization** to check the recorded files and resume recovery. No recovery runs automatically.

### Personalize the dashboard

Select the profile icon in the top bar to edit your display name, then choose **Save preferences**. Your name is saved in this browser. Decorative animations automatically respect your operating system's reduced-motion setting.

## How it works

```mermaid
flowchart LR
    A[Choose a folder] --> B[Read-only scan]
    B --> C[Local AI categories in small batches]
    C --> D[Review paths and select files]
    D --> E{Organize Selected}
    E -->|Click| F[Revalidate files and paths]
    F -->|Safe| G[Create folders and move selection]
    F -->|Changed or blocked| H[Show error without applying the plan]
    G --> I[Show successes and any failures]

    classDef readOnly fill:#e8f4fa,stroke:#5b92b3,color:#193d59;
    classDef apply fill:#d9edf2,stroke:#276c70,color:#194b50;
    class A,B,C,D readOnly;
    class E,F,G,I apply;
```

**Your selected folder remains the boundary.** For example:

```text
Downloads/                         Downloads/
├── Report.pdf                     ├── Documents/Report.pdf
├── Screenshot.png       →         ├── Images/Screenshot.png
├── Recording.m4a                  ├── Audio/Recording.m4a
└── README                         └── README  ← left deselected
```

The seven supported categories are **Documents, Images, Videos, Audio, Archives, Code, and Miscellaneous**. Files without extensions are supported, and original filenames are preserved.

## Screenshots

These are real screenshots of the current app using generated demo files and fixed example categories. Displayed paths are anonymized; normal suggestions come from your configured local Ollama model.

### Review before moving

Each file has its own checkbox and destination. Here, six files are selected and `README` will stay in place.

![Organization preview showing six selected files, folder totals, original filenames, and category destinations](docs/screenshots/organization-preview.png)

### See what changed

The receipt lists the six completed moves. The remaining file stays visible in the refreshed scan.

![Successful organization receipt and the deselected README remaining in the original folder](docs/screenshots/organization-results.png)

## File handling and privacy

- **Local inference:** Ollama receives filenames, extensions, and short application-generated file IDs. It never receives file contents, sizes, or full folder paths. Remote endpoints, redirects, system proxies, and cloud-backed models are blocked.
- **Validated categories:** The model returns one allowed category for every requested file ID. NeatNest maps IDs back to the exact original filenames and constructs destination paths in application code. The AI never needs to repeat or rename filenames.
- **Contained moves:** Destinations stay inside the scanned folder. Unsafe filename components, traversal paths, links, and junctions are rejected.
- **No overwrites:** Existing destinations block the plan. Before applying it, NeatNest checks the selected sources and rechecks each path before moving. Windows [rename behavior](https://docs.python.org/3/library/os.html#os.rename) prevents replacement at the final move too.
- **Explicit selection:** Unselected files stay in place. No extra AI call is made when applying a plan.
- **Visible failures:** If a move fails partway through, completed moves remain completed and failures are reported individually. There is no automatic rollback. Use Undo organization to restore successful moves; an empty category folder may remain.

Automatic sorting supports **Windows**. Scans are non-recursive: subfolders and linked entries are skipped. Suggestions run sequentially in batches of at most **six files**, with a **3,500-character limit on escaped file metadata** used to split batches for long or Unicode filenames. Large folders may take longer because they require multiple local model requests.

If a batch returns malformed or incomplete category data, NeatNest retries its files individually once. Missing or unknown IDs, duplicate JSON fields, unsupported categories, and invalid JSON are rejected. If any file still fails validation, **no partial organization plan is offered**, and the error explains which validation failed. Connection and timeout failures are not retried as individual files.

Plans belong to the browser session that generated them, last for up to 30 minutes, and can be submitted only once. Restarting the app invalidates pending plans. Results and undo records persist locally; refreshing a receipt never repeats file moves. Run one app process at a time.

The journal and browser signing secret are stored in `%LOCALAPPDATA%\NeatNest\operations.sqlite3` on Windows (or the app's `instance/NeatNest/` directory if `LOCALAPPDATA` is unset). The journal contains original folder paths, filenames, file metadata, timestamps, and move/undo results; it contains no file contents and is never sent to Ollama. Receipts remain on disk until the data directory is removed. Set `NEATNEST_DATA_DIR` before launching to choose another data directory. Keep this directory in place to retain receipt access after restarts.

## Configuration

The defaults work with the setup above. To use another downloaded local model or loopback port, set these variables in the terminal that launches Flask:

```powershell
$env:NEATNEST_OLLAMA_MODEL = "qwen2.5:3b"
$env:NEATNEST_OLLAMA_URL = "http://127.0.0.1:11434"
.\.venv\Scripts\python.exe app.py
```

The endpoint must use HTTP on `localhost`, `127.0.0.1`, or `::1`. Initial model loading can take time: each generation request has a 120-second timeout, the model metadata check has a 10-second timeout, and responses over 2 MiB are rejected. Invalid responses leave the scanned file list available.

## Running tests

All test files live in **[`testing/`](testing/)**. From the project root, run:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s testing -t . -v
```

Python's default discovery also works with `python -B -m unittest`. The suite uses built-in `unittest`, Flask's test client, and automatically cleaned temporary folders inside `testing/`. It never organizes personal files, sends real filenames to Ollama, or requires a running model or Flask server.

| Test file | Coverage |
| --- | --- |
| `testing/test_app.py` | Scanning, file metadata, route errors, and safe rendering |
| `testing/test_ollama_client.py` | Local API requests, privacy, and category validation |
| `testing/test_organization.py` | Destination generation, containment, and unchanged filesystem checks |
| `testing/test_organizer.py` | Actual moves, conflicts, stale plans, browser binding, and repeat submissions |
| `testing/test_undo.py` | Persistent receipts, browser isolation, safe restore, conflicts, concurrent undo, and interrupted-operation recovery |
| `testing/test_preview.cjs` | Individual selection, select-all, live totals, and button state |

With Node.js installed, the Python suite also runs the JavaScript selection tests. Run them separately with:

```powershell
node --test testing/test_preview.cjs
```

Real symbolic-link and Windows junction checks run when permitted by the operating system; otherwise they are skipped. Mocked link checks still run. If Node.js is unavailable, the JavaScript check is skipped.

## Project layout

```text
NeatNest/
├── app.py                         # Flask routes, scans, and page rendering
├── ollama_client.py               # Local AI requests and response validation
├── journal.py                     # Persistent receipts and write-ahead move records
├── organization.py                # Read-only preview and path validation
├── organizer.py                   # Temporary plans and selected-file moves
├── requirements.txt
├── templates/                     # Dashboard and organization preview
├── static/                        # Styles, JavaScript, logo, and illustration
├── testing/                       # Python and JavaScript regression tests
├── docs/screenshots/              # README screenshots
└── README.md
```

## Troubleshooting

| What you see | What to do |
| --- | --- |
| Ollama unavailable or model missing | Start your local Ollama server and confirm the configured model is downloaded. |
| Invalid AI suggestions | NeatNest automatically retries a malformed batch as individual files. If it still fails, check the specific reason in the message and try fresh suggestions. Partial or invalid results are never applied. |
| Destination already exists | Review the existing category folder and resolve the conflict before generating a fresh plan. NeatNest will not overwrite it. |
| Plan expired or already used | Scan again and request new suggestions. Restarting clears pending plans; previous results remain in Recent organizations. |
| Undo skipped a file | Review the reason on the receipt. Changed files and occupied original paths need manual attention; completed undo attempts cannot be submitted again. |
| Interrupted organization or undo | Restart the app, open its receipt from Recent organizations, and choose Undo organization to recover recorded files. |
| File locked or access denied | Close apps using that file, check folder permissions, and generate a fresh plan to retry. |
| Zero files after sorting | This is expected if every file moved into category subfolders; the scanner lists immediate files only. |
| Old layout still visible | Refresh the page and keep only one NeatNest server running. Templates reload automatically, and CSS/JS URLs change when their files change. |
