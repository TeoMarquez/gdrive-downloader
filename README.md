# Drive Sync

Drive Sync is a small desktop application for comparing a local project folder with one or more **public** Google Drive folders. Run a scan when you want to compare; the app does not watch files in real time.

## What it does

- Saves a per-repository setup in `.gdrive-sync/config.json` the first time it runs.
- Lets you choose the repository, the folder to track, one or more public Drive folder links, and whether to include subfolders.
- Compares file contents using SHA-256 signatures and downloads selected files from Drive.
- Stores its local comparison ledger and a cached copy of the remote manifest in `.gdrive-sync/`.
- Prepares one global remote manifest containing exactly the marked files.

The app searches all linked Drive folders for one global `remote_file_manifest.json`. Upload it to the root of any linked folder; identical copies are accepted. Entries use `drive_id` to identify remote files across all linked folders, plus `drive_folder_id` to scope pending files before they have a Drive ID. If no global manifest exists, legacy per-folder manifests are read for migration and a warning is shown. If no usable manifest exists, a scan still shows local files while unmanifested remote files remain out of the table. Drive access is read-only and public-link based; this app does not upload files or authenticate to private Drive folders.

Mark the rows you want included, then choose **Prepare remote manifest**. The generated global manifest contains only marked rows. **Check all** marks every row; **Toggle local** and **Toggle remote** quickly mark or unmark each group. The manifest records selected local files' SHA-256 signatures, so make sure the corresponding Drive files contain those exact bytes before uploading the manifest. When selected rows need a new remote link, choose one linked Drive folder as their destination and upload pending data files there. The next scan resolves pending rows by path within their assigned destination folder. Conflicting different files at the same local path are reported instead of silently combined.

## Run from source with uv

Install [uv](https://docs.astral.sh/uv/), then from this repository:

```powershell
uv sync
uv run drive-sync
```

The first launch opens setup. Enter one public Drive folder URL per line. Later launches reuse the repository's `.gdrive-sync/config.json` settings. You can edit that JSON or remove it to run setup again.

For development dependencies, including PyInstaller:

```powershell
uv sync --group dev
uv run pyinstaller --onefile --windowed --name DriveSync app.py
```

The executable is written to `dist/`. Executables must be built separately for each operating system; GitHub Actions builds Windows, macOS, and Linux artifacts.

## Remote manifest format

Place one `remote_file_manifest.json` in the root of any selected Drive folder. Its files list can reference items from every linked folder:

```json
{
  "schema_version": 3,
  "files": [
    {
      "drive_id": "GOOGLE_DRIVE_FILE_ID",
      "drive_folder_id": "LINKED_DRIVE_FOLDER_ID",
      "name": "reports/summary.csv",
      "extension": ".csv",
      "size_bytes": 1234,
      "created_at": "2026-01-01T00:00:00Z",
      "modified_at": "2026-01-01T00:00:00Z",
      "sha256": "64_HEXADECIMAL_CHARACTERS"
    }
  ]
}
```

`name` is the relative path inside the tracked local folder, using `/` separators. A non-null `drive_id` identifies the remote file even if it is nested under a differently named Drive subfolder. A pending entry has `drive_id: null` and a `drive_folder_id`; after the data file is manually uploaded to that folder, the next scan resolves the ID by matching its relative path.

Manifests from schema versions 1 and 2 are still read for migration. Generate a schema version 3 manifest from the marked rows and upload it to any linked folder to switch to the global format.
