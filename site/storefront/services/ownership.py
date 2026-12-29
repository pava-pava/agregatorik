import uuid

from ..models import AccountOwner


def owner(request):
    if request.user.is_authenticated:
        return str(AccountOwner.objects.get_or_create(user=request.user)[0].owner_id)
    if "site_owner" not in request.session:
        request.session["site_owner"] = str(uuid.uuid4())
    return request.session["site_owner"]
