from itertools import groupby
import json
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
import mimetypes

from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.db.models import F, Q
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from employees.access import active_employee_required, get_profile_for_request
from employees.countries import COUNTRY_DIAL_CODES
from employees.workspace import sidebar_for_stock_management

from .models import Item, ShelfItem, ShopItemPrice, ShopStock, StockEntrySource
from .services import (
    actionable_shops_for_profile,
    apply_serial_status,
    apply_stock_movement,
    build_item_management_row,
    build_item_price_list_document,
    build_item_price_list_pdf,
    build_stock_catalog_page,
    build_stock_print_document,
    build_stock_print_pdf,
    build_stock_print_xlsx,
    build_stock_report_pdf,
    check_serials_already_in_stock,
    create_item,
    delete_item,
    estimate_stock_print_a4_pages,
    pair_stock_print_a4_rows,
    list_stock_requests_for_profile,
    summarize_stock_requests_for_profile,
    LOW_STOCK_USAGE_WEEKS,
    search_available_serials,
    search_suppliers,
    threshold_from_weekly_avg as _threshold_from_weekly_avg,
    toggle_item_suspended,
    update_item,
    weekly_usage_avg_by_item_shop as _weekly_usage_avg_by_item_shop,
)

EMPTY_FORM = {
    "category": "",
    "name": "",
    "description": "",
    "minimum_selling_price": "",
    "shop_price": "",
    "pricing_mode": "single",
    "shop_prices": {},
    "sold_shops": {},
    "track_serial_number": False,
    "item_type": "single",
    "combo_components": [],
}


def _combo_components_from_post(post) -> list:
    """Echo the posted combo rows so a rejected form re-renders them."""
    ids = post.getlist("combo_item_id")
    names = post.getlist("combo_item_name")
    prices = post.getlist("combo_item_price")
    qtys = post.getlist("combo_qty")
    rows = []
    for index, raw_id in enumerate(ids):
        item_id = str(raw_id or "").strip()
        if not item_id.isdigit():
            continue
        rows.append(
            {
                "id": int(item_id),
                "name": names[index] if index < len(names) else "",
                "price": prices[index] if index < len(prices) else "",
                "qty": qtys[index] if index < len(qtys) else "1",
            }
        )
    return rows


@active_employee_required
@require_GET
def supplier_search_api(request):
    query = (request.GET.get("q") or "").strip()
    by = (request.GET.get("by") or "name").strip().lower()
    dial = (request.GET.get("dial") or "").strip()
    match = (request.GET.get("match") or "contains").strip().lower()
    results = search_suppliers(query=query, by=by, dial=dial, limit=8, match=match)
    return JsonResponse(
        {
            "ok": True,
            "match": match,
            "results": [
                {
                    "id": supplier.pk,
                    "name": supplier.name,
                    "dial": supplier.phone_country_code,
                    "iso": supplier.phone_country_iso or "KE",
                    "phone": supplier.phone_number,
                }
                for supplier in results
            ],
        }
    )


@active_employee_required
@require_GET
def serial_search_api(request):
    item_id = (request.GET.get("item_id") or "").strip()
    shop_id = (request.GET.get("shop_id") or "").strip()
    query = (request.GET.get("q") or "").strip()
    match = (request.GET.get("match") or "contains").strip().lower()
    exclude = request.GET.getlist("exclude") or []
    profile = get_profile_for_request(request)
    if profile is None:
        return JsonResponse({"ok": False, "error": "forbidden"}, status=403)
    allowed = {str(shop.pk) for shop in actionable_shops_for_profile(profile)}
    if shop_id and shop_id not in allowed:
        return JsonResponse({"ok": True, "results": [], "match": match})
    results = search_available_serials(
        item_id=item_id,
        shop_id=shop_id,
        query=query,
        exclude=exclude,
        limit=12,
        match=match,
    )
    return JsonResponse({"ok": True, "results": results, "match": match})


@active_employee_required
@require_GET
def serial_in_stock_check_api(request):
    """Live check: is this serial already available for stock-in?"""
    profile = get_profile_for_request(request)
    item_id = (request.GET.get("item_id") or "").strip()
    serials = request.GET.getlist("serial") or []
    if not serials:
        raw = (request.GET.get("q") or request.GET.get("serial") or "").strip()
        if raw:
            serials = [raw]
    found = check_serials_already_in_stock(item_id=item_id, serials=serials)
    from employees.models import SHOP_ASSIGNABLE_ROLES

    allowed_shop_ids = {
        shop.pk for shop in actionable_shops_for_profile(profile)
    } if profile is not None else set()
    shop_scoped = (
        profile is not None
        and getattr(profile, "role", None) in SHOP_ASSIGNABLE_ROLES
    )
    ordered = []
    seen = set()
    for raw in serials:
        serial = str(raw or "").strip().upper()
        if not serial or serial in seen:
            continue
        seen.add(serial)
        hit = found.get(serial)
        shop_name = (hit or {}).get("shop_name") or ""
        hit_shop_id = (hit or {}).get("shop_id")
        if hit and allowed_shop_ids and hit_shop_id not in allowed_shop_ids:
            if shop_scoped:
                # Do not confirm existence at shops outside allocation.
                hit = None
                shop_name = ""
            else:
                shop_name = "Another shop"
        ordered.append(
            {
                "serial": serial,
                "in_stock": bool(hit),
                "shop_name": shop_name,
            }
        )
        if len(ordered) >= 12:
            break
    return JsonResponse({"ok": True, "results": ordered})


def _pricing_shops_for_profile(profile):
    """Active shops the signed-in employee may price (allocated when shop-scoped)."""
    return actionable_shops_for_profile(profile)


def _serial_shops_for_profile(profile):
    """Shops the signed-in employee may see on serials pages."""
    return actionable_shops_for_profile(profile)


def _serial_shops_label(shops):
    if not shops:
        return "No allocated shops"
    if len(shops) == 1:
        return shops[0].name
    return f"{len(shops)} allocated shops"


def _shop_prices_from_post(post, shops) -> dict:
    prices = {}
    for shop in shops:
        raw = (post.get(f"shop_price_{shop.pk}") or "").strip()
        if raw:
            prices[str(shop.pk)] = raw
    return prices


def _sold_shops_from_post(post, shops) -> dict:
    form_sent = (post.get("sold_shops_present") or "").strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )
    if not form_sent:
        return {}
    return {
        str(shop.pk): (post.get(f"sold_in_shop_{shop.pk}") or "").strip().lower()
        in ("1", "true", "on", "yes")
        for shop in shops
    }


def _form_data_from_post(post, profile) -> dict:
    shops = _pricing_shops_for_profile(profile)
    pricing_mode = (post.get("pricing_mode") or "single").strip().lower()
    if pricing_mode not in ("single", "individual"):
        pricing_mode = "single"
    item_type = (post.get("item_type") or "single").strip().lower()
    if item_type not in ("single", "combo"):
        item_type = "single"
    return {
        "category": post.get("category", "").strip().upper(),
        "name": post.get("name", "").strip().upper(),
        "description": post.get("description", "").strip(),
        "minimum_selling_price": post.get("minimum_selling_price", "").strip(),
        "shop_price": post.get("shop_price", "").strip(),
        "pricing_mode": pricing_mode,
        "shop_prices": _shop_prices_from_post(post, shops),
        "sold_shops": _sold_shops_from_post(post, shops),
        "track_serial_number": (post.get("track_serial_number") or "").strip().lower()
        in ("1", "true", "on", "yes"),
        "item_type": item_type,
        "combo_components": _combo_components_from_post(post),
    }


def _form_data_from_item(item: Item) -> dict:
    shop_prices = {}
    sold_shops = {}
    for shop_id, price, is_sold in ShopItemPrice.objects.filter(
        item=item
    ).values_list("shop_id", "price", "is_sold"):
        shop_prices[str(shop_id)] = str(price)
        sold_shops[str(shop_id)] = is_sold
    combo_components = []
    if getattr(item, "is_combo", False):
        for leg in item.combo_components.select_related("component"):
            component = leg.component
            if component is None:
                continue
            combo_components.append(
                {
                    "id": component.pk,
                    "name": component.name,
                    "price": f"{component.resolve_list_price(None):.2f}",
                    "qty": format(leg.qty.normalize(), "f"),
                }
            )
    return {
        "category": item.category,
        "name": item.name,
        "description": item.description,
        "minimum_selling_price": str(item.minimum_selling_price),
        "shop_price": str(item.shop_price),
        "pricing_mode": "individual" if item.use_individual_shop_prices else "single",
        "shop_prices": shop_prices,
        "sold_shops": sold_shops,
        "track_serial_number": item.track_serial_number,
        "item_type": "combo" if getattr(item, "is_combo", False) else "single",
        "combo_components": combo_components,
    }


def _shop_price_display(item: Item, prices_by_item: dict) -> str:
    if not item.use_individual_shop_prices:
        return f"KSh {item.shop_price:.2f}"
    prices = prices_by_item.get(item.pk) or []
    if not prices:
        return f"KSh {item.shop_price:.2f}"
    low = min(prices)
    high = max(prices)
    if low == high:
        return f"KSh {low:.2f}"
    return f"KSh {low:.2f} – {high:.2f}"


def _shop_prices_json(item: Item, prices_map: dict) -> str:
    payload = {
        str(shop_id): f"{price:.2f}"
        for shop_id, price in (prices_map.get(item.pk) or {}).items()
    }
    if not payload and not item.use_individual_shop_prices:
        # Prefill all shops from global price when opening edit in individual mode later.
        return "{}"
    return json.dumps(payload)


def _validation_errors(exc: ValidationError) -> list:
    return exc.messages if hasattr(exc, "messages") else [str(exc)]


@require_http_methods(["GET", "POST"])
def item_management(request, profile, meta, module, page_sidebar):
    from employees.module_permissions import (
        module_capabilities,
        require_module_permission,
    )
    from employees.workspace import item_management_url

    mode = (request.GET.get("mode") or "view").strip().lower()
    if mode not in {"view", "discounts", "activity-audits", "suspended", "images"}:
        mode = "view"
    if mode == "discounts":
        return item_discounts(request, profile, meta, module)
    if mode == "activity-audits":
        return item_activity_audits(request, profile, meta, module)
    if mode == "suspended":
        return item_suspended(request, profile, meta, module)
    if mode == "images":
        return item_images(request, profile, meta, module)

    form_data = dict(EMPTY_FORM)
    form_errors = []
    open_register_modal = False
    open_edit_modal = False
    edit_item = None
    caps = module_capabilities(profile, "item-management")
    from shops.services import get_company_pos_settings

    combo_items_enabled = getattr(
        get_company_pos_settings(), "enable_combo_items", True
    )

    if request.method == "POST":
        action = (request.POST.get("action") or "register").strip()
        item_id = (request.POST.get("item_id") or "").strip()
        denied = require_module_permission(
            request,
            profile,
            "item-management",
            "toggle_suspend" if action == "suspend" else action,
            as_json=_wants_json_response(request),
        )
        if denied is not None:
            return denied

        if action == "register":
            form_data = _form_data_from_post(request.POST, profile)
            editable_shop_ids = {
                shop.pk for shop in _pricing_shops_for_profile(profile)
            }
            try:
                create_item(
                    profile,
                    request.POST,
                    request.FILES,
                    editable_shop_ids=editable_shop_ids,
                )
            except ValidationError as exc:
                form_errors = _validation_errors(exc)
                open_register_modal = True
            else:
                messages.success(request, f"Item “{form_data['name']}” registered successfully.")
                return redirect(request.path)

        elif action == "edit":
            try:
                edit_item = Item.objects.get(pk=item_id)
            except (Item.DoesNotExist, TypeError, ValueError):
                if _wants_json_response(request):
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": (
                                "This item no longer exists — it may have "
                                "been deleted. Refresh the list and try again."
                            ),
                            "code": "item_missing",
                            "item_id": item_id,
                        },
                        status=404,
                    )
                raise Http404("Item not found.")
            form_data = _form_data_from_post(request.POST, profile)
            editable_shop_ids = {
                shop.pk for shop in _pricing_shops_for_profile(profile)
            }
            try:
                update_item(
                    edit_item,
                    request.POST,
                    request.FILES,
                    editable_shop_ids=editable_shop_ids,
                    actor=profile,
                )
            except ValidationError as exc:
                if _wants_json_response(request):
                    return JsonResponse(
                        {"ok": False, "errors": _validation_errors(exc)},
                        status=400,
                    )
                form_errors = _validation_errors(exc)
                open_edit_modal = True
            else:
                if _wants_json_response(request):
                    return JsonResponse(
                        {
                            "ok": True,
                            "message": (
                                f"Item “{edit_item.name}” updated successfully."
                            ),
                            "item": build_item_management_row(
                                edit_item,
                                shops=_pricing_shops_for_profile(profile),
                            ),
                        }
                    )
                messages.success(request, f"Item “{form_data['name']}” updated successfully.")
                return redirect(request.path)

        elif action == "toggle_suspend":
            item = get_object_or_404(Item, pk=item_id)
            if item.is_suspended:
                messages.info(
                    request,
                    f"Item “{item.name}” is already suspended — "
                    "unsuspend it from the Suspended items page.",
                )
            else:
                toggle_item_suspended(item, actor=profile)
                messages.success(request, f"Item “{item.name}” suspended.")
            return redirect(request.path)

        elif action == "suspend":
            item = get_object_or_404(Item, pk=item_id)
            if not item.is_suspended:
                toggle_item_suspended(item, actor=profile)
            messages.success(request, f"Item “{item.name}” suspended.")
            return redirect(request.path)

        elif action == "delete":
            item = get_object_or_404(Item, pk=item_id)
            if not item.is_suspended:
                toggle_item_suspended(item, actor=profile)
            messages.info(
                request,
                f"Item “{item.name}” suspended — clear its stock, then "
                "delete it from the Suspended items page.",
            )
            return redirect(request.path)

        else:
            messages.error(request, "Unknown action.")
            return redirect(request.path)
    else:
        denied = require_module_permission(request, profile, "item-management", "view")
        if denied is not None:
            return denied

    pricing_shops = _pricing_shops_for_profile(profile)
    edit_pricing_shops = pricing_shops
    from employees.access import role_url_segment
    from employees.workspace import sidebar_for_item_management

    item_count = Item.objects.filter(is_suspended=False).count()
    item_categories = [
        category
        for category in (
            Item.objects.filter(is_suspended=False)
            .order_by("category")
            .values_list("category", flat=True)
            .distinct()
        )
        if category
    ]
    item_catalog_url = reverse(
        "employees:item_management_catalog",
        kwargs={"role_segment": role_url_segment(profile.role)},
    )
    item_price_list_url = reverse(
        "employees:item_management_price_list",
        kwargs={"role_segment": role_url_segment(profile.role)},
    )
    page_sidebar = sidebar_for_item_management(
        profile.role, profile=profile, active_mode="view"
    )

    # Shelf mode (Shelf or Both): the page gains an Item stock / Shelf stock
    # tab bar. Shelf-only mode lands on the shelf list; Both defaults to items.
    from employees.module_permissions import employee_may
    from shops.services import get_company_pos_settings

    pos = get_company_pos_settings()
    shelf_tabs_enabled = bool(
        getattr(pos, "enable_shelf_mode", False)
    ) and employee_may(profile, "my-shop", "shelf_stock")
    item_tab = "items"
    if shelf_tabs_enabled:
        wanted_tab = (request.GET.get("tab") or "").strip().lower()
        if wanted_tab in {"items", "shelf"}:
            item_tab = wanted_tab
        elif not getattr(pos, "enable_stock_tracking", True):
            item_tab = "shelf"
    shelf_sections = []
    if item_tab == "shelf":
        from employees.store_stock_views import shelf_mode_shops

        from .shelf_stock_services import list_shelf_items

        scoped_shop_ids = {shop.pk for shop in actionable_shops_for_profile(profile)}
        for shop in shelf_mode_shops():
            if scoped_shop_ids and shop.pk not in scoped_shop_ids:
                continue
            rows = list_shelf_items(shop=shop)
            shelf_sections.append({"shop": shop, "rows": rows})

    return render(
        request,
        "items/item_management.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "shelf_tabs_enabled": shelf_tabs_enabled,
            "item_tab": item_tab,
            "shelf_sections": shelf_sections,
            "items_by_category": [],
            "item_count": item_count,
            "item_categories": item_categories,
            "use_item_catalog_api": True,
            "item_catalog_url": item_catalog_url,
            "item_price_list_url": item_price_list_url,
            "pricing_shops": pricing_shops,
            "edit_pricing_shops": edit_pricing_shops,
            "form_data": form_data,
            "form_errors": form_errors,
            "open_register_modal": open_register_modal,
            "open_edit_modal": open_edit_modal,
            "edit_item": edit_item,
            "combo_items_enabled": combo_items_enabled,
            "module_permissions": caps,
            "item_discounts_url": item_management_url(profile.role, "discounts"),
            "item_images_url": item_management_url(profile.role, "images"),
            "item_suspended_url": item_management_url(profile.role, "suspended"),
            "item_activity_audits_url": item_management_url(
                profile.role, "activity-audits"
            ),
        },
    )


@require_http_methods(["GET", "POST"])
def item_discounts(request, profile, meta, module):
    """List items with sale/credit qty advice and editable wholesale discounts."""
    from decimal import Decimal, InvalidOperation

    from employees.module_permissions import (
        employee_may,
        module_capabilities,
        require_module_permission,
    )
    from employees.workspace import item_management_url, sidebar_for_item_management

    from .services import (
        item_wholesale_sale_advice,
        session_average_buying_prices_for_items,
        suggest_wholesale_unit_price,
    )

    denied = require_module_permission(request, profile, "item-management", "view")
    if denied is not None:
        return denied

    can_edit = employee_may(profile, "item-management", "edit")
    wants_json = (
        "application/json" in (request.headers.get("Accept") or "").lower()
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or (request.POST.get("ajax") or "") == "1"
    )

    if request.method == "POST":
        if not can_edit:
            if wants_json:
                return JsonResponse(
                    {"ok": False, "error": "You cannot edit item discounts."},
                    status=403,
                )
            messages.error(request, "You cannot edit item discounts.")
            return redirect(item_management_url(profile.role, "discounts"))

        action = (request.POST.get("action") or "save_discount").strip()
        if action != "save_discount":
            if wants_json:
                return JsonResponse({"ok": False, "error": "Unknown action."}, status=400)
            messages.error(request, "Unknown action.")
            return redirect(item_management_url(profile.role, "discounts"))

        item_id = (request.POST.get("item_id") or "").strip()
        item = get_object_or_404(Item.objects.filter(is_suspended=False), pk=item_id)
        list_price = item.shop_price or Decimal("0")
        min_price = item.minimum_selling_price or Decimal("0")

        def _parse_qty(raw, *, label, minimum=0):
            try:
                value = int(str(raw or "").strip() or "0")
            except (TypeError, ValueError) as exc:
                raise ValidationError(f"{label} must be a whole number.") from exc
            if value < minimum:
                raise ValidationError(f"{label} must be at least {minimum}.")
            return value

        def _parse_amount(raw, *, label):
            text = str(raw or "").strip() or "0"
            try:
                value = Decimal(text)
            except (InvalidOperation, ValueError) as exc:
                raise ValidationError(f"{label} must be a valid amount.") from exc
            if value < 0:
                raise ValidationError(f"{label} cannot be negative.")
            return value.quantize(Decimal("0.01"))

        try:
            wholesale_from_qty = _parse_qty(
                request.POST.get("wholesale_from_qty")
                or request.POST.get("discount_min_qty"),
                label="Wholesale from quantity",
                minimum=0,
            )
            # Prefer absolute wholesale price; fall back to legacy amount-off.
            raw_wholesale = (request.POST.get("wholesale_price") or "").strip()
            if raw_wholesale != "":
                wholesale_price = _parse_amount(
                    raw_wholesale, label="Wholesale price"
                )
                if wholesale_from_qty <= 0 and wholesale_price > 0:
                    raise ValidationError(
                        "Enter the quantity from which wholesale price starts."
                    )
                if wholesale_from_qty > 0:
                    if wholesale_price <= 0:
                        raise ValidationError(
                            "Enter the wholesale price after discount."
                        )
                    if list_price > 0 and wholesale_price >= list_price:
                        raise ValidationError(
                            "Wholesale price must be below the list selling price "
                            f"(KSh {list_price})."
                        )
                    if wholesale_price < min_price:
                        raise ValidationError(
                            "Wholesale price cannot be below the minimum "
                            f"selling price (KSh {min_price})."
                        )
                    avg_buy = session_average_buying_prices_for_items(
                        [item.pk],
                        shop_ids=[
                            shop.pk for shop in _pricing_shops_for_profile(profile)
                        ]
                        or None,
                    ).get(item.pk)
                    if avg_buy and wholesale_price <= avg_buy:
                        raise ValidationError(
                            "Wholesale price must stay above the average buying "
                            f"price (KSh {avg_buy})."
                        )
                    discount_amount = (
                        (list_price - wholesale_price).quantize(Decimal("0.01"))
                        if list_price > 0
                        else Decimal("0.00")
                    )
                else:
                    discount_amount = Decimal("0.00")
                    wholesale_price = list_price
            else:
                discount_amount = _parse_amount(
                    request.POST.get("discount_amount"),
                    label="Discount amount",
                )
                if wholesale_from_qty > 0 and discount_amount <= 0:
                    raise ValidationError(
                        "Enter a wholesale price when a quantity threshold is set."
                    )
                if discount_amount > 0 and wholesale_from_qty <= 0:
                    raise ValidationError(
                        "Enter the quantity from which wholesale price starts."
                    )
                wholesale_price = (
                    (list_price - discount_amount).quantize(Decimal("0.01"))
                    if list_price > 0
                    else Decimal("0.00")
                )
                if discount_amount > 0 and wholesale_price < min_price:
                    raise ValidationError(
                        f"Wholesale price would put “{item.name}” below the "
                        f"minimum selling price (KSh {min_price})."
                    )

            # Keep avg_buy_qty aligned with live sale/credit average when available.
            shops_for_advice = list(_pricing_shops_for_profile(profile))
            advice = item_wholesale_sale_advice(
                [item.pk],
                shop_ids=[shop.pk for shop in shops_for_advice] or None,
            ).get(item.pk) or {}
            avg_sold = advice.get("avg_sold_qty") or 0
            avg_buy_qty = max(1, int(float(avg_sold) + 0.5)) if avg_sold else max(
                1, int(item.avg_buy_qty or 1)
            )
        except ValidationError as exc:
            errors = [
                str(message)
                for message in (
                    exc.messages if hasattr(exc, "messages") else [exc]
                )
            ]
            if wants_json:
                return JsonResponse(
                    {"ok": False, "error": errors[0] if errors else "Invalid input."},
                    status=400,
                )
            for error in errors:
                messages.error(request, error)
            return redirect(item_management_url(profile.role, "discounts"))

        before_discount_min_qty = int(item.discount_min_qty or 0)
        before_discount_amount = item.discount_amount or Decimal("0")
        item.avg_buy_qty = avg_buy_qty
        item.discount_min_qty = wholesale_from_qty
        item.discount_amount = discount_amount
        item.save(
            update_fields=[
                "avg_buy_qty",
                "discount_min_qty",
                "discount_amount",
                "updated_at",
            ]
        )
        from items.activity_audit import log_item_discount_updated

        log_item_discount_updated(
            item,
            actor=profile,
            before={
                "discount_min_qty": before_discount_min_qty,
                "discount_amount": f"{before_discount_amount:.2f}",
            },
        )

        payload = {
            "ok": True,
            "item_id": item.pk,
            "avg_buy_qty": item.avg_buy_qty,
            "wholesale_from_qty": item.discount_min_qty,
            "discount_min_qty": item.discount_min_qty,
            "discount_amount": f"{item.discount_amount:.2f}",
            "wholesale_price": f"{wholesale_price:.2f}",
            "volume_price": f"{item.volume_unit_price(list_price, item.discount_min_qty or 1):.2f}",
        }
        if wants_json:
            return JsonResponse(payload)
        messages.success(request, f"Wholesale discount saved for “{item.name}”.")
        return redirect(item_management_url(profile.role, "discounts"))

    shops = list(_pricing_shops_for_profile(profile))
    items = list(
        Item.objects.filter(is_suspended=False)
        .only(
            "id",
            "category",
            "name",
            "description",
            "minimum_selling_price",
            "shop_price",
            "use_individual_shop_prices",
            "avg_buy_qty",
            "discount_min_qty",
            "discount_amount",
            "is_suspended",
            "image",
        )
        .order_by("category", "name")
    )
    item_ids = [item.pk for item in items]
    allowed_shop_ids = {shop.pk for shop in shops}
    sale_advice = item_wholesale_sale_advice(
        item_ids,
        shop_ids=list(allowed_shop_ids) or None,
    )
    avg_buy_prices = session_average_buying_prices_for_items(
        item_ids,
        shop_ids=list(allowed_shop_ids) or None,
    )

    discount_rows = []
    for item in items:
        advice = sale_advice.get(item.pk) or {}
        list_price = item.shop_price or Decimal("0")
        discount_amount = item.discount_amount or Decimal("0")
        wholesale_price = (
            (list_price - discount_amount).quantize(Decimal("0.01"))
            if discount_amount > 0 and list_price > 0
            else list_price
        )
        avg_buy = avg_buy_prices.get(item.pk)
        suggested_from = int(advice.get("suggested_from_qty") or 0)
        suggested_wholesale = suggest_wholesale_unit_price(
            list_price=list_price,
            minimum_selling_price=item.minimum_selling_price,
            avg_buy_price=avg_buy,
            historical_price=advice.get("suggested_wholesale_price"),
        )
        # Still advise a from-qty when we have a valid price band but no sales yet.
        if suggested_wholesale is not None and suggested_from <= 0:
            suggested_from = max(2, int(item.avg_buy_qty or 2))
        buy_floor = f"{avg_buy:.2f}" if avg_buy else ""
        sell_ceiling = f"{list_price:.2f}" if list_price else ""
        discount_rows.append(
            {
                "item": item,
                "avg_buy_price": buy_floor,
                "avg_sold_qty": advice.get("avg_sold_qty") or 0,
                "transaction_count": advice.get("transaction_count")
                or advice.get("line_count")
                or 0,
                "suggested_from_qty": suggested_from,
                "suggested_wholesale_price": (
                    f"{suggested_wholesale:.2f}" if suggested_wholesale is not None else ""
                ),
                "advice_band_label": (
                    f"KSh {buy_floor} – {sell_ceiling}"
                    if buy_floor and sell_ceiling and suggested_wholesale is not None
                    else ""
                ),
                "wholesale_from_qty": int(item.discount_min_qty or 0),
                "wholesale_price": f"{wholesale_price:.2f}",
                "list_price": f"{list_price:.2f}",
                "has_volume_discount": bool(
                    int(item.discount_min_qty or 0) > 0 and discount_amount > 0
                ),
            }
        )

    page_sidebar = sidebar_for_item_management(
        profile.role, profile=profile, active_mode="discounts"
    )
    meta = {
        **meta,
        "title": "Item discounts",
        "headline": "Item discounts",
        "summary": (
            "Sale and credit history advises wholesale quantity and price; "
            "set where wholesale starts and the price after discount."
        ),
    }

    return render(
        request,
        "items/item_discounts.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "discount_rows": discount_rows,
            "item_count": len(discount_rows),
            "item_management_url": item_management_url(profile.role, "view"),
            "can_edit_discounts": can_edit,
            "module_permissions": module_capabilities(profile, "item-management"),
        },
    )


@require_http_methods(["GET"])
def item_activity_audits(request, profile, meta, module):
    """Item-management activity audits with period, shop, and employee filters."""
    from employees.models import EmployeeProfile, EmployeeStatus
    from employees.module_permissions import require_module_permission
    from employees.workspace import item_management_url, sidebar_for_item_management

    from items.activity_audit import build_item_activity_audits

    denied = require_module_permission(request, profile, "item-management", "view")
    if denied is not None:
        return denied

    range_type, day_start, day_end, filter_context = _report_range_bounds(request)
    filter_shops = list(_pricing_shops_for_profile(profile))
    shops_by_id = {shop.pk: shop for shop in filter_shops}

    try:
        shop_filter_id = int(request.GET.get("shop_id") or 0)
    except (TypeError, ValueError):
        shop_filter_id = 0
    if shop_filter_id and shop_filter_id not in shops_by_id:
        shop_filter_id = 0

    try:
        employee_filter_id = int(request.GET.get("employee_id") or 0)
    except (TypeError, ValueError):
        employee_filter_id = 0

    kind_filter = (request.GET.get("kind") or "all").strip().lower()

    filter_employees = list(
        EmployeeProfile.objects.filter(status=EmployeeStatus.ACTIVE)
        .select_related("user")
        .order_by("employee_id")[:300]
    )
    if employee_filter_id and not any(
        emp.pk == employee_filter_id for emp in filter_employees
    ):
        employee_filter_id = 0

    trail = build_item_activity_audits(
        profile=profile,
        request=request,
        start=day_start,
        end=day_end,
        shop_id=shop_filter_id,
        employee_id=employee_filter_id,
        kind=kind_filter,
        shops=filter_shops,
        employees=filter_employees,
    )

    range_labels = {
        "day": "Single day",
        "period": "Period",
        "month": "Month",
        "year": "Year",
    }
    page_sidebar = sidebar_for_item_management(
        profile.role, profile=profile, active_mode="activity-audits"
    )
    meta = {
        **meta,
        "title": "Activity analytics",
        "headline": "Activity analytics",
        "summary": (
            "Register, edit, suspend, and delete actions from employee login, "
            "filterable by period, shop, and employee."
        ),
    }

    return render(
        request,
        "items/item_activity_audits.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "headline": "Activity analytics",
            "lead": meta["summary"],
            "item_management_url": item_management_url(profile.role, "view"),
            "report_range": filter_context["report_range"],
            "report_range_label": range_labels.get(range_type, "Day"),
            "report_period_label": filter_context.get("report_period_label") or "",
            "report_date_value": filter_context["report_date_value"],
            "report_date_from": filter_context["report_date_from"],
            "report_date_to": filter_context["report_date_to"],
            "report_month_value": filter_context["report_month_value"],
            "report_year_value": filter_context["report_year_value"],
            **trail,
        },
    )


def _delete_suspended_items(items, *, actor):
    """Force-delete suspended items; return (deleted, written_off, skipped_names)."""
    deleted = 0
    written_total = Decimal("0")
    skipped = []
    for item in items:
        name = item.name
        try:
            written_total += (
                delete_item(item, actor=actor, force=True) or Decimal("0")
            )
        except ValidationError:
            skipped.append(name)
            continue
        deleted += 1
    return deleted, written_total, skipped


@require_http_methods(["GET", "POST"])
def item_suspended(request, profile, meta, module):
    """Suspended items with per-shop on-hand stock and an unsuspend action."""
    from decimal import Decimal

    from employees.module_permissions import (
        employee_may,
        module_capabilities,
        require_module_permission,
    )
    from employees.workspace import item_management_url, sidebar_for_item_management

    suspended_url = item_management_url(profile.role, "suspended")

    if request.method == "POST":
        action = (request.POST.get("action") or "unsuspend").strip()
        denied = require_module_permission(
            request,
            profile,
            "item-management",
            "delete"
            if action in {"delete", "delete_all", "delete_bulk"}
            else "toggle_suspend",
        )
        if denied is not None:
            return denied
        item_id = (request.POST.get("item_id") or "").strip()
        if action == "unsuspend":
            item = get_object_or_404(Item, pk=item_id)
            if item.is_suspended:
                toggle_item_suspended(item, actor=profile)
            messages.success(request, f"Item “{item.name}” unsuspended.")
            return redirect(suspended_url)
        if action == "unsuspend_bulk":
            items = list(
                Item.objects.filter(
                    is_suspended=True, pk__in=request.POST.getlist("item_id")
                )
            )
            for item in items:
                toggle_item_suspended(item, actor=profile)
            if items:
                messages.success(
                    request,
                    f"{len(items)} item{'s' if len(items) != 1 else ''} unsuspended.",
                )
            else:
                messages.info(request, "Select at least one suspended item.")
            return redirect(suspended_url)
        if action == "delete":
            item = get_object_or_404(
                Item.objects.filter(is_suspended=True), pk=item_id
            )
            name = item.name
            try:
                written_off = delete_item(item, actor=profile, force=True)
            except ValidationError as exc:
                for msg in _validation_errors(exc):
                    messages.error(request, msg)
                return redirect(suspended_url)
            if written_off:
                messages.success(
                    request,
                    f"Item “{name}” deleted — "
                    f"{format(written_off.normalize(), 'f')} units written off.",
                )
            else:
                messages.success(request, f"Item “{name}” deleted.")
            return redirect(suspended_url)
        if action in {"delete_all", "delete_bulk"}:
            if action == "delete_bulk":
                items = list(
                    Item.objects.filter(
                        is_suspended=True,
                        pk__in=request.POST.getlist("item_id"),
                    ).order_by("pk")
                )
                if not items:
                    messages.info(
                        request, "Select at least one suspended item to delete."
                    )
                    return redirect(suspended_url)
            else:
                items = list(
                    Item.objects.filter(is_suspended=True).order_by("pk")
                )
            deleted, written_total, skipped = _delete_suspended_items(
                items, actor=profile
            )
            if deleted:
                detail = f"{deleted} suspended item{'s' if deleted != 1 else ''} deleted."
                if written_total:
                    detail += (
                        f" {format(written_total.normalize(), 'f')} units "
                        "written off."
                    )
                messages.success(request, detail)
            if skipped:
                shown = ", ".join(skipped[:5])
                extra = f" +{len(skipped) - 5} more" if len(skipped) > 5 else ""
                messages.error(
                    request,
                    f"Could not delete {len(skipped)} item"
                    f"{'s' if len(skipped) != 1 else ''}: {shown}{extra}.",
                )
            if not deleted and not skipped:
                messages.info(request, "No suspended items to delete.")
            return redirect(suspended_url)
        messages.error(request, "Unknown action.")
        return redirect(suspended_url)

    denied = require_module_permission(request, profile, "item-management", "view")
    if denied is not None:
        return denied

    can_toggle = employee_may(profile, "item-management", "toggle_suspend")
    can_delete = employee_may(profile, "item-management", "delete")
    stock_shops = list(_pricing_shops_for_profile(profile))
    shop_ids = [shop.pk for shop in stock_shops]

    items = list(Item.objects.filter(is_suspended=True).order_by("category", "name"))
    item_ids = [item.pk for item in items]

    qty_map = {}
    stocked_item_ids = set()
    if item_ids:
        stock_qs = ShopStock.objects.filter(item_id__in=item_ids)
        if shop_ids:
            stock_qs = stock_qs.filter(shop_id__in=shop_ids)
        for item_id, shop_id, qty in stock_qs.values_list(
            "item_id", "shop_id", "quantity"
        ):
            qty_map.setdefault(item_id, {})[shop_id] = qty
        stocked_item_ids = set(
            ShopStock.objects.filter(item_id__in=item_ids, quantity__gt=0)
            .values_list("item_id", flat=True)
        )

    suspended_rows = []
    for item in items:
        per_shop = qty_map.get(item.pk) or {}
        total = sum(per_shop.values(), Decimal("0"))
        suspended_rows.append(
            {
                "item": item,
                "has_stock": item.pk in stocked_item_ids,
                "shop_stock_rows": [
                    {
                        "shop_id": shop.pk,
                        "shop_name": shop.name,
                        "quantity": format(
                            (per_shop.get(shop.pk) or Decimal("0")).normalize(), "f"
                        ),
                        "has_stock": (per_shop.get(shop.pk) or 0) > 0,
                    }
                    for shop in stock_shops
                ],
                "total_qty": format(total.normalize(), "f"),
            }
        )

    page_sidebar = sidebar_for_item_management(
        profile.role, profile=profile, active_mode="suspended"
    )
    meta = {
        **meta,
        "title": "Suspended items",
        "headline": "Suspended items",
        "summary": (
            "Items suspended from sale with on-hand stock per shop; "
            "unsuspend to make an item sellable again."
        ),
    }

    return render(
        request,
        "items/item_suspended.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "suspended_rows": suspended_rows,
            "stock_shops": stock_shops,
            "item_count": len(suspended_rows),
            "item_management_url": item_management_url(profile.role, "view"),
            "can_toggle_suspend": can_toggle,
            "can_delete": can_delete,
            "module_permissions": module_capabilities(profile, "item-management"),
        },
    )


@require_http_methods(["GET", "POST"])
def item_images(request, profile, meta, module):
    """Bulk item image update — one upload applied to picked items or a category."""
    from employees.module_permissions import (
        employee_may,
        module_capabilities,
        require_module_permission,
    )
    from employees.workspace import item_management_url, sidebar_for_item_management

    from .services import (
        ALLOWED_IMAGE_TYPES,
        MAX_IMAGE_BYTES,
        apply_image_to_items,
    )

    images_url = item_management_url(profile.role, "images")

    if request.method == "POST":
        denied = require_module_permission(
            request, profile, "item-management", "edit"
        )
        if denied is not None:
            return denied
        action = (request.POST.get("action") or "update_images").strip()
        if action != "update_images":
            messages.error(request, "Unknown action.")
            return redirect(images_url)

        image = request.FILES.get("image")
        errors = []
        if image is None:
            errors.append("Choose an image to upload.")
        elif image.content_type not in ALLOWED_IMAGE_TYPES:
            errors.append("Item image must be JPG, PNG, WEBP, or GIF.")
        elif image.size > MAX_IMAGE_BYTES:
            errors.append("Item image must be 5 MB or smaller.")

        scope = (request.POST.get("apply_scope") or "items").strip().lower()
        items = []
        if scope == "category":
            category = (request.POST.get("category") or "").strip()
            if category:
                items = list(
                    Item.objects.filter(
                        category__iexact=category, is_suspended=False
                    )
                    .order_by("name")
                    .prefetch_related("shop_prices")
                )
            else:
                errors.append("Choose the category to update.")
        else:
            ids = []
            seen = set()
            for raw in request.POST.getlist("item_id"):
                try:
                    pk = int(str(raw).strip())
                except (TypeError, ValueError):
                    continue
                if pk > 0 and pk not in seen:
                    seen.add(pk)
                    ids.append(pk)
            if ids:
                items = list(
                    Item.objects.filter(pk__in=ids, is_suspended=False)
                    .order_by("category", "name")
                    .prefetch_related("shop_prices")
                )
        if not errors and not items:
            errors.append("Select at least one item to update.")

        if errors:
            for error in errors:
                messages.error(request, error)
            return redirect(images_url)

        updated = apply_image_to_items(items, image, actor=profile)
        messages.success(
            request,
            f"Image updated on {updated} item{'s' if updated != 1 else ''}.",
        )
        return redirect(images_url)

    denied = require_module_permission(request, profile, "item-management", "view")
    if denied is not None:
        return denied

    can_edit = employee_may(profile, "item-management", "edit")
    items = list(
        Item.objects.filter(is_suspended=False).order_by("category", "name")
    )
    item_groups = []
    for category, group_items in groupby(
        items, key=lambda item: item.category or ""
    ):
        rows = list(group_items)
        item_groups.append(
            {
                "category": category or "Uncategorised",
                "items": rows,
                "count": len(rows),
            }
        )

    page_sidebar = sidebar_for_item_management(
        profile.role, profile=profile, active_mode="images"
    )
    meta = {
        **meta,
        "title": "Item images",
        "headline": "Item images",
        "summary": (
            "Upload one image and apply it to selected items "
            "or a whole category."
        ),
    }

    return render(
        request,
        "items/item_images.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "item_groups": item_groups,
            "item_count": len(items),
            "item_management_url": item_management_url(profile.role, "view"),
            "can_edit_images": can_edit,
            "module_permissions": module_capabilities(profile, "item-management"),
        },
    )


@active_employee_required
@require_http_methods(["GET"])
def item_management_catalog(request, role_segment):
    """Paginated item-management catalog."""
    from employees.access import get_profile_for_request, role_url_segment
    from employees.module_permissions import require_module_permission

    from .services import build_item_management_catalog_page

    profile = get_profile_for_request(request)
    if profile is None or not profile.is_active_employee:
        return JsonResponse({"ok": False, "error": "forbidden"}, status=403)
    if role_url_segment(profile.role) != role_segment:
        return JsonResponse({"ok": False, "error": "forbidden"}, status=403)

    denied = require_module_permission(
        request, profile, "item-management", "view", as_json=True
    )
    if denied is not None:
        return denied

    payload = build_item_management_catalog_page(
        q=request.GET.get("q") or "",
        page=request.GET.get("page") or 1,
        page_size=request.GET.get("page_size") or 48,
        sort=request.GET.get("sort") or "category",
        shops=_pricing_shops_for_profile(profile),
    )
    return JsonResponse(payload)


@active_employee_required
@require_GET
def item_management_price_list(request, role_segment):
    """Printable / downloadable list of all items with min and shop prices."""
    from employees.access import get_profile_for_request, role_url_segment
    from employees.module_permissions import require_module_permission
    from shops.services import get_company_profile
    from django.utils import timezone

    profile = get_profile_for_request(request)
    if profile is None or not profile.is_active_employee:
        raise Http404("Not found.")
    if role_url_segment(profile.role) != role_segment:
        raise Http404("Not found.")

    denied = require_module_permission(request, profile, "item-management", "view")
    if denied is not None:
        return denied

    shops = list(_pricing_shops_for_profile(profile))
    document = build_item_price_list_document(shops=shops)
    company = get_company_profile()
    company_name = (getattr(company, "name", None) or "").strip() or "MY-SHOP"
    printed_at = timezone.localtime()
    as_download = (request.GET.get("download") or "").strip() == "1"

    if as_download:
        pdf_bytes = build_item_price_list_pdf(
            document=document,
            company_name=company_name,
            printed_at=printed_at,
        )
        stamp = printed_at.strftime("%Y-%m-%d")
        filename = f"item-price-list-{stamp}.pdf"
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        response["Content-Length"] = str(len(pdf_bytes))
        return response

    return render(
        request,
        "items/item_price_list.html",
        {
            "document": document,
            "paper": "a4",
            "error": "",
            "printed_at": printed_at,
            "company_name": company_name,
            "a4_page_estimate": document.get("a4_page_estimate")
            or estimate_stock_print_a4_pages(document),
            "auto_print": (request.GET.get("auto") or "").strip() == "1",
            "download_url": (
                f"{request.path}?download=1"
            ),
        },
    )


def _parse_request_shop_ids(request, *, allow_csv=True):
    """Collect shop ids from repeated shop_id params and optional shop_ids CSV."""
    raw_values = []
    if hasattr(request, "GET"):
        raw_values.extend(request.GET.getlist("shop_id"))
        if allow_csv and request.GET.get("shop_ids"):
            raw_values.append(request.GET.get("shop_ids"))
    if request.method == "POST":
        raw_values.extend(request.POST.getlist("shop_id"))
        filter_csv = (request.POST.get("filter_shop_ids") or "").strip()
        if filter_csv:
            raw_values.append(filter_csv)
        if allow_csv and request.POST.get("shop_ids"):
            raw_values.append(request.POST.get("shop_ids"))

    ids = []
    seen = set()
    for raw in raw_values:
        parts = [raw] if isinstance(raw, int) else str(raw or "").replace(";", ",").split(",")
        for part in parts:
            value = str(part).strip()
            if not value or value in seen:
                continue
            seen.add(value)
            ids.append(value)
    return ids


def _stock_redirect(
    path,
    mode,
    *,
    shop_id="",
    shop_ids=None,
    requested_from_shop_id="",
    flow="",
):
    from urllib.parse import urlencode

    params = [("mode", mode)]
    ids = []
    if shop_ids:
        ids = [str(sid).strip() for sid in shop_ids if str(sid).strip()]
    elif shop_id:
        ids = [str(shop_id).strip()]
    for sid in ids:
        params.append(("shop_id", sid))
    if mode == "request" and requested_from_shop_id:
        params.append(("requested_from_shop_id", str(requested_from_shop_id)))
    if mode == "request" and flow in ("trade_out", "trade_in"):
        params.append(("flow", flow))
    return redirect(f"{path}?{urlencode(params)}")


def _stock_next_url(
    path,
    mode,
    *,
    shop_id="",
    shop_ids=None,
    requested_from_shop_id="",
    flow="",
):
    from urllib.parse import urlencode

    params = [("mode", mode)]
    ids = []
    if shop_ids:
        ids = [str(sid).strip() for sid in shop_ids if str(sid).strip()]
    elif shop_id:
        ids = [str(shop_id).strip()]
    for sid in ids:
        params.append(("shop_id", sid))
    if mode == "request" and requested_from_shop_id:
        params.append(("requested_from_shop_id", str(requested_from_shop_id)))
    if mode == "request" and flow in ("trade_out", "trade_in"):
        params.append(("flow", flow))
    return f"{path}?{urlencode(params)}"


def _shop_shelf_mode_enabled(shop) -> bool:
    from shops.services import get_effective_pos_settings

    return bool(
        getattr(get_effective_pos_settings(shop), "enable_shelf_mode", False)
    )


def _shop_stock_tracking_enabled(shop) -> bool:
    """Catalog stock only applies when the shop tracks item stock."""
    from shops.services import get_effective_pos_settings

    return bool(
        getattr(
            get_effective_pos_settings(shop), "enable_stock_tracking", True
        )
    )


def _shelf_session_shop(request, profile, shops):
    """The branch a shop-scoped profile is working in this session.

    The Switch-shop view pick wins, then the MY-SHOP floor session shop —
    shelf rows merged across branches then edit/suspend only that branch's
    copy. Returns None for company-scoped roles, single-shop scopes, and
    when no session shop resolves (merged actions then hit every shop
    shown, which is the company-wide update).
    """
    from employees.models import SHOP_ASSIGNABLE_ROLES

    shops = [shop for shop in shops if shop is not None]
    if (
        profile is None
        or getattr(profile, "role", None) not in SHOP_ASSIGNABLE_ROLES
        or len(shops) < 2
    ):
        return None
    acting = str(getattr(profile, "acting_shop_id", "") or "").strip()
    if acting:
        picked = next(
            (shop for shop in shops if str(shop.pk) == acting), None
        )
        if picked is not None:
            return picked
    from shops.session import resolve_active_shop

    active = resolve_active_shop(request, profile)
    if active is not None and any(
        shop.pk == active.pk for shop in shops
    ):
        return active
    return None


def _stock_shelf_post(
    request, profile, *, mode, selected_shop_ids, requested_from_id, shops_by_id
):
    """Handle register / in / out / transfer / archive actions on shelf stock."""
    from employees.module_permissions import employee_may

    from .shelf_stock_services import apply_shelf_action

    def _next(shelf_shop=None, print_ids=None, print_to=""):
        ids = list(selected_shop_ids)
        if shelf_shop is not None and shelf_shop.pk not in ids:
            ids = [shelf_shop.pk]
        next_url = _stock_next_url(
            request.path,
            mode,
            shop_ids=ids,
            requested_from_shop_id=requested_from_id,
        )
        # Shelf actions posted from the Shelf stock tab land back on that tab.
        if (request.GET.get("tab") or "").strip().lower() == "shelf":
            next_url += "&tab=shelf"
        if print_ids:
            next_url += (
                "&print=shelf:" + ",".join(str(pk) for pk in print_ids)
            )
            if print_to:
                from urllib.parse import quote

                next_url += f"&pto={quote(str(print_to))}"
        return redirect(next_url)

    if not employee_may(profile, "my-shop", "shelf_stock"):
        messages.error(request, "You do not have permission to manage shelf stock.")
        return _next()

    action, _, row_id = (request.POST.get("shelf_action") or "").partition(":")
    row_id = row_id.strip()

    if action == "register":
        from .shelf_stock_services import register_shelf_item

        targets = []
        for raw_id in request.POST.getlist("shelf_shop_id"):
            target = shops_by_id.get(raw_id.strip())
            if target is not None and target not in targets:
                targets.append(target)
        if not targets:
            messages.error(request, "Pick at least one shop.")
            return _next()
        non_shelf = [
            shop.name for shop in targets if not _shop_shelf_mode_enabled(shop)
        ]
        if non_shelf:
            messages.error(
                request,
                f"{', '.join(non_shelf)} {'is' if len(non_shelf) == 1 else 'are'} "
                "not in Shelf mode.",
            )
            return _next(targets[0])
        data = {
            "name": request.POST.get("name"),
            "category": request.POST.get("category"),
            "unit": request.POST.get("unit"),
            "opening_qty": request.POST.get("opening_qty"),
            "low_stock_threshold": request.POST.get("low_stock_threshold"),
            "portion_item_ids": (
                request.POST.getlist("portion_item_id")
                if any(
                    key in request.POST
                    for key in ("portion_item_id", "portion_qty", "portion_links")
                )
                else None
            ),
            "portion_qtys": (
                request.POST.getlist("portion_qty")
                if any(
                    key in request.POST
                    for key in ("portion_item_id", "portion_qty", "portion_links")
                )
                else None
            ),
            "image": request.FILES.get("image"),
        }
        registered = []
        for shop in targets:
            try:
                item = register_shelf_item(shop=shop, actor=profile, **data)
            except ValidationError as exc:
                errors = (
                    list(exc.messages) if hasattr(exc, "messages") else [str(exc)]
                )
                for error in errors:
                    messages.error(request, f"{shop.name}: {error}")
            else:
                registered.append(shop.name)
        if registered:
            label = item.name if registered else "Shelf item"
            messages.success(
                request,
                f"“{label}” added to the shelf list"
                + (f" for {', '.join(registered)}." if len(registered) > 1 else "."),
            )
        return _next(targets[0])

    shelf_shop = shops_by_id.get(
        (
            request.POST.get("shelf_shop_id") or request.POST.get("shop") or ""
        ).strip()
    )
    if shelf_shop is not None and not _shop_shelf_mode_enabled(shelf_shop):
        messages.error(request, "That shop is not in Shelf mode.")
        return _next()

    shelf_scope_ids = {
        shop.pk for shop in shops_by_id.values() if _shop_shelf_mode_enabled(shop)
    }

    def _resolve_post_shop():
        """All-shops posts carry no shelf_shop_id — the row's shelf item (or
        the strip's shop pick) supplies the target shop instead."""
        if action in ("in", "out", "archive", "transfer") and row_id.isdigit():
            from .models import ShelfItem

            item = (
                ShelfItem.objects.filter(pk=row_id)
                .select_related("shop")
                .first()
            )
            if item is not None and item.shop_id in shelf_scope_ids:
                return item.shop
            return None
        if action in ("in_new", "out_new"):
            pick = shops_by_id.get(
                (request.POST.get("shelf_new_shop_id") or "").strip()
            )
            if pick is not None and _shop_shelf_mode_enabled(pick):
                return pick
            return None
        return None

    if action in ("in_bulk", "out_bulk"):
        from .models import ShelfStockMovementType
        from .shelf_stock_services import apply_shelf_stock_lines

        lines = []
        for key, raw in request.POST.items():
            if not str(key).startswith("shelf_qty_"):
                continue
            line_id = str(key)[len("shelf_qty_"):].strip()
            if not line_id.isdigit() or not str(raw or "").strip():
                continue
            lines.append(
                {
                    "shelf_item_id": line_id,
                    "qty": raw,
                    "price": request.POST.get(f"shelf_price_{line_id}"),
                    "note": request.POST.get(f"shelf_note_{line_id}") or "",
                }
            )
        # The quick-add strip counts as one more line when it is filled in.
        strip_name = (request.POST.get("shelf_new_name") or "").strip()
        strip_qty = (request.POST.get("shelf_new_qty") or "").strip()
        if strip_name or strip_qty:
            strip_shop = shops_by_id.get(
                (request.POST.get("shelf_new_shop_id") or "").strip()
            )
            lines.append(
                {
                    "name": strip_name,
                    "unit": request.POST.get("shelf_new_unit"),
                    "shop": strip_shop or shelf_shop,
                    "qty": strip_qty,
                    "price": request.POST.get("shelf_new_price"),
                    "note": request.POST.get("shelf_new_note") or "",
                }
            )
        if not lines:
            messages.error(request, "Enter a quantity on at least one item.")
            return _next(shelf_shop)
        details = {}
        # The floating card posts shelf_-prefixed detail fields; the both-mode
        # in-panel bulk button doesn't render them, so only enforce when they
        # post. Item-tab rows use the bare names, so the prefix keeps the two
        # flows apart.
        if action == "in_bulk" and (
            "shelf_supplier_name" in request.POST
            or "shelf_supplier_phone_number" in request.POST
        ):
            from shops.services import get_company_stock_settings

            from .store_stock_services import parse_supplier_payment_details

            try:
                details = parse_supplier_payment_details(
                    {
                        "supplier_name": request.POST.get(
                            "shelf_supplier_name"
                        ),
                        "supplier_phone_country_code": request.POST.get(
                            "shelf_supplier_phone_country_code"
                        ),
                        "supplier_phone_number": request.POST.get(
                            "shelf_supplier_phone_number"
                        ),
                        "payment_status": request.POST.get(
                            "shelf_payment_status"
                        ),
                    },
                    stock_req=get_company_stock_settings(),
                    field_prefix="shelf_",
                )
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
                return _next(shelf_shop)
        elif action == "out_bulk" and "shelf_reason" in request.POST:
            from shops.services import get_company_stock_settings

            from .store_stock_services import parse_stock_out_details

            try:
                details = parse_stock_out_details(
                    {
                        "reason": request.POST.get("shelf_reason"),
                        "note": request.POST.get("shelf_note"),
                        "refund": request.POST.get("shelf_refund"),
                        "refund_amount": request.POST.get(
                            "shelf_refund_amount"
                        ),
                    },
                    stock_req=get_company_stock_settings(),
                    field_prefix="shelf_",
                )
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
                return _next(shelf_shop)
            # The parsed note carries the custom reason — merge it into any
            # line notes instead of passing it as a movement kwarg.
            out_note = details.pop("note", "")
            if out_note:
                for line in lines:
                    line["note"] = " · ".join(
                        part
                        for part in (out_note, line.get("note"))
                        if part
                    )
        move_mode = (
            ShelfStockMovementType.IN
            if action == "in_bulk"
            else ShelfStockMovementType.OUT
        )
        result = apply_shelf_stock_lines(
            shop=shelf_shop,
            actor=profile,
            mode=move_mode,
            lines=lines,
            allowed_shop_ids=shelf_scope_ids,
            details=details,
        )
        for error in result["errors"]:
            messages.error(request, error)
        if result["done"]:
            messages.success(
                request,
                f"Recorded {result['done']} shelf stock {move_mode} line"
                f"{'' if result['done'] == 1 else 's'} "
                f"({result['total'].normalize():f} units).",
            )
        movement_ids = [
            row.pk for row in result.get("movements", []) if row.pk
        ]
        return _next(shelf_shop, print_ids=movement_ids)

    if action == "request_bulk":
        """Shelf transfer page: one post either sends every filled line to
        the To shop (shelf_flow=transfer) or records a one-way shelf trade
        with a person (shelf_flow=trade_out / trade_in)."""
        from decimal import Decimal

        from shops.services import get_company_stock_settings

        from .models import (
            ShelfItem,
            ShelfStockMovementType,
            StockOutReason,
        )
        from .shelf_stock_services import (
            record_shelf_movement,
            transfer_shelf_item,
        )
        from .store_stock_services import _parse_buying_price

        flow = (request.POST.get("shelf_flow") or "").strip().lower()
        if flow not in ("transfer", "trade_out", "trade_in"):
            messages.error(request, "Pick transfer, trade out or trade in.")
            return _next(shelf_shop)

        lines = []
        for key, raw in request.POST.items():
            if not str(key).startswith("shelf_qty_"):
                continue
            line_id = str(key)[len("shelf_qty_"):].strip()
            if not line_id.isdigit() or not str(raw or "").strip():
                continue
            lines.append(
                {
                    "shelf_item_id": line_id,
                    "qty": raw,
                    "price": request.POST.get(f"shelf_price_{line_id}"),
                }
            )
        if not lines:
            messages.error(request, "Enter a quantity on at least one item.")
            return _next(shelf_shop)

        stock_req = get_company_stock_settings()
        note = (request.POST.get("note") or "").strip()[:255]
        to_shop = None
        person_name = person_phone = ""
        if flow == "transfer":
            to_shop = shops_by_id.get(requested_from_id)
            if to_shop is None or not _shop_shelf_mode_enabled(to_shop):
                messages.error(
                    request, "Pick the shelf shop receiving this transfer."
                )
                return _next(shelf_shop)
            if (
                getattr(stock_req, "shelf_require_note_on_request", False)
                and not note
            ):
                messages.error(request, "Enter a transfer note.")
                return _next(shelf_shop)
        else:
            person_name = (request.POST.get("person_name") or "").strip()
            person_phone = (request.POST.get("person_phone") or "").strip()
            if flow == "trade_in" and getattr(
                stock_req, "shelf_require_supplier_on_in", False
            ):
                if not person_name:
                    messages.error(request, "Enter the other person's name.")
                    return _next(shelf_shop)
                if not person_phone:
                    messages.error(
                        request, "Enter the other person's phone number."
                    )
                    return _next(shelf_shop)

        move_mode = (
            ShelfStockMovementType.IN
            if flow == "trade_in"
            else ShelfStockMovementType.OUT
        )
        kind = "" if flow == "transfer" else flow
        done = 0
        total = Decimal("0")
        movement_ids = []
        portions = []
        for line in lines:
            item = (
                ShelfItem.objects.filter(
                    pk=line["shelf_item_id"], is_archived=False
                )
                .select_related("shop")
                .first()
            )
            label = (
                item.name if item is not None else f"Item {line['shelf_item_id']}"
            )
            try:
                if (
                    item is None
                    or item.is_suspended
                    or item.shop_id not in shelf_scope_ids
                ):
                    raise ValidationError(
                        "Shelf item not found in your shop scope."
                    )
                if flow == "transfer":
                    if item.shop_id == to_shop.pk:
                        raise ValidationError(
                            f"Pick another shop — it is already at {to_shop.name}."
                        )
                    _src, _target, movement, _in_leg = transfer_shelf_item(
                        from_shop=item.shop,
                        to_shop=to_shop,
                        shelf_item_id=item.pk,
                        qty=line["qty"],
                        actor=profile,
                        note=note,
                    )
                else:
                    value = _parse_buying_price(line["price"], label)
                    if (
                        flow == "trade_in"
                        and getattr(
                            stock_req, "shelf_require_buying_price_on_in", False
                        )
                        and value is None
                    ):
                        raise ValidationError("Enter the unit value.")
                    movement = record_shelf_movement(
                        shop=item.shop,
                        shelf_item_id=item.pk,
                        mode=move_mode,
                        qty=line["qty"],
                        actor=profile,
                        note=note,
                        supplier_name=person_name,
                        supplier_phone=person_phone,
                        buying_price=value,
                        reason=kind,
                    )
                    for portion_movement in getattr(
                        movement, "portion_movements", None
                    ) or []:
                        portions.append(
                            f"{portion_movement.item.name} "
                            f"×{portion_movement.quantity.normalize():f}"
                        )
            except ValidationError as exc:
                for message in getattr(exc, "messages", [str(exc)]):
                    messages.error(request, f"{label}: {message}")
            else:
                done += 1
                total += movement.quantity
                movement_ids.append(movement.pk)
        if done:
            if flow == "transfer":
                messages.success(
                    request,
                    f"Sent {done} shelf line{'' if done == 1 else 's'} "
                    f"({total.normalize():f} units) to {to_shop.name}.",
                )
            else:
                messages.success(
                    request,
                    f"Recorded {done} shelf trade line"
                    f"{'' if done == 1 else 's'} "
                    f"({total.normalize():f} units)."
                    + (
                        f" Portions stocked in: {', '.join(portions)}."
                        if portions
                        else ""
                    ),
                )
        return _next(
            shelf_shop,
            print_ids=movement_ids,
            print_to=to_shop.name if to_shop is not None else "",
        )

    if action in ("edit", "suspend"):
        # Manage buttons on the Shelf stock view — a row can merge the same
        # item across shops (suspend:12,15), so each id's own shop applies.
        from .models import ShelfItem
        from .shelf_stock_services import (
            set_shelf_item_suspended,
            update_shelf_item,
        )

        ids = [
            part.strip() for part in row_id.split(",") if part.strip().isdigit()
        ]
        targets = list(
            ShelfItem.objects.filter(
                pk__in=ids, shop_id__in=shelf_scope_ids, is_archived=False
            ).select_related("shop")
        )
        # A merged row only writes the branch the shop-scoped manager is
        # working in this session (Switch-shop pick / floor session shop);
        # with no session branch the merged action stays company-wide.
        session_shop = _shelf_session_shop(
            request,
            profile,
            [s for s in shops_by_id.values() if s.pk in shelf_scope_ids],
        )
        if session_shop is not None:
            targets = [
                item for item in targets if item.shop_id == session_shop.pk
            ]
        if not targets:
            messages.error(request, "Pick a shelf item first.")
            return _next()
        if action == "suspend":
            done = 0
            for item in targets:
                try:
                    set_shelf_item_suspended(
                        shop=item.shop, shelf_item_id=item.pk, suspended=True
                    )
                except ValidationError as exc:
                    for message in getattr(exc, "messages", [str(exc)]):
                        messages.error(request, f"{item.shop.name}: {message}")
                else:
                    done += 1
            if done:
                messages.success(
                    request,
                    f"“{targets[0].name}” suspended — find it under "
                    f"Suspended items."
                    + (f" ({done} shops)" if done > 1 else ""),
                )
            return _next()
        portion_given = any(
            key in request.POST
            for key in ("portion_item_id", "portion_qty", "portion_links")
        )
        edit_kwargs = {
            "name": request.POST.get("name"),
            "category": request.POST.get("category"),
            "unit": request.POST.get("unit"),
            "low_stock_threshold": request.POST.get("low_stock_threshold"),
            "image": request.FILES.get("image"),
            "clear_image": (request.POST.get("clear_image") or "").strip()
            in ("1", "on"),
        }
        if portion_given:
            edit_kwargs["portion_item_ids"] = request.POST.getlist(
                "portion_item_id"
            )
            edit_kwargs["portion_qtys"] = request.POST.getlist("portion_qty")
        done = 0
        name = targets[0].name
        for item in targets:
            try:
                name = update_shelf_item(
                    shop=item.shop, shelf_item_id=item.pk, **edit_kwargs
                ).name
            except ValidationError as exc:
                for message in getattr(exc, "messages", [str(exc)]):
                    messages.error(request, f"{item.shop.name}: {message}")
            else:
                done += 1
        if done:
            messages.success(
                request,
                f"“{name}” updated." + (f" ({done} shops)" if done > 1 else ""),
            )
        return _next()

    if action == "edit_movement":
        # Recent-changes rows: the row id is a ShelfStockMovement pk — the
        # qty delta rewrites this row's and every later row's balance_after
        # (and the item's on-shelf qty) inside update_shelf_movement.
        from .models import ShelfStockMovement
        from .shelf_stock_services import update_shelf_movement

        movement = (
            ShelfStockMovement.objects.filter(pk=row_id)
            .select_related("shelf_item", "shelf_item__shop")
            .first()
            if row_id.isdigit()
            else None
        )
        if (
            movement is None
            or movement.shelf_item.shop_id not in shelf_scope_ids
        ):
            messages.error(
                request, "Shelf change not found in your shop scope."
            )
            return _next(shelf_shop)
        try:
            movement = update_shelf_movement(
                movement=movement,
                qty=request.POST.get("qty"),
                price=request.POST.get("price"),
                note=request.POST.get("note"),
                supplier_name=request.POST.get("supplier_name"),
                supplier_phone=request.POST.get("supplier_phone"),
                payment_status=request.POST.get("payment_status"),
                amount_paid=request.POST.get("amount_paid"),
                reason=request.POST.get("reason"),
                refund=request.POST.get("refund"),
                refund_amount=request.POST.get("refund_amount"),
            )
        except ValidationError as exc:
            for error in getattr(exc, "messages", [str(exc)]):
                messages.error(request, error)
        else:
            messages.success(
                request, f"“{movement.shelf_item.name}” change updated."
            )
        return _next(movement.shelf_item.shop)

    if shelf_shop is None:
        shelf_shop = _resolve_post_shop()
    if shelf_shop is None:
        messages.error(request, "Pick a shelf-mode shop above.")
        return _next()

    if action in ("in", "out", "archive", "transfer") and not row_id.isdigit():
        messages.error(request, "Pick a shelf item first.")
        return _next(shelf_shop)
    data = {
        "action": action,
        "name": request.POST.get("shelf_new_name") or request.POST.get("name"),
        "unit": request.POST.get("shelf_new_unit") or request.POST.get("unit"),
        "opening_qty": request.POST.get("opening_qty"),
        "low_stock_threshold": request.POST.get("low_stock_threshold"),
        "shelf_item_id": row_id or request.POST.get("shelf_item_id"),
        "qty": request.POST.get(f"shelf_qty_{row_id}")
        or request.POST.get("shelf_new_qty")
        or request.POST.get("qty"),
        "price": request.POST.get(f"shelf_price_{row_id}")
        or request.POST.get("shelf_new_price")
        or request.POST.get("price"),
        "note": request.POST.get(f"shelf_note_{row_id}")
        or request.POST.get("shelf_new_note")
        or request.POST.get("note")
        or "",
    }
    to_shop = None
    if action == "transfer":
        target_id = request.POST.get(f"shelf_target_{row_id}") or request.POST.get(
            "shelf_target_id"
        )
        to_shop = shops_by_id.get(str(target_id).strip())
        if to_shop is None or to_shop.pk == shelf_shop.pk:
            messages.error(request, "Pick another shop to send the shelf stock to.")
            return _next(shelf_shop)
        if not _shop_shelf_mode_enabled(to_shop):
            messages.error(request, f"{to_shop.name} is not in Shelf mode.")
            return _next(shelf_shop)
    try:
        result = apply_shelf_action(
            shop=shelf_shop, actor=profile, data=data, to_shop=to_shop
        )
    except ValidationError as exc:
        errors = list(exc.messages) if hasattr(exc, "messages") else [str(exc)]
        for error in errors:
            messages.error(request, error)
        return _next(shelf_shop)
    messages.success(request, result)
    movement_ids = [
        row.pk for row in getattr(result, "movements", []) if row.pk
    ]
    return _next(
        shelf_shop,
        print_ids=movement_ids,
        print_to=getattr(result, "print_to", "") or "",
    )


def _wants_json_response(request) -> bool:
    accept = (request.headers.get("Accept") or "").lower()
    requested_with = (request.headers.get("X-Requested-With") or "").lower()
    return (
        "application/json" in accept
        or requested_with == "xmlhttprequest"
        or (request.POST.get("ajax") or request.GET.get("ajax") or "") == "1"
    )


def _parse_report_date(raw, *, fallback=None):
    from datetime import date, datetime

    from django.utils import timezone

    today = timezone.localdate() if fallback is None else fallback
    value = (raw or "").strip()
    if not value:
        return today
    try:
        return date.fromisoformat(value)
    except ValueError:
        try:
            return datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError:
            return today


def _parse_report_month(raw, *, fallback=None):
    from datetime import date, datetime

    from django.utils import timezone

    today = timezone.localdate() if fallback is None else fallback
    value = (raw or "").strip()
    if not value:
        return today.replace(day=1)
    try:
        parsed = datetime.strptime(value, "%Y-%m").date()
        return parsed.replace(day=1)
    except ValueError:
        return today.replace(day=1)


def _parse_report_year(raw, *, fallback=None):
    from django.utils import timezone

    today = timezone.localdate() if fallback is None else fallback
    value = (raw or "").strip()
    if not value:
        return today.year
    try:
        year = int(value)
    except (TypeError, ValueError):
        return today.year
    if year < 2000 or year > 2100:
        return today.year
    return year


def _report_range_bounds(request):
    """Return (range_type, start_dt, end_dt, filter_context) for stock report filters."""
    from calendar import monthrange
    from datetime import date, datetime, time, timedelta

    from django.utils import timezone

    today = timezone.localdate()
    range_type = (request.GET.get("range") or "day").strip().lower()
    if range_type not in ("day", "period", "month", "year", "last30"):
        range_type = "day"

    tz = timezone.get_current_timezone()

    def aware_start(day):
        return timezone.make_aware(datetime.combine(day, time.min), tz)

    def aware_end_exclusive(day):
        return aware_start(day) + timedelta(days=1)

    def base_context(**extra):
        ctx = {
            "report_range": range_type,
            "report_date_value": today.isoformat(),
            "report_date_from": today.isoformat(),
            "report_date_to": today.isoformat(),
            "report_month_value": today.strftime("%Y-%m"),
            "report_year_value": f"{today.year}-01",
        }
        ctx.update(extra)
        return ctx

    if range_type == "period":
        date_from = _parse_report_date(request.GET.get("date_from"), fallback=today)
        date_to = _parse_report_date(request.GET.get("date_to"), fallback=today)
        if date_to < date_from:
            date_from, date_to = date_to, date_from
        start = aware_start(date_from)
        end = aware_end_exclusive(date_to)
        label = (
            f"{date_from.strftime('%d %b %Y')} – {date_to.strftime('%d %b %Y')}"
        )
        return (
            range_type,
            start,
            end,
            base_context(
                report_date=date_from,
                report_date_value=date_from.isoformat(),
                report_date_from=date_from.isoformat(),
                report_date_to=date_to.isoformat(),
                report_period_label=label,
            ),
        )

    if range_type == "month":
        month_start = _parse_report_month(request.GET.get("month"), fallback=today)
        last_day = monthrange(month_start.year, month_start.month)[1]
        month_end = month_start.replace(day=last_day)
        start = aware_start(month_start)
        end = aware_end_exclusive(month_end)
        return (
            range_type,
            start,
            end,
            base_context(
                report_date=month_start,
                report_month_value=month_start.strftime("%Y-%m"),
                report_year_value=f"{month_start.year}-01",
                report_period_label=month_start.strftime("%B %Y"),
            ),
        )

    if range_type == "year":
        year_raw = (request.GET.get("year") or "").strip()
        if "-" in year_raw:
            year = _parse_report_month(year_raw, fallback=today).year
        else:
            year = _parse_report_year(year_raw, fallback=today)
        year_start = date(year, 1, 1)
        year_end = date(year, 12, 31)
        start = aware_start(year_start)
        end = aware_end_exclusive(year_end)
        return (
            range_type,
            start,
            end,
            base_context(
                report_date=year_start,
                report_year_value=f"{year}-01",
                report_period_label=str(year),
            ),
        )

    if range_type == "last30":
        last30_start = today - timedelta(days=29)
        start = aware_start(last30_start)
        end = aware_end_exclusive(today)
        label = (
            f"{last30_start.strftime('%d %b %Y')} "
            f"– {today.strftime('%d %b %Y')}"
        )
        return (
            range_type,
            start,
            end,
            base_context(
                report_date=last30_start,
                report_date_from=last30_start.isoformat(),
                report_date_to=today.isoformat(),
                report_period_label=f"Last 30 days · {label}",
            ),
        )

    report_date = _parse_report_date(request.GET.get("date"), fallback=today)
    start = aware_start(report_date)
    end = aware_end_exclusive(report_date)
    return (
        "day",
        start,
        end,
        base_context(
            report_range="day",
            report_date=report_date,
            report_date_value=report_date.isoformat(),
            report_date_from=report_date.isoformat(),
            report_date_to=report_date.isoformat(),
            report_month_value=report_date.strftime("%Y-%m"),
            report_year_value=f"{report_date.year}-01",
            report_period_label=report_date.strftime("%d %b %Y"),
        ),
    )


def _parse_id_list(raw_values):
    ids = []
    seen = set()
    for value in raw_values:
        value = (value or "").strip()
        if not value:
            continue
        try:
            pk = int(value)
        except (TypeError, ValueError):
            continue
        if pk in seen:
            continue
        seen.add(pk)
        ids.append(pk)
    return ids


# SQLite (and large IN lists generally) slows hard once item filters grow.
# Prefer shop/date filters in SQL and membership checks in Python.
_SQL_ITEM_IN_LIMIT = 64


def _qty_num(value):
    """Quantity as int-or-float for reports (2 -> 2, 2.5 -> 2.5)."""
    try:
        amount = Decimal(str(value if value is not None else 0))
    except (InvalidOperation, TypeError, ValueError):
        return 0
    if amount == amount.to_integral_value():
        return int(amount)
    return float(amount)


def _item_ids_for_sql(item_ids):
    """Return item_ids for SQL IN, or None to skip IN and filter in Python."""
    if not item_ids:
        return []
    if len(item_ids) <= _SQL_ITEM_IN_LIMIT:
        return list(item_ids)
    return None


def _empty_item_shop_qty(item_ids, shop_ids, keys):
    return {
        (item_id, shop_id): {key: 0 for key in keys}
        for item_id in item_ids
        for shop_id in shop_ids
    }


def _add_item_shop_qty(totals, item_id, shop_id, key, quantity):
    bucket = totals.get((item_id, shop_id))
    if bucket is None:
        return
    bucket[key] = _qty_num(bucket.get(key)) + _qty_num(quantity)


def _movement_qty_by_item_shop(item_ids, shop_ids, start, end):
    """Stock in/out by (item, shop) for a window. Requests are counted as transfers."""
    from django.db.models import Sum

    from .models import StockEntrySource, StockMovementLine, StockMovementType

    totals = _empty_item_shop_qty(item_ids, shop_ids, ("in", "out"))
    if not item_ids or not shop_ids or start >= end:
        return totals

    sql_item_ids = _item_ids_for_sql(item_ids)
    qs = StockMovementLine.objects.filter(
        movement__shop_id__in=shop_ids,
        movement__created_at__gte=start,
        movement__created_at__lt=end,
        movement__movement_type__in=[
            StockMovementType.IN,
            StockMovementType.OUT,
        ],
    )
    # Customer returns are counted in stock_return, not stock_in.
    qs = qs.exclude(movement__entry_source=StockEntrySource.CUSTOMER_RETURN)
    if sql_item_ids is not None:
        qs = qs.filter(item_id__in=sql_item_ids)
    rows = qs.values(
        "item_id", "movement__shop_id", "movement__movement_type"
    ).annotate(total=Sum("quantity"))
    for row in rows:
        _add_item_shop_qty(
            totals,
            row["item_id"],
            row["movement__shop_id"],
            row["movement__movement_type"],
            row["total"],
        )
    return totals


def _transfer_qty_by_item_shop(item_ids, shop_ids, start, end):
    """
    Fulfilled inter-shop transfers by (item, shop), counted when stock moved.

    Transfer out: selected shop is the sender (movement.shop).
    Transfer in: selected shop is the receiver (movement.requested_from_shop).
    """
    from django.db.models import Sum

    from .models import StockMovementLine, StockMovementType, StockRequestStatus

    totals = _empty_item_shop_qty(item_ids, shop_ids, ("in", "out"))
    if not item_ids or not shop_ids or start >= end:
        return totals

    sql_item_ids = _item_ids_for_sql(item_ids)
    base = StockMovementLine.objects.filter(
        movement__movement_type=StockMovementType.REQUEST,
        movement__request_status=StockRequestStatus.FULFILLED,
        movement__responded_at__gte=start,
        movement__responded_at__lt=end,
        quantity__gt=0,
    )
    if sql_item_ids is not None:
        base = base.filter(item_id__in=sql_item_ids)

    out_rows = (
        base.filter(movement__shop_id__in=shop_ids)
        .values("item_id", "movement__shop_id")
        .annotate(total=Sum("quantity"))
    )
    for row in out_rows:
        _add_item_shop_qty(
            totals, row["item_id"], row["movement__shop_id"], "out", row["total"]
        )

    in_rows = (
        base.filter(movement__requested_from_shop_id__in=shop_ids)
        .values("item_id", "movement__requested_from_shop_id")
        .annotate(total=Sum("quantity"))
    )
    for row in in_rows:
        _add_item_shop_qty(
            totals,
            row["item_id"],
            row["movement__requested_from_shop_id"],
            "in",
            row["total"],
        )
    return totals


def _current_stock_by_item(item_ids, shop_ids):
    from django.db.models import Sum

    from .models import ShopStock

    totals = {item_id: 0 for item_id in item_ids}
    if not item_ids or not shop_ids:
        return totals
    sql_item_ids = _item_ids_for_sql(item_ids)
    qs = ShopStock.objects.filter(shop_id__in=shop_ids)
    if sql_item_ids is not None:
        qs = qs.filter(item_id__in=sql_item_ids)
    rows = qs.values("item_id").annotate(total=Sum("quantity"))
    for row in rows:
        item_id = row["item_id"]
        if item_id in totals:
            totals[item_id] = _qty_num(row["total"])
    return totals


def _suspended_item_ids(item_ids) -> set:
    """IDs from ``item_ids`` whose Item is currently suspended (one query)."""
    ids = {int(pk) for pk in (item_ids or []) if pk}
    if not ids:
        return set()
    return set(
        Item.objects.filter(pk__in=ids, is_suspended=True).values_list(
            "pk", flat=True
        )
    )


def _current_stock_by_item_shop(item_ids, shop_ids):
    from django.db.models import Sum

    from .models import ShopStock

    totals = {(item_id, shop_id): 0 for item_id in item_ids for shop_id in shop_ids}
    if not item_ids or not shop_ids:
        return totals
    sql_item_ids = _item_ids_for_sql(item_ids)
    qs = ShopStock.objects.filter(shop_id__in=shop_ids)
    if sql_item_ids is not None:
        qs = qs.filter(item_id__in=sql_item_ids)
    rows = (
        qs.order_by()
        .values("item_id", "shop_id")
        .annotate(total=Sum("quantity"))
    )
    for row in rows:
        key = (row["item_id"], row["shop_id"])
        if key in totals:
            totals[key] = _qty_num(row["total"])
    return totals


def _shop_stock_at_bounds(item_ids, shop_ids, day_start, day_end):
    """
    (start_lookup, end_lookup): ShopStock qty per (item, shop) at each bound.

    Rewinds the live ShopStock total with the same movement sources used by
    _build_item_report_rows: stock in/out, fulfilled transfers, receipt
    sales, and returns. A bound at/after "now" just returns live stock.
    """
    from datetime import timedelta

    from django.utils import timezone

    current = _current_stock_by_item_shop(item_ids, shop_ids)
    now = timezone.now()
    far_future = now + timedelta(days=3650)

    def rewind(bound):
        if bound is None or bound >= now:
            return dict(current)
        moves = _movement_qty_by_item_shop(
            item_ids, shop_ids, bound, far_future
        )
        transfers = _transfer_qty_by_item_shop(
            item_ids, shop_ids, bound, far_future
        )
        sales = _receipt_sale_qty_by_item_shop(
            item_ids, shop_ids, bound, far_future
        )
        returns = _return_qty_by_item_shop(
            item_ids, shop_ids, bound, far_future
        )
        at_bound = {}
        for key, on_hand in current.items():
            move = moves.get(key) or {"in": 0, "out": 0}
            transfer = transfers.get(key) or {"in": 0, "out": 0}
            at_bound[key] = (
                on_hand
                - move["in"]
                + move["out"]
                + _qty_num(sales.get(key))
                - transfer["in"]
                + transfer["out"]
                - _qty_num(returns.get(key))
            )
        return at_bound

    return rewind(day_start), rewind(day_end)


LOW_STOCK_ITEM_ONLY = (
    "id",
    "name",
    "category",
    "low_stock_notify",
    "low_stock_threshold",
    "is_suspended",
)


def _shop_low_stock_settings(item_ids, shop_ids):
    from .models import ShopStock

    settings = {}
    if not item_ids or not shop_ids:
        return settings
    rows = (
        ShopStock.objects.filter(item_id__in=item_ids, shop_id__in=shop_ids)
        .order_by()
        .values("item_id", "shop_id", "low_stock_threshold", "low_stock_manual")
    )
    for row in rows:
        settings[(row["item_id"], row["shop_id"])] = {
            "threshold": int(row["low_stock_threshold"] or 0),
            "manual": bool(row["low_stock_manual"]),
        }
    return settings


def _sync_shop_thresholds_from_usage(items, shops):
    from .models import ShopStock

    ordered_shops = list(shops)
    item_ids = [item.pk for item in items]
    shop_ids = [shop.pk for shop in ordered_shops]
    usage = _weekly_usage_avg_by_item_shop(item_ids, shop_ids)
    existing = {
        (row.item_id, row.shop_id): row
        for row in ShopStock.objects.filter(
            item_id__in=item_ids, shop_id__in=shop_ids
        ).order_by()
    }
    to_create = []
    to_update = []
    for item in items:
        for shop in ordered_shops:
            threshold = _threshold_from_weekly_avg(
                usage.get((item.pk, shop.pk), 0)
            )
            row = existing.get((item.pk, shop.pk))
            if row is None:
                to_create.append(
                    ShopStock(
                        shop=shop,
                        item=item,
                        quantity=0,
                        low_stock_threshold=threshold,
                        low_stock_manual=True,
                    )
                )
            elif (
                int(row.low_stock_threshold or 0) != threshold
                or not row.low_stock_manual
            ):
                row.low_stock_threshold = threshold
                row.low_stock_manual = True
                to_update.append(row)
    if to_create:
        ShopStock.objects.bulk_create(to_create, ignore_conflicts=True)
    if to_update:
        ShopStock.objects.bulk_update(
            to_update, ["low_stock_threshold", "low_stock_manual"]
        )
    return len(items)


def _set_shop_low_stock_threshold(item, shop, threshold, *, manual=True):
    from .models import ShopStock

    ShopStock.objects.update_or_create(
        shop=shop,
        item=item,
        defaults={
            "low_stock_threshold": max(0, int(threshold or 0)),
            "low_stock_manual": bool(manual),
        },
    )


def _low_stock_json(item, shops, *, include_usage=False):
    snapshot = _low_stock_item_snapshot(item, shops, include_usage=include_usage)
    return {
        "ok": True,
        "item_id": item.pk,
        "notify": snapshot["notify"],
        "total_units": snapshot["total_units"],
        "is_low": snapshot["is_low"],
        "shops": snapshot["shops"],
    }


def _low_stock_payloads_from_rows(rows):
    """Split a bulk settings table into per-item JSON snapshots."""
    payloads = []
    current = None
    for row in rows:
        item_id = row["item"].pk
        if current is None or current["item_id"] != item_id:
            if current is not None:
                payloads.append(current)
            current = {
                "ok": True,
                "item_id": item_id,
                "notify": bool(row["notify"]),
                "total_units": 0,
                "is_low": False,
                "shops": [],
            }
        if row["is_item_total"]:
            current["total_units"] = row["total_units"]
            current["is_low"] = row["is_low"]
            continue
        current["shops"].append(
            {
                "shop_id": row["shop_id"],
                "units": row["total_units"],
                "is_low": row["is_low"],
                "threshold": row["threshold"],
                "manual": bool(row["threshold_manual"]),
                "auto_threshold": row["auto_threshold"],
            }
        )
        current["total_units"] += row["total_units"]
        current["is_low"] = current["is_low"] or row["is_low"]
    if current is not None:
        payloads.append(current)
    return payloads


def _build_low_stock_rows(items, shops, *, include_usage=True):
    """Item rows with one shop line each, plus a Total when several shops."""
    ordered_shops = sorted(
        shops,
        key=lambda shop: ((shop.name or "").lower(), shop.pk),
    )
    shop_ids = [shop.pk for shop in ordered_shops]
    item_ids = [item.pk for item in items]
    stock = _current_stock_by_item_shop(item_ids, shop_ids)
    usage = (
        _weekly_usage_avg_by_item_shop(item_ids, shop_ids) if include_usage else {}
    )
    shop_settings = _shop_low_stock_settings(item_ids, shop_ids)
    group_by_shop = len(ordered_shops) > 1
    rows = []
    notify_count = 0
    for item in items:
        notify = bool(item.low_stock_notify)
        item_threshold = int(item.low_stock_threshold or 0)
        if notify:
            notify_count += 1
        shop_rows = []
        total_units = 0
        any_low = False
        shops_for_item = ordered_shops or [None]
        for shop in shops_for_item:
            units = (
                stock.get((item.pk, shop.pk), 0) if shop is not None else 0
            )
            avg_week = (
                usage.get((item.pk, shop.pk), 0) if shop is not None else 0
            )
            stored = (
                shop_settings.get((item.pk, shop.pk)) if shop is not None else None
            )
            auto_threshold = _threshold_from_weekly_avg(avg_week)
            if stored and stored["manual"]:
                threshold = stored["threshold"]
                threshold_manual = True
            elif include_usage:
                threshold = auto_threshold
                threshold_manual = False
            elif stored:
                threshold = stored["threshold"]
                threshold_manual = False
            else:
                threshold = item_threshold
                threshold_manual = False
            if not include_usage:
                auto_threshold = threshold if not threshold_manual else auto_threshold
            is_low = bool(notify and units <= threshold)
            total_units += units
            any_low = any_low or is_low
            shop_rows.append(
                {
                    "item": item,
                    "shop_id": shop.pk if shop is not None else None,
                    "shop_name": shop.name if shop is not None else "—",
                    "total_units": units,
                    "avg_week": avg_week,
                    "notify": notify,
                    "threshold": threshold,
                    "auto_threshold": auto_threshold,
                    "threshold_manual": threshold_manual,
                    "is_low": is_low,
                    "is_item_start": False,
                    "is_item_total": False,
                    "show_threshold": shop is not None,
                    "show_notify": False,
                    "show_sync": False,
                }
            )
        shop_rows[0]["is_item_start"] = True
        shop_rows[0]["show_notify"] = True
        shop_rows[0]["show_sync"] = True
        total_avg_week = sum(_qty_num(row["avg_week"]) for row in shop_rows)
        rows.extend(shop_rows)
        if group_by_shop:
            rows.append(
                {
                    "item": item,
                    "shop_id": None,
                    "shop_name": "Total",
                    "total_units": total_units,
                    "avg_week": total_avg_week,
                    "notify": notify,
                    "threshold": None,
                    "auto_threshold": None,
                    "threshold_manual": False,
                    "is_low": any_low,
                    "is_item_start": False,
                    "is_item_total": True,
                    "show_threshold": False,
                    "show_notify": False,
                    "show_sync": False,
                }
            )
    return rows, notify_count, group_by_shop


def _low_stock_item_snapshot(item, shops, *, include_usage=False):
    rows, _notify_count, _group = _build_low_stock_rows(
        [item], shops, include_usage=include_usage
    )
    payload = _low_stock_payloads_from_rows(rows)
    first = payload[0] if payload else {}
    return {
        "notify": bool(item.low_stock_notify),
        "threshold": int(item.low_stock_threshold or 0),
        "total_units": first.get("total_units", 0),
        "is_low": bool(first.get("is_low")),
        "shops": first.get("shops", []),
    }


def _receipt_sale_qty_by_item_shop(item_ids, shop_ids, start, end):
    from django.db.models import Sum

    from shops.models import ShopReceiptKind, ShopReceiptLine

    totals = {(item_id, shop_id): 0 for item_id in item_ids for shop_id in shop_ids}
    if not item_ids or not shop_ids or start >= end:
        return totals
    sql_item_ids = _item_ids_for_sql(item_ids)
    qs = ShopReceiptLine.objects.filter(
        item_id__isnull=False,
        receipt__shop_id__in=shop_ids,
        receipt__created_at__gte=start,
        receipt__created_at__lt=end,
        receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
    )
    if sql_item_ids is not None:
        qs = qs.filter(item_id__in=sql_item_ids)
    rows = qs.values("item_id", "receipt__shop_id").annotate(total=Sum("quantity"))
    for row in rows:
        key = (row["item_id"], row["receipt__shop_id"])
        if key in totals:
            totals[key] += _qty_num(row["total"])
    return totals


def _parse_return_batch_at(raw):
    from django.utils.dateparse import parse_datetime

    if raw is None:
        return None
    if hasattr(raw, "tzinfo"):
        return raw
    text = str(raw).strip()
    if not text:
        return None
    return parse_datetime(text)


def _trade_qty_by_item_shop(item_ids, shop_ids, start, end):
    """
    Trade-tagged units by (item, shop) for a window.

    Includes trade out / exchange stock movements, trade-tagged customer returns,
    and sales converted from cleared trade-out receipts.
    """
    from django.db.models import Q, Sum

    from shops.models import ShopReceiptKind, ShopReceiptLine

    from .models import (
        StockEntrySource,
        StockMovementLine,
        StockOutReason,
    )

    totals = {(item_id, shop_id): 0 for item_id in item_ids for shop_id in shop_ids}
    if not item_ids or not shop_ids or start >= end:
        return totals

    sql_item_ids = _item_ids_for_sql(item_ids)
    trade_filter = (
        Q(movement__entry_source=StockEntrySource.TRADE_OUT)
        | Q(movement__entry_source=StockEntrySource.TRADE_IN)
        | Q(movement__entry_source=StockEntrySource.TRADE_EXCHANGE)
        | Q(reason=StockOutReason.TRADE_OUT)
        | Q(reason=StockOutReason.TRADE_IN)
        | (
            Q(movement__entry_source=StockEntrySource.CUSTOMER_RETURN)
            & (
                Q(note__icontains="trade")
                | Q(movement__notes__icontains="trade")
            )
        )
    )
    line_qs = StockMovementLine.objects.filter(
        movement__shop_id__in=shop_ids,
        movement__created_at__gte=start,
        movement__created_at__lt=end,
    ).filter(trade_filter)
    if sql_item_ids is not None:
        line_qs = line_qs.filter(item_id__in=sql_item_ids)
    for row in line_qs.values("item_id", "movement__shop_id").annotate(
        total=Sum("quantity")
    ):
        key = (row["item_id"], row["movement__shop_id"])
        if key in totals:
            totals[key] += _qty_num(row["total"])

    receipt_qs = ShopReceiptLine.objects.filter(
        item_id__isnull=False,
        receipt__shop_id__in=shop_ids,
        receipt__created_at__gte=start,
        receipt__created_at__lt=end,
        receipt__settled_from_trade=True,
        receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
    )
    if sql_item_ids is not None:
        receipt_qs = receipt_qs.filter(item_id__in=sql_item_ids)
    for row in receipt_qs.values("item_id", "receipt__shop_id").annotate(
        total=Sum("quantity")
    ):
        key = (row["item_id"], row["receipt__shop_id"])
        if key in totals:
            totals[key] += _qty_num(row["total"])
    return totals


def _return_qty_by_item_shop(item_ids, shop_ids, start, end):
    """
    Customer return quantities by (item, shop) for a window.

    Prefers per-return batches (accurate when a receipt is returned across days).
    Falls back to last_returned_at + full returned_quantity for legacy rows.
    """
    from django.db.models import Q

    from shops.models import ShopReceiptLine

    totals = {(item_id, shop_id): 0 for item_id in item_ids for shop_id in shop_ids}
    if not item_ids or not shop_ids or start >= end:
        return totals
    sql_item_ids = _item_ids_for_sql(item_ids)
    # Bound the scan: legacy rows by last_returned_at, plus any row that has
    # return_batches (batch timestamps are checked in Python).
    qs = ShopReceiptLine.objects.filter(
        item_id__isnull=False,
        receipt__shop_id__in=shop_ids,
        returned_quantity__gt=0,
    ).filter(
        Q(receipt__last_returned_at__gte=start, receipt__last_returned_at__lt=end)
        | ~Q(return_batches=[])
    )
    if sql_item_ids is not None:
        qs = qs.filter(item_id__in=sql_item_ids)
    rows = qs.values(
        "item_id",
        "receipt__shop_id",
        "returned_quantity",
        "return_batches",
        "receipt__last_returned_at",
    )
    for row in rows:
        key = (row["item_id"], row["receipt__shop_id"])
        if key not in totals:
            continue
        batches = row["return_batches"] or []
        if isinstance(batches, list) and batches:
            for batch in batches:
                if not isinstance(batch, dict):
                    continue
                happened_at = _parse_return_batch_at(batch.get("at"))
                if happened_at is None or happened_at < start or happened_at >= end:
                    continue
                qty = _qty_num(batch.get("qty"))
                if qty > 0:
                    totals[key] += qty
            continue
        happened_at = row["receipt__last_returned_at"]
        if happened_at is None or happened_at < start or happened_at >= end:
            continue
        totals[key] += _qty_num(row["returned_quantity"])
    return totals


def _item_name_alias_map(items):
    """
    Map sale name strings to item ids.

    Includes current Item.name plus historical ShopReceiptLine.item_name snapshots
    so legacy POS rows still resolve after an item rename.
    """
    name_to_ids = {}
    raw_names = set()
    for item in items:
        name = (item.name or "").strip()
        if not name:
            continue
        raw_names.add(name)
        name_to_ids.setdefault(name.lower(), []).append(item.pk)

    item_ids = [item.pk for item in items]
    if item_ids:
        from shops.models import ShopReceiptLine

        for item_id, item_name in (
            ShopReceiptLine.objects.filter(item_id__in=item_ids)
            .exclude(item_name="")
            .values_list("item_id", "item_name")
            .distinct()
            .iterator(chunk_size=500)
        ):
            name = (item_name or "").strip()
            if not name:
                continue
            raw_names.add(name)
            ids = name_to_ids.setdefault(name.lower(), [])
            if item_id not in ids:
                ids.append(item_id)
    return name_to_ids, sorted(raw_names)


def _preferred_item(item_ids, item_by_id):
    """Deterministic pick for an ambiguous item-name match.

    Prefer non-suspended items (the live product), then the lowest id, so a
    name shared by duplicate or renamed items always resolves the same way.
    """
    candidates = [item_by_id[i] for i in item_ids if i in item_by_id]
    if not candidates:
        return None
    candidates.sort(key=lambda i: (bool(i.is_suspended), i.pk))
    return candidates[0]


def _movement_item_display_name(matched, snapshot_name=""):
    """Prefer live Item.name; fall back to the sale-time snapshot."""
    if matched is not None:
        live = (matched.name or "").strip()
        if live:
            return live
    snap = (snapshot_name or "").strip()
    return snap or "—"


def _pos_sale_qty_by_item(items, shop_ids, start, end):
    """Legacy POS SaleLine quantities by item name (no shop on the sale)."""
    from django.db.models import Sum

    from pos.models import SaleLine

    totals = {item.pk: 0 for item in items}
    if not items or not shop_ids or start >= end:
        return totals

    name_to_ids, names = _item_name_alias_map(items)
    if not name_to_ids:
        return totals

    sale_lines = SaleLine.objects.filter(
        sale__sold_at__gte=start,
        sale__sold_at__lt=end,
        product_name__in=names,
    )
    if shop_ids:
        sale_lines = sale_lines.filter(
            sale__employee__assigned_shops__in=shop_ids
        ).distinct()

    items_by_id = {item.pk: item for item in items}
    for row in sale_lines.values("product_name").annotate(total=Sum("quantity")):
        key = (row["product_name"] or "").strip().lower()
        pick = _preferred_item(name_to_ids.get(key) or [], items_by_id)
        if pick is not None:
            totals[pick.pk] += _qty_num(row["total"])
    return totals


def _sale_qty_by_item(items, shop_ids, start, end):
    """
    Sale quantities for stock items.

    Prefer MY-SHOP receipt lines (item FK) — accurate and indexed.
    Fall back to legacy POS SaleLine matching by product name.
    """
    item_ids = [item.pk for item in items]
    totals = {item.pk: 0 for item in items}
    if not items:
        return totals
    receipt = _receipt_sale_qty_by_item_shop(item_ids, shop_ids, start, end)
    for (item_id, _shop_id), quantity in receipt.items():
        if item_id in totals:
            totals[item_id] += quantity
    pos = _pos_sale_qty_by_item(items, shop_ids, start, end)
    for item_id, quantity in pos.items():
        totals[item_id] += quantity
    return totals


def _collapse_item_shop_qty(keyed, item_ids, keys):
    totals = {item_id: {key: 0 for key in keys} for item_id in item_ids}
    for (item_id, _shop_id), bucket in keyed.items():
        dest = totals.get(item_id)
        if dest is None:
            continue
        if isinstance(bucket, dict):
            for key in keys:
                dest[key] += _qty_num(bucket.get(key))
        else:
            dest[keys[0]] += _qty_num(bucket)
    return totals


def _item_report_closing_starting(
    *,
    current,
    after_in,
    after_out,
    after_sale,
    after_transfer_in,
    after_transfer_out,
    after_return,
    stock_in,
    stock_out,
    stock_sale,
    stock_transfer_in,
    stock_transfer_out,
    stock_return,
):
    closing = (
        current
        - after_in
        + after_out
        + after_sale
        - after_transfer_in
        + after_transfer_out
        - after_return
    )
    starting = (
        closing
        - stock_in
        + stock_out
        + stock_sale
        - stock_transfer_in
        + stock_transfer_out
        - stock_return
    )
    return starting, closing


def _paginate_item_report_groups(rows, page, page_size, *, group_by_shop=False):
    """
    Paginate report rows by item group so shop lines for one item stay together.

    Returns (page_rows, total_groups, total_pages, page).
    """
    if not rows:
        return [], 0, 1, 1

    if group_by_shop:
        groups = []
        current = []
        for row in rows:
            if row.get("is_item_start") and current:
                groups.append(current)
                current = [row]
            else:
                current.append(row)
        if current:
            groups.append(current)
    else:
        groups = [[row] for row in rows]

    total_groups = len(groups)
    total_pages = max(1, (total_groups + page_size - 1) // page_size)
    page = max(1, min(int(page or 1), total_pages))
    start = (page - 1) * page_size
    page_rows = []
    for group in groups[start : start + page_size]:
        page_rows.extend(group)
    return page_rows, total_groups, total_pages, page


def _report_page_urls(request, page, total_pages):
    """Build previous/next querystrings for report pagination."""
    if total_pages <= 1:
        return "", ""
    from urllib.parse import urlencode

    base_params = []
    for key, values in request.GET.lists():
        if key == "page":
            continue
        for value in values:
            base_params.append((key, value))
    prev_url = ""
    next_url = ""
    if page > 1:
        prev_url = "?" + urlencode(base_params + [("page", str(page - 1))])
    if page < total_pages:
        next_url = "?" + urlencode(base_params + [("page", str(page + 1))])
    return prev_url, next_url


def _build_item_report_rows(
    items,
    shop_ids,
    day_start,
    day_end,
    *,
    group_by_shop=None,
    shops_by_id=None,
):
    """
    Build item report rows for a period, including shop transfer in/out.

    Only items with activity inside the period are listed — a row whose
    whole activity is a carried start/close balance is hidden.

    closing = current - after_in + after_out + after_sale
              - after_transfer_in + after_transfer_out - after_return
    starting = closing - in + out + sale - transfer_in + transfer_out - return
    Transfers are shop-relative and counted at fulfillment (responded_at).
    """
    from datetime import timedelta

    from django.utils import timezone

    item_ids = [item.pk for item in items]
    if not item_ids:
        return []

    if group_by_shop is None:
        group_by_shop = len(shop_ids) > 1

    now = timezone.now()
    far_future = now + timedelta(days=3650)
    # When the report window ends at/after "now", there is no activity after
    # day_end yet — skip the expensive after_* queries entirely.
    need_after = day_end < now

    current_shop = _current_stock_by_item_shop(item_ids, shop_ids)
    period_moves = _movement_qty_by_item_shop(item_ids, shop_ids, day_start, day_end)
    period_transfers = _transfer_qty_by_item_shop(
        item_ids, shop_ids, day_start, day_end
    )
    period_sales_shop = _receipt_sale_qty_by_item_shop(
        item_ids, shop_ids, day_start, day_end
    )
    period_returns_shop = _return_qty_by_item_shop(
        item_ids, shop_ids, day_start, day_end
    )
    period_trade_shop = _trade_qty_by_item_shop(
        item_ids, shop_ids, day_start, day_end
    )
    if need_after:
        after_moves = _movement_qty_by_item_shop(
            item_ids, shop_ids, day_end, far_future
        )
        after_transfers = _transfer_qty_by_item_shop(
            item_ids, shop_ids, day_end, far_future
        )
        after_sales_shop = _receipt_sale_qty_by_item_shop(
            item_ids, shop_ids, day_end, far_future
        )
        after_returns_shop = _return_qty_by_item_shop(
            item_ids, shop_ids, day_end, far_future
        )
    else:
        after_moves = {}
        after_transfers = {}
        after_sales_shop = {}
        after_returns_shop = {}

    if shops_by_id is None and group_by_shop and shop_ids:
        from shops.models import Shop

        shops_by_id = {
            shop.pk: shop for shop in Shop.objects.filter(pk__in=shop_ids)
        }
    shops_by_id = shops_by_id or {}

    def row_payload(
        item,
        *,
        shop=None,
        starting,
        stock_in,
        stock_transfer_in,
        stock_out,
        stock_transfer_out,
        stock_sale,
        stock_return,
        stock_trade,
        closing,
    ):
        sale_qty = _qty_num(stock_sale)
        return_qty = _qty_num(stock_return)
        return {
            "item": item,
            "shop": shop,
            "shop_id": shop.pk if shop is not None else None,
            "shop_name": shop.name if shop is not None else "",
            "is_item_start": False,
            "is_item_total": False,
            "starting_stock": starting,
            "stock_in": stock_in,
            "stock_transfer_in": stock_transfer_in,
            "stock_out": stock_out,
            "stock_transfer_out": stock_transfer_out,
            "stock_trade": _qty_num(stock_trade),
            "stock_sale": sale_qty,
            "stock_return": return_qty,
            "net_sale": max(0, sale_qty - return_qty),
            "closing_stock": closing,
        }

    rows = []
    if group_by_shop:
        ordered_shop_ids = sorted(
            shop_ids,
            key=lambda shop_id: (
                (getattr(shops_by_id.get(shop_id), "name", None) or "").lower(),
                shop_id,
            ),
        )
        for item in items:
            shop_rows = []
            for shop_id in ordered_shop_ids:
                key = (item.pk, shop_id)
                period = period_moves.get(key) or {"in": 0, "out": 0}
                after = after_moves.get(key) or {"in": 0, "out": 0}
                transfer = period_transfers.get(key) or {"in": 0, "out": 0}
                after_transfer = after_transfers.get(key) or {"in": 0, "out": 0}
                stock_in = period["in"]
                stock_out = period["out"]
                stock_transfer_in = transfer["in"]
                stock_transfer_out = transfer["out"]
                stock_sale = period_sales_shop.get(key) or 0
                stock_return = period_returns_shop.get(key) or 0
                stock_trade = period_trade_shop.get(key) or 0
                starting, closing = _item_report_closing_starting(
                    current=current_shop.get(key) or 0,
                    after_in=after["in"],
                    after_out=after["out"],
                    after_sale=after_sales_shop.get(key) or 0,
                    after_transfer_in=after_transfer["in"],
                    after_transfer_out=after_transfer["out"],
                    after_return=after_returns_shop.get(key) or 0,
                    stock_in=stock_in,
                    stock_out=stock_out,
                    stock_sale=stock_sale,
                    stock_transfer_in=stock_transfer_in,
                    stock_transfer_out=stock_transfer_out,
                    stock_return=stock_return,
                )
                if not (
                    stock_in
                    or stock_out
                    or stock_sale
                    or stock_transfer_in
                    or stock_transfer_out
                    or stock_return
                    or stock_trade
                ):
                    continue  # untouched at this shop in the period
                shop_rows.append(
                    row_payload(
                        item,
                        shop=shops_by_id.get(shop_id),
                        starting=starting,
                        stock_in=stock_in,
                        stock_transfer_in=stock_transfer_in,
                        stock_out=stock_out,
                        stock_transfer_out=stock_transfer_out,
                        stock_sale=stock_sale,
                        stock_return=stock_return,
                        stock_trade=stock_trade,
                        closing=closing,
                    )
                )
            if not shop_rows:
                continue
            shop_rows[0]["is_item_start"] = True
            rows.extend(shop_rows)
            total = row_payload(
                item,
                starting=sum(row["starting_stock"] for row in shop_rows),
                stock_in=sum(row["stock_in"] for row in shop_rows),
                stock_transfer_in=sum(row["stock_transfer_in"] for row in shop_rows),
                stock_out=sum(row["stock_out"] for row in shop_rows),
                stock_transfer_out=sum(row["stock_transfer_out"] for row in shop_rows),
                stock_sale=sum(row["stock_sale"] for row in shop_rows),
                stock_return=sum(row["stock_return"] for row in shop_rows),
                stock_trade=sum(row["stock_trade"] for row in shop_rows),
                closing=sum(row["closing_stock"] for row in shop_rows),
            )
            total["shop_name"] = "Total"
            total["is_item_total"] = True
            rows.append(total)
        return rows

    current = _collapse_item_shop_qty(
        {k: {"qty": v} for k, v in current_shop.items()}, item_ids, ("qty",)
    )
    period_move_item = _collapse_item_shop_qty(period_moves, item_ids, ("in", "out"))
    after_move_item = _collapse_item_shop_qty(after_moves, item_ids, ("in", "out"))
    period_transfer_item = _collapse_item_shop_qty(
        period_transfers, item_ids, ("in", "out")
    )
    after_transfer_item = _collapse_item_shop_qty(
        after_transfers, item_ids, ("in", "out")
    )
    period_sale_item = {
        item_id: qty["qty"]
        for item_id, qty in _collapse_item_shop_qty(
            {k: {"qty": v} for k, v in period_sales_shop.items()}, item_ids, ("qty",)
        ).items()
    }
    after_sale_item = {
        item_id: qty["qty"]
        for item_id, qty in _collapse_item_shop_qty(
            {k: {"qty": v} for k, v in after_sales_shop.items()}, item_ids, ("qty",)
        ).items()
    }
    period_return_item = {
        item_id: qty["qty"]
        for item_id, qty in _collapse_item_shop_qty(
            {k: {"qty": v} for k, v in period_returns_shop.items()}, item_ids, ("qty",)
        ).items()
    }
    after_return_item = {
        item_id: qty["qty"]
        for item_id, qty in _collapse_item_shop_qty(
            {k: {"qty": v} for k, v in after_returns_shop.items()}, item_ids, ("qty",)
        ).items()
    }
    period_trade_item = {
        item_id: qty["qty"]
        for item_id, qty in _collapse_item_shop_qty(
            {k: {"qty": v} for k, v in period_trade_shop.items()}, item_ids, ("qty",)
        ).items()
    }
    pos_period = _pos_sale_qty_by_item(items, shop_ids, day_start, day_end)
    for item_id, quantity in pos_period.items():
        period_sale_item[item_id] = period_sale_item.get(item_id, 0) + quantity
    if need_after:
        pos_after = _pos_sale_qty_by_item(items, shop_ids, day_end, far_future)
        for item_id, quantity in pos_after.items():
            after_sale_item[item_id] = after_sale_item.get(item_id, 0) + quantity

    for item in items:
        period = period_move_item[item.pk]
        after = after_move_item[item.pk]
        transfer = period_transfer_item[item.pk]
        after_transfer = after_transfer_item[item.pk]
        stock_in = period["in"]
        stock_out = period["out"]
        stock_transfer_in = transfer["in"]
        stock_transfer_out = transfer["out"]
        stock_sale = period_sale_item.get(item.pk, 0)
        stock_return = period_return_item.get(item.pk, 0)
        stock_trade = period_trade_item.get(item.pk, 0)
        starting, closing = _item_report_closing_starting(
            current=current[item.pk]["qty"],
            after_in=after["in"],
            after_out=after["out"],
            after_sale=after_sale_item.get(item.pk, 0),
            after_transfer_in=after_transfer["in"],
            after_transfer_out=after_transfer["out"],
            after_return=after_return_item.get(item.pk, 0),
            stock_in=stock_in,
            stock_out=stock_out,
            stock_sale=stock_sale,
            stock_transfer_in=stock_transfer_in,
            stock_transfer_out=stock_transfer_out,
            stock_return=stock_return,
        )
        if not (
            stock_in
            or stock_out
            or stock_sale
            or stock_transfer_in
            or stock_transfer_out
            or stock_return
            or stock_trade
        ):
            continue  # untouched in the period — hide carried balances
        rows.append(
            row_payload(
                item,
                starting=starting,
                stock_in=stock_in,
                stock_transfer_in=stock_transfer_in,
                stock_out=stock_out,
                stock_transfer_out=stock_transfer_out,
                stock_sale=stock_sale,
                stock_return=stock_return,
                stock_trade=stock_trade,
                closing=closing,
            )
        )
    return rows


def _filter_items_by_search(items, query):
    """Filter Item objects by name/category substring (case-insensitive)."""
    q = (query or "").strip().lower()
    if not q:
        return list(items or [])
    matched = []
    for item in items or []:
        hay = f"{getattr(item, 'name', '') or ''} {getattr(item, 'category', '') or ''}"
        if q in hay.lower():
            matched.append(item)
    return matched


def _empty_daily_qty_bucket():
    return {
        "in": 0,
        "out": 0,
        "transfer_in": 0,
        "transfer_out": 0,
        "sale": 0,
        "return": 0,
        "trade": 0,
    }


def _local_report_date(value):
    """Convert a datetime to the local calendar date used by stock reports."""
    from django.utils import timezone

    if value is None:
        return None
    if timezone.is_naive(value):
        value = timezone.make_aware(value, timezone.get_current_timezone())
    return timezone.localtime(value).date()


def _daily_activity_by_item(items, shop_ids, day_start, day_end):
    """
    Aggregate stock activity by (item_id, local date) for Daily report rows.

    Sources match _build_item_report_rows: stock in/out, fulfilled transfers,
    receipt sales (+ legacy POS), returns, and trade-tagged units.

    Bucketing is done in Python (local date) because MySQL TruncDate on related
    DateTimeFields can return NULL on some MariaDB/XAMPP setups.
    """
    from django.db.models import Q

    from shops.models import ShopReceiptKind, ShopReceiptLine

    from .models import (
        StockEntrySource,
        StockMovementLine,
        StockMovementType,
        StockOutReason,
        StockRequestStatus,
    )

    item_ids = [item.pk for item in items]
    daily = {}
    if not item_ids or not shop_ids or day_start >= day_end:
        return daily

    sql_item_ids = _item_ids_for_sql(item_ids)
    item_id_set = set(item_ids)

    def bucket(item_id, day):
        if item_id not in item_id_set or day is None:
            return None
        key = (item_id, day)
        if key not in daily:
            daily[key] = _empty_daily_qty_bucket()
        return daily[key]

    def add_qty(item_id, happened_at, field, quantity):
        qty = _qty_num(quantity)
        if qty == 0:
            return
        dest = bucket(item_id, _local_report_date(happened_at))
        if dest is not None:
            dest[field] += qty

    # Stock in / out (exclude customer returns — counted under return).
    move_qs = StockMovementLine.objects.filter(
        movement__shop_id__in=shop_ids,
        movement__created_at__gte=day_start,
        movement__created_at__lt=day_end,
        movement__movement_type__in=[
            StockMovementType.IN,
            StockMovementType.OUT,
        ],
    ).exclude(movement__entry_source=StockEntrySource.CUSTOMER_RETURN)
    if sql_item_ids is not None:
        move_qs = move_qs.filter(item_id__in=sql_item_ids)
    for row in move_qs.values(
        "item_id", "quantity", "movement__created_at", "movement__movement_type"
    ):
        field = (
            "in"
            if row["movement__movement_type"] == StockMovementType.IN
            else "out"
            if row["movement__movement_type"] == StockMovementType.OUT
            else None
        )
        if field:
            add_qty(row["item_id"], row["movement__created_at"], field, row["quantity"])

    # Fulfilled transfers counted at responded_at.
    transfer_base = StockMovementLine.objects.filter(
        movement__movement_type=StockMovementType.REQUEST,
        movement__request_status=StockRequestStatus.FULFILLED,
        movement__responded_at__gte=day_start,
        movement__responded_at__lt=day_end,
        quantity__gt=0,
    )
    if sql_item_ids is not None:
        transfer_base = transfer_base.filter(item_id__in=sql_item_ids)

    for row in transfer_base.filter(movement__shop_id__in=shop_ids).values(
        "item_id", "quantity", "movement__responded_at"
    ):
        add_qty(
            row["item_id"],
            row["movement__responded_at"],
            "transfer_out",
            row["quantity"],
        )

    for row in transfer_base.filter(
        movement__requested_from_shop_id__in=shop_ids
    ).values("item_id", "quantity", "movement__responded_at"):
        add_qty(
            row["item_id"],
            row["movement__responded_at"],
            "transfer_in",
            row["quantity"],
        )

    # Receipt sales.
    sale_qs = ShopReceiptLine.objects.filter(
        item_id__isnull=False,
        receipt__shop_id__in=shop_ids,
        receipt__created_at__gte=day_start,
        receipt__created_at__lt=day_end,
        receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
    )
    if sql_item_ids is not None:
        sale_qs = sale_qs.filter(item_id__in=sql_item_ids)
    for row in sale_qs.values("item_id", "quantity", "receipt__created_at"):
        add_qty(row["item_id"], row["receipt__created_at"], "sale", row["quantity"])

    # Legacy POS sales by product name (current + historical receipt aliases).
    from pos.models import SaleLine

    name_to_ids, names = _item_name_alias_map(items)
    if names:
        pos_qs = SaleLine.objects.filter(
            sale__sold_at__gte=day_start,
            sale__sold_at__lt=day_end,
            product_name__in=names,
        )
        if shop_ids:
            pos_qs = pos_qs.filter(
                sale__employee__assigned_shops__in=shop_ids
            ).distinct()
        pos_items_by_id = {item.pk: item for item in items}
        for row in pos_qs.values("product_name", "quantity", "sale__sold_at"):
            key = (row["product_name"] or "").strip().lower()
            pick = _preferred_item(name_to_ids.get(key) or [], pos_items_by_id)
            if pick is not None:
                add_qty(pick.pk, row["sale__sold_at"], "sale", row["quantity"])

    # Customer returns (batch-aware).
    return_qs = ShopReceiptLine.objects.filter(
        item_id__isnull=False,
        receipt__shop_id__in=shop_ids,
        returned_quantity__gt=0,
    ).filter(
        Q(receipt__last_returned_at__gte=day_start, receipt__last_returned_at__lt=day_end)
        | ~Q(return_batches=[])
    )
    if sql_item_ids is not None:
        return_qs = return_qs.filter(item_id__in=sql_item_ids)
    for row in return_qs.values(
        "item_id",
        "returned_quantity",
        "return_batches",
        "receipt__last_returned_at",
    ):
        item_id = row["item_id"]
        if item_id not in item_id_set:
            continue
        batches = row["return_batches"] or []
        if isinstance(batches, list) and batches:
            for batch in batches:
                if not isinstance(batch, dict):
                    continue
                happened_at = _parse_return_batch_at(batch.get("at"))
                if (
                    happened_at is None
                    or happened_at < day_start
                    or happened_at >= day_end
                ):
                    continue
                qty = _qty_num(batch.get("qty"))
                if qty > 0:
                    add_qty(item_id, happened_at, "return", qty)
            continue
        happened_at = row["receipt__last_returned_at"]
        if happened_at is None or happened_at < day_start or happened_at >= day_end:
            continue
        add_qty(item_id, happened_at, "return", row["returned_quantity"])

    # Trade-tagged units (movements + settled trade sales).
    trade_filter = (
        Q(movement__entry_source=StockEntrySource.TRADE_OUT)
        | Q(movement__entry_source=StockEntrySource.TRADE_IN)
        | Q(movement__entry_source=StockEntrySource.TRADE_EXCHANGE)
        | Q(reason=StockOutReason.TRADE_OUT)
        | Q(reason=StockOutReason.TRADE_IN)
        | (
            Q(movement__entry_source=StockEntrySource.CUSTOMER_RETURN)
            & (
                Q(note__icontains="trade")
                | Q(movement__notes__icontains="trade")
            )
        )
    )
    trade_line_qs = StockMovementLine.objects.filter(
        movement__shop_id__in=shop_ids,
        movement__created_at__gte=day_start,
        movement__created_at__lt=day_end,
    ).filter(trade_filter)
    if sql_item_ids is not None:
        trade_line_qs = trade_line_qs.filter(item_id__in=sql_item_ids)
    for row in trade_line_qs.values("item_id", "quantity", "movement__created_at"):
        add_qty(row["item_id"], row["movement__created_at"], "trade", row["quantity"])

    trade_receipt_qs = ShopReceiptLine.objects.filter(
        item_id__isnull=False,
        receipt__shop_id__in=shop_ids,
        receipt__created_at__gte=day_start,
        receipt__created_at__lt=day_end,
        receipt__settled_from_trade=True,
        receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
    )
    if sql_item_ids is not None:
        trade_receipt_qs = trade_receipt_qs.filter(item_id__in=sql_item_ids)
    for row in trade_receipt_qs.values("item_id", "quantity", "receipt__created_at"):
        add_qty(row["item_id"], row["receipt__created_at"], "trade", row["quantity"])

    return daily


def _period_starting_stock_by_item(items, shop_ids, day_start, day_end):
    """Starting stock at day_start for each item (shops collapsed)."""
    from datetime import timedelta

    from django.utils import timezone

    item_ids = [item.pk for item in items]
    starting = {item_id: 0 for item_id in item_ids}
    if not item_ids or not shop_ids:
        return starting

    now = timezone.now()
    far_future = now + timedelta(days=3650)
    need_after = day_end < now

    current_shop = _current_stock_by_item_shop(item_ids, shop_ids)
    period_moves = _movement_qty_by_item_shop(item_ids, shop_ids, day_start, day_end)
    period_transfers = _transfer_qty_by_item_shop(
        item_ids, shop_ids, day_start, day_end
    )
    period_sales_shop = _receipt_sale_qty_by_item_shop(
        item_ids, shop_ids, day_start, day_end
    )
    period_returns_shop = _return_qty_by_item_shop(
        item_ids, shop_ids, day_start, day_end
    )
    if need_after:
        after_moves = _movement_qty_by_item_shop(
            item_ids, shop_ids, day_end, far_future
        )
        after_transfers = _transfer_qty_by_item_shop(
            item_ids, shop_ids, day_end, far_future
        )
        after_sales_shop = _receipt_sale_qty_by_item_shop(
            item_ids, shop_ids, day_end, far_future
        )
        after_returns_shop = _return_qty_by_item_shop(
            item_ids, shop_ids, day_end, far_future
        )
    else:
        after_moves = {}
        after_transfers = {}
        after_sales_shop = {}
        after_returns_shop = {}

    current = _collapse_item_shop_qty(
        {k: {"qty": v} for k, v in current_shop.items()}, item_ids, ("qty",)
    )
    period_move_item = _collapse_item_shop_qty(period_moves, item_ids, ("in", "out"))
    after_move_item = _collapse_item_shop_qty(after_moves, item_ids, ("in", "out"))
    period_transfer_item = _collapse_item_shop_qty(
        period_transfers, item_ids, ("in", "out")
    )
    after_transfer_item = _collapse_item_shop_qty(
        after_transfers, item_ids, ("in", "out")
    )
    period_sale_item = {
        item_id: qty["qty"]
        for item_id, qty in _collapse_item_shop_qty(
            {k: {"qty": v} for k, v in period_sales_shop.items()}, item_ids, ("qty",)
        ).items()
    }
    after_sale_item = {
        item_id: qty["qty"]
        for item_id, qty in _collapse_item_shop_qty(
            {k: {"qty": v} for k, v in after_sales_shop.items()}, item_ids, ("qty",)
        ).items()
    }
    period_return_item = {
        item_id: qty["qty"]
        for item_id, qty in _collapse_item_shop_qty(
            {k: {"qty": v} for k, v in period_returns_shop.items()}, item_ids, ("qty",)
        ).items()
    }
    after_return_item = {
        item_id: qty["qty"]
        for item_id, qty in _collapse_item_shop_qty(
            {k: {"qty": v} for k, v in after_returns_shop.items()}, item_ids, ("qty",)
        ).items()
    }
    pos_period = _pos_sale_qty_by_item(items, shop_ids, day_start, day_end)
    for item_id, quantity in pos_period.items():
        period_sale_item[item_id] = period_sale_item.get(item_id, 0) + quantity
    if need_after:
        pos_after = _pos_sale_qty_by_item(items, shop_ids, day_end, far_future)
        for item_id, quantity in pos_after.items():
            after_sale_item[item_id] = after_sale_item.get(item_id, 0) + quantity

    for item in items:
        period = period_move_item[item.pk]
        after = after_move_item[item.pk]
        transfer = period_transfer_item[item.pk]
        after_transfer = after_transfer_item[item.pk]
        stock_in = period["in"]
        stock_out = period["out"]
        stock_transfer_in = transfer["in"]
        stock_transfer_out = transfer["out"]
        stock_sale = period_sale_item.get(item.pk, 0)
        stock_return = period_return_item.get(item.pk, 0)
        start, _closing = _item_report_closing_starting(
            current=current[item.pk]["qty"],
            after_in=after["in"],
            after_out=after["out"],
            after_sale=after_sale_item.get(item.pk, 0),
            after_transfer_in=after_transfer["in"],
            after_transfer_out=after_transfer["out"],
            after_return=after_return_item.get(item.pk, 0),
            stock_in=stock_in,
            stock_out=stock_out,
            stock_sale=stock_sale,
            stock_transfer_in=stock_transfer_in,
            stock_transfer_out=stock_transfer_out,
            stock_return=stock_return,
        )
        starting[item.pk] = start
    return starting


def _build_item_report_daily_rows(items, shop_ids, day_start, day_end):
    """
    One row per (item, local day) with activity in [day_start, day_end).

    Start/Close chain from period starting stock; quiet days are omitted.
    Shops are collapsed (no per-shop split).
    """
    items = list(items or [])
    if not items or not shop_ids or day_start >= day_end:
        return []

    daily = _daily_activity_by_item(items, shop_ids, day_start, day_end)
    if not daily:
        return []

    starting_by_item = _period_starting_stock_by_item(
        items, shop_ids, day_start, day_end
    )
    dates_by_item = {}
    for (item_id, day), bucket in daily.items():
        if not any(bucket.get(key) for key in bucket):
            continue
        dates_by_item.setdefault(item_id, []).append(day)
    for item_id in dates_by_item:
        dates_by_item[item_id].sort()

    rows = []
    for item in items:
        activity_days = dates_by_item.get(item.pk) or []
        if not activity_days:
            continue
        running = _qty_num(starting_by_item.get(item.pk))
        for day in activity_days:
            bucket = daily.get((item.pk, day)) or _empty_daily_qty_bucket()
            stock_in = _qty_num(bucket["in"])
            stock_out = _qty_num(bucket["out"])
            stock_transfer_in = _qty_num(bucket["transfer_in"])
            stock_transfer_out = _qty_num(bucket["transfer_out"])
            stock_sale = _qty_num(bucket["sale"])
            stock_return = _qty_num(bucket["return"])
            stock_trade = _qty_num(bucket["trade"])
            closing = (
                running
                + stock_in
                + stock_transfer_in
                - stock_out
                - stock_transfer_out
                - stock_sale
                + stock_return
            )
            rows.append(
                {
                    "item": item,
                    "report_date": day,
                    "shop": None,
                    "shop_name": "",
                    "is_item_start": False,
                    "is_item_total": False,
                    "is_daily_row": True,
                    "starting_stock": running,
                    "stock_in": stock_in,
                    "stock_transfer_in": stock_transfer_in,
                    "stock_out": stock_out,
                    "stock_transfer_out": stock_transfer_out,
                    "stock_trade": stock_trade,
                    "stock_sale": stock_sale,
                    "stock_return": stock_return,
                    "net_sale": max(0, stock_sale - stock_return),
                    "closing_stock": closing,
                }
            )
            running = closing
    return rows


def _transfer_direction(movement, shop_ids):
    """In/out relative to the shops in the current filter."""
    from .models import StockMovementType

    if movement.movement_type != StockMovementType.REQUEST or not shop_ids:
        return ""
    shop_set = set(shop_ids)
    # shop = sender (out), requested_from_shop = receiver (in)
    source_match = movement.shop_id in shop_set
    dest_match = (
        movement.requested_from_shop_id in shop_set
        if movement.requested_from_shop_id
        else False
    )
    if dest_match and source_match:
        return "both"
    if dest_match:
        return "in"
    if source_match:
        return "out"
    return ""


def _transfer_event_label(*, event_type, direction):
    # Pending requests have been sent but not yet received.
    if direction == "out" or event_type == "request":
        return "Transfer (Sent)"
    if direction == "in":
        return "Transfer (Received)"
    return "Transfer"


def _timeline_type_css_class(event):
    """CSS modifier for timeline type/qty badges (matches report T-in / T-out)."""
    direction = (event.get("transfer_direction") or "").strip()
    if direction == "in" or direction == "both":
        return "transfer-in"
    if direction == "out":
        return "transfer-out"
    return (event.get("event_type") or "all").replace(" ", "-")


def _request_transfer_counts_toward_units(movement) -> bool:
    """Fulfilled transfers are counted when stock moves (responded_at), not when submitted."""
    from .models import StockRequestStatus

    return movement.request_status != StockRequestStatus.FULFILLED


def _transfer_people_for_movement(movement):
    """Sent-by / received-by names for inter-shop transfers.

    Send/confirm model: created_by sent from movement.shop;
    responded_by confirmed at movement.requested_from_shop.
    """
    from .models import StockMovementType

    if movement.movement_type != StockMovementType.REQUEST:
        return "", ""
    return (
        _employee_display_name(movement.created_by),
        _employee_display_name(movement.responded_by),
    )


def _timeline_trade_label(*, movement=None, line=None, receipt=None, note=""):
    """Human label for trade-related stock/receipt activity, else empty."""
    from .models import StockEntrySource, StockOutReason

    source = (getattr(movement, "entry_source", None) or "").strip()
    if source == StockEntrySource.TRADE_OUT:
        return "Trade out"
    if source == StockEntrySource.TRADE_IN:
        return "Trade in"
    if source == StockEntrySource.TRADE_EXCHANGE:
        return "Trade exchange"
    if source == StockEntrySource.CUSTOMER_RETURN:
        text = (note or getattr(line, "note", None) or getattr(movement, "notes", None) or "")
        if "trade return" in text.lower() or "trade" in text.lower():
            return "Trade return"

    reason = (getattr(line, "reason", None) or "").strip()
    if reason == StockOutReason.TRADE_OUT:
        return "Trade out"
    if reason == StockOutReason.TRADE_IN:
        return "Trade in"

    if receipt is not None:
        from shops.models import ShopReceiptKind

        kind = getattr(receipt, "kind", None) or ""
        if kind == ShopReceiptKind.TRADE_OUT:
            return "Trade out"
        if kind == ShopReceiptKind.TRADE_IN:
            return "Trade in"
        if getattr(receipt, "settled_from_trade", False):
            return "Trade sale"

    text = (note or "").strip().lower()
    if text.startswith("trade out"):
        return "Trade out"
    if "trade return" in text:
        return "Trade return"
    if "trade exchange" in text:
        return "Trade exchange"
    return ""


def _trade_receipt_number_from_text(text):
    """Pull receipt number from trade movement notes when present."""
    note = (text or "").strip()
    for prefix in (
        "Trade out · ",
        "Trade out ",
        "Trade in return on ",
        "Trade in · ",
        "Trade in ",
        "Trade return on ",
        "Trade exchange · ",
        "Trade exchange ",
    ):
        if note.startswith(prefix):
            rest = note[len(prefix) :].strip()
            # Drop trailing ": reason" / " · client" suffixes some notes carry.
            for cut in (" · ", ":"):
                rest = rest.split(cut, 1)[0].strip()
            return rest
    return ""


def _trade_receipt_movement_coverage(*, shop_ids, day_start, day_end):
    """(in_covered, out_covered) of (receipt_number, item_id) pairs already
    represented by trade/return stock movements, split by stock direction.

    Trade checkouts only write ledger movements for stock-tracked items;
    receipt-derived trade events skip a line when its movement exists so
    the same trade isn't listed twice.
    """
    from .models import StockEntrySource, StockMovementLine, StockMovementType

    covered_in = set()
    covered_out = set()
    for movement_type, movement_notes, note, item_id in (
        StockMovementLine.objects.filter(
            movement__created_at__gte=day_start,
            movement__created_at__lt=day_end,
            movement__shop_id__in=list(shop_ids),
            item_id__isnull=False,
        )
        .filter(
            Q(
                movement__entry_source__in=(
                    StockEntrySource.TRADE_OUT,
                    StockEntrySource.TRADE_IN,
                    StockEntrySource.TRADE_EXCHANGE,
                )
            )
            | Q(movement__entry_source=StockEntrySource.CUSTOMER_RETURN)
        )
        .values_list(
            "movement__movement_type", "movement__notes", "note", "item_id"
        )
    ):
        receipt_number = _trade_receipt_number_from_text(
            note or ""
        ) or _trade_receipt_number_from_text(movement_notes or "")
        if not receipt_number:
            continue
        if movement_type == StockMovementType.OUT:
            covered_out.add((receipt_number, item_id))
        else:
            covered_in.add((receipt_number, item_id))
    return covered_in, covered_out


def _timeline_event_from_movement_line(
    *,
    movement,
    line,
    happened_at,
    event_type,
    event_label,
    actor,
    counts_toward_transfer=True,
    transfer_direction="",
):
    parties = _movement_parties_for_line(movement=movement, line=line)
    from .models import StockMovementType

    sent_by, received_by = _transfer_people_for_movement(movement)
    by_label = _employee_display_name(actor)

    note = line.note or ""
    trade_label = _timeline_trade_label(
        movement=movement, line=line, note=note or movement.notes or ""
    )
    receipt_number = _trade_receipt_number_from_text(note) or _trade_receipt_number_from_text(
        movement.notes or ""
    )

    is_transfer = movement.movement_type == StockMovementType.REQUEST
    from_shop_name = (
        movement.shop.name if is_transfer and movement.shop else ""
    )
    to_shop_name = (
        movement.requested_from_shop.name
        if is_transfer and movement.requested_from_shop
        else ""
    )
    # From ↔ Sent (sender shop + sender person); To ↔ Received (receiver).
    if is_transfer:
        parties = {
            **parties,
            "from_label": from_shop_name or parties.get("from_label") or "—",
            "to_label": to_shop_name or parties.get("to_label") or "—",
        }

    return {
        "happened_at": happened_at,
        "event_type": event_type,
        "event_label": event_label,
        "shop_name": movement.shop.name if movement.shop else "—",
        "shop_id": movement.shop_id,
        "source_shop_id": movement.shop_id,
        "destination_shop_id": movement.requested_from_shop_id,
        "from_shop_name": from_shop_name,
        "to_shop_name": to_shop_name,
        "item_name": (
            line.item.name if line.item else (line.item_name or "Deleted item")
        ),
        "item_category": line.item.category if line.item else "",
        "item_id": line.item_id,
        "quantity": _qty_num(line.quantity),
        "reason": _stock_out_reason_label(line),
        "payment_status": (
            line.get_payment_status_display() if line.payment_status else ""
        ),
        "note": note,
        "by": by_label,
        "sent_by": sent_by,
        "requested_by": sent_by,  # alias: Sent column / legacy callers
        "received_by": received_by,
        "serial_numbers": _movement_serial_numbers(line.serial_numbers),
        "movement_id": movement.pk,
        "receipt_number": receipt_number,
        "receipt_status": "",
        "trade": trade_label,
        "counts_toward_transfer": counts_toward_transfer,
        "transfer_direction": transfer_direction,
        **parties,
    }


def _build_movement_timeline(
    *,
    shop_ids,
    day_start,
    day_end,
    item_mode,
    selected_categories,
    selected_item_ids,
    report_items,
    event_filter="all",
):
    """
    Chronological stock events for the filtered period (oldest first).
    Stock in, stock out, and request come from movements; sales are separate events.
    Accepted stock requests also appear when stock moves (responded_at), not only when submitted.

    event_filter narrows which data sources are queried so filtered views avoid
    loading unrelated sales/returns/transfers for the whole period.
    """
    from django.db.models import Prefetch, Q

    from .models import (
        StockEntrySource,
        StockMovement,
        StockMovementLine,
        StockMovementType,
        StockOutReason,
        StockRequestStatus,
    )

    events = []
    units_in = 0
    units_out = 0
    units_request = 0
    units_sale = 0

    if not shop_ids:
        return events, units_in, units_out, units_request, units_sale

    if isinstance(event_filter, (set, frozenset)):
        cleaned = frozenset(
            key for key in event_filter if key in MOVEMENT_EVENT_FILTER_TYPES or key == "all"
        )
        event_filters = (
            frozenset({"all"})
            if not cleaned or "all" in cleaned or len(cleaned) >= len(MOVEMENT_EVENT_TYPE_ORDER)
            else cleaned
        )
    elif isinstance(event_filter, (list, tuple)):
        event_filters = _parse_movement_event_filters(list(event_filter))
    else:
        event_filters = _parse_movement_event_filters([event_filter])
    filters_all = _event_filters_are_all(event_filters)

    # Which sources this filter needs from the database.
    need_stock_movements = filters_all or bool(
        event_filters & {"in", "out", "return", "trade_in", "trade_out"}
    )
    need_fulfilled_transfers = filters_all or bool(
        event_filters & {"transfer", "transfer_in", "transfer_out"}
    )
    # Sale/return filters also need the companion type for receipt grouping.
    # Trade-labelled receipt events are outbound sales ("Trade sale") or
    # inbound returns, so each trade filter loads its own receipt source.
    need_receipt_sales = filters_all or bool(
        event_filters & {"sale", "return", "trade_out"}
    )
    need_legacy_returns = filters_all or bool(
        event_filters & {"sale", "return", "trade_in"}
    )
    need_pos_sales = filters_all or "sale" in event_filters
    # Trade receipts fallback: trades on untracked items write no stock
    # movements, so their receipt lines become the events instead.
    need_trade_receipts = filters_all or bool(
        event_filters & {"in", "out", "return", "trade_in", "trade_out"}
    )

    line_qs = StockMovementLine.objects.select_related("item").order_by("id")
    movement_filter = Q(
        created_at__gte=day_start,
        created_at__lt=day_end,
        shop_id__in=shop_ids,
    )

    if item_mode == "category" and selected_categories:
        movement_filter &= Q(lines__item__category__in=selected_categories)
        line_qs = line_qs.filter(item__category__in=selected_categories)
    elif item_mode == "items" and selected_item_ids:
        movement_filter &= Q(lines__item_id__in=selected_item_ids)
        line_qs = line_qs.filter(item_id__in=selected_item_ids)

    if need_stock_movements:
        if not filters_all:
            type_q = Q()
            if "in" in event_filters:
                type_q |= Q(movement_type=StockMovementType.IN) & ~Q(
                    entry_source=StockEntrySource.CUSTOMER_RETURN
                )
            if "out" in event_filters:
                type_q |= Q(movement_type=StockMovementType.OUT)
            if "return" in event_filters:
                type_q |= Q(
                    movement_type=StockMovementType.IN,
                    entry_source=StockEntrySource.CUSTOMER_RETURN,
                )
            if "trade_in" in event_filters or "trade_out" in event_filters:
                # Superset of trade-tagged movements — the event-level filter
                # decides direction afterwards.
                type_q |= Q(
                    entry_source__in=(
                        StockEntrySource.TRADE_OUT,
                        StockEntrySource.TRADE_IN,
                        StockEntrySource.TRADE_EXCHANGE,
                    )
                ) | Q(
                    lines__reason__in=(
                        StockOutReason.TRADE_OUT,
                        StockOutReason.TRADE_IN,
                    )
                )
                if "trade_in" in event_filters:
                    type_q |= Q(
                        movement_type=StockMovementType.IN,
                        entry_source=StockEntrySource.CUSTOMER_RETURN,
                    )
            if type_q:
                movement_filter &= type_q
        # filters_all: keep in/out/request submitted rows without narrowing

        movements = (
            StockMovement.objects.filter(movement_filter)
            .distinct()
            .select_related(
                "shop",
                "requested_from_shop",
                "created_by__user",
                "responded_by__user",
            )
            .prefetch_related(Prefetch("lines", queryset=line_qs))
            .order_by("created_at", "pk")
        )

        type_labels = {
            StockMovementType.IN: "Stock in",
            StockMovementType.OUT: "Stock out",
            StockMovementType.REQUEST: "Stock transfer",
        }

        for movement in movements:
            is_customer_return = (
                movement.entry_source == StockEntrySource.CUSTOMER_RETURN
            )
            for line in movement.lines.all():
                counts_toward_transfer = False
                transfer_direction = ""
                if movement.movement_type == StockMovementType.REQUEST:
                    counts_toward_transfer = _request_transfer_counts_toward_units(
                        movement
                    )
                    transfer_direction = _transfer_direction(movement, shop_ids)
                if is_customer_return:
                    event_type = "return"
                    event_label = "Return"
                else:
                    event_type = movement.movement_type
                    event_label = type_labels.get(
                        movement.movement_type, movement.get_movement_type_display()
                    )
                if transfer_direction:
                    event_label = _transfer_event_label(
                        event_type=event_type,
                        direction=transfer_direction,
                    )
                event = _timeline_event_from_movement_line(
                    movement=movement,
                    line=line,
                    happened_at=movement.created_at,
                    event_type=event_type,
                    event_label=event_label,
                    actor=movement.created_by,
                    counts_toward_transfer=counts_toward_transfer,
                    transfer_direction=transfer_direction,
                )
                if is_customer_return:
                    note = (line.note or movement.notes or "").strip()
                    receipt_number = ""
                    for prefix in (
                        "Trade return on ",
                        "Return on ",
                        "Customer return on ",
                    ):
                        if note.startswith(prefix):
                            receipt_number = note[len(prefix) :].strip()
                            break
                    event["receipt_number"] = receipt_number
                    event["reason"] = "Return"
                    event["note"] = note or (
                        f"Return on {receipt_number}"
                        if receipt_number
                        else "Customer return"
                    )
                    event["trade"] = _timeline_trade_label(
                        movement=movement, line=line, note=event["note"]
                    )
                events.append(event)
                if is_customer_return:
                    continue
                if movement.movement_type == StockMovementType.IN:
                    units_in += _qty_num(line.quantity)
                elif movement.movement_type == StockMovementType.OUT:
                    units_out += _qty_num(line.quantity)
                elif (
                    movement.movement_type == StockMovementType.REQUEST
                    and counts_toward_transfer
                ):
                    units_request += _qty_num(line.quantity)

    if need_fulfilled_transfers:
        fulfilled_line_qs = StockMovementLine.objects.select_related("item").order_by(
            "id"
        )
        fulfilled_filter = Q(
            movement_type=StockMovementType.REQUEST,
            request_status=StockRequestStatus.FULFILLED,
            responded_at__gte=day_start,
            responded_at__lt=day_end,
        ) & (Q(shop_id__in=shop_ids) | Q(requested_from_shop_id__in=shop_ids))

        if item_mode == "category" and selected_categories:
            fulfilled_filter &= Q(lines__item__category__in=selected_categories)
            fulfilled_line_qs = fulfilled_line_qs.filter(
                item__category__in=selected_categories
            )
        elif item_mode == "items" and selected_item_ids:
            fulfilled_filter &= Q(lines__item_id__in=selected_item_ids)
            fulfilled_line_qs = fulfilled_line_qs.filter(item_id__in=selected_item_ids)

        fulfilled_movements = (
            StockMovement.objects.filter(fulfilled_filter)
            .distinct()
            .select_related(
                "shop",
                "requested_from_shop",
                "created_by__user",
                "responded_by__user",
            )
            .prefetch_related(Prefetch("lines", queryset=fulfilled_line_qs))
            .order_by("responded_at", "pk")
        )

        for movement in fulfilled_movements:
            for line in movement.lines.all():
                if line.quantity <= 0:
                    continue
                transfer_direction = _transfer_direction(movement, shop_ids)
                event_label = _transfer_event_label(
                    event_type="transfer_fulfilled",
                    direction=transfer_direction,
                )
                events.append(
                    _timeline_event_from_movement_line(
                        movement=movement,
                        line=line,
                        happened_at=movement.responded_at,
                        event_type="transfer_fulfilled",
                        event_label=event_label,
                        actor=movement.responded_by,
                        transfer_direction=transfer_direction,
                    )
                )
                units_request += _qty_num(line.quantity)

    # Sales / returns from receipts and legacy POS — skipped for transfer/in/out filters.
    from pos.models import SaleLine
    from shops.models import ShopReceiptKind, ShopReceiptLine, ShopReceiptStatus

    item_by_id = {item.pk: item for item in report_items}
    pos_name_to_ids, pos_raw_names = _item_name_alias_map(report_items)
    item_by_name = {}
    for key, item_ids in pos_name_to_ids.items():
        candidate = _preferred_item(item_ids, item_by_id)
        if candidate is not None:
            item_by_name[key] = candidate

    if need_receipt_sales:
        receipt_lines = (
            ShopReceiptLine.objects.filter(
                receipt__created_at__gte=day_start,
                receipt__created_at__lt=day_end,
                receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
                receipt__shop_id__in=shop_ids,
            )
            .select_related(
                "receipt",
                "receipt__shop",
                "receipt__created_by__user",
                "receipt__last_returned_by__user",
                "receipt__client",
                "item",
            )
            .order_by("receipt__created_at", "id")
        )
        if item_mode == "category" and selected_categories:
            receipt_lines = receipt_lines.filter(
                item__category__in=selected_categories
            )
        elif item_mode == "items" and selected_item_ids:
            receipt_lines = receipt_lines.filter(item_id__in=selected_item_ids)

        for line in receipt_lines.iterator(chunk_size=500):
            matched = item_by_id.get(line.item_id) or item_by_name.get(
                (line.item_name or "").strip().lower()
            )
            if matched is None and line.item_id and line.item:
                matched = line.item
            parties = _movement_parties_for_receipt(receipt=line.receipt)
            receipt_status = line.receipt.status
            sale_label = "Stock sale"
            if receipt_status == ShopReceiptStatus.CANCELLED:
                sale_label = "Sale (cancelled)"
            elif receipt_status == ShopReceiptStatus.PARTIAL_RETURN:
                sale_label = "Sale (partial return)"
            if line.receipt.kind == ShopReceiptKind.CREDIT:
                sale_label = sale_label.replace("Sale", "Credit sale").replace(
                    "Stock sale", "Credit sale"
                )
            snapshot_name = (line.item_name or "").strip()
            events.append(
                {
                    "happened_at": line.receipt.created_at,
                    "event_type": "sale",
                    "event_label": sale_label,
                    "shop_name": (
                        line.receipt.shop.name if line.receipt.shop_id else "—"
                    ),
                    "shop_id": line.receipt.shop_id,
                    "source_shop_id": None,
                    "from_shop_name": "",
                    "item_name": _movement_item_display_name(matched, snapshot_name),
                    "item_name_snapshot": snapshot_name,
                    "item_category": (
                        matched.category
                        if matched
                        else (
                            line.item.category
                            if line.item_id and line.item
                            else ""
                        )
                    ),
                    "item_id": line.item_id,
                    "quantity": _qty_num(line.quantity),
                    "reason": "",
                    "payment_status": parties["pay"] if parties["pay"] != "—" else "",
                    "note": "",
                    "by": _employee_display_name(line.receipt.created_by),
                    "serial_numbers": _movement_serial_numbers(line.serial_numbers),
                    "movement_id": None,
                    "receipt_number": line.receipt.receipt_number,
                    "receipt_status": receipt_status,
                    "trade": _timeline_trade_label(receipt=line.receipt),
                    **parties,
                }
            )
            units_sale += _qty_num(line.quantity)

    if need_trade_receipts:
        # Trade-out / trade-in receipts. Tracked items also wrote a
        # StockMovement — those lines are skipped via the coverage sets
        # so the trade isn't listed twice; untracked lines only exist
        # here, so this is what makes them appear in movements at all.
        covered_in, covered_out = _trade_receipt_movement_coverage(
            shop_ids=shop_ids, day_start=day_start, day_end=day_end
        )
        trade_receipt_lines = (
            ShopReceiptLine.objects.filter(
                receipt__created_at__gte=day_start,
                receipt__created_at__lt=day_end,
                receipt__kind__in=(
                    ShopReceiptKind.TRADE_OUT,
                    ShopReceiptKind.TRADE_IN,
                ),
                receipt__shop_id__in=shop_ids,
            )
            .select_related(
                "receipt",
                "receipt__shop",
                "receipt__created_by__user",
                "receipt__last_returned_by__user",
                "receipt__client",
                "item",
            )
            .order_by("receipt__created_at", "id")
        )
        if item_mode == "category" and selected_categories:
            trade_receipt_lines = trade_receipt_lines.filter(
                item__category__in=selected_categories
            )
        elif item_mode == "items" and selected_item_ids:
            trade_receipt_lines = trade_receipt_lines.filter(
                item_id__in=selected_item_ids
            )

        for line in trade_receipt_lines.iterator(chunk_size=500):
            receipt = line.receipt
            receipt_number = receipt.receipt_number
            is_out = receipt.kind == ShopReceiptKind.TRADE_OUT
            covered = covered_out if is_out else covered_in
            if line.item_id and (receipt_number, line.item_id) in covered:
                continue
            matched = item_by_id.get(line.item_id) or item_by_name.get(
                (line.item_name or "").strip().lower()
            )
            if matched is None and line.item_id and line.item:
                matched = line.item
            parties = _movement_parties_for_receipt(receipt=receipt)
            receipt_status = receipt.status
            snapshot_name = (line.item_name or "").strip()
            trade_label = "Trade out" if is_out else "Trade in"
            event_label = trade_label
            if receipt_status == ShopReceiptStatus.CANCELLED:
                event_label = f"{trade_label} (cancelled)"
            elif receipt_status == ShopReceiptStatus.PARTIAL_RETURN:
                event_label = f"{trade_label} (partial return)"
            if is_out:
                party_fields = parties
            else:
                # Trade in moves stock client → shop (reverse of a sale).
                party_fields = {
                    **parties,
                    "from_label": parties.get("to_label", "—"),
                    "to_label": parties.get("from_label", "—"),
                }
            events.append(
                {
                    "happened_at": receipt.created_at,
                    "event_type": "out" if is_out else "in",
                    "event_label": event_label,
                    "shop_name": (
                        receipt.shop.name if receipt.shop_id else "—"
                    ),
                    "shop_id": receipt.shop_id,
                    "source_shop_id": None,
                    "from_shop_name": "",
                    "item_name": _movement_item_display_name(
                        matched, snapshot_name
                    ),
                    "item_name_snapshot": snapshot_name,
                    "item_category": (
                        matched.category
                        if matched
                        else (
                            line.item.category
                            if line.item_id and line.item
                            else ""
                        )
                    ),
                    "item_id": line.item_id,
                    "quantity": _qty_num(line.quantity),
                    "reason": "",
                    "payment_status": (
                        parties["pay"] if parties["pay"] != "—" else ""
                    ),
                    "note": "",
                    "by": _employee_display_name(receipt.created_by),
                    "serial_numbers": _movement_serial_numbers(
                        line.serial_numbers
                    ),
                    "movement_id": None,
                    "receipt_number": receipt_number,
                    "receipt_status": receipt_status,
                    "trade": trade_label,
                    **party_fields,
                }
            )
            if is_out:
                units_out += _qty_num(line.quantity)
            else:
                units_in += _qty_num(line.quantity)

        # Returns on trade receipts — trade-out customer returns come
        # back in; trade-in returns go back out to the client.
        trade_return_lines = (
            ShopReceiptLine.objects.filter(
                returned_quantity__gt=0,
                receipt__kind__in=(
                    ShopReceiptKind.TRADE_OUT,
                    ShopReceiptKind.TRADE_IN,
                ),
                receipt__shop_id__in=shop_ids,
            )
            .filter(
                Q(
                    receipt__last_returned_at__gte=day_start,
                    receipt__last_returned_at__lt=day_end,
                )
                | Q(
                    receipt__last_returned_at__isnull=True,
                    receipt__created_at__gte=day_start,
                    receipt__created_at__lt=day_end,
                )
            )
            .select_related(
                "receipt",
                "receipt__shop",
                "receipt__created_by__user",
                "receipt__last_returned_by__user",
                "receipt__client",
                "item",
            )
            .order_by("receipt__last_returned_at", "id")
        )
        if item_mode == "category" and selected_categories:
            trade_return_lines = trade_return_lines.filter(
                item__category__in=selected_categories
            )
        elif item_mode == "items" and selected_item_ids:
            trade_return_lines = trade_return_lines.filter(
                item_id__in=selected_item_ids
            )

        for line in trade_return_lines.iterator(chunk_size=500):
            receipt = line.receipt
            receipt_number = receipt.receipt_number
            receipt_status = receipt.status
            trade_return_out = receipt.kind == ShopReceiptKind.TRADE_IN
            covered = covered_out if trade_return_out else covered_in
            matched = item_by_id.get(line.item_id) or item_by_name.get(
                (line.item_name or "").strip().lower()
            )
            if matched is None and line.item_id and line.item:
                matched = line.item
            parties = _movement_parties_for_receipt(receipt=receipt)
            snapshot_name = (line.item_name or "").strip()
            # Tracked returns already appear via their StockMovement.
            already_moved = bool(
                line.item_id and (receipt_number, line.item_id) in covered
            )
            event_fields = {
                "shop_name": receipt.shop.name if receipt.shop_id else "—",
                "shop_id": receipt.shop_id,
                "source_shop_id": None,
                "from_shop_name": "",
                "item_name": _movement_item_display_name(
                    matched, snapshot_name
                ),
                "item_name_snapshot": snapshot_name,
                "item_category": (
                    matched.category
                    if matched
                    else (
                        line.item.category
                        if line.item_id and line.item
                        else ""
                    )
                ),
                "item_id": line.item_id,
                "payment_status": "",
                "movement_id": None,
                "receipt_number": receipt_number,
                "receipt_status": receipt_status,
            }
            if trade_return_out:
                # Goods returned to the trade-in client — stock leaves.
                event_fields.update(
                    {
                        "event_type": "out",
                        "event_label": "Trade in return",
                        "trade": "Trade in",
                        "reason": "",
                        "from_label": parties.get("from_label", "—"),
                        "to_label": parties.get("to_label", "—"),
                        "seller": "—",
                        "pay": "—",
                    }
                )
                note_label = "Trade in return"
            else:
                event_fields.update(
                    {
                        "event_type": "return",
                        "event_label": "Return",
                        "trade": "Trade return",
                        "reason": "Return",
                        "from_label": parties.get("to_label", "—"),
                        "to_label": parties.get("from_label", "—"),
                        "seller": parties.get("seller", "—"),
                        "pay": "—",
                    }
                )
                note_label = "Trade return"
            batches = line.return_batches or []
            if isinstance(batches, list) and batches:
                if already_moved:
                    continue
                for batch in batches:
                    if not isinstance(batch, dict):
                        continue
                    happened_at = _parse_return_batch_at(batch.get("at"))
                    if (
                        happened_at is None
                        or happened_at < day_start
                        or happened_at >= day_end
                    ):
                        continue
                    qty = _qty_num(batch.get("qty"))
                    if qty <= 0:
                        continue
                    events.append(
                        {
                            "happened_at": happened_at,
                            "quantity": qty,
                            "note": f"{note_label} on {receipt_number}",
                            "by": _employee_display_name(
                                receipt.last_returned_by or receipt.created_by
                            ),
                            "serial_numbers": _movement_serial_numbers(
                                batch.get("serials") or []
                            ),
                            **event_fields,
                        }
                    )
                    if trade_return_out:
                        units_out += qty
                continue

            happened_at = receipt.last_returned_at or receipt.created_at
            if (
                happened_at is None
                or happened_at < day_start
                or happened_at >= day_end
            ):
                continue
            if already_moved:
                continue
            return_qty = _qty_num(line.returned_quantity)
            events.append(
                {
                    "happened_at": happened_at,
                    "quantity": return_qty,
                    "note": f"{note_label} on {receipt_number}",
                    "by": _employee_display_name(
                        receipt.last_returned_by or receipt.created_by
                    ),
                    "serial_numbers": _movement_serial_numbers(
                        line.returned_serial_numbers
                    ),
                    **event_fields,
                }
            )
            if trade_return_out:
                units_out += return_qty

    if need_legacy_returns:
        # Bound by return date in SQL so year filters do not scan all historic returns.
        legacy_return_lines = (
            ShopReceiptLine.objects.filter(
                returned_quantity__gt=0,
                receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
                receipt__shop_id__in=shop_ids,
            )
            .filter(
                Q(
                    receipt__last_returned_at__gte=day_start,
                    receipt__last_returned_at__lt=day_end,
                )
                | Q(
                    receipt__last_returned_at__isnull=True,
                    receipt__created_at__gte=day_start,
                    receipt__created_at__lt=day_end,
                )
            )
            .select_related(
                "receipt",
                "receipt__shop",
                "receipt__created_by__user",
                "receipt__last_returned_by__user",
                "receipt__client",
                "item",
            )
            .order_by("receipt__last_returned_at", "id")
        )
        if item_mode == "category" and selected_categories:
            legacy_return_lines = legacy_return_lines.filter(
                item__category__in=selected_categories
            )
        elif item_mode == "items" and selected_item_ids:
            legacy_return_lines = legacy_return_lines.filter(
                item_id__in=selected_item_ids
            )

        for line in legacy_return_lines.iterator(chunk_size=500):
            matched = item_by_id.get(line.item_id) or item_by_name.get(
                (line.item_name or "").strip().lower()
            )
            if matched is None and line.item_id and line.item:
                matched = line.item
            parties = _movement_parties_for_receipt(receipt=line.receipt)
            receipt_status = line.receipt.status
            snapshot_name = (line.item_name or "").strip()
            batches = line.return_batches or []
            if isinstance(batches, list) and batches:
                # Restocked returns with an item already appear via StockMovement.
                if line.item_id:
                    continue
                for batch in batches:
                    if not isinstance(batch, dict):
                        continue
                    happened_at = _parse_return_batch_at(batch.get("at"))
                    if (
                        happened_at is None
                        or happened_at < day_start
                        or happened_at >= day_end
                    ):
                        continue
                    qty = _qty_num(batch.get("qty"))
                    if qty <= 0:
                        continue
                    events.append(
                        {
                            "happened_at": happened_at,
                            "event_type": "return",
                            "event_label": "Return",
                            "shop_name": (
                                line.receipt.shop.name
                                if line.receipt.shop_id
                                else "—"
                            ),
                            "shop_id": line.receipt.shop_id,
                            "source_shop_id": None,
                            "from_shop_name": "",
                            "item_name": _movement_item_display_name(
                                matched, snapshot_name
                            ),
                            "item_name_snapshot": snapshot_name,
                            "item_category": (
                                matched.category
                                if matched
                                else (
                                    line.item.category
                                    if line.item_id and line.item
                                    else ""
                                )
                            ),
                            "item_id": line.item_id,
                            "quantity": qty,
                            "reason": "Return",
                            "payment_status": "",
                            "note": f"Return on {line.receipt.receipt_number}",
                            "by": _employee_display_name(
                                line.receipt.last_returned_by
                                or line.receipt.created_by
                            ),
                            "serial_numbers": _movement_serial_numbers(
                                batch.get("serials") or []
                            ),
                            "movement_id": None,
                            "receipt_number": line.receipt.receipt_number,
                            "receipt_status": receipt_status,
                            "trade": _timeline_trade_label(receipt=line.receipt),
                            "from_label": parties.get("to_label", "—"),
                            "to_label": parties.get("from_label", "—"),
                            "seller": parties.get("seller", "—"),
                            "pay": "—",
                        }
                    )
                continue

            happened_at = line.receipt.last_returned_at or line.receipt.created_at
            if (
                happened_at is None
                or happened_at < day_start
                or happened_at >= day_end
            ):
                continue
            events.append(
                {
                    "happened_at": happened_at,
                    "event_type": "return",
                    "event_label": "Return",
                    "shop_name": (
                        line.receipt.shop.name if line.receipt.shop_id else "—"
                    ),
                    "shop_id": line.receipt.shop_id,
                    "source_shop_id": None,
                    "from_shop_name": "",
                    "item_name": _movement_item_display_name(matched, snapshot_name),
                    "item_name_snapshot": snapshot_name,
                    "item_category": (
                        matched.category
                        if matched
                        else (
                            line.item.category
                            if line.item_id and line.item
                            else ""
                        )
                    ),
                    "item_id": line.item_id,
                    "quantity": _qty_num(line.returned_quantity),
                    "reason": "Return",
                    "payment_status": "",
                    "note": f"Return on {line.receipt.receipt_number}",
                    "by": _employee_display_name(
                        line.receipt.last_returned_by or line.receipt.created_by
                    ),
                    "serial_numbers": _movement_serial_numbers(
                        line.returned_serial_numbers
                    ),
                    "movement_id": None,
                    "receipt_number": line.receipt.receipt_number,
                    "receipt_status": receipt_status,
                    "trade": _timeline_trade_label(receipt=line.receipt),
                    "from_label": parties.get("to_label", "—"),
                    "to_label": parties.get("from_label", "—"),
                    "seller": parties.get("seller", "—"),
                    "pay": "—",
                }
            )

    if need_pos_sales:
        if item_mode == "category" and selected_categories:
            allowed_item_ids = {
                item.pk
                for item in report_items
                if item.category in selected_categories
            }
        elif item_mode == "items" and selected_item_ids:
            allowed_item_ids = set(selected_item_ids)
        else:
            allowed_item_ids = {item.pk for item in report_items}

        allowed_names = {
            key
            for key, ids in pos_name_to_ids.items()
            if any(item_id in allowed_item_ids for item_id in ids)
        }
        allowed_raw_names = [
            name
            for name in pos_raw_names
            if name.lower() in allowed_names
        ]

        sale_lines = (
            SaleLine.objects.filter(
                sale__sold_at__gte=day_start,
                sale__sold_at__lt=day_end,
            )
            .select_related("sale", "sale__employee__user")
            .prefetch_related("sale__employee__assigned_shops")
            .order_by("sale__sold_at", "id")
        )
        if shop_ids:
            sale_lines = sale_lines.filter(
                sale__employee__assigned_shops__in=shop_ids
            ).distinct()
        if allowed_raw_names:
            sale_lines = sale_lines.filter(product_name__in=allowed_raw_names)

        shop_id_set = set(shop_ids)
        # Do not use iterator() here — it drops prefetch of assigned_shops.
        for line in sale_lines:
            key = (line.product_name or "").strip().lower()
            if allowed_names and key not in allowed_names:
                continue
            allowed_ids = [
                item_id
                for item_id in (pos_name_to_ids.get(key) or [])
                if item_id in allowed_item_ids
            ]
            matched = _preferred_item(allowed_ids, item_by_id)
            if matched is None:
                matched = item_by_name.get(key)
            sale_shop_id = None
            sale_shop_name = "—"
            employee = line.sale.employee if line.sale.employee_id else None
            if employee is not None:
                # Prefer prefetched shops; avoid per-row .filter() queries.
                for shop in employee.assigned_shops.all():
                    if shop.pk in shop_id_set:
                        sale_shop_id = shop.pk
                        sale_shop_name = shop.name
                        break
            parties = _movement_parties_for_pos_sale(sale=line.sale)
            snapshot_name = (line.product_name or "").strip()
            events.append(
                {
                    "happened_at": line.sale.sold_at,
                    "event_type": "sale",
                    "event_label": "Stock sale",
                    "shop_name": sale_shop_name,
                    "shop_id": sale_shop_id,
                    "source_shop_id": None,
                    "from_shop_name": "",
                    "item_name": _movement_item_display_name(matched, snapshot_name),
                    "item_name_snapshot": snapshot_name,
                    "item_category": matched.category if matched else "",
                    "item_id": matched.pk if matched else None,
                    "quantity": _qty_num(line.quantity),
                    "reason": "",
                    "payment_status": "",
                    "note": "",
                    "by": _employee_display_name(employee),
                    "serial_numbers": [],
                    "movement_id": None,
                    "receipt_number": "",
                    "receipt_status": "",
                    "trade": "",
                    **parties,
                }
            )
            units_sale += _qty_num(line.quantity)

    events.sort(key=lambda row: (row["happened_at"], row.get("movement_id") or 0))
    suspended_ids = _suspended_item_ids(event.get("item_id") for event in events)
    for event in events:
        item_id = event.get("item_id")
        event["item_suspended"] = item_id in suspended_ids
        event["item_deleted"] = item_id is None
    return events, units_in, units_out, units_request, units_sale


def _movement_serial_numbers(raw) -> list[str]:
    seen = set()
    serials = []
    for value in raw or []:
        serial = str(value or "").strip().upper()
        if not serial or serial in seen:
            continue
        seen.add(serial)
        serials.append(serial)
    return serials


def _movement_supplier_label(line):
    name = (getattr(line, "supplier_name", None) or "").strip()
    return name or "—"


def _movement_pay_label(*, line=None, movement=None, receipt=None):
    if receipt is not None:
        method = (getattr(receipt, "payment_method", None) or "").strip()
        if method:
            return receipt.get_payment_method_display()
        return "—"
    if line is not None:
        payment = (getattr(line, "payment_status", None) or "").strip()
        if payment:
            return line.get_payment_status_display()
        refund = (getattr(line, "refund", None) or "").strip().lower()
        if refund == "yes":
            amount = getattr(line, "refund_amount", None)
            if amount is not None:
                return f"Refund {amount}"
            return "Refund"
        if refund == "no":
            return "No refund"
    if movement is not None:
        payment = (getattr(movement, "payment_status", None) or "").strip()
        if payment:
            return movement.get_payment_status_display()
    return "—"


def _stock_out_reason_label(line):
    from .models import StockOutReason

    reason = (getattr(line, "reason", None) or "").strip()
    if not reason:
        return ""
    if reason == StockOutReason.CUSTOM:
        detail = (getattr(line, "note", None) or "").strip()
        return detail or "Custom"
    return line.get_reason_display()


def _movement_parties_for_line(*, movement, line):
    from .models import StockMovementType

    shop_name = movement.shop.name if movement.shop else "—"
    supplier = _movement_supplier_label(line)

    if movement.movement_type == StockMovementType.IN:
        return {
            "from_label": supplier,
            "to_label": shop_name,
            "seller": supplier,
            "pay": _movement_pay_label(line=line, movement=movement),
        }
    if movement.movement_type == StockMovementType.OUT:
        reason = _stock_out_reason_label(line) or "—"
        return {
            "from_label": shop_name,
            "to_label": reason,
            "seller": "—",
            "pay": _movement_pay_label(line=line),
        }
    # Send/confirm: shop = sender (from), requested_from_shop = receiver (to).
    to_shop = (
        movement.requested_from_shop.name if movement.requested_from_shop else "—"
    )
    return {
        "from_label": shop_name,
        "to_label": to_shop,
        "seller": "—",
        "pay": "—",
    }


def _movement_parties_for_receipt(*, receipt):
    shop_name = receipt.shop.name if receipt.shop_id else "—"
    client_name = (receipt.client_name or "").strip()
    if not client_name and receipt.client_id and receipt.client:
        client_name = (receipt.client.full_name or "").strip()
    return {
        "from_label": shop_name,
        "to_label": client_name or "—",
        "seller": _employee_display_name(receipt.created_by),
        "pay": _movement_pay_label(receipt=receipt),
    }


def _movement_parties_for_pos_sale(*, sale):
    return {
        "from_label": "—",
        "to_label": "—",
        "seller": _employee_display_name(sale.employee),
        "pay": "—",
    }


MOVEMENT_EVENT_FILTERS = frozenset(
    {
        "all",
        "in",
        "out",
        "sale",
        "transfer",
        "transfer_in",
        "transfer_out",
        "return",
        "trade_in",
        "trade_out",
    }
)
MOVEMENT_EVENT_TYPE_ORDER = (
    "in",
    "out",
    "sale",
    "transfer",
    "transfer_in",
    "transfer_out",
    "return",
    "trade_in",
    "trade_out",
)

MOVEMENT_EVENT_FILTER_TYPES = {
    "in": frozenset({"in"}),
    "out": frozenset({"out"}),
    "sale": frozenset({"sale"}),
    "transfer": frozenset({"transfer_fulfilled"}),
    "transfer_in": frozenset({"transfer_fulfilled"}),
    "transfer_out": frozenset({"transfer_fulfilled"}),
    "return": frozenset({"return"}),
    # Trade in/out split by direction — the allowed event types already pin it.
    "trade_in": frozenset({"in", "return"}),
    "trade_out": frozenset({"out", "sale"}),
    # Shelf-stock ledgers record a distinct "register" movement type.
    "register": frozenset({"register"}),
}

# Filter keys with extra conditions on top of the event types above.
MOVEMENT_EVENT_TRANSFER_DIRECTIONS = {
    "transfer_in": frozenset({"in", "both"}),
    "transfer_out": frozenset({"out", "both"}),
}
MOVEMENT_EVENT_TRADE_FILTERS = frozenset({"trade_in", "trade_out"})

MOVEMENT_EVENT_FILTER_LABELS = {
    "all": "All movements",
    "in": "Stock in",
    "out": "Stock out",
    "sale": "Sale",
    "transfer": "Transfer",
    "transfer_in": "Transfer in",
    "transfer_out": "Transfer out",
    "return": "Return",
    "trade_in": "Trade in",
    "trade_out": "Trade out",
    "register": "Registered",
}


def _parse_movement_event_filters(raw_values):
    """Parse one or more event_type values into a frozenset of filter keys.

    Accepts repeated query values and comma-separated lists. Returns
    frozenset({'all'}) when empty, explicit all, or every type is selected.
    """
    values = []
    for raw in raw_values or []:
        for part in str(raw or "").replace(" ", "").split(","):
            part = part.strip().lower()
            if part:
                values.append(part)
    selected = []
    seen = set()
    for value in values:
        if value == "all":
            return frozenset({"all"})
        if value in MOVEMENT_EVENT_FILTER_TYPES and value not in seen:
            selected.append(value)
            seen.add(value)
    if not selected or len(selected) >= len(MOVEMENT_EVENT_TYPE_ORDER):
        return frozenset({"all"})
    return frozenset(selected)


def _parse_movement_event_filter(raw):
    """Single-value helper (serial pages / legacy callers)."""
    filters = _parse_movement_event_filters([raw] if raw is not None else [])
    if "all" in filters:
        return "all"
    for key in MOVEMENT_EVENT_TYPE_ORDER:
        if key in filters:
            return key
    return "all"


def _event_filters_are_all(event_filters):
    return not event_filters or "all" in event_filters


def _ordered_event_filters(event_filters, *, type_order=None):
    if _event_filters_are_all(event_filters):
        return ["all"]
    order = type_order or MOVEMENT_EVENT_TYPE_ORDER
    return [key for key in order if key in event_filters]


def _event_filters_query_value(event_filters, *, type_order=None):
    """Value for URLs / report_params: 'all' or list of selected types."""
    ordered = _ordered_event_filters(event_filters, type_order=type_order)
    if ordered == ["all"]:
        return "all"
    if len(ordered) == 1:
        return ordered[0]
    return ordered


def _movement_event_matches_key(event, key):
    """One event against one type-filter key.

    Base keys match ``event_type`` alone. ``trade_in``/``trade_out`` also
    require the trade overlay label — their allowed event types already pin
    the stock direction (in/return vs out/sale) — and
    ``transfer_in``/``transfer_out`` split fulfilled transfers by
    ``transfer_direction``.
    """
    allowed = MOVEMENT_EVENT_FILTER_TYPES.get(key)
    if not allowed or event.get("event_type") not in allowed:
        return False
    if key in MOVEMENT_EVENT_TRADE_FILTERS:
        return bool((event.get("trade") or "").strip())
    directions = MOVEMENT_EVENT_TRANSFER_DIRECTIONS.get(key)
    if directions is not None:
        return (event.get("transfer_direction") or "") in directions
    return True


def _movement_event_matches_filters(event, event_filters):
    return any(
        _movement_event_matches_key(event, key)
        for key in event_filters
        if key in MOVEMENT_EVENT_FILTER_TYPES
    )


def _filter_movement_events(events, event_filter):
    """Filter events by one type string or a set/list of type filters."""
    if isinstance(event_filter, (set, frozenset, list, tuple)):
        event_filters = (
            frozenset(event_filter)
            if not isinstance(event_filter, frozenset)
            else event_filter
        )
        if _event_filters_are_all(event_filters):
            event_filters = frozenset({"all"})
        else:
            event_filters = frozenset(
                key for key in event_filters if key in MOVEMENT_EVENT_FILTER_TYPES
            )
            if not event_filters:
                event_filters = frozenset({"all"})
    else:
        event_filters = _parse_movement_event_filters([event_filter])

    if _event_filters_are_all(event_filters):
        return events

    want_companions = bool(event_filters & {"sale", "return"})
    if not want_companions:
        return [
            event
            for event in events
            if _movement_event_matches_filters(event, event_filters)
        ]

    # Keep sale + return companions on the same receipt so they stay together.
    matching_receipts = {
        (event.get("receipt_number") or "").strip()
        for event in events
        if _movement_event_matches_filters(event, event_filters)
        and (event.get("receipt_number") or "").strip()
    }
    companion_types = frozenset({"sale", "return"})
    filtered = []
    for event in events:
        event_type = event.get("event_type")
        if _movement_event_matches_filters(event, event_filters):
            filtered.append(event)
            continue
        receipt = (event.get("receipt_number") or "").strip()
        if (
            receipt
            and receipt in matching_receipts
            and event_type in companion_types
        ):
            filtered.append(event)
    return filtered


def _filter_timeline_display_events(events):
    """Timeline: hide pending requests; show fulfilled transfers in and out."""
    return [
        event for event in events if event.get("event_type") != "request"
    ]


def _timeline_event_search_text(event):
    parts = [
        event.get("item_name") or "",
        event.get("item_name_snapshot") or "",
        event.get("item_category") or "",
        event.get("event_label") or "",
        event.get("from_shop_name") or "",
        event.get("from_label") or "",
        event.get("to_shop_name") or "",
        event.get("to_label") or "",
        event.get("by") or "",
        event.get("sent_by") or "",
        event.get("requested_by") or "",
        event.get("received_by") or "",
        event.get("receipt_number") or "",
        event.get("trade") or "",
        event.get("note") or "",
    ]
    for serial in event.get("serial_numbers") or []:
        parts.append(str(serial))
    return " ".join(parts).lower()


_RECEIPT_ACTIVITY_SORT = {
    "sale": 0,
    "return": 1,
}


def _group_timeline_events_by_receipt(events):
    """
    Collapse receipt-linked activities into one timeline group per receipt.

    Sales and later returns on the same receipt stay together (sorted under the
    earliest activity time). Events without a receipt number stay as single rows.
    """
    groups = []
    receipt_index = {}

    for event in events:
        receipt = (event.get("receipt_number") or "").strip()
        if not receipt:
            groups.append(
                {
                    "receipt_number": "",
                    "receipt_status": event.get("receipt_status") or "",
                    "happened_at": event["happened_at"],
                    "shop_name": event.get("shop_name") or "",
                    "is_receipt_group": False,
                    "activities": [event],
                    "search_text": _timeline_event_search_text(event),
                }
            )
            continue

        idx = receipt_index.get(receipt)
        if idx is None:
            receipt_index[receipt] = len(groups)
            groups.append(
                {
                    "receipt_number": receipt,
                    "receipt_status": event.get("receipt_status") or "",
                    "happened_at": event["happened_at"],
                    "shop_name": event.get("shop_name") or "",
                    "is_receipt_group": True,
                    "activities": [event],
                    "search_text": _timeline_event_search_text(event),
                }
            )
            continue

        group = groups[idx]
        group["activities"].append(event)
        group["search_text"] = (
            f"{group['search_text']} {_timeline_event_search_text(event)}".strip()
        )
        if event["happened_at"] < group["happened_at"]:
            group["happened_at"] = event["happened_at"]
        status = event.get("receipt_status") or ""
        if status:
            group["receipt_status"] = status

    for group in groups:
        activities = group["activities"]
        activities.sort(
            key=lambda row: (
                _RECEIPT_ACTIVITY_SORT.get(row.get("event_type"), 2),
                row["happened_at"],
                row.get("item_name") or "",
            )
        )
        labels = []
        seen_labels = set()
        for activity in activities:
            type_class = _timeline_type_css_class(activity)
            activity["type_class"] = type_class
            label = activity.get("event_label") or ""
            event_type = activity.get("event_type") or "all"
            if label and label not in seen_labels:
                seen_labels.add(label)
                labels.append(
                    {
                        "label": label,
                        "event_type": event_type,
                        "type_class": type_class,
                    }
                )
        group["activity_labels"] = labels
        group["is_multi"] = len(activities) > 1

    return groups


def _filter_item_summary_movement_events(events):
    """Item summary: same as timeline — fulfilled transfers only, not pending requests."""
    return _filter_timeline_display_events(events)


def _summarize_movement_events(events):
    units_in = sum(
        event["quantity"]
        for event in events
        if event.get("event_type") in ("in", "register")
    )
    units_out = sum(
        event["quantity"] for event in events if event.get("event_type") == "out"
    )
    units_transfer_in = sum(
        event["quantity"]
        for event in events
        if event.get("event_type") in ("request", "transfer_fulfilled")
        and event.get("transfer_direction") in ("in", "both")
    )
    units_transfer_out = sum(
        event["quantity"]
        for event in events
        if event.get("event_type") in ("request", "transfer_fulfilled")
        and event.get("transfer_direction") in ("out", "both")
    )
    units_request = units_transfer_in + units_transfer_out
    units_sale = sum(
        event["quantity"] for event in events if event.get("event_type") == "sale"
    )
    units_return = sum(
        event["quantity"] for event in events if event.get("event_type") == "return"
    )
    return units_in, units_out, units_request, units_sale, units_transfer_in, units_transfer_out, units_return


# Shared by Stock report and Stock movement pages.
STOCK_VIEW_BY = frozenset({"timeline", "item", "day"})
STOCK_VIEW_BY_LABELS = {
    "timeline": "Timeline",
    "item": "Period summary",
    "day": "Daily breakdown",
}


def _stock_view_by_label(view_by, *, page_mode="report"):
    """Display label for View by.

    Report uses daily breakdown as Timeline (event timeline removed there).
    Movements uses event timeline (daily breakdown removed there).
    """
    if page_mode != "movements" and view_by == "day":
        return "Timeline"
    return STOCK_VIEW_BY_LABELS.get(view_by, STOCK_VIEW_BY_LABELS["item"])


def _parse_stock_view_by(raw, *, range_type="day", page_mode="report"):
    """Shared View by for report and movements pages.

    Report: timeline (daily breakdown / day) | period summary (item).
    Legacy report view_by=timeline maps to daily breakdown.
    Movements: event timeline | period summary (item).
    Legacy movements view_by=day maps to event timeline.
    Daily breakdown is only valid on report for multi-day ranges.
    """
    default = "timeline" if page_mode == "movements" else "item"
    view_by = (raw or default).strip().lower()
    if view_by not in STOCK_VIEW_BY:
        view_by = default
    # Report: event timeline removed — treat as daily breakdown.
    if page_mode != "movements" and view_by == "timeline":
        view_by = "day"
    # Movements: daily breakdown removed — treat as event timeline.
    if page_mode == "movements" and view_by == "day":
        view_by = "timeline"
    if view_by == "day" and range_type == "day":
        return "item"
    return view_by


def _parse_movement_view_by(raw):
    """Backward-compatible wrapper."""
    return _parse_stock_view_by(raw, range_type="period", page_mode="movements")


def _parse_report_view_by(raw, *, range_type="day"):
    """Backward-compatible wrapper."""
    return _parse_stock_view_by(raw, range_type=range_type, page_mode="report")


def _blank_movement_item_row(
    *,
    item_id,
    item_name,
    item_category,
    happened_at,
    shop_id=None,
    shop_name="",
):
    return {
        "item_id": item_id,
        "item_name": item_name,
        "item_category": item_category,
        "shop_id": shop_id,
        "shop_name": shop_name,
        "is_item_start": False,
        "is_item_total": False,
        "is_suspended": False,
        "is_deleted": False,
        "event_count": 0,
        "units_in": 0,
        "units_out": 0,
        "units_transfer_in": 0,
        "units_transfer_out": 0,
        "units_sale": 0,
        "units_return": 0,
        "units_trade": 0,
        "current_stock": 0,
        "starting_stock": None,
        "closing_stock": None,
        "day_rows": [],
        "last_at": happened_at,
        "detail_url": "",
    }


def _apply_movement_event_to_row(row, event, *, transfer_only=""):
    quantity = _qty_num(event.get("quantity"))
    row["event_count"] += 1
    event_type = event.get("event_type")
    if transfer_only == "in":
        row["units_transfer_in"] += quantity
    elif transfer_only == "out":
        row["units_transfer_out"] += quantity
    elif event_type in ("in", "register"):
        row["units_in"] += quantity
    elif event_type == "out":
        row["units_out"] += quantity
    elif event_type in ("request", "transfer_fulfilled"):
        direction = event.get("transfer_direction")
        if direction in ("in", "both"):
            row["units_transfer_in"] += quantity
        if direction in ("out", "both"):
            row["units_transfer_out"] += quantity
    elif event_type == "sale":
        row["units_sale"] += quantity
    elif event_type == "return":
        row["units_return"] += quantity
    if (event.get("trade") or "").strip():
        row["units_trade"] += quantity
    if row["last_at"] is None or event["happened_at"] > row["last_at"]:
        row["last_at"] = event["happened_at"]


def _movement_item_event_key(event):
    """Grouping key shared by display rows and balance buckets."""
    item_id = event.get("item_id")
    if item_id is not None:
        return item_id
    item_name = event.get("item_name") or "—"
    return f"name:{item_name.strip().lower()}"


def _movement_event_shop_targets(event, shop_id_set):
    """(shop_id, transfer_only) pairs a summary event contributes to."""
    if event.get("event_type") in ("request", "transfer_fulfilled"):
        direction = event.get("transfer_direction")
        # Match _timeline_event_from_movement_line: shop/source = sender,
        # destination = receiver (requested_from_shop).
        source_id = event.get("source_shop_id") or event.get("shop_id")
        dest_id = event.get("destination_shop_id")
        targets = []
        if direction in ("in", "both") and dest_id in shop_id_set:
            targets.append((dest_id, "in"))
        if direction in ("out", "both") and source_id in shop_id_set:
            targets.append((source_id, "out"))
        if not targets:
            fallback_id = event.get("shop_id")
            if fallback_id in shop_id_set:
                targets.append((fallback_id, ""))
        return targets
    shop_id = event.get("shop_id")
    if shop_id in shop_id_set:
        return [(shop_id, "")]
    return []


def _movement_row_net(row):
    """Signed stock delta of a summary row's unit columns."""
    return (
        row["units_in"]
        + row["units_transfer_in"]
        + row["units_return"]
        - row["units_out"]
        - row["units_transfer_out"]
        - row["units_sale"]
    )


def _movement_item_day_rows(pairs, balance_pairs, row_start):
    """
    Per-day sub-rows for one summary row.

    Unit columns come from ``pairs`` — the row's displayed (possibly
    type-filtered) events bucketed by local day. Start/close chain off
    ``balance_pairs`` — the unfiltered event set — so the balances stay
    true even when a type filter hides some movement kinds.
    """
    if not pairs:
        return []
    display_days = {}
    for event, transfer_only in pairs:
        day = _local_report_date(event.get("happened_at"))
        if day is None:
            continue
        bucket = display_days.get(day)
        if bucket is None:
            bucket = _blank_movement_item_row(
                item_id=None,
                item_name="",
                item_category="",
                happened_at=None,
            )
            display_days[day] = bucket
        _apply_movement_event_to_row(bucket, event, transfer_only=transfer_only)
    if not display_days:
        return []

    balance_days = {}
    for event, transfer_only in balance_pairs or []:
        day = _local_report_date(event.get("happened_at"))
        if day is None:
            continue
        bucket = balance_days.get(day)
        if bucket is None:
            bucket = _blank_movement_item_row(
                item_id=None,
                item_name="",
                item_category="",
                happened_at=None,
            )
            balance_days[day] = bucket
        _apply_movement_event_to_row(bucket, event, transfer_only=transfer_only)
    balance_net = [
        (day, _movement_row_net(bucket))
        for day, bucket in sorted(balance_days.items())
    ]

    day_rows = []
    for day in sorted(display_days):
        bucket = display_days[day]
        start = close = None
        if row_start is not None:
            start = row_start + sum(
                net for bday, net in balance_net if bday < day
            )
            close = start + sum(
                net for bday, net in balance_net if bday == day
            )
        day_rows.append(
            {
                "report_date": day,
                "event_count": bucket["event_count"],
                "units_in": bucket["units_in"],
                "units_out": bucket["units_out"],
                "units_transfer_in": bucket["units_transfer_in"],
                "units_transfer_out": bucket["units_transfer_out"],
                "units_sale": bucket["units_sale"],
                "units_return": bucket["units_return"],
                "units_trade": bucket["units_trade"],
                "last_at": bucket["last_at"],
                "starting_stock": start,
                "closing_stock": close,
            }
        )
    return day_rows


def _group_movement_events_by_item(
    events,
    shop_ids,
    *,
    shops_by_id=None,
    group_by_shop=None,
    extra_items=None,
    require_events=False,
    stock_by_item=None,
    stock_by_item_shop=None,
    suspended_ids=None,
    day_start=None,
    day_end=None,
    stock_at_bounds_item=None,
    stock_at_bounds_item_shop=None,
    balance_events=None,
):
    from datetime import timedelta

    if group_by_shop is None:
        group_by_shop = len(shop_ids) > 1
    shops_by_id = shops_by_id or {}
    shop_id_set = set(shop_ids)
    multi_day = bool(
        day_start and day_end and (day_end - day_start) > timedelta(days=1)
    )
    if balance_events is None:
        balance_events = events

    def _resolve_bounds(item_ids):
        """(start_item, end_item, start_shop, end_shop) bound lookups."""
        ids = [pk for pk in item_ids if pk]
        start_item = end_item = start_shop = end_shop = None
        if ids and stock_at_bounds_item_shop is not None:
            start_shop, end_shop = stock_at_bounds_item_shop(ids, shop_ids)
        if ids and stock_at_bounds_item is not None:
            start_item, end_item = stock_at_bounds_item(ids)
        return start_item, end_item, start_shop, end_shop

    def _row_bounds(bounds, item_id, shop_id=None):
        """(starting, closing) for a summary row — None when unknown."""
        start_item, end_item, start_shop, end_shop = bounds
        if not item_id:
            return None, None
        if shop_id is not None:
            if start_shop is not None or end_shop is not None:
                return (
                    (start_shop or {}).get((item_id, shop_id)),
                    (end_shop or {}).get((item_id, shop_id)),
                )
            return (
                (start_item or {}).get(item_id),
                (end_item or {}).get(item_id),
            )
        if start_item is not None or end_item is not None:
            return (
                (start_item or {}).get(item_id),
                (end_item or {}).get(item_id),
            )
        if start_shop is not None or end_shop is not None:
            start_total = end_total = 0
            found = False
            for sid in shop_id_set:
                if (item_id, sid) in (start_shop or {}):
                    start_total += start_shop[(item_id, sid)]
                    found = True
                if (item_id, sid) in (end_shop or {}):
                    end_total += end_shop[(item_id, sid)]
                    found = True
            if found:
                return start_total, end_total
        return None, None

    def _balance_pair_map():
        """Balance event pairs keyed like the summary rows, when provided."""
        if not multi_day or balance_events is events:
            return None
        pairs_map = {}
        for event in balance_events:
            key = _movement_item_event_key(event)
            if group_by_shop:
                for sid, transfer_only in _movement_event_shop_targets(
                    event, shop_id_set
                ):
                    pairs_map.setdefault((key, sid), []).append(
                        (event, transfer_only)
                    )
            else:
                pairs_map.setdefault(key, []).append((event, ""))
        return pairs_map

    def _attach_period_fields(row, bounds, item_id, shop_id, bal_key):
        start, close = _row_bounds(bounds, item_id, shop_id)
        row["starting_stock"] = start
        row["closing_stock"] = close
        pairs = row.pop("_pairs", [])
        if not multi_day:
            return
        if balance_map is not None:
            balance_pairs = balance_map.get(bal_key, [])
        else:
            balance_pairs = pairs
        row["day_rows"] = _movement_item_day_rows(pairs, balance_pairs, start)

    balance_map = _balance_pair_map()

    if not group_by_shop:
        groups = {}
        for event in events:
            item_id = event.get("item_id")
            item_name = event.get("item_name") or "—"
            item_category = event.get("item_category") or ""
            key = _movement_item_event_key(event)
            row = groups.get(key)
            if row is None:
                row = _blank_movement_item_row(
                    item_id=item_id,
                    item_name=item_name,
                    item_category=item_category,
                    happened_at=event["happened_at"],
                )
                groups[key] = row
            _apply_movement_event_to_row(row, event)
            if multi_day:
                row.setdefault("_pairs", []).append((event, ""))
        item_ids = [row["item_id"] for row in groups.values() if row.get("item_id")]
        if suspended_ids is None:
            suspended_ids = _suspended_item_ids(item_ids)
        if stock_by_item is None:
            stock_by_item = _current_stock_by_item(
                [i for i in item_ids if i not in suspended_ids], shop_ids
            )
        bounds = _resolve_bounds(item_ids)
        for key, row in groups.items():
            item_id = row.get("item_id")
            row["is_deleted"] = item_id is None
            if item_id:
                row["current_stock"] = stock_by_item.get(item_id, 0)
                row["is_suspended"] = item_id in suspended_ids
            _attach_period_fields(row, bounds, item_id, None, key)
        return sorted(
            groups.values(),
            key=lambda row: (row["item_name"].lower(), row.get("item_id") or 0),
        )

    if not shops_by_id and shop_ids:
        from shops.models import Shop

        shops_by_id = {
            shop.pk: shop for shop in Shop.objects.filter(pk__in=shop_ids)
        }

    ordered_shop_ids = sorted(
        shop_ids,
        key=lambda shop_id: (
            (getattr(shops_by_id.get(shop_id), "name", None) or "").lower(),
            shop_id,
        ),
    )
    items = {}
    for event in events:
        item_id = event.get("item_id")
        item_name = event.get("item_name") or "—"
        item_category = event.get("item_category") or ""
        item_key = _movement_item_event_key(event)
        group = items.get(item_key)
        if group is None:
            group = {
                "item_id": item_id,
                "item_name": item_name,
                "item_category": item_category,
                "shops": {},
            }
            items[item_key] = group
            group["key"] = item_key

        for shop_id, transfer_only in _movement_event_shop_targets(
            event, shop_id_set
        ):
            row = group["shops"].get(shop_id)
            if row is None:
                shop = shops_by_id.get(shop_id)
                row = _blank_movement_item_row(
                    item_id=item_id,
                    item_name=item_name,
                    item_category=item_category,
                    happened_at=event["happened_at"],
                    shop_id=shop_id,
                    shop_name=shop.name if shop is not None else "—",
                )
                group["shops"][shop_id] = row
            _apply_movement_event_to_row(row, event, transfer_only=transfer_only)
            if multi_day:
                row.setdefault("_pairs", []).append((event, transfer_only))

    event_item_ids = [
        group["item_id"] for group in items.values() if group.get("item_id")
    ]
    extra_item_ids = []
    if extra_items and not require_events:
        extra_item_ids = [item.pk for item in extra_items if getattr(item, "pk", None)]
    stock_item_ids = list({*event_item_ids, *extra_item_ids})
    if suspended_ids is None:
        suspended_ids = _suspended_item_ids(stock_item_ids)
    if stock_by_item_shop is None:
        stock_by_item_shop = _current_stock_by_item_shop(
            [i for i in stock_item_ids if i not in suspended_ids], shop_ids
        )
    stock_by_shop = stock_by_item_shop
    if extra_items and not require_events:
        for item in extra_items:
            if item.pk in items:
                continue
            if not any(
                stock_by_shop.get((item.pk, shop_id), 0) for shop_id in ordered_shop_ids
            ):
                continue
            items[item.pk] = {
                "item_id": item.pk,
                "item_name": item.name,
                "item_category": item.category,
                "shops": {},
                "key": item.pk,
            }

    bounds = _resolve_bounds(stock_item_ids)

    rows = []
    for group in sorted(
        items.values(),
        key=lambda row: (row["item_name"].lower(), row.get("item_id") or 0),
    ):
        shop_rows = []
        for shop_id in ordered_shop_ids:
            row = group["shops"].get(shop_id)
            if row is None:
                if require_events:
                    continue
                shop = shops_by_id.get(shop_id)
                row = _blank_movement_item_row(
                    item_id=group["item_id"],
                    item_name=group["item_name"],
                    item_category=group["item_category"],
                    happened_at=None,
                    shop_id=shop_id,
                    shop_name=shop.name if shop is not None else "—",
                )
            if group["item_id"]:
                row["current_stock"] = stock_by_shop.get(
                    (group["item_id"], shop_id), 0
                )
            _attach_period_fields(
                row,
                bounds,
                group["item_id"],
                shop_id,
                (group.get("key"), shop_id),
            )
            shop_rows.append(row)
        if require_events:
            if not any(row["event_count"] for row in shop_rows):
                continue
        elif not any(
            row["event_count"] or row["current_stock"] for row in shop_rows
        ):
            continue
        shop_rows[0]["is_item_start"] = True
        group_suspended = (
            bool(group.get("item_id")) and group["item_id"] in suspended_ids
        )
        group_deleted = not group.get("item_id")
        for row in shop_rows:
            row["is_suspended"] = group_suspended
            row["is_deleted"] = group_deleted
        rows.extend(shop_rows)
        last_times = [row["last_at"] for row in shop_rows if row.get("last_at")]
        total = _blank_movement_item_row(
            item_id=group["item_id"],
            item_name=group["item_name"],
            item_category=group["item_category"],
            happened_at=max(last_times) if last_times else None,
            shop_name="Total",
        )
        total["is_item_total"] = True
        total["is_suspended"] = group_suspended
        total["is_deleted"] = group_deleted
        total["event_count"] = sum(row["event_count"] for row in shop_rows)
        total["units_in"] = sum(row["units_in"] for row in shop_rows)
        total["units_out"] = sum(row["units_out"] for row in shop_rows)
        total["units_transfer_in"] = sum(row["units_transfer_in"] for row in shop_rows)
        total["units_transfer_out"] = sum(row["units_transfer_out"] for row in shop_rows)
        total["units_sale"] = sum(row["units_sale"] for row in shop_rows)
        total["units_return"] = sum(row["units_return"] for row in shop_rows)
        total["units_trade"] = sum(row.get("units_trade", 0) for row in shop_rows)
        total["current_stock"] = sum(row["current_stock"] for row in shop_rows)
        starts = [
            row["starting_stock"]
            for row in shop_rows
            if row["starting_stock"] is not None
        ]
        closes = [
            row["closing_stock"]
            for row in shop_rows
            if row["closing_stock"] is not None
        ]
        total["starting_stock"] = sum(starts) if starts else None
        total["closing_stock"] = sum(closes) if closes else None
        rows.append(total)
    return rows


def _movements_report_params(
    *,
    range_type,
    filter_context,
    item_mode,
    event_filter,
    view_by,
    selected_shop_ids,
    selected_categories=None,
    selected_item_ids=None,
    search_q="",
    type_order=None,
    **overrides,
):
    params = {
        "range": range_type,
        "item_mode": item_mode or "all",
        "event_type": _event_filters_query_value(
            event_filter, type_order=type_order
        ),
        "view_by": view_by,
    }
    if selected_shop_ids:
        params["shop_id"] = selected_shop_ids[0]
    if range_type == "day":
        params["date"] = filter_context["report_date_value"]
    elif range_type == "period":
        params["date_from"] = filter_context["report_date_from"]
        params["date_to"] = filter_context["report_date_to"]
    elif range_type == "month":
        params["month"] = filter_context["report_month_value"]
    elif range_type == "year":
        params["year"] = filter_context["report_year_value"][:4]
    if item_mode == "category" and selected_categories:
        params["category"] = selected_categories[0]
    if item_mode == "items" and selected_item_ids:
        params["item_id"] = selected_item_ids[0]
    if (item_mode or "all") == "all" and (search_q or "").strip():
        params["q"] = (search_q or "").strip()
    params.update(overrides)
    return {
        key: value
        for key, value in params.items()
        if value not in (None, "")
    }


def _normalize_report_search_q(raw):
    return (raw or "").strip()


def _filter_item_report_rows_by_search(rows, query):
    """Keep item report rows whose name/category/shop match q (whole item groups)."""
    q = (query or "").strip().lower()
    if not q or not rows:
        return list(rows or [])

    matched_ids = set()
    for row in rows:
        item = row.get("item")
        hay = " ".join(
            [
                getattr(item, "name", "") or "",
                getattr(item, "category", "") or "",
                row.get("shop_name") or "",
            ]
        ).lower()
        if q in hay:
            item_id = getattr(item, "pk", None)
            if item_id is not None:
                matched_ids.add(item_id)

    if not matched_ids:
        return []

    return [
        row
        for row in rows
        if getattr(row.get("item"), "pk", None) in matched_ids
    ]


def _filter_movement_item_rows_by_search(rows, query):
    """Keep movement item-summary rows matching q (whole item groups)."""
    q = (query or "").strip().lower()
    if not q or not rows:
        return list(rows or [])

    matched_keys = set()
    for row in rows:
        hay = " ".join(
            [
                row.get("item_name") or "",
                row.get("item_category") or "",
                row.get("shop_name") or "",
            ]
        ).lower()
        if q in hay:
            item_id = row.get("item_id")
            matched_keys.add(
                item_id
                if item_id is not None
                else f"name:{(row.get('item_name') or '').lower()}"
            )

    if not matched_keys:
        return []

    kept = []
    for row in rows:
        item_id = row.get("item_id")
        key = (
            item_id
            if item_id is not None
            else f"name:{(row.get('item_name') or '').lower()}"
        )
        if key in matched_keys:
            kept.append(row)
    return kept


def _filter_movement_events_by_search(events, query):
    q = (query or "").strip().lower()
    if not q or not events:
        return list(events or [])
    return [
        event
        for event in events
        if q in _timeline_event_search_text(event)
    ]


def _stock_report_download_filename(
    page_mode,
    filter_context,
    *,
    event_filter="all",
    report_kind="actual",
    type_order=None,
    filename_prefix="",
):
    import re

    from django.utils import timezone as dj_timezone

    label = (filter_context.get("report_period_label") or "export").strip()
    safe_period = re.sub(r"[^\w\-]+", "-", label, flags=re.UNICODE).strip("-").lower()
    safe_period = safe_period or "export"
    type_slug_map = {
        "in": "stock-in",
        "out": "stock-out",
        "sale": "sale",
        "transfer": "transfer",
        "return": "return",
        "register": "registered",
        "all": "all",
    }
    if isinstance(event_filter, (set, frozenset, list, tuple)):
        ordered = _ordered_event_filters(event_filter, type_order=type_order)
    else:
        ordered = _ordered_event_filters(
            _parse_movement_event_filters([event_filter]), type_order=type_order
        )
    if ordered == ["all"]:
        type_slug = "all"
    else:
        type_slug = "-".join(type_slug_map.get(key, key) for key in ordered)
    kind_slug = "audit" if report_kind == "audit" else "actual"
    stamp = dj_timezone.localtime(dj_timezone.now()).strftime("%Y-%m-%d-%H%M")
    prefix = filename_prefix or {
        "movements": "stock-movements",
        "serial-movements": "serial-movements",
    }.get(page_mode, "stock-report")
    if page_mode in ("movements", "serial-movements") and type_slug != "all":
        return f"{prefix}-{kind_slug}-{safe_period}-{type_slug}-{stamp}.pdf"
    return f"{prefix}-{kind_slug}-{safe_period}-{stamp}.pdf"


def _format_movement_csv_when(value):
    if value is None:
        return ""
    from django.utils import timezone as dj_timezone
    from django.utils.formats import date_format

    local = dj_timezone.localtime(value) if dj_timezone.is_aware(value) else value
    return date_format(local, "d M Y H:i")


def _format_movement_pdf_date_time(value):
    if value is None:
        return "", ""
    from django.utils import timezone as dj_timezone

    local = dj_timezone.localtime(value) if dj_timezone.is_aware(value) else value
    return local.strftime("%d %b %Y"), local.strftime("%H:%M")


def _parse_report_kind(raw):
    kind = (raw or "actual").strip().lower()
    return "audit" if kind == "audit" else "actual"


def _movement_event_status_label(event):
    from shops.models import ShopReceiptStatus

    status = (event.get("receipt_status") or "").strip()
    if status:
        try:
            return ShopReceiptStatus(status).label
        except ValueError:
            return status.replace("_", " ").title()
    pay = (event.get("payment_status") or event.get("pay") or "").strip()
    if pay and pay != "—":
        return pay
    return "—"


def _movement_event_seller_label(event):
    seller = (event.get("seller") or "").strip()
    if seller and seller != "—":
        return seller
    by = (event.get("by") or "").strip()
    if by and by != "—":
        return by
    received = (event.get("received_by") or "").strip()
    if received and received != "—":
        return received
    requested = (event.get("requested_by") or "").strip()
    if requested and requested != "—":
        return requested
    return "—"


def _movement_event_filter_label(event_filter, *, type_order=None):
    if isinstance(event_filter, (set, frozenset, list, tuple)):
        ordered = _ordered_event_filters(event_filter, type_order=type_order)
    else:
        ordered = _ordered_event_filters(
            _parse_movement_event_filters([event_filter]), type_order=type_order
        )
    if ordered == ["all"]:
        return MOVEMENT_EVENT_FILTER_LABELS["all"]
    labels = [MOVEMENT_EVENT_FILTER_LABELS.get(key, key) for key in ordered]
    if len(labels) == 1:
        return labels[0]
    if len(labels) == 2:
        return f"{labels[0]} + {labels[1]}"
    return ", ".join(labels[:-1]) + f" + {labels[-1]}"


def _movement_summary_qty_label(event_filter, *, type_order=None):
    if isinstance(event_filter, (set, frozenset, list, tuple)):
        ordered = _ordered_event_filters(event_filter, type_order=type_order)
    else:
        ordered = _ordered_event_filters(
            _parse_movement_event_filters([event_filter]), type_order=type_order
        )
    if ordered == ["all"] or len(ordered) > 1:
        return "Qty"
    return {
        "in": "Stocked in",
        "out": "Stocked out",
        "sale": "Sold",
        "transfer": "Transferred",
        "transfer_in": "Transferred in",
        "transfer_out": "Transferred out",
        "return": "Returned",
        "trade_in": "Traded in",
        "trade_out": "Traded out",
        "register": "Registered",
    }.get(ordered[0], "Qty")


def _event_matches_summary_filter(event, event_filter):
    if isinstance(event_filter, (set, frozenset, list, tuple)):
        event_filters = frozenset(event_filter)
    else:
        event_filters = _parse_movement_event_filters([event_filter])
    if _event_filters_are_all(event_filters):
        return True
    return _movement_event_matches_filters(event, event_filters)


def _item_qty_summary_group_key(event):
    """Group summary rows by item_id when present; else by name/category."""
    item_id = event.get("item_id")
    name = (event.get("item_name") or "—").strip() or "—"
    category = (event.get("item_category") or "").strip()
    if item_id is not None:
        return ("id", item_id)
    return ("name", name.lower(), category.lower(), name, category)


def _item_qty_summary_rows(events, event_filter="all"):
    """Per-item quantity totals for the active movement type."""
    totals = {}
    for event in events:
        if not _event_matches_summary_filter(event, event_filter):
            continue
        name = (event.get("item_name") or "—").strip() or "—"
        category = (event.get("item_category") or "").strip()
        item_id = event.get("item_id")
        key = _item_qty_summary_group_key(event)
        qty = _qty_num(event.get("quantity"))
        row = totals.get(key)
        if row is None:
            totals[key] = {
                "item_id": item_id,
                "item_name": name,
                "item_category": category,
                "quantity": qty,
                "item_suspended": bool(event.get("item_suspended")),
                "item_deleted": item_id is None,
            }
        else:
            row["quantity"] += qty
            if event.get("item_suspended"):
                row["item_suspended"] = True
            if row.get("item_id") is None and item_id is not None:
                row["item_id"] = item_id
            # Prefer a non-empty live display name if later events have one.
            if name and name != "—" and (
                not row.get("item_name") or row.get("item_name") == "—"
            ):
                row["item_name"] = name
            if category and not row.get("item_category"):
                row["item_category"] = category

    rows = sorted(
        totals.values(),
        key=lambda row: (row["item_name"].lower(), row["item_category"].lower()),
    )
    return rows


def _item_qty_summary_by_type_rows(events):
    """When type=all, show each item with In / Out / Transfer / Sale / Return."""
    blanks = {
        "in": 0,
        "out": 0,
        "transfer": 0,
        "sale": 0,
        "return": 0,
    }
    type_map = {
        "in": "in",
        "register": "in",
        "out": "out",
        "transfer_fulfilled": "transfer",
        "request": "transfer",
        "sale": "sale",
        "return": "return",
    }
    totals = {}
    for event in events:
        bucket = type_map.get(event.get("event_type"))
        if not bucket:
            continue
        name = (event.get("item_name") or "—").strip() or "—"
        category = (event.get("item_category") or "").strip()
        item_id = event.get("item_id")
        key = _item_qty_summary_group_key(event)
        row = totals.get(key)
        if row is None:
            row = {
                "item_id": item_id,
                "item_name": name,
                "item_category": category,
                "item_suspended": False,
                "item_deleted": item_id is None,
                **blanks,
            }
            totals[key] = row
        if event.get("item_suspended"):
            row["item_suspended"] = True
        row[bucket] += _qty_num(event.get("quantity"))
        if row.get("item_id") is None and item_id is not None:
            row["item_id"] = item_id
        if name and name != "—" and (
            not row.get("item_name") or row.get("item_name") == "—"
        ):
            row["item_name"] = name
        if category and not row.get("item_category"):
            row["item_category"] = category

    return sorted(
        totals.values(),
        key=lambda row: (row["item_name"].lower(), row["item_category"].lower()),
    )


def _summary_qty_for_estimate(row, event_filter="all"):
    """Quantity used for estimated buying value on the summary report."""
    if event_filter == "all":
        # Value of units that left stock (out + sold); returns are not added back.
        return _qty_num(row.get("out")) + _qty_num(row.get("sale"))
    return _qty_num(row.get("quantity"))


def _format_money_pdf(value):
    from decimal import Decimal, ROUND_HALF_UP

    try:
        amount = Decimal(str(value or 0)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except Exception:
        amount = Decimal("0.00")
    return f"{amount:,.2f}"


def _pdf_item_label(name, is_suspended=False, is_deleted=False):
    """Item label with the suspended/deleted marker used on report PDFs."""
    name = str(name or "")
    if is_deleted:
        return f"{name} · Deleted"
    if is_suspended:
        return f"{name} · Suspended"
    return name


def _buying_prices_for_summary(rows, shop_ids=None):
    from .services import session_average_buying_prices_for_items

    item_ids = [
        row.get("item_id")
        for row in rows
        if row.get("item_id") is not None
    ]
    return session_average_buying_prices_for_items(item_ids, shop_ids=shop_ids)


def _stock_report_pdf_response(*, filename, pdf_bytes):
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Content-Length"] = str(len(pdf_bytes))
    return response


def _audit_system_qty_by_item(item_ids, shop_ids, *, day_end=None):
    """On-hand system qty per item for the audit sheet (rewound to day_end when past)."""
    from datetime import timedelta

    from django.utils import timezone as dj_timezone

    item_ids = [item_id for item_id in (item_ids or []) if item_id is not None]
    shop_ids = list(shop_ids or [])
    totals = {item_id: 0 for item_id in item_ids}
    if not item_ids or not shop_ids:
        return totals

    current = _current_stock_by_item(item_ids, shop_ids)
    now = dj_timezone.now()
    if day_end is None or day_end >= now:
        return current

    far_future = now + timedelta(days=3650)
    current_shop = _current_stock_by_item_shop(item_ids, shop_ids)
    after_moves = _movement_qty_by_item_shop(
        item_ids, shop_ids, day_end, far_future
    )
    after_transfers = _transfer_qty_by_item_shop(
        item_ids, shop_ids, day_end, far_future
    )
    after_sales = _receipt_sale_qty_by_item_shop(
        item_ids, shop_ids, day_end, far_future
    )
    after_returns = _return_qty_by_item_shop(
        item_ids, shop_ids, day_end, far_future
    )
    for item_id in item_ids:
        closing = 0
        for shop_id in shop_ids:
            key = (item_id, shop_id)
            after = after_moves.get(key) or {"in": 0, "out": 0}
            after_transfer = after_transfers.get(key) or {"in": 0, "out": 0}
            _starting, shop_closing = _item_report_closing_starting(
                current=current_shop.get(key) or 0,
                after_in=after["in"],
                after_out=after["out"],
                after_sale=after_sales.get(key) or 0,
                after_transfer_in=after_transfer["in"],
                after_transfer_out=after_transfer["out"],
                after_return=after_returns.get(key) or 0,
                stock_in=0,
                stock_out=0,
                stock_sale=0,
                stock_transfer_in=0,
                stock_transfer_out=0,
                stock_return=0,
            )
            closing += _qty_num(shop_closing)
        totals[item_id] = closing
    return totals


def _build_audit_summary_rows(
    events,
    *,
    event_filter="all",
    qty_label="Qty",
    shop_ids=None,
    day_end=None,
    system_qty_resolver=None,
    buying_price_resolver=None,
):
    """Per-item audit summary with System qty and blank Actual / Missing / Excess / Note."""
    from decimal import Decimal

    totals = {}
    for event in events or []:
        if not _event_matches_summary_filter(event, event_filter):
            continue
        name = (event.get("item_name") or "—").strip() or "—"
        category = (event.get("item_category") or "").strip()
        item_id = event.get("item_id")
        key = _item_qty_summary_group_key(event)
        qty = _qty_num(event.get("quantity"))
        row = totals.get(key)
        if row is None:
            totals[key] = {
                "item_id": item_id,
                "item_name": name,
                "item_category": category,
                "quantity": qty,
                "event_count": 1,
                "item_suspended": bool(event.get("item_suspended")),
                "item_deleted": item_id is None,
            }
        else:
            row["quantity"] += qty
            row["event_count"] += 1
            if event.get("item_suspended"):
                row["item_suspended"] = True
            if row.get("item_id") is None and item_id is not None:
                row["item_id"] = item_id
            if name and name != "—" and (
                not row.get("item_name") or row.get("item_name") == "—"
            ):
                row["item_name"] = name
            if category and not row.get("item_category"):
                row["item_category"] = category

    sorted_rows = sorted(
        totals.values(),
        key=lambda row: (
            (row.get("item_name") or "").lower(),
            (row.get("item_category") or "").lower(),
        ),
    )
    if system_qty_resolver is None:
        system_qty_by_item = _audit_system_qty_by_item(
            [row.get("item_id") for row in sorted_rows],
            shop_ids,
            day_end=day_end,
        )
    else:
        system_qty_by_item = system_qty_resolver(
            [row.get("item_id") for row in sorted_rows],
            shop_ids,
            day_end=day_end,
        )
    if buying_price_resolver is None:
        buying_price_resolver = _buying_prices_for_summary
    buy_prices = buying_price_resolver(sorted_rows, shop_ids=shop_ids)
    headers = [
        "Item",
        "Avg buy price",
        "Transactions",
        qty_label,
        "System qty",
        "Actual qty",
        "Missing",
        "Excess",
        "Note",
    ]
    rows = []
    total_events = 0
    total_qty = 0
    total_system = 0
    for row in sorted_rows:
        events_count = int(row.get("event_count") or 0)
        qty = _qty_num(row.get("quantity"))
        item_id = row.get("item_id")
        system_qty = _qty_num(system_qty_by_item.get(item_id)) if item_id else 0
        unit_buy = buy_prices.get(item_id) or Decimal("0")
        total_events += events_count
        total_qty += qty
        total_system += system_qty
        rows.append(
            [
                _pdf_item_label(
                    row.get("item_name") or "—",
                    row.get("item_suspended"),
                    row.get("item_deleted"),
                ),
                _format_money_pdf(unit_buy),
                events_count,
                qty,
                system_qty,
                "",
                "",
                "",
                "",
            ]
        )
    if rows:
        rows.append(
            [
                "Total",
                "",
                total_events,
                total_qty,
                total_system,
                "",
                "",
                "",
                "",
            ]
        )
    return headers, rows


def _stock_report_document(
    *,
    page_mode,
    filter_context,
    is_item_movement_summary,
    movement_events,
    movement_item_rows,
    movement_item_group_by_shop,
    item_report_rows,
    item_report_group_by_shop,
    event_filter="all",
    view_by="timeline",
    report_kind="actual",
    day_end=None,
    company_name="MY-SHOP",
    shop_label="",
    logo_path="",
    company_phone="",
    company_email="",
    company_location="",
    shop_ids=None,
    source_meta=None,
):
    """Shared report tables for the stock report/movements PDF and print sheet.

    Returns the built headers/rows plus the ``build_stock_report_pdf`` kwargs
    (``pdf_params``) and the download ``filename``.
    """
    from decimal import Decimal

    from django.utils import timezone as dj_timezone

    source_meta = source_meta or {}
    type_order = source_meta.get("type_order") or MOVEMENT_EVENT_TYPE_ORDER
    filename_prefix = (source_meta.get("filename_prefix") or "").strip()
    buying_price_resolver = source_meta.get("buying_price_resolver")
    system_qty_resolver = source_meta.get("system_qty_resolver")

    report_kind = _parse_report_kind(report_kind)
    col_flags = _stock_report_column_flags()
    if isinstance(event_filter, (set, frozenset, list, tuple)):
        event_filters = (
            frozenset(event_filter)
            if not isinstance(event_filter, frozenset)
            else event_filter
        )
        if _event_filters_are_all(event_filters):
            event_filters = frozenset({"all"})
        event_filter_slug = (
            "all"
            if _event_filters_are_all(event_filters)
            else "-".join(
                _ordered_event_filters(event_filters, type_order=type_order)
            )
        )
    else:
        event_filters = _parse_movement_event_filters([event_filter])
        event_filter_slug = _parse_movement_event_filter(event_filter)
    filename = _stock_report_download_filename(
        page_mode,
        filter_context,
        event_filter=event_filters,
        report_kind=report_kind,
        type_order=type_order,
        filename_prefix=filename_prefix,
    )
    period_label = (filter_context.get("report_period_label") or "").strip() or "—"
    event_label = _movement_event_filter_label(event_filters, type_order=type_order)
    view_label = _stock_view_by_label(view_by, page_mode=page_mode)
    generated_at = dj_timezone.localtime(dj_timezone.now())

    summary_headers = None
    summary_rows = None
    detail_rows = None
    detail_headers = None
    item_summary_headers = None
    item_summary_rows = None
    report_headers = None
    report_rows = None
    report_numeric_from = 2
    report_table_title = ""
    report_table_subtitle = ""
    qty_label = _movement_summary_qty_label(event_filters, type_order=type_order)
    event_filter = event_filters

    # Audit downloads: summary by item only (System qty + count blanks).
    if report_kind == "audit" and page_mode == "movements":
        summary_headers, summary_rows = _build_audit_summary_rows(
            movement_events,
            event_filter=event_filter,
            qty_label=qty_label,
            shop_ids=shop_ids,
            day_end=day_end,
            system_qty_resolver=system_qty_resolver,
            buying_price_resolver=buying_price_resolver,
        )
    elif page_mode == "movements" and is_item_movement_summary:
        item_summary_headers = ["Item", "Category"]
        if movement_item_group_by_shop:
            item_summary_headers.append("Shop")
        item_summary_headers.extend(["Starting", "Events", "In", "Out"])
        if col_flags["transfers"]:
            item_summary_headers.extend(["T-in", "T-out"])
        if col_flags["trade"]:
            item_summary_headers.append("Trade")
        if col_flags["sale"]:
            item_summary_headers.append("Sale")
        if col_flags["return"]:
            item_summary_headers.append("Return")
        item_summary_headers.extend(
            ["Closing", "Stock", "Last date", "Last time"]
        )
        item_summary_rows = []
        sorted_items = sorted(
            [row for row in movement_item_rows if not row.get("is_item_total")],
            key=lambda row: (
                (row.get("item_name") or "").lower(),
                (row.get("shop_name") or "").lower(),
                row.get("last_at") or "",
            ),
        )
        for row in sorted_items:
            last_date, last_time = _format_movement_pdf_date_time(row.get("last_at"))
            line = [
                _pdf_item_label(
                    row.get("item_name"),
                    row.get("is_suspended"),
                    row.get("is_deleted"),
                ),
                row.get("item_category") or "",
            ]
            if movement_item_group_by_shop:
                line.append(row.get("shop_name") or "")
            line.extend(
                [
                    (
                        row.get("starting_stock")
                        if row.get("starting_stock") is not None
                        else ""
                    ),
                    row.get("event_count") or 0,
                    row.get("units_in") or 0,
                    row.get("units_out") or 0,
                ]
            )
            if col_flags["transfers"]:
                line.extend(
                    [
                        row.get("units_transfer_in") or 0,
                        row.get("units_transfer_out") or 0,
                    ]
                )
            if col_flags["trade"]:
                line.append(row.get("units_trade") or 0)
            if col_flags["sale"]:
                line.append(row.get("units_sale") or 0)
            if col_flags["return"]:
                line.append(row.get("units_return") or 0)
            line.extend(
                [
                    (
                        row.get("closing_stock")
                        if row.get("closing_stock") is not None
                        else ""
                    ),
                    row.get("current_stock") or 0,
                    last_date,
                    last_time,
                ]
            )
            item_summary_rows.append(line)
    elif view_by == "timeline":
        use_typed_summary = (
            _event_filters_are_all(event_filter)
            if isinstance(event_filter, (set, frozenset, list, tuple))
            else event_filter == "all"
        ) or (
            isinstance(event_filter, (set, frozenset, list, tuple))
            and len(_ordered_event_filters(event_filter)) > 1
        )
        buy_price_fn = buying_price_resolver or _buying_prices_for_summary
        if use_typed_summary:
            typed = _item_qty_summary_by_type_rows(movement_events)
            buy_prices = buy_price_fn(typed, shop_ids=shop_ids)
            summary_headers = [
                "Item",
                "Category",
                "Stocked in",
                "Stocked out",
                "Transferred",
                "Sold",
                "Returned",
                "Buy price",
                "Est. value",
            ]
            summary_rows = []
            totals = {
                "in": 0,
                "out": 0,
                "transfer": 0,
                "sale": 0,
                "return": 0,
            }
            total_value = Decimal("0.00")
            for row in typed:
                qty_for_value = _summary_qty_for_estimate(row, "all")
                unit_buy = buy_prices.get(row.get("item_id")) or Decimal("0")
                est_value = (unit_buy * Decimal(qty_for_value)).quantize(
                    Decimal("0.01")
                )
                total_value += est_value
                summary_rows.append(
                    [
                        _pdf_item_label(
                            row["item_name"],
                            row.get("item_suspended"),
                            row.get("item_deleted"),
                        ),
                        row["item_category"],
                        row["in"],
                        row["out"],
                        row["transfer"],
                        row["sale"],
                        row["return"],
                        _format_money_pdf(unit_buy),
                        _format_money_pdf(est_value),
                    ]
                )
                for key in totals:
                    totals[key] += row[key]
            if summary_rows:
                summary_rows.append(
                    [
                        "Total",
                        "",
                        totals["in"],
                        totals["out"],
                        totals["transfer"],
                        totals["sale"],
                        totals["return"],
                        "",
                        _format_money_pdf(total_value),
                    ]
                )
        else:
            typed = _item_qty_summary_rows(
                movement_events, event_filter=event_filter
            )
            buy_prices = buy_price_fn(typed, shop_ids=shop_ids)
            summary_headers = [
                "Item",
                "Category",
                qty_label,
                "Buy price",
                "Est. value",
            ]
            summary_rows = []
            total_qty = 0
            total_value = Decimal("0.00")
            for row in typed:
                qty = _qty_num(row.get("quantity"))
                unit_buy = buy_prices.get(row.get("item_id")) or Decimal("0")
                est_value = (unit_buy * Decimal(str(qty))).quantize(Decimal("0.01"))
                total_qty += qty
                total_value += est_value
                summary_rows.append(
                    [
                        _pdf_item_label(
                            row["item_name"],
                            row.get("item_suspended"),
                            row.get("item_deleted"),
                        ),
                        row["item_category"],
                        qty,
                        _format_money_pdf(unit_buy),
                        _format_money_pdf(est_value),
                    ]
                )
            if summary_rows:
                summary_rows.append(
                    [
                        "Total",
                        "",
                        total_qty,
                        "",
                        _format_money_pdf(total_value),
                    ]
                )

        detail_events = sorted(
            movement_events,
            key=lambda event: (
                event.get("happened_at") or "",
                (event.get("item_name") or "").lower(),
                event.get("event_type") or "",
            ),
        )
        detail_headers = [
            "When",
            "Type",
            "Item",
            "Qty",
            "Receipt",
            "From",
            "To",
            "By",
        ]
        detail_rows = []
        for event in detail_events:
            date_value, time_value = _format_movement_pdf_date_time(
                event.get("happened_at")
            )
            detail_rows.append(
                [
                    date_value,
                    time_value,
                    event.get("event_label") or event.get("event_type") or "",
                    _pdf_item_label(
                        event.get("item_name"),
                        event.get("item_suspended"),
                        event.get("item_deleted"),
                    ),
                    event.get("quantity") or 0,
                    event.get("receipt_number") or "",
                    event.get("from_label") or "",
                    event.get("to_label") or "",
                    event.get("by") or "",
                ]
            )
    else:
        is_daily_pdf = view_by == "day" or any(
            row.get("is_daily_row") for row in (item_report_rows or [])
        )
        report_headers = []
        if is_daily_pdf:
            report_headers.append("Date")
        report_headers.extend(["Item", "Category"])
        if item_report_group_by_shop and not is_daily_pdf:
            report_headers.append("Shop")
        numeric_headers = ["Starting", "In"]
        if col_flags["transfers"]:
            numeric_headers.append("T-in")
        numeric_headers.append("Out")
        if col_flags["transfers"]:
            numeric_headers.append("T-out")
        if col_flags["trade"]:
            numeric_headers.append("Trade")
        if col_flags["sale"]:
            numeric_headers.append("Net sale")
        if col_flags["return"]:
            numeric_headers.append("Returned")
        numeric_headers.append("Closing")
        report_headers.extend(numeric_headers)
        report_rows = []
        sorted_report = sorted(
            [row for row in item_report_rows if not row.get("is_item_total")],
            key=lambda row: (
                (
                    getattr(row.get("item"), "name", None)
                    or row.get("item_name")
                    or ""
                ).lower(),
                row.get("report_date") or "",
                (row.get("shop_name") or "").lower(),
            ),
        )
        for row in sorted_report:
            item = row.get("item")
            line = []
            if is_daily_pdf:
                report_date = row.get("report_date")
                if report_date:
                    line.append(report_date.strftime("%d %b %Y"))
                else:
                    line.append("")
            line.extend(
                [
                    _pdf_item_label(
                        getattr(item, "name", None) or row.get("item_name"),
                        getattr(item, "is_suspended", False),
                    ),
                    getattr(item, "category", None) or row.get("item_category") or "",
                ]
            )
            if item_report_group_by_shop and not is_daily_pdf:
                line.append(row.get("shop_name") or "")
            line.append(row.get("starting_stock") or 0)
            line.append(row.get("stock_in") or 0)
            if col_flags["transfers"]:
                line.append(row.get("stock_transfer_in") or 0)
            line.append(row.get("stock_out") or 0)
            if col_flags["transfers"]:
                line.append(row.get("stock_transfer_out") or 0)
            if col_flags["trade"]:
                line.append(row.get("stock_trade") or 0)
            if col_flags["sale"]:
                line.append(row.get("net_sale") or 0)
            if col_flags["return"]:
                line.append(row.get("stock_return") or 0)
            line.append(row.get("closing_stock") or 0)
            report_rows.append(line)
        report_numeric_from = 3 if (
            is_daily_pdf or item_report_group_by_shop
        ) else 2
        report_table_title = "Item stock summary"
        report_table_subtitle = (
            "Opening, movement, and closing positions for the period."
        )
        if report_rows:
            # Total row — the numeric block is the trailing columns.
            head = len(report_headers) - len(numeric_headers)
            sums = [
                sum((row[head + idx] or 0) for row in report_rows)
                for idx in range(len(numeric_headers))
            ]
            if is_daily_pdf:
                # Start/Close chain day to day — a sum would be noise.
                sums[0] = sums[-1] = ""
            report_rows.append(
                ["Total", *("" for _ in range(head - 1)), *sums]
            )

    return {
        "filename": filename,
        "page_mode": page_mode,
        "report_kind": report_kind,
        "view_by": view_by,
        "view_label": view_label,
        "shop_label": shop_label,
        "period_label": period_label,
        "event_filter_label": event_label,
        "event_filter_slug": event_filter_slug,
        "qty_label": qty_label,
        "generated_at": generated_at,
        "summary_headers": summary_headers,
        "summary_rows": summary_rows,
        "detail_headers": detail_headers,
        "detail_rows": detail_rows,
        "item_summary_headers": item_summary_headers,
        "item_summary_rows": item_summary_rows,
        "report_headers": report_headers,
        "report_rows": report_rows,
        "report_numeric_from": report_numeric_from,
        "report_table_title": report_table_title,
        "report_table_subtitle": report_table_subtitle,
        "item_count": len(report_rows or []),
        "pdf_params": {
            "company_name": company_name,
            "page_mode": page_mode,
            "period_label": period_label,
            "event_filter": event_filter_slug,
            "event_filter_label": event_label,
            "view_by": view_by,
            "view_label": view_label,
            "shop_label": shop_label,
            "report_kind": report_kind,
            "generated_at": generated_at,
            "logo_path": logo_path,
            "company_phone": company_phone,
            "company_email": company_email,
            "company_location": company_location,
            "summary_rows": summary_rows,
            "summary_headers": summary_headers,
            "summary_qty_label": qty_label,
            "detail_rows": detail_rows,
            "detail_headers": detail_headers,
            "item_summary_rows": item_summary_rows,
            "item_summary_headers": item_summary_headers,
            "report_rows": report_rows,
            "report_headers": report_headers,
            "report_numeric_from": report_numeric_from,
            "report_table_title": report_table_title,
            "report_table_subtitle": report_table_subtitle,
        },
    }


def _stock_report_download(**kwargs):
    """PDF download response built from the shared stock-report document."""
    document = _stock_report_document(**kwargs)
    pdf_bytes = build_stock_report_pdf(**document["pdf_params"])
    return _stock_report_pdf_response(
        filename=document["filename"], pdf_bytes=pdf_bytes
    )


def _stock_report_column_flags(pos=None):
    """Optional stock-report columns gated by company POS settings.

    Transfer, trade, and sale/return columns drop from the item report and
    the item movement summary when their feature is off — the same rule the
    shelf report applies to its trade/transfer columns.
    """
    if pos is None:
        from shops.services import get_company_pos_settings

        pos = get_company_pos_settings()
    sellable = bool(getattr(pos, "enable_sale", True)) or bool(
        getattr(pos, "enable_credit", True)
    )
    return {
        "transfers": bool(
            getattr(pos, "enable_sidebar_stock_transfers", True)
        ),
        "trade": bool(getattr(pos, "enable_trade_in", True))
        or bool(getattr(pos, "enable_trade_out", True)),
        "sale": sellable,
        "return": sellable,
    }


def _build_shelf_report(shops, *, day_start, day_end, type_filter=""):
    """Shelf-stock report data for the in-scope shops over a period.

    Rows split the period's movements by kind — start / in / traded in /
    transferred in / stocked out / traded out / transferred out / close.
    Start and close come from each item's ``balance_after`` trail (last
    balance before the period start, last before the period end). Trades
    and transfers share the plain in/out movement types, so the reason —
    with the auto "Sent to"/"Received from" note fallback for pre-stamp
    rows — splits them, mirroring ``build_shelf_stock_report``. Only
    items that moved inside the period are listed.
    """
    from decimal import Decimal

    from shops.services import get_company_pos_settings

    from .models import (
        ShelfItem,
        ShelfStockMovement,
        ShelfStockMovementType,
        StockOutReason,
    )

    pos = get_company_pos_settings()
    shops = [shop for shop in shops if shop is not None]
    mvs = list(
        ShelfStockMovement.objects.filter(
            shelf_item__shop__in=shops,
            created_at__gte=day_start,
            created_at__lt=day_end,
        )
        .select_related("shelf_item__shop", "created_by__user")
        .order_by("-created_at", "-id")
    )

    bucket_keys = (
        "in",
        "trade_in",
        "transfer_in",
        "stocked_out",
        "trade_out",
        "transfer_out",
    )
    bounds = {}  # shelf_item_id -> [balance before day_start, before day_end]
    buckets = {}  # shelf_item_id -> per-kind period sums
    for mv in (
        ShelfStockMovement.objects.filter(
            shelf_item__shop__in=shops,
            created_at__lt=day_end,
        )
        .order_by("shelf_item_id", "created_at", "id")
        .only(
            "shelf_item_id",
            "movement_type",
            "reason",
            "note",
            "quantity",
            "balance_after",
            "created_at",
        )
        .iterator()
    ):
        slot = bounds.setdefault(mv.shelf_item_id, [None, None])
        slot[1] = mv.balance_after
        if mv.created_at < day_start:
            slot[0] = mv.balance_after
            continue
        bucket = buckets.setdefault(
            mv.shelf_item_id, {key: Decimal("0") for key in bucket_keys}
        )
        reason = (mv.reason or "").strip().lower()
        note = (mv.note or "").strip().lower()
        if mv.movement_type == ShelfStockMovementType.OUT:
            if reason == StockOutReason.TRADE_OUT:
                bucket["trade_out"] += mv.quantity
            elif (
                reason == StockOutReason.TRANSFER
                or note.startswith("sent to ")
            ):
                bucket["transfer_out"] += mv.quantity
            else:
                bucket["stocked_out"] += mv.quantity
        elif mv.movement_type == ShelfStockMovementType.IN:
            if reason == StockOutReason.TRADE_IN:
                bucket["trade_in"] += mv.quantity
            elif (
                reason == StockOutReason.TRANSFER
                or note.startswith("received from ")
            ):
                bucket["transfer_in"] += mv.quantity
            else:
                bucket["in"] += mv.quantity
        else:
            bucket["in"] += mv.quantity  # registers count as stock in

    rows = []
    totals = {key: Decimal("0") for key in ("start", "close") + bucket_keys}
    units_on_hand = Decimal("0")
    for item in (
        ShelfItem.objects.filter(shop__in=shops)
        .select_related("shop")
        .order_by("shop__name", "name")
    ):
        bucket = buckets.get(item.pk)
        if bucket is None or not any(bucket.values()):
            continue  # untouched in the filtered period
        slot = bounds.get(item.pk) or [None, None]
        start = slot[0] if slot[0] is not None else Decimal("0")
        close = slot[1] if slot[1] is not None else Decimal("0")
        rows.append(
            {
                "item": item,
                "start_qty": start,
                "in_qty": bucket["in"],
                "trade_in_qty": bucket["trade_in"],
                "transfer_in_qty": bucket["transfer_in"],
                "stocked_out_qty": bucket["stocked_out"],
                "trade_out_qty": bucket["trade_out"],
                "transfer_out_qty": bucket["transfer_out"],
                "close_qty": close,
            }
        )
        totals["start"] += start
        totals["close"] += close
        for key in bucket_keys:
            totals[key] += bucket[key]
        if not item.is_archived:
            units_on_hand += item.quantity

    if type_filter in ("register", "in", "out"):
        mvs = [mv for mv in mvs if mv.movement_type == type_filter]
    events = []
    for mv in mvs[:300]:
        actor = mv.created_by
        events.append(
            {
                "created_at": mv.created_at,
                "name": mv.shelf_item.name,
                "shop_name": mv.shelf_item.shop.name,
                "type": mv.movement_type,
                "type_label": mv.get_movement_type_display(),
                "qty": mv.quantity,
                "balance_after": mv.balance_after,
                "by": (
                    (actor.user.get_full_name() or actor.user.username)
                    if actor and actor.user_id
                    else "—"
                ),
                "note": mv.note,
            }
        )

    return {
        "rows": rows,
        "totals": totals,
        "events": events,
        "item_count": len(rows),
        "units_on_hand": units_on_hand,
        "units_in": sum(
            (mv.quantity for mv in mvs if mv.movement_type in ("register", "in")),
            Decimal("0"),
        ),
        "units_out": sum(
            (mv.quantity for mv in mvs if mv.movement_type == "out"),
            Decimal("0"),
        ),
        "movement_count": len(mvs),
        "type_filter": type_filter,
        "multi_shop": len(shops) > 1,
        "show_trade_in": bool(getattr(pos, "enable_trade_in", True)),
        "show_trade_out": bool(getattr(pos, "enable_trade_out", True)),
        "show_transfers": bool(
            getattr(pos, "enable_sidebar_stock_transfers", True)
        ),
    }


def _shelf_report_document(*, shelf_report, shelf_shop, filter_context):
    """Shelf-report tables + ``build_stock_report_pdf`` kwargs.

    Mirrors the on-screen shelf report (Shelf item / Shop / Start / In /
    Traded in / Transferred in / Stocked out / Traded out / Transferred
    out / Close) so the same rows feed the A4 PDF download and the
    a4/80mm/58mm print sheet.
    """
    from django.utils import timezone as dj_timezone

    from shops.services import get_company_profile

    company = get_company_profile()
    company_name = (getattr(company, "name", None) or "").strip() or "MY-SHOP"
    logo_path = ""
    if getattr(company, "logo", None):
        try:
            logo_path = company.logo.path
        except Exception:
            logo_path = ""

    multi_shop = bool(shelf_report.get("multi_shop"))
    show_trade_in = shelf_report.get("show_trade_in", True)
    show_trade_out = shelf_report.get("show_trade_out", True)
    show_transfers = shelf_report.get("show_transfers", True)

    headers = ["Shelf item"]
    if multi_shop:
        headers.append("Shop")
    headers.extend(["Start", "In"])
    if show_trade_in:
        headers.append("Traded in")
    if show_transfers:
        headers.append("T-in")
    headers.append("Out")
    if show_trade_out:
        headers.append("Traded out")
    if show_transfers:
        headers.append("T-out")
    headers.append("Close")
    numeric_from = 2 if multi_shop else 1

    bucket_keys = ["in"]
    if show_trade_in:
        bucket_keys.append("trade_in")
    if show_transfers:
        bucket_keys.append("transfer_in")
    bucket_keys.append("stocked_out")
    if show_trade_out:
        bucket_keys.append("trade_out")
    if show_transfers:
        bucket_keys.append("transfer_out")

    rows = []
    for row in shelf_report.get("rows") or []:
        item = row["item"]
        label = (item.name or "").strip()
        unit = (getattr(item, "unit", "") or "").strip()
        if unit:
            label = f"{label} · {unit}"
        if getattr(item, "is_archived", False):
            label = f"{label} (archived)"
        line = [label]
        if multi_shop:
            line.append(getattr(item.shop, "name", "") or "")
        line.append(_qty_num(row.get("start_qty") or 0))
        line.extend(
            _qty_num(row.get(f"{key}_qty") or 0) for key in bucket_keys
        )
        line.append(_qty_num(row.get("close_qty") or 0))
        rows.append(line)
    if rows:
        totals = shelf_report.get("totals") or {}
        total_line = ["Total"]
        if multi_shop:
            total_line.append("")
        total_line.extend(
            [_qty_num(totals.get("start") or 0)]
            + [_qty_num(totals.get(key) or 0) for key in bucket_keys]
            + [_qty_num(totals.get("close") or 0)]
        )
        rows.append(total_line)

    period_label = (
        (filter_context.get("report_period_label") or "").strip() or "—"
    )
    generated_at = dj_timezone.localtime(dj_timezone.now())
    shop_label = shelf_shop.name if shelf_shop is not None else "All shops"
    filename = _stock_report_download_filename(
        "report",
        filter_context,
        event_filter="all",
        report_kind="actual",
        filename_prefix="shelf-stock-report",
    )
    return {
        "filename": filename,
        "page_mode": "report",
        "report_kind": "actual",
        "period_label": period_label,
        "shop_label": shop_label,
        "event_filter_label": "Shelf stock",
        "view_label": "By item",
        "generated_at": generated_at,
        "item_count": shelf_report.get("item_count") or 0,
        "report_table_title": "Shelf items",
        "report_table_subtitle": (
            "Start/close balances and the period's shelf movements "
            "per shelf item."
        ),
        "report_numeric_from": numeric_from,
        "report_headers": headers,
        "report_rows": rows,
        "pdf_params": {
            "company_name": company_name,
            "page_mode": "report",
            "period_label": period_label,
            "event_filter_label": "Shelf stock",
            "view_label": "By item",
            "shop_label": shop_label,
            "report_kind": "actual",
            "generated_at": generated_at,
            "logo_path": logo_path,
            "company_phone": (
                getattr(company, "phone_number", None) or ""
            ).strip(),
            "company_email": (getattr(company, "email", None) or "").strip(),
            "company_location": (
                getattr(company, "location", None) or ""
            ).strip(),
            "report_headers": headers,
            "report_rows": rows,
            "report_numeric_from": numeric_from,
        },
    }


def _stock_shelf_report(
    request,
    profile,
    meta,
    module,
    *,
    page_mode,
    filter_shops,
    selected_shop_ids,
    range_type,
    day_start,
    day_end,
    filter_context,
    shelf_tab=False,
):
    """Dedicated report/movements page for a shelf-only shop."""
    from employees.workspace import sidebar_for_stock_management

    if page_mode == "share":
        return _shelf_share_reports(
            request,
            profile,
            meta,
            module,
            filter_shops=filter_shops,
            selected_shop_ids=selected_shop_ids,
            range_type=range_type,
            day_start=day_start,
            day_end=day_end,
            filter_context=filter_context,
            shelf_tab=shelf_tab,
        )

    if page_mode == "movements":
        from .movement_page import build_movement_ledger_page

        base_params = [("mode", "movements")]
        if shelf_tab:
            base_params.append(("tab", "shelf"))
        response, context = build_movement_ledger_page(
            request,
            source="shelf",
            filter_shops=filter_shops,
            base_params=base_params,
            page_title="Shelf stock movement",
        )
        if response is not None:
            return response
        context.update(
            {
                "profile": profile,
                "meta": meta,
                "module": module,
                "role_label": profile.get_role_display(),
                "status_label": profile.get_status_display(),
                "shelf_tab": shelf_tab,
                "page_sidebar": sidebar_for_stock_management(
                    profile.role,
                    active_mode=page_mode,
                    shop_ids=selected_shop_ids,
                    report_params=context.get("report_params"),
                    profile=profile,
                    shelf_tab=shelf_tab,
                    minimal=True,
                ),
            }
        )
        return render(request, "items/movement_report.html", context)

    report_params = {"range": range_type}
    if selected_shop_ids:
        report_params["shop_id"] = selected_shop_ids[0]
    if range_type == "day":
        report_params["date"] = filter_context.get("report_date_value")
    elif range_type == "period":
        report_params["date_from"] = filter_context.get("report_date_from")
        report_params["date_to"] = filter_context.get("report_date_to")
    elif range_type == "month":
        report_params["month"] = filter_context.get("report_month_value")
    elif range_type == "year":
        report_params["year"] = (filter_context.get("report_year_value") or "")[:4]

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode=page_mode,
        shop_ids=selected_shop_ids,
        report_params=report_params,
        profile=profile,
        shelf_tab=shelf_tab,
        minimal=True,
    )
    shops_by_id = {shop.pk: shop for shop in filter_shops}
    report_shops = [
        shops_by_id[pk] for pk in selected_shop_ids if pk in shops_by_id
    ] or list(filter_shops)
    shelf_shop = report_shops[0] if len(report_shops) == 1 else None
    shelf_report = _build_shelf_report(
        report_shops,
        day_start=day_start,
        day_end=day_end,
        type_filter=(request.GET.get("shelf_type") or "").strip().lower(),
    )

    from .movement_page import (
        _movement_estimate_payload,
        _movement_print_tables,
        _movement_report_output_flags,
    )

    paper, wants_estimate, wants_download = _movement_report_output_flags(
        request
    )
    if paper or wants_estimate or wants_download:
        document = _shelf_report_document(
            shelf_report=shelf_report,
            shelf_shop=shelf_shop,
            filter_context=filter_context,
        )
        report_rows = shelf_report.get("rows") or []
        if wants_estimate:
            return JsonResponse(
                _movement_estimate_payload(
                    document,
                    report_rows,
                    count_unit="item",
                    kind_label="Shelf stock report",
                )
            )
        if wants_download:
            pdf_bytes = build_stock_report_pdf(**document["pdf_params"])
            return _stock_report_pdf_response(
                filename=document["filename"], pdf_bytes=pdf_bytes
            )
        estimate = _movement_estimate_payload(
            document,
            report_rows,
            count_unit="item",
            kind_label="Shelf stock report",
        )
        return render(
            request,
            "items/movement_report_print.html",
            {
                "document": document,
                "tables": _movement_print_tables(document),
                "paper": paper,
                "kicker": "Stock management · Shelf report",
                "count_unit": "item",
                "title": "Shelf stock report",
                "subtitle": (
                    f"{document['shop_label']} · {document['period_label']}"
                ),
                "movement_count": document["item_count"],
                "a4_page_estimate": estimate["a4_page_estimate"],
                "printed_at": document["generated_at"],
                "company_name": document["pdf_params"]["company_name"],
                "company_phone": document["pdf_params"]["company_phone"],
                "company_email": document["pdf_params"]["company_email"],
                "company_location": document["pdf_params"][
                    "company_location"
                ],
                "auto_print": (request.GET.get("auto") or "").strip() == "1",
            },
        )

    return render(
        request,
        "items/stock_shelf_report.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "shelf_tab": shelf_tab,
            "stock_mode": page_mode,
            "is_movements_page": page_mode == "movements",
            "filter_shops": filter_shops,
            "selected_shop_ids": set(selected_shop_ids),
            "shelf_shop": shelf_shop,
            "shelf_report_shop": shelf_shop,
            "shelf_report": shelf_report,
            "report_range_label": {
                "day": "Single day",
                "period": "Period",
                "month": "Month",
                "year": "Year",
            }[range_type],
            "share_reports_url": _shelf_share_url(
                request.path,
                report_params=report_params,
            ),
            "receipts_print_modal": True,
            "receipts_print_url": request.path,
            "receipts_print_title": "Print shelf stock report",
            "receipts_print_lead": (
                "Uses the filters on this page — pick a paper size, "
                "then print or download the A4 PDF."
            ),
            **filter_context,
        },
    )


SHELF_SHARE_REPORT_LIMIT = 300
SHELF_SHARE_PREVIEW_ROWS = 12


def _shelf_share_url(path, *, report_params=None, share_key="", extra=()):
    """Share-reports page URL carrying the report filters."""
    from urllib.parse import urlencode

    params = [("mode", "share"), ("tab", "shelf")]
    for key, value in (report_params or {}).items():
        if value in (None, ""):
            continue
        params.append((key, value))
    if share_key:
        params.append(("share", share_key))
    params.extend(extra or ())
    return f"{path}?{urlencode(params)}"


def _shelf_share_report_params(range_type, selected_shop_ids, filter_context):
    """Filter params shared by the share page and its document URLs."""
    report_params = {"range": range_type}
    if selected_shop_ids:
        report_params["shop_id"] = selected_shop_ids[0]
    if range_type == "day":
        report_params["date"] = filter_context.get("report_date_value")
    elif range_type == "period":
        report_params["date_from"] = filter_context.get("report_date_from")
        report_params["date_to"] = filter_context.get("report_date_to")
    elif range_type == "month":
        report_params["month"] = filter_context.get("report_month_value")
    elif range_type == "year":
        report_params["year"] = (filter_context.get("report_year_value") or "")[:4]
    return report_params


def _share_cells(row, numeric_from, *, link_cells=None):
    """Template-ready cells for a share preview row."""
    link_cells = link_cells or {}
    return [
        {
            "value": value,
            "num": idx >= numeric_from,
            "url": link_cells.get(idx, ""),
        }
        for idx, value in enumerate(row)
    ]


def _parse_share_day(raw):
    """``?day=<YYYY-MM-DD>`` drill-down date for the purchases share card."""
    raw = (raw or "").strip()
    if not raw:
        return None
    from datetime import date

    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _shelf_share_issued_requisitions(*, shops, profile, day_start, day_end):
    """Issued requisitions inside the period, scoped like the shared inbox.

    The issue stamp (``actioned_at``) decides the period; legacy issued rows
    without it fall back on ``created_at``.
    """
    from .models import ShelfRequisition, ShelfRequisitionStatus
    from .shelf_requisition import _company_wide

    qs = ShelfRequisition.objects.filter(
        kind="shelf",
        status=ShelfRequisitionStatus.ISSUED,
    ).filter(
        Q(actioned_at__gte=day_start, actioned_at__lt=day_end)
        | Q(
            actioned_at__isnull=True,
            created_at__gte=day_start,
            created_at__lt=day_end,
        )
    )
    if not _company_wide(profile):
        scope = {shop.pk for shop in shops}
        qs = qs.filter(
            Q(requested_by_id=getattr(profile, "pk", 0) or 0)
            | Q(shop_id__in=scope)
            | Q(lines__shop_id__in=scope)
        ).distinct()
    return list(
        qs.order_by("-actioned_at", "-created_at", "-id")[
            :SHELF_SHARE_REPORT_LIMIT
        ]
    )


def _shelf_share_purchases(*, shops, day_start, day_end):
    """Shelf stock-in legs that count as purchases (the report's "in" bucket).

    Registrations count as purchases too; trade-ins and transfer receipts
    are not bought stock — legacy rows fall back on the auto
    "Received from" note like ``_build_shelf_report``.
    """
    from .models import (
        ShelfStockMovement,
        ShelfStockMovementType,
        StockOutReason,
    )

    mvs = (
        ShelfStockMovement.objects.filter(
            shelf_item__shop__in=shops,
            created_at__gte=day_start,
            created_at__lt=day_end,
            movement_type__in=(
                ShelfStockMovementType.REGISTER,
                ShelfStockMovementType.IN,
            ),
        )
        .exclude(
            reason__in=(StockOutReason.TRADE_IN, StockOutReason.TRANSFER)
        )
        .select_related("shelf_item__shop", "created_by__user")
        .order_by("-created_at", "-id")[:SHELF_SHARE_REPORT_LIMIT]
    )
    return [
        mv
        for mv in mvs
        if not (mv.note or "").strip().lower().startswith("received from ")
    ]


def _share_report_card(
    *,
    build_url,
    filter_context,
    company,
    company_name,
    logo_path,
    generated_at,
    period_label,
    shop_label,
    key,
    icon,
    title,
    lead,
    empty_text,
    count_unit,
    headers,
    numeric_from,
    doc_rows,
    page_rows,
    share_lines,
    share_total,
    filename_prefix,
    data_rows,
    col_weights=None,
    card_period_label="",
    url_extra=(),
    stats=None,
    doc_headers=None,
    doc_numeric_from=None,
    doc_subtitle="",
    doc_data_rows=None,
    doc_col_weights=None,
    doc_count_unit="",
    drilled=False,
):
    """One shareable report card — preview table + WhatsApp/PDF/print doc.

    ``build_url(share_key, extra)`` produces the scope's share-page URL
    (shelf tab vs item scope differ only by that builder). The page shows
    ``headers``/``page_rows``; the PDF and print document take the
    ``doc_*`` values, defaulting to the page ones — a drill card can send
    out a differently-shaped document than its preview.
    """
    from .shelf_requisition import whatsapp_share_url

    if doc_headers is None:
        doc_headers = headers
    if doc_numeric_from is None:
        doc_numeric_from = numeric_from
    if doc_data_rows is None:
        doc_data_rows = data_rows
    doc_subtitle = (doc_subtitle or "").strip() or lead
    if doc_col_weights is None:
        doc_col_weights = col_weights
    card_period = (card_period_label or "").strip() or period_label
    filename = _stock_report_download_filename(
        "report",
        {**filter_context, "report_period_label": card_period},
        filename_prefix=filename_prefix,
    )
    preview = page_rows[:SHELF_SHARE_PREVIEW_ROWS]
    if (
        page_rows
        and page_rows[-1].get("is_total")
        and page_rows[-1] not in preview
    ):
        preview = preview[:-1] + [page_rows[-1]]
    share_text = "\n".join(
        [
            f"{title} — {company_name}",
            f"Shop: {shop_label} · Period: {card_period}",
            "",
            *share_lines[:15],
            *(
                [f"… and {len(share_lines) - 15} more"]
                if len(share_lines) > 15
                else []
            ),
            share_total,
        ]
    )
    document = {
        "filename": filename,
        "page_mode": "report",
        "report_kind": "actual",
        "period_label": card_period,
        "shop_label": shop_label,
        "event_filter_label": title,
        "view_label": lead,
        "generated_at": generated_at,
        "item_count": len(doc_data_rows),
        "report_table_title": title,
        "report_table_subtitle": doc_subtitle,
        "report_numeric_from": doc_numeric_from,
        "report_headers": doc_headers,
        "report_rows": doc_rows,
        "pdf_params": {
            "company_name": company_name,
            "page_mode": "report",
            "period_label": card_period,
            "event_filter_label": title,
            "view_label": doc_subtitle,
            "shop_label": shop_label,
            "report_kind": "actual",
            "generated_at": generated_at,
            "logo_path": logo_path,
            "company_phone": (
                getattr(company, "phone_number", None) or ""
            ).strip(),
            "company_email": (
                getattr(company, "email", None) or ""
            ).strip(),
            "company_location": (
                getattr(company, "location", None) or ""
            ).strip(),
            "title_override": title,
            "report_headers": doc_headers,
            "report_rows": doc_rows,
            "report_numeric_from": doc_numeric_from,
            "report_table_title": title,
            "report_table_subtitle": doc_subtitle,
            "report_col_weights": list(doc_col_weights or []),
        },
    }
    return {
        "key": key,
        "icon": icon,
        "title": title,
        "lead": lead,
        "empty_text": empty_text,
        "count": len(data_rows),
        "count_label": count_unit,
        "count_label_plural": f"{count_unit}s",
        "headers": headers,
        "header_cells": [
            {"value": header, "num": idx >= numeric_from}
            for idx, header in enumerate(headers)
        ],
        "stats": (
            list(stats)
            if stats
            else [
                {
                    "label": f"{count_unit}s".capitalize(),
                    "value": len(data_rows),
                }
            ]
        ),
        "preview_rows": preview,
        "more_count": max(0, len(page_rows) - len(preview)),
        "document": document,
        "data_rows": data_rows,
        "doc_data_rows": doc_data_rows,
        "doc_count_unit": doc_count_unit or count_unit,
        "drilled": drilled,
        "count_unit": count_unit,
        "filename": filename,
        "share_title": f"{title} — {company_name}",
        "share_text": share_text,
        "whatsapp_url": whatsapp_share_url(share_text),
        "pdf_url": build_url(key, (*url_extra, ("download", "1"))),
        "print_url": build_url(
            key, (*url_extra, ("paper", "a4"), ("auto", "1"))
        ),
    }


def _shelf_share_documents(
    request,
    *,
    profile,
    report_shops,
    shelf_shop,
    range_type,
    selected_shop_ids,
    day_start,
    day_end,
    filter_context,
):
    """The shareable shelf reports: issued requisitions + purchases.

    Each card carries the preview table for the page plus the branded
    document (``report_headers``/``report_rows``) that feeds the A4 PDF
    download and the a4/80mm/58mm print sheet.
    """
    from django.utils import timezone as dj_timezone

    from shops.services import get_company_profile

    from .shelf_stock_services import _qty_display

    company = get_company_profile()
    company_name = (getattr(company, "name", None) or "").strip() or "MY-SHOP"
    logo_path = ""
    if getattr(company, "logo", None):
        try:
            logo_path = company.logo.path
        except Exception:
            logo_path = ""
    period_label = (
        (filter_context.get("report_period_label") or "").strip() or "—"
    )
    shop_label = shelf_shop.name if shelf_shop is not None else "All shops"
    multi_shop = len(report_shops) > 1
    generated_at = dj_timezone.localtime(dj_timezone.now())
    report_params = _shelf_share_report_params(
        range_type, selected_shop_ids, filter_context
    )

    def _card(**kwargs):
        return _share_report_card(
            build_url=lambda share_key, extra=(): _shelf_share_url(
                request.path,
                report_params=report_params,
                share_key=share_key,
                extra=extra,
            ),
            filter_context=filter_context,
            company=company,
            company_name=company_name,
            logo_path=logo_path,
            generated_at=generated_at,
            period_label=period_label,
            shop_label=shop_label,
            **kwargs,
        )

    # ── Issued requisitions ──
    reqs = _shelf_share_issued_requisitions(
        shops=report_shops,
        profile=profile,
        day_start=day_start,
        day_end=day_end,
    )
    share_req = None
    raw_req = (request.GET.get("req") or "").strip()
    if raw_req:
        share_req = next(
            (req for req in reqs if str(req.pk) == raw_req), None
        )
    req_headers = [
        "Requisition",
        "Issued",
        "Shop",
        "Requested by",
        "Items",
        "Total",
    ]
    req_doc_rows = []
    req_page_rows = []
    req_share_lines = []
    req_items_total = 0
    req_amount_total = Decimal("0")
    for req in reqs:
        issued_at = req.actioned_at or req.created_at
        issued_display = (
            issued_at.strftime("%d %b %Y · %H:%M") if issued_at else "—"
        )
        amount = req.grand_total or Decimal("0")
        items = req.item_count or 0
        req_items_total += items
        req_amount_total += amount
        cells = [
            req.number or f"#{req.pk}",
            issued_display,
            req.shop_label or "—",
            req.requested_by_label or "—",
            items,
            _format_money_pdf(amount),
        ]
        req_doc_rows.append(cells)
        req_page_rows.append(
            {
                "cells": _share_cells(
                    cells,
                    4,
                    link_cells={
                        0: _shelf_share_url(
                            request.path,
                            report_params=report_params,
                            share_key="requisitions",
                            extra=(("req", req.pk),),
                        )
                    },
                ),
            }
        )
        req_share_lines.append(
            f"{cells[0]} — {cells[2]} — "
            f"{items} item{'s' if items != 1 else ''} — {cells[5]}"
        )
    if req_doc_rows:
        total_row = [
            "Total",
            "",
            "",
            "",
            req_items_total,
            _format_money_pdf(req_amount_total),
        ]
        req_doc_rows.append(total_row)
        req_page_rows.append(
            {"cells": _share_cells(total_row, 4), "is_total": True}
        )

    cards = [
        _card(
            key="requisitions",
            icon="files",
            title="Issued requisitions",
            lead=(
                "Shelf requisitions marked issued inside the selected "
                "period."
            ),
            empty_text="No requisitions were issued in this period.",
            count_unit="requisition",
            headers=req_headers,
            numeric_from=4,
            doc_rows=req_doc_rows,
            page_rows=req_page_rows,
            share_lines=req_share_lines,
            share_total=(
                f"Total: {_format_money_pdf(req_amount_total)} · "
                f"{len(reqs)} requisition{'s' if len(reqs) != 1 else ''}"
            ),
            filename_prefix="issued-requisitions",
            data_rows=reqs,
            stats=[
                {"label": "Requisitions", "value": len(reqs)},
                {"label": "Items", "value": req_items_total},
                {"label": "Total", "value": _format_money_pdf(req_amount_total)},
            ],
        )
    ]
    if share_req is not None:
        # ?req=<pk> — the requisition's own item list; the share actions
        # send that item list, not the requisition index.
        import re

        req_number = share_req.number or f"#{share_req.pk}"
        req_issued = share_req.actioned_at or share_req.created_at
        req_issued_display = (
            req_issued.strftime("%d %b %Y · %H:%M") if req_issued else "—"
        )
        req_lines = list(share_req.lines.all())
        show_line_shop = (
            len(
                {
                    (line.shop_name or "").strip()
                    for line in req_lines
                    if (line.shop_name or "").strip()
                }
            )
            > 1
        )
        line_headers = ["#", "Item"]
        if show_line_shop:
            line_headers.append("Shop")
        line_headers += ["On shelf", "Qty", "Unit price", "Total"]
        line_numeric_from = line_headers.index("On shelf")
        line_doc_rows = []
        line_page_rows = []
        line_share_lines = []
        line_qty_total = Decimal("0")
        for idx, line in enumerate(req_lines, start=1):
            line_qty_total += line.quantity or Decimal("0")
            item_label = (line.name or "").strip()
            if (line.category or "").strip():
                item_label = f"{item_label} · {line.category.strip()}"
            qty_display = _qty_display(line.quantity)
            if (line.unit or "").strip():
                qty_display = f"{qty_display} {line.unit.strip()}"
            unit_price = (
                _format_money_pdf(line.unit_price)
                if line.unit_price is not None
                else "—"
            )
            line_total = (
                _format_money_pdf(line.total)
                if line.total is not None
                else "—"
            )
            cells = [idx, item_label]
            if show_line_shop:
                cells.append((line.shop_name or "").strip() or "—")
            cells += [
                (line.on_hand_display or "").strip() or "—",
                qty_display,
                unit_price,
                line_total,
            ]
            line_doc_rows.append(cells)
            line_page_rows.append(
                {"cells": _share_cells(cells, line_numeric_from)}
            )
            line_share_lines.append(
                f"{line.name} — {_qty_display(line.quantity)}"
                f"{f' {line.unit.strip()}' if (line.unit or '').strip() else ''}"
                f" @ {unit_price} = {line_total}"
            )
        if line_doc_rows:
            total_row = ["Total", ""]
            if show_line_shop:
                total_row.append("")
            total_row += [
                "",
                _qty_num(line_qty_total),
                "",
                _format_money_pdf(share_req.grand_total or Decimal("0")),
            ]
            line_doc_rows.append(total_row)
            line_page_rows.append(
                {
                    "cells": _share_cells(total_row, line_numeric_from),
                    "is_total": True,
                }
            )
        req_slug = re.sub(r"[^\w-]+", "-", req_number.lower()).strip("-")
        cards = [
            _card(
                key="requisitions",
                icon="files",
                title=f"Requisition {req_number}",
                lead=(
                    f"Items requested on {req_number} — "
                    f"{share_req.shop_label or '—'} · "
                    f"issued {req_issued_display}."
                ),
                empty_text="This requisition has no lines.",
                count_unit="item",
                headers=line_headers,
                numeric_from=line_numeric_from,
                doc_rows=line_doc_rows,
                page_rows=line_page_rows,
                share_lines=line_share_lines,
                share_total=(
                    f"Total: "
                    f"{_format_money_pdf(share_req.grand_total or Decimal('0'))} · "
                    f"{len(req_lines)} "
                    f"item{'s' if len(req_lines) != 1 else ''}"
                ),
                filename_prefix=f"requisition-{req_slug or 'doc'}",
                data_rows=req_lines,
                card_period_label=req_issued_display,
                url_extra=(("req", share_req.pk),),
                drilled=True,
                stats=[
                    {"label": "Items", "value": len(req_lines)},
                    {"label": "Qty", "value": _qty_display(line_qty_total)},
                    {
                        "label": "Total",
                        "value": _format_money_pdf(
                            share_req.grand_total or Decimal("0")
                        ),
                    },
                ],
            )
        ]

    # ── Purchases (shelf stock in) ──
    # ?day=<date> drills into one day's purchases sheet; without it the
    # card lists the period's purchases grouped per day.
    share_day = _parse_share_day(request.GET.get("day"))
    if share_day is not None:
        from datetime import datetime, time, timedelta

        tz = dj_timezone.get_current_timezone()
        pur_start = dj_timezone.make_aware(
            datetime.combine(share_day, time.min), tz
        )
        pur_end = pur_start + timedelta(days=1)
    else:
        pur_start, pur_end = day_start, day_end
    purchases = _shelf_share_purchases(
        shops=report_shops,
        day_start=pur_start,
        day_end=pur_end,
    )

    def _purchase_line_amount(mv):
        if mv.buying_price is not None:
            return (mv.buying_price * mv.quantity).quantize(
                Decimal("0.01")
            )
        if mv.amount_paid:
            return mv.amount_paid
        return None

    def _purchases_sheet(moves):
        """Itemized purchases sheet — the per-line stock-in table.

        A day drill-down shares it for that day; the index card's shared
        document carries it for the whole period.
        """
        headers = ["When", "Shelf item"]
        if multi_shop:
            headers.append("Shop")
        headers += [
            "Qty", "Stock now", "Unit price", "Amount", "Supplier", "By"
        ]
        numeric_from = 2 if multi_shop else 1
        rows = []
        page_rows = []
        share_lines = []
        qty_total = Decimal("0")
        amount_total = Decimal("0")
        stock_items = {}
        for mv in moves:
            item = mv.shelf_item
            label = (item.name or "").strip()
            if (item.unit or "").strip():
                label = f"{label} · {item.unit.strip()}"
            qty_total += mv.quantity
            stock_items[item.pk] = item.quantity or Decimal("0")
            line_amount = _purchase_line_amount(mv)
            if line_amount is not None:
                amount_total += line_amount
            supplier_bits = [
                bit
                for bit in (
                    (mv.supplier_name or "").strip(),
                    (
                        mv.get_payment_status_display()
                        if mv.payment_status
                        else ""
                    ),
                )
                if bit
            ]
            actor = mv.created_by
            by = (
                (actor.user.get_full_name() or actor.user.username)
                if actor and actor.user_id
                else "—"
            )
            cells = [mv.created_at.strftime("%d %b · %H:%M"), label]
            if multi_shop:
                cells.append(item.shop.name)
            cells += [
                _qty_num(mv.quantity),
                _qty_display(item.quantity),
                (
                    _format_money_pdf(mv.buying_price)
                    if mv.buying_price is not None
                    else "—"
                ),
                (
                    _format_money_pdf(line_amount)
                    if line_amount is not None
                    else "—"
                ),
                " · ".join(supplier_bits) or "—",
                by,
            ]
            rows.append(cells)
            page_rows.append({"cells": _share_cells(cells, numeric_from)})
            share_lines.append(
                f"{item.name} — {_qty_display(mv.quantity)}"
                f"{f' {item.unit}' if (item.unit or '').strip() else ''}"
                f" @ "
                f"{_format_money_pdf(mv.buying_price) if mv.buying_price is not None else '—'}"
                f" = "
                f"{_format_money_pdf(line_amount) if line_amount is not None else '—'}"
            )
        if rows:
            stock_total = sum(stock_items.values(), Decimal("0"))
            total_row = ["Total", ""]
            if multi_shop:
                total_row.append("")
            total_row += [
                _qty_num(qty_total),
                _qty_display(stock_total),
                "",
                _format_money_pdf(amount_total),
                "",
                "",
            ]
            rows.append(total_row)
            page_rows.append(
                {
                    "cells": _share_cells(total_row, numeric_from),
                    "is_total": True,
                }
            )
        return {
            "headers": headers,
            "numeric_from": numeric_from,
            "doc_rows": rows,
            "page_rows": page_rows,
            "share_lines": share_lines,
            "qty_total": qty_total,
            "amount_total": amount_total,
            "col_weights": (
                [1.1, 1.0, 1.9, 0.6, 0.8, 0.9, 1.0, 1.5, 1.1]
                if multi_shop
                else [1.1, 1.9, 0.6, 0.8, 0.9, 1.0, 1.5, 1.1]
            ),
        }

    if share_day is None:
        # Per-day index — each day links into its own purchases sheet.
        day_groups = {}
        for mv in purchases:
            day = dj_timezone.localtime(mv.created_at).date()
            group = day_groups.setdefault(
                day,
                {
                    "count": 0,
                    "qty": Decimal("0"),
                    "amount": Decimal("0"),
                },
            )
            group["count"] += 1
            group["qty"] += mv.quantity
            amount = _purchase_line_amount(mv)
            if amount is not None:
                group["amount"] += amount

        day_page_rows = []
        day_qty_total = Decimal("0")
        day_amount_total = Decimal("0")
        day_count_total = 0
        for day in sorted(day_groups, reverse=True):
            group = day_groups[day]
            day_label = day.strftime("%a %d %b %Y")
            day_count_total += group["count"]
            day_qty_total += group["qty"]
            day_amount_total += group["amount"]
            cells = [
                day_label,
                group["count"],
                _qty_num(group["qty"]),
                _format_money_pdf(group["amount"]),
            ]
            day_page_rows.append(
                {
                    "cells": _share_cells(
                        cells,
                        1,
                        link_cells={
                            0: _shelf_share_url(
                                request.path,
                                report_params=report_params,
                                share_key="purchases",
                                extra=(("day", day.isoformat()),),
                            )
                        },
                    ),
                }
            )
        if day_page_rows:
            total_row = [
                "Total",
                day_count_total,
                _qty_num(day_qty_total),
                _format_money_pdf(day_amount_total),
            ]
            day_page_rows.append(
                {"cells": _share_cells(total_row, 1), "is_total": True}
            )

        # The page previews one row per day; the shared document carries
        # the full itemized purchases sheet for the period.
        sheet = _purchases_sheet(purchases)
        cards.append(
            _card(
                key="purchases",
                icon="package-plus",
                title="Purchases",
                lead=(
                    "Shelf stock in grouped by day — open a day to share "
                    "its purchases sheet. Trades and transfers are not "
                    "purchases."
                ),
                empty_text="No shelf stock came in during this period.",
                count_unit="day",
                headers=["Day", "Stock-ins", "Qty", "Amount"],
                numeric_from=1,
                doc_rows=sheet["doc_rows"],
                page_rows=day_page_rows,
                doc_headers=sheet["headers"],
                doc_numeric_from=sheet["numeric_from"],
                doc_col_weights=sheet["col_weights"],
                doc_data_rows=purchases,
                doc_count_unit="stock-in",
                doc_subtitle=(
                    "Shelf stock in for the period — every stock-in "
                    "line. Trades and transfers are not purchases."
                ),
                share_lines=sheet["share_lines"],
                share_total=(
                    f"Total: {_qty_display(sheet['qty_total'])} units · "
                    f"{_format_money_pdf(sheet['amount_total'])} · "
                    f"{len(day_groups)} "
                    f"day{'s' if len(day_groups) != 1 else ''}"
                ),
                filename_prefix="shelf-purchases",
                data_rows=list(day_groups.values()),
                stats=[
                    {"label": "Days", "value": len(day_groups)},
                    {"label": "Stock-ins", "value": day_count_total},
                    {"label": "Qty", "value": _qty_display(day_qty_total)},
                    {
                        "label": "Amount",
                        "value": _format_money_pdf(day_amount_total),
                    },
                ],
            )
        )
    else:
        day_label = share_day.strftime("%a %d %b %Y")
        sheet = _purchases_sheet(purchases)
        cards.append(
            _card(
                key="purchases",
                icon="package-plus",
                title="Purchases",
                lead=(
                    f"Shelf stock in on {day_label} — the day's purchases "
                    "sheet. Trades and transfers are not purchases."
                ),
                empty_text="No shelf stock came in on this day.",
                count_unit="stock-in",
                headers=sheet["headers"],
                numeric_from=sheet["numeric_from"],
                doc_rows=sheet["doc_rows"],
                page_rows=sheet["page_rows"],
                share_lines=sheet["share_lines"],
                share_total=(
                    f"Total: {_qty_display(sheet['qty_total'])} units · "
                    f"{_format_money_pdf(sheet['amount_total'])}"
                ),
                filename_prefix="shelf-purchases",
                data_rows=purchases,
                col_weights=sheet["col_weights"],
                card_period_label=day_label,
                url_extra=(("day", share_day.isoformat()),),
                stats=[
                    {"label": "Stock-ins", "value": len(purchases)},
                    {
                        "label": "Qty",
                        "value": _qty_display(sheet["qty_total"]),
                    },
                    {
                        "label": "Amount",
                        "value": _format_money_pdf(sheet["amount_total"]),
                    },
                ],
                drilled=True,
            )
        )

    # ── Suppliers ──
    # Shelf stock-ins carrying a supplier roll up per supplier —
    # ?supplier=<name>|<phone digits> drills into that supplier's own
    # supplies sheet (same two-level pattern as Purchases per day).
    from employees.analytics_services import _supplier_identity_key

    supplier_groups = {}
    for mv in _shelf_share_purchases(
        shops=report_shops,
        day_start=day_start,
        day_end=day_end,
    ):
        if not (mv.supplier_name or "").strip():
            continue
        identity = _supplier_identity_key(mv.supplier_name, mv.supplier_phone)
        group = supplier_groups.get(identity)
        if group is None:
            group = supplier_groups[identity] = {
                "key": f"{identity[0]}|{identity[1]}",
                "name": (mv.supplier_name or "").strip(),
                "phone": (mv.supplier_phone or "").strip(),
                "movements": [],
                "item_ids": set(),
                "qty": Decimal("0"),
                "amount": Decimal("0"),
                "paid": Decimal("0"),
            }
        group["movements"].append(mv)
        group["item_ids"].add(mv.shelf_item_id)
        group["qty"] += Decimal(mv.quantity or 0)
        group["paid"] += Decimal(mv.amount_paid or 0)
        line_amount = _purchase_line_amount(mv)
        if line_amount is not None:
            group["amount"] += line_amount

    def _supplied_status(amount, paid):
        """Paid / Partial / Unpaid from the money a stock-in carried."""
        if (amount - paid) <= 0:
            return "Paid" if (amount > 0 or paid > 0) else "—"
        return "Partial" if paid > 0 else "Unpaid"

    ordered_groups = sorted(
        supplier_groups.values(),
        key=lambda group: (
            0 if (group["amount"] - group["paid"]) > 0 else 1,
            -(group["amount"] - group["paid"]),
            (group["name"] or "").lower(),
        ),
    )
    supplier_param = (request.GET.get("supplier") or "").strip()
    active_supplier = None
    if "|" in supplier_param:
        name_key, _, phone_digits = supplier_param.rpartition("|")
        active_supplier = supplier_groups.get((name_key, phone_digits))

    if active_supplier is None:
        # Index — one row per supplier, each drilling into their sheet.
        sup_headers = [
            "Supplier",
            "Stock-ins",
            "Items",
            "Qty",
            "Amount",
            "Paid",
            "Due",
            "Status",
        ]
        sup_doc_rows = []
        sup_page_rows = []
        sup_share_lines = []
        sup_count = 0
        sup_qty_total = Decimal("0")
        sup_amount_total = Decimal("0")
        sup_paid_total = Decimal("0")
        sup_due_total = Decimal("0")
        for group in ordered_groups:
            due = group["amount"] - group["paid"]
            if due < 0:
                due = Decimal("0")
            status = _supplied_status(group["amount"], group["paid"])
            label = group["name"]
            if group["phone"]:
                label = f"{label} · {group['phone']}"
            cells = [
                label,
                len(group["movements"]),
                len(group["item_ids"]),
                _qty_num(group["qty"]),
                _format_money_pdf(group["amount"]),
                _format_money_pdf(group["paid"]),
                _format_money_pdf(due),
                status,
            ]
            sup_doc_rows.append(cells)
            sup_page_rows.append(
                {
                    "cells": _share_cells(
                        cells,
                        1,
                        link_cells={
                            0: _shelf_share_url(
                                request.path,
                                report_params=report_params,
                                share_key="suppliers",
                                extra=(("supplier", group["key"]),),
                            )
                        },
                    ),
                }
            )
            sup_count += len(group["movements"])
            sup_qty_total += group["qty"]
            sup_amount_total += group["amount"]
            sup_paid_total += group["paid"]
            sup_due_total += due
            sup_share_lines.append(
                f"{label} — {len(group['movements'])} "
                f"stock-in{'s' if len(group['movements']) != 1 else ''} — "
                f"{cells[4]} — {status}"
            )
        if sup_doc_rows:
            total_row = [
                "Total",
                sup_count,
                "",
                _qty_num(sup_qty_total),
                _format_money_pdf(sup_amount_total),
                _format_money_pdf(sup_paid_total),
                _format_money_pdf(sup_due_total),
                "",
            ]
            sup_doc_rows.append(total_row)
            sup_page_rows.append(
                {"cells": _share_cells(total_row, 1), "is_total": True}
            )

        cards.append(
            _card(
                key="suppliers",
                icon="truck",
                title="Suppliers",
                lead=(
                    "Shelf stock-ins rolled up per supplier — open a "
                    "supplier for the items they supplied, the amount and "
                    "what is still owed. Trades and transfers are not "
                    "supplies."
                ),
                empty_text=(
                    "No supplier was recorded on this period's shelf "
                    "stock-ins."
                ),
                count_unit="supplier",
                headers=sup_headers,
                numeric_from=1,
                doc_rows=sup_doc_rows,
                page_rows=sup_page_rows,
                share_lines=sup_share_lines,
                share_total=(
                    f"Total: {_format_money_pdf(sup_amount_total)} "
                    f"supplied · {_format_money_pdf(sup_due_total)} due · "
                    f"{len(ordered_groups)} "
                    f"supplier{'s' if len(ordered_groups) != 1 else ''}"
                ),
                filename_prefix="shelf-suppliers",
                data_rows=ordered_groups,
                col_weights=[2.0, 0.8, 0.7, 0.7, 1.0, 1.0, 1.0, 0.9],
                stats=[
                    {"label": "Suppliers", "value": len(ordered_groups)},
                    {"label": "Stock-ins", "value": sup_count},
                    {
                        "label": "Supplied",
                        "value": _format_money_pdf(sup_amount_total),
                    },
                    {
                        "label": "Due",
                        "value": _format_money_pdf(sup_due_total),
                    },
                ],
            )
        )
        return cards

    # Supplier drill — the items this supplier stocked in, with the money
    # side per line (paid vs due → payment status).
    group = active_supplier
    phone_bit = f"{group['phone']} · " if group["phone"] else ""
    drill_headers = ["When", "Shelf item"]
    if multi_shop:
        drill_headers.append("Shop")
    drill_headers += ["Qty", "Unit price", "Amount", "Paid", "Due", "Status"]
    drill_numeric_from = 3 if multi_shop else 2
    drill_doc_rows = []
    drill_page_rows = []
    drill_share_lines = []
    drill_qty_total = Decimal("0")
    drill_amount_total = Decimal("0")
    drill_paid_total = Decimal("0")
    drill_due_total = Decimal("0")
    for mv in group["movements"]:
        item = mv.shelf_item
        label = (item.name or "").strip()
        unit = (item.unit or "").strip()
        if unit:
            label = f"{label} · {unit}"
        line_amount = _purchase_line_amount(mv)
        amount = line_amount if line_amount is not None else Decimal("0")
        paid = Decimal(mv.amount_paid or 0)
        due = amount - paid
        if due < 0:
            due = Decimal("0")
        status = _supplied_status(amount, paid)
        cells = [mv.created_at.strftime("%d %b · %H:%M"), label]
        if multi_shop:
            cells.append(item.shop.name)
        cells += [
            _qty_num(mv.quantity),
            (
                _format_money_pdf(mv.buying_price)
                if mv.buying_price is not None
                else "—"
            ),
            (
                _format_money_pdf(line_amount)
                if line_amount is not None
                else "—"
            ),
            _format_money_pdf(paid),
            _format_money_pdf(due),
            status,
        ]
        drill_doc_rows.append(cells)
        drill_page_rows.append(
            {"cells": _share_cells(cells, drill_numeric_from)}
        )
        drill_qty_total += Decimal(mv.quantity or 0)
        drill_amount_total += amount
        drill_paid_total += paid
        drill_due_total += due
        drill_share_lines.append(
            f"{item.name} — {_qty_display(mv.quantity)}"
            f"{f' {unit}' if unit else ''} — "
            f"{_format_money_pdf(amount)} — {status}"
        )
    if drill_doc_rows:
        total_row = ["Total", ""]
        if multi_shop:
            total_row.append("")
        total_row += [
            _qty_num(drill_qty_total),
            "",
            _format_money_pdf(drill_amount_total),
            _format_money_pdf(drill_paid_total),
            _format_money_pdf(drill_due_total),
            "",
        ]
        drill_doc_rows.append(total_row)
        drill_page_rows.append(
            {
                "cells": _share_cells(total_row, drill_numeric_from),
                "is_total": True,
            }
        )

    card = _card(
        key="suppliers",
        icon="truck",
        title=f"Supplies — {group['name']}",
        lead=(
            f"{phone_bit}the shelf items this supplier stocked in during "
            "the period, with the paid/due split per line."
        ),
        empty_text="This supplier has no shelf stock-ins in this period.",
        count_unit="stock-in",
        headers=drill_headers,
        numeric_from=drill_numeric_from,
        doc_rows=drill_doc_rows,
        page_rows=drill_page_rows,
        share_lines=drill_share_lines,
        share_total=(
            f"Total: {_format_money_pdf(drill_amount_total)} supplied · "
            f"{_format_money_pdf(drill_due_total)} due"
        ),
        filename_prefix="shelf-supplier",
        data_rows=group["movements"],
        col_weights=(
            [1.0, 1.7, 1.0, 0.6, 0.9, 0.9, 0.9, 0.9, 0.8]
            if multi_shop
            else [1.0, 1.9, 0.6, 0.9, 0.9, 0.9, 0.9, 0.8]
        ),
        url_extra=(("supplier", group["key"]),),
        stats=[
            {"label": "Stock-ins", "value": len(group["movements"])},
            {"label": "Items", "value": len(group["item_ids"])},
            {
                "label": "Supplied",
                "value": _format_money_pdf(drill_amount_total),
            },
            {
                "label": "Due",
                "value": _format_money_pdf(drill_due_total),
            },
        ],
        drilled=True,
    )
    cards.append(card)
    return cards


def _shelf_share_reports(
    request,
    profile,
    meta,
    module,
    *,
    filter_shops,
    selected_shop_ids,
    range_type,
    day_start,
    day_end,
    filter_context,
    shelf_tab=False,
):
    """Share reports page — pick a report, then WhatsApp / PDF / print it."""
    from urllib.parse import urlencode

    from .movement_page import (
        _movement_estimate_payload,
        _movement_print_tables,
        _movement_report_output_flags,
    )

    shops_by_id = {shop.pk: shop for shop in filter_shops}
    report_shops = [
        shops_by_id[pk] for pk in selected_shop_ids if pk in shops_by_id
    ] or list(filter_shops)
    shelf_shop = report_shops[0] if len(report_shops) == 1 else None

    cards = _shelf_share_documents(
        request,
        profile=profile,
        report_shops=report_shops,
        shelf_shop=shelf_shop,
        range_type=range_type,
        selected_shop_ids=selected_shop_ids,
        day_start=day_start,
        day_end=day_end,
        filter_context=filter_context,
    )
    by_key = {card["key"]: card for card in cards}

    share_key = (request.GET.get("share") or "").strip().lower()
    paper, wants_estimate, wants_download = _movement_report_output_flags(
        request
    )
    if share_key in by_key and (paper or wants_estimate or wants_download):
        card = by_key[share_key]
        document = card["document"]
        estimate = _movement_estimate_payload(
            document,
            card["doc_data_rows"],
            count_unit=card["doc_count_unit"],
            kind_label=card["title"],
        )
        if wants_estimate:
            return JsonResponse(estimate)
        if wants_download:
            pdf_bytes = build_stock_report_pdf(**document["pdf_params"])
            return _stock_report_pdf_response(
                filename=document["filename"], pdf_bytes=pdf_bytes
            )
        return render(
            request,
            "items/movement_report_print.html",
            {
                "document": document,
                "tables": _movement_print_tables(document),
                "paper": paper,
                "kicker": "Stock management · Share reports",
                "count_unit": card["count_unit"],
                "title": card["title"],
                "subtitle": (
                    f"{document['shop_label']} · {document['period_label']}"
                ),
                "movement_count": document["item_count"],
                "a4_page_estimate": estimate["a4_page_estimate"],
                "printed_at": document["generated_at"],
                "company_name": document["pdf_params"]["company_name"],
                "company_phone": document["pdf_params"]["company_phone"],
                "company_email": document["pdf_params"]["company_email"],
                "company_location": document["pdf_params"][
                    "company_location"
                ],
                "auto_print": (request.GET.get("auto") or "").strip() == "1",
            },
        )

    report_params = _shelf_share_report_params(
        range_type, selected_shop_ids, filter_context
    )
    # ?share=<key> scopes the page to that one report — each shareable
    # report is its own page with its own sidebar link. No key (or an
    # unknown one) shows the combined index.
    active_card = by_key.get(share_key)
    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="share",
        shop_ids=selected_shop_ids,
        report_params=report_params,
        profile=profile,
        shelf_tab=shelf_tab,
        share_key=active_card["key"] if active_card else "",
    )
    return render(
        request,
        "items/stock_shelf_share.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "shelf_tab": shelf_tab,
            "stock_mode": "share",
            "filter_shops": filter_shops,
            "selected_shop_ids": set(selected_shop_ids),
            "shelf_shop": shelf_shop,
            "share_reports": [active_card] if active_card else cards,
            "share_key": active_card["key"] if active_card else "",
            "share_page_title": (
                active_card["title"] if active_card else "Share reports"
            ),
            "share_index_url": (
                _shelf_share_url(request.path, report_params=report_params)
                if active_card
                else ""
            ),
            "share_day_index_url": (
                _shelf_share_url(
                    request.path,
                    report_params=report_params,
                    share_key="purchases",
                )
                if active_card
                and active_card["key"] == "purchases"
                and _parse_share_day(request.GET.get("day")) is not None
                else ""
            ),
            "share_supplier_index_url": (
                _shelf_share_url(
                    request.path,
                    report_params=report_params,
                    share_key="suppliers",
                )
                if active_card
                and active_card["key"] == "suppliers"
                and active_card.get("drilled")
                else ""
            ),
            "share_req_index_url": (
                _shelf_share_url(
                    request.path,
                    report_params=report_params,
                    share_key="requisitions",
                )
                if active_card
                and active_card["key"] == "requisitions"
                and active_card.get("drilled")
                else ""
            ),
            "back_url": (
                f"{request.path}?mode=report&tab=shelf&"
                f"{urlencode(report_params)}"
            ),
            "report_range_label": {
                "day": "Single day",
                "period": "Period",
                "month": "Month",
                "year": "Year",
            }[range_type],
            **filter_context,
        },
    )


def _item_share_url(path, *, report_params=None, share_key="", extra=()):
    """Item-scope share page URL — same params minus the shelf tab."""
    from urllib.parse import urlencode

    params = [("mode", "share")]
    for key, value in (report_params or {}).items():
        if value in (None, ""):
            continue
        params.append((key, value))
    if share_key:
        params.append(("share", share_key))
    params.extend(extra or ())
    return f"{path}?{urlencode(params)}"


def _item_share_fulfilled_transfers(*, shop_ids, day_start, day_end):
    """Fulfilled transfers touching an in-scope shop, counted at respond time.

    Either direction counts — a transfer is shared when the in-scope shop is
    the sender (``movement.shop``) or the receiver
    (``movement.requested_from_shop``); transfers between two in-scope shops
    appear once. Legacy fulfilled rows without ``responded_at`` fall back on
    ``created_at`` like the report's transfer columns.
    """
    from django.db.models import Count, Sum

    from .models import (
        StockMovement,
        StockMovementType,
        StockRequestStatus,
    )

    scope = set(shop_ids or [])
    if not scope:
        return []
    return list(
        StockMovement.objects.filter(
            movement_type=StockMovementType.REQUEST,
            request_status=StockRequestStatus.FULFILLED,
        )
        .filter(Q(shop_id__in=scope) | Q(requested_from_shop_id__in=scope))
        .filter(
            Q(responded_at__gte=day_start, responded_at__lt=day_end)
            | Q(
                responded_at__isnull=True,
                created_at__gte=day_start,
                created_at__lt=day_end,
            )
        )
        .select_related(
            "shop",
            "requested_from_shop",
            "created_by__user",
            "responded_by__user",
        )
        .annotate(
            line_count=Count("lines", distinct=True),
            line_qty=Sum("lines__quantity"),
        )
        .order_by("-responded_at", "-created_at", "-id")[
            :SHELF_SHARE_REPORT_LIMIT
        ]
    )


def _item_share_purchases(*, shop_ids, day_start, day_end):
    """Catalog stock-in lines that count as purchases for the period.

    Same "in" bucket as the manual report's expected purchases — customer
    returns, trade-ins and transfer receipts are excluded by
    ``entry_source``/line ``reason``.
    """
    from .item_manual_report import (
        _NON_PURCHASE_REASONS,
        _NON_PURCHASE_SOURCES,
    )
    from .models import StockMovementLine, StockMovementType

    scope = set(shop_ids or [])
    if not scope:
        return []
    return list(
        StockMovementLine.objects.filter(
            movement__movement_type=StockMovementType.IN,
            movement__shop_id__in=scope,
            movement__created_at__gte=day_start,
            movement__created_at__lt=day_end,
            quantity__gt=0,
        )
        .exclude(movement__entry_source__in=_NON_PURCHASE_SOURCES)
        .exclude(reason__in=_NON_PURCHASE_REASONS)
        .select_related(
            "item", "movement__shop", "movement__created_by__user"
        )
        .order_by("-movement__created_at", "-movement__id", "-id")[
            :SHELF_SHARE_REPORT_LIMIT
        ]
    )


def _item_share_documents(
    request,
    *,
    report_shops,
    item_shop,
    range_type,
    selected_shop_ids,
    day_start,
    day_end,
    filter_context,
):
    """The shareable item-stock reports: fulfilled transfers + purchases."""
    from django.db.models import Sum
    from django.utils import timezone as dj_timezone

    from shops.services import get_company_profile

    from .shelf_stock_services import _qty_display

    def _actor_name(actor):
        if actor is None or not actor.user_id:
            return "—"
        return (actor.user.get_full_name() or actor.user.username) or "—"

    company = get_company_profile()
    company_name = (getattr(company, "name", None) or "").strip() or "MY-SHOP"
    logo_path = ""
    if getattr(company, "logo", None):
        try:
            logo_path = company.logo.path
        except Exception:
            logo_path = ""
    period_label = (
        (filter_context.get("report_period_label") or "").strip() or "—"
    )
    shop_label = item_shop.name if item_shop is not None else "All shops"
    multi_shop = len(report_shops) > 1
    scope_ids = {shop.pk for shop in report_shops}
    generated_at = dj_timezone.localtime(dj_timezone.now())
    report_params = _shelf_share_report_params(
        range_type, selected_shop_ids, filter_context
    )

    def _build_url(share_key, extra=()):
        return _item_share_url(
            request.path,
            report_params=report_params,
            share_key=share_key,
            extra=extra,
        )

    def _card(**kwargs):
        return _share_report_card(
            build_url=_build_url,
            filter_context=filter_context,
            company=company,
            company_name=company_name,
            logo_path=logo_path,
            generated_at=generated_at,
            period_label=period_label,
            shop_label=shop_label,
            **kwargs,
        )

    # ── Fulfilled transfers ──
    transfers = _item_share_fulfilled_transfers(
        shop_ids=scope_ids,
        day_start=day_start,
        day_end=day_end,
    )
    tr_headers = [
        "Fulfilled",
        "From",
        "To",
        "Rider",
        "Received by",
        "Items",
        "Units",
    ]
    tr_doc_rows = []
    tr_page_rows = []
    tr_share_lines = []
    tr_items_total = 0
    tr_qty_total = Decimal("0")
    for mv in transfers:
        stamp = mv.responded_at or mv.created_at
        stamp_display = (
            dj_timezone.localtime(stamp).strftime("%d %b %Y · %H:%M")
            if stamp
            else "—"
        )
        sender = mv.shop.name if mv.shop_id else "—"
        receiver = (
            mv.requested_from_shop.name
            if mv.requested_from_shop_id
            else "—"
        )
        items = mv.line_count or 0
        qty = mv.line_qty or Decimal("0")
        tr_items_total += items
        tr_qty_total += qty
        received_by = _actor_name(mv.responded_by or mv.created_by)
        cells = [
            stamp_display,
            sender,
            receiver,
            (mv.rider_name or "").strip() or "—",
            received_by,
            items,
            _qty_num(qty),
        ]
        tr_doc_rows.append(cells)
        tr_page_rows.append({"cells": _share_cells(cells, 5)})
        tr_share_lines.append(
            f"{sender} → {receiver} — {items} "
            f"item{'s' if items != 1 else ''} — "
            f"{_qty_display(qty)} units"
        )
    if tr_doc_rows:
        total_row = [
            "Total",
            "",
            "",
            "",
            "",
            tr_items_total,
            _qty_num(tr_qty_total),
        ]
        tr_doc_rows.append(total_row)
        tr_page_rows.append(
            {"cells": _share_cells(total_row, 5), "is_total": True}
        )

    cards = [
        _card(
            key="transfers",
            icon="arrow-left-right",
            title="Fulfilled transfers",
            lead=(
                "Inter-shop transfers fulfilled inside the selected "
                "period — counted when the receiving shop confirmed."
            ),
            empty_text="No transfers were fulfilled in this period.",
            count_unit="transfer",
            headers=tr_headers,
            numeric_from=5,
            doc_rows=tr_doc_rows,
            page_rows=tr_page_rows,
            share_lines=tr_share_lines,
            share_total=(
                f"Total: {_qty_display(tr_qty_total)} units · "
                f"{len(transfers)} "
                f"transfer{'s' if len(transfers) != 1 else ''}"
            ),
            filename_prefix="stock-transfers",
            data_rows=transfers,
            stats=[
                {"label": "Transfers", "value": len(transfers)},
                {"label": "Items", "value": tr_items_total},
                {"label": "Units", "value": _qty_display(tr_qty_total)},
            ],
        )
    ]

    # ── Purchases (catalog stock in) — per-day index → day sheet ──
    share_day = _parse_share_day(request.GET.get("day"))
    if share_day is not None:
        from datetime import datetime, time, timedelta

        tz = dj_timezone.get_current_timezone()
        pur_start = dj_timezone.make_aware(
            datetime.combine(share_day, time.min), tz
        )
        pur_end = pur_start + timedelta(days=1)
    else:
        pur_start, pur_end = day_start, day_end
    purchases = _item_share_purchases(
        shop_ids=scope_ids,
        day_start=pur_start,
        day_end=pur_end,
    )

    def _purchase_line_amount(line):
        if line.buying_price is not None:
            return (line.buying_price * line.quantity).quantize(
                Decimal("0.01")
            )
        return None

    stock_now = {
        (row["item_id"], row["shop_id"]): row["qty"] or Decimal("0")
        for row in ShopStock.objects.filter(shop_id__in=scope_ids)
        .values("item_id", "shop_id")
        .annotate(qty=Sum("quantity"))
    }

    def _purchases_sheet(lines):
        """Itemized purchases sheet — the per-line stock-in table.

        A day drill-down shares it for that day; the index card's shared
        document carries it for the whole period.
        """
        headers = ["When", "Item"]
        if multi_shop:
            headers.append("Shop")
        headers += ["Qty", "Stock now", "Unit price", "Amount", "Note", "By"]
        numeric_from = 2 if multi_shop else 1
        rows = []
        page_rows = []
        share_lines = []
        qty_total = Decimal("0")
        amount_total = Decimal("0")
        stock_keys = set()
        for line in lines:
            mv = line.movement
            item = line.item
            label = (getattr(item, "name", "") or "").strip()
            if (getattr(item, "unit", "") or "").strip():
                label = f"{label} · {item.unit.strip()}"
            qty_total += line.quantity
            stock_keys.add((line.item_id, mv.shop_id))
            line_amount = _purchase_line_amount(line)
            if line_amount is not None:
                amount_total += line_amount
            note_bits = [
                bit
                for bit in (
                    (mv.notes or "").strip(),
                    (
                        mv.get_payment_status_display()
                        if mv.payment_status
                        else ""
                    ),
                )
                if bit
            ]
            by = _actor_name(mv.created_by)
            cells = [
                dj_timezone.localtime(mv.created_at).strftime(
                    "%d %b · %H:%M"
                ),
                label,
            ]
            if multi_shop:
                cells.append(mv.shop.name if mv.shop_id else "—")
            cells += [
                _qty_num(line.quantity),
                _qty_display(stock_now.get((line.item_id, mv.shop_id))),
                (
                    _format_money_pdf(line.buying_price)
                    if line.buying_price is not None
                    else "—"
                ),
                (
                    _format_money_pdf(line_amount)
                    if line_amount is not None
                    else "—"
                ),
                " · ".join(note_bits) or "—",
                by,
            ]
            rows.append(cells)
            page_rows.append({"cells": _share_cells(cells, numeric_from)})
            share_lines.append(
                f"{getattr(item, 'name', '')} — {_qty_display(line.quantity)}"
                f" @ "
                f"{_format_money_pdf(line.buying_price) if line.buying_price is not None else '—'}"
                f" = "
                f"{_format_money_pdf(line_amount) if line_amount is not None else '—'}"
            )
        if rows:
            stock_total = sum(
                (stock_now.get(key) or Decimal("0") for key in stock_keys),
                Decimal("0"),
            )
            total_row = ["Total", ""]
            if multi_shop:
                total_row.append("")
            total_row += [
                _qty_num(qty_total),
                _qty_display(stock_total),
                "",
                _format_money_pdf(amount_total),
                "",
                "",
            ]
            rows.append(total_row)
            page_rows.append(
                {
                    "cells": _share_cells(total_row, numeric_from),
                    "is_total": True,
                }
            )
        return {
            "headers": headers,
            "numeric_from": numeric_from,
            "doc_rows": rows,
            "page_rows": page_rows,
            "share_lines": share_lines,
            "qty_total": qty_total,
            "amount_total": amount_total,
            "col_weights": (
                [1.1, 1.0, 1.9, 0.6, 0.8, 0.9, 1.0, 1.5, 1.1]
                if multi_shop
                else [1.1, 1.9, 0.6, 0.8, 0.9, 1.0, 1.5, 1.1]
            ),
        }

    if share_day is None:
        # Per-day index — each day links into its own purchases sheet.
        day_groups = {}
        for line in purchases:
            day = dj_timezone.localtime(line.movement.created_at).date()
            group = day_groups.setdefault(
                day,
                {
                    "count": 0,
                    "qty": Decimal("0"),
                    "amount": Decimal("0"),
                },
            )
            group["count"] += 1
            group["qty"] += line.quantity
            amount = _purchase_line_amount(line)
            if amount is not None:
                group["amount"] += amount

        day_page_rows = []
        day_qty_total = Decimal("0")
        day_amount_total = Decimal("0")
        day_count_total = 0
        for day in sorted(day_groups, reverse=True):
            group = day_groups[day]
            day_label = day.strftime("%a %d %b %Y")
            day_count_total += group["count"]
            day_qty_total += group["qty"]
            day_amount_total += group["amount"]
            cells = [
                day_label,
                group["count"],
                _qty_num(group["qty"]),
                _format_money_pdf(group["amount"]),
            ]
            day_page_rows.append(
                {
                    "cells": _share_cells(
                        cells,
                        1,
                        link_cells={
                            0: _build_url(
                                "purchases",
                                (("day", day.isoformat()),),
                            )
                        },
                    ),
                }
            )
        if day_page_rows:
            total_row = [
                "Total",
                day_count_total,
                _qty_num(day_qty_total),
                _format_money_pdf(day_amount_total),
            ]
            day_page_rows.append(
                {"cells": _share_cells(total_row, 1), "is_total": True}
            )

        # The page previews one row per day; the shared document carries
        # the full itemized purchases sheet for the period.
        sheet = _purchases_sheet(purchases)
        cards.append(
            _card(
                key="purchases",
                icon="package-plus",
                title="Purchases",
                lead=(
                    "Item stock in grouped by day — open a day to share "
                    "its purchases sheet. Trades and transfers are not "
                    "purchases."
                ),
                empty_text="No item stock came in during this period.",
                count_unit="day",
                headers=["Day", "Stock-ins", "Qty", "Amount"],
                numeric_from=1,
                doc_rows=sheet["doc_rows"],
                page_rows=day_page_rows,
                doc_headers=sheet["headers"],
                doc_numeric_from=sheet["numeric_from"],
                doc_col_weights=sheet["col_weights"],
                doc_data_rows=purchases,
                doc_count_unit="stock-in",
                doc_subtitle=(
                    "Item stock in for the period — every stock-in "
                    "line. Trades and transfers are not purchases."
                ),
                share_lines=sheet["share_lines"],
                share_total=(
                    f"Total: {_qty_display(sheet['qty_total'])} units · "
                    f"{_format_money_pdf(sheet['amount_total'])} · "
                    f"{len(day_groups)} "
                    f"day{'s' if len(day_groups) != 1 else ''}"
                ),
                filename_prefix="item-purchases",
                data_rows=list(day_groups.values()),
                stats=[
                    {"label": "Days", "value": len(day_groups)},
                    {"label": "Stock-ins", "value": day_count_total},
                    {"label": "Qty", "value": _qty_display(day_qty_total)},
                    {
                        "label": "Amount",
                        "value": _format_money_pdf(day_amount_total),
                    },
                ],
            )
        )
        return cards

    day_label = share_day.strftime("%a %d %b %Y")
    sheet = _purchases_sheet(purchases)
    cards.append(
        _card(
            key="purchases",
            icon="package-plus",
            title="Purchases",
            lead=(
                f"Item stock in on {day_label} — the day's purchases "
                "sheet. Trades and transfers are not purchases."
            ),
            empty_text="No item stock came in on this day.",
            count_unit="stock-in",
            headers=sheet["headers"],
            numeric_from=sheet["numeric_from"],
            doc_rows=sheet["doc_rows"],
            page_rows=sheet["page_rows"],
            share_lines=sheet["share_lines"],
            share_total=(
                f"Total: {_qty_display(sheet['qty_total'])} units · "
                f"{_format_money_pdf(sheet['amount_total'])}"
            ),
            filename_prefix="item-purchases",
            data_rows=purchases,
            col_weights=sheet["col_weights"],
            card_period_label=day_label,
            url_extra=(("day", share_day.isoformat()),),
            stats=[
                {"label": "Stock-ins", "value": len(purchases)},
                {
                    "label": "Qty",
                    "value": _qty_display(sheet["qty_total"]),
                },
                {
                    "label": "Amount",
                    "value": _format_money_pdf(sheet["amount_total"]),
                },
            ],
            drilled=True,
        )
    )
    return cards


def _item_share_reports(
    request,
    profile,
    meta,
    module,
    *,
    filter_shops,
    selected_shop_ids,
    range_type,
    day_start,
    day_end,
    filter_context,
):
    """Item-scope share reports — same send-it-out surface as the shelf."""
    from urllib.parse import urlencode

    from .movement_page import (
        _movement_estimate_payload,
        _movement_print_tables,
        _movement_report_output_flags,
    )

    shops_by_id = {shop.pk: shop for shop in filter_shops}
    report_shops = [
        shops_by_id[pk] for pk in selected_shop_ids if pk in shops_by_id
    ] or list(filter_shops)
    # Item stock only exists on tracked shops — shelf-only shops drop out.
    report_shops = [
        shop for shop in report_shops if _shop_stock_tracking_enabled(shop)
    ]
    item_shop = report_shops[0] if len(report_shops) == 1 else None

    cards = _item_share_documents(
        request,
        report_shops=report_shops,
        item_shop=item_shop,
        range_type=range_type,
        selected_shop_ids=selected_shop_ids,
        day_start=day_start,
        day_end=day_end,
        filter_context=filter_context,
    )
    by_key = {card["key"]: card for card in cards}

    share_key = (request.GET.get("share") or "").strip().lower()
    paper, wants_estimate, wants_download = _movement_report_output_flags(
        request
    )
    if share_key in by_key and (paper or wants_estimate or wants_download):
        card = by_key[share_key]
        document = card["document"]
        estimate = _movement_estimate_payload(
            document,
            card["doc_data_rows"],
            count_unit=card["doc_count_unit"],
            kind_label=card["title"],
        )
        if wants_estimate:
            return JsonResponse(estimate)
        if wants_download:
            pdf_bytes = build_stock_report_pdf(**document["pdf_params"])
            return _stock_report_pdf_response(
                filename=document["filename"], pdf_bytes=pdf_bytes
            )
        return render(
            request,
            "items/movement_report_print.html",
            {
                "document": document,
                "tables": _movement_print_tables(document),
                "paper": paper,
                "kicker": "Stock management · Share reports",
                "count_unit": card["count_unit"],
                "title": card["title"],
                "subtitle": (
                    f"{document['shop_label']} · {document['period_label']}"
                ),
                "movement_count": document["item_count"],
                "a4_page_estimate": estimate["a4_page_estimate"],
                "printed_at": document["generated_at"],
                "company_name": document["pdf_params"]["company_name"],
                "company_phone": document["pdf_params"]["company_phone"],
                "company_email": document["pdf_params"]["company_email"],
                "company_location": document["pdf_params"][
                    "company_location"
                ],
                "auto_print": (request.GET.get("auto") or "").strip() == "1",
            },
        )

    report_params = _shelf_share_report_params(
        range_type, selected_shop_ids, filter_context
    )
    active_card = by_key.get(share_key)
    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="share",
        shop_ids=selected_shop_ids,
        report_params=report_params,
        profile=profile,
        share_key=active_card["key"] if active_card else "",
    )
    return render(
        request,
        "items/stock_shelf_share.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "shelf_tab": False,
            "stock_mode": "share",
            "share_kicker": "Item stock · Stock management",
            "back_label": "Item stock report",
            "filter_shops": filter_shops,
            "selected_shop_ids": set(selected_shop_ids),
            "shelf_shop": item_shop,
            "share_reports": [active_card] if active_card else cards,
            "share_key": active_card["key"] if active_card else "",
            "share_page_title": (
                active_card["title"] if active_card else "Share reports"
            ),
            "share_index_url": (
                _item_share_url(request.path, report_params=report_params)
                if active_card
                else ""
            ),
            "share_day_index_url": (
                _item_share_url(
                    request.path,
                    report_params=report_params,
                    share_key="purchases",
                )
                if active_card
                and active_card["key"] == "purchases"
                and _parse_share_day(request.GET.get("day")) is not None
                else ""
            ),
            "back_url": (
                f"{request.path}?mode=report&{urlencode(report_params)}"
            ),
            "report_range_label": {
                "day": "Single day",
                "period": "Period",
                "month": "Month",
                "year": "Year",
            }[range_type],
            **filter_context,
        },
    )


def stock_report(request, profile, meta, module, *, page_mode="report"):
    from employees.models import EmployeeRole, SHOP_ASSIGNABLE_ROLES

    if page_mode not in ("report", "movements", "share"):
        page_mode = "report"

    range_type, day_start, day_end, filter_context = _report_range_bounds(request)

    filter_shops = actionable_shops_for_profile(profile)
    shops_by_id = {shop.pk: shop for shop in filter_shops}
    selected_shop_ids = [
        pk for pk in _parse_id_list(request.GET.getlist("shop_id")) if pk in shops_by_id
    ]
    tracked_shop_ids = {
        shop.pk for shop in filter_shops if _shop_stock_tracking_enabled(shop)
    }
    # Shelf stock tab (tab=shelf): scope the page to shelf-mode shops and use
    # the dedicated shelf report/movements page.
    from employees.module_permissions import employee_may
    from employees.store_stock_views import profile_can_view_shelf_stock

    shelf_tab = (
        profile_can_view_shelf_stock(profile)
        and (request.GET.get("tab") or "").strip().lower() == "shelf"
    )
    if page_mode == "share" and not shelf_tab:
        # Item-scope share reports — the shelf tab has its own surface.
        return _item_share_reports(
            request,
            profile,
            meta,
            module,
            filter_shops=filter_shops,
            selected_shop_ids=selected_shop_ids,
            range_type=range_type,
            day_start=day_start,
            day_end=day_end,
            filter_context=filter_context,
        )
    if shelf_tab:
        shelf_shops = [
            shop for shop in filter_shops if _shop_shelf_mode_enabled(shop)
        ]
        if shelf_shops:
            filter_shops = shelf_shops
            shops_by_id = {shop.pk for shop in filter_shops}
            selected_shop_ids = [
                pk for pk in selected_shop_ids if pk in shops_by_id
            ]
            return _stock_shelf_report(
                request,
                profile,
                meta,
                module,
                page_mode=page_mode,
                filter_shops=filter_shops,
                selected_shop_ids=selected_shop_ids,
                range_type=range_type,
                day_start=day_start,
                day_end=day_end,
                filter_context=filter_context,
                shelf_tab=True,
            )
        shelf_tab = False
    if page_mode == "share":
        # Shelf tab is on but no shelf-mode shop is in scope — nothing to
        # share; land on the plain stock report instead.
        params = request.GET.copy()
        params["mode"] = "report"
        return redirect(f"{request.path}?{params.urlencode()}")
    # A shelf-mode shop reports its shelf list; a shelf-only shop has no
    # catalog stock at all and gets a dedicated shelf report.
    shelf_report_shop = None
    if len(selected_shop_ids) == 1:
        candidate = shops_by_id.get(selected_shop_ids[0])
        if candidate is not None and _shop_shelf_mode_enabled(candidate):
            shelf_report_shop = candidate
    all_shelf_scope = bool(filter_shops) and all(
        _shop_shelf_mode_enabled(shop) and shop.pk not in tracked_shop_ids
        for shop in filter_shops
    )
    # IT support + the company accountant report item stock only — shelf
    # stock has its own tab.
    item_stock_only = profile.role in (
        EmployeeRole.IT_SUPPORT,
        EmployeeRole.COMPANY_ACCOUNTANT,
    )
    if not item_stock_only and (
        (
            shelf_report_shop is not None
            and shelf_report_shop.pk not in tracked_shop_ids
        )
        or (all_shelf_scope and not selected_shop_ids)
    ):
        return _stock_shelf_report(
            request,
            profile,
            meta,
            module,
            page_mode=page_mode,
            filter_shops=filter_shops,
            selected_shop_ids=selected_shop_ids,
            range_type=range_type,
            day_start=day_start,
            day_end=day_end,
            filter_context=filter_context,
        )
    active_shop_ids = [
        pk
        for pk in (selected_shop_ids or [shop.pk for shop in filter_shops])
        if pk in tracked_shop_ids
    ]

    item_mode = (request.GET.get("item_mode") or "all").strip().lower()
    if item_mode not in ("all", "category", "items"):
        item_mode = "all"

    search_q = _normalize_report_search_q(request.GET.get("q"))
    if item_mode != "all":
        search_q = ""

    categories = list(
        Item.objects.order_by("category")
        .values_list("category", flat=True)
        .distinct()
    )
    selected_categories = [
        value.strip()
        for value in request.GET.getlist("category")
        if (value or "").strip() and (value or "").strip() in set(categories)
    ]

    # Lazy item-picker catalog: avoid embedding every item on every page load.
    if (request.GET.get("item_picker") or "").strip() == "1":
        picker_items = list(
            Item.objects.order_by("category", "name").values(
                "id", "name", "category", "is_suspended"
            )
        )
        return JsonResponse({"items": picker_items})

    selected_item_ids_raw = _parse_id_list(request.GET.getlist("item_id"))
    # Incomplete category/item picks fall back to All (the default).
    if item_mode == "category" and not selected_categories:
        item_mode = "all"
    elif item_mode == "items" and not selected_item_ids_raw:
        item_mode = "all"

    is_movements = page_mode == "movements"
    event_filters = (
        _parse_movement_event_filters(request.GET.getlist("event_type"))
        if is_movements
        else frozenset({"all"})
    )
    # Backward-compatible single string for templates/helpers that still expect one value.
    event_filter = (
        "all"
        if _event_filters_are_all(event_filters)
        else (
            _ordered_event_filters(event_filters)[0]
            if len(event_filters) == 1
            else "multi"
        )
    )
    view_by = _parse_stock_view_by(
        request.GET.get("view_by"),
        range_type=range_type,
        page_mode=page_mode,
    )

    # Only load the full catalog when the item picker or POS sale matching needs it.
    need_full_item_catalog = item_mode == "items" or (
        (is_movements or view_by == "timeline")
        and (
            _event_filters_are_all(event_filters) or "sale" in event_filters
        )
        and item_mode == "all"
    )
    if need_full_item_catalog:
        all_items = list(
            Item.objects.order_by("category", "name").only(
                "id", "name", "category", "is_suspended"
            )
        )
        items_by_id = {item.pk: item for item in all_items}
        filter_items_json = json.dumps(
            [
                {
                    "id": item.pk,
                    "name": item.name,
                    "category": item.category,
                    "is_suspended": bool(item.is_suspended),
                }
                for item in all_items
            ]
        )
    else:
        all_items = []
        items_by_id = {}
        filter_items_json = "[]"
        if selected_item_ids_raw:
            selected_only = list(
                Item.objects.filter(pk__in=selected_item_ids_raw)
                .only("id", "name", "category", "is_suspended")
                .order_by("category", "name")
            )
            items_by_id = {item.pk: item for item in selected_only}

    selected_item_ids = [
        pk for pk in selected_item_ids_raw if pk in items_by_id
    ]
    if item_mode == "items" and not selected_item_ids:
        item_mode = "all"

    item_qs = Item.objects.order_by("category", "name")
    if item_mode == "category":
        item_qs = item_qs.filter(category__in=selected_categories)
    elif item_mode == "items":
        item_qs = item_qs.filter(pk__in=selected_item_ids)

    if (
        is_movements
        and view_by != "day"
        and item_mode == "all"
        and not _event_filters_are_all(event_filters)
        and "sale" not in event_filters
    ):
        # Transfer/in/out/return filters don't need the full item list for matching.
        report_items = []
    elif item_mode == "all" and need_full_item_catalog:
        report_items = all_items
    else:
        report_items = list(
            item_qs.only("id", "name", "category", "is_suspended")
        )
    selected_filter_items = [
        items_by_id[pk] for pk in selected_item_ids if pk in items_by_id
    ]

    no_shop_access = (
        profile.role in SHOP_ASSIGNABLE_ROLES and not filter_shops
    )
    shop_ids_for_query = [] if no_shop_access else active_shop_ids

    movement_events = []
    movement_event_groups = []
    units_in = 0
    units_out = 0
    units_request = 0
    units_transfer_in = 0
    units_transfer_out = 0
    units_sale = 0
    units_return = 0
    item_report_rows = []
    item_report_show_item_col = True
    totals = {
        "starting_stock": 0,
        "stock_in": 0,
        "stock_transfer_in": 0,
        "stock_out": 0,
        "stock_transfer_out": 0,
        "stock_sale": 0,
        "stock_return": 0,
        "stock_trade": 0,
        "net_sale": 0,
        "closing_stock": 0,
    }

    is_item_movement_detail = (
        view_by == "timeline"
        and item_mode == "items"
        and len(selected_item_ids) == 1
    )
    # Movements period summary keeps the event-based item table.
    # Daily breakdown (and report period summary) use the stock matrix.
    is_item_movement_summary = (
        is_movements and view_by == "item" and not is_item_movement_detail
    )
    is_daily_report = view_by == "day" and range_type != "day"
    show_timeline = view_by == "timeline"
    show_stock_matrix = (not is_movements and view_by == "item") or is_daily_report
    movement_item_rows = []
    movement_item_totals = {
        "current_stock": 0,
        "event_count": 0,
        "units_in": 0,
        "units_out": 0,
        "units_transfer_in": 0,
        "units_transfer_out": 0,
        "units_sale": 0,
        "units_return": 0,
        "units_trade": 0,
        "starting_stock": 0,
        "closing_stock": 0,
    }

    timeline_page = 1
    timeline_page_size = 100
    timeline_total_groups = 0
    timeline_total_pages = 1
    timeline_prev_url = ""
    timeline_next_url = ""
    timeline_current_stock = 0
    report_page = 1
    report_page_size = 50
    report_total_groups = 0
    report_total_pages = 1
    report_prev_url = ""
    report_next_url = ""

    if show_timeline or is_item_movement_summary:
        (
            movement_events,
            units_in,
            units_out,
            units_request,
            units_sale,
        ) = _build_movement_timeline(
            shop_ids=shop_ids_for_query,
            day_start=day_start,
            day_end=day_end,
            item_mode=item_mode,
            selected_categories=selected_categories,
            selected_item_ids=selected_item_ids,
            report_items=report_items,
            event_filter=event_filters,
        )
        unfiltered_movement_events = movement_events
        if not _event_filters_are_all(event_filters):
            movement_events = _filter_movement_events(movement_events, event_filters)
        if show_timeline:
            movement_events = _filter_timeline_display_events(movement_events)
            if search_q:
                movement_events = _filter_movement_events_by_search(
                    movement_events, search_q
                )
            movement_event_groups = _group_timeline_events_by_receipt(
                movement_events
            )
        elif is_item_movement_summary:
            movement_events = _filter_item_summary_movement_events(movement_events)
            if search_q:
                movement_events = _filter_movement_events_by_search(
                    movement_events, search_q
                )
        (
            units_in,
            units_out,
            units_request,
            units_sale,
            units_transfer_in,
            units_transfer_out,
            units_return,
        ) = _summarize_movement_events(movement_events)
        if show_timeline:
            # Live on-hand total for items that appear in this timeline.
            from django.db.models import Sum

            timeline_item_ids = {
                event.get("item_id")
                for event in movement_events
                if event.get("item_id")
            }
            if is_item_movement_detail and selected_item_ids:
                timeline_item_ids = set(selected_item_ids)
            elif not timeline_item_ids:
                # Resolve catalog ids when events only carry item names (e.g. POS).
                names = {
                    (event.get("item_name") or "").strip().lower()
                    for event in movement_events
                    if (event.get("item_name") or "").strip()
                }
                if names:
                    timeline_item_ids = {
                        item.pk
                        for item in Item.objects.only("id", "name")
                        if (item.name or "").strip().lower() in names
                    }
            if timeline_item_ids and shop_ids_for_query:
                # Usable on-hand only — suspended items' leftover stock is
                # ended and lives on the Suspended items page instead.
                stock_total = (
                    ShopStock.objects.filter(
                        shop_id__in=shop_ids_for_query,
                        item_id__in=list(timeline_item_ids),
                        item__is_suspended=False,
                    ).aggregate(total=Sum("quantity"))["total"]
                    or 0
                )
                try:
                    as_float = float(stock_total)
                    timeline_current_stock = (
                        int(as_float)
                        if as_float.is_integer()
                        else round(as_float, 3)
                    )
                except (TypeError, ValueError):
                    timeline_current_stock = stock_total
        if is_item_movement_summary:
            # TYPE=All: include idle stock items across shops (the report
            # tab hides them; the summary keeps the current-stock board).
            # Specific type filters: only items with matching transactions.
            show_all_items = _event_filters_are_all(event_filters)
            extra_items = None
            if show_all_items and len(shop_ids_for_query) > 1:
                extra_items = (
                    report_items if item_mode != "all" else (all_items or report_items)
                )
            balance_events = None
            if not show_all_items:
                # Start/close/day balances stay true under a type filter —
                # chain them off the unfiltered event set.
                balance_events = _filter_item_summary_movement_events(
                    unfiltered_movement_events
                )
                if search_q:
                    balance_events = _filter_movement_events_by_search(
                        balance_events, search_q
                    )
            movement_item_rows = _group_movement_events_by_item(
                movement_events,
                shop_ids_for_query,
                shops_by_id=shops_by_id,
                extra_items=extra_items,
                require_events=not show_all_items,
                day_start=day_start,
                day_end=day_end,
                stock_at_bounds_item_shop=(
                    lambda ids, sids: _shop_stock_at_bounds(
                        ids, sids, day_start, day_end
                    )
                ),
                balance_events=balance_events,
            )
            if search_q:
                movement_item_rows = _filter_movement_item_rows_by_search(
                    movement_item_rows, search_q
                )
            for row in movement_item_rows:
                if row.get("is_item_total"):
                    continue
                movement_item_totals["current_stock"] += row["current_stock"]
                movement_item_totals["event_count"] += row["event_count"]
                movement_item_totals["units_in"] += row["units_in"]
                movement_item_totals["units_out"] += row["units_out"]
                movement_item_totals["units_transfer_in"] += row["units_transfer_in"]
                movement_item_totals["units_transfer_out"] += row["units_transfer_out"]
                movement_item_totals["units_sale"] += row["units_sale"]
                movement_item_totals["units_return"] += row["units_return"]
                movement_item_totals["units_trade"] += row.get("units_trade", 0)
                movement_item_totals["starting_stock"] += (
                    row.get("starting_stock") or 0
                )
                movement_item_totals["closing_stock"] += (
                    row.get("closing_stock") or 0
                )

        # Paginate timeline HTML only (PDF download keeps the full set).
        is_download = (request.GET.get("download") or "").strip() == "1"
        if show_timeline and movement_event_groups and not is_download:
            try:
                timeline_page = max(1, int(request.GET.get("page") or 1))
            except (TypeError, ValueError):
                timeline_page = 1
            timeline_total_groups = len(movement_event_groups)
            timeline_total_pages = max(
                1,
                (timeline_total_groups + timeline_page_size - 1)
                // timeline_page_size,
            )
            if timeline_page > timeline_total_pages:
                timeline_page = timeline_total_pages
            start = (timeline_page - 1) * timeline_page_size
            movement_event_groups = movement_event_groups[
                start : start + timeline_page_size
            ]
            timeline_prev_url, timeline_next_url = _report_page_urls(
                request, timeline_page, timeline_total_pages
            )
    elif show_stock_matrix:
        items_for_report = report_items
        if search_q:
            items_for_report = _filter_items_by_search(report_items, search_q)
        if is_daily_report:
            item_report_rows = _build_item_report_daily_rows(
                items_for_report,
                shop_ids_for_query,
                day_start,
                day_end,
            )
        else:
            item_report_rows = _build_item_report_rows(
                items_for_report,
                shop_ids_for_query,
                day_start,
                day_end,
                shops_by_id=shops_by_id,
            )
        for row in item_report_rows:
            if row.get("is_item_total"):
                continue
            if is_daily_report:
                # Start/Close are chained per day — sum only movement columns.
                totals["stock_in"] += row["stock_in"]
                totals["stock_transfer_in"] += row["stock_transfer_in"]
                totals["stock_out"] += row["stock_out"]
                totals["stock_transfer_out"] += row["stock_transfer_out"]
                totals["stock_sale"] += row["stock_sale"]
                totals["stock_return"] += row["stock_return"]
                totals["stock_trade"] += row["stock_trade"]
                totals["net_sale"] += row["net_sale"]
            else:
                totals["starting_stock"] += row["starting_stock"]
                totals["stock_in"] += row["stock_in"]
                totals["stock_transfer_in"] += row["stock_transfer_in"]
                totals["stock_out"] += row["stock_out"]
                totals["stock_transfer_out"] += row["stock_transfer_out"]
                totals["stock_sale"] += row["stock_sale"]
                totals["stock_return"] += row["stock_return"]
                totals["stock_trade"] += row["stock_trade"]
                totals["net_sale"] += row["net_sale"]
                totals["closing_stock"] += row["closing_stock"]
        if is_daily_report and item_report_rows:
            item_ids_in_rows = {
                getattr(row.get("item"), "pk", None)
                for row in item_report_rows
                if not row.get("is_item_total")
            }
            item_report_show_item_col = len(item_ids_in_rows) > 1
            # Single-item daily: show first Start / last Close in the footer.
            if len(item_ids_in_rows) == 1:
                totals["starting_stock"] = item_report_rows[0]["starting_stock"]
                totals["closing_stock"] = item_report_rows[-1]["closing_stock"]
        elif is_daily_report:
            item_report_show_item_col = False
        units_in = totals["stock_in"]
        units_out = totals["stock_out"]
        units_request = totals["stock_transfer_in"] + totals["stock_transfer_out"]
        units_sale = totals["net_sale"]
        units_transfer_in = totals["stock_transfer_in"]
        units_transfer_out = totals["stock_transfer_out"]
        units_return = totals["stock_return"]

        # Paginate the daily report HTML only — the item summary renders
        # flat like the shelf report, and document outputs (print sheet /
        # PDF / page estimate) always keep the full row set.
        from .movement_page import _movement_report_output_flags

        report_paper, report_wants_estimate, is_download = (
            _movement_report_output_flags(request)
        )
        wants_report_output = (
            is_download or bool(report_paper) or report_wants_estimate
        )
        if (
            is_daily_report
            and not wants_report_output
            and item_report_rows
        ):
            try:
                report_page = max(1, int(request.GET.get("page") or 1))
            except (TypeError, ValueError):
                report_page = 1
            group_by_shop = (not is_daily_report) and len(shop_ids_for_query) > 1
            (
                item_report_rows,
                report_total_groups,
                report_total_pages,
                report_page,
            ) = _paginate_item_report_groups(
                item_report_rows,
                report_page,
                report_page_size,
                group_by_shop=group_by_shop,
            )
            report_prev_url, report_next_url = _report_page_urls(
                request, report_page, report_total_pages
            )
        elif item_report_rows:
            if is_daily_report:
                report_total_groups = len(item_report_rows)
            else:
                report_total_groups = len(
                    {
                        getattr(row.get("item"), "pk", None)
                        for row in item_report_rows
                        if not row.get("is_item_total")
                    }
                )

    from employees.workspace import sidebar_for_stock_management, stock_management_url

    report_params = _movements_report_params(
        range_type=range_type,
        filter_context=filter_context,
        item_mode=item_mode,
        event_filter=event_filters,
        view_by=view_by,
        selected_shop_ids=selected_shop_ids,
        selected_categories=selected_categories,
        selected_item_ids=selected_item_ids,
        search_q=search_q,
    )
    movements_back_url = ""
    if is_item_movement_detail:
        back_params = _movements_report_params(
            range_type=range_type,
            filter_context=filter_context,
            item_mode="all",
            event_filter=event_filters,
            view_by="item",
            selected_shop_ids=selected_shop_ids,
            selected_categories=selected_categories,
            selected_item_ids=[],
            search_q=search_q,
        )
        movements_back_url = stock_management_url(
            profile.role, "movements", report_params=back_params
        )
    elif is_item_movement_summary:
        for row in movement_item_rows:
            if not row.get("item_id"):
                row["detail_url"] = ""
                continue
            shop_filter = selected_shop_ids
            if row.get("shop_id") and not row.get("is_item_total"):
                shop_filter = [row["shop_id"]]
            detail_params = _movements_report_params(
                range_type=range_type,
                filter_context=filter_context,
                item_mode="items",
                event_filter=event_filters,
                view_by="timeline",
                selected_shop_ids=shop_filter,
                selected_categories=selected_categories,
                selected_item_ids=[row["item_id"]],
                item_id=row["item_id"],
                search_q="",
            )
            row["detail_url"] = stock_management_url(
                profile.role, "movements", report_params=detail_params
            )

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode=page_mode,
        report_params=report_params,
        profile=profile,
        minimal=True,
    )

    range_labels = {
        "day": "Single day",
        "period": "Period",
        "month": "Month",
        "year": "Year",
    }

    item_report_group_by_shop = (
        (not is_movements)
        and (not is_daily_report)
        and len(shop_ids_for_query) > 1
    )
    movement_item_group_by_shop = (
        is_item_movement_summary and len(shop_ids_for_query) > 1
    )

    # Movement columns gated by company POS settings — mirrors the shelf
    # report's show_* keys (disabled features drop their columns).
    report_col_flags = _stock_report_column_flags()

    # Shelf-style flat report block for the item summary view.
    item_report = None
    if (
        not is_movements
        and not is_daily_report
        and item_report_rows
    ):
        from django.db.models import Sum as _Sum

        flat_rows = [
            row for row in item_report_rows if not row.get("is_item_total")
        ]
        listed_ids = {
            getattr(row.get("item"), "pk", None)
            for row in flat_rows
        } - {None}
        units_on_hand = (
            ShopStock.objects.filter(
                shop_id__in=shop_ids_for_query,
                item_id__in=listed_ids,
                item__is_suspended=False,
            ).aggregate(qty=_Sum("quantity"))["qty"]
            if listed_ids
            else 0
        ) or 0
        item_report = {
            "rows": flat_rows,
            "totals": totals,
            "item_count": len(listed_ids),
            "units_on_hand": units_on_hand,
            "units_in": totals["stock_in"],
            "units_out": totals["stock_out"],
            "units_sold": totals["net_sale"],
            "multi_shop": item_report_group_by_shop,
            "show_transfers": report_col_flags["transfers"],
            "show_trade": report_col_flags["trade"],
            "show_sale": report_col_flags["sale"],
            "show_return": report_col_flags["return"],
            "col_count": (
                5
                + int(item_report_group_by_shop)
                + 2 * int(report_col_flags["transfers"])
                + int(report_col_flags["trade"])
                + int(report_col_flags["sale"])
                + int(report_col_flags["return"])
            ),
        }

    from .movement_page import _movement_report_output_flags

    report_paper, report_wants_estimate, wants_download = (
        _movement_report_output_flags(request)
    )
    if (
        not is_movements
        and not wants_download
        and (report_paper or report_wants_estimate)
    ):
        # a4/80mm/58mm print sheet or the print modal's page-count JSON —
        # same shared document the PDF download uses.
        from shops.services import get_company_profile

        from .movement_page import (
            _movement_estimate_payload,
            _movement_print_tables,
        )

        company = get_company_profile()
        company_name = (getattr(company, "name", None) or "").strip() or "MY-SHOP"
        company_phone = (getattr(company, "phone_number", None) or "").strip()
        company_email = (getattr(company, "email", None) or "").strip()
        company_location = (getattr(company, "location", None) or "").strip()
        logo_path = ""
        if getattr(company, "logo", None):
            try:
                logo_path = company.logo.path
            except Exception:
                logo_path = ""
        if selected_shop_ids:
            shop_label = ", ".join(
                shops_by_id[sid].name
                for sid in selected_shop_ids
                if sid in shops_by_id
            )
        elif len(filter_shops) == 1:
            shop_label = filter_shops[0].name
        else:
            shop_label = "All shops"
        report_kind = _parse_report_kind(request.GET.get("report_kind"))
        document = _stock_report_document(
            page_mode=page_mode,
            filter_context=filter_context,
            is_item_movement_summary=is_item_movement_summary,
            movement_events=movement_events,
            movement_item_rows=movement_item_rows,
            movement_item_group_by_shop=movement_item_group_by_shop,
            item_report_rows=item_report_rows,
            item_report_group_by_shop=item_report_group_by_shop,
            event_filter=event_filters,
            view_by=view_by,
            report_kind=report_kind,
            day_end=day_end,
            company_name=company_name,
            shop_label=shop_label,
            logo_path=logo_path,
            company_phone=company_phone,
            company_email=company_email,
            company_location=company_location,
            shop_ids=shop_ids_for_query,
        )
        estimate = _movement_estimate_payload(
            document,
            item_report_rows,
            count_unit="item",
            kind_label="Stock report",
        )
        if report_wants_estimate:
            return JsonResponse(estimate)
        return render(
            request,
            "items/movement_report_print.html",
            {
                "document": document,
                "tables": _movement_print_tables(document),
                "paper": report_paper,
                "kicker": "Stock management · Stock report",
                "count_unit": "item",
                "title": "Item stock report",
                "subtitle": (
                    f"{document['shop_label']} · {document['period_label']}"
                ),
                "movement_count": document["item_count"],
                "a4_page_estimate": estimate["a4_page_estimate"],
                "printed_at": document["generated_at"],
                "company_name": company_name,
                "company_phone": company_phone,
                "company_email": company_email,
                "company_location": company_location,
                "auto_print": (request.GET.get("auto") or "").strip() == "1",
            },
        )

    if wants_download:
        from shops.services import get_company_profile

        company = get_company_profile()
        company_name = (getattr(company, "name", None) or "").strip() or "MY-SHOP"
        company_phone = (getattr(company, "phone_number", None) or "").strip()
        company_email = (getattr(company, "email", None) or "").strip()
        company_location = (getattr(company, "location", None) or "").strip()
        logo_path = ""
        if getattr(company, "logo", None):
            try:
                logo_path = company.logo.path
            except Exception:
                logo_path = ""
        if selected_shop_ids:
            shop_label = ", ".join(
                shops_by_id[sid].name
                for sid in selected_shop_ids
                if sid in shops_by_id
            )
        elif len(filter_shops) == 1:
            shop_label = filter_shops[0].name
        else:
            shop_label = "All shops"
        report_kind = _parse_report_kind(request.GET.get("report_kind"))
        return _stock_report_download(
            page_mode=page_mode,
            filter_context=filter_context,
            is_item_movement_summary=is_item_movement_summary,
            movement_events=movement_events,
            movement_item_rows=movement_item_rows,
            movement_item_group_by_shop=movement_item_group_by_shop,
            item_report_rows=item_report_rows,
            item_report_group_by_shop=item_report_group_by_shop,
            event_filter=event_filters,
            view_by=view_by,
            report_kind=report_kind,
            day_end=day_end,
            company_name=company_name,
            shop_label=shop_label,
            logo_path=logo_path,
            company_phone=company_phone,
            company_email=company_email,
            company_location=company_location,
            shop_ids=shop_ids_for_query,
        )

    event_filter_options = [
        {"value": key, "label": MOVEMENT_EVENT_FILTER_LABELS[key]}
        for key in MOVEMENT_EVENT_TYPE_ORDER
    ]
    selected_event_types = set(_ordered_event_filters(event_filters))
    if "all" in selected_event_types:
        selected_event_types = set()
    event_filter_label = _movement_event_filter_label(event_filters)

    return render(
        request,
        "items/stock_report.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "stock_mode": page_mode,
            "is_movements_page": is_movements,
            "movement_events": movement_events,
            "movement_event_groups": movement_event_groups,
            "item_report_rows": item_report_rows,
            "item_report": item_report,
            "report_col_flags": report_col_flags,
            "item_report_totals": totals,
            "item_report_group_by_shop": item_report_group_by_shop,
            "item_report_show_item_col": item_report_show_item_col,
            "is_daily_report": is_daily_report,
            "share_reports_url": (
                _item_share_url(
                    request.path,
                    report_params=_shelf_share_report_params(
                        range_type, selected_shop_ids, filter_context
                    ),
                )
                if not is_movements
                else ""
            ),
            "receipts_print_modal": not is_movements,
            "receipts_print_url": request.path,
            "receipts_print_title": "Print stock report",
            "receipts_print_lead": (
                "Uses the filters on this page — pick a paper size, "
                "then print or download the A4 PDF."
            ),
            "movement_item_group_by_shop": movement_item_group_by_shop,
            "movement_count": len(movement_events),
            "item_count": len(item_report_rows),
            "units_in": units_in,
            "units_out": units_out,
            "units_request": units_request,
            "units_transfer_in": units_transfer_in,
            "units_transfer_out": units_transfer_out,
            "units_sale": units_sale,
            "units_return": units_return,
            "report_range_label": range_labels[range_type],
            "filter_shops": filter_shops,
            "selected_shop_ids": set(selected_shop_ids),
            "item_mode": item_mode,
            "categories": categories,
            "selected_categories": set(selected_categories),
            "filter_items_json": filter_items_json,
            "item_picker_url": (
                f"{request.path}?mode={page_mode}&item_picker=1"
                if is_movements or page_mode == "report"
                else ""
            ),
            "selected_filter_items": selected_filter_items,
            "selected_item_ids": set(selected_item_ids),
            "search_q": search_q,
            "event_filter": event_filter,
            "event_filters": event_filters,
            "event_filter_options": event_filter_options,
            "selected_event_types": selected_event_types,
            "event_filter_label": event_filter_label,
            "view_by": view_by,
            "report_kind": _parse_report_kind(request.GET.get("report_kind")),
            "timeline_page": timeline_page,
            "timeline_page_size": timeline_page_size,
            "timeline_total_groups": timeline_total_groups,
            "timeline_total_pages": timeline_total_pages,
            "timeline_prev_url": timeline_prev_url,
            "timeline_next_url": timeline_next_url,
            "timeline_current_stock": timeline_current_stock,
            "report_page": report_page,
            "report_page_size": report_page_size,
            "report_total_groups": report_total_groups,
            "report_total_pages": report_total_pages,
            "report_prev_url": report_prev_url,
            "report_next_url": report_next_url,
            "is_item_movement_summary": is_item_movement_summary,
            "is_item_movement_detail": is_item_movement_detail,
            "shelf_report_shop": shelf_report_shop,
            "shelf_report": (
                _build_shelf_report(
                    [shelf_report_shop],
                    day_start=day_start,
                    day_end=day_end,
                    type_filter=(
                        request.GET.get("shelf_type") or ""
                    ).strip().lower(),
                )
                if shelf_report_shop is not None
                else None
            ),
            "movement_item_rows": movement_item_rows,
            "movement_item_count": len(movement_item_rows),
            "movement_item_totals": movement_item_totals,
            "detail_item": (
                items_by_id.get(selected_item_ids[0])
                if is_item_movement_detail
                else None
            ),
            "movements_back_url": movements_back_url,
            **filter_context,
        },
    )


def stock_low_stock_settings(request, profile, meta, module):
    """Per-item low stock notification thresholds."""
    from employees.module_permissions import employee_may
    from employees.workspace import sidebar_for_stock_management, stock_management_url

    from .models import Item

    if _stock_kind_param(request) == "shelf":
        return shelf_low_stock_page(request, profile, meta, module)

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="low-stock",
        profile=profile,
    )
    can_edit = employee_may(profile, "stock-management", "low-stock")
    wants_json = (
        "application/json" in (request.headers.get("Accept") or "").lower()
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or (request.POST.get("ajax") or "") == "1"
    )

    if request.method == "POST":
        if not can_edit:
            if wants_json:
                return JsonResponse(
                    {"ok": False, "error": "You cannot change low stock settings."},
                    status=403,
                )
            messages.error(request, "You cannot change low stock settings.")
            return redirect(stock_management_url(profile.role, "low-stock"))

        action = (request.POST.get("action") or "").strip()
        shops = actionable_shops_for_profile(profile)
        shops_by_id = {shop.pk: shop for shop in shops}

        def _load_item():
            try:
                parsed_id = int((request.POST.get("item_id") or "").strip())
            except (TypeError, ValueError):
                parsed_id = 0
            return Item.objects.filter(pk=parsed_id, is_suspended=False).first()

        if action == "save_low_stock":
            item = _load_item()
            if item is None:
                if wants_json:
                    return JsonResponse(
                        {"ok": False, "error": "Item not found."}, status=404
                    )
                messages.error(request, "Item not found.")
                return redirect(stock_management_url(profile.role, "low-stock"))

            if "notify" in request.POST:
                notify = (request.POST.get("notify") or "").strip() in (
                    "1",
                    "true",
                    "True",
                    "on",
                    "yes",
                )
                item.low_stock_notify = notify
                item.save(update_fields=["low_stock_notify", "updated_at"])

            if "threshold" in request.POST:
                try:
                    shop_id = int((request.POST.get("shop_id") or "").strip())
                except (TypeError, ValueError):
                    shop_id = 0
                shop = shops_by_id.get(shop_id)
                if shop is None:
                    if wants_json:
                        return JsonResponse(
                            {"ok": False, "error": "Shop not found."}, status=404
                        )
                    messages.error(request, "Shop not found.")
                    return redirect(stock_management_url(profile.role, "low-stock"))
                raw_threshold = (request.POST.get("threshold") or "").strip()
                if raw_threshold == "":
                    usage = _weekly_usage_avg_by_item_shop([item.pk], [shop.pk])
                    auto = _threshold_from_weekly_avg(
                        usage.get((item.pk, shop.pk), 0)
                    )
                    _set_shop_low_stock_threshold(item, shop, auto, manual=False)
                else:
                    try:
                        threshold = int(raw_threshold)
                    except (TypeError, ValueError):
                        if wants_json:
                            return JsonResponse(
                                {
                                    "ok": False,
                                    "error": "Threshold must be a whole number.",
                                },
                                status=400,
                            )
                        messages.error(request, "Threshold must be a whole number.")
                        return redirect(
                            stock_management_url(profile.role, "low-stock")
                        )
                    if threshold < 0:
                        threshold = 0
                    _set_shop_low_stock_threshold(item, shop, threshold, manual=True)

            if wants_json:
                return JsonResponse(_low_stock_json(item, shops, include_usage=True))
            messages.success(request, f"Low stock settings saved for {item.name}.")
            return redirect(stock_management_url(profile.role, "low-stock"))

        if action == "sync_low_stock":
            raw_item_id = (request.POST.get("item_id") or "").strip()
            if raw_item_id:
                item = _load_item()
                if item is None:
                    if wants_json:
                        return JsonResponse(
                            {"ok": False, "error": "Item not found."}, status=404
                        )
                    messages.error(request, "Item not found.")
                    return redirect(stock_management_url(profile.role, "low-stock"))
                items = [item]
            else:
                items = list(
                    Item.objects.filter(is_suspended=False)
                    .only(*LOW_STOCK_ITEM_ONLY)
                    .order_by("category", "name")
                )
            _sync_shop_thresholds_from_usage(items, shops)
            if wants_json:
                rows, _, _ = _build_low_stock_rows(items, shops)
                return JsonResponse(
                    {
                        "ok": True,
                        "synced": len(items),
                        "items": _low_stock_payloads_from_rows(rows),
                    }
                )
            if len(items) == 1:
                messages.success(
                    request,
                    f"Alert at set from average for {items[0].name}.",
                )
            else:
                messages.success(
                    request,
                    f"Alert at set from average for {len(items)} items.",
                )
            return redirect(stock_management_url(profile.role, "low-stock"))

        if action == "notify_all_low_stock":
            from django.utils import timezone

            notify = (request.POST.get("notify") or "1").strip() in (
                "1",
                "true",
                "True",
                "on",
                "yes",
            )
            updated = Item.objects.filter(is_suspended=False).update(
                low_stock_notify=notify,
                updated_at=timezone.now(),
            )
            if wants_json:
                return JsonResponse(
                    {"ok": True, "notify": notify, "updated": updated}
                )
            messages.success(
                request,
                "Alerts turned on for all items."
                if notify
                else "Alerts turned off for all items.",
            )
            return redirect(stock_management_url(profile.role, "low-stock"))

        if wants_json:
            return JsonResponse({"ok": False, "error": "Unknown action."}, status=400)
        messages.error(request, "Unknown action.")
        return redirect(stock_management_url(profile.role, "low-stock"))

    allocated_shops = actionable_shops_for_profile(profile)
    items = list(
        Item.objects.filter(is_suspended=False)
        .only(*LOW_STOCK_ITEM_ONLY)
        .order_by("category", "name")
    )
    low_stock_items, notify_count, group_by_shop = _build_low_stock_rows(
        items, allocated_shops
    )

    return render(
        request,
        "items/stock_low_stock_settings.html",
        {
            "page_meta": meta,
            "page_module": module,
            "page_sidebar": page_sidebar,
            "stock_mode": "low-stock",
            "can_edit_low_stock": can_edit,
            "low_stock_items": low_stock_items,
            "low_stock_item_count": len(items),
            "low_stock_notify_count": notify_count,
            "low_stock_group_by_shop": group_by_shop,
            "low_stock_usage_weeks": LOW_STOCK_USAGE_WEEKS,
            "stock_settings_url": stock_management_url(profile.role, "settings"),
        },
    )


def stock_sale_tracking(request, profile, meta, module):
    """Per-item toggle for enforcing stock when sold on the shop page.

    Off items still deduct on every sale (silently, never blocking); on adds
    the insufficient-stock check at the till.
    """
    from employees.module_permissions import employee_may
    from employees.workspace import sidebar_for_stock_management, stock_management_url
    from django.utils import timezone

    from .models import Item

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="sale-tracking",
        profile=profile,
    )
    can_edit = employee_may(profile, "stock-management", "sale-tracking")
    wants_json = (
        "application/json" in (request.headers.get("Accept") or "").lower()
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or (request.POST.get("ajax") or "") == "1"
    )
    page_url = stock_management_url(profile.role, "sale-tracking")

    if request.method == "POST":
        if not can_edit:
            if wants_json:
                return JsonResponse(
                    {"ok": False, "error": "You cannot change stock tracking."},
                    status=403,
                )
            messages.error(request, "You cannot change stock tracking.")
            return redirect(page_url)

        action = (request.POST.get("action") or "").strip()

        def _truthy(raw):
            return (raw or "").strip() in ("1", "true", "True", "on", "yes")

        if action == "toggle_sale_tracking":
            try:
                item_id = int((request.POST.get("item_id") or "").strip())
            except (TypeError, ValueError):
                item_id = 0
            item = Item.objects.filter(pk=item_id, is_suspended=False).first()
            if item is None:
                if wants_json:
                    return JsonResponse(
                        {"ok": False, "error": "Item not found."}, status=404
                    )
                messages.error(request, "Item not found.")
                return redirect(page_url)
            enabled = _truthy(request.POST.get("enabled"))
            item.deduct_stock_on_sale = enabled
            item.stock_count_enabled = enabled
            item.sale_tracking_custom = True
            item.save(
                update_fields=[
                    "deduct_stock_on_sale",
                    "stock_count_enabled",
                    "sale_tracking_custom",
                    "updated_at",
                ]
            )
            backfilled = {"lines": 0}
            if enabled:
                from .services import backfill_item_sale_stock

                backfilled = backfill_item_sale_stock(item, actor=profile)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "item_id": item.pk,
                        "deduct_stock_on_sale": item.deduct_stock_on_sale,
                        "stock_count_enabled": item.stock_count_enabled,
                        "backfilled_lines": backfilled["lines"],
                    }
                )
            message = f"Stock tracking saved for {item.name}."
            if backfilled["lines"]:
                message += (
                    f" {backfilled['lines']} past receipt line(s) "
                    "reconciled into stock."
                )
            messages.success(request, message)
            return redirect(page_url)

        if action == "track_all_sale_stock":
            enabled = _truthy(request.POST.get("enabled") or "1")
            backfill_ids = (
                list(
                    Item.objects.filter(
                        is_suspended=False, deduct_stock_on_sale=False
                    ).values_list("id", flat=True)
                )
                if enabled
                else []
            )
            updated = Item.objects.filter(is_suspended=False).update(
                deduct_stock_on_sale=enabled,
                stock_count_enabled=enabled,
                sale_tracking_custom=True,
                updated_at=timezone.now(),
            )
            backfilled_lines = 0
            if backfill_ids:
                from .services import backfill_item_sale_stock

                for item in Item.objects.filter(pk__in=backfill_ids):
                    backfilled_lines += backfill_item_sale_stock(
                        item, actor=profile
                    )["lines"]
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "enabled": enabled,
                        "updated": updated,
                        "backfilled_lines": backfilled_lines,
                    }
                )
            message = (
                "Stock tracking turned on for all items."
                if enabled
                else "Stock tracking turned off for all items."
            )
            if backfilled_lines:
                message += (
                    f" {backfilled_lines} past receipt line(s) "
                    "reconciled into stock."
                )
            messages.success(request, message)
            return redirect(page_url)

        if wants_json:
            return JsonResponse({"ok": False, "error": "Unknown action."}, status=400)
        messages.error(request, "Unknown action.")
        return redirect(page_url)

    from .services import sync_sale_tracking_defaults

    # Items never picked by hand auto-follow the company stock mode — when
    # default stock tracking is enabled they switch on here too.
    sync_sale_tracking_defaults()
    items = list(
        Item.objects.filter(is_suspended=False)
        .only(
            "id",
            "name",
            "category",
            "deduct_stock_on_sale",
            "sale_tracking_custom",
            "track_serial_number",
        )
        .order_by("category", "name")
    )
    tracked_count = sum(1 for item in items if item.deduct_stock_on_sale)

    return render(
        request,
        "items/stock_sale_tracking.html",
        {
            "page_meta": meta,
            "page_module": module,
            "page_sidebar": page_sidebar,
            "stock_mode": "sale-tracking",
            "can_edit_sale_tracking": can_edit,
            "sale_tracking_items": items,
            "sale_tracking_item_count": len(items),
            "sale_tracking_tracked_count": tracked_count,
            "stock_settings_url": stock_management_url(profile.role, "settings"),
        },
    )


def stock_take_page(request, profile, meta, module):
    """Create stock takes and compare shop counts against system qty."""
    from datetime import datetime

    from django.utils import timezone
    from django.utils.dateparse import parse_datetime
    from employees.module_permissions import employee_may
    from employees.workspace import sidebar_for_stock_management, stock_management_url
    from shops.services import category_form_token

    from items.models import StockTake, StockTakeStatus
    from items.stock_take import (
        build_stock_take_comparison,
        build_stock_take_item_scores,
        build_stock_take_shop_totals,
        close_overdue_stock_takes,
        close_stock_take,
        create_stock_take,
        reopen_stock_take,
        update_stock_take,
    )

    if _stock_kind_param(request) == "shelf":
        return shelf_stock_take_page(request, profile, meta, module)

    close_overdue_stock_takes()

    score_view = (
        (request.GET.get("view") or "").strip().lower() == "scores"
        and not (request.GET.get("take_id") or "").strip()
    )
    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="stock-take-scores" if score_view else "stock-take",
        profile=profile,
    )
    can_edit = employee_may(profile, "stock-management", "stock-take")
    list_url = stock_management_url(profile.role, "stock-take")

    def _detail_url(take_id):
        return f"{list_url}&take_id={int(take_id)}"

    if request.method == "POST":
        if not can_edit:
            messages.error(request, "You cannot manage stock takes.")
            return redirect(list_url)

        action = (request.POST.get("action") or "").strip()
        if action == "create_stock_take":
            raw_deadline = (request.POST.get("deadline") or "").strip()
            deadline = parse_datetime(raw_deadline.replace("T", " ", 1))
            if deadline is None and raw_deadline:
                try:
                    deadline = datetime.strptime(raw_deadline, "%Y-%m-%dT%H:%M")
                except ValueError:
                    deadline = None
            try:
                take = create_stock_take(
                    profile=profile,
                    scope_mode=request.POST.get("scope_mode"),
                    categories=request.POST.getlist("categories"),
                    item_ids=request.POST.getlist("item_ids"),
                    shop_ids=request.POST.getlist("shop_ids"),
                    deadline=deadline,
                    note=request.POST.get("note") or "",
                )
            except ValidationError as exc:
                message = (
                    exc.messages[0] if getattr(exc, "messages", None) else str(exc)
                )
                messages.error(request, message)
                return redirect(list_url)
            messages.success(
                request,
                "Stock take opened. Selected stock numbers stay hidden for each shop until that shop submits.",
            )
            return redirect(_detail_url(take.pk))

        if action == "update_stock_take":
            try:
                take_id = int(request.POST.get("take_id") or 0)
            except (TypeError, ValueError):
                take_id = 0
            take = StockTake.objects.filter(pk=take_id).first()
            if not take:
                messages.error(request, "Stock take not found.")
                return redirect(list_url)
            raw_deadline = (request.POST.get("deadline") or "").strip()
            deadline = parse_datetime(raw_deadline.replace("T", " ", 1))
            if deadline is None and raw_deadline:
                try:
                    deadline = datetime.strptime(raw_deadline, "%Y-%m-%dT%H:%M")
                except ValueError:
                    deadline = None
            try:
                update_stock_take(
                    take=take,
                    scope_mode=request.POST.get("scope_mode"),
                    categories=request.POST.getlist("categories"),
                    item_ids=request.POST.getlist("item_ids"),
                    shop_ids=request.POST.getlist("shop_ids"),
                    deadline=deadline,
                    note=request.POST.get("note") or "",
                )
            except ValidationError as exc:
                message = (
                    exc.messages[0] if getattr(exc, "messages", None) else str(exc)
                )
                messages.error(request, message)
                return redirect(_detail_url(take.pk))
            messages.success(
                request,
                "Stock take updated. Unchecked shops and items were removed.",
            )
            return redirect(_detail_url(take.pk))

        if action == "close_stock_take":
            try:
                take_id = int(request.POST.get("take_id") or 0)
            except (TypeError, ValueError):
                take_id = 0
            take = StockTake.objects.filter(pk=take_id).first()
            if not take:
                messages.error(request, "Stock take not found.")
                return redirect(list_url)
            close_stock_take(take=take, profile=profile)
            messages.success(
                request,
                "Stock take closed. Any remaining hidden stock numbers are visible again.",
            )
            return redirect(_detail_url(take.pk))

        if action == "reopen_stock_take":
            try:
                take_id = int(request.POST.get("take_id") or 0)
            except (TypeError, ValueError):
                take_id = 0
            take = StockTake.objects.filter(pk=take_id).first()
            if not take:
                messages.error(request, "Stock take not found.")
                return redirect(list_url)
            raw_deadline = (request.POST.get("deadline") or "").strip()
            deadline = parse_datetime(raw_deadline.replace("T", " ", 1))
            if deadline is None and raw_deadline:
                try:
                    deadline = datetime.strptime(raw_deadline, "%Y-%m-%dT%H:%M")
                except ValueError:
                    deadline = None
            try:
                reopen_stock_take(take=take, deadline=deadline)
            except ValidationError as exc:
                message = (
                    exc.messages[0] if getattr(exc, "messages", None) else str(exc)
                )
                messages.error(request, message)
                return redirect(_detail_url(take.pk))
            messages.success(
                request,
                "Stock take reopened. Pending shops' stock numbers are hidden again until the deadline.",
            )
            return redirect(_detail_url(take.pk))

        messages.error(request, "Unknown action.")
        return redirect(list_url)

    try:
        take_id = int(request.GET.get("take_id") or 0)
    except (TypeError, ValueError):
        take_id = 0

    selected_take = None
    comparison = None
    edit_shop_ids = set()
    edit_category_values = set()
    edit_item_ids = set()
    edit_deadline_value = ""
    if take_id:
        selected_take = (
            StockTake.objects.filter(pk=take_id)
            .select_related("created_by", "created_by__user", "closed_by", "closed_by__user")
            .prefetch_related("assignments")
            .first()
        )
        if selected_take:
            comparison = build_stock_take_comparison(selected_take)
            edit_shop_ids = {row.shop_id for row in selected_take.assignments.all()}
            edit_category_values = {
                category_form_token(name) for name in (selected_take.categories or [])
            }
            for raw in selected_take.item_ids or []:
                try:
                    edit_item_ids.add(int(raw))
                except (TypeError, ValueError):
                    continue
            if selected_take.deadline:
                edit_deadline_value = timezone.localtime(selected_take.deadline).strftime(
                    "%Y-%m-%dT%H:%M"
                )

    # Leaderboard + list default to the current month when no range is chosen.
    range_get = request.GET.copy()
    if not (range_get.get("range") or "").strip():
        range_get["range"] = "month"
    request.GET = range_get
    range_type, range_start, range_end, filter_context = _report_range_bounds(request)
    range_labels = {
        "day": "Day",
        "period": "Period",
        "month": "Month",
        "year": "Year",
    }

    takes_qs = (
        StockTake.objects.select_related("created_by", "created_by__user")
        .prefetch_related("assignments")
        .filter(created_at__gte=range_start, created_at__lt=range_end)
        .order_by("-created_at", "-id")
    )
    takes = list(takes_qs[:40])
    for take in takes:
        assignments = list(take.assignments.all())
        take.shop_count = len(assignments)
        take.submitted_count = sum(1 for row in assignments if row.status == "submitted")
        take.detail_url = _detail_url(take.pk)

    shops = actionable_shops_for_profile(profile)
    if selected_take and edit_shop_ids:
        known_ids = {shop.pk for shop in shops}
        missing_ids = edit_shop_ids - known_ids
        if missing_ids:
            from shops.models import Shop

            shops = list(shops) + list(
                Shop.objects.filter(pk__in=missing_ids).order_by("name")
            )
            shops.sort(key=lambda row: ((row.name or "").lower(), row.pk))
    shop_totals = build_stock_take_shop_totals(
        start=range_start,
        end=range_end,
        shop_ids=[shop.pk for shop in shops] or None,
    )
    item_scores = (
        build_stock_take_item_scores(
            start=range_start,
            end=range_end,
            shop_ids=[shop.pk for shop in shops] or None,
        )
        if score_view
        else None
    )
    categories = [
        {"value": category_form_token(name), "label": name or "Uncategorised"}
        for name in Item.objects.filter(is_suspended=False)
        .order_by("category")
        .values_list("category", flat=True)
        .distinct()
    ]
    items = list(
        Item.objects.filter(is_suspended=False)
        .order_by("category", "name")
        .values("id", "name", "category")
    )
    if selected_take and edit_item_ids:
        known_item_ids = {row["id"] for row in items}
        missing_item_ids = edit_item_ids - known_item_ids
        if missing_item_ids:
            items = items + list(
                Item.objects.filter(pk__in=missing_item_ids)
                .order_by("category", "name")
                .values("id", "name", "category")
            )

    # ?item_ids=… pre-selects items in the create form (score report → initiate).
    init_item_ids = set()
    if not selected_take:
        for raw in request.GET.getlist("item_ids"):
            try:
                init_item_ids.add(int(raw))
            except (TypeError, ValueError):
                continue

    return render(
        request,
        "items/stock_take.html",
        {
            "page_meta": meta,
            "page_module": module,
            "page_sidebar": page_sidebar,
            "stock_mode": "stock-take",
            "can_edit_stock_take": can_edit,
            "stock_take_list_url": list_url,
            "stock_takes": takes,
            "selected_take": selected_take,
            "stock_take_comparison": comparison,
            "stock_take_shops": shops,
            "stock_take_categories": categories,
            "stock_take_items": items,
            "stock_take_edit_shop_ids": edit_shop_ids,
            "stock_take_edit_category_values": edit_category_values,
            "stock_take_edit_item_ids": edit_item_ids,
            "stock_take_init_item_ids": init_item_ids,
            "stock_take_edit_deadline_value": edit_deadline_value,
            "stock_take_shop_totals": shop_totals,
            "stock_take_score_view": score_view,
            "stock_take_item_scores": item_scores,
            "stock_take_scores_url": f"{list_url}&view=scores",
            "StockTakeStatus": StockTakeStatus,
            "report_range": filter_context["report_range"],
            "report_range_label": range_labels.get(range_type, "Month"),
            "report_period_label": filter_context.get("report_period_label") or "",
            "report_date_value": filter_context["report_date_value"],
            "report_date_from": filter_context["report_date_from"],
            "report_date_to": filter_context["report_date_to"],
            "report_month_value": filter_context["report_month_value"],
            "report_year_value": filter_context["report_year_value"],
        },
    )


def _resolve_saved_online_take(request, *, shops, stock_kind):
    """?saved=<pk> → a saved count record the profile's shops may read."""
    from items.models import OnlineStockTakeSavedCount

    raw = (request.GET.get("saved") or "").strip()
    if not raw:
        return None
    try:
        saved_pk = int(raw)
    except (TypeError, ValueError):
        return None
    return (
        OnlineStockTakeSavedCount.objects.filter(
            pk=saved_pk, stock_kind=stock_kind, shop__in=shops
        )
        .select_related("shop")
        .first()
    )


def _online_take_report_response(request, document, *, kind_label, paper,
                                 want_estimate, want_download):
    """Print sheet / A4 estimate JSON / A4 PDF download for a count document."""
    from django.utils import timezone as dj_timezone

    from .movement_page import (
        _movement_estimate_payload,
        _movement_print_tables,
    )

    if document is None:
        message = "Select a shop for this stock count."
        if want_estimate:
            return JsonResponse({"ok": False, "error": message}, status=400)
        return render(
            request,
            "items/movement_report_print.html",
            {
                "document": None,
                "tables": [],
                "paper": paper or "a4",
                "kicker": f"Stock management · {kind_label}",
                "count_unit": "item",
                "title": kind_label,
                "subtitle": message,
                "movement_count": 0,
                "a4_page_estimate": 1,
                "printed_at": dj_timezone.localtime(),
                "company_name": "",
                "auto_print": False,
            },
            status=400,
        )

    if want_estimate:
        return JsonResponse(
            _movement_estimate_payload(
                document,
                document["report_rows"],
                count_unit="item",
                kind_label=kind_label,
            )
        )
    if want_download:
        from items.online_stock_take import build_online_take_count_pdf

        pdf_bytes = build_online_take_count_pdf(document)
        return _stock_report_pdf_response(
            filename=document["filename"], pdf_bytes=pdf_bytes
        )
    estimate = _movement_estimate_payload(
        document,
        document["report_rows"],
        count_unit="item",
        kind_label=kind_label,
    )
    return render(
        request,
        "items/movement_report_print.html",
        {
            "document": document,
            "tables": _movement_print_tables(document),
            "paper": paper or "a4",
            "kicker": f"Stock management · {kind_label}",
            "count_unit": "item",
            "title": kind_label,
            "subtitle": (
                f"{document['shop_label']} · {document['period_label']}"
            ),
            "movement_count": document["item_count"],
            "a4_page_estimate": estimate["a4_page_estimate"],
            "printed_at": document["generated_at"],
            "company_name": document["pdf_params"]["company_name"],
            "company_phone": document["pdf_params"]["company_phone"],
            "company_email": document["pdf_params"]["company_email"],
            "company_location": document["pdf_params"]["company_location"],
            "auto_print": (request.GET.get("auto") or "").strip() == "1",
        },
    )


def _online_take_saved_counts(*, stock_kind, selected_shop, shops):
    """Saved counts for the page list — this shop, else all in-scope shops."""
    from items.online_stock_take import list_saved_online_stock_takes

    return list_saved_online_stock_takes(
        stock_kind=stock_kind,
        shop=selected_shop,
        shops=None if selected_shop is not None else shops,
    )


def online_stock_take_page(request, profile, meta, module):
    """Live physical count vs current stock — separate from company Stock Take."""
    from employees.workspace import sidebar_for_stock_management, stock_management_url
    from items.online_stock_take import (
        build_online_stock_take_catalog,
        build_online_stock_take_sync,
        resolve_online_stock_take_date,
        save_online_stock_take_line,
    )

    stock_kind = _stock_kind_param(request)
    if stock_kind == "shelf":
        return shelf_online_stock_take_page(request, profile, meta, module)
    from employees.models import EmployeeRole

    if (
        stock_kind != "item"
        and profile.role == EmployeeRole.SHOP_STORE_MANAGER
        and _shelf_mode_shops(profile)
    ):
        # Shop store managers count shelf stock — item stock takes are a
        # company-side workflow. ?stock=item still opens the item sheet.
        return shelf_online_stock_take_page(request, profile, meta, module)

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="online-stock-take",
        profile=profile,
    )
    list_url = (
        f"{stock_management_url(profile.role, 'online-stock-take')}&stock=item"
    )
    shops = actionable_shops_for_profile(profile)

    try:
        shop_id = int(request.GET.get("shop_id") or request.POST.get("shop_id") or 0)
    except (TypeError, ValueError):
        shop_id = 0
    selected_shop = next((shop for shop in shops if shop.pk == shop_id), None)
    # No shop filter → the merged all-shops sheet (one column per shop).
    column_shops = [selected_shop] if selected_shop is not None else list(shops)
    count_date = resolve_online_stock_take_date(
        request.POST.get("date") if request.method == "POST" else request.GET.get("date")
    )
    count_date_value = count_date.isoformat()

    if request.method == "POST":
        user = getattr(profile, "user", None)
        label = (
            (getattr(user, "get_full_name", lambda: "")() or "")
            or getattr(user, "username", "")
            or getattr(profile, "employee_id", "")
            or "Employee"
        )
        if (request.POST.get("action") or "").strip() == "save_count":
            from items.online_stock_take import (
                catalog_shop_slice,
                record_online_stock_take_save,
                saved_count_summary,
            )

            # Merged mode saves one OnlineStockTakeSavedCount per shop that
            # has counted lines; a shop filter narrows it to that shop.
            if not column_shops:
                return JsonResponse(
                    {
                        "ok": False,
                        "error": "Select a shop for this online stock take.",
                    },
                    status=400,
                )
            catalog = build_online_stock_take_catalog(
                shops=column_shops, count_date=count_date
            )
            if not int(catalog.get("filled_count") or 0):
                return JsonResponse(
                    {
                        "ok": False,
                        "error": "Count at least one item before saving.",
                    },
                    status=400,
                )
            try:
                saved_rows = []
                for take_shop in column_shops:
                    shop_catalog = catalog_shop_slice(
                        catalog, take_shop.pk
                    )
                    if not int(shop_catalog.get("filled_count") or 0):
                        continue
                    record = record_online_stock_take_save(
                        shop=take_shop,
                        count_date=count_date,
                        stock_kind="item",
                        catalog=shop_catalog,
                        profile=profile,
                        saved_by_label=label,
                    )
                    saved_rows.append(saved_count_summary(record))
            except ValidationError as exc:
                message = (
                    exc.messages[0]
                    if getattr(exc, "messages", None)
                    else str(exc)
                )
                return JsonResponse({"ok": False, "error": message}, status=400)
            return JsonResponse({"ok": True, "saved": saved_rows})
        if not selected_shop:
            return JsonResponse(
                {"ok": False, "error": "Select a shop for this online stock take."},
                status=400,
            )
        try:
            line = save_online_stock_take_line(
                shop=selected_shop,
                item_id=request.POST.get("item_id"),
                qty=request.POST.get("qty"),
                count_date=count_date,
                profile=profile,
                updated_by_label=label,
            )
        except ValidationError as exc:
            message = (
                exc.messages[0] if getattr(exc, "messages", None) else str(exc)
            )
            return JsonResponse({"ok": False, "error": message}, status=400)
        return JsonResponse({"ok": True, "line": line})

    # Cross-device live sync poll (JSON).
    if (
        request.headers.get("x-requested-with") == "XMLHttpRequest"
        and request.GET.get("sync") == "1"
    ):
        if not column_shops:
            return JsonResponse(
                {"ok": False, "error": "Select a shop for this online stock take."},
                status=400,
            )
        sync = build_online_stock_take_sync(
            shops=column_shops, count_date=count_date
        )
        return JsonResponse({"ok": True, **sync})

    # Count sheet outputs — ?paper=a4|80|58, ?estimate=1, ?download=1
    # (live count for the shop set/day, or ?saved=<id> snapshot).
    from .movement_page import _movement_report_output_flags
    from items.online_stock_take import build_online_take_count_document

    paper, wants_estimate, wants_download = _movement_report_output_flags(
        request
    )
    if paper or wants_estimate or wants_download:
        saved_record = _resolve_saved_online_take(
            request, shops=shops, stock_kind="item"
        )
        if saved_record is not None:
            document = build_online_take_count_document(
                kind_label="Stock count",
                filename_prefix="stock-count",
                saved=saved_record,
            )
        elif column_shops:
            document = build_online_take_count_document(
                kind_label="Stock count",
                filename_prefix="stock-count",
                shop=selected_shop,
                shops=None if selected_shop is not None else column_shops,
                count_date=count_date,
                catalog=build_online_stock_take_catalog(
                    shops=column_shops, count_date=count_date
                ),
            )
        else:
            document = None
        return _online_take_report_response(
            request,
            document,
            kind_label="Stock count",
            paper=paper,
            want_estimate=wants_estimate,
            want_download=wants_download,
        )

    catalog = build_online_stock_take_catalog(
        shops=column_shops, count_date=count_date
    )
    sync_meta = (
        build_online_stock_take_sync(shops=column_shops, count_date=count_date)
        if column_shops
        else {"revision": "0:"}
    )

    return render(
        request,
        "items/online_stock_take.html",
        {
            "page_meta": meta,
            "page_module": module,
            "page_sidebar": page_sidebar,
            "stock_mode": "online-stock-take",
            "online_stock_take_url": list_url,
            "online_shops": shops,
            "online_column_shops": column_shops,
            "online_merged": selected_shop is None,
            "selected_shop": selected_shop,
            "online_count_date": count_date,
            "online_count_date_value": count_date_value,
            "online_catalog": catalog,
            "online_sync_revision": sync_meta.get("revision") or "0:",
            "online_saved_counts": _online_take_saved_counts(
                stock_kind="item",
                selected_shop=selected_shop,
                shops=shops,
            ),
            "online_kind_tabs": _online_take_kind_tabs(
                profile,
                active="item",
                selected_shop=selected_shop,
                count_date_value=count_date_value,
            ),
            "receipts_print_modal": bool(column_shops),
            "receipts_print_url": request.path,
            "receipts_print_title": "Print stock count",
            "receipts_print_lead": (
                "Prints the day's counted items with variance per shop — "
                "pick a paper size, then print or download the A4 PDF."
            ),
        },
    )


def _stock_kind_param(request) -> str:
    kind = (
        request.GET.get("stock") or request.POST.get("stock") or ""
    ).strip().lower()
    return kind if kind in ("item", "shelf") else ""


def _online_take_kind_tabs(
    profile, *, active, selected_shop, count_date_value
):
    """Items / Shelf items switcher for the online stock take page.

    Only offered when the profile has at least one shelf-mode shop in scope —
    item-only profiles keep the plain single-kind sheet.
    """
    if not _shelf_mode_shops(profile):
        return []
    from employees.workspace import stock_management_url

    base = stock_management_url(profile.role, "online-stock-take")
    extra = f"&date={count_date_value}"
    if selected_shop is not None:
        extra += f"&shop_id={selected_shop.pk}"
    return [
        {
            "label": "Items",
            "icon": "package",
            "url": f"{base}&stock=item{extra}",
            "active": active == "item",
        },
        {
            "label": "Shelf items",
            "icon": "layers",
            "url": f"{base}&stock=shelf{extra}",
            "active": active == "shelf",
        },
    ]


def _shelf_mode_shops(profile) -> list:
    """Allocated shops that track shelf stock."""
    return [
        shop
        for shop in actionable_shops_for_profile(profile)
        if _shop_shelf_mode_enabled(shop)
    ]


def shelf_low_stock_page(request, profile, meta, module):
    """Shelf item low-stock alert thresholds (low-stock?stock=shelf)."""
    from employees.module_permissions import employee_may
    from employees.workspace import sidebar_for_stock_management, stock_management_url

    from items.shelf_stock_take import (
        build_shelf_low_stock_groups,
        save_shelf_low_stock_threshold,
    )

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="low-stock",
        profile=profile,
        settings_stock="shelf",
    )
    can_edit = employee_may(profile, "stock-management", "low-stock")
    page_url = f"{stock_management_url(profile.role, 'low-stock')}&stock=shelf"
    shops = _shelf_mode_shops(profile)
    shops_by_id = {shop.pk: shop for shop in shops}

    if request.method == "POST":
        if not can_edit:
            messages.error(request, "You cannot change shelf low stock alerts.")
            return redirect(page_url)
        if (request.POST.get("action") or "").strip() == "save_shelf_low_stock":
            try:
                shop_id = int((request.POST.get("shop_id") or "").strip())
            except (TypeError, ValueError):
                shop_id = 0
            shop = shops_by_id.get(shop_id)
            if shop is None:
                messages.error(request, "Shop not found.")
                return redirect(page_url)
            try:
                item = save_shelf_low_stock_threshold(
                    shop=shop,
                    shelf_item_id=request.POST.get("shelf_item_id"),
                    raw_threshold=request.POST.get("threshold"),
                )
            except ValidationError as exc:
                messages.error(
                    request,
                    exc.messages[0] if getattr(exc, "messages", None) else str(exc),
                )
            else:
                messages.success(request, f"Alert level saved for {item.name}.")
            return redirect(page_url)
        messages.error(request, "Unknown action.")
        return redirect(page_url)

    return render(
        request,
        "items/shelf_low_stock.html",
        {
            "page_meta": meta,
            "page_module": module,
            "page_sidebar": page_sidebar,
            "stock_mode": "low-stock",
            "can_edit_low_stock": can_edit,
            "shelf_low_stock_groups": build_shelf_low_stock_groups(shops),
            "stock_settings_url": (
                f"{stock_management_url(profile.role, 'settings')}&stock=shelf"
            ),
        },
    )


def shelf_stock_take_page(request, profile, meta, module):
    """Shelf stock take: create a count, submit counts, compare, adjust."""
    from employees.module_permissions import employee_may
    from employees.workspace import sidebar_for_stock_management, stock_management_url

    from items.models import ShelfStockTake, StockTakeStatus
    from items.shelf_stock_take import (
        apply_shelf_take_adjustments,
        create_shelf_stock_take,
        shelf_take_rows,
        shelf_take_summary,
        submit_shelf_take_counts,
    )

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="stock-take",
        profile=profile,
        settings_stock="shelf",
    )
    can_edit = employee_may(profile, "stock-management", "stock-take")
    list_url = f"{stock_management_url(profile.role, 'stock-take')}&stock=shelf"
    shops = _shelf_mode_shops(profile)
    shops_by_id = {shop.pk: shop for shop in shops}

    def _detail_url(take_id):
        return f"{list_url}&take_id={int(take_id)}"

    def _load_take(raw):
        try:
            take_id = int(raw)
        except (TypeError, ValueError):
            return None
        return (
            ShelfStockTake.objects.filter(pk=take_id, shop__in=shops)
            .select_related("shop")
            .first()
        )

    if request.method == "POST":
        if not can_edit:
            messages.error(request, "You cannot manage shelf stock takes.")
            return redirect(list_url)
        action = (request.POST.get("action") or "").strip()
        if action == "create_shelf_take":
            try:
                shop_id = int((request.POST.get("shop_id") or "").strip())
            except (TypeError, ValueError):
                shop_id = 0
            shop = shops_by_id.get(shop_id)
            if shop is None:
                messages.error(
                    request, "Choose a shelf shop for this stock take."
                )
                return redirect(list_url)
            take = create_shelf_stock_take(
                shop=shop, profile=profile, note=request.POST.get("note")
            )
            messages.success(
                request,
                f"Shelf stock take #{take.pk} created for {shop.name}.",
            )
            return redirect(_detail_url(take.pk))
        take = _load_take(request.POST.get("take_id"))
        if take is None:
            messages.error(request, "Shelf stock take not found.")
            return redirect(list_url)
        try:
            if action == "submit_shelf_take":
                counts = {}
                for key, value in request.POST.items():
                    if key.startswith("count_"):
                        try:
                            counts[int(key[6:])] = value
                        except (TypeError, ValueError):
                            continue
                submit_shelf_take_counts(
                    take=take, counts=counts, profile=profile
                )
                take.refresh_from_db()
                messages.success(
                    request,
                    "Counts saved — take closed."
                    if take.status == StockTakeStatus.CLOSED
                    else "Counts saved.",
                )
            elif action == "apply_shelf_take":
                moved = apply_shelf_take_adjustments(
                    take=take, profile=profile
                )
                messages.success(
                    request,
                    f"{moved} shelf item{'s' if moved != 1 else ''} adjusted."
                    if moved
                    else "No differences — nothing to adjust.",
                )
            else:
                messages.error(request, "Unknown action.")
        except ValidationError as exc:
            messages.error(
                request,
                exc.messages[0] if getattr(exc, "messages", None) else str(exc),
            )
        return redirect(_detail_url(take.pk))

    selected_take = _load_take(request.GET.get("take_id"))
    takes = [
        {"take": take, **shelf_take_summary(take)}
        for take in ShelfStockTake.objects.filter(shop__in=shops)
        .select_related("shop", "created_by__user")[:20]
    ]

    return render(
        request,
        "items/shelf_stock_take.html",
        {
            "page_meta": meta,
            "page_module": module,
            "page_sidebar": page_sidebar,
            "stock_mode": "stock-take",
            "can_edit_stock_take": can_edit,
            "stock_take_list_url": list_url,
            "shelf_take_shops": shops,
            "shelf_takes": takes,
            "selected_take": selected_take,
            "shelf_take_rows": (
                shelf_take_rows(selected_take) if selected_take else []
            ),
            "StockTakeStatus": StockTakeStatus,
        },
    )


def shelf_online_stock_take_page(request, profile, meta, module):
    """Shelf online stock take — same live count UI, shelf item data."""
    from employees.workspace import sidebar_for_stock_management, stock_management_url
    from items.online_stock_take import resolve_online_stock_take_date
    from items.shelf_stock_take import (
        build_shelf_online_take_catalog,
        build_shelf_online_take_sync,
        save_shelf_online_take_line,
    )

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="online-stock-take",
        profile=profile,
        settings_stock="shelf",
    )
    list_url = (
        f"{stock_management_url(profile.role, 'online-stock-take')}&stock=shelf"
    )
    shops = _shelf_mode_shops(profile)

    try:
        shop_id = int(
            request.GET.get("shop_id") or request.POST.get("shop_id") or 0
        )
    except (TypeError, ValueError):
        shop_id = 0
    selected_shop = next((shop for shop in shops if shop.pk == shop_id), None)
    # No shop filter → merged sheet (shelf items only fill their own column).
    column_shops = [selected_shop] if selected_shop is not None else list(shops)
    count_date = resolve_online_stock_take_date(
        request.POST.get("date")
        if request.method == "POST"
        else request.GET.get("date")
    )
    count_date_value = count_date.isoformat()

    if request.method == "POST":
        user = getattr(profile, "user", None)
        label = (
            (getattr(user, "get_full_name", lambda: "")() or "")
            or getattr(user, "username", "")
            or getattr(profile, "employee_id", "")
            or "Employee"
        )
        if (request.POST.get("action") or "").strip() == "save_count":
            from items.online_stock_take import (
                catalog_shop_slice,
                record_online_stock_take_save,
                saved_count_summary,
            )

            if not column_shops:
                return JsonResponse(
                    {
                        "ok": False,
                        "error": "Select a shop for this shelf stock take.",
                    },
                    status=400,
                )
            catalog = build_shelf_online_take_catalog(
                shops=column_shops, count_date=count_date
            )
            if not int(catalog.get("filled_count") or 0):
                return JsonResponse(
                    {
                        "ok": False,
                        "error": "Count at least one item before saving.",
                    },
                    status=400,
                )
            try:
                saved_rows = []
                for take_shop in column_shops:
                    shop_catalog = catalog_shop_slice(
                        catalog, take_shop.pk
                    )
                    if not int(shop_catalog.get("filled_count") or 0):
                        continue
                    record = record_online_stock_take_save(
                        shop=take_shop,
                        count_date=count_date,
                        stock_kind="shelf",
                        catalog=shop_catalog,
                        profile=profile,
                        saved_by_label=label,
                    )
                    saved_rows.append(saved_count_summary(record))
            except ValidationError as exc:
                message = (
                    exc.messages[0]
                    if getattr(exc, "messages", None)
                    else str(exc)
                )
                return JsonResponse({"ok": False, "error": message}, status=400)
            return JsonResponse({"ok": True, "saved": saved_rows})
        if not selected_shop:
            return JsonResponse(
                {"ok": False, "error": "Select a shop for this shelf stock take."},
                status=400,
            )
        try:
            line = save_shelf_online_take_line(
                shop=selected_shop,
                item_id=request.POST.get("item_id"),
                qty=request.POST.get("qty"),
                count_date=count_date,
                profile=profile,
                updated_by_label=label,
            )
        except ValidationError as exc:
            message = (
                exc.messages[0] if getattr(exc, "messages", None) else str(exc)
            )
            return JsonResponse({"ok": False, "error": message}, status=400)
        return JsonResponse({"ok": True, "line": line})

    # Cross-device live sync poll (JSON).
    if (
        request.headers.get("x-requested-with") == "XMLHttpRequest"
        and request.GET.get("sync") == "1"
    ):
        if not column_shops:
            return JsonResponse(
                {"ok": False, "error": "Select a shop for this shelf stock take."},
                status=400,
            )
        sync = build_shelf_online_take_sync(
            shops=column_shops, count_date=count_date
        )
        return JsonResponse({"ok": True, **sync})

    # Count sheet outputs — ?paper=a4|80|58, ?estimate=1, ?download=1
    # (live count for the shop set/day, or ?saved=<id> snapshot).
    from .movement_page import _movement_report_output_flags
    from items.online_stock_take import build_online_take_count_document

    paper, wants_estimate, wants_download = _movement_report_output_flags(
        request
    )
    if paper or wants_estimate or wants_download:
        saved_record = _resolve_saved_online_take(
            request, shops=shops, stock_kind="shelf"
        )
        if saved_record is not None:
            document = build_online_take_count_document(
                kind_label="Shelf stock count",
                filename_prefix="shelf-stock-count",
                saved=saved_record,
            )
        elif column_shops:
            document = build_online_take_count_document(
                kind_label="Shelf stock count",
                filename_prefix="shelf-stock-count",
                shop=selected_shop,
                shops=None if selected_shop is not None else column_shops,
                count_date=count_date,
                catalog=build_shelf_online_take_catalog(
                    shops=column_shops, count_date=count_date
                ),
            )
        else:
            document = None
        return _online_take_report_response(
            request,
            document,
            kind_label="Shelf stock count",
            paper=paper,
            want_estimate=wants_estimate,
            want_download=wants_download,
        )

    catalog = build_shelf_online_take_catalog(
        shops=column_shops, count_date=count_date
    )
    sync_meta = (
        build_shelf_online_take_sync(shops=column_shops, count_date=count_date)
        if column_shops
        else {"revision": "0:"}
    )

    return render(
        request,
        "items/online_stock_take.html",
        {
            "page_meta": meta,
            "page_module": module,
            "page_sidebar": page_sidebar,
            "stock_mode": "online-stock-take",
            "online_stock_take_url": list_url,
            "online_page_label": "Shelf online stock take",
            "online_shops": shops,
            "online_column_shops": column_shops,
            "online_merged": selected_shop is None,
            "selected_shop": selected_shop,
            "online_count_date": count_date,
            "online_count_date_value": count_date_value,
            "online_catalog": catalog,
            "online_sync_revision": sync_meta.get("revision") or "0:",
            "online_saved_counts": _online_take_saved_counts(
                stock_kind="shelf",
                selected_shop=selected_shop,
                shops=shops,
            ),
            "online_kind_tabs": _online_take_kind_tabs(
                profile,
                active="shelf",
                selected_shop=selected_shop,
                count_date_value=count_date_value,
            ),
            "receipts_print_modal": bool(column_shops),
            "receipts_print_url": request.path,
            "receipts_print_title": "Print shelf stock count",
            "receipts_print_lead": (
                "Prints the day's counted shelf items with variance per shop "
                "— pick a paper size, then print or download the A4 PDF."
            ),
        },
    )


def stock_settings(request, profile, meta, module):
    """Configure which stock in/out/request fields are compulsory."""
    from employees.module_permissions import employee_may
    from employees.workspace import sidebar_for_stock_management, stock_management_url
    from shops.services import (
        get_company_stock_settings,
        set_company_stock_setting,
        stock_settings_as_dict,
    )

    stock_filter = (request.GET.get("stock") or "").strip().lower()
    if stock_filter not in ("item", "shelf"):
        stock_filter = ""
    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="settings",
        profile=profile,
        settings_stock=stock_filter,
    )
    can_edit = employee_may(profile, "stock-management", "settings")
    wants_json = (
        "application/json" in (request.headers.get("Accept") or "").lower()
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or (request.POST.get("ajax") or "") == "1"
    )
    settings_url = stock_management_url(profile.role, "settings")
    if stock_filter:
        settings_url = f"{settings_url}&stock={stock_filter}"

    # Stock numbers tab removed — old ?tab=numbers bookmarks land on inputs.
    if (request.GET.get("tab") or "").strip().lower() == "numbers":
        return redirect(settings_url)

    if request.method == "POST":
        if not can_edit:
            if wants_json:
                return JsonResponse(
                    {"ok": False, "error": "You cannot change stock settings."},
                    status=403,
                )
            messages.error(request, "You cannot change stock settings.")
            return redirect(settings_url)

        action = (request.POST.get("action") or "").strip()
        if action == "toggle_stock_setting":
            field = (request.POST.get("field") or "").strip()
            enabled = (request.POST.get("enabled") or "").strip() in (
                "1",
                "true",
                "True",
                "on",
                "yes",
            )
            try:
                row = set_company_stock_setting(field=field, enabled=enabled)
            except ValidationError as exc:
                message = (
                    exc.messages[0] if getattr(exc, "messages", None) else str(exc)
                )
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(settings_url)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "field": field,
                        "enabled": bool(getattr(row, field)),
                        "settings": stock_settings_as_dict(row),
                    }
                )
            messages.success(request, "Stock setting updated.")
            return redirect(settings_url)

        if wants_json:
            return JsonResponse({"ok": False, "error": "Unknown action."}, status=400)
        messages.error(request, "Unknown action.")
        return redirect(settings_url)

    settings_row = get_company_stock_settings()

    def _setting_groups(*, prefix: str, tab_suffix: str = ""):
        field = lambda name: f"{prefix}{name}"
        enabled = lambda name: bool(getattr(settings_row, field(name)))
        return (
            {
                "key": "in",
                "title": "Stock In",
                "summary": "Buying stock into a shop",
                "icon": "package-plus",
                "open_url": (
                    stock_management_url(profile.role, "in") + tab_suffix
                ),
                "open_label": "Open Stock In",
                "always_required": (
                    (
                        "Quantity / serials",
                        "At least one line with qty, or serials when tracked",
                    ),
                    ("Shop", "Which shop receives the stock"),
                ),
                "toggles": (
                    {
                        "field": field("require_buying_price_on_in"),
                        "label": "Unit buying price",
                        "hint": "Cost of one unit (not the invoice total) on every stocked line",
                        "enabled": enabled("require_buying_price_on_in"),
                    },
                    {
                        "field": field("require_supplier_on_in"),
                        "label": "Supplier phone & name",
                        "hint": "Country dial + 9-digit phone and supplier name",
                        "enabled": enabled("require_supplier_on_in"),
                    },
                    {
                        "field": field("require_payment_status_on_in"),
                        "label": "Payment status",
                        "hint": "Unpaid, paid, or partial",
                        "enabled": enabled("require_payment_status_on_in"),
                    },
                ),
            },
            {
                "key": "out",
                "title": "Stock Out",
                "summary": "Removing stock from a shop",
                "icon": "package-minus",
                "open_url": (
                    stock_management_url(profile.role, "out") + tab_suffix
                ),
                "open_label": "Open Stock Out",
                "always_required": (
                    (
                        "Quantity / serials",
                        "Units to remove; serials when the item tracks them",
                    ),
                    ("Shop", "Which shop the stock leaves from"),
                ),
                "toggles": (
                    {
                        "field": field("require_reason_on_out"),
                        "label": "Reason",
                        "hint": "Waste, transfer, display, supplier return, or custom",
                        "enabled": enabled("require_reason_on_out"),
                    },
                    {
                        "field": field("require_refund_on_out"),
                        "label": "Refund details",
                        "hint": "Yes/no, and amount when refund is yes",
                        "enabled": enabled("require_refund_on_out"),
                    },
                ),
            },
            {
                "key": "request",
                "title": "Transfer Stock",
                "summary": "Send stock to another shop for confirmation",
                "icon": "clipboard-list",
                "open_url": (
                    stock_management_url(profile.role, "request") + tab_suffix
                ),
                "open_label": "Open Transfer",
                "always_required": (
                    (
                        "Quantity",
                        "At least one line with quantity greater than zero",
                    ),
                    ("Sending shop", "Who is sending the stock"),
                    (
                        "To shop",
                        "Shop receiving the transfer (must differ)",
                    ),
                ),
                "toggles": (
                    {
                        "field": field("require_note_on_request"),
                        "label": "Transfer note",
                        "hint": "Note or reference on every transfer",
                        "enabled": enabled("require_note_on_request"),
                    },
                ),
            },
        )

    from shops.services import get_company_pos_settings

    pos_row = get_company_pos_settings()
    setting_sections = []
    if stock_filter != "shelf" and getattr(
        pos_row, "enable_stock_tracking", True
    ):
        setting_sections.append(
            {
                "key": "items",
                "title": "Item stock",
                "summary": "Compulsory inputs for sellable item stock.",
                "groups": _setting_groups(prefix=""),
                "link_cards": (
                    {
                        "title": "Sale stock tracking",
                        "summary": (
                            "Choose which items auto-deduct stock when sold "
                            "on the shop page."
                        ),
                        "icon": "shopping-cart",
                        "open_url": stock_management_url(
                            profile.role, "sale-tracking"
                        ),
                        "open_label": "Open item tracking",
                    },
                ),
            }
        )
    if stock_filter != "item" and getattr(pos_row, "enable_shelf_mode", False):
        setting_sections.append(
            {
                "key": "shelf",
                "title": "Shelf stock",
                "summary": (
                    "Compulsory inputs for shelf stock — shelf items are "
                    "never sold at the POS."
                ),
                "groups": _setting_groups(
                    prefix="shelf_", tab_suffix="&tab=shelf"
                ),
            }
        )

    enabled_count = sum(
        1
        for section in setting_sections
        for group in section["groups"]
        for toggle in group["toggles"]
        if toggle["enabled"]
    )
    toggle_count = sum(
        len(group["toggles"])
        for section in setting_sections
        for group in section["groups"]
    )

    return render(
        request,
        "items/stock_settings.html",
        {
            "page_meta": meta,
            "page_module": module,
            "page_sidebar": page_sidebar,
            "stock_mode": "settings",
            "can_edit_stock_settings": can_edit,
            "stock_setting_sections": setting_sections,
            "stock_settings_enabled_count": enabled_count,
            "stock_settings_toggle_count": toggle_count,
            "stock_requirements_json": json.dumps(settings_row.as_requirements_dict()),
            "shelf_stock_requirements_json": json.dumps(
                settings_row.as_shelf_requirements_dict()
            ),
            "low_stock_settings_url": stock_management_url(profile.role, "low-stock"),
        },
    )


@require_http_methods(["GET"])
def stock_activity_audits(request, profile, meta, module):
    """Stock-management activity analytics with period, shop, and employee filters."""
    from employees.models import (
        FULL_STOCK_WORKFLOW_ROLES,
        EmployeeProfile,
        EmployeeStatus,
    )
    from employees.module_permissions import require_module_permission
    from employees.workspace import sidebar_for_stock_management, stock_management_url

    from items.stock_activity_audit import build_stock_activity_audits

    denied = require_module_permission(request, profile, "stock-management", "view")
    if denied is not None:
        return denied

    if profile.role not in FULL_STOCK_WORKFLOW_ROLES:
        return _stock_redirect(request.path, "view")

    range_type, day_start, day_end, filter_context = _report_range_bounds(request)
    filter_shops = list(actionable_shops_for_profile(profile))
    shops_by_id = {shop.pk: shop for shop in filter_shops}

    try:
        shop_filter_id = int(request.GET.get("shop_id") or 0)
    except (TypeError, ValueError):
        shop_filter_id = 0
    if shop_filter_id and shop_filter_id not in shops_by_id:
        shop_filter_id = 0

    try:
        employee_filter_id = int(request.GET.get("employee_id") or 0)
    except (TypeError, ValueError):
        employee_filter_id = 0

    kind_filter = (request.GET.get("kind") or "all").strip().lower()
    filter_employees = list(
        EmployeeProfile.objects.filter(status=EmployeeStatus.ACTIVE)
        .select_related("user")
        .order_by("employee_id")[:300]
    )
    if employee_filter_id and not any(
        emp.pk == employee_filter_id for emp in filter_employees
    ):
        employee_filter_id = 0

    trail = build_stock_activity_audits(
        profile=profile,
        start=day_start,
        end=day_end,
        shop_id=shop_filter_id,
        employee_id=employee_filter_id,
        kind=kind_filter,
        shops=filter_shops,
        employees=filter_employees,
    )

    range_labels = {
        "day": "Single day",
        "period": "Period",
        "month": "Month",
        "year": "Year",
    }
    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="activity-audits",
        profile=profile,
        minimal=True,
    )
    meta = {
        **meta,
        "title": "Activity analytics",
        "headline": "Activity analytics",
        "summary": (
            "Stock in, stock out, and request actions from employee login, "
            "filterable by period, shop, and employee."
        ),
    }

    return render(
        request,
        "items/stock_activity_audits.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "headline": "Activity analytics",
            "lead": meta["summary"],
            "stock_mode": "activity-audits",
            "stock_view_url": stock_management_url(profile.role, "view"),
            "report_range": filter_context["report_range"],
            "report_range_label": range_labels.get(range_type, "Day"),
            "report_period_label": filter_context.get("report_period_label") or "",
            "report_date_value": filter_context["report_date_value"],
            "report_date_from": filter_context["report_date_from"],
            "report_date_to": filter_context["report_date_to"],
            "report_month_value": filter_context["report_month_value"],
            "report_year_value": filter_context["report_year_value"],
            **trail,
        },
    )


def _build_shop_store_analytics(*, shop_ids, start, end, role=None):
    """Shop store analytics — trade-out usage per item valued at buying price.

    Trade outs are StockMovementLine rows on OUT movements tagged
    reason=trade_out (POS trade receipts and manual stock outs alike),
    plus shelf trade outs (ShelfStockMovement OUT rows with the same
    reason — shelf items trade off the shelf through the request panel's
    trade flow). Each line is valued at its stamped unit cost, falling
    back to the recorded buying price; shelf items carry no price on the
    OUT row so they are valued at the item's most recent stock-in buying
    price. Suppliers are attributed per item from the item's most recent
    stock-in that recorded a supplier — in-scope shops first, then any
    shop — shelf items the same way (the stock-in name/phone is the
    supplier; the person on the trade out is the receiver) — so the
    per-supplier totals are the amounts supposed to be given to
    suppliers.
    """
    from shops.models import Shop
    from shops.services import _money_ksh, _qty_label

    from .models import (
        ShelfStockMovement,
        ShelfStockMovementType,
        StockMovementLine,
        StockMovementType,
        StockOutReason,
        Supplier,
    )

    result = {
        "trade_item_rows": [],
        "trade_supplier_rows": [],
        "trade_totals": {
            "items": 0,
            "quantity_label": "0",
            "value_label": _money_ksh(0),
            "suppliers": 0,
        },
    }
    shop_ids = [int(sid) for sid in shop_ids or []]
    if not shop_ids or start >= end:
        return result

    shop_id_set = set(shop_ids)
    shop_names = dict(
        Shop.objects.filter(pk__in=shop_ids).values_list("pk", "name")
    )

    items = {}
    for line in (
        StockMovementLine.objects.filter(
            movement__movement_type=StockMovementType.OUT,
            movement__shop_id__in=shop_ids,
            movement__created_at__gte=start,
            movement__created_at__lt=end,
            reason=StockOutReason.TRADE_OUT,
        )
        .values(
            "item_id",
            "item_name",
            "movement__shop_id",
            "quantity",
            "unit_cost",
            "buying_price",
        )
    ):
        qty = Decimal(str(line["quantity"] or 0))
        unit = Decimal(str(line["unit_cost"] or 0))
        if unit <= 0:
            unit = Decimal(str(line["buying_price"] or 0))
        key = line["item_id"] or f"~{(line['item_name'] or 'item').strip().lower()}"
        row = items.get(key)
        if row is None:
            row = items[key] = {
                "name": (line["item_name"] or "").strip() or "Deleted item",
                "quantity": Decimal("0"),
                "value": Decimal("0"),
                "shops": {},
            }
        row["quantity"] += qty
        row["value"] += (unit * qty).quantize(Decimal("0.01"))
        shop_name = shop_names.get(line["movement__shop_id"], "Shop")
        row["shops"][shop_name] = row["shops"].get(shop_name, Decimal("0")) + qty

    # Shelf trade outs — ShelfItem has no Item row, so key by the shelf
    # id. The OUT movement carries no price (value is FIFO-computed
    # below), and the person recorded on it is the trade receiver, not
    # the supplier — supplier attribution comes from stock-in rows.
    shelf_trade_move_ids = set()
    for move in (
        ShelfStockMovement.objects.filter(
            movement_type=ShelfStockMovementType.OUT,
            shelf_item__shop_id__in=shop_ids,
            created_at__gte=start,
            created_at__lt=end,
            reason=StockOutReason.TRADE_OUT,
        )
        .order_by("-created_at", "-id")
        .values(
            "id",
            "shelf_item_id",
            "shelf_item__name",
            "shelf_item__shop_id",
            "quantity",
        )
    ):
        sid = move["shelf_item_id"]
        shelf_trade_move_ids.add(move["id"])
        key = f"shelf:{sid}"
        row = items.get(key)
        if row is None:
            row = items[key] = {
                "name": (move["shelf_item__name"] or "").strip()
                or "Deleted shelf item",
                "is_shelf": True,
                "quantity": Decimal("0"),
                "value": Decimal("0"),
                "shops": {},
            }
        qty = Decimal(str(move["quantity"] or 0))
        row["quantity"] += qty
        shop_name = shop_names.get(move["shelf_item__shop_id"], "Shop")
        row["shops"][shop_name] = row["shops"].get(shop_name, Decimal("0")) + qty

    if not items:
        return result

    # Latest recorded supplier per item — an in-scope shop's stock-in wins,
    # then any shop's most recent supplier line.
    supplier_by_item = {}
    item_ids = [key for key in items if isinstance(key, int)]
    if item_ids:
        first_any = {}
        first_scoped = {}
        for sup in (
            StockMovementLine.objects.filter(
                movement__movement_type=StockMovementType.IN,
                item_id__in=item_ids,
            )
            .exclude(supplier_name="")
            .order_by("-movement__created_at", "-id")
            .values(
                "item_id",
                "movement__shop_id",
                "supplier_name",
                "supplier_phone_country_code",
                "supplier_phone_number",
            )
        ):
            iid = sup["item_id"]
            first_any.setdefault(iid, sup)
            if sup["movement__shop_id"] in shop_id_set:
                first_scoped.setdefault(iid, sup)
        supplier_by_item = {
            iid: first_scoped.get(iid) or sup for iid, sup in first_any.items()
        }

    # Shelf items: value each trade out at FIFO cost — replay the item's
    # movement history so outbound qty draws down the oldest priced batch
    # first (a price-less in inherits the last batch price seen). The
    # latest stock-in name/phone is the supplier — an in-scope shop's
    # rows win, then any shop's most recent.
    shelf_item_ids = [
        int(key.split(":", 1)[1]) for key in items if str(key).startswith("shelf:")
    ]
    shelf_supplier_in = {}
    if shelf_item_ids:
        moves_by_item = {}
        for move in (
            ShelfStockMovement.objects.filter(shelf_item_id__in=shelf_item_ids)
            .order_by("shelf_item_id", "created_at", "id")
            .values(
                "id",
                "shelf_item_id",
                "shelf_item__shop_id",
                "movement_type",
                "quantity",
                "buying_price",
                "supplier_name",
                "supplier_phone",
            )
        ):
            moves_by_item.setdefault(move["shelf_item_id"], []).append(move)

        for sid, moves in moves_by_item.items():
            # Fallback supplier attribution: the latest IN row that
            # recorded one — in-scope shop first, then any shop.
            latest_any = None
            latest_scoped = None
            for move in reversed(moves):
                if not (
                    move["movement_type"] == ShelfStockMovementType.IN
                    and (move["supplier_name"] or "").strip()
                ):
                    continue
                if latest_any is None:
                    latest_any = move
                if (
                    latest_scoped is None
                    and move["shelf_item__shop_id"] in shop_id_set
                ):
                    latest_scoped = move
                if latest_any is not None and latest_scoped is not None:
                    break
            shelf_supplier_in[sid] = latest_scoped or latest_any

            # FIFO valuation: inbound qtys push a (qty, price) batch and
            # outbound draws the oldest batch down first; only the
            # in-period trade outs count toward the row's value.
            batches = []
            last_known = Decimal("0")
            row = items.get(f"shelf:{sid}")
            for move in moves:
                qty = Decimal(str(move["quantity"] or 0))
                if qty <= 0:
                    continue
                if move["movement_type"] == ShelfStockMovementType.OUT:
                    left = qty
                    while left > 0 and batches:
                        take = min(left, batches[0][0])
                        batches[0][0] -= take
                        left -= take
                        if (
                            move["id"] in shelf_trade_move_ids
                            and row is not None
                        ):
                            row["value"] += take * batches[0][1]
                        if batches[0][0] <= 0:
                            batches.pop(0)
                    continue
                price = move["buying_price"]
                if price is not None and Decimal(str(price)) > 0:
                    last_known = Decimal(str(price))
                batches.append([qty, last_known])
            if row is not None:
                row["value"] = row["value"].quantize(Decimal("0.01"))

    # Supplier attribution per row key: items use their stock-in
    # supplier; shelf items too — the name/phone recorded at stock-in,
    # not the receiver named on the trade out.
    supplier_by_key = dict(supplier_by_item)
    for sid in shelf_item_ids:
        stock_in = shelf_supplier_in.get(sid)
        if stock_in is not None:
            supplier_by_key[f"shelf:{sid}"] = {
                "supplier_name": stock_in["supplier_name"],
                "supplier_phone_country_code": "",
                "supplier_phone_number": (
                    stock_in["supplier_phone"] or ""
                ).strip(),
            }

    supplier_ids_by_key = {}
    if role is not None:
        from employees.analytics_services import supplier_account_url

        supplier_ids_by_key = {
            (
                (s.name or "").strip().casefold(),
                (s.phone_country_code or "").strip(),
                (s.phone_number or "").strip(),
            ): s.pk
            for s in Supplier.objects.only(
                "pk", "name", "phone_country_code", "phone_number"
            )
        }

    suppliers = {}
    for key, row in items.items():
        sup = supplier_by_key.get(key)
        if sup and (sup["supplier_name"] or "").strip():
            name = (sup["supplier_name"] or "").strip()
            dial = (sup["supplier_phone_country_code"] or "").strip()
            phone = (sup["supplier_phone_number"] or "").strip()
            skey = (name.casefold(), dial, phone)
        else:
            name = "Supplier not recorded"
            dial = phone = ""
            skey = None
        bucket = suppliers.get(skey)
        if bucket is None:
            bucket = suppliers[skey] = {
                "name": name,
                "dial": dial,
                "phone": phone,
                "item_keys": set(),
                "quantity": Decimal("0"),
                "value": Decimal("0"),
            }
        bucket["item_keys"].add(key)
        bucket["quantity"] += row["quantity"]
        bucket["value"] += row["value"]

    supplier_rows = []
    for skey, bucket in suppliers.items():
        supplier_id = supplier_ids_by_key.get(skey) if skey else None
        supplier_rows.append(
            {
                "name": bucket["name"],
                "phone": f"{bucket['dial']} {bucket['phone']}".strip(),
                "account_href": (
                    supplier_account_url(role, "stock", supplier_id)
                    if role is not None and supplier_id
                    else ""
                ),
                "items": len(bucket["item_keys"]),
                "quantity_label": _qty_label(bucket["quantity"]),
                "value": bucket["value"],
                "value_label": _money_ksh(bucket["value"]),
            }
        )
    supplier_rows.sort(key=lambda r: (-r["value"], r["name"].casefold()))

    item_rows = []
    for key, row in items.items():
        qty = row["quantity"]
        avg = (row["value"] / qty).quantize(Decimal("0.01")) if qty else Decimal("0")
        sup = supplier_by_key.get(key)
        supplier_name = (
            (sup["supplier_name"] or "").strip()
            if sup and (sup["supplier_name"] or "").strip()
            else ""
        )
        item_rows.append(
            {
                "name": row["name"],
                "is_shelf": row.get("is_shelf", False),
                "supplier": supplier_name,
                "shops_label": ", ".join(
                    f"{name} ×{_qty_label(shop_qty)}"
                    for name, shop_qty in sorted(row["shops"].items())
                ),
                "quantity_label": _qty_label(qty),
                "avg_price_label": _money_ksh(avg),
                "value": row["value"],
                "value_label": _money_ksh(row["value"]),
            }
        )
    item_rows.sort(key=lambda r: (-r["value"], r["name"].casefold()))

    total_qty = sum((row["quantity"] for row in items.values()), Decimal("0"))
    total_value = sum((row["value"] for row in items.values()), Decimal("0"))
    return {
        "trade_item_rows": item_rows,
        "trade_supplier_rows": supplier_rows,
        "trade_totals": {
            "items": len(item_rows),
            "quantity_label": _qty_label(total_qty),
            "value_label": _money_ksh(total_value),
            "suppliers": sum(
                1 for row in supplier_rows if row["name"] != "Supplier not recorded"
            ),
        },
    }


def stock_shop_analytics(request, profile, meta, module):
    """Shop store analytics — trade-out usage per item + supplier amounts."""
    from employees.models import FULL_STOCK_WORKFLOW_ROLES
    from employees.module_permissions import require_module_permission
    from employees.workspace import sidebar_for_stock_management, stock_management_url

    denied = require_module_permission(
        request, profile, "stock-management", "shop-analytics"
    )
    if denied is not None:
        return denied

    if profile.role not in FULL_STOCK_WORKFLOW_ROLES:
        return _stock_redirect(request.path, "view")

    range_type, day_start, day_end, filter_context = _report_range_bounds(request)
    filter_shops = list(actionable_shops_for_profile(profile))
    shops_by_id = {shop.pk: shop for shop in filter_shops}

    try:
        shop_filter_id = int(request.GET.get("shop_id") or 0)
    except (TypeError, ValueError):
        shop_filter_id = 0
    if shop_filter_id and shop_filter_id not in shops_by_id:
        shop_filter_id = 0

    if shop_filter_id:
        shop = shops_by_id.get(shop_filter_id)
        active_shop_ids = (
            [shop_filter_id] if shop is not None and _shop_stock_tracking_enabled(shop) else []
        )
    else:
        active_shop_ids = [
            shop.pk for shop in filter_shops if _shop_stock_tracking_enabled(shop)
        ]

    data = _build_shop_store_analytics(
        shop_ids=active_shop_ids,
        start=day_start,
        end=day_end,
        role=profile.role,
    )

    range_labels = {
        "day": "Single day",
        "period": "Period",
        "month": "Month",
        "year": "Year",
    }
    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="shop-analytics",
        shop_ids=[shop_filter_id] if shop_filter_id else [],
        profile=profile,
        minimal=True,
    )
    meta = {
        **meta,
        "title": "Shop store analytics",
        "headline": "Shop store analytics",
        "summary": (
            "Trade-out usage per item at buying price — the amounts "
            "supposed to be given to suppliers."
        ),
    }

    return render(
        request,
        "items/stock_shop_analytics.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "headline": "Shop store analytics",
            "lead": meta["summary"],
            "stock_mode": "shop-analytics",
            "stock_view_url": stock_management_url(profile.role, "view"),
            "filter_shops": filter_shops,
            "selected_shop_id": shop_filter_id,
            "report_range": filter_context["report_range"],
            "report_range_label": range_labels.get(range_type, "Day"),
            "report_period_label": filter_context.get("report_period_label") or "",
            "report_date_value": filter_context["report_date_value"],
            "report_date_from": filter_context["report_date_from"],
            "report_date_to": filter_context["report_date_to"],
            "report_month_value": filter_context["report_month_value"],
            "report_year_value": filter_context["report_year_value"],
            **data,
        },
    )


@require_http_methods(["GET"])
def stock_request_audits(request, profile, meta, module):
    from urllib.parse import urlencode

    from django.http import JsonResponse

    from employees.models import FULL_STOCK_WORKFLOW_ROLES
    from employees.module_permissions import require_module_permission
    from employees.workspace import sidebar_for_stock_management, stock_management_url

    from .models import Item
    from .services import build_request_item_audit_rows

    denied = require_module_permission(request, profile, "stock-management", "request")
    if denied is not None:
        return denied

    if profile.role not in FULL_STOCK_WORKFLOW_ROLES:
        return _stock_redirect(request.path, "view")

    # Lazy item-picker catalog (same pattern as stock report/movements).
    if (request.GET.get("item_picker") or "").strip() == "1":
        picker_items = list(
            Item.objects.order_by("category", "name").values("id", "name", "category")
        )
        return JsonResponse({"items": picker_items})

    range_type, day_start, day_end, filter_context = _report_range_bounds(request)
    filter_shops = actionable_shops_for_profile(profile)
    shops_by_id = {shop.pk: shop for shop in filter_shops}

    try:
        shop_filter_id = int(request.GET.get("shop_id") or 0)
    except (TypeError, ValueError):
        shop_filter_id = 0
    if shop_filter_id and shop_filter_id not in shops_by_id:
        shop_filter_id = 0

    status_filter = (request.GET.get("status") or "all").strip().lower()
    if status_filter not in ("all", "pending", "fulfilled", "declined", "approved"):
        status_filter = "all"

    selected_item_ids = _parse_id_list(request.GET.getlist("item_id"))
    selected_item_id = selected_item_ids[0] if selected_item_ids else 0
    selected_item = None
    if selected_item_id:
        selected_item = (
            Item.objects.filter(pk=selected_item_id).only("id", "name", "category").first()
        )
        if selected_item is None:
            selected_item_id = 0

    list_status = None if status_filter == "all" else status_filter
    audit_requests = list_stock_requests_for_profile(
        profile,
        status=list_status,
        start=day_start,
        end=day_end,
        shop_id=shop_filter_id or None,
        item_id=selected_item_id or None,
        limit=250,
    )

    item_audit_rows = []
    item_audit_summary = None
    if selected_item_id:
        item_audit_rows, audit_item, item_audit_summary = build_request_item_audit_rows(
            audit_requests, selected_item_id
        )
        if selected_item is None:
            selected_item = audit_item

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="request-audits",
        profile=profile,
    )

    range_labels = {
        "day": "Single day",
        "period": "Period",
        "month": "Month",
        "year": "Year",
    }
    summary = summarize_stock_requests_for_profile(profile)

    movements_url = ""
    if selected_item_id:
        mov_params = {
            "mode": "movements",
            "range": filter_context["report_range"],
            "view_by": "timeline",
            "event_type": "all",
            "item_mode": "items",
            "item_id": selected_item_id,
            "report_kind": "actual",
        }
        if shop_filter_id:
            mov_params["shop_id"] = shop_filter_id
        if filter_context["report_range"] == "day":
            mov_params["date"] = filter_context["report_date_value"]
        elif filter_context["report_range"] == "period":
            mov_params["date_from"] = filter_context["report_date_from"]
            mov_params["date_to"] = filter_context["report_date_to"]
        elif filter_context["report_range"] == "month":
            mov_params["month"] = filter_context["report_month_value"]
        elif filter_context["report_range"] == "year":
            mov_params["year"] = str(filter_context["report_year_value"])[:4]
        movements_url = f"{request.path}?{urlencode(mov_params)}"

    clear_item_params = request.GET.copy()
    if "item_id" in clear_item_params:
        clear_item_params.setlist("item_id", [])
    clear_item_url = f"{request.path}?{clear_item_params.urlencode()}"

    return render(
        request,
        "items/stock_request_audits.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "stock_mode": "request-audits",
            "audit_requests": audit_requests,
            "audit_request_count": len(audit_requests),
            "request_summary": summary,
            "filter_shops": filter_shops,
            "selected_shop_id": shop_filter_id,
            "status_filter": status_filter,
            "selected_item": selected_item,
            "selected_item_id": selected_item_id,
            "item_audit_rows": item_audit_rows,
            "item_audit_summary": item_audit_summary,
            "item_movements_url": movements_url,
            "clear_item_url": clear_item_url,
            "item_picker_url": f"{request.path}?mode=request-audits&item_picker=1",
            "filter_items_json": "[]",
            "report_range": filter_context["report_range"],
            "report_range_label": range_labels.get(
                filter_context["report_range"], "Single day"
            ),
            "report_period_label": filter_context.get("report_period_label", ""),
            "report_date_value": filter_context["report_date_value"],
            "report_date_from": filter_context["report_date_from"],
            "report_date_to": filter_context["report_date_to"],
            "report_month_value": filter_context["report_month_value"],
            "report_year_value": filter_context["report_year_value"],
            "stock_request_url": stock_management_url(profile.role, "request"),
        },
    )


def _shelf_view_matrix(shops, session_shop=None):
    """Shelf-stock view matrix: shelf item rows x shop columns, grouped by
    category. Shelf items are per-shop records, so rows merge matching names
    across the in-scope shops into one line with a cell per shop column.

    ``session_shop`` — the branch the manager is working in — scopes each
    row's ``manage_item_ids`` (what Edit/Suspend posts) to that branch's
    copy and prefills the editable fields from it instead of a sibling
    branch's merged values."""
    from decimal import Decimal
    from collections import OrderedDict

    from shops.services import _money_ksh

    from .models import (
        ShelfItem,
        ShelfStockMovement,
        ShelfStockMovementType,
    )
    from .shelf_stock_services import _qty_display

    shops = [shop for shop in shops if shop is not None]
    if not shops:
        return []
    items = (
        ShelfItem.objects.filter(
            shop__in=shops, is_archived=False, is_suspended=False
        )
        .prefetch_related("portion_targets__item")
        .order_by("category", "name", "pk")
    )
    last_price = {}
    movement_map = {}
    for shelf_item_id, mtype, qty, price in (
        ShelfStockMovement.objects.filter(shelf_item__in=items)
        .order_by("shelf_item_id", "created_at", "id")
        .values_list("shelf_item_id", "movement_type", "quantity", "buying_price")
    ):
        movement_map.setdefault(shelf_item_id, []).append((mtype, qty, price))
        if price is not None:
            last_price[shelf_item_id] = price

    def _fifo_unit_cost(movements):
        """FIFO cost of the on-hand stock: inbound movements push a
        (qty, price) batch and outbound draws the oldest batch down first.
        A price-less in inherits the last batch price seen. Returns the
        oldest surviving batch's price — the cost the next unit out
        leaves at."""
        batches = []
        last_known = Decimal("0")
        for mtype, qty, price in movements:
            qty = Decimal(qty or 0)
            if qty <= 0:
                continue
            if mtype == ShelfStockMovementType.OUT:
                left = qty
                while left > 0 and batches:
                    take = min(left, batches[0][0])
                    batches[0][0] -= take
                    left -= take
                    if batches[0][0] <= 0:
                        batches.pop(0)
                continue
            if price is not None and Decimal(str(price)) > 0:
                last_known = Decimal(str(price))
            batches.append([qty, last_known])
        while batches and batches[0][0] <= 0:
            batches.pop(0)
        return batches[0][1].quantize(Decimal("0.01")) if batches else Decimal("0")
    shop_index = {shop.pk: idx for idx, shop in enumerate(shops)}
    merged = OrderedDict()
    for item in items:
        key = item.name.strip().lower()
        entry = merged.get(key)
        if entry is None:
            entry = merged[key] = {
                "name": item.name,
                "category": item.category,
                "unit": item.unit,
                "image_url": "",
                "cells": [None] * len(shops),
                "item_ids": [],
                "total": Decimal("0"),
                "threshold_display": "",
                "portion_targets_json": "",
                "portion_hint": "",
            }
        if item.pk not in entry["item_ids"]:
            entry["item_ids"].append(item.pk)
        if session_shop is not None and item.shop_id == session_shop.pk:
            entry["_session_item"] = item
        if not entry["image_url"]:
            entry["image_url"] = item.public_image_url() or ""
        if not entry["category"] and item.category:
            entry["category"] = item.category
        if not entry["unit"] and item.unit:
            entry["unit"] = item.unit
        threshold = item.low_stock_threshold or Decimal("0")
        if threshold > 0 and not entry["threshold_display"]:
            entry["threshold_display"] = _qty_display(threshold)
        if not entry["portion_targets_json"]:
            targets = [
                {
                    "id": target.item_id,
                    "name": target.item.name,
                    "portions": _qty_display(target.portions),
                    "suspended": bool(target.item.is_suspended),
                }
                for target in item.portion_targets.all()
            ]
            if targets:
                entry["portion_targets_json"] = json.dumps(targets)
                entry["portion_hint"] = " · ".join(
                    f"+{target['portions']} {target['name']}"
                    + (" (suspended)" if target["suspended"] else "")
                    for target in targets
                )
        price = last_price.get(item.pk)
        unit_cost = _fifo_unit_cost(movement_map.get(item.pk, []))
        entry["cells"][shop_index[item.shop_id]] = {
            "id": item.pk,
            "qty": item.quantity,
            "display": _qty_display(item.quantity),
            "empty": item.quantity == 0,
            "is_low": threshold > 0 and item.quantity <= threshold,
            "has_alert": threshold > 0,
            "threshold_display": _qty_display(threshold),
            "last_buying_price": price,
            "last_buying_price_display": (
                str(price) if price is not None else ""
            ),
            "unit_cost": unit_cost,
            "unit_cost_display": (
                _money_ksh(unit_cost) if unit_cost > 0 else ""
            ),
        }
        entry["total"] += item.quantity

    groups = OrderedDict()
    for entry in sorted(
        merged.values(),
        key=lambda e: ((e["category"] or "").lower(), e["name"].lower()),
    ):
        session_item = entry.pop("_session_item", None)
        entry["manage_item_ids"] = (
            [session_item.pk]
            if session_item is not None
            else (
                []
                if session_shop is not None
                else list(entry["item_ids"])
            )
        )
        if session_item is not None:
            entry["category"] = session_item.category
            entry["unit"] = session_item.unit
            entry["image_url"] = session_item.public_image_url() or ""
            session_threshold = session_item.low_stock_threshold or Decimal(
                "0"
            )
            entry["threshold_display"] = (
                _qty_display(session_threshold)
                if session_threshold > 0
                else ""
            )
            targets = [
                {
                    "id": target.item_id,
                    "name": target.item.name,
                    "portions": _qty_display(target.portions),
                    "suspended": bool(target.item.is_suspended),
                }
                for target in session_item.portion_targets.all()
            ]
            entry["portion_targets_json"] = (
                json.dumps(targets) if targets else ""
            )
            entry["portion_hint"] = " · ".join(
                f"+{target['portions']} {target['name']}"
                + (" (suspended)" if target["suspended"] else "")
                for target in targets
            )
        entry["total_display"] = _qty_display(entry["total"])
        entry["total_empty"] = entry["total"] == 0
        entry["has_low"] = any(
            cell is not None and cell["is_low"] for cell in entry["cells"]
        )
        low_shops = [
            shops[idx].name
            for idx, cell in enumerate(entry["cells"])
            if cell is not None and cell["is_low"]
        ]
        if low_shops:
            entry["health"] = "low"
            entry["health_label"] = "Low now"
            entry["health_title"] = (
                f"Low at {', '.join(low_shops)} — at or below the "
                "low stock alert."
            )
        elif any(
            cell is not None and cell["has_alert"] for cell in entry["cells"]
        ):
            entry["health"] = "ok"
            entry["health_label"] = "Watching"
            entry["health_title"] = (
                "Low stock alerts set — above the alert level."
            )
        else:
            entry["health"] = "off"
            entry["health_label"] = "Off"
            entry["health_title"] = "No low-stock alert set."
        entry["search_text"] = (
            f'{entry["name"]} {entry["category"]} {entry["unit"]}'
        ).lower()
        groups.setdefault(entry["category"] or "Uncategorized", []).append(
            entry
        )

    result = []
    for category, rows in groups.items():
        shop_totals = [Decimal("0")] * len(shops)
        grand_total = Decimal("0")
        for entry in rows:
            for idx, cell in enumerate(entry["cells"]):
                if cell is not None:
                    shop_totals[idx] += cell["qty"]
            grand_total += entry["total"]
        result.append(
            {
                "category": category,
                "items": rows,
                "shop_total_displays": [
                    _qty_display(total) for total in shop_totals
                ],
                "grand_total_display": _qty_display(grand_total),
            }
        )
    return result


def _manual_report_saved_requested(request):
    return (
        request.GET.get("list") or request.POST.get("list") or ""
    ).strip().lower() == "saved"


def _manual_report_kind(scope):
    """Manual-report backend for one stock scope — ``"shelf"`` runs on
    ``ShelfItem``/``ShelfManualReportEntry``; ``"item"`` runs the same
    sheet on catalog ``Item``/``ItemManualReportEntry``. The page code is
    shared; this namespace carries the models, the service functions and
    the small wording differences."""
    from types import SimpleNamespace

    if scope == "item":
        from . import item_manual_report as svc
        from .models import (
            ItemManualReportApproval,
            ItemManualReportEntry,
        )

        return SimpleNamespace(
            tab_suffix="",
            doc_title="Manual item report",
            entry_model=ItemManualReportEntry,
            approval_model=ItemManualReportApproval,
            sheet_items=svc._sheet_items,
            build_rows=svc.build_manual_report_rows,
            save_rows=svc.save_manual_report_rows,
            move_day=svc.move_manual_report_day,
            approve=svc.approve_manual_report,
            approval_for=svc.manual_report_approval_for,
            list_saved_days=svc.list_saved_report_days,
            parse_decimal=svc.parse_report_decimal,
        )
    from . import shelf_manual_report as svc
    from .models import (
        ShelfItem,
        ShelfManualReportApproval,
        ShelfManualReportEntry,
    )

    def _sheet_items(shop, report_date):
        saved_ids = set(
            ShelfManualReportEntry.objects.filter(
                shop=shop, report_date=report_date
            ).values_list("shelf_item_id", flat=True)
        )
        return [
            item
            for item in ShelfItem.objects.filter(
                shop=shop, is_archived=False
            ).only("pk", "name", "is_suspended")
            if not item.is_suspended or item.pk in saved_ids
        ]

    return SimpleNamespace(
        tab_suffix="&tab=shelf",
        doc_title="Manual shelf report",
        entry_model=ShelfManualReportEntry,
        approval_model=ShelfManualReportApproval,
        sheet_items=_sheet_items,
        build_rows=svc.build_manual_report_rows,
        save_rows=svc.save_manual_report_rows,
        move_day=svc.move_manual_report_day,
        approve=svc.approve_manual_report,
        approval_for=svc.manual_report_approval_for,
        list_saved_days=svc.list_saved_report_days,
        parse_decimal=svc.parse_report_decimal,
    )


def _manual_report_page(
    request,
    profile,
    meta,
    module,
    *,
    page_sidebar,
    shops,
    selected_shop,
    can_edit,
    kind,
):
    """Daily manual report — an editable day sheet per item.

    One row per item: opening (movement trail), purchases / usage /
    total sales / closing (typed in and saved on the scope's
    ``*ManualReportEntry``), total and variation derived on the fly. The
    Expected sheet swaps typed purchases for the day's recorded stock-in
    quantity. ``kind`` selects the shelf/item backend (see
    ``_manual_report_kind``).
    """
    from datetime import datetime, time, timedelta

    from django.utils import timezone

    from .movement_page import _movement_report_output_flags

    parse_report_decimal = kind.parse_decimal

    shops_by_id = {shop.pk: shop for shop in shops}
    if selected_shop is None or selected_shop.pk not in shops_by_id:
        selected_shop = shops[0] if shops else None

    report_date = _parse_report_date(
        request.POST.get("date") or request.GET.get("date")
    )
    sheet = (
        request.POST.get("sheet") or request.GET.get("sheet") or "purchases"
    ).strip().lower()
    if sheet not in ("purchases", "expected"):
        sheet = "purchases"

    tz = timezone.get_current_timezone()
    day_start = timezone.make_aware(
        datetime.combine(report_date, time.min), tz
    )
    day_end = day_start + timedelta(days=1)

    base_url = f"{request.path}?mode=manual-report{kind.tab_suffix}"
    if selected_shop is not None:
        base_url += f"&shop_id={selected_shop.pk}"

    def _report_url(*, for_sheet=sheet, for_date=report_date):
        return f"{base_url}&date={for_date.isoformat()}&sheet={for_sheet}"

    if request.method == "POST":
        next_url = _report_url()
        action = (request.POST.get("manual_action") or "").strip().lower()
        from_saved = (request.POST.get("list") or "").strip().lower() == "saved"
        from_view = (request.GET.get("view") or "").strip() == "1"
        if from_view and selected_shop is not None:
            # Posts from the report view (editing saved lines) return to
            # it — landing back on the read-only page.
            next_url = (
                f"{request.path}?mode=manual-report{kind.tab_suffix}"
                f"&list=saved&shop_id={selected_shop.pk}"
                f"&date={report_date.isoformat()}&view=1"
            )
        elif from_saved and selected_shop is not None:
            # Approvals posted from the saved-days archive return to it.
            next_url = (
                f"{request.path}?mode=manual-report{kind.tab_suffix}"
                "&list=saved"
            )
            filter_shop = (
                request.POST.get("filter_shop_id") or ""
            ).strip()
            if filter_shop:
                next_url += f"&shop_id={filter_shop}"
        if action == "approve":
            return _manual_report_approve(
                request,
                profile,
                shop=selected_shop,
                report_date=report_date,
                sheet=sheet,
                day_start=day_start,
                day_end=day_end,
                next_url=next_url,
                from_saved=from_saved,
                kind=kind,
            )
        if action == "redate":
            return _manual_report_redate(
                request,
                profile,
                shop=selected_shop,
                report_date=report_date,
                can_edit=can_edit,
                kind=kind,
            )
        if not can_edit:
            messages.error(
                request,
                "You do not have permission to update the manual report.",
            )
            return redirect(next_url)
        if selected_shop is None:
            messages.error(request, "Pick a shop first.")
            return redirect(next_url)
        posted = {}
        errors = []
        for item in kind.sheet_items(selected_shop, report_date):
            if f"usage-{item.pk}" not in request.POST:
                continue
            try:
                fields = {
                    "purchases": parse_report_decimal(
                        request.POST.get(f"purchases-{item.pk}")
                    ),
                    "usage": parse_report_decimal(
                        request.POST.get(f"usage-{item.pk}")
                    ),
                    "total_sales": parse_report_decimal(
                        request.POST.get(f"sales-{item.pk}")
                    ),
                    "closing": parse_report_decimal(
                        request.POST.get(f"closing-{item.pk}"),
                        allow_blank=True,
                    ),
                }
                # Opening cells stay disabled until the header unlock —
                # only a posted input overrides/clears the saved value.
                if f"opening-{item.pk}" in request.POST:
                    fields["opening"] = parse_report_decimal(
                        request.POST.get(f"opening-{item.pk}"),
                        allow_blank=True,
                    )
                posted[item.pk] = fields
            except ValueError:
                errors.append(item.name)
        if errors:
            messages.error(
                request,
                "Check the numbers for "
                + ", ".join(errors[:3])
                + ("…" if len(errors) > 3 else "")
                + " — nothing was saved.",
            )
        else:
            saved = kind.save_rows(
                shop=selected_shop,
                report_date=report_date,
                posted=posted,
                actor=profile,
            )
            messages.success(
                request,
                f"Manual report saved — {saved} "
                f"item{'s' if saved != 1 else ''} recorded for "
                f"{report_date:%d %b %Y}.",
            )
        return redirect(next_url)

    # Print / PDF output renders the approved snapshot — a second employee
    # must have signed off on the sheet first.
    paper, _, wants_download = _movement_report_output_flags(request)
    wants_print = bool(paper) or (
        request.GET.get("print") or ""
    ).strip() == "1"
    if wants_print or wants_download:
        return _manual_report_output(
            request,
            shop=selected_shop,
            report_date=report_date,
            sheet=sheet,
            paper=paper or "a4",
            download=wants_download,
            auto_print=(request.GET.get("auto") or "").strip() == "1",
            report_url=_report_url(),
            kind=kind,
        )

    # ?view=1 (opened from the saved-days archive) renders one saved day
    # as a read-only report page.
    if (
        _manual_report_saved_requested(request)
        and (request.GET.get("view") or "").strip() == "1"
    ):
        return _manual_report_saved_view(
            request,
            profile,
            meta,
            module,
            page_sidebar=page_sidebar,
            shops=shops,
            shop=selected_shop,
            report_date=report_date,
            day_start=day_start,
            day_end=day_end,
            can_edit=can_edit,
            kind=kind,
        )

    if _manual_report_saved_requested(request):
        import re as _re

        # The saved list filters only when a shop was picked — no shop_id
        # in the URL means "all shops" (the sheet defaults to one shop,
        # the archive lists everything saved).
        saved_shop = (
            selected_shop
            if (request.GET.get("shop_id") or "").strip()
            else None
        )
        saved_days = kind.list_saved_days(shops=shops, shop=saved_shop)

        # Approvals per listed day (purchases sheet) drive the share
        # modal's state and the row's Approved badge.
        approvals = {}
        day_shops = [day["shop"] for day in saved_days if day["shop"]]
        if day_shops:
            for approval in kind.approval_model.objects.filter(
                shop__in=day_shops,
                report_date__in=[day["report_date"] for day in saved_days],
                sheet="purchases",
            ):
                approvals[(approval.shop_id, approval.report_date)] = (
                    approval
                )

        saved_base = (
            f"{request.path}?mode=manual-report{kind.tab_suffix}&list=saved"
        )
        saved_filter_qs = (
            f"&shop_id={saved_shop.pk}" if saved_shop is not None else ""
        )

        # Legacy ?edit=<shop_pk>-<YYYY-MM-DD> links forward to the
        # report view's edit mode.
        edit_match = _re.match(
            r"^(\d+)-(\d{4}-\d{2}-\d{2})$",
            (request.GET.get("edit") or "").strip(),
        )
        if edit_match:
            return redirect(
                f"{saved_base}&shop_id={edit_match.group(1)}"
                f"&date={edit_match.group(2)}&view=1&edit=1"
            )

        for day in saved_days:
            day["sheet_url"] = (
                f"{request.path}?mode=manual-report{kind.tab_suffix}"
                f"&shop_id={day['shop'].pk if day['shop'] else ''}"
                f"&date={day['report_date'].isoformat()}"
            )
            # The row opens the saved day as a read-only report page;
            # sheet_url stays the editable day sheet.
            day["url"] = f"{day['sheet_url']}&list=saved&view=1"
            if day["shop"] is not None:
                day["edit_key"] = (
                    f"{day['shop'].pk}-{day['report_date'].isoformat()}"
                )
                day["edit_url"] = f"{day['url']}&edit=1"
                day["pdf_name"] = _manual_report_pdf_name(
                    day["shop"].name, day["report_date"], "purchases"
                )
                approval = approvals.get(
                    (day["shop"].pk, day["report_date"])
                )
                if approval is not None:
                    payload = approval.payload or {}
                    day["approved_by"] = payload.get("approved_by") or "—"
                    day["approved_at"] = payload.get("approved_at") or ""
        return render(
            request,
            "items/manual_report_saved.html",
            {
                "profile": profile,
                "meta": meta,
                "module": module,
                "page_sidebar": page_sidebar,
                "manual_shops": shops,
                "manual_saved_shop": saved_shop,
                "manual_saved_days": saved_days,
                "manual_can_edit": can_edit,
                "manual_tab": "shelf" if kind.tab_suffix else "",
                "manual_doc_title": kind.doc_title,
                "manual_sheet_url": (
                    f"{request.path}?mode=manual-report{kind.tab_suffix}"
                    + (
                        f"&shop_id={selected_shop.pk}"
                        if selected_shop
                        else ""
                    )
                ),
            },
        )

    report = (
        kind.build_rows(
            shop=selected_shop,
            day_start=day_start,
            day_end=day_end,
            report_date=report_date,
        )
        if selected_shop is not None
        else {"rows": [], "row_count": 0, "saved_count": 0, "last_saved": None,
              "totals": {}}
    )

    approval = kind.approval_for(
        shop=selected_shop, report_date=report_date, sheet=sheet
    )
    manual_approval = None
    if approval is not None:
        payload = approval.payload or {}
        shop_label = payload.get("shop_label") or (
            selected_shop.name if selected_shop else ""
        )
        manual_approval = {
            "approved_by": payload.get("approved_by") or "—",
            "approved_at": payload.get("approved_at") or "",
            "requested_by": payload.get("requested_by") or "",
            "print_url": f"{_report_url()}&print=1&paper=a4&auto=1",
            "pdf_url": f"{_report_url()}&download=1",
            "pdf_name": _manual_report_pdf_name(
                shop_label, report_date, sheet
            ),
        }

    return render(
        request,
        "items/manual_report.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "page_sidebar": page_sidebar,
            "manual_shops": shops,
            "selected_shop": selected_shop,
            "manual_date": report_date,
            "manual_date_value": report_date.isoformat(),
            "manual_sheet": sheet,
            "manual_sheet_label": (
                "Expected" if sheet == "expected" else "Purchases"
            ),
            "manual_approval": manual_approval,
            "manual_report": report,
            "manual_can_edit": can_edit,
            "manual_tab": "shelf" if kind.tab_suffix else "",
            "manual_doc_title": kind.doc_title,
            "manual_sheet_tabs": [
                {
                    "key": "purchases",
                    "label": "Purchases",
                    "icon": "package-plus",
                    "url": _report_url(for_sheet="purchases"),
                    "active": sheet == "purchases",
                },
                {
                    "key": "expected",
                    "label": "Expected",
                    "icon": "clipboard-check",
                    "url": _report_url(for_sheet="expected"),
                    "active": sheet == "expected",
                },
            ],
        },
    )


def _shelf_changes_page(
    request,
    profile,
    meta,
    module,
    *,
    shops,
    selected_shop_ids,
    can_shelf_stock,
):
    """Recent shelf changes — the editable shelf transaction log.

    Moved off the stock-in/out panels: one row per ``ShelfStockMovement``
    in the filtered period across the in-scope shelf shops. The pencil
    opens the shared edit modal, which posts
    ``shelf_action=edit_movement:<pk>`` back to this page — the regular
    ``_stock_shelf_post`` handler runs it through ``update_shelf_movement``
    and redirects back here (``mode`` is preserved by ``_next``).
    """
    from employees.workspace import sidebar_for_stock_management

    from .models import (
        ShelfStockMovementType,
        StockOutReason,
        StockPaymentStatus,
    )
    from .shelf_stock_services import shelf_movements_in_period

    range_type, day_start, day_end, filter_context = _report_range_bounds(
        request
    )
    shops_by_id = {shop.pk: shop for shop in shops}
    report_shops = [
        shops_by_id[pk] for pk in selected_shop_ids if pk in shops_by_id
    ] or list(shops)

    report_params = {"range": range_type}
    if len(report_shops) == 1:
        report_params["shop_id"] = report_shops[0].pk
    if range_type == "day":
        report_params["date"] = filter_context.get("report_date_value")
    elif range_type == "period":
        report_params["date_from"] = filter_context.get("report_date_from")
        report_params["date_to"] = filter_context.get("report_date_to")
    elif range_type == "month":
        report_params["month"] = filter_context.get("report_month_value")
    elif range_type == "year":
        report_params["year"] = (filter_context.get("report_year_value") or "")[:4]

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="shelf-changes",
        shop_ids=selected_shop_ids,
        report_params=report_params,
        profile=profile,
        shelf_tab=True,
        minimal=True,
    )
    movements = shelf_movements_in_period(
        shops=report_shops, day_start=day_start, day_end=day_end
    )
    # Trade-out rows that stocked portions into the store can't re-derive
    # those legs — their qty stays locked (same rule update_shelf_movement
    # enforces); the flag lets the modal disable the qty input up front.
    from django.db.models import prefetch_related_objects

    prefetch_related_objects(movements, "shelf_item__portion_targets")
    for move in movements:
        move.qty_locked = (
            move.movement_type == ShelfStockMovementType.OUT
            and move.reason == StockOutReason.TRADE_OUT
            and bool(move.shelf_item.portion_targets.all())
        )
    changes_shop = report_shops[0] if len(report_shops) == 1 else None

    return render(
        request,
        "items/shelf_changes.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "page_sidebar": page_sidebar,
            "stock_mode": "shelf-changes",
            "shelf_tab": True,
            "filter_shops": shops,
            "selected_shop_ids": {
                shop.pk for shop in report_shops if len(report_shops) == 1
            },
            "shelf_shop": changes_shop,
            "shelf_movements": movements,
            "can_shelf_stock": can_shelf_stock,
            "payment_status_choices": StockPaymentStatus.choices,
            "reason_choices": StockOutReason.choices,
            "report_range_label": {
                "day": "Single day",
                "period": "Period",
                "month": "Month",
                "year": "Year",
                "last30": "Last 30 days",
            }[range_type],
            **filter_context,
        },
    )


def _usage_report_page(
    request,
    profile,
    meta,
    module,
    *,
    shops,
    selected_shop_ids,
):
    """Shelf usage report — the system-autofilled day sheet.

    Every figure comes from records: opening/closing from each item's
    balance trail, in from the period's recorded stock-ins, expected
    usage from linked-item sales (sold ÷ portions per shelf unit),
    stocked out from real OUT movements and traded out from the
    trade-out legs. Difference is what left the shelf beyond what
    sales explain. Read-only — the editable version is the manual
    report.
    """
    from urllib.parse import urlencode

    from django.utils import timezone as dj_timezone

    from employees.workspace import sidebar_for_stock_management

    from .shelf_manual_report import (
        build_usage_report_days,
        build_usage_report_rows,
    )

    range_type, day_start, day_end, filter_context = _report_range_bounds(
        request
    )
    shops_by_id = {shop.pk: shop for shop in shops}
    report_shops = [
        shops_by_id[pk] for pk in selected_shop_ids if pk in shops_by_id
    ] or list(shops)

    report_params = {"range": range_type}
    if len(report_shops) == 1:
        report_params["shop_id"] = report_shops[0].pk
    if range_type == "day":
        report_params["date"] = filter_context.get("report_date_value")
    elif range_type == "period":
        report_params["date_from"] = filter_context.get("report_date_from")
        report_params["date_to"] = filter_context.get("report_date_to")
    elif range_type == "month":
        report_params["month"] = filter_context.get("report_month_value")
    elif range_type == "year":
        report_params["year"] = (filter_context.get("report_year_value") or "")[:4]

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="usage-report",
        shop_ids=selected_shop_ids,
        report_params=report_params,
        profile=profile,
        shelf_tab=True,
        minimal=True,
    )
    usage_shop = report_shops[0] if len(report_shops) == 1 else None
    range_label = {
        "day": "Single day",
        "period": "Period",
        "month": "Month",
        "year": "Year",
        "last30": "Last 30 days",
    }[range_type]
    period_label = (
        (filter_context.get("report_period_label") or "").strip() or "—"
    )

    # Multi-day ranges open on a per-day index; ?day=<date> drills into
    # that day's usage sheet. A day range is already a single day.
    usage_day = (
        _parse_share_day(request.GET.get("day"))
        if range_type != "day"
        else None
    )
    usage_days = None
    usage_report = None
    usage_day_index_url = ""
    usage_day_label = ""
    if range_type != "day" and usage_day is None:
        usage_days = build_usage_report_days(
            shops=report_shops, day_start=day_start, day_end=day_end
        )
        base_params = {
            "mode": "usage-report",
            "tab": "shelf",
            **report_params,
        }
        for row in usage_days["rows"]:
            row["url"] = (
                f"{request.path}?"
                f"{urlencode({**base_params, 'day': row['day_iso']})}"
            )
        usage_caption = f"{range_label} · {period_label}"
    else:
        if usage_day is not None:
            from datetime import datetime, time, timedelta

            tz = dj_timezone.get_current_timezone()
            day_start = dj_timezone.make_aware(
                datetime.combine(usage_day, time.min), tz
            )
            day_end = day_start + timedelta(days=1)
            usage_day_label = usage_day.strftime("%a %d %b %Y")
            usage_day_index_url = (
                f"{request.path}?"
                f"{urlencode({'mode': 'usage-report', 'tab': 'shelf', **report_params})}"
            )
            usage_caption = f"Single day · {usage_day_label}"
        else:
            usage_caption = f"{range_label} · {period_label}"
        usage_report = build_usage_report_rows(
            shops=report_shops, day_start=day_start, day_end=day_end
        )

    return render(
        request,
        "items/usage_report.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "page_sidebar": page_sidebar,
            "filter_shops": shops,
            "selected_shop_ids": {
                shop.pk for shop in report_shops if len(report_shops) == 1
            },
            "usage_shop": usage_shop,
            "usage_days": usage_days,
            "usage_report": usage_report,
            "usage_caption": usage_caption,
            "usage_day_label": usage_day_label,
            "usage_day_index_url": usage_day_index_url,
            "report_range_label": range_label,
            **filter_context,
        },
    )


def _manual_report_redate(
    request,
    profile,
    *,
    shop,
    report_date,
    can_edit,
    kind,
):
    """Move a saved manual-report day to another date.

    Posted from the saved-day report view (?list=saved&view=1) — needs
    edit permission, and the target day must have no saved lines yet.
    On success the user lands back on the report view at the new date.
    """
    from datetime import date as _date

    archive_url = (
        f"{request.path}?mode=manual-report{kind.tab_suffix}&list=saved"
    )
    if shop is not None:
        archive_url += f"&shop_id={shop.pk}"

    def _view_url(for_date):
        return f"{archive_url}&date={for_date.isoformat()}&view=1"

    back_url = _view_url(report_date)
    if shop is None:
        messages.error(request, "Pick a shop first.")
        return redirect(archive_url)
    if not can_edit:
        messages.error(
            request,
            "You do not have permission to update the manual report.",
        )
        return redirect(back_url)
    raw = (request.POST.get("new_date") or "").strip()
    try:
        new_date = _date.fromisoformat(raw)
    except ValueError:
        new_date = None
    if new_date is None:
        messages.error(
            request, "Pick a valid date to move the report to."
        )
        return redirect(back_url)
    if new_date == report_date:
        messages.error(
            request, "The report is already saved under that date."
        )
        return redirect(back_url)
    try:
        moved = kind.move_day(
            shop=shop,
            report_date=report_date,
            new_date=new_date,
            actor=profile,
        )
    except ValueError:
        messages.error(
            request,
            f"A saved report already exists for {new_date:%d %b %Y} "
            "— edit that day instead.",
        )
        return redirect(back_url)
    if not moved:
        messages.error(request, "No saved report for that shop and day.")
        return redirect(archive_url)
    messages.success(
        request,
        f"Report moved to {new_date:%d %b %Y} — {moved} "
        f"line{'s' if moved != 1 else ''} re-dated.",
    )
    return redirect(_view_url(new_date))


def _manual_report_saved_view(
    request,
    profile,
    meta,
    module,
    *,
    page_sidebar,
    shops,
    shop,
    report_date,
    day_start,
    day_end,
    can_edit,
    kind,
):
    """Read-only report page for one saved manual-report day.

    Opened from the saved-days archive (?list=saved&view=1) — lists the
    day's saved lines only, with the approval state plus print / share /
    edit actions matching the archive row.
    """
    from .shelf_manual_report import (
        _money_display,
        _profile_label,
        _qty_display,
        _signed_display,
    )

    archive_url = (
        f"{request.path}?mode=manual-report{kind.tab_suffix}&list=saved"
    )
    if shop is not None:
        archive_url += f"&shop_id={shop.pk}"
    view_url = f"{archive_url}&date={report_date.isoformat()}&view=1"
    view_editing = bool(
        can_edit and (request.GET.get("edit") or "").strip() == "1"
    )

    entries = (
        kind.entry_model.objects.filter(shop=shop, report_date=report_date)
        .select_related("updated_by__user")
        .order_by("-updated_at")
    )
    if shop is None or not entries.exists():
        messages.error(request, "No saved report for that shop and day.")
        return redirect(archive_url)

    view_report = kind.build_rows(
        shop=shop,
        day_start=day_start,
        day_end=day_end,
        report_date=report_date,
    )
    # The report page lists the day's saved lines only — same scope as
    # the approved/printed document.
    view_rows = [row for row in view_report["rows"] if row["saved"]]

    # Lines where quantities actually moved that day (purchases/usage
    # entered, or closing ≠ opening) sort to the top under their own
    # group; straight carryover lines sink into "No movement".
    def _moved(row):
        return (
            row["purchases"] != 0
            or row["usage"] != 0
            or row["closing"] != row["opening"]
        )

    for row in view_rows:
        row["moved"] = _moved(row)
    moved_rows = [row for row in view_rows if row["moved"]]
    still_rows = [row for row in view_rows if not row["moved"]]
    view_rows = moved_rows + still_rows
    view_groups = [
        {"label": "Stock moved", "icon": "trending-up", "rows": moved_rows},
        {"label": "No movement", "icon": "minus", "rows": still_rows},
    ]
    view_groups = [group for group in view_groups if group["rows"]]
    sums = {
        key: sum((row[key] for row in view_rows), Decimal("0"))
        for key in (
            "opening",
            "purchases",
            "total_purchases",
            "usage",
            "total_sales",
            "variation_purchases",
            "closing",
        )
    }

    day_key = f"{shop.pk}-{report_date.isoformat()}"
    sheet_url = (
        f"{request.path}?mode=manual-report{kind.tab_suffix}"
        f"&shop_id={shop.pk}&date={report_date.isoformat()}"
    )

    approval = kind.approval_for(
        shop=shop, report_date=report_date, sheet="purchases"
    )
    view_approval = None
    if approval is not None:
        payload = approval.payload or {}
        view_approval = {
            "approved_by": payload.get("approved_by") or "—",
            "approved_at": payload.get("approved_at") or "",
            "requested_by": payload.get("requested_by") or "",
        }
    last_entry = entries.first()
    prepared_by = (view_approval or {}).get("requested_by") or (
        _profile_label(last_entry.updated_by) if last_entry else ""
    )

    return render(
        request,
        "items/manual_report_view.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "page_sidebar": page_sidebar,
            "manual_shops": shops,
            "selected_shop": shop,
            "view_shop": shop,
            "view_date": report_date,
            "view_date_value": report_date.isoformat(),
            "view_rows": view_rows,
            "view_groups": view_groups,
            "view_moved": len(moved_rows),
            "view_count": len(view_rows),
            "view_last_saved": view_report["last_saved"],
            "view_totals": {
                "opening_display": _qty_display(sums["opening"]),
                "purchases_display": _qty_display(sums["purchases"]),
                "total_display": _qty_display(sums["total_purchases"]),
                "usage_display": _qty_display(sums["usage"]),
                "total_sales_display": _money_display(
                    sums["total_sales"]
                ),
                "variation": sums["variation_purchases"],
                "variation_display": _signed_display(
                    sums["variation_purchases"]
                ),
                "closing_display": _qty_display(sums["closing"]),
            },
            "view_approval": view_approval,
            "view_prepared_by": prepared_by,
            "view_can_edit": can_edit,
            "view_editing": view_editing,
            "view_url": view_url,
            "manual_tab": "shelf" if kind.tab_suffix else "",
            "view_back_url": archive_url,
            "view_sheet_url": sheet_url,
            "view_edit_url": f"{view_url}&edit=1",
            # approve_day reopens the archive's share modal on this day —
            # unapproved days get the approve form, approved days the
            # print / PDF / WhatsApp actions.
            "view_share_url": f"{archive_url}&approve_day={day_key}",
            "view_print_url": (
                f"{sheet_url}&print=1&paper=a4&auto=1"
            ),
            "view_pdf_url": f"{sheet_url}&download=1",
            "view_pdf_name": _manual_report_pdf_name(
                shop.name, report_date, "purchases"
            ),
        },
    )


def _manual_report_pdf_name(shop_label, report_date, sheet) -> str:
    import re

    safe_shop = (
        re.sub(r"[^\w\-]+", "-", shop_label or "", flags=re.UNICODE)
        .strip("-")
        .lower()
        or "shop"
    )
    return (
        f"manual-report-{safe_shop}-{report_date.isoformat()}-{sheet}.pdf"
    )


def _manual_report_approve(
    request,
    profile,
    *,
    shop,
    report_date,
    sheet,
    day_start,
    day_end,
    next_url,
    from_saved=False,
    kind,
):
    """Second-employee sign-off for the manual report print/share.

    The approver signs in with their employee ID + password (must be a
    different active employee); on success the saved sheet is frozen into
    the scope's ``*ManualReportApproval.payload`` — the document that
    prints. ``from_saved`` posts come from the saved-days archive and
    return there with ``?approve_day`` / ``?approved_day`` set so its
    share modal reopens on that day.
    """
    import re

    from django.contrib.auth import authenticate

    from employees.access import get_profile
    from employees.throttle import get_client_ip, is_rate_limited

    if from_saved and shop is not None:
        day_key = f"{shop.pk}-{report_date.isoformat()}"
        retry_url = f"{next_url}&approve_day={day_key}"
        success_url = f"{next_url}&approved_day={day_key}"
    else:
        retry_url = f"{next_url}&approve=1"
        success_url = f"{next_url}&approved=1"
    if shop is None:
        messages.error(request, "Pick a shop first.")
        return redirect(next_url)

    approver_id = re.sub(r"\D+", "", request.POST.get("approver_id", ""))[:6]
    password = request.POST.get("approver_password", "")
    if len(approver_id) != 6 or not password:
        messages.error(
            request,
            "Approver must enter their 6-digit employee ID and password.",
        )
        return redirect(retry_url)

    if is_rate_limited(
        "login", f"manual-approve:{get_client_ip(request)}:{approver_id}"
    ):
        messages.error(
            request,
            "Too many approval attempts — wait a moment and try again.",
        )
        return redirect(retry_url)

    user = authenticate(request, username=approver_id, password=password)
    approver = get_profile(user) if user is not None else None
    if approver is None or not approver.is_active_employee:
        messages.error(
            request,
            "Invalid employee ID or password — approval not recorded.",
        )
        return redirect(retry_url)
    if approver.pk == profile.pk:
        messages.error(
            request,
            "Another employee must approve — you can't approve your own "
            "report.",
        )
        return redirect(retry_url)

    report = kind.build_rows(
        shop=shop,
        day_start=day_start,
        day_end=day_end,
        report_date=report_date,
    )
    if not any(row.get("saved") for row in report.get("rows") or []):
        messages.error(
            request,
            "Nothing to approve — save the sheet's lines first.",
        )
        return redirect(next_url)
    approval = kind.approve(
        shop=shop,
        report_date=report_date,
        sheet=sheet,
        report=report,
        requester=profile,
        approver=approver,
    )
    approved_by = (approval.payload or {}).get("approved_by") or (
        approver.employee_id
    )
    messages.success(
        request,
        f"Report approved by {approved_by} — it can now be printed or "
        "shared.",
    )
    return redirect(success_url)


def _manual_report_output(
    request,
    *,
    shop,
    report_date,
    sheet,
    paper,
    download,
    auto_print,
    report_url,
    kind,
):
    """Print sheet / A4 PDF of the approved manual report snapshot."""
    from .movement_page import (
        _company_pdf_meta,
        _movement_estimate_payload,
        _movement_print_tables,
    )

    approval = kind.approval_for(
        shop=shop, report_date=report_date, sheet=sheet
    )
    payload = approval.payload if approval is not None else {}
    if not payload.get("rows"):
        messages.error(
            request,
            "Another employee must approve this report before it can be "
            "printed or shared.",
        )
        return redirect(f"{report_url}&approve=1")

    shop_label = payload.get("shop_label") or (
        shop.name if shop is not None else ""
    )
    sheet_label = payload.get("sheet_label") or sheet
    filename = _manual_report_pdf_name(shop_label, report_date, sheet)
    approved_line = f"Approved by {payload.get('approved_by') or '—'}"
    if payload.get("approved_at"):
        approved_line += f" · {payload['approved_at']}"
    generated_at = approval.updated_at

    document = {
        "filename": filename,
        "page_mode": "report",
        "report_kind": "actual",
        "period_label": payload.get("period_label") or "",
        "shop_label": shop_label,
        "event_filter_label": "Manual report",
        "view_label": sheet_label,
        "generated_at": generated_at,
        "item_count": payload.get("item_count") or 0,
        "report_table_title": f"{kind.doc_title} — {sheet_label} sheet",
        "report_table_subtitle": approved_line,
        "report_numeric_from": 1,
        "report_headers": payload.get("headers") or [],
        "report_rows": payload.get("rows") or [],
    }
    meta = _company_pdf_meta()
    if download:
        pdf_bytes = build_stock_report_pdf(
            company_name=meta["company_name"],
            page_mode="report",
            period_label=document["period_label"],
            event_filter_label="Manual report",
            view_label=sheet_label,
            shop_label=shop_label,
            report_kind="actual",
            generated_at=generated_at,
            logo_path=meta["logo_path"],
            company_phone=meta["company_phone"],
            company_email=meta["company_email"],
            company_location=meta["company_location"],
            report_headers=document["report_headers"],
            report_rows=document["report_rows"],
            report_numeric_from=1,
            title_override=kind.doc_title.title(),
            approval_label=payload.get("approved_by") or "",
        )
        return _stock_report_pdf_response(
            filename=filename, pdf_bytes=pdf_bytes
        )

    estimate = _movement_estimate_payload(
        document,
        document["report_rows"],
        count_unit="item",
        kind_label=kind.doc_title,
    )
    context = {
        "document": document,
        "tables": _movement_print_tables(document),
        "paper": paper,
        "kicker": "Stock management · Manual report",
        "count_unit": "item",
        "title": kind.doc_title,
        "subtitle": (
            f"{shop_label} · {document['period_label']} · "
            f"{sheet_label} sheet"
        ),
        "movement_count": document["item_count"],
        "a4_page_estimate": estimate["a4_page_estimate"],
        "printed_at": generated_at,
        "company_name": meta["company_name"],
        "company_phone": meta["company_phone"],
        "company_email": meta["company_email"],
        "company_location": meta["company_location"],
        "auto_print": auto_print,
        # Extras for the branded manual-report sheet
        "item_count": document["item_count"],
        "period_label": document["period_label"],
        "sheet_label": sheet_label,
        "shop_label": shop_label,
        "approved_by": payload.get("approved_by") or "—",
        "approved_at": payload.get("approved_at") or "",
        "requested_by": payload.get("requested_by") or "",
    }
    # Thermal paper keeps the compact shared sheet; A4 gets the branded one.
    if paper in ("80", "58"):
        context["subtitle"] += f" — {approved_line}"
        return render(request, "items/movement_report_print.html", context)
    return render(request, "items/manual_report_print.html", context)


def _shelf_requisition_dispatch(
    request,
    profile,
    meta,
    module,
    *,
    mode,
    shops,
    selected_shop,
    page_sidebar,
    can_shelf_stock,
    req_kind="shelf",
):
    """Requisitions: the submitted list and the standalone printable doc
    with issue / cancel actions.

    ``req_kind`` is ``"shelf"`` (``tab=shelf`` — shelf-mode shops) or
    ``"item"`` (no tab — stock-tracking shops). ``can_shelf_stock`` is the
    kind's raise/action flag — the caller passes the shelf-stock
    permission for shelf requisitions and the stock-management in/out
    permission for item ones. Stock never moves — the printed sheet is
    the record.
    """
    from django.contrib import messages
    from django.core.exceptions import ValidationError
    from django.http import JsonResponse
    from django.shortcuts import redirect, render

    from shops.services import get_company_profile

    from .models import ShelfRequisition, ShelfRequisitionStatus
    from employees.store_stock_views import _actor_label

    from .shelf_requisition import (
        apply_requisition_action,
        approve_requisition,
        create_requisition,
        document_from_requisition,
        item_requisition_context,
        list_requisitions,
        parse_requisition_date,
        parse_requisition_lines,
        posted_pending_draft,
        profile_can_approve_requisition,
        profile_can_edit_requisition,
        requisition_edit_context,
        requisition_in_scope,
        requisition_pdf_filename,
        requisition_pdf_response,
        requisition_row_share_text,
        requisition_share_text,
        resolve_requisition_approver,
        shelf_option_for_item,
        shelf_requisition_context,
        submit_requisition,
        update_requisition_draft,
        update_requisition_lines,
        whatsapp_share_url,
    )

    is_shelf_req = req_kind == "shelf"
    scope = (
        [selected_shop]
        if selected_shop is not None and selected_shop in shops
        else list(shops)
    )
    req_shop = scope[0] if len(scope) == 1 else None
    kind_tab = "&tab=shelf" if is_shelf_req else ""

    def _doc_url(req):
        return (
            f"{request.path}?mode=requisition-doc{kind_tab}&req={req.pk}"
        )

    list_url = f"{request.path}?mode=requisitions{kind_tab}"
    if req_shop is not None:
        list_url += f"&shop_id={req_shop.pk}"

    if mode == "requisition":
        return redirect(list_url)

    can_approve_role = profile_can_approve_requisition(profile)
    can_edit_role = profile_can_edit_requisition(profile)

    def _can_edit(req):
        """Approver roles (or the raiser while it's still pending) may
        fix the details and prices."""
        return can_edit_role or (
            req.requested_by_id == profile.pk
            and req.status == ShelfRequisitionStatus.PENDING
        )

    def _resolve_req():
        """The posted/`?req=` requisition — or a redirect when the doc is
        opened under the wrong kind's tab (a shared shelf link opened
        without ``tab=shelf`` lands on its own kind)."""
        raw_req = (
            request.POST.get("req") or request.GET.get("req") or ""
        ).strip()
        req = (
            ShelfRequisition.objects.filter(pk=int(raw_req)).first()
            if raw_req.isdigit()
            else None
        )
        if req is None:
            messages.error(request, "That requisition was not found.")
            return None
        if req.kind != req_kind:
            tab = "&tab=shelf" if req.kind == "shelf" else ""
            return redirect(
                f"{request.path}?mode={mode}{tab}&req={req.pk}"
            )
        if not requisition_in_scope(req, shops, profile):
            messages.error(request, "That requisition was not found.")
            return None
        return req

    # ── Edit: approver roles fix lines / prices before issue ──
    if mode == "requisition-edit":
        req = _resolve_req()
        if not isinstance(req, ShelfRequisition):
            return req or redirect(list_url)
        if req.status not in (
            ShelfRequisitionStatus.PENDING,
            ShelfRequisitionStatus.SUBMITTED,
        ):
            messages.error(
                request,
                f"Requisition {req.number} is already "
                f"{req.get_status_display().lower()} — it can't be "
                "edited.",
            )
            return redirect(_doc_url(req))
        if not _can_edit(req):
            messages.error(
                request,
                "Only accounts, a cashier or a manager can edit "
                "requisitions.",
            )
            return redirect(_doc_url(req))
        if request.method == "POST":
            try:
                lines = parse_requisition_lines(
                    request.POST, scope, kind=req_kind
                )
                update_requisition_lines(
                    req,
                    lines=lines,
                    note=request.POST.get("req_note") or "",
                    req_date=parse_requisition_date(request.POST),
                )
                messages.success(
                    request, f"Requisition {req.number} updated."
                )
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
            return redirect(_doc_url(req))
        from .shelf_stock_services import SHELF_UNIT_CHOICES

        req_ctx = requisition_edit_context(req, shops=scope)
        req_ctx.update(
            {
                "req_options_json": json.dumps(req_ctx["req_options"]),
                "shelf_unit_choices": SHELF_UNIT_CHOICES,
                "req_edit_action_url": _doc_url(req),
                "req_back_url": _doc_url(req),
            }
        )
        return render(
            request,
            "items/stock_management.html",
            {
                "profile": profile,
                "meta": {
                    "title": f"Edit requisition {req.number}",
                    "headline": f"Edit requisition {req.number}",
                    "summary": (
                        "Fix the line details and prices, then save — "
                        "the goods are issued only after approval."
                    ),
                    "icon": "files",
                },
                "module": module,
                "page_sidebar": page_sidebar,
                "stock_mode": "requisition-edit",
                "stock_tab": "shelf" if is_shelf_req else "items",
                "shops": shops,
                "all_shops": shops,
                "selected_shop": req_shop,
                "requisition": req,
                "can_shelf_stock": can_shelf_stock,
                **req_ctx,
            },
        )

    # ── Submitted document: printable page + issue / cancel actions ──
    if mode == "requisition-doc":
        req = _resolve_req()
        if not isinstance(req, ShelfRequisition):
            return req or redirect(list_url)
        if request.method == "POST":
            action = (request.POST.get("req_action") or "").strip().lower()
            if action in ("approve", "edit"):
                # A valid approver staff ID authorises approval on its
                # own; editing needs an approver role (or the raiser
                # while it is still pending).
                allowed = True if action == "approve" else _can_edit(req)
            else:
                allowed = can_shelf_stock
            if not allowed:
                messages.error(
                    request,
                    "You do not have permission to action requisitions.",
                )
                return redirect(_doc_url(req))
            try:
                if action == "approve":
                    messages.success(
                        request,
                        approve_requisition(
                            req,
                            actor=profile,
                            code=(
                                request.POST.get("req_approver_code") or ""
                            ),
                        ),
                    )
                elif action == "edit":
                    lines = parse_requisition_lines(
                        request.POST, scope, kind=req_kind
                    )
                    update_requisition_lines(
                        req,
                        lines=lines,
                        note=request.POST.get("req_note") or "",
                        req_date=parse_requisition_date(request.POST),
                    )
                    messages.success(
                        request,
                        f"Requisition {req.number} updated.",
                    )
                else:
                    messages.success(
                        request,
                        apply_requisition_action(
                            req,
                            action=request.POST.get("req_action"),
                            actor=profile,
                        ),
                    )
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
            return redirect(_doc_url(req))
        document = document_from_requisition(req, get_company_profile())
        if (request.GET.get("download") or "").strip():
            return requisition_pdf_response(document, get_company_profile())
        share_text = requisition_share_text(
            document, request.build_absolute_uri(_doc_url(req))
        )
        document["share_text"] = share_text
        document["whatsapp_url"] = whatsapp_share_url(share_text)
        document["pdf_url"] = f"{_doc_url(req)}&download=1"
        document["pdf_filename"] = requisition_pdf_filename(document)
        editable = req.status in (
            ShelfRequisitionStatus.PENDING,
            ShelfRequisitionStatus.SUBMITTED,
        ) and _can_edit(req)
        return render(
            request,
            "items/shelf_requisition_print.html",
            {
                "document": document,
                "company_name": document["company_name"],
                "back_url": list_url,
                "can_approve": True,
                "can_issue": can_shelf_stock,
                "can_edit": editable,
                "edit_url": (
                    f"{request.path}?mode=requisition-edit{kind_tab}"
                    f"&req={req.pk}"
                    if editable
                    else ""
                ),
                "approve_self": (
                    can_approve_role
                    and req.requested_by_id != profile.pk
                ),
                "action_url": _doc_url(req),
            },
        )

    # ── Submitted list: the shared inbox ──
    if mode == "requisitions":
        if request.method == "POST":
            # Verify the approver's staff ID — modal step before submit.
            if (request.POST.get("req_verify") or "").strip():
                code = (
                    request.POST.get("login_code")
                    or request.POST.get("req_approver_code")
                    or request.POST.get("employee_code")
                    or ""
                ).strip()
                draft = posted_pending_draft(
                    request.POST, profile=profile, kind=req_kind
                )
                try:
                    approver = resolve_requisition_approver(
                        code,
                        requested_by_id=(
                            draft.requested_by_id if draft else profile.pk
                        ),
                    )
                except ValidationError as exc:
                    return JsonResponse(
                        {"ok": False, "error": " ".join(exc.messages)},
                        status=400,
                    )
                name = (
                    approver.user.get_full_name() or approver.user.username
                )
                return JsonResponse(
                    {
                        "ok": True,
                        "employee_id": approver.employee_id,
                        "name": name,
                        "message": (
                            f"Approved by {name} ({approver.employee_id})."
                        ),
                    }
                )

            # Generate link: save a pending draft, return the doc URL.
            if (request.POST.get("req_generate") or "").strip():
                if not can_shelf_stock:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": (
                                "You do not have permission to raise "
                                "requisitions."
                            ),
                        },
                        status=403,
                    )
                try:
                    lines = parse_requisition_lines(
                        request.POST, scope, kind=req_kind
                    )
                except ValidationError as exc:
                    return JsonResponse(
                        {"ok": False, "error": " ".join(exc.messages)},
                        status=400,
                    )
                draft = posted_pending_draft(
                    request.POST, profile=profile, kind=req_kind
                )
                note = request.POST.get("req_note") or ""
                if draft is not None:
                    req = update_requisition_draft(
                        draft, lines=lines, note=note
                    )
                else:
                    line_shops = sorted(
                        {
                            line["shop_name"]
                            for line in lines
                            if line["shop_name"]
                        }
                    )
                    req = create_requisition(
                        lines=lines,
                        shop=req_shop,
                        shop_label=(
                            req_shop.name
                            if req_shop
                            else ", ".join(line_shops)
                        )
                        or ("Shelf shops" if is_shelf_req else "All shops"),
                        note=note,
                        requested_by=profile,
                        requested_by_label=_actor_label(profile),
                        status=ShelfRequisitionStatus.PENDING,
                        kind=req_kind,
                    )
                doc_url = request.build_absolute_uri(_doc_url(req))
                return JsonResponse(
                    {
                        "ok": True,
                        "pk": req.pk,
                        "number": req.number,
                        "doc_url": doc_url,
                        "pdf_url": f"{doc_url}&download=1",
                        "pdf_filename": (
                            f"{req.number or 'requisition'}.pdf"
                        ),
                        "whatsapp_url": whatsapp_share_url(
                            requisition_row_share_text(req, doc_url)
                        ),
                    }
                )

            # Register a shelf item from the editor — the picker offers
            # it when the typed name isn't on the shelf list (shelf
            # requisitions only; item requisitions pick catalog items).
            if is_shelf_req and (
                request.POST.get("req_register") or ""
            ).strip():
                if not can_shelf_stock:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": (
                                "You do not have permission to register "
                                "shelf items."
                            ),
                        },
                        status=403,
                    )
                from .shelf_stock_services import register_shelf_item

                shops_by_id = {str(s.pk): s for s in scope}
                target = shops_by_id.get(
                    (request.POST.get("req_reg_shop") or "").strip()
                )
                if target is None:
                    target = req_shop
                if target is None:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": (
                                "Pick the shop the item belongs to."
                            ),
                        },
                        status=400,
                    )
                try:
                    item = register_shelf_item(
                        shop=target,
                        actor=profile,
                        name=request.POST.get("req_reg_name"),
                        unit=request.POST.get("req_reg_unit"),
                    )
                except ValidationError as exc:
                    return JsonResponse(
                        {"ok": False, "error": " ".join(exc.messages)},
                        status=400,
                    )
                return JsonResponse(
                    {
                        "ok": True,
                        "item": shelf_option_for_item(item),
                        "message": (
                            f"“{item.name}” added to the shelf list."
                        ),
                    }
                )

            if not (request.POST.get("req_submit") or "").strip():
                return redirect(list_url)
            if not can_shelf_stock:
                messages.error(
                    request,
                    "You do not have permission to raise requisitions.",
                )
                return redirect(list_url)
            try:
                lines = parse_requisition_lines(
                    request.POST, scope, kind=req_kind
                )
                draft = posted_pending_draft(
                    request.POST, profile=profile, kind=req_kind
                )
                approver = resolve_requisition_approver(
                    request.POST.get("req_approver_code") or "",
                    requested_by_id=(
                        draft.requested_by_id if draft else profile.pk
                    ),
                )
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
                return redirect(list_url)
            note = request.POST.get("req_note") or ""
            if draft is not None:
                req = submit_requisition(
                    draft, approver=approver, lines=lines, note=note
                )
            else:
                line_shops = sorted(
                    {line["shop_name"] for line in lines if line["shop_name"]}
                )
                req = create_requisition(
                    lines=lines,
                    shop=req_shop,
                    shop_label=(
                        req_shop.name if req_shop else ", ".join(line_shops)
                    )
                    or ("Shelf shops" if is_shelf_req else "All shops"),
                    note=note,
                    requested_by=profile,
                    requested_by_label=_actor_label(profile),
                    kind=req_kind,
                )
                submit_requisition(req, approver=approver)
            messages.success(
                request,
                f"Requisition {req.number} approved and submitted to the "
                "store managers and accounts.",
            )
            return redirect(_doc_url(req))
        req_ctx = {}
        if can_shelf_stock:
            # The register popup composes the requisition inline — same
            # editor as the shop page, seeded with the scope's items.
            from .shelf_stock_services import SHELF_UNIT_CHOICES

            context_fn = (
                shelf_requisition_context
                if is_shelf_req
                else item_requisition_context
            )
            req_ctx = context_fn(shops=scope, selected_shop=req_shop)
            req_ctx.update(
                {
                    "req_options_json": json.dumps(req_ctx["req_options"]),
                    "req_actor": _actor_label(profile),
                    "req_shop_label": (
                        req_shop.name
                        if req_shop
                        else (
                            "your shelf shops" if is_shelf_req else "your shops"
                        )
                    ),
                    "req_back_url": "",
                    "req_note": "",
                    "shelf_unit_choices": SHELF_UNIT_CHOICES,
                    "requisition_modal": True,
                }
            )
        kind_label = "Shelf" if is_shelf_req else "Item"
        return render(
            request,
            "items/stock_management.html",
            {
                "profile": profile,
                "meta": {
                    "title": f"{kind_label} requisitions",
                    "headline": f"{kind_label} requisitions",
                    "summary": (
                        f"Requisitions raised on the {kind_label.lower()} "
                        "stock pages — open one to print it or mark it "
                        "issued."
                    ),
                    "icon": "files",
                },
                "module": module,
                "page_sidebar": page_sidebar,
                "stock_mode": "requisitions",
                "stock_tab": "shelf" if is_shelf_req else "items",
                "shops": shops,
                "all_shops": shops,
                "selected_shop": req_shop,
                "requisition_rows": list_requisitions(
                    shops=shops,
                    profile=profile,
                    only_shop=req_shop,
                    url_for=_doc_url,
                    kind=req_kind,
                ),
                "can_shelf_stock": can_shelf_stock,
                **req_ctx,
            },
        )


def _shelf_stock_action_tabs(
    request,
    profile,
    *,
    mode,
    selected_shop=None,
    selected_shop_ids=(),
    requested_from_id="",
):
    """Tab bar for the Shelf stock tab pages.

    The sidebar collapses the shelf in / out / transfer / trade links into one
    "Shelf stock" entry — these tabs carry the switching between those pages,
    keeping the current shop scope where it applies.
    """
    from employees.module_permissions import employee_may
    from employees.workspace import stock_management_url

    flow_key = (request.GET.get("flow") or "").strip().lower()
    active_key = (
        "trade"
        if mode == "request" and flow_key in ("trade_out", "trade_in")
        else mode
    )
    selected_shop_id = selected_shop.pk if selected_shop is not None else ""

    def _tab_url(tab_mode, *, flow=""):
        if tab_mode in ("in", "out"):
            url = stock_management_url(
                profile.role, tab_mode, shop_ids=selected_shop_ids
            )
        elif tab_mode == "request":
            url = stock_management_url(
                profile.role,
                "request",
                shop_id=selected_shop_id,
                requested_from_shop_id=requested_from_id,
            )
        else:
            url = stock_management_url(
                profile.role, "view", shop_id=selected_shop_id
            )
        url += "&tab=shelf"
        if flow:
            url += f"&flow={flow}"
        return url

    tabs = []
    for key, perm, label, icon in (
        ("view", "", "On the shelf", "layers"),
        ("in", "in", "Stock in", "package-plus"),
        ("out", "out", "Stock out", "package-minus"),
        ("request", "request", "Transfer", "clipboard-list"),
        ("trade", "request", "Trade", "repeat"),
    ):
        if (
            perm
            and profile is not None
            and not employee_may(profile, "stock-management", perm)
        ):
            continue
        tabs.append(
            {
                "key": key,
                "label": label,
                "icon": icon,
                "url": _tab_url(
                    "request" if key == "trade" else key,
                    flow="trade_out" if key == "trade" else "",
                ),
                "active": active_key == key,
            }
        )
    return tabs


def _item_stock_action_tabs(
    request,
    profile,
    *,
    mode,
    selected_shop=None,
    selected_shop_ids=(),
    requested_from_id="",
    shelf_scope=False,
):
    """'Do with stock' switcher for the item-stock pages.

    Mirrors the shelf tab's action tabs — the sidebar collapses the item
    in / out / transfer links into the single "Item stock" entry, so this
    dropdown carries the switching between those flows. A shelf-only scope
    (every in-scope shop runs shelf-only stock) keeps the shelf labels and
    the Trade option the old sidebar links exposed.
    """
    from employees.module_permissions import employee_may
    from employees.workspace import stock_management_url

    flow_key = (request.GET.get("flow") or "").strip().lower()
    active_key = (
        "trade"
        if mode == "request" and flow_key in ("trade_out", "trade_in")
        else mode
    )
    selected_shop_id = selected_shop.pk if selected_shop is not None else ""

    def _tab_url(tab_mode, *, flow=""):
        if tab_mode in ("in", "out"):
            url = stock_management_url(
                profile.role, tab_mode, shop_ids=selected_shop_ids
            )
        elif tab_mode == "request":
            url = stock_management_url(
                profile.role,
                "request",
                shop_ids=selected_shop_ids,
                requested_from_shop_id=requested_from_id,
            )
        else:
            url = stock_management_url(
                profile.role, "view", shop_id=selected_shop_id
            )
        if flow:
            url += f"&flow={flow}"
        return url

    entries = [
        (
            "view",
            "",
            "On the shelf" if shelf_scope else "Current stock",
            "layers" if shelf_scope else "boxes",
        ),
        ("in", "in", "Stock in", "package-plus"),
        ("out", "out", "Stock out", "package-minus"),
        ("request", "request", "Transfer", "clipboard-list"),
    ]
    trade_flow = ""
    if shelf_scope:
        trade_flow = "trade_out"
    else:
        # Item trades ride the same transaction-type toggles as the shop
        # floor — offer the switcher entry while either direction is on.
        from shops.services import get_company_pos_settings

        pos_row = get_company_pos_settings()
        if getattr(pos_row, "enable_trade_out", True):
            trade_flow = "trade_out"
        elif getattr(pos_row, "enable_trade_in", True):
            trade_flow = "trade_in"
    if trade_flow:
        entries.append(("trade", "request", "Trade", "repeat"))

    tabs = []
    for key, perm, label, icon in entries:
        if (
            perm
            and profile is not None
            and not employee_may(profile, "stock-management", perm)
        ):
            continue
        tabs.append(
            {
                "key": key,
                "label": label,
                "icon": icon,
                "url": _tab_url(
                    "request" if key == "trade" else key,
                    flow=trade_flow if key == "trade" else "",
                ),
                "active": active_key == key,
            }
        )
    return tabs


@require_http_methods(["GET", "POST"])
def stock_management(request, profile, meta, module, page_sidebar):
    from employees.models import FULL_STOCK_WORKFLOW_ROLES, EmployeeRole
    from employees.module_permissions import employee_may, require_module_permission

    from .models import ShopStock

    mode = (request.GET.get("mode") or request.POST.get("mode") or "view").strip().lower()
    if mode not in (
        "view",
        "in",
        "out",
        "request",
        "report",
        "movements",
        "serials",
        "serial-movements",
        "return-clients",
        "settings",
        "sale-tracking",
        "low-stock",
        "stock-take",
        "online-stock-take",
        "request-audits",
        "activity-audits",
        "shop-analytics",
        "requisition",
        "requisitions",
        "requisition-doc",
        "requisition-edit",
        "manual-report",
        "usage-report",
        "share",
        "shelf-changes",
    ):
        mode = "view"

    # Online stock take is reachable from Print or Stock Take permission.
    if mode == "online-stock-take":
        if not (
            employee_may(profile, "stock-management", "print")
            or employee_may(profile, "stock-management", "stock-take")
        ):
            denied = require_module_permission(
                request, profile, "stock-management", "print"
            )
            if denied is not None:
                return denied
    else:
        # Return-clients / serial-movements share the serials permission key.
        denied = require_module_permission(
            request, profile, "stock-management", mode
        )
        if denied is not None:
            return denied

    # Stock In / Out / Request / Report / Movements / Serials: shop/store manager and IT.
    # Shop cashiers get a focused stock page: Stock In is their only workflow mode.
    lite_modes = {
        "view",
        "settings",
        "sale-tracking",
        "low-stock",
        "stock-take",
        "online-stock-take",
    }
    if profile.role == EmployeeRole.SHOP_CASHIER:
        lite_modes.add("in")
    # Requisition pages stay open to every shelf-stock viewer — the doc is
    # the shared link a raiser hands to an approver, and the dispatch gates
    # raise / edit / issue / approve on its own checks anyway.
    requisition_modes = {
        "requisition",
        "requisitions",
        "requisition-doc",
        "requisition-edit",
    }
    if (
        mode not in lite_modes
        and mode not in requisition_modes
        and profile.role not in FULL_STOCK_WORKFLOW_ROLES
    ):
        return _stock_redirect(request.path, "view")

    if mode == "settings":
        return stock_settings(request, profile, meta, module)

    if mode == "sale-tracking":
        return stock_sale_tracking(request, profile, meta, module)

    if mode == "low-stock":
        return stock_low_stock_settings(request, profile, meta, module)

    if mode == "stock-take":
        return stock_take_page(request, profile, meta, module)

    if mode == "online-stock-take":
        return online_stock_take_page(request, profile, meta, module)

    if mode == "activity-audits":
        return stock_activity_audits(request, profile, meta, module)

    if mode == "shop-analytics":
        return stock_shop_analytics(request, profile, meta, module)

    if mode == "request-audits":
        return stock_request_audits(request, profile, meta, module)

    if mode in ("report", "movements", "share"):
        return stock_report(request, profile, meta, module, page_mode=mode)

    if mode == "serials":
        return stock_serials(request, profile, meta, module)

    if mode == "serial-movements":
        return stock_serial_movements(request, profile, meta, module)

    if mode == "return-clients":
        return stock_serial_returns(request, profile, meta, module)

    from shops.models import Shop

    shops = actionable_shops_for_profile(profile)
    all_shops = shops

    can_shelf_stock = employee_may(profile, "my-shop", "shelf_stock")
    # Read-only stock viewers (e.g. the company accountant) open the Shelf
    # stock tab and read-only shelf matrices without the manage permission —
    # register / in / out / transfer stay gated on can_shelf_stock.
    from employees.store_stock_views import profile_can_view_shelf_stock

    can_view_shelf_stock = profile_can_view_shelf_stock(profile)
    # Shelf stock tab (tab=shelf): the whole page — sidebar, shop pickers, and
    # data — is scoped to shelf-mode shops. tab_scope_shops keeps the
    # untrimmed list so the view page's Item stock / Shelf stock tab bar can
    # still point back at item stock.
    shelf_tab = (
        can_view_shelf_stock
        and (request.GET.get("tab") or "").strip().lower() == "shelf"
        and any(_shop_shelf_mode_enabled(shop) for shop in shops)
    )
    # mode=manual-report is scoped by its own tab param — shelf shops for
    # the shelf sheet, tracked (item) shops for the item sheet.
    manual_shelf_tab = (
        mode == "manual-report"
        and (
            request.GET.get("tab") or request.POST.get("tab") or ""
        ).strip().lower()
        == "shelf"
    )
    # Requisition modes are scoped the same way — tab=shelf is the shelf
    # inbox (shelf-mode shops), no tab is the item inbox (tracked shops).
    req_shelf_tab = (
        (
            request.GET.get("tab") or request.POST.get("tab") or ""
        ).strip().lower()
        == "shelf"
    )
    req_kind = "shelf" if req_shelf_tab else "item"
    if mode in ("requisition-doc", "requisition-edit"):
        # The doc/edit page follows the requisition's own kind — a shared
        # link's tab param (or its absence) never re-homes a document
        # onto the wrong inbox.
        raw_req = (
            request.POST.get("req") or request.GET.get("req") or ""
        ).strip()
        if raw_req.isdigit():
            from .models import ShelfRequisition

            hinted = ShelfRequisition.objects.filter(
                pk=int(raw_req)
            ).only("kind").first()
            if hinted is not None:
                req_kind = hinted.kind
                req_shelf_tab = hinted.kind == "shelf"
    tab_scope_shops = list(shops)
    if shelf_tab:
        shops = [shop for shop in shops if _shop_shelf_mode_enabled(shop)]
        all_shops = shops
    shops_by_id = {str(shop.pk): shop for shop in shops}
    # Request-from may be any active company shop that tracks catalog stock
    # (shelf-only shops receive shelf transfers via the shelf panel instead).
    request_from_shops = [
        shop
        for shop in Shop.objects.filter(
            is_hidden=False, is_suspended=False
        ).order_by("name")
        if _shop_stock_tracking_enabled(shop)
    ]
    request_from_by_id = {str(shop.pk): shop for shop in request_from_shops}
    tracked_shop_ids = {
        shop.pk for shop in shops if _shop_stock_tracking_enabled(shop)
    }

    def _resolve_shop(raw):
        raw = (raw or "").strip()
        return shops_by_id.get(raw)

    def _resolve_request_from_shop(raw):
        raw = (raw or "").strip()
        return request_from_by_id.get(raw)

    requested_shop_ids = _parse_request_shop_ids(request)
    selected_shops = []
    for raw_id in requested_shop_ids:
        shop = _resolve_shop(raw_id)
        if shop is not None:
            selected_shops.append(shop)
    # View / manual-report keep a single shop filter.
    if mode in ("view", "manual-report"):
        selected_shops = selected_shops[:1]
    # Drop unknown / unallocated ids; empty selected_shops means all shops.
    if mode in ("in", "out") and selected_shops and len(selected_shops) >= len(shops):
        # Selecting every allocated shop is the same as "all shops".
        selected_shops = []

    selected_shop = selected_shops[0] if len(selected_shops) == 1 else None
    selected_shop_id = str(selected_shop.pk) if selected_shop else ""
    selected_shop_ids = [shop.pk for shop in selected_shops]
    selected_shop_id_set = set(selected_shop_ids)
    shop_filter_active = mode in ("in", "out") and bool(selected_shops)
    requested_from_id = (
        request.GET.get("requested_from_shop_id")
        or request.POST.get("requested_from_shop_id")
        or ""
    ).strip()

    sidebar_mode = mode
    if (
        mode == "request"
        and shelf_tab
        and (request.GET.get("flow") or "").strip().lower()
        in ("trade_out", "trade_in")
    ):
        sidebar_mode = "shelf-trade"
    elif mode == "manual-report" and _manual_report_saved_requested(request):
        sidebar_mode = "manual-report-saved"

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode=sidebar_mode,
        shop_ids=selected_shop_ids,
        requested_from_shop_id=requested_from_id if mode == "request" else "",
        profile=profile,
        shelf_tab=(
            shelf_tab
            or (
                mode
                in (
                    "requisition",
                    "requisitions",
                    "requisition-doc",
                    "requisition-edit",
                )
                and req_shelf_tab
            )
            or (mode == "manual-report" and manual_shelf_tab)
        ),
    )

    if mode in (
        "requisition",
        "requisitions",
        "requisition-doc",
        "requisition-edit",
    ):
        if req_kind == "shelf":
            if not can_view_shelf_stock:
                messages.error(
                    request,
                    "You do not have permission to view shelf stock.",
                )
                return _stock_redirect(request.path, "view")
            req_shops = [
                shop
                for shop in tab_scope_shops
                if _shop_shelf_mode_enabled(shop)
            ]
            no_shop_msg = "No shop in your scope runs Shelf mode."
            can_raise_req = can_shelf_stock
        else:
            req_shops = [
                shop
                for shop in tab_scope_shops
                if _shop_stock_tracking_enabled(shop)
            ]
            no_shop_msg = "No shop in your scope tracks item stock."
            # Raising / actioning an item requisition is the stock
            # manager's job — same gate as the item manual sheet.
            can_raise_req = employee_may(profile, "stock-management", "in")
        if not req_shops:
            messages.info(request, no_shop_msg)
            return _stock_redirect(request.path, "view")
        return _shelf_requisition_dispatch(
            request,
            profile,
            meta,
            module,
            mode=mode,
            shops=req_shops,
            selected_shop=selected_shop,
            page_sidebar=page_sidebar,
            can_shelf_stock=can_raise_req,
            req_kind=req_kind,
        )

    if mode == "manual-report":
        if manual_shelf_tab:
            if not can_view_shelf_stock:
                messages.error(
                    request,
                    "You do not have permission to view shelf stock.",
                )
                return _stock_redirect(request.path, "view")
            report_shops = [
                shop
                for shop in tab_scope_shops
                if _shop_shelf_mode_enabled(shop)
            ]
            no_shop_msg = "No shop in your scope runs Shelf mode."
            kind = _manual_report_kind("shelf")
            can_edit_manual = can_shelf_stock
        else:
            report_shops = [
                shop
                for shop in tab_scope_shops
                if _shop_stock_tracking_enabled(shop)
            ]
            no_shop_msg = "No shop in your scope tracks item stock."
            kind = _manual_report_kind("item")
            can_edit_manual = employee_may(profile, "stock-management", "in")
        if not report_shops:
            messages.info(request, no_shop_msg)
            return _stock_redirect(request.path, "view")
        return _manual_report_page(
            request,
            profile,
            meta,
            module,
            page_sidebar=page_sidebar,
            shops=report_shops,
            selected_shop=selected_shop,
            can_edit=can_edit_manual,
            kind=kind,
        )

    if mode == "usage-report":
        # Shelf usage report — the system-autofilled sheet; shelf scope
        # only (portion links are shelf-item → catalog item).
        if not can_view_shelf_stock:
            messages.error(
                request,
                "You do not have permission to view shelf stock.",
            )
            return _stock_redirect(request.path, "view")
        usage_shops = [
            shop
            for shop in tab_scope_shops
            if _shop_shelf_mode_enabled(shop)
        ]
        if not usage_shops:
            messages.info(request, "No shop in your scope runs Shelf mode.")
            return _stock_redirect(request.path, "view")
        return _usage_report_page(
            request,
            profile,
            meta,
            module,
            shops=usage_shops,
            selected_shop_ids=selected_shop_ids,
        )

    if request.method == "POST":
        if (request.POST.get("shelf_action") or "").strip():
            return _stock_shelf_post(
                request,
                profile,
                mode=mode,
                selected_shop_ids=selected_shop_ids,
                requested_from_id=requested_from_id,
                shops_by_id=shops_by_id,
            )
        wants_json = _wants_json_response(request)
        post_action = (request.POST.get("action") or "").strip().lower()
        if post_action == "verify_login":
            from employees.services import verify_active_employee_code

            denied = require_module_permission(
                request, profile, "stock-management", "request", as_json=True
            )
            if denied is not None:
                return denied
            code = (
                request.POST.get("login_code")
                or request.POST.get("employee_code")
                or ""
            ).strip()
            authorising = verify_active_employee_code(code)
            if authorising is None:
                return JsonResponse(
                    {"ok": False, "error": "Not a valid active staff ID."},
                    status=400,
                )
            name = authorising.user.get_full_name() or authorising.user.username
            return JsonResponse(
                {
                    "ok": True,
                    "employee_id": authorising.employee_id,
                    "name": name,
                    "message": f"Verified: {name} ({authorising.employee_id}).",
                }
            )

        if post_action == "cancel_transfer":
            from .models import StockMovement, StockMovementType, StockRequestStatus
            from .services import cancel_pending_stock_transfer

            denied = require_module_permission(
                request, profile, "stock-management", "request", as_json=wants_json
            )
            if denied is not None:
                return denied
            try:
                movement_id = int(request.POST.get("movement_id") or 0)
            except (TypeError, ValueError):
                movement_id = 0
            movement = (
                StockMovement.objects.select_related("shop", "requested_from_shop")
                .filter(
                    pk=movement_id,
                    movement_type=StockMovementType.REQUEST,
                    request_status=StockRequestStatus.PENDING,
                )
                .first()
            )
            cancel_next = _stock_next_url(
                request.path,
                "request",
                shop_ids=selected_shop_ids[:1],
                requested_from_shop_id=requested_from_id,
            )
            if movement is None:
                error = "That pending transfer could not be found."
                if wants_json:
                    return JsonResponse({"ok": False, "error": error}, status=404)
                messages.error(request, error)
                return redirect(cancel_next)
            try:
                cancel_pending_stock_transfer(
                    movement=movement,
                    profile=profile,
                    reason=request.POST.get("cancel_reason")
                    or request.POST.get("reason")
                    or "",
                )
            except ValidationError as exc:
                errors = (
                    list(exc.messages)
                    if hasattr(exc, "messages")
                    else [str(exc)]
                )
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": errors[0] if errors else "Could not cancel transfer.",
                            "errors": errors,
                        },
                        status=400,
                    )
                for message in errors:
                    messages.error(request, message)
                return redirect(cancel_next)
            receiver_name = (
                movement.requested_from_shop.name
                if movement.requested_from_shop
                else "the receiving shop"
            )
            success_message = (
                f"Transfer to {receiver_name} cancelled. No stock was moved."
            )
            messages.success(request, success_message)
            if wants_json:
                return JsonResponse(
                    {"ok": True, "message": success_message, "next": cancel_next}
                )
            return redirect(cancel_next)

        if post_action == "respond_transfer":
            from .models import StockMovement, StockMovementType, StockRequestStatus
            from .services import respond_to_stock_request

            denied = require_module_permission(
                request, profile, "stock-management", "request", as_json=wants_json
            )
            if denied is not None:
                return denied
            try:
                movement_id = int(request.POST.get("movement_id") or 0)
            except (TypeError, ValueError):
                movement_id = 0
            movement = (
                StockMovement.objects.select_related("shop", "requested_from_shop")
                .filter(
                    pk=movement_id,
                    movement_type=StockMovementType.REQUEST,
                    request_status=StockRequestStatus.PENDING,
                )
                .first()
            )
            respond_next = _stock_next_url(
                request.path,
                "request",
                shop_ids=selected_shop_ids[:1],
                requested_from_shop_id=requested_from_id,
            )
            if movement is None:
                error = "That pending transfer could not be found."
                if wants_json:
                    return JsonResponse({"ok": False, "error": error}, status=404)
                messages.error(request, error)
                return redirect(respond_next)

            decision = (request.POST.get("decision") or "").strip().lower()
            login_code = (request.POST.get("login_code") or "").strip()
            decline_reason = (
                request.POST.get("decline_reason")
                or request.POST.get("cancel_reason")
                or request.POST.get("reason")
                or ""
            ).strip()
            serials_by_line = {}
            quantities_by_line = {}
            for key, values in request.POST.lists():
                if key.startswith("serials_"):
                    line_id = key.replace("serials_", "", 1).strip()
                    if line_id:
                        serials_by_line[line_id] = values
                elif key.startswith("qty_"):
                    line_id = key.replace("qty_", "", 1).strip()
                    if line_id:
                        quantities_by_line[line_id] = (
                            values[0] if values else ""
                        ).strip()

            try:
                movement = respond_to_stock_request(
                    movement=movement,
                    profile=profile,
                    decision=decision,
                    login_code=login_code,
                    serials_by_line=serials_by_line,
                    quantities_by_line=quantities_by_line,
                    reason=decline_reason,
                )
            except ValidationError as exc:
                errors = (
                    list(exc.messages)
                    if hasattr(exc, "messages")
                    else [str(exc)]
                )
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": errors[0] if errors else "Could not respond.",
                            "errors": errors,
                        },
                        status=400,
                    )
                for message in errors:
                    messages.error(request, message)
                return redirect(respond_next)

            sender_name = movement.shop.name if movement.shop else "the sending shop"
            if decision == "accept":
                success_message = (
                    f"Stock updated. Transfer from {sender_name} confirmed."
                )
            else:
                success_message = (
                    f"Transfer from {sender_name} declined. No stock was moved."
                )
            if wants_json:
                # Client shows the popup then refreshes; avoid duplicate toast.
                payload = {
                    "ok": True,
                    "message": success_message,
                    "next": respond_next,
                    "decision": decision,
                }
                if decision == "accept":
                    from shops.services import build_stock_request_goods_received

                    payload.update(
                        build_stock_request_goods_received(
                            movement,
                            shop=movement.requested_from_shop or movement.shop,
                            authorised_by=getattr(movement, "responded_by", None)
                            or profile,
                        )
                    )
                return JsonResponse(payload)
            messages.success(request, success_message)
            if decision == "accept":
                respond_next += f"&print=movement:{movement.pk}"
            return redirect(respond_next)

        action_mode = (request.POST.get("mode") or mode).strip().lower()
        if action_mode not in ("in", "out", "request"):
            if wants_json:
                return JsonResponse(
                    {
                        "ok": False,
                        "error": "Choose Stock In, Stock Out, or Transfer Stock first.",
                    },
                    status=400,
                )
            messages.error(request, "Choose Stock In, Stock Out, or Transfer Stock first.")
            return _stock_redirect(
                request.path, "view", shop_ids=selected_shop_ids[:1]
            )
        denied = require_module_permission(
            request, profile, "stock-management", action_mode, as_json=wants_json
        )
        if denied is not None:
            return denied
        shop_id = (request.POST.get("shop_id") or "").strip()
        requested_from_post = (request.POST.get("requested_from_shop_id") or "").strip()

        # Item trades post through the request page with flow=trade_*: a
        # one-way trade with a person maps to a stock OUT/IN movement tagged
        # with the trade entry source (no receiving shop).
        post_flow = (request.POST.get("flow") or "").strip().lower()
        trade_direction = (
            post_flow
            if action_mode == "request" and post_flow in ("trade_out", "trade_in")
            else ""
        )
        if trade_direction:
            from shops.services import (
                get_company_pos_settings,
                get_effective_pos_settings,
            )

            trade_shop = shops_by_id.get(shop_id)
            pos_row = (
                get_effective_pos_settings(trade_shop)
                if trade_shop is not None
                else get_company_pos_settings()
            )
            if not getattr(pos_row, f"enable_{trade_direction}", True):
                trade_error = "This trade type is switched off in POS settings."
                if wants_json:
                    return JsonResponse(
                        {"ok": False, "error": trade_error}, status=400
                    )
                messages.error(request, trade_error)
                return _stock_redirect(
                    request.path,
                    action_mode,
                    shop_ids=[shop_id] if shop_id else [],
                    requested_from_shop_id=requested_from_post,
                    flow=trade_direction,
                )
            denied = require_module_permission(
                request,
                profile,
                "stock-management",
                "out" if trade_direction == "trade_out" else "in",
                as_json=wants_json,
            )
            if denied is not None:
                return denied
        redirect_shop_ids = []
        if action_mode == "request":
            if shop_id:
                redirect_shop_ids = [shop_id]
        else:
            filter_csv = (request.POST.get("filter_shop_ids") or "").strip()
            if filter_csv:
                redirect_shop_ids = [
                    part.strip()
                    for part in filter_csv.replace(";", ",").split(",")
                    if part.strip() and part.strip() in shops_by_id
                ]
            elif selected_shop_ids:
                redirect_shop_ids = [str(sid) for sid in selected_shop_ids]
        next_url = _stock_next_url(
            request.path,
            action_mode,
            shop_ids=redirect_shop_ids,
            requested_from_shop_id=requested_from_post,
            flow=trade_direction,
        )
        try:
            if trade_direction:
                movement = apply_stock_movement(
                    profile,
                    "out" if trade_direction == "trade_out" else "in",
                    request.POST,
                    entry_source=(
                        StockEntrySource.TRADE_OUT
                        if trade_direction == "trade_out"
                        else StockEntrySource.TRADE_IN
                    ),
                )
            else:
                movement = apply_stock_movement(
                    profile,
                    action_mode,
                    request.POST,
                    entry_source=StockEntrySource.STOCK_MANAGEMENT,
                )
        except ValidationError as exc:
            errors = (
                list(exc.messages)
                if hasattr(exc, "messages")
                else [str(exc)]
            )
            if wants_json:
                return JsonResponse(
                    {
                        "ok": False,
                        "error": errors[0] if errors else "Could not submit stock.",
                        "errors": errors,
                    },
                    status=400,
                )
            for message in errors:
                messages.error(request, message)
            return _stock_redirect(
                request.path,
                action_mode,
                shop_ids=redirect_shop_ids,
                requested_from_shop_id=requested_from_post,
                flow=trade_direction,
            )

        labels = {
            "in": "Stock in submitted successfully.",
            "out": "Stock out submitted successfully.",
            "request": "Stock transfer submitted. The receiving shop will confirm.",
        }
        if trade_direction == "trade_out":
            success_message = "Trade out recorded."
        elif trade_direction == "trade_in":
            success_message = "Trade in recorded."
        else:
            success_message = labels[action_mode]
        if wants_json:
            payload = {
                "ok": True,
                "message": success_message,
                "next": next_url,
            }
            if movement is not None and getattr(movement, "pk", None):
                from items.models import StockMovementType
                from shops.services import (
                    build_stock_in_supplier_receipt,
                    build_stock_out_voucher,
                    build_stock_request_dispatch_note,
                )

                if action_mode == "request" and not trade_direction:
                    payload.update(
                        build_stock_request_dispatch_note(
                            movement, shop=movement.shop, authorised_by=profile
                        )
                    )
                elif action_mode == "out" or trade_direction == "trade_out":
                    payload.update(
                        build_stock_out_voucher(
                            movement, shop=movement.shop, authorised_by=profile
                        )
                    )
                else:
                    payload.update(
                        build_stock_in_supplier_receipt(
                            movement, shop=movement.shop, authorised_by=profile
                        )
                    )
            return JsonResponse(payload)
        messages.success(request, success_message)
        redirect_url = next_url
        if movement is not None and getattr(movement, "pk", None):
            redirect_url += f"&print=movement:{movement.pk}"
        return redirect(redirect_url)

    if mode == "shelf-changes":
        # Editable recent-changes log — sits after the POST block so the
        # edit modal's shelf_action posts still route to _stock_shelf_post.
        if not can_view_shelf_stock:
            messages.error(
                request,
                "You do not have permission to view shelf stock.",
            )
            return _stock_redirect(request.path, "view")
        changes_shops = [
            shop
            for shop in tab_scope_shops
            if _shop_shelf_mode_enabled(shop)
        ]
        if not changes_shops:
            messages.info(request, "No shop in your scope runs Shelf mode.")
            return _stock_redirect(request.path, "view")
        return _shelf_changes_page(
            request,
            profile,
            meta,
            module,
            shops=changes_shops,
            selected_shop_ids=selected_shop_ids,
            can_shelf_stock=can_shelf_stock,
        )

    if mode == "request":
        # Request/transfer mode uses shop_id as the sending shop (single).
        selected_shop = _resolve_shop(
            requested_shop_ids[0] if requested_shop_ids else ""
        )
        selected_shop_id = str(selected_shop.pk) if selected_shop else ""
        selected_shops = [selected_shop] if selected_shop else []
        selected_shop_ids = [selected_shop.pk] if selected_shop else []
        selected_shop_id_set = set(selected_shop_ids)
        shop_filter_active = False

    requested_from_shop = None
    if mode == "request":
        requested_from_shop = _resolve_request_from_shop(requested_from_id)
        if (
            selected_shop
            and requested_from_shop
            and selected_shop.pk == requested_from_shop.pk
        ):
            requested_from_shop = None

    # Item trades reuse the request page: ?flow=trade_out|trade_in records a
    # one-way trade with a person, so only the trading shop is needed — the
    # receiving-shop picker is skipped. Each direction needs its POS toggle
    # on and the matching in/out permission.
    item_trade_out_allowed = False
    item_trade_in_allowed = False
    item_trade_flow = ""
    if mode == "request" and not shelf_tab:
        from shops.services import (
            get_company_pos_settings,
            get_effective_pos_settings,
        )

        pos_row = (
            get_effective_pos_settings(selected_shop)
            if selected_shop is not None
            else get_company_pos_settings()
        )
        item_trade_out_allowed = bool(
            getattr(pos_row, "enable_trade_out", True)
            and employee_may(profile, "stock-management", "out")
        )
        item_trade_in_allowed = bool(
            getattr(pos_row, "enable_trade_in", True)
            and employee_may(profile, "stock-management", "in")
        )
        flow_key = (request.GET.get("flow") or "").strip().lower()
        if flow_key == "trade_out" and item_trade_out_allowed:
            item_trade_flow = "trade_out"
        elif flow_key == "trade_in" and item_trade_in_allowed:
            item_trade_flow = "trade_in"

    request_pair_ready = bool(
        mode == "request"
        and selected_shop
        and (requested_from_shop or item_trade_flow)
    )

    # Current stock, stock in/out/request (all shops) use the catalog API.
    use_stock_catalog_api = False
    if mode == "view" and all_shops:
        use_stock_catalog_api = True
    elif mode in ("in", "out") and shops:
        use_stock_catalog_api = True
    elif mode == "request" and request_pair_ready:
        use_stock_catalog_api = True

    if shelf_tab:
        # The Shelf stock tab never lists sellable item stock.
        use_stock_catalog_api = False

    # Shelf mode: a shelf-only shop (shelf mode on, stock tracking off) has no
    # tracked catalog stock — suppress the matrix for it regardless of shelf
    # permissions. "Both" mode shops keep the catalog and get the shelf panel
    # appended below it.
    shelf_only = bool(
        selected_shop is not None
        and _shop_shelf_mode_enabled(selected_shop)
        and not _shop_stock_tracking_enabled(selected_shop)
    )
    if shelf_only:
        use_stock_catalog_api = False

    # When the selected shop runs shelf stock, the page also lists its shelf
    # items (register / in / out / transfer) — the write controls still need
    # can_shelf_stock; read-only viewers get the same lists on the shelf tab.
    shelf_register_shops = []
    shelf_shop = None
    shelf_items = []
    shelf_transfer_shops = []
    if can_view_shelf_stock:
        from employees.store_stock_views import shelf_mode_shops

        from .shelf_stock_services import list_shelf_items

        actionable_ids = {shop.pk for shop in shops}
        shelf_register_shops = [
            shop for shop in shelf_mode_shops() if shop.pk in actionable_ids
        ]
        shelf_mode_ids = {shop.pk for shop in shelf_register_shops}
        if selected_shop and selected_shop.pk in shelf_mode_ids:
            shelf_shop = selected_shop
        # Shelf tab on the action pages: a single shelf-mode shop can never be
        # "selected" — picking it collapses to the all-shops scope. Fall back
        # to it so its panel (and stock-in strip) still renders.
        if (
            shelf_shop is None
            and shelf_tab
            and mode in ("in", "out")
            and len(shelf_register_shops) == 1
        ):
            shelf_shop = shelf_register_shops[0]
        if shelf_shop is not None:
            shelf_items = list_shelf_items(shop=shelf_shop)
            shelf_transfer_shops = [
                shop for shop in shelf_register_shops if shop.pk != shelf_shop.pk
            ]
        elif (
            shelf_tab
            and mode in ("in", "out")
            and shelf_register_shops
        ):
            # All-shops shelf scope: list every shelf item across the
            # shelf-mode shops — each row carries its own shop, and the
            # quick-add strip asks which shop to stock into.
            shelf_items = list_shelf_items(shops=shelf_register_shops)
            shelf_transfer_shops = list(shelf_register_shops)

    # Shelf transfer / trade page (mode=request on the shelf tab, or a
    # shelf-only shop's request page): the To-shop picker lists the other
    # shelf-mode shops — the tracked-stock shops the item flow offers can't
    # take shelf transfers.
    shelf_to_options = []
    shelf_to_shop = None
    if mode == "request" and can_shelf_stock:
        selected_id = selected_shop.pk if selected_shop is not None else None
        shelf_to_options = [
            shop for shop in shelf_register_shops if shop.pk != selected_id
        ]
        shelf_to_shop = next(
            (
                shop
                for shop in shelf_to_options
                if str(shop.pk) == requested_from_id
            ),
            None,
        )

    # IT support + accountant item pages are item-stock only — shelf stock is
    # managed from the Shelf stock tab. shelf_only stays so a shelf-only shop
    # still shows its "tracks shelf stock" placeholder instead of an empty
    # matrix.
    item_stock_only = (
        profile.role
        in (
            EmployeeRole.IT_SUPPORT,
            EmployeeRole.COMPANY_ACCOUNTANT,
        )
        and (request.GET.get("tab") or "").strip().lower() != "shelf"
    )

    # When every shop in scope is shelf-only (e.g. company-wide shelf mode),
    # the catalog matrix has nothing to show — prompt for a shop pick so its
    # shelf panel can render.
    scope_shops = list(selected_shops) if selected_shops else list(shops)
    shelf_scope_pick = (
        selected_shop is None
        and mode in ("view", "in", "out")
        and not item_stock_only
        and not shelf_tab
        and bool(scope_shops)
        and all(
            _shop_shelf_mode_enabled(shop)
            and not _shop_stock_tracking_enabled(shop)
            for shop in scope_shops
        )
    )
    if shelf_scope_pick:
        use_stock_catalog_api = False

    # Item stock / Shelf stock tab bar (Current Stock view): shown when the
    # scope can list both — a selected "Both" shop or an all-shops scope
    # mixing tracked and shelf-mode shops. Shelf-only scope keeps the
    # shelf-only placeholders above; item-only scope shows the matrix alone.
    # The sidebar's Shelf stock tab (tab=shelf) flips the whole page to shelf
    # data regardless of whether the tab bar can render.
    stock_tab = "shelf" if shelf_tab else "items"
    # Request mode on a shelf surface runs the transfer/trade flow picker —
    # the shelf matrix cells take a qty (+ unit value for trade in).
    shelf_flow_panel = bool(
        can_shelf_stock
        and mode == "request"
        and (stock_tab == "shelf" or shelf_only)
    )
    shelf_action_tabs = []
    item_action_tabs = []
    if mode in ("view", "in", "out", "request"):
        if stock_tab == "shelf":
            shelf_action_tabs = _shelf_stock_action_tabs(
                request,
                profile,
                mode=mode,
                selected_shop=selected_shop,
                selected_shop_ids=selected_shop_ids,
                requested_from_id=requested_from_id,
            )
        elif profile.role in FULL_STOCK_WORKFLOW_ROLES:
            # Item tab: the sidebar collapses the in / out / transfer links
            # into the single "Item stock" entry — this switcher carries them
            # on the page instead, exactly like the shelf tab.
            from employees.workspace import _sidebar_shelf_scope

            item_action_tabs = _item_stock_action_tabs(
                request,
                profile,
                mode=mode,
                selected_shop=selected_shop,
                selected_shop_ids=selected_shop_ids,
                requested_from_id=requested_from_id,
                shelf_scope=(
                    not item_stock_only
                    and _sidebar_shelf_scope(selected_shop_ids, profile)
                ),
            )
    stock_tab_items_url = ""
    stock_tab_shelf_url = ""
    shelf_tabs_enabled = False
    shelf_scope_shops = []
    shelf_matrix_shops = []
    shelf_matrix_groups = []
    shelf_matrix_item_count = 0
    shelf_matrix_has_low = False
    if (
        can_view_shelf_stock
        and (shelf_shop is not None or shelf_register_shops)
        and not (mode == "view" and shelf_tab)
    ):
        # Shelf panel matrix: one row per item name, one cell per shelf shop
        # column — editable inputs on in/out, read-only elsewhere. The view
        # shelf tab builds its own read-only matrix below.
        shelf_matrix_shops = (
            [shelf_shop] if shelf_shop is not None else list(shelf_register_shops)
        )
        shelf_matrix_groups = _shelf_view_matrix(shelf_matrix_shops)
    if mode == "view" and can_view_shelf_stock:
        tab_scope = [selected_shop] if selected_shop else tab_scope_shops
        shelf_scope_shops = [
            shop for shop in tab_scope if _shop_shelf_mode_enabled(shop)
        ]
        tracked_scope = [
            shop for shop in tab_scope if _shop_stock_tracking_enabled(shop)
        ]
        shelf_tabs_enabled = bool(shelf_scope_shops) and bool(tracked_scope)
        if shelf_tabs_enabled:
            from urllib.parse import urlencode

            if (request.GET.get("tab") or "").strip().lower() == "shelf":
                stock_tab = "shelf"
            tab_params = [("mode", "view")]
            if selected_shop:
                tab_params.append(("shop_id", str(selected_shop.pk)))
            stock_tab_items_url = f"{request.path}?{urlencode(tab_params)}"
            stock_tab_shelf_url = (
                f"{request.path}?"
                f"{urlencode(tab_params + [('tab', 'shelf')])}"
            )
        if stock_tab == "shelf":
            use_stock_catalog_api = False
            shelf_matrix_shops = (
                [selected_shop] if selected_shop else shelf_scope_shops
            )
            shelf_matrix_groups = _shelf_view_matrix(
                shelf_matrix_shops,
                session_shop=_shelf_session_shop(
                    request, profile, shelf_matrix_shops
                ),
            )
            shelf_matrix_item_count = sum(
                len(group["items"]) for group in shelf_matrix_groups
            )
            shelf_matrix_has_low = any(
                cell is not None and cell["is_low"]
                for group in shelf_matrix_groups
                for row in group["items"]
                for cell in row["cells"]
            )

    if item_stock_only:
        # Item surface: drop the shelf panel context — the page renders the
        # item matrix (or the shelf-only placeholder) instead.
        shelf_shop = None
        shelf_items = []
        shelf_transfer_shops = []
        shelf_matrix_shops = []
        shelf_matrix_groups = []
        shelf_to_options = []
        shelf_to_shop = None
        shelf_flow_panel = False

    items_by_category = []
    item_count = Item.objects.filter(is_suspended=False).count()
    category_count = 0
    shop_total_units = 0
    display_shops = []
    # View: optional single shop. Stock in/out: optional multi-shop filter.
    show_all_shops = mode == "view" and selected_shop is None and bool(all_shops)
    if mode in ("in", "out") and shops:
        show_all_shops = (not selected_shops and len(shops) > 1) or len(selected_shops) > 1
    elif mode == "request":
        show_all_shops = False

    from django.db.models import Sum

    if mode == "view":
        # Shelf-only shops have no tracked catalog stock to matrix against.
        if selected_shop:
            display_shops = (
                [selected_shop]
                if selected_shop.pk in tracked_shop_ids
                else []
            )
        else:
            display_shops = [
                shop for shop in all_shops if shop.pk in tracked_shop_ids
            ]
        if selected_shop:
            if selected_shop.pk in tracked_shop_ids:
                shop_total_units = (
                    ShopStock.objects.filter(
                        shop=selected_shop, item__is_suspended=False
                    ).aggregate(
                        total=Sum("quantity")
                    )["total"]
                    or 0
                )
        elif display_shops:
            shop_total_units = (
                ShopStock.objects.filter(
                    shop_id__in=[shop.pk for shop in display_shops],
                    item__is_suspended=False,
                ).aggregate(total=Sum("quantity"))["total"]
                or 0
            )
        category_count = (
            Item.objects.filter(is_suspended=False)
            .order_by("category")
            .values("category")
            .distinct()
            .count()
        )
    elif mode in ("in", "out") and shops:
        display_shops = [
            shop
            for shop in (list(selected_shops) if selected_shops else list(shops))
            if shop.pk in tracked_shop_ids
        ]
        shop_total_units = (
            ShopStock.objects.filter(
                shop_id__in=[shop.pk for shop in display_shops],
                item__is_suspended=False,
            ).aggregate(total=Sum("quantity"))["total"]
            or 0
        )
        category_count = (
            Item.objects.filter(is_suspended=False)
            .order_by("category")
            .values("category")
            .distinct()
            .count()
        )
    elif mode == "request" and request_pair_ready:
        # Sending shop and receiving shop (tracked-stock shops only). Trades
        # list just the trading shop — there is no receiving shop.
        pair_shops = (
            (selected_shop,)
            if item_trade_flow
            else (selected_shop, requested_from_shop)
        )
        display_shops = [
            shop
            for shop in pair_shops
            if shop and _shop_stock_tracking_enabled(shop)
        ]
        shop_total_units = (
            ShopStock.objects.filter(
                shop_id__in=[shop.pk for shop in display_shops],
                item__is_suspended=False,
            ).aggregate(total=Sum("quantity"))["total"]
            or 0
        )
        category_count = (
            Item.objects.filter(is_suspended=False)
            .order_by("category")
            .values("category")
            .distinct()
            .count()
        )
    elif use_stock_catalog_api and selected_shop is not None:
        display_shops = [selected_shop]
        shop_total_units = (
            ShopStock.objects.filter(
                shop=selected_shop, item__is_suspended=False
            ).aggregate(total=Sum("quantity"))["total"]
            or 0
        )
    else:
        # Action mode without required shop selection — empty shell.
        display_shops = list(selected_shops) if selected_shops else (
            [selected_shop] if selected_shop else []
        )

    low_stock_popup = None
    if mode == "view":
        # Low stock popup: same alerts as the Health columns — item alerts
        # per in-scope tracked shop, shelf alerts per in-scope shelf shop.
        from .services import list_shop_low_stock_alerts
        from .shelf_stock_services import list_shelf_items

        popup_item_rows = []
        for alert_shop in display_shops:
            for alert in list_shop_low_stock_alerts(alert_shop):
                meta_bits = [alert_shop.name]
                if alert["category"]:
                    meta_bits.append(alert["category"])
                popup_item_rows.append(
                    {
                        "name": alert["name"],
                        "meta": " · ".join(meta_bits),
                        "quantity": alert["quantity"],
                        "threshold": alert["threshold"],
                        "item_id": alert["item_id"],
                        "category": alert["category"],
                        "shop_id": alert_shop.pk,
                        "mask_qty": True,
                    }
                )
        popup_shelf_rows = []
        if can_view_shelf_stock and shelf_scope_shops:
            for shelf_row in list_shelf_items(shops=shelf_scope_shops):
                if not shelf_row["is_low"]:
                    continue
                meta_bits = [shelf_row["shop_name"]]
                if shelf_row["category"]:
                    meta_bits.append(shelf_row["category"])
                popup_shelf_rows.append(
                    {
                        "name": shelf_row["name"],
                        "meta": " · ".join(meta_bits),
                        "quantity": shelf_row["quantity_display"],
                        "threshold": shelf_row["low_stock_threshold_display"],
                    }
                )
        if popup_item_rows or popup_shelf_rows:
            low_stock_popup = {
                "kicker": "Stock management",
                "item_rows": popup_item_rows,
                "shelf_rows": popup_shelf_rows,
                "count": len(popup_item_rows) + len(popup_shelf_rows),
                "dismiss_key": f"stock-management:{profile.pk}",
            }

    from employees.access import role_url_segment
    from employees.workspace import stock_management_url

    stock_catalog_url = ""
    if use_stock_catalog_api:
        stock_catalog_url = reverse(
            "employees:stock_management_catalog",
            kwargs={"role_segment": role_url_segment(profile.role)},
        )

    import json as _json

    catalog_shops_json = _json.dumps(
        [{"id": shop.pk, "name": shop.name} for shop in display_shops]
    )
    selected_shop_ids_json = _json.dumps(selected_shop_ids)
    selected_shop_ids_csv = ",".join(str(sid) for sid in selected_shop_ids)

    from shops.services import get_company_stock_settings, stock_hide_state

    stock_settings_row = get_company_stock_settings()
    stock_requirements_json = _json.dumps(stock_settings_row.as_requirements_dict())
    # Stock-take hide is per shop+item; the summary total only follows company
    # hide-stock settings so non-participating shops still show quantities.
    hide_stock_numbers = stock_hide_state(stock_settings_row)["active"]

    if shop_filter_active:
        if len(selected_shops) == 1:
            shop_filter_label = selected_shops[0].name
        elif len(selected_shops) <= 3:
            shop_filter_label = ", ".join(shop.name for shop in selected_shops)
        else:
            shop_filter_label = f"{len(selected_shops)} shops"
    elif mode == "request" and request_pair_ready:
        if item_trade_flow == "trade_out":
            shop_filter_label = f"{selected_shop.name} · trade out"
        elif item_trade_flow == "trade_in":
            shop_filter_label = f"{selected_shop.name} · trade in"
        else:
            shop_filter_label = f"{selected_shop.name} → {requested_from_shop.name}"
    elif mode == "request":
        shop_filter_label = "Choose shops"
    else:
        shop_filter_label = "All shops"

    from .models import StockRequestStatus

    request_context = {}
    if mode == "request":
        from employees.workspace import stock_management_url

        request_context = {
            "pending_stock_requests": list_stock_requests_for_profile(
                profile, status=StockRequestStatus.PENDING, limit=25
            ),
            "request_summary": summarize_stock_requests_for_profile(profile),
            "stock_request_audits_url": stock_management_url(
                profile.role, "request-audits"
            ),
            "allow_pending_transfer_cancel": True,
            "allow_pending_transfer_confirm": True,
            "cancel_transfer_url": request.path,
            "respond_transfer_url": request.path,
            "verify_login_code_url": request.path,
        }

    from .shelf_stock_services import (
        SHELF_UNIT_CHOICES,
        portion_item_options,
        shelf_categories,
        shelf_portions_enabled,
    )

    return render(
        request,
        "items/stock_management.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "items_by_category": items_by_category,
            "shops": shops,
            "all_shops": all_shops,
            "request_from_shops": request_from_shops,
            "display_shops": display_shops,
            "show_all_shops": show_all_shops,
            "selected_shop": selected_shop,
            "selected_shops": selected_shops,
            "selected_shop_ids": selected_shop_ids,
            "selected_shop_id_set": selected_shop_id_set,
            "selected_shop_ids_csv": selected_shop_ids_csv,
            "selected_shop_ids_json": selected_shop_ids_json,
            "shop_filter_active": shop_filter_active,
            "shop_filter_label": shop_filter_label,
            "requested_from_shop": requested_from_shop,
            "request_pair_ready": request_pair_ready,
            "item_trade_flow": item_trade_flow,
            "item_trade_out_allowed": item_trade_out_allowed,
            "item_trade_in_allowed": item_trade_in_allowed,
            "item_count": item_count,
            "category_count": category_count,
            "total_units": shop_total_units,
            "hide_stock_numbers": hide_stock_numbers,
            "stock_mode": mode,
            "is_read_only": mode == "view",
            "low_stock_popup": low_stock_popup,
            "countries": COUNTRY_DIAL_CODES,
            "supplier_search_url": reverse("employees:supplier_search"),
            "serial_search_url": reverse("employees:serial_search"),
            "serial_check_url": reverse("employees:serial_in_stock_check"),
            "stock_catalog_url": stock_catalog_url,
            "use_stock_catalog_api": use_stock_catalog_api,
            "catalog_shops_json": catalog_shops_json,
            "stock_requirements_json": stock_requirements_json,
            "stock_req": stock_settings_row,
            "stock_print_url": reverse(
                "employees:stock_management_print",
                kwargs={"role_segment": role_url_segment(profile.role)},
            ),
            "can_print_stock": employee_may(profile, "stock-management", "print"),
            "can_shelf_stock": can_shelf_stock,
            "shelf_register_shops": shelf_register_shops,
            "shelf_unit_choices": SHELF_UNIT_CHOICES,
            "shelf_categories": shelf_categories(),
            "shelf_portion_items": portion_item_options(),
            "shelf_portions_enabled": shelf_portions_enabled(),
            "shelf_shop": shelf_shop,
            "shelf_only": shelf_only,
            "shelf_scope_pick": shelf_scope_pick,
            "shelf_tabs_enabled": shelf_tabs_enabled,
            "shelf_action_tabs": shelf_action_tabs,
            "item_action_tabs": item_action_tabs,
            "stock_action_tabs": shelf_action_tabs or item_action_tabs,
            "stock_tab": stock_tab,
            "stock_tab_items_url": stock_tab_items_url,
            "stock_tab_shelf_url": stock_tab_shelf_url,
            "shelf_matrix_shops": shelf_matrix_shops,
            "shelf_matrix_groups": shelf_matrix_groups,
            "shelf_matrix_item_count": shelf_matrix_item_count,
            "shelf_matrix_has_low": shelf_matrix_has_low,
            "shelf_items": shelf_items,
            "shelf_transfer_shops": shelf_transfer_shops,
            "shelf_to_options": shelf_to_options,
            "shelf_to_shop": shelf_to_shop,
            "shelf_flow_panel": shelf_flow_panel,
            "shelf_shop_field": True,
            "shelf_needs_staff_id": False,
            "online_stock_take_url": stock_management_url(
                profile.role,
                "online-stock-take",
                shop_id=selected_shop.pk if selected_shop else "",
            ),
            **request_context,
        },
    )


@active_employee_required
@require_http_methods(["GET"])
def stock_management_catalog(request, role_segment):
    """Paginated stock-management catalog for view/in/out/request modes."""
    from employees.access import get_profile_for_request, role_url_segment
    from employees.models import FULL_STOCK_WORKFLOW_ROLES
    from employees.module_permissions import require_module_permission

    profile = get_profile_for_request(request)
    if profile is None or not profile.is_active_employee:
        return JsonResponse({"ok": False, "error": "forbidden"}, status=403)
    if role_url_segment(profile.role) != role_segment:
        return JsonResponse({"ok": False, "error": "forbidden"}, status=403)

    mode = (request.GET.get("mode") or "in").strip().lower()
    if mode not in ("in", "out", "request", "view"):
        return JsonResponse({"ok": False, "error": "invalid_mode"}, status=400)

    denied = require_module_permission(
        request, profile, "stock-management", mode, as_json=True
    )
    if denied is not None:
        return denied

    try:
        shop_id = int(request.GET.get("shop_id") or 0)
    except (TypeError, ValueError):
        shop_id = 0
    try:
        from_id = int(request.GET.get("requested_from_shop_id") or 0)
    except (TypeError, ValueError):
        from_id = 0

    requested_shop_ids = []
    for raw in _parse_request_shop_ids(request):
        try:
            requested_shop_ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    if not requested_shop_ids and shop_id:
        requested_shop_ids = [shop_id]

    if mode == "view":
        action_shops = {shop.pk: shop for shop in actionable_shops_for_profile(profile)}
        # Shelf-only shops have no tracked catalog stock — the page shows the
        # shelf panel for them instead of this matrix.
        tracked_shops = {
            pk: shop
            for pk, shop in action_shops.items()
            if _shop_stock_tracking_enabled(shop)
        }
        view_shop_id = requested_shop_ids[0] if requested_shop_ids else 0
        if view_shop_id and view_shop_id not in action_shops:
            return JsonResponse({"ok": False, "error": "shop_required"}, status=400)
        if view_shop_id and view_shop_id not in tracked_shops:
            return JsonResponse(
                {
                    "ok": True,
                    "mode": "view",
                    "total": 0,
                    "page": 1,
                    "page_size": 48,
                    "has_more": False,
                    "next_page": None,
                    "total_units": "0",
                    "stock_numbers_hidden": False,
                    "items": [],
                    "q": request.GET.get("q") or "",
                    "shops": [],
                }
            )
        payload = build_stock_catalog_page(
            shop_id=view_shop_id or None,
            shop_ids=None if view_shop_id else list(tracked_shops.keys()),
            mode="view",
            q=request.GET.get("q") or "",
            page=request.GET.get("page") or 1,
            page_size=request.GET.get("page_size") or 48,
            include_suspended=False,
        )
        return JsonResponse(payload)

    if profile.role not in FULL_STOCK_WORKFLOW_ROLES:
        return JsonResponse({"ok": False, "error": "forbidden"}, status=403)

    action_shops = {shop.pk: shop for shop in actionable_shops_for_profile(profile)}
    # Stock in/out: optional multi shop_id filter.
    # Transfer: sending shop + receiving shop.
    if mode in ("in", "out", "request"):
        if not action_shops:
            return JsonResponse({"ok": False, "error": "shop_required"}, status=400)
        if mode == "request":
            requesting_id = requested_shop_ids[0] if requested_shop_ids else shop_id
            if not requesting_id or requesting_id not in action_shops:
                return JsonResponse({"ok": False, "error": "shop_required"}, status=400)
            from shops.models import Shop

            catalog_flow = (request.GET.get("flow") or "").strip().lower()
            if catalog_flow in ("trade_out", "trade_in"):
                # One-way trades load only the trading shop's column.
                from shops.services import get_effective_pos_settings

                trading_shop = action_shops[requesting_id]
                if not getattr(
                    get_effective_pos_settings(trading_shop),
                    f"enable_{catalog_flow}",
                    True,
                ):
                    return JsonResponse(
                        {"ok": False, "error": "trade_disabled"}, status=400
                    )
                catalog_shop_ids = (
                    [requesting_id]
                    if _shop_stock_tracking_enabled(trading_shop)
                    else []
                )
                if not catalog_shop_ids:
                    return JsonResponse({"ok": False, "error": "shop_required"}, status=400)
                prefer_shop_id = None
            else:
                from_shop = (
                    Shop.objects.filter(
                        pk=from_id, is_hidden=False, is_suspended=False
                    ).first()
                    if from_id
                    else None
                )
                if from_shop is None or not _shop_stock_tracking_enabled(from_shop):
                    return JsonResponse({"ok": False, "error": "shop_required"}, status=400)
                if from_id == requesting_id:
                    return JsonResponse(
                        {"ok": False, "error": "from_shop_must_differ"}, status=400
                    )
                shops_for_track = dict(action_shops)
                shops_for_track[from_id] = from_shop
                catalog_shop_ids = [
                    sid
                    for sid in (requesting_id, from_id)
                    if _shop_stock_tracking_enabled(shops_for_track[sid])
                ]
                if not catalog_shop_ids:
                    return JsonResponse({"ok": False, "error": "shop_required"}, status=400)
                prefer_shop_id = None
        elif requested_shop_ids:
            tracked_ids = {
                pk
                for pk, shop in action_shops.items()
                if _shop_stock_tracking_enabled(shop)
            }
            catalog_shop_ids = [
                sid
                for sid in requested_shop_ids
                if sid in action_shops and sid in tracked_ids
            ]
            if not catalog_shop_ids:
                return JsonResponse({"ok": False, "error": "shop_required"}, status=400)
            # Selecting every tracked shop is the same as all shops.
            if len(catalog_shop_ids) >= len(tracked_ids):
                catalog_shop_ids = list(tracked_ids)
                prefer_shop_id = None
            else:
                prefer_shop_id = (
                    catalog_shop_ids[0] if len(catalog_shop_ids) == 1 else None
                )
        else:
            catalog_shop_ids = [
                pk
                for pk, shop in action_shops.items()
                if _shop_stock_tracking_enabled(shop)
            ]
            if not catalog_shop_ids:
                return JsonResponse({"ok": False, "error": "shop_required"}, status=400)
            prefer_shop_id = None
        payload = build_stock_catalog_page(
            shop_id=prefer_shop_id,
            shop_ids=catalog_shop_ids,
            mode=mode,
            q=request.GET.get("q") or "",
            page=request.GET.get("page") or 1,
            page_size=request.GET.get("page_size") or 48,
            include_suspended=False,
        )
        return JsonResponse(payload)

    if shop_id not in action_shops:
        return JsonResponse({"ok": False, "error": "shop_required"}, status=400)

    payload = build_stock_catalog_page(
        shop_id=shop_id,
        mode=mode,
        q=request.GET.get("q") or "",
        page=request.GET.get("page") or 1,
        page_size=request.GET.get("page_size") or 48,
        include_suspended=False,
    )
    return JsonResponse(payload)


def _serial_client_info(receipt):
    client = receipt.client
    client_name = ""
    client_phone = ""
    if client is not None:
        client_name = (client.full_name or "").strip()
        client_phone = (client.phone_number or "").strip()
    if not client_name:
        client_name = (receipt.client_name or "").strip()
    if not client_phone:
        client_phone = (receipt.client_phone or "").strip()
    return {
        "client_name": client_name or "Walk-in",
        "client_phone": client_phone,
        "receipt_number": receipt.receipt_number,
        "shop_id": receipt.shop_id,
        "shop_name": receipt.shop.name if receipt.shop_id else "—",
        "kind_label": receipt.get_kind_display(),
    }


def _serial_list_contains(raw, serial_key: str) -> bool:
    return bool(serial_key) and serial_key in _movement_serial_numbers(raw)


def _serial_unit_state(serial, sale_by_serial, return_by_serial):
    from .models import ItemSerialStatus

    key = str(serial.serial_number or "").strip().upper()
    sale = sale_by_serial.get(key) or sale_by_serial.get(serial.serial_number)
    returned = return_by_serial.get(key) or return_by_serial.get(serial.serial_number)
    override = (getattr(serial, "status_override", None) or "").strip().lower()
    if sale is not None:
        return "sold", "Sold", sale
    if override in ItemSerialStatus.values:
        event = returned or sale
        return override, ItemSerialStatus(override).label, event
    if returned is not None:
        return "returned", "Returned", returned
    if serial.is_available:
        return "in_stock", "In stock", None
    return "out", "Stocked out", None


RETURNED_AFTER_LABELS = {
    "in_stock": "In stock",
    "out": "Stocked out",
    "sold": "Sold",
}


def _serial_display_state(serial, sale_by_serial, return_by_serial):
    """Unit state plus, for client-returned serials, where the unit is now.

    Returns (status, status_label, event, returned_after, returned_event);
    ``returned_after`` is "in_stock", "out" or "sold" when a client returned
    the serial and it has stayed in stock, been stocked out, or sold again.
    """
    status, status_label, event = _serial_unit_state(
        serial, sale_by_serial, return_by_serial
    )
    key = str(serial.serial_number or "").strip().upper()
    returned = return_by_serial.get(key) or return_by_serial.get(serial.serial_number)
    returned_after = ""
    if returned is not None:
        if status == "returned":
            returned_after = "in_stock" if serial.is_available else "out"
        elif (
            status == "sold"
            and event
            and event.get("sold_at")
            and returned.get("returned_at")
            and event["sold_at"] >= returned["returned_at"]
        ):
            returned_after = "sold"
    if returned_after:
        status = "returned"
        status_label = f"Returned · {RETURNED_AFTER_LABELS[returned_after]}"
    return status, status_label, event, returned_after, returned


def _serial_sale_lookup(item):
    """Map serial_number → latest active sale/credit info for an item."""
    from shops.models import ShopReceiptKind, ShopReceiptLine, ShopReceiptStatus

    lines = (
        ShopReceiptLine.objects.filter(
            item=item,
            receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
        )
        .exclude(receipt__status=ShopReceiptStatus.CANCELLED)
        .select_related("receipt", "receipt__client", "receipt__shop")
        .order_by("-receipt__created_at", "-id")
    )
    sale_by_serial = {}
    for line in lines:
        info = {
            **_serial_client_info(line.receipt),
            "sold_at": line.receipt.created_at,
        }
        for serial in line.remaining_serial_numbers:
            key = str(serial).strip().upper()
            if key and key not in sale_by_serial:
                sale_by_serial[key] = info
    return sale_by_serial


def _serial_return_lookup(item):
    """Map serial_number → latest client receipt return (sold, then returned)."""
    from shops.models import ShopReceiptKind, ShopReceiptLine

    lines = (
        ShopReceiptLine.objects.filter(
            item=item,
            returned_quantity__gt=0,
            receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
        )
        .select_related("receipt", "receipt__client", "receipt__shop")
        .order_by(
            F("receipt__last_returned_at").desc(nulls_last=True),
            "-receipt__created_at",
            "-id",
        )
    )
    return_by_serial = {}
    for line in lines:
        receipt = line.receipt
        returned_at = receipt.last_returned_at or receipt.created_at
        info = {
            **_serial_client_info(receipt),
            "returned_at": returned_at,
            "sold_at": receipt.created_at,
        }
        for serial in line.returned_serial_numbers or []:
            key = str(serial).strip().upper()
            if key and key not in return_by_serial:
                return_by_serial[key] = info
    return return_by_serial


def _serial_stock_movement_lookup(item):
    """Map serial_number → latest stock-in / stock-out time for an item."""
    from .models import StockMovementLine, StockMovementType

    lines = (
        StockMovementLine.objects.filter(
            item=item,
            movement__movement_type__in=(StockMovementType.IN, StockMovementType.OUT),
        )
        .select_related("movement")
        .order_by("-movement__created_at", "-id")
    )
    latest = {StockMovementType.IN: {}, StockMovementType.OUT: {}}
    for line in lines:
        bucket = latest[line.movement.movement_type]
        for serial in _movement_serial_numbers(line.serial_numbers):
            bucket.setdefault(serial, line.movement.created_at)
    return {"in": latest[StockMovementType.IN], "out": latest[StockMovementType.OUT]}


def _serial_status_at(serial, status, event, movement_lookup, returned_after=""):
    """When the serial entered its current status (sale, return, stock in/out)."""
    key = str(serial.serial_number or "").strip().upper()
    if returned_after == "sold":
        return event.get("sold_at")
    if returned_after == "out":
        returned_at = event.get("returned_at") if event else None
        stocked_out_at = movement_lookup["out"].get(key)
        if stocked_out_at and (returned_at is None or stocked_out_at >= returned_at):
            return stocked_out_at
        return serial.updated_at
    if status == "sold" and event and event.get("sold_at"):
        return event["sold_at"]
    if status == "returned" and event:
        return event.get("returned_at") or event.get("sold_at")
    if status == "out":
        return movement_lookup["out"].get(key) or serial.updated_at
    if status == "in_stock":
        return movement_lookup["in"].get(key) or serial.created_at
    return serial.updated_at


def stock_serials(request, profile, meta, module):
    """List serial-tracked items with in-stock counts for allocated shops."""
    from django.db.models import Count, Q

    from employees.access import role_url_segment

    from .models import ItemSerial

    search = (request.GET.get("q") or "").strip()

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="serials",
        shop_id="",
        profile=profile,
    )

    display_shops = _serial_shops_for_profile(profile)
    shop_ids = [shop.pk for shop in display_shops]
    shops_label = _serial_shops_label(display_shops)

    items = []
    serial_matched_ids: set = set()
    shop_in_map: dict[int, dict[int, int]] = {}
    if shop_ids:
        items_qs = Item.objects.filter(
            track_serial_number=True, is_suspended=False
        ).annotate(
            serial_total=Count(
                "serials",
                filter=Q(serials__shop_id__in=shop_ids),
                distinct=True,
            ),
            serial_in_stock=Count(
                "serials",
                filter=Q(serials__is_available=True, serials__shop_id__in=shop_ids),
                distinct=True,
            ),
            serial_out=Count(
                "serials",
                filter=Q(serials__is_available=False, serials__shop_id__in=shop_ids),
                distinct=True,
            ),
        )
        items_qs = items_qs.filter(serial_total__gt=0).order_by("category", "name")
        if search:
            name_filter = Q(name__icontains=search) | Q(category__icontains=search)
            # Subquery keeps the serial-match join from skewing the Count
            # annotations above.
            serial_matched_ids = set(
                ItemSerial.objects.filter(serial_number__icontains=search)
                .filter(Q(shop_id__in=shop_ids) | Q(shop__isnull=True))
                .values_list("item_id", flat=True)
                .distinct()
            )
            if not items_qs.filter(name_filter).exists():
                # A scanned serial resolves straight to that item's serial
                # list when it belongs to exactly one item.
                exact = set(
                    ItemSerial.objects.filter(serial_number__iexact=search)
                    .filter(Q(shop_id__in=shop_ids) | Q(shop__isnull=True))
                    .values_list("item_id", flat=True)
                    .distinct()
                )
                if len(exact) == 1:
                    detail = reverse(
                        "employees:stock_serial_detail",
                        kwargs={
                            "role_segment": role_url_segment(profile.role),
                            "item_id": next(iter(exact)),
                        },
                    )
                    from urllib.parse import urlencode

                    return redirect(f"{detail}?{urlencode({'q': search})}")
            items_qs = items_qs.filter(name_filter | Q(pk__in=serial_matched_ids))

        items = list(items_qs)
        item_ids = [item.pk for item in items]
        if item_ids:
            for item_id, shop_id, qty in (
                ItemSerial.objects.filter(
                    item_id__in=item_ids,
                    is_available=True,
                    shop_id__in=shop_ids,
                )
                .values("item_id", "shop_id")
                .annotate(qty=Count("id"))
                .values_list("item_id", "shop_id", "qty")
            ):
                shop_in_map.setdefault(item_id, {})[shop_id] = int(qty)

    segment = role_url_segment(profile.role)
    rows = []
    for item in items:
        per_shop = [
            int(shop_in_map.get(item.pk, {}).get(shop.pk, 0)) for shop in display_shops
        ]
        rows.append(
            {
                "item": item,
                "shop_in_stock": per_shop,
                "in_stock": item.serial_in_stock,
                "out": item.serial_out,
                "total": item.serial_total,
                "serial_match": item.pk in serial_matched_ids,
                "detail_url": reverse(
                    "employees:stock_serial_detail",
                    kwargs={
                        "role_segment": segment,
                        "item_id": item.pk,
                    },
                ),
            }
        )

    return render(
        request,
        "items/stock_serials.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "rows": rows,
            "item_count": len(rows),
            "search": search,
            "display_shops": display_shops,
            "show_all_shops": len(display_shops) > 1,
            "shops_label": shops_label,
            "selected_shop_id": "",
            "stock_mode": "serials",
        },
    )


def _employee_display_name(profile):
    if profile is None:
        return "—"
    user = getattr(profile, "user", None)
    if user is not None:
        name = (user.get_full_name() or "").strip() or (user.username or "").strip()
        if name:
            return name
    employee_id = (getattr(profile, "employee_id", None) or "").strip()
    return employee_id or "—"


def _returned_serial_line_queryset(*, shop_id="", shop_ids=None, client_id=None, client_phone=""):
    from shops.models import ShopReceiptKind, ShopReceiptLine
    from shops.services import _normalize_phone

    lines = (
        ShopReceiptLine.objects.filter(
            returned_quantity__gt=0,
            receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
        )
        .select_related(
            "item",
            "receipt",
            "receipt__shop",
            "receipt__client",
            "receipt__created_by",
            "receipt__created_by__user",
            "receipt__last_returned_by",
            "receipt__last_returned_by__user",
        )
        .order_by(
            F("receipt__last_returned_at").desc(nulls_last=True),
            "-receipt__created_at",
            "-id",
        )
    )
    if str(shop_id).isdigit():
        lines = lines.filter(receipt__shop_id=int(shop_id))
    elif shop_ids is not None:
        lines = lines.filter(receipt__shop_id__in=list(shop_ids))
    if client_id is not None:
        lines = lines.filter(receipt__client_id=client_id)
    elif client_phone:
        normalized = _normalize_phone(client_phone)
        if normalized:
            lines = lines.filter(
                Q(receipt__client__phone_normalized=normalized)
                | Q(receipt__client_phone__icontains=normalized[-9:])
            )
        else:
            lines = lines.filter(receipt__client_phone__iexact=client_phone)
    return lines


def _client_info_from_receipt(receipt):
    from shops.services import find_client_by_phone

    client = receipt.client
    client_name = ""
    client_phone = ""
    client_id = None
    if client is not None:
        client_id = client.pk
        client_name = (client.full_name or "").strip()
        client_phone = (client.phone_number or "").strip()
    if not client_name:
        client_name = (receipt.client_name or "").strip()
    if not client_phone:
        client_phone = (receipt.client_phone or "").strip()
    if client_id is None and client_phone:
        matched = find_client_by_phone(client_phone)
        if matched is not None:
            client_id = matched.pk
            if not client_name:
                client_name = (matched.full_name or "").strip()
            if not client_phone:
                client_phone = (matched.phone_number or "").strip()
    return {
        "client_id": client_id,
        "client_name": client_name or "Walk-in",
        "client_phone": client_phone,
    }


def _return_reason_for_serial(line, serial_number: str) -> str:
    serial_key = str(serial_number or "").strip().upper()
    if not serial_key:
        return ""
    reason = ""
    for batch in line.return_batches or []:
        if not isinstance(batch, dict):
            continue
        batch_serials = {
            str(value).strip().upper()
            for value in (batch.get("serials") or [])
            if str(value).strip()
        }
        if serial_key not in batch_serials:
            continue
        batch_reason = str(batch.get("reason") or "").strip()
        if batch_reason:
            reason = batch_reason
    return reason


def _iter_returned_serial_rows(lines):
    for line in lines:
        returned_serials = [
            str(s).strip()
            for s in (line.returned_serial_numbers or [])
            if str(s).strip()
        ]
        if not returned_serials:
            continue
        receipt = line.receipt
        client_info = _client_info_from_receipt(receipt)
        item_name = (line.item.name if line.item_id else "") or line.item_name
        item_category = (line.item.category if line.item_id else "") or ""
        for serial in returned_serials:
            yield {
                **client_info,
                "item_id": line.item_id,
                "item_name": item_name,
                "item_category": item_category,
                "serial_number": serial,
                "receipt_number": receipt.receipt_number,
                "shop_id": receipt.shop_id,
                "shop_name": receipt.shop.name if receipt.shop_id else "—",
                "bought_at": receipt.created_at,
                "amount_paid": line.unit_price,
                "served_by": _employee_display_name(receipt.created_by),
                "returned_at": receipt.last_returned_at or receipt.created_at,
                "received_by": _employee_display_name(receipt.last_returned_by),
                "return_reason": _return_reason_for_serial(line, serial),
            }


def stock_serial_movements(request, profile, meta, module):
    """Chronological stock events that include serial numbers, for allocated shops."""
    from .models import Item

    search = (request.GET.get("q") or "").strip()
    range_type, day_start, day_end, filter_context = _report_range_bounds(request)
    event_filter = _parse_movement_event_filter(request.GET.get("event_type"))

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="serial-movements",
        shop_id="",
        profile=profile,
    )

    filter_shops = _serial_shops_for_profile(profile)
    shops_by_id = {shop.pk: shop for shop in filter_shops}
    selected_shop_ids = [
        pk for pk in _parse_id_list(request.GET.getlist("shop_id")) if pk in shops_by_id
    ]
    active_shop_ids = selected_shop_ids or [shop.pk for shop in filter_shops]
    display_shops = (
        [shops_by_id[pk] for pk in selected_shop_ids]
        if selected_shop_ids
        else list(filter_shops)
    )
    shops_label = _serial_shops_label(display_shops)
    shop_ids_for_query = active_shop_ids

    serial_items = list(
        Item.objects.filter(track_serial_number=True).order_by("category", "name")
    )
    movement_events = []
    if serial_items and shop_ids_for_query:
        movement_events, _, _, _, _ = _build_movement_timeline(
            shop_ids=shop_ids_for_query,
            day_start=day_start,
            day_end=day_end,
            item_mode="items",
            selected_categories=[],
            selected_item_ids=[item.pk for item in serial_items],
            report_items=serial_items,
            event_filter=event_filter,
        )
    if event_filter != "all":
        movement_events = _filter_movement_events(movement_events, event_filter)
    movement_events = [
        event
        for event in movement_events
        if event.get("serial_numbers")
    ]

    search_key = search.upper()
    rows = []
    for event in movement_events:
        for serial in event["serial_numbers"]:
            if search_key and search_key not in serial:
                continue
            rows.append(
                {
                    "happened_at": event["happened_at"],
                    "event_type": event["event_type"],
                    "event_label": event["event_label"],
                    "item_name": event["item_name"],
                    "item_category": event["item_category"],
                    "item_suspended": bool(event.get("item_suspended")),
                    "item_deleted": bool(event.get("item_deleted")),
                    "serial_number": serial,
                    "shop_name": event.get("shop_name") or "—",
                    "from_label": event.get("from_label", "—"),
                    "to_label": event.get("to_label", "—"),
                    "by": event.get("by", "—"),
                }
            )

    rows.sort(key=lambda row: row["happened_at"], reverse=True)

    report_kind = _parse_report_kind(request.GET.get("report_kind"))
    if (request.GET.get("download") or "").strip() == "1":
        return _serial_movements_download(
            rows=rows,
            report_kind=report_kind,
            event_filter=event_filter,
            filter_context=filter_context,
            shops_label=shops_label,
        )

    return render(
        request,
        "items/stock_serial_movements.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "rows": rows,
            "row_count": len(rows),
            "search": search,
            "filter_shops": filter_shops,
            "selected_shop_ids": set(selected_shop_ids),
            "display_shops": display_shops,
            "shops_label": shops_label,
            "event_filter": event_filter,
            "report_kind": report_kind,
            "stock_mode": "serial-movements",
            **filter_context,
        },
    )


def _serial_movements_download(
    *, rows, report_kind, event_filter, filter_context, shops_label
):
    """PDF download of the filtered serial-movement rows.

    ``actual`` renders the on-screen ledger; ``audit`` collapses rows into a
    per-serial sheet with blank Seen / Note columns for physical checks.
    """
    from django.utils import timezone as dj_timezone

    from shops.services import get_company_profile

    company = get_company_profile()
    company_name = (getattr(company, "name", None) or "").strip() or "MY-SHOP"
    logo_path = ""
    if getattr(company, "logo", None):
        try:
            logo_path = company.logo.path
        except Exception:
            logo_path = ""

    # Group the report by shop when the selection covers more than one.
    multi_shop = len({(row.get("shop_name") or "") for row in rows}) > 1

    if report_kind == "audit":
        headers = [
            "Item",
            "Serial",
            "Events",
            "Last event",
            "Expected location",
            "Seen",
            "Note",
        ]
        if multi_shop:
            headers = ["Shop"] + headers
        per_serial = {}
        for row in rows:
            entry = per_serial.get(row["serial_number"])
            if entry is None:
                entry = per_serial[row["serial_number"]] = {
                    "item": row["item_name"],
                    "events": 0,
                    "last": None,
                    "last_label": "",
                    "location": "",
                    "shop": row.get("shop_name") or "—",
                }
            entry["events"] += 1
            if entry["last"] is None or row["happened_at"] > entry["last"]:
                entry["last"] = row["happened_at"]
                entry["last_label"] = row["event_label"]
                entry["location"] = row["to_label"]
                entry["shop"] = row.get("shop_name") or "—"
        pdf_rows = []
        total_events = 0
        for serial, entry in per_serial.items():
            total_events += entry["events"]
            last = ""
            if entry["last"] is not None:
                date_str, time_str = _format_movement_pdf_date_time(entry["last"])
                last = f"{entry['last_label']} · {date_str} {time_str}".strip()
            body = [
                entry["item"],
                serial,
                entry["events"],
                last or "—",
                entry["location"] or "—",
                "",
                "",
            ]
            pdf_rows.append([entry["shop"], *body] if multi_shop else body)
        pdf_rows.sort(
            key=lambda r: (
                str(r[0]).lower(),
                str(r[1]).lower(),
                str(r[2]).lower(),
            )
            if multi_shop
            else (str(r[0]).lower(), str(r[1]).lower())
        )
        if pdf_rows:
            total_row = ["Total", "", total_events, "", "", "", ""]
            pdf_rows.append(
                ["Total", "", "", total_events, "", "", "", ""]
                if multi_shop
                else total_row
            )
    else:
        headers = ["When", "Type", "Item", "Serial", "From", "To", "By"]
        if multi_shop:
            headers = ["Shop"] + headers
            rows = sorted(
                rows,
                key=lambda r: (
                    str(r.get("shop_name") or "") in ("", "—"),
                    str(r.get("shop_name") or "").lower(),
                ),
            )
        pdf_rows = []
        for row in rows:
            date_str, time_str = _format_movement_pdf_date_time(row["happened_at"])
            body = [
                f"{date_str} {time_str}".strip() or "—",
                row["event_label"],
                row["item_name"],
                row["serial_number"],
                row["from_label"],
                row["to_label"],
                row["by"],
            ]
            pdf_rows.append([row["shop_name"], *body] if multi_shop else body)

    filename = _stock_report_download_filename(
        "serial-movements",
        filter_context,
        event_filter=event_filter,
        report_kind=report_kind,
    )
    pdf_bytes = build_stock_report_pdf(
        company_name=company_name,
        page_mode="serial-movements",
        period_label=(filter_context.get("report_period_label") or "").strip()
        or "—",
        event_filter=event_filter,
        event_filter_label=_movement_event_filter_label(event_filter),
        shop_label=shops_label,
        report_kind=report_kind,
        generated_at=dj_timezone.localtime(dj_timezone.now()),
        logo_path=logo_path,
        company_phone=(getattr(company, "phone_number", None) or "").strip(),
        company_email=(getattr(company, "email", None) or "").strip(),
        company_location=(getattr(company, "location", None) or "").strip(),
        report_rows=pdf_rows,
        report_headers=headers,
    )
    return _stock_report_pdf_response(filename=filename, pdf_bytes=pdf_bytes)


def stock_serial_returns(request, profile, meta, module):
    """Clients who returned serial-tracked items at allocated shops."""
    from employees.access import role_url_segment

    search = (request.GET.get("q") or "").strip()

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="return-clients",
        shop_id="",
        profile=profile,
    )

    display_shops = _serial_shops_for_profile(profile)
    shops_label = _serial_shops_label(display_shops)
    shop_index = {shop.pk: index for index, shop in enumerate(display_shops)}

    lines = _returned_serial_line_queryset(
        shop_ids=[shop.pk for shop in display_shops]
    )
    clients = {}
    for row in _iter_returned_serial_rows(lines):
        key = (
            f"id:{row['client_id']}"
            if row["client_id"]
            else f"phone:{(row['client_phone'] or row['client_name']).strip().lower()}"
        )
        entry = clients.get(key)
        if entry is None:
            entry = {
                "client_id": row["client_id"],
                "client_name": row["client_name"],
                "client_phone": row["client_phone"],
                "return_count": 0,
                "shop_returns": [0] * len(display_shops),
                "last_returned_at": row["returned_at"],
                "serials": set(),
            }
            clients[key] = entry
        if row.get("serial_number"):
            entry["serials"].add(str(row["serial_number"]).strip().lower())
        entry["return_count"] += 1
        shop_pk = row.get("shop_id")
        if shop_pk in shop_index:
            entry["shop_returns"][shop_index[shop_pk]] += 1
        if row["returned_at"] and (
            entry["last_returned_at"] is None
            or row["returned_at"] > entry["last_returned_at"]
        ):
            entry["last_returned_at"] = row["returned_at"]
            entry["client_name"] = row["client_name"]
            entry["client_phone"] = row["client_phone"]

    segment = role_url_segment(profile.role)
    rows = []
    for entry in clients.values():
        if search:
            needle = search.lower()
            hay = f"{entry['client_name']} {entry['client_phone']}".lower()
            if needle not in hay and not any(
                needle in serial for serial in entry["serials"]
            ):
                continue
        if entry["client_id"]:
            detail_url = reverse(
                "employees:stock_serial_return_client",
                kwargs={
                    "role_segment": segment,
                    "client_id": entry["client_id"],
                },
            )
        else:
            detail_url = reverse(
                "employees:stock_serial_return_guest",
                kwargs={"role_segment": segment},
            )
            from urllib.parse import urlencode

            detail_url = (
                f"{detail_url}?{urlencode({'phone': entry['client_phone'] or '', 'name': entry['client_name']})}"
            )
        rows.append(
            {k: v for k, v in entry.items() if k != "serials"}
            | {"detail_url": detail_url}
        )

    rows.sort(
        key=lambda r: (
            r["last_returned_at"] is None,
            -(r["last_returned_at"].timestamp() if r["last_returned_at"] else 0),
            (r["client_name"] or "").lower(),
        )
    )

    return render(
        request,
        "items/stock_serial_returns.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "rows": rows,
            "client_count": len(rows),
            "search": search,
            "display_shops": display_shops,
            "show_all_shops": len(display_shops) > 1,
            "shops_label": shops_label,
            "selected_shop_id": "",
            "stock_mode": "return-clients",
        },
    )


def _enrich_returned_serial_rows(rows, *, role_segment: str):
    """Attach live serial status, reason, and history URL for return-client rows."""
    from .models import ItemSerial, ItemSerialStatus

    item_ids = {row["item_id"] for row in rows if row.get("item_id")}
    serial_keys = {
        (row["item_id"], str(row["serial_number"] or "").strip().upper())
        for row in rows
        if row.get("item_id") and str(row.get("serial_number") or "").strip()
    }
    serials = {}
    if item_ids:
        for serial in ItemSerial.objects.filter(item_id__in=item_ids).select_related(
            "shop", "item"
        ):
            key = (serial.item_id, str(serial.serial_number or "").strip().upper())
            if key in serial_keys:
                serials[key] = serial

    sale_lookups = {}
    return_lookups = {}
    for item_id in item_ids:
        # Lazy caches keyed by item so status matches serial detail pages.
        sale_lookups[item_id] = None
        return_lookups[item_id] = None

    labels = dict(ItemSerialStatus.choices)
    enriched = []
    for row in rows:
        item_id = row.get("item_id")
        serial_number = str(row.get("serial_number") or "").strip()
        serial = serials.get((item_id, serial_number.upper())) if item_id else None
        status = "returned"
        status_label = "Returned"
        status_reason = ""
        history_url = ""
        can_change_status = False
        if serial is not None:
            if sale_lookups.get(item_id) is None:
                sale_lookups[item_id] = _serial_sale_lookup(serial.item)
            if return_lookups.get(item_id) is None:
                return_lookups[item_id] = _serial_return_lookup(serial.item)
            status, status_label, _event = _serial_unit_state(
                serial, sale_lookups[item_id], return_lookups[item_id]
            )
            status_reason = (serial.status_reason or "").strip()
            can_change_status = True
            history_url = reverse(
                "employees:stock_serial_history",
                kwargs={
                    "role_segment": role_segment,
                    "item_id": item_id,
                    "serial_number": serial.serial_number,
                },
            )
        display_reason = status_reason or row.get("return_reason") or ""
        enriched.append(
            {
                **row,
                "unit_status": status,
                "unit_status_label": status_label or labels.get(status, status),
                "status_reason": status_reason,
                "display_reason": display_reason,
                "history_url": history_url,
                "can_change_status": can_change_status,
                "serial_pk": serial.pk if serial is not None else None,
            }
        )
    return enriched


def stock_serial_return_client(
    request, profile, meta, module, *, client_id=None, guest_phone="", guest_name=""
):
    """Returned serial items for one client at allocated shops."""
    from employees.access import role_url_segment
    from shops.models import Client

    from .models import ItemSerial, ItemSerialStatus

    search = (request.GET.get("q") or "").strip()
    segment = role_url_segment(profile.role)

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="return-clients",
        shop_id="",
        profile=profile,
    )

    display_shops = _serial_shops_for_profile(profile)
    shops_label = _serial_shops_label(display_shops)
    allocated_shop_ids = [shop.pk for shop in display_shops]

    client = None
    if client_id is not None:
        client = get_object_or_404(Client, pk=client_id)
        client_name = (client.full_name or "").strip() or "Client"
        client_phone = (client.phone_number or "").strip()
        lines = _returned_serial_line_queryset(
            shop_ids=allocated_shop_ids, client_id=client.pk
        )
    else:
        guest_phone = (guest_phone or request.GET.get("phone") or "").strip()
        guest_name = (guest_name or request.GET.get("name") or "").strip()
        if not guest_phone and not guest_name:
            raise Http404("Client not found.")
        client_name = guest_name or "Walk-in"
        client_phone = guest_phone
        lines = _returned_serial_line_queryset(
            shop_ids=allocated_shop_ids, client_phone=guest_phone or guest_name
        )

    def _redirect_here():
        if client_id is not None:
            url = reverse(
                "employees:stock_serial_return_client",
                kwargs={"role_segment": segment, "client_id": client_id},
            )
        else:
            from urllib.parse import urlencode

            url = reverse(
                "employees:stock_serial_return_guest",
                kwargs={"role_segment": segment},
            )
            query = urlencode(
                {
                    key: value
                    for key, value in {
                        "phone": client_phone,
                        "name": client_name if client_name != "Walk-in" else "",
                        "q": search,
                    }.items()
                    if value
                }
            )
            if query:
                url = f"{url}?{query}"
        if search and client_id is not None:
            from urllib.parse import urlencode

            url = f"{url}?{urlencode({'q': search})}"
        return redirect(url)

    if request.method == "POST":
        item_id = (request.POST.get("item_id") or "").strip()
        serial_number = (request.POST.get("serial_number") or "").strip()
        new_status = (request.POST.get("status") or "").strip()
        reason = (request.POST.get("reason") or "").strip()
        try:
            serial = ItemSerial.objects.select_related("item", "shop").get(
                item_id=item_id,
                serial_number__iexact=serial_number,
            )
            message = apply_serial_status(
                profile=profile,
                serial=serial,
                new_status=new_status,
                reason=reason,
            )
        except ItemSerial.DoesNotExist:
            messages.error(request, "That returned serial could not be found.")
        except ValidationError as exc:
            messages.error(
                request,
                exc.messages[0] if getattr(exc, "messages", None) else str(exc),
            )
        else:
            messages.success(request, message)
        return _redirect_here()

    rows = []
    for row in _iter_returned_serial_rows(lines):
        if client_id is None:
            # Guest pages: keep rows matching this phone/name group.
            phone_match = (row["client_phone"] or "").strip() == client_phone
            name_match = (row["client_name"] or "").strip().lower() == client_name.lower()
            if client_phone and not phone_match:
                continue
            if not client_phone and not name_match:
                continue
        if search:
            needle = search.lower()
            hay = " ".join(
                [
                    row["serial_number"],
                    row["item_name"],
                    row["item_category"],
                    row["receipt_number"],
                    row["shop_name"],
                    row["served_by"],
                    row["received_by"],
                    row.get("return_reason") or "",
                ]
            ).lower()
            if needle not in hay:
                continue
        rows.append(row)

    rows = _enrich_returned_serial_rows(rows, role_segment=segment)

    list_url = reverse(
        "employees:workspace_module",
        kwargs={"role_segment": segment, "module_slug": "stock-management"},
    )
    list_href = f"{list_url}?mode=return-clients"

    return render(
        request,
        "items/stock_serial_return_client.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "client_name": client_name,
            "client_phone": client_phone,
            "rows": rows,
            "row_count": len(rows),
            "search": search,
            "list_href": list_href,
            "shops_label": shops_label,
            "stock_mode": "return-clients",
            "status_choices": ItemSerialStatus.choices,
        },
    )


def stock_serial_detail(request, profile, meta, module, item_id):
    """Show serial numbers for one item at the employee's allocated shops."""
    from employees.access import role_url_segment

    from .models import ItemSerial

    item = get_object_or_404(Item, pk=item_id, track_serial_number=True)
    search = (request.GET.get("q") or "").strip()
    status_filter = (request.GET.get("status") or "all").strip().lower()
    if status_filter not in (
        "all",
        "in_stock",
        "sold",
        "returned",
        "returned_in_stock",
        "returned_out",
        "returned_sold",
        "out",
    ):
        status_filter = "all"
    range_type, range_start, range_end, filter_context = _report_range_bounds(request)
    if (request.GET.get("range") or "").strip().lower() != range_type:
        range_type, range_start, range_end = "all", None, None
        filter_context = {**filter_context, "report_range": "all", "report_period_label": "All time"}

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="serials",
        shop_id="",
        profile=profile,
    )

    filter_shops = _serial_shops_for_profile(profile)
    shops_by_id = {shop.pk: shop for shop in filter_shops}
    selected_shop_ids = [
        pk for pk in _parse_id_list(request.GET.getlist("shop_id")) if pk in shops_by_id
    ]
    active_shop_ids = selected_shop_ids or [shop.pk for shop in filter_shops]
    display_shops = (
        [shops_by_id[pk] for pk in selected_shop_ids]
        if selected_shop_ids
        else list(filter_shops)
    )
    shop_ids = set(active_shop_ids)
    shops_label = _serial_shops_label(display_shops)

    serials_qs = ItemSerial.objects.filter(item=item).select_related("shop")
    if shop_ids:
        serials_qs = serials_qs.filter(
            Q(shop_id__in=shop_ids) | Q(shop__isnull=True)
        )
    else:
        serials_qs = serials_qs.none()
    if search:
        serials_qs = serials_qs.filter(serial_number__icontains=search)

    sale_by_serial = _serial_sale_lookup(item)
    return_by_serial = _serial_return_lookup(item)
    movement_lookup = _serial_stock_movement_lookup(item)
    rows = []
    in_stock_count = 0
    sold_count = 0
    returned_count = 0
    returned_after_counts = {key: 0 for key in RETURNED_AFTER_LABELS}
    out_count = 0

    segment = role_url_segment(profile.role)
    for serial in serials_qs:
        # Client-returned serials stay Returned, with where the unit is now
        # (back in stock, stocked out, or sold again).
        status, status_label, event, returned_after, _returned = _serial_display_state(
            serial, sale_by_serial, return_by_serial
        )
        event_shop_id = event.get("shop_id") if event else None
        if shop_ids and serial.shop_id not in shop_ids and event_shop_id not in shop_ids:
            continue
        status_at = _serial_status_at(
            serial, status, event, movement_lookup, returned_after
        )
        if range_start is not None and not (
            status_at and range_start <= status_at < range_end
        ):
            continue
        if status == "sold":
            sold_count += 1
        elif status == "returned":
            returned_count += 1
            if returned_after:
                returned_after_counts[returned_after] += 1
        elif status == "in_stock":
            in_stock_count += 1
        else:
            out_count += 1

        row_filter_key = f"returned_{returned_after}" if returned_after else status
        if status_filter not in ("all", status, row_filter_key):
            continue

        rows.append(
            {
                "serial_number": serial.serial_number,
                "status": status,
                "status_label": status_label,
                "shop_name": serial.shop.name if serial.shop_id else "—",
                "client_name": event["client_name"] if event else "",
                "client_phone": event["client_phone"] if event else "",
                "receipt_number": event["receipt_number"] if event else "",
                "sold_at": event.get("sold_at") if event else None,
                "status_at": status_at,
                "returned_after": returned_after,
                "returned_after_label": RETURNED_AFTER_LABELS.get(returned_after, ""),
                "returned_at": _returned.get("returned_at") if _returned else None,
                "kind_label": event["kind_label"] if event else "",
                "sale_shop_name": event["shop_name"] if event else "",
                "history_url": reverse(
                    "employees:stock_serial_history",
                    kwargs={
                        "role_segment": segment,
                        "item_id": item.pk,
                        "serial_number": serial.serial_number,
                    },
                ),
            }
        )
    list_url = reverse(
        "employees:workspace_module",
        kwargs={"role_segment": segment, "module_slug": "stock-management"},
    )
    list_href = f"{list_url}?mode=serials"

    return render(
        request,
        "items/stock_serial_detail.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "item": item,
            "rows": rows,
            "row_count": len(rows),
            "in_stock_count": in_stock_count,
            "sold_count": sold_count,
            "returned_count": returned_count,
            "returned_in_stock_count": returned_after_counts["in_stock"],
            "returned_out_count": returned_after_counts["out"],
            "returned_sold_count": returned_after_counts["sold"],
            "out_count": out_count,
            "search": search,
            "status_filter": status_filter,
            "list_href": list_href,
            "filter_shops": filter_shops,
            "selected_shop_ids": set(selected_shop_ids),
            "display_shops": display_shops,
            "shops_label": shops_label,
            "stock_mode": "serials",
            **filter_context,
        },
    )


def _build_serial_history_events(*, item, serial, shop_ids):
    """All stock/sale/return events for one serial, oldest first."""
    from shops.models import ShopReceiptKind, ShopReceiptLine, ShopReceiptStatus

    from .models import (
        StockMovementLine,
        StockMovementType,
        StockOutReason,
        StockRequestStatus,
    )

    serial_key = str(serial.serial_number or "").strip().upper()
    events = []
    type_labels = {
        StockMovementType.IN: "Stock in",
        StockMovementType.OUT: "Stock out",
        StockMovementType.REQUEST: "Stock transfer",
    }

    lines = (
        StockMovementLine.objects.filter(item=item)
        .select_related(
            "item",
            "movement",
            "movement__shop",
            "movement__requested_from_shop",
            "movement__created_by__user",
            "movement__responded_by__user",
        )
        .order_by("movement__created_at", "id")
    )
    for line in lines:
        if not _serial_list_contains(line.serial_numbers, serial_key):
            continue
        movement = line.movement
        counts_toward_transfer = False
        transfer_direction = ""
        if movement.movement_type == StockMovementType.REQUEST:
            counts_toward_transfer = _request_transfer_counts_toward_units(movement)
            transfer_direction = _transfer_direction(movement, shop_ids)
        event_type = movement.movement_type
        event_label = type_labels.get(
            movement.movement_type, movement.get_movement_type_display()
        )
        if movement.movement_type == StockMovementType.OUT:
            reason = (line.reason or "").strip().lower()
            if reason == StockOutReason.TRANSFER:
                event_type = "transfer_fulfilled"
                event_label = "Transfer (Sent)"
            elif reason == StockOutReason.RETURN:
                event_label = "Supplier return"
        if transfer_direction:
            event_label = _transfer_event_label(
                event_type=event_type,
                direction=transfer_direction,
            )
        event = _timeline_event_from_movement_line(
            movement=movement,
            line=line,
            happened_at=movement.created_at,
            event_type=event_type,
            event_label=event_label,
            actor=movement.created_by,
            counts_toward_transfer=counts_toward_transfer,
            transfer_direction=transfer_direction,
        )
        event["detail"] = (line.note or "").strip()
        events.append(event)
        if (
            movement.movement_type == StockMovementType.REQUEST
            and movement.request_status == StockRequestStatus.FULFILLED
            and movement.responded_at
        ):
            transfer_direction = _transfer_direction(movement, shop_ids)
            fulfilled = _timeline_event_from_movement_line(
                movement=movement,
                line=line,
                happened_at=movement.responded_at,
                event_type="transfer_fulfilled",
                event_label=_transfer_event_label(
                    event_type="transfer_fulfilled",
                    direction=transfer_direction,
                ),
                actor=movement.responded_by,
                transfer_direction=transfer_direction,
            )
            fulfilled["detail"] = (line.note or "").strip()
            events.append(fulfilled)

    receipt_lines = (
        ShopReceiptLine.objects.filter(
            item=item,
            receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
        )
        .select_related(
            "receipt",
            "receipt__shop",
            "receipt__created_by__user",
            "receipt__last_returned_by__user",
            "receipt__client",
            "item",
        )
        .order_by("receipt__created_at", "id")
    )
    for line in receipt_lines:
        receipt = line.receipt
        has_return = _serial_list_contains(line.returned_serial_numbers, serial_key)
        has_sale = _serial_list_contains(line.serial_numbers, serial_key) or has_return
        if receipt.status == ShopReceiptStatus.CANCELLED and not has_return:
            continue
        parties = _movement_parties_for_receipt(receipt=receipt)
        if has_sale:
            events.append(
                {
                    "happened_at": receipt.created_at,
                    "event_type": "sale",
                    "event_label": "Stock sale",
                    "from_label": parties["from_label"],
                    "to_label": parties["to_label"],
                    "by": _employee_display_name(receipt.created_by),
                    "detail": receipt.receipt_number or "",
                    "movement_id": None,
                }
            )
        if has_return:
            events.append(
                {
                    "happened_at": receipt.last_returned_at or receipt.created_at,
                    "event_type": "returned",
                    "event_label": "Client return",
                    "from_label": parties["to_label"],
                    "to_label": parties["from_label"],
                    "by": _employee_display_name(receipt.last_returned_by),
                    "detail": receipt.receipt_number or "",
                    "movement_id": None,
                }
            )

    if not any(event.get("event_type") == "in" for event in events) and serial.created_at:
        events.append(
            {
                "happened_at": serial.created_at,
                "event_type": "in",
                "event_label": "Registered",
                "from_label": "—",
                "to_label": serial.shop.name if serial.shop_id else "—",
                "by": "—",
                "detail": "",
                "movement_id": None,
            }
        )

    events.sort(key=lambda row: (row["happened_at"], row.get("movement_id") or 0))
    return events


def stock_serial_history(request, profile, meta, module, item_id, serial_number):
    """Show every movement for one serial from registration to now."""
    from employees.access import role_url_segment
    from employees.models import SHOP_ASSIGNABLE_ROLES

    from .models import ItemSerial, ItemSerialStatus

    item = get_object_or_404(Item, pk=item_id, track_serial_number=True)
    serial = get_object_or_404(
        ItemSerial.objects.select_related("shop", "item"),
        item=item,
        serial_number__iexact=(serial_number or "").strip(),
    )

    display_shops = _serial_shops_for_profile(profile)
    shop_ids = [shop.pk for shop in display_shops]
    if getattr(profile, "role", None) in SHOP_ASSIGNABLE_ROLES:
        if not shop_ids:
            raise Http404("Serial not found.")
        if serial.shop_id is not None and serial.shop_id not in shop_ids:
            raise Http404("Serial not found.")

    if request.method == "POST":
        try:
            message = apply_serial_status(
                profile=profile,
                serial=serial,
                new_status=request.POST.get("status") or "",
                reason=request.POST.get("reason") or "",
            )
        except ValidationError as exc:
            messages.error(
                request,
                exc.messages[0] if getattr(exc, "messages", None) else str(exc),
            )
        else:
            messages.success(request, message)
        segment = role_url_segment(profile.role)
        return redirect(
            "employees:stock_serial_history",
            role_segment=segment,
            item_id=item.pk,
            serial_number=serial.serial_number,
        )

    page_sidebar = sidebar_for_stock_management(
        profile.role,
        active_mode="serials",
        shop_id="",
        profile=profile,
    )

    rows = _build_serial_history_events(
        item=item, serial=serial, shop_ids=shop_ids
    )

    sale_by_serial = _serial_sale_lookup(item)
    return_by_serial = _serial_return_lookup(item)
    status, status_label, event, _returned_after, _returned = _serial_display_state(
        serial, sale_by_serial, return_by_serial
    )

    segment = role_url_segment(profile.role)
    list_href = reverse(
        "employees:stock_serial_detail",
        kwargs={"role_segment": segment, "item_id": item.pk},
    )

    return render(
        request,
        "items/stock_serial_history.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "item": item,
            "serial": serial,
            "rows": rows,
            "row_count": len(rows),
            "unit_status": status,
            "unit_status_label": status_label,
            "unit_shop_name": (
                event["shop_name"]
                if event and status in ("sold", "returned")
                else (serial.shop.name if serial.shop_id else "—")
            ),
            "status_choices": ItemSerialStatus.choices,
            "status_is_manual": bool((serial.status_override or "").strip()),
            "status_reason": (serial.status_reason or "").strip(),
            "list_href": list_href,
            "stock_mode": "serials",
        },
    )


@active_employee_required
@require_GET
def stock_management_print(request, role_segment):
    """Printable stock list: items only, items+prices, or items+stock."""
    from employees.access import get_profile_for_request, role_url_segment
    from employees.module_permissions import require_module_permission
    from shops.services import get_company_profile
    from django.utils import timezone

    profile = get_profile_for_request(request)
    if profile is None or not profile.is_active_employee:
        raise Http404("Not found.")
    if role_url_segment(profile.role) != role_segment:
        raise Http404("Not found.")

    denied = require_module_permission(request, profile, "stock-management", "print")
    if denied is not None:
        return denied

    layout = (request.GET.get("layout") or "items").strip().lower()
    if layout not in ("items", "prices", "stock", "balances", "shelf"):
        layout = "items"

    paper = (request.GET.get("paper") or "a4").strip().lower()
    if paper in ("58",):
        paper = "50"
    if paper not in ("a4", "80", "50"):
        paper = "a4"

    all_shops = actionable_shops_for_profile(profile)
    shops_by_id = {shop.pk: shop for shop in all_shops}

    selected_shops = []
    if layout == "shelf":
        shelf_shops_by_id = {
            shop.pk: shop for shop in all_shops if _shop_shelf_mode_enabled(shop)
        }
        raw_ids = request.GET.getlist("shop_id")
        if not raw_ids and request.GET.get("shop_ids"):
            raw_ids = [
                part.strip()
                for part in str(request.GET.get("shop_ids") or "").split(",")
                if part.strip()
            ]
        for raw in raw_ids:
            try:
                shop_id = int(raw)
            except (TypeError, ValueError):
                continue
            shop = shelf_shops_by_id.get(shop_id)
            if shop is not None:
                selected_shops.append(shop)
        # No shop filter → all shelf-mode shops in scope.
        if not selected_shops:
            selected_shops = list(shelf_shops_by_id.values())
        if not selected_shops:
            return render(
                request,
                "items/stock_print.html",
                {
                    "error": "No shelf shops are available for your account.",
                    "layout": layout,
                    "paper": paper,
                    "document": None,
                    "printed_at": timezone.localtime(),
                    "company_name": "",
                    "auto_print": False,
                    "is_download": False,
                    "a4_page_estimate": 1,
                },
                status=400,
            )
    elif layout in ("prices", "stock", "balances"):
        raw_ids = request.GET.getlist("shop_id")
        if not raw_ids and request.GET.get("shop_ids"):
            raw_ids = [
                part.strip()
                for part in str(request.GET.get("shop_ids") or "").split(",")
                if part.strip()
            ]
        for raw in raw_ids:
            try:
                shop_id = int(raw)
            except (TypeError, ValueError):
                continue
            shop = shops_by_id.get(shop_id)
            if shop is not None:
                selected_shops.append(shop)
        if not selected_shops:
            if (request.GET.get("estimate") or "").strip() == "1":
                return JsonResponse(
                    {
                        "ok": False,
                        "error": "Select at least one shop to print prices or stock.",
                    },
                    status=400,
                )
            return render(
                request,
                "items/stock_print.html",
                {
                    "error": "Select at least one shop to print prices or stock.",
                    "layout": layout,
                    "paper": paper,
                    "document": None,
                    "printed_at": timezone.localtime(),
                    "company_name": "",
                    "auto_print": False,
                    "is_download": False,
                    "a4_page_estimate": 1,
                },
                status=400,
            )

    if layout == "shelf":
        from items.shelf_stock_take import build_shelf_print_document

        document = build_shelf_print_document(shops=selected_shops)
    else:
        document = build_stock_print_document(
            layout=layout, shops=selected_shops
        )
    company = get_company_profile()
    company_name = (getattr(company, "name", None) or "").strip() or "MY-SHOP"
    printed_at = timezone.localtime()
    as_download = (request.GET.get("download") or "").strip() == "1"
    as_estimate = (request.GET.get("estimate") or "").strip() == "1"

    if as_estimate:
        pages = int(document.get("a4_page_estimate") or estimate_stock_print_a4_pages(document))
        return JsonResponse(
            {
                "ok": True,
                "paper": "a4",
                "layout": layout,
                "item_count": document.get("item_count") or 0,
                "category_count": len(document.get("categories") or []),
                "a4_page_estimate": pages,
                "shop_label": document.get("shop_label") or "",
            }
        )

    if as_download:
        if layout == "shelf":
            return JsonResponse(
                {
                    "ok": False,
                    "error": "Downloads are not available for shelf stock yet.",
                },
                status=400,
            )
        from io import BytesIO

        stamp = printed_at.strftime("%Y-%m-%d")
        layout_slug = layout.replace(" ", "-")
        file_format = (request.GET.get("format") or "").strip().lower()
        if file_format == "xlsx":
            try:
                xlsx_bytes = build_stock_print_xlsx(
                    document=document,
                    company_name=company_name,
                    printed_at=printed_at,
                )
            except ImportError:
                return JsonResponse(
                    {
                        "ok": False,
                        "error": (
                            "Excel export is not available on this server. "
                            "Install openpyxl (pip install openpyxl) and restart the app."
                        ),
                    },
                    status=503,
                )
            except Exception:
                return JsonResponse(
                    {
                        "ok": False,
                        "error": "Could not build the Excel file. Try again.",
                    },
                    status=500,
                )
            filename = f"stock-list-{layout_slug}-{stamp}.xlsx"
            response = FileResponse(
                BytesIO(xlsx_bytes),
                as_attachment=True,
                filename=filename,
                content_type=(
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                ),
            )
            response["Content-Length"] = str(len(xlsx_bytes))
            response["Cache-Control"] = "no-store"
            response["X-Content-Type-Options"] = "nosniff"
            return response

        paper = "a4"
        try:
            pdf_bytes = build_stock_print_pdf(
                document=document,
                company_name=company_name,
                printed_at=printed_at,
            )
        except Exception:
            return JsonResponse(
                {
                    "ok": False,
                    "error": "Could not build the PDF file. Try again.",
                },
                status=500,
            )
        filename = f"stock-list-a4-{layout_slug}-{stamp}.pdf"
        response = FileResponse(
            BytesIO(pdf_bytes),
            as_attachment=True,
            filename=filename,
            content_type="application/pdf",
        )
        response["Content-Length"] = str(len(pdf_bytes))
        response["Cache-Control"] = "no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    if paper == "a4":
        document = pair_stock_print_a4_rows(document)

    context = {
        "document": document,
        "layout": layout,
        "paper": paper,
        "error": "",
        "printed_at": printed_at,
        "company_name": company_name,
        "a4_page_estimate": document.get("a4_page_estimate")
        or estimate_stock_print_a4_pages(document),
        "a4_dual": bool(document.get("a4_dual")),
        "auto_print": (request.GET.get("auto") or "").strip() == "1",
        "is_download": False,
    }

    return render(request, "items/stock_print.html", context)


@require_GET
def item_photo(request, item_id):
    """Serve item photos through Django (works when /media/ is not web-exposed)."""
    item = get_object_or_404(Item, pk=item_id)
    return _serve_item_photo(item)


@require_GET
def shelf_photo(request, shelf_item_id):
    """Serve shelf-item photos through Django (works when /media/ is not web-exposed)."""
    item = get_object_or_404(ShelfItem, pk=shelf_item_id)
    return _serve_item_photo(item)


def _serve_item_photo(item):
    field = item.image
    if not field:
        raise Http404("Photo not found.")
    try:
        name = (getattr(field, "name", None) or "").strip()
        storage = getattr(field, "storage", None)
        if not name or storage is None or not storage.exists(name):
            raise Http404("Photo not found.")
        content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        response = FileResponse(field.open("rb"), content_type=content_type)
        # Versioned public URLs (?v=filename) handle replacement; keep a short cache.
        response["Cache-Control"] = "public, max-age=3600"
        return response
    except (ValueError, OSError, AttributeError) as exc:
        raise Http404("Photo not found.") from exc
