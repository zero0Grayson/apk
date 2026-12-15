import json
import logging
import os
import re
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional

APP_NAME = "APKAutoBuilder"
SERVICE_NAME = "APK-Auto-Builder"

_TOKEN_RE = re.compile(
    r"(gh[pousr]_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{10,}|Bearer\s+[A-Za-z0-9._-]+)"
)


def mask_secrets(text: str) -> str:
    if not text:
        return ""
    return _TOKEN_RE.sub(lambda m: m.group(0)[:6] + "***", str(text))


def get_app_data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        root = Path(base) / APP_NAME if base else Path.home() / f".{APP_NAME.lower()}"
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        root = Path(xdg) / APP_NAME if xdg else Path.home() / ".config" / APP_NAME
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_logs_dir() -> Path:
    d = get_app_data_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_default_output_dir() -> Path:
    d = Path.home() / "Downloads" / "APK自动工坊"
    d.mkdir(parents=True, exist_ok=True)
    return d


def setup_logging() -> logging.Logger:
    logger = logging.getLogger(APP_NAME)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    log_file = get_logs_dir() / "app.log"
    handler = RotatingFileHandler(
        log_file, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8"
    )
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    handler.setFormatter(fmt)

    class SecretMaskFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            record.msg = mask_secrets(str(record.msg))
            if record.args:
                if isinstance(record.args, tuple):
                    record.args = tuple(mask_secrets(str(a)) for a in record.args)
                elif isinstance(record.args, dict):
                    record.args = {
                        k: mask_secrets(str(v)) for k, v in record.args.items()
                    }
            return True

    handler.addFilter(SecretMaskFilter())
    logger.addHandler(handler)
    return logger


class CredentialStore:
    """Stores GitHub token strictly in OS credential manager (never in JSON/logs)."""

    @staticmethod
    def get_token() -> Optional[str]:
        try:
            import keyring

            val = keyring.get_password(SERVICE_NAME, "github_token")
            return val.strip() if val else None
        except Exception:
            return None

    @staticmethod
    def set_token(token: str) -> None:
        import keyring

        keyring.set_password(SERVICE_NAME, "github_token", token.strip())

    @staticmethod
    def clear_token() -> None:
        try:
            import keyring

            keyring.delete_password(SERVICE_NAME, "github_token")
        except Exception:
            pass


class AppConfig:
    """Persists non-secret preferences and per-repo APK download history."""

    def __init__(self, path: Optional[Path] = None):
        self.path = path or (get_app_data_dir() / "config.json")
        self.data: Dict[str, Any] = self._default_data()
        self.load()

    def _default_data(self) -> Dict[str, Any]:
        return {
            "output_dir": str(get_default_output_dir()),
            "auto_download": True,
            "auto_connect": True,
            "oauth_client_id": "",
            "poll_idle_sec": 30,
            "poll_active_sec": 10,
            "manual_repos": [],
            "downloaded_runs": {},  # {full_name: [run_id, ...]}
            "download_history": [],  # list of dicts (newest first, max 200)
            "repo_overrides": {},  # {full_name: {"project_type": ..., "working_dir": ..., ...}}
        }

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                defaults = self._default_data()
                defaults.update(raw)
                # Ensure sensitive keys can never accidentally persist here
                for forbidden in ("token", "github_token", "password", "keystore_password"):
                    defaults.pop(forbidden, None)
                self.data = defaults
        except Exception:
            self.data = self._default_data()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        tmp.replace(self.path)

    @property
    def output_dir(self) -> str:
        val = self.data.get("output_dir") or str(get_default_output_dir())
        return val

    @output_dir.setter
    def output_dir(self, value: str) -> None:
        self.data["output_dir"] = value
        self.save()

    @property
    def auto_download(self) -> bool:
        return bool(self.data.get("auto_download", True))

    @auto_download.setter
    def auto_download(self, value: bool) -> None:
        self.data["auto_download"] = bool(value)
        self.save()

    @property
    def auto_connect(self) -> bool:
        return bool(self.data.get("auto_connect", True))

    @auto_connect.setter
    def auto_connect(self, value: bool) -> None:
        self.data["auto_connect"] = bool(value)
        self.save()

    @property
    def oauth_client_id(self) -> str:
        return str(self.data.get("oauth_client_id") or "").strip()

    @oauth_client_id.setter
    def oauth_client_id(self, value: str) -> None:
        self.data["oauth_client_id"] = value.strip()
        self.save()

    def get_manual_repos(self) -> List[str]:
        return list(self.data.get("manual_repos") or [])

    def add_manual_repo(self, full_name: str) -> None:
        repos = self.get_manual_repos()
        if full_name not in repos:
            repos.append(full_name)
            self.data["manual_repos"] = repos
            self.save()

    def remove_manual_repo(self, full_name: str) -> None:
        repos = [r for r in self.get_manual_repos() if r != full_name]
        self.data["manual_repos"] = repos
        self.save()

    def is_run_downloaded(self, full_name: str, run_id: int) -> bool:
        runs = self.data.get("downloaded_runs", {}).get(full_name, [])
        return int(run_id) in [int(x) for x in runs]

    def mark_run_downloaded(self, full_name: str, run_id: int) -> None:
        mapping = self.data.setdefault("downloaded_runs", {})
        runs = [int(x) for x in mapping.get(full_name, [])]
        if int(run_id) not in runs:
            runs.append(int(run_id))
            mapping[full_name] = runs[-100:]
            self.save()

    def add_download_record(self, record: Dict[str, Any]) -> None:
        history = list(self.data.get("download_history") or [])
        record_copy = dict(record)
        record_copy.setdefault("downloaded_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        history.insert(0, record_copy)
        self.data["download_history"] = history[:200]
        self.save()

    def get_download_history(self, full_name: Optional[str] = None) -> List[Dict[str, Any]]:
        history = list(self.data.get("download_history") or [])
        if full_name:
            return [h for h in history if h.get("repo") == full_name]
        return history

    def get_repo_override(self, full_name: str) -> Dict[str, Any]:
        return dict(self.data.get("repo_overrides", {}).get(full_name, {}))

    def set_repo_override(self, full_name: str, override: Dict[str, Any]) -> None:
        overrides = self.data.setdefault("repo_overrides", {})
        overrides[full_name] = dict(override)
        self.save()
