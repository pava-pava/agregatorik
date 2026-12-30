from agregatorik.model import parse, split_list

from .services.address_book import address_problem


def validate_purchase_input(address, text):
    """Validate site form rows without changing the shared bot/Mini App parser."""
    rows = [(number, product) for number, physical in enumerate(text.splitlines(), 1)
            for product in split_list(physical)]
    errors = []
    list_error = ""
    address_error = ""
    if not rows:
        list_error = "Добавьте хотя бы один продукт в список."
    elif len(rows) > 15:
        list_error = "В списке может быть не больше 15 продуктов."
    else:
        for number, value in rows:
            try:
                parse(value)
            except ValueError as exc:
                message = str(exc)
                if "одно количество" in message:
                    message = "Укажите одно количество для продукта, например «молоко 1 л»."
                elif "от 1 до 15" in message:
                    message = "Уточните название продукта и количество."
                errors.append({"line": number, "message": message})
    if not address.strip():
        address_error = "Укажите адрес доставки."
    else:
        address_error = address_problem(address)
    if list_error or errors or address_error:
        return [], errors, list_error, address_error
    # Per product validation above handles line errors and split_list gives the
    # same product boundaries as parse. Parse the entire list only once.
    return parse(text), [], "", ""


def posted_revision(request):
    try:
        return int(request.POST.get("revision", ""))
    except (TypeError, ValueError):
        return None
