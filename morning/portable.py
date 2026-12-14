"""Password-protected settings transfer for a self-contained Windows executable."""
import base64
import json
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile
import zlib

import yaml
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .runtime import (
    read_gemini_key, read_google_credentials, read_login_credentials,
    resources, user_root,
)


AAD = b"MRA:portable-settings:v1"
ROUNDS = 600000
SITES = ("playauto", "bomnal", "mitchu")


def protect(value, purpose):
    import win32crypt
    return win32crypt.CryptProtectData(value, None, purpose, None, None, 1)


def unprotect(value, purpose):
    import win32crypt
    return win32crypt.CryptUnprotectData(value, purpose, None, None, 1)[1]


def write_atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(value)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def read_transfer_password():
    path = user_root() / "auth" / "transfer-password.dpapi"
    if not path.exists():
        return ""
    return unprotect(path.read_bytes(), AAD).decode("utf-8")


def encrypt_bundle(payload, password):
    salt, nonce = secrets.token_bytes(32), secrets.token_bytes(12)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ROUNDS).derive(
        password.encode("utf-8"))
    data = zlib.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    ciphertext = AESGCM(key).encrypt(nonce, data, AAD)
    return json.dumps({"version": 1, "salt": base64.b64encode(salt).decode(),
                       "nonce": base64.b64encode(nonce).decode(),
                       "ciphertext": base64.b64encode(ciphertext).decode()}).encode()


def decrypt_bundle(data, password):
    envelope = json.loads(data)
    if envelope.get("version") != 1 or len(data) > 32 * 1024 * 1024:
        raise ValueError("Invalid settings bundle")
    salt = base64.b64decode(envelope["salt"], validate=True)
    nonce = base64.b64decode(envelope["nonce"], validate=True)
    if len(salt) != 32 or len(nonce) != 12:
        raise ValueError("Invalid encryption metadata")
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ROUNDS).derive(
        password.encode("utf-8"))
    plaintext = AESGCM(key).decrypt(nonce, base64.b64decode(envelope["ciphertext"], validate=True), AAD)
    payload = json.loads(zlib.decompress(plaintext))
    if not isinstance(payload.get("settings"), dict):
        raise ValueError("Invalid settings")
    return payload


def export_bundle(output, channel="chromium"):
    root = user_root()
    settings = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8-sig"))
    credential = Path(settings.get("google", {}).get("credentials_path", ""))
    if not credential.is_absolute():
        credential = root / credential
    payload = {"settings": settings, "accounts": {}, "sessions": {}}
    if credential.is_file():
        payload["google"] = read_google_credentials(credential)
    payload["gemini"] = read_gemini_key()
    for site in SITES:
        value = read_login_credentials(site)
        if value:
            payload["accounts"][site] = value
        session = root / "auth" / f"{site}.dpapi"
        if session.exists():
            payload["sessions"][site] = json.loads(unprotect(
                session.read_bytes(), f"MorningRoutineAutomation:{site}".encode()))
        # The packaged Chromium supports first-run use without a Chrome install.
        settings.setdefault("browser", {}).setdefault(site, {})["channel"] = channel
    settings.setdefault("google", {})["credentials_path"] = ""
    password = read_transfer_password() or secrets.token_urlsafe(24)
    write_atomic(root / "auth" / "transfer-password.dpapi", protect(password.encode(), AAD))
    write_atomic(Path(output), encrypt_bundle(payload, password))
    return {"google": "google" in payload, "accounts": list(payload["accounts"]),
            "sessions": list(payload["sessions"]), "gemini": bool(payload["gemini"])}


def import_bundle(payload):
    root = user_root()
    if (root / "config.yaml").exists():
        raise ValueError("Settings already exist")
    settings = payload["settings"]
    files = {}
    if payload.get("google"):
        files["google.dpapi"] = protect(json.dumps(payload["google"]).encode(), b"MorningRoutineAutomation:google")
        settings.setdefault("google", {})["credentials_path"] = str(root / "auth" / "google.dpapi")
    if payload.get("gemini"):
        files["gemini.dpapi"] = protect(payload["gemini"].encode(), b"MorningRoutineAutomation:gemini")
    for site in SITES:
        if site in payload.get("accounts", {}):
            account = payload["accounts"][site]
            if not account.get("username") or not account.get("password"):
                raise ValueError("Invalid saved account")
            files[f"{site}-login.dpapi"] = protect(json.dumps(account).encode(),
                                                     f"MorningRoutineAutomation:login:{site}".encode())
        if site in payload.get("sessions", {}):
            files[f"{site}.dpapi"] = protect(json.dumps(payload["sessions"][site]).encode(),
                                               f"MorningRoutineAutomation:{site}".encode())
    for name, value in files.items():
        write_atomic(root / "auth" / name, value)
    # Commit settings last so a failed import can be retried on the next launch.
    write_atomic(root / "config.yaml", yaml.safe_dump(settings, allow_unicode=True, sort_keys=False).encode())


def first_run_import():
    bundle = resources() / "portable-settings.enc"
    if not bundle.exists() or (user_root() / "config.yaml").exists():
        return True
    from PySide6.QtWidgets import QApplication, QInputDialog, QLineEdit, QMessageBox
    from .state import RunState
    app = QApplication.instance() or QApplication([])
    while True:
        password, accepted = QInputDialog.getText(
            None, "MRA · 새 PC 설정",
            "이 EXE에 암호화된 계정·인증 정보가 포함돼 있습니다.\n기존 PC에서 확인한 이전용 암호를 입력하세요.",
            QLineEdit.EchoMode.Password)
        if not accepted:
            return False
        try:
            payload = decrypt_bundle(bundle.read_bytes(), password)
        except Exception:
            QMessageBox.warning(None, "암호 확인", "이전용 암호가 다르거나 파일을 읽지 못했습니다.")
            continue
        try:
            with RunState(user_root()):
                import_bundle(payload)
        except Exception:
            QMessageBox.warning(None, "설정 이전 실패", "설정을 등록하지 못했습니다. 다른 MRA를 닫고 다시 실행해 주세요.")
            return False
        return True
