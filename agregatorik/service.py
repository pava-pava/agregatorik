import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from .model import Basket, offer, options
from .stores import LENTA, VV, Client, StoreError


class Market:
    def __init__(self):
        self.clients = {name: Client(name) for name in (LENTA, VV)}
        self.place = ""
        self.sid = None

    def _shop(self, store, needs, address, *, include_images=False):
        client = self.clients[store]
        basket = Basket(store, needs, [])
        if store == LENTA:
            try:
                self.sid, self.place = client.resolve(address)
                if "москва" not in self.place.lower():
                    raise StoreError("проверьте московский адрес")
            except (StoreError, KeyError, AttributeError, TypeError) as exc:
                self.sid, self.place = None, ""
                reason = str(exc) if isinstance(exc, StoreError) else "ошибка адреса магазина"
                basket.errors = dict.fromkeys(range(len(needs)), reason)
                basket.choices = [[] for _ in needs]
                return basket
        for i, need in enumerate(needs):
            try:
                if include_images and store == VV:
                    rows = client.search(need.query, include_images=True)
                else:
                    rows = client.search(need.query, self.sid if store == LENTA else None)
                choices = options(store, need, rows, lambda pid: client.details(pid, self.sid))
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

        Lenta needs an explicit address to resolve its store. VkusVill's public
        catalog is not address-scoped, so callers must omit the address entirely.
        """
        if store not in (LENTA, VV):
            raise ValueError("неизвестная сеть")
        if store == LENTA:
            if not isinstance(address, str) or not address.strip():
                raise ValueError("для поиска в Ленте укажите адрес")
            address = address.strip()
        elif address is not None:
            raise ValueError("для поиска во ВкусВилле адрес не передаётся")
        else:
            address = ""
        return self._shop(store, needs, address, include_images=include_images)

    def compare(self, needs, address):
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

    def share(self, basket):
        if basket.issue:
            raise StoreError(basket.issue)
        return self.clients[basket.store].share(basket.quantities)
