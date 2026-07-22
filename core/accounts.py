from dataclasses import dataclass


@dataclass(frozen=True)
class AccountSetting:
    key: str
    title: str
    account_number: str


@dataclass(frozen=True)
class AccountUpdate:
    key: str
    account_number: str
