import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

import yaml

from .core import RoutineError


VERSION = "1.2.1"


def user_root():
    override = os.environ.get("MORNING_ROUTINE_HOME")
    if override:
        return Path(override).resolve()
    return Path(os.environ["LOCALAPPDATA"]) / "MorningRoutineAutomation"


def resources():
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def gemini_key_path():
    return user_root() / "auth" / "gemini.dpapi"


def read_gemini_key():
    import win32crypt

    path = gemini_key_path()
    if not path.exists():
        return ""
    _, payload = win32crypt.CryptUnprotectData(
        path.read_bytes(), b"MorningRoutineAutomation:gemini", None, None, 1)
    return payload.decode("utf-8")


def save_gemini_key(key):
    import win32crypt

    path = gemini_key_path()
    if not key:
        path.unlink(missing_ok=True)
        return
    payload = win32crypt.CryptProtectData(
        key.encode("utf-8"), None, b"MorningRoutineAutomation:gemini", None, None, 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def login_credentials_path(site):
    if site not in {"playauto", "bomnal", "mitchu"}:
        raise ValueError("Unknown account")
    return user_root() / "auth" / f"{site}-login.dpapi"


def read_login_credentials(site):
    import win32crypt

    path = login_credentials_path(site)
    if not path.exists():
        return None
    _, payload = win32crypt.CryptUnprotectData(
        path.read_bytes(), f"MorningRoutineAutomation:login:{site}".encode(), None, None, 1)
    return json.loads(payload)


def save_login_credentials(site, username, password):
    import win32crypt

    path = login_credentials_path(site)
    if not username and not password:
        path.unlink(missing_ok=True)
        return
    if not username.strip() or not password:
        raise ValueError("Both ID and password required")
    payload = win32crypt.CryptProtectData(
        json.dumps({"username": username.strip(), "password": password}).encode(),
        None, f"MorningRoutineAutomation:login:{site}".encode(), None, None, 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def default_config():
    if getattr(sys, "frozen", False) or os.environ.get("MORNING_ROUTINE_HOME"):
        return user_root() / "config.yaml"
    return Path.cwd() / "config.yaml"


def ensure_config():
    path = default_config()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        source = resources() / "config.example.yaml"
        path.write_text(source.read_text(encoding="utf-8-sig"), encoding="utf-8")
    return path


def read_google_credentials(path):
    import win32crypt

    path = Path(path)
    if path.suffix == ".dpapi":
        _, payload = win32crypt.CryptUnprotectData(
            path.read_bytes(), b"MorningRoutineAutomation:google", None, None, 1)
        return json.loads(payload)
    return json.loads(path.read_text(encoding="utf-8-sig"))


def import_google_credentials(source):
    import win32crypt

    value = json.loads(Path(source).read_text(encoding="utf-8-sig"))
    if value.get("type") not in {"service_account", "authorized_user"}:
        raise RoutineError("GOOGLE_CREDENTIAL_TYPE_INVALID")
    if value["type"] == "service_account" and not all(
        value.get(key) for key in ("private_key", "client_email", "token_uri")
    ):
        raise RoutineError("GOOGLE_CREDENTIALS_INVALID")
    target = user_root() / "auth" / "google.dpapi"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = win32crypt.CryptProtectData(
        json.dumps(value).encode(), None, b"MorningRoutineAutomation:google", None, None, 1)
    temporary = target.with_suffix(".tmp")
    temporary.write_bytes(payload)
    temporary.replace(target)
    return target


def validate_settings(settings, config_path):
    from .core import SHEETS

    google = settings.get("google", {})
    spreadsheet = google.get("spreadsheet_id")
    credential = Path(google.get("credentials_path", "")).expanduser()
    if not credential.is_absolute():
        credential = config_path.resolve().parent / credential
    if not isinstance(spreadsheet, str) or not spreadsheet.strip():
        raise RoutineError("SPREADSHEET_ID_REQUIRED")
    if not credential.is_file():
        raise RoutineError("GOOGLE_CREDENTIALS_FILE_REQUIRED")
    sheets = {**SHEETS, **google.get("sheets", {})}
    if (set(sheets) != set(SHEETS) or
            any(not isinstance(name, str) or not name.strip() for name in sheets.values()) or
            len(set(sheets.values())) != len(SHEETS)):
        raise RoutineError("CONFIG_INVALID")
    return spreadsheet, credential, sheets


def save_settings(path, settings):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(yaml.safe_dump(settings, allow_unicode=True, sort_keys=False),
                         encoding="utf-8")
    temporary.replace(path)
