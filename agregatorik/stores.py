"""Public Streamable HTTP MCP. Only search, product detail and share links."""

import json
import math
import re
import threading
import time
from urllib import error, request
from urllib.parse import urlencode, urlsplit

LENTA = "Лента"
VV = "ВкусВилл"
ENDPOINTS = {LENTA: "https://mcp.lenta.com/mcp", VV: "https://mcp.vkusvill.ru/mcp"}


class StoreError(Exception):
    pass


def _address_key(value):
    value = value.casefold().replace("ё", "е")
    value = re.sub(r"\b(?:пр-т|просп\.?)\b", "проспект", value)
    value = re.sub(r"\bпер\.?\b", "переулок", value)
    value = re.sub(r"\bнаб\.?\b", "набережная", value)
    value = re.sub(r"\b(?:город|г|москва|улица|ул|дом|д)\b", " ", value)
    value = re.sub(r"\b(?:корпус|корп)\b", "к", value)
    value = re.sub(r"\b(?:строение|стр)\b", "с", value)
    return re.sub(r"[\s,.]+", "", value)


class AddressError(StoreError):
    pass


_HOUSE = r"[0-9]{1,4}[а-яё]?(?:/[0-9]{1,4}[а-яё]?)?"
_ADDRESS = re.compile(
    rf"([а-яё0-9 .-]{{2,90}}?)\s*,?\s*(?:дом\s+|д\.?\s*)?({_HOUSE})"
    rf"(?:\s*,?\s*(?:корпус|корп\.?|к\.?)\s*({_HOUSE}))?"
    rf"(?:\s*,?\s*(?:строение|стр\.?|с\.?)\s*({_HOUSE}))?", re.I,
)
_PRIVATE = re.compile(r"\b(?:кв(?=\W|\d|$)|квартир|подъезд|этаж|домофон|код(?=\W|\d|$)|коммент|телефон)", re.I)


def _address_parts(address):
    if not isinstance(address, str) or len(address) > 160 or _PRIVATE.search(address) or any(c in address for c in "\r\n\t"):
        raise AddressError("Укажите только улицу, дом, корпус или строение без квартиры и других деталей.")
    raw = re.sub(r"^\s*(?:россия\s*,\s*)?(?:г\.?\s*)?москва(?:\s|,)+", "", address.strip(), flags=re.I)
    match = _ADDRESS.fullmatch(raw)
    if not match:
        raise AddressError("Укажите улицу и номер дома в Москве.")
    street, house, corp, building = match.groups()
    street = " ".join(street.strip().split())
    # Numbered streets can contain ordinals or a year, but a second bare number
    # may be an apartment or entry code and must never reach the provider.
    street_words = re.sub(r"\b\d{1,2}-(?:я|й|е)\b|\b\d{4}\s+года\b", "", street, flags=re.I)
    if re.search(r"\d", street_words) or not re.search(r"[а-яё]", street_words, re.I):
        raise AddressError("Уточните улицу и номер дома без дополнительных номеров.")
    return street, house.lower(), (corp or "").lower(), (building or "").lower()


def _format_address(parts):
    street, house, corp, building = parts
    return f"Москва, {street}, {house}" + (f", корпус {corp}" if corp else "") + (f", строение {building}" if building else "")


def _address_matches(address, *, variants=False):
    parts = _address_parts(address)
    query = _format_address(parts)
    url = "https://photon.komoot.io/api/?" + urlencode({"q": query, "limit": 10})
    try:
        req = request.Request(url, headers={"User-Agent": "Agregatorik/0.1 (https://github.com/pava-pava/agregatorik)"})
        with request.urlopen(req, timeout=12) as res:
            features = json.load(res)["features"]
        matches = set()
        for feature in features:
            props = feature["properties"]
            if props.get("city") != "Москва" or not props.get("street") or not props.get("housenumber"):
                continue
            try:
                found = _address_parts(f'{props["street"]}, {props["housenumber"]}')
            except AddressError:
                continue
            if _address_key(parts[0]) != _address_key(found[0]) or parts[1] != found[1]:
                continue
            if parts[2:] != found[2:] and (not variants or any(parts[2:])):
                continue
            lon, lat = feature["geometry"]["coordinates"]
            if all(type(n) in (int, float) and math.isfinite(n) for n in (lat, lon)) and 54 < lat < 57 and 36 < lon < 39:
                matches.add((_format_address(found), lat, lon))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise StoreError("не удалось определить координаты адреса") from exc
    return query, matches


def search_moscow_addresses(address):
    """Return exact house and corpus variants for explicit user selection."""
    _, matches = _address_matches(address, variants=True)
    return sorted({label for label, _, _ in matches})


def geocode_moscow(address):
    """Resolve an exact Moscow house through the Photon OpenStreetMap geocoder."""
    query, matches = _address_matches(address)
    coordinates = {(lat, lon) for _, lat, lon in matches}
    if len(coordinates) != 1:
        raise StoreError("для этого адреса не найден продуктовый магазин")
    lat, lon = coordinates.pop()
    return lat, lon, query


class Client:
    def __init__(self, store):
        self.store = store
        self.headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self.serial = 0
        self.lock = threading.Lock()
        self.ready = False

    def _rpc(self, method, params):
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if method != "notifications/initialized":
            self.serial += 1
            msg["id"] = self.serial
        req = request.Request(ENDPOINTS[self.store], json.dumps(msg).encode(), self.headers)
        with request.urlopen(req, timeout=12) as res:
            if session := res.headers.get("Mcp-Session-Id"):
                self.headers["Mcp-Session-Id"] = session
            if "id" not in msg:
                return
            if res.headers.get_content_type() == "text/event-stream":
                body = next((s[5:] for s in res if s.startswith(b"data:") and s[5:].strip()), b"")
            else:
                body = res.read(2_000_000)
        payload = json.loads(body)
        if payload.get("id") != self.serial or "result" not in payload:
            raise StoreError("ошибка протокола магазина")
        return payload["result"]

    def call(self, name, **args):
        with self.lock:
            for attempt in range(2):
                try:
                    if not self.ready:
                        setup = self._rpc(
                            "initialize",
                            {
                                "protocolVersion": "2025-03-26",
                                "capabilities": {},
                                "clientInfo": {"name": "agregatorik", "version": "0.1.0"},
                            },
                        )
                        self.headers["MCP-Protocol-Version"] = setup["protocolVersion"]
                        self._rpc("notifications/initialized", {})
                        self.ready = True
                    result = self._rpc("tools/call", {"name": name, "arguments": args})
                    if result.get("isError"):
                        raise StoreError("магазин отклонил запрос")
                    data = result.get("structuredContent") or json.loads(result["content"][0]["text"])
                    if not data.get("ok"):
                        raise StoreError("нет ответа для этого запроса")
                    return data["data"]
                except (OSError, ValueError, IndexError, KeyError, TypeError) as exc:
                    self.ready = False
                    self.headers.pop("Mcp-Session-Id", None)
                    code = exc.code if isinstance(exc, error.HTTPError) else None
                    if attempt or "cart" in name or code in (400, 401, 403, 429):
                        raise StoreError(
                            f"HTTP {code}" if code else "сбой соединения или формата данных"
                        ) from exc
                    time.sleep(0.6)

    def resolve(self, address):
        latitude, longitude, resolved = geocode_moscow(address)
        data = self.call("storefront_resolve_store", latitude=latitude, longitude=longitude)
        for kind in ("super", "hyper", "econom"):
            for hub in data["hubs"]:
                if isinstance(hub, dict) and hub.get("format") == kind:
                    alias_id = hub.get("aliasId")
                    valid_string = isinstance(alias_id, str) and bool(alias_id.strip())
                    valid_integer = isinstance(alias_id, int) and not isinstance(alias_id, bool)
                    if not (valid_string or valid_integer):
                        raise StoreError("не удалось подтвердить точку магазина")
                    return alias_id, resolved
        raise StoreError("для этого адреса не найден продуктовый магазин")

    def search(self, query, store_id=None, *, include_images=False):
        if self.store == LENTA:
            valid_store_id = (
                type(store_id) is int
                or isinstance(store_id, str) and bool(store_id.strip())
            )
            if not valid_store_id:
                raise StoreError("не удалось подтвердить точку магазина")
            data = self.call("storefront_products_search", query=query, storeId=store_id, channel="lo")
            response_store_id = data.get("storeId")
            if type(response_store_id) is not type(store_id) or response_store_id != store_id:
                raise StoreError("сменился магазин")
        else:
            fields = ["id", "name", "price", "unit", "weight", "available_quantity", "url"]
            if include_images:
                fields.append("images")
            data = self.call(
                "vkusvill_products_search",
                q=query,
                limit=10,
                vvonly=0,
                mode="custom",
                fields=fields,
            )
        return data["items"]

    def details(self, product_id, store_id):
        return self.call("storefront_product_details", id=product_id, storeId=store_id, channel="lo")[
            "item"
        ]

    def share(self, items):
        if not items or len(items) > 100 or any(k <= 0 or v <= 0 for k, v in items.items()):
            raise StoreError("проверьте количество товаров")
        if self.store == VV:
            if any(v > 40 or v < 0.01 for v in items.values()):
                raise StoreError("ВкусВилл принимает от 0,01 до 40 единиц")
            result = self.call(
                "vkusvill_cart_link_create", products=[{"id": k, "q": v} for k, v in items.items()]
            )
            host = "vkusvill.ru"
        else:
            result = self.call(
                "storefront_cart_link_create", items=[{"id": k, "quantity": v} for k, v in items.items()]
            )
            host = "lenta.com"
        link = result.get("link", "")
        if urlsplit(link).scheme != "https" or urlsplit(link).netloc not in (host, "www." + host):
            raise StoreError("магазин не вернул безопасную ссылку")
        return link
