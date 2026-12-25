"""Refresh tokens in the system password store."""

import sys
from collections.abc import Callable
from typing import Protocol

from application.drive_copies import DriveError, DriveFailure
from paths import APP_ID

_SERVICE = f"{APP_ID}.google-drive"


class TokenStore(Protocol):
    """Tokens by workspace id; an unusable store raises PASSWORD_STORE_UNAVAILABLE."""

    def read(self, workspace: str) -> str | None: ...
    def save(self, workspace: str, token: str) -> None: ...
    def delete(self, workspace: str) -> None: ...


def _system_keyring():
    # keyring.get_keyring() may select a plaintext or user-configured backend.
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring

        return WinVaultKeyring()
    from keyring.backends.SecretService import Keyring

    return Keyring()


class SystemPasswordTokens:
    """Keep tokens in Windows Credential Manager or the Secret Service, and nowhere else."""

    def read(self, workspace: str) -> str | None:
        return self._use(lambda keyring: keyring.get_password(_SERVICE, workspace))

    def save(self, workspace: str, token: str) -> None:
        self._use(lambda keyring: keyring.set_password(_SERVICE, workspace, token))

    def delete(self, workspace: str) -> None:
        def delete(keyring) -> None:
            if keyring.get_password(_SERVICE, workspace) is not None:
                keyring.delete_password(_SERVICE, workspace)

        self._use(delete)

    @staticmethod
    def _use[Result](operation: Callable[..., Result]) -> Result:
        try:
            return operation(_system_keyring())
        except Exception:  # Platform, prompt and import failures share no base class.
            pass
        raise DriveError(DriveFailure.PASSWORD_STORE_UNAVAILABLE)
