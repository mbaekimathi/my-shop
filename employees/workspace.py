from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.urls import reverse

from .access import profile_support_pass, role_home_url_name, role_url_segment
from .models import EmployeeRole

ROLE_PAGE_META = {
    EmployeeRole.EMPLOYEE: {
        "title": "Employee Workspace",
        "headline": "Employee workspace",
        "summary": "View your profile and account details.",
        "icon": "badge-check",
    },
    EmployeeRole.SUPER_ADMIN: {
        "title": "Super Admin",
        "headline": "System control center",
        "summary": "Manage employee approvals, roles, and account status.",
        "icon": "shield-check",
    },
    EmployeeRole.COMPANY_MANAGER: {
        "title": "Company Manager",
        "headline": "Company workspace",
        "summary": "Your company manager workspace.",
        "icon": "building-2",
    },
    EmployeeRole.SHOP_MANAGER: {
        "title": "Shop Manager",
        "headline": "Shop workspace",
        "summary": "Your shop manager workspace.",
        "icon": "store",
    },
    EmployeeRole.COMPANY_STORE_MANAGER: {
        "title": "Company Store Manager",
        "headline": "Company store workspace",
        "summary": "Manage all stores, stock, and floor operations across the company.",
        "icon": "store",
    },
    EmployeeRole.SHOP_STORE_MANAGER: {
        "title": "Shop Store Manager",
        "headline": "Shop store workspace",
        "summary": "Manage stock and floor operations for your allocated shops.",
        "icon": "store",
    },
    EmployeeRole.SHOP_CASHIER: {
        "title": "Shop Cashier",
        "headline": "Cashier workspace",
        "summary": "Your cashier workspace.",
        "icon": "scan-barcode",
    },
    EmployeeRole.IT_SUPPORT: {
        "title": "IT Support",
        "headline": "Support workspace",
        "summary": "Your IT support workspace.",
        "icon": "monitor-cog",
    },
    EmployeeRole.COMPANY_ACCOUNTANT: {
        "title": "Company Accountant",
        "headline": "Accountant workspace",
        "summary": "Review analytics, cashier reports, and stock movement across the company.",
        "icon": "calculator",
    },
    EmployeeRole.RIDER: {
        "title": "Rider",
        "headline": "Rider workspace",
        "summary": "Accept open deliveries and complete jobs assigned to you.",
        "icon": "bike",
    },
}


DASHBOARD_MODULES = (
    {
        "slug": "stock-management",
        "label": "Stock Management",
        "icon": "package",
        "summary": "Track stock levels and inventory movement.",
    },
    {
        "slug": "analytics",
        "label": "Analytics",
        "icon": "bar-chart-3",
        "summary": "Decision analytics for revenue, stock, people, and costs.",
    },
    {
        "slug": "item-management",
        "label": "Item Management",
        "icon": "tags",
        "summary": "Manage products, SKUs, and pricing.",
    },
    {
        "slug": "hr-management",
        "label": "HR Management",
        "icon": "users",
        "summary": "Handle staff records, roles, and approvals.",
    },
    {
        "slug": "shop-management",
        "label": "Shop Management",
        "icon": "store",
        "summary": "Configure shops, floors, and operations.",
    },
    {
        "slug": "whatsapp",
        "label": "Communications",
        "icon": "messages-square",
        "summary": "Twilio and SMS credentials plus WhatsApp automations, broadcasts, and item shares.",
    },
)

DASHBOARD_MODULE_BY_SLUG = {module["slug"]: module for module in DASHBOARD_MODULES}


def get_dashboard_modules(role):
    """Resolved module links for dashboard sidebar navigation."""
    from .module_permissions import STORE_MANAGER_DASHBOARD_MODULES

    segment = role_url_segment(role)
    modules = DASHBOARD_MODULES
    if role == EmployeeRole.RIDER:
        modules = []
    elif role == EmployeeRole.COMPANY_STORE_MANAGER:
        modules = [
            module
            for module in DASHBOARD_MODULES
            if module["slug"] in STORE_MANAGER_DASHBOARD_MODULES
        ]
    return [
        {
            **module,
            "href": reverse(
                "employees:workspace_module",
                kwargs={"role_segment": segment, "module_slug": module["slug"]},
            ),
        }
        for module in modules
    ]


def get_dashboard_module(slug, role):
    module = DASHBOARD_MODULE_BY_SLUG.get(slug)
    if module is None:
        return None
    segment = role_url_segment(role)
    return {
        **module,
        "href": reverse(
            "employees:workspace_module",
            kwargs={"role_segment": segment, "module_slug": module["slug"]},
        ),
    }


WORKSPACE_DASHBOARD_VIEWS = frozenset(
    {
        "employees:dashboard",
        "employees:role_employee",
        "employees:role_super_admin",
        "employees:role_super_admin_page",
        "employees:role_super_admin_dashboard",
        "employees:role_company_manager",
        "employees:role_shop_manager",
        "employees:role_company_store_manager",
        "employees:role_shop_store_manager",
        "employees:role_shop_cashier",
        "employees:role_it_support",
        "employees:role_company_accountant",
        "employees:role_rider",
    }
)


def is_workspace_dashboard(request):
    view_name = getattr(getattr(request, "resolver_match", None), "view_name", None)
    return view_name in WORKSPACE_DASHBOARD_VIEWS


def _with_request_query(url, request, *, drop=()):
    """Append current GET filters to a parent URL, dropping helper params."""
    params = request.GET.copy()
    for key in drop:
        params.pop(key, None)
    query = params.urlencode()
    if query:
        return f"{url}?{query}"
    return url


def _same_origin_previous_path(request):
    """Previous same-origin page, if it is a different URL from the current one."""
    from urllib.parse import urlparse

    raw = (request.META.get("HTTP_REFERER") or "").strip()
    if not raw:
        return None
    try:
        parsed = urlparse(raw)
    except ValueError:
        return None
    host = (request.get_host() or "").lower()
    if parsed.netloc and parsed.netloc.lower() != host:
        return None
    path = parsed.path or ""
    if not path.startswith("/"):
        return None
    lowered = path.lower()
    if any(
        marker in lowered
        for marker in ("/logout", "/login", "/static/", "/sw.js", "/api/")
    ):
        return None
    previous = f"{path}?{parsed.query}" if parsed.query else path

    def _norm(url):
        url_path, _, query = url.partition("?")
        return (url_path.rstrip("/") or "/", query)

    if _norm(previous) == _norm(request.get_full_path() or "/"):
        return None
    return previous


def _my_shop_workspace_href(kwargs):
    shop_id = kwargs.get("shop_id")
    if shop_id:
        return reverse("employees:my_shop_workspace", kwargs={"shop_id": shop_id})
    return reverse("employees:my_shop")


def _workspace_parent_url(request, role):
    """Fallback parent URL when there is no usable referer."""
    match = getattr(request, "resolver_match", None)
    if match is None:
        return reverse(role_home_url_name(role))

    view_name = match.view_name
    kwargs = match.kwargs
    segment = role_url_segment(role)
    dashboard = reverse(role_home_url_name(role))

    if view_name in {
        "employees:profile",
        "employees:settings",
        "employees:role_settings",
        "employees:workspace_module",
        "employees:marketing_links",
        "employees:rider_open_deliveries",
        "employees:rider_active_deliveries",
        "employees:rider_completed_deliveries",
        "employees:store_stock_in",
        "employees:store_stock_out",
        "employees:store_stock_report",
    }:
        return dashboard

    if view_name in {"employees:settings_section", "employees:role_settings_section"}:
        section = kwargs.get("section")
        if section == "company-receipt":
            return settings_section_url(role, "company-pos")
        if section == "message-drafts":
            if role in (
                EmployeeRole.IT_SUPPORT,
                EmployeeRole.SUPER_ADMIN,
                EmployeeRole.COMPANY_MANAGER,
                EmployeeRole.SHOP_MANAGER,
            ):
                return marketing_links_url()
            return settings_url(role)
        if section in {"twilio", "sms", "whatsapp"}:
            return settings_section_url(role, "communication-settings")
        return settings_url(role)

    if view_name in {
        "employees:whatsapp_catalogue",
        "employees:whatsapp_contacts",
        "employees:whatsapp_inbox",
        "employees:marketing_activities",
    }:
        return marketing_links_url()

    if view_name == "employees:marketing_activity_detail":
        return marketing_activities_url(role)

    if view_name == "employees:analytics_section":
        section = (kwargs.get("section") or "").strip().lower()
        from .analytics_services import ANALYTICS_DASHBOARD_SECTION_SLUGS

        if section in ANALYTICS_DASHBOARD_SECTION_SLUGS:
            return dashboard
        return analytics_url(role)

    if view_name == "employees:analytics_supplier_account":
        from_section = (request.GET.get("from") or "").strip().lower()
        kind = (kwargs.get("kind") or "").strip().lower()
        if from_section in ("expenses", "suppliers"):
            section = from_section
        elif kind == "expense":
            section = "expenses"
        else:
            section = "suppliers"
        return _with_request_query(
            analytics_section_url(role, section),
            request,
            drop=("from",),
        )

    if view_name == "employees:analytics_shelf_supplier_account":
        return _with_request_query(
            analytics_section_url(role, "suppliers"),
            request,
            drop=("from", "name", "phone"),
        )

    if view_name == "employees:analytics_item_suppliers":
        return _with_request_query(
            analytics_section_url(role, "suppliers"),
            request,
            drop=("from",),
        )

    if view_name in {
        "employees:analytics_client_account",
        "employees:analytics_client_credit",
    }:
        from_credits = "/analytics/credits/" in (request.path or "")
        section = "credits" if from_credits else "clients"
        return _with_request_query(analytics_section_url(role, section), request)

    if view_name == "employees:analytics_client_credit_audit":
        client_id = kwargs.get("client_id")
        if client_id:
            href = reverse(
                "employees:analytics_client_credit",
                kwargs={"role_segment": segment, "client_id": client_id},
            )
            return _with_request_query(href, request)
        return analytics_section_url(role, "credits")

    if view_name == "employees:analytics_receipts_list":
        return _with_request_query(analytics_section_url(role, "receipts"), request)

    if view_name in {
        "employees:my_shop",
        "employees:my_shop_select",
        "employees:my_shop_workspace",
    }:
        return dashboard

    if view_name in {
        "employees:my_shop_buy_stock",
        "employees:my_shop_catalog",
        "employees:my_shop_stock_requests",
        "employees:my_shop_register_expense",
        "employees:my_shop_receipts",
        "employees:my_shop_reprint",
        "employees:my_shop_day_toggle",
    }:
        return _my_shop_workspace_href(kwargs)

    if view_name == "employees:my_shop_receipt_detail":
        shop_id = kwargs.get("shop_id")
        if shop_id:
            return reverse("employees:my_shop_receipts", kwargs={"shop_id": shop_id})
        return _my_shop_workspace_href(kwargs)

    if view_name == "employees:my_shop_receipt_return":
        shop_id = kwargs.get("shop_id")
        receipt_id = kwargs.get("receipt_id")
        if shop_id and receipt_id:
            return reverse(
                "employees:my_shop_receipt_detail",
                kwargs={"shop_id": shop_id, "receipt_id": receipt_id},
            )
        if shop_id:
            return reverse("employees:my_shop_receipts", kwargs={"shop_id": shop_id})
        return _my_shop_workspace_href(kwargs)

    if view_name == "employees:stock_serial_history":
        item_id = kwargs.get("item_id")
        if item_id:
            return _with_request_query(
                reverse(
                    "employees:stock_serial_detail",
                    kwargs={"role_segment": segment, "item_id": item_id},
                ),
                request,
            )
        return stock_management_url(role, "serials")

    if view_name in {
        "employees:stock_serial_detail",
        "employees:stock_serial_return_client",
        "employees:stock_serial_return_guest",
        "employees:stock_management_catalog",
        "employees:stock_management_print",
    }:
        return stock_management_url(role, "serials" if "serial" in view_name else "view")

    if view_name in {
        "employees:item_management_catalog",
        "employees:item_management_price_list",
    }:
        return reverse(
            "employees:workspace_module",
            kwargs={"role_segment": segment, "module_slug": "item-management"},
        )

    if view_name in {
        "employees:hr_management",
        "employees:hr_management_page",
    }:
        return dashboard

    if view_name == "employees:hr_section":
        return hr_management_url(role)

    if view_name in {
        "employees:hr_employee_approvals",
        "employees:hr_employee_approvals_page",
    }:
        return hr_management_url(role)

    return dashboard


def workspace_back_url(request, role):
    """Previous page when possible, otherwise the parent page in the site hierarchy."""
    if is_workspace_dashboard(request):
        return None

    previous = _same_origin_previous_path(request)
    if previous:
        return previous

    return _workspace_parent_url(request, role)


def _link(
    label,
    icon,
    *,
    url_name=None,
    href=None,
    active=False,
    danger=False,
    muted=False,
    badge=None,
    live_badge=False,
    nav_key="",
    new_tab=False,
    sidebar_only=False,
    child=False,
    child_open=False,
    group=False,
    group_open=False,
):
    item = {
        "type": "link",
        "label": label,
        "icon": icon,
        "active": active,
        "danger": danger,
        "muted": muted,
    }
    if child:
        item["child"] = True
    if child_open:
        item["child_open"] = True
    if group:
        item["group"] = True
    if group_open:
        item["group_open"] = True
    if url_name:
        item["url_name"] = url_name
        item["href"] = reverse(url_name)
    elif href:
        item["href"] = href
    if new_tab:
        item["new_tab"] = True
    if sidebar_only:
        item["sidebar_only"] = True
    if nav_key:
        item["nav_key"] = nav_key
    if live_badge:
        item["live_badge"] = True
        item["badge"] = int(badge or 0)
    elif badge is not None and int(badge) > 0:
        item["badge"] = int(badge)
    return item


def marketing_links_url():
    return reverse("employees:marketing_links")


def marketing_activities_url(role):
    return reverse(
        "employees:marketing_activities",
        kwargs={"role_segment": role_url_segment(role)},
    )


def marketing_activity_url(role, campaign_id):
    return reverse(
        "employees:marketing_activity_detail",
        kwargs={
            "role_segment": role_url_segment(role),
            "campaign_id": campaign_id,
        },
    )


def whatsapp_contacts_url(role):
    return reverse(
        "employees:whatsapp_contacts",
        kwargs={"role_segment": role_url_segment(role)},
    )


def whatsapp_inbox_url(role):
    return reverse(
        "employees:whatsapp_inbox",
        kwargs={"role_segment": role_url_segment(role)},
    )


def my_shop_url(*, switch=False):
    url = reverse("employees:my_shop")
    return f"{url}?switch=1" if switch else url


def _myshop_link(*, active=False):
    from shops.services import get_company_display_name

    return _link(get_company_display_name(), "store", href=my_shop_url(), active=active)


def _employee_login_switch_link():
    """Sign out current shop/employee session and open employee login."""
    return _link(
        "Employee Login",
        "log-in",
        url_name="employees:to_employee_login",
    )


def _footer_site_links(
    *,
    myshop_active=False,
    settings_active=False,
    employee_login=False,
    profile=None,
    tail,
    settings_link=None,
):
    """System settings (or custom settings_link), MY-SHOP (or Employee Login), then page-specific footer links."""
    from .module_permissions import employee_may, employee_may_any

    links = []
    if settings_link is not None:
        links.append(settings_link)
    elif profile is not None and profile.role == EmployeeRole.SHOP_CASHIER:
        if employee_may_any(profile, "settings"):
            links.append(
                _link(
                    "Cashier settings",
                    "sliders-horizontal",
                    href=cashier_settings_url(),
                    active=settings_active,
                )
            )
    elif profile is not None and profile.role == EmployeeRole.COMPANY_ACCOUNTANT:
        # The accountant's settings surface is the Cashiers report's
        # ?mode=settings panel — company defaults for cashier settings —
        # since settings/home (the system settings hub) stays denied.
        if employee_may(profile, "settings", "company-pos"):
            links.append(
                _link(
                    "Accounts settings",
                    "sliders-horizontal",
                    href=(
                        f"{analytics_section_url(profile.role, 'balances')}"
                        "?mode=settings"
                    ),
                    active=settings_active,
                )
            )
    elif profile is not None and profile.role in (
        EmployeeRole.COMPANY_STORE_MANAGER,
        EmployeeRole.SHOP_STORE_MANAGER,
    ):
        # The store manager's settings surface is the Stock Management
        # ?mode=settings page — company-wide compulsory stock fields —
        # since settings/home (the system settings hub) stays denied. The
        # page is exempt from the shop-allocation gate, so the link stays
        # even before a shop is allocated.
        if employee_may(profile, "stock-management", "settings"):
            links.append(
                _link(
                    "Store settings",
                    "sliders-horizontal",
                    href=stock_management_url(profile.role, "settings"),
                    active=settings_active,
                )
            )
    elif profile is None or employee_may_any(profile, "settings"):
        links.append(
            _link(
                "System settings",
                "settings",
                href=(
                    settings_url(profile.role)
                    if profile is not None
                    else reverse("employees:settings")
                ),
                active=settings_active,
            )
        )
    if employee_login:
        links.append(_employee_login_switch_link())
    elif profile is None or employee_may_any(profile, "my-shop"):
        links.append(_myshop_link(active=myshop_active))
    links.extend(tail)
    return links


def _has_dashboard_nav_link(primary):
    return any(item.get("type") == "link" and item.get("label") == "Dashboard" for item in primary)


def resolve_sidebar_hrefs(sidebar):
    """Ensure every link item has a resolved href, and a Dashboard link unless this is the dashboard."""
    if not sidebar:
        return sidebar
    for section in ("primary", "footer"):
        for item in sidebar.get(section, []):
            if item.get("type") == "link" and "href" not in item and item.get("url_name"):
                item["href"] = reverse(item["url_name"])
    dashboard_url = sidebar.get("dashboard_url")
    if dashboard_url and not sidebar.get("omit_dashboard_link"):
        primary = list(sidebar.get("primary") or [])
        if not _has_dashboard_nav_link(primary):
            sidebar["primary"] = [
                _link("Dashboard", "layout-dashboard", href=dashboard_url),
                *primary,
            ]
    sidebar["quick_actions"] = [
        item
        for item in sidebar.get("primary") or []
        if not item.get("sidebar_only")
    ]
    return sidebar


def _dashboard_analytics_section_links(role, *, active_slug=None, profile=None):
    """Prominent analytics shortcuts from a role dashboard."""
    from .analytics_services import ANALYTICS_DASHBOARD_SECTION_SLUGS, ANALYTICS_SECTIONS
    from .module_permissions import employee_may

    wanted = ("credits", "suppliers", "clients")
    if role in (EmployeeRole.COMPANY_STORE_MANAGER, EmployeeRole.SHOP_STORE_MANAGER):
        wanted = ()
    elif role == EmployeeRole.EMPLOYEE:
        wanted = ("credits",)
    elif role == EmployeeRole.COMPANY_ACCOUNTANT:
        # Dashboard shortcuts mirror the accountant's read-only scope:
        # Cashiers report + Credits + Suppliers + Clients.
        wanted = ("balances", "credits", "suppliers", "clients")
    elif role in (
        EmployeeRole.IT_SUPPORT,
        EmployeeRole.COMPANY_MANAGER,
        EmployeeRole.SHOP_MANAGER,
    ):
        wanted = (*wanted, "balances")
    by_slug = {row["slug"]: row for row in ANALYTICS_SECTIONS}
    links = []
    for slug in wanted:
        if (
            slug not in ANALYTICS_DASHBOARD_SECTION_SLUGS
            and slug not in ("credits", "balances")
        ):
            continue
        section = by_slug.get(slug)
        if section is None:
            continue
        if profile is not None and not employee_may(profile, "analytics", slug):
            continue
        from shops.services import company_pos_analytics_section_visible

        if not company_pos_analytics_section_visible(slug):
            continue
        links.append(
            _link(
                section["label"],
                section["icon"],
                href=analytics_section_url(role, slug),
                active=active_slug == slug,
            )
        )
    return links


def _module_sidebar_links(role, *, active_slug=None, profile=None, skip_slugs=()):
    from .module_permissions import employee_may_any

    modules = get_dashboard_modules(role)
    if profile is not None:
        modules = [module for module in modules if employee_may_any(profile, module["slug"])]
    skip = frozenset(skip_slugs or ())
    links = []
    for module in modules:
        if module["slug"] in skip:
            continue
        links.append(
            _link(
                module["label"],
                module["icon"],
                href=module["href"],
                active=module["slug"] == active_slug if active_slug else False,
            )
        )
        if module["slug"] == "analytics":
            links.extend(
                _dashboard_analytics_section_links(
                    role, active_slug=active_slug, profile=profile
                )
            )
    return links


def sidebar_for_rider(profile=None, *, active="open"):
    """Sidebar for rider hub and delivery list pages.

    Open deliveries live on the rider home (``/rider/``). Active and completed
    stay as separate pages. Desktop keeps these in the sticky sidebar; mobile
    uses compact on-page cards instead.
    """
    dashboard_url = reverse("employees:role_rider")
    on_open_home = active in {"open", "dashboard"}
    primary = [
        _link(
            "Open deliveries",
            "inbox",
            url_name="employees:role_rider",
            active=on_open_home,
        ),
        _link(
            "My active deliveries",
            "navigation",
            url_name="employees:rider_active_deliveries",
            active=active == "active",
        ),
        _link(
            "Completed deliveries",
            "check-circle-2",
            url_name="employees:rider_completed_deliveries",
            active=active == "completed",
        ),
        _link(
            "Clock in / out",
            "clock",
            url_name="employees:employee_clock",
            active=active == "clock",
        ),
    ]
    return resolve_sidebar_hrefs(
        {
            "page": "rider_dashboard",
            "dashboard_url": dashboard_url,
            "omit_dashboard_link": True,
            "primary": primary,
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def store_stock_in_url():
    return reverse("employees:store_stock_in")


def store_stock_items_url():
    return reverse("employees:store_stock_items")


def store_stock_out_url():
    return reverse("employees:store_stock_out")


def store_stock_trade_url():
    return reverse("employees:store_stock_trade")


def store_stock_movement_url():
    return reverse("employees:store_stock_movement")


def store_stock_report_url():
    return reverse("employees:store_stock_report")


def store_shelf_stock_url():
    return reverse("employees:store_shelf_stock")


def store_till_url():
    return reverse("employees:store_till")


def store_till_role_url(role, *, shop_id=None):
    """Role-scoped store till URL — picker, or a specific shop's till."""
    kwargs = {"role_segment": role_url_segment(role)}
    if shop_id is not None:
        kwargs["shop_id"] = shop_id
        return reverse("employees:role_store_till_shop", kwargs=kwargs)
    return reverse("employees:role_store_till", kwargs=kwargs)


def _store_till_link(role, profile, *, active=None):
    """Store till entry — central till for the company manager, per-shop
    tills for the shop store manager. Gated on the open/close permission."""
    from .module_permissions import employee_may

    if profile is not None and not employee_may(
        profile, "my-shop", "open_close"
    ):
        return []
    href = (
        store_till_url()
        if role == EmployeeRole.COMPANY_STORE_MANAGER
        else store_till_role_url(role)
    )
    return [
        _link(
            "Store till",
            "landmark",
            href=href,
            active=active == "store-till" or active == "till",
        )
    ]


def _store_shelf_stock_link(profile, *, active):
    """Shelf stock shortcut for the Company Store Manager when any shop has Shelf mode on."""
    from .module_permissions import employee_may
    from .store_stock_views import shelf_mode_shops

    if profile is not None and not employee_may(profile, "my-shop", "shelf_stock"):
        return []
    if not shelf_mode_shops():
        return []
    return [
        _link("Shelf stock", "layers", href=store_shelf_stock_url(), active=active),
    ]


def _store_item_stock_links(*, active=None):
    """Central-store item stock nav — the five stock pages.

    Hidden under company-wide Shelf-only stock. The dashboard uses only the
    first link; the stock pages' sidebar carries all five.
    """
    from .store_stock_views import item_stock_tracking_enabled

    if not item_stock_tracking_enabled():
        return []
    return [
        _link(
            "Item stock",
            "boxes",
            href=store_stock_items_url(),
            active=active == "items",
        ),
        _action(
            "Item stock in",
            "package-plus",
            action="store-stock-in",
            href=store_stock_in_url(),
            active=active == "in",
        ),
        _action(
            "Item stock out",
            "package-minus",
            action="store-stock-out",
            href=store_stock_out_url(),
            active=active == "out",
        ),
        _action(
            "Item stock trade",
            "repeat",
            action="store-stock-trade",
            href=store_stock_trade_url(),
            active=active == "trade",
        ),
        _link(
            "Item stock movement",
            "arrow-down-up",
            href=store_stock_movement_url(),
            active=active == "movement",
        ),
        _link(
            "Item stock report",
            "bar-chart-3",
            href=store_stock_report_url(),
            active=active == "report",
        ),
        _link(
            "Shop store analytics",
            "banknote",
            href=stock_management_url(
                EmployeeRole.COMPANY_STORE_MANAGER, "shop-analytics"
            ),
            active=active == "shop-analytics",
        ),
    ]


def _shop_stock_scope_shops(profile):
    """Shops the stock links should consider for a shop-scoped manager:
    their actionable shops (allocated, or the acting-shop pick), or every
    active shop while unallocated — they can still pick one on the role
    picker / Switch shop menu, so the links must not vanish just because
    nothing is allocated yet."""
    from items.services import actionable_shops_for_profile
    from shops.models import Shop

    shops = actionable_shops_for_profile(profile)
    if shops:
        return shops
    return list(Shop.objects.filter(is_hidden=False, is_suspended=False))


def _shop_item_stock_link(role, profile, *, active=None):
    """Item stock entry for the Shop Store Manager — the stock-management
    item view, scoped to the manager's shops. Hidden unless at least one of
    those shops tracks item stock."""
    from .module_permissions import employee_may
    from .store_stock_views import item_stock_tracking_enabled
    from items.views import _shop_stock_tracking_enabled

    if not item_stock_tracking_enabled():
        return []
    if profile is not None:
        if not employee_may(profile, "stock-management", "view"):
            return []
        if not any(
            _shop_stock_tracking_enabled(shop)
            for shop in _shop_stock_scope_shops(profile)
        ):
            return []
    return [
        _link(
            "Item stock",
            "boxes",
            href=stock_management_url(role, "view"),
            active=active == "item-stock",
        )
    ]


def _shop_shelf_stock_link(role, profile, *, active=None):
    """Shelf stock entry for the Shop Store Manager — the stock-management
    Shelf tab, scoped to the manager's shops. Hidden unless at least one of
    those shops runs Shelf mode."""
    from .module_permissions import employee_may
    from .store_stock_views import shelf_mode_shops
    from items.views import _shop_shelf_mode_enabled

    if profile is not None and not employee_may(
        profile, "my-shop", "shelf_stock"
    ):
        return []
    if profile is None:
        if not shelf_mode_shops():
            return []
    elif not any(
        _shop_shelf_mode_enabled(shop)
        for shop in _shop_stock_scope_shops(profile)
    ):
        return []
    return [
        _link(
            "Shelf stock",
            "layers",
            href=f"{stock_management_url(role, 'view')}&tab=shelf",
            active=active == "shelf-stock",
        )
    ]


def _shop_stock_group_links(role, profile, *, active_slug=None):
    """Stock Management group for the Shop Store Manager — a collapsible
    parent with the shop-scoped Item stock / Shelf stock children."""
    links = [
        *_shop_item_stock_link(role, profile, active=active_slug),
        *_shop_shelf_stock_link(role, profile, active=active_slug),
    ]
    if links:
        for link in links:
            link["child"] = True
        links.insert(
            0,
            _link(
                "Stock Management",
                "warehouse",
                href=stock_management_url(role, "view"),
                active=active_slug in ("item-stock", "shelf-stock"),
                sidebar_only=True,
                group=True,
            ),
        )
    return links


def _shelf_requisition_badge(profile):
    """Pending shelf requisition count for the nav badge — 0 stays silent."""
    if profile is None:
        return 0
    from items.services import actionable_shops_for_profile
    from items.shelf_requisition import pending_requisition_count
    from .store_stock_views import shelf_mode_shops

    shelf_shops = {shop.pk for shop in shelf_mode_shops()}
    shops = [
        shop
        for shop in actionable_shops_for_profile(profile)
        if shop.pk in shelf_shops
    ]
    return pending_requisition_count(shops, profile, kind="shelf")


def _item_requisition_badge(profile):
    """Pending item requisition count for the nav badge — 0 stays silent."""
    if profile is None:
        return 0
    from items.services import actionable_shops_for_profile
    from items.shelf_requisition import pending_requisition_count
    from items.views import _shop_stock_tracking_enabled

    shops = [
        shop
        for shop in actionable_shops_for_profile(profile)
        if _shop_stock_tracking_enabled(shop)
    ]
    return pending_requisition_count(shops, profile, kind="item")


def _store_shelf_nav_links(profile, *, active=None):
    """Shelf stock nav for the stock sidebar — register stays a popup action."""
    from .module_permissions import employee_may
    from .store_stock_views import shelf_mode_shops

    if profile is not None and not employee_may(profile, "my-shop", "shelf_stock"):
        return []
    if not shelf_mode_shops():
        return []
    base = store_shelf_stock_url()
    return [
        # Register sits at the top — it's the only way new shelf items are
        # added, so it shouldn't be buried under the ledgers.
        _action(
            "Register shelf stock item",
            "package-plus",
            action="shelf-stock",
            href=f"{base}?shelf=1",
        ),
        _link(
            "Shelf stock",
            "layers",
            href=base,
            active=active == "shelf-stock",
        ),
        _action(
            "Shelf stock in",
            "package-plus",
            action="shelf-stock-in",
            href=f"{base}?mode=in",
            active=active == "shelf-in",
        ),
        _action(
            "Shelf stock out",
            "package-minus",
            action="shelf-stock-out",
            href=f"{base}?mode=out",
            active=active == "shelf-out",
        ),
        _action(
            "Shelf stock trade",
            "repeat",
            action="shelf-stock-trade",
            href=f"{base}?mode=trade",
            active=active == "shelf-trade",
        ),
        _link(
            "Shelf requisition",
            "clipboard-pen",
            href=f"{base}?mode=requisition",
            active=active == "shelf-requisition",
        ),
        _link(
            "Requisitions",
            "files",
            href=f"{base}?mode=requisitions",
            active=active == "shelf-requisitions",
            badge=_shelf_requisition_badge(profile),
        ),
        _link(
            "Shelf stock movement",
            "arrow-down-up",
            href=f"{base}?mode=movements",
            active=active == "shelf-movements",
        ),
        _link(
            "Shelf stock report",
            "bar-chart-3",
            href=f"{base}?mode=report",
            active=active == "shelf-report",
        ),
        _link(
            "Shelf stock audits",
            "clipboard-pen",
            href=f"{base}?mode=audits",
            active=active == "shelf-audits",
        ),
        _link(
            "Suspended items",
            "circle-pause",
            href=f"{base}?mode=suspended",
            active=active == "shelf-suspended",
        ),
    ]


def _sidebar_shelf_scope(shop_ids, profile=None):
    """True when the whole current stock scope runs shelf-only stock.

    A single selected shelf-only shop counts; with no selection (All shops)
    the scope is every actionable shop — shelf links only when they all run
    shelf-only stock (e.g. company-wide shelf mode).
    """
    from shops.models import Shop
    from shops.services import get_effective_pos_settings

    def _shelf_only(shop):
        if shop is None:
            return False
        pos = get_effective_pos_settings(shop)
        return bool(
            getattr(pos, "enable_shelf_mode", False)
            and not getattr(pos, "enable_stock_tracking", True)
        )

    if shop_ids:
        if len(shop_ids) != 1:
            return False
        return _shelf_only(
            Shop.objects.filter(
                pk=shop_ids[0], is_hidden=False, is_suspended=False
            ).first()
        )
    if profile is None:
        return False
    from items.services import actionable_shops_for_profile

    shops = actionable_shops_for_profile(profile)
    return bool(shops) and all(_shelf_only(shop) for shop in shops)


def _stock_management_shelf_links(role, profile):
    """Shelf stock sidebar action — opens the register-shelf-item popup."""
    from items.services import actionable_shops_for_profile

    from .module_permissions import employee_may
    from .store_stock_views import shelf_mode_shops

    if profile is None or not employee_may(profile, "my-shop", "shelf_stock"):
        return []
    actionable_ids = {shop.pk for shop in actionable_shops_for_profile(profile)}
    if not [shop for shop in shelf_mode_shops() if shop.pk in actionable_ids]:
        return []
    base = stock_management_url(role, "view")
    sep = "&" if "?" in base else "?"
    return [
        _action(
            "Register shelf stock item",
            "package-plus",
            action="shelf-stock",
            href=f"{base}{sep}tab=shelf&shelf=1",
        )
    ]


def _it_support_shelf_stock_available(profile):
    """Whether the profile should see shelf-stock links (read access + a shelf-mode shop in scope)."""
    from .store_stock_views import profile_can_view_shelf_stock, shelf_mode_shops

    if profile is not None and not profile_can_view_shelf_stock(profile):
        return False

    if profile is None:
        return bool(shelf_mode_shops())
    from items.services import actionable_shops_for_profile

    actionable_ids = {shop.pk for shop in actionable_shops_for_profile(profile)}
    return any(shop.pk in actionable_ids for shop in shelf_mode_shops())


def _it_support_stock_links(role, *, active_slug=None, profile=None):
    """Item / shelf stock dashboard links — replace the Stock Management entry."""
    from .module_permissions import employee_may_any
    from .store_stock_views import item_stock_tracking_enabled

    if profile is not None and not employee_may_any(profile, "stock-management"):
        return []
    base = stock_management_url(role, "view")
    links = []
    if item_stock_tracking_enabled():
        links.append(
            _link(
                "Item stock management",
                "boxes",
                href=base,
                active=active_slug == "item-stock",
                child=True,
            )
        )
    if _it_support_shelf_stock_available(profile):
        links.append(
            _link(
                "Shelf stock management",
                "layers",
                href=f"{base}&tab=shelf",
                active=active_slug == "shelf-stock",
                child=True,
            )
        )
    if len(links) > 1:
        for link in links:
            link["child"] = True
        links.insert(
            0,
            _link(
                "Store management",
                "warehouse",
                href=base,
                active=active_slug in ("item-stock", "shelf-stock"),
                sidebar_only=True,
                group=True,
            ),
        )
    else:
        for link in links:
            link.pop("child", None)
    return links


def sidebar_for_store_stock(role, *, profile=None, active="in"):
    """Sidebar for central store stock + shelf stock pages.

    Each stock area carries only its own nav links — item pages never show
    shelf links, shelf pages never show item links.
    """
    dashboard_url = reverse(role_home_url_name(role))
    on_shelf = str(active or "").startswith("shelf")
    primary = (
        _store_shelf_nav_links(profile, active=active)
        if on_shelf
        else _store_item_stock_links(active=active)
    )
    primary = [
        *primary,
        *_store_till_link(role, profile, active=active),
        *_store_management_link(role, profile, active=active),
    ]
    return resolve_sidebar_hrefs(
        {
            "page": "store_stock",
            "dashboard_url": dashboard_url,
            "primary": primary,
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def store_management_url(role, *, page="requisitions"):
    """Shared store management workspace — approver / issuer roles."""
    base = reverse(
        "employees:role_store_management",
        kwargs={"role_segment": role_url_segment(role)},
    )
    if page and page != "requisitions":
        return f"{base}?page={page}"
    return base


def _store_management_badge(profile) -> int:
    """Actionable requisitions in scope — pending approvals for approver
    roles plus submitted docs awaiting issue for shelf stockers."""
    from items.services import actionable_shops_for_profile
    from items.shelf_requisition import (
        approvable_requisition_count,
        pending_requisition_count,
        profile_can_approve_requisition,
    )
    from .module_permissions import employee_may
    from .store_stock_views import shelf_mode_shops

    if profile is None:
        return 0
    from items.views import _shop_stock_tracking_enabled

    shelf_ids = {shop.pk for shop in shelf_mode_shops()}
    shops = [
        shop
        for shop in actionable_shops_for_profile(profile)
        if shop.pk in shelf_ids or _shop_stock_tracking_enabled(shop)
    ]
    count = 0
    if profile_can_approve_requisition(profile):
        count += approvable_requisition_count(shops, profile)
    if employee_may(profile, "my-shop", "shelf_stock"):
        count += pending_requisition_count(shops, profile, kind="shelf")
    if employee_may(profile, "stock-management", "in"):
        count += pending_requisition_count(shops, profile, kind="item")
    return count


def _store_management_link(role, profile, *, active=None):
    """Store management entry — approver roles and anyone who may stock
    the shelf get the link."""
    from items.shelf_requisition import profile_can_approve_requisition
    from .store_stock_views import profile_can_view_shelf_stock

    if profile is not None and (
        profile.role == EmployeeRole.RIDER
        or not (
            profile_can_approve_requisition(profile)
            or profile_can_view_shelf_stock(profile)
        )
    ):
        return []
    return [
        _link(
            "Store management",
            "warehouse",
            href=store_management_url(role),
            active=active == "store-management",
            badge=(
                _store_management_badge(profile)
                if profile is not None
                else None
            ),
        )
    ]


def sidebar_for_store_management(
    role, *, profile=None, active="requisitions", report_params=None
):
    """Sidebar for the shared store management workspace — the
    Requisitions / Stock in / Reports tabs."""
    from .models import FULL_STOCK_WORKFLOW_ROLES
    from .module_permissions import employee_may

    dashboard_url = reverse(role_home_url_name(role))
    base = store_management_url(role)
    # The Reports tab keeps a focused sidebar — the same share /
    # manual-report links the shelf report page shows, scoped to roles
    # that can open the stock-management report surfaces.
    report_focus = active == "report" and role in FULL_STOCK_WORKFLOW_ROLES
    if report_focus:
        params = report_params or {"range": "day"}
        share_href = stock_management_url(
            role, "share", report_params=params
        )
        primary = []
        if profile is None or employee_may(
            profile, "stock-management", "share"
        ):
            primary.extend(
                [
                    _link(
                        "Issued requisitions",
                        "files",
                        href=f"{share_href}&tab=shelf&share=requisitions",
                    ),
                    _link(
                        "Purchases",
                        "package-plus",
                        href=f"{share_href}&tab=shelf&share=purchases",
                    ),
                    _link(
                        "Suppliers",
                        "truck",
                        href=f"{share_href}&tab=shelf&share=suppliers",
                    ),
                ]
            )
        if profile is None or employee_may(
            profile, "stock-management", "view"
        ):
            manual_href = stock_management_url(
                role, "manual-report", shop_id=params.get("shop_id", "")
            )
            manual_href += "&tab=shelf"
            if params.get("date"):
                manual_href += f"&date={params['date']}"
            primary.append(
                _link("Manual reports", "notebook-pen", href=manual_href)
            )
            usage_href = stock_management_url(
                role, "usage-report", report_params=params
            )
            usage_href += "&tab=shelf"
            primary.append(
                _link("Usage report", "pie-chart", href=usage_href)
            )
    else:
        primary = [
            _link(
                "Requisitions",
                "files",
                href=f"{base}?page=requisitions",
                active=active
                in ("requisitions", "requisition-doc", "requisition-edit"),
                badge=_store_management_badge(profile),
            ),
        ]
        if profile is None or employee_may(profile, "my-shop", "shelf_stock"):
            primary.append(
                _link(
                    "Stock in",
                    "package-plus",
                    href=f"{base}?page=stock-in",
                    active=active == "stock-in",
                )
            )
        primary.append(
            _link(
                "Reports",
                "bar-chart-3",
                href=f"{base}?page=report",
                active=active == "report",
            )
        )
    return resolve_sidebar_hrefs(
        {
            "page": "store_management",
            "dashboard_url": dashboard_url,
            "omit_dashboard_link": report_focus,
            "primary": primary,
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def _store_till_actions(*, is_open, can_record_drawing):
    """The till popup triggers — Drawings + Open/Close."""
    actions = []
    if can_record_drawing:
        actions.append(
            _action(
                "Record drawing",
                "hand-coins",
                action="store-till-drawing",
            )
        )
    actions.append(
        _action(
            "Close till" if is_open else "Open till",
            "lock" if is_open else "door-open",
            action="store-till-balance",
        )
    )
    return actions


def sidebar_for_store_till(
    role, *, profile=None, is_open=False, can_record_drawing=False
):
    """Focused store-till sidebar — just the Drawings and Open/Close popups."""
    dashboard_url = reverse(role_home_url_name(role))
    primary = _store_till_actions(
        is_open=is_open, can_record_drawing=can_record_drawing
    )
    return resolve_sidebar_hrefs(
        {
            "page": "store_till",
            "dashboard_url": dashboard_url,
            "primary": primary,
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def expense_modal_context(request, profile):
    """
    Context for the register-expense popup on non-floor pages.

    Only rendered when the employee has exactly one actionable shop —
    multi-shop staff still follow the action's data-href to MY-SHOP.
    """
    from items.services import actionable_shops_for_profile
    from shops.models import ExpenseCategory, ExpensePaymentStatus

    from .countries import COUNTRY_DIAL_CODES
    from .module_permissions import employee_may

    if profile is None or not employee_may(profile, "my-shop", "register_expense"):
        return {}
    shops = actionable_shops_for_profile(profile)
    if len(shops) != 1:
        return {}
    shop = shops[0]
    return {
        "register_expense_modal": True,
        "shop": shop,
        "expense_next": request.get_full_path(),
        "verify_login_code_url": reverse(
            "employees:my_shop_verify_login_code", kwargs={"shop_id": shop.pk}
        ),
        "expense_supplier_search_url": reverse("employees:expense_supplier_search"),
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
        "countries": COUNTRY_DIAL_CODES,
    }


def register_expense_action(profile):
    """Register-expense sidebar action — popup when the modal exists, else href."""
    from items.services import actionable_shops_for_profile

    shops = actionable_shops_for_profile(profile) if profile is not None else []
    href = (
        reverse(
            "employees:my_shop_register_expense",
            kwargs={"shop_id": shops[0].pk},
        )
        if len(shops) == 1
        else my_shop_url()
    )
    return _action(
        "Register expense",
        "wallet",
        action="register-expense",
        href=href,
    )


def prepayment_list_url(profile):
    """Role-scoped customer-prepayments list page."""
    role = getattr(profile, "role", None) or EmployeeRole.SHOP_CASHIER
    return reverse(
        "employees:role_prepayments",
        kwargs={"role_segment": role_url_segment(role)},
    )


def prepayment_action(profile):
    """Prepayment sidebar action — popup when the modal exists, else the list."""
    return _action(
        "Register prepayment",
        "piggy-bank",
        action="prepayment",
        href=prepayment_list_url(profile),
    )


def prepayment_modal_context(request, profile):
    """
    Context for the register-prepayment popup on role pages.

    Unlike sell / buy-stock, the popup also works for multi-shop staff
    (e.g. the company accountant) — the form carries a shop picker and posts
    to the role prepayments endpoint with a ``shop_id``.
    """
    from items.services import actionable_shops_for_profile
    from shops.services import prepayment_payment_options

    from .module_permissions import employee_may

    if profile is None or not employee_may(profile, "my-shop", "prepayments"):
        return {}
    shops = actionable_shops_for_profile(profile)
    if not shops:
        return {}
    options = []
    seen = set()
    for shop in shops:
        for method, label in prepayment_payment_options(shop=shop):
            if method in seen:
                continue
            seen.add(method)
            options.append((method, label))
    return {
        "prepayment_modal": True,
        "prepayment_form_url": prepayment_list_url(profile),
        "prepayment_next": request.get_full_path(),
        "prepayment_modal_shops": shops,
        "prepayment_modal_shop": shops[0] if len(shops) == 1 else None,
        "prepayment_payment_options": options,
    }


def _buy_stock_sidebar_flag(profile):
    """Company/shop POS 'Buy stock items' sidebar toggle (link-only)."""
    from items.services import actionable_shops_for_profile
    from shops.services import get_company_pos_settings, get_effective_pos_settings

    shops = actionable_shops_for_profile(profile) if profile is not None else []
    pos = (
        get_effective_pos_settings(shops[0])
        if len(shops) == 1
        else get_company_pos_settings()
    )
    return bool(getattr(pos, "enable_sidebar_buy_stock", True))


def buy_stock_modal_context(request, profile):
    """
    Context for the buy-stock popup on non-floor pages.

    Only rendered when the employee has exactly one actionable shop —
    multi-shop staff still follow the action's data-href to MY-SHOP.
    """
    import json as _json

    from django.core.cache import cache

    from items.models import Item
    from items.services import actionable_shops_for_profile
    from shops.services import (
        ITEM_ACTIVE_COUNT_CACHE_KEY,
        ITEM_ACTIVE_COUNT_CACHE_TTL,
        get_company_stock_settings,
        get_effective_pos_settings,
    )

    from .countries import COUNTRY_DIAL_CODES
    from .module_permissions import employee_may

    if profile is None or not employee_may(profile, "my-shop", "buy_stock"):
        return {}
    shops = actionable_shops_for_profile(profile)
    if len(shops) != 1:
        return {}
    shop = shops[0]
    if not getattr(
        get_effective_pos_settings(shop), "enable_sidebar_buy_stock", True
    ):
        return {}
    item_count = cache.get(ITEM_ACTIVE_COUNT_CACHE_KEY)
    if item_count is None:
        item_count = Item.objects.filter(is_suspended=False).count()
        cache.set(
            ITEM_ACTIVE_COUNT_CACHE_KEY, item_count, ITEM_ACTIVE_COUNT_CACHE_TTL
        )
    return {
        "buy_stock_modal": True,
        "shop": shop,
        "buy_stock_next": request.get_full_path(),
        "buy_stock_item_count": item_count,
        "countries": COUNTRY_DIAL_CODES,
        "supplier_search_url": reverse(
            "employees:my_shop_supplier_search", kwargs={"shop_id": shop.pk}
        ),
        "serial_check_url": reverse("employees:serial_in_stock_check"),
        "verify_login_code_url": reverse(
            "employees:my_shop_verify_login_code", kwargs={"shop_id": shop.pk}
        ),
        "stock_requirements_json": _json.dumps(
            get_company_stock_settings().as_requirements_dict()
        ),
        "stock_catalog_url": reverse(
            "employees:my_shop_buy_stock_catalog", kwargs={"shop_id": shop.pk}
        ),
    }


CASHIER_SALES_STATUSES = ("pending", "confirmed", "all")

_CASHIER_STATUS_LABELS = {
    "pending": "Pending",
    "confirmed": "Confirmed",
    "all": "All",
}


def _summary_display_for_status(summary: dict, status: str) -> dict:
    """Sales/revenue figures for one status bucket (pending|confirmed|all)."""
    if status == "pending":
        sales_total = summary["pending_total"]
        sales_count = summary["pending_count"]
    elif status == "confirmed":
        sales_total = summary["confirmed_total"]
        sales_count = summary["confirmed_count"]
    else:
        sales_total = summary["sales_total"]
        sales_count = summary["pending_count"] + summary["confirmed_count"]
    return {
        "sales_total": sales_total,
        "sales_count": sales_count,
        "methods": [
            {
                "key": row["key"],
                "label": row["label"],
                "amount": row["total"] if status == "all" else row[status],
            }
            for row in summary["methods"]
        ],
        "expenses_paid": summary["expenses_paid"],
        "revenue": sales_total - summary["expenses_paid"],
    }


def cashier_day_summaries_context(request, profile):
    """Per-shop open-day money summary rows for the cashier dashboard.

    The ?status=pending|confirmed|all filter picks which bucket the figures
    and payment-method breakdown display. `balance` carries the live day
    accounting (opening, sales, expenses, drawings, stock bought, expected
    till); a stale-open session still carries it — it is yesterday's data.
    """
    from items.services import actionable_shops_for_profile
    from shops.services import (
        day_sales_status_summary,
        day_session_balance_summary,
        get_last_closed_shop_day,
        shop_day_balance_channels,
        shop_day_floor_state,
    )

    shops = actionable_shops_for_profile(profile) if profile is not None else []
    if not shops:
        return {}
    status = (request.GET.get("status") or "all").strip().lower()
    if status not in CASHIER_SALES_STATUSES:
        status = "all"

    from .module_permissions import employee_may

    can_open_close = employee_may(profile, "my-shop", "open_close")
    can_record_drawing = employee_may(profile, "my-shop", "register_expense")
    support_pass = profile_support_pass(profile)
    back_url = request.get_full_path()

    rows = []
    for shop in shops:
        state = shop_day_floor_state(shop=shop)
        session = state.get("open_session")
        is_open = session is not None
        stale_open = bool(state.get("stale_open"))
        # Figures belong to the session THIS cashier opened — a day opened by
        # a colleague shows status only, no till data. A support pass
        # (IT support / super admin acting as cashier) counts as the opener
        # so the till is visible and the day stays actionable.
        own_session = is_open and (
            session.opened_by_id == profile.pk or support_pass
        )
        # Keep the real opener's name on support-pass rows too — the pass
        # needs to see which employee actually owns the session.
        other_opener = ""
        if (
            is_open
            and session.opened_by_id
            and session.opened_by_id != profile.pk
        ):
            other = session.opened_by.user
            other_opener = other.get_full_name() or other.username
        my_session = session if own_session else None
        summary = day_sales_status_summary(my_session) if my_session else {}
        rows.append(
            {
                "shop": shop,
                "session": my_session,
                "is_open": own_session,
                "other_open": is_open and not own_session,
                "other_opener": other_opener,
                "stale_open": stale_open,
                "summary": summary,
                "balance": (
                    day_session_balance_summary(my_session)
                    if my_session
                    else {}
                ),
                "balance_channels": shop_day_balance_channels(shop=shop),
                "last_closed": (
                    None if is_open else get_last_closed_shop_day(shop)
                ),
                "display": (
                    _summary_display_for_status(summary, status)
                    if summary
                    else {}
                ),
                "day_url": "{}?{}".format(
                    reverse(
                        "employees:my_shop_day_toggle",
                        kwargs={"shop_id": shop.pk},
                    ),
                    urlencode({"back": back_url}),
                ),
                "drawings_url": "{}?{}".format(
                    reverse(
                        "employees:my_shop_drawings",
                        kwargs={"shop_id": shop.pk},
                    ),
                    urlencode({"back": back_url}),
                ),
                "can_open_close": can_open_close,
                "can_draw": (
                    can_record_drawing and own_session and not stale_open
                ),
                "support_pass": support_pass,
            }
        )
    return {
        "cashier_day_summaries": rows,
        "cashier_sales_status": status,
        "cashier_status_options": [
            {
                "key": key,
                "label": _CASHIER_STATUS_LABELS[key],
                "active": status == key,
            }
            for key in CASHIER_SALES_STATUSES
        ],
    }


def cashier_session_blocks(profile):
    """Allocated shops whose open day session belongs to another employee.

    A cashier may only work on a shop day they opened themselves — when a
    colleague's (or a previous shift's) session is still open the cashier
    workspace is locked until that person closes it. Rows feed the blocked
    notice: ``{shop, session, opener}``.
    """
    from items.services import actionable_shops_for_profile
    from shops.services import get_open_shop_day

    if (
        profile is None
        or getattr(profile, "role", None) != EmployeeRole.SHOP_CASHIER
        or not profile.is_active_employee
        or profile_support_pass(profile)
    ):
        return []
    blocks = []
    for shop in actionable_shops_for_profile(profile):
        session = get_open_shop_day(shop)
        if session is None or session.opened_by_id == profile.pk:
            continue
        opener = "a colleague"
        if session.opened_by_id:
            user = session.opened_by.user
            opener = user.get_full_name() or user.username
        blocks.append({"shop": shop, "session": session, "opener": opener})
    return blocks


def render_cashier_session_blocked(request, profile, *, blocks=None):
    """Blocking page shown while a colleague's day session is still open."""
    from django.shortcuts import render

    from .module_permissions import employee_may_any

    blocks = blocks if blocks is not None else cashier_session_blocks(profile)
    dashboard_url = reverse(role_home_url_name(EmployeeRole.SHOP_CASHIER))
    footer = []
    if employee_may_any(profile, "settings"):
        footer.append(
            _link(
                "Cashier settings",
                "sliders-horizontal",
                href=cashier_settings_url(),
            )
        )
    footer.append(
        _link("Sign out", "log-out", url_name="employees:logout", danger=True)
    )
    return render(
        request,
        "employees/cashier_session_blocked.html",
        {
            "profile": profile,
            "meta": {
                "title": "Session still open",
                "headline": "Session still open",
                "summary": (
                    "A shop day is still open under another cashier — ask "
                    "them to close it before you can start work."
                ),
                "icon": "door-closed",
            },
            "role_label": profile.get_role_display(),
            "status_label": profile.get_status_display(),
            "session_blocks": blocks,
            "page_sidebar": resolve_sidebar_hrefs(
                {
                    "page": "role_dashboard",
                    "dashboard_url": dashboard_url,
                    "omit_dashboard_link": True,
                    "primary": [
                        _link(
                            "Dashboard",
                            "layout-dashboard",
                            href=dashboard_url,
                            active=True,
                        )
                    ],
                    "footer": footer,
                }
            ),
        },
    )


# Cashier dashboard sidebar links the employee can hide from Cashier settings.
# Link-only visibility (same convention as the shop floor sidebar toggles):
# hidden links disappear from /shop-cashier/ but pages stay reachable by URL.
CASHIER_SIDEBAR_LINKS = (
    ("sell", 'Show "Sell"'),
    ("open_close", 'Show "Open / Close shop"'),
    ("drawings", 'Show "Drawings"'),
    ("day_report", 'Show "Day report"'),
    ("day_history", 'Show "Day history"'),
    ("expenses", 'Show "Expenses"'),
    ("receipts", 'Show "Receipts"'),
    ("credits", 'Show "Credits"'),
    ("analytics", 'Show "Analytics"'),
    ("buy_stock", 'Show "Buy stock"'),
    ("suppliers", 'Show "Suppliers"'),
)
CASHIER_SIDEBAR_PREF_KEYS = frozenset(key for key, _label in CASHIER_SIDEBAR_LINKS)

# POSTed toggle field prefix on the Cashier settings page
# (e.g. sidebar_expenses → the "expenses" pref key).
CASHIER_SIDEBAR_FIELD_PREFIX = "sidebar_"


def cashier_settings_url():
    return reverse("employees:role_shop_cashier_settings")


def _cashier_pref_value(profile, key: str, default: bool) -> bool:
    """Employee pick → company default → built-in default."""
    prefs = getattr(profile, "sidebar_prefs", None) or {}
    value = prefs.get(key)
    if value is None:
        value = cashier_default_pref(key)
    return default if value is None else bool(value)


def cashier_sidebar_pref_enabled(profile, key: str) -> bool:
    """True unless the employee hid this dashboard link in Cashier settings."""
    return _cashier_pref_value(profile, key, True)


def cashier_sidebar_pref_field(key: str) -> str:
    return f"{CASHIER_SIDEBAR_FIELD_PREFIX}{key}"


def cashier_sidebar_key_from_field(field: str) -> str:
    if not field or not field.startswith(CASHIER_SIDEBAR_FIELD_PREFIX):
        return ""
    key = field[len(CASHIER_SIDEBAR_FIELD_PREFIX):]
    return key if key in CASHIER_SIDEBAR_PREF_KEYS else ""


def set_cashier_sidebar_pref(profile, key: str, enabled: bool):
    if key not in CASHIER_SIDEBAR_PREF_KEYS:
        raise ValidationError("Unknown sidebar link.")
    prefs = dict(getattr(profile, "sidebar_prefs", None) or {})
    prefs[key] = bool(enabled)
    profile.sidebar_prefs = prefs
    profile.save(update_fields=["sidebar_prefs", "updated_at"])
    return profile


# Sell popup options — which document types, payment channels, and price
# editing the employee's dashboard Sell popup offers. Per-employee, stored
# in sidebar_prefs (missing key = on); POSTed as sell_<key> fields.
SELL_POPUP_TOGGLES = (
    ("sell_sale", 'Sell popup — "Sale"'),
    ("sell_credit", 'Sell popup — "Credit"'),
    ("sell_quotation", 'Sell popup — "Quotation"'),
    ("sell_gift", 'Sell popup — "Gift"'),
    ("sell_pay_cash", "Sell popup — Cash payments"),
    ("sell_pay_mpesa", "Sell popup — M-Pesa payments"),
    ("sell_pay_card", "Sell popup — Card payments"),
    ("sell_pay_till", "Sell popup — Till payments"),
    ("sell_edit_prices", "Sell popup — Edit item prices"),
)
SELL_POPUP_PREF_KEYS = frozenset(key for key, _label in SELL_POPUP_TOGGLES)

SELL_PAYMENT_CHANNELS = ("cash", "mpesa", "card", "till")
SELL_PAYMENT_LABELS = {
    "cash": "Cash",
    "mpesa": "M-Pesa",
    "card": "Card",
    "till": "M-Pesa Till",
    "both": "Cash + M-Pesa",
    "cash_card": "Cash + Card",
    "cash_till": "Cash + Till",
    "mpesa_card": "M-Pesa + Card",
    "mpesa_till": "M-Pesa + Till",
    "card_till": "Card + Till",
    "cash_mpesa_card": "Cash + M-Pesa + Card",
    "cash_mpesa_till": "Cash + M-Pesa + Till",
    "cash_card_till": "Cash + Card + Till",
    "mpesa_card_till": "M-Pesa + Card + Till",
    "cash_mpesa_card_till": "Cash + M-Pesa + Card + Till",
}


def cashier_sell_pref_enabled(profile, key: str) -> bool:
    """True unless the employee disabled this Sell popup option."""
    return _cashier_pref_value(profile, key, True)


def cashier_sell_pref_field(key: str) -> str:
    """The posted toggle field is the pref key itself (sell_<option>)."""
    return key


def cashier_sell_key_from_field(field: str) -> str:
    field = (field or "").strip()
    return field if field in SELL_POPUP_PREF_KEYS else ""


def set_cashier_sell_pref(profile, key: str, enabled: bool):
    if key not in SELL_POPUP_PREF_KEYS:
        raise ValidationError("Unknown Sell popup option.")
    prefs = dict(getattr(profile, "sidebar_prefs", None) or {})
    prefs[key] = bool(enabled)
    profile.sidebar_prefs = prefs
    profile.save(update_fields=["sidebar_prefs", "updated_at"])
    return profile


def sell_payment_methods(profile) -> list:
    """Payment methods the employee's Sell popup offers (pref-derived)."""
    from shops.models import PAYMENT_METHOD_CHANNELS

    enabled = frozenset(
        channel
        for channel in SELL_PAYMENT_CHANNELS
        if cashier_sell_pref_enabled(profile, f"sell_pay_{channel}")
    )
    return [
        method
        for method, channels in PAYMENT_METHOD_CHANNELS.items()
        if channels and frozenset(channels) <= enabled
    ]


def sell_kinds_allowed(profile) -> list:
    """Document kinds the Sell popup offers — pref + HR permission."""
    from .module_permissions import employee_may_unrestricted

    return [
        kind
        for kind in ("sale", "credit", "quotation", "gift")
        if cashier_sell_pref_enabled(profile, f"sell_{kind}")
        and employee_may_unrestricted(profile, "my-shop", kind)
    ]


# Day report sales filter — which receipt statuses the employee's day
# accounting report counts as sales. Stored per employee in
# sidebar_prefs["day_report_status"] using the same buckets as the
# dashboard day-summary filter (CASHIER_SALES_STATUSES); "all" when
# missing — every non-cancelled sale receipt counts by default.
DAY_REPORT_STATUS_PREF_KEY = "day_report_status"
DAY_REPORT_STATUS_FIELD_PREFIX = "day_report_status_"
DAY_REPORT_STATUS_MODES = (
    ("all", "All receipts"),
    ("pending", "Pending receipts only"),
    ("confirmed", "Confirmed receipts only"),
)


def day_report_status_mode(profile) -> str:
    """The employee's day-report sales filter — all|pending|confirmed."""
    prefs = getattr(profile, "sidebar_prefs", None) or {}
    mode = str(prefs.get(DAY_REPORT_STATUS_PREF_KEY) or "").strip().lower()
    if mode not in CASHIER_SALES_STATUSES:
        mode = cashier_default_day_report_status()
    return mode


def day_report_status_pref_field(mode: str) -> str:
    return f"{DAY_REPORT_STATUS_FIELD_PREFIX}{mode}"


def day_report_status_mode_from_field(field: str) -> str:
    if not field or not field.startswith(DAY_REPORT_STATUS_FIELD_PREFIX):
        return ""
    mode = field[len(DAY_REPORT_STATUS_FIELD_PREFIX):]
    return mode if mode in CASHIER_SALES_STATUSES else ""


def set_day_report_status_pref(profile, mode: str):
    if mode not in CASHIER_SALES_STATUSES:
        raise ValidationError("Unknown day report status.")
    prefs = dict(getattr(profile, "sidebar_prefs", None) or {})
    prefs[DAY_REPORT_STATUS_PREF_KEY] = mode
    profile.sidebar_prefs = prefs
    profile.save(update_fields=["sidebar_prefs", "updated_at"])
    return profile


def day_report_counted_statuses(profile) -> frozenset:
    """Receipt statuses counted as sales in the employee's day report."""
    from shops.models import ShopReceiptStatus

    mode = day_report_status_mode(profile)
    if mode == "pending":
        return frozenset({ShopReceiptStatus.ACTIVE})
    if mode == "confirmed":
        return frozenset(
            {ShopReceiptStatus.CONFIRMED, ShopReceiptStatus.PARTIAL_RETURN}
        )
    return frozenset(
        {
            ShopReceiptStatus.ACTIVE,
            ShopReceiptStatus.CONFIRMED,
            ShopReceiptStatus.PARTIAL_RETURN,
        }
    )


# Day report sections — which tables the employee's day accounting report
# includes. Per-employee, stored in sidebar_prefs (missing key = on); the
# posted toggle field is the pref key itself (day_report_sec_<section>).
DAY_REPORT_SECTION_TOGGLES = (
    ("day_report_sec_sales_profit", "Sales & profit"),
    ("day_report_sec_money_flow", "Money flow"),
    ("day_report_sec_prepayments", "Customer prepayments"),
    ("day_report_sec_cleared", "Cleared pending & settlements"),
    ("day_report_sec_credit_payments", "Credit payments collected"),
    ("day_report_sec_not_till", "Credits — not in the till"),
    ("day_report_sec_gift", "Gifts — not in the till"),
    ("day_report_sec_items_sold", "Items sold"),
    ("day_report_sec_sellers", "Sales by employee"),
    ("day_report_sec_flagged", "Pending & cancelled sales"),
    ("day_report_sec_drawings", "Drawings done"),
    ("day_report_sec_expenses", "Expenses incurred"),
    ("day_report_sec_item_stock", "Stocked in & stocked out"),
    ("day_report_sec_shelf_stock", "Shelf stocked in & out"),
    ("day_report_sec_dates", "Dates"),
)
DAY_REPORT_SECTION_PREF_KEYS = frozenset(
    key for key, _label in DAY_REPORT_SECTION_TOGGLES
)

# Opt-in display picks — they stay off until the employee turns them on,
# unlike the section toggles which are on until switched off.
DAY_REPORT_SECTIONS_OFF_BY_DEFAULT = frozenset({"day_report_sec_dates"})


def day_report_section_enabled(profile, key: str) -> bool:
    """True unless the employee hid this section in Cashier settings.

    Keys in ``DAY_REPORT_SECTIONS_OFF_BY_DEFAULT`` are opt-in: a missing
    pref means off instead of on.
    """
    return _cashier_pref_value(
        profile, key, key not in DAY_REPORT_SECTIONS_OFF_BY_DEFAULT
    )


def cashier_day_report_section_key_from_field(field: str) -> str:
    field = (field or "").strip()
    return field if field in DAY_REPORT_SECTION_PREF_KEYS else ""


def set_cashier_day_report_section_pref(profile, key: str, enabled: bool):
    if key not in DAY_REPORT_SECTION_PREF_KEYS:
        raise ValidationError("Unknown day report section.")
    prefs = dict(getattr(profile, "sidebar_prefs", None) or {})
    prefs[key] = bool(enabled)
    profile.sidebar_prefs = prefs
    profile.save(update_fields=["sidebar_prefs", "updated_at"])
    return profile


# Daily expected sales — the sales target for one shop day, edited on
# Cashier settings and featured on the day session report. It is ONE
# shared target: the value lives on the company cashier defaults
# (CompanyPosSettings.cashier_default_prefs), so whoever sets it applies
# it to every day. An employee's own sidebar_prefs entry can still
# shadow it — same convention as the other cashier picks.
DAILY_SALES_TARGET_PREF_KEY = "daily_sales_target"


def _daily_sales_target_value(raw):
    """Parse a stored target value — Decimal > 0, else None."""
    try:
        value = Decimal(str(raw or ""))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not value.is_finite() or value <= 0:
        return None
    return value


def daily_sales_target(profile):
    """The day's expected sales — employee pick → shared company target."""
    prefs = getattr(profile, "sidebar_prefs", None) or {}
    value = _daily_sales_target_value(prefs.get(DAILY_SALES_TARGET_PREF_KEY))
    if value is None:
        value = _daily_sales_target_value(
            cashier_default_pref(DAILY_SALES_TARGET_PREF_KEY)
        )
    return value


def set_daily_sales_target(profile, raw):
    """Save (or clear, when blank) the shared daily expected sales.

    Writes the company-level value and drops the employee's own entry so
    a stale personal pick can't shadow the shared target.
    """
    text = str(raw or "").strip().replace(",", "").replace(" ", "")
    stored = ""
    if text:
        try:
            value = Decimal(text)
        except (InvalidOperation, ValueError, TypeError):
            value = None
        if value is None or not value.is_finite() or value < 0:
            raise ValidationError("Enter a valid daily sales amount.")
        if value > Decimal("999999999.99"):
            raise ValidationError("The daily expected sales is too large.")
        stored = str(value.quantize(Decimal("0.01")))
    prefs = dict(getattr(profile, "sidebar_prefs", None) or {})
    if DAILY_SALES_TARGET_PREF_KEY in prefs:
        prefs.pop(DAILY_SALES_TARGET_PREF_KEY, None)
        profile.sidebar_prefs = prefs
        profile.save(update_fields=["sidebar_prefs", "updated_at"])
    _save_cashier_default_pref(DAILY_SALES_TARGET_PREF_KEY, stored or None)
    return profile


# Company-wide defaults for the per-cashier picks above — edited from the
# analytics Cashiers page (?mode=settings) under settings/company-pos and
# stored on CompanyPosSettings.cashier_default_prefs. A cashier's own
# sidebar_prefs entry still wins where they have set one; a missing entry
# everywhere falls back to the built-in default (on, except
# DAY_REPORT_SECTIONS_OFF_BY_DEFAULT and day_report_status = "all").
CASHIER_DEFAULT_PREF_KEYS = frozenset(
    CASHIER_SIDEBAR_PREF_KEYS
    | SELL_POPUP_PREF_KEYS
    | DAY_REPORT_SECTION_PREF_KEYS
)


def cashier_default_prefs() -> dict:
    """Raw company-level cashier pref defaults (CompanyPosSettings JSON)."""
    from shops.services import get_company_pos_settings

    prefs = getattr(get_company_pos_settings(), "cashier_default_prefs", None)
    return prefs if isinstance(prefs, dict) else {}


def cashier_default_pref(key: str):
    """The stored company default for one cashier pref key (None = unset)."""
    return cashier_default_prefs().get(key)


def _save_cashier_default_pref(key: str, value):
    from shops.services import (
        _invalidate_pos_settings_cache,
        get_company_pos_settings,
    )

    _invalidate_pos_settings_cache()
    row = get_company_pos_settings()
    prefs = dict(getattr(row, "cashier_default_prefs", None) or {})
    prefs[key] = value
    row.cashier_default_prefs = prefs
    row.save(update_fields=["cashier_default_prefs", "updated_at"])
    _invalidate_pos_settings_cache()
    return row


def set_cashier_default_pref(key: str, enabled: bool):
    if key not in CASHIER_DEFAULT_PREF_KEYS:
        raise ValidationError("Unknown cashier setting.")
    return _save_cashier_default_pref(key, bool(enabled))


def cashier_default_day_report_status() -> str:
    """The company day-report sales filter default — all|pending|confirmed."""
    mode = str(
        cashier_default_pref(DAY_REPORT_STATUS_PREF_KEY) or "all"
    ).strip().lower()
    return mode if mode in CASHIER_SALES_STATUSES else "all"


def set_cashier_default_day_report_status(mode: str):
    if mode not in CASHIER_SALES_STATUSES:
        raise ValidationError("Unknown day report status.")
    return _save_cashier_default_pref(DAY_REPORT_STATUS_PREF_KEY, mode)


def buy_stock_action(profile):
    """Buy-stock sidebar action — popup when the modal exists, else href."""
    from items.services import actionable_shops_for_profile

    shops = actionable_shops_for_profile(profile) if profile is not None else []
    href = (
        reverse(
            "employees:my_shop_buy_stock",
            kwargs={"shop_id": shops[0].pk},
        )
        if len(shops) == 1
        else my_shop_url()
    )
    return _action(
        "Buy stock",
        "package-plus",
        action="buy-stock",
        href=href,
    )


def sell_action(profile, role=None):
    """Sell sidebar action — popup when the modal exists, else deep-link it."""
    from items.services import actionable_shops_for_profile

    shops = actionable_shops_for_profile(profile) if profile is not None else []
    home_role = role or getattr(profile, "role", None)
    if len(shops) == 1 and home_role:
        # No modal on this page → bounce to the dashboard, which auto-opens
        # it via the ?modal=sell query param.
        href = reverse(role_home_url_name(home_role)) + "?modal=sell"
    else:
        href = my_shop_url()
    return _action(
        "Sell",
        "shopping-cart",
        action="sell",
        href=href,
    )


def _sell_link_allowed(profile):
    """Cashier may open the Sell popup when any sale kind is permitted."""
    from .module_permissions import employee_may

    return employee_may(profile, "my-shop", "workspace") and bool(
        sell_kinds_allowed(profile)
    )


def sell_modal_context(request, profile):
    """
    Context for the Sell popup on non-floor pages.

    Only rendered when the employee has exactly one actionable shop —
    multi-shop staff still follow the action's data-href to MY-SHOP.

    The popup is exempt from the company/shop POS feature toggles: which
    document types, payment channels, and price editing it offers is set by
    the employee's own Sell popup toggles (Cashier settings → Sell popup)
    plus the HR permission matrix.
    """
    from items.services import actionable_shops_for_profile
    from shops.services import get_effective_pos_settings, pos_settings_as_dict

    from .module_permissions import employee_may

    if profile is None or not employee_may(profile, "my-shop", "workspace"):
        return {}
    shops = actionable_shops_for_profile(profile)
    if len(shops) != 1:
        return {}
    shop = shops[0]
    pos_settings = get_effective_pos_settings(shop)
    pos_flags = pos_settings_as_dict(pos_settings)
    cart_kinds = sell_kinds_allowed(profile)
    if not cart_kinds:
        return {}
    payment_methods = sell_payment_methods(profile)
    from communications.automations import credit_whatsapp_required

    return {
        "sell_modal": True,
        "shop": shop,
        "pos_settings": pos_settings,
        "pos_flags": pos_flags,
        "cart_kinds": cart_kinds,
        "default_kind": cart_kinds[0],
        "default_payment": payment_methods[0] if payment_methods else "",
        "sell_payment_options": [
            (method, SELL_PAYMENT_LABELS[method]) for method in payment_methods
        ],
        "sell_edit_prices": cashier_sell_pref_enabled(profile, "sell_edit_prices"),
        "show_document_picker": len(cart_kinds) > 1,
        "credit_whatsapp": credit_whatsapp_required(),
        "catalog_url": reverse(
            "employees:my_shop_catalog", kwargs={"shop_id": shop.pk}
        ),
        "checkout_url": reverse(
            "employees:my_shop_checkout", kwargs={"shop_id": shop.pk}
        ),
        "client_lookup_url": reverse(
            "employees:my_shop_client_lookup", kwargs={"shop_id": shop.pk}
        ),
        "verify_login_code_url": reverse(
            "employees:my_shop_verify_login_code", kwargs={"shop_id": shop.pk}
        ),
        "serial_search_url": reverse(
            "employees:my_shop_serial_search", kwargs={"shop_id": shop.pk}
        ),
    }


def _cashier_dashboard_links(role, *, active_slug=None, profile=None):
    """Shop cashier dashboard sidebar."""
    from .module_permissions import employee_may, employee_may_any
    from shops.services import company_pos_analytics_section_visible

    links = []
    # A support pass (IT support / super admin acting as cashier) keeps
    # every link — including mutating ones — and counts a colleague's open
    # day as "theirs" so Drawings stays reachable on a live session.
    support_pass = profile_support_pass(profile)
    if profile is None or (
        cashier_sidebar_pref_enabled(profile, "sell")
        and _sell_link_allowed(profile)
    ):
        links.append(sell_action(profile, role))
    if profile is not None and employee_may(profile, "my-shop", "open_close"):
        from items.services import actionable_shops_for_profile
        from shops.services import get_open_shop_day

        day_shops = actionable_shops_for_profile(profile)
        if len(day_shops) == 1:
            day_shop = day_shops[0]
            day_session = get_open_shop_day(day_shop)
            day_is_open = day_session is not None
            own_day_open = day_is_open and (
                day_session.opened_by_id == profile.pk or support_pass
            )
            toggle_href = "{}?{}".format(
                reverse(
                    "employees:my_shop_day_toggle",
                    kwargs={"shop_id": day_shop.pk},
                ),
                urlencode({"back": reverse(role_home_url_name(role))}),
            )
            if cashier_sidebar_pref_enabled(profile, "open_close"):
                links.append(
                    _link(
                        "Close shop" if day_is_open else "Open shop",
                        "door-closed" if day_is_open else "door-open",
                        href=toggle_href,
                        active=active_slug == "day-toggle",
                    )
                )
            if (
                own_day_open
                and cashier_sidebar_pref_enabled(profile, "drawings")
                and employee_may(profile, "my-shop", "register_expense")
            ):
                links.append(
                    _link(
                        "Drawings",
                        "hand-coins",
                        href="{}?{}".format(
                            reverse(
                                "employees:my_shop_drawings",
                                kwargs={"shop_id": day_shop.pk},
                            ),
                            urlencode(
                                {"back": reverse(role_home_url_name(role))}
                            ),
                        ),
                        active=active_slug == "drawings",
                    )
                )
            if cashier_sidebar_pref_enabled(profile, "day_report"):
                links.append(
                    _link(
                        "Day report",
                        "file-text",
                        href=reverse(
                            "employees:my_shop_day_report",
                            kwargs={"shop_id": day_shop.pk},
                        ),
                        new_tab=True,
                        sidebar_only=True,
                    )
                )
            if cashier_sidebar_pref_enabled(profile, "day_history"):
                links.append(
                    _link(
                        "Day history",
                        "history",
                        href=reverse(
                            "employees:my_shop_day_history",
                            kwargs={"shop_id": day_shop.pk},
                        ),
                        active=active_slug == "day-history",
                        sidebar_only=True,
                    )
                )
        elif len(day_shops) > 1:
            if cashier_sidebar_pref_enabled(profile, "open_close"):
                links.append(
                    _link(
                        "Open / Close shop",
                        "door-open",
                        href=reverse(
                            "employees:role_shop_day",
                            kwargs={"role_segment": role_url_segment(role)},
                        ),
                        active=active_slug == "shop-day",
                    )
                )
            any_own_shop_open = any(
                (session := get_open_shop_day(shop)) is not None
                and (session.opened_by_id == profile.pk or support_pass)
                for shop in day_shops
            )
            if (
                any_own_shop_open
                and cashier_sidebar_pref_enabled(profile, "drawings")
                and employee_may(profile, "my-shop", "register_expense")
            ):
                links.append(
                    _link(
                        "Drawings",
                        "hand-coins",
                        href="{}?{}".format(
                            reverse(
                                "employees:role_shop_day",
                                kwargs={"role_segment": role_url_segment(role)},
                            ),
                            urlencode({"mode": "drawings"}),
                        ),
                        active=active_slug == "drawings",
                    )
                )
            role_day_url = reverse(
                "employees:role_shop_day",
                kwargs={"role_segment": role_url_segment(role)},
            )
            if cashier_sidebar_pref_enabled(profile, "day_report"):
                links.append(
                    _link(
                        "Day report",
                        "file-text",
                        href="{}?{}".format(
                            role_day_url, urlencode({"mode": "report"})
                        ),
                        active=active_slug == "day-report",
                        sidebar_only=True,
                    )
                )
            if cashier_sidebar_pref_enabled(profile, "day_history"):
                links.append(
                    _link(
                        "Day history",
                        "history",
                        href="{}?{}".format(
                            role_day_url, urlencode({"mode": "history"})
                        ),
                        active=active_slug == "day-history",
                        sidebar_only=True,
                    )
                )
    if profile is None or employee_may(profile, "my-shop", "prepayments"):
        links.append(
            _link(
                "Prepayments",
                "piggy-bank",
                href=prepayment_list_url(profile),
                active=active_slug == "prepayments",
            )
        )
    if profile is None or (
        cashier_sidebar_pref_enabled(profile, "expenses")
        and employee_may_any(profile, "analytics")
        and employee_may(profile, "analytics", "expenses")
        and company_pos_analytics_section_visible("expenses")
    ):
        links.append(
            _link(
                "Expenses",
                "wallet",
                href=analytics_section_url(role, "expenses"),
                active=active_slug == "expenses",
            )
        )
    if profile is None or (
        cashier_sidebar_pref_enabled(profile, "receipts")
        and employee_may_any(profile, "analytics")
        and employee_may(profile, "analytics", "receipts")
        and company_pos_analytics_section_visible("receipts")
    ):
        links.append(
            _link(
                "Receipts",
                "receipt",
                href=_receipts_nav_url(role, profile),
                active=active_slug == "receipts",
            )
        )
    if profile is None or (
        cashier_sidebar_pref_enabled(profile, "credits")
        and employee_may_any(profile, "analytics")
        and employee_may(profile, "analytics", "credits")
        and company_pos_analytics_section_visible("credits")
    ):
        links.append(
            _link(
                "Credits",
                "credit-card",
                href=analytics_section_url(role, "credits"),
                active=active_slug == "credits",
            )
        )
    if profile is None or (
        cashier_sidebar_pref_enabled(profile, "analytics")
        and employee_may_any(profile, "analytics")
    ):
        links.append(
            _link(
                "Analytics",
                "bar-chart-3",
                href=analytics_url(role),
                active=active_slug == "analytics",
            )
        )
    if profile is None or (
        cashier_sidebar_pref_enabled(profile, "buy_stock")
        and employee_may(profile, "my-shop", "buy_stock")
        and _buy_stock_sidebar_flag(profile)
    ):
        links.append(buy_stock_action(profile))
    if profile is None or (
        cashier_sidebar_pref_enabled(profile, "suppliers")
        and employee_may(profile, "analytics", "suppliers")
        and company_pos_analytics_section_visible("suppliers")
    ):
        links.append(
            _link(
                "Suppliers",
                "truck",
                href=analytics_section_url(role, "suppliers"),
                active=active_slug == "suppliers",
            )
        )
    return links


def sidebar_for_role_dashboard(
    role, profile=None, *, active_slug=None, omit_dashboard_link=True
):
    """Sidebar links for role home / dashboard pages."""
    if role == EmployeeRole.RIDER:
        active = (active_slug or "dashboard").strip() or "dashboard"
        return sidebar_for_rider(profile=profile, active=active)

    dashboard_url = reverse(role_home_url_name(role))
    comms_roles = (
        EmployeeRole.IT_SUPPORT,
        EmployeeRole.SUPER_ADMIN,
        EmployeeRole.COMPANY_MANAGER,
        EmployeeRole.SHOP_MANAGER,
    )
    split_stock_roles = (
        EmployeeRole.IT_SUPPORT,
        EmployeeRole.COMPANY_MANAGER,
        EmployeeRole.SHOP_MANAGER,
        EmployeeRole.COMPANY_ACCOUNTANT,
    )
    skip_slugs = ("whatsapp",) if role in comms_roles else ()
    if role in split_stock_roles:
        # "Stock Management" splits into direct item / shelf stock links below.
        skip_slugs = (*skip_slugs, "stock-management")
    if role == EmployeeRole.SHOP_STORE_MANAGER:
        # Shop store managers get a Stock Management group holding the
        # Item stock / Shelf stock links instead of the module links.
        skip_slugs = (*skip_slugs, "item-management", "stock-management")
        if not active_slug:
            # Dashboard only — the shop store manager reaches analytics
            # through the stock pages (Shop store analytics), not the
            # dashboard module link.
            skip_slugs = (*skip_slugs, "analytics")
    if role == EmployeeRole.EMPLOYEE:
        skip_slugs = (
            *skip_slugs,
            "analytics",
            "stock-management",
            "item-management",
            "hr-management",
            "shop-management",
            "whatsapp",
        )
    if role == EmployeeRole.SHOP_CASHIER:
        primary = _cashier_dashboard_links(
            role, active_slug=active_slug, profile=profile
        )
    else:
        primary = _module_sidebar_links(
            role, active_slug=active_slug, profile=profile, skip_slugs=skip_slugs
        )
    if role in split_stock_roles:
        primary = [
            *_it_support_stock_links(
                role, active_slug=active_slug, profile=profile
            ),
            *primary,
        ]
    if role == EmployeeRole.COMPANY_STORE_MANAGER:
        # Dashboard keeps entry links only — the five sub-links live in the
        # stock pages' sidebar (sidebar_for_store_stock).
        primary.extend(
            [
                *_store_item_stock_links(
                    active="items" if active_slug == "item-stock" else None
                )[:1],
                *_store_shelf_stock_link(profile, active=active_slug == "shelf-stock"),
            ]
        )
    if role == EmployeeRole.SHOP_STORE_MANAGER:
        # Same Item stock / Shelf stock entries as the company dashboard,
        # but scoped to the manager's shops through the stock-management
        # page — each only while that stock mode is enabled on one of
        # them — nested under a Stock Management group.
        primary.extend(
            _shop_stock_group_links(
                role, profile, active_slug=active_slug
            )
        )
    if role in (
        EmployeeRole.COMPANY_STORE_MANAGER,
        EmployeeRole.SHOP_STORE_MANAGER,
    ):
        primary.extend(
            _store_till_link(role, profile, active=active_slug)
        )
    if role in (
        EmployeeRole.COMPANY_STORE_MANAGER,
        EmployeeRole.SHOP_STORE_MANAGER,
    ):
        from .module_permissions import employee_may
        from shops.services import company_pos_analytics_section_visible

        if profile is None or (
            employee_may(profile, "analytics", "suppliers")
            and company_pos_analytics_section_visible("suppliers")
        ):
            primary.append(
                _link(
                    "Suppliers",
                    "truck",
                    href=analytics_section_url(role, "suppliers"),
                    active=active_slug == "suppliers",
                )
            )
    if role == EmployeeRole.EMPLOYEE:
        primary.append(
            _link(
                "My analytics",
                "chart-line",
                url_name="employees:employee_my_analytics",
                active=active_slug == "my-analytics",
            )
        )
    if role == EmployeeRole.COMPANY_ACCOUNTANT:
        from .module_permissions import employee_may
        from shops.services import company_pos_analytics_section_visible

        if profile is None or employee_may(
            profile, "my-shop", "prepayments"
        ):
            primary.append(
                _link(
                    "Prepayments",
                    "piggy-bank",
                    href=prepayment_list_url(profile),
                    active=active_slug == "prepayments",
                )
            )
        if profile is None or (
            employee_may(profile, "analytics", "receipts")
            and company_pos_analytics_section_visible("receipts")
        ):
            primary.append(
                _link(
                    "Receipts",
                    "receipt",
                    href=_receipts_nav_url(role, profile),
                    active=active_slug == "receipts",
                )
            )
    if not (
        role in (EmployeeRole.SHOP_STORE_MANAGER, EmployeeRole.IT_SUPPORT)
        and not active_slug
    ):
        primary.extend(
            _store_management_link(role, profile, active=active_slug)
        )
    primary.append(
        _link(
            "Clock in / out",
            "clock",
            url_name="employees:employee_clock",
            active=active_slug == "clock",
        )
    )
    if role in comms_roles:
        primary.append(
            _link(
                "Marketing links",
                "megaphone",
                href=marketing_links_url(),
                active=active_slug == "marketing",
            )
        )
        primary.append(
            _link(
                "Chatbot",
                "bot",
                href=reverse("chat:home"),
                active=active_slug == "chatbot",
            )
        )
    return resolve_sidebar_hrefs(
        {
            "page": "role_dashboard",
            "dashboard_url": dashboard_url,
            "omit_dashboard_link": omit_dashboard_link,
            "primary": primary,
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def sidebar_for_cashier_settings(profile):
    """Sidebar for the /shop-cashier/settings/ page."""
    dashboard_url = reverse(role_home_url_name(EmployeeRole.SHOP_CASHIER))
    return resolve_sidebar_hrefs(
        {
            "page": "cashier_settings",
            "dashboard_url": dashboard_url,
            "omit_dashboard_link": True,
            "primary": [
                _link("Dashboard", "layout-dashboard", href=dashboard_url),
                _link(
                    "Cashier settings",
                    "sliders-horizontal",
                    href=cashier_settings_url(),
                    active=True,
                ),
            ],
            "footer": _footer_site_links(
                profile=profile,
                settings_active=True,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def focused_role_sidebar(role, *, profile=None, page="", primary=None):
    """Minimal sidebar for non-dashboard role pages — Dashboard + page links."""
    dashboard_url = reverse(role_home_url_name(role))
    return resolve_sidebar_hrefs(
        {
            "page": page,
            "dashboard_url": dashboard_url,
            "omit_dashboard_link": True,
            "primary": [
                _link("Dashboard", "layout-dashboard", href=dashboard_url),
                *(primary or []),
            ],
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def sidebar_for_prepayments(role, profile=None):
    """Sidebar for the role prepayments page — the only place the
    "Register prepayment" action lives."""
    from .module_permissions import employee_may

    primary = []
    if profile is None or employee_may(profile, "my-shop", "prepayments"):
        primary.append(prepayment_action(profile))
        primary.append(
            _link(
                "Prepayments",
                "piggy-bank",
                href=prepayment_list_url(profile),
                active=True,
            )
        )
    return focused_role_sidebar(
        role, profile=profile, page="role_prepayments", primary=primary
    )


def sidebar_for_employee_clock(profile):
    """Clock page sidebar — focused for cashiers, dashboard nav otherwise."""
    role = getattr(profile, "role", None)
    if role == EmployeeRole.SHOP_CASHIER:
        return focused_role_sidebar(
            role,
            profile=profile,
            page="employee_clock",
            primary=[
                _link(
                    "Clock in / out",
                    "clock",
                    url_name="employees:employee_clock",
                    active=True,
                )
            ],
        )
    return sidebar_for_role_dashboard(role, profile=profile, active_slug="clock")


def sidebar_for_cashier_shop_day(profile, *, mode=""):
    """Focused sidebar for the cashier shop-day picker — mode links only."""
    from .module_permissions import employee_may

    role = getattr(profile, "role", None) or EmployeeRole.SHOP_CASHIER
    day_url = reverse(
        "employees:role_shop_day",
        kwargs={"role_segment": role_url_segment(role)},
    )
    primary = [
        _link(
            "Open / Close shop",
            "door-open",
            href=day_url,
            active=mode not in {"drawings", "report", "history"},
        )
    ]
    if profile is None or employee_may(profile, "my-shop", "register_expense"):
        primary.append(
            _link(
                "Drawings",
                "hand-coins",
                href="{}?{}".format(day_url, urlencode({"mode": "drawings"})),
                active=mode == "drawings",
            )
        )
    primary.extend(
        [
            _link(
                "Day report",
                "file-text",
                href="{}?{}".format(day_url, urlencode({"mode": "report"})),
                active=mode == "report",
            ),
            _link(
                "Day history",
                "history",
                href="{}?{}".format(day_url, urlencode({"mode": "history"})),
                active=mode == "history",
            ),
        ]
    )
    return focused_role_sidebar(
        role, profile=profile, page="role_shop_day", primary=primary
    )


def sidebar_for_my_shop(
    role,
    *,
    shop=None,
    shops=None,
    active="workspace",
    shop_open=False,
    print_channels=None,
    portal=False,
    profile=None,
    pending_request_count=0,
    pending_stock_take_count=0,
    trade_in_enabled=False,
    trade_out_enabled=False,
    shelf_mode_enabled=False,
    pos=None,
    home_role=None,
):
    """Sidebar for MY-SHOP entry picker and shop floor workspace."""
    from .module_permissions import employee_may, employee_may_any
    from shops.services import (
        get_company_pos_settings,
        get_effective_pos_settings,
    )

    if pos is None:
        pos = (
            get_effective_pos_settings(shop)
            if shop is not None
            else get_company_pos_settings()
        )

    def _allowed(submodule):
        # Shop portal sessions are not employee-matrix gated.
        if portal or profile is None:
            return True
        return employee_may(profile, "my-shop", submodule)

    def _flag(field):
        # Company/shop POS "Shop floor sidebar" toggles.
        return bool(getattr(pos, field, True))

    shops = shops or []
    print_channels = list(print_channels or [])
    omit_dashboard_link = False
    # Shop cashiers never manage shop settings — every settings surface is
    # their per-employee Cashier settings page.
    is_cashier = (
        not portal
        and profile is not None
        and getattr(profile, "role", None) == EmployeeRole.SHOP_CASHIER
    )
    settings_actives = frozenset(
        {
            "settings",
            "settings_theme",
            "settings_pos",
            "settings_receipt",
            "settings_messages",
        }
    )
    if portal and shop is not None:
        # A signed-in employee who also unlocked the floor still calls their
        # role dashboard "Dashboard" — a pure shop portal session calls the
        # floor workspace home instead.
        dashboard_url = (
            reverse(role_home_url_name(home_role))
            if home_role is not None
            else reverse(
                "employees:my_shop_workspace", kwargs={"shop_id": shop.pk}
            )
        )
        # Shop-portal floor *is* that session's home.
        omit_dashboard_link = active == "workspace"
        primary = []
        sign_out = _link(
            "Sign out", "log-out", url_name="employees:shop_logout", danger=True
        )
    else:
        dashboard_url = reverse(role_home_url_name(role))
        primary = []
        sign_out = _link("Sign out", "log-out", url_name="employees:logout", danger=True)
    if shop is not None:
        if _allowed("workspace"):
            primary.append(
                _link(
                    shop.name,
                    "store",
                    href=reverse("employees:my_shop_workspace", kwargs={"shop_id": shop.pk}),
                    active=active == "workspace",
                )
            )
        # Floor tools only on the main shop page — not on buy-stock / receipts / etc.
        if active == "workspace":
            if _allowed("open_close") and _flag("enable_sidebar_open_close"):
                if shop_open:
                    primary.append(
                        _link(
                            "Close shop",
                            "door-closed",
                            href=reverse(
                                "employees:my_shop_day_toggle", kwargs={"shop_id": shop.pk}
                            ),
                            active=active == "day_toggle",
                        )
                    )
                else:
                    primary.append(
                        _link(
                            "Open shop",
                            "door-open",
                            href=reverse(
                                "employees:my_shop_day_toggle", kwargs={"shop_id": shop.pk}
                            ),
                            active=active == "day_toggle",
                        )
                    )
                primary.append(
                    _link(
                        "Day report",
                        "file-text",
                        href=reverse(
                            "employees:my_shop_day_report",
                            kwargs={"shop_id": shop.pk},
                        ),
                        new_tab=True,
                    )
                )
                primary.append(
                    _link(
                        "Day history",
                        "history",
                        href=reverse(
                            "employees:my_shop_day_history",
                            kwargs={"shop_id": shop.pk},
                        ),
                    )
                )
            if _flag("enable_sidebar_trade") and (
                (trade_out_enabled and _allowed("trade_out"))
                or (trade_in_enabled and _allowed("trade_in"))
            ):
                primary.append(
                    _action(
                        "Trade",
                        "repeat",
                        action="trade",
                    )
                )
            if _allowed("buy_stock") and _flag("enable_sidebar_buy_stock"):
                primary.append(
                    _action(
                        "Buy stock items",
                        "package-plus",
                        action="buy-stock",
                        href=reverse("employees:my_shop_buy_stock", kwargs={"shop_id": shop.pk}),
                    )
                )
            if _allowed("stock_requests") and _flag(
                "enable_sidebar_stock_transfers"
            ):
                primary.append(
                    _link(
                        "Stock transfers",
                        "clipboard-list",
                        href=reverse(
                            "employees:my_shop_stock_requests", kwargs={"shop_id": shop.pk}
                        ),
                        active=active == "stock_requests",
                        badge=pending_request_count,
                        live_badge=True,
                        nav_key="stock-transfers",
                    )
                )
            if _allowed("stock_count") and _flag("enable_sidebar_stock_count"):
                primary.append(
                    _link(
                        "Stock count",
                        "clipboard-check",
                        href=reverse(
                            "employees:my_shop_stock_count",
                            kwargs={"shop_id": shop.pk},
                        ),
                        active=active == "stock_count",
                        badge=pending_stock_take_count,
                    )
                )
            if (
                shelf_mode_enabled
                and _allowed("shelf_stock")
                and _flag("enable_sidebar_shelf_stock")
            ):
                primary.append(
                    _link(
                        "Shelf stock",
                        "layers",
                        href=reverse(
                            "employees:my_shop_shelf_stock",
                            kwargs={"shop_id": shop.pk},
                        ),
                        active=active == "shelf_stock",
                    )
                )
            if _allowed("register_expense") and _flag(
                "enable_sidebar_expense"
            ):
                primary.append(
                    _action(
                        "Register expense",
                        "wallet",
                        action="register-expense",
                        href=reverse(
                            "employees:my_shop_register_expense", kwargs={"shop_id": shop.pk}
                        ),
                    )
                )
            if (
                print_channels
                and _allowed("print")
                and _flag("enable_sidebar_printer")
            ):
                primary.append(
                    _action("Connect to printer", "bluetooth", action="connect-printer")
                )
            if _allowed("receipts") and _flag("enable_sidebar_receipts"):
                primary.append(
                    _link(
                        "Receipts",
                        "receipt",
                        href=reverse("employees:my_shop_receipts", kwargs={"shop_id": shop.pk}),
                        active=active == "receipts",
                    )
                )
            if _allowed("workspace") and _flag("enable_sidebar_website"):
                primary.append(
                    _link(
                        "Shop website",
                        "globe",
                        href=reverse("employees:shop_website", kwargs={"shop_id": shop.pk}),
                        active=active == "website",
                    )
                )
        elif (
            active in settings_actives
            and is_cashier
            and employee_may_any(profile, "settings")
        ):
            primary.append(
                _link(
                    "Cashier settings",
                    "sliders-horizontal",
                    href=cashier_settings_url(),
                    active=True,
                )
            )
        elif active in settings_actives and _allowed("shop_settings"):
            primary.append(
                _link(
                    "Shop settings",
                    "settings",
                    href=reverse(
                        "employees:my_shop_settings", kwargs={"shop_id": shop.pk}
                    ),
                    active=active == "settings",
                )
            )
            primary.append(
                _link(
                    "Shop themes",
                    "palette",
                    href=reverse(
                        "employees:my_shop_settings_theme", kwargs={"shop_id": shop.pk}
                    ),
                    active=active == "settings_theme",
                )
            )
            primary.append(
                _link(
                    "Shop POS",
                    "monitor-smartphone",
                    href=reverse(
                        "employees:my_shop_settings_pos", kwargs={"shop_id": shop.pk}
                    ),
                    active=active == "settings_pos",
                )
            )
            primary.append(
                _link(
                    "Shop receipt",
                    "receipt",
                    href=reverse(
                        "employees:my_shop_settings_receipt",
                        kwargs={"shop_id": shop.pk},
                    ),
                    active=active == "settings_receipt",
                )
            )
            primary.append(
                _link(
                    "Shop messages",
                    "message-square-text",
                    href=reverse(
                        "employees:my_shop_settings_messages",
                        kwargs={"shop_id": shop.pk},
                    ),
                    active=active == "settings_messages",
                )
            )
        elif active in {"day_toggle", "day_history"} and _allowed("open_close"):
            primary.append(
                _link(
                    "Shop day",
                    "calendar-clock",
                    href=reverse(
                        "employees:my_shop_day_toggle", kwargs={"shop_id": shop.pk}
                    ),
                    active=active == "day_toggle",
                )
            )
            primary.append(
                _link(
                    "Day report",
                    "file-text",
                    href=reverse(
                        "employees:my_shop_day_report",
                        kwargs={"shop_id": shop.pk},
                    ),
                    new_tab=True,
                )
            )
            primary.append(
                _link(
                    "Day history",
                    "history",
                    href=reverse(
                        "employees:my_shop_day_history",
                        kwargs={"shop_id": shop.pk},
                    ),
                    active=active == "day_history",
                )
            )
        elif (
            active == "stock_requests"
            and _allowed("stock_requests")
            and _flag("enable_sidebar_stock_transfers")
        ):
            primary.append(
                _link(
                    "Stock transfers",
                    "clipboard-list",
                    href=reverse(
                        "employees:my_shop_stock_requests", kwargs={"shop_id": shop.pk}
                    ),
                    active=True,
                    badge=pending_request_count,
                    live_badge=True,
                    nav_key="stock-transfers",
                )
            )
            primary.append(
                _action(
                    "Transfer stock",
                    "plus",
                    action="request-stock",
                )
            )
        elif (
            active == "shelf_stock"
            and _allowed("shelf_stock")
            and _flag("enable_sidebar_shelf_stock")
        ):
            primary.append(
                _link(
                    "Shelf stock",
                    "layers",
                    href=reverse(
                        "employees:my_shop_shelf_stock",
                        kwargs={"shop_id": shop.pk},
                    ),
                    active=True,
                )
            )
            primary.append(
                _action(
                    "Register shelf stock item",
                    "package-plus",
                    action="shelf-stock",
                    href=f"{reverse('employees:my_shop_shelf_stock', kwargs={'shop_id': shop.pk})}?shelf=1",
                )
            )
        elif (
            active == "stock_count"
            and _allowed("stock_count")
            and _flag("enable_sidebar_stock_count")
        ):
            primary.append(
                _link(
                    "Stock count",
                    "clipboard-check",
                    href=reverse(
                        "employees:my_shop_stock_count",
                        kwargs={"shop_id": shop.pk},
                    ),
                    active=True,
                    badge=pending_stock_take_count,
                )
            )
        if not portal and len(shops) > 1:
            primary.append(
                _link(
                    "Switch shop",
                    "arrow-left-right",
                    href=my_shop_url(switch=True),
                )
            )
    elif not portal:
        primary.append(
            _link("Choose shop", "store", href=my_shop_url(), active=True)
        )

    shop_settings_link = None
    if shop is not None and _allowed("shop_settings") and not is_cashier:
        shop_settings_link = _link(
            "Shop settings",
            "settings",
            href=reverse("employees:my_shop_settings", kwargs={"shop_id": shop.pk}),
            active=active in settings_actives,
        )

    return resolve_sidebar_hrefs(
        {
            "page": "my_shop",
            "dashboard_url": dashboard_url,
            "omit_dashboard_link": omit_dashboard_link,
            "primary": primary,
            "footer": _footer_site_links(
                employee_login=True,
                profile=None if portal else profile,
                settings_link=shop_settings_link,
                settings_active=active in settings_actives,
                tail=[sign_out],
            ),
        }
    )


def _action(label, icon, *, action, href=None, active=False):
    item = {
        "type": "action",
        "label": label,
        "icon": icon,
        "action": action,
        "active": active,
    }
    if href:
        item["href"] = href
    return item


def item_management_url(role, mode="view"):
    """URL for item-management list or discounts matrix."""
    from urllib.parse import urlencode

    segment = role_url_segment(role)
    base = reverse(
        "employees:workspace_module",
        kwargs={"role_segment": segment, "module_slug": "item-management"},
    )
    mode = (mode or "view").strip().lower()
    if mode in {"", "view", "items"}:
        return base
    return f"{base}?{urlencode({'mode': mode})}"


def sidebar_for_item_management(role, profile=None, *, active_mode="view"):
    """Sidebar links for the Item Management module."""
    from .module_permissions import employee_may

    dashboard_url = reverse(role_home_url_name(role))
    mode = (active_mode or "view").strip().lower()
    if mode not in {
        "view",
        "discounts",
        "activity-audits",
        "suspended",
        "images",
    }:
        mode = "view"
    primary = [
        _link("Dashboard", "layout-dashboard", href=dashboard_url),
        _link(
            "Registered items",
            "tags",
            href=item_management_url(role, "view"),
            active=mode == "view",
        ),
        _link(
            "Item discounts",
            "badge-percent",
            href=item_management_url(role, "discounts"),
            active=mode == "discounts",
        ),
        _link(
            "Item images",
            "image",
            href=item_management_url(role, "images"),
            active=mode == "images",
        ),
        _link(
            "Suspended items",
            "circle-pause",
            href=item_management_url(role, "suspended"),
            active=mode == "suspended",
        ),
        _link(
            "Activity analytics",
            "activity",
            href=item_management_url(role, "activity-audits"),
            active=mode == "activity-audits",
        ),
    ]
    if mode == "view" and (
        profile is None or employee_may(profile, "item-management", "register")
    ):
        from shops.services import get_company_pos_settings

        primary.append(_action("Register item", "plus", action="register-item"))
        if getattr(
            get_company_pos_settings(), "enable_combo_items", True
        ):
            primary.append(
                _action(
                    "Register item combo", "layers", action="register-item-combo"
                )
            )
    return resolve_sidebar_hrefs(
        {
            "page": "item_management",
            "dashboard_url": dashboard_url,
            "primary": primary,
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def sidebar_for_shop_management(role, profile=None):
    """Sidebar links for the Shop Management module."""
    from .module_permissions import employee_may

    dashboard_url = reverse(role_home_url_name(role))
    primary = [_link("Dashboard", "layout-dashboard", href=dashboard_url)]
    if profile is None or employee_may(profile, "shop-management", "register"):
        primary.append(_action("Register shop", "plus", action="register-shop"))
    return resolve_sidebar_hrefs(
        {
            "page": "shop_management",
            "dashboard_url": dashboard_url,
            "primary": primary,
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def stock_management_url(
    role,
    mode="view",
    *,
    shop_id="",
    shop_ids=None,
    requested_from_shop_id="",
    report_params=None,
):
    from urllib.parse import urlencode

    segment = role_url_segment(role)
    base = reverse(
        "employees:workspace_module",
        kwargs={"role_segment": segment, "module_slug": "stock-management"},
    )
    params = [("mode", mode or "view")]
    ids = []
    if shop_ids:
        ids = [str(sid).strip() for sid in shop_ids if str(sid).strip()]
    elif shop_id:
        ids = [str(shop_id).strip()]
    for sid in ids:
        params.append(("shop_id", sid))
    if mode == "request" and requested_from_shop_id:
        params.append(("requested_from_shop_id", str(requested_from_shop_id)))
    if (
        mode in ("report", "movements", "share", "usage-report", "shelf-changes")
        and report_params
    ):
        for key, value in report_params.items():
            if value in (None, "", [], (), False):
                continue
            if isinstance(value, (list, tuple)):
                for item in value:
                    if item not in (None, ""):
                        params.append((key, item))
            else:
                params.append((key, value))
    return f"{base}?{urlencode(params)}"


def sidebar_for_stock_management(
    role,
    *,
    active_mode="view",
    shop_id="",
    shop_ids=None,
    requested_from_shop_id="",
    report_params=None,
    profile=None,
    shelf_tab=False,
    settings_stock="",
    minimal=False,
    share_key="",
):
    """Sidebar for stock-management. Full workflow links for shop/store manager and IT support.

    ``minimal`` drops every menu link — used on focused report/analytics
    pages where the sidebar stays only for the brand and the account
    footer (settings / sign out).
    """
    from .module_permissions import employee_may
    from .models import FULL_STOCK_WORKFLOW_ROLES

    dashboard_url = reverse(role_home_url_name(role))
    resolved_shop_ids = []
    if shop_ids:
        resolved_shop_ids = [str(sid).strip() for sid in shop_ids if str(sid).strip()]
    elif shop_id:
        resolved_shop_ids = [str(shop_id).strip()]
    if not resolved_shop_ids and report_params:
        raw_shop = report_params.get("shop_id")
        if isinstance(raw_shop, (list, tuple)):
            resolved_shop_ids = [
                str(v).strip() for v in raw_shop if str(v).strip()
            ]
        elif raw_shop not in (None, ""):
            resolved_shop_ids = [str(raw_shop).strip()]
    shop_kwargs = {
        "shop_ids": resolved_shop_ids,
        "requested_from_shop_id": requested_from_shop_id or "",
    }
    default_report_params = {"range": "day", "item_mode": "all", "view_by": "item"}
    report_href = stock_management_url(
        role, "report", report_params=report_params or default_report_params
    )
    movements_href = stock_management_url(
        role, "movements", report_params=report_params or default_report_params
    )
    share_href = stock_management_url(
        role, "share", report_params=report_params or default_report_params
    )

    full_workflow_roles = FULL_STOCK_WORKFLOW_ROLES

    def _allowed(mode):
        return profile is None or employee_may(profile, "stock-management", mode)

    if role in full_workflow_roles:
        primary = [_link("Dashboard", "layout-dashboard", href=dashboard_url)]
        # IT support + the company accountant run the split stock nav — item
        # links only; shelf stock lives on the Shelf stock management tab
        # linked from the dashboard.
        item_only = role in (
            EmployeeRole.IT_SUPPORT,
            EmployeeRole.COMPANY_ACCOUNTANT,
        )

        def _tabbed(url):
            """Keep sidebar links inside the Shelf stock tab when it is on."""
            if not shelf_tab:
                return url
            sep = "&" if "?" in url else "?"
            return f"{url}{sep}tab=shelf"

        # Focused sub-workflows: only that page's links (not the full stock
        # menu). The Shelf stock tab always shows the full shelf menu instead.
        if not shelf_tab and active_mode in (
            "serials",
            "serial-movements",
            "return-clients",
        ):
            if _allowed("serials"):
                primary.extend(
                    [
                        _link(
                            "Serials",
                            "hash",
                            href=stock_management_url(role, "serials"),
                            active=active_mode == "serials",
                        ),
                        _link(
                            "Serial number movements",
                            "arrow-down-up",
                            href=stock_management_url(role, "serial-movements"),
                            active=active_mode == "serial-movements",
                        ),
                        _link(
                            "Return clients",
                            "undo-2",
                            href=stock_management_url(role, "return-clients"),
                            active=active_mode == "return-clients",
                        ),
                    ]
                )
        elif (
            not shelf_tab
            and active_mode in ("request", "request-audits")
            and _allowed("request")
        ):
            primary.extend(
                [
                    _link(
                        "Item stock transfer" if item_only else "Transfer stock",
                        "clipboard-list",
                        href=stock_management_url(role, "request", **shop_kwargs),
                        active=active_mode == "request",
                    ),
                    _link(
                        "Transfer audits",
                        "scroll-text",
                        href=stock_management_url(role, "request-audits"),
                        active=active_mode == "request-audits",
                    ),
                    _link(
                        "Item activity analytics"
                        if item_only
                        else "Activity analytics",
                        "activity",
                        href=stock_management_url(role, "activity-audits"),
                        active=False,
                    ),
                    *(
                        _stock_management_shelf_links(role, profile)
                        if not item_only
                        and _sidebar_shelf_scope(resolved_shop_ids, profile)
                        else []
                    ),
                ]
            )
        elif (
            active_mode
            in (
                "requisition",
                "requisitions",
                "requisition-doc",
                "requisition-edit",
            )
            and _allowed("requisition")
        ):
            # Requisition pages collapse to register + list — the register
            # action opens the inline requisition popup on the list page.
            # tab=shelf is the shelf inbox; no tab is the item inbox.
            can_raise = profile is not None and (
                employee_may(profile, "my-shop", "shelf_stock")
                if shelf_tab
                else employee_may(profile, "stock-management", "in")
            )
            if can_raise:
                primary.append(
                    _action(
                        "Register requisition",
                        "clipboard-pen",
                        action="shelf-requisition",
                    )
                )
            primary.append(
                _link(
                    "Shelf requisitions" if shelf_tab else "Item requisitions",
                    "files",
                    href=_tabbed(stock_management_url(role, "requisitions")),
                    active=True,
                    badge=(
                        _shelf_requisition_badge(profile)
                        if shelf_tab
                        else _item_requisition_badge(profile)
                    ),
                )
            )
        elif not shelf_tab and active_mode in (
            "settings",
            "sale-tracking",
            "low-stock",
            "stock-take",
            "stock-take-scores",
            "online-stock-take",
        ):
            if _allowed("settings"):
                if item_only:
                    settings_base = stock_management_url(role, "settings")
                    # Each filtered settings page shows only its own link.
                    if settings_stock != "shelf":
                        primary.append(
                            _link(
                                "Item stock settings",
                                "sliders-horizontal",
                                href=f"{settings_base}&stock=item",
                                active=active_mode == "settings"
                                and settings_stock != "shelf",
                            )
                        )
                    if (
                        settings_stock != "item"
                        and _it_support_shelf_stock_available(profile)
                    ):
                        primary.append(
                            _link(
                                "Shelf stock settings",
                                "sliders-horizontal",
                                href=f"{settings_base}&stock=shelf",
                                active=active_mode == "settings"
                                and settings_stock == "shelf",
                            )
                        )
                else:
                    primary.append(
                        _link(
                            "Stock Settings",
                            "sliders-horizontal",
                            href=stock_management_url(role, "settings"),
                            active=active_mode == "settings",
                        )
                    )
                if active_mode == "settings" and settings_stock != "shelf":
                    primary.append(
                        _link(
                            "Item sale stock tracking",
                            "shopping-cart",
                            href=stock_management_url(role, "sale-tracking"),
                        )
                    )
            shelf_links = (
                item_only
                and settings_stock == "shelf"
                and _it_support_shelf_stock_available(profile)
            )
            if _allowed("low-stock"):
                primary.append(
                    _link(
                        "Shelf low stock alerts"
                        if shelf_links
                        else (
                            "Item low stock alerts"
                            if item_only
                            else "Low Stock Alerts"
                        ),
                        "bell-ring",
                        href=stock_management_url(role, "low-stock")
                        + ("&stock=shelf" if shelf_links else ""),
                        active=active_mode == "low-stock",
                    )
                )
            if _allowed("stock-take"):
                primary.append(
                    _link(
                        "Shelf stock take"
                        if shelf_links
                        else (
                            "Item stock take" if item_only else "Stock Take"
                        ),
                        "clipboard-check",
                        href=stock_management_url(role, "stock-take")
                        + ("&stock=shelf" if shelf_links else ""),
                        active=active_mode == "stock-take",
                    )
                )
                if not shelf_links:
                    primary.append(
                        _link(
                            "Item score report"
                            if item_only
                            else "Score report",
                            "award",
                            href=stock_management_url(role, "stock-take")
                            + "&view=scores",
                            active=active_mode == "stock-take-scores",
                        )
                    )
            if _allowed("print") or _allowed("stock-take"):
                primary.append(
                    _link(
                        "Shelf online stock take"
                        if shelf_links
                        else (
                            "Item online stock take"
                            if item_only
                            else "Online stock take"
                        ),
                        "smartphone",
                        href=stock_management_url(role, "online-stock-take")
                        + ("&stock=shelf" if shelf_links else ""),
                        active=active_mode == "online-stock-take",
                    )
                )
            if _allowed("print"):
                if shelf_links:
                    shelf_print_href = reverse(
                        "employees:stock_management_print",
                        kwargs={"role_segment": role_url_segment(role)},
                    )
                    primary.append(
                        _link(
                            "Print shelf stock",
                            "printer",
                            href=f"{shelf_print_href}?layout=shelf",
                        )
                    )
                else:
                    # Modal lives on Current Stock; open via ?print=1 from settings pages.
                    _print_shop = (
                        resolved_shop_ids[0]
                        if len(resolved_shop_ids) == 1
                        else ""
                    )
                    print_href = stock_management_url(
                        role, "view", shop_id=_print_shop
                    )
                    sep = "&" if "?" in print_href else "?"
                    primary.append(
                        _action(
                            "Print item stock" if item_only else "Print stock",
                            "printer",
                            action="print-stock",
                            href=f"{print_href}{sep}print=1",
                        )
                    )
        elif active_mode == "share":
            # The share links live on the report page's sidebar — share
            # pages keep a focused sidebar (Dashboard only), item scope
            # and shelf scope alike.
            pass
        elif active_mode in (
            "manual-report",
            "manual-report-saved",
        ):
            # Manual reports keep a focused sidebar — the day sheet and the
            # archive of saved daily reports, nothing else.
            sheet_href = _tabbed(
                stock_management_url(role, "manual-report")
            )
            primary.extend(
                [
                    _link(
                        "Daily report",
                        "notebook-pen",
                        href=sheet_href,
                        active=active_mode == "manual-report",
                    ),
                    _link(
                        "Saved daily reports",
                        "archive",
                        href=f"{sheet_href}&list=saved",
                        active=active_mode == "manual-report-saved",
                    ),
                ]
            )
        else:
            view_shop_id = (
                resolved_shop_ids[0] if len(resolved_shop_ids) == 1 else ""
            )
            # Shelf-only scope: the in/out/movement/report pages run on shelf
            # stock — label the links accordingly (no serials on the shelf).
            # IT support keeps item-stock labels — shelf stock has its own
            # tab; shelf_tab flips the whole menu to shelf links.
            shelf_scope = shelf_tab or (
                _sidebar_shelf_scope(resolved_shop_ids, profile)
                if not item_only
                else False
            )
            # The in / out / transfer / trade links collapse into the single
            # stock entry on both tabs — each page's own "Do with stock"
            # switcher carries the flows, so the sidebar stays at one link.
            stock_workspace_modes = ("in", "out", "request", "shelf-trade")
            candidates = [
                (
                    "view",
                    _link(
                        "Shelf stock"
                        if shelf_tab
                        else "Item stock" if item_only else "Current Stock",
                        "boxes",
                        href=_tabbed(
                            stock_management_url(
                                role, "view", shop_id=view_shop_id
                            )
                        ),
                        active=active_mode == "view"
                        or active_mode in stock_workspace_modes,
                    ),
                ),
                *(
                    [
                        (
                            "requisitions",
                            _link(
                                "Shelf requisitions",
                                "files",
                                href=(
                                    stock_management_url(
                                        role, "requisitions"
                                    )
                                    + "&tab=shelf"
                                ),
                                active=active_mode
                                in ("requisitions", "requisition-doc"),
                                badge=_shelf_requisition_badge(profile),
                            ),
                        ),
                    ]
                    if shelf_scope
                    else []
                ),
                *(
                    [
                        (
                            "requisitions",
                            _link(
                                "Item requisitions",
                                "files",
                                href=stock_management_url(
                                    role, "requisitions"
                                ),
                                active=active_mode
                                in ("requisitions", "requisition-doc"),
                                badge=_item_requisition_badge(profile),
                            ),
                        ),
                    ]
                    if not shelf_tab and not shelf_scope
                    else []
                ),
                (
                    "serials",
                    _link(
                        "Serials",
                        "hash",
                        href=stock_management_url(role, "serials"),
                        active=active_mode == "serials",
                    ),
                ),
                (
                    "movements",
                    _link(
                        "Shelf stock movement"
                        if shelf_tab
                        else "Shelf movement"
                        if shelf_scope
                        else "Item stock movement" if item_only else "Stock Movement",
                        "arrow-down-up",
                        href=_tabbed(movements_href),
                        active=active_mode == "movements",
                    ),
                ),
                (
                    "report",
                    _link(
                        "Shelf stock report"
                        if shelf_tab
                        else "Shelf report"
                        if shelf_scope
                        else "Item stock report" if item_only else "Stock Report",
                        "bar-chart-3",
                        href=_tabbed(report_href),
                        active=active_mode == "report",
                    ),
                ),
                (
                    "settings",
                    _link(
                        "Shelf stock settings"
                        if shelf_tab
                        else "Item stock settings"
                        if item_only
                        else "Stock Settings",
                        "sliders-horizontal",
                        href=(
                            f"{stock_management_url(role, 'settings')}"
                            f"&stock={'shelf' if shelf_tab else 'item'}"
                            if shelf_tab or item_only
                            else stock_management_url(role, "settings")
                        ),
                        active=active_mode == "settings"
                        and (
                            (settings_stock == "shelf")
                            if shelf_tab
                            else (settings_stock != "shelf")
                            if item_only
                            else True
                        ),
                    ),
                ),
            ]
            primary.extend(
                link
                for mode, link in candidates
                if _allowed(mode) and not (shelf_scope and mode == "serials")
            )
            if _allowed("view"):
                primary.append(
                    _link(
                        "Item activity analytics"
                        if item_only
                        else "Activity analytics",
                        "activity",
                        href=stock_management_url(role, "activity-audits"),
                        active=active_mode == "activity-audits",
                    )
                )
            if _allowed("shop-analytics"):
                primary.append(
                    _link(
                        "Shop store analytics",
                        "banknote",
                        href=stock_management_url(role, "shop-analytics"),
                        active=active_mode == "shop-analytics",
                    )
                )
            if shelf_scope:
                shelf_reg_links = _stock_management_shelf_links(
                    role, profile
                )
                if shelf_tab:
                    # Register sits at the top of the shelf menu, right under
                    # Dashboard — it's the only way new shelf items are added.
                    primary[1:1] = shelf_reg_links
                else:
                    primary.extend(shelf_reg_links)
    elif role == EmployeeRole.SHOP_CASHIER:
        # Cashier stock page is focused: Stock In + supplier accounts only.
        from shops.services import company_pos_analytics_section_visible

        primary = [_link("Dashboard", "layout-dashboard", href=dashboard_url)]
        if _allowed("in"):
            primary.append(
                _link(
                    "Stock In",
                    "package-plus",
                    href=stock_management_url(
                        role, "in", shop_ids=resolved_shop_ids
                    ),
                    active=active_mode == "in",
                )
            )
        if profile is None or (
            employee_may(profile, "analytics", "suppliers")
            and company_pos_analytics_section_visible("suppliers")
        ):
            primary.append(
                _link(
                    "Suppliers",
                    "truck",
                    href=analytics_section_url(role, "suppliers"),
                )
            )
    else:
        primary = [_link("Dashboard", "layout-dashboard", href=dashboard_url)]
        if active_mode in (
            "settings",
            "sale-tracking",
            "low-stock",
            "stock-take",
            "stock-take-scores",
            "online-stock-take",
        ):
            if _allowed("settings"):
                primary.append(
                    _link(
                        "Stock Settings",
                        "sliders-horizontal",
                        href=stock_management_url(role, "settings"),
                        active=active_mode == "settings",
                    )
                )
                if active_mode == "settings" and settings_stock != "shelf":
                    primary.append(
                        _link(
                            "Item sale stock tracking",
                            "shopping-cart",
                            href=stock_management_url(role, "sale-tracking"),
                        )
                    )
            if _allowed("low-stock"):
                primary.append(
                    _link(
                        "Low Stock Alerts",
                        "bell-ring",
                        href=stock_management_url(role, "low-stock"),
                        active=active_mode == "low-stock",
                    )
                )
            if _allowed("stock-take"):
                primary.append(
                    _link(
                        "Stock Take",
                        "clipboard-check",
                        href=stock_management_url(role, "stock-take"),
                        active=active_mode == "stock-take",
                    )
                )
                primary.append(
                    _link(
                        "Score report",
                        "award",
                        href=stock_management_url(role, "stock-take")
                        + "&view=scores",
                        active=active_mode == "stock-take-scores",
                    )
                )
            if _allowed("print") or _allowed("stock-take"):
                primary.append(
                    _link(
                        "Online stock take",
                        "smartphone",
                        href=stock_management_url(role, "online-stock-take"),
                        active=active_mode == "online-stock-take",
                    )
                )
            if _allowed("print"):
                print_href = stock_management_url(role, "view", shop_id=shop_id)
                sep = "&" if "?" in print_href else "?"
                primary.append(
                    _action(
                        "Print stock",
                        "printer",
                        action="print-stock",
                        href=f"{print_href}{sep}print=1",
                    )
                )
        else:
            if _allowed("view"):
                primary.append(
                    _link(
                        "Current Stock",
                        "boxes",
                        href=stock_management_url(role, "view", shop_id=shop_id),
                        active=active_mode == "view",
                    )
                )
            if _allowed("settings"):
                primary.append(
                    _link(
                        "Stock Settings",
                        "sliders-horizontal",
                        href=stock_management_url(role, "settings"),
                        active=active_mode == "settings",
                    )
                )
            if shelf_tab or _sidebar_shelf_scope(resolved_shop_ids, profile):
                primary.extend(_stock_management_shelf_links(role, profile))

    if minimal:
        primary = []
        # The report pages keep the share + manual/usage report links in
        # their focused (minimal) sidebar — shelf scope or item scope.
        if role in full_workflow_roles and active_mode in (
            "report",
            "usage-report",
        ):
            if shelf_tab or _sidebar_shelf_scope(resolved_shop_ids, profile):
                if _allowed("share"):
                    primary.extend(
                        [
                            _link(
                                "Issued requisitions",
                                "files",
                                href=f"{share_href}&tab=shelf&share=requisitions",
                                active=share_key == "requisitions",
                            ),
                            _link(
                                "Purchases",
                                "package-plus",
                                href=f"{share_href}&tab=shelf&share=purchases",
                                active=share_key == "purchases",
                            ),
                            _link(
                                "Suppliers",
                                "truck",
                                href=f"{share_href}&tab=shelf&share=suppliers",
                                active=share_key == "suppliers",
                            ),
                        ]
                    )
                if _allowed("view"):
                    manual_shop_id = (
                        resolved_shop_ids[0]
                        if len(resolved_shop_ids) == 1
                        else ""
                    )
                    primary.append(
                        _link(
                            "Manual reports",
                            "notebook-pen",
                            href=stock_management_url(
                                role, "manual-report", shop_id=manual_shop_id
                            )
                            + "&tab=shelf",
                        )
                    )
                    primary.append(
                        _link(
                            "Usage report",
                            "pie-chart",
                            href=stock_management_url(
                                role,
                                "usage-report",
                                report_params=(
                                    report_params or default_report_params
                                ),
                            )
                            + "&tab=shelf",
                            active=active_mode == "usage-report",
                        )
                    )
            else:
                if _allowed("share"):
                    primary.extend(
                        [
                            _link(
                                "Fulfilled transfers",
                                "arrow-left-right",
                                href=f"{share_href}&share=transfers",
                                active=share_key == "transfers",
                            ),
                            _link(
                                "Purchases",
                                "package-plus",
                                href=f"{share_href}&share=purchases",
                                active=share_key == "purchases",
                            ),
                        ]
                    )
                if _allowed("view"):
                    manual_shop_id = (
                        resolved_shop_ids[0]
                        if len(resolved_shop_ids) == 1
                        else ""
                    )
                    primary.append(
                        _link(
                            "Manual reports",
                            "notebook-pen",
                            href=stock_management_url(
                                role, "manual-report", shop_id=manual_shop_id
                            ),
                        )
                    )
        elif (
            role in full_workflow_roles
            and active_mode in ("movements", "shelf-changes")
            and _allowed("movements")
            and (shelf_tab or _sidebar_shelf_scope(resolved_shop_ids, profile))
        ):
            # Shelf movement pages keep a focused sidebar: the ledger and
            # the recent-changes edit log the in/out pages used to carry.
            tab_suffix = "&tab=shelf" if shelf_tab else ""
            primary.append(
                _link(
                    "Shelf stock movement" if shelf_tab else "Shelf movement",
                    "arrow-down-up",
                    href=f"{movements_href}{tab_suffix}",
                    active=active_mode == "movements",
                )
            )
            primary.append(
                _link(
                    "Recent shelf changes",
                    "history",
                    href=(
                        stock_management_url(
                            role,
                            "shelf-changes",
                            report_params=(
                                report_params or default_report_params
                            ),
                        )
                        + tab_suffix
                    ),
                    active=active_mode == "shelf-changes",
                )
            )

    return resolve_sidebar_hrefs(
        {
            "page": "stock_management",
            "dashboard_url": dashboard_url,
            "omit_dashboard_link": minimal,
            "primary": primary,
            "footer": _footer_site_links(
                profile=profile,
                settings_active=active_mode == "settings",
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def hr_approvals_url(role):
    segment = role_url_segment(role)
    return reverse(
        "employees:hr_employee_approvals",
        kwargs={"role_segment": segment},
    )


def hr_section_url(role, section):
    segment = role_url_segment(role)
    return reverse(
        "employees:hr_section",
        kwargs={"role_segment": segment, "section": section},
    )


def hr_employee_permissions_url(role, employee_id):
    segment = role_url_segment(role)
    return reverse(
        "employees:hr_employee_permissions",
        kwargs={"role_segment": segment, "employee_id": employee_id},
    )


def hr_management_url(role):
    segment = role_url_segment(role)
    return reverse(
        "employees:workspace_module",
        kwargs={"role_segment": segment, "module_slug": "hr-management"},
    )


# Only ship finished HR sections in the sidebar. Stub routes
# (payrolls/leaves/performance/audits) remain reachable by URL but stay hidden.
HR_SIDEBAR_SECTIONS = (
    {"slug": "approvals", "label": "Approvals", "icon": "clock-3"},
    {"slug": "authorizations", "label": "Authorizations", "icon": "shield-check"},
    {"slug": "permissions", "label": "Permissions", "icon": "key-round"},
)


def _hr_section_href(role, section):
    if section == "approvals":
        return hr_approvals_url(role)
    return hr_section_url(role, section)


def pending_hr_approvals_count():
    """How many employee registrations still await approval."""
    from .models import EmployeeProfile, EmployeeStatus

    return EmployeeProfile.objects.filter(
        status=EmployeeStatus.PENDING_APPROVAL
    ).count()


def sidebar_for_hr_management(role, *, active_view="home", profile=None):
    """Sidebar links for the HR Management module."""
    from .module_permissions import employee_may

    dashboard_url = reverse(role_home_url_name(role))
    hr_url = hr_management_url(role)
    segment = role_url_segment(role)
    can_approvals = profile is None or employee_may(profile, "hr-management", "approvals")
    pending_approvals = pending_hr_approvals_count() if can_approvals else 0
    primary = [_link("Dashboard", "layout-dashboard", href=dashboard_url)]
    if profile is None or employee_may(profile, "hr-management", "home"):
        primary.append(
            _link(
                "HR Management",
                "users",
                href=hr_url,
                active=active_view == "home",
            )
        )
    section_links = []
    for section in HR_SIDEBAR_SECTIONS:
        if profile is not None and not employee_may(
            profile, "hr-management", section["slug"]
        ):
            continue
        if section["slug"] == "approvals":
            section_links.append(
                _link(
                    section["label"],
                    section["icon"],
                    href=_hr_section_href(role, section["slug"]),
                    active=active_view == section["slug"],
                    badge=pending_approvals,
                    live_badge=True,
                    nav_key="hr-approvals",
                )
            )
        else:
            section_links.append(
                _link(
                    section["label"],
                    section["icon"],
                    href=_hr_section_href(role, section["slug"]),
                    active=active_view == section["slug"],
                )
            )
    if active_view == "home" and (
        profile is None or employee_may(profile, "hr-management", "register")
    ):
        primary.append(
            _action("Register employee", "user-plus", action="register-employee")
        )
    primary.extend(section_links)
    sidebar = {
        "page": "hr_management",
        "dashboard_url": dashboard_url,
        "primary": primary,
        "footer": _footer_site_links(
            profile=profile,
            tail=[
                _link("Sign out", "log-out", url_name="employees:logout", danger=True),
            ],
        ),
    }
    if can_approvals:
        sidebar["hr_approvals_status_url"] = reverse(
            "employees:hr_pending_approvals_status",
            kwargs={"role_segment": segment},
        )
        sidebar["pending_hr_approvals_count"] = pending_approvals
    return resolve_sidebar_hrefs(sidebar)


def sidebar_for_hr_permissions(role, profile=None):
    """Sidebar for the permissions matrix — jump links to each module section."""
    from .permissions_catalog import permission_modules_for_display

    dashboard_url = reverse(role_home_url_name(role))
    primary = [
        _link("Dashboard", "layout-dashboard", href=dashboard_url),
        _link(
            "All employees",
            "users",
            href=hr_section_url(role, "permissions"),
        ),
        *[
            _link(
                module["label"],
                module["icon"],
                href=f"#module-{module['slug']}",
            )
            for module in permission_modules_for_display()
            if module["submodules"]
        ],
    ]
    return resolve_sidebar_hrefs(
        {
            "page": "hr_permissions",
            "dashboard_url": dashboard_url,
            "primary": primary,
            "footer": [
                _link("Sign out", "log-out", url_name="employees:logout", danger=True),
            ],
        }
    )


def analytics_url(role):
    return reverse(
        "employees:workspace_module",
        kwargs={
            "role_segment": role_url_segment(role),
            "module_slug": "analytics",
        },
    )


def analytics_section_url(role, section):
    if section in (None, "", "overview"):
        return analytics_url(role)
    return reverse(
        "employees:analytics_section",
        kwargs={
            "role_segment": role_url_segment(role),
            "section": section,
        },
    )


def analytics_confirm_receipts_url(role):
    return reverse(
        "employees:analytics_confirm_receipts",
        kwargs={"role_segment": role_url_segment(role)},
    )


def analytics_receipts_url(role):
    """Receipts nav landing — confirm-receipts (defaults to today's sales)."""
    return f"{analytics_confirm_receipts_url(role)}?kind=sales_credits"


def _receipts_nav_url(role, profile):
    """Receipts nav target — the confirm-receipts landing when allowed,
    else the read-only receipts browse section."""
    from .module_permissions import employee_may

    if profile is None or employee_may(profile, "analytics", "confirm-receipts"):
        return analytics_receipts_url(role)
    return analytics_section_url(role, "receipts")


def analytics_return_receipts_url(role):
    return reverse(
        "employees:analytics_return_receipts",
        kwargs={"role_segment": role_url_segment(role)},
    )


def analytics_return_receipts_audits_url(role):
    return reverse(
        "employees:analytics_return_receipts_audits",
        kwargs={"role_segment": role_url_segment(role)},
    )


def analytics_item_report_url(role):
    return reverse(
        "employees:analytics_item_report",
        kwargs={"role_segment": role_url_segment(role)},
    )


def sidebar_for_analytics(role, *, active_view="overview", profile=None):
    """Sidebar for the Analytics overview hub only — not shared with section pages."""
    from .analytics_services import ANALYTICS_DASHBOARD_SECTION_SLUGS, ANALYTICS_SECTIONS
    from .module_permissions import employee_may

    dashboard_url = reverse(role_home_url_name(role))
    home_url = analytics_url(role)
    active_view = (active_view or "overview").strip().lower()
    show_overview = role not in (
        EmployeeRole.COMPANY_STORE_MANAGER,
        EmployeeRole.SHOP_STORE_MANAGER,
    )
    section_links = []
    for section in ANALYTICS_SECTIONS:
        if section["slug"] == "overview":
            continue
        if section["slug"] in ANALYTICS_DASHBOARD_SECTION_SLUGS:
            continue
        # Supply analytics lives under the Stock page, not the overview hub.
        if section["slug"] == "supply":
            continue
        if profile is not None and not employee_may(
            profile, "analytics", section["slug"]
        ):
            continue
        from shops.services import company_pos_analytics_section_visible

        if not company_pos_analytics_section_visible(section["slug"]):
            continue
        section_links.append(
            _link(
                section["label"],
                section["icon"],
                href=analytics_section_url(role, section["slug"]),
                active=section["slug"] == active_view,
            )
        )
        # Item report lives under the Items page, not the overview hub.
        if section["slug"] == "items" and active_view in ("items", "item-report"):
            section_links.append(
                _link(
                    "Item report",
                    "clipboard-list",
                    href=analytics_item_report_url(role),
                    active=active_view == "item-report",
                )
            )
        # Period report lives under the Cashiers page (?mode=report).
        if section["slug"] == "balances" and active_view in (
            "balances",
            "balances-report",
        ):
            section_links.append(
                _link(
                    "Period report",
                    "clipboard-list",
                    href=f"{analytics_section_url(role, 'balances')}?mode=report",
                    active=active_view == "balances-report",
                )
            )
        if section["slug"] == "stock" and active_view in ("stock", "supply"):
            if profile is None or employee_may(profile, "analytics", "supply"):
                if company_pos_analytics_section_visible("supply"):
                    section_links.append(
                        _link(
                            "Supply analytics",
                            "truck",
                            href=analytics_section_url(role, "supply"),
                            active=active_view == "supply",
                        )
                    )
        if section["slug"] == "receipts" and active_view in (
            "receipts",
            "confirm-receipts",
            "return-receipts",
            "return-receipts-audits",
        ):
            if profile is None or employee_may(
                profile, "analytics", "confirm-receipts"
            ):
                section_links.append(
                    _link(
                        "Confirm receipts",
                        "badge-check",
                        href=analytics_confirm_receipts_url(role),
                        active=active_view == "confirm-receipts",
                    )
                )
            if profile is None or employee_may(
                profile, "analytics", "return-receipts"
            ):
                section_links.append(
                    _link(
                        "Return receipt",
                        "undo-2",
                        href=analytics_return_receipts_url(role),
                        active=active_view == "return-receipts",
                    )
                )
        if section["slug"] == "expenses" and active_view == "expenses":
            if profile is None or employee_may(
                profile, "my-shop", "register_expense"
            ):
                section_links.append(register_expense_action(profile))
    primary = [_link("Dashboard", "layout-dashboard", href=dashboard_url)]
    if show_overview and (profile is None or employee_may(profile, "analytics", "view")):
        primary.append(
            _link(
                "Overview",
                "layout-grid",
                href=home_url,
                active=active_view == "overview",
            )
        )
    primary.extend(section_links)
    return resolve_sidebar_hrefs(
        {
            "page": "analytics",
            "dashboard_url": dashboard_url,
            "primary": primary,
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def sidebar_for_analytics_section(
    role, *, active_view, profile=None, settings_active=False
):
    """Focused sidebar for one analytics section page — Overview + this page."""
    from .analytics_services import ANALYTICS_SECTION_BY_SLUG
    from .module_permissions import employee_may

    # Store managers keep Items / Stock / Tradings visible together (no Overview).
    if role in (
        EmployeeRole.COMPANY_STORE_MANAGER,
        EmployeeRole.SHOP_STORE_MANAGER,
    ):
        return sidebar_for_analytics(role, active_view=active_view, profile=profile)

    dashboard_url = reverse(role_home_url_name(role))
    home_url = analytics_url(role)
    active_view = (active_view or "").strip().lower()
    section_slug = active_view
    special_labels = {
        "confirm-receipts": ("Confirm receipts", "badge-check"),
        "return-receipts": ("Return receipt", "undo-2"),
        "return-receipts-audits": ("Returned receipts audit", "scroll-text"),
    }

    primary = [_link("Dashboard", "layout-dashboard", href=dashboard_url)]
    if profile is None or employee_may(profile, "analytics", "view"):
        primary.append(
            _link("Overview", "layout-grid", href=home_url, active=False)
        )

    if active_view in special_labels:
        if profile is None or employee_may(profile, "analytics", "receipts"):
            primary.append(
                _link(
                    "Receipts",
                    "receipt",
                    href=analytics_section_url(role, "receipts"),
                    active=False,
                )
            )
        if active_view in {"return-receipts", "return-receipts-audits"}:
            if profile is None or employee_may(
                profile, "analytics", "return-receipts"
            ):
                primary.append(
                    _link(
                        "Return receipt",
                        "undo-2",
                        href=analytics_return_receipts_url(role),
                        active=active_view == "return-receipts",
                    )
                )
                primary.append(
                    _link(
                        "Returned receipts audit",
                        "scroll-text",
                        href=analytics_return_receipts_audits_url(role),
                        active=active_view == "return-receipts-audits",
                    )
                )
        else:
            label, icon = special_labels[active_view]
            perm = active_view
            if profile is None or employee_may(profile, "analytics", perm):
                href = analytics_confirm_receipts_url(role)
                primary.append(_link(label, icon, href=href, active=True))
            if active_view == "confirm-receipts" and (
                profile is None
                or employee_may(profile, "analytics", "return-receipts")
            ):
                primary.append(
                    _link(
                        "Return receipt",
                        "undo-2",
                        href=analytics_return_receipts_url(role),
                        active=False,
                    )
                )
    else:
        if active_view == "item-report":
            section_slug = "items"
        elif active_view == "balances-report":
            section_slug = "balances"
        section = ANALYTICS_SECTION_BY_SLUG.get(section_slug)
        if section is not None and (
            profile is None or employee_may(profile, "analytics", section_slug)
        ):
            primary.append(
                _link(
                    section["label"],
                    section["icon"],
                    href=analytics_section_url(role, section_slug),
                    active=section_slug == active_view,
                )
            )
            if section_slug == "items":
                primary.append(
                    _link(
                        "Item report",
                        "clipboard-list",
                        href=analytics_item_report_url(role),
                        active=active_view == "item-report",
                    )
                )
            if section_slug == "balances":
                primary.append(
                    _link(
                        "Period report",
                        "clipboard-list",
                        href=f"{analytics_section_url(role, 'balances')}?mode=report",
                        active=active_view == "balances-report",
                    )
                )
            if section_slug == "receipts":
                if profile is None or employee_may(
                    profile, "analytics", "confirm-receipts"
                ):
                    primary.append(
                        _link(
                            "Confirm receipts",
                            "badge-check",
                            href=analytics_confirm_receipts_url(role),
                            active=active_view == "confirm-receipts",
                        )
                    )
                if profile is None or employee_may(
                    profile, "analytics", "return-receipts"
                ):
                    primary.append(
                        _link(
                            "Return receipt",
                            "undo-2",
                            href=analytics_return_receipts_url(role),
                            active=active_view == "return-receipts",
                        )
                    )
            if section_slug == "expenses" and (
                profile is None
                or employee_may(profile, "my-shop", "register_expense")
            ):
                primary.append(register_expense_action(profile))

    return resolve_sidebar_hrefs(
        {
            "page": "analytics",
            "dashboard_url": dashboard_url,
            "primary": primary,
            "footer": _footer_site_links(
                profile=profile,
                settings_active=settings_active,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def sidebar_for_analytics_detail(role, *, profile=None):
    """Minimal sidebar for analytics account/detail pages — no section nav."""
    dashboard_url = reverse(role_home_url_name(role))
    return resolve_sidebar_hrefs(
        {
            "page": "analytics",
            "dashboard_url": dashboard_url,
            "primary": [
                _link("Dashboard", "layout-dashboard", href=dashboard_url),
            ],
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def sidebar_for_stock(role, *, profile=None, active="stock"):
    """Focused sidebar for stock analytics — Stock + Supply analytics."""
    from .module_permissions import employee_may
    from shops.services import company_pos_analytics_section_visible

    dashboard_url = reverse(role_home_url_name(role))
    home_url = analytics_url(role)
    active = (active or "stock").strip().lower()
    primary = [_link("Dashboard", "layout-dashboard", href=dashboard_url)]
    if role not in (
        EmployeeRole.COMPANY_STORE_MANAGER,
        EmployeeRole.SHOP_STORE_MANAGER,
    ) and (
        profile is None or employee_may(profile, "analytics", "view")
    ):
        primary.append(_link("Overview", "layout-grid", href=home_url, active=False))
    if profile is None or employee_may(profile, "analytics", "stock"):
        primary.append(
            _link(
                "Stock",
                "package",
                href=analytics_section_url(role, "stock"),
                active=active == "stock",
            )
        )
    if profile is None or employee_may(profile, "analytics", "supply"):
        if company_pos_analytics_section_visible("supply"):
            primary.append(
                _link(
                    "Supply analytics",
                    "truck",
                    href=analytics_section_url(role, "supply"),
                    active=active == "supply",
                )
            )
    return resolve_sidebar_hrefs(
        {
            "page": "analytics",
            "dashboard_url": dashboard_url,
            "primary": primary,
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def sidebar_for_suppliers(role, *, profile=None, request=None, view: str = ""):
    """Focused sidebar for the suppliers workspace — All / Items / Shelf tabs."""
    from urllib.parse import urlencode

    dashboard_url = reverse(role_home_url_name(role))
    base = analytics_section_url(role, "suppliers")

    def _view_href(view_key: str) -> str:
        params = {}
        if request is not None:
            for key, value in request.GET.items():
                if key == "view":
                    continue
                params[key] = value
        # Always carry an explicit view so the selected tab survives the
        # session-restore redirect on the suppliers page.
        params["view"] = view_key or "all"
        encoded = urlencode(params)
        return f"{base}?{encoded}" if encoded else base

    view = (view or "").strip().lower()
    if view not in ("items", "shelf"):
        view = ""
    return resolve_sidebar_hrefs(
        {
            "page": "analytics",
            "dashboard_url": dashboard_url,
            "primary": [
                _link(
                    "All suppliers",
                    "truck",
                    href=_view_href(""),
                    active=view == "",
                ),
                _link(
                    "Item suppliers",
                    "package",
                    href=_view_href("items"),
                    active=view == "items",
                ),
                _link(
                    "Shelf suppliers",
                    "layers",
                    href=_view_href("shelf"),
                    active=view == "shelf",
                ),
            ],
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def sidebar_for_credits(role, *, profile=None, active="credits"):
    """Focused sidebar for the credits workspace — Dashboard, Credits, clients, report, audits."""
    dashboard_url = reverse(role_home_url_name(role))
    credits_href = analytics_section_url(role, "credits")
    clients_href = reverse(
        "employees:analytics_credit_clients",
        kwargs={"role_segment": role_url_segment(role)},
    )
    follow_ups_href = reverse(
        "employees:analytics_credit_follow_ups",
        kwargs={"role_segment": role_url_segment(role)},
    )
    report_href = reverse(
        "employees:analytics_credit_report",
        kwargs={"role_segment": role_url_segment(role)},
    )
    audits_href = reverse(
        "employees:analytics_credit_audits",
        kwargs={"role_segment": role_url_segment(role)},
    )
    footer_tail = []
    if active != "credits":
        footer_tail.append(
            _link("Back to credits", "arrow-left", href=credits_href)
        )
    footer_tail.append(
        _link("Sign out", "log-out", url_name="employees:logout", danger=True)
    )
    return resolve_sidebar_hrefs(
        {
            "page": "analytics",
            "dashboard_url": dashboard_url,
            "primary": [
                _link("Dashboard", "layout-dashboard", href=dashboard_url),
                _link(
                    "Credits",
                    "credit-card",
                    href=credits_href,
                    active=active == "credits",
                ),
                _link(
                    "Credit clients",
                    "users",
                    href=clients_href,
                    active=active == "clients",
                ),
                _link(
                    "Credit follow-up",
                    "calendar-clock",
                    href=follow_ups_href,
                    active=active == "follow-up",
                ),
                _link(
                    "Credit reports",
                    "file-text",
                    href=report_href,
                    active=active == "report",
                ),
                _link(
                    "Activity analytics",
                    "activity",
                    href=audits_href,
                    active=active == "audits",
                ),
            ],
            "footer": _footer_site_links(
                profile=profile,
                tail=footer_tail,
            ),
        }
    )


def sidebar_for_client_credit_account(
    role,
    *,
    client_name,
    account_href,
    audit_href,
    profile=None,
    active="account",
):
    """Sidebar for client credit account pages."""
    dashboard_url = reverse(role_home_url_name(role))
    name = (client_name or "Client").strip()
    return resolve_sidebar_hrefs(
        {
            "page": "analytics",
            "dashboard_url": dashboard_url,
            "primary": [
                _link("Dashboard", "layout-dashboard", href=dashboard_url),
                _link(
                    f"{name} · Credit account",
                    "contact",
                    href=account_href,
                    active=active == "account",
                ),
                _link(
                    f"{name} · Credit payments",
                    "history",
                    href=audit_href,
                    active=active == "audit",
                ),
            ],
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def sidebar_for_marketing_links(role, *, profile=None, active_view="marketing"):
    """Sidebar for Marketing links: Communication settings, Message drafts, Share items, Contacts, Inbox, and Activities."""
    from .module_permissions import employee_may

    dashboard_url = reverse(role_home_url_name(role))
    primary = []
    if active_view != "catalogue" and (
        profile is None or employee_may(profile, "settings", "communication-settings")
    ):
        primary.append(
            _link(
                "Communication settings",
                "messages-square",
                href=settings_section_url(role, "communication-settings"),
            )
        )
    if profile is None or employee_may(profile, "settings", "message-drafts"):
        primary.append(
            _link(
                "Message drafts",
                "message-square-text",
                href=settings_section_url(role, "message-drafts"),
                active=active_view == "message-drafts",
            )
        )
    if profile is None or employee_may(profile, "whatsapp", "view"):
        primary.append(
            _link(
                "Share items",
                "images",
                href=reverse(
                    "employees:whatsapp_catalogue",
                    kwargs={"role_segment": role_url_segment(role)},
                ),
                active=active_view == "catalogue",
            )
        )
        primary.append(
            _link(
                "Contacts",
                "contact",
                href=whatsapp_contacts_url(role),
                active=active_view == "contacts",
            )
        )
        inbox_unread = 0
        if profile is None or employee_may(profile, "whatsapp", "inbox"):
            if profile is not None:
                try:
                    from communications.replies import unread_reply_count

                    inbox_unread = unread_reply_count()
                except Exception:
                    inbox_unread = 0
            primary.append(
                _link(
                    "Inbox",
                    "inbox",
                    href=whatsapp_inbox_url(role),
                    active=active_view == "inbox",
                    badge=inbox_unread,
                )
            )
        primary.append(
            _link(
                "Activities",
                "history",
                href=marketing_activities_url(role),
                active=active_view == "activities",
            )
        )
    return resolve_sidebar_hrefs(
        {
            "page": "marketing_links",
            "dashboard_url": dashboard_url,
            "primary": primary,
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def sidebar_for_communications(role, *, active_view="home", profile=None):
    """Sidebar for Twilio, SMS, and WhatsApp settings."""
    from .module_permissions import employee_may

    dashboard_url = reverse(role_home_url_name(role))
    primary = [_link("Dashboard", "layout-dashboard", href=dashboard_url)]
    for slug in ("twilio", "sms", "whatsapp", "message-drafts"):
        section = get_settings_section(role, slug)
        if section is None:
            continue
        if profile is not None and not employee_may(profile, "settings", slug):
            continue
        primary.append(
            _link(
                section["label"],
                section["icon"],
                href=section["href"],
                active=active_view == slug,
            )
        )
    return resolve_sidebar_hrefs(
        {
            "page": "communications",
            "dashboard_url": dashboard_url,
            "primary": primary,
            "footer": _footer_site_links(
                settings_active=active_view in {"home", "twilio", "sms", "whatsapp"},
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def sidebar_for_module(role, module_slug, profile=None):
    """Sidebar links when viewing a dashboard module page."""
    if module_slug == "item-management":
        return sidebar_for_item_management(role, profile=profile)
    if module_slug == "stock-management":
        return sidebar_for_stock_management(role, profile=profile)
    if module_slug == "hr-management":
        return sidebar_for_hr_management(role, profile=profile)
    if module_slug == "shop-management":
        return sidebar_for_shop_management(role, profile=profile)
    if module_slug == "analytics":
        return sidebar_for_analytics(role, profile=profile)
    if module_slug == "whatsapp":
        return sidebar_for_communications(role, profile=profile)

    dashboard_url = reverse(role_home_url_name(role))
    return resolve_sidebar_hrefs(
        {
            "page": "workspace_module",
            "dashboard_url": dashboard_url,
            "primary": [
                _link("Dashboard", "layout-dashboard", href=dashboard_url),
            ],
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


def sidebar_for_super_admin(profile=None):
    """Sidebar links unique to the Super Admin dashboard page."""
    sidebar = sidebar_for_role_dashboard(EmployeeRole.SUPER_ADMIN, profile=profile)
    sidebar["page"] = "super_admin_dashboard"
    sidebar["primary"].append(
        _link(
            "Employee access",
            "users-round",
            href=f"{sidebar['dashboard_url']}#employee-access",
        )
    )
    return sidebar


def sidebar_for_profile(role, profile=None):
    """Sidebar links unique to the My Profile page."""
    dashboard_url = reverse(role_home_url_name(role))
    return resolve_sidebar_hrefs(
        {
            "page": "profile",
            "dashboard_url": dashboard_url,
            "primary": [
                _link("Dashboard", "layout-dashboard", href=dashboard_url),
            ],
            "footer": _footer_site_links(
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )


SETTINGS_SECTIONS = (
    {
        "slug": "company-profile",
        "label": "Company profile",
        "icon": "building-2",
        "summary": "Company defaults and each shop’s branch profile details.",
    },
    {
        "slug": "company-theme",
        "label": "Company theme",
        "icon": "palette",
        "summary": "Choose the brand palette MY-SHOP uses company-wide.",
    },
    {
        "slug": "company-pos",
        "label": "POS settings",
        "icon": "monitor-smartphone",
        "summary": "Transaction types and payment methods shown on the shop page.",
    },
    {
        "slug": "company-payments",
        "label": "Company payments settings",
        "icon": "credit-card",
        "summary": "Daraja STK Push and developer payment preferences.",
    },
    {
        "slug": "communication-settings",
        "label": "Communication settings",
        "icon": "messages-square",
        "summary": "Twilio and SMS credentials plus WhatsApp automations, broadcasts, and item shares.",
    },
    {
        "slug": "working-hours",
        "label": "Working hours",
        "icon": "clock",
        "summary": "Company working days, hours, and shop open/close prompts.",
    },
)

# Nested under POS / payments — shown in those pages' sidebars only.
SETTINGS_NESTED_SECTIONS = (
    {
        "slug": "company-receipt",
        "label": "Receipt settings",
        "icon": "receipt",
        "summary": "Print channels, paper size, and how receipts look when printed.",
        "parent": "company-pos",
    },
    {
        "slug": "company-daraja",
        "label": "Daraja settings",
        "icon": "smartphone",
        "summary": "Safaricom Daraja STK Push credentials for sandbox and production.",
        "parent": "company-payments",
    },
    {
        "slug": "developer-payments",
        "label": "Developer Payments",
        "icon": "wallet",
        "summary": "Daraja credentials, subscription amounts, and payment prompt rules.",
        "parent": "company-payments",
    },
    {
        "slug": "twilio",
        "label": "Twilio settings",
        "icon": "phone",
        "summary": "Twilio Account SID, Auth Token, and From number for SMS or WhatsApp.",
        "parent": "communication-settings",
    },
    {
        "slug": "sms",
        "label": "SMS settings",
        "icon": "message-square",
        "summary": "SMS provider credentials, sender ID, and connection status.",
        "parent": "communication-settings",
    },
    {
        "slug": "whatsapp",
        "label": "WhatsApp settings",
        "icon": "messages-square",
        "summary": "Choose what to send automatically and who receives it on WhatsApp.",
        "parent": "communication-settings",
    },
    {
        "slug": "message-drafts",
        "label": "Message drafts",
        "icon": "message-square-text",
        "summary": "Write a message once and send it automatically on a sale, credit sale, or quotation.",
        "parent": "communication-settings",
    },
)

# POS settings page tabs — rendered as child links under the POS settings
# sidebar group; each href is a #tab-<slug> hash pos-settings.js activates.
POS_SETTING_TABS = (
    ("all", "All settings", "layout-list"),
    ("checkout", "Checkout", "shopping-cart"),
    ("stock", "Stock", "boxes"),
    ("staff", "Staff & sessions", "users"),
    ("floor", "Shop floor", "store"),
)

# Receipt settings page tabs — same sidebar child-link pattern as POS tabs.
RECEIPT_SETTING_TABS = (
    ("all", "All settings", "layout-list"),
    ("printing", "Printing", "printer"),
    ("content", "Receipt content", "file-text"),
    ("confirm", "Confirm", "clipboard-check"),
)

SETTINGS_SECTION_BY_SLUG = {section["slug"]: section for section in SETTINGS_SECTIONS}
SETTINGS_NESTED_BY_SLUG = {section["slug"]: section for section in SETTINGS_NESTED_SECTIONS}
POS_SIDEBAR_SLUGS = frozenset({"company-pos", "company-receipt"})
PAYMENTS_SIDEBAR_SLUGS = frozenset(
    {"company-payments", "company-daraja", "developer-payments"}
)
COMMS_SIDEBAR_SLUGS = frozenset(
    {"communication-settings", "twilio", "sms", "whatsapp"}
)


def settings_url(role):
    return reverse(
        "employees:role_settings",
        kwargs={"role_segment": role_url_segment(role)},
    )


def settings_section_url(role, section):
    return reverse(
        "employees:role_settings_section",
        kwargs={
            "role_segment": role_url_segment(role),
            "section": section,
        },
    )


def get_settings_sections(role, *, active_slug=None):
    return [
        {
            **section,
            "href": settings_section_url(role, section["slug"]),
            "active": section["slug"] == active_slug if active_slug else False,
        }
        for section in SETTINGS_SECTIONS
    ]


def get_settings_section(role, slug):
    section = SETTINGS_SECTION_BY_SLUG.get(slug) or SETTINGS_NESTED_BY_SLUG.get(slug)
    if section is None:
        return None
    return {
        **section,
        "href": settings_section_url(role, section["slug"]),
    }


def sidebar_for_settings(role, *, active_view="home", profile=None):
    """Sidebar links unique to the System Settings pages.

    Section links (Company profile, theme, POS, payments) only appear on the
    main System Settings home page — not on nested settings section pages.
    POS settings pages also show Receipt settings in the sidebar.
    Payments settings pages show Company payments, Daraja, and Developer
    Payments in the sidebar.
    Communications settings pages show Twilio and WhatsApp settings.
    """
    from .module_permissions import employee_may

    def _allowed(submodule):
        return profile is None or employee_may(profile, "settings", submodule)

    dashboard_url = reverse(role_home_url_name(role))
    is_cashier = role == EmployeeRole.SHOP_CASHIER
    settings_home_url = (
        cashier_settings_url() if is_cashier else settings_url(role)
    )
    primary = [_link("Dashboard", "layout-dashboard", href=dashboard_url)]
    if _allowed("home"):
        primary.append(
            _link(
                "Cashier settings" if is_cashier else "System settings",
                "sliders-horizontal" if is_cashier else "settings",
                href=settings_home_url,
                active=active_view == "home",
            )
        )
    if active_view == "home":
        section_links = [
            _link(
                section["label"],
                section["icon"],
                href=section["href"],
                active=False,
            )
            for section in get_settings_sections(role)
            if _allowed(section["slug"])
        ]
        primary.extend(section_links)
    elif active_view in POS_SIDEBAR_SLUGS:
        pos_section = get_settings_section(role, "company-pos")
        receipt_section = get_settings_section(role, "company-receipt")
        if _allowed("company-pos"):
            if active_view == "company-pos":
                # On the POS settings page the section link becomes a group —
                # its children are the settings tabs (#tab-<slug> anchors the
                # page's JS activates without a reload).
                primary.append(
                    _link(
                        pos_section["label"],
                        pos_section["icon"],
                        href=pos_section["href"],
                        active=True,
                        sidebar_only=True,
                        group=True,
                        group_open=True,
                    )
                )
                primary.extend(
                    _link(
                        label,
                        icon,
                        href=f"{pos_section['href']}#tab-{slug}",
                        child=True,
                        child_open=True,
                        sidebar_only=True,
                        nav_key=f"pos-tab-{slug}",
                        active=slug == "all",
                    )
                    for slug, label, icon in POS_SETTING_TABS
                )
            else:
                primary.append(
                    _link(
                        pos_section["label"],
                        pos_section["icon"],
                        href=pos_section["href"],
                        active=active_view == "company-pos",
                    )
                )
        if _allowed("company-receipt"):
            if active_view == "company-receipt":
                # On the Receipt settings page the section link becomes a group
                # whose children are the page's settings tabs (#tab-<slug>).
                primary.append(
                    _link(
                        receipt_section["label"],
                        receipt_section["icon"],
                        href=receipt_section["href"],
                        active=True,
                        sidebar_only=True,
                        group=True,
                        group_open=True,
                    )
                )
                primary.extend(
                    _link(
                        label,
                        icon,
                        href=f"{receipt_section['href']}#tab-{slug}",
                        child=True,
                        child_open=True,
                        sidebar_only=True,
                        nav_key=f"pos-tab-{slug}",
                        active=slug == "all",
                    )
                    for slug, label, icon in RECEIPT_SETTING_TABS
                )
            else:
                primary.append(
                    _link(
                        receipt_section["label"],
                        receipt_section["icon"],
                        href=receipt_section["href"],
                        active=active_view == "company-receipt",
                    )
                )
    elif active_view in PAYMENTS_SIDEBAR_SLUGS:
        payments_section = get_settings_section(role, "company-payments")
        daraja_section = get_settings_section(role, "company-daraja")
        developer_section = get_settings_section(role, "developer-payments")
        if _allowed("company-payments"):
            primary.append(
                _link(
                    payments_section["label"],
                    payments_section["icon"],
                    href=payments_section["href"],
                    active=active_view == "company-payments",
                )
            )
        if _allowed("company-daraja"):
            primary.append(
                _link(
                    daraja_section["label"],
                    daraja_section["icon"],
                    href=daraja_section["href"],
                    active=active_view == "company-daraja",
                )
            )
        if _allowed("developer-payments"):
            primary.append(
                _link(
                    developer_section["label"],
                    developer_section["icon"],
                    href=developer_section["href"],
                    active=active_view == "developer-payments",
                )
            )
    elif active_view == "message-drafts":
        return sidebar_for_marketing_links(
            role, profile=profile, active_view="message-drafts"
        )
    elif active_view in COMMS_SIDEBAR_SLUGS:
        mapped = "home" if active_view == "communication-settings" else active_view
        return sidebar_for_communications(
            role, active_view=mapped, profile=profile
        )
    return resolve_sidebar_hrefs(
        {
            "page": "settings",
            "dashboard_url": dashboard_url,
            "primary": primary,
            "footer": _footer_site_links(
                settings_active=True,
                profile=profile,
                tail=[
                    _link("Sign out", "log-out", url_name="employees:logout", danger=True),
                ],
            ),
        }
    )
