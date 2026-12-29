"""Encrypted Office files: detection and the optional msoffcrypto package."""

from __future__ import annotations

from typing import Any


def may_be_encrypted(path: str) -> bool:
    """Whether the workbook could be encrypted, without any extra package.

    A plain ``.xlsx`` is a ZIP archive. Encryption wraps it in an OLE
    container, so a file that starts like a ZIP archive needs no decryption.
    """
    with open(path, "rb") as stream:
        return stream.read(2) != b"PK"


def load_msoffcrypto() -> Any | None:
    """Return the msoffcrypto module, installing it on first use, or None."""
    try:
        import msoffcrypto
    except ImportError:
        from .._pip_auto import install_with_status

        if not install_with_status("msoffcrypto-tool", "msoffcrypto"):
            return None
        import msoffcrypto
    return msoffcrypto
