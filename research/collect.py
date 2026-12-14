"""Run from the root with python -m research.collect. No user/account data."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from agregatorik.stores import LENTA, VV, Client, StoreError

from .tasks import ADDRESSES, QUERIES

ROOT = Path(os.environ.get("AGREGATORIK_SAMPLE", ".local/pilot"))


def save(path, values):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def collect(store):
    client = Client(store)
    for i, address in enumerate(ADDRESSES if store == LENTA else [None]):
        path = ROOT / (f"lenta{i}.json" if address else "vv.json")
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if address:
            sid, place = client.resolve(address)
            if data and sid != data["id"]:
                raise RuntimeError("Выбран другой магазин, начните новый срез")
        else:
            sid, place = None, "общий каталог"
        data.update(id=sid, address=place)
        rows = data.setdefault("rows", {})
        print(store, place, sid, flush=True)
        for query in QUERIES[: 25 if i else 100]:
            if query in rows:
                continue
            try:
                items = client.search(query, sid)
                rows[query] = {
                    "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "items": items,
                }
                save(path, data)
                if len(rows) % 10 == 0:
                    print(store, len(rows), flush=True)
            except StoreError as e:
                print(query, str(e), flush=True)
                if "HTTP" in str(e):
                    return
            time.sleep(0.65)


if __name__ == "__main__":
    assert len(set(QUERIES)) == 100
    ROOT.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(collect, [LENTA, VV]))
