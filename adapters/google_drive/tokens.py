"""Refresh tokens in the system password store."""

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


class SecretServiceTokens:
    """Keep tokens in the Secret Service, and in no other keyring backend."""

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
            # keyring.get_keyring() may select a plaintext or user-configured backend.
            from keyring.backends.SecretService import Keyring

            return operation(Keyring())
        except Exception:  # D-Bus, prompt and import failures share no base class.
            pass
        raise DriveError(DriveFailure.PASSWORD_STORE_UNAVAILABLE)
