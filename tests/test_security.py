"""Tests for CredentialManager and archive encryption."""

from pathlib import Path

from app.core.security import (
    CredentialManager,
    decrypt_directory_archive,
    encrypt_directory_archive,
)


def test_archive_encryption_roundtrip(tmp_path: Path) -> None:
    src = tmp_path / "export_src"
    src.mkdir()
    (src / "sample.json").write_text('{"member_id": "APC-001"}', encoding="utf-8")

    enc_file = tmp_path / "export.enc"
    encrypt_directory_archive(src, enc_file, "StrongPass123!")
    assert enc_file.exists()

    dest = tmp_path / "decrypted"
    decrypt_directory_archive(enc_file, dest, "StrongPass123!")
    assert (dest / "sample.json").read_text(encoding="utf-8") == '{"member_id": "APC-001"}'


def test_credential_manager_fallback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("app.core.security.get_default_data_dir", lambda: tmp_path)
    cm = CredentialManager(service_name="APC_Test_Service_Nonexistent")
    # Even if keyring works or falls back, save/get/delete must roundtrip cleanly
    cm.save_password("admin@example.com", "SecretPass!99")
    assert cm.get_password("admin@example.com") == "SecretPass!99"
    cm.delete_password("admin@example.com")
    assert cm.get_password("admin@example.com") is None
