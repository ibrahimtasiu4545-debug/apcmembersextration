"""Secure credential storage (Windows Credential Manager via keyring + encrypted fallback)
and optional output archive encryption.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import zipfile
from pathlib import Path
from typing import Optional

import keyring
from cryptography.fernet import Fernet, InvalidToken

from app.config.constants import KEYRING_SERVICE_NAME
from app.config.settings import get_default_data_dir
from app.core.exceptions import SecurityError

logger = logging.getLogger("apc_system.security")


class CredentialManager:
    """Manages portal credentials securely without ever storing plaintext passwords in config or logs."""

    def __init__(self, service_name: str = KEYRING_SERVICE_NAME) -> None:
        self._service_name = service_name
        self._fallback_file = get_default_data_dir() / ".cred.enc"
        self._key_file = get_default_data_dir() / ".cred.key"

    def _get_or_create_fernet(self) -> Fernet:
        if self._key_file.exists():
            key = self._key_file.read_bytes()
        else:
            key = Fernet.generate_key()
            self._key_file.write_bytes(key)
        return Fernet(key)

    def save_password(self, username: str, password: str) -> None:
        """Save password to OS keyring, with encrypted local fallback if keyring is unavailable."""
        if not username:
            raise SecurityError("Username must not be empty when saving credentials.")
        try:
            keyring.set_password(self._service_name, username, password)
            logger.info("Credentials saved to OS secure credential store for user '%s'.", username)
            return
        except Exception as exc:
            logger.warning("Keyring unavailable (%s); using encrypted local store.", type(exc).__name__)

        try:
            fernet = self._get_or_create_fernet()
            token = fernet.encrypt(f"{username}\n{password}".encode("utf-8"))
            self._fallback_file.write_bytes(token)
        except Exception as exc:
            raise SecurityError(f"Failed to securely store credentials: {exc}") from exc

    def get_password(self, username: str) -> Optional[str]:
        """Retrieve password from OS keyring or encrypted fallback."""
        if not username:
            return None
        try:
            secret = keyring.get_password(self._service_name, username)
            if secret is not None:
                return secret
        except Exception as exc:
            logger.warning("Keyring read failed (%s); checking encrypted local store.", type(exc).__name__)

        if self._fallback_file.exists():
            try:
                fernet = self._get_or_create_fernet()
                decrypted = fernet.decrypt(self._fallback_file.read_bytes()).decode("utf-8")
                stored_user, stored_pass = decrypted.split("\n", 1)
                if stored_user == username:
                    return stored_pass
            except (InvalidToken, ValueError, OSError):
                return None
        return None

    def delete_password(self, username: str) -> None:
        """Remove stored credentials for a username."""
        if not username:
            return
        try:
            keyring.delete_password(self._service_name, username)
        except Exception:
            pass
        if self._fallback_file.exists():
            try:
                self._fallback_file.unlink()
            except OSError:
                pass


def derive_fernet_key(passphrase: str, salt: bytes) -> bytes:
    """Derive a Fernet-compatible key from an administrator passphrase."""
    dk = hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, 200_000, dklen=32)
    return base64.urlsafe_b64encode(dk)


def encrypt_directory_archive(source_dir: Path, output_enc_path: Path, passphrase: str) -> Path:
    """Zip and encrypt an export directory using AES-based Fernet encryption."""
    if not passphrase:
        raise SecurityError("A passphrase is required to encrypt export archives.")
    temp_zip = output_enc_path.with_suffix(".tmp.zip")
    try:
        with zipfile.ZipFile(temp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for file_path in source_dir.rglob("*"):
                if file_path.is_file():
                    zf.write(file_path, file_path.relative_to(source_dir))
        salt = os.urandom(16)
        key = derive_fernet_key(passphrase, salt)
        fernet = Fernet(key)
        encrypted_bytes = fernet.encrypt(temp_zip.read_bytes())
        output_enc_path.write_bytes(salt + encrypted_bytes)
        return output_enc_path
    finally:
        if temp_zip.exists():
            temp_zip.unlink()


def decrypt_directory_archive(enc_path: Path, dest_dir: Path, passphrase: str) -> Path:
    """Decrypt an encrypted export archive into dest_dir."""
    raw = enc_path.read_bytes()
    if len(raw) < 17:
        raise SecurityError("Encrypted archive is corrupted or invalid.")
    salt, token = raw[:16], raw[16:]
    key = derive_fernet_key(passphrase, salt)
    fernet = Fernet(key)
    try:
        zip_bytes = fernet.decrypt(token)
    except InvalidToken as exc:
        raise SecurityError("Invalid passphrase or corrupted archive.") from exc

    temp_zip = enc_path.with_suffix(".dec.zip")
    try:
        temp_zip.write_bytes(zip_bytes)
        dest_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(temp_zip, "r") as zf:
            zf.extractall(dest_dir)
        return dest_dir
    finally:
        if temp_zip.exists():
            temp_zip.unlink()
