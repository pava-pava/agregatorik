from django.http import JsonResponse
from django.views.decorators.http import require_POST

from agregatorik.stores import AddressError, StoreError, search_moscow_addresses, search_moscow_houses, search_moscow_streets

from .models import Purchase
from .services.live_search import LentaAddressError, search_public_lenta, search_public_vkusvill
from .services.ownership import owner


@require_POST
def address_search(request):
    try:
        if request.POST.get("street"):
            return JsonResponse({"addresses": search_moscow_houses(request.POST["street"])})
        value = request.POST.get("address", "")
        try:
            addresses = search_moscow_addresses(value)
        except AddressError:
            return JsonResponse({"addresses": [], "streets": search_moscow_streets(value)})
    except AddressError as exc:
        return JsonResponse({"error": str(exc)}, status=422)
    except StoreError:
        message = ("Не удалось загрузить дома. Укажите номер дома вручную или повторите поиск."
                   if request.POST.get("street") else "Не удалось найти адрес. Повторите поиск.")
        return JsonResponse({"error": message}, status=502)
    return JsonResponse({"addresses": addresses})


@require_POST
def public_catalog_search(request, store):
    query = " ".join(request.POST.get("q", "").split())
    if not query or len(query) > 160:
        return JsonResponse({"error": "Введите запрос до 160 символов."}, status=400)

    purchase_id = request.POST.get("purchase_id", "")
    revision = request.POST.get("revision", "")
    if purchase_id or revision:
        if any(not value.isascii() or not value.isdecimal() or len(value) > 18
               for value in (purchase_id, revision)):
            return JsonResponse({"error": "Некорректная версия списка."}, status=400)
        purchase_version = Purchase.objects.filter(pk=int(purchase_id), owner=owner(request),
                                                   revision=int(revision))
        if not purchase_version.exists():
            return JsonResponse({"error": "Список изменился."}, status=409)
    else:
        purchase_version = None

    address = " ".join(request.POST.get("address", "").split()) if store == "lenta" else ""
    if store == "lenta" and (not address or len(address) > 200):
        return JsonResponse({"error": "Укажите московский адрес доставки в списке."}, status=422)
    try:
        result = search_public_lenta(query, address) if store == "lenta" else {"items": search_public_vkusvill(query)}
    except LentaAddressError:
        return JsonResponse({"error": "Лента не подтвердила магазин по этому адресу."}, status=422)
    except StoreError:
        return JsonResponse({"error": "Не удалось загрузить каталог."}, status=502)
    if purchase_version is not None and not purchase_version.exists():
        return JsonResponse({"error": "Список изменился."}, status=409)
    return JsonResponse(result)
