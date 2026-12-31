import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from .auchan import AuchanCatalogAdapter
from .auchan_address import AuchanDelivery
from .kuper import KuperCatalogAdapter
from .lavka import LavkaCatalogAdapter
from .magnit import MagnitCatalogAdapter
from .model import Basket, catalog_photo_url, offer, options
from .pyaterochka import PyaterochkaCatalogAdapter
from .stores import (AUCHAN_PILOT, KUPER_PILOT, LAVKA_PILOT, LENTA, LOCAL_PILOTS, MAGNIT_PILOT,
                     STORES, VV, Client, StoreError, store_spec)


class McpCatalogAdapter:
    """Normalize MCP search results into the common offer model."""

    def __init__(self, spec, client):
        self.spec = spec
        self.client = client

    def offers(self, need, store_id, *, include_images=False):
        rows = self.search(need.query, store_id, include_images=include_images)
        return options(self.spec.label, need, rows, lambda pid: self.details(pid, store_id))

    def detail_offer(self, need, product_id, store_id):
        row = self.details(product_id, store_id)
        if type(row["id"]) is not int or row["id"] != product_id:
            return None
        return self.normalize_detail(need, row)

    def normalize_detail(self, need, row):
        return offer(self.spec.label, need, row)

    def photo(self, product_id, store_id):
        row = self.details(product_id, store_id)
        return catalog_photo_url(row, self.spec.label == VV) if row["id"] == product_id else ""


class LentaCatalogAdapter(McpCatalogAdapter):
    def resolve(self, address):
        return self.client.resolve(address)

    def search(self, query, store_id, *, include_images=False):
        return self.client.search(query, store_id)

    def details(self, product_id, store_id):
        return self.client.details(product_id, store_id)


class VkusVillCatalogAdapter(McpCatalogAdapter):
    def search(self, query, store_id, *, include_images=False):
        if include_images:
            return self.client.search(query, include_images=True)
        return self.client.search(query, None)

    def details(self, product_id, store_id):
        return self.client.call("vkusvill_product_details", id=product_id)

    def analogs(self, need, product_id):
        data = self.client.call("vkusvill_product_analogs", id=product_id)
        return options(self.spec.label, need, data["products"], None)

    def normalize_detail(self, need, row):
        if row["price"]["currency"] != "RUB":
            raise ValueError("unexpected currency")
        return super().normalize_detail(need, {**row, "available_quantity": None})


class Market:
    adapter_types = {"lenta": LentaCatalogAdapter, "vv": VkusVillCatalogAdapter,
                     "5ka": PyaterochkaCatalogAdapter, "auchan": AuchanCatalogAdapter,
                     "lavka": LavkaCatalogAdapter, "kuper": KuperCatalogAdapter,
                     "magnit": MagnitCatalogAdapter}

    def __init__(self, *, pyaterochka_pilot_client=None, auchan_pilot_client=None,
                 lavka_pilot_client=None, kuper_pilot_client=None, magnit_pilot_client=None):
        self.clients = {name: Client(name) for name in (LENTA, VV)}
        self._pyaterochka_pilot = pyaterochka_pilot_client is not None
        if self._pyaterochka_pilot:
            self.clients[STORES["5ka"].label] = pyaterochka_pilot_client
        if auchan_pilot_client is not None:
            self.clients[AUCHAN_PILOT.label] = auchan_pilot_client
        if lavka_pilot_client is not None:
            self.clients[LAVKA_PILOT.label] = lavka_pilot_client
        if kuper_pilot_client is not None:
            self.clients[KUPER_PILOT.label] = kuper_pilot_client
        if magnit_pilot_client is not None:
            self.clients[MAGNIT_PILOT.label] = magnit_pilot_client
        self.place = ""
        self.sid = None
        self.resolved_stores = {}
        self.adapters = {}

    def _live_search_enabled(self, spec):
        return (spec.live_search or (spec.id == "5ka" and self._pyaterochka_pilot)
                or (spec in LOCAL_PILOTS and spec.label in self.clients))

    def _shop(self, store, needs, address, *, include_images=False):
        spec = store_spec(store)
        if not self._live_search_enabled(spec) or spec.id not in self.adapter_types:
            raise StoreError(f"Живой поиск {spec.label} недоступен.")
        adapter = self.adapter_types[spec.id](spec, self.clients.get(spec.label))
        self.adapters[spec.id] = adapter
        basket = Basket(store, needs, [])
        if spec in LOCAL_PILOTS:
            basket.fees = (None, None, None)
        store_id = None
        if spec == KUPER_PILOT:
            self.resolved_stores.pop(spec.id, None)
        if spec.address_catalog or (spec in (KUPER_PILOT, AUCHAN_PILOT) and address):
            try:
                store_id, place = adapter.resolve(address)
                if "москва" not in place.lower():
                    raise StoreError("проверьте московский адрес")
                self.resolved_stores[spec.id] = (store_id, place)
                if spec.label == LENTA:
                    self.sid, self.place = store_id, place
            except (StoreError, KeyError, AttributeError, TypeError) as exc:
                self.resolved_stores.pop(spec.id, None)
                if spec.label == LENTA:
                    self.sid, self.place = None, ""
                reason = str(exc) if isinstance(exc, StoreError) else "ошибка адреса магазина"
                basket.errors = dict.fromkeys(range(len(needs)), reason)
                basket.choices = [[] for _ in needs]
                return basket
        for i, need in enumerate(needs):
            try:
                choices = adapter.offers(need, store_id, include_images=include_images)
            except (StoreError, KeyError, TypeError, ValueError, AttributeError) as exc:
                choices = []
                basket.errors[i] = (
                    str(exc) if isinstance(exc, StoreError) else "не удалось прочесть карточку"
                )
                if isinstance(exc, StoreError) and (
                    str(exc).startswith("HTTP") or "соединения" in str(exc)
                ):
                    basket.errors.update(dict.fromkeys(range(i + 1, len(needs)), str(exc)))
                    basket.choices.extend([] for _ in needs[i:])
                    break
            basket.choices.append(choices)
        return basket

    def search_store(self, store, needs, *, address=None, include_images=False):
        """Public one-store search used by request-scoped callers.

        Omit the address for VkusVill's public catalog and the fixed-store
        Auchan and Magnit pilots. Kuper searches a local snapshot and optionally checks
        that its store delivers to the supplied address.
        """
        spec = store_spec(store)
        if not self._live_search_enabled(spec):
            raise StoreError(f"Живой поиск {spec.label} недоступен.")
        delivery = spec == AUCHAN_PILOT and isinstance(self.clients.get(spec.label), AuchanDelivery)
        if spec == AUCHAN_PILOT:
            self.resolved_stores.pop(spec.id, None)
            self.adapters.pop(spec.id, None)
        if spec.address_catalog or delivery or (spec == KUPER_PILOT and address is not None):
            if not isinstance(address, str) or not address.strip():
                raise ValueError(f"для поиска в сети {spec.label} укажите адрес")
            address = address.strip()
        elif address is not None:
            raise ValueError(f"для поиска в сети {spec.label} адрес не передаётся")
        else:
            address = ""
        return self._shop(store, needs, address, include_images=include_images)

    def compare(self, needs, address):
        # Legacy bot and Mini App compare the original two networks.
        with ThreadPoolExecutor(2) as pool:
            return list(pool.map(lambda s: self._shop(s, needs, address), [LENTA, VV]))

    def identical(self, need, source):
        if source.weighted:
            raise StoreError("Для развесного товара нужна ручная сверка.")
        item = self.clients[LENTA].details(source.pid, self.sid)
        ean = str(item.get("ean", ""))
        if not re.fullmatch(r"\d{13}", ean) or ean.startswith("2"):
            raise StoreError("У позиции нет подтверждённого общего штрихкода.")
        vv = self.clients[VV].call("vkusvill_product_barcode", barcode=ean)
        a, b = offer(LENTA, need, item), offer(VV, need, vv)
        if not a or not b or (a.amount, a.unit, a.count) != (b.amount, b.unit, b.count):
            raise StoreError("Не совпадают фасовка или доступное количество.")
        return replace(a, ean=ean), replace(b, ean=ean)

    def share(self, basket, *, auchan_browser=None):
        if basket.issue:
            raise StoreError(basket.issue)
        spec = store_spec(basket.store)
        if spec == AUCHAN_PILOT and auchan_browser is not None:
            adapter = self.adapters.get(spec.id)
            if adapter is None:
                raise StoreError("Сначала выполните поиск в Ашане")
            return adapter.share(basket, auchan_browser)
        if not spec.handoff:
            raise StoreError(f"Передача состава {spec.label} недоступна.")
        return self.clients[spec.label].share(basket.quantities)
