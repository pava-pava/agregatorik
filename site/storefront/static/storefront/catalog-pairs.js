const CatalogPairs = (() => {
  const stores = ["lenta", "vv"];
  const labels = {lenta: "Лента", vv: "ВкусВилл"};
  const missing = {
    ready: "Нет совпадения в выдаче",
    pending: "Ищем…",
    error: "Выдача недоступна",
    idle: "Нет результатов для сравнения",
  };
  const normalize = (value) => String(value ?? "").normalize("NFKC").toLocaleLowerCase("ru-RU").replaceAll("ё", "е");

  function barcode(value) {
    const digits = String(value ?? "").trim();
    if (!/^(?:\d{8}|\d{12,14})$/.test(digits) || !/[1-9]/.test(digits)) return "";
    const sum = [...digits].reverse().reduce((total, digit, index) => total + Number(digit) * (index % 2 ? 3 : 1), 0);
    return sum % 10 === 0 ? digits.padStart(14, "0") : "";
  }

  function amounts(text) {
    return [...text.matchAll(/(?<![\p{L}\d.,-])(\d+(?:[.,]\d+)?)\s*(кг|мл|шт|уп|г|л)(?![\p{L}\d])/gu)];
  }

  function packKey(match) {
    if (!match) return "";
    const [, count, unit] = match;
    const amount = Number(count.replace(",", ".")) * (unit === "кг" || unit === "л" ? 1000 : 1);
    if (!Number.isFinite(amount) || amount <= 0) return "";
    return `${Number(amount.toPrecision(14))}:${{кг: "г", л: "мл"}[unit] || unit}`;
  }

  function descriptor(item) {
    const name = normalize(item.name);
    const pack = normalize(item.pack).trim();
    if (!name || /\d\s*[xх×*]\s*\d/u.test(name + " " + pack)) return "";
    const named = amounts(name);
    const packed = amounts(pack);
    if (named.length > 1 || packed.length > 1) return "";
    const explicit = packed[0]?.[0] === pack ? packKey(packed[0]) : "";
    const inline = packKey(named[0]);
    if (explicit && inline && explicit !== inline) return "";
    const size = explicit || inline;
    if (!size) return "";
    const detail = named.length ? name.slice(0, named[0].index) + " " + name.slice(named[0].index + named[0][0].length) : name;
    const description = detail.replace(/(\d),(?=\d)/g, "$1.")
      .replace(/[^\p{L}\p{N}.%+\-]+/gu, " ").trim().replace(/\s+/g, " ");
    return description ? `${description}:${size}` : "";
  }

  function uniqueIndexes(items, keyOf) {
    const indexes = new Map();
    items.forEach((item, index) => {
      const key = keyOf(item);
      if (key) indexes.set(key, indexes.has(key) ? -1 : index);
    });
    return indexes;
  }

  function pairItems(left, right) {
    const matches = new Map();
    const usedRight = new Set();
    function matchBy(keyOf, compatible) {
      const leftKeys = uniqueIndexes(left, keyOf);
      const rightKeys = uniqueIndexes(right, keyOf);
      for (const [key, a] of leftKeys) {
        const b = rightKeys.get(key);
        if (a < 0 || b == null || b < 0 || matches.has(a) || usedRight.has(b) || !compatible(left[a], right[b])) continue;
        matches.set(a, b);
        usedRight.add(b);
      }
    }
    matchBy((item) => barcode(item.ean), () => true);
    matchBy(descriptor, (a, b) => {
      const first = barcode(a.ean);
      const second = barcode(b.ean);
      return !first || !second || first === second;
    });
    return left.map((item, index) => [item, right[matches.get(index)]])
      .concat(right.filter((_, index) => !usedRight.has(index)).map((item) => [null, item]));
  }

  function storeCell(store, nodes) {
    const cell = document.createElement("div");
    cell.dataset.pairStore = store;
    cell.setAttribute("role", "group");
    cell.setAttribute("aria-label", labels[store]);
    const label = document.createElement("p");
    label.className = "catalog-pair-label";
    label.setAttribute("aria-hidden", "true");
    label.textContent = labels[store];
    cell.append(label, ...nodes);
    return cell;
  }

  function render(container, results) {
    const focused = container.contains(document.activeElement) ? document.activeElement : null;
    const fragment = document.createDocumentFragment();
    if (!document.getElementById("catalog-pair-toggle").checked) {
      const columns = document.createElement("div");
      columns.className = "catalog-independent";
      for (const store of stores) {
        const nodes = results[store].items.map((item) => item.node);
        const cell = storeCell(store, nodes);
        cell.hidden = !nodes.length;
        columns.append(cell);
      }
      if (stores.some((store) => results[store].items.length)) fragment.append(columns);
    } else for (const pair of pairItems(results.lenta.items, results.vv.items)) {
      const row = document.createElement("div");
      row.className = "catalog-pair";
      row.dataset.catalogPair = "";
      stores.forEach((store, index) => {
        const item = pair[index];
        let content;
        if (item) {
          content = item.node;
        } else {
          const placeholder = document.createElement("p");
          placeholder.className = "catalog-pair-missing";
          placeholder.textContent = missing[results[store].state];
          content = placeholder;
        }
        row.append(storeCell(store, [content]));
      });
      fragment.append(row);
    }
    container.replaceChildren(fragment);
    if (focused && container.contains(focused)) focused.focus({preventScroll: true});
  }

  return {pairItems, render};
})();

if (typeof module !== "undefined") module.exports = CatalogPairs;
