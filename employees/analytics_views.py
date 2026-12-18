"""Analytics workspace module views."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.http import HttpResponseNotAllowed
from django.views.decorators.http import (
    require_GET,
    require_http_methods,
    require_POST,
)

from .access import (
    active_employee_required,
    get_profile_for_request,
    role_from_url_segment,
    role_url_segment,
)
from .analytics_services import (
    ANALYTICS_DASHBOARD_SECTION_SLUGS,
    ANALYTICS_RECEIPT_KINDS,
    _date_filter_context,
    analytics_receipt_kind_options,
    apply_account_payment,
    apply_credit_receipt_payment,
    apply_supplier_receipt_payment,
    build_analytics_page,
    build_analytics_receipts_list,
    build_client_credit_account,
    build_client_tradings_page,
    build_client_transactions,
    build_confirm_receipts_page,
    build_confirm_receipts_print_document,
    build_confirm_receipts_rows,
    confirm_receipts_report_pdf_response,
    build_credit_clients_page,
    build_credit_report_page,
    build_item_report_page,
    build_item_suppliers_page,
    build_shelf_item_suppliers_page,
    build_receipts_print_document,
    build_return_receipts_audits,
    build_return_receipts_page,
    build_supplier_account,
    build_trade_out_detail,
    client_credit_account_url,
    client_credit_pdf_response,
    client_transactions_pdf_response,
    get_analytics_receipt_kind,
    get_analytics_section,
    receipts_report_pdf_response,
    update_client_credit_follow_up_date,
)
from shops.credit_audit import client_credit_audit_url
from .workspace import (
    get_dashboard_module,
    sidebar_for_analytics,
    sidebar_for_analytics_section,
    sidebar_for_client_credit_account,
    sidebar_for_credits,
    sidebar_for_role_dashboard,
    sidebar_for_stock,
    sidebar_for_suppliers,
)
from shops.daraja_stk import stk_ready as daraja_stk_ready
from shops.daraja_stk import sync_callback_base_from_request
from shops.services import get_daraja_settings


def _client_credit_nav(profile, client_id):
    from django.urls import reverse

    from shops.credit_audit import client_credit_audit_url

    segment = role_url_segment(profile.role)
    kwargs = {"role_segment": segment, "client_id": client_id}
    return {
        "account_href": reverse("employees:analytics_client_credit", kwargs=kwargs),
        "audit_href": client_credit_audit_url(profile.role, client_id),
    }


def _client_credit_sidebar(profile, *, client_name, client_id, active):
    nav = _client_credit_nav(profile, client_id)
    return sidebar_for_client_credit_account(
        profile.role,
        client_name=client_name,
        account_href=nav["account_href"],
        audit_href=nav["audit_href"],
        profile=profile,
        active=active,
    )


def _is_cashier(profile):
    from .models import EmployeeRole

    return getattr(profile, "role", None) == EmployeeRole.SHOP_CASHIER


def _analytics_meta(section):
    return {
        "title": f"{section['label']} · Analytics",
        "headline": section["label"],
        "summary": section["summary"],
        "icon": section["icon"],
    }


def _pay_url_for(profile):
    from django.urls import reverse

    return reverse(
        "employees:analytics_account_pay",
        kwargs={"role_segment": role_url_segment(profile.role)},
    )


def _stk_urls_for(profile):
    from django.urls import reverse

    segment = role_url_segment(profile.role)
    status_template = reverse(
        "employees:analytics_account_pay_stk_status",
        kwargs={
            "role_segment": segment,
            "payment_id": "00000000-0000-0000-0000-000000000000",
        },
    ).replace("00000000-0000-0000-0000-000000000000", "__ID__")
    return {
        "stk_initiate_url": reverse(
            "employees:analytics_account_pay_stk",
            kwargs={"role_segment": segment},
        ),
        "stk_status_url_template": status_template,
    }


def _client_credit_follow_up_url(profile, client_id: int) -> str:
    from django.urls import reverse

    return reverse(
        "employees:analytics_client_credit_follow_up",
        kwargs={
            "role_segment": role_url_segment(profile.role),
            "client_id": int(client_id),
        },
    )


def _client_credit_acknowledge_url(profile, client_id: int) -> str:
    from django.urls import reverse

    return reverse(
        "employees:analytics_client_credit_acknowledge",
        kwargs={
            "role_segment": role_url_segment(profile.role),
            "client_id": int(client_id),
        },
    )


def _render_analytics(
    request, profile, *, section_slug="overview", page_override=None, meta_override=None
):
    from django.urls import reverse

    from .module_permissions import require_module_permission

    denied = require_module_permission(
        request, profile, "analytics", section_slug
    )
    if denied is not None:
        return denied

    section = get_analytics_section(section_slug)
    settings_mode = section["slug"] == "balances" and (
        request.GET.get("mode") or ""
    ).strip().lower() == "settings"
    if settings_mode:
        denied = require_module_permission(
            request, profile, "settings", "company-pos"
        )
        if denied is not None:
            return denied
    module = get_dashboard_module("analytics", profile.role) or {
        "slug": "analytics",
        "label": "Analytics",
        "icon": "bar-chart-3",
        "summary": section["summary"],
    }
    context = build_analytics_page(
        profile=profile, request=request, section_slug=section["slug"]
    )
    if page_override is not None:
        context["page"] = page_override
    balances_report_mode = section["slug"] == "balances" and (
        (context.get("balances_mode") or "") == "report"
    )
    if balances_report_mode:
        from .analytics_services import (
            balances_report_pdf_response,
            build_balances_report_document,
        )

        if (request.GET.get("estimate") or "").strip() == "1":
            document = build_balances_report_document(
                page=context.get("page") or {}, filters=context
            )
            return JsonResponse(
                {
                    "ok": True,
                    "paper": "a4",
                    "receipt_count": document["session_count"],
                    "count_label": (
                        "session"
                        if document["session_count"] == 1
                        else "sessions"
                    ),
                    "a4_page_estimate": document["a4_page_estimate"],
                    "kind_label": "Cashiers report",
                    "period_label": document["period_label"],
                }
            )
        report_download = (request.GET.get("download") or "").strip().lower()
        if report_download in ("1", "pdf", "csv", "download", "print"):
            return balances_report_pdf_response(
                page=context.get("page") or {},
                filters=context,
                inline=report_download == "print",
            )
        paper = (request.GET.get("paper") or "").strip().lower()
        if paper == "50":
            paper = "58"
        if paper in ("a4", "80", "58"):
            from django.utils import timezone as _tz

            from shops.services import get_company_profile

            company = get_company_profile()
            document = build_balances_report_document(
                page=context.get("page") or {}, filters=context
            )
            return render(
                request,
                "employees/analytics_balances_report_print.html",
                {
                    "document": document,
                    "paper": paper,
                    "error": "",
                    "printed_at": _tz.localtime(),
                    "company_name": (
                        getattr(company, "name", None) or ""
                    ).strip()
                    or "MY-SHOP",
                    "a4_page_estimate": document["a4_page_estimate"],
                    "auto_print": (request.GET.get("auto") or "").strip()
                    == "1",
                },
            )
    download_mode = (request.GET.get("download") or "").strip().lower()
    if download_mode in (
        "1",
        "pdf",
        "csv",
        "download",
        "print",
    ):
        from .analytics_services import (
            credit_items_pdf_response,
            receipts_report_pdf_response,
            tradings_report_pdf_response,
        )

        responder = {
            "credits": credit_items_pdf_response,
            "tradings": tradings_report_pdf_response,
            "receipts": receipts_report_pdf_response,
        }.get(section["slug"])
        if responder is not None:
            kwargs = {
                "page": context.get("page") or {},
                "filters": context,
            }
            if section["slug"] == "receipts":
                kwargs["inline"] = download_mode == "print"
            return responder(**kwargs)
    meta = _analytics_meta(section)
    if meta_override:
        meta = {**meta, **meta_override}
    credit_report_href = ""
    credit_clients_href = ""
    item_report_href = ""
    stock_supply_href = ""
    if section["slug"] == "credits":
        credit_report_href = reverse(
            "employees:analytics_credit_report",
            kwargs={"role_segment": role_url_segment(profile.role)},
        )
        credit_clients_href = reverse(
            "employees:analytics_credit_clients",
            kwargs={"role_segment": role_url_segment(profile.role)},
        )
        if context.get("query"):
            credit_report_href = f"{credit_report_href}?{context['query']}"
            credit_clients_href = (
                f"{credit_clients_href}?{context['query']}"
            )
    elif section["slug"] == "items":
        from .workspace import analytics_item_report_url

        item_report_href = analytics_item_report_url(profile.role)
        if context.get("query"):
            item_report_href = f"{item_report_href}?{context['query']}"
    elif section["slug"] == "stock":
        from .workspace import analytics_section_url
        from .module_permissions import employee_may
        from shops.services import company_pos_analytics_section_visible

        if employee_may(profile, "analytics", "supply") and company_pos_analytics_section_visible(
            "supply"
        ):
            stock_supply_href = analytics_section_url(profile.role, "supply")
            if context.get("query"):
                stock_supply_href = f"{stock_supply_href}?{context['query']}"
    if section["slug"] == "expenses":
        from .workspace import expense_modal_context

        context.update(expense_modal_context(request, profile))
    from .analytics_services import hydrate_table_zrows

    hydrate_table_zrows(context.get("page"))
    if (context.get("page") or {}).get("walkin_credit_pay"):
        from .analytics_services import _pay_method_context

        context.update(_pay_method_context())
        context["stk_ready"] = daraja_stk_ready()
        context["stk_off_label"] = (
            get_daraja_settings().stk_not_ready_reason() or "STK off"
        )
        context.update(_stk_urls_for(profile))
    return render(
        request,
        (
            "employees/analytics_supply.html"
            if section["slug"] == "supply"
            else "employees/analytics_deliveries.html"
            if section["slug"] == "deliveries"
            else "employees/analytics_overview.html"
            if section["slug"] == "overview"
            else "employees/analytics.html"
        ),
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "google_maps_api_key": getattr(settings, "GOOGLE_MAPS_API_KEY", "") or "",
            "credit_report_href": credit_report_href,
            "credit_clients_href": credit_clients_href,
            "item_report_href": item_report_href,
            "stock_supply_href": stock_supply_href,
            "credit_audits_href": (
                reverse(
                    "employees:analytics_credit_audits",
                    kwargs={"role_segment": role_url_segment(profile.role)},
                )
                if section["slug"] == "credits"
                else ""
            ),
            "page_sidebar": (
                sidebar_for_suppliers(
                    profile.role,
                    profile=profile,
                    request=request,
                    view=request.GET.get("view") or "",
                )
                if section["slug"] == "suppliers"
                else sidebar_for_credits(profile.role, profile=profile)
                if section["slug"] == "credits"
                else sidebar_for_stock(
                    profile.role, profile=profile, active=section["slug"]
                )
                if section["slug"] in {"stock", "supply"}
                else (
                    sidebar_for_analytics_section(
                        profile.role,
                        active_view=section["slug"],
                        profile=profile,
                    )
                    if _is_cashier(profile)
                    else sidebar_for_role_dashboard(
                        profile.role,
                        profile=profile,
                        active_slug=section["slug"],
                        omit_dashboard_link=False,
                    )
                )
                if section["slug"] in ANALYTICS_DASHBOARD_SECTION_SLUGS
                else sidebar_for_analytics(
                    profile.role, active_view="overview", profile=profile
                )
                if section["slug"] == "overview"
                else sidebar_for_analytics_section(
                    profile.role,
                    active_view=(
                        "balances-report"
                        if balances_report_mode
                        else section["slug"]
                    ),
                    profile=profile,
                    settings_active=settings_mode,
                )
            ),
            **context,
        },
    )


def analytics_dashboard(request, profile, meta, module, page_sidebar=None):
    """Overview analytics page (/…/analytics/)."""
    from .models import EmployeeRole
    from .workspace import analytics_section_url

    # Store managers have no overview — open Items by default.
    if getattr(profile, "role", None) in (
        EmployeeRole.COMPANY_STORE_MANAGER,
        EmployeeRole.SHOP_STORE_MANAGER,
    ):
        return redirect(analytics_section_url(profile.role, "items"))
    return _render_analytics(request, profile, section_slug="overview")


def _balances_settings_post(request, profile):
    """POST /…/analytics/balances/ — company cashier settings toggles.

    The ?mode=settings panel on the Cashiers page edits the company POS rows
    that govern cashier sessions, so writes need settings/company-pos (not
    just analytics/balances) and the toggle fields are restricted to the
    ones the panel shows.
    """
    from django.contrib import messages

    from shops.services import (
        list_active_shops,
        pos_toggle_enabled,
        set_company_pos_setting,
        set_employee_session_timeout_minutes,
        set_shop_session_timeout_minutes,
        set_working_hours_enabled,
        stock_mode_of,
        update_shop_working_hours_from_post,
    )

    from .analytics_services import BALANCES_CASHIER_SETTING_FIELDS
    from .module_permissions import require_module_permission
    from .workspace import (
        cashier_day_report_section_key_from_field,
        cashier_default_day_report_status,
        cashier_default_pref,
        cashier_sell_key_from_field,
        cashier_sidebar_key_from_field,
        day_report_status_mode_from_field,
        day_report_status_pref_field,
        set_cashier_default_day_report_status,
        set_cashier_default_pref,
    )

    wants_json = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.headers.get("Accept") or "")
    )
    denied = require_module_permission(
        request, profile, "analytics", "balances", as_json=wants_json
    )
    if denied is not None:
        return denied
    denied = require_module_permission(
        request, profile, "settings", "company-pos", as_json=wants_json
    )
    if denied is not None:
        return denied

    back_href = f"{request.path}?mode=settings"

    def _fail(message, status=400):
        if wants_json:
            return JsonResponse({"ok": False, "error": message}, status=status)
        messages.error(request, message)
        return redirect(back_href)

    def _saved(message):
        if wants_json:
            return None
        messages.success(request, message)
        return redirect(back_href)

    action = (request.POST.get("action") or "").strip()
    if action == "toggle_pos_setting":
        field = (request.POST.get("field") or "").strip()
        enabled = (request.POST.get("enabled") or "").strip() in (
            "1",
            "true",
            "on",
            "yes",
        )
        # Company defaults for the per-cashier picks (same fields the
        # cashier settings page posts, stored on CompanyPosSettings).
        pref_key = (
            cashier_sidebar_key_from_field(field)
            or cashier_sell_key_from_field(field)
            or cashier_day_report_section_key_from_field(field)
        )
        if pref_key:
            try:
                set_cashier_default_pref(pref_key, enabled)
            except ValidationError as exc:
                return _fail("; ".join(exc.messages))
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "field": field,
                        "enabled": bool(cashier_default_pref(pref_key)),
                    }
                )
            return _saved("Cashier default updated.")
        report_mode = day_report_status_mode_from_field(field)
        if report_mode:
            if not enabled:
                return _fail("Pick one status for the day report.")
            try:
                set_cashier_default_day_report_status(report_mode)
            except ValidationError as exc:
                return _fail("; ".join(exc.messages))
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "field": field,
                        "enabled": True,
                        "stock_mode": day_report_status_pref_field(
                            cashier_default_day_report_status()
                        ),
                    }
                )
            return _saved("Day report default updated.")
        if field not in BALANCES_CASHIER_SETTING_FIELDS:
            return _fail("Unknown cashier setting.")
        try:
            row = set_company_pos_setting(field=field, enabled=enabled)
        except ValidationError as exc:
            message = (
                "; ".join(exc.messages)
                if hasattr(exc, "messages")
                else str(exc)
            )
            return _fail(message)
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "field": field,
                    "enabled": pos_toggle_enabled(row, field),
                    "stock_mode": stock_mode_of(row),
                }
            )
        return _saved("Setting updated.")
    if action == "set_open_close_mode":
        mode = (request.POST.get("mode") or "").strip().lower()
        if mode not in ("anytime", "set"):
            return _fail("Choose a valid open & close schedule.")
        row = set_working_hours_enabled(enabled=(mode == "set"))
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "open_close_mode": mode,
                    "working_hours_enabled": bool(row.enabled),
                }
            )
        return _saved("Open & close schedule updated.")
    if action == "set_open_close_times":
        try:
            update_shop_working_hours_from_post(
                request.POST, list_active_shops()
            )
        except ValidationError as exc:
            message = (
                "; ".join(exc.messages)
                if hasattr(exc, "messages")
                else str(exc)
            )
            return _fail(message)
        if wants_json:
            return JsonResponse({"ok": True})
        return _saved("Opening & closing times saved.")
    if action == "set_employee_session_timeout":
        try:
            row = set_employee_session_timeout_minutes(
                minutes=request.POST.get("employee_timeout_minutes") or ""
            )
        except ValidationError as exc:
            message = (
                "; ".join(exc.messages)
                if hasattr(exc, "messages")
                else str(exc)
            )
            return _fail(message)
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "employee_session_timeout_minutes": (
                        row.employee_session_timeout_minutes
                    ),
                }
            )
        return _saved("Employee session timeout updated.")
    if action == "set_shop_session_timeout":
        try:
            row = set_shop_session_timeout_minutes(
                minutes=request.POST.get("shop_timeout_minutes") or ""
            )
        except ValidationError as exc:
            message = (
                "; ".join(exc.messages)
                if hasattr(exc, "messages")
                else str(exc)
            )
            return _fail(message)
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "shop_session_timeout_minutes": (
                        row.shop_session_timeout_minutes
                    ),
                }
            )
        return _saved("Shop session timeout updated.")
    return _fail("Unknown action.")


@active_employee_required
@require_http_methods(["GET", "POST"])
def analytics_section(request, role_segment, section):
    """Dedicated analytics page for one domain (/…/analytics/<section>/)."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_section",
            role_segment=expected,
            section=section,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    if request.method == "POST":
        if (section or "").strip().lower() != "balances":
            return HttpResponseNotAllowed(["GET"])
        return _balances_settings_post(request, profile)

    if (section or "").strip().lower() == "suppliers":
        # The selected suppliers tab (and its in-page mode) sticks: a fresh
        # visit with no ?view= restores what the user last picked.
        # ?view=all opts back out. ?view=supplied is the legacy standalone
        # tab — now the items view's supplied mode.
        view = (request.GET.get("view") or "").strip().lower()
        mode = (request.GET.get("mode") or "").strip().lower()
        session = getattr(request, "session", None)
        if view == "supplied":
            params = request.GET.copy()
            params["view"] = "items"
            params["mode"] = "supplied"
            return redirect(f"{request.path}?{params.urlencode()}")
        if session is not None:
            if view in ("all", "items", "shelf"):
                if session.get("suppliers_view") != view:
                    session["suppliers_view"] = view
                saved_mode = "supplied" if mode == "supplied" else ""
                if session.get("suppliers_mode") != saved_mode:
                    session["suppliers_mode"] = saved_mode
            elif not view:
                saved = (session.get("suppliers_view") or "").strip().lower()
                if saved == "supplied":
                    params = request.GET.copy()
                    params["view"] = "items"
                    params["mode"] = "supplied"
                    return redirect(f"{request.path}?{params.urlencode()}")
                saved_mode = (
                    session.get("suppliers_mode") or ""
                ).strip().lower()
                if saved and saved != "all":
                    params = request.GET.copy()
                    params["view"] = saved
                    if saved_mode == "supplied":
                        params["mode"] = "supplied"
                    return redirect(f"{request.path}?{params.urlencode()}")
                if saved == "all" and saved_mode == "supplied":
                    params = request.GET.copy()
                    params["view"] = "all"
                    params["mode"] = "supplied"
                    return redirect(f"{request.path}?{params.urlencode()}")

    return _render_analytics(request, profile, section_slug=section)


def _notify_day_till_edit(session, profile, *, opened: bool) -> int:
    """Push a web-push alert to the shop's staff when a till edit opens/closes."""
    from django.urls import reverse
    from django.utils import timezone

    from .web_push import notify_shop

    actor = profile.user.get_full_name() or profile.user.username
    day = timezone.localtime(session.opened_at).strftime("%d %b %Y")
    try:
        url = reverse(
            "employees:my_shop_day_report",
            kwargs={"shop_id": session.shop_id},
        )
    except Exception:
        url = "/"
    if opened:
        title = "Till opened for editing"
        verb = "is reviewing"
    else:
        title = "Till editing finished"
        verb = "finished reviewing"
    return notify_shop(
        session.shop,
        title=title,
        body=f"{session.shop.name} · {day} — {actor} {verb} this day's till.",
        url=url,
        tag=f"till-edit-{session.pk}",
    )


@active_employee_required
@require_http_methods(["GET", "POST"])
def analytics_day_session(request, role_segment, session_id):
    """One shop day session — every report for that day (/…/analytics/balances/<id>/)."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_day_session",
            role_segment=expected,
            session_id=session_id,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    from .module_permissions import require_module_permission

    denied = require_module_permission(request, profile, "analytics", "balances")
    if denied is not None:
        return denied

    from django.http import Http404

    from items.services import actionable_shops_for_profile
    from shops.models import ShopDaySession

    session = (
        ShopDaySession.objects.filter(pk=session_id)
        .select_related("shop", "opened_by__user", "closed_by__user")
        .first()
    )
    shop_ids = {shop.pk for shop in actionable_shops_for_profile(profile)}
    if session is None or session.shop_id not in shop_ids:
        raise Http404("Day session not found.")

    if request.method == "POST":
        denied = require_module_permission(
            request, profile, "analytics", "edit-balances"
        )
        if denied is not None:
            return denied
        from django.contrib import messages

        action = (request.POST.get("action") or "").strip().lower()
        if action in ("open_till", "close_till"):
            from shops.services import (
                close_shop_day_till_edit,
                open_shop_day_till_edit,
            )

            try:
                if action == "open_till":
                    session = open_shop_day_till_edit(
                        session=session, actor=profile
                    )
                    _notify_day_till_edit(session, profile, opened=True)
                    messages.success(
                        request,
                        "Till opened for editing — the shop's staff have "
                        "been notified.",
                    )
                else:
                    session = close_shop_day_till_edit(
                        session=session, actor=profile
                    )
                    _notify_day_till_edit(session, profile, opened=False)
                    messages.success(
                        request,
                        "Till closed — the shop's staff have been notified.",
                    )
            except ValidationError as exc:
                detail = (
                    "; ".join(exc.messages)
                    if getattr(exc, "messages", None)
                    else str(exc)
                )
                messages.error(
                    request, detail or "Could not update the till."
                )
            return redirect(request.get_full_path())

        from shops.services import update_shop_day_balances

        try:
            update_shop_day_balances(session=session, payload=request.POST)
        except ValidationError as exc:
            detail = (
                "; ".join(exc.messages)
                if getattr(exc, "messages", None)
                else str(exc)
            )
            messages.error(
                request, detail or "Could not update the session."
            )
        else:
            scope = (request.POST.get("edit_scope") or "").strip().lower()
            messages.success(
                request,
                {
                    "expense": "Expense updated.",
                    "drawing": "Owner drawing updated.",
                }.get(scope, "Session opening / closing balances updated."),
            )
        return redirect(request.get_full_path())

    if (request.GET.get("download") or "").strip().lower() in (
        "1",
        "pdf",
        "download",
        "print",
    ):
        from django.http import HttpResponse
        from django.utils import timezone
        from django.utils.text import slugify

        from shops.services import (
            build_shop_day_report_pdf,
            get_company_display_name,
        )

        from .workspace import (
            day_report_counted_statuses,
            day_report_section_enabled,
            day_report_status_mode,
        )

        report_mode = day_report_status_mode(profile)
        printed_by = profile.user.get_full_name() or profile.user.username
        pdf_bytes = build_shop_day_report_pdf(
            shop=session.shop,
            session=session,
            printed_by=printed_by,
            company_name=get_company_display_name(),
            counted_statuses=day_report_counted_statuses(profile),
            section_visible=lambda key: day_report_section_enabled(
                profile, key
            ),
            sales_scope_label=(
                "Pending sales only"
                if report_mode == "pending"
                else "Confirmed sales only" if report_mode == "confirmed" else ""
            ),
        )
        stamp = timezone.localtime(session.opened_at).strftime("%Y%m%d")
        filename = (
            f"day-report-{slugify(session.shop.name) or 'shop'}-{stamp}.pdf"
        )
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        response["Content-Length"] = str(len(pdf_bytes))
        return response

    from .analytics_services import build_day_session_report_page

    context = build_day_session_report_page(
        profile=profile, request=request, session=session, allow_edit=True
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
        from django.utils import timezone

        from shops.services import get_company_display_name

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
    from .analytics_services import hydrate_table_zrows

    hydrate_table_zrows(context.get("page"))
    return render(
        request,
        "employees/analytics.html",
        {
            "profile": profile,
            "meta": {
                "title": f"Day session · {session.shop.name} · Analytics",
                "headline": "Day session",
                "summary": "Every report for this shop day.",
                "icon": "scale",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "credit_audits_href": "",
            "page_sidebar": sidebar_for_analytics_section(
                profile.role, active_view="balances", profile=profile
            ),
            **context,
        },
    )


@active_employee_required
@require_GET
def analytics_employee(request, role_segment, employee_id):
    """One employee's portal analytics (/…/analytics/employees/<id>/) — items sold."""
    from django.http import Http404

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_employee",
            role_segment=expected,
            employee_id=employee_id,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        raise Http404("Module not found.")

    from .module_permissions import require_module_permission

    denied = require_module_permission(request, profile, "analytics", "employees")
    if denied is not None:
        return denied

    from .analytics_services import _filters_context
    from .models import EmployeeProfile
    from .services import build_employee_analytics

    target = (
        EmployeeProfile.objects.filter(pk=employee_id)
        .select_related("user")
        .first()
    )
    if target is None:
        raise Http404("Employee not found.")

    filters = _filters_context(profile, request)
    stats = build_employee_analytics(
        target, date_filter=filters, shop_ids=filters["active_shop_ids"]
    )
    target_name = target.user.get_full_name() or target.user.username
    if target.employee_id:
        target_name = f"{target_name} · {target.employee_id}"

    return render(
        request,
        "employees/employee_analytics.html",
        {
            "profile": profile,
            "employee_subject": {
                "name": target.user.get_full_name() or target.user.username,
                "employee_id": target.employee_id,
                "label": target_name,
            },
            "meta": {
                "title": f"{target_name} · Employees · Analytics",
                "headline": target_name,
                "summary": "Sales performance, items sold, trends, and receipt statuses.",
                "icon": "users",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "stats": stats,
            "include_all_time": False,
            **filters,
            "page_sidebar": sidebar_for_analytics_section(
                profile.role, active_view="employees", profile=profile
            ),
        },
    )


@active_employee_required
@require_GET
def analytics_item_report(request, role_segment):
    """Item report (/…/analytics/items/report/) — per-shop avg qty/profit matrix."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_item_report",
            role_segment=expected,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    from .module_permissions import require_module_permission

    denied = require_module_permission(request, profile, "analytics", "items")
    if denied is not None:
        return denied

    from .workspace import analytics_section_url

    context = build_item_report_page(profile=profile, request=request)
    if (request.GET.get("download") or "").strip().lower() in (
        "1",
        "pdf",
        "csv",
        "download",
    ):
        from .analytics_services import item_report_pdf_response

        return item_report_pdf_response(
            page=context.get("page") or {}, filters=context
        )

    back_href = analytics_section_url(profile.role, "items")
    query = request.GET.urlencode()
    if query:
        back_href = f"{back_href}?{query}"
    page = dict(context.get("page") or {})
    page["back_href"] = back_href
    page["back_label"] = "Back to items"
    context["page"] = page

    from .analytics_services import hydrate_table_zrows

    hydrate_table_zrows(context.get("page"))
    return render(
        request,
        "employees/analytics.html",
        {
            "profile": profile,
            "meta": {
                "title": "Item report · Analytics",
                "headline": "Item report",
                "summary": "Avg qty, avg profit, and % profit per selling day — one column per shop.",
                "icon": "clipboard-list",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "credit_audits_href": "",
            "page_sidebar": sidebar_for_analytics_section(
                profile.role, active_view="item-report", profile=profile
            ),
            **context,
        },
    )


@active_employee_required
@require_GET
def analytics_credit_report(request, role_segment):
    """Credit report (/…/analytics/credits/report/) — shops + client accounts."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_credit_report",
            role_segment=expected,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    from .module_permissions import require_module_permission

    denied = require_module_permission(request, profile, "analytics", "credits")
    if denied is not None:
        return denied

    from django.urls import reverse

    from .workspace import analytics_section_url

    context = build_credit_report_page(profile=profile, request=request)
    if (request.GET.get("download") or "").strip().lower() in (
        "1",
        "pdf",
        "csv",
        "download",
    ):
        from .analytics_services import credits_report_pdf_response

        return credits_report_pdf_response(
            page=context.get("page") or {}, filters=context
        )

    query = request.GET.urlencode()
    page = dict(context.get("page") or {})
    page.pop("back_href", None)
    page.pop("back_label", None)
    context["page"] = page

    clients_href = reverse(
        "employees:analytics_credit_clients",
        kwargs={"role_segment": role_url_segment(profile.role)},
    )
    if query:
        clients_href = f"{clients_href}?{query}"

    from .analytics_services import hydrate_table_zrows

    hydrate_table_zrows(context.get("page"))
    return render(
        request,
        "employees/analytics.html",
        {
            "profile": profile,
            "meta": {
                "title": "Credit reports · Credits",
                "headline": "Credit reports",
                "summary": "Items picked on credit by shop — credit and % paid back.",
                "icon": "file-text",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "credit_report_href": "",
            "credit_clients_href": clients_href,
            "credit_audits_href": reverse(
                "employees:analytics_credit_audits",
                kwargs={"role_segment": role_url_segment(profile.role)},
            ),
            "page_sidebar": sidebar_for_credits(
                profile.role, profile=profile, active="report"
            ),
            **context,
        },
    )


@active_employee_required
@require_GET
def analytics_credit_clients(request, role_segment):
    """Credit clients (/…/analytics/credits/clients/) — accounts by shop."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_credit_clients",
            role_segment=expected,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    from .module_permissions import require_module_permission

    denied = require_module_permission(request, profile, "analytics", "credits")
    if denied is not None:
        return denied

    from django.urls import reverse

    from .workspace import analytics_section_url

    context = build_credit_clients_page(profile=profile, request=request)
    segment = role_url_segment(profile.role)
    page = dict(context.get("page") or {})
    page.pop("back_href", None)
    page.pop("back_label", None)
    context["page"] = page

    report_href = reverse(
        "employees:analytics_credit_report",
        kwargs={"role_segment": segment},
    )
    if context.get("query"):
        report_href = f"{report_href}?{context['query']}"

    from .analytics_services import hydrate_table_zrows

    hydrate_table_zrows(context.get("page"))
    return render(
        request,
        "employees/analytics.html",
        {
            "profile": profile,
            "meta": {
                "title": "Credit clients · Credits",
                "headline": "Credit clients",
                "summary": (
                    "Client credit accounts by shop — open a client to view "
                    "their account."
                ),
                "icon": "contact",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "credit_report_href": report_href,
            "credit_audits_href": reverse(
                "employees:analytics_credit_audits",
                kwargs={"role_segment": segment},
            ),
            "page_sidebar": sidebar_for_credits(
                profile.role, profile=profile, active="clients"
            ),
            **context,
        },
    )


@active_employee_required
@require_GET
def analytics_receipts_print(request, role_segment):
    """Printable / downloadable receipts list (stock-style print popup)."""
    from django.utils import timezone

    from shops.services import get_company_profile

    from .module_permissions import require_module_permission

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_receipts_print",
            role_segment=expected,
        )

    denied = require_module_permission(request, profile, "analytics", "receipts")
    if denied is not None:
        return denied

    paper = (request.GET.get("paper") or "a4").strip().lower()
    if paper in ("50",):
        paper = "58"
    if paper not in ("a4", "80", "58"):
        paper = "a4"

    context = build_analytics_page(
        profile=profile, request=request, section_slug="receipts"
    )
    page = context.get("page") or {}
    document = build_receipts_print_document(filters=context)
    company = get_company_profile()
    company_name = (getattr(company, "name", None) or "").strip() or "MY-SHOP"
    printed_at = timezone.localtime()
    as_download = (request.GET.get("download") or "").strip() == "1"
    as_estimate = (request.GET.get("estimate") or "").strip() == "1"

    if as_estimate:
        return JsonResponse(
            {
                "ok": True,
                "paper": "a4",
                "receipt_count": document.get("receipt_total") or 0,
                "a4_page_estimate": document.get("a4_page_estimate") or 1,
                "kind_label": document.get("kind_label") or "All types",
                "period_label": document.get("period_label") or "",
            }
        )

    if as_download:
        return receipts_report_pdf_response(
            page=page, filters=context, inline=False
        )

    return render(
        request,
        "employees/analytics_receipts_print.html",
        {
            "document": document,
            "paper": paper,
            "error": "",
            "printed_at": printed_at,
            "company_name": company_name,
            "a4_page_estimate": document.get("a4_page_estimate") or 1,
            "auto_print": (request.GET.get("auto") or "").strip() == "1",
            "is_download": False,
            "report_period_label": context.get("report_period_label")
            or document.get("period_label")
            or "",
            "receipt_status_label": context.get("receipt_status_label") or "",
        },
    )


@active_employee_required
@require_GET
def analytics_receipts_list(request, role_segment, kind):
    """Receipt list for one document type (/…/analytics/receipts/<kind>/)."""
    from .workspace import analytics_section_url

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_receipts_list",
            role_segment=expected,
            kind=kind,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    from .module_permissions import require_module_permission

    denied = require_module_permission(request, profile, "analytics", "receipts")
    if denied is not None:
        return denied

    kind_spec = get_analytics_receipt_kind(kind)
    context = build_analytics_receipts_list(
        profile=profile, request=request, kind=kind_spec["slug"]
    )
    back_href = analytics_section_url(profile.role, "receipts")
    query = request.GET.urlencode()
    if query:
        back_href = f"{back_href}?{query}"

    return render(
        request,
        "employees/analytics_receipts_list.html",
        {
            "profile": profile,
            "meta": {
                "title": f"{kind_spec['label']} · Analytics",
                "headline": kind_spec["label"],
                "summary": "Browse matching receipts across selected shops.",
                "icon": "receipt",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": sidebar_for_analytics_section(
                profile.role, active_view="receipts", profile=profile
            ),
            "back_href": back_href,
            "back_label": "Back to receipts",
            "kind_options": analytics_receipt_kind_options(),
            **context,
        },
    )


@active_employee_required
@require_GET
def analytics_confirm_receipts(request, role_segment):
    """Confirm / cancel pending POS receipts across shops."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_confirm_receipts",
            role_segment=expected,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    from .module_permissions import require_module_permission

    denied = require_module_permission(
        request, profile, "analytics", "confirm-receipts"
    )
    if denied is not None:
        return denied

    # Bare URL defaults to today so async rows match a real day period.
    if not (request.GET.get("range") or "").strip():
        from django.utils import timezone

        params = request.GET.copy()
        params["range"] = "day"
        params["date"] = timezone.localdate().isoformat()
        if not (params.get("kind") or "").strip():
            params["kind"] = "sale"
        return redirect(f"{request.path}?{params.urlencode()}")

    # Shell first: receipt rows load via the async JSON endpoint.
    context = build_confirm_receipts_page(
        profile=profile, request=request, include_rows=False
    )
    from .workspace import analytics_section_url

    back_href = analytics_section_url(profile.role, "receipts")
    page = dict(context.get("page") or {})
    page["back_href"] = back_href
    page["back_label"] = "Back to receipts"
    context["page"] = page
    return render(
        request,
        "employees/analytics_confirm_receipts.html",
        {
            "profile": profile,
            "meta": {
                "title": "Confirm receipts · Analytics",
                "headline": "Confirm receipts",
                "summary": "Confirm or cancel pending sales receipts across shops.",
                "icon": "badge-check",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": sidebar_for_analytics_section(
                profile.role, active_view="confirm-receipts", profile=profile
            ),
            **context,
        },
    )


@active_employee_required
@require_GET
def analytics_confirm_receipts_print(request, role_segment):
    """Printable / downloadable confirm-receipts list (print popup)."""
    from django.utils import timezone

    from shops.services import get_company_profile

    from .module_permissions import require_module_permission

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_confirm_receipts_print",
            role_segment=expected,
        )

    denied = require_module_permission(
        request, profile, "analytics", "confirm-receipts"
    )
    if denied is not None:
        return denied

    paper = (request.GET.get("paper") or "a4").strip().lower()
    if paper in ("50",):
        paper = "58"
    if paper not in ("a4", "80", "58"):
        paper = "a4"

    document = build_confirm_receipts_print_document(
        profile=profile, request=request
    )
    company = get_company_profile()
    company_name = (getattr(company, "name", None) or "").strip() or "MY-SHOP"
    printed_at = timezone.localtime()
    as_estimate = (request.GET.get("estimate") or "").strip() == "1"
    as_download = (request.GET.get("download") or "").strip() == "1"
    if as_estimate:
        return JsonResponse(
            {
                "ok": True,
                "paper": "a4",
                "receipt_count": document.get("receipt_total") or 0,
                "a4_page_estimate": document.get("a4_page_estimate") or 1,
                "kind_label": document.get("kind_label") or "Sales",
                "count_label": document.get("count_label") or "receipt",
                "period_label": document.get("period_label") or "",
            }
        )

    if as_download:
        return confirm_receipts_report_pdf_response(document=document)

    return render(
        request,
        "employees/analytics_confirm_receipts_print.html",
        {
            "document": document,
            "paper": paper,
            "error": "",
            "printed_at": printed_at,
            "company_name": company_name,
            "a4_page_estimate": document.get("a4_page_estimate") or 1,
            "auto_print": (request.GET.get("auto") or "").strip() == "1",
            "report_period_label": document.get("period_label") or "",
        },
    )


@active_employee_required
@require_GET
def analytics_confirm_receipts_rows(request, role_segment):
    """Async lean receipt rows for the confirm-receipts page."""
    profile, err = _analytics_role_or_error(request, role_segment, as_json=True)
    if err is not None:
        return err

    from .module_permissions import require_module_permission

    denied = require_module_permission(
        request, profile, "analytics", "confirm-receipts", as_json=True
    )
    if denied is not None:
        return denied

    payload = build_confirm_receipts_rows(profile=profile, request=request)
    return JsonResponse(payload)


@active_employee_required
@require_GET
def analytics_return_receipts(request, role_segment):
    """Return / cancel receipts ledger across shops."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_return_receipts",
            role_segment=expected,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    from .module_permissions import require_module_permission

    denied = require_module_permission(
        request, profile, "analytics", "return-receipts"
    )
    if denied is not None:
        return denied

    context = build_return_receipts_page(profile=profile, request=request)

    from .analytics_services import hydrate_table_zrows

    hydrate_table_zrows(context.get("page"))
    return render(
        request,
        "employees/analytics.html",
        {
            "profile": profile,
            "meta": {
                "title": "Return receipt · Analytics",
                "headline": "Return receipt",
                "summary": "Return items or cancel sales and credits across shops.",
                "icon": "undo-2",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": sidebar_for_analytics_section(
                profile.role, active_view="return-receipts", profile=profile
            ),
            **context,
        },
    )


@active_employee_required
@require_GET
def analytics_return_receipts_audits(request, role_segment):
    """Audit of cancelled / partially returned receipts with reason, items, and initiator."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_return_receipts_audits",
            role_segment=expected,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    from .module_permissions import require_module_permission

    denied = require_module_permission(
        request, profile, "analytics", "return-receipts"
    )
    if denied is not None:
        return denied

    trail = build_return_receipts_audits(
        profile=profile,
        request=request,
        status_filter=request.GET.get("status") or "",
    )
    return render(
        request,
        "employees/analytics_return_receipts_audits.html",
        {
            "profile": profile,
            "meta": {
                "title": "Returned receipts audit · Analytics",
                "headline": "Returned receipts audit",
                "summary": (
                    "Cancelled and partially returned receipts with reason, "
                    "items, and who initiated the return."
                ),
                "icon": "scroll-text",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": sidebar_for_analytics_section(
                profile.role,
                active_view="return-receipts-audits",
                profile=profile,
            ),
            **trail,
        },
    )


@active_employee_required
@require_GET
def analytics_client_account(request, role_segment, client_id):
    """Client transactions (/…/analytics/clients/<id>/) — filterable and downloadable."""
    from .module_permissions import require_module_permission
    from .workspace import analytics_section_url, sidebar_for_role_dashboard

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_client_account",
            role_segment=expected,
            client_id=client_id,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    denied = require_module_permission(request, profile, "analytics", "clients")
    if denied is not None:
        return denied

    account = build_client_transactions(
        profile=profile, client_id=client_id, request=request
    )
    if (request.GET.get("download") or "").strip().lower() in (
        "1",
        "pdf",
        "csv",
        "download",
    ):
        return client_transactions_pdf_response(account=account)

    query = request.GET.urlencode()
    back_href = analytics_section_url(profile.role, "clients")
    if query:
        # Keep filters on back link, but drop download flag.
        from urllib.parse import parse_qs, urlencode

        params = parse_qs(query, keep_blank_values=True)
        params.pop("download", None)
        flat = {key: values[0] for key, values in params.items()}
        cleaned = urlencode(flat)
        if cleaned:
            back_href = f"{back_href}?{cleaned}"

    return render(
        request,
        "employees/analytics_client_account.html",
        {
            "profile": profile,
            "meta": {
                "title": f"{account['client'].full_name} · Client transactions",
                "headline": "Client transactions",
                "summary": "All sales, credits, and quotations for this client.",
                "icon": "contact",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": (
                sidebar_for_analytics_section(
                    profile.role, active_view="clients", profile=profile
                )
                if _is_cashier(profile)
                else sidebar_for_role_dashboard(
                    profile.role,
                    profile=profile,
                    active_slug="clients",
                    omit_dashboard_link=False,
                )
            ),
            "back_href": back_href,
            "back_label": "Back to clients",
            "include_all_time": True,
            **account,
        },
    )


@active_employee_required
@require_GET
def analytics_client_credit(request, role_segment, client_id):
    """Client credit account ledger (/…/analytics/credits/clients/<id>/)."""
    from .workspace import analytics_section_url

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_client_credit",
            role_segment=expected,
            client_id=client_id,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    from .module_permissions import require_module_permission

    denied = require_module_permission(request, profile, "analytics", "credits")
    if denied is not None:
        return denied

    account = build_client_credit_account(
        profile=profile, client_id=client_id, request=request
    )
    if (request.GET.get("download") or "").strip().lower() in (
        "1",
        "pdf",
        "csv",
        "download",
    ):
        return client_credit_pdf_response(account=account)
    from shops.credit_note import credit_note_share_context
    from shops.credit_audit import build_client_credit_audit_trail

    share_context = credit_note_share_context(
        request=request,
        client_id=client_id,
        client_name=account["client"].full_name,
        balance=account["balance"],
    )
    audit_trail = build_client_credit_audit_trail(
        profile=profile, client_id=client_id, request=request
    )
    query = request.GET.urlencode()
    back_label = "Back to credits"
    if (request.GET.get("from") or "").strip().lower() == "credit-clients":
        from urllib.parse import parse_qs, urlencode

        from django.urls import reverse

        back_label = "Back to credit clients"
        back_href = reverse(
            "employees:analytics_credit_clients",
            kwargs={"role_segment": expected},
        )
        params = parse_qs(query, keep_blank_values=True)
        params.pop("from", None)
        flat = {key: values[0] for key, values in params.items()}
        cleaned = urlencode(flat)
        if cleaned:
            back_href = f"{back_href}?{cleaned}"
    else:
        back_href = analytics_section_url(profile.role, "credits")
        if query:
            back_href = f"{back_href}?{query}"

    return render(
        request,
        "employees/analytics_client_credit.html",
        {
            "profile": profile,
            "meta": {
                "title": f"{account['client'].full_name} · Credit account",
                "headline": "Credit account",
                "summary": "Open credit receipts and outstanding balance for this client.",
                "icon": "contact",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": _client_credit_sidebar(
                profile,
                client_name=account["client"].full_name,
                client_id=client_id,
                active="account",
            ),
            "back_href": back_href,
            "back_label": back_label,
            "pay_url": _pay_url_for(profile),
            "stk_ready": daraja_stk_ready(),
            "stk_off_label": (
                get_daraja_settings().stk_not_ready_reason() or "STK off"
            ),
            "client_phone": account["client"].phone_number,
            **share_context,
            **_stk_urls_for(profile),
            "follow_up_url": _client_credit_follow_up_url(profile, client_id),
            "acknowledge_url": _client_credit_acknowledge_url(
                profile, client_id
            ),
            "client_credit_payments_url": (
                client_credit_account_url(
                    profile.role,
                    client_id,
                    query=query,
                    from_credits=True,
                )
                + "#transactions"
            ),
            "transaction_rows": audit_trail["rows"],
            "transaction_count": audit_trail["event_count"],
            "transaction_empty_message": audit_trail["empty_message"],
            **account,
        },
    )


@active_employee_required
@require_GET
def analytics_trade_detail(request, role_segment, client_id):
    """One client's trade ins and trade outs (/…/analytics/tradings/<client_id>/)."""
    from django.http import Http404

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_trade_detail",
            role_segment=expected,
            client_id=client_id,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        raise Http404("Module not found.")

    try:
        page = build_client_tradings_page(
            profile=profile, request=request, client_id=client_id
        )
    except Http404:
        from django.db.models import Q
        from django.urls import reverse

        from shops.models import ShopReceipt, ShopReceiptKind

        receipt = (
            ShopReceipt.objects.filter(pk=client_id)
            .filter(
                Q(kind=ShopReceiptKind.TRADE_OUT)
                | Q(kind=ShopReceiptKind.TRADE_IN)
                | Q(kind=ShopReceiptKind.SALE, settled_from_trade=True)
            )
            .only("client_id")
            .first()
        )
        if receipt is None or not receipt.client_id:
            raise
        query = request.GET.urlencode()
        target = reverse(
            "employees:analytics_trade_detail",
            kwargs={
                "role_segment": expected,
                "client_id": receipt.client_id,
            },
        )
        if query:
            target = f"{target}?{query}"
        return redirect(target)
    return _render_analytics(
        request,
        profile,
        section_slug="tradings",
        page_override=page,
        meta_override={
            "title": f"{page['headline']} · Tradings",
            "headline": page["headline"],
            "summary": page.get("lead") or "Trade ins and trade outs",
        },
    )


@active_employee_required
@require_GET
def analytics_trade_receipt(request, role_segment, client_id, receipt_id):
    """One trade receipt — pay, exchange, or return (/…/tradings/<client>/<receipt>/)."""
    from django.http import Http404

    from .module_permissions import require_module_permission
    from .workspace import sidebar_for_analytics_section

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_trade_receipt",
            role_segment=expected,
            client_id=client_id,
            receipt_id=receipt_id,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        raise Http404("Module not found.")

    denied = require_module_permission(request, profile, "analytics", "tradings")
    if denied is not None:
        return denied

    detail = build_trade_out_detail(
        profile=profile, receipt_id=receipt_id, request=request
    )
    receipt_client_id = getattr(detail.get("receipt"), "client_id", None)
    if receipt_client_id != client_id:
        raise Http404("Trade not found for this client.")
    return render(
        request,
        "employees/analytics_trade_detail.html",
        {
            "profile": profile,
            "meta": {
                "title": f"Trade {detail['receipt_number']}",
                "headline": detail["receipt_number"],
                "summary": detail.get("kind_label") or "Trade",
                "icon": "repeat",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": sidebar_for_analytics_section(
                profile.role, active_view="tradings", profile=profile
            ),
            **detail,
        },
    )


@active_employee_required
@require_POST
def analytics_trade_settle(request, role_segment, receipt_id):
    """Settle a trade-out via payment, exchange, or return items to stock."""
    from django.http import Http404

    from .module_permissions import require_module_permission
    from shops.models import ShopReceipt, ShopReceiptKind, ShopReceiptStatus
    from django.db.models import Q

    from shops.trade_settlement import (
        record_trade_exchange,
        record_trade_payment,
        record_trade_return,
    )

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return JsonResponse(
            {"ok": False, "error": "Wrong role portal."}, status=403
        )

    denied = require_module_permission(
        request, profile, "analytics", "tradings", as_json=True
    )
    if denied is not None:
        return denied

    # Settling is a floor-ops write — the view-level tradings permission is
    # not enough on its own (keeps read-only analytics roles out).
    from .module_permissions import employee_may, permission_denied_response

    if not (
        employee_may(profile, "my-shop", "trade_out")
        or employee_may(profile, "my-shop", "trade_in")
    ):
        return permission_denied_response(
            request,
            profile,
            message="You do not have permission to settle trades.",
            as_json=True,
        )

    from .analytics_services import _filters_context

    filters = _filters_context(profile, request, allow_all_time=True, default_all_time=True)
    receipt = (
        ShopReceipt.objects.filter(pk=receipt_id)
        .filter(
            Q(shop_id__in=filters["active_shop_ids"])
            | Q(source_shop_id__in=filters["active_shop_ids"])
        )
        .filter(
            Q(kind=ShopReceiptKind.TRADE_OUT)
            | Q(kind=ShopReceiptKind.TRADE_IN)
            | Q(kind=ShopReceiptKind.SALE, settled_from_trade=True)
        )
        .exclude(status=ShopReceiptStatus.CANCELLED)
        .select_related("shop")
        .first()
    )
    if receipt is None:
        return JsonResponse({"ok": False, "error": "Trade out not found."}, status=404)

    mode = (request.POST.get("mode") or request.POST.get("settle_mode") or "").strip().lower()
    try:
        if mode == "payment":
            if receipt.kind not in {
                ShopReceiptKind.TRADE_OUT,
                ShopReceiptKind.TRADE_IN,
            }:
                return JsonResponse(
                    {"ok": False, "error": "This trade is already settled."},
                    status=400,
                )
            method = (
                request.POST.get("payment_method") or "cash"
            ).strip().lower()
            from .analytics_services import _pos_feature_flags

            _flags = _pos_feature_flags()
            if method == "mpesa" and not _flags["pay_mpesa"]:
                return JsonResponse(
                    {"ok": False, "error": "M-Pesa payments are disabled."},
                    status=400,
                )
            if method == "cash" and not _flags["pay_cash"]:
                return JsonResponse(
                    {"ok": False, "error": "Cash payments are disabled."},
                    status=400,
                )
            if method == "card" and not _flags.get("pay_card"):
                return JsonResponse(
                    {"ok": False, "error": "Card payments are disabled."},
                    status=400,
                )
            result = record_trade_payment(
                receipt,
                amount=request.POST.get("amount"),
                payment_method=method,
                mpesa_receipt_number=request.POST.get("mpesa_receipt_number") or "",
                actor=profile,
            )
            if result["converted"]:
                message = "Trade converted to a sale."
            elif result["confirmed"] and receipt.kind == ShopReceiptKind.TRADE_IN:
                message = "Trade in cleared."
            else:
                message = (
                    f"Payment recorded. Balance left {_money_ksh_safe(result['balance'])}."
                )
        elif mode == "exchange":
            if receipt.kind != ShopReceiptKind.TRADE_OUT:
                return JsonResponse(
                    {"ok": False, "error": "This trade is already settled."},
                    status=400,
                )
            try:
                item_id = int(request.POST.get("item_id") or 0)
            except (TypeError, ValueError):
                item_id = 0
            quantity = request.POST.get("quantity") or request.POST.get("qty") or 0
            serials_raw = request.POST.get("serial_numbers") or request.POST.get("serials") or ""
            if isinstance(serials_raw, str) and serials_raw.strip().startswith("["):
                import json

                try:
                    serials = json.loads(serials_raw)
                except json.JSONDecodeError:
                    serials = [s.strip() for s in serials_raw.split(",") if s.strip()]
            else:
                serials = [
                    s.strip()
                    for s in str(serials_raw).replace("\n", ",").split(",")
                    if s.strip()
                ]
            result = record_trade_exchange(
                receipt,
                item_id=item_id,
                quantity=quantity,
                buying_price=request.POST.get("buying_price"),
                serial_numbers=serials,
                actor=profile,
            )
            if result["converted"]:
                message = "Trade cleared and converted to a sale."
            elif result["confirmed"]:
                message = "Trade cleared by exchange."
            else:
                message = (
                    f"Exchange recorded for {result['item_name']}. "
                    f"Balance left {_money_ksh_safe(result['balance'])}."
                )
        elif mode == "return":
            import json

            try:
                line_id = int(request.POST.get("line_id") or 0)
            except (TypeError, ValueError):
                line_id = 0
            quantity = request.POST.get("quantity") or request.POST.get("qty") or 0
            serials_raw = (
                request.POST.get("serial_numbers") or request.POST.get("serials") or ""
            )
            if isinstance(serials_raw, str) and serials_raw.strip().startswith("["):
                try:
                    serials = json.loads(serials_raw)
                except json.JSONDecodeError:
                    serials = [s.strip() for s in serials_raw.split(",") if s.strip()]
            else:
                serials = [
                    s.strip()
                    for s in str(serials_raw).replace("\n", ",").split(",")
                    if s.strip()
                ]
            result = record_trade_return(
                receipt,
                lines=[
                    {
                        "line_id": line_id,
                        "qty": quantity,
                        "serials": serials,
                    }
                ],
                actor=profile,
            )
            message = result.get("message") or (
                f"Returned {result.get('returned_units') or quantity} unit(s) "
                "and restocked the shop."
            )
        else:
            return JsonResponse(
                {"ok": False, "error": "Choose payment, exchange, or return."},
                status=400,
            )
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=400)

    receipt.refresh_from_db()
    return JsonResponse(
        {
            "ok": True,
            "message": message,
            "converted": bool(result.get("converted")),
            "confirmed": bool(result.get("confirmed")),
            "balance": str(result.get("balance") or 0),
            "balance_label": _money_ksh_safe(result.get("balance")),
            "amount_paid": str(result.get("amount_paid") or receipt.amount_paid or 0),
            "exchange_value": str(
                result.get("exchange_value") or receipt.trade_exchange_value or 0
            ),
            "kind": receipt.kind,
            "status": receipt.status,
            "stock_updates": result.get("stock_updates") or [],
        }
    )


def _money_ksh_safe(value) -> str:
    from decimal import Decimal

    amount = Decimal(value or 0).quantize(Decimal("0.01"))
    return f"KSh {amount:,.2f}"


@active_employee_required
@require_GET
def analytics_client_credit_audit(request, role_segment, client_id):
    """Client credit audit trail (/…/analytics/clients/<id>/payments/)."""
    from .workspace import analytics_section_url
    from shops.credit_audit import build_client_credit_audit_trail

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_client_credit_audit",
            role_segment=expected,
            client_id=client_id,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    from_credits = "/analytics/credits/" in (request.path or "")
    back_section = "credits" if from_credits else "clients"

    from .module_permissions import employee_may, require_module_permission

    denied = require_module_permission(request, profile, "analytics", back_section)
    if denied is not None:
        # The audit URL lives under /analytics/clients/, so the credits
        # workspace's "Credit payments" links reach it too — let a
        # credits-permitted viewer without clients access through (same
        # fallback as the follow-up endpoint).
        if from_credits or not employee_may(profile, "analytics", "credits"):
            return denied
        back_section = "credits"

    trail = build_client_credit_audit_trail(
        profile=profile, client_id=client_id, request=request
    )
    query = request.GET.urlencode()
    back_href = analytics_section_url(profile.role, back_section)
    if query:
        back_href = f"{back_href}?{query}"

    return render(
        request,
        "employees/analytics_client_credit_audit.html",
        {
            "profile": profile,
            "meta": {
                "title": f"{trail['client'].full_name} · Credit payments",
                "headline": "Credit payments",
                "summary": "Audit trail of payments and credit-note changes for this client.",
                "icon": "history",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": _client_credit_sidebar(
                profile,
                client_name=trail["client"].full_name,
                client_id=client_id,
                active="audit",
            ),
            "back_href": back_href,
            "back_label": "Back to credits" if from_credits else "Back to clients",
            **_client_credit_nav(profile, client_id),
            **trail,
        },
    )


@active_employee_required
@require_GET
def analytics_credit_audits(request, role_segment):
    """All non-sale changes made to accessible credit receipts."""
    from .module_permissions import require_module_permission
    from .workspace import analytics_section_url
    from shops.credit_audit import build_credit_audits

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect("employees:analytics_credit_audits", role_segment=expected)

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    denied = require_module_permission(request, profile, "analytics", "credits")
    if denied is not None:
        return denied

    trail = build_credit_audits(
        profile=profile,
        request=request,
        event_kind=request.GET.get("event") or "",
    )
    if (request.GET.get("download") or "").strip().lower() in (
        "1",
        "pdf",
        "csv",
        "download",
    ):
        from .analytics_services import credit_audit_pdf_response

        return credit_audit_pdf_response(trail=trail)
    return render(
        request,
        "employees/analytics_credit_audits.html",
        {
            "profile": profile,
            "meta": {
                "title": "Activity analytics · Credits",
                "headline": "Activity analytics",
                "summary": "Credit payments and changes by period, shop, and employee.",
                "icon": "activity",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": sidebar_for_credits(
                profile.role, profile=profile, active="audits"
            ),
            **trail,
        },
    )


@active_employee_required
@require_GET
def analytics_credit_follow_ups(request, role_segment):
    """Credit clients with a follow-up set or cleared credit in the period."""
    from .module_permissions import require_module_permission
    from shops.credit_audit import build_credit_follow_ups_page

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_credit_follow_ups", role_segment=expected
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    denied = require_module_permission(request, profile, "analytics", "credits")
    if denied is not None:
        return denied

    page = build_credit_follow_ups_page(profile=profile, request=request)
    return render(
        request,
        "employees/analytics_credit_follow_ups.html",
        {
            "profile": profile,
            "meta": {
                "title": "Credit follow-up · Credits",
                "headline": "Credit follow-up",
                "summary": (
                    "Follow-ups set and credits cleared for clients in your shops."
                ),
                "icon": "calendar-clock",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": sidebar_for_credits(
                profile.role, profile=profile, active="follow-up"
            ),
            **page,
        },
    )


def _render_supplier_account(request, profile, module, *, kind, supplier_id):
    """Shared supplier-account page for stock / expense / shelf kinds."""
    from .workspace import _with_request_query, analytics_section_url

    account = build_supplier_account(
        profile=profile, kind=kind, supplier_id=supplier_id, request=request
    )
    from_section = (request.GET.get("from") or "").strip().lower()
    from_expenses = "/analytics/expenses" in (request.META.get("HTTP_REFERER") or "")
    if from_section in ("expenses", "suppliers"):
        back_section = from_section
    elif (kind or "").strip().lower() == "expense" or from_expenses:
        back_section = "expenses"
    else:
        back_section = "suppliers"

    back_href = _with_request_query(
        analytics_section_url(profile.role, back_section),
        request,
        drop=("from", "name", "phone"),
    )

    return render(
        request,
        "employees/analytics_supplier_account.html",
        {
            "profile": profile,
            "meta": {
                "title": f"{account['supplier_name']} · Supplier account",
                "headline": "Supplier account",
                "summary": "Purchases or expenses and outstanding balance for this supplier.",
                "icon": "truck",
            },
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": (
                sidebar_for_suppliers(
                    profile.role,
                    profile=profile,
                    request=request,
                    view=request.GET.get("view") or "",
                )
                if back_section == "suppliers"
                else sidebar_for_analytics_section(
                    profile.role, active_view=back_section, profile=profile
                )
            ),
            "back_href": back_href,
            "back_label": (
                "Back to expenses" if back_section == "expenses" else "Back to suppliers"
            ),
            "pay_url": _pay_url_for(profile),
            **account,
        },
    )


@active_employee_required
@require_GET
def analytics_supplier_account(request, role_segment, kind, supplier_id):
    """Supplier account ledger (/…/analytics/suppliers/<kind>/<id>/)."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:analytics_supplier_account",
            role_segment=expected,
            kind=kind,
            supplier_id=supplier_id,
        )

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    from .module_permissions import require_module_permission

    denied = require_module_permission(request, profile, "analytics", "suppliers")
    if denied is not None:
        return denied

    return _render_supplier_account(
        request, profile, module, kind=kind, supplier_id=supplier_id
    )


@active_employee_required
@require_GET
def analytics_item_suppliers(request, role_segment, item_id):
    """Suppliers of one item (/…/analytics/suppliers/items/<id>/)."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        from django.urls import reverse

        target = reverse(
            "employees:analytics_item_suppliers",
            kwargs={"role_segment": expected, "item_id": item_id},
        )
        query = request.GET.urlencode()
        return redirect(f"{target}?{query}" if query else target)

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    page = build_item_suppliers_page(
        profile=profile, request=request, item_id=item_id
    )
    return _render_analytics(
        request,
        profile,
        section_slug="suppliers",
        page_override=page,
        meta_override={
            "title": f"{page['headline']} · Item suppliers",
            "headline": page["headline"],
            "summary": page.get("lead") or "Suppliers to pay",
        },
    )


@active_employee_required
@require_GET
def analytics_shelf_item_suppliers(request, role_segment, item_id):
    """Suppliers of one shelf item (/…/analytics/suppliers/shelf-items/<id>/)."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        from django.urls import reverse

        target = reverse(
            "employees:analytics_shelf_item_suppliers",
            kwargs={"role_segment": expected, "item_id": item_id},
        )
        query = request.GET.urlencode()
        return redirect(f"{target}?{query}" if query else target)

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    page = build_shelf_item_suppliers_page(
        profile=profile, request=request, shelf_item_id=item_id
    )
    return _render_analytics(
        request,
        profile,
        section_slug="suppliers",
        page_override=page,
        meta_override={
            "title": f"{page['headline']} · Shelf item suppliers",
            "headline": page["headline"],
            "summary": page.get("lead") or "Suppliers to pay",
        },
    )


@active_employee_required
@require_GET
def analytics_shelf_supplier_account(request, role_segment):
    """Shelf supplier ledger (/…/analytics/suppliers/shelf/?name=…&phone=…)."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        from django.urls import reverse

        target = reverse(
            "employees:analytics_shelf_supplier_account",
            kwargs={"role_segment": expected},
        )
        query = request.GET.urlencode()
        return redirect(f"{target}?{query}" if query else target)

    module = get_dashboard_module("analytics", profile.role)
    if module is None:
        from django.http import Http404

        raise Http404("Module not found.")

    from .module_permissions import require_module_permission

    denied = require_module_permission(request, profile, "analytics", "suppliers")
    if denied is not None:
        return denied

    return _render_supplier_account(
        request, profile, module, kind="shelf", supplier_id=None
    )


@active_employee_required
@require_POST
def analytics_account_pay(request, role_segment):
    """Apply an account payment (FIFO across receipts, oldest first)."""
    from .module_permissions import require_module_permission

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return JsonResponse({"ok": False, "error": "Wrong portal."}, status=403)

    denied = require_module_permission(
        request, profile, "analytics", "account_pay", as_json=True
    )
    if denied is not None:
        return denied

    kind = (request.POST.get("kind") or "").strip().lower()
    receipt_kind = (
        (request.POST.get("receipt_kind") or "").strip().lower() or kind
    )
    account_raw = (request.POST.get("account_id") or "").strip()
    walkin = account_raw.lower() in ("walkin", "walk-in", "walk_in")
    try:
        account_id = int(account_raw or 0)
    except (TypeError, ValueError):
        account_id = 0
    try:
        receipt_id = int(request.POST.get("receipt_id") or 0)
    except (TypeError, ValueError):
        receipt_id = 0
    receipt_ids = []
    for raw in request.POST.getlist("receipt_ids"):
        try:
            pk = int(str(raw).strip())
        except (TypeError, ValueError):
            continue
        if pk > 0:
            receipt_ids.append(pk)
    if receipt_id and receipt_id not in receipt_ids:
        receipt_ids.append(receipt_id)
    payment_method = (request.POST.get("payment_method") or "cash").strip().lower()
    stk_payment_id = (request.POST.get("stk_payment_id") or "").strip()
    mpesa_receipt_number = (request.POST.get("mpesa_receipt_number") or "").strip()

    try:
        if len(receipt_ids) == 1 and kind == "credit":
            result = apply_credit_receipt_payment(
                profile=profile,
                receipt_id=receipt_ids[0],
                amount=request.POST.get("amount"),
                payment_method=payment_method,
                stk_payment_id=stk_payment_id,
                mpesa_receipt_number=mpesa_receipt_number,
            )
        elif len(receipt_ids) == 1 and receipt_kind in (
            "expense",
            "stock",
            "shelf",
        ):
            result = apply_supplier_receipt_payment(
                profile=profile,
                kind=receipt_kind,
                account_id=account_id,
                receipt_id=receipt_ids[0],
                amount=request.POST.get("amount"),
                shop_ids=request.POST.getlist("shop_id"),
                supplier_name=request.POST.get("supplier_name") or "",
                supplier_phone=request.POST.get("supplier_phone") or "",
            )
        elif len(receipt_ids) > 1 and kind == "credit":
            date_filter = _date_filter_context(request, allow_all_time=True)
            result = apply_account_payment(
                profile=profile,
                kind=kind,
                account_id=account_id,
                amount=request.POST.get("amount"),
                payment_method=payment_method,
                stk_payment_id=stk_payment_id,
                mpesa_receipt_number=mpesa_receipt_number,
                shop_ids=request.POST.getlist("shop_id"),
                start=date_filter.get("start"),
                end=date_filter.get("end"),
                receipt_ids=receipt_ids,
                walkin=walkin,
            )
        elif receipt_ids and kind in ("expense", "stock", "shelf"):
            return JsonResponse(
                {
                    "ok": False,
                    "error": "Select one supplier receipt at a time.",
                },
                status=400,
            )
        else:
            date_filter = _date_filter_context(request, allow_all_time=True)
            result = apply_account_payment(
                profile=profile,
                kind=kind,
                account_id=account_id,
                amount=request.POST.get("amount"),
                payment_method=payment_method,
                stk_payment_id=stk_payment_id,
                mpesa_receipt_number=mpesa_receipt_number,
                shop_ids=request.POST.getlist("shop_id"),
                start=date_filter.get("start"),
                end=date_filter.get("end"),
                supplier_name=request.POST.get("supplier_name") or "",
                supplier_phone=request.POST.get("supplier_phone") or "",
                walkin=walkin,
            )
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=400)

    return JsonResponse(result)


@active_employee_required
@require_POST
def analytics_account_pay_stk(request, role_segment):
    """Start STK Push for a client credit account payment."""
    from shops.daraja_stk import (
        initiate_stk_push,
        stk_payment_payload,
        stk_ready,
        sync_callback_base_from_request,
    )
    from shops.models import Client

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")
    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return JsonResponse({"ok": False, "error": "Wrong portal."}, status=403)

    from .module_permissions import require_module_permission

    denied = require_module_permission(
        request, profile, "analytics", "account_pay", as_json=True
    )
    if denied is not None:
        return denied

    sync_callback_base_from_request(request, persist=True)
    if not stk_ready():
        return JsonResponse(
            {"ok": False, "error": "STK Push is not enabled in Daraja settings."},
            status=400,
        )

    kind = (request.POST.get("kind") or "").strip().lower()
    if kind != "credit":
        return JsonResponse(
            {"ok": False, "error": "M-Pesa STK is only available for client credit accounts."},
            status=400,
        )
    account_raw = (request.POST.get("account_id") or "").strip()
    walkin = account_raw.lower() in ("walkin", "walk-in", "walk_in")
    try:
        account_id = int(account_raw or 0)
    except (TypeError, ValueError):
        account_id = 0
    try:
        receipt_id = int(request.POST.get("receipt_id") or 0)
    except (TypeError, ValueError):
        receipt_id = 0
    client = None
    if not walkin:
        client = Client.objects.filter(pk=account_id).first()
        if client is None:
            return JsonResponse(
                {"ok": False, "error": "Client not found."}, status=404
            )

    receipt = None
    if receipt_id:
        from shops.models import ShopReceipt, ShopReceiptKind, ShopReceiptStatus

        receipt_qs = ShopReceipt.objects.filter(
            pk=receipt_id,
            kind=ShopReceiptKind.CREDIT,
        )
        receipt_qs = (
            receipt_qs.filter(client__isnull=True)
            if walkin
            else receipt_qs.filter(client_id=client.pk)
        )
        receipt = receipt_qs.exclude(
            status=ShopReceiptStatus.CANCELLED
        ).first()
        if receipt is None:
            return JsonResponse(
                {"ok": False, "error": "Credit receipt not found for this client."},
                status=404,
            )

    phone = (
        request.POST.get("phone")
        or (receipt.client_phone if receipt is not None else "")
        or (client.phone_number if client else "")
        or ""
    ).strip()
    if not phone:
        return JsonResponse(
            {"ok": False, "error": "Client phone is required for M-Pesa STK Push."},
            status=400,
        )

    client_name = client.full_name if client else "Walk-in"
    account_reference = f"CR{client.pk}" if client else "CR-WALKIN"
    description = f"Credit {client_name}"[:40]
    if receipt is not None:
        account_reference = f"R{receipt.pk}"[:12]
        description = f"{receipt.receipt_number} {client_name}"[:40]

    try:
        payment = initiate_stk_push(
            purpose="credit",
            amount=request.POST.get("amount"),
            phone=phone,
            account_reference=account_reference,
            description=description,
            profile=profile,
            account_kind="credit",
            account_id=client.pk if client else None,
            receipt=receipt,
            request=request,
        )
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=400)

    return JsonResponse(
        {
            "ok": True,
            "message": "STK Push sent. Ask the customer to enter their M-Pesa PIN.",
            **stk_payment_payload(payment),
        }
    )


@active_employee_required
@require_GET
def analytics_account_pay_stk_status(request, role_segment, payment_id):
    """Poll STK status for analytics account payments."""
    from shops.daraja_stk import get_stk_payment, refresh_stk_payment_if_pending, stk_payment_payload

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")
    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return JsonResponse({"ok": False, "error": "Wrong portal."}, status=403)

    payment = get_stk_payment(payment_id)
    if payment is None:
        return JsonResponse({"ok": False, "error": "STK payment not found."}, status=404)
    payment = refresh_stk_payment_if_pending(payment)
    return JsonResponse({"ok": True, **stk_payment_payload(payment)})


@active_employee_required
@require_POST
def analytics_client_credit_follow_up(request, role_segment, client_id):
    """Set the follow-up date for a client's whole credit account."""
    from .module_permissions import require_module_permission

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return JsonResponse({"ok": False, "error": "Wrong portal."}, status=403)

    denied = require_module_permission(
        request, profile, "analytics", "clients", as_json=True
    )
    if denied is not None:
        from .module_permissions import employee_may

        if not employee_may(profile, "analytics", "credits"):
            return denied

    try:
        result = update_client_credit_follow_up_date(
            profile=profile,
            client_id=client_id,
            credit_follow_up_date=request.POST.get("credit_follow_up_date") or "",
        )
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=400)

    return JsonResponse(result)


@active_employee_required
@require_POST
def analytics_client_credit_acknowledge(request, role_segment, client_id):
    """Manually send the credit-account acknowledgment message to a client."""
    from .module_permissions import require_module_permission

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return JsonResponse({"ok": False, "error": "Wrong portal."}, status=403)

    denied = require_module_permission(
        request, profile, "analytics", "clients", as_json=True
    )
    if denied is not None:
        from .module_permissions import employee_may

        if not employee_may(profile, "analytics", "credits"):
            return denied

    from .analytics_services import acknowledge_client_credit

    try:
        result = acknowledge_client_credit(
            profile=profile,
            client_id=client_id,
        )
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=400)

    return JsonResponse(result)


def _analytics_receipt_shop_access(profile, shop_id):
    """Resolve a shop the analytics viewer may open receipts for."""
    from items.services import actionable_shops_for_profile
    from shops.models import Shop

    shop_ids = {shop.pk for shop in actionable_shops_for_profile(profile)}
    if int(shop_id) not in shop_ids:
        return None
    return Shop.objects.filter(
        pk=shop_id, is_hidden=False, is_suspended=False
    ).first()


def _analytics_role_or_error(request, role_segment, *, as_json=False):
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        from django.http import Http404

        raise Http404("Role portal not found.")
    expected = role_url_segment(profile.role)
    if role_segment != expected:
        if as_json:
            return profile, JsonResponse(
                {"ok": False, "error": "Wrong portal."}, status=403
            )
        return profile, redirect(
            request.path.replace(f"/{role_segment}/", f"/{expected}/", 1)
        )
    return profile, None


@active_employee_required
@require_GET
def analytics_receipt_detail(request, role_segment, shop_id, receipt_id):
    """JSON receipt detail for analytics return/reprint modal."""
    from .module_permissions import require_module_permission
    from shops.services import get_shop_receipt_detail, stamp_receipt_role_checks

    profile, err = _analytics_role_or_error(request, role_segment, as_json=True)
    if err is not None:
        return err

    denied = require_module_permission(
        request, profile, "analytics", "receipts", as_json=True
    )
    if denied is not None:
        from .module_permissions import employee_may

        if not (
            employee_may(profile, "analytics", "confirm-receipts")
            or employee_may(profile, "analytics", "return-receipts")
        ):
            return denied

    shop = _analytics_receipt_shop_access(profile, shop_id)
    if shop is None:
        return JsonResponse({"ok": False, "error": "Shop not found."}, status=404)

    try:
        payload = get_shop_receipt_detail(
            shop=shop,
            receipt_id=receipt_id,
            source=request.GET.get("source") or "pos",
        )
        stamp_receipt_role_checks(
            payload, profile=profile, shop=shop, receipt_id=receipt_id
        )
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=404)

    from .module_permissions import employee_may

    if isinstance(payload.get("receipt"), dict):
        payload["receipt"]["can_change_kind"] = employee_may(
            profile, "analytics", "change-receipt-type"
        )
        from shops.services import get_effective_pos_settings

        pos = get_effective_pos_settings(shop)
        collect = bool(getattr(pos, "enable_client_data", True))
        payload["receipt"]["collect_client_data"] = collect
        payload["receipt"]["require_client_name"] = collect and bool(
            getattr(pos, "require_client_name", False)
        )
        payload["receipt"]["require_client_phone"] = collect and bool(
            getattr(pos, "require_client_phone", False)
        )
        from communications.automations import credit_whatsapp_required

        payload["receipt"]["credit_whatsapp_required"] = bool(
            credit_whatsapp_required()
        )
    if not employee_may(profile, "analytics", "return-receipts"):
        payload["can_return"] = False
        payload["can_cancel"] = False
        # Confirmed receipts may only be reverted under the same return toggle.
        if payload.get("status") == "confirmed":
            payload["can_set_pending"] = False
    return JsonResponse(payload)


@active_employee_required
@require_POST
def analytics_receipt_confirm(request, role_segment, shop_id, receipt_id):
    """Confirm a pending receipt from confirm-receipts (staff 6-digit ID required)."""
    import json

    from .module_permissions import require_module_permission
    from .services import (
        invalid_staff_code_message,
        verify_active_employee_code,
    )
    from shops.services import confirm_receipt_review, stamp_receipt_role_checks

    profile, err = _analytics_role_or_error(request, role_segment, as_json=True)
    if err is not None:
        return err

    denied = require_module_permission(
        request, profile, "analytics", "confirm-receipts", as_json=True
    )
    if denied is not None:
        return denied

    shop = _analytics_receipt_shop_access(profile, shop_id)
    if shop is None:
        return JsonResponse({"ok": False, "error": "Shop not found."}, status=404)

    try:
        if request.content_type and "application/json" in request.content_type:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        else:
            payload = request.POST
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse(
            {"ok": False, "error": "Invalid confirm payload."}, status=400
        )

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
    denied = require_module_permission(
        request, authorising, "my-shop", "receipts", as_json=True
    )
    if denied is not None:
        return denied

    receipt_kind = (payload.get("receipt_kind") or "").strip().lower()
    if receipt_kind:
        from shops.models import ShopReceipt

        current_kind = (
            ShopReceipt.objects.filter(pk=receipt_id, shop=shop)
            .values_list("kind", flat=True)
            .first()
        )
        if receipt_kind != (current_kind or ""):
            # Changing the receipt type is a separate elevated toggle.
            denied = require_module_permission(
                request,
                profile,
                "analytics",
                "change-receipt-type",
                as_json=True,
            )
            if denied is not None:
                return denied
            try:
                from shops.services import change_shop_receipt_kind

                result = change_shop_receipt_kind(
                    shop=shop,
                    receipt_id=receipt_id,
                    actor=authorising,
                    target=receipt_kind,
                    credit_due_date=payload.get("credit_due_date") or "",
                    payment_method=(
                        payload.get("payment_method") or ""
                    ).strip(),
                    cash_amount=payload.get("cash_amount") or None,
                    mpesa_amount=payload.get("mpesa_amount") or None,
                    card_amount=payload.get("card_amount") or None,
                    till_amount=payload.get("till_amount") or None,
                    mpesa_receipt_number=(
                        payload.get("mpesa_receipt_number") or ""
                    ).strip(),
                    payment_at=(payload.get("payment_at") or "").strip()
                    or None,
                    client_name=payload.get("client_name"),
                    client_phone=payload.get("client_phone"),
                )
            except ValidationError as exc:
                message = (
                    "; ".join(exc.messages)
                    if hasattr(exc, "messages")
                    else str(exc)
                )
                return JsonResponse(
                    {"ok": False, "error": message}, status=400
                )
            return JsonResponse(result)

    try:
        result = confirm_receipt_review(
            shop=shop,
            receipt_id=receipt_id,
            actor=authorising,
            mpesa_receipt_number=(
                payload.get("mpesa_receipt_number") or ""
            ).strip(),
            payment_at=(payload.get("payment_at") or "").strip() or None,
            amount=payload.get("amount") or None,
            payment_method=(payload.get("payment_method") or "").strip(),
            cash_amount=payload.get("cash_amount") or None,
            mpesa_amount=payload.get("mpesa_amount") or None,
            card_amount=payload.get("card_amount") or None,
            till_amount=payload.get("till_amount") or None,
        )
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=400)
    stamp_receipt_role_checks(
        result, profile=profile, shop=shop, receipt_id=receipt_id
    )
    return JsonResponse(result)


@active_employee_required
@require_POST
def analytics_receipt_role_uncheck(request, role_segment, shop_id, receipt_id):
    """Remove the authorising role's check (independent confirmation mode)."""
    import json

    from .module_permissions import require_module_permission
    from .services import (
        invalid_staff_code_message,
        verify_active_employee_code,
    )
    from shops.models import ShopReceipt
    from shops.services import (
        get_shop_receipt_detail,
        independent_receipt_confirmation_enabled,
        remove_receipt_role_confirmation,
        stamp_receipt_role_checks,
    )

    profile, err = _analytics_role_or_error(request, role_segment, as_json=True)
    if err is not None:
        return err

    denied = require_module_permission(
        request, profile, "analytics", "confirm-receipts", as_json=True
    )
    if denied is not None:
        return denied

    if not independent_receipt_confirmation_enabled():
        return JsonResponse(
            {
                "ok": False,
                "error": "Independent receipt confirmation is off.",
            },
            status=400,
        )

    shop = _analytics_receipt_shop_access(profile, shop_id)
    if shop is None:
        return JsonResponse({"ok": False, "error": "Shop not found."}, status=404)

    try:
        if request.content_type and "application/json" in request.content_type:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        else:
            payload = request.POST
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse(
            {"ok": False, "error": "Invalid payload."}, status=400
        )

    # Removing a role's check needs a staff code from that role — the same
    # authorisation pattern as confirming.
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
    denied = require_module_permission(
        request, authorising, "my-shop", "receipts", as_json=True
    )
    if denied is not None:
        return denied

    receipt = ShopReceipt.objects.filter(pk=receipt_id, shop=shop).first()
    if receipt is None:
        return JsonResponse(
            {"ok": False, "error": "Receipt not found."}, status=404
        )

    removed = remove_receipt_role_confirmation(
        receipt=receipt, role=authorising.role
    )
    try:
        result = get_shop_receipt_detail(shop=shop, receipt_id=receipt_id)
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=404)
    stamp_receipt_role_checks(
        result, profile=profile, shop=shop, receipt_id=receipt_id
    )
    role_label = (
        authorising.get_role_display()
        if hasattr(authorising, "get_role_display")
        else authorising.role
    )
    result["ok"] = True
    result["message"] = (
        f"{receipt.receipt_number} {role_label} check removed."
        if removed
        else f"No {role_label} check on {receipt.receipt_number}."
    )
    return JsonResponse(result)


@active_employee_required
@require_POST
def analytics_receipt_cancel(request, role_segment, shop_id, receipt_id):
    """Cancel a pending receipt from the confirm-receipts page."""
    from .module_permissions import require_module_permission
    from shops.services import cancel_pending_shop_receipt

    profile, err = _analytics_role_or_error(request, role_segment, as_json=True)
    if err is not None:
        return err

    denied = require_module_permission(
        request, profile, "analytics", "confirm-receipts", as_json=True
    )
    if denied is not None:
        return denied

    # Cancelling restocks the remaining lines — same capability as returning.
    denied = require_module_permission(
        request, profile, "analytics", "return-receipts", as_json=True
    )
    if denied is not None:
        return denied

    shop = _analytics_receipt_shop_access(profile, shop_id)
    if shop is None:
        return JsonResponse({"ok": False, "error": "Shop not found."}, status=404)

    try:
        result = cancel_pending_shop_receipt(
            shop=shop, receipt_id=receipt_id, actor=profile
        )
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=400)
    return JsonResponse(result)


@active_employee_required
@require_POST
def analytics_receipt_set_status(request, role_segment, shop_id, receipt_id):
    """Set a sales receipt to pending, confirmed, or cancelled."""
    from .module_permissions import require_module_permission
    from shops.services import (
        set_confirm_receipt_status,
        stamp_receipt_role_checks,
    )

    profile, err = _analytics_role_or_error(request, role_segment, as_json=True)
    if err is not None:
        return err

    denied = require_module_permission(
        request, profile, "analytics", "confirm-receipts", as_json=True
    )
    if denied is not None:
        return denied

    status = request.POST.get("status") or ""
    try:
        from shops.models import ShopReceipt, ShopReceiptStatus
        from shops.services import _resolve_confirm_receipt_status

        target_status = _resolve_confirm_receipt_status(status)
        cancelling = target_status == ShopReceiptStatus.CANCELLED
    except Exception:
        target_status = None
        cancelling = False
    if cancelling:
        # Setting a receipt to cancelled restocks it — same as a return.
        denied = require_module_permission(
            request, profile, "analytics", "return-receipts", as_json=True
        )
        if denied is not None:
            return denied

    shop = _analytics_receipt_shop_access(profile, shop_id)
    if shop is None:
        return JsonResponse({"ok": False, "error": "Shop not found."}, status=404)

    if target_status != ShopReceiptStatus.CONFIRMED:
        current_status = (
            ShopReceipt.objects.filter(pk=receipt_id, shop=shop)
            .values_list("status", flat=True)
            .first()
        )
        if current_status == ShopReceiptStatus.CONFIRMED:
            # Undoing a confirmed receipt is held to the same elevated
            # toggle as returns/cancels.
            denied = require_module_permission(
                request, profile, "analytics", "return-receipts", as_json=True
            )
            if denied is not None:
                return denied

    mpesa_receipt_number = (request.POST.get("mpesa_receipt_number") or "").strip()
    payment_at = (request.POST.get("payment_at") or "").strip()
    amount = (request.POST.get("amount") or "").strip()
    payment_method = (request.POST.get("payment_method") or "").strip()
    cash_amount = (request.POST.get("cash_amount") or "").strip()
    mpesa_amount = (request.POST.get("mpesa_amount") or "").strip()
    card_amount = (request.POST.get("card_amount") or "").strip()
    till_amount = (request.POST.get("till_amount") or "").strip()
    try:
        result = set_confirm_receipt_status(
            shop=shop,
            receipt_id=receipt_id,
            actor=profile,
            status=status,
            mpesa_receipt_number=mpesa_receipt_number,
            payment_at=payment_at or None,
            amount=amount or None,
            payment_method=payment_method,
            cash_amount=cash_amount or None,
            mpesa_amount=mpesa_amount or None,
            card_amount=card_amount or None,
            till_amount=till_amount or None,
        )
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=400)
    stamp_receipt_role_checks(
        result, profile=profile, shop=shop, receipt_id=receipt_id
    )
    return JsonResponse(result)


@active_employee_required
@require_POST
def analytics_receipt_return(request, role_segment, shop_id, receipt_id):
    """Return items from a receipt opened in analytics (staff ID required)."""
    import json

    from employees.module_permissions import require_module_permission
    from employees.services import verify_active_employee_code
    from shops.services import return_shop_receipt_items

    profile, err = _analytics_role_or_error(request, role_segment, as_json=True)
    if err is not None:
        return err

    denied = require_module_permission(
        request, profile, "analytics", "return-receipts", as_json=True
    )
    if denied is not None:
        return denied

    shop = _analytics_receipt_shop_access(profile, shop_id)
    if shop is None:
        return JsonResponse({"ok": False, "error": "Shop not found."}, status=404)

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

    actor = verify_active_employee_code(payload.get("login_code"))
    if actor is None:
        return JsonResponse(
            {"ok": False, "error": "Enter a valid active staff 6-digit ID."},
            status=403,
        )
    denied = require_module_permission(
        request, actor, "my-shop", "return_receipt", as_json=True
    )
    if denied is not None:
        return denied

    try:
        result = return_shop_receipt_items(
            shop=shop, receipt_id=receipt_id, payload=payload
        )
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=400)
    return JsonResponse(result)


@active_employee_required
@require_POST
def analytics_receipt_verify_login(request, role_segment):
    """Validate staff 6-digit ID before confirming an analytics receipt return."""
    from employees.module_permissions import my_shop_capabilities
    from employees.services import verify_active_employee_code

    profile, err = _analytics_role_or_error(request, role_segment, as_json=True)
    if err is not None:
        return err

    code = (
        request.POST.get("login_code") or request.POST.get("employee_code") or ""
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
            "capabilities": my_shop_capabilities(authorising),
        }
    )
