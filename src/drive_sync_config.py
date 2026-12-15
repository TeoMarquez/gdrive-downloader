"""Per repository settings for a configured Drive download."""

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


STATE_DIRECTORY = ".gdrive-sync"


@dataclass
class AppConfig:
    repository_path: str
    tracked_folder: str
    drive_folder_urls: list[str]
    recursive: bool = False

    @property
    def repository(self) -> Path:
        return Path(self.repository_path).expanduser().resolve()

    @property
    def tracked_path(self) -> Path:
        path = Path(self.tracked_folder).expanduser()
        return (self.repository / path).resolve() if not path.is_absolute() else path.resolve()

    @property
    def state_directory(self) -> Path:
        return self.repository / STATE_DIRECTORY

    @property
    def local_manifest(self) -> Path:
        return self.state_directory / "local_sync_manifest.json"

    @property
    def remote_manifest(self) -> Path:
        return self.state_directory / "remote_file_manifest.json"

    def validate(self) -> None:
        if not self.repository.is_dir():
            raise ValueError("The selected repository folder does not exist.")
        if not self.tracked_path.is_dir():
            raise ValueError("The selected folder to track does not exist.")
        if self.repository not in self.tracked_path.parents and self.tracked_path != self.repository:
            raise ValueError("The tracked folder must be inside the selected repository.")
        if self.state_directory == self.tracked_path or self.state_directory in self.tracked_path.parents:
            raise ValueError("The app state folder cannot be selected for tracking.")
        if not isinstance(self.drive_folder_urls, list) or any(
            not isinstance(url, str) for url in self.drive_folder_urls
        ):
            raise ValueError("Drive folder links must be a list of URLs.")
        if not self.drive_folder_urls or not any(url.strip() for url in self.drive_folder_urls):
            raise ValueError("Enter at least one public Google Drive folder link.")
        self.drive_folder_urls = list(dict.fromkeys(url.strip() for url in self.drive_folder_urls if url.strip()))
        for url in self.drive_folder_urls:
            parsed = urlsplit(url)
            if (
                parsed.hostname != "drive.google.com"
                or re.search(r"/drive/folders/[\w-]+(?:/|$)", parsed.path) is None
            ):
                raise ValueError(f"Not a Google Drive folder link: {url}")


def config_path(repository: Path) -> Path:
    return Path(repository).expanduser().resolve() / STATE_DIRECTORY / "config.json"


def load_config(repository: Path) -> AppConfig | None:
    path = config_path(repository)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if "drive_folder_url" in data and "drive_folder_urls" not in data:
            data["drive_folder_urls"] = [data.pop("drive_folder_url")]
        data["repository_path"] = str(Path(repository).expanduser().resolve())
        config = AppConfig(**data)
        config.validate()
        return config
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError) as error:
        raise ValueError(f"Could not read {path.name}: {error}") from error


def save_config(config: AppConfig) -> Path:
    config.validate()
    path = config_path(config.repository)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    values = asdict(config)
    values["repository_path"] = "."
    temporary.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    return path
