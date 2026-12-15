from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import uuid
from drive_sync_config import AppConfig
import requests

from drive_sync_client import DriveAccessError, DriveFile, PublicDriveClient


REMOTE_MANIFEST_NAME = "remote_file_manifest.json"
LOCAL_MANIFEST_NAME = "local_sync_manifest.json"
MANIFEST_SCHEMA_VERSION = 3
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class ManifestError(ValueError):
    """The remote manifest is missing, invalid, or inconsistent with Drive."""


@dataclass(frozen=True)
class ComparedFile:
    drive_file: DriveFile
    metadata: dict
    status: str
    local_sha256: str | None


@dataclass
class ScanResult:
    files: list[ComparedFile]
    local_only: list[str]
    untracked_remote: list[DriveFile]
    manifest_files: list[DriveFile]
    manifest_issues: list[str]


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write_json_atomic(path: Path, payload: dict):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        for chunk in iter(lambda: file.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tracked_files(root: Path, recursive: bool):
    if not recursive:
        return (path for path in root.iterdir() if path.is_file())

    def walk():
        for current, directories, files in os.walk(root):
            directories[:] = [name for name in directories if name not in {".git", ".gdrive-sync"}]
            for name in files:
                yield Path(current) / name
    return walk()


def _safe_name(name: str) -> str:
    if not isinstance(name, str) or not name or "\\" in name:
        raise ManifestError(f"Unsafe relative file path: {name!r}")
    parts = name.split("/")
    if any(
        part in {"", ".", ".."}
        or _INVALID_FILENAME.search(part)
        or part.rstrip(". ") != part
        for part in parts
    ):
        raise ManifestError(f"Unsafe relative file path: {name!r}")
    return name


def _iso_timestamp(value, field_name: str, file_name: str) -> str:
    if not isinstance(value, str):
        raise ManifestError(f"Missing {field_name} for {file_name}.")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ManifestError(f"Invalid {field_name} for {file_name}: {value!r}") from error
    return value


def _load_remote_manifest(
    path: Path,
    listed_by_id: dict[str, DriveFile],
    manifest_id: str | None = None,
    *,
    listed_by_folder: dict[str, dict[str, DriveFile]] | None = None,
):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ManifestError(f"No se pudo leer {REMOTE_MANIFEST_NAME}: {error}") from error

    if not isinstance(payload, dict) or payload.get("schema_version") not in {1, 2, MANIFEST_SCHEMA_VERSION}:
        raise ManifestError(
            f"{REMOTE_MANIFEST_NAME} must use schema version 1, 2, or {MANIFEST_SCHEMA_VERSION}."
        )
    schema_version = payload["schema_version"]
    rows = payload.get("files")
    if not isinstance(rows, list):
        raise ManifestError(f"{REMOTE_MANIFEST_NAME} debe contener una lista 'files'.")

    entries = []
    seen_ids = set()
    seen_names = set()
    listed_by_name = {}
    for item in listed_by_id.values():
        key = item.name.casefold()
        listed_by_name.setdefault(key, []).append(item)
    for row in rows:
        if not isinstance(row, dict):
            raise ManifestError("Cada elemento de 'files' debe ser un objeto JSON.")
        drive_id = row.get("drive_id")
        name = _safe_name(row.get("name"))
        extension = row.get("extension")
        if name.casefold() in seen_names:
            raise ManifestError(f"Duplicate path in manifest: {name}.")
        seen_names.add(name.casefold())

        if drive_id is None:
            if schema_version < 2:
                raise ManifestError(f"drive_id is required for {name} in manifest version 1.")
            target_folder = row.get("drive_folder_id")
            if target_folder is not None and not isinstance(target_folder, str):
                raise ManifestError(f"Invalid drive_folder_id for {name}.")
            if target_folder and listed_by_folder is not None and target_folder not in listed_by_folder:
                raise ManifestError(f"Unknown linked Drive folder for {name}: {target_folder}.")
            candidates = (
                list((listed_by_folder or {}).get(target_folder, {}).values())
                if target_folder else listed_by_name.get(name.casefold(), [])
            )
            candidates = [item for item in candidates if item.name.casefold() == name.casefold()]
            if len(candidates) > 1:
                raise ManifestError(f"Drive contains ambiguous files named {name}; set drive_folder_id.")
            drive_file = candidates[0] if candidates else None
            if drive_file is not None:
                drive_id = drive_file.drive_id
        else:
            if not isinstance(drive_id, str) or not drive_id or drive_id == manifest_id:
                raise ManifestError(f"Invalid drive_id for {name}.")
            if drive_id in seen_ids:
                raise ManifestError(f"Duplicate drive_id in manifest: {drive_id}.")
            drive_file = listed_by_id.get(drive_id)
            target_folder = row.get("drive_folder_id")
            if target_folder is not None and not isinstance(target_folder, str):
                raise ManifestError(f"Invalid drive_folder_id for {name}.")
            if drive_file is None:
                raise ManifestError(f"{name} is in the manifest but not in the Drive folder.")
            if target_folder and listed_by_folder is not None:
                if drive_id not in listed_by_folder.get(target_folder, {}):
                    raise ManifestError(f"Drive file {drive_id} is not in linked folder {target_folder}.")
            elif not target_folder and manifest_id and drive_id == manifest_id:
                raise ManifestError(f"Invalid drive_id for {name}.")
        if drive_id is not None:
            seen_ids.add(drive_id)
        expected_extension = Path(name).suffix
        if extension != expected_extension:
            raise ManifestError(
                f"Extension incorrecta para {name}: se esperaba {expected_extension!r}."
            )

        size_bytes = row.get("size_bytes")
        if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0:
            raise ManifestError(f"size_bytes invalido para {name}.")
        sha256 = row.get("sha256")
        if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
            raise ManifestError(f"sha256 faltante o invalido para {name}.")

        entry = dict(row)
        entry.update({
            "drive_id": drive_id,
            "drive_folder_id": row.get("drive_folder_id") or (target_folder if drive_file else None),
            "name": name,
            "extension": extension,
            "size_bytes": size_bytes,
            "created_at": _iso_timestamp(row.get("created_at"), "created_at", name),
            "modified_at": _iso_timestamp(row.get("modified_at"), "modified_at", name),
            "sha256": sha256.lower(),
        })
        if drive_file is not None:
            entries.append((drive_file, entry))
    return payload, entries


def generate_remote_manifest(
    app_config: AppConfig,
    selected_names=(),
    destination_folder_id: str | None = None,
) -> Path:
    """Prepare one global manifest containing exactly the selected local files."""
    app_config.validate()
    try:
        ledger = json.loads(app_config.local_manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ManifestError(f"Could not read {LOCAL_MANIFEST_NAME}: {error}") from error
    if not isinstance(ledger, dict) or not isinstance(ledger.get("files"), list):
        raise ManifestError(f"{LOCAL_MANIFEST_NAME} does not contain a valid files list.")

    folder_ids = ledger.get("folder_ids") or [
        match.group(1)
        for url in app_config.drive_folder_urls
        if (match := re.search(r"/drive/folders/([\w-]+)", url))
    ]
    selected = {Path(name).as_posix().casefold() for name in selected_names}
    if not selected:
        raise ManifestError("Mark at least one local or remote row before preparing the manifest.")
    if destination_folder_id not in folder_ids:
        destination_folder_id = folder_ids[0] if len(folder_ids) == 1 else destination_folder_id
    if destination_folder_id is not None and destination_folder_id not in folder_ids:
        raise ManifestError("Choose a linked Drive folder as the destination for local-only files.")
    rows_by_name = {}
    local_names_found = set()
    for old in ledger["files"]:
        if not isinstance(old, dict) or not isinstance(old.get("name"), str):
            continue
        name = _safe_name(old.get("name"))
        path = app_config.tracked_path / name
        if not path.is_file():
            continue
        key = name.casefold()
        drive_ids_by_folder = old.get("drive_ids_by_folder") or {}
        if not drive_ids_by_folder and isinstance(old.get("drive_id"), str):
            linked_folder_ids = old.get("drive_folder_ids") or [old.get("drive_folder_id")]
            linked_folder_ids = [folder_id for folder_id in linked_folder_ids if folder_id]
            if not linked_folder_ids and len(folder_ids) == 1:
                linked_folder_ids = folder_ids
            drive_ids_by_folder = {folder_id: old["drive_id"] for folder_id in linked_folder_ids}
        is_selected = key in selected
        if not is_selected:
            continue
        stat = path.stat()
        row = {
            "name": name,
            "extension": path.suffix,
            "size_bytes": stat.st_size,
            "created_at": datetime.fromtimestamp(stat.st_ctime, timezone.utc)
            .isoformat(timespec="seconds").replace("+00:00", "Z"),
            "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc)
            .isoformat(timespec="seconds").replace("+00:00", "Z"),
            "sha256": _sha256(path),
        }
        existing_id = old.get("drive_id")
        source_folder = old.get("drive_folder_id")
        if not source_folder and drive_ids_by_folder:
            source_folder, existing_id = next(iter(drive_ids_by_folder.items()))
        if existing_id:
            row.update({"drive_id": existing_id})
            if source_folder:
                row["drive_folder_id"] = source_folder
        else:
            if not destination_folder_id:
                raise ManifestError("Choose a destination Drive folder for the selected local-only files.")
            row.update({"drive_id": None, "drive_folder_id": destination_folder_id})
        rows_by_name[key] = row
        local_names_found.add(key)

    missing_selected = selected - local_names_found
    if missing_selected:
        raise ManifestError(
            "Selected local file(s) could not be prepared: " + ", ".join(sorted(missing_selected))
        )
    path = app_config.state_directory / "publish" / REMOTE_MANIFEST_NAME
    _write_json_atomic(path, {"schema_version": MANIFEST_SCHEMA_VERSION, "files": list(rows_by_name.values())})
    return path


class DriveDownloader:
    """Crea un inventario local, lee el manifiesto remoto y sincroniza por SHA-256."""

    def __init__(self, app_config: AppConfig):
        app_config.validate()
        self.config = app_config
        self.config.state_directory.mkdir(parents=True, exist_ok=True)
        self.clients = []
        seen_folder_ids = set()
        for url in app_config.drive_folder_urls:
            client = PublicDriveClient(url)
            if client.folder_id in seen_folder_ids:
                client.close()
                continue
            seen_folder_ids.add(client.folder_id)
            self.clients.append(client)
        self.folder_ids = [client.folder_id for client in self.clients]
        self._client_by_id = {}
        self._folder_by_file_id: dict[str, list[str]] = {}
        self._scan_result: ScanResult | None = None
        self._ledger: dict = {}

    def close(self):
        for client in self.clients:
            client.close()

    def scan(self, *, progress=None) -> ScanResult:
        # Guarda el estado local antes de solicitar informacion a Drive.
        # Asi se conserva el inventario aunque falle la conexion remota.
        previous = self._read_local_manifest()
        self._write_local_inventory(previous)

        sources = []
        drive_files = []
        manifest_files = []
        for client in self.clients:
            files = client.list_files(recursive=self.config.recursive)
            for item in files:
                linked_folders = self._folder_by_file_id.setdefault(item.drive_id, [])
                if client.folder_id not in linked_folders:
                    linked_folders.append(client.folder_id)
            drive_files.extend(files)
            manifests = [item for item in files if item.name == REMOTE_MANIFEST_NAME]
            manifest_files.extend(manifests)
            sources.append((client, files, manifests[0] if len(manifests) == 1 else None))

        self._write_inventory(drive_files, previous, manifest_files=manifest_files)
        self._client_by_id = {}
        all_by_id = {}
        listed_by_folder = {}
        clients_by_folder = {client.folder_id: client for client, _, _ in sources}
        manifest_file_ids = {item.drive_id for item in manifest_files}
        for client, files, _ in sources:
            for item in files:
                if item.drive_id not in manifest_file_ids:
                    all_by_id.setdefault(item.drive_id, item)
                    self._client_by_id.setdefault(item.drive_id, client)
            listed_by_folder[client.folder_id] = {
                item.drive_id: item for item in files if item.drive_id not in manifest_file_ids
            }

        manifest_issues = []
        downloaded_manifests = []
        for client, files, manifest_file in sources:
            for candidate in files:
                if candidate.name != REMOTE_MANIFEST_NAME:
                    continue
                temp = tempfile.NamedTemporaryFile(
                    prefix=".remote-manifest-", suffix=".part",
                    dir=self.config.state_directory, delete=False,
                )
                temp.close()
                temp_path = Path(temp.name)
                try:
                    client.download_file(candidate, temp_path, progress=progress)
                    payload = json.loads(temp_path.read_text(encoding="utf-8"))
                    downloaded_manifests.append((client, candidate, temp_path, payload))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError, requests.RequestException, DriveAccessError) as error:
                    temp_path.unlink(missing_ok=True)
                    manifest_issues.append(
                        f"Could not read {REMOTE_MANIFEST_NAME} in Drive folder {client.folder_id}: {error}"
                    )

        global_docs = [doc for doc in downloaded_manifests if isinstance(doc[3], dict) and doc[3].get("schema_version") == 3]
        entry_sources = []
        manifest_records = []
        if global_docs:
            first_payload = global_docs[0][3]
            if any(doc[3] != first_payload for doc in global_docs[1:]):
                manifest_issues.append(
                    "Different global manifests were found across the linked Drive folders. "
                    "Keep one copy or make every copy identical."
                )
            else:
                client, manifest_file, temp_path, _ = global_docs[0]
                try:
                    _, entries = _load_remote_manifest(
                        temp_path, all_by_id, manifest_file.drive_id,
                        listed_by_folder=listed_by_folder,
                    )
                    entry_sources.extend((None, drive_file, entry) for drive_file, entry in entries)
                    _write_json_atomic(self.config.remote_manifest, first_payload)
                    manifest_records.append({
                        "folder_id": client.folder_id,
                        "drive_id": manifest_file.drive_id,
                        "name": REMOTE_MANIFEST_NAME,
                        "sha256": _sha256(temp_path),
                        "downloaded_at": _now(),
                        "global": True,
                    })
                except ManifestError as error:
                    manifest_issues.append(f"Invalid global {REMOTE_MANIFEST_NAME}: {error}")
        else:
            legacy_count = 0
            for client, manifest_file, temp_path, payload in downloaded_manifests:
                if not isinstance(payload, dict) or payload.get("schema_version") not in {1, 2}:
                    manifest_issues.append(
                        f"Unsupported manifest schema in Drive folder {client.folder_id}."
                    )
                    continue
                legacy_count += 1
                try:
                    _, entries = _load_remote_manifest(
                        temp_path, listed_by_folder.get(client.folder_id, {}), manifest_file.drive_id,
                    )
                    for drive_file, entry in entries:
                        entry["drive_folder_id"] = client.folder_id
                        entry_sources.append((client.folder_id, drive_file, entry))
                    manifest_records.append({
                        "folder_id": client.folder_id,
                        "drive_id": manifest_file.drive_id,
                        "name": REMOTE_MANIFEST_NAME,
                        "sha256": _sha256(temp_path),
                        "downloaded_at": _now(),
                        "legacy": True,
                    })
                except ManifestError as error:
                    manifest_issues.append(
                        f"Could not read legacy {REMOTE_MANIFEST_NAME} in Drive folder {client.folder_id}: {error}"
                    )
            if legacy_count:
                manifest_issues.append(
                    "Legacy per-folder manifests were read. Prepare and upload the new global manifest to migrate."
                )
            else:
                manifest_issues.append(
                    f"No global {REMOTE_MANIFEST_NAME} was found. Local files are listed; remote files are not compared."
                )

        for _, _, temp_path, _ in downloaded_manifests:
            temp_path.unlink(missing_ok=True)

        manifest_entries = []
        referenced_ids = set()
        path_owners = {}
        entries_by_path = {}
        for source_folder, drive_file, entry in entry_sources:
            folder_id = entry.get("drive_folder_id") or source_folder
            if folder_id is None:
                folder_id = next((folder for folder, items in listed_by_folder.items() if drive_file.drive_id in items), None)
            key = entry["name"].casefold()
            referenced_ids.add(drive_file.drive_id)
            entry["drive_folder_id"] = folder_id
            entry["drive_folder_ids"] = [folder_id] if folder_id else []
            entry["drive_ids_by_folder"] = {folder_id: drive_file.drive_id} if folder_id else {}
            if key in path_owners and path_owners[key] != entry["sha256"]:
                manifest_issues.append(
                    f"Two Drive folders contain different files at '{entry['name']}'. "
                    "Only the first copy was included in the scan."
                )
                continue
            path_owners[key] = entry["sha256"]
            if key not in entries_by_path:
                entries_by_path[key] = entry
                self._client_by_id[drive_file.drive_id] = clients_by_folder.get(folder_id)
                manifest_entries.append((drive_file, entry))

        untracked_remote = [
            item for item in all_by_id.values()
            if item.drive_id not in referenced_ids
        ]

        ledger = self._read_local_manifest()
        old_rows = {
            row.get("drive_id"): row
            for row in ledger.get("files", [])
            if isinstance(row, dict) and row.get("drive_id")
        }
        old_rows_by_name = {
            row["name"].casefold(): row
            for row in ledger.get("files", [])
            if isinstance(row, dict) and isinstance(row.get("name"), str)
        }
        compared = []
        current_names = set()
        for drive_file, entry in manifest_entries:
            current_names.add(entry["name"].casefold())
            local_path = self.config.tracked_path / entry["name"]
            if local_path.is_file():
                local_sha256 = _sha256(local_path)
            else:
                local_sha256 = None
            if local_sha256 is None:
                status = "missing"
            elif local_sha256 != entry["sha256"] or local_path.stat().st_size != entry["size_bytes"]:
                status = "different"
            else:
                status = "same"

            old = old_rows.get(drive_file.drive_id, {})
            entry.update({
                "downloaded_at": old.get("downloaded_at"),
                "local_sha256": local_sha256,
                "status": status,
                "checked_at": _now(),
            })
            compared.append(ComparedFile(drive_file, entry, status, local_sha256))

        local_only = []
        excluded = {
            self.config.local_manifest.name.casefold(),
            self.config.remote_manifest.name.casefold(),
        }
        for path in _tracked_files(self.config.tracked_path, self.config.recursive):
            relative = path.relative_to(self.config.tracked_path).as_posix()
            if path.is_file() and relative.casefold() not in excluded and relative.casefold() not in current_names:
                if not path.name.startswith((".remote-manifest-", ".drive-")):
                    local_only.append(relative)

        self._ledger = ledger
        local_only_names = {name.casefold() for name in local_only}
        local_only_rows = []
        for row in ledger.get("files", []):
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("name"), str)
                or row["name"].casefold() not in local_only_names
            ):
                continue
            path = self.config.tracked_path / row["name"]
            if path.is_file():
                row = {
                    **row,
                    "size_bytes": path.stat().st_size,
                    "status": "local only",
                }
                local_only_rows.append(row)
        self._ledger.update({
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "folder_ids": self.folder_ids,
            "listed_at": _now(),
            "remote_manifest": manifest_records,
            "files": [item.metadata for item in compared] + local_only_rows,
        })
        self._write_local_manifest()
        self._scan_result = ScanResult(
            compared,
            sorted(local_only),
            untracked_remote,
            manifest_files,
            manifest_issues,
        )
        return self._scan_result

    def download(self, *, selected_ids=None, overwrite=False, progress=None):
        if self._scan_result is None:
            raise RuntimeError("Primero debes ejecutar el listado y la comparacion.")

        selected_ids = None if selected_ids is None else set(selected_ids)
        downloaded = []
        failures = []
        for item in self._scan_result.files:
            should_download = (
                overwrite
                or item.drive_file.drive_id in (selected_ids or set())
                or (selected_ids is None and item.status != "same")
            )
            if not should_download:
                continue

            destination = self.config.tracked_path / item.metadata["name"]
            temporary = self.config.state_directory / f".drive-{uuid.uuid4().hex}.part"
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                size, digest = self._client_by_id[item.drive_file.drive_id].download_file(
                    item.drive_file,
                    temporary,
                    expected_size=item.metadata["size_bytes"],
                    expected_sha256=item.metadata["sha256"],
                    progress=progress,
                )
                os.replace(temporary, destination)
                item.metadata.update({
                    "downloaded_at": _now(),
                    "local_sha256": digest,
                    "status": "downloaded",
                    "size_bytes": size,
                })
                downloaded.append(item.metadata["name"])
                self._write_local_manifest()
            except (OSError, requests.RequestException, DriveAccessError) as error:
                temporary.unlink(missing_ok=True)
                failures.append((item.metadata["name"], str(error)))
                item.metadata["status"] = "error"
                self._write_local_manifest()
        return downloaded, failures

    def _read_local_manifest(self):
        if not self.config.local_manifest.is_file():
            return {}
        try:
            payload = json.loads(self.config.local_manifest.read_text(encoding="utf-8"))
            return payload if isinstance(payload, dict) else {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {}

    def _write_inventory(self, drive_files, previous, manifest_files=None):
        previous = self._read_local_manifest() or previous or {}
        old_rows = {
            row.get("drive_id"): row
            for row in previous.get("files", [])
            if isinstance(row, dict) and row.get("drive_id")
        }
        old_rows_by_name = {
            row.get("name", "").casefold(): row
            for row in previous.get("files", [])
            if isinstance(row, dict) and isinstance(row.get("name"), str)
        }
        manifest_ids = {item.drive_id for item in (manifest_files or [])}
        rows = []
        for item in drive_files:
            if item.drive_id in manifest_ids:
                continue
            old = old_rows.get(item.drive_id) or old_rows_by_name.get(item.name.casefold(), {})
            linked_folder_ids = self._folder_by_file_id.get(item.drive_id, [])
            rows.append({
                "drive_id": item.drive_id,
                "drive_folder_ids": linked_folder_ids,
                "drive_ids_by_folder": {folder_id: item.drive_id for folder_id in linked_folder_ids},
                # Keep the established local relative path for this ID. A file can
                # live under a differently named Drive subfolder.
                "name": old.get("name", item.name),
                "extension": Path(old.get("name", item.name)).suffix,
                "size_bytes": old.get("size_bytes"),
                "created_at": old.get("created_at"),
                "modified_at": old.get("modified_at"),
                "sha256": old.get("sha256"),
                "downloaded_at": old.get("downloaded_at"),
                "local_sha256": old.get("local_sha256"),
                "status": "listed",
            })
        remote_names = {row["name"].casefold() for row in rows}
        for name, old in old_rows_by_name.items():
            if name in remote_names:
                continue
            rows.append({
                **old,
                "drive_id": None,
                "status": "local only",
            })
        _write_json_atomic(self.config.local_manifest, {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "folder_ids": self.folder_ids,
            "listed_at": _now(),
            "remote_manifest": [
                {
                    "folder_id": self._folder_by_file_id.get(item.drive_id),
                    "drive_id": item.drive_id,
                    "name": REMOTE_MANIFEST_NAME,
                    "downloaded_at": None,
                }
                for item in (manifest_files or [])
            ],
            "files": rows,
        })

    def _write_local_inventory(self, previous):
        """Guarda los archivos existentes en data/ antes de contactar con Drive."""
        previous_rows = {
            row.get("name", "").casefold(): row
            for row in previous.get("files", [])
            if isinstance(row, dict) and isinstance(row.get("name"), str)
        }
        excluded = {
            self.config.local_manifest.name.casefold(),
            self.config.remote_manifest.name.casefold(),
        }
        rows = []
        inventory_paths = _tracked_files(self.config.tracked_path, self.config.recursive)
        for path in sorted(inventory_paths, key=lambda item: item.as_posix().casefold()):
            relative = path.relative_to(self.config.tracked_path).as_posix()
            if not path.is_file() or relative.casefold() in excluded:
                continue
            if path.name.startswith((".remote-manifest-", ".drive-")):
                continue
            old = previous_rows.get(relative.casefold(), {})
            rows.append({
                "drive_id": old.get("drive_id"),
                "drive_folder_ids": old.get("drive_folder_ids") or ([old["drive_folder_id"]] if old.get("drive_folder_id") else []),
                "drive_ids_by_folder": old.get("drive_ids_by_folder", {}),
                "name": relative,
                "extension": path.suffix,
                "size_bytes": path.stat().st_size,
                "created_at": old.get("created_at"),
                "modified_at": old.get("modified_at"),
                "sha256": old.get("sha256"),
                "downloaded_at": old.get("downloaded_at"),
                "local_sha256": _sha256(path),
                "status": "local",
            })
        _write_json_atomic(self.config.local_manifest, {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "folder_ids": self.folder_ids,
            "listed_at": _now(),
            "remote_manifest": [],
            "files": rows,
        })

    def _write_local_manifest(self):
        _write_json_atomic(self.config.local_manifest, self._ledger)
