from itertools import groupby
import json
import re
from decimal import Decimal
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, DecimalField, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import slugify
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods, require_POST

from employees.access import (
    active_employee_required,
    get_profile_for_request,
    profile_support_pass,
    role_from_url_segment,
    role_home_url_name,
    role_url_segment,
)
from employees.models import SHOP_ASSIGNABLE_ROLES
from employees.countries import COUNTRY_DIAL_CODES
from employees.throttle import rate_limit
from employees.workspace import (
    day_report_counted_statuses,
    day_report_section_enabled,
    day_report_status_mode,
    get_dashboard_module,
    sidebar_for_my_shop,
    sidebar_for_shop_management,
)
from employees.services import verify_active_employee_code
from items.models import (
    Item,
    ShopItemPrice,
    ShopStock,
    StockEntrySource,
    StockMovement,
    StockMovementType,
    StockRequestStatus,
)
from items.services import (
    _clamp_price,
    _fallback_list_price,
    _is_free_price,
    _parse_price,
    apply_stock_movement,
    build_stock_catalog_page,
    last_buying_prices_for_items,
    list_shop_low_stock_alerts,
    respond_to_stock_request,
    search_suppliers,
    shop_has_low_stock_alerts,
)

from .models import (
    ExpenseCategory,
    ExpensePaymentStatus,
    PrintAgentJob,
    Shop,
    ShopReceiptKind,
    ShopReceiptLine,
    ShopReceiptStatus,
    COUNTED_RECEIPT_STATUSES,
)
from .agent_views import agent_setup_key
from .daraja_stk import (
    get_stk_payment,
    handle_stk_callback,
    initiate_stk_push,
    refresh_stk_payment_if_pending,
    stk_payment_payload,
    stk_ready,
    sync_callback_base_from_request,
)
from .services import (
    _qty_label,
    _qty_number,
    active_riders_payload,
    authenticate_shop_login,
    authenticate_shop_selection,
    build_expense_supplier_receipt,
    build_stock_in_supplier_receipt,
    build_stock_request_dispatch_note,
    build_stock_request_goods_received,
    build_shop_day_prompt,
    build_shop_day_report_pdf,
    close_shop_day,
    ITEM_ACTIVE_COUNT_CACHE_KEY,
    ITEM_ACTIVE_COUNT_CACHE_TTL,
    list_shop_day_prompts,
    shop_day_floor_state,
    shop_working_hours_status_map,
    require_shop_day_for_sale,
    complete_shop_checkout,
    create_shop,
    day_session_balance_summary,
    day_session_report_details,
    stock_mode_of,
    till_summary_payload,
    delete_shop,
    find_client_by_phone,
    format_kenya_phone,
    client_phone_for_receipt,
    get_company_display_name,
    get_company_pos_settings,
    get_company_profile,
    get_company_stock_settings,
    get_company_theme,
    get_company_working_hours_settings,
    get_theme_for_shop,
    get_communications_settings,
    get_daraja_settings,
    get_effective_pos_settings,
    get_last_closed_shop_day,
    get_last_shop_day_for,
    get_open_shop_day,
    get_shop_pos_settings,
    get_shop_receipt_detail,
    confirm_shop_receipt,
    list_shop_day_sessions,
    list_shop_receipts,
    open_shop_day,
    pos_settings_as_dict,
    pos_toggle_enabled,
    preview_receipt_number,
    apply_receipt_copy,
    receipt_font_style,
    receipt_accepted_payment_methods_label,
    receipt_maintainer_line,
    receipt_phone_for_shop,
    receipt_print_copies,
    receipt_qr_for_settings,
    receipt_return_notice_line,
    register_customer_prepayment,
    register_owner_drawing,
    register_shop_expense,
    return_shop_receipt_items,
    search_clients_by_name,
    search_expense_suppliers,
    set_shop_maintainer_phone,
    SHOP_POS_FIELD_NAMES,
    SHOP_RECEIPT_FIELD_NAMES,
    STOCK_MODE_FIELDS,
    set_shop_return_notice_text,
    set_shop_mpesa_payment_details,
    set_shop_pos_override,
    set_shop_pos_setting,
    set_shop_receipt_font_style,
    set_shop_receipt_number_formats,
    set_shop_receipt_paper_width,
    set_shop_receipt_phone,
    set_shop_receipt_qr_settings,
    set_shop_delivery_amount,
    set_shop_tax_percent,
    set_shop_theme,
    shop_day_balance_channels,
    toggle_shop_hidden,
    toggle_shop_suspended,
    update_shop,
    verify_shop_password,
)
from .session import (
    allocated_shop_names_for_profile,
    clear_active_shop,
    get_shop_for_profile,
    persist_shop_portal_session,
    profile_allocated_to_shop,
    resolve_active_shop,
    resolve_portal_shop,
    resolve_shop_for_floor,
    set_active_shop,
    shop_floor_required,
    shops_for_profile,
)

EMPTY_FORM = {
    "name": "",
    "location": "",
    "latitude": "",
    "longitude": "",
    "maps_url": "",
    "email": "",
    "phone_number": "",
    "login_code": "",
}


def _form_data_from_post(post) -> dict:
    return {
        "name": post.get("name", "").strip().upper(),
        "location": post.get("location", "").strip().upper(),
        "latitude": (post.get("latitude") or "").strip(),
        "longitude": (post.get("longitude") or "").strip(),
        "maps_url": (post.get("maps_url") or "").strip(),
        "email": post.get("email", "").strip().lower(),
        "phone_number": post.get("phone_number", "").strip().upper(),
        "login_code": post.get("login_code", "").strip(),
    }


def _validation_errors(exc: ValidationError) -> list:
    return exc.messages if hasattr(exc, "messages") else [str(exc)]


def _shop_management_in_scope(profile, shop) -> bool:
    """Shop-scoped staff may only manage shops allocated to them."""
    if profile is None or getattr(profile, "role", None) not in SHOP_ASSIGNABLE_ROLES:
        return True
    return profile.assigned_shops.filter(pk=shop.pk).exists()


def _shops_for_shop_management(profile):
    qs = Shop.objects.select_related("created_by__user").order_by("name")
    if getattr(profile, "role", None) in SHOP_ASSIGNABLE_ROLES:
        return list(qs.filter(assigned_employees=profile))
    return list(qs)


def _wants_json_response(request) -> bool:
    accept = (request.headers.get("Accept") or "").lower()
    requested_with = (request.headers.get("X-Requested-With") or "").lower()
    return (
        "application/json" in accept
        or requested_with == "xmlhttprequest"
        or (request.POST.get("ajax") or "") == "1"
    )


@require_http_methods(["GET", "POST"])
def shop_management(request, profile, meta, module, page_sidebar):
    from employees.module_permissions import (
        module_capabilities,
        require_module_permission,
    )

    form_data = dict(EMPTY_FORM)
    form_errors = []
    open_register_modal = False
    open_edit_modal = False
    edit_shop = None
    caps = module_capabilities(profile, "shop-management")

    if request.method == "POST":
        action = (request.POST.get("action") or "register").strip()
        shop_id = (request.POST.get("shop_id") or "").strip()
        denied = require_module_permission(
            request, profile, "shop-management", action
        )
        if denied is not None:
            return denied

        if action == "register":
            form_data = _form_data_from_post(request.POST)
            try:
                create_shop(profile, request.POST, request.FILES)
            except ValidationError as exc:
                form_errors = _validation_errors(exc)
                open_register_modal = True
            else:
                messages.success(request, f"Shop “{form_data['name']}” registered successfully.")
                return redirect(request.path)

        elif action == "edit":
            edit_shop = get_object_or_404(Shop, pk=shop_id)
            if not _shop_management_in_scope(profile, edit_shop):
                messages.error(request, "You are not allocated to that shop.")
                return redirect(request.path)
            form_data = _form_data_from_post(request.POST)
            try:
                update_shop(edit_shop, request.POST, request.FILES)
            except ValidationError as exc:
                form_errors = _validation_errors(exc)
                open_edit_modal = True
            else:
                messages.success(request, f"Shop “{form_data['name']}” updated successfully.")
                return redirect(request.path)

        elif action == "toggle_suspend":
            shop = get_object_or_404(Shop, pk=shop_id)
            if not _shop_management_in_scope(profile, shop):
                messages.error(request, "You are not allocated to that shop.")
                return redirect(request.path)
            toggle_shop_suspended(shop)
            state = "suspended" if shop.is_suspended else "unsuspended"
            messages.success(request, f"Shop “{shop.name}” {state}.")
            return redirect(request.path)

        elif action == "toggle_hide":
            shop = get_object_or_404(Shop, pk=shop_id)
            if not _shop_management_in_scope(profile, shop):
                messages.error(request, "You are not allocated to that shop.")
                return redirect(request.path)
            toggle_shop_hidden(shop)
            state = "hidden" if shop.is_hidden else "visible"
            messages.success(request, f"Shop “{shop.name}” is now {state}.")
            return redirect(request.path)

        elif action == "delete":
            shop = get_object_or_404(Shop, pk=shop_id)
            if not _shop_management_in_scope(profile, shop):
                messages.error(request, "You are not allocated to that shop.")
                return redirect(request.path)
            name = shop.name
            delete_shop(shop)
            messages.success(request, f"Shop “{name}” deleted.")
            return redirect(request.path)

        else:
            messages.error(request, "Unknown action.")
            return redirect(request.path)
    else:
        denied = require_module_permission(request, profile, "shop-management", "view")
        if denied is not None:
            return denied

    shops = _shops_for_shop_management(profile)

    return render(
        request,
        "shops/shop_management.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
            "role_segment": role_url_segment(profile.role),
            "shops": shops,
            "shop_count": len(shops),
            "form_data": form_data,
            "form_errors": form_errors,
            "open_register_modal": open_register_modal,
            "open_edit_modal": open_edit_modal,
            "edit_shop": edit_shop,
            "module_permissions": caps,
            "google_maps_api_key": getattr(settings, "GOOGLE_MAPS_API_KEY", "") or "",
        },
    )


def _shop_products_rows(shop, submitted=None):
    """Row dicts for the shop products page: every item, its sold flag and price.

    ``submitted`` carries ``{item_id: {"price": raw, "sold": bool}}`` so a
    failed POST re-renders exactly what the user typed.
    """
    items = list(
        Item.objects.filter(is_suspended=False).order_by("category", "name")
    )
    price_rows = {
        row.item_id: row
        for row in ShopItemPrice.objects.filter(shop=shop).only(
            "item_id", "price", "is_sold"
        )
    }
    stock_rows = {
        item_id: qty
        for item_id, qty in ShopStock.objects.filter(shop=shop).values_list(
            "item_id", "quantity"
        )
    }
    submitted = submitted or {}
    rows = []
    for item in items:
        existing = price_rows.get(item.pk)
        default_price = (
            existing.price if existing is not None else _fallback_list_price(item)
        )
        default_sold = existing.is_sold if existing is not None else True
        entry = submitted.get(item.pk)
        price_value = (
            entry["price"] if entry is not None else f"{default_price:.2f}"
        )
        sold = entry["sold"] if entry is not None else default_sold
        rows.append(
            {
                "item": item,
                "price": price_value,
                "sold": sold,
                "stock_label": _qty_label(stock_rows.get(item.pk, Decimal("0"))),
                "min_price": item.minimum_selling_price,
            }
        )
    return rows


@active_employee_required
@require_http_methods(["GET", "POST"])
def shop_products_management(request, role_segment, shop_id):
    """Pick which items a shop sells and set that shop's prices, in bulk."""
    from employees.module_permissions import require_module_permission

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")

    expected_segment = role_url_segment(profile.role)
    if role_segment != expected_segment:
        return redirect(
            "employees:shop_products_management",
            role_segment=expected_segment,
            shop_id=shop_id,
        )

    denied = require_module_permission(
        request, profile, "shop-management", "products"
    )
    if denied is not None:
        return denied

    shop = get_object_or_404(Shop, pk=shop_id)
    if not _shop_management_in_scope(profile, shop):
        messages.error(request, "You are not allocated to that shop.")
        return redirect(
            "employees:workspace_module",
            role_segment=expected_segment,
            module_slug="shop-management",
        )

    form_errors = []
    submitted = None

    if request.method == "POST":
        truthy = {"1", "true", "on", "yes"}
        # JS collapses every row into a single items_json field so large
        # catalogs stay under Django's DATA_UPLOAD_MAX_NUMBER_FIELDS limit
        # and host-level request filters; per-row fields are the fallback.
        json_rows = {}
        raw_payload = (request.POST.get("items_json") or "").strip()
        payload_sent = bool(raw_payload)
        if payload_sent:
            try:
                for entry in json.loads(raw_payload):
                    if not isinstance(entry, dict):
                        continue
                    try:
                        item_pk = int(str(entry.get("id") or "").strip())
                    except (TypeError, ValueError):
                        continue
                    json_rows[item_pk] = {
                        "sold": bool(entry.get("sold")),
                        "price": str(entry.get("price") or ""),
                    }
            except (TypeError, ValueError):
                form_errors.append(
                    "The submitted product list could not be read. "
                    "Go back and try again."
                )
        updates = []
        for item in Item.objects.filter(is_suspended=False).order_by(
            "category", "name"
        ):
            if payload_sent:
                entry = json_rows.get(item.pk) or {}
                raw_price = (entry.get("price") or "").strip()
                sold = bool(entry.get("sold"))
            else:
                raw_price = (request.POST.get(f"price_{item.pk}") or "").strip()
                sold = (
                    request.POST.get(f"sold_{item.pk}") or ""
                ).strip().lower() in truthy
            price = None
            if raw_price:
                if _is_free_price(raw_price):
                    # '-' / 0 / negative = free: keep it sold at KSh 0.00.
                    price = Decimal("0.00")
                else:
                    try:
                        price = _parse_price(raw_price, f"Price for {item.name}")
                    except ValidationError as exc:
                        form_errors.extend(_validation_errors(exc))
            updates.append(
                {
                    "item": item,
                    "sold": sold,
                    "raw_price": raw_price,
                    "price": price,
                }
            )

        if not form_errors:
            existing_rows = {
                row.item_id: row
                for row in ShopItemPrice.objects.filter(shop=shop)
            }
            enabled = 0
            with transaction.atomic():
                for entry in updates:
                    item = entry["item"]
                    if entry["price"] is not None:
                        price = _clamp_price(
                            entry["price"], item.minimum_selling_price
                        )
                    else:
                        current = existing_rows.get(item.pk)
                        price = (
                            current.price
                            if current is not None
                            else _fallback_list_price(item)
                        )
                    if entry["sold"]:
                        enabled += 1
                    ShopItemPrice.objects.update_or_create(
                        shop=shop,
                        item=item,
                        defaults={"price": price, "is_sold": entry["sold"]},
                    )
            messages.success(
                request,
                f"Products updated — {enabled} item{'s' if enabled != 1 else ''} "
                f"enabled at “{shop.name}”.",
            )
            return redirect(request.path)

        submitted = {
            entry["item"].pk: {
                "price": entry["raw_price"],
                "sold": entry["sold"],
            }
            for entry in updates
        }

    rows = _shop_products_rows(shop, submitted=submitted)
    sold_count = sum(1 for row in rows if row["sold"])
    module = get_dashboard_module("shop-management", profile.role) or {
        "slug": "shop-management",
        "label": "Shop Management",
        "icon": "store",
        "summary": "Configure shops, floors, and operations.",
    }

    return render(
        request,
        "shops/shop_products.html",
        {
            "profile": profile,
            "meta": {
                "title": f"{shop.name} products",
                "headline": f"Products at {shop.name}",
                "summary": "Choose what this shop sells and set its prices.",
                "icon": "store",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": sidebar_for_shop_management(
                profile.role, profile=profile
            ),
            "shop": shop,
            "rows": rows,
            "item_count": len(rows),
            "sold_count": sold_count,
            "form_errors": form_errors,
            "shop_management_url": reverse(
                "employees:workspace_module",
                kwargs={
                    "role_segment": expected_segment,
                    "module_slug": "shop-management",
                },
            ),
        },
    )


def _shop_workspace_url(shop):
    return reverse("employees:my_shop_workspace", kwargs={"shop_id": shop.pk})


def _shop_select_url(*, shop_id=""):
    url = reverse("employees:my_shop_select")
    if shop_id:
        from urllib.parse import urlencode

        return f"{url}?{urlencode({'shop_id': shop_id})}"
    return url


def _enter_shop(request, shop):
    set_active_shop(request, shop)
    persist_shop_portal_session(request)
    return redirect(_shop_workspace_url(shop))


def _shops_for_floor(profile, shop):
    if profile is None:
        return [shop]
    return shops_for_profile(profile)


def _shops_for_login(profile):
    """Shops shown on MY-SHOP login — includes unallocated shops for shop-scoped staff."""
    from shops.models import Shop

    if getattr(profile, "role", None) not in SHOP_ASSIGNABLE_ROLES:
        return shops_for_profile(profile)
    return list(Shop.objects.filter(is_hidden=False, is_suspended=False).order_by("name"))


def _shop_day_prompt_context(shop, profile, *, active=None, day_state=None, pos=None):
    if shop is None:
        return {}
    from employees.module_permissions import employee_may

    # Day toggle page already has the full open/close form — skip the popup there.
    if active == "day_toggle":
        return {}

    day_state = day_state if day_state is not None else shop_day_floor_state(shop=shop, pos=pos)
    day_toggle_url = reverse(
        "employees:my_shop_day_toggle", kwargs={"shop_id": shop.pk}
    )
    can_open_close = profile is None or employee_may(profile, "my-shop", "open_close")

    # Trading blocked → always show redirect prompt (even without open_close perm,
    # so staff know they must get an authorised person to open/close).
    if not day_state.get("can_trade"):
        mode = day_state.get("mode") or ("close" if day_state.get("is_open") else "open")
        return {
            "shop_day_modal": True,
            "shop_day_prompt": {
                "show": True,
                "mode": mode,
                "auto_open": True,
                "stale_open": bool(day_state.get("stale_open")),
                "compulsory": True,
                "redirect_only": True,
                "start_time": day_state["start_time"].strftime("%H:%M"),
                "end_time": day_state["end_time"].strftime("%H:%M"),
            },
            "shop_day_toggle_url": day_toggle_url,
            "shop_day_can_trade": False,
            "shop_day_stale_open": bool(day_state.get("stale_open")),
            "shop_day_is_open": bool(day_state.get("is_open")),
        }

    if not can_open_close:
        return {
            "shop_day_can_trade": True,
            "shop_day_stale_open": False,
            "shop_day_is_open": bool(day_state.get("is_open")),
        }

    prompt = build_shop_day_prompt(shop=shop, state=day_state, pos=pos)
    if not prompt.get("show"):
        return {
            "shop_day_can_trade": True,
            "shop_day_stale_open": False,
            "shop_day_is_open": bool(day_state.get("is_open")),
        }

    prompt = {**prompt, "redirect_only": True, "compulsory": True}
    return {
        "shop_day_modal": True,
        "shop_day_prompt": prompt,
        "shop_day_toggle_url": day_toggle_url,
        "shop_day_can_trade": True,
        "shop_day_stale_open": bool(prompt.get("stale_open")),
        "shop_day_is_open": True,
    }


def _shop_day_all_shops_context(shops, profile):
    from employees.module_permissions import employee_may

    settings_row = get_company_working_hours_settings()
    can_open_close = profile is None or employee_may(profile, "my-shop", "open_close")
    prompts = list_shop_day_prompts(shops=shops) if can_open_close else []
    status_map = shop_working_hours_status_map(shops=shops) if can_open_close else {}

    return {
        "working_hours_enabled": bool(settings_row.enabled),
        "shop_day_prompts": prompts,
        "shop_day_status_map": status_map,
        "shop_day_needs_open": sum(
            1 for row in prompts if row.get("mode") == "open"
        ),
        "shop_day_needs_close": sum(
            1 for row in prompts if row.get("mode") == "close"
        ),
    }


def _low_stock_alert_force_key(shop):
    return f"low_stock_alert_force_{shop.pk}"


def _portal_home_role(request):
    """Signed-in employee's role while a portal session drives the floor chrome."""
    if request is None:
        return None
    employee = get_profile_for_request(request)
    if employee is not None and employee.is_active_employee:
        return employee.role
    return None


def _shop_floor_chrome(
    shop, profile, shops, *, active, print_channels=None, request=None,
    pending_request_count=None, pending_stock_take_count=None, pos=None,
):
    portal = profile is None
    stock_request_status_url = ""
    if shop is not None:
        if pending_request_count is None:
            pending_request_count = (
                StockMovement.objects.filter(
                    movement_type=StockMovementType.REQUEST,
                    requested_from_shop=shop,
                    request_status=StockRequestStatus.PENDING,
                )
                .order_by()
                .count()
            )
        if pending_stock_take_count is None:
            from items.stock_take import pending_stock_take_count_for_shop

            pending_stock_take_count = pending_stock_take_count_for_shop(shop)
        from items.stock_take import stock_take_revision_for_shop

        stock_take_revision = stock_take_revision_for_shop(shop)
        # Icon badges = incoming only (this shop must confirm receipt).
        stock_request_status_url = reverse(
            "employees:my_shop_stock_request_status", kwargs={"shop_id": shop.pk}
        )
        stock_transfers_url = reverse(
            "employees:my_shop_stock_requests", kwargs={"shop_id": shop.pk}
        )
    else:
        pending_request_count = pending_request_count or 0
        pending_stock_take_count = pending_stock_take_count or 0
        stock_take_revision = ""
        stock_transfers_url = ""
    day_state = (
        shop_day_floor_state(shop=shop, pos=pos) if shop is not None else {}
    )
    open_session = day_state.get("open_session") if day_state else None
    shelf_pos = pos
    if shelf_pos is None and shop is not None:
        shelf_pos = get_effective_pos_settings(shop)
    shelf_mode_enabled = bool(getattr(shelf_pos, "enable_shelf_mode", False))
    low_stock_alerts = []
    low_stock_alert_force = False
    # Low stock popup only after a successful open, once per open session.
    if shop is not None and active == "workspace" and day_state.get("can_trade"):
        force_key = _low_stock_alert_force_key(shop)
        if request is not None:
            low_stock_alert_force = bool(request.session.get(force_key))
            if low_stock_alert_force:
                request.session.pop(force_key, None)
        if low_stock_alert_force:
            low_stock_alerts = list_shop_low_stock_alerts(shop)
    return {
        "profile": profile,
        "role_label": "Shop portal" if portal else profile.get_role_display(),
        "status_label": "Signed in" if portal else profile.get_status_display(),
        "page_sidebar": sidebar_for_my_shop(
            None if portal else profile.role,
            shop=shop,
            shops=shops,
            active=active,
            shop_open=bool(day_state.get("is_open")) and not bool(day_state.get("stale_open")),
            home_role=_portal_home_role(request) if portal else None,
            print_channels=print_channels,
            portal=portal,
            profile=profile,
            pending_request_count=pending_request_count,
            pending_stock_take_count=pending_stock_take_count,
            trade_in_enabled=bool(getattr(pos, "enable_trade_in", False)),
            trade_out_enabled=bool(getattr(pos, "enable_trade_out", False)),
            shelf_mode_enabled=shelf_mode_enabled,
            pos=pos,
        ),
        "shop": shop,
        "shops": shops,
        "shop_portal": portal,
        "stock_request_status_url": stock_request_status_url,
        "stock_transfers_url": stock_transfers_url,
        "stock_take_revision": stock_take_revision,
        "sidebar_pending_request_count": pending_request_count,
        "sidebar_pending_stock_take_count": pending_stock_take_count,
        "low_stock_alerts": low_stock_alerts,
        "low_stock_alert_count": len(low_stock_alerts),
        "low_stock_alert_force": low_stock_alert_force,
        "low_stock_alert_on_selling": False,
        "low_stock_open_session_id": open_session.pk if open_session else "",
        **_shop_day_prompt_context(
            shop, profile, active=active, day_state=day_state, pos=pos
        ),
    }


def _require_my_shop_permission(
    request,
    profile,
    submodule,
    *,
    as_json=False,
    login_code=None,
    actor=None,
    portal_ok=False,
    shop=None,
    ignore_pos_visibility=False,
):
    """
    Gate MY-SHOP actions against the acting employee.

    Shop portal sessions have no employee profile. Browsing is allowed with the
    shop password (`portal_ok=True`). Mutations must pass the staff 6-digit ID
    (`login_code` / `actor`) so that employee's matrix permissions apply.

    `ignore_pos_visibility` skips the POS-toggle visibility check (used by the
    cashier dashboard Sell popup, which is exempt from those switches); HR
    matrix rows and role defaults still apply.
    """
    from employees.module_permissions import require_module_permission
    from employees.services import invalid_staff_code_message, verify_active_employee_code

    acting = actor
    if acting is None and login_code is not None:
        acting = verify_active_employee_code(login_code)
    if acting is None:
        acting = profile
    if acting is None:
        if portal_ok:
            return None
        error = invalid_staff_code_message(login_code, shop=shop)
        if as_json:
            from django.http import JsonResponse

            return JsonResponse({"ok": False, "error": error}, status=403)
        from django.contrib import messages
        from django.shortcuts import redirect

        messages.error(request, error)
        return redirect(request.path)

    if ignore_pos_visibility:
        from django.contrib import messages
        from django.http import JsonResponse

        from employees.module_permissions import employee_may_unrestricted

        if employee_may_unrestricted(acting, "my-shop", submodule):
            return None
        label = f"my-shop/{submodule}"
        message = f"You do not have permission for {label}."
        if as_json:
            return JsonResponse(
                {"ok": False, "error": message, "code": "unauthorized"},
                status=403,
            )
        messages.error(request, message, extra_tags="unauthorized")
        from django.shortcuts import redirect

        return redirect(request.path)

    return require_module_permission(
        request, acting, "my-shop", submodule, as_json=as_json
    )


@rate_limit("login", methods=("POST",))
@require_http_methods(["GET", "POST"])
def shop_portal_login(request):
    """Public shop portal: choose a shop, then sign in with its password."""
    from employees.portal_auth import (
        begin_shop_portal_session,
        render_portal_login,
    )

    # ?switch=1 forces the login form even when a shop session already exists,
    # so a second tab can sign in instead of resuming the current session.
    switching = request.GET.get("switch") or request.POST.get("switch")

    portal_shop = resolve_portal_shop(request)
    if portal_shop is not None and request.method == "GET" and not switching:
        return redirect(_shop_workspace_url(portal_shop))

    # Viewing the login form must not end an existing employee session.
    # Successful shop sign-in also leaves any employee session intact.

    error = None
    login_code = ""
    selected_shop_id = ""
    if request.method == "POST":
        password = request.POST.get("password") or ""
        raw_shop_id = (request.POST.get("shop_id") or "").strip()
        login_code = re.sub(r"\D+", "", request.POST.get("login_code") or "")[:6]
        if raw_shop_id or "shop_id" in request.POST:
            selected_shop_id = raw_shop_id if raw_shop_id.isdigit() else ""
            if not selected_shop_id:
                error = "Select a shop to open."
            elif len(password) < 1:
                error = "Enter the shop password."
            else:
                shop = authenticate_shop_selection(selected_shop_id, password)
                if shop is None:
                    error = "Invalid shop or password. Please try again."
                else:
                    begin_shop_portal_session(request, shop)
                    return redirect(_shop_workspace_url(shop))
        elif len(login_code) != 6:
            # Older clients still post the 6-digit shop code.
            error = "Enter the 6-digit shop code."
        elif len(password) < 1:
            error = "Enter the shop password."
        else:
            shop = authenticate_shop_login(login_code, password)
            if shop is None:
                error = "Invalid shop code or password. Please try again."
            else:
                begin_shop_portal_session(request, shop)
                return redirect(_shop_workspace_url(shop))

    return render_portal_login(
        request,
        login_mode="shop",
        shop_error=error,
        shop_login_code=login_code,
        selected_shop_id=selected_shop_id,
        switch=switching,
    )


@require_http_methods(["GET", "POST"])
def shop_portal_logout(request):
    from employees.portal_auth import end_shop_portal_session

    end_shop_portal_session(request)
    return redirect("employees:shop_login")


def _render_shop_login(
    request,
    *,
    profile,
    shops,
    selected_shop=None,
    form_error="",
):
    meta = {
        "title": "Shop login",
        "headline": "Shop login",
        "summary": "Enter the shop password to open the floor workspace.",
        "icon": "store",
    }
    shop_day_ctx = _shop_day_all_shops_context(shops, profile)
    status_map = shop_day_ctx.get("shop_day_status_map") or {}
    return render(
        request,
        "shops/my_shop_select.html",
        {
            "profile": profile,
            "meta": meta,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": sidebar_for_my_shop(profile.role, shop=None, shops=shops),
            "shops": shops,
            "shop_login_rows": [
                {
                    "shop": shop,
                    "hours_status": status_map.get(str(shop.pk), ""),
                }
                for shop in shops
            ],
            "shop_count": len(shops),
            "multi_shop": len(shops) > 1,
            "selected_shop": selected_shop,
            "selected_shop_id": str(selected_shop.pk) if selected_shop else "",
            "selected_shop_hours_status": (
                status_map.get(str(selected_shop.pk), "") if selected_shop else ""
            ),
            "form_error": form_error,
            "dashboard_url": reverse(role_home_url_name(profile.role)),
            **shop_day_ctx,
        },
    )


@require_http_methods(["GET", "POST"])
def my_shop_entry(request):
    """MY-SHOP sidebar: open shop portal login without ending the current session."""
    return redirect("employees:shop_login")


@active_employee_required
@require_http_methods(["GET", "POST"])
def my_shop_select(request):
    """Select an authorised shop and authenticate with the shop password."""
    from employees.module_permissions import employee_may_any, permission_denied_response

    profile = get_profile_for_request(request)
    if not employee_may_any(profile, "my-shop"):
        from shops.services import get_company_display_name

        return permission_denied_response(
            request,
            profile,
            message=f"You do not have permission to access {get_company_display_name()}.",
        )
    shops = _shops_for_login(profile)

    if not shops:
        messages.info(
            request,
            "No active shops are available yet. Contact HR for shop access.",
        )
        return redirect(role_home_url_name(profile.role))

    if request.method == "POST":
        shop = resolve_shop_for_floor(profile, request.POST.get("shop_id"))
        password = request.POST.get("password") or ""
        if shop is None:
            return _render_shop_login(
                request,
                profile=profile,
                shops=shops,
                form_error="Select a shop to open.",
            )
        if not verify_shop_password(shop, password):
            return _render_shop_login(
                request,
                profile=profile,
                shops=shops,
                selected_shop=shop,
                form_error="Incorrect shop password. Try again.",
            )
        return _enter_shop(request, shop)

    preferred = resolve_shop_for_floor(profile, request.GET.get("shop_id"))
    active = resolve_active_shop(request, profile)
    # Resume unlocked shop unless the user is switching to a different shop.
    if active is not None and (preferred is None or str(preferred.pk) == str(active.pk)):
        return redirect(_shop_workspace_url(active))

    if preferred is None and len(shops) == 1:
        preferred = shops[0]

    return _render_shop_login(
        request,
        profile=profile,
        shops=shops,
        selected_shop=preferred,
    )


@active_employee_required
@require_POST
def my_shop_leave(request):
    clear_active_shop(request)
    return redirect(role_home_url_name(get_profile_for_request(request).role))


def _shop_switch_passwordless() -> bool:
    return bool(
        getattr(
            get_company_pos_settings(), "enable_passwordless_shop_switch", False
        )
    )


@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def my_shop_switch(request):
    """Move the signed-in session to another shop.

    Shop portal sessions switch the portal shop (password or the POS
    passwordless toggle, then land on that shop's floor). Employees acting
    in a shop-scoped role instead pick a **view shop** — the same session-only
    ``employee_acting_shop`` key the role picker uses — so role pages scope
    to that shop without touching the floor session. Allocated staff may only
    view their allocated shops (plus an "All shops" reset); unallocated staff
    may pick any active shop, mirroring the role picker's shop step.
    """
    from employees.access import SESSION_ACTING_SHOP_KEY, session_acting_shop_id
    from employees.portal_auth import begin_shop_portal_session
    from shops.session import session_expired_response

    portal_shop = resolve_portal_shop(request)
    profile = None
    if portal_shop is None:
        profile = get_profile_for_request(request)
        if profile is None or not profile.is_active_employee:
            return session_expired_response(request, as_json=True)
        if profile.role not in SHOP_ASSIGNABLE_ROLES:
            return JsonResponse(
                {
                    "ok": False,
                    "error": "This role does not use shop views.",
                },
                status=403,
            )
        allocated = list(
            profile.assigned_shops.filter(
                is_hidden=False, is_suspended=False
            ).order_by("name")
        )

    if request.method == "GET":
        if portal_shop is not None:
            shops = list(
                Shop.objects.filter(is_hidden=False, is_suspended=False).order_by(
                    "name"
                )
            )
            current_id = str(portal_shop.pk)
            all_option = None
        else:
            shops = allocated or list(
                Shop.objects.filter(is_hidden=False, is_suspended=False).order_by(
                    "name"
                )
            )
            current_id = session_acting_shop_id(request)
            all_option = (
                {
                    "id": "",
                    "name": "All shops",
                    "location": "See every allocated shop",
                }
                if len(allocated) > 1
                else None
            )
        return JsonResponse(
            {
                "ok": True,
                "mode": "portal" if portal_shop is not None else "view",
                # View picks never need the shop password.
                "passwordless": (
                    _shop_switch_passwordless()
                    if portal_shop is not None
                    else True
                ),
                "current_shop_id": current_id,
                "all_option": all_option,
                "shops": [
                    {
                        "id": str(shop.pk),
                        "name": shop.name,
                        "location": shop.location or "",
                        "login_code": shop.login_code or "",
                        "image_url": shop.image.url if shop.image else "",
                    }
                    for shop in shops
                ],
            }
        )

    shop_id = (request.POST.get("shop_id") or "").strip()

    if portal_shop is None:
        # View-scope the role workspace; no floor session is touched.
        if not shop_id:
            request.session.pop(SESSION_ACTING_SHOP_KEY, None)
        else:
            allowed_ids = {str(shop.pk) for shop in (
                allocated
                or Shop.objects.filter(is_hidden=False, is_suspended=False)
            )}
            if shop_id not in allowed_ids:
                return JsonResponse(
                    {"ok": False, "error": "You may not view that shop."},
                    status=403,
                )
            request.session[SESSION_ACTING_SHOP_KEY] = shop_id
        return JsonResponse(
            {
                "ok": True,
                "redirect": reverse(role_home_url_name(profile.role)),
            }
        )

    shop = (
        Shop.objects.filter(pk=shop_id, is_hidden=False, is_suspended=False)
        .only("id", "name", "password_hash", "is_hidden", "is_suspended")
        .first()
    )
    if shop is None:
        return JsonResponse(
            {"ok": False, "error": "Select a shop to open."}, status=400
        )
    if str(shop.pk) != str(portal_shop.pk):
        if not _shop_switch_passwordless():
            # Same bucket as shop sign-in: caps password guessing without
            # throttling passwordless hops.
            from employees.throttle import get_client_ip, is_rate_limited

            if is_rate_limited("login", get_client_ip(request)):
                return JsonResponse(
                    {
                        "ok": False,
                        "error": "Too many attempts. Wait a moment and try again.",
                    },
                    status=429,
                )
            if not verify_shop_password(
                shop, request.POST.get("password") or ""
            ):
                return JsonResponse(
                    {"ok": False, "error": "Incorrect shop password. Try again."},
                    status=403,
                )
        begin_shop_portal_session(request, shop)
        set_active_shop(request, shop)
    return JsonResponse({"ok": True, "redirect": _shop_workspace_url(shop)})


def _catalog_base_qs(shop=None):
    qs = Item.objects.filter(is_suspended=False)
    from shops.services import get_company_pos_settings

    if not getattr(get_company_pos_settings(), "enable_combo_items", True):
        qs = qs.filter(is_combo=False)
    if shop is not None:
        # Only items flagged "sold here" appear in this shop's catalogues.
        qs = qs.exclude(
            pk__in=ShopItemPrice.objects.filter(
                shop=shop, is_sold=False
            ).values("item_id")
        )
    return (
        qs.only(
            "id",
            "category",
            "name",
            "description",
            "shop_price",
            "minimum_selling_price",
            "use_individual_shop_prices",
            "avg_buy_qty",
            "discount_min_qty",
            "discount_amount",
            "track_serial_number",
            "is_combo",
            "deduct_stock_on_sale",
            "image",
            "is_suspended",
        )
        .order_by("category", "name")
    )


def _catalog_filter_qs(qs, *, q="", category=""):
    from items.services import item_text_search_q

    category = (category or "").strip()
    if category:
        qs = qs.filter(category=category)

    query = (q or "").strip()
    if query:
        qs = qs.filter(item_text_search_q(query))
    return qs


def _catalog_rows_for_items(shop, items):
    if not items:
        return []
    item_ids = [item.pk for item in items]
    stock_by_item = {
        item_id: qty
        for item_id, qty in ShopStock.objects.filter(
            shop=shop, item_id__in=item_ids
        ).values_list("item_id", "quantity")
    }
    price_by_item = {
        item_id: price
        for item_id, price in ShopItemPrice.objects.filter(
            shop=shop, item_id__in=item_ids
        ).values_list("item_id", "price")
    }
    from items.stock_take import open_stock_take_hide_sets
    from shops.services import item_stock_is_hidden, stock_hide_state

    hide_state = stock_hide_state()
    take_state = open_stock_take_hide_sets()
    rows = []
    for item in items:
        override = price_by_item.get(item.pk) if item.use_individual_shop_prices else None
        price = item.resolve_list_price(override)
        description = (item.description or "").strip()
        if len(description) > 160:
            description = description[:157].rstrip() + "..."
        image_url = item.public_image_url()
        rows.append(
            {
                "id": item.pk,
                "name": item.name,
                "category": item.category,
                "description": description,
                "price": str(price),
                "min_price": str(item.minimum_selling_price),
                "avg_buy_qty": int(item.avg_buy_qty or 1),
                "discount_min_qty": int(item.discount_min_qty or 0),
                "discount_amount": str(item.discount_amount or 0),
                "stock": _qty_number(stock_by_item.get(item.pk, 0)),
                "stock_hidden": item_stock_is_hidden(
                    item.pk,
                    item.category,
                    hide_state,
                    shop_id=shop.pk,
                    take_state=take_state,
                ),
                "sale_stock_tracked": bool(
                    getattr(item, "deduct_stock_on_sale", True)
                ),
                "sold_quantity": _qty_number(getattr(item, "sold_quantity", 0) or 0),

                "track_serial": bool(item.track_serial_number),
                "is_combo": bool(getattr(item, "is_combo", False)),
                "image_url": image_url,
            }
        )
    return rows


@require_http_methods(["GET"])
def main_website(request):
    """Public catalogue for the company main-website shop (preview + apex domain)."""
    from .services import get_main_website_shop

    shop = get_main_website_shop()
    if shop is None:
        return redirect("core:landing")
    return shop_website(request, shop.pk)


@require_http_methods(["GET"])
def shop_website(request, shop_id):
    """Public, shop-specific product catalogue."""
    shop = get_object_or_404(
        Shop.objects.filter(is_hidden=False, is_suspended=False), pk=shop_id
    )
    # The sold-quantity annotation joins items to the shop's whole receipt-line
    # history — expensive on an uncached public page, so cache the built
    # catalog briefly. Sales made within the TTL simply show up a little late.
    catalog_cache_key = f"shop_website_catalog:v1:{shop.pk}"
    cached_catalog = cache.get(catalog_cache_key)
    if cached_catalog is None:
        sale_filter = Q(
            shop_receipt_lines__receipt__shop=shop,
            shop_receipt_lines__receipt__kind__in=(
                ShopReceiptKind.SALE,
                ShopReceiptKind.CREDIT,
            ),
            shop_receipt_lines__receipt__status__in=COUNTED_RECEIPT_STATUSES,
        )
        items = list(
            _catalog_base_qs(shop)
            .annotate(
                sold_quantity=Coalesce(
                    Sum("shop_receipt_lines__quantity", filter=sale_filter),
                    Value(0),
                    output_field=DecimalField(max_digits=14, decimal_places=3),
                )
                - Coalesce(
                    Sum(
                        "shop_receipt_lines__returned_quantity",
                        filter=sale_filter,
                    ),
                    Value(0),
                    output_field=DecimalField(max_digits=14, decimal_places=3),
                )
            )
            .order_by("category", "-sold_quantity", "name")
        )
        rows_by_id = {
            row["id"]: row for row in _catalog_rows_for_items(shop, items)
        }
        categories = []
        for index, (category, group) in enumerate(
            groupby(items, key=lambda item: item.category), start=1
        ):
            categories.append(
                {
                    "name": category,
                    "anchor": f"{slugify(category) or 'category'}-{index}",
                    "items": [rows_by_id[item.pk] for item in group],
                }
            )
        cached_catalog = {"categories": categories, "item_count": len(items)}
        cache.set(catalog_cache_key, cached_catalog, 120)
    categories = cached_catalog["categories"]

    suggestions_url_template = reverse(
        "employees:shop_website_suggestions",
        kwargs={"shop_id": shop.pk, "item_id": 0},
    ).replace("/0/", "/__ID__/")
    whatsapp_phone = re.sub(r"\D+", "", format_kenya_phone(shop.phone_number or ""))
    branches = list(
        Shop.objects.filter(is_hidden=False, is_suspended=False)
        .only("id", "name", "location", "phone_number", "email")
        .order_by("name", "id")
    )

    return render(
        request,
        "shops/shop_website.html",
        {
            "shop": shop,
            "categories": categories,
            "item_count": cached_catalog["item_count"],
            "branches": branches,
            "suggestions_url_template": suggestions_url_template,
            "whatsapp_phone": whatsapp_phone,
            "google_maps_api_key": settings.GOOGLE_MAPS_API_KEY,
            "delivery_enabled": bool(
                get_effective_pos_settings(shop).enable_cart_delivery
            ),
            "delivery_amount": str(
                get_effective_pos_settings(shop).delivery_amount or "0.00"
            ),
        },
    )


@require_http_methods(["GET"])
def shop_website_suggestions(request, shop_id, item_id):
    """Return products commonly bought with an item at this shop."""
    shop = get_object_or_404(
        Shop.objects.filter(is_hidden=False, is_suspended=False), pk=shop_id
    )
    item = get_object_or_404(Item.objects.filter(is_suspended=False), pk=item_id)
    valid_receipts = Q(
        receipt__shop=shop,
        receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
        receipt__status__in=COUNTED_RECEIPT_STATUSES,
    )
    receipt_ids = ShopReceiptLine.objects.filter(
        valid_receipts, item=item
    ).values("receipt_id")
    suggested_items = list(
        Item.objects.filter(
            is_suspended=False,
            shop_receipt_lines__receipt_id__in=Subquery(receipt_ids),
        )
        .exclude(pk=item.pk)
        .exclude(
            pk__in=ShopItemPrice.objects.filter(
                shop=shop, is_sold=False
            ).values("item_id")
        )
        .annotate(
            together_count=Count(
                "shop_receipt_lines__receipt_id",
                filter=Q(shop_receipt_lines__receipt_id__in=Subquery(receipt_ids)),
                distinct=True,
            )
        )
        .order_by("-together_count", "name")[:6]
    )
    # Fallback: popular items in the same category when no co-purchase history.
    if not suggested_items and item.category:
        sale_filter = Q(
            shop_receipt_lines__receipt__shop=shop,
            shop_receipt_lines__receipt__kind__in=(
                ShopReceiptKind.SALE,
                ShopReceiptKind.CREDIT,
            ),
            shop_receipt_lines__receipt__status__in=COUNTED_RECEIPT_STATUSES,
        )
        suggested_items = list(
            Item.objects.filter(is_suspended=False, category=item.category)
            .exclude(pk=item.pk)
            .exclude(
                pk__in=ShopItemPrice.objects.filter(
                    shop=shop, is_sold=False
                ).values("item_id")
            )
            .annotate(
                sold_quantity=Coalesce(
                    Sum("shop_receipt_lines__quantity", filter=sale_filter),
                    Value(0),
                    output_field=DecimalField(max_digits=14, decimal_places=3),
                )
            )
            .order_by("-sold_quantity", "name")[:6]
        )
    return JsonResponse({"items": _catalog_rows_for_items(shop, suggested_items)})


def _catalog_items_by_category(shop):
    """Full catalog grouped by category (buy-stock / legacy callers)."""
    items = list(_catalog_base_qs(shop))
    if not items:
        return [], 0
    rows = _catalog_rows_for_items(shop, items)
    by_id = {row["id"]: row for row in rows}
    # Rebuild template-friendly structure with model instances for older pages.
    items_by_category = []
    for category, group in groupby(items, key=lambda item: item.category):
        group_rows = []
        for item in group:
            payload = by_id[item.pk]
            group_rows.append(
                {
                    "item": item,
                    "price": payload["price"],
                    "quantity": payload["stock"],
                }
            )
        items_by_category.append({"category": category, "items": group_rows})
    return items_by_category, len(items)


def build_shop_catalog_page(
    shop,
    *,
    q="",
    category="",
    page=1,
    page_size=120,
):
    """Paginated catalog payload for the MY-SHOP floor API."""
    from items.services import _paginate_queryset

    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = int(page_size or 120)
    except (TypeError, ValueError):
        page_size = 120
    page_size = min(max(page_size, 24), 240)

    # The floor lists sellable catalog items in every stock mode — shelf items
    # are the only ones excluded (they are never sold and never sent here).
    qs = _catalog_filter_qs(_catalog_base_qs(shop), q=q, category=category)
    page_data = _paginate_queryset(qs, page=page, page_size=page_size)
    rows = _catalog_rows_for_items(shop, page_data["items"])

    # Categories are unused by the floor JS; skip the distinct scan.
    return {
        "ok": True,
        "total": page_data["total"],
        "page": page_data["page"],
        "page_size": page_size,
        "has_more": page_data["has_more"],
        "next_page": page_data["next_page"],
        "categories": [],
        "items": rows,
        "q": (q or "").strip(),
        "category": (category or "").strip(),
    }


def _pending_stock_requests_for_shop(shop):
    """Incoming transfers waiting for this shop to confirm receipt."""
    requests = list(
        StockMovement.objects.filter(
            movement_type=StockMovementType.REQUEST,
            requested_from_shop=shop,
            request_status=StockRequestStatus.PENDING,
        )
        .select_related("shop", "created_by", "created_by__user")
        .prefetch_related("lines__item")
        .order_by("-created_at")
    )
    for movement in requests:
        movement.units_total = _qty_label(
            sum(
                (Decimal(line.quantity or 0) for line in movement.lines.all()),
                Decimal("0"),
            )
        )
        for line in movement.lines.all():
            # Receiver confirms against sent qty (stock leaves the sender on accept).
            line.available_qty = line.quantity
            line.transfer_max = line.quantity
    return requests


def _outgoing_pending_stock_requests_for_shop(shop):
    """Pending transfers this shop sent to other shops (awaiting confirmation)."""
    rows = list(
        StockMovement.objects.filter(
            movement_type=StockMovementType.REQUEST,
            shop=shop,
            request_status=StockRequestStatus.PENDING,
        )
        .select_related(
            "requested_from_shop",
            "created_by",
            "created_by__user",
        )
        .prefetch_related("lines__item")
        .order_by("-created_at")
    )
    for movement in rows:
        movement.units_total = _qty_label(
            sum(
                (Decimal(line.quantity or 0) for line in movement.lines.all()),
                Decimal("0"),
            )
        )
    return rows


def _stock_request_status_payload(shop):
    """Lean JSON for floor polling: incoming alerts + decision updates."""
    from django.db.models import Sum
    from items.stock_take import stock_take_revision_for_shop

    pending = list(
        StockMovement.objects.filter(
            movement_type=StockMovementType.REQUEST,
            requested_from_shop=shop,
            request_status=StockRequestStatus.PENDING,
        )
        .select_related("shop")
        .annotate(units=Sum("lines__quantity"))
        .order_by("-created_at")
        .values(
            "id",
            "created_at",
            "supplier_notified",
            "shop_id",
            "shop__name",
            "units",
        )
    )
    alerts = []
    for movement in pending:
        created = movement.get("created_at")
        entry = {
            "id": movement["id"],
            "from_shop": movement["shop__name"] or "Another shop",
            "units": _qty_number(movement["units"]),
            "created_at": created.isoformat() if created else "",
            "unseen": not movement["supplier_notified"],
        }
        alerts.append(entry)
    decisions = list(
        StockMovement.objects.filter(
            movement_type=StockMovementType.REQUEST,
            shop=shop,
            request_status__in=(
                StockRequestStatus.FULFILLED,
                StockRequestStatus.DECLINED,
            ),
            requester_notified=False,
        )
        .select_related("requested_from_shop")
        .order_by("-responded_at", "-created_at")
        .values(
            "id",
            "request_status",
            "requested_from_shop__name",
        )
    )
    decision_alerts = []
    for movement in decisions:
        decision_alerts.append(
            {
                "id": movement["id"],
                "status": movement["request_status"],
                "from_shop": movement["requested_from_shop__name"] or "another shop",
            }
        )
    unseen_count = sum(1 for row in alerts if row["unseen"])
    return {
        "ok": True,
        "pending_count": len(alerts),
        "badge_count": len(alerts),
        "unseen_count": unseen_count,
        "pending": alerts,
        "decision_count": len(decision_alerts),
        "decisions": decision_alerts,
        "stock_take_revision": stock_take_revision_for_shop(shop),
    }


def _stock_request_decisions_for_shop(shop):
    """Accepted/declined requests waiting for the requesting shop to acknowledge."""
    return list(
        StockMovement.objects.filter(
            movement_type=StockMovementType.REQUEST,
            shop=shop,
            request_status__in=(
                StockRequestStatus.FULFILLED,
                StockRequestStatus.DECLINED,
            ),
            requester_notified=False,
        )
        .select_related(
            "requested_from_shop",
            "responded_by",
            "responded_by__user",
            "created_by",
            "created_by__user",
        )
        .prefetch_related("lines__item")
        .order_by("-responded_at", "-created_at")
    )


def _previous_stock_requests_for_shop(shop, *, limit=20):
    """Fulfilled/declined requests this shop supplied or requested."""
    rows = list(
        StockMovement.objects.filter(
            movement_type=StockMovementType.REQUEST,
            request_status__in=(
                StockRequestStatus.FULFILLED,
                StockRequestStatus.DECLINED,
            ),
        )
        .filter(Q(requested_from_shop=shop) | Q(shop=shop))
        .select_related(
            "shop",
            "requested_from_shop",
            "responded_by",
            "responded_by__user",
            "created_by",
            "created_by__user",
        )
        .prefetch_related("lines__item")
        .order_by("-responded_at", "-created_at")[:limit]
    )
    for movement in rows:
        movement.is_incoming = (
            movement.requested_from_shop_id is not None
            and movement.requested_from_shop_id == shop.pk
        )
        movement.counterparty = (
            movement.shop if movement.is_incoming else movement.requested_from_shop
        )
        movement.units_total = _qty_label(
            sum(
                (Decimal(line.quantity or 0) for line in movement.lines.all()),
                Decimal("0"),
            )
        )
    return rows


def _cashier_foreign_day_denied(request, profile, shop, *, as_json=False):
    """Deny a cashier acting on a shop whose open day belongs to a colleague.

    The next cashier cannot trade, move money, or touch the open/close day
    tools while the previous cashier's session is still open — the blocked
    dashboard tells them to ask that cashier to close it first. Portal
    sessions and non-cashier roles are unaffected so the day can always be
    closed from the floor or by a manager.
    """
    from employees.models import EmployeeRole

    if (
        profile is None
        or getattr(profile, "role", None) != EmployeeRole.SHOP_CASHIER
        or profile_support_pass(profile)
    ):
        return None
    open_session = get_open_shop_day(shop)
    if open_session is None or open_session.opened_by_id == profile.pk:
        return None
    opened_user = open_session.opened_by.user
    opener = opened_user.get_full_name() or opened_user.username
    message = (
        f"{shop.name} is still open under {opener}. "
        f"Ask {opener} to close their session first."
    )
    if as_json or _wants_json_response(request):
        return JsonResponse({"ok": False, "error": message}, status=403)
    messages.error(request, message, extra_tags="unauthorized")
    return redirect("employees:role_shop_cashier")


def _cashier_own_days_only(profile) -> bool:
    """A cashier's day report/history covers only sessions they opened.

    The shop day belongs to whoever opened it (same rule as the foreign-day
    lockout); portal sessions and other roles keep the shop-wide view.
    A support pass (IT support / super admin acting as cashier) isn't really
    in session — it keeps the shop-wide view of every recorded day.
    """
    from employees.models import EmployeeRole

    return (
        profile is not None
        and getattr(profile, "role", None) == EmployeeRole.SHOP_CASHIER
        and not profile_support_pass(profile)
    )


def _require_active_shop_session(request, shop_id):
    portal_shop = resolve_portal_shop(request)
    if portal_shop is not None and str(portal_shop.pk) == str(shop_id):
        return None, portal_shop, None

    profile = get_profile_for_request(request)
    if profile is None:
        if portal_shop is not None:
            messages.error(request, "You are signed into a different shop.")
            return None, None, redirect(_shop_workspace_url(portal_shop))
        messages.info(request, "Sign in with the shop code to open this workspace.")
        return None, None, redirect("employees:shop_login")

    shop = resolve_shop_for_floor(profile, shop_id)
    if shop is None:
        messages.error(
            request,
            "You are not authorised to open that shop.",
            extra_tags="unauthorized",
        )
        return None, None, redirect("employees:my_shop")

    active = resolve_active_shop(request, profile)
    if active is None or str(active.pk) != str(shop.pk):
        messages.info(request, "Enter the shop password to open this workspace.")
        return None, None, redirect(_shop_select_url(shop_id=shop.pk))
    denied = _cashier_foreign_day_denied(request, profile, shop)
    if denied is not None:
        return profile, shop, denied
    return profile, shop, None


def _require_allocated_shop_access(request, shop_id):
    """
    Floor session OR an employee allocated to the shop.

    Tools that ask for a staff ID inside the payload (register expense,
    open/close shop day) also run from role dashboards (e.g. the cashier
    home) where the floor has not been unlocked — allocation is enough there
    because the staff ID still authorises the write.
    """
    portal_shop = resolve_portal_shop(request)
    if portal_shop is not None and str(portal_shop.pk) == str(shop_id):
        return None, portal_shop, None

    profile = get_profile_for_request(request)
    if profile is None:
        return _require_active_shop_session(request, shop_id)

    active = resolve_active_shop(request, profile)
    if active is not None and str(active.pk) == str(shop_id):
        denied = _cashier_foreign_day_denied(request, profile, active)
        if denied is not None:
            return profile, active, denied
        return profile, active, None

    shop = get_shop_for_profile(profile, shop_id)
    if shop is not None:
        denied = _cashier_foreign_day_denied(request, profile, shop)
        if denied is not None:
            return profile, shop, denied
        return profile, shop, None
    return _require_active_shop_session(request, shop_id)


def _require_shop_read_access(request, shop_id):
    """
    Read-only shop access for catalog APIs.

    Allows portal session, unlocked shop session, or an employee who is already
    assigned to the shop (so catalogs can be cached before the password unlock).
    Mutations still use _require_active_shop_session.
    """
    from shops.session import session_expired_response

    portal_shop = resolve_portal_shop(request)
    if portal_shop is not None and str(portal_shop.pk) == str(shop_id):
        return None, portal_shop, None

    profile = get_profile_for_request(request)
    if profile is None or not profile.is_active_employee:
        if portal_shop is not None:
            return None, None, JsonResponse(
                {"ok": False, "error": "Shop session required."}, status=403
            )
        return None, None, session_expired_response(request, as_json=True)

    shop = get_shop_for_profile(profile, shop_id)
    if shop is None:
        from employees.models import EmployeeRole
        from shops.models import Shop

        if profile.role in (
            EmployeeRole.SUPER_ADMIN,
            EmployeeRole.COMPANY_MANAGER,
            EmployeeRole.COMPANY_STORE_MANAGER,
            EmployeeRole.IT_SUPPORT,
        ):
            shop = Shop.objects.filter(
                pk=shop_id, is_hidden=False, is_suspended=False
            ).first()
        elif profile.role in SHOP_ASSIGNABLE_ROLES:
            active = resolve_active_shop(request, profile)
            if active is not None and str(active.pk) == str(shop_id):
                shop = active
        if shop is None:
            return None, None, JsonResponse(
                {"ok": False, "error": "Shop session required."}, status=403
            )
    denied = _cashier_foreign_day_denied(request, profile, shop, as_json=True)
    if denied is not None:
        return profile, shop, denied
    return profile, shop, None


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_workspace(request, shop_id):
    """Shop floor workspace: requires an authenticated shop session."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(request, profile, "workspace", portal_ok=True)
    if denied:
        return denied

    shops = _shops_for_floor(profile, shop)
    from django.core.cache import cache

    item_count = cache.get(ITEM_ACTIVE_COUNT_CACHE_KEY)
    if item_count is None:
        item_count = Item.objects.filter(is_suspended=False).count()
        cache.set(ITEM_ACTIVE_COUNT_CACHE_KEY, item_count, ITEM_ACTIVE_COUNT_CACHE_TTL)
    pending_requests = _pending_stock_requests_for_shop(shop)
    request_decisions = _stock_request_decisions_for_shop(shop)
    from employees.module_permissions import employee_may

    stock_take_context = (
        _stock_take_workspace_context(shop)
        if profile is None or employee_may(profile, "my-shop", "stock_count")
        else {}
    )
    pos_settings = get_effective_pos_settings(shop)
    pos_flags = pos_settings_as_dict(pos_settings)
    # Shelf items never appear on the floor (not sold); the catalog does in
    # every stock mode.
    floor_item_total = item_count
    from communications.automations import credit_whatsapp_required

    credit_whatsapp = credit_whatsapp_required()
    enabled_kinds = pos_flags["kinds"]
    enabled_payments = pos_flags["payment_methods"]
    enabled_print_channels = pos_flags["print_channels"]
    # Sale needs at least one payment method; otherwise hide it from the cart.
    cart_kinds = [
        kind
        for kind in enabled_kinds
        if (kind != "sale" or pos_flags["cash_sale_checkout"])
        and (
            profile is None
            or employee_may(profile, "my-shop", kind)
        )
    ]
    trade_kinds = [
        kind for kind in cart_kinds if kind in ("trade_out", "trade_in")
    ]
    picker_kinds = [kind for kind in cart_kinds if kind not in trade_kinds]
    default_kind = (
        picker_kinds[0] if picker_kinds else (cart_kinds[0] if cart_kinds else "")
    )
    default_payment = enabled_payments[0] if enabled_payments else ""
    default_print_via = enabled_print_channels[0] if enabled_print_channels else ""
    checkout_enabled = bool(cart_kinds)
    show_document_picker = len(picker_kinds) > 1
    payment_options_visible = bool(
        pos_flags.get("enable_cart_payment_options", True)
    )
    show_payment_picker = bool(
        default_kind == "sale"
        and pos_flags["cash_sale_checkout"]
        and enabled_payments
        and payment_options_visible
    )
    if not payment_options_visible and enabled_payments:
        default_payment = (
            "cash" if "cash" in enabled_payments else enabled_payments[0]
        )
    daraja_settings = get_daraja_settings()

    # Lean buy-stock modal context: avoid Item.count()/SUM(quantity) on every
    # workspace render. The catalog itself loads via JSON after the modal opens.
    meta = {
        "title": shop.name,
        "headline": shop.name,
        "summary": shop.location,
        "icon": "store",
    }
    delivery_riders = active_riders_payload()
    return render(
        request,
        "shops/my_shop_workspace.html",
        {
            **_shop_floor_chrome(
                shop,
                profile,
                shops,
                active="workspace",
                print_channels=enabled_print_channels,
                request=request,
                pending_request_count=len(pending_requests),
                pending_stock_take_count=stock_take_context.get(
                    "pending_stock_take_count"
                ),
                pos=pos_settings,
            ),
            "meta": meta,
            "item_count": item_count,
            "floor_item_total": floor_item_total,
            "category_count": 0,
            "pending_stock_requests": pending_requests,
            "pending_request_count": len(pending_requests),
            "stock_request_auto_open": any(
                not r.supplier_notified for r in pending_requests
            ),
            "stock_request_decisions": request_decisions,
            "stock_request_decision_count": len(request_decisions),
            "serial_search_url": reverse(
                "employees:my_shop_serial_search", kwargs={"shop_id": shop.pk}
            ),
            "catalog_url": reverse(
                "employees:my_shop_catalog", kwargs={"shop_id": shop.pk}
            ),
            "verify_login_code_url": reverse(
                "employees:my_shop_verify_login_code", kwargs={"shop_id": shop.pk}
            ),
            "stock_request_supplier_ack_url": reverse(
                "employees:my_shop_stock_request_supplier_ack",
                kwargs={"shop_id": shop.pk},
            ),
            "stock_request_decision_ack_url": reverse(
                "employees:my_shop_stock_request_results_ack_all",
                kwargs={"shop_id": shop.pk},
            ),
            "checkout_url": reverse(
                "employees:my_shop_checkout", kwargs={"shop_id": shop.pk}
            ),
            "stk_initiate_url": reverse(
                "employees:my_shop_stk_initiate", kwargs={"shop_id": shop.pk}
            ),
            "stk_status_url_template": reverse(
                "employees:my_shop_stk_status",
                kwargs={"shop_id": shop.pk, "payment_id": "00000000-0000-0000-0000-000000000000"},
            ).replace("00000000-0000-0000-0000-000000000000", "__ID__"),
            "print_relay_url": reverse(
                "employees:my_shop_print_relay", kwargs={"shop_id": shop.pk}
            ),
            "print_scan_url": reverse(
                "employees:my_shop_wifi_printer_scan", kwargs={"shop_id": shop.pk}
            ),
            "wifi_config_url": reverse(
                "employees:my_shop_wifi_printer_config", kwargs={"shop_id": shop.pk}
            ),
            "wifi_default_host": shop.wifi_printer_host or "",
            "wifi_default_port": shop.wifi_printer_port or 9100,
            "client_lookup_url": reverse(
                "employees:my_shop_client_lookup", kwargs={"shop_id": shop.pk}
            ),
            "pos_settings": pos_settings,
            "pos_flags": pos_flags,
            "enable_stk_push": daraja_settings.enable_stk_push,
            "stk_ready": stk_ready(),
            "stk_off_label": daraja_settings.stk_not_ready_reason() or "STK unavailable",
            "stk_blocker_message": daraja_settings.stk_blocker_message(),
            "stk_settings_url": reverse(
                "employees:role_settings_section",
                kwargs={
                    "role_segment": role_url_segment(
                        profile.role if profile else None
                    ),
                    "section": "company-daraja",
                },
            ),
            "cart_kinds": cart_kinds,
            "trade_kinds": trade_kinds,
            "checkout_enabled": checkout_enabled,
            "show_document_picker": show_document_picker,
            "show_payment_picker": show_payment_picker,
            "default_kind": default_kind,
            "default_payment": default_payment,
            "default_print_via": default_print_via,
            "credit_whatsapp": credit_whatsapp,
            "google_maps_api_key": getattr(settings, "GOOGLE_MAPS_API_KEY", "") or "",
            "delivery_riders": delivery_riders,
            "profile_allocated_to_shop": profile_allocated_to_shop(profile, shop),
            "buy_stock_modal": True,
            "buy_stock_next": reverse(
                "employees:my_shop_workspace", kwargs={"shop_id": shop.pk}
            ),
            "buy_stock_item_count": item_count,
            "countries": COUNTRY_DIAL_CODES,
            "supplier_search_url": reverse(
                "employees:my_shop_supplier_search", kwargs={"shop_id": shop.pk}
            ),
            "serial_check_url": reverse("employees:serial_in_stock_check"),
            "stock_requirements_json": json.dumps(
                get_company_stock_settings().as_requirements_dict()
            ),
            "stock_catalog_url": reverse(
                "employees:my_shop_buy_stock_catalog", kwargs={"shop_id": shop.pk}
            ),
            "use_stock_catalog_api": True,
            "register_expense_modal": True,
            "expense_next": reverse(
                "employees:my_shop_workspace", kwargs={"shop_id": shop.pk}
            ),
            "form_data": {
                "category": "",
                "name": "",
                "amount": "",
                "payment_status": "",
                "supplier_id": "",
                "supplier_name": "",
                "supplier_phone_country_code": "+254",
                "supplier_phone_country_iso": "KE",
                "supplier_phone_number": "",
                "login_code": "",
            },
            "form_errors": [],
            "expense_categories": [
                choice
                for choice in ExpenseCategory.choices
                if choice[0] != ExpenseCategory.OWNER_DRAWINGS
            ],
            "payment_statuses": ExpensePaymentStatus.choices,
            "expense_supplier_search_url": reverse(
                "employees:expense_supplier_search"
            ),
            "recent_expenses": [],
            **stock_take_context,
        },
    )


def _stock_take_workspace_context(
    shop, *, force_open=False, suppress_auto_open=False
):
    from items.models import (
        StockTakeAssignment,
        StockTakeAssignmentStatus,
        StockTakeStatus,
    )
    from items.stock_take import (
        close_overdue_stock_takes,
        stock_take_assignment_payload,
    )

    # One sweep + two reads (count + oldest) instead of a sweep per helper.
    close_overdue_stock_takes()
    pending_qs = StockTakeAssignment.objects.filter(
        shop=shop,
        status=StockTakeAssignmentStatus.PENDING,
        stock_take__status=StockTakeStatus.OPEN,
    )
    pending_count = pending_qs.order_by().count()
    assignment = (
        pending_qs.select_related("stock_take")
        .prefetch_related("counts__item")
        .order_by("stock_take__deadline", "id")
        .first()
    )
    results_url = reverse(
        "employees:my_shop_stock_count", kwargs={"shop_id": shop.pk}
    )
    if not assignment:
        return {
            "pending_stock_take": None,
            "pending_stock_take_payload": None,
            "stock_take_submit_url": "",
            "stock_take_results_url": results_url,
            "pending_stock_take_count": pending_count,
            "stock_take_force_open": False,
            "stock_take_suppress_auto_open": bool(suppress_auto_open),
        }
    return {
        "pending_stock_take": assignment,
        "pending_stock_take_payload": stock_take_assignment_payload(assignment),
        "stock_take_submit_url": reverse(
            "employees:my_shop_stock_take_submit", kwargs={"shop_id": shop.pk}
        ),
        "stock_take_results_url": results_url,
        "pending_stock_take_count": pending_count,
        "stock_take_force_open": bool(force_open),
        "stock_take_suppress_auto_open": bool(suppress_auto_open) and not force_open,
    }


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_stock_count(request, shop_id):
    """This shop's stock-count results (input vs system vs variance)."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(
        request, profile, "stock_count", portal_ok=True
    )
    if denied:
        return denied

    from items.stock_take import (
        build_shop_stock_count_results,
        pending_stock_take_count_for_shop,
    )

    shops = _shops_for_floor(profile, shop)
    pending_count = pending_stock_take_count_for_shop(shop)
    force_open = (request.GET.get("open") or "").strip() in ("1", "true", "yes")
    # Results page stays readable: only open the count popup when ?open=1.
    take_context = _stock_take_workspace_context(
        shop, force_open=force_open, suppress_auto_open=True
    )
    shop_results = build_shop_stock_count_results(shop=shop)

    return _render_my_shop_tool_page(
        request,
        shop=shop,
        profile=profile,
        shops=shops,
        active="stock_count",
        title="Stock count",
        headline="Stock count results",
        summary="This shop only — your counted qty vs system stock qty and the variance (excess or short).",
        icon="clipboard-check",
        template_name="shops/my_shop_stock_count.html",
        pending_stock_take_count=pending_count,
        extra_context={
            **take_context,
            "stock_count_results": shop_results,
            "pending_stock_take_count": pending_count,
        },
    )


@shop_floor_required
@require_http_methods(["GET", "POST"])
def my_shop_shelf_stock(request, shop_id):
    """Shelf mode: register and adjust this shop's own shelf stock list."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(
        request, profile, "shelf_stock", portal_ok=True
    )
    if denied:
        return denied

    pos = get_effective_pos_settings(shop)
    if not getattr(pos, "enable_shelf_mode", False):
        messages.info(
            request,
            "Shelf mode is off. Turn it on under Settings → POS → Stock.",
        )
        return redirect("employees:my_shop_workspace", shop_id=shop.pk)

    from items.shelf_stock_services import (
        SHELF_UNIT_CHOICES,
        apply_shelf_action,
        list_shelf_items,
        portion_item_options,
        recent_shelf_movements,
        shelf_categories,
        shelf_portions_enabled,
    )
    from shops.services import get_company_stock_settings

    if request.method == "POST":
        actor = profile
        if actor is None:
            login_code = (request.POST.get("login_code") or "").strip()
            denied = _require_my_shop_permission(
                request, profile, "shelf_stock", login_code=login_code, shop=shop
            )
            if denied:
                return denied
            actor = verify_active_employee_code(login_code)
        try:
            result = apply_shelf_action(
                shop=shop,
                actor=actor,
                data=request.POST,
                files=request.FILES,
            )
            messages.success(request, result)
        except ValidationError as exc:
            for message in _validation_errors(exc):
                messages.error(request, message)
            return redirect("employees:my_shop_shelf_stock", shop_id=shop.pk)
        movement_ids = [
            row.pk for row in getattr(result, "movements", []) if row.pk
        ]
        next_url = reverse("employees:my_shop_shelf_stock", kwargs={"shop_id": shop.pk})
        if movement_ids:
            next_url += "?print=shelf:" + ",".join(str(pk) for pk in movement_ids)
        return redirect(next_url)

    shelf_items = list_shelf_items(shop=shop)
    shops = _shops_for_floor(profile, shop)
    return _render_my_shop_tool_page(
        request,
        shop=shop,
        profile=profile,
        shops=shops,
        active="shelf_stock",
        title=f"Shelf stock — {shop.name}",
        headline="Shelf stock",
        summary=(
            "Register the stock on your shelves and add or remove quantities by hand. "
            "Shelf items are not sold, so they do not show on the shop page."
        ),
        icon="layers",
        template_name="shops/my_shop_shelf_stock.html",
        extra_context={
            "shelf_items": shelf_items,
            "shelf_item_count": len(shelf_items),
            "shelf_low_count": sum(1 for row in shelf_items if row["is_low"]),
            "shelf_movements": recent_shelf_movements(shop=shop),
            "item_stock_tracking": bool(getattr(pos, "enable_stock_tracking", True)),
            "shelf_needs_staff_id": profile is None,
            "shelf_unit_choices": SHELF_UNIT_CHOICES,
            "shelf_categories": shelf_categories(),
            "shelf_portion_items": portion_item_options(),
            "shelf_portions_enabled": shelf_portions_enabled(),
            "stock_req": get_company_stock_settings(),
        },
    )


@shop_floor_required
@require_POST
def my_shop_stock_take_submit(request, shop_id):
    """Shop floor submits counted quantities for an open stock take."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)
    denied = _require_my_shop_permission(
        request, profile, "stock_count", as_json=True, portal_ok=True
    )
    if denied:
        return denied

    from items.models import StockTakeAssignment, StockTakeAssignmentStatus, StockTakeStatus
    from items.stock_take import (
        close_overdue_stock_takes,
        submit_stock_take_counts,
        submit_stock_take_one,
    )

    close_overdue_stock_takes()

    try:
        assignment_id = int(request.POST.get("assignment_id") or 0)
    except (TypeError, ValueError):
        assignment_id = 0
    assignment = (
        StockTakeAssignment.objects.filter(
            pk=assignment_id,
            shop=shop,
            status=StockTakeAssignmentStatus.PENDING,
            stock_take__status=StockTakeStatus.OPEN,
        )
        .select_related("stock_take")
        .first()
    )
    if not assignment:
        return JsonResponse(
            {"ok": False, "error": "No open stock take for this shop."},
            status=404,
        )

    label = ""
    if profile is not None:
        user = getattr(profile, "user", None)
        label = (
            (getattr(user, "get_full_name", lambda: "")() or "")
            or getattr(user, "username", "")
            or getattr(profile, "employee_id", "")
            or "Employee"
        )
    else:
        label = shop.name

    mode = (request.POST.get("submit_mode") or "all").strip().lower()
    try:
        if mode == "one":
            payload = submit_stock_take_one(
                assignment=assignment,
                count_id=request.POST.get("count_id"),
                qty=request.POST.get("qty"),
                submitted_by_label=label,
            )
            return JsonResponse({"ok": True, **payload})

        counts = {}
        for key, value in request.POST.items():
            if not key.startswith("count_"):
                continue
            counts[key.replace("count_", "", 1)] = value
        result = submit_stock_take_counts(
            assignment=assignment,
            counts=counts,
            submitted_by_label=label,
        )
    except ValidationError as exc:
        message = exc.messages[0] if getattr(exc, "messages", None) else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=400)

    return JsonResponse({"ok": True, "result": result})


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_catalog(request, shop_id):
    """Paginated JSON catalog for the MY-SHOP floor (keeps first HTML light)."""
    profile, shop, denied = _require_shop_read_access(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(request, profile, "workspace", as_json=True, portal_ok=True)
    if denied:
        return denied

    payload = build_shop_catalog_page(
        shop,
        q=request.GET.get("q") or "",
        category=request.GET.get("category") or "",
        page=request.GET.get("page") or 1,
        page_size=request.GET.get("page_size") or 120,
    )
    return JsonResponse(payload)


def _render_my_shop_tool_page(
    request,
    *,
    shop,
    profile,
    shops,
    active,
    title,
    headline,
    summary,
    icon,
    template_name,
    extra_context=None,
    pending_request_count=None,
    pending_stock_take_count=None,
):
    meta = {
        "title": title,
        "headline": headline,
        "summary": summary,
        "icon": icon,
    }
    context = {
        **_shop_floor_chrome(
            shop,
            profile,
            shops,
            active=active,
            request=request,
            pending_request_count=pending_request_count,
            pending_stock_take_count=pending_stock_take_count,
        ),
        "meta": meta,
    }
    if extra_context:
        context.update(extra_context)
    return render(request, template_name, context)


def _buy_stock_items_context(shop):
    """Lean shell context for buy-stock — catalog loads via JSON API."""
    import json as _json

    from django.db.models import Sum

    from shops.services import get_company_stock_settings

    item_count = Item.objects.filter(is_suspended=False).count()
    total_units = (
        ShopStock.objects.filter(shop=shop, item__is_suspended=False).aggregate(
            total=Sum("quantity")
        )["total"]
        or 0
    )
    return {
        "items_by_category": [],
        "item_count": item_count,
        "category_count": 0,
        "total_units": _qty_number(total_units),
        "selected_shop": shop,
        "stock_mode": "in",
        "countries": COUNTRY_DIAL_CODES,
        "supplier_search_url": reverse(
            "employees:my_shop_supplier_search", kwargs={"shop_id": shop.pk}
        ),
        "serial_check_url": reverse("employees:serial_in_stock_check"),
        "verify_login_code_url": reverse(
            "employees:my_shop_verify_login_code", kwargs={"shop_id": shop.pk}
        ),
        "stock_catalog_url": reverse(
            "employees:my_shop_buy_stock_catalog", kwargs={"shop_id": shop.pk}
        ),
        "use_stock_catalog_api": True,
        "catalog_shops_json": _json.dumps(
            [{"id": shop.pk, "name": shop.name}]
        ),
        "stock_requirements_json": _json.dumps(
            get_company_stock_settings().as_requirements_dict()
        ),
    }


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_buy_stock_catalog(request, shop_id):
    """Paginated buy-stock catalog JSON."""
    profile, shop, denied = _require_shop_read_access(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(request, profile, "buy_stock", as_json=True, portal_ok=True)
    if denied:
        return denied

    payload = build_stock_catalog_page(
        shop_id=shop.pk,
        mode="in",
        q=request.GET.get("q") or "",
        page=request.GET.get("page") or 1,
        page_size=request.GET.get("page_size") or 48,
        include_suspended=False,
        include_totals=False,
    )
    return JsonResponse(payload)


@shop_floor_required
@require_http_methods(["GET", "POST"])
def my_shop_buy_stock(request, shop_id):
    """Buy stock from an outside supplier and stock it into the active shop."""
    profile, shop, denied = _require_allocated_shop_access(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        if _wants_json_response(request):
            from shops.session import session_expired_response

            return session_expired_response(request, as_json=True)
        return denied
    denied = _require_my_shop_permission(
        request,
        profile,
        "buy_stock",
        as_json=_wants_json_response(request),
        portal_ok=True,
    )
    if denied:
        return denied

    shops = _shops_for_floor(profile, shop)

    if request.method == "POST":
        wants_json = _wants_json_response(request)
        login_code = (request.POST.get("login_code") or "").strip()
        authorising = verify_active_employee_code(login_code)
        if authorising is None:
            if wants_json:
                return JsonResponse(
                    {"ok": False, "error": "Enter a valid active staff 6-digit ID."},
                    status=400,
                )
            messages.error(request, "Enter a valid active staff 6-digit ID.")
        else:
            denied = _require_my_shop_permission(
                request,
                profile,
                "buy_stock",
                as_json=wants_json,
                actor=authorising,
            )
            if denied:
                return denied
            post = request.POST.copy()
            post["shop_id"] = str(shop.pk)
            post["mode"] = "in"
            try:
                movement = apply_stock_movement(
                    authorising,
                    "in",
                    post,
                    entry_source=StockEntrySource.BUY_ITEMS,
                )
            except ValidationError as exc:
                errors = _validation_errors(exc)
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": errors[0] if errors else "Could not stock in.",
                            "errors": errors,
                        },
                        status=400,
                    )
                for message in errors:
                    messages.error(request, message)
            else:
                # Credit the authorising staff member (same pattern as day open/close).
                if movement.created_by_id != authorising.pk:
                    movement.created_by = authorising
                    movement.save(update_fields=["created_by"])
                line_count = movement.lines.count()
                success_message = (
                    f"Bought and stocked in {line_count} item"
                    f"{'' if line_count == 1 else 's'} for {shop.name}."
                )
                messages.success(request, success_message)
                next_url = (request.POST.get("next") or "").strip()
                if not (next_url.startswith("/") and not next_url.startswith("//")):
                    next_url = reverse(
                        "employees:my_shop_buy_stock", kwargs={"shop_id": shop.pk}
                    )
                if wants_json:
                    print_payload = build_stock_in_supplier_receipt(
                        movement, shop=shop, authorised_by=authorising
                    )
                    return JsonResponse(
                        {
                            "ok": True,
                            "message": success_message,
                            "next": next_url,
                            **print_payload,
                        }
                    )
                joiner = "&" if "?" in next_url else "?"
                return redirect(
                    f"{next_url}{joiner}print=movement:{movement.pk}"
                )

    return _render_my_shop_tool_page(
        request,
        shop=shop,
        profile=profile,
        shops=shops,
        active="buy_stock",
        title=f"Buy stock — {shop.name}",
        headline="Buy stock items",
        summary=(
            f"Select items bought outside, enter quantities, supplier details, "
            f"payment status, and an active staff ID to stock into {shop.name}."
        ),
        icon="package-plus",
        template_name="shops/my_shop_buy_stock.html",
        extra_context=_buy_stock_items_context(shop),
    )


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_stock_requests(request, shop_id):
    """Review incoming stock transfers and decision updates."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(request, profile, "stock_requests", portal_ok=True)
    if denied:
        return denied

    shops = _shops_for_floor(profile, shop)
    pending_requests = _pending_stock_requests_for_shop(shop)
    outgoing_pending = _outgoing_pending_stock_requests_for_shop(shop)
    request_decisions = _stock_request_decisions_for_shop(shop)
    previous_requests = _previous_stock_requests_for_shop(shop)
    return _render_my_shop_tool_page(
        request,
        shop=shop,
        profile=profile,
        shops=shops,
        active="stock_requests",
        title=f"Stock transfers — {shop.name}",
        headline="Stock transfers",
        summary=(
            f"Send stock to another shop, confirm incoming transfers, "
            f"and see previous transfers for {shop.name}."
        ),
        icon="clipboard-list",
        template_name="shops/my_shop_stock_requests.html",
        extra_context={
            "pending_stock_requests": pending_requests,
            "pending_request_count": len(pending_requests),
            "stock_request_auto_open": any(
                not r.supplier_notified for r in pending_requests
            ),
            "outgoing_pending_requests": outgoing_pending,
            "outgoing_pending_count": len(outgoing_pending),
            "stock_request_decisions": request_decisions,
            "stock_request_decision_count": len(request_decisions),
            "previous_stock_requests": previous_requests,
            "previous_request_count": len(previous_requests),
            "serial_search_url": reverse(
                "employees:my_shop_serial_search", kwargs={"shop_id": shop.pk}
            ),
            "verify_login_code_url": reverse(
                "employees:my_shop_verify_login_code", kwargs={"shop_id": shop.pk}
            ),
            "create_stock_request_url": reverse(
                "employees:my_shop_stock_request_create", kwargs={"shop_id": shop.pk}
            ),
            "stock_request_from_stock_url": reverse(
                "employees:my_shop_stock_request_from_stock",
                kwargs={"shop_id": shop.pk},
            ),
            "stock_request_supplier_ack_url": reverse(
                "employees:my_shop_stock_request_supplier_ack",
                kwargs={"shop_id": shop.pk},
            ),
            "stock_request_decision_ack_url": reverse(
                "employees:my_shop_stock_request_results_ack_all",
                kwargs={"shop_id": shop.pk},
            ),
            "request_from_shops": list(
                Shop.objects.filter(is_hidden=False, is_suspended=False)
                .exclude(pk=shop.pk)
                .order_by("name")
                .only("id", "name", "location")
            ),
            # Item rows load via from-stock JSON when the create modal opens.
            "request_items": [],
            "stock_request_respond_next": reverse(
                "employees:my_shop_stock_requests", kwargs={"shop_id": shop.pk}
            ),
        },
        pending_request_count=len(pending_requests),
    )


@shop_floor_required
@require_http_methods(["POST"])
def my_shop_stock_request_create(request, shop_id):
    """Create an outgoing stock transfer from this shop to another shop."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if _wants_json_response(request):
            return JsonResponse(
                {"ok": False, "error": "Shop session required."}, status=403
            )
        return denied

    wants_json = _wants_json_response(request)
    login_code = (request.POST.get("login_code") or "").strip()
    authorising = verify_active_employee_code(login_code)
    if authorising is None:
        error = "Enter a valid active staff 6-digit ID."
        if wants_json:
            return JsonResponse({"ok": False, "error": error}, status=400)
        messages.error(request, error)
        return redirect("employees:my_shop_stock_requests", shop_id=shop.pk)

    denied = _require_my_shop_permission(
        request,
        profile,
        "stock_requests",
        as_json=wants_json,
        actor=authorising,
    )
    if denied:
        return denied

    to_shop_id = (request.POST.get("requested_from_shop_id") or "").strip()
    notes = (request.POST.get("notes") or "").strip()
    rider_name = (request.POST.get("rider_name") or "").strip()[:120]
    post = request.POST.copy()
    post["shop_id"] = str(shop.pk)
    post["requested_from_shop_id"] = to_shop_id
    post["mode"] = "request"

    try:
        movement = apply_stock_movement(authorising, StockMovementType.REQUEST, post)
    except ValidationError as exc:
        errors = _validation_errors(exc)
        if wants_json:
            return JsonResponse(
                {
                    "ok": False,
                    "error": errors[0] if errors else "Could not create stock transfer.",
                },
                status=400,
            )
        for message in errors:
            messages.error(request, message)
        return redirect("employees:my_shop_stock_requests", shop_id=shop.pk)

    update_fields = []
    if notes and not (movement.notes or "").strip():
        movement.notes = notes[:2000]
        update_fields.append("notes")
    if rider_name:
        movement.rider_name = rider_name
        update_fields.append("rider_name")
    if update_fields:
        movement.save(update_fields=update_fields)

    line_count = movement.lines.count()
    to_name = (
        movement.requested_from_shop.name
        if movement.requested_from_shop_id
        else "another shop"
    )
    success = (
        f"Sent transfer of {line_count} item{'' if line_count == 1 else 's'} "
        f"to {to_name}. They will confirm on receipt."
    )
    messages.success(request, success)
    if wants_json:
        payload = {
            "ok": True,
            "message": success,
            "request_id": movement.pk,
            "next": reverse(
                "employees:my_shop_stock_requests", kwargs={"shop_id": shop.pk}
            ),
        }
        print_payload = build_stock_request_dispatch_note(
            movement, shop=shop, authorised_by=authorising
        )
        payload.update(print_payload)
        return JsonResponse(payload)
    return redirect(
        f"{reverse('employees:my_shop_stock_requests', kwargs={'shop_id': shop.pk})}"
        f"?print=movement:{movement.pk}"
    )


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_stock_request_from_stock(request, shop_id):
    """Return searchable catalog + on-hand quantities for the transfer create modal."""
    from items.services import _format_qty, _quantize_qty

    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)
    denied = _require_my_shop_permission(
        request, profile, "stock_requests", as_json=True, portal_ok=True
    )
    if denied:
        return denied

    to_shop_id = (request.GET.get("from_shop_id") or "").strip()
    if to_shop_id and str(to_shop_id) == str(shop.pk):
        return JsonResponse(
            {"ok": False, "error": "Choose a different shop to transfer to."},
            status=400,
        )

    query = (request.GET.get("q") or "").strip()
    include_empty = (request.GET.get("include_empty") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }

    stock_rows = list(
        ShopStock.objects.filter(shop=shop, item__is_suspended=False).values_list(
            "item_id", "quantity"
        )
    )
    stocks = {
        str(item_id): _format_qty(qty)
        for item_id, qty in stock_rows
    }
    in_stock_ids = {
        item_id
        for item_id, qty in stock_rows
        if _quantize_qty(qty) > 0
    }

    items_qs = Item.objects.filter(is_suspended=False)
    if query:
        # Live search always scans the full catalog (name + category).
        items_qs = items_qs.filter(
            Q(name__icontains=query) | Q(category__icontains=query)
        )
        items = list(
            items_qs.order_by("name").values("id", "name", "track_serial_number")[:100]
        )
        include_empty = True
    elif include_empty or not in_stock_ids:
        # No on-hand stock: still return a browseable list so staff can search/scroll.
        items = list(
            items_qs.order_by("name").values("id", "name", "track_serial_number")[:150]
        )
        include_empty = True
    else:
        items = list(
            items_qs.filter(pk__in=in_stock_ids)
            .order_by("name")
            .values("id", "name", "track_serial_number")[:150]
        )

    for row in items:
        row["track_serial"] = bool(row.pop("track_serial_number", False))
        row["id"] = str(row["id"])

    return JsonResponse(
        {
            "ok": True,
            "from_shop_id": shop.pk,
            "from_shop_name": shop.name,
            "stocks": stocks,
            "items": items,
            "query": query,
            "include_empty": include_empty,
            "in_stock_count": len(in_stock_ids),
        }
    )


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_stock_request_status(request, shop_id):
    """Poll endpoint: incoming stock-request alerts for the active shop."""
    profile, shop, denied = _require_shop_read_access(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(
        request, profile, "workspace", as_json=True, portal_ok=True
    )
    if denied:
        return denied
    return JsonResponse(_stock_request_status_payload(shop))


@shop_floor_required
@require_POST
def my_shop_stock_request_supplier_ack(request, shop_id):
    """Mark unseen incoming requests as seen by the supplying shop."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if _wants_json_response(request):
            return JsonResponse(
                {"ok": False, "error": "Shop session required."}, status=403
            )
        return denied
    denied = _require_my_shop_permission(
        request,
        profile,
        "stock_requests",
        as_json=_wants_json_response(request),
        portal_ok=True,
    )
    if denied:
        return denied

    updated = StockMovement.objects.filter(
        movement_type=StockMovementType.REQUEST,
        requested_from_shop=shop,
        request_status=StockRequestStatus.PENDING,
        supplier_notified=False,
    ).update(supplier_notified=True)

    if _wants_json_response(request):
        return JsonResponse({"ok": True, "acked": updated})
    return redirect("employees:my_shop_workspace", shop_id=shop.pk)


@shop_floor_required
@require_http_methods(["GET", "POST"])
def my_shop_register_expense(request, shop_id):
    """Register an outside expense against the active shop (modal on workspace)."""
    profile, shop, denied = _require_allocated_shop_access(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        if _wants_json_response(request):
            return JsonResponse(
                {"ok": False, "error": "Shop session required."}, status=403
            )
        return denied
    denied = _require_my_shop_permission(
        request,
        profile,
        "register_expense",
        as_json=_wants_json_response(request),
        portal_ok=True,
    )
    if denied:
        return denied

    workspace_url = reverse(
        "employees:my_shop_workspace", kwargs={"shop_id": shop.pk}
    )
    expense_modal_url = f"{workspace_url}?modal=register-expense"

    if request.method == "GET":
        return redirect(expense_modal_url)

    wants_json = _wants_json_response(request)
    try:
        result = register_shop_expense(
            shop=shop, profile=profile, payload=request.POST
        )
    except ValidationError as exc:
        form_errors = _validation_errors(exc)
        if wants_json:
            return JsonResponse(
                {
                    "ok": False,
                    "error": form_errors[0]
                    if form_errors
                    else "Could not record expense.",
                },
                status=400,
            )
        for message in form_errors:
            messages.error(request, message)
        return redirect(expense_modal_url)

    messages.success(request, result["message"])
    next_url = (request.POST.get("next") or "").strip()
    if not (next_url.startswith("/") and not next_url.startswith("//")):
        next_url = workspace_url
    if wants_json:
        expenses = result.get("expenses") or (
            [result["expense"]] if result.get("expense") else []
        )
        print_payload = build_expense_supplier_receipt(
            result.get("expense"),
            shop=shop,
            authorised_by=result.get("authorised_by") or "",
            expenses=expenses,
        )
        return JsonResponse(
            {
                "ok": True,
                "message": result["message"],
                "next": next_url,
                **print_payload,
            }
        )
    return redirect(next_url)


@shop_floor_required
@require_http_methods(["GET", "POST"])
def my_shop_prepayment_register(request, shop_id):
    """Register a customer prepayment (popup on role dashboards)."""
    profile, shop, denied = _require_allocated_shop_access(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        if _wants_json_response(request):
            return JsonResponse(
                {"ok": False, "error": "Shop session required."}, status=403
            )
        return denied
    denied = _require_my_shop_permission(
        request,
        profile,
        "prepayments",
        as_json=_wants_json_response(request),
        portal_ok=True,
    )
    if denied:
        return denied

    wants_json = _wants_json_response(request)
    back_url = request.get_full_path()

    def _default_next() -> str:
        if profile is not None:
            from employees.access import role_url_segment

            return "{}?{}".format(
                reverse(
                    "employees:role_prepayments",
                    kwargs={"role_segment": role_url_segment(profile.role)},
                ),
                urlencode({"shop": shop.pk}),
            )
        return reverse(
            "employees:my_shop_workspace", kwargs={"shop_id": shop.pk}
        )

    if request.method == "GET":
        next_url = (request.GET.get("next") or "").strip()
        if not (next_url.startswith("/") and not next_url.startswith("//")):
            next_url = _default_next()
        return redirect(next_url)

    try:
        result = register_customer_prepayment(
            shop=shop, profile=profile, payload=request.POST
        )
    except ValidationError as exc:
        form_errors = _validation_errors(exc)
        if wants_json:
            return JsonResponse(
                {
                    "ok": False,
                    "error": form_errors[0]
                    if form_errors
                    else "Could not record the prepayment.",
                },
                status=400,
            )
        for message in form_errors:
            messages.error(request, message)
        next_url = (request.POST.get("next") or "").strip()
        if not (next_url.startswith("/") and not next_url.startswith("//")):
            next_url = _default_next()
        return redirect(next_url)

    messages.success(request, result["message"])
    next_url = (request.POST.get("next") or "").strip()
    if not (next_url.startswith("/") and not next_url.startswith("//")):
        next_url = _default_next()
    if wants_json:
        return JsonResponse(
            {"ok": True, "message": result["message"], "next": next_url}
        )
    return redirect(next_url)


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_supplier_search(request, shop_id):
    """Live stock-supplier suggestions for Buy stock on the shop floor."""
    profile, shop, denied = _require_allocated_shop_access(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(
        request, profile, "buy_stock", as_json=True, portal_ok=True
    )
    if denied:
        return denied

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


@shop_floor_required
@require_http_methods(["GET"])
def expense_supplier_search_api(request):
    """Search suppliers by name or phone (expense suppliers, then stock suppliers)."""
    query = (request.GET.get("q") or "").strip()
    by = (request.GET.get("by") or "name").strip().lower()
    dial = (request.GET.get("dial") or "").strip()
    match = (request.GET.get("match") or "contains").strip().lower()
    results = search_expense_suppliers(
        query=query, by=by, dial=dial, limit=8, match=match
    )
    seen = {
        (supplier.phone_country_code, re.sub(r"\D+", "", supplier.phone_number))
        for supplier in results
    }
    payload = [
        {
            "id": supplier.pk,
            "name": supplier.name,
            "dial": supplier.phone_country_code,
            "iso": supplier.phone_country_iso or "KE",
            "phone": supplier.phone_number,
        }
        for supplier in results
    ]
    # Also surface stock (buy-stock) suppliers — a blank id keeps the POST
    # upsert keyed on (dial, phone) so no stock-supplier pk is reused.
    for supplier in search_suppliers(
        query=query, by=by, dial=dial, limit=8, match=match
    ):
        if len(payload) >= 8:
            break
        key = (
            supplier.phone_country_code,
            re.sub(r"\D+", "", supplier.phone_number),
        )
        if key in seen:
            continue
        seen.add(key)
        payload.append(
            {
                "id": "",
                "name": supplier.name,
                "dial": supplier.phone_country_code,
                "iso": supplier.phone_country_iso or "KE",
                "phone": supplier.phone_number,
            }
        )
    return JsonResponse({"ok": True, "match": match, "results": payload})


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_receipts(request, shop_id):
    """Browse, reprint, confirm, and return receipts for the active shop."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(request, profile, "receipts", portal_ok=True)
    if denied:
        return denied

    shops = _shops_for_floor(profile, shop)
    pos_settings = get_effective_pos_settings(shop)
    pos_flags = pos_settings_as_dict(pos_settings)
    return _render_my_shop_tool_page(
        request,
        shop=shop,
        profile=profile,
        shops=shops,
        active="receipts",
        title=f"Receipts — {shop.name}",
        headline="Receipts",
        summary=f"Search, reprint, confirm, or return receipts for {shop.name} — sales, credits, quotations, stock suppliers, and expense suppliers.",
        icon="receipt",
        template_name="shops/my_shop_receipts.html",
        extra_context={
            "verify_login_code_url": reverse(
                "employees:my_shop_verify_login_code", kwargs={"shop_id": shop.pk}
            ),
            "receipts_list_url": reverse(
                "employees:my_shop_receipts_list", kwargs={"shop_id": shop.pk}
            ),
            "receipt_detail_url_template": reverse(
                "employees:my_shop_receipt_detail",
                kwargs={"shop_id": shop.pk, "receipt_id": 0},
            ),
            "receipt_confirm_url_template": reverse(
                "employees:my_shop_receipt_confirm",
                kwargs={"shop_id": shop.pk, "receipt_id": 0},
            ),
            "receipt_return_url_template": reverse(
                "employees:my_shop_receipt_return",
                kwargs={"shop_id": shop.pk, "receipt_id": 0},
            ),
            "print_relay_url": reverse(
                "employees:my_shop_print_relay", kwargs={"shop_id": shop.pk}
            ),
            "print_scan_url": reverse(
                "employees:my_shop_wifi_printer_scan", kwargs={"shop_id": shop.pk}
            ),
            "wifi_config_url": reverse(
                "employees:my_shop_wifi_printer_config", kwargs={"shop_id": shop.pk}
            ),
            "wifi_default_host": shop.wifi_printer_host or "",
            "wifi_default_port": shop.wifi_printer_port or 9100,
            "pos_flags": pos_flags,
        },
    )


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_reprint(request, shop_id):
    """Legacy reprint URL — redirect to receipts."""
    return redirect("employees:my_shop_receipts", shop_id=shop_id)


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_receipts_list(request, shop_id):
    """JSON list of shop receipts with live search and date filters."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)
    denied = _require_my_shop_permission(request, profile, "receipts", as_json=True, portal_ok=True)
    if denied:
        return denied

    try:
        payload = list_shop_receipts(
            shop=shop,
            query=request.GET.get("q") or "",
            filter_mode=request.GET.get("filter") or "day",
            day=request.GET.get("day") or "",
            date_from=request.GET.get("from") or "",
            date_to=request.GET.get("to") or "",
            month=request.GET.get("month") or "",
            year=request.GET.get("year") or "",
            kind=request.GET.get("kind") or "all",
            limit=request.GET.get("limit") or 200,
        )
    except ValidationError as exc:
        errors = _validation_errors(exc)
        return JsonResponse(
            {
                "ok": False,
                "error": errors[0] if errors else "Invalid filter.",
                "errors": errors,
            },
            status=400,
        )
    return JsonResponse(payload)


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_receipt_detail(request, shop_id, receipt_id):
    """JSON detail for one shop receipt (modal + reprint payload)."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)
    denied = _require_my_shop_permission(request, profile, "receipts", as_json=True, portal_ok=True)
    if denied:
        return denied

    try:
        payload = get_shop_receipt_detail(
            shop=shop,
            receipt_id=receipt_id,
            source=request.GET.get("source") or "pos",
        )
    except ValidationError as exc:
        errors = _validation_errors(exc)
        return JsonResponse(
            {
                "ok": False,
                "error": errors[0] if errors else "Receipt not found.",
                "errors": errors,
            },
            status=404,
        )

    if profile is not None:
        from employees.module_permissions import employee_may

        if not employee_may(profile, "my-shop", "return_receipt"):
            payload["can_return"] = False
            payload["can_cancel"] = False
    return JsonResponse(payload)


@shop_floor_required
@require_POST
def my_shop_receipt_return(request, shop_id, receipt_id):
    """Return one or more items from a sale/credit receipt (staff ID required)."""
    import json

    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)
    denied = _require_my_shop_permission(request, profile, "return_receipt", as_json=True, portal_ok=True)
    if denied:
        return denied

    try:
        if request.content_type and "application/json" in request.content_type:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        else:
            payload = {
                "login_code": request.POST.get("login_code"),
                "reason": request.POST.get("reason")
                or request.POST.get("return_reason"),
                "lines": json.loads(request.POST.get("lines") or "[]"),
            }
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid return payload."}, status=400)

    try:
        result = return_shop_receipt_items(
            shop=shop, receipt_id=receipt_id, payload=payload
        )
    except ValidationError as exc:
        errors = _validation_errors(exc)
        return JsonResponse(
            {
                "ok": False,
                "error": errors[0] if errors else "Return failed.",
                "errors": errors,
            },
            status=400,
        )

    return JsonResponse(result)


@shop_floor_required
@require_POST
def my_shop_receipt_confirm(request, shop_id, receipt_id):
    """Confirm a pending sales receipt (staff ID + optional reference / payment time)."""
    import json

    from employees.module_permissions import ensure_employee_may
    from employees.services import invalid_staff_code_message

    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)
    denied = _require_my_shop_permission(
        request, profile, "receipts", as_json=True, portal_ok=True
    )
    if denied:
        return denied

    try:
        if request.content_type and "application/json" in request.content_type:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        else:
            payload = {
                "login_code": request.POST.get("login_code"),
                "mpesa_receipt_number": request.POST.get("mpesa_receipt_number"),
                "payment_at": request.POST.get("payment_at"),
                "amount": request.POST.get("amount"),
                "payment_method": request.POST.get("payment_method"),
                "cash_amount": request.POST.get("cash_amount"),
                "mpesa_amount": request.POST.get("mpesa_amount"),
                "card_amount": request.POST.get("card_amount"),
                "till_amount": request.POST.get("till_amount"),
            }
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid confirm payload."}, status=400)

    login_code = (payload.get("login_code") or "").strip()
    authorising = verify_active_employee_code(login_code)
    if authorising is None:
        return JsonResponse(
            {
                "ok": False,
                "error": invalid_staff_code_message(login_code, shop=shop),
            },
            status=400,
        )
    try:
        ensure_employee_may(
            authorising,
            "my-shop",
            "receipts",
            message="You do not have permission to confirm receipts.",
        )
    except ValidationError as exc:
        errors = _validation_errors(exc)
        return JsonResponse(
            {
                "ok": False,
                "error": errors[0] if errors else "Permission denied.",
                "errors": errors,
            },
            status=403,
        )

    try:
        result = confirm_shop_receipt(
            shop=shop,
            receipt_id=receipt_id,
            actor=authorising,
            mpesa_receipt_number=(payload.get("mpesa_receipt_number") or "").strip(),
            payment_at=(payload.get("payment_at") or "").strip() or None,
            amount=payload.get("amount"),
            payment_method=(payload.get("payment_method") or "").strip(),
            cash_amount=payload.get("cash_amount"),
            mpesa_amount=payload.get("mpesa_amount"),
            card_amount=payload.get("card_amount"),
            till_amount=payload.get("till_amount"),
        )
    except ValidationError as exc:
        errors = _validation_errors(exc)
        return JsonResponse(
            {
                "ok": False,
                "error": errors[0] if errors else "Confirm failed.",
                "errors": errors,
            },
            status=400,
        )

    return JsonResponse(result)


@shop_floor_required
@require_http_methods(["GET", "POST"])
def my_shop_day_toggle(request, shop_id):
    """Open or close the shop day with balances and staff ID."""
    profile, shop, denied = _require_allocated_shop_access(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(request, profile, "open_close", portal_ok=True)
    if denied:
        return denied

    shops = _shops_for_floor(profile, shop)
    open_session = get_open_shop_day(shop)
    is_open = open_session is not None
    mode = "close" if is_open else "open"
    form_errors = []
    drawing_errors = []
    form_data = {
        "cash_amount": "",
        "mpesa_amount": "",
        "card_amount": "",
        "till_amount": "",
        "credit_amount": "",
        "login_code": "",
    }
    drawing_data = {
        "cash_amount": "",
        "mpesa_amount": "",
        "card_amount": "",
        "till_amount": "",
        "name": "",
        "login_code": "",
        "drawer_login_code": "",
    }

    from employees.module_permissions import employee_may

    can_record_drawing = profile is None or employee_may(
        profile, "my-shop", "register_expense"
    )
    requested_back = (request.GET.get("back") or "").strip()
    back_url = ""
    if requested_back and url_has_allowed_host_and_scheme(
        requested_back, allowed_hosts={request.get_host()}
    ):
        back_url = requested_back

    def _day_url(view_name):
        url = reverse(view_name, kwargs={"shop_id": shop.pk})
        if back_url:
            url = f"{url}?{urlencode({'back': back_url})}"
        return url

    def _day_redirect(view_name):
        return redirect(_day_url(view_name))

    wants_json = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.headers.get("Accept") or "")
        or (request.GET.get("format") or "").strip().lower() == "json"
    )

    if request.method == "GET" and wants_json:
        balance_channels = shop_day_balance_channels(shop=shop)
        open_summary = (
            day_session_balance_summary(open_session) if open_session else {}
        )
        return JsonResponse(
            {
                "ok": True,
                "is_open": is_open,
                "till": till_summary_payload(
                    open_summary, channels=balance_channels
                ),
            }
        )

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip().lower()

        if action == "drawing":
            drawing_data = {
                "cash_amount": (request.POST.get("cash_amount") or "").strip(),
                "mpesa_amount": (request.POST.get("mpesa_amount") or "").strip(),
                "card_amount": (request.POST.get("card_amount") or "").strip(),
                "till_amount": (request.POST.get("till_amount") or "").strip(),
                "amount": (request.POST.get("amount") or "").strip(),
                "name": (request.POST.get("name") or "").strip(),
                "login_code": (request.POST.get("login_code") or "").strip(),
                "drawer_login_code": (
                    request.POST.get("drawer_login_code") or ""
                ).strip(),
            }
            denied_drawing = _require_my_shop_permission(
                request,
                profile,
                "register_expense",
                as_json=wants_json,
                portal_ok=True,
            )
            if denied_drawing:
                return denied_drawing
            try:
                result = register_owner_drawing(
                    shop=shop, profile=profile, payload=drawing_data
                )
            except ValidationError as exc:
                drawing_errors = _validation_errors(exc)
                if wants_json:
                    return JsonResponse(
                        {"ok": False, "errors": drawing_errors},
                        status=400,
                    )
            else:
                if wants_json:
                    balance_channels = shop_day_balance_channels(shop=shop)
                    till = till_summary_payload(
                        day_session_balance_summary(result["session"]),
                        channels=balance_channels,
                    )
                    return JsonResponse(
                        {
                            "ok": True,
                            "message": result["message"],
                            "action": "drawing",
                            "till": till,
                        }
                    )
                messages.success(request, result["message"])
                return _day_redirect("employees:my_shop_day_toggle")
        else:
            form_data = {
                "cash_amount": (request.POST.get("cash_amount") or "").strip(),
                "mpesa_amount": (request.POST.get("mpesa_amount") or "").strip(),
                "card_amount": (request.POST.get("card_amount") or "").strip(),
                "till_amount": (request.POST.get("till_amount") or "").strip(),
                "credit_amount": (request.POST.get("credit_amount") or "").strip(),
                "login_code": (request.POST.get("login_code") or "").strip(),
            }
            payload = {
                "cash_amount": form_data["cash_amount"],
                "mpesa_amount": form_data["mpesa_amount"],
                "card_amount": form_data["card_amount"],
                "till_amount": form_data["till_amount"],
                "credit_amount": form_data["credit_amount"],
                "login_code": form_data["login_code"],
            }
            try:
                result = (
                    close_shop_day(shop=shop, payload=payload)
                    if is_open
                    else open_shop_day(shop=shop, payload=payload)
                )
            except ValidationError as exc:
                form_errors = _validation_errors(exc)
                if wants_json:
                    return JsonResponse(
                        {"ok": False, "errors": form_errors},
                        status=400,
                    )
            else:
                # Force low-stock alert once after opening only.
                if result.get("action") == "open" and shop_has_low_stock_alerts(shop):
                    request.session[_low_stock_alert_force_key(shop)] = True
                opened = result.get("action") == "open"
                active_floor = (
                    resolve_active_shop(request, profile)
                    if profile is not None
                    else None
                )
                floor_ready = resolve_portal_shop(request) is not None or (
                    active_floor is not None
                    and str(active_floor.pk) == str(shop.pk)
                )
                next_view = (
                    "employees:my_shop_workspace"
                    if opened and floor_ready
                    else "employees:my_shop_day_toggle"
                )
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": True,
                            "message": result["message"],
                            "action": result["action"],
                            "redirect_url": reverse(
                                next_view, kwargs={"shop_id": shop.pk}
                            ),
                        }
                    )
                messages.success(request, result["message"])
                return _day_redirect(next_view)

    # Refresh open state after failed post / for GET
    open_session = get_open_shop_day(shop)
    day_state = shop_day_floor_state(shop=shop)
    is_open = open_session is not None
    mode = "close" if is_open else "open"
    stale_open = bool(day_state.get("stale_open"))
    open_summary = (
        day_session_balance_summary(open_session) if open_session else {}
    )
    last_closed = None if is_open else get_last_closed_shop_day(shop)
    balance_channels = shop_day_balance_channels(shop=shop)

    if stale_open:
        headline = "Close yesterday’s day"
        summary = (
            "This shop was left open from a previous day. Close it with closing "
            "balances, then open today’s day before selling."
        )
        title = f"Close yesterday’s day — {shop.name}"
    elif is_open:
        headline = "Today’s till"
        summary = "Check the till, take a drawing if needed, then close when done."
        title = f"Today’s till — {shop.name}"
    else:
        headline = "Start the day"
        summary = "Enter opening balances to start trading. Sales stay locked until you open."
        title = f"Start the day — {shop.name}"

    return _render_my_shop_tool_page(
        request,
        shop=shop,
        profile=profile,
        shops=shops,
        active="day_toggle",
        title=title,
        headline=headline,
        summary=summary,
        icon="door-closed" if is_open else "door-open",
        template_name="shops/my_shop_day_toggle.html",
        extra_context={
            "mode": mode,
            "is_open": is_open,
            "stale_open": stale_open,
            "open_session": open_session,
            "open_summary": open_summary,
            "last_closed": last_closed,
            "form_data": form_data,
            "form_errors": form_errors,
            "drawing_data": drawing_data,
            "drawing_errors": drawing_errors,
            "can_record_drawing": can_record_drawing and not stale_open,
            "balance_channels": balance_channels,
            "back_url": back_url
            or _shop_workspace_url(shop),
            "verify_login_code_url": reverse(
                "employees:my_shop_verify_login_code", kwargs={"shop_id": shop.pk}
            ),
            "drawings_url": _day_url(
                "employees:my_shop_drawings"
            ),
        },
    )


def my_shop_day_report(request, shop_id):
    """Day accounting report — on-screen page first, then print or download.

    The default GET renders the same report page as the analytics session
    report (inside the shop-floor chrome) so the user picks the action:
    the Print/download popup offers A4/80mm/58mm sheets and the A4 PDF.
    ``?download=1`` streams the PDF directly, ``?paper=a4|80|58`` renders
    the print sheet, ``?session=<id>`` picks a specific day.
    """
    from django.utils import timezone

    profile, shop, denied = _require_allocated_shop_access(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(
        request, profile, "open_close", portal_ok=True
    )
    if denied:
        return denied

    # A shop portal session resolves profile=None above even when an employee
    # is signed in on the same browser — day report prefs (hidden sections,
    # counted statuses) belong to the viewing employee, so fall back to the
    # request profile for them. Portal-only visitors keep profile=None.
    prefs_profile = (
        profile if profile is not None else get_profile_for_request(request)
    )

    session_id = (request.GET.get("session") or "").strip()
    own_days = _cashier_own_days_only(profile)
    if session_id:
        from .models import ShopDaySession

        session_qs = ShopDaySession.objects.filter(shop=shop, pk=session_id)
        if own_days:
            session_qs = session_qs.filter(opened_by=profile)
        session = session_qs.first()
        if session is None:
            messages.info(request, "That day was not found.")
            return redirect(
                "employees:my_shop_day_history", shop_id=shop.pk
            )
    elif own_days:
        session = get_last_shop_day_for(shop, profile)
    else:
        session = get_open_shop_day(shop) or get_last_closed_shop_day(shop)
    if session is None:
        messages.info(request, "No day recorded yet — open the shop first.")
        return redirect("employees:my_shop_day_toggle", shop_id=shop.pk)

    if (request.GET.get("download") or "").strip().lower() in (
        "1",
        "pdf",
        "download",
        "print",
    ):
        printed_by = ""
        if prefs_profile is not None:
            printed_by = (
                prefs_profile.user.get_full_name() or prefs_profile.user.username
            )
        report_mode = day_report_status_mode(prefs_profile)
        pdf_bytes = build_shop_day_report_pdf(
            shop=shop,
            session=session,
            printed_by=printed_by,
            company_name=get_company_display_name(),
            counted_statuses=day_report_counted_statuses(prefs_profile),
            section_visible=lambda key: day_report_section_enabled(
                prefs_profile, key
            ),
            sales_scope_label=(
                "Pending sales only"
                if report_mode == "pending"
                else "Confirmed sales only" if report_mode == "confirmed" else ""
            ),
        )
        stamp = timezone.localtime(session.opened_at).strftime("%Y%m%d")
        filename = f"day-report-{slugify(shop.name) or 'shop'}-{stamp}.pdf"
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        response["Content-Length"] = str(len(pdf_bytes))
        return response

    from employees.analytics_services import build_day_session_report_page

    context = build_day_session_report_page(
        profile=prefs_profile, request=request, session=session
    )
    page = context.get("page") or {}

    if (request.GET.get("estimate") or "").strip() == "1":
        tables = page.get("tables") or []
        row_total = sum(len(t.get("rows") or []) for t in tables)
        # Rough A4 estimate: header/KPIs ≈ a third page, each section
        # title + footnote ≈ 3 rows, ~34 body rows per page.
        a4_page_estimate = max(1, (row_total + len(tables) * 3 + 40) // 34)
        return JsonResponse(
            {
                "ok": True,
                "paper": "a4",
                "receipt_count": page.get("sales_count") or 0,
                "a4_page_estimate": a4_page_estimate,
                "kind_label": "Day report",
                "period_label": page.get("period_label") or "",
            }
        )

    paper = (request.GET.get("paper") or "").strip().lower()
    if paper == "50":
        paper = "58"
    if paper in ("a4", "80", "58"):
        return render(
            request,
            "employees/analytics_day_session_print.html",
            {
                "page": page,
                "paper": paper,
                "session": session,
                "printed_at": timezone.localtime(),
                "company_name": get_company_display_name(),
                "auto_print": (request.GET.get("auto") or "").strip() == "1",
                "ksh_prefix": "" if paper == "a4" else "KSh ",
            },
        )

    # Pin the resolved session in the URL so the print popup and later
    # reloads keep reporting the day on screen (not whatever is latest).
    if not session_id:
        params = {"session": session.pk}
        requested_back = (request.GET.get("back") or "").strip()
        if requested_back:
            params["back"] = requested_back
        return redirect(f"{request.path}?{urlencode(params)}")

    requested_back = (request.GET.get("back") or "").strip()
    if requested_back and url_has_allowed_host_and_scheme(
        requested_back, allowed_hosts={request.get_host()}
    ):
        page["back_href"] = requested_back
        page["back_label"] = "Back"
    else:
        page["back_href"] = reverse(
            "employees:my_shop_day_history", kwargs={"shop_id": shop.pk}
        )
        page["back_label"] = "Back to day history"

    from employees.analytics_services import hydrate_table_zrows

    hydrate_table_zrows(page)
    return _render_my_shop_tool_page(
        request,
        shop=shop,
        profile=profile,
        shops=_shops_for_floor(profile, shop),
        active="day_history",
        title=f"Day report — {shop.name}",
        headline="Day report",
        summary="Every report for this shop day — print or download it.",
        icon="file-text",
        template_name="employees/analytics.html",
        extra_context={
            "section_slug": context.get("section_slug") or "balances",
            "include_all_time": context.get("include_all_time"),
            "page": page,
        },
    )


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_day_history(request, shop_id):
    """Every recorded shop day — open and closed — with a link to each report."""
    profile, shop, denied = _require_allocated_shop_access(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(
        request, profile, "open_close", portal_ok=True
    )
    if denied:
        return denied

    shops = _shops_for_floor(profile, shop)
    day_sessions = list_shop_day_sessions(
        shop,
        limit=100,
        opened_by=profile if _cashier_own_days_only(profile) else None,
    )
    balance_channels = shop_day_balance_channels(shop=shop)
    day_url = reverse(
        "employees:my_shop_day_toggle", kwargs={"shop_id": shop.pk}
    )

    requested_back = (request.GET.get("back") or "").strip()
    back_url = ""
    if requested_back and url_has_allowed_host_and_scheme(
        requested_back, allowed_hosts={request.get_host()}
    ):
        back_url = requested_back

    return _render_my_shop_tool_page(
        request,
        shop=shop,
        profile=profile,
        shops=shops,
        active="day_history",
        title=f"Day history — {shop.name}",
        headline="Day history",
        summary="Every shop day — opening, closing, and the difference.",
        icon="history",
        template_name="shops/my_shop_day_history.html",
        extra_context={
            "day_sessions": day_sessions,
            "day_session_count": len(day_sessions),
            "balance_channels": balance_channels,
            "day_report_url": reverse(
                "employees:my_shop_day_report", kwargs={"shop_id": shop.pk}
            ),
            "day_url": day_url,
            "back_url": back_url or day_url,
        },
    )


@shop_floor_required
@require_http_methods(["GET", "POST"])
def my_shop_drawings(request, shop_id):
    """Dedicated 'Draw from counter' page — records drawings on the open day."""
    profile, shop, denied = _require_allocated_shop_access(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(
        request, profile, "register_expense", portal_ok=True
    )
    if denied:
        return denied

    shops = _shops_for_floor(profile, shop)
    open_session = get_open_shop_day(shop)
    is_open = open_session is not None
    stale_open = bool(
        shop_day_floor_state(shop=shop).get("stale_open")
    )
    can_draw = is_open and not stale_open

    requested_back = (request.GET.get("back") or "").strip()
    back_url = ""
    if requested_back and url_has_allowed_host_and_scheme(
        requested_back, allowed_hosts={request.get_host()}
    ):
        back_url = requested_back

    def _with_back(url):
        if back_url:
            return f"{url}?{urlencode({'back': back_url})}"
        return url

    def _drawings_redirect():
        return redirect(
            _with_back(
                reverse(
                    "employees:my_shop_drawings", kwargs={"shop_id": shop.pk}
                )
            )
        )

    wants_json = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.headers.get("Accept") or "")
        or (request.GET.get("format") or "").strip().lower() == "json"
    )

    balance_channels = shop_day_balance_channels(shop=shop)
    open_summary = (
        day_session_balance_summary(open_session) if open_session else {}
    )

    if request.method == "GET" and wants_json:
        return JsonResponse(
            {
                "ok": True,
                "is_open": can_draw,
                "till": till_summary_payload(
                    open_summary, channels=balance_channels
                ),
            }
        )

    drawing_errors = []
    drawing_data = {
        "cash_amount": "",
        "mpesa_amount": "",
        "card_amount": "",
        "till_amount": "",
        "name": "",
        "login_code": "",
        "drawer_login_code": "",
    }

    if request.method == "POST":
        if not can_draw:
            error = (
                "Close the leftover day first, then open today before drawing."
                if stale_open
                else "The shop day is closed — open it before recording a drawing."
            )
            if wants_json:
                return JsonResponse(
                    {"ok": False, "errors": [error]}, status=400
                )
            drawing_errors.append(error)
        else:
            drawing_data = {
                "cash_amount": (
                    request.POST.get("cash_amount") or ""
                ).strip(),
                "mpesa_amount": (
                    request.POST.get("mpesa_amount") or ""
                ).strip(),
                "card_amount": (
                    request.POST.get("card_amount") or ""
                ).strip(),
                "till_amount": (
                    request.POST.get("till_amount") or ""
                ).strip(),
                "amount": (request.POST.get("amount") or "").strip(),
                "name": (request.POST.get("name") or "").strip(),
                "login_code": (
                    request.POST.get("login_code") or ""
                ).strip(),
                "drawer_login_code": (
                    request.POST.get("drawer_login_code") or ""
                ).strip(),
            }
            try:
                result = register_owner_drawing(
                    shop=shop, profile=profile, payload=drawing_data
                )
            except ValidationError as exc:
                drawing_errors = _validation_errors(exc)
                if wants_json:
                    return JsonResponse(
                        {"ok": False, "errors": drawing_errors},
                        status=400,
                    )
            else:
                if wants_json:
                    till = till_summary_payload(
                        day_session_balance_summary(result["session"]),
                        channels=balance_channels,
                    )
                    return JsonResponse(
                        {
                            "ok": True,
                            "message": result["message"],
                            "action": "drawing",
                            "till": till,
                        }
                    )
                messages.success(request, result["message"])
                return _drawings_redirect()

    drawings_rows = (
        day_session_report_details(open_session)["drawings"]
        if open_session
        else []
    )
    day_url = _with_back(
        reverse("employees:my_shop_day_toggle", kwargs={"shop_id": shop.pk})
    )

    return _render_my_shop_tool_page(
        request,
        shop=shop,
        profile=profile,
        shops=shops,
        active="day_toggle",
        title=f"Draw from counter — {shop.name}",
        headline="Draw from counter",
        summary=(
            "Record a director drawing — it is deducted from the expected till."
        ),
        icon="hand-coins",
        template_name="shops/my_shop_drawings.html",
        extra_context={
            "mode": "open",
            "is_open": is_open,
            "stale_open": stale_open,
            "can_draw": can_draw,
            "open_session": open_session,
            "open_summary": open_summary,
            "drawing_data": drawing_data,
            "drawing_errors": drawing_errors,
            "drawings_rows": drawings_rows,
            "balance_channels": balance_channels,
            "day_url": day_url,
            "back_url": back_url or _shop_workspace_url(shop),
            "verify_login_code_url": reverse(
                "employees:my_shop_verify_login_code",
                kwargs={"shop_id": shop.pk},
            ),
        },
    )


@shop_floor_required
@require_POST
def my_shop_verify_login_code(request, shop_id):
    """Validate an active employee 6-digit ID before accept/decline is unlocked."""
    profile, shop, denied = _require_allocated_shop_access(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)

    code = (request.POST.get("login_code") or request.POST.get("employee_code") or "").strip()
    authorising = verify_active_employee_code(code)
    if authorising is None:
        from employees.services import invalid_staff_code_message

        return JsonResponse(
            {"ok": False, "error": invalid_staff_code_message(code, shop=shop)},
            status=400,
        )
    from employees.module_permissions import my_shop_capabilities

    from employees.attendance import (
        clock_in_compulsory,
        open_entry_for as open_clock_entry_for,
    )

    clock_in_required = clock_in_compulsory()
    name = authorising.user.get_full_name() or authorising.user.username
    allocated = profile_allocated_to_shop(authorising, shop)
    return JsonResponse(
        {
            "ok": True,
            "employee_id": authorising.employee_id,
            "name": name,
            "capabilities": my_shop_capabilities(authorising),
            "allocated_to_shop": allocated,
            "allocated_shop_names": (
                [] if allocated else allocated_shop_names_for_profile(authorising)
            ),
            "shop_name": shop.name,
            "require_clock_in": clock_in_required,
            "clocked_in": (
                open_clock_entry_for(authorising) is not None
                if clock_in_required
                else True
            ),
            "login_url": (
                f"{reverse('employees:login')}?next="
                f"{reverse('employees:employee_clock')}"
            ),
        }
    )


@shop_floor_required
@require_POST
def my_shop_checkout(request, shop_id):
    """Complete cart checkout as sale, credit, or quotation."""
    import json

    profile, shop, denied = _require_allocated_shop_access(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)

    try:
        if request.content_type and "application/json" in request.content_type:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        else:
            payload = {
                "kind": request.POST.get("kind"),
                "payment_method": request.POST.get("payment_method"),
                "cash_amount": request.POST.get("cash_amount"),
                "mpesa_amount": request.POST.get("mpesa_amount"),
                "card_amount": request.POST.get("card_amount"),
                "till_amount": request.POST.get("till_amount"),
                "client_name": request.POST.get("client_name"),
                "client_phone": request.POST.get("client_phone"),
                "login_code": request.POST.get("login_code"),
                "share_whatsapp": request.POST.get("share_whatsapp")
                in ("1", "true", "on", "yes"),
                "confirm": request.POST.get("confirm")
                in ("1", "true", "on", "yes"),
                "confirm_mpesa_receipt_number": request.POST.get(
                    "confirm_mpesa_receipt_number"
                ),
                "confirm_payment_at": request.POST.get("confirm_payment_at"),
                "confirm_amount": request.POST.get("confirm_amount"),
                "confirm_payment_method": request.POST.get(
                    "confirm_payment_method"
                ),
                "lines": json.loads(request.POST.get("lines") or "[]"),
            }
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid checkout payload."}, status=400)

    kind = str(payload.get("kind") or "").strip().lower()
    perm_key = (
        kind
        if kind in {"sale", "credit", "quotation", "trade_out", "trade_in", "gift"}
        else "workspace"
    )
    # The dashboard Sell popup is exempt from the company/shop POS toggles.
    # Only honoured for a logged-in employee with no unlocked floor session,
    # so floor staff and shop-portal sessions cannot smuggle the flag past a
    # disabled transaction type.
    pos_unrestricted = (
        bool(payload.get("dashboard_popup"))
        and profile is not None
        and resolve_active_shop(request, profile) is None
    )
    denied = _require_my_shop_permission(
        request,
        profile,
        perm_key,
        as_json=True,
        login_code=payload.get("login_code"),
        shop=shop,
        ignore_pos_visibility=pos_unrestricted,
    )
    if denied:
        return denied
    if pos_unrestricted:
        # In place of the POS toggles, honour the employee's own Sell popup
        # settings (Cashier settings → Sell popup).
        from employees.workspace import (
            cashier_sell_pref_enabled,
            sell_payment_methods,
        )

        if not cashier_sell_pref_enabled(profile, f"sell_{kind}"):
            return JsonResponse(
                {
                    "ok": False,
                    "error": "That document type is turned off in your Sell settings.",
                },
                status=400,
            )
        if kind == "sale" and (
            str(payload.get("payment_method") or "").strip().lower()
            not in sell_payment_methods(profile)
        ):
            return JsonResponse(
                {
                    "ok": False,
                    "error": "That payment method is turned off in your Sell settings.",
                },
                status=400,
            )

    from shops.services import (
        get_idempotent_shop_checkout,
        store_idempotent_shop_checkout,
    )

    client_id = str(payload.get("client_id") or "").strip()
    if client_id:
        cached = get_idempotent_shop_checkout(client_id)
        if cached is not None:
            return JsonResponse(cached)

    try:
        result = complete_shop_checkout(
            shop=shop,
            profile=profile,
            payload=payload,
            request=request,
            pos_unrestricted=pos_unrestricted,
        )
    except ValidationError as exc:
        errors = _validation_errors(exc)
        payload_out = {
            "ok": False,
            "error": errors[0] if errors else "Checkout failed.",
            "errors": errors,
        }
        codes = [e.code for e in getattr(exc, "error_list", [])]
        if getattr(exc, "code", None) == "clock_in_required" or "clock_in_required" in codes:
            payload_out["clock_in_required"] = True
            payload_out["login_url"] = (
                f"{reverse('employees:login')}?next="
                f"{reverse('employees:employee_clock')}"
            )
        return JsonResponse(payload_out, status=400)

    response_payload = {
        "ok": True,
        "receipt_number": result["receipt_number"],
        "kind": result["kind"],
        "kind_label": result["kind_label"],
        "total": result["total"],
        "whatsapp_url": result["whatsapp_url"],
        "authorised_by": result["authorised_by"],
        "print_via": result.get("print_via") or "",
        "print_required": bool(result.get("print_required")),
        "receipt_text": result.get("message") or "",
        "receipt_ticket": result.get("receipt_ticket") or {},
        "print_copies": result.get("print_copies") or [],
        "receipt_qr": result.get("receipt_qr") or {},
        "receipt_font": result.get("receipt_font") or {},
        "receipt_paper_width": result.get("receipt_paper_width") or "80",
        "stock_updates": result.get("stock_updates") or [],
        "receipt_status": result.get("receipt_status") or "",
        "receipt_status_label": result.get("receipt_status_label") or "",
        "confirmed": bool(result.get("confirmed")),
        "message": (
            f"{result['kind_label']} {result['receipt_number']} completed "
            f"{'and confirmed ' if result.get('confirmed') else ''}"
            f"(KSh {result['total']})."
            + (
                f" {result['confirm_message']}"
                if result.get("confirm_message") and not result.get("confirmed")
                else ""
            )
        ),
        "mpesa_receipt_number": result.get("mpesa_receipt_number") or "",
    }
    if client_id:
        response_payload["client_id"] = client_id
        store_idempotent_shop_checkout(client_id, response_payload)
    return JsonResponse(response_payload)


@shop_floor_required
@require_POST
def my_shop_stk_initiate(request, shop_id):
    """Start an STK Push for the M-Pesa portion of a sale checkout."""
    import json

    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)
    denied = _require_my_shop_permission(request, profile, "sale", as_json=True, portal_ok=True)
    if denied:
        return denied
    try:
        require_shop_day_for_sale(shop=shop)
    except ValidationError as exc:
        errors = _validation_errors(exc)
        return JsonResponse(
            {"ok": False, "error": errors[0] if errors else "Open the shop day before selling."},
            status=400,
        )
    sync_callback_base_from_request(request, persist=True)
    if not stk_ready():
        row = get_daraja_settings()
        reason = row.stk_not_ready_reason()
        if reason == "STK disabled":
            error = (
                "STK Push is disabled. Open Company Daraja settings and turn on "
                "Enable STK Push."
            )
        elif reason:
            error = f"STK Push is not ready: {reason}."
        else:
            error = "STK Push is not enabled in Daraja settings."
        return JsonResponse({"ok": False, "error": error}, status=400)

    try:
        if request.content_type and "application/json" in request.content_type:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        else:
            payload = request.POST
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid STK payload."}, status=400)

    try:
        payment = initiate_stk_push(
            purpose="sale",
            amount=payload.get("amount"),
            phone=payload.get("phone") or "",
            account_reference=f"SHOP{shop.pk}",
            description=(payload.get("description") or f"{shop.name} sale")[:40],
            shop=shop,
            profile=profile,
            request=request,
        )
    except ValidationError as exc:
        errors = _validation_errors(exc)
        return JsonResponse(
            {"ok": False, "error": errors[0] if errors else "STK Push failed."},
            status=400,
        )

    return JsonResponse(
        {
            "ok": True,
            "message": "STK Push sent. Ask the customer to enter their M-Pesa PIN.",
            **stk_payment_payload(payment),
        }
    )


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_stk_status(request, shop_id, payment_id):
    """Poll STK Push status for a shop sale."""
    _profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)

    payment = get_stk_payment(payment_id)
    if payment is None or (payment.shop_id and payment.shop_id != shop.pk):
        return JsonResponse({"ok": False, "error": "STK payment not found."}, status=404)

    payment = refresh_stk_payment_if_pending(payment)

    return JsonResponse({"ok": True, **stk_payment_payload(payment)})


from django.views.decorators.csrf import csrf_exempt


@csrf_exempt
@require_POST
def daraja_stk_callback(request, callback_secret):
    """Public Safaricom STK callback (requires per-company secret in URL)."""
    import json

    from shops.daraja_stk import callback_secret_matches, handle_stk_callback

    if not callback_secret_matches(callback_secret):
        return JsonResponse({"ResultCode": 1, "ResultDesc": "Forbidden"}, status=403)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        payload = {}
    handle_stk_callback(payload)
    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


@csrf_exempt
@require_POST
def daraja_stk_callback_legacy(request):
    """Deprecated callback URL without secret — rejected for security."""
    return JsonResponse(
        {"ResultCode": 1, "ResultDesc": "Callback URL requires secret token."},
        status=410,
    )


def _is_lan_printer_host(host: str) -> bool:
    """Allow only loopback / private LAN hosts for raw printer relay (SSRF guard)."""
    import ipaddress
    import socket

    host = (host or "").strip().lower()
    if not host or host in {"localhost"}:
        return host == "localhost"
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
        ):
            return True
    return False


@shop_floor_required
@require_POST
def my_shop_print_relay(request, shop_id):
    """Relay ESC/POS bytes to a LAN Wi‑Fi/Ethernet thermal printer (port 9100)."""
    import base64
    import json
    import socket

    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)
    denied = _require_my_shop_permission(request, profile, "print", as_json=True, portal_ok=True)
    if denied:
        return denied

    pos = get_effective_pos_settings(shop)
    if not pos.print_channel_enabled("wifi"):
        return JsonResponse(
            {"ok": False, "error": "Wi‑Fi printing is disabled in POS settings."},
            status=400,
        )

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid print payload."}, status=400)

    host = str(payload.get("host") or "").strip()
    try:
        port = int(payload.get("port") or 9100)
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "Invalid printer port."}, status=400)
    if port < 1 or port > 65535:
        return JsonResponse({"ok": False, "error": "Invalid printer port."}, status=400)
    if not _is_lan_printer_host(host):
        return JsonResponse(
            {
                "ok": False,
                "error": "Printer host must be a local/LAN address (e.g. 192.168.x.x).",
            },
            status=400,
        )

    raw_b64 = str(payload.get("data") or "").strip()
    if not raw_b64:
        return JsonResponse({"ok": False, "error": "Missing print data."}, status=400)
    try:
        data = base64.b64decode(raw_b64, validate=True)
    except Exception:
        return JsonResponse({"ok": False, "error": "Invalid print data encoding."}, status=400)
    if not data or len(data) > 256_000:
        return JsonResponse({"ok": False, "error": "Print data is empty or too large."}, status=400)

    # Decide whether this server can reach the printer directly. On a hosted
    # server (cPanel) the LAN check fails — the payload is queued for the
    # shop's local print agent instead of erroring.
    import ipaddress

    from .printer_discovery import _local_ipv4_addresses, _networks_from_local_ips

    local_ips = _local_ipv4_addresses()
    networks = _networks_from_local_ips(local_ips)
    on_server_lan = None
    try:
        printer_ip = ipaddress.ip_address(host)
        if isinstance(printer_ip, ipaddress.IPv4Address):
            on_server_lan = bool(networks) and any(
                printer_ip in net for net in networks
            )
    except ValueError:
        # Hostname — let the direct socket attempt decide.
        on_server_lan = None

    if on_server_lan is False:
        # Off the detected /24s — but the host may still be routable (another
        # LAN segment, VPN). Try a direct connection before queueing the job
        # for the shop's print agent.
        try:
            with socket.create_connection((host, port), timeout=2.0) as sock:
                sock.settimeout(4)
                sock.sendall(data)
            return JsonResponse({"ok": True, "host": host, "port": port})
        except OSError:
            pass
        if shop.print_agent_token:
            job = PrintAgentJob.objects.create(
                shop=shop,
                host=host,
                port=port,
                data=data,
                source="relay",
            )
            return JsonResponse(
                {
                    "ok": True,
                    "queued": True,
                    "job_id": job.pk,
                    "host": host,
                    "port": port,
                }
            )
        local_list = ", ".join(local_ips) or "unknown"
        nets = ", ".join(str(net) for net in networks) or "no LAN detected"
        return JsonResponse(
            {
                "ok": False,
                "agent_required": True,
                "error": (
                    f"Printer {host} is on a different network than this server "
                    f"({local_list} / {nets}). If MY-SHOP is hosted, set up the "
                    "print agent under Shop settings → Receipt → Cloud print "
                    "agent; otherwise put the printer on the same Wi‑Fi as "
                    "this computer, then use its IP from that network."
                ),
                "host": host,
                "port": port,
                "local_ips": local_ips,
                "networks": [str(net) for net in networks],
            },
            status=502,
        )

    try:
        with socket.create_connection((host, port), timeout=2.5) as sock:
            sock.settimeout(4)
            sock.sendall(data)
    except OSError as exc:
        detail = str(exc).lower()
        if "timed out" in detail or "10060" in detail:
            msg = (
                f"Could not reach printer at {host}:{port} (timed out). "
                "Confirm the printer is powered on, on the same Wi‑Fi as this PC, "
                "and that raw printing (port 9100) is enabled."
            )
        else:
            msg = f"Could not reach printer at {host}:{port} ({exc})."
        return JsonResponse({"ok": False, "error": msg}, status=502)

    return JsonResponse({"ok": True, "host": host, "port": port})


@shop_floor_required
@require_http_methods(["GET", "POST"])
def my_shop_wifi_printer_scan(request, shop_id):
    """Scan the server LAN for Wi‑Fi/Ethernet printers (printer ports only)."""
    from .printer_discovery import discover_lan_printers

    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)
    denied = _require_my_shop_permission(request, profile, "print", as_json=True, portal_ok=True)
    if denied:
        return denied

    pos = get_effective_pos_settings(shop)
    if not pos.print_channel_enabled("wifi"):
        return JsonResponse(
            {"ok": False, "error": "Wi‑Fi printing is disabled in POS settings."},
            status=400,
        )

    thorough = False
    scan_host = ""
    is_retry = False
    if request.method == "GET":
        thorough = request.GET.get("thorough", "0") in ("1", "true", "yes")
        scan_host = str(request.GET.get("host") or "").strip()
    else:
        import json

        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        thorough = str(payload.get("thorough", "0")).lower() in (
            "1",
            "true",
            "yes",
        )
        scan_host = str(payload.get("host") or "").strip()
        is_retry = bool(payload.get("retry"))

    import ipaddress
    import time
    from django.utils import timezone

    # A typed IP means "check that specific printer"; an empty field means
    # search the whole network for any printer.
    target_host = ""
    if scan_host:
        try:
            ip = ipaddress.ip_address(scan_host)
        except ValueError:
            ip = None
        if not (
            isinstance(ip, ipaddress.IPv4Address)
            and (ip.is_private or ip.is_loopback or ip.is_link_local)
        ):
            return JsonResponse(
                {
                    "ok": False,
                    "error": (
                        f'"{scan_host}" is not a usable printer IP — type the '
                        "printer's local address (e.g. 192.168.100.171), or "
                        "leave the field empty to search the whole network."
                    ),
                },
                status=400,
            )
        target_host = str(ip)

    # Ask the agent for an on-demand scan before the (slow) local sweep — it
    # picks this up on its next poll (~2s) and probes the typed host + its own
    # LAN while we scan here. Skipped on the client's automatic retry so we
    # don't retrigger it.
    if shop.print_agent_token and not is_retry:
        Shop.objects.filter(pk=shop.pk).update(
            print_agent_scan_request={
                "at": time.time(),
                "hosts": [target_host] if target_host else [],
                "subnets": [],
            }
        )

    # The print agent scans the shop's own network — its report can see
    # printers the server can't (hosted server, or a different LAN segment).
    now = timezone.now()
    report = shop.print_agent_scan if isinstance(shop.print_agent_scan, list) else []
    seen_fresh = bool(
        shop.print_agent_seen_at
        and (now - shop.print_agent_seen_at).total_seconds() <= 120
    )
    report_fresh = bool(
        shop.print_agent_scan_at
        and (now - shop.print_agent_scan_at).total_seconds() <= 300
    )
    agent_alive = seen_fresh or report_fresh
    agent_printers = (
        [dict(row, via_agent=True) for row in report] if report_fresh else []
    )

    if target_host:
        # Targeted scan — check only the typed printer: directly when the
        # server can reach it, and/or through the agent's freshest report.
        from .printer_discovery import (
            _local_ipv4_addresses,
            _networks_from_local_ips,
            _probe_host,
        )

        local_ips = _local_ipv4_addresses()
        networks = _networks_from_local_ips(local_ips)
        hosted = not networks
        printers = []
        if not hosted:
            row = _probe_host(
                target_host, resolve_name=True, connect_timeout=0.6
            )
            if row:
                printers.append(row)
        agent_row = next(
            (
                row
                for row in agent_printers
                if str(row.get("host") or "") == target_host
            ),
            None,
        )
        if agent_row and not printers:
            printers.append(agent_row)

        if printers:
            hint = (
                f"Printer answered at {target_host}:"
                f"{printers[0].get('port') or 9100}."
            )
        elif agent_alive:
            hint = (
                f"{target_host} did not answer on the usual printer ports "
                "(9100, 631, 515 …) — check the IP is right and the printer "
                "is powered on the same network as the print agent."
            )
        elif shop.print_agent_token:
            hint = (
                "No scan report from your print agent yet — make sure "
                "print_agent.py is running on the shop PC, then Scan again."
            )
        else:
            hint = (
                f"Could not reach {target_host} on any printer port — check "
                "the IP and that the printer is on the same Wi‑Fi."
            )
        return JsonResponse(
            {
                "ok": True,
                "hosted": hosted,
                "agent": bool(shop.print_agent_token),
                "agent_alive": agent_alive,
                # Live agent → it may still be probing this host; the client
                # waits a few seconds and retries once for the report.
                "agent_scan_pending": bool(
                    shop.print_agent_token and seen_fresh
                ),
                "from_agent": bool(agent_row),
                "printers": printers,
                "agent_scan_at": (
                    shop.print_agent_scan_at.isoformat()
                    if shop.print_agent_scan_at
                    else ""
                ),
                "local_ips": local_ips,
                "networks": [str(net) for net in networks],
                "hint": hint,
                "cached": False,
            }
        )

    # Probe the shop's saved printer even when it sits outside the server's
    # detected /24s — routed subnets are still reachable.
    result = discover_lan_printers(
        thorough=thorough,
        extra_hosts=[shop.wifi_printer_host or ""],
    )
    hosted = not result.get("networks")
    result["hosted"] = hosted
    result["agent"] = bool(shop.print_agent_token)
    result["agent_alive"] = agent_alive
    # True while a live agent is around to fulfil an on-demand scan — the
    # client waits a few seconds and retries once for the report to land.
    result["agent_scan_pending"] = bool(shop.print_agent_token and seen_fresh)

    if hosted:
        # Hosted server — it cannot see the shop LAN, so return whatever the
        # shop's local print agent last reported (it scans its own network).
        printers = agent_printers
        if printers:
            hint = f"{len(printers)} printer(s) reported by your print agent."
        elif agent_alive:
            hint = (
                "Your print agent is online but found no Wi‑Fi printers on the "
                "shop network — check the printer is powered on and on the same "
                "Wi‑Fi as the agent PC. Or enter the printer IP and Connect."
            )
        elif shop.print_agent_token:
            hint = (
                "No scan report from your print agent yet — make sure it is "
                "running the latest version (it reports about once a minute). "
                "Or enter the printer IP and Connect."
            )
        else:
            hint = (
                "Hosted server — set up the print agent under Shop settings → "
                "Receipt → Cloud print agent so it can find printers on your "
                "shop's Wi‑Fi, or enter the printer IP and Connect."
            )
        return JsonResponse(
            {
                "ok": True,
                "hosted": True,
                "agent": bool(shop.print_agent_token),
                "agent_alive": agent_alive,
                "agent_scan_pending": bool(shop.print_agent_token and seen_fresh),
                "from_agent": bool(printers),
                "printers": printers,
                "agent_scan_at": (
                    shop.print_agent_scan_at.isoformat()
                    if shop.print_agent_scan_at
                    else ""
                ),
                "local_ips": result.get("local_ips") or [],
                "networks": [],
                "hint": hint,
                "cached": False,
            }
        )

    if not result.get("ok"):
        return JsonResponse(result, status=400)

    # On a LAN server the agent may still see printers on segments the server
    # can't reach — merge its fresh report in, flagged so the UI can badge it.
    direct = result.get("printers") or []
    seen_hosts = {str(row.get("host") or "") for row in direct}
    merged = direct + [
        row for row in agent_printers if str(row.get("host") or "") not in seen_hosts
    ]
    result["printers"] = merged
    result["from_agent"] = bool(agent_printers)
    if agent_printers:
        note = (
            f"{len(agent_printers)} printer(s) reported by your print agent."
            if not direct
            else f"{len(agent_printers)} more reported by your print agent."
        )
        result["hint"] = f"{result.get('hint') or ''} {note}".strip()
    elif not merged and shop.print_agent_token:
        # Nothing found anywhere — say what the agent is doing about it.
        extra = (
            " Your print agent is scanning its network now — try Scan again in a few seconds."
            if seen_fresh
            else " Your print agent isn't reporting — start print_agent.py on the shop PC so it can check other shop networks."
        )
        result["hint"] = f"{result.get('hint') or ''}{extra}".strip()
    return JsonResponse(result)


@shop_floor_required
@require_http_methods(["GET", "POST"])
def my_shop_wifi_printer_config(request, shop_id):
    """Read/save the shop's default Wi‑Fi printer (host + port).

    The default is stored on the shop so every terminal on the same Wi‑Fi
    picks it up automatically instead of re-entering the IP per browser.
    """
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)
    denied = _require_my_shop_permission(request, profile, "print", as_json=True, portal_ok=True)
    if denied:
        return denied

    pos = get_effective_pos_settings(shop)
    if not pos.print_channel_enabled("wifi"):
        return JsonResponse(
            {"ok": False, "error": "Wi‑Fi printing is disabled in POS settings."},
            status=400,
        )

    if request.method == "GET":
        from django.utils import timezone

        from .printer_discovery import _local_ipv4_addresses, _networks_from_local_ips

        local_ips = _local_ipv4_addresses()
        networks = _networks_from_local_ips(local_ips)
        agent_alive = bool(
            shop.print_agent_scan_at
            and (timezone.now() - shop.print_agent_scan_at).total_seconds() <= 300
        )
        return JsonResponse(
            {
                "ok": True,
                "host": shop.wifi_printer_host or "",
                "port": int(shop.wifi_printer_port or 9100),
                "local_ips": local_ips,
                "networks": [str(net) for net in networks],
                # Hosted server (no LAN) — Wi‑Fi printing goes through the
                # shop's local print agent instead of a direct connection.
                "hosted": not networks,
                "agent": bool(shop.print_agent_token),
                "agent_alive": agent_alive,
            }
        )

    import json

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid payload."}, status=400)

    host = str(payload.get("host") or "").strip()
    try:
        port = int(payload.get("port") or 9100)
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "Invalid printer port."}, status=400)
    if port < 1 or port > 65535:
        return JsonResponse({"ok": False, "error": "Invalid printer port."}, status=400)

    if not host:
        shop.wifi_printer_host = ""
        shop.wifi_printer_port = 9100
        shop.save(update_fields=["wifi_printer_host", "wifi_printer_port", "updated_at"])
        return JsonResponse({"ok": True, "host": "", "port": 9100, "cleared": True})

    if not _is_lan_printer_host(host):
        return JsonResponse(
            {
                "ok": False,
                "error": "Printer host must be a local/LAN address (e.g. 192.168.x.x).",
            },
            status=400,
        )

    shop.wifi_printer_host = host
    shop.wifi_printer_port = port
    shop.save(update_fields=["wifi_printer_host", "wifi_printer_port", "updated_at"])
    return JsonResponse({"ok": True, "host": host, "port": port})


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_serial_search(request, shop_id):
    """Live search available serials for sell / stock-request on the shop floor.

    Uses shop session (portal or unlocked employee shop), not employee portal
    login — ``employees:serial_search`` is unavailable under shop portal auth.
    """
    from items.services import search_available_serials

    profile, shop, denied = _require_shop_read_access(request, shop_id)
    if denied:
        return denied

    item_id = (request.GET.get("item_id") or "").strip()
    query = (request.GET.get("q") or "").strip()
    match = (request.GET.get("match") or "contains").strip().lower()
    exclude = request.GET.getlist("exclude") or []
    try:
        limit = int(request.GET.get("limit") or 12)
    except (TypeError, ValueError):
        limit = 12
    limit = min(max(limit, 1), 500)
    results = search_available_serials(
        item_id=item_id,
        shop_id=shop.pk,
        query=query,
        exclude=exclude,
        limit=limit,
        match=match,
    )
    return JsonResponse(
        {
            "ok": True,
            "match": match,
            "shop_id": shop.pk,
            "results": results,
        }
    )


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_client_lookup(request, shop_id):
    """Look up registered clients by phone or live-search by name."""
    profile, shop, denied = _require_shop_read_access(request, shop_id)
    if denied:
        if isinstance(denied, JsonResponse):
            return denied
        return JsonResponse({"ok": False, "error": "Shop session required."}, status=403)

    from .services import (
        last_deliveries_for_clients,
        last_delivery_for_client,
        serialize_client_lookup,
    )

    phone = (request.GET.get("phone") or "").strip()
    name_query = (request.GET.get("name") or request.GET.get("q") or "").strip()

    if phone:
        client = find_client_by_phone(phone)
        if client is None:
            return JsonResponse({"ok": True, "found": False, "results": []})
        payload = serialize_client_lookup(
            client, last_delivery=last_delivery_for_client(client)
        )
        return JsonResponse({"ok": True, "found": True, "results": [payload], **payload})

    if name_query:
        clients = search_clients_by_name(name_query)
        last_by_id = last_deliveries_for_clients(clients)
        results = [
            serialize_client_lookup(
                client, last_delivery=last_by_id.get(client.pk)
            )
            for client in clients
        ]
        return JsonResponse(
            {
                "ok": True,
                "found": bool(results),
                "results": results,
            }
        )

    return JsonResponse({"ok": True, "found": False, "results": []})


@shop_floor_required
@require_POST
def my_shop_stock_request_respond(request, shop_id, request_id):
    """Confirm or decline a pending stock transfer (requires shop login code)."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if _wants_json_response(request):
            return JsonResponse(
                {"ok": False, "error": "Shop session required."}, status=403
            )
        return denied

    movement = get_object_or_404(
        StockMovement.objects.select_related("shop", "requested_from_shop"),
        pk=request_id,
        movement_type=StockMovementType.REQUEST,
        requested_from_shop=shop,
        request_status=StockRequestStatus.PENDING,
    )

    decision = (request.POST.get("decision") or "").strip().lower()
    login_code = (request.POST.get("login_code") or "").strip()
    decline_reason = (
        request.POST.get("decline_reason")
        or request.POST.get("cancel_reason")
        or request.POST.get("reason")
        or ""
    ).strip()
    wants_json = _wants_json_response(request)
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
                quantities_by_line[line_id] = (values[0] if values else "").strip()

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
        errors = _validation_errors(exc)
        if wants_json:
            return JsonResponse(
                {"ok": False, "error": errors[0] if errors else "Could not respond."},
                status=400,
            )
        for message in errors:
            messages.error(request, message)
        return redirect("employees:my_shop_workspace", shop_id=shop.pk)

    sender_name = movement.shop.name if movement.shop else "the sending shop"
    if decision == "accept":
        success_message = f"Stock updated. Transfer from {sender_name} confirmed."
    else:
        success_message = (
            f"Transfer from {sender_name} declined. No stock was moved."
        )

    workspace_url = reverse("employees:my_shop_workspace", kwargs={"shop_id": shop.pk})
    stock_requests_url = reverse(
        "employees:my_shop_stock_requests", kwargs={"shop_id": shop.pk}
    )
    requested_next = (request.POST.get("next") or "").strip()
    next_url = (
        requested_next
        if requested_next in {workspace_url, stock_requests_url}
        else workspace_url
    )
    if wants_json:
        # Client shows the stock-updated popup then refreshes; skip session
        # messages so the toast is not duplicated after reload.
        payload = {
            "ok": True,
            "message": success_message,
            "next": next_url,
            "decision": decision,
        }
        if decision == "accept":
            authorising = getattr(movement, "responded_by", None)
            print_payload = build_stock_request_goods_received(
                movement, shop=shop, authorised_by=authorising
            )
            payload.update(print_payload)
        return JsonResponse(payload)
    messages.success(request, success_message)
    if decision == "accept":
        next_url += f"{'&' if '?' in next_url else '?'}print=movement:{movement.pk}"
    return redirect(next_url)


@shop_floor_required
@require_POST
def my_shop_stock_request_result_ack(request, shop_id, request_id):
    """Requesting shop acknowledges an accept/decline notification."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        return denied
    denied = _require_my_shop_permission(request, profile, "respond_stock_request", portal_ok=True)
    if denied:
        return denied

    movement = get_object_or_404(
        StockMovement,
        pk=request_id,
        movement_type=StockMovementType.REQUEST,
        shop=shop,
        request_status__in=(
            StockRequestStatus.FULFILLED,
            StockRequestStatus.DECLINED,
        ),
        requester_notified=False,
    )
    movement.requester_notified = True
    movement.save(update_fields=["requester_notified"])
    return redirect("employees:my_shop_workspace", shop_id=shop.pk)


@shop_floor_required
@require_POST
def my_shop_stock_request_results_ack_all(request, shop_id):
    """Acknowledge all pending accept/decline notifications for this shop.

    Called when Transfer updates is shown or closed so the modal only appears
    once after a confirm/decline (from the shop floor or stock-management).
    """
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        if _wants_json_response(request):
            return JsonResponse(
                {"ok": False, "error": "Shop session required."}, status=403
            )
        return denied

    updated = StockMovement.objects.filter(
        movement_type=StockMovementType.REQUEST,
        shop=shop,
        request_status__in=(
            StockRequestStatus.FULFILLED,
            StockRequestStatus.DECLINED,
        ),
        requester_notified=False,
    ).update(requester_notified=True)
    if _wants_json_response(request):
        return JsonResponse({"ok": True, "acked": updated})
    return redirect("employees:my_shop_workspace", shop_id=shop.pk)


SHOP_POS_SETTING_GROUPS = (
    {
        "title": "Transaction types",
        "summary": "",
        "toggles": (
            ("enable_sale", "Sale"),
            ("enable_credit", "Credit"),
            ("enable_quotation", "Quotation"),
            ("enable_trade_out", "Trade out"),
            ("enable_trade_in", "Trade in"),
            ("enable_gift", "Gift"),
        ),
    },
    {
        "title": "Payment methods",
        "summary": "",
        "toggles": (
            ("enable_cash", "Cash"),
            ("enable_mpesa", "M-Pesa"),
            ("enable_card", "Card"),
            ("enable_cash_mpesa", "Cash + M-Pesa"),
            ("enable_cash_card", "Cash + Card"),
            ("enable_mpesa_card", "M-Pesa + Card"),
            ("enable_cash_mpesa_card", "Cash + M-Pesa + Card"),
            ("enable_cart_payment_options", "Show options in cart"),
        ),
    },
    {
        "title": "Discounts",
        "summary": "",
        "toggles": (("enable_discount", "Discount"),),
    },
    {
        "title": "Open & close",
        "summary": "",
        "toggles": (("enable_open_close", "Compulsory open & close"),),
    },
    {
        "title": "Clients",
        "summary": "",
        "toggles": (
            ("enable_client_data", "Collect client data"),
            ("require_client_phone", "Compulsory client phone"),
            ("require_client_name", "Compulsory client name"),
        ),
    },
    {
        "title": "Cart",
        "summary": "",
        "toggles": (
            ("enable_cart_confirm_receipt", "Show \"Confirm receipt now\""),
            ("enable_cart_delivery", "Show \"Delivery\""),
        ),
        "show_delivery_amount": True,
    },
    {
        "title": "Shop floor sidebar",
        "summary": "Choose which menu links appear on the shop page.",
        "toggles": (
            ("enable_sidebar_open_close", 'Show "Open / Close shop"'),
            ("enable_sidebar_trade", 'Show "Trade"'),
            ("enable_sidebar_buy_stock", 'Show "Buy stock items"'),
            ("enable_sidebar_stock_transfers", 'Show "Stock transfers"'),
            ("enable_sidebar_stock_count", 'Show "Stock count"'),
            ("enable_sidebar_shelf_stock", 'Show "Shelf stock"'),
            ("enable_sidebar_expense", 'Show "Register expense"'),
            ("enable_sidebar_printer", 'Show "Connect to printer"'),
            ("enable_sidebar_receipts", 'Show "Receipts"'),
            ("enable_sidebar_website", 'Show "Shop website"'),
        ),
    },
    {
        "title": "Tax",
        "summary": "",
        "toggles": (("enable_tax", "Tax"),),
        "show_tax_percent": True,
    },
)

SHOP_RECEIPT_SETTING_GROUPS = (
    {
        "title": "Printing",
        "summary": "Require printing on sales and choose available print channels.",
        "toggles": (
            ("compulsory_print_on_sale", "Compulsory printing on sale or credit"),
            ("enable_print_bluetooth", "Print via Bluetooth"),
            ("enable_print_usb", "Print via USB"),
            ("enable_print_wifi", "Print via Wi‑Fi"),
            ("enable_receipt_payment_methods", "Show activated payment methods on receipt"),
            ("show_client_phone_on_receipt", "Show client phone number"),
        ),
    },
    {
        "title": "Receipts to print",
        "summary": "Choose which copies print on each sale or credit sale.",
        "toggles": (
            ("print_customer_receipt", "Customer receipt"),
            ("print_staff_receipt", "Staff receipt"),
            ("print_cashier_receipt", "Cashier receipt"),
        ),
    },
    {
        "title": "Confirm receipts",
        "summary": "Rules for confirming pending sales in analytics.",
        "toggles": (
            (
                "require_mpesa_reference_on_confirm",
                "Compulsory reference number",
            ),
        ),
    },
)


def _shop_settings_wants_json(request) -> bool:
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.headers.get("Accept") or "")
    )


def _shop_settings_error(request, message, *, status=400):
    if _shop_settings_wants_json(request):
        return JsonResponse({"ok": False, "error": message}, status=status)
    messages.error(request, message)
    return redirect(request.path)


def _shop_settings_section_context(shop, profile, shops, *, active, section):
    from shops.services import SHOP_OVERRIDE_FLAGS

    shop_row = get_shop_pos_settings(shop)
    override = getattr(shop_row, SHOP_OVERRIDE_FLAGS.get(section, "override_pos"))
    return {
        **_shop_floor_chrome(
            shop,
            profile,
            shops,
            active=active,
            print_channels=None,
            request=None,
        ),
        "shop_settings_section": section,
        "shop_override_enabled": bool(override),
        "shop_pos_row": shop_row,
        "using_company_defaults": not bool(override),
    }


SHOP_SETTINGS_ACTION_SECTIONS = {
    "set_tax_percent": "pos",
    "set_delivery_amount": "pos",
    "set_receipt_paper_width": "receipt",
    "set_receipt_number_formats": "receipt",
    "set_mpesa_payment_details": "receipt",
    "set_shop_receipt_phone": "receipt",
    "set_receipt_font_style": "receipt",
    "set_receipt_qr_settings": "receipt",
    "set_maintainer_phone": "receipt",
    "set_return_notice_text": "receipt",
}


def _shop_custom_fields_payload(row):
    return sorted(set(row.custom_pos_fields or []) | set(row.custom_receipt_fields or []))


def _handle_shop_settings_post(request, shop, *, section: str):
    action = (request.POST.get("action") or "").strip()
    wants_json = _shop_settings_wants_json(request)

    action_section = SHOP_SETTINGS_ACTION_SECTIONS.get(action)
    if action_section is not None and action_section != section:
        return _shop_settings_error(
            request, "That action does not belong to this page."
        )

    if action == "set_shop_override":
        enabled = (request.POST.get("enabled") or "").strip().lower() in (
            "1",
            "true",
            "on",
            "yes",
        )
        try:
            row = set_shop_pos_override(shop=shop, section=section, enabled=enabled)
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        from shops.services import SHOP_OVERRIDE_FLAGS

        flag = getattr(row, SHOP_OVERRIDE_FLAGS.get(section, "override_pos"))
        if wants_json:
            return JsonResponse({"ok": True, "override_enabled": bool(flag)})
        messages.success(
            request,
            "Custom shop settings on." if flag else "Using company defaults.",
        )
        return redirect(request.path)

    if action == "toggle_pos_setting":
        field = (request.POST.get("field") or "").strip()
        section_fields = {
            "pos": SHOP_POS_FIELD_NAMES,
            "receipt": SHOP_RECEIPT_FIELD_NAMES,
        }.get(section, frozenset())
        if field not in section_fields and field not in STOCK_MODE_FIELDS:
            return _shop_settings_error(
                request, "That setting does not belong to this page."
            )
        enabled = (request.POST.get("enabled") or "").strip() in (
            "1",
            "true",
            "on",
            "yes",
        )
        try:
            row = set_shop_pos_setting(shop=shop, field=field, enabled=enabled)
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "field": field,
                    "enabled": pos_toggle_enabled(row, field),
                    "stock_mode": stock_mode_of(row),
                    "custom_fields": _shop_custom_fields_payload(row),
                }
            )
        messages.success(request, "Setting updated.")
        return redirect(request.path)

    if action == "print_agent_token":
        # Receipt section only: (re)generate the shop's local print agent key.
        if section != "receipt":
            return _shop_settings_error(request, "Unknown action.")
        import secrets

        shop.print_agent_token = secrets.token_hex(20)
        shop.save(update_fields=["print_agent_token", "updated_at"])
        if wants_json:
            return JsonResponse(
                {"ok": True, "print_agent_token": shop.print_agent_token}
            )
        messages.success(request, "Print agent token saved.")
        return redirect(request.path)

    if action == "set_tax_percent":
        try:
            row = set_shop_tax_percent(
                shop=shop, percent=request.POST.get("tax_percent") or ""
            )
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "tax_percent": str(row.tax_percent),
                    "enable_tax": row.enable_tax,
                    "custom_fields": _shop_custom_fields_payload(row),
                }
            )
        messages.success(request, "Tax percentage updated.")
        return redirect(request.path)

    if action == "set_delivery_amount":
        try:
            row = set_shop_delivery_amount(
                shop=shop, amount=request.POST.get("delivery_amount") or ""
            )
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "delivery_amount": str(row.delivery_amount),
                    "enable_cart_delivery": row.enable_cart_delivery,
                    "custom_fields": _shop_custom_fields_payload(row),
                }
            )
        messages.success(request, "Delivery amount updated.")
        return redirect(request.path)

    if action == "set_receipt_paper_width":
        try:
            row = set_shop_receipt_paper_width(
                shop=shop, width=request.POST.get("receipt_paper_width") or ""
            )
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "receipt_paper_width": row.receipt_paper_width,
                    "custom_fields": _shop_custom_fields_payload(row),
                }
            )
        messages.success(request, "Receipt paper size updated.")
        return redirect(request.path)

    if action == "set_receipt_number_formats":
        try:
            row = set_shop_receipt_number_formats(
                shop=shop,
                sale=request.POST.get("receipt_format_sale"),
                credit=request.POST.get("receipt_format_credit"),
                quotation=request.POST.get("receipt_format_quotation"),
                trade_out=request.POST.get("receipt_format_trade_out"),
                trade_in=request.POST.get("receipt_format_trade_in"),
                gift=request.POST.get("receipt_format_gift"),
            )
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        effective = get_effective_pos_settings(shop)
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "receipt_format_sale": row.receipt_format_sale,
                    "receipt_format_credit": row.receipt_format_credit,
                    "receipt_format_quotation": row.receipt_format_quotation,
                    "receipt_format_trade_out": row.receipt_format_trade_out,
                    "receipt_format_trade_in": row.receipt_format_trade_in,
                    "receipt_format_gift": row.receipt_format_gift,
                    "preview_sale": preview_receipt_number(
                        kind="sale", settings_row=effective
                    ),
                    "preview_credit": preview_receipt_number(
                        kind="credit", settings_row=effective
                    ),
                    "preview_quotation": preview_receipt_number(
                        kind="quotation", settings_row=effective
                    ),
                    "preview_trade_out": preview_receipt_number(
                        kind="trade_out", settings_row=effective
                    ),
                    "preview_trade_in": preview_receipt_number(
                        kind="trade_in", settings_row=effective
                    ),
                    "preview_gift": preview_receipt_number(
                        kind="gift", settings_row=effective
                    ),
                    "custom_fields": _shop_custom_fields_payload(row),
                }
            )
        messages.success(request, "Receipt number formats updated.")
        return redirect(request.path)

    if action == "set_mpesa_payment_details":
        try:
            row = set_shop_mpesa_payment_details(
                shop=shop,
                collection_type=request.POST.get("mpesa_collection_type") or "",
                business_number=request.POST.get("mpesa_business_number") or "",
                account_number=request.POST.get("mpesa_account_number") or "",
                till_number=request.POST.get("mpesa_till_number") or "",
                phone_number=request.POST.get("mpesa_phone_number") or "",
            )
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        details = get_effective_pos_settings(shop).mpesa_payment_details()
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "mpesa_collection_type": row.mpesa_collection_type,
                    "mpesa_business_number": row.mpesa_business_number,
                    "mpesa_account_number": row.mpesa_account_number,
                    "mpesa_till_number": row.mpesa_till_number,
                    "mpesa_phone_number": row.mpesa_phone_number,
                    "mpesa_payment_details": details,
                    "custom_fields": _shop_custom_fields_payload(row),
                }
            )
        messages.success(request, "Payment details updated.")
        return redirect(request.path)

    if action == "set_shop_receipt_phone" and section == "receipt":
        try:
            set_shop_receipt_phone(
                shop=shop,
                phone_number=request.POST.get("receipt_phone_number") or "",
            )
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        shop.refresh_from_db(fields=["receipt_phone_number"])
        display_phone = receipt_phone_for_shop(shop)
        company_phone = (get_company_profile().phone_number or "").strip()
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "receipt_phone_number": shop.receipt_phone_number or "",
                    "shop_phone": display_phone,
                    "company_phone": company_phone,
                    "using_company_phone": not bool(
                        (shop.receipt_phone_number or "").strip()
                    ),
                }
            )
        messages.success(request, "Shop receipt phone updated.")
        return redirect(request.path)

    if action == "set_receipt_font_style":
        try:
            row = set_shop_receipt_font_style(
                shop=shop,
                size=request.POST.get("receipt_font_size") or "",
                weight=request.POST.get("receipt_font_weight") or "",
            )
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        font = receipt_font_style(get_effective_pos_settings(shop))
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    **font,
                    "custom_fields": _shop_custom_fields_payload(row),
                }
            )
        messages.success(request, "Receipt font style updated.")
        return redirect(request.path)

    if action == "set_receipt_qr_settings":
        enabled = (request.POST.get("enable_receipt_qr") or "").strip().lower() in (
            "1",
            "true",
            "on",
            "yes",
        )
        try:
            row = set_shop_receipt_qr_settings(
                shop=shop,
                enabled=enabled,
                content=request.POST.get("receipt_qr_content") or "",
                website=request.POST.get("receipt_qr_website") or "",
            )
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        effective = get_effective_pos_settings(shop)
        qr = receipt_qr_for_settings(
            effective,
            preview={
                "receipt_number": preview_receipt_number(
                    kind="sale", settings_row=effective
                ),
                "kind": "Sale",
                "shop_name": shop.name,
                "client": "JANE WAMBUI",
                "total": "3,700.00",
                "date": "07 Aug 2026 · 09:15",
                "payment": "Cash",
            },
        )
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "enable_receipt_qr": row.enable_receipt_qr,
                    "receipt_qr_content": row.receipt_qr_content,
                    "receipt_qr_website": row.receipt_qr_website,
                    "receipt_qr": qr,
                    "custom_fields": _shop_custom_fields_payload(row),
                }
            )
        messages.success(request, "Receipt QR settings updated.")
        return redirect(request.path)

    if action == "set_maintainer_phone":
        try:
            row = set_shop_maintainer_phone(
                shop=shop,
                phone_number=request.POST.get("maintainer_phone") or "",
            )
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "maintainer_phone": row.maintainer_phone or "",
                    "maintainer": receipt_maintainer_line(
                        get_effective_pos_settings(shop)
                    ),
                    "custom_fields": _shop_custom_fields_payload(row),
                }
            )
        messages.success(request, "Maintainer phone updated.")
        return redirect(request.path)

    if action == "set_return_notice_text":
        try:
            row = set_shop_return_notice_text(
                shop=shop,
                text=request.POST.get("return_notice_text") or "",
            )
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "return_notice_text": row.return_notice_text or "",
                    "return_notice": receipt_return_notice_line(
                        get_effective_pos_settings(shop)
                    ),
                    "custom_fields": _shop_custom_fields_payload(row),
                }
            )
        messages.success(request, "Return policy text updated.")
        return redirect(request.path)

    if wants_json:
        return JsonResponse({"ok": False, "error": "Unknown action."}, status=400)
    messages.error(request, "Unknown action.")
    return redirect(request.path)


def _shop_pos_settings_page_context(shop, *, setting_groups):
    pos = get_effective_pos_settings(shop)
    shop_row = get_shop_pos_settings(shop)
    custom_fields = set()
    if shop_row.override_pos:
        custom_fields.update(shop_row.custom_pos_fields or [])
    if shop_row.override_receipt:
        custom_fields.update(shop_row.custom_receipt_fields or [])
    groups = []
    enabled_count = 0
    toggle_count = 0
    for group in setting_groups:
        toggles = []
        for field, label in group["toggles"]:
            enabled = pos_toggle_enabled(pos, field)
            toggle_count += 1
            if enabled:
                enabled_count += 1
            toggles.append(
                {
                    "field": field,
                    "label": label,
                    "enabled": enabled,
                    "custom": field in custom_fields,
                }
            )
        groups.append(
            {
                "title": group["title"],
                "summary": group["summary"],
                "show_tax_percent": bool(group.get("show_tax_percent")),
                "show_delivery_amount": bool(group.get("show_delivery_amount")),
                "toggles": toggles,
            }
        )
    paper_width = (
        pos.receipt_paper_width if pos.receipt_paper_width in ("80", "58") else "80"
    )
    company = get_company_profile()
    font = receipt_font_style(pos)
    preview_subtotal = Decimal("3700.00")
    preview_tax = Decimal("0.00")
    preview_tax_percent = Decimal(pos.tax_percent or 0).quantize(Decimal("0.01"))
    if pos.enable_tax and preview_tax_percent > 0:
        preview_tax = (
            preview_subtotal * preview_tax_percent / Decimal("100")
        ).quantize(Decimal("0.01"))
    preview_total = (preview_subtotal + preview_tax).quantize(Decimal("0.01"))

    def _money(value: Decimal) -> str:
        return f"{value:,.0f}"

    return {
        "pos_settings": pos,
        "shop_pos_row": shop_row,
        "shop_custom_fields": sorted(custom_fields),
        "custom_detail": {
            "tax_percent": "tax_percent" in custom_fields,
            "delivery_amount": "delivery_amount" in custom_fields,
            "receipt_paper_width": "receipt_paper_width" in custom_fields,
            "receipt_font": bool(
                custom_fields & {"receipt_font_size", "receipt_font_weight"}
            ),
            "mpesa_details": bool(
                custom_fields
                & {
                    "mpesa_collection_type",
                    "mpesa_business_number",
                    "mpesa_account_number",
                    "mpesa_till_number",
                    "mpesa_phone_number",
                }
            ),
            "receipt_qr": bool(
                custom_fields
                & {
                    "enable_receipt_qr",
                    "receipt_qr_content",
                    "receipt_qr_website",
                }
            ),
            "return_notice": bool(
                custom_fields
                & {"show_return_notice_on_receipt", "return_notice_text"}
            ),
            "maintainer": bool(
                custom_fields
                & {"show_maintainer_on_receipt", "maintainer_phone"}
            ),
        },
        "pos_setting_groups": groups,
        "pos_settings_flags": pos_settings_as_dict(pos),
        "pos_enabled_count": enabled_count,
        "pos_toggle_count": toggle_count,
        "tax_percent_value": f"{pos.tax_percent:.0f}",
        "delivery_amount_value": f"{pos.delivery_amount:.0f}",
        "receipt_paper_width": paper_width,
        "receipt_font_size": font["size"],
        "receipt_font_weight": font["weight"],
        "receipt_font_size_px_80": font["size_px_80"],
        "receipt_font_size_px_58": font["size_px_58"],
        "receipt_font_weight_css": font["weight_css"],
        "receipt_font_size_choices": (
            ("small", "Small"),
            ("medium", "Medium"),
            ("large", "Large"),
            ("xlarge", "Extra large"),
        ),
        "receipt_font_weight_choices": (
            ("regular", "Regular"),
            ("medium", "Medium"),
            ("bold", "Bold"),
            ("extrabold", "Extra bold"),
        ),
        "receipt_format_sale": pos.receipt_format_sale or "SAL",
        "receipt_format_credit": pos.receipt_format_credit or "CRD",
        "receipt_format_quotation": pos.receipt_format_quotation or "QTN",
        "receipt_format_trade_out": getattr(pos, "receipt_format_trade_out", None)
        or "T",
        "receipt_format_trade_in": getattr(pos, "receipt_format_trade_in", None)
        or "TI",
        "receipt_format_gift": getattr(pos, "receipt_format_gift", None)
        or "GF",
        "receipt_format_previews": {
            "sale": preview_receipt_number(kind="sale", settings_row=pos),
            "credit": preview_receipt_number(kind="credit", settings_row=pos),
            "quotation": preview_receipt_number(kind="quotation", settings_row=pos),
            "trade_out": preview_receipt_number(kind="trade_out", settings_row=pos),
            "trade_in": preview_receipt_number(kind="trade_in", settings_row=pos),
            "gift": preview_receipt_number(kind="gift", settings_row=pos),
        },
        "mpesa_collection_type": pos.mpesa_collection_type or "",
        "mpesa_business_number": pos.mpesa_business_number or "",
        "mpesa_account_number": pos.mpesa_account_number or "",
        "mpesa_till_number": pos.mpesa_till_number or "",
        "mpesa_phone_number": getattr(pos, "mpesa_phone_number", "") or "",
        "mpesa_payment_details": pos.mpesa_payment_details(),
        "enable_receipt_qr": bool(pos.enable_receipt_qr),
        "receipt_qr_content": pos.receipt_qr_content or "website",
        "receipt_qr_website": pos.receipt_qr_website or "",
        "receipt_qr_content_choices": (
            ("website", "Company website"),
            ("receipt_details", "Receipt details"),
        ),
        "receipt_phone_number": (getattr(shop, "receipt_phone_number", None) or ""),
        "company_phone_number": (company.phone_number or "").strip(),
        "show_return_notice_on_receipt": bool(
            getattr(pos, "show_return_notice_on_receipt", True)
        ),
        "return_notice_text": (
            (getattr(pos, "return_notice_text", "") or "").strip()
            or "Goods once bought cannot be returned"
        ),
        "show_maintainer_on_receipt": bool(
            getattr(pos, "show_maintainer_on_receipt", False)
        ),
        "maintainer_phone": getattr(pos, "maintainer_phone", "") or "",
        "receipt_preview": {
            "logo_url": "",
            "shop_name": shop.name,
            "shop_location": shop.location or company.location or "",
            "shop_phone": receipt_phone_for_shop(shop),
            "shop_branch": "",
            "receipt_number": preview_receipt_number(kind="sale", settings_row=pos),
            "kind": "Sale",
            "doc_type": "sale",
            "document_title": "Receipt",
            "doc_number_label": "No.",
            "party_label": "Customer",
            "authorised_label": "Served by",
            "date": "07 Aug 2026 · 09:15",
            "client": "JANE WAMBUI",
            "party_phone_full": "+254 712 555 010",
            "party_phone": client_phone_for_receipt(
                "+254 712 555 010",
                show_full=bool(getattr(pos, "show_client_phone_on_receipt", True)),
            ),
            "party_phone_print": client_phone_for_receipt(
                "+254 712 555 010",
                show_full=bool(getattr(pos, "show_client_phone_on_receipt", True)),
            ),
            "show_client_phone": bool(
                getattr(pos, "show_client_phone_on_receipt", True)
            ),
            "cashier": "Jane Wambui",
            "status": "",
            "lines": (
                {
                    "name": "HDMI Cable 2M",
                    "detail": "",
                    "qty": 1,
                    "price": "850",
                    "total": "850",
                    "serials": (),
                },
                {
                    "name": "USB-C Hub",
                    "detail": "",
                    "qty": 2,
                    "price": "1,200",
                    "total": "2,400",
                    "serials": (),
                },
                {
                    "name": "Mouse Pad XL",
                    "detail": "",
                    "qty": 1,
                    "price": "450",
                    "total": "450",
                    "serials": (),
                },
            ),
            "cancelled": False,
            "subtotal": _money(preview_subtotal),
            "tax_percent": f"{preview_tax_percent:.0f}",
            "tax_amount": _money(preview_tax),
            "show_tax": bool(pos.enable_tax and preview_tax_percent > 0),
            "total": _money(preview_total),
            "payment": receipt_accepted_payment_methods_label(pos),
            "payment_method_label": "M-Pesa",
            "payment_split": [],
            "amount_paid": _money(preview_total),
            "show_amount_paid": True,
            "balance_due": "",
            "payment_reference": "",
            "payment_details": (
                pos.mpesa_payment_details()
                if pos.enable_receipt_payment_methods
                else {"type": "", "label": "", "lines": []}
            ),
            "footer": "Thank you for shopping with us",
            "return_notice": receipt_return_notice_line(pos),
            "maintainer": receipt_maintainer_line(pos),
        },
    }


def _cashier_shop_settings_redirect(request, profile):
    """Shop cashiers only have Cashier settings — never the shop settings pages."""
    from employees.models import EmployeeRole

    if profile is not None and getattr(profile, "role", None) == EmployeeRole.SHOP_CASHIER:
        messages.info(
            request, "Shop cashiers manage their options under Cashier settings."
        )
        return redirect("employees:role_shop_cashier_settings")
    return None


@shop_floor_required
@require_http_methods(["GET"])
def my_shop_settings(request, shop_id):
    """Shop settings hub: theme, POS, and receipt overrides for this shop."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        return denied
    denied = _cashier_shop_settings_redirect(request, profile)
    if denied:
        return denied
    denied = _require_my_shop_permission(
        request, profile, "shop_settings", portal_ok=True
    )
    if denied:
        return denied

    shops = _shops_for_floor(profile, shop)
    shop_row = get_shop_pos_settings(shop)
    shop_theme_value = (getattr(shop, "theme", None) or "").strip()
    return render(
        request,
        "shops/shop_settings.html",
        {
            **_shop_floor_chrome(
                shop, profile, shops, active="settings", request=request
            ),
            "meta": {
                "title": f"Shop settings — {shop.name}",
                "headline": "Shop settings",
                "summary": (
                    f"Override company theme, POS, and receipt defaults for {shop.name}, "
                    "or leave them unset to use the company defaults."
                ),
                "icon": "settings",
            },
            "shop_theme_override": bool(shop_theme_value),
            "shop_pos_override": shop_row.override_pos,
            "shop_receipt_override": shop_row.override_receipt,
            "shop_messages_override": shop_row.override_messages,
            "shop_settings_theme_url": reverse(
                "employees:my_shop_settings_theme", kwargs={"shop_id": shop.pk}
            ),
            "shop_settings_pos_url": reverse(
                "employees:my_shop_settings_pos", kwargs={"shop_id": shop.pk}
            ),
            "shop_settings_receipt_url": reverse(
                "employees:my_shop_settings_receipt", kwargs={"shop_id": shop.pk}
            ),
            "shop_settings_messages_url": reverse(
                "employees:my_shop_settings_messages", kwargs={"shop_id": shop.pk}
            ),
        },
    )


@shop_floor_required
@require_http_methods(["GET", "POST"])
def my_shop_settings_theme(request, shop_id):
    """Per-shop brand theme (blank uses the company theme)."""
    from .themes import COMPANY_THEME_BY_SLUG, shop_theme_options

    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        return denied
    denied = _cashier_shop_settings_redirect(request, profile)
    if denied:
        return denied
    denied = _require_my_shop_permission(
        request, profile, "shop_settings", portal_ok=True
    )
    if denied:
        return denied

    wants_json = _shop_settings_wants_json(request)
    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action != "set_shop_theme":
            return _shop_settings_error(request, "Unknown action.")
        try:
            result = set_shop_theme(
                shop=shop,
                theme=request.POST.get("theme") or "",
            )
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            return _shop_settings_error(request, message)
        if wants_json:
            return JsonResponse({"ok": True, **result})
        messages.success(request, "Shop theme updated.")
        return redirect(request.path)

    shops = _shops_for_floor(profile, shop)
    company_theme = get_company_theme()
    shop_theme_value = (getattr(shop, "theme", None) or "").strip()
    themes = shop_theme_options(
        selected=shop_theme_value,
        company_theme=company_theme,
    )
    effective = get_theme_for_shop(shop)
    active_theme = COMPANY_THEME_BY_SLUG.get(effective) or themes[0]
    return render(
        request,
        "shops/shop_settings_theme.html",
        {
            **_shop_floor_chrome(
                shop, profile, shops, active="settings_theme", request=request
            ),
            "meta": {
                "title": f"Shop themes — {shop.name}",
                "headline": "Shop themes",
                "summary": f"Brand palette for {shop.name}",
                "icon": "palette",
            },
            "shop_themes": themes,
            "shop_theme_value": shop_theme_value,
            "using_company_theme": not bool(shop_theme_value),
            "company_theme_slug": company_theme,
            "active_theme": active_theme,
            "effective_theme_slug": effective,
        },
    )


@shop_floor_required
@require_http_methods(["GET", "POST"])
def my_shop_settings_pos(request, shop_id):
    """Per-shop POS settings (overrides company defaults when enabled)."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        return denied
    denied = _cashier_shop_settings_redirect(request, profile)
    if denied:
        return denied
    denied = _require_my_shop_permission(
        request, profile, "shop_settings", portal_ok=True
    )
    if denied:
        return denied

    if request.method == "POST":
        return _handle_shop_settings_post(request, shop, section="pos")

    shops = _shops_for_floor(profile, shop)
    shop_row = get_shop_pos_settings(shop)
    context = {
        **_shop_floor_chrome(
            shop, profile, shops, active="settings_pos", request=request
        ),
        "meta": {
            "title": f"Shop POS — {shop.name}",
            "headline": "Shop POS settings",
            "summary": f"Checkout options for {shop.name}",
            "icon": "monitor-smartphone",
        },
        "shop_settings_section": "pos",
        "shop_override_enabled": bool(shop_row.override_pos),
        "using_company_defaults": not bool(shop_row.override_pos),
        **_shop_pos_settings_page_context(shop, setting_groups=SHOP_POS_SETTING_GROUPS),
    }
    return render(request, "shops/shop_settings_pos.html", context)


@shop_floor_required
@require_http_methods(["GET", "POST"])
def my_shop_settings_receipt(request, shop_id):
    """Per-shop receipt settings (overrides company defaults when enabled)."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        return denied
    denied = _cashier_shop_settings_redirect(request, profile)
    if denied:
        return denied
    denied = _require_my_shop_permission(
        request, profile, "shop_settings", portal_ok=True
    )
    if denied:
        return denied

    if request.method == "POST":
        return _handle_shop_settings_post(request, shop, section="receipt")

    shops = _shops_for_floor(profile, shop)
    shop_row = get_shop_pos_settings(shop)
    context = {
        **_shop_floor_chrome(
            shop, profile, shops, active="settings_receipt", request=request
        ),
        "meta": {
            "title": f"Shop receipt — {shop.name}",
            "headline": "Shop receipt settings",
            "summary": f"Print and receipt look for {shop.name}",
            "icon": "receipt",
        },
        "shop_settings_section": "receipt",
        "shop_override_enabled": bool(shop_row.override_receipt),
        "using_company_defaults": not bool(shop_row.override_receipt),
        "print_agent_token": shop.print_agent_token or "",
        "print_agent_poll_url": request.build_absolute_uri(
            reverse("employees:print_agent_poll", kwargs={"shop_id": shop.pk})
        ),
        "print_agent_setup_url": (
            request.build_absolute_uri(
                reverse(
                    "employees:print_agent_setup",
                    kwargs={"shop_id": shop.pk, "key": agent_setup_key(shop)},
                )
            )
            if shop.print_agent_token
            else ""
        ),
        **_shop_pos_settings_page_context(
            shop, setting_groups=SHOP_RECEIPT_SETTING_GROUPS
        ),
    }
    qr = receipt_qr_for_settings(
        context["pos_settings"], preview=context["receipt_preview"]
    )
    context["receipt_qr"] = qr
    context["receipt_preview"]["qr"] = qr
    company = get_company_profile()
    logo_url = ""
    try:
        if company.logo:
            logo_url = company.logo.url
    except (ValueError, AttributeError):
        logo_url = ""
    context["receipt_preview"]["logo_url"] = logo_url
    preview_lines = []
    for line in context["receipt_preview"]["lines"]:
        preview_lines.append(
            {
                "name": line["name"],
                "detail": line.get("detail") or "",
                "qty": line["qty"],
                "price": line["price"],
                "total": line["total"],
                "serials": list(line.get("serials") or []),
                "serials_extra": int(line.get("serials_extra") or 0),
            }
        )
    from shops.services import get_company_display_name

    base_sample_ticket = {
        "mark": get_company_display_name(),
        "shop_name": context["receipt_preview"]["shop_name"],
        "shop_location": context["receipt_preview"]["shop_location"],
        "shop_phone": context["receipt_preview"]["shop_phone"],
        "shop_branch": context["receipt_preview"].get("shop_branch") or "",
        "logo_url": logo_url,
        "receipt_number": context["receipt_preview"]["receipt_number"],
        "kind": context["receipt_preview"]["kind"],
        "doc_type": context["receipt_preview"].get("doc_type") or "sale",
        "document_title": context["receipt_preview"].get("document_title")
        or "Receipt",
        "doc_number_label": context["receipt_preview"].get("doc_number_label")
        or "No.",
        "party_label": context["receipt_preview"].get("party_label") or "Customer",
        "authorised_label": context["receipt_preview"].get("authorised_label")
        or "Served by",
        "date": context["receipt_preview"]["date"],
        "client": context["receipt_preview"]["client"],
        "party_phone": context["receipt_preview"].get("party_phone_full")
        or context["receipt_preview"].get("party_phone")
        or "",
        "party_phone_full": context["receipt_preview"].get("party_phone_full")
        or context["receipt_preview"].get("party_phone")
        or "",
        "party_phone_print": context["receipt_preview"].get("party_phone_full")
        or context["receipt_preview"].get("party_phone")
        or "",
        "show_client_phone": bool(
            context["receipt_preview"].get("show_client_phone", True)
        ),
        "cashier": context["receipt_preview"]["cashier"],
        "status": context["receipt_preview"].get("status") or "",
        "lines": preview_lines,
        "cancelled": False,
        "subtotal": context["receipt_preview"]["subtotal"],
        "tax_percent": context["receipt_preview"]["tax_percent"],
        "tax_amount": context["receipt_preview"]["tax_amount"],
        "show_tax": context["receipt_preview"]["show_tax"],
        "total": context["receipt_preview"]["total"],
        "payment": context["receipt_preview"]["payment"],
        "payment_method_label": context["receipt_preview"].get(
            "payment_method_label"
        )
        or "",
        "payment_split": list(context["receipt_preview"].get("payment_split") or []),
        "amount_paid": context["receipt_preview"].get("amount_paid") or "",
        "show_amount_paid": bool(
            context["receipt_preview"].get("show_amount_paid")
        ),
        "balance_due": context["receipt_preview"].get("balance_due") or "",
        "payment_reference": context["receipt_preview"].get("payment_reference")
        or "",
        "payment_details": context["receipt_preview"]["payment_details"],
        "footer": context["receipt_preview"]["footer"],
        "return_notice": context["receipt_preview"].get("return_notice") or "",
        "maintainer": context["receipt_preview"].get("maintainer") or "",
        "qr": qr,
    }
    copy_previews = []
    for copy in receipt_print_copies(context["pos_settings"]):
        preview = apply_receipt_copy(
            base_sample_ticket,
            copy["role"],
            settings_row=context["pos_settings"],
        )
        if not copy["include_qr"]:
            preview["qr"] = {
                "ready": False,
                "image_data_url": "",
                "label": "",
                "payload": "",
            }
        else:
            preview["qr"] = qr
        copy_previews.append(
            {
                "role": copy["role"],
                "field": copy["field"],
                "label": copy["label"],
                "banner": copy["banner"],
                "enabled": copy["enabled"],
                "preview": preview,
            }
        )
    context["receipt_copy_previews"] = copy_previews
    context["receipt_copies_enabled_count"] = sum(
        1 for copy in copy_previews if copy["enabled"]
    )
    font = receipt_font_style(context["pos_settings"])
    context["receipt_sample"] = {
        "ticket": base_sample_ticket,
        "copies": [
            {
                "role": copy["role"],
                "label": copy["label"],
                "banner": copy["banner"],
                "enabled": copy["enabled"],
                "ticket": copy["preview"],
                "qr": copy["preview"].get("qr") or {},
            }
            for copy in copy_previews
        ],
        "qr": qr,
        "paper_width": context["receipt_paper_width"],
        "font": {
            "size": font["size"],
            "weight": font["weight"],
            "size_px_80": font["size_px_80"],
            "size_px_58": font["size_px_58"],
            "weight_css": font["weight_css"],
        },
        "receipt_paper_width": context["receipt_paper_width"],
        "receipt_font": font,
    }
    return render(request, "shops/shop_settings_receipt.html", context)


@shop_floor_required
@require_http_methods(["GET", "POST"])
def my_shop_settings_messages(request, shop_id):
    """Per-shop auto messages (overrides company message drafts when enabled)."""
    profile, shop, denied = _require_active_shop_session(request, shop_id)
    if denied:
        return denied
    denied = _cashier_shop_settings_redirect(request, profile)
    if denied:
        return denied
    denied = _require_my_shop_permission(
        request, profile, "shop_settings", portal_ok=True
    )
    if denied:
        return denied

    from communications.automations import (
        save_triggered_message,
        staff_recipient_choices,
        triggered_message_as_dict,
    )
    from communications.constants import (
        MESSAGE_STATUS_CHOICES,
        TRIGGER_CHANNEL_CHOICES,
        TRIGGER_DELAY_UNITS,
        TRIGGER_MESSAGE_CHOICES,
        TRIGGER_MESSAGE_GROUPS,
        TRIGGER_MESSAGE_PLACEHOLDERS,
    )
    from communications.models import TriggeredMessage

    shop_row = get_shop_pos_settings(shop)

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action == "set_shop_override":
            return _handle_shop_settings_post(request, shop, section="messages")
        if not shop_row.override_messages:
            return _shop_settings_error(
                request, "Turn on custom shop messages before editing."
            )
        try:
            if action == "save_draft":
                save_triggered_message(request.POST, shop=shop)
                messages.success(request, "Message saved.")
            elif action == "set_status":
                draft = TriggeredMessage.objects.filter(
                    pk=request.POST.get("draft_id"), shop=shop
                ).first()
                if draft is None:
                    raise ValidationError("Message not found.")
                draft.status = request.POST.get("status") or draft.status
                if draft.status not in {
                    value for value, _ in MESSAGE_STATUS_CHOICES
                }:
                    raise ValidationError("Unknown status.")
                draft.save(update_fields=["status", "updated_at"])
                messages.success(request, "Message updated.")
            elif action == "delete_draft":
                TriggeredMessage.objects.filter(
                    pk=request.POST.get("draft_id"), shop=shop
                ).delete()
                messages.success(request, "Message deleted.")
            else:
                return _shop_settings_error(request, "Unknown action.")
        except ValidationError as exc:
            return _shop_settings_error(
                request,
                "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc),
            )
        return redirect(request.path)

    shops = _shops_for_floor(profile, shop)
    edit_id = (request.GET.get("edit") or "").strip()
    editing = (
        TriggeredMessage.objects.filter(pk=edit_id, shop=shop).first()
        if edit_id.isdigit()
        else None
    )
    comms = get_communications_settings()
    context = {
        **_shop_floor_chrome(
            shop, profile, shops, active="settings_messages", request=request
        ),
        "meta": {
            "title": f"Shop messages — {shop.name}",
            "headline": "Shop messages",
            "summary": (
                f"Automatic customer messages for {shop.name}."
            ),
            "icon": "message-square-text",
        },
        "shop_settings_section": "messages",
        "shop_override_enabled": bool(shop_row.override_messages),
        "using_company_defaults": not bool(shop_row.override_messages),
        "drafts": [
            triggered_message_as_dict(row)
            for row in TriggeredMessage.objects.filter(shop=shop).prefetch_related(
                "recipients"
            )
        ],
        "company_drafts": [
            triggered_message_as_dict(row)
            for row in TriggeredMessage.objects.filter(
                shop__isnull=True
            ).prefetch_related("recipients")
        ],
        "editing": triggered_message_as_dict(editing) if editing else None,
        "recipient_user_choices": staff_recipient_choices(),
        "trigger_choices": TRIGGER_MESSAGE_CHOICES,
        "trigger_groups": TRIGGER_MESSAGE_GROUPS,
        "status_choices": MESSAGE_STATUS_CHOICES,
        "channel_choices": TRIGGER_CHANNEL_CHOICES,
        "delay_units": TRIGGER_DELAY_UNITS,
        "placeholders": TRIGGER_MESSAGE_PLACEHOLDERS,
        "automations_ready": bool(
            comms.enable_automations
            and (
                comms.has_twilio_credentials()
                or (comms.enable_sms and comms.has_sms_credentials())
            )
        ),
        "composer_cancel_url": request.path,
        "composer_sample_shop": shop.name,
    }
    return render(request, "shops/shop_settings_messages.html", context)
