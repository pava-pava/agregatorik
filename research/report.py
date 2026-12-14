"""Replay the catalogue sample, generate tables. Fetch missing weight data only with --enrich."""

import csv
import json
import sys
import time

from agregatorik.model import Basket, options, parse, relevant, rub
from agregatorik.stores import LENTA, VV, Client

from .collect import ROOT, save
from .tasks import BASKETS, QUERIES


def read(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def replay():
    vv = read("vv.json")
    shops = [read(f"lenta{i}.json") for i in range(3)]
    path = ROOT / "details.json"
    details = read(path.name) if path.exists() else {}
    client = Client(LENTA)
    text = ["# Контрольные корзины Москвы", ""]
    timeline = [r["time"] for d in [vv, *shops] for r in d["rows"].values()]
    text += [
        f"Поиск с {min(timeline)} по {max(timeline)}. Рубли за товары без карты, доставки и сборов.",
        (
            "ВкусВилл представлен общим каталогом. Остатки по адресу неизвестны. "
            "Цены разных марок и упаковок служат ориентиром. Сумма за неполный набор помечена количеством найденных строк."
        ),
        "",
    ]
    coverage = []
    for query in QUERIES:
        values = [query]
        for data in (shops[0], vv):
            hits = data["rows"][query]["items"]
            values += [len(hits), sum(relevant(query, x["name"]) for x in hits)]
        coverage.append(values)
    with open("research/coverage.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["Запрос", "Лента выдача", "Лента фильтр", "ВВ выдача", "ВВ фильтр"])
        writer.writerows(coverage)
    text += [
        "## Поиск по 100 запросам",
        "",
        "Первая десятка результатов. Фильтр проверяет слова, категорию и процент жирности. Это не оценка точности и не подтверждение идентичности товаров.",
        "",
        "| Источник | Непустая выдача | Прошли фильтр хотя бы по одному товару |",
        "|---|---:|---:|",
    ]
    for title, j in (("Лента, Тверская", 1), ("ВкусВилл", 3), ("Оба", 0)):
        a, b = [
            sum(bool(r[j + k]) if j else bool(r[1 + k] and r[3 + k]) for r in coverage) for k in (0, 1)
        ]
        text.append(f"| {title} | {a} | {b} |")
    text += ["", "## Пять списков в трёх точках", ""]
    for s in shops:
        text += [
            f"### {s['address']} · Лента № {s['id']}",
            "",
            "| Список | Лента | ВкусВилл, общий каталог |",
            "|---|---:|---:|",
        ]
        table = ["", "| Запрос | Лента | ВкусВилл |", "|---|---|---|"]

        def get_detail(pid, store_id=s["id"]):
            key = f"{store_id}-{pid}"
            if key not in details:
                if "--enrich" not in sys.argv:
                    raise RuntimeError("Нужны карточки. Запустите с --enrich")
                time.sleep(0.55)
                details[key] = client.details(pid, store_id)
                save(path, details)
            return details[key]

        for name, raw in BASKETS.items():
            needs = parse(raw)
            totals, columns = [], []
            for store, d in [(LENTA, s), (VV, vv)]:
                rows = {k.lower(): v["items"] for k, v in d["rows"].items()}
                basket = Basket(
                    store, needs, [options(store, n, rows[n.query], get_detail) for n in needs]
                )
                unpriced = sum(p.cost is None for p in basket.selected)
                note = f", без подтверждённой цены: {unpriced}" if unpriced else ""
                totals.append(f"{rub(basket.subtotal)} ({len(basket.selected)}/5{note})")
                columns.append(
                    [
                        p.describe().replace("|", "/")
                        if (p := basket.at(j))
                        else "Нет подходящей фасовки или товара"
                        for j in range(len(needs))
                    ]
                )
            text.append(f"| {name} | {' | '.join(totals)} |")
            for n, l, v in zip(needs, *columns):
                table.append(f"| {n.label()} | {l} | {v} |")
        text.extend(table + [""])
        print(s["address"], "·", len(BASKETS), "корзин", flush=True)
    with open("research/pilot.md", "w", encoding="utf-8") as f:
        f.write("\n".join(text))


if __name__ == "__main__":
    replay()
