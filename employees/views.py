import re
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from items.views import (
    item_management,
    item_management_catalog,
    item_management_price_list,
    stock_management,
    stock_management_catalog,
    stock_management_print,
    stock_serial_detail,
    stock_serial_history,
    stock_serial_return_client,
)
from shops.services import (
    communications_settings_as_dict,
    daraja_settings_as_dict,
    developer_payment_settings_as_dict,
    get_communications_settings,
    get_company_pos_settings,
    get_company_display_name,
    client_phone_for_receipt,
    get_company_profile,
    get_company_theme,
    get_main_website_shop,
    get_company_working_hours_settings,
    set_company_theme,
    update_main_website_settings,
    get_daraja_settings,
    get_developer_payment_settings,
    mark_developer_subscription_paid,
    pos_settings_as_dict,
    pos_toggle_enabled,
    preview_receipt_number,
    receipt_font_style,
    receipt_qr_for_settings,
    set_communications_setting,
    set_company_delivery_amount,
    set_company_pos_setting,
    set_company_tax_percent,
    set_employee_session_timeout_minutes,
    set_shop_session_timeout_minutes,
    set_daraja_environment,
    set_daraja_stk_enabled,
    set_shop_stk_push_enabled,
    set_stk_provider,
    stk_shop_activation_status,
    stock_mode_of,
    update_nexus_stk_settings,
    apply_receipt_copy,
    receipt_accepted_payment_methods_label,
    receipt_maintainer_line,
    receipt_print_copies,
    receipt_return_notice_line,
    set_maintainer_phone,
    set_return_notice_text,
    set_mpesa_payment_details,
    set_receipt_font_style,
    set_receipt_number_formats,
    set_receipt_paper_width,
    set_receipt_qr_settings,
    update_company_and_shop_profiles,
    list_shop_profile_rows,
    list_active_shops,
    list_working_hours_shop_rows,
    active_shop_count,
    save_working_hours_settings,
    set_working_hours_enabled,
    update_shop_working_hours_from_post,
    update_daraja_settings,
    update_developer_payment_settings,
    update_twilio_settings,
    update_message_channel_settings,
    update_sms_settings,
)
from shops.views import shop_management

from .access import (
    SESSION_ACTIVE_ROLE_KEY,
    SESSION_ACTING_SHOP_KEY,
    active_employee_required,
    get_profile,
    get_profile_for_request,
    profile_support_pass,
    redirect_to_role_home,
    refresh_effective_role,
    role_home_url_name,
    role_required,
    role_from_url_segment,
    role_url_segment,
    store_profile_session,
)
from .analytics_views import analytics_dashboard
from communications.views import communications_dashboard
from .countries import COUNTRY_DIAL_CODES
from .hr_views import hr_management_page
from .models import EmployeeProfile, EmployeeRole, EmployeeStatus, FULL_STOCK_WORKFLOW_ROLES, SHOP_ALLOCATION_ROLES, SHOP_ASSIGNABLE_ROLES, join_extra_roles
from .pagination import page_url, pagination_links, redirect_query_page
from .services import (
    EMPLOYEE_ID_RE,
    EMPTY_EMPLOYEE_FORM,
    build_employee_analytics,
    build_employee_performance,
    delete_employee,
    employee_form_data_from_post,
    employee_id_is_taken,
    mark_employee_id_taken,
    register_employee,
    validate_employee_registration,
)
from .throttle import rate_limit
from .workspace import (
    CASHIER_SIDEBAR_LINKS,
    DAY_REPORT_SECTION_TOGGLES,
    DAY_REPORT_STATUS_MODES,
    ROLE_PAGE_META,
    SELL_POPUP_TOGGLES,
    buy_stock_modal_context,
    cashier_day_report_section_key_from_field,
    cashier_day_summaries_context,
    cashier_sell_key_from_field,
    cashier_sell_pref_enabled,
    cashier_sell_pref_field,
    cashier_sidebar_key_from_field,
    cashier_sidebar_pref_enabled,
    cashier_sidebar_pref_field,
    daily_sales_target,
    day_report_section_enabled,
    day_report_status_mode,
    day_report_status_mode_from_field,
    day_report_status_pref_field,
    get_dashboard_module,
    get_settings_section,
    get_settings_sections,
    prepayment_modal_context,
    sell_modal_context,
    set_cashier_day_report_section_pref,
    set_cashier_sell_pref,
    set_cashier_sidebar_pref,
    set_daily_sales_target,
    set_day_report_status_pref,
    settings_section_url,
    sidebar_for_cashier_settings,
    sidebar_for_cashier_shop_day,
    sidebar_for_employee_clock,
    sidebar_for_marketing_links,
    sidebar_for_module,
    sidebar_for_prepayments,
    sidebar_for_profile,
    sidebar_for_rider,
    sidebar_for_role_dashboard,
    sidebar_for_settings,
    sidebar_for_super_admin,
)


def _redirect_after_employee_access_update(request, list_page=None):
    return_to = request.POST.get("return_to", "").strip()
    page_number = int(list_page) if list_page else 1

    if return_to == "hr_approvals":
        profile = get_profile_for_request(request)
        segment = role_url_segment(profile.role)
        return redirect(
            page_url(
                "hr_employee_approvals",
                page_number,
                url_kwargs={"role_segment": segment},
            )
        )

    if return_to == "hr_authorizations":
        profile = get_profile_for_request(request)
        segment = role_url_segment(profile.role)
        url = reverse(
            "employees:hr_section",
            kwargs={"role_segment": segment, "section": "authorizations"},
        )
        if page_number > 1:
            url = f"{url}?page={page_number}"
        return redirect(url)

    profile = get_profile_for_request(request)
    if profile is not None and profile.role != EmployeeRole.SUPER_ADMIN:
        segment = role_url_segment(profile.role)
        return redirect(
            page_url(
                "hr_employee_approvals",
                page_number,
                url_kwargs={"role_segment": segment},
            )
        )

    return redirect(
        page_url("role_super_admin", page_number, fragment="employee-access")
    )


def _render_role_page(request, expected_role):
    profile = get_profile_for_request(request)
    meta = ROLE_PAGE_META[expected_role]
    context = {
        "profile": profile,
        "meta": meta,
        "role_label": profile.get_role_display(),
        "status_label": profile.get_status_display(),
        "page_sidebar": sidebar_for_role_dashboard(expected_role, profile=profile),
    }
    if expected_role == EmployeeRole.COMPANY_STORE_MANAGER:
        from .module_permissions import employee_may
        from .store_stock_views import item_stock_tracking_enabled

        if item_stock_tracking_enabled() and employee_may(
            profile, "stock-management", "report"
        ):
            from .analytics_services import _date_filter_context

            date_filter = _date_filter_context(
                request, allow_all_time=True, default_all_time=True
            )
            context.update(
                {
                    "store_report": {
                        "form_url": reverse("employees:store_stock_report"),
                        "item_search_url": reverse(
                            "employees:store_stock_item_search"
                        ),
                    },
                    **{
                        key: date_filter[key]
                        for key in (
                            "report_range",
                            "report_date_value",
                            "report_date_from",
                            "report_date_to",
                            "report_month_value",
                            "report_year_value",
                            "time_filter_enabled",
                            "report_time_from",
                            "report_time_to",
                        )
                    },
                }
            )
    if expected_role == EmployeeRole.SHOP_CASHIER:
        context.update(sell_modal_context(request, profile))
        context.update(buy_stock_modal_context(request, profile))
        context.update(cashier_day_summaries_context(request, profile))
    return render(request, "employees/role_home.html", context)


@active_employee_required
def legacy_communications_redirect(request, role_segment):
    """Old /…/communications/ bookmarks → communication settings."""
    profile = get_profile_for_request(request)
    return redirect(
        settings_section_url(profile.role, "communication-settings")
    )


@active_employee_required
def legacy_settings_communications_redirect(request, **_kwargs):
    """Old /settings/communications/ → /settings/communication-settings/."""
    profile = get_profile_for_request(request)
    return redirect(
        settings_section_url(profile.role, "communication-settings")
    )


@active_employee_required
def legacy_settings_redirect(request):
    """Old /employees/settings/ → role-scoped settings home."""
    profile = get_profile_for_request(request)
    return redirect(
        "employees:role_settings",
        role_segment=role_url_segment(profile.role),
    )


@active_employee_required
def legacy_settings_section_redirect(request, section):
    """Old /employees/settings/<section>/ → role-scoped settings section."""
    profile = get_profile_for_request(request)
    return redirect(
        "employees:role_settings_section",
        role_segment=role_url_segment(profile.role),
        section=section,
    )


def legacy_shop_login_redirect(request):
    """Stray /employees/shops/login/ hits → landing page."""
    return redirect("core:landing")


@active_employee_required
def workspace_module(request, role_segment, module_slug):
    from .module_permissions import module_entry_allowed, permission_denied_response

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")

    expected_segment = role_url_segment(profile.role)
    if role_segment != expected_segment:
        return redirect(
            "employees:workspace_module",
            role_segment=expected_segment,
            module_slug=module_slug,
        )

    module = get_dashboard_module(module_slug, profile.role)
    if module is None:
        raise Http404("Module not found.")

    if not module_entry_allowed(request, profile, module_slug):
        return permission_denied_response(
            request,
            profile,
            message=f"You do not have permission to access {module['label']}.",
        )

    if module_slug == "whatsapp":
        return redirect(
            "employees:role_settings_section",
            role_segment=expected_segment,
            section="communication-settings",
        )

    page_sidebar = sidebar_for_module(profile.role, module_slug, profile=profile)
    meta = {
        "title": module["label"],
        "headline": module["label"],
        "summary": module["summary"],
        "icon": module["icon"],
    }

    if module_slug == "item-management":
        from employees.workspace import sidebar_for_item_management

        item_mode = (request.GET.get("mode") or "view").strip().lower()
        if item_mode not in {
            "view",
            "discounts",
            "activity-audits",
            "suspended",
            "images",
        }:
            item_mode = "view"
        page_sidebar = sidebar_for_item_management(
            profile.role, profile=profile, active_mode=item_mode
        )
        return item_management(request, profile, meta, module, page_sidebar)

    if module_slug == "stock-management":
        return stock_management(request, profile, meta, module, page_sidebar)

    if module_slug == "hr-management":
        return hr_management_page(request, role_segment=role_segment)

    if module_slug == "shop-management":
        return shop_management(request, profile, meta, module, page_sidebar)

    if module_slug == "analytics":
        return analytics_dashboard(request, profile, meta, module, page_sidebar)

    return render(
        request,
        "employees/module_placeholder.html",
        {
            "profile": profile,
            "meta": meta,
            "module": module,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": page_sidebar,
        },
    )


@active_employee_required
@require_GET
def stock_management_catalog_proxy(request, role_segment):
    """JSON catalog for stock-management action modes."""
    return stock_management_catalog(request, role_segment)


@active_employee_required
@require_GET
def stock_management_print_proxy(request, role_segment):
    """Printable stock list for stock-management."""
    return stock_management_print(request, role_segment)


@active_employee_required
@require_GET
def stock_serial_detail_page(request, role_segment, item_id):
    """Serial numbers for one stock item (in stock vs sold)."""
    from employees.access import (
        get_profile_for_request,
        redirect_to_role_home,
        role_from_url_segment,
        role_url_segment,
    )
    from employees.models import EmployeeRole
    from employees.module_permissions import require_module_permission
    from employees.workspace import get_dashboard_module

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:stock_serial_detail",
            role_segment=expected,
            item_id=item_id,
        )

    module = get_dashboard_module("stock-management", profile.role)
    if module is None:
        raise Http404("Module not found.")

    denied = require_module_permission(request, profile, "stock-management", "serials")
    if denied is not None:
        return denied

    if profile.role not in FULL_STOCK_WORKFLOW_ROLES:
        return redirect_to_role_home(profile)

    meta = {
        "title": module["label"],
        "headline": module["label"],
        "summary": module["summary"],
        "icon": module["icon"],
    }
    return stock_serial_detail(request, profile, meta, module, item_id)


@active_employee_required
@require_http_methods(["GET", "POST"])
def stock_serial_history_page(request, role_segment, item_id, serial_number):
    """Movement history for one serial number from registration to now."""
    denied, profile, meta, module_or_expected = _stock_serials_page_guard(
        request, role_segment
    )
    if denied is not None:
        return denied
    if profile is None:
        return redirect(
            "employees:stock_serial_history",
            role_segment=module_or_expected,
            item_id=item_id,
            serial_number=serial_number,
        )
    return stock_serial_history(
        request, profile, meta, module_or_expected, item_id, serial_number
    )


def _stock_serials_page_guard(request, role_segment):
    """Shared auth/permission gate for serial return client pages."""
    from employees.access import (
        get_profile_for_request,
        redirect_to_role_home,
        role_from_url_segment,
        role_url_segment,
    )
    from employees.models import EmployeeRole
    from employees.module_permissions import require_module_permission
    from employees.workspace import get_dashboard_module

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")

    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return None, None, None, expected

    module = get_dashboard_module("stock-management", profile.role)
    if module is None:
        raise Http404("Module not found.")

    denied = require_module_permission(request, profile, "stock-management", "serials")
    if denied is not None:
        return denied, None, None, None

    if profile.role not in FULL_STOCK_WORKFLOW_ROLES:
        return redirect_to_role_home(profile), None, None, None

    meta = {
        "title": module["label"],
        "headline": module["label"],
        "summary": module["summary"],
        "icon": module["icon"],
    }
    return None, profile, meta, module


@active_employee_required
@require_http_methods(["GET", "POST"])
def stock_serial_return_client_page(request, role_segment, client_id):
    """Returned serial items for one registered client."""
    denied, profile, meta, module_or_expected = _stock_serials_page_guard(
        request, role_segment
    )
    if denied is not None:
        return denied
    if profile is None:
        return redirect(
            "employees:stock_serial_return_client",
            role_segment=module_or_expected,
            client_id=client_id,
        )
    return stock_serial_return_client(
        request, profile, meta, module_or_expected, client_id=client_id
    )


@active_employee_required
@require_http_methods(["GET", "POST"])
def stock_serial_return_guest_page(request, role_segment):
    """Returned serial items for a walk-in client (phone/name)."""
    denied, profile, meta, module_or_expected = _stock_serials_page_guard(
        request, role_segment
    )
    if denied is not None:
        return denied
    if profile is None:
        return redirect(
            "employees:stock_serial_return_guest",
            role_segment=module_or_expected,
        )
    return stock_serial_return_client(
        request,
        profile,
        meta,
        module_or_expected,
        guest_phone=request.GET.get("phone") or "",
        guest_name=request.GET.get("name") or "",
    )


@active_employee_required
@require_GET
def item_management_catalog_proxy(request, role_segment):
    """JSON catalog for item-management list."""
    return item_management_catalog(request, role_segment)


def item_management_price_list_proxy(request, role_segment):
    """Printable / downloadable item price list."""
    return item_management_price_list(request, role_segment)


def _safe_login_next(request, raw_next):
    """Return an internal next path when it is safe to redirect after login."""
    candidate = (raw_next or "").strip()
    if not candidate:
        return ""
    if url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return ""


@rate_limit("login", methods=("POST",))
@require_http_methods(["GET", "POST"])
def employee_login(request):
    from .portal_auth import (
        begin_employee_session,
        render_portal_login,
    )

    next_url = _safe_login_next(
        request,
        request.POST.get("next") if request.method == "POST" else request.GET.get("next"),
    )

    # ?switch=1 (or a posted switch flag) forces the login form even when an
    # employee session already exists, so a second tab can sign in instead of
    # being auto-redirected into the current session.
    switching = request.GET.get("switch") or request.POST.get("switch")

    # GET only: a POST means the user actively submitted the form — the typed
    # credentials are an explicit sign-in (or account switch), never an
    # auto-resume of the current session.
    if request.method == "GET" and request.user.is_authenticated and not switching:
        profile = get_profile_for_request(request)
        if profile and profile.is_active_employee:
            if next_url:
                return redirect(next_url)
            return redirect_to_role_home(profile)
        if profile and profile.status == EmployeeStatus.PENDING_APPROVAL:
            return redirect("employees:pending")
        from .portal_auth import end_employee_session

        end_employee_session(request)

    # Viewing the login form must not end an existing shop portal session.
    # Successful employee sign-in also leaves any shop portal session intact.

    error = None
    username = ""
    if request.method == "POST":
        username = re.sub(r"\D+", "", request.POST.get("username", ""))[:6]
        password = request.POST.get("password", "")
        if len(username) != 6:
            error = "Enter your 6-digit employee ID."
        else:
            user = authenticate(request, username=username, password=password)
            if user is None:
                error = "Invalid employee ID or password. Please try again."
            else:
                profile = get_profile(user)
                if profile is None:
                    error = "No employee profile found for this account."
                elif profile.status == EmployeeStatus.PENDING_APPROVAL:
                    error = (
                        "Your account is pending approval. "
                        "You can sign in once an administrator activates you."
                    )
                elif profile.status == EmployeeStatus.SUSPENDED:
                    error = "Your account is suspended. Contact your administrator."
                elif profile.status != EmployeeStatus.ACTIVE:
                    error = "Your account is not active. Contact your administrator."
                else:
                    begin_employee_session(request, user, profile)
                    if len(profile.role_values()) > 1:
                        picker_url = reverse("employees:select_role")
                        if next_url:
                            picker_url = (
                                f"{picker_url}?{urlencode({'next': next_url})}"
                            )
                        return redirect(picker_url)
                    if next_url:
                        return redirect(next_url)
                    return redirect_to_role_home(profile)

    return render_portal_login(
        request,
        login_mode="employee",
        employee_error=error,
        next_url=next_url,
        employee_username=username,
        switch=switching,
    )


@rate_limit("register")
@require_http_methods(["GET", "POST"])
def employee_register(request):
    if request.user.is_authenticated:
        profile = get_profile(request.user)
        if profile and profile.is_active_employee:
            return redirect_to_role_home(profile)
        if profile and profile.status == EmployeeStatus.PENDING_APPROVAL:
            return redirect("employees:pending")

    errors = []
    form_data = dict(EMPTY_EMPLOYEE_FORM)

    if request.method == "POST":
        form_data = employee_form_data_from_post(request.POST)
        password = request.POST.get("password", "")
        password_confirm = request.POST.get("password_confirm", "")
        profile_photo = request.FILES.get("profile_photo")
        errors = validate_employee_registration(
            form_data, password, password_confirm, profile_photo
        )

        if not errors:
            try:
                employee_id = register_employee(form_data, password, profile_photo)
                return redirect(
                    "employees:registration_submitted",
                    employee_id=employee_id,
                )
            except IntegrityError:
                mark_employee_id_taken(form_data["employee_id"])
                errors.append("That employee ID or email could not be registered. Try again.")

    return render(
        request,
        "employees/register.html",
        {
            "errors": errors,
            "form_data": form_data,
            "countries": COUNTRY_DIAL_CODES,
        },
    )


def registration_submitted(request, employee_id):
    return render(
        request,
        "employees/registration_submitted.html",
        {"employee_id": employee_id},
    )


def _employee_id_json_response(data, status=200):
    response = JsonResponse(data, status=status)
    response["Cache-Control"] = "private, max-age=120"
    return response


@rate_limit("check_employee_id")
@require_GET
def check_employee_id(request):
    """Live check whether a 6-digit employee code is available."""
    code = request.GET.get("code", "").strip()
    exclude = request.GET.get("exclude", "").strip()

    if not code:
        return _employee_id_json_response(
            {"available": None, "message": "Enter a 6-digit employee code."}
        )

    if not EMPLOYEE_ID_RE.match(code):
        return _employee_id_json_response(
            {
                "available": False,
                "message": "Employee code must be exactly 6 digits.",
            }
        )

    if exclude and EMPLOYEE_ID_RE.match(exclude) and code == exclude:
        return _employee_id_json_response(
            {
                "available": True,
                "message": f"Employee code {code} is already assigned to this employee.",
            }
        )

    if employee_id_is_taken(code, exclude_employee_id=exclude or None):
        return _employee_id_json_response(
            {
                "available": False,
                "message": f"Employee code {code} is not available. Choose another.",
            }
        )

    return _employee_id_json_response(
        {
            "available": True,
            "message": f"Employee code {code} is available.",
        }
    )


def pending_approval(request):
    return render(request, "employees/pending.html")


@active_employee_required
@require_http_methods(["GET", "POST"])
def employee_select_role(request):
    """Pick which of the employee's assigned roles to act as this session."""
    profile = get_profile_for_request(request)
    roles = profile.role_values()
    next_url = _safe_login_next(
        request,
        request.POST.get("next")
        if request.method == "POST"
        else request.GET.get("next"),
    )

    if len(roles) < 2:
        if next_url:
            return redirect(next_url)
        return redirect_to_role_home(profile)

    role_cards = [
        {
            "value": value,
            "label": EmployeeRole(value).label,
            "icon": ROLE_PAGE_META.get(value, ROLE_PAGE_META[EmployeeRole.EMPLOYEE])[
                "icon"
            ],
            "summary": ROLE_PAGE_META.get(
                value, ROLE_PAGE_META[EmployeeRole.EMPLOYEE]
            )["summary"],
            "current": value == profile.role,
        }
        for value in roles
    ]

    if request.method == "POST":
        chosen = (request.POST.get("role") or "").strip()
        if chosen not in roles:
            messages.error(request, "Choose one of your assigned roles.")
        else:
            shop_choices = _role_pick_shop_choices(profile, chosen)
            picked_shop_id = (request.POST.get("shop") or "").strip()
            picked_shop = next(
                (s for s in shop_choices if str(s.pk) == picked_shop_id),
                None,
            )
            if shop_choices and picked_shop is None:
                # Shop-scoped role with no allocation — ask which shop to work in.
                if picked_shop_id:
                    messages.error(request, "Choose a shop to work in.")
                return render(
                    request,
                    "employees/select_role.html",
                    {
                        "profile": profile,
                        "role_cards": role_cards,
                        "next_url": next_url,
                        "shop_step": {
                            "role": chosen,
                            "role_label": EmployeeRole(chosen).label,
                            "shops": shop_choices,
                        },
                    },
                )
            request.session[SESSION_ACTIVE_ROLE_KEY] = chosen
            if picked_shop is not None:
                request.session[SESSION_ACTING_SHOP_KEY] = str(picked_shop.pk)
            else:
                request.session.pop(SESSION_ACTING_SHOP_KEY, None)
            refresh_effective_role(request)
            if next_url:
                return redirect(next_url)
            return redirect(role_home_url_name(chosen))

    return render(
        request,
        "employees/select_role.html",
        {
            "profile": profile,
            "role_cards": role_cards,
            "next_url": next_url,
        },
    )


def _role_pick_shop_choices(profile, role):
    """Shops offered when a shop-scoped role pick has no allocated shops.

    Allocated employees are already scoped by their assignment, so the acting
    shop only applies while the profile has no active shop allocations.
    """
    if role not in SHOP_ASSIGNABLE_ROLES:
        return []
    if profile.assigned_shops.filter(
        is_hidden=False, is_suspended=False
    ).exists():
        return []
    from shops.models import Shop

    return list(
        Shop.objects.filter(is_hidden=False, is_suspended=False).order_by("name")
    )


@active_employee_required
def dashboard(request):
    """Entry point — send active employees to their role dashboard."""
    return redirect_to_role_home(get_profile_for_request(request))


def _employee_home_pagination(request, receipts_page):
    """Prev/next URLs for the receipts table, preserving the active filter."""
    links = {"previous_url": None, "next_url": None}
    if receipts_page.has_previous():
        query = request.GET.copy()
        query["page"] = receipts_page.previous_page_number()
        links["previous_url"] = f"?{query.urlencode()}"
    if receipts_page.has_next():
        query = request.GET.copy()
        query["page"] = receipts_page.next_page_number()
        links["next_url"] = f"?{query.urlencode()}"
    return links


@role_required(EmployeeRole.EMPLOYEE)
def role_employee(request):
    from shops.services import _shop_receipt_date_bounds

    profile = get_profile_for_request(request)
    receipt_filter = {
        "mode": (request.GET.get("filter") or "day").strip().lower(),
        "day": (request.GET.get("day") or "").strip(),
        "date_from": (request.GET.get("from") or "").strip(),
        "date_to": (request.GET.get("to") or "").strip(),
        "month": (request.GET.get("month") or "").strip(),
        "year": (request.GET.get("year") or "").strip(),
        "status": (request.GET.get("status") or "all").strip().lower(),
    }
    from shops.models import ShopReceiptStatus

    receipt_status = receipt_filter["status"]
    if receipt_status not in {
        ShopReceiptStatus.ACTIVE,
        ShopReceiptStatus.CONFIRMED,
        ShopReceiptStatus.CANCELLED,
    }:
        receipt_status = None
        receipt_filter["status"] = "all"
    receipt_bounds = None
    if receipt_filter["mode"] in {"day", "period", "month", "year"}:
        try:
            receipt_bounds = _shop_receipt_date_bounds(
                filter_mode=receipt_filter["mode"],
                day=receipt_filter["day"],
                date_from=receipt_filter["date_from"],
                date_to=receipt_filter["date_to"],
                month=receipt_filter["month"],
                year=receipt_filter["year"],
            )
        except ValidationError as exc:
            for error in exc.messages:
                messages.error(request, error)
            receipt_filter["mode"] = "all"
    else:
        receipt_filter["mode"] = "all"
    if receipt_filter["mode"] == "day" and not receipt_filter["day"]:
        receipt_filter["day"] = timezone.localdate().isoformat()
    period_label = ""
    if receipt_bounds is not None:
        start_d, end_d = receipt_bounds
        if receipt_filter["mode"] == "day":
            period_label = start_d.strftime("%d %b %Y")
        elif receipt_filter["mode"] == "month":
            period_label = start_d.strftime("%b %Y")
        elif receipt_filter["mode"] == "year":
            period_label = str(start_d.year)
        else:
            period_label = f"{start_d:%d %b %Y} – {end_d:%d %b %Y}"
    perf = build_employee_performance(
        profile,
        receipt_bounds=receipt_bounds,
        period_label=period_label,
        receipt_status=receipt_status,
        page=request.GET.get("page") or 1,
    )
    from .attendance import open_entry_for

    return render(
        request,
        "employees/employee_home.html",
        {
            "profile": profile,
            "meta": ROLE_PAGE_META[EmployeeRole.EMPLOYEE],
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "open_entry": open_entry_for(profile),
            "perf": perf,
            "receipts_page": perf["receipts_page"],
            "pagination": _employee_home_pagination(request, perf["receipts_page"]),
            "receipt_filter": receipt_filter,
            "receipts_filtered": receipt_bounds is not None,
            "period_label": period_label,
            "page_sidebar": sidebar_for_role_dashboard(
                EmployeeRole.EMPLOYEE, profile=profile
            ),
        },
    )


@role_required(EmployeeRole.EMPLOYEE)
def employee_my_analytics(request):
    from .analytics_services import _date_filter_context

    profile = get_profile_for_request(request)
    date_filter = _date_filter_context(request)
    return render(
        request,
        "employees/employee_analytics.html",
        {
            "profile": profile,
            "meta": {
                "title": "My analytics",
                "headline": "My analytics",
                "summary": (
                    "Your sales performance, items sold, trends, "
                    "and receipt statuses."
                ),
                "icon": "chart-line",
            },
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "stats": build_employee_analytics(
                profile, date_filter=date_filter
            ),
            **date_filter,
            "page_sidebar": sidebar_for_role_dashboard(
                EmployeeRole.EMPLOYEE,
                profile=profile,
                active_slug="my-analytics",
            ),
        },
    )


@active_employee_required
@require_http_methods(["GET", "POST"])
def employee_clock(request):
    from .attendance import (
        clock_in,
        clock_out,
        clock_summary,
        entries_for,
        open_entry_for,
    )

    profile = get_profile_for_request(request)
    if request.method == "POST":
        action = (request.POST.get("action") or "").strip().lower()
        open_entry = open_entry_for(profile)
        if action == "clock_in":
            if open_entry is not None:
                messages.error(request, "You are already clocked in.")
            else:
                clock_in(profile)
                messages.success(request, "Clocked in.")
        elif action == "clock_out":
            if open_entry is None:
                messages.error(request, "You are not clocked in.")
            else:
                clock_out(open_entry)
                messages.success(request, "Clocked out.")
        else:
            messages.error(request, "Unknown clock action.")
        return_to = (request.POST.get("next") or "").strip()
        if url_has_allowed_host_and_scheme(
            return_to, allowed_hosts={request.get_host()}
        ):
            return redirect(return_to)
        return redirect("employees:employee_clock")

    open_entry = open_entry_for(profile)
    summary = clock_summary(profile, open_entry=open_entry)
    entries_page = Paginator(entries_for(profile), 15).get_page(
        request.GET.get("page") or 1
    )
    now = timezone.now()
    today = timezone.localdate(now)
    longest_seconds = summary["longest_seconds"] or 1
    for entry in entries_page.object_list:
        end = entry.clock_out or now
        seconds = max(0, int((end - entry.clock_in).total_seconds()))
        entry.dur_pct = f"{min(100.0, seconds / longest_seconds * 100):.1f}"
        age = (today - entry.work_date).days
        entry.rel_label = {0: "Today", 1: "Yesterday"}.get(age, "")
    return render(
        request,
        "employees/employee_clock.html",
        {
            "profile": profile,
            "meta": {
                "title": "Clock in / out",
                "headline": "Clock in / out",
                "summary": "Track your work hours and review past records.",
                "icon": "clock",
            },
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "open_entry": open_entry,
            "clock": summary,
            "entries_page": entries_page,
            "pagination": _employee_home_pagination(request, entries_page),
            "page_sidebar": sidebar_for_employee_clock(profile),
        },
    )


@active_employee_required
@require_GET
def employee_clock_status(request):
    """Heartbeat for the compulsory clock-in check widget."""
    from .attendance import status_payload

    profile = get_profile_for_request(request)
    active = (request.GET.get("active") or "").strip() in ("1", "true", "yes")
    return JsonResponse(status_payload(profile, active=active))


@active_employee_required
@require_POST
def employee_clock_confirm(request):
    """Employee confirms they're still clocked in for the 6h check."""
    from .attendance import confirm_check

    profile = get_profile_for_request(request)
    return JsonResponse(confirm_check(profile))


@active_employee_required
@require_POST
def employee_clock_check_prompt(request):
    """Stamp that the confirm prompt was shown (starts the grace window)."""
    from .attendance import mark_check_prompted

    profile = get_profile_for_request(request)
    return JsonResponse(mark_check_prompted(profile))


@active_employee_required
@require_POST
def employee_clock_auto_out(request):
    """System clock-out for an idle, unconfirmed entry past the check."""
    from .attendance import auto_clock_out

    profile = get_profile_for_request(request)
    return JsonResponse(auto_clock_out(profile))


@role_required(EmployeeRole.EMPLOYEE)
@require_GET
def employee_receipt_detail(request, receipt_id):
    """Receipt preview payload for the eye-icon modal on the employee home.

    Scoped to receipts the signed-in employee created.
    """
    from shops.models import ShopReceipt
    from shops.services import get_shop_receipt_detail

    profile = get_profile_for_request(request)
    try:
        receipt = (
            ShopReceipt.objects.select_related("shop")
            .only("id", "shop_id")
            .get(pk=receipt_id, created_by=profile)
        )
    except ShopReceipt.DoesNotExist:
        return JsonResponse(
            {"ok": False, "error": "Receipt not found."}, status=404
        )
    try:
        payload = get_shop_receipt_detail(
            shop=receipt.shop, receipt_id=receipt.pk, source="pos"
        )
    except ValidationError as exc:
        return JsonResponse(
            {
                "ok": False,
                "error": exc.messages[0] if exc.messages else "Receipt not found.",
            },
            status=404,
        )
    return JsonResponse(payload)


@role_required(EmployeeRole.SUPER_ADMIN)
def role_super_admin(request, page=None):
    redirect_response = redirect_query_page(
        request, "role_super_admin", page, fragment="employee-access"
    )
    if redirect_response:
        return redirect_response

    profile = get_profile_for_request(request)
    meta = ROLE_PAGE_META[EmployeeRole.SUPER_ADMIN]
    queryset = (
        EmployeeProfile.objects.select_related("user")
        .only(
            "employee_id",
            "role",
            "status",
            "profile_photo",
            "phone_country_code",
            "phone_number",
            "user__username",
            "user__first_name",
            "user__last_name",
            "user__email",
        )
        .order_by("status", "employee_id")
    )
    paginator = Paginator(queryset, settings.EMPLOYEE_LIST_PAGE_SIZE)
    employees_page = paginator.get_page(page or 1)

    return render(
        request,
        "employees/super_admin.html",
        {
            "profile": profile,
            "meta": meta,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "role_segment": role_url_segment(profile.role),
            "employees_page": employees_page,
            "employees": employees_page.object_list,
            "role_choices": EmployeeRole.choices,
            "status_choices": EmployeeStatus.choices,
            "page_sidebar": sidebar_for_super_admin(profile=profile),
            "pagination": pagination_links(
                employees_page, "role_super_admin", fragment="employee-access"
            ),
        },
    )


@active_employee_required
@require_http_methods(["POST"])
def update_employee_access(request, role_segment, employee_id):
    """Update an employee's role and/or status (approvals + access table)."""
    from .module_permissions import require_module_permission

    profile = get_profile_for_request(request)
    denied = require_module_permission(
        request, profile, "hr-management", "approvals"
    )
    if denied is not None:
        return denied

    list_page = request.POST.get("list_page", "").strip()

    target = (
        EmployeeProfile.objects.select_related("user")
        .filter(employee_id=employee_id)
        .first()
    )
    if target is None:
        messages.error(request, f"Employee {employee_id} was not found.")
        return _redirect_after_employee_access_update(request, list_page or None)

    if (request.POST.get("action") or "").strip() == "disallow":
        denied = require_module_permission(
            request, profile, "hr-management", "delete"
        )
        if denied is not None:
            return denied
        if target.status != EmployeeStatus.PENDING_APPROVAL:
            messages.error(
                request,
                "Only registrations awaiting approval can be disallowed.",
            )
            return _redirect_after_employee_access_update(request, list_page or None)
        if (
            profile.role != EmployeeRole.SUPER_ADMIN
            and target.role == EmployeeRole.SUPER_ADMIN
        ):
            messages.error(
                request, "Only a Super Admin can modify a Super Admin account."
            )
            return _redirect_after_employee_access_update(request, list_page or None)
        display_name = target.user.get_full_name() or target.user.username
        try:
            delete_employee(target)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return _redirect_after_employee_access_update(request, list_page or None)
        messages.success(
            request,
            f"Disallowed {employee_id} ({display_name}) — registration removed.",
        )
        return _redirect_after_employee_access_update(request, list_page or None)

    new_role = request.POST.get("role", "").strip()
    new_status = request.POST.get("status", "").strip()
    valid_roles = {choice[0] for choice in EmployeeRole.choices}
    valid_statuses = {choice[0] for choice in EmployeeStatus.choices}

    if new_role not in valid_roles:
        messages.error(request, "Select a valid role.")
        return _redirect_after_employee_access_update(request, list_page or None)

    if new_status not in valid_statuses:
        messages.error(request, "Select a valid status.")
        return _redirect_after_employee_access_update(request, list_page or None)

    if profile.role != EmployeeRole.SUPER_ADMIN:
        if target.status != EmployeeStatus.PENDING_APPROVAL:
            messages.error(
                request,
                "You can only update employees who are awaiting approval.",
            )
            return _redirect_after_employee_access_update(request, list_page or None)
        if new_role == EmployeeRole.SUPER_ADMIN:
            messages.error(
                request,
                "Only a Super Admin can assign the Super Admin role.",
            )
            return _redirect_after_employee_access_update(request, list_page or None)

    if target.user_id == request.user.pk:
        if new_role != EmployeeRole.SUPER_ADMIN:
            messages.error(request, "You cannot remove your own Super Admin role.")
            return _redirect_after_employee_access_update(request, list_page or None)
        if new_status != EmployeeStatus.ACTIVE:
            messages.error(
                request, "You cannot deactivate your own Super Admin account."
            )
            return _redirect_after_employee_access_update(request, list_page or None)

    changed = []
    if target.role != new_role:
        target.role = new_role
        # The new primary must not linger in the additional-roles list.
        remaining = [r for r in target.extra_role_list() if r != new_role]
        new_extras = join_extra_roles(remaining)
        if new_extras != target.extra_roles:
            target.extra_roles = new_extras
        changed.append(f"role → {target.get_role_display()}")
    if target.status != new_status:
        target.status = new_status
        changed.append(f"status → {target.get_status_display()}")

    update_fields = ["role", "status", "extra_roles", "updated_at"]
    cleared_shops = False
    granted_roles = {new_role, *target.extra_role_list()}
    if (
        not granted_roles & SHOP_ALLOCATION_ROLES
        and target.assigned_shops.exists()
    ):
        target.assigned_shops.clear()
        cleared_shops = True
        changed.append("shops cleared")

    if changed:
        target.save(update_fields=update_fields)
        messages.success(
            request,
            f"Updated {target.employee_id} "
            f"({target.user.get_full_name() or target.user.username}): "
            f"{', '.join(changed)}.",
        )
    elif cleared_shops:
        messages.success(
            request,
            f"Updated {target.employee_id}: shops cleared.",
        )
    else:
        messages.info(request, f"No changes for employee {target.employee_id}.")

    return _redirect_after_employee_access_update(request, list_page or None)


@role_required(EmployeeRole.COMPANY_MANAGER)
def role_company_manager(request):
    return _render_role_page(request, EmployeeRole.COMPANY_MANAGER)


@role_required(EmployeeRole.SHOP_MANAGER)
def role_shop_manager(request):
    return _render_role_page(request, EmployeeRole.SHOP_MANAGER)


@role_required(EmployeeRole.COMPANY_STORE_MANAGER)
def role_company_store_manager(request):
    return _render_role_page(request, EmployeeRole.COMPANY_STORE_MANAGER)


@role_required(EmployeeRole.SHOP_STORE_MANAGER)
def role_shop_store_manager(request):
    return _render_role_page(request, EmployeeRole.SHOP_STORE_MANAGER)


@role_required(EmployeeRole.SHOP_CASHIER)
def role_shop_cashier(request):
    return _render_role_page(request, EmployeeRole.SHOP_CASHIER)


@role_required(EmployeeRole.SHOP_CASHIER)
@require_http_methods(["GET", "POST"])
def cashier_settings(request):
    """Cashier settings — per-cashier sidebar picks + open & close options.

    Sidebar link picks are stored per employee (EmployeeProfile.sidebar_prefs)
    and only hide links on /shop-cashier/ — pages stay reachable by URL.
    The open & close schedule options edit the same company/shop rows as
    Settings → POS, so they require the settings/company-pos permission.
    """
    from .module_permissions import employee_may, require_module_permission

    profile = get_profile_for_request(request)
    denied = require_module_permission(request, profile, "settings", "home")
    if denied is not None:
        return denied

    can_edit_open_close = employee_may(profile, "settings", "company-pos")

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        wants_json = (
            request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or "application/json" in (request.headers.get("Accept") or "")
        )

        def _fail(message, status=400):
            if wants_json:
                return JsonResponse({"ok": False, "error": message}, status=status)
            messages.error(request, message)
            return redirect(request.path)

        if action == "toggle_pos_setting":
            field = (request.POST.get("field") or "").strip()
            enabled = (request.POST.get("enabled") or "").strip() in (
                "1",
                "true",
                "on",
                "yes",
            )
            pref_key = cashier_sidebar_key_from_field(field)
            if pref_key:
                try:
                    set_cashier_sidebar_pref(profile, pref_key, enabled)
                except ValidationError as exc:
                    return _fail("; ".join(exc.messages))
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": True,
                            "field": field,
                            "enabled": cashier_sidebar_pref_enabled(
                                profile, pref_key
                            ),
                        }
                    )
                messages.success(request, "Sidebar updated.")
                return redirect(request.path)
            sell_key = cashier_sell_key_from_field(field)
            if sell_key:
                try:
                    set_cashier_sell_pref(profile, sell_key, enabled)
                except ValidationError as exc:
                    return _fail("; ".join(exc.messages))
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": True,
                            "field": field,
                            "enabled": cashier_sell_pref_enabled(
                                profile, sell_key
                            ),
                        }
                    )
                messages.success(request, "Sell popup updated.")
                return redirect(request.path)
            section_key = cashier_day_report_section_key_from_field(field)
            if section_key:
                try:
                    set_cashier_day_report_section_pref(
                        profile, section_key, enabled
                    )
                except ValidationError as exc:
                    return _fail("; ".join(exc.messages))
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": True,
                            "field": field,
                            "enabled": day_report_section_enabled(
                                profile, section_key
                            ),
                        }
                    )
                messages.success(request, "Day report sections updated.")
                return redirect(request.path)
            report_mode = day_report_status_mode_from_field(field)
            if report_mode:
                if not enabled:
                    return _fail("Pick one status for the day report.")
                try:
                    set_day_report_status_pref(profile, report_mode)
                except ValidationError as exc:
                    return _fail("; ".join(exc.messages))
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": True,
                            "field": field,
                            "enabled": True,
                            "stock_mode": day_report_status_pref_field(
                                day_report_status_mode(profile)
                            ),
                        }
                    )
                messages.success(request, "Day report status updated.")
                return redirect(request.path)
            if field != "enable_open_close":
                return _fail("Unknown cashier setting.")
            if not can_edit_open_close:
                return _fail(
                    "You do not have permission for settings/company-pos.",
                    status=403,
                )
            try:
                row = set_company_pos_setting(field=field, enabled=enabled)
            except ValidationError as exc:
                return _fail("; ".join(exc.messages))
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "field": field,
                        "enabled": pos_toggle_enabled(row, field),
                        "stock_mode": stock_mode_of(row),
                    }
                )
            messages.success(request, "Setting updated.")
            return redirect(request.path)
        if action == "set_daily_sales_target":
            try:
                set_daily_sales_target(
                    profile, request.POST.get("daily_sales_target")
                )
            except ValidationError as exc:
                return _fail("; ".join(exc.messages))
            if wants_json:
                return JsonResponse({"ok": True})
            messages.success(request, "Daily expected sales updated.")
            return redirect(request.path)
        if action in ("set_open_close_mode", "set_open_close_times"):
            if not can_edit_open_close:
                return _fail(
                    "You do not have permission for settings/company-pos.",
                    status=403,
                )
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
                messages.success(request, "Open & close schedule updated.")
                return redirect(request.path)
            try:
                update_shop_working_hours_from_post(
                    request.POST, list_active_shops()
                )
            except ValidationError as exc:
                return _fail("; ".join(exc.messages))
            if wants_json:
                return JsonResponse({"ok": True})
            messages.success(request, "Opening & closing times saved.")
            return redirect(request.path)
        return _fail("Unknown action.")

    meta = {
        "title": "Cashier Settings",
        "headline": "Cashier settings",
        "summary": (
            "Choose which links appear on your dashboard sidebar, "
            "and set the shop opening & closing options."
        ),
        "icon": "sliders-horizontal",
    }
    pos = get_company_pos_settings()
    return render(
        request,
        "employees/settings_cashier.html",
        {
            "profile": profile,
            "meta": meta,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "sidebar_toggles": [
                {
                    "field": cashier_sidebar_pref_field(key),
                    "label": label,
                    "enabled": cashier_sidebar_pref_enabled(profile, key),
                }
                for key, label in CASHIER_SIDEBAR_LINKS
            ],
            "sell_toggles": [
                {
                    "field": cashier_sell_pref_field(key),
                    "label": label,
                    "enabled": cashier_sell_pref_enabled(profile, key),
                }
                for key, label in SELL_POPUP_TOGGLES
            ],
            "day_report_toggles": [
                {
                    "field": day_report_status_pref_field(mode),
                    "label": label,
                    "enabled": day_report_status_mode(profile) == mode,
                }
                for mode, label in DAY_REPORT_STATUS_MODES
            ],
            "day_report_section_toggles": [
                {
                    "field": key,
                    "label": label,
                    "enabled": day_report_section_enabled(profile, key),
                }
                for key, label in DAY_REPORT_SECTION_TOGGLES
            ],
            "pos_settings": pos,
            "daily_sales_target": daily_sales_target(profile),
            "can_edit_open_close": can_edit_open_close,
            "working_hours_enabled": bool(
                get_company_working_hours_settings().enabled
            ),
            "open_close_times_shops": (
                list_working_hours_shop_rows() if can_edit_open_close else []
            ),
            "working_hours_settings_url": settings_section_url(
                profile.role, "working-hours"
            ),
            "page_sidebar": sidebar_for_cashier_settings(profile),
        },
    )


@active_employee_required
@require_GET
def role_shop_day(request, role_segment):
    """Pick a shop, then open/close its day — no floor unlock needed."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")
    expected_segment = role_url_segment(profile.role)
    if role_segment != expected_segment:
        return redirect("employees:role_shop_day", role_segment=expected_segment)

    from .module_permissions import employee_may, require_module_permission

    denied = require_module_permission(request, profile, "my-shop", "open_close")
    if denied is not None:
        return denied

    from items.services import actionable_shops_for_profile
    from shops.services import (
        day_session_balance_summary,
        get_last_closed_shop_day,
        shop_day_balance_channels,
        shop_day_floor_state,
    )

    can_record_drawing = employee_may(
        profile, "my-shop", "register_expense"
    )
    support_pass = profile_support_pass(profile)
    mode = (request.GET.get("mode") or "").strip().lower()
    if mode not in {"drawings", "report", "history"}:
        mode = ""
    drawing_mode = mode == "drawings"

    back_url = request.get_full_path()
    day_shops = []
    for shop in actionable_shops_for_profile(profile):
        state = shop_day_floor_state(shop=shop)
        open_session = state.get("open_session")
        is_open = open_session is not None
        stale_open = bool(state.get("stale_open"))
        # Till data is only for the session this cashier opened — a support
        # pass (IT support / super admin acting as cashier) counts as the
        # opener so the figures stay visible and the day stays actionable.
        own_session = is_open and (
            open_session.opened_by_id == profile.pk or support_pass
        )
        # Keep the real opener's name on support-pass rows too — the pass
        # needs to see which employee actually owns the session.
        other_opener = ""
        if (
            is_open
            and open_session.opened_by_id
            and open_session.opened_by_id != profile.pk
        ):
            other = open_session.opened_by.user
            other_opener = other.get_full_name() or other.username
        summary = (
            day_session_balance_summary(open_session) if own_session else {}
        )
        last_closed = None if is_open else get_last_closed_shop_day(shop)
        toggle_url = "{}?{}".format(
            reverse("employees:my_shop_day_toggle", kwargs={"shop_id": shop.pk}),
            urlencode({"back": back_url}),
        )
        if stale_open:
            action_label = "Close yesterday’s day"
            action_icon = "alert-triangle"
        elif is_open:
            action_label = "Close shop"
            action_icon = "door-closed"
        else:
            action_label = "Open shop"
            action_icon = "door-open"
        day_shops.append(
            {
                "shop": shop,
                "is_open": is_open,
                "own_session": own_session,
                "other_open": is_open and not own_session,
                "other_opener": other_opener,
                "stale_open": stale_open,
                "open_session": open_session,
                "summary": summary,
                "last_closed": last_closed,
                "balance_channels": shop_day_balance_channels(shop=shop),
                "toggle_url": toggle_url,
                "drawing_url": "{}?{}".format(
                    reverse(
                        "employees:my_shop_drawings",
                        kwargs={"shop_id": shop.pk},
                    ),
                    urlencode({"back": back_url}),
                ),
                "report_url": reverse(
                    "employees:my_shop_day_report",
                    kwargs={"shop_id": shop.pk},
                ),
                "history_url": reverse(
                    "employees:my_shop_day_history",
                    kwargs={"shop_id": shop.pk},
                ),
                "can_draw": (
                    can_record_drawing and own_session and not stale_open
                ),
                "support_pass": support_pass,
                "action_label": action_label,
                "action_icon": action_icon,
            }
        )

    if drawing_mode:
        meta = {
            "title": "Record a drawing",
            "headline": "Record a drawing",
            "summary": "Pick the shop to draw from — drawings are recorded against the open day.",
            "icon": "hand-coins",
        }
    elif mode == "report":
        meta = {
            "title": "Day report",
            "headline": "Day report",
            "summary": "Pick a shop to open its day report.",
            "icon": "file-text",
        }
    elif mode == "history":
        meta = {
            "title": "Day history",
            "headline": "Day history",
            "summary": "Pick a shop to browse its recorded days.",
            "icon": "history",
        }
    else:
        meta = {
            "title": "Open / close shop",
            "headline": "Open / close shop",
            "summary": "Pick a shop, then enter opening or closing details.",
            "icon": "door-open",
        }
    return render(
        request,
        "employees/role_shop_day.html",
        {
            "profile": profile,
            "meta": meta,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": (
                sidebar_for_cashier_shop_day(profile, mode=mode)
                if profile.role == EmployeeRole.SHOP_CASHIER
                else sidebar_for_role_dashboard(
                    profile.role,
                    profile=profile,
                    active_slug={
                        "drawings": "drawings",
                        "report": "day-report",
                        "history": "day-history",
                    }.get(mode, "shop-day"),
                    omit_dashboard_link=False,
                )
            ),
            "day_shops": day_shops,
            "day_mode": mode,
            "drawing_mode": drawing_mode,
        },
    )


@active_employee_required
@require_http_methods(["GET", "POST"])
def role_prepayments(request, role_segment):
    """Customer prepayments — register via popup (POST) and list (GET)."""
    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")
    expected_segment = role_url_segment(profile.role)
    if role_segment != expected_segment:
        return redirect(
            "employees:role_prepayments", role_segment=expected_segment
        )

    from .module_permissions import require_module_permission

    denied = require_module_permission(
        request, profile, "my-shop", "prepayments"
    )
    if denied is not None:
        return denied

    from items.services import actionable_shops_for_profile
    from shops.models import CustomerPrepayment
    from shops.services import register_customer_prepayment

    base_url = reverse(
        "employees:role_prepayments",
        kwargs={"role_segment": expected_segment},
    )
    shops = actionable_shops_for_profile(profile)
    shops_by_pk = {str(shop.pk): shop for shop in shops}

    if request.method == "POST":
        next_url = (request.POST.get("next") or "").strip()
        if not (next_url.startswith("/") and not next_url.startswith("//")):
            next_url = base_url
        shop_id = str(request.POST.get("shop_id") or "").strip()
        shop = shops_by_pk.get(shop_id)
        if shop is None and not shop_id and len(shops) == 1:
            shop = shops[0]
        if shop is None:
            messages.error(
                request, "Pick a shop to record the prepayment for."
            )
            return redirect(next_url)
        try:
            result = register_customer_prepayment(
                shop=shop, profile=profile, payload=request.POST
            )
        except ValidationError as exc:
            for error in exc.messages:
                messages.error(request, error)
            return redirect(next_url)
        messages.success(request, result["message"])
        return redirect(next_url)

    from django.db.models import Q, Sum

    selected_shop = shops_by_pk.get(
        str(request.GET.get("shop") or "").strip()
    )
    query = (request.GET.get("q") or "").strip()
    rows = (
        CustomerPrepayment.objects.filter(shop__in=shops)
        .select_related("shop", "created_by__user")
        .order_by("-created_at")
    )
    if selected_shop is not None:
        rows = rows.filter(shop=selected_shop)
    if query:
        rows = rows.filter(
            Q(customer_name__icontains=query)
            | Q(customer_phone__icontains=query)
            | Q(purpose__icontains=query)
        )
    total_amount = rows.aggregate(total=Sum("amount"))["total"] or 0
    page = Paginator(rows, 25).get_page(request.GET.get("page"))

    filter_params = {}
    if selected_shop is not None:
        filter_params["shop"] = selected_shop.pk
    if query:
        filter_params["q"] = query
    filter_query = urlencode(filter_params)

    def _page_url(number):
        params = {**filter_params, "page": number}
        return f"{base_url}?{urlencode(params)}"

    pagination = {
        "previous_url": (
            _page_url(page.previous_page_number())
            if page.has_previous()
            else ""
        ),
        "next_url": (
            _page_url(page.next_page_number()) if page.has_next() else ""
        ),
    }

    context = {
        "profile": profile,
        "meta": {
            "title": "Customer prepayments",
            "headline": "Customer prepayments",
            "summary": (
                "Money customers pay in advance — recorded against the shop "
                "day and shown on the cashier's day report."
            ),
            "icon": "piggy-bank",
        },
        "role_label": profile.get_role_display(),
        "status_label": profile.get_status_display(),
        "page_sidebar": sidebar_for_prepayments(
            profile.role, profile=profile
        ),
        "prepayment_rows": page.object_list,
        "prepayment_page": page,
        "prepayment_shops": shops,
        "prepayment_shop": selected_shop,
        "prepayment_query": query,
        "prepayment_total": total_amount,
        "prepayment_count": page.paginator.count,
        "filter_query": filter_query,
        "pagination": pagination,
        "show_shop_column": len(shops) != 1,
    }
    context.update(prepayment_modal_context(request, profile))
    return render(request, "employees/role_prepayments.html", context)


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "testserver"}
_DEFAULT_LOCAL_ORIGIN = "http://localhost:8000"


def _is_local_origin(origin):
    from urllib.parse import urlparse

    host = (urlparse(origin or "").hostname or "").lower()
    return host in _LOCAL_HOSTS or host.endswith(".local")


def _request_origin(request):
    return (request.build_absolute_uri("/") or "").rstrip("/")


def _local_site_origin(request):
    current = _request_origin(request)
    if _is_local_origin(current):
        from urllib.parse import urlparse, urlunparse

        parsed = urlparse(current)
        hostname = (parsed.hostname or "").lower()
        # Django's test client uses "testserver" with no port — keep the
        # familiar local marketing origin used in runserver / docs.
        if hostname == "testserver":
            return _DEFAULT_LOCAL_ORIGIN
        host = "localhost"
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return urlunparse((parsed.scheme or "http", host, "", "", "", "")).rstrip("/")
    return _DEFAULT_LOCAL_ORIGIN


def _hosted_site_origin(request):
    from django.conf import settings as dj_settings

    from shops.daraja_stk import detect_ngrok_public_base_url

    env = (getattr(dj_settings, "DARAJA_CALLBACK_BASE_URL", "") or "").strip().rstrip("/")
    if env and not _is_local_origin(env):
        return env
    current = _request_origin(request)
    if current and not _is_local_origin(current):
        return current
    try:
        ngrok = (detect_ngrok_public_base_url() or "").strip().rstrip("/")
    except Exception:
        ngrok = ""
    if ngrok and not _is_local_origin(ngrok):
        return ngrok
    return ""


def _qr_data_url(payload):
    from shops.services import qr_code_data_url

    text = (payload or "").strip()
    if not text:
        return ""
    try:
        return qr_code_data_url(text, box_size=6, border=2)
    except ValidationError:
        return ""


def _marketing_is_hosted(request=None):
    from django.conf import settings as dj_settings

    if getattr(dj_settings, "IS_HOSTED", False):
        return True
    if request is not None:
        origin = _request_origin(request)
        if origin and not _is_local_origin(origin):
            return True
    return False


def _shop_website_variants(
    request, shop_id, *, local_origin=None, hosted_origin=None, is_hosted=None
):
    path = reverse("employees:shop_website", kwargs={"shop_id": shop_id})
    # Callers rendering many shops pass the origins in — _hosted_site_origin
    # can probe the ngrok API, so it must not run once per shop row.
    local_url = f"{local_origin or _local_site_origin(request)}{path}"
    if hosted_origin is None:
        hosted_origin = _hosted_site_origin(request)
    hosted_url = f"{hosted_origin}{path}" if hosted_origin else ""
    if is_hosted is None:
        is_hosted = _marketing_is_hosted(request)
    if is_hosted:
        url = hosted_url or local_url
        variants = [
            {
                "key": "hosted",
                "label": "Hosted",
                "url": url,
                "qr": _qr_data_url(url),
            },
        ]
        return variants, "", url
    variants = [
        {
            "key": "local",
            "label": "Local",
            "url": local_url,
            "qr": _qr_data_url(local_url),
        },
    ]
    return variants, local_url, ""


@role_required(EmployeeRole.IT_SUPPORT)
def role_it_support(request):
    return _render_role_page(request, EmployeeRole.IT_SUPPORT)


@role_required(EmployeeRole.COMPANY_ACCOUNTANT)
def role_company_accountant(request):
    return _render_role_page(request, EmployeeRole.COMPANY_ACCOUNTANT)


def _rider_page_context(request, *, active="dashboard"):
    from shops.daraja_stk import stk_ready
    from shops.models import SHOP_DELIVERY_DONE_STATUSES, ShopDeliveryStatus
    from shops.services import open_deliveries_for_rider, rider_owned_deliveries

    profile = get_profile_for_request(request)
    meta = ROLE_PAGE_META[EmployeeRole.RIDER]
    open_jobs = open_deliveries_for_rider(profile)
    my_active = rider_owned_deliveries(
        profile, statuses=[ShopDeliveryStatus.ACCEPTED]
    )
    my_done = rider_owned_deliveries(
        profile, statuses=list(SHOP_DELIVERY_DONE_STATUSES)
    )[:50]
    return {
        "profile": profile,
        "meta": meta,
        "role_label": profile.get_role_display(),
        "status_label": profile.get_status_display(),
        "page_sidebar": sidebar_for_rider(profile=profile, active=active),
        "open_deliveries": open_jobs,
        "active_deliveries": my_active,
        "completed_deliveries": my_done,
        "open_count": len(open_jobs),
        "active_count": len(my_active),
        "completed_count": len(my_done),
        "google_maps_api_key": getattr(settings, "GOOGLE_MAPS_API_KEY", "") or "",
        "rider_nav_active": active,
        "stk_ready": stk_ready(),
    }


@role_required(EmployeeRole.RIDER)
def role_rider(request):
    return render(
        request,
        "employees/rider_dashboard.html",
        {
            **_rider_page_context(request, active="open"),
            "delivery_section": "open",
        },
    )


@role_required(EmployeeRole.RIDER)
def rider_open_deliveries(request):
    """Open deliveries live on the rider home — keep the old URL working."""
    return redirect("employees:role_rider")


@role_required(EmployeeRole.RIDER)
@require_GET
def rider_delivery_status_api(request):
    """Pollable open-delivery snapshot for rider device sound alerts."""
    from shops.services import rider_delivery_alert_payload

    profile = get_profile_for_request(request)
    return JsonResponse(rider_delivery_alert_payload(profile))


@role_required(EmployeeRole.RIDER)
def rider_active_deliveries(request):
    return render(
        request,
        "employees/rider_deliveries.html",
        {
            **_rider_page_context(request, active="active"),
            "page_title": "My active deliveries",
            "page_summary": "Navigate to the drop and mark each job delivered when done.",
            "page_icon": "navigation",
            "delivery_section": "active",
        },
    )


@role_required(EmployeeRole.RIDER)
def rider_completed_deliveries(request):
    return render(
        request,
        "employees/rider_deliveries.html",
        {
            **_rider_page_context(request, active="completed"),
            "page_title": "Completed deliveries",
            "page_summary": "List of finished jobs with expected time, time taken, and variance.",
            "page_icon": "check-circle-2",
            "delivery_section": "completed",
        },
    )


@role_required(EmployeeRole.RIDER)
@require_POST
def rider_delivery_accept(request, delivery_id):
    from shops.services import accept_shop_delivery

    profile = get_profile_for_request(request)
    try:
        accept_shop_delivery(delivery_id=delivery_id, rider=profile)
        messages.success(
            request, "Delivery accepted. Client details are now on your active board."
        )
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    return redirect("employees:rider_active_deliveries")


@role_required(EmployeeRole.RIDER)
@require_POST
def rider_delivery_complete(request, delivery_id):
    from shops.models import ShopDeliveryStatus
    from shops.services import complete_shop_delivery

    profile = get_profile_for_request(request)
    try:
        delivery = complete_shop_delivery(
            delivery_id=delivery_id,
            rider=profile,
            receiver_name=request.POST.get("receiver_name") or "",
            payment_reference=request.POST.get("payment_reference") or "",
            payment_at=request.POST.get("payment_at") or "",
            payment_amount=request.POST.get("payment_amount") or "",
        )
        if delivery.status == ShopDeliveryStatus.DELIVERED_PAID:
            messages.success(
                request, "Delivery marked as delivered (paid). Sale/credit status unchanged."
            )
        else:
            messages.success(
                request, "Delivery marked as delivered. Sale/credit status unchanged."
            )
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
        return redirect("employees:rider_active_deliveries")
    return redirect("employees:rider_completed_deliveries")


@role_required(EmployeeRole.RIDER)
@require_POST
def rider_delivery_stk_initiate(request, delivery_id):
    from shops.daraja_stk import stk_payment_payload
    from shops.services import initiate_rider_delivery_stk

    profile = get_profile_for_request(request)
    try:
        payment = initiate_rider_delivery_stk(
            delivery_id=delivery_id,
            rider=profile,
            phone=request.POST.get("phone") or "",
            amount=request.POST.get("amount") or "",
            request=request,
        )
    except ValidationError as exc:
        return JsonResponse(
            {"ok": False, "error": "; ".join(exc.messages)},
            status=400,
        )
    return JsonResponse(
        {
            "ok": True,
            "message": "STK Push sent. Ask the customer to enter their M-Pesa PIN.",
            **stk_payment_payload(payment),
        }
    )


@role_required(EmployeeRole.RIDER)
@require_GET
def rider_delivery_stk_status(request, delivery_id, payment_id):
    from shops.daraja_stk import get_stk_payment, refresh_stk_payment_if_pending, stk_payment_payload
    from shops.models import ShopDelivery

    profile = get_profile_for_request(request)
    delivery = (
        ShopDelivery.objects.filter(pk=delivery_id, accepted_by=profile).first()
    )
    if delivery is None:
        return JsonResponse({"ok": False, "error": "Delivery not found."}, status=404)
    payment = get_stk_payment(payment_id)
    if payment is None:
        return JsonResponse({"ok": False, "error": "STK payment not found."}, status=404)
    if payment.account_kind == "delivery" and payment.account_id != delivery.pk:
        return JsonResponse({"ok": False, "error": "STK payment not found."}, status=404)
    payment = refresh_stk_payment_if_pending(payment)
    return JsonResponse({"ok": True, **stk_payment_payload(payment)})


def _app_site_origin(request):
    """Public origin for the app/subdomain (hosted when known, else local)."""
    if _marketing_is_hosted(request):
        return _hosted_site_origin(request) or _local_site_origin(request)
    return _local_site_origin(request)


def _main_website_guide(request, company, main_shop):
    """Build copy + preview URLs for the home-page main website switch."""
    from urllib.parse import urlparse

    app_origin = _app_site_origin(request)
    app_host = (urlparse(app_origin).hostname or "").lower()
    home_url = f"{app_origin}/"
    login_url = f"{app_origin}{reverse('employees:login')}"
    subdomain_path = ""
    if main_shop:
        subdomain_path = reverse(
            "employees:shop_website", kwargs={"shop_id": main_shop.pk}
        )
    subdomain_url = f"{app_origin}{subdomain_path}" if subdomain_path else ""
    preview_path = reverse("employees:main_website")
    preview_url = f"{app_origin}{preview_path}"
    return {
        "app_origin": app_origin,
        "app_host": app_host,
        "home_url": home_url,
        "login_url": login_url,
        "subdomain_url": subdomain_url,
        "preview_url": preview_url,
        "shop_name": main_shop.name if main_shop else "",
        "shop_id": main_shop.pk if main_shop else None,
        "is_on": bool(main_shop),
    }


@role_required(
    EmployeeRole.IT_SUPPORT,
    EmployeeRole.SUPER_ADMIN,
    EmployeeRole.COMPANY_MANAGER,
    EmployeeRole.SHOP_MANAGER,
)
@require_http_methods(["GET", "POST"])
def marketing_links(request):
    from shops.models import Shop

    profile = get_profile_for_request(request)
    is_hosted = _marketing_is_hosted(request)
    meta = {
        "title": "Marketing links",
        "headline": "Marketing links",
        "summary": "Copy and share each shop's public website.",
        "icon": "megaphone",
    }

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action == "set_main_website":
            try:
                update_main_website_settings(
                    shop_id=request.POST.get("main_website_shop_id"),
                    domain="",
                )
                if request.POST.get("main_website_shop_id"):
                    messages.success(
                        request,
                        "Main website on. Home (/) now shows that shop catalogue.",
                    )
                else:
                    messages.success(
                        request,
                        "Main website off. Home (/) now sends visitors to the login page.",
                    )
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
            return redirect("employees:marketing_links")

    company = get_company_profile()
    main_shop = get_main_website_shop()
    shops = list(
        Shop.objects.filter(is_hidden=False, is_suspended=False).order_by("name")
    )
    local_origin = _local_site_origin(request)
    hosted_origin = _hosted_site_origin(request)
    links = []
    for shop in shops:
        variants, local_url, hosted_url = _shop_website_variants(
            request,
            shop.pk,
            local_origin=local_origin,
            hosted_origin=hosted_origin,
            is_hosted=is_hosted,
        )
        links.append(
            {
                "id": shop.pk,
                "name": shop.name,
                "location": shop.location,
                "phone": shop.phone_number,
                "image_url": shop.image.url if shop.image else "",
                "url": hosted_url if is_hosted else local_url,
                "local_url": local_url,
                "hosted_url": hosted_url,
                "variants": variants,
                "is_main": bool(main_shop and shop.pk == main_shop.pk),
            }
        )
    return render(
        request,
        "employees/marketing_links.html",
        {
            "profile": profile,
            "meta": meta,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": sidebar_for_marketing_links(
                profile.role, profile=profile
            ),
            "marketing_links": links,
            "marketing_is_hosted": is_hosted,
            "main_website_shop_id": main_shop.pk if main_shop else "",
            "main_website_guide": _main_website_guide(request, company, main_shop),
        },
    )


@active_employee_required
def employee_profile(request):
    profile = get_profile_for_request(request)
    meta = {
        "title": "My Profile",
        "headline": "My profile",
        "summary": "View your employee details and contact information.",
        "icon": "circle-user",
    }
    return render(
        request,
        "employees/profile.html",
        {
            "profile": profile,
            "meta": meta,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "page_sidebar": sidebar_for_profile(profile.role, profile=profile),
        },
    )


@active_employee_required
def employee_settings(request, role_segment):
    from .module_permissions import employee_may, require_module_permission

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")
    expected_segment = role_url_segment(profile.role)
    if role_segment != expected_segment:
        return redirect(
            "employees:role_settings", role_segment=expected_segment
        )
    denied = require_module_permission(request, profile, "settings", "home")
    if denied is not None:
        return denied
    meta = {
        "title": "System Settings",
        "headline": "System settings",
        "summary": "Configure company-wide profile, theme, POS, and payment options.",
        "icon": "settings",
    }
    return render(
        request,
        "employees/settings.html",
        {
            "profile": profile,
            "meta": meta,
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "settings_sections": [
                section
                for section in get_settings_sections(profile.role)
                if employee_may(profile, "settings", section["slug"])
            ],
            "page_sidebar": sidebar_for_settings(
                profile.role, active_view="home", profile=profile
            ),
        },
    )


@active_employee_required
@require_http_methods(["GET", "POST"])
def employee_settings_section(request, role_segment, section):
    from .module_permissions import require_module_permission

    profile = get_profile_for_request(request)
    if role_from_url_segment(role_segment) is None:
        raise Http404("Role portal not found.")
    expected_segment = role_url_segment(profile.role)
    if role_segment != expected_segment:
        return redirect(
            "employees:role_settings_section",
            role_segment=expected_segment,
            section=section,
        )
    settings_section = get_settings_section(profile.role, section)
    if settings_section is None:
        raise Http404("Settings section not found.")

    denied = require_module_permission(
        request, profile, "settings", settings_section["slug"]
    )
    if denied is not None:
        return denied

    meta = {
        "title": settings_section["label"],
        "headline": settings_section["label"],
        "summary": settings_section["summary"],
        "icon": settings_section["icon"],
    }
    context = {
        "profile": profile,
        "meta": meta,
        "settings_section": settings_section,
        "role_segment": expected_segment,
        "role_label": profile.get_role_display(),
        "status_label": profile.get_status_display(),
        "page_sidebar": sidebar_for_settings(
            profile.role, active_view=settings_section["slug"], profile=profile
        ),
    }

    if settings_section["slug"] == "company-pos":
        return _company_pos_settings(request, context, setting_groups=POS_SETTING_GROUPS)

    if settings_section["slug"] == "company-receipt":
        return _company_pos_settings(
            request,
            context,
            setting_groups=RECEIPT_SETTING_GROUPS,
            template_name="employees/settings_receipt.html",
        )

    if settings_section["slug"] == "company-profile":
        return _company_profile_settings(request, context)

    if settings_section["slug"] == "company-theme":
        return _company_theme_settings(request, context)

    if settings_section["slug"] == "company-payments":
        return _payments_settings_hub(request, context)

    if settings_section["slug"] == "company-daraja":
        return _company_daraja_settings(request, context)

    if settings_section["slug"] == "developer-payments":
        return _developer_payment_settings(request, context)

    if settings_section["slug"] == "communication-settings":
        return _communications_settings_hub(request, context)

    if settings_section["slug"] == "twilio":
        return _company_communications_settings(request, context)

    if settings_section["slug"] == "sms":
        return _company_sms_settings(request, context)

    if settings_section["slug"] == "message-drafts":
        return _message_drafts_settings(request, context)

    if settings_section["slug"] == "whatsapp":
        module = get_dashboard_module("whatsapp", profile.role) or {
            "slug": "whatsapp",
            "label": "WhatsApp",
            "icon": "messages-square",
            "summary": settings_section["summary"],
        }
        return communications_dashboard(
            request, profile, meta, module, context["page_sidebar"]
        )

    if settings_section["slug"] == "working-hours":
        return _company_working_hours_settings(request, context)

    return render(request, "employees/settings_section.html", context)


def _communications_settings_hub(request, context):
    from .module_permissions import employee_may

    profile = context["profile"]
    pages = []
    for slug in ("twilio", "sms", "whatsapp", "message-drafts"):
        section = get_settings_section(profile.role, slug)
        if section is None:
            continue
        if employee_may(profile, "settings", slug):
            pages.append(section)
    context["comms_pages"] = pages
    return render(request, "employees/settings_communications.html", context)


def _group_send_campaign(request):
    from communications.constants import GROUP_SEND_SOURCE
    from communications.models import BroadcastCampaign

    campaign = BroadcastCampaign.objects.filter(
        pk=request.POST.get("campaign_id"), filters__source=GROUP_SEND_SOURCE
    ).first()
    if campaign is None:
        raise ValidationError("Send not found.")
    return campaign


def _group_send_filters(request, params=None):
    from communications.constants import GROUP_SEND_SOURCE

    params = params if params is not None else request.GET
    if hasattr(params, "getlist"):
        client_ids = params.getlist("client_ids")
    else:
        client_ids = params.get("client_ids") or ""
    return {
        "audience_type": params.get("audience_type") or "",
        "payment_status": params.get("payment_status") or "",
        "date_from": params.get("date_from") or "",
        "date_to": params.get("date_to") or "",
        "client_ids": client_ids,
        "source": GROUP_SEND_SOURCE,
    }


def _group_send_recipients(request, profile):
    from communications.services import (
        constrain_filters_to_profile,
        query_recipients,
    )

    parsed = constrain_filters_to_profile(
        _group_send_filters(request), profile
    )
    return query_recipients(parsed)


def _group_send_counts(request, profile):
    from decimal import Decimal

    recipients = _group_send_recipients(request, profile)
    total_balance = sum((r.balance for r in recipients), Decimal("0"))
    total_spend = sum((r.lifetime_spend for r in recipients), Decimal("0"))
    return JsonResponse(
        {
            "ok": True,
            "count": len(recipients),
            "total_balance": f"{total_balance:,.2f}",
            "total_spend": f"{total_spend:,.2f}",
            "recipients": [
                {
                    "id": r.client_id,
                    "name": r.full_name or "—",
                    "phone": r.phone or "",
                    "balance": f"{r.balance:,.2f}",
                    "spend": f"{r.lifetime_spend:,.2f}",
                    "last_purchase": (
                        timezone.localtime(r.last_purchase_at).strftime(
                            "%d %b %Y"
                        )
                        if r.last_purchase_at
                        else ""
                    ),
                }
                for r in recipients
            ],
        }
    )


def _group_send_pdf(request, profile):
    from datetime import date as date_type
    from decimal import Decimal

    from django.http import HttpResponse

    from communications.constants import (
        GROUP_AUDIENCE_CHOICES,
        PAYMENT_STATUS_CHOICES,
    )
    from communications.services import (
        branch_balances_for_clients,
        constrain_filters_to_profile,
        query_recipients,
    )
    from items.services import build_stock_report_pdf

    filters = _group_send_filters(request)
    parsed = constrain_filters_to_profile(filters, profile)
    recipients = query_recipients(parsed)
    branch_map = branch_balances_for_clients(
        parsed, [r.client_id for r in recipients if r.client_id]
    )
    branches = sorted(
        {name for per_client in branch_map.values() for name in per_client}
    )
    branch_totals = {
        name: sum(
            (per_client.get(name, Decimal("0")) for per_client in branch_map.values()),
            Decimal("0"),
        )
        for name in branches
    }
    audience = (filters["audience_type"] or "").strip().lower()
    audience_label = dict(GROUP_AUDIENCE_CHOICES).get(audience, "Clients")
    bits = [audience_label]
    payment_label = dict(PAYMENT_STATUS_CHOICES).get(
        (filters["payment_status"] or "").strip().lower(), ""
    )
    if audience == "credit" and payment_label:
        bits.append(payment_label.lower())
    date_from = filters["date_from"]
    date_to = filters["date_to"]

    def _day_label(raw):
        try:
            return date_type.fromisoformat(str(raw)[:10]).strftime("%d %b %Y")
        except ValueError:
            return ""

    from_label = _day_label(date_from)
    to_label = _day_label(date_to)
    if from_label or to_label:
        period_label = f"{from_label or 'Start'} – {to_label or 'Today'}"
        bits.append(period_label)
    else:
        period_label = "All dates"
    filters_label = " · ".join(bits)

    count = len(recipients)
    total_balance = sum((r.balance for r in recipients), Decimal("0"))
    total_spend = sum((r.lifetime_spend for r in recipients), Decimal("0"))

    headers = (
        ["Client", "Phone", "Last purchase"]
        + [f"Owed at {name}" for name in branches]
        + ["Balance due", "Lifetime spend"]
    )
    rows = []
    for r in recipients:
        last = ""
        if r.last_purchase_at:
            last = timezone.localtime(r.last_purchase_at).strftime("%d %b %Y")
        owed = branch_map.get(r.client_id) or {}
        rows.append(
            [
                r.full_name or "—",
                r.phone or "—",
                last or "—",
                *[
                    f"{owed[name]:,.2f}" if owed.get(name) else ""
                    for name in branches
                ],
                f"{r.balance:,.2f}",
                f"{r.lifetime_spend:,.2f}",
            ]
        )
    if rows:
        rows.append(
            [
                "Total",
                "",
                "",
                *[f"{branch_totals[name]:,.2f}" for name in branches],
                f"{total_balance:,.2f}",
                f"{total_spend:,.2f}",
            ]
        )

    company = get_company_profile()
    company_name = (getattr(company, "name", None) or "").strip() or "MY-SHOP"
    logo_path = ""
    if getattr(company, "logo", None):
        try:
            logo_path = company.logo.path
        except Exception:
            logo_path = ""
    pdf_bytes = build_stock_report_pdf(
        company_name=company_name,
        page_mode="report",
        period_label=period_label,
        event_filter_label=audience_label,
        view_label="By client",
        shop_label="All shops",
        logo_path=logo_path,
        company_phone=(getattr(company, "phone_number", None) or "").strip(),
        company_email=(getattr(company, "email", None) or "").strip(),
        company_location=(getattr(company, "location", None) or "").strip(),
        report_headers=headers,
        report_rows=rows,
        report_numeric_from=3,
        report_col_weights=(
            [2.2, 1.5, 1.3] + [1.3] * len(branches) + [1.4, 1.5]
        ),
        report_table_title="Recipients",
        report_table_subtitle=f"{count} client(s) · {filters_label}",
        title_override=f"{audience_label} — client list",
    )
    stamp = timezone.localtime(timezone.now()).strftime("%Y-%m-%d-%H%M")
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="client-list-{audience or "clients"}-{stamp}.pdf"'
    )
    response["Content-Length"] = str(len(pdf_bytes))
    return response


def _message_drafts_settings(request, context):
    from communications.automations import (
        ensure_company_credit_drafts,
        ensure_company_delivery_drafts,
        save_triggered_message,
        staff_recipient_choices,
        triggered_message_as_dict,
    )
    from communications.campaigns import (
        cancel_campaign,
        create_campaign,
        dispatch_campaign,
        ensure_company_group_send_draft,
        group_send_as_dict,
        queue_health,
    )
    from communications.constants import (
        CAMPAIGN_CANCELLED,
        CAMPAIGN_DRAFT,
        GROUP_AUDIENCE_CHOICES,
        GROUP_CHANNEL_MAP,
        GROUP_DEFAULT_BODIES,
        GROUP_MESSAGE_PLACEHOLDERS,
        GROUP_SEND_SOURCE,
        MESSAGE_STATUS_CHOICES,
        PAYMENT_STATUS_CHOICES,
        TRIGGER_CHANNEL_CHOICES,
        TRIGGER_DELAY_UNITS,
        TRIGGER_MESSAGE_CHOICES,
        TRIGGER_MESSAGE_GROUPS,
        TRIGGER_MESSAGE_PLACEHOLDERS,
    )
    from communications.models import BroadcastCampaign, TriggeredMessage

    profile = context["profile"]
    if request.method == "GET":
        if request.GET.get("group_counts") or request.GET.get("group_pdf"):
            try:
                if request.GET.get("group_counts"):
                    return _group_send_counts(request, profile)
                return _group_send_pdf(request, profile)
            except Exception as exc:
                import logging

                from django.conf import settings
                from django.http import JsonResponse

                logging.getLogger(__name__).exception(
                    "group-send preview failed"
                )
                error = "Could not build the recipients preview."
                if settings.DEBUG:
                    error = f"{error} {exc.__class__.__name__}: {exc}"
                return JsonResponse(
                    {"ok": False, "error": error},
                    status=500,
                )
    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        try:
            if action == "save_draft":
                save_triggered_message(request.POST)
                messages.success(request, "Message saved.")
            elif action == "send_group":
                channels = GROUP_CHANNEL_MAP.get(
                    (request.POST.get("channel") or "").strip()
                )
                if channels is None:
                    raise ValidationError(
                        "Choose how this message should be sent."
                    )
                save_draft = (
                    (request.POST.get("send_status") or "send").strip()
                    == "draft"
                )
                campaign = create_campaign(
                    profile=profile,
                    body_template=request.POST.get("body") or "",
                    filters=_group_send_filters(request, request.POST),
                    channels=channels,
                    draft=save_draft,
                )
                if save_draft:
                    messages.success(
                        request,
                        f"Saved — {campaign.recipient_count} client(s) "
                        "matched. Send it when ready.",
                    )
                else:
                    messages.success(
                        request,
                        f"Queued {campaign.recipient_count} message(s).",
                    )
            elif action == "dispatch_send":
                campaign = _group_send_campaign(request)
                dispatch_campaign(campaign.pk)
                messages.success(
                    request,
                    f"Sending to {campaign.recipient_count} client(s).",
                )
            elif action == "cancel_send":
                campaign = _group_send_campaign(request)
                cancel_campaign(campaign.pk)
                messages.success(request, "Send cancelled.")
            elif action == "delete_send":
                campaign = _group_send_campaign(request)
                if campaign.status not in {CAMPAIGN_DRAFT, CAMPAIGN_CANCELLED}:
                    raise ValidationError(
                        "Only drafts and cancelled sends can be deleted."
                    )
                campaign.delete()
                messages.success(request, "Send deleted.")
            elif action == "set_status":
                draft = TriggeredMessage.objects.filter(
                    pk=request.POST.get("draft_id"), shop__isnull=True
                ).first()
                if draft is None:
                    raise ValidationError("Message not found.")
                draft.status = request.POST.get("status") or draft.status
                if draft.status not in {value for value, _ in MESSAGE_STATUS_CHOICES}:
                    raise ValidationError("Unknown status.")
                draft.save(update_fields=["status", "updated_at"])
                messages.success(request, "Message updated.")
            elif action == "delete_draft":
                TriggeredMessage.objects.filter(
                    pk=request.POST.get("draft_id"), shop__isnull=True
                ).delete()
                messages.success(request, "Message deleted.")
            else:
                messages.error(request, "Unknown action.")
        except ValidationError as exc:
            messages.error(
                request,
                "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc),
            )
        except (ValueError, RuntimeError) as exc:
            messages.error(request, str(exc))
        return redirect(request.path)

    # Keep Credit sale / follow-up and Delivery drafts in Saved messages.
    ensure_company_credit_drafts(active=True)
    ensure_company_delivery_drafts(active=True)
    ensure_company_group_send_draft(profile)

    edit_id = (request.GET.get("edit") or "").strip()
    editing = (
        TriggeredMessage.objects.filter(pk=edit_id, shop__isnull=True).first()
        if edit_id.isdigit()
        else None
    )
    company_drafts = list(
        TriggeredMessage.objects.filter(shop__isnull=True).prefetch_related(
            "recipients"
        )
    )
    comms = get_communications_settings()
    context.update(
        {
            "drafts": [triggered_message_as_dict(row) for row in company_drafts],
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
                    or (
                        comms.enable_message
                        and (comms.message_from_name or "").strip()
                    )
                )
            ),
            "composer_cancel_url": request.path,
            "composer_sample_shop": get_company_display_name(),
            "group_sends": [
                group_send_as_dict(row)
                for row in BroadcastCampaign.objects.filter(
                    filters__source=GROUP_SEND_SOURCE
                ).order_by("-created_at")[:10]
            ],
            "group_audience_choices": GROUP_AUDIENCE_CHOICES,
            "payment_status_choices": PAYMENT_STATUS_CHOICES,
            "group_channel_choices": TRIGGER_CHANNEL_CHOICES,
            "group_placeholders": GROUP_MESSAGE_PLACEHOLDERS,
            "group_default_bodies": GROUP_DEFAULT_BODIES,
            "queue_health": queue_health(),
        }
    )
    return render(request, "employees/settings_message_drafts.html", context)


def _payments_settings_hub(request, context):
    from .module_permissions import employee_may

    profile = context["profile"]
    pages = []
    for slug in ("company-daraja", "developer-payments"):
        section = get_settings_section(profile.role, slug)
        if section is None:
            continue
        if employee_may(profile, "settings", slug):
            pages.append(section)
    context["payment_pages"] = pages
    return render(request, "employees/settings_payments.html", context)


def _company_communications_settings(request, context):
    from shops.models import SmsProvider
    from communications.twilio import inbound_callback_url, sandbox_join_info

    row = get_communications_settings()
    wants_json = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.headers.get("Accept") or "")
    )

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()

        if action == "save_twilio_settings":
            try:
                from communications.twilio import verify_twilio_credentials

                posted_token = (request.POST.get("twilio_auth_token") or "").strip()
                token = posted_token or (row.twilio_auth_token or "")
                check = verify_twilio_credentials(
                    request.POST.get("twilio_account_sid") or "",
                    token,
                )
                if check.get("auth_failed"):
                    raise ValidationError(
                        check.get("error")
                        or "Twilio rejected these credentials. Check the Account SID and Auth Token."
                    )
                row = update_twilio_settings(
                    account_sid=request.POST.get("twilio_account_sid") or "",
                    auth_token=request.POST.get("twilio_auth_token") or "",
                    from_number=request.POST.get("twilio_from_number") or "",
                    whatsapp_from=request.POST.get("twilio_whatsapp_from") or "",
                    join_code=request.POST.get("twilio_whatsapp_join_code") or "",
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "message": "Twilio saved.",
                        **communications_settings_as_dict(row),
                    }
                )
            messages.success(request, "Twilio saved.")
            return redirect(request.path)

        if action == "save_sms_settings":
            try:
                row = update_sms_settings(
                    provider=request.POST.get("sms_provider") or "",
                    api_key=request.POST.get("sms_api_key") or "",
                    api_secret=request.POST.get("sms_api_secret") or "",
                    sender_id=request.POST.get("sms_sender_id") or "",
                    api_base_url=request.POST.get("sms_api_base_url") or "",
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "message": "Text API saved.",
                        **communications_settings_as_dict(row),
                    }
                )
            messages.success(request, "Text API saved.")
            return redirect(request.path)

        if action == "save_message_settings":
            try:
                row = update_message_channel_settings(
                    from_name=request.POST.get("message_from_name") or "",
                    reply_to=request.POST.get("message_reply_to") or "",
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "message": "Message API saved.",
                        **communications_settings_as_dict(row),
                    }
                )
            messages.success(request, "Message API saved.")
            return redirect(request.path)

        if wants_json:
            return JsonResponse({"ok": False, "error": "Unknown action."}, status=400)
        messages.error(request, "Unknown action.")
        return redirect(request.path)

    context.update(
        {
            "comms": communications_settings_as_dict(row),
            "sms_providers": SmsProvider.choices,
            "sandbox_join": sandbox_join_info(row),
            "inbound_webhook_url": inbound_callback_url(),
        }
    )
    return render(request, "employees/settings_twilio.html", context)


def _company_sms_settings(request, context):
    from communications.sms import verify_sms_credentials
    from shops.models import SmsProvider

    row = get_communications_settings()
    wants_json = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.headers.get("Accept") or "")
    )

    def _posted(field, current=""):
        return (request.POST.get(field) or "").strip() or (current or "").strip()

    def _check_credentials():
        return verify_sms_credentials(
            _posted("sms_provider", row.sms_provider),
            _posted("sms_api_key", row.sms_api_key),
            _posted("sms_api_secret", row.sms_api_secret),
            api_base_url=_posted("sms_api_base_url", row.sms_api_base_url),
            row=row,
        )

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()

        if action == "toggle_sms_enabled":
            enabled = (request.POST.get("enabled") or "").strip().lower() in {
                "1",
                "true",
                "on",
                "yes",
            }
            try:
                row = set_communications_setting(field="enable_sms", enabled=enabled)
            except ValidationError as exc:
                message = (
                    "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                )
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            message = (
                "Text (SMS) channel enabled — drafts can now send SMS."
                if enabled
                else "Text (SMS) channel disabled — no SMS will send."
            )
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "message": message,
                        **communications_settings_as_dict(row),
                    }
                )
            messages.success(request, message)
            return redirect(request.path)

        if action == "test_sms_connection":
            check = _check_credentials()
            connected = bool(check.get("ok")) and not check.get("skipped")
            if connected:
                message = check.get("detail") or "Connected — provider accepted the credentials."
            elif check.get("skipped"):
                message = "Could not reach the provider to confirm the connection."
            else:
                message = check.get("error") or "Connection failed — check the credentials."
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "connected": connected,
                        "skipped": bool(check.get("skipped")),
                        "message": message,
                        "detail": check.get("detail") or "",
                        "sms_provider_label": dict(SmsProvider.choices).get(
                            _posted("sms_provider", row.sms_provider), ""
                        ),
                        "sms_sender_id": _posted("sms_sender_id", row.sms_sender_id),
                    }
                )
            (messages.success if connected else messages.error)(request, message)
            return redirect(request.path)

        if action == "sms_balance":
            check = _check_credentials()
            return JsonResponse(
                {
                    "ok": True,
                    "connected": bool(check.get("ok")) and not check.get("skipped"),
                    "skipped": bool(check.get("skipped")),
                    "detail": check.get("detail") or "",
                    "balance": check.get("balance") or "",
                    "sms_provider_label": dict(SmsProvider.choices).get(
                        row.sms_provider, ""
                    ),
                    "sms_sender_id": row.sms_sender_id or "",
                }
            )

        if action == "save_sms_settings":
            try:
                check = _check_credentials()
                if check.get("auth_failed"):
                    raise ValidationError(
                        check.get("error")
                        or "The SMS provider rejected these credentials."
                    )
                row = update_sms_settings(
                    provider=request.POST.get("sms_provider") or "",
                    api_key=request.POST.get("sms_api_key") or "",
                    api_secret=request.POST.get("sms_api_secret") or "",
                    sender_id=request.POST.get("sms_sender_id") or "",
                    api_base_url=request.POST.get("sms_api_base_url") or "",
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            message = "SMS settings saved."
            if check.get("ok") and not check.get("skipped"):
                message = "SMS settings saved — connected."
                if check.get("detail"):
                    message = f"{message} {check['detail']}"
            elif check.get("skipped"):
                message = "SMS settings saved — connection could not be verified."
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "message": message,
                        "connected": bool(check.get("ok")) and not check.get("skipped"),
                        "detail": check.get("detail") or "",
                        **communications_settings_as_dict(row),
                    }
                )
            messages.success(request, message)
            return redirect(request.path)

        if wants_json:
            return JsonResponse({"ok": False, "error": "Unknown action."}, status=400)
        messages.error(request, "Unknown action.")
        return redirect(request.path)

    context.update(
        {
            "comms": communications_settings_as_dict(row),
            "sms_providers": SmsProvider.choices,
            "sms_provider_label": dict(SmsProvider.choices).get(row.sms_provider, ""),
        }
    )
    return render(request, "employees/settings_sms.html", context)


def _company_daraja_settings(request, context):
    from shops.daraja_stk import resolve_callback_base_url, sync_callback_base_from_request
    from shops.models import DarajaEnvironment, StkProvider

    # Pick up live HTTPS domain / .env callback on every load (hosted production).
    sync_callback_base_from_request(request, persist=True)
    row = get_daraja_settings()
    wants_json = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.headers.get("Accept") or "")
    )

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action == "sync_daraja_callback":
            sync_callback_base_from_request(request, persist=True)
            row = get_daraja_settings()
            payload = daraja_settings_as_dict(row, light=True)
            if wants_json:
                return JsonResponse({"ok": True, **payload})
            return redirect(request.path)
        if action == "toggle_stk_push":
            sync_callback_base_from_request(request, persist=True)
            enabled = (request.POST.get("enabled") or "").strip().lower() in (
                "1",
                "true",
                "on",
                "yes",
            )
            try:
                row = set_daraja_stk_enabled(enabled=enabled, request=request)
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": message,
                            **daraja_settings_as_dict(get_daraja_settings()),
                        },
                        status=400,
                    )
                messages.error(request, message)
                return redirect(request.path)
            payload = daraja_settings_as_dict(row, light=True)
            if wants_json:
                return JsonResponse({"ok": True, **payload})
            messages.success(
                request,
                "STK Push enabled." if row.enable_stk_push else "STK Push disabled.",
            )
            return redirect(request.path)

        if action == "save_daraja_environment":
            try:
                row = set_daraja_environment(
                    environment=request.POST.get("environment") or "",
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": message,
                            **daraja_settings_as_dict(get_daraja_settings()),
                        },
                        status=400,
                    )
                messages.error(request, message)
                return redirect(request.path)
            payload = daraja_settings_as_dict(row, light=True)
            if wants_json:
                return JsonResponse({"ok": True, **payload})
            return redirect(request.path)

        if action == "save_stk_provider":
            try:
                row = set_stk_provider(provider=request.POST.get("stk_provider") or "")
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": message,
                            **daraja_settings_as_dict(get_daraja_settings()),
                        },
                        status=400,
                    )
                messages.error(request, message)
                return redirect(request.path)
            payload = daraja_settings_as_dict(row, light=True)
            if wants_json:
                return JsonResponse({"ok": True, **payload})
            return redirect(request.path)

        if action == "save_nexus_credentials":
            enable_raw = (request.POST.get("enable_stk_push") or "").strip().lower()
            enable_stk = None
            if enable_raw in ("1", "true", "on", "yes"):
                enable_stk = True
            elif enable_raw in ("0", "false", "off", "no"):
                enable_stk = False
            try:
                row = update_nexus_stk_settings(
                    nexus_api_key=request.POST.get("nexus_api_key") or "",
                    nexus_collection_id=request.POST.get("nexus_collection_id") or "",
                    enable_stk_push=enable_stk,
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": message,
                            **daraja_settings_as_dict(get_daraja_settings()),
                        },
                        status=400,
                    )
                messages.error(request, message)
                return redirect(request.path)
            payload = daraja_settings_as_dict(row)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "message": "Nexus collection API key verified and saved.",
                        **payload,
                    }
                )
            messages.success(request, "Nexus collection API key verified and saved.")
            return redirect(request.path)

        if action == "refresh_stk_payment":
            from shops.daraja_stk import (
                get_stk_payment,
                refresh_stk_payment_if_pending,
                stk_payment_trace_dict,
            )
            from shops.models import MpesaStkPayment, MpesaStkStatus

            payment_id = (request.POST.get("payment_id") or "").strip()
            payment = get_stk_payment(payment_id)
            if payment is None:
                err = {"ok": False, "error": "STK payment not found."}
                if wants_json:
                    return JsonResponse(err, status=404)
                messages.error(request, err["error"])
                return redirect(request.path)
            if payment.status == MpesaStkStatus.PENDING:
                payment = refresh_stk_payment_if_pending(
                    payment, min_age_seconds=0, force_safaricom=True
                )
            recent = [
                stk_payment_trace_dict(p)
                for p in MpesaStkPayment.objects.order_by("-created_at")[:10]
            ]
            payload = {
                "ok": True,
                "payment": stk_payment_trace_dict(payment),
                "recent_stk_payments": recent,
            }
            if wants_json:
                return JsonResponse(payload)
            messages.success(
                request,
                f"STK {payment.public_id}: {payment.get_status_display()} — "
                f"{payment.mpesa_receipt_number or payment.result_desc or 'no receipt yet'}",
            )
            return redirect(request.path)

        if action == "refresh_all_pending_stk":
            from shops.daraja_stk import refresh_stk_payment_if_pending, stk_payment_trace_dict
            from shops.models import MpesaStkPayment, MpesaStkStatus

            pending = MpesaStkPayment.objects.filter(status=MpesaStkStatus.PENDING).order_by(
                "-created_at"
            )[:25]
            for payment in pending:
                refresh_stk_payment_if_pending(
                    payment, min_age_seconds=0, force_safaricom=True
                )
            recent = [
                stk_payment_trace_dict(p)
                for p in MpesaStkPayment.objects.order_by("-created_at")[:10]
            ]
            if wants_json:
                return JsonResponse({"ok": True, "recent_stk_payments": recent})
            messages.success(request, f"Refreshed {pending.count()} pending STK payment(s).")
            return redirect(request.path)

        if action == "save_daraja_credentials":
            enable_raw = (request.POST.get("enable_stk_push") or "").strip().lower()
            enable_stk = None
            if enable_raw in ("1", "true", "on", "yes"):
                enable_stk = True
            elif enable_raw in ("0", "false", "off", "no"):
                enable_stk = False
            try:
                row = update_daraja_settings(
                    environment=request.POST.get("environment") or "",
                    shortcode=request.POST.get("shortcode") or "",
                    consumer_key=request.POST.get("consumer_key") or "",
                    consumer_secret=request.POST.get("consumer_secret") or "",
                    passkey=request.POST.get("passkey") or "",
                    callback_base_url=request.POST.get("callback_base_url") or "",
                    enable_stk_push=enable_stk,
                    request=request,
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": message,
                            **daraja_settings_as_dict(get_daraja_settings()),
                        },
                        status=400,
                    )
                messages.error(request, message)
                context.update(
                    {
                        "daraja": daraja_settings_as_dict(get_daraja_settings()),
                        "daraja_environments": DarajaEnvironment.choices,
                        "form_data": {
                            "environment": (request.POST.get("environment") or "").strip(),
                            "shortcode": (request.POST.get("shortcode") or "").strip(),
                            "callback_base_url": daraja_settings_as_dict(
                                get_daraja_settings()
                            ).get("callback_base_url")
                            or "",
                            "enable_stk_push": enable_stk
                            if enable_stk is not None
                            else get_daraja_settings().enable_stk_push,
                        },
                    }
                )
                return render(request, "employees/settings_daraja.html", context)

            payload = daraja_settings_as_dict(row)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "message": "Daraja credentials verified and saved.",
                        **payload,
                    }
                )
            messages.success(request, "Daraja credentials verified and saved.")
            return redirect(request.path)

        if wants_json:
            return JsonResponse({"ok": False, "error": "Unknown action."}, status=400)
        messages.error(request, "Unknown action.")
        return redirect(request.path)

    daraja_payload = daraja_settings_as_dict(row)
    resolved_callback = resolve_callback_base_url(request=request) or (
        daraja_payload.get("callback_base_url") or ""
    )
    from django.conf import settings as dj_settings
    from shops.daraja_stk import detect_request_base_url, is_safaricom_callback_base

    browsing_public_https = is_safaricom_callback_base(
        detect_request_base_url(request)
    )
    if is_safaricom_callback_base(resolved_callback):
        daraja_payload["callback_base_url"] = resolved_callback
        daraja_payload["has_callback_base"] = True
        daraja_payload["callback_is_public"] = True

    from shops.daraja_stk import stk_payment_trace_dict
    from shops.models import MpesaStkPayment

    recent_stk_payments = [
        stk_payment_trace_dict(p)
        for p in MpesaStkPayment.objects.select_related("shop").order_by("-created_at")[:10]
    ]

    context.update(
        {
            "is_hosted_deploy": getattr(dj_settings, "IS_HOSTED", False)
            or browsing_public_https,
            "daraja": daraja_payload,
            "daraja_environments": DarajaEnvironment.choices,
            "stk_providers": StkProvider.choices,
            "recent_stk_payments": recent_stk_payments,
            "form_data": {
                "stk_provider": row.stk_provider or StkProvider.DARAJA,
                "environment": row.environment,
                "shortcode": row.shortcode,
                "callback_base_url": resolved_callback,
                "enable_stk_push": row.enable_stk_push,
                "nexus_collection_id": row.nexus_collection_id or "",
            },
        }
    )
    return render(request, "employees/settings_daraja.html", context)


def _developer_payment_settings(request, context):
    """Daraja credentials plus developer subscription prompt settings."""
    from shops.models import (
        DarajaEnvironment,
        DeveloperPaymentCadence,
        DeveloperPaymentPopupLocation,
        StkProvider,
    )

    row = get_daraja_settings()
    developer = get_developer_payment_settings()
    wants_json = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.headers.get("Accept") or "")
    )

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()

        if action in (
            "toggle_stk_push",
            "save_daraja_credentials",
            "save_nexus_credentials",
            "save_stk_provider",
            "save_daraja_environment",
            "refresh_stk_payment",
            "refresh_all_pending_stk",
            "sync_daraja_callback",
        ):
            return _company_daraja_settings(request, context)

        if action == "save_developer_subscriptions":
            enabled_raw = (request.POST.get("prompts_enabled") or "").strip().lower()
            prompts_enabled = enabled_raw in ("1", "true", "on", "yes")
            dismiss_raw = (request.POST.get("allow_dismiss") or "").strip().lower()
            allow_dismiss = dismiss_raw in ("1", "true", "on", "yes")
            try:
                developer = update_developer_payment_settings(
                    prompts_enabled=prompts_enabled,
                    system_subscription_amount=request.POST.get(
                        "system_subscription_amount"
                    ),
                    whatsapp_subscription_amount=request.POST.get(
                        "whatsapp_subscription_amount"
                    ),
                    hosting_subscription_amount=request.POST.get(
                        "hosting_subscription_amount"
                    ),
                    prompt_cadence=request.POST.get("prompt_cadence") or "",
                    popup_location=request.POST.get("popup_location") or "",
                    allow_dismiss=allow_dismiss,
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": message,
                            **developer_payment_settings_as_dict(
                                get_developer_payment_settings()
                            ),
                        },
                        status=400,
                    )
                messages.error(request, message)
                return redirect(request.path)
            payload = developer_payment_settings_as_dict(developer)
            if wants_json:
                return JsonResponse(
                    {"ok": True, "message": "Developer payment settings saved.", **payload}
                )
            messages.success(request, "Developer payment settings saved.")
            return redirect(request.path)

        if wants_json:
            return JsonResponse({"ok": False, "error": "Unknown action."}, status=400)
        messages.error(request, "Unknown action.")
        return redirect(request.path)

    context.update(
        {
            "daraja": daraja_settings_as_dict(row),
            "daraja_environments": DarajaEnvironment.choices,
            "stk_providers": StkProvider.choices,
            "form_data": {
                "stk_provider": row.stk_provider or StkProvider.DARAJA,
                "environment": row.environment,
                "shortcode": row.shortcode,
                "callback_base_url": row.callback_base_url
                or (daraja_settings_as_dict(row).get("callback_base_url") or ""),
                "enable_stk_push": row.enable_stk_push,
                "nexus_collection_id": row.nexus_collection_id or "",
            },
            "show_developer_subscriptions": True,
            "developer_payments": developer_payment_settings_as_dict(developer),
            "developer_cadences": DeveloperPaymentCadence.choices,
            "developer_popup_locations": DeveloperPaymentPopupLocation.choices,
        }
    )
    return render(request, "employees/settings_daraja.html", context)


@require_http_methods(["POST"])
def developer_payment_dismiss(request):
    """Snooze the developer payment popup when dismiss is allowed."""
    from datetime import timedelta

    from shops.session import resolve_portal_shop

    profile = get_profile_for_request(request)
    portal_shop = resolve_portal_shop(request)
    if profile is None and portal_shop is None:
        return JsonResponse({"ok": False, "error": "Sign in required."}, status=401)

    row = get_developer_payment_settings()
    if not row.allow_dismiss:
        return JsonResponse(
            {"ok": False, "error": "This payment prompt cannot be dismissed."},
            status=400,
        )
    until = timezone.now() + timedelta(hours=24)
    request.session["developer_payment_dismiss_until"] = until.isoformat()
    return JsonResponse({"ok": True, "dismiss_until": until.isoformat()})


@require_http_methods(["POST"])
def developer_payment_stk_initiate(request):
    """Start STK Push for the configured developer subscription total."""
    from shops.daraja_stk import initiate_stk_push, stk_payment_payload, stk_ready
    from shops.models import MpesaStkPurpose
    from shops.session import resolve_portal_shop

    profile = get_profile_for_request(request)
    portal_shop = resolve_portal_shop(request)
    if profile is None and portal_shop is None:
        return JsonResponse({"ok": False, "error": "Sign in required."}, status=401)

    row = get_developer_payment_settings()
    total = row.total_amount()
    if total <= 0:
        return JsonResponse(
            {"ok": False, "error": "Set subscription amounts before paying."},
            status=400,
        )
    if not stk_ready():
        return JsonResponse(
            {
                "ok": False,
                "error": "STK Push is not ready. Check Developer Payments Daraja settings.",
            },
            status=400,
        )

    phone = (request.POST.get("phone") or "").strip()
    try:
        payment = initiate_stk_push(
            purpose=MpesaStkPurpose.DEVELOPER,
            amount=total,
            phone=phone,
            account_reference="DEVSUB",
            description="Developer subscription",
            shop=portal_shop,
            profile=profile if profile and getattr(profile, "is_active_employee", False) else None,
            request=request,
        )
    except ValidationError as exc:
        message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return JsonResponse({"ok": False, "error": message}, status=400)

    return JsonResponse({"ok": True, **stk_payment_payload(payment)})


@require_http_methods(["GET"])
def developer_payment_stk_status(request, payment_id):
    from shops.daraja_stk import (
        get_stk_payment,
        refresh_stk_payment_if_pending,
        stk_payment_payload,
    )
    from shops.models import MpesaStkPurpose, MpesaStkStatus
    from shops.session import resolve_portal_shop

    profile = get_profile_for_request(request)
    portal_shop = resolve_portal_shop(request)
    if profile is None and portal_shop is None:
        return JsonResponse({"ok": False, "error": "Sign in required."}, status=401)

    payment = get_stk_payment(payment_id)
    if payment is None or payment.purpose != MpesaStkPurpose.DEVELOPER:
        return JsonResponse({"ok": False, "error": "STK payment not found."}, status=404)

    payment = refresh_stk_payment_if_pending(payment)

    if (
        payment.status == MpesaStkStatus.SUCCESS
        and not payment.applied
    ):
        mark_developer_subscription_paid(
            mpesa_receipt=payment.mpesa_receipt_number or "",
            paid_at=payment.completed_at,
        )
        payment.applied = True
        payment.save(update_fields=["applied", "updated_at"])
        request.session.pop("developer_payment_dismiss_until", None)

    return JsonResponse({"ok": True, **stk_payment_payload(payment)})


def _company_profile_form_context(company, *, post=None):
    shops = list_active_shops()
    if post is not None:
        form_data = {
            "name": (post.get("name") or "").strip().upper(),
            "phone_number": (post.get("phone_number") or "").strip().upper(),
            "email": (post.get("email") or "").strip().lower(),
            "location": (post.get("location") or "").strip().upper(),
        }
        shop_profiles = list_shop_profile_rows(shops=shops, post=post)
    else:
        form_data = {
            "name": company.name,
            "phone_number": company.phone_number,
            "email": company.email,
            "location": company.location,
        }
        shop_profiles = list_shop_profile_rows(shops=shops)

    return {
        "company_profile": company,
        "form_data": form_data,
        "shop_profiles": shop_profiles,
        "active_shop_count": active_shop_count(),
    }


def _company_profile_settings(request, context):
    company = get_company_profile()

    if request.method == "POST":
        try:
            company = update_company_and_shop_profiles(request.POST, request.FILES)
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            messages.error(request, message)
            context.update(_company_profile_form_context(company, post=request.POST))
            return render(request, "employees/settings_company_profile.html", context)

        messages.success(request, "Company and shop profiles saved.")
        return redirect(request.path)

    context.update(_company_profile_form_context(company))
    return render(request, "employees/settings_company_profile.html", context)


def _company_theme_settings(request, context):
    from shops.themes import COMPANY_THEME_BY_SLUG, company_theme_options

    wants_json = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.headers.get("Accept") or "")
    )

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action != "set_company_theme":
            message = "Unknown action."
            if wants_json:
                return JsonResponse({"ok": False, "error": message}, status=400)
            messages.error(request, message)
            return redirect(request.path)
        try:
            theme = set_company_theme(theme=request.POST.get("theme") or "")
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            if wants_json:
                return JsonResponse({"ok": False, "error": message}, status=400)
            messages.error(request, message)
            return redirect(request.path)
        theme_meta = COMPANY_THEME_BY_SLUG.get(theme) or {}
        if wants_json:
            return JsonResponse(
                {
                    "ok": True,
                    "theme": theme,
                    "label": theme_meta.get("label") or theme,
                    "summary": theme_meta.get("summary") or "",
                }
            )
        messages.success(request, "Company theme updated.")
        return redirect(request.path)

    active = get_company_theme()
    themes = company_theme_options(selected=active)
    context.update(
        {
            "company_themes": themes,
            "active_theme": COMPANY_THEME_BY_SLUG.get(active) or themes[0],
        }
    )
    return render(request, "employees/settings_company_theme.html", context)


def _working_hours_form_context(settings_row, post=None):
    from shops.models import WORKING_DAY_FIELDS
    from shops.services import active_shop_count, list_working_hours_shop_rows

    if post is None:
        day_rows = [
            {
                "field": field,
                "label": label,
                "short": short,
                "checked": bool(getattr(settings_row, field, False)),
            }
            for field, label, short in WORKING_DAY_FIELDS
        ]
        enabled = bool(settings_row.enabled)
    else:
        day_rows = [
            {
                "field": field,
                "label": label,
                "short": short,
                "checked": (post.get(field) or "").strip().lower()
                in ("1", "on", "true", "yes"),
            }
            for field, label, short in WORKING_DAY_FIELDS
        ]
        enabled = (post.get("enabled") or "").strip().lower() in (
            "1",
            "on",
            "true",
            "yes",
        )

    return {
        "working_hours": settings_row,
        "working_day_rows": day_rows,
        "working_day_count": sum(1 for day in day_rows if day["checked"]),
        "active_shop_count": active_shop_count(),
        "working_hours_shops": list_working_hours_shop_rows(post=post),
        "form_data": {
            "enabled": enabled,
        },
    }


def _company_working_hours_settings(request, context):
    settings_row = get_company_working_hours_settings()

    if request.method == "POST":
        try:
            settings_row = save_working_hours_settings(request.POST)
        except ValidationError as exc:
            message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            messages.error(request, message)
            context.update(_working_hours_form_context(settings_row, post=request.POST))
            return render(request, "employees/settings_working_hours.html", context)

        messages.success(request, "Working hours saved.")
        return redirect(request.path)

    context.update(_working_hours_form_context(settings_row))
    return render(request, "employees/settings_working_hours.html", context)


POS_SETTING_GROUPS = (
    {
        "title": "Transaction types",
        "summary": "",
        "tab": "checkout",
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
        "tab": "checkout",
        "show_stk_push": True,
        "toggles": (
            ("enable_cash", "Cash"),
            ("enable_mpesa", "M-Pesa"),
            ("enable_card", "Card"),
            ("enable_till", "M-Pesa Till"),
            ("enable_cash_mpesa", "Cash + M-Pesa"),
            ("enable_cash_card", "Cash + Card"),
            ("enable_cash_till", "Cash + Till"),
            ("enable_mpesa_card", "M-Pesa + Card"),
            ("enable_mpesa_till", "M-Pesa + Till"),
            ("enable_card_till", "Card + Till"),
            ("enable_cash_mpesa_card", "Cash + M-Pesa + Card"),
            ("enable_cash_mpesa_till", "Cash + M-Pesa + Till"),
            ("enable_cash_card_till", "Cash + Card + Till"),
            ("enable_mpesa_card_till", "M-Pesa + Card + Till"),
            ("enable_cash_mpesa_card_till", "Cash + M-Pesa + Card + Till"),
            ("enable_cart_payment_options", "Show options in cart"),
        ),
    },
    {
        "title": "Discounts",
        "summary": "",
        "tab": "checkout",
        "toggles": (("enable_discount", "Discount"),),
    },
    {
        "title": "Tax",
        "summary": "",
        "tab": "checkout",
        "toggles": (("enable_tax", "Tax"),),
        "show_tax_percent": True,
    },
    {
        "title": "Clients",
        "summary": "",
        "tab": "checkout",
        "toggles": (
            ("enable_client_data", "Collect client data"),
            ("require_client_phone", "Compulsory client phone"),
            ("require_client_name", "Compulsory client name"),
        ),
    },
    {
        "title": "Cart",
        "summary": "",
        "tab": "checkout",
        "toggles": (
            ("enable_cart_confirm_receipt", "Show \"Confirm receipt now\""),
            ("enable_cart_delivery", "Show \"Delivery\""),
        ),
        "show_delivery_amount": True,
    },
    {
        "title": "Stock",
        "summary": "Pick one. Turning one on switches the others off.",
        "tab": "stock",
        "toggles": (
            ("stock_mode_items", "Items"),
            ("stock_mode_shelf", "Shelf"),
            ("stock_mode_both", "Both"),
            ("block_negative_stock", "Block negative stock"),
        ),
    },
    {
        "title": "Combo items",
        "summary": "Bundle registered items into one sellable combo — the sale tallies each item by its portion.",
        "tab": "stock",
        "toggles": (
            ("enable_combo_items", "Combo items"),
        ),
    },
    {
        "title": "Open & close",
        "summary": "",
        "tab": "staff",
        "toggles": (
            ("enable_open_close", "Compulsory open & close"),
            ("require_clock_in", "Compulsory clock in"),
        ),
        "show_open_close_schedule": True,
    },
    {
        "title": "Shop switching",
        "summary": "",
        "tab": "staff",
        "toggles": (
            ("enable_passwordless_shop_switch", "Switch shops without password"),
        ),
    },
    {
        "title": "Session timeout",
        "summary": "Off = a session ends only when the user logs out. On = the user is signed out after the set minutes of inactivity.",
        "tab": "staff",
        "toggles": (
            ("enable_employee_session_timeout", "Employee session"),
            ("enable_shop_session_timeout", "Shop session"),
        ),
        "show_session_timeouts": True,
    },
    {
        "title": "Shop floor sidebar",
        "summary": "Choose which menu links appear on the shop page.",
        "tab": "floor",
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
        "title": "Analytics",
        "summary": "Filter controls on the analytics pages.",
        "tab": "floor",
        "toggles": (
            ("enable_analytics_time_filter", "Time filter on analytics"),
        ),
    },
)

RECEIPT_SETTING_GROUPS = (
    {
        "title": "Printing",
        "summary": "Require printing on sales and choose available print channels.",
        "tab": "printing",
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
        "tab": "printing",
        # Meaningless with no print channel (or when neither sale nor credit
        # is enabled) — hidden by the page's data-pos-requires engine.
        "requires_channels": True,
        "toggles": (
            ("print_customer_receipt", "Customer receipt"),
            ("print_staff_receipt", "Staff receipt"),
            ("print_cashier_receipt", "Cashier receipt"),
        ),
    },
    {
        "title": "Confirm receipts",
        "summary": "Rules for confirming pending sales in analytics.",
        "tab": "confirm",
        # Only meaningful while an M-Pesa checkout method is enabled (set on
        # the POS settings page) — hidden server-side otherwise.
        "hide_when_no_mpesa": True,
        "toggles": (
            (
                "require_mpesa_reference_on_confirm",
                "Compulsory reference number",
            ),
        ),
    },
    {
        "title": "Direct confirmation",
        "summary": (
            "On: clicking a pending sale on confirm-receipts confirms it "
            "straight away — no review popup and no staff 6-digit ID. "
            "Receipts that still need details (credits, compulsory "
            "reference/payment time, a receipt-type change) open the popup "
            "for those fields only. Off: the review popup opens first and "
            "a staff ID authorises every confirm."
        ),
        "tab": "confirm",
        "toggles": (
            (
                "enable_direct_receipt_confirm",
                "Confirm without popup or staff code",
            ),
        ),
    },
    {
        "title": "Independent confirmation",
        "summary": (
            "On: each role's confirmation is tracked separately on "
            "confirm-receipts so they can be cross-checked — the receipt "
            "status only flips when a confirmer with the Finalize receipts "
            "permission confirms. Off: the first confirmation marks the "
            "receipt confirmed for everyone."
        ),
        "tab": "confirm",
        "toggles": (
            (
                "enable_independent_receipt_confirmation",
                "Separate confirmation per role",
            ),
        ),
    },
)


def _company_pos_settings(
    request,
    context,
    *,
    setting_groups=POS_SETTING_GROUPS,
    template_name="employees/settings_pos.html",
):
    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        wants_json = (
            request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or "application/json" in (request.headers.get("Accept") or "")
        )
        if action == "toggle_pos_setting":
            field = (request.POST.get("field") or "").strip()
            enabled = (request.POST.get("enabled") or "").strip() in (
                "1",
                "true",
                "on",
                "yes",
            )
            try:
                row = set_company_pos_setting(field=field, enabled=enabled)
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            stk_payload = stk_shop_activation_status(pos=row)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "field": field,
                        "enabled": pos_toggle_enabled(row, field),
                        "stock_mode": stock_mode_of(row),
                        **stk_payload,
                    }
                )
            messages.success(request, "Setting updated.")
            return redirect(request.path)
        if action == "toggle_shop_stk_push":
            enabled = (request.POST.get("enabled") or "").strip() in (
                "1",
                "true",
                "on",
                "yes",
            )
            try:
                set_shop_stk_push_enabled(enabled=enabled)
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": message,
                            **stk_shop_activation_status(pos=get_company_pos_settings()),
                        },
                        status=400,
                    )
                messages.error(request, message)
                return redirect(request.path)
            payload = stk_shop_activation_status(pos=get_company_pos_settings())
            if wants_json:
                return JsonResponse({"ok": True, **payload})
            messages.success(
                request,
                "STK Push enabled for shop checkout."
                if payload.get("enable_stk_push")
                else "STK Push disabled on shop checkout.",
            )
            return redirect(request.path)
        if action == "set_tax_percent":
            try:
                row = set_company_tax_percent(percent=request.POST.get("tax_percent") or "")
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "tax_percent": str(row.tax_percent),
                        "enable_tax": row.enable_tax,
                    }
                )
            messages.success(request, "Tax percentage updated.")
            return redirect(request.path)
        if action == "set_delivery_amount":
            try:
                row = set_company_delivery_amount(
                    amount=request.POST.get("delivery_amount") or ""
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "delivery_amount": str(row.delivery_amount),
                        "enable_cart_delivery": row.enable_cart_delivery,
                    }
                )
            messages.success(request, "Delivery amount updated.")
            return redirect(request.path)
        if action == "set_employee_session_timeout":
            try:
                row = set_employee_session_timeout_minutes(
                    minutes=request.POST.get("employee_timeout_minutes") or ""
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "employee_session_timeout_minutes": row.employee_session_timeout_minutes,
                    }
                )
            messages.success(request, "Employee session timeout updated.")
            return redirect(request.path)
        if action == "set_shop_session_timeout":
            try:
                row = set_shop_session_timeout_minutes(
                    minutes=request.POST.get("shop_timeout_minutes") or ""
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "shop_session_timeout_minutes": row.shop_session_timeout_minutes,
                    }
                )
            messages.success(request, "Shop session timeout updated.")
            return redirect(request.path)
        if action == "set_open_close_mode":
            mode = (request.POST.get("mode") or "").strip().lower()
            if mode not in ("anytime", "set"):
                message = "Choose a valid open & close schedule."
                if wants_json:
                    return JsonResponse(
                        {"ok": False, "error": message}, status=400
                    )
                messages.error(request, message)
                return redirect(request.path)
            row = set_working_hours_enabled(enabled=(mode == "set"))
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "open_close_mode": mode,
                        "working_hours_enabled": bool(row.enabled),
                    }
                )
            messages.success(request, "Open & close schedule updated.")
            return redirect(request.path)
        if action == "set_open_close_times":
            try:
                update_shop_working_hours_from_post(
                    request.POST, list_active_shops()
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            if wants_json:
                return JsonResponse({"ok": True})
            messages.success(request, "Opening & closing times saved.")
            return redirect(request.path)
        if action == "set_receipt_paper_width":
            try:
                row = set_receipt_paper_width(
                    width=request.POST.get("receipt_paper_width") or ""
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "receipt_paper_width": row.receipt_paper_width,
                    }
                )
            messages.success(request, "Receipt paper size updated.")
            return redirect(request.path)
        if action == "set_receipt_number_formats":
            try:
                row = set_receipt_number_formats(
                    sale=request.POST.get("receipt_format_sale"),
                    credit=request.POST.get("receipt_format_credit"),
                    quotation=request.POST.get("receipt_format_quotation"),
                    trade_out=request.POST.get("receipt_format_trade_out"),
                    trade_in=request.POST.get("receipt_format_trade_in"),
                    gift=request.POST.get("receipt_format_gift"),
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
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
                        "preview_sale": preview_receipt_number(kind="sale", settings_row=row),
                        "preview_credit": preview_receipt_number(
                            kind="credit", settings_row=row
                        ),
                        "preview_quotation": preview_receipt_number(
                            kind="quotation", settings_row=row
                        ),
                        "preview_trade_out": preview_receipt_number(
                            kind="trade_out", settings_row=row
                        ),
                        "preview_trade_in": preview_receipt_number(
                            kind="trade_in", settings_row=row
                        ),
                        "preview_gift": preview_receipt_number(
                            kind="gift", settings_row=row
                        ),
                    }
                )
            messages.success(request, "Receipt number formats updated.")
            return redirect(request.path)
        if action == "set_mpesa_payment_details":
            try:
                row = set_mpesa_payment_details(
                    collection_type=request.POST.get("mpesa_collection_type") or "",
                    business_number=request.POST.get("mpesa_business_number") or "",
                    account_number=request.POST.get("mpesa_account_number") or "",
                    till_number=request.POST.get("mpesa_till_number") or "",
                    phone_number=request.POST.get("mpesa_phone_number") or "",
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            details = row.mpesa_payment_details()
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
                    }
                )
            messages.success(request, "Payment details updated.")
            return redirect(request.path)
        if action == "set_receipt_font_style":
            try:
                row = set_receipt_font_style(
                    size=request.POST.get("receipt_font_size") or "",
                    weight=request.POST.get("receipt_font_weight") or "",
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            font = receipt_font_style(row)
            if wants_json:
                return JsonResponse({"ok": True, **font})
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
                row = set_receipt_qr_settings(
                    enabled=enabled,
                    content=request.POST.get("receipt_qr_content") or "",
                    website=request.POST.get("receipt_qr_website") or "",
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            qr = receipt_qr_for_settings(
                row,
                preview={
                    "receipt_number": preview_receipt_number(kind="sale", settings_row=row),
                    "kind": "Sale",
                    "shop_name": (get_company_profile().name or "WESTLANDS BRANCH").upper(),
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
                    }
                )
            messages.success(request, "Receipt QR settings updated.")
            return redirect(request.path)
        if action == "set_maintainer_phone":
            try:
                row = set_maintainer_phone(
                    phone_number=request.POST.get("maintainer_phone") or ""
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "maintainer_phone": row.maintainer_phone or "",
                        "maintainer": receipt_maintainer_line(row),
                    }
                )
            messages.success(request, "Maintainer phone updated.")
            return redirect(request.path)
        if action == "set_return_notice_text":
            try:
                row = set_return_notice_text(
                    text=request.POST.get("return_notice_text") or ""
                )
            except ValidationError as exc:
                message = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                if wants_json:
                    return JsonResponse({"ok": False, "error": message}, status=400)
                messages.error(request, message)
                return redirect(request.path)
            if wants_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "return_notice_text": row.return_notice_text or "",
                        "return_notice": receipt_return_notice_line(row),
                    }
                )
            messages.success(request, "Return policy text updated.")
            return redirect(request.path)
        if wants_json:
            return JsonResponse({"ok": False, "error": "Unknown action."}, status=400)
        messages.error(request, "Unknown action.")
        return redirect(request.path)

    pos = get_company_pos_settings()
    from .workspace import hr_section_url
    from shops.services import POS_EMPLOYEE_PERMISSION_LINKS

    permissions_url = hr_section_url(context["profile"].role, "permissions")
    show_employee_perm_links = template_name == "employees/settings_pos.html"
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
            toggle_payload = {
                "field": field,
                "label": label,
                "enabled": enabled,
            }
            if show_employee_perm_links:
                perm = POS_EMPLOYEE_PERMISSION_LINKS.get(field)
                if perm:
                    module_slug, _sub_slug, perm_label = perm
                    toggle_payload["employee_perm"] = {
                        "label": perm_label,
                        "href": f"{permissions_url}#module-{module_slug}",
                    }
            toggles.append(toggle_payload)
        groups.append(
            {
                "title": group["title"],
                "summary": group["summary"],
                "tab": group.get("tab") or "",
                "requires_channels": bool(group.get("requires_channels")),
                "hide_when_no_mpesa": bool(group.get("hide_when_no_mpesa")),
                "show_stk_push": bool(group.get("show_stk_push")),
                "show_tax_percent": bool(group.get("show_tax_percent")),
                "show_delivery_amount": bool(group.get("show_delivery_amount")),
                "show_open_close_schedule": bool(
                    group.get("show_open_close_schedule")
                ),
                "show_session_timeouts": bool(group.get("show_session_timeouts")),
                "toggles": toggles,
            }
        )
    paper_width = pos.receipt_paper_width if pos.receipt_paper_width in ("80", "58") else "80"
    from decimal import Decimal

    company = get_company_profile()
    font = receipt_font_style(pos)
    preview_subtotal = Decimal("3700.00")
    preview_tax = Decimal("0.00")
    preview_tax_percent = Decimal(pos.tax_percent or 0).quantize(Decimal("0.01"))
    if pos.enable_tax and preview_tax_percent > 0:
        preview_tax = (preview_subtotal * preview_tax_percent / Decimal("100")).quantize(
            Decimal("0.01")
        )
    preview_total = (preview_subtotal + preview_tax).quantize(Decimal("0.01"))

    def _money(value: Decimal) -> str:
        return f"{value:,.0f}"

    from django.urls import reverse

    stk_shop = stk_shop_activation_status(pos=pos)
    from shops.models import PAYMENT_METHOD_TOGGLES

    payment_methods_enabled = any(
        bool(getattr(pos, field, False)) for field in PAYMENT_METHOD_TOGGLES.values()
    )
    context.update(
        {
            "pos_settings": pos,
            "pos_setting_groups": groups,
            "pos_payment_methods_enabled": payment_methods_enabled,
            "pos_settings_flags": pos_settings_as_dict(pos),
            "pos_enabled_count": enabled_count,
            "pos_toggle_count": toggle_count,
            "stk_shop": stk_shop,
            "daraja_settings_url": settings_section_url(
                context["profile"].role, "company-daraja"
            ),
            "working_hours_enabled": bool(
                get_company_working_hours_settings().enabled
            ),
            "open_close_times_shops": (
                list_working_hours_shop_rows() if show_employee_perm_links else []
            ),
            "working_hours_settings_url": settings_section_url(
                context["profile"].role, "working-hours"
            ),
            "tax_percent_value": f"{pos.tax_percent:.0f}",
            "delivery_amount_value": f"{pos.delivery_amount:.0f}",
            "employee_timeout_minutes": int(
                getattr(pos, "employee_session_timeout_minutes", 0) or 0
            ),
            "shop_timeout_minutes": int(
                getattr(pos, "shop_session_timeout_minutes", 0) or 0
            ),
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
                "shop_name": (company.name or "WESTLANDS BRANCH").upper(),
                "shop_location": company.location or "Waiyaki Way, Nairobi",
                "shop_phone": company.phone_number or "+254 712 000 111",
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
    )
    context["receipt_qr"] = receipt_qr_for_settings(
        pos, preview=context["receipt_preview"]
    )
    context["receipt_preview"]["qr"] = context["receipt_qr"]
    logo_url = ""
    try:
        if company.logo:
            logo_url = company.logo.url
    except (ValueError, AttributeError):
        logo_url = ""
    context["receipt_preview"]["logo_url"] = logo_url
    # Convert nested tuples so json_script / sample print can serialize cleanly.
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
        "qr": context["receipt_qr"],
    }
    copy_previews = []
    for copy in receipt_print_copies(pos):
        preview = apply_receipt_copy(
            base_sample_ticket, copy["role"], settings_row=pos
        )
        if not copy["include_qr"]:
            preview["qr"] = {
                "ready": False,
                "image_data_url": "",
                "label": "",
                "payload": "",
            }
        else:
            preview["qr"] = context["receipt_qr"]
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
        "qr": context["receipt_qr"],
        "paper_width": paper_width,
        "font": {
            "size": font["size"],
            "weight": font["weight"],
            "size_px_80": font["size_px_80"],
            "size_px_58": font["size_px_58"],
            "weight_css": font["weight_css"],
        },
    }
    return render(request, template_name, context)


def employee_logout(request):
    from .portal_auth import end_employee_session

    end_employee_session(request)
    return redirect("core:landing")


@require_http_methods(["GET", "POST"])
def switch_to_employee_login(request):
    """Open the employee login page without ending the current session."""
    return redirect("employees:login")
