from dataclasses import dataclass


@dataclass(frozen=True)
class AccountSetting:
    key: str
    title: str
    account_number: str
    household_id: str | None = None
    account_id: str | None = None


@dataclass(frozen=True)
class AccountUpdate:
    key: str
    account_number: str
