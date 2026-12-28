from enum import Enum
from importlib import import_module

class APIProvider(Enum):
    LS = "LS"
    LSV = "LSV"
    KIS = "KIS"
    KISV = "KISV"
    KIWOOM = "KIWOOM"
    KIWOOMV = "KIWOOMV"
    NH = "NH"
    NHV = "NHV"
    DB = "DB"
    DBV = "DBV"

_LEGACY_VIRTUAL_PROVIDERS = {
    APIProvider.LSV: APIProvider.LS,
    APIProvider.KISV: APIProvider.KIS,
    APIProvider.KIWOOMV: APIProvider.KIWOOM,
    APIProvider.NHV: APIProvider.NH,
    APIProvider.DBV: APIProvider.DB,
}

_PROVIDER_CLASSES = {
    APIProvider.LS: ("ls", "LS", "LSV"),
    APIProvider.KIS: ("kis", "Kis", "KisV"),
    APIProvider.KIWOOM: ("kiwoom", "Kiwoom", "KiwoomV"),
    APIProvider.NH: ("nh", "Nh", "NhV"),
    APIProvider.DB: ("db", "Db", "DbV"),
}


class APIFactory:
    @staticmethod
    def create_api(api_provider: APIProvider, mode=None):
        if not isinstance(api_provider, APIProvider):
            raise ValueError("Unsupported API provider")
        if mode not in (None, "live", "virtual"):
            raise ValueError("mode must be 'live' or 'virtual'")

        legacy_virtual = api_provider in _LEGACY_VIRTUAL_PROVIDERS
        if legacy_virtual and mode == "live":
            raise ValueError("Virtual API provider cannot use live mode")

        provider = _LEGACY_VIRTUAL_PROVIDERS.get(api_provider, api_provider)
        selected_mode = mode or ("virtual" if legacy_virtual else "live")
        module_name, live_class, virtual_class = _PROVIDER_CLASSES[provider]

        module = import_module("." + module_name, package=__package__)
        class_name = virtual_class if selected_mode == "virtual" else live_class
        return getattr(module, class_name)()
