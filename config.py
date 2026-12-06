"""Plugin configuration read from the store ``extra_settings`` (SRP: parsing only, no I/O)."""

from dataclasses import dataclass
from typing import Any, Mapping

from app.core.security import decrypt_field

CLIENT_KEY_KEY = "kaufland_api_key"        # "api_key" in the name: stored encrypted
SECRET_KEY_KEY = "kaufland_api_secret"     # "secret" in the name: stored encrypted
STOREFRONT_KEY = "kaufland_storefront"
AUTO_IMPORT_KEY = "kaufland_auto_import"
DEFAULT_CARRIER_KEY = "kaufland_default_carrier"

STOREFRONTS = ("de", "sk", "cz", "pl", "fr", "it")
DEFAULT_STOREFRONT = "de"


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


@dataclass(frozen=True)
class KauflandConfig:
    client_key: str = ""
    secret_key: str = ""
    storefront: str = DEFAULT_STOREFRONT
    auto_import: bool = False      # let the core's scheduler poll Kaufland
    default_carrier: str = ""      # carrier code used to confirm a shipment when the order's carrier is unknown

    @property
    def configured(self) -> bool:
        return bool(self.client_key and self.secret_key)

    @classmethod
    def from_settings(cls, extra: Mapping[str, Any]) -> "KauflandConfig":
        storefront = _text(extra.get(STOREFRONT_KEY)).lower()
        return cls(
            client_key=(decrypt_field(extra.get(CLIENT_KEY_KEY, "")) or "").strip(),
            secret_key=(decrypt_field(extra.get(SECRET_KEY_KEY, "")) or "").strip(),
            storefront=storefront if storefront in STOREFRONTS else DEFAULT_STOREFRONT,
            auto_import=extra.get(AUTO_IMPORT_KEY) in (True, "true", "True", "1", 1),
            default_carrier=_text(extra.get(DEFAULT_CARRIER_KEY)).upper()[:40],
        )
