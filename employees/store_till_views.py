"""Store till pages — open/close sessions + drawings for the store managers.

Company Store Manager works the central store till (``shop=None``); the
Shop Store Manager works one till per allocated shop through the role
``store-till`` picker/page. Till activity replays the scope's stock
movements and store-till drawings inside the session window — see
``shops.store_till_services``.
"""

from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from employees.access import (
    active_employee_required,
    get_profile_for_request,
    role_from_url_segment,
    role_home_url_name,
    role_required,
    role_url_segment,
)
from employees.models import EmployeeRole
from employees.module_permissions import (
    employee_may,
    require_module_permission,
)
from employees.workspace import (
    _store_till_actions,
    sidebar_for_role_dashboard,
    sidebar_for_store_stock,
    sidebar_for_store_till,
)
from shops.store_till_services import (
    close_store_till,
    get_last_closed_store_till,
    get_open_store_till,
    list_store_till_sessions,
    open_store_till,
    register_store_till_drawing,
    store_till_channels,
    store_till_report,
    store_till_scope_label,
    store_till_stale_open,
)

_CHANNEL_FIELDS = ("cash_amount", "mpesa_amount", "card_amount", "till_amount")


def _balance_form_data(post) -> dict:
    return {
        **{
            field: (post.get(field) or "").strip()
            for field in _CHANNEL_FIELDS
        },
        "login_code": (post.get("login_code") or "").strip(),
    }


def _drawing_form_data(post) -> dict:
    return {
        **{
            field: (post.get(field) or "").strip()
            for field in _CHANNEL_FIELDS
        },
        "note": (post.get("note") or "").strip(),
        "login_code": (post.get("login_code") or "").strip(),
        "drawer_login_code": (post.get("drawer_login_code") or "").strip(),
    }


def _validation_errors(exc) -> list:
    return getattr(exc, "messages", [str(exc)])


def _till_meta(shop) -> dict:
    scope = store_till_scope_label(shop)
    return {
        "title": f"Store Till — {scope}",
        "headline": "Store till",
        "summary": (
            f"{scope}: open the till, record drawings, then close with a "
            "counted balance. Stock in / out and trade values replay from "
            "the stock ledgers for the till's window."
        ),
        "icon": "landmark",
    }


def _resolve_report_session(request, shop, open_session):
    """Session whose report renders — the ?session= pick, the open till,
    else the last closed one."""
    raw = (request.GET.get("session") or "").strip()
    if raw:
        from shops.models import StoreTillSession

        try:
            picked = (
                StoreTillSession.objects.filter(
                    pk=int(raw), shop=shop
                )
                .select_related("opened_by__user", "closed_by__user")
                .first()
            )
        except (TypeError, ValueError):
            picked = None
        if picked is not None:
            return picked
        messages.error(request, "That store till session was not found.")
    if open_session is not None:
        return open_session
    return get_last_closed_store_till(shop)


def _render_store_till_page(request, profile, *, shop):
    """Shared till page — works for the central till (shop=None) and shop tills."""
    is_central = shop is None
    form_errors = []
    drawing_errors = []
    form_data = {field: "" for field in _CHANNEL_FIELDS}
    form_data["login_code"] = ""
    drawing_data = _drawing_form_data({})
    can_record_drawing = profile is None or employee_may(
        profile, "my-shop", "register_expense"
    )

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip().lower()
        if action == "drawing":
            drawing_data = _drawing_form_data(request.POST)
            denied = require_module_permission(
                request, profile, "my-shop", "register_expense"
            )
            if denied is not None:
                return denied
            try:
                result = register_store_till_drawing(
                    shop=shop, payload=drawing_data
                )
            except ValidationError as exc:
                drawing_errors = _validation_errors(exc)
            else:
                messages.success(request, result["message"])
                return redirect(request.path)
        else:
            form_data = _balance_form_data(request.POST)
            denied = require_module_permission(
                request, profile, "my-shop", "open_close"
            )
            if denied is not None:
                return denied
            try:
                result = (
                    close_store_till(shop=shop, payload=form_data)
                    if get_open_store_till(shop) is not None
                    else open_store_till(shop=shop, payload=form_data)
                )
            except ValidationError as exc:
                form_errors = _validation_errors(exc)
            else:
                messages.success(request, result["message"])
                return redirect(request.path)

    open_session = get_open_store_till(shop)
    is_open = open_session is not None
    stale_open = store_till_stale_open(open_session)
    report_session = _resolve_report_session(request, shop, open_session)
    report = store_till_report(report_session) if report_session else {}
    last_closed = (
        get_last_closed_store_till(shop) if not is_open else None
    )
    back_url = ""
    requested_back = (request.GET.get("back") or "").strip()
    if requested_back:
        from django.utils.http import url_has_allowed_host_and_scheme

        if url_has_allowed_host_and_scheme(
            requested_back, allowed_hosts={request.get_host()}
        ):
            back_url = requested_back
    history = []
    for session in list_store_till_sessions(shop, limit=100):
        history.append(
            {
                "pk": session.pk,
                "is_viewing": (
                    report_session is not None
                    and session.pk == report_session.pk
                ),
                "opened_at": session.opened_at,
                "opened_by": session.opened_by,
                "closed_at": session.closed_at,
                "closed_by": session.closed_by,
                "opening_total": sum(
                    (
                        session.opening_cash or 0,
                        session.opening_mpesa or 0,
                        session.opening_card or 0,
                        session.opening_till or 0,
                    )
                ),
                "closing_total": (
                    sum(
                        (
                            session.closing_cash or 0,
                            session.closing_mpesa or 0,
                            session.closing_card or 0,
                            session.closing_till or 0,
                        )
                    )
                    if session.closed_at
                    else None
                ),
            }
        )
    ledger_tabs = (
        ("in", report.get("stock_in_rows")),
        ("out", report.get("stock_out_rows")),
        ("trades", report.get("trade_rows")),
        ("transfers", report.get("transfer_rows")),
        ("drawings", report.get("drawing_rows")),
        ("requisitions", report.get("requisition_rows")),
    )
    active_tab = next(
        (key for key, rows in ledger_tabs if rows),
        "sessions" if history else "in",
    )
    if is_central:
        sidebar = sidebar_for_store_stock(
            profile.role, profile=profile, active="till"
        )
        # Keep the store-stock nav; the till forms live in popups now.
        sidebar["primary"].extend(
            _store_till_actions(
                is_open=is_open, can_record_drawing=can_record_drawing
            )
        )
    else:
        sidebar = sidebar_for_store_till(
            profile.role,
            profile=profile,
            is_open=is_open,
            can_record_drawing=can_record_drawing,
        )
    return render(
        request,
        "employees/store_till.html",
        {
            "profile": profile,
            "shop": shop,
            "scope_label": store_till_scope_label(shop),
            "is_central": is_central,
            "open_session": open_session,
            "is_open": is_open,
            "stale_open": stale_open,
            "report_session": report_session,
            "report": report,
            "summary": report.get("summary", {}),
            "last_closed": last_closed,
            "history": history,
            "balance_channels": store_till_channels(shop),
            "can_record_drawing": can_record_drawing,
            "form_data": form_data,
            "form_errors": form_errors,
            "drawing_data": drawing_data,
            "drawing_errors": drawing_errors,
            "back_url": back_url,
            "active_tab": active_tab,
            "meta": _till_meta(shop),
            "page_sidebar": sidebar,
        },
    )


@role_required(EmployeeRole.COMPANY_STORE_MANAGER)
@require_http_methods(["GET", "POST"])
def company_store_till(request):
    """Central store till — one till for the whole company store."""
    profile = get_profile_for_request(request)
    denied = require_module_permission(
        request, profile, "my-shop", "open_close"
    )
    if denied is not None:
        return denied
    return _render_store_till_page(request, profile, shop=None)


def _store_till_role(request, role_segment):
    """Validate the role URL segment and return (profile, role) or a redirect."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")
    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return profile, role_segment, redirect(
            "employees:role_store_till", role_segment=expected
        )
    return profile, role_segment, None


@active_employee_required
@require_http_methods(["GET", "POST"])
def role_store_till(request, role_segment):
    """Shop store till — single allocated shop renders the till page,
    several render a per-shop picker."""
    profile, segment, denied = _store_till_role(request, role_segment)
    if denied is not None:
        return denied
    role = role_from_url_segment(segment)
    if role == EmployeeRole.COMPANY_STORE_MANAGER:
        return redirect("employees:store_till")
    if role != EmployeeRole.SHOP_STORE_MANAGER:
        messages.error(
            request,
            "Store tills are for store managers.",
            extra_tags="unauthorized",
        )
        return redirect(role_home_url_name(profile.role))
    denied = require_module_permission(
        request, profile, "my-shop", "open_close"
    )
    if denied is not None:
        return denied

    from items.services import actionable_shops_for_profile

    shops = actionable_shops_for_profile(profile)
    if len(shops) == 1:
        return _render_store_till_page(request, profile, shop=shops[0])

    till_rows = []
    for shop in shops:
        open_session = get_open_store_till(shop)
        is_open = open_session is not None
        summary = (
            store_till_report(open_session).get("summary", {})
            if is_open
            else {}
        )
        till_rows.append(
            {
                "shop": shop,
                "is_open": is_open,
                "stale_open": store_till_stale_open(open_session),
                "open_session": open_session,
                "summary": summary,
                "last_closed": (
                    get_last_closed_store_till(shop) if not is_open else None
                ),
                "balance_channels": store_till_channels(shop),
                "till_url": reverse(
                    "employees:role_store_till_shop",
                    kwargs={
                        "role_segment": segment,
                        "shop_id": shop.pk,
                    },
                ),
                "action_label": (
                    "Close till" if is_open else "Open till"
                ),
                "action_icon": "door-closed" if is_open else "door-open",
            }
        )
    return render(
        request,
        "employees/store_till_shops.html",
        {
            "profile": profile,
            "till_rows": till_rows,
            "role_label": "Shop Store Manager",
            "meta": {
                "title": "Store till",
                "headline": "Store till",
                "summary": (
                    "Pick a shop, then open or close its store till."
                ),
                "icon": "landmark",
            },
            "page_sidebar": sidebar_for_role_dashboard(
                profile.role, profile=profile, active_slug="store-till"
            ),
        },
    )


@active_employee_required
@require_http_methods(["GET", "POST"])
def role_store_till_shop(request, role_segment, shop_id):
    """Per-shop store till page for the Shop Store Manager."""
    profile, segment, denied = _store_till_role(request, role_segment)
    if denied is not None:
        return denied
    if role_from_url_segment(segment) != EmployeeRole.SHOP_STORE_MANAGER:
        messages.error(
            request,
            "Store tills are for store managers.",
            extra_tags="unauthorized",
        )
        return redirect(role_home_url_name(profile.role))
    denied = require_module_permission(
        request, profile, "my-shop", "open_close"
    )
    if denied is not None:
        return denied

    from items.services import actionable_shops_for_profile
    from shops.models import Shop

    actionable = {
        shop.pk for shop in actionable_shops_for_profile(profile)
    }
    shop = Shop.objects.filter(
        pk=shop_id, is_hidden=False, is_suspended=False
    ).first()
    if shop is None or shop.pk not in actionable:
        messages.error(
            request, "You do not have access to that shop's store till."
        )
        return redirect(
            "employees:role_store_till", role_segment=segment
        )
    return _render_store_till_page(request, profile, shop=shop)
