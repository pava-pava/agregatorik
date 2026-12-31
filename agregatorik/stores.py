"""Public Streamable HTTP MCP. Only search, product detail and share links."""

import json
import math
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib import error, request
from urllib.parse import urlencode, urlsplit

@dataclass(frozen=True)
class StoreSpec:
    id: str
    label: str
    address_catalog: bool
    live_search: bool = False
    photos: bool = False
    substitutes: bool = False
    handoff: bool = False


STORES = {store.id: store for store in (
    StoreSpec("lenta", "Лента", True, True, True, True, True),
    StoreSpec("vv", "ВкусВилл", False, True, True, True, True),
    StoreSpec("5ka", "Пятёрочка", True),
    StoreSpec("perek", "Перекрёсток", True),
)}
LENTA = STORES["lenta"].label
VV = STORES["vv"].label
LIVE_STORE_IDS = tuple(store.id for store in STORES.values() if store.live_search)
LIVE_CHOICE_KEYS = {store_id: "lv-" + store_id for store_id in STORES}
# The site uses STORES for its demo and database choices. These pilots are local.
AUCHAN_PILOT = StoreSpec("auchan", "Ашан", False)
LAVKA_PILOT = StoreSpec("lavka", "Яндекс Лавка", True)
KUPER_PILOT = StoreSpec("kuper", "Купер", False)
MAGNIT_PILOT = StoreSpec("magnit", "Магнит", False)
LOCAL_PILOTS = (AUCHAN_PILOT, LAVKA_PILOT, KUPER_PILOT, MAGNIT_PILOT)


def store_spec(store):
    """Resolve a stable ID or a legacy seller label."""
    for spec in (*STORES.values(), *LOCAL_PILOTS):
        if store in (spec.id, spec.label):
            return spec
    raise ValueError("неизвестная сеть")


ENDPOINTS = {LENTA: "https://mcp.lenta.com/mcp", VV: "https://mcp.vkusvill.ru/mcp"}


class StoreError(Exception):
    pass


def _address_key(value):
    value = value.casefold().replace("ё", "е")
    value = re.sub(r"\b(\d+)-ти\b", r"\1", value)
    value = re.sub(r"\b(?:пр-т|просп\.?)\b", "проспект", value)
    value = re.sub(r"\bпер\.?\b", "переулок", value)
    value = re.sub(r"\bнаб\.?\b", "набережная", value)
    value = re.sub(r"\b(?:город|г|москва|улица|ул)\b", " ", value)
    return re.sub(r"[\s,.]+", "", value)


class AddressError(StoreError):
    pass


_HOUSE = r"[0-9]{1,4}[а-яё]?(?:/[0-9]{1,4}[а-яё]?)?"
_ADDRESS = re.compile(
    rf"([а-яё0-9 .-]{{2,90}}?)(?:(?:\s*,\s*|\s+)(?:дом\s+|д\.?\s*)?|(?<=[а-яё]))({_HOUSE})"
    rf"(?:\s*,?\s*(?:корпус|корп\.?|к\.?)\s*({_HOUSE}))?"
    rf"(?:\s*,?\s*(?:строение|стр\.?|ст\.?|с\.?)\s*({_HOUSE}))?", re.I,
)
_PRIVATE = re.compile(r"\b(?:кв(?=\W|\d|$)|квартир|подъезд|этаж|домофон|код(?=\W|\d|$)|коммент|телефон)", re.I)
_STREET_TYPE = r"(?:улица|ул\.?|проспект|пр-т|переулок|пер\.?|проезд|шоссе|бульвар|площадь|набережная|наб\.?)"


def _address_input(address):
    if not isinstance(address, str) or len(address) > 160 or _PRIVATE.search(address) or any(c in address for c in "\r\n\t"):
        raise AddressError("Укажите только улицу, дом, корпус или строение без квартиры и других деталей.")
    return re.sub(r"^\s*(?:россия\s*,\s*)?(?:г\.?\s*)?москва(?:\s|,)+", "", address.strip(), flags=re.I)


def _street_name(value):
    street = " ".join(value.strip().split())
    if not re.fullmatch(r"[а-яё0-9 .-]{2,90}", street, re.I) or _PRIVATE.search(street):
        raise AddressError("Укажите название улицы в Москве.")
    if re.fullmatch(rf"(?:{_STREET_TYPE}\s+)?\d{{4}}\s+года(?:\s+{_STREET_TYPE})?", street, re.I):
        return street
    # A number at the start of a street name (e.g. 8 Марта), an ordinal,
    # or a year is legitimate. Reject other bare numbers before geocoding.
    words = re.sub(rf"^(?:{_STREET_TYPE}\s+)?\d{{1,3}}\s+(?=[а-яё])", "", street, flags=re.I)
    words = re.sub(r"\b\d{1,3}-(?:я|й|е|ти|летия)\b|\b\d{4}\s+года\b", "", words, flags=re.I)
    words = re.sub(rf"\b{_STREET_TYPE}\b", "", words, flags=re.I)
    if re.search(r"\d", words) or not re.search(r"[а-яё]", words, re.I):
        raise AddressError("Уточните улицу без дополнительных номеров.")
    return street


def _address_parts(address):
    raw = _address_input(address)
    match = _ADDRESS.fullmatch(raw)
    if not match:
        raise AddressError("Укажите улицу и номер дома в Москве.")
    street, house, corp, building = match.groups()
    return _street_name(street), house.lower(), (corp or "").lower(), (building or "").lower()


def validate_moscow_address(address):
    """Check a complete address without contacting the geocoder."""
    _address_parts(address)


def _format_address(parts):
    street, house, corp, building = parts
    return f"Москва, {street}, {house}" + (f", корпус {corp}" if corp else "") + (f", строение {building}" if building else "")


def _photon_features(query, **options):
    url = "https://photon.komoot.io/api/?" + urlencode({"q": query, "limit": 10, **options})
    try:
        req = request.Request(url, headers={"User-Agent": "Agregatorik/0.1 (https://github.com/pava-pava/agregatorik)"})
        with request.urlopen(req, timeout=12) as res:
            features = json.load(res)["features"]
        if not isinstance(features, list):
            raise ValueError("invalid geocoder features")
        return features
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise StoreError("не удалось определить координаты адреса") from exc


def _street_features(street):
    return _photon_features(f"Москва, {street}", layer="street", limit=30,
                            bbox="36.8,55.1,38.2,56.1", lat=55.75, lon=37.62)


def search_moscow_streets(address):
    """Suggest Moscow streets before a house number is entered."""
    street = _street_name(_address_input(address).rstrip(", "))
    key = _address_key(street)
    if len(key) < 3:
        return []
    features = _street_features(street)
    matches = set()
    for feature in features:
        props = feature.get("properties", {}) if isinstance(feature, dict) else {}
        if not isinstance(props, dict) or props.get("city") != "Москва" or not isinstance(props.get("name"), str):
            continue
        try:
            name = _street_name(props["name"])
        except AddressError:
            continue
        if key in _address_key(name):
            matches.add(name)
    names = sorted(matches, key=lambda name: (_address_key(name) != key, len(name), name))[:10]
    for name in names:
        bounds = _bounds_from_features(name, features)
        if bounds is not None:
            _remember_bounds(name, bounds)
    return [f"Москва, {name}" for name in names]


def _address_matches(address, *, variants=False):
    parts = _address_parts(address)
    query = _format_address(parts)
    matches = {}
    for feature in _photon_features(query):
        if not isinstance(feature, dict):
            continue
        props = feature.get("properties", {})
        if not isinstance(props, dict) or props.get("city") != "Москва" or not props.get("street") or not props.get("housenumber"):
            continue
        try:
            found = _address_parts(f'{props["street"]}, {props["housenumber"]}')
            lon, lat = feature["geometry"]["coordinates"]
        except (AddressError, KeyError, TypeError, ValueError):
            continue
        if _address_key(parts[0]) != _address_key(found[0]) or parts[1] != found[1]:
            continue
        if parts[2:] != found[2:] and (not variants or any(parts[2:])):
            continue
        if all(type(n) in (int, float) and math.isfinite(n) for n in (lat, lon)) and 54 < lat < 57 and 36 < lon < 39:
            matches.setdefault(found[1:], set()).add((_format_address(found), lat, lon))
    return query, matches


def _local_coordinates(matches):
    points = sorted({(lat, lon) for _, lat, lon in matches})
    if not points:
        return None
    # Several shops may share one building address. Allow a local cluster up
    # to 150 m in diameter, but do not merge distant buildings.
    longitude_scale = 111320 * math.cos(math.radians(points[0][0]))
    if any(math.hypot((a[0] - b[0]) * 111320, (a[1] - b[1]) * longitude_scale) > 150
           for a in points for b in points):
        return None
    return tuple(sum(point[index] for point in points) / len(points) for index in (0, 1))


_street_cache = OrderedDict()
_street_bounds_cache = OrderedDict()
_street_cache_lock = threading.Lock()
_HOUSE_CACHE_TTL = 24 * 60 * 60


def _street_cache_path():
    return Path(__file__).resolve().parents[1] / ".local" / "street-houses.sqlite"


def _read_street_cache(key):
    path = _street_cache_path()
    if path is None or not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(path, timeout=2)) as db:
            row = db.execute("SELECT payload, expires FROM street_houses WHERE street = ? AND expires > ?", (key, time.time())).fetchone()
        if row:
            return {tuple(number): {tuple(point) for point in points} for number, points in json.loads(row[0])}, row[1]
    except (OSError, sqlite3.Error, ValueError, TypeError):
        pass
    return None


def _write_street_cache(key, matches, expires):
    path = _street_cache_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps([(number, sorted(points)) for number, points in matches.items()], ensure_ascii=False)
        with closing(sqlite3.connect(path, timeout=2)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS street_houses (street TEXT PRIMARY KEY, payload TEXT NOT NULL, expires REAL NOT NULL)")
            db.execute("INSERT INTO street_houses VALUES (?, ?, ?) ON CONFLICT(street) DO UPDATE SET payload=excluded.payload, expires=excluded.expires", (key, payload, expires))
            db.execute("DELETE FROM street_houses WHERE expires <= ?", (time.time(),))
    except (OSError, sqlite3.Error):
        pass


def _cached_street_houses(street):
    key = _address_key(street)
    with _street_cache_lock:
        entry = _street_cache.get(key)
        if entry and entry[0] > time.monotonic():
            _street_cache.move_to_end(key)
            return entry[1]
        _street_cache.pop(key, None)
    saved = _read_street_cache(key)
    if saved is not None:
        matches, expires = saved
        _remember_street_houses(key, matches, expires)
        return matches
    return None


def _remember_street_houses(key, matches, expires):
    with _street_cache_lock:
        _street_cache[key] = (time.monotonic() + max(0, expires - time.time()), matches)
        _street_cache.move_to_end(key)
        while len(_street_cache) > 64:
            _street_cache.popitem(last=False)


def _remember_bounds(street, bounds):
    with _street_cache_lock:
        _street_bounds_cache[_address_key(street)] = (time.monotonic() + 600, bounds)
        _street_bounds_cache.move_to_end(_address_key(street))
        while len(_street_bounds_cache) > 64:
            _street_bounds_cache.popitem(last=False)


def _bounds_from_features(street, features):
    points = []
    for feature in features:
        if not isinstance(feature, dict):
            continue
        props = feature.get("properties") or {}
        if not isinstance(props, dict):
            continue
        name = props.get("name")
        if props.get("city") != "Москва" or not isinstance(name, str) or _address_key(name) != _address_key(street):
            continue
        extent = props.get("extent")
        try:
            if isinstance(extent, list) and len(extent) == 4:
                coordinates = [extent[:2], extent[2:]]
            else:
                coordinates = [feature["geometry"]["coordinates"]]
            for lon, lat in coordinates:
                if 36.8 <= lon <= 38.2 and 55.1 <= lat <= 56.1:
                    points.append((lat, lon))
        except (KeyError, TypeError, ValueError):
            continue
    if not points:
        return None
    latitudes, longitudes = zip(*points)
    # Photon provides street segments; a small margin includes nearby buildings.
    return (max(55.1, min(latitudes) - 0.02), max(36.8, min(longitudes) - 0.02),
            min(56.1, max(latitudes) + 0.02), min(38.2, max(longitudes) + 0.02))


def _street_bounds(street):
    with _street_cache_lock:
        entry = _street_bounds_cache.get(_address_key(street))
        if entry and entry[0] > time.monotonic():
            return entry[1]
    bounds = _bounds_from_features(street, _street_features(street))
    if bounds is not None:
        _remember_bounds(street, bounds)
    return bounds


def _street_house_matches(street):
    cached = _cached_street_houses(street)
    if cached is not None:
        return cached
    bounds = _street_bounds(street)
    if bounds is None:
        return {}
    bbox = ",".join(f"{coordinate:.5f}" for coordinate in bounds)
    query = (f'[out:json][timeout:12];nwr["addr:street"={json.dumps(street, ensure_ascii=False)}]'
             f'["addr:housenumber"]({bbox});out center tags;')
    url = "https://maps.vk.com/osm/tools/overpass/api/interpreter"
    try:
        req = request.Request(url, data=urlencode({"data": query}).encode(),
                              headers={"User-Agent": "Agregatorik/0.1 (https://github.com/pava-pava/agregatorik)"})
        for attempt in range(2):
            started = time.monotonic()
            try:
                with request.urlopen(req, timeout=16) as res:
                    payload = json.load(res)
                break
            except error.HTTPError as exc:
                if attempt or exc.code not in (502, 503, 504) or time.monotonic() - started > 5:
                    raise
                time.sleep(0.5)
        elements = payload["elements"]
        if payload.get("remark") or not isinstance(elements, list):
            raise ValueError("incomplete street house list")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise StoreError("Не удалось загрузить дома. Укажите номер дома вручную.") from exc
    matches = {}
    for element in elements:
        if not isinstance(element, dict):
            continue
        tags = element.get("tags") or {}
        if not isinstance(tags, dict):
            continue
        city = tags.get("addr:city")
        if city and (not isinstance(city, str) or _address_key(city)):  # Moscow normalizes to an empty key.
            continue
        if tags.get("addr:street") != street or not tags.get("addr:housenumber"):
            continue
        try:
            found = _address_parts(f'{street}, {tags["addr:housenumber"]}')
            point = element.get("center", element)
            lat, lon = point["lat"], point["lon"]
            if not (bounds[0] <= lat <= bounds[2] and bounds[1] <= lon <= bounds[3]):
                continue
        except (AddressError, KeyError, TypeError, ValueError):
            continue
        matches.setdefault(found[1:], set()).add((_format_address(found), lat, lon))
    if matches:
        key = _address_key(street)
        expires = time.time() + _HOUSE_CACHE_TTL
        _remember_street_houses(key, matches, expires)
        _write_street_cache(key, matches, expires)
    return matches


def search_moscow_houses(address):
    """List public house numbers and corpuses on a selected Moscow street."""
    street = _street_name(_address_input(address).rstrip(", "))
    matches = _street_house_matches(street)
    def house_order(number):
        return tuple(tuple(int(part) if part.isdigit() else part for part in re.split(r"(\d+)", value))
                     for value in number)
    return [_format_address((street, *number)) for number in sorted(matches, key=house_order)
            if _local_coordinates(matches[number]) is not None]


def search_moscow_addresses(address):
    """Return only house and corpus variants with usable coordinates."""
    _, matches = _address_matches(address, variants=True)
    return sorted(min((label for label, _, _ in group), key=lambda label: (len(label), label))
                  for group in matches.values() if _local_coordinates(group) is not None)


def geocode_moscow(address):
    """Resolve an exact Moscow house through the Photon OpenStreetMap geocoder."""
    parts = _address_parts(address)
    cached = _cached_street_houses(parts[0])
    if cached is not None:
        coordinates = _local_coordinates(cached.get(parts[1:], ()))
        if coordinates is not None:
            return *coordinates, _format_address(parts)
    query, matches = _address_matches(address)
    coordinates = _local_coordinates(next(iter(matches.values()), ()))
    if coordinates is None and cached is None:
        # A building from the street list may not be indexed by Photon yet.
        # Re-read the same public house data when the short cache has expired.
        coordinates = _local_coordinates(_street_house_matches(parts[0]).get(parts[1:], ()))
    if coordinates is None:
        raise StoreError("для этого адреса не найден продуктовый магазин")
    return *coordinates, query


class Client:
    def __init__(self, store):
        spec = store_spec(store)
        if spec.label not in ENDPOINTS:
            raise StoreError(f"MCP-клиент для {spec.label} недоступен.")
        self.store = spec.label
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
