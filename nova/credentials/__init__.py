"""Credenciales: Bitwarden CLI opcional, caché solo en RAM, nunca texto plano."""

from nova.credentials.vault import (
    CredentialVault, get_vault, Credential, CredentialNotFound,
)

__all__ = ["CredentialVault", "get_vault", "Credential", "CredentialNotFound"]
