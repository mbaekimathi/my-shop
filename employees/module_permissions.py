"""Runtime checks for EmployeeModulePermission (HR permissions matrix).

Semantics match the permissions UI:
- Missing row ⇒ allowed (default allow) for most roles
- Store manager roles (company / shop) missing row ⇒ store-ops allow-list
  only (default deny elsewhere)
- Company Accountant missing row ⇒ read-only analytics + stock allow-list
  (ACCOUNTANT_ALLOWED_KEYS, default deny elsewhere)
- Rider missing row ⇒ deny all modules (empty dashboard for now)
- Explicit allowed=True / allowed=False always wins over role defaults
- Super Admin always allowed (cannot be locked out of the system)
- HR staff always keep access to hr-management/permissions so they can recover
- Shop-scoped roles (employee / shop_manager / shop_store_manager /
  shop_cashier) must be allocated to at least one active shop to open
  stock-management or analytics
- Company Store Manager sees all shops (not shop-allocation scoped); Shop
  Store Manager is limited to allocated shops — both are limited to
  store-ops modules via STORE_MANAGER_ALLOWED_KEYS
"""

from __future__ import annotations

from django.contrib import messages
from django.http import JsonResponse

from .access import HR_STAFF_ROLES, redirect_to_role_home
from .models import (
    SHOP_ASSIGNABLE_ROLES,
    EmployeeModulePermission,
    EmployeeRole,
)
from .permissions_catalog import PERMISSION_MODULE_BY_SLUG, is_valid_permission_key


REQUEST_PERM_CACHE_ATTR = "_employee_module_perm_cache"

# Shop-scoped staff must be allocated to at least one shop to open these modules.
SHOP_ALLOCATION_GATED_MODULES = frozenset({"stock-management", "analytics"})

NO_SHOP_ALLOCATION_MESSAGE = (
    "You must be allocated to at least one shop to use this module."
)

# Submodule keys exempt from the shop-allocation gate — company-wide pages
# with no shop-scoped data (the compulsory-stock-fields "Store settings"
# surface), so unallocated shop-scoped staff can still open them.
ALLOCATION_EXEMPT_KEYS = frozenset(
    {
        ("stock-management", "settings"),
    }
)

# Store managers (company + shop): only store / floor ops.
# Explicit HR rows still override.
STORE_MANAGER_ALLOWED_KEYS = frozenset(
    {
        # Item Management — company catalog.
        ("item-management", "view"),
        ("item-management", "register"),
        ("item-management", "edit"),
        ("item-management", "toggle_suspend"),
        ("item-management", "delete"),
        # Stock ops across all shops plus the company stock settings page
        # (the store manager's "Store settings" sidebar link points there).
        ("stock-management", "view"),
        ("stock-management", "in"),
        ("stock-management", "out"),
        ("stock-management", "request"),
        ("stock-management", "serials"),
        ("stock-management", "movements"),
        ("stock-management", "report"),
        ("stock-management", "print"),
        ("stock-management", "settings"),
        # Analytics — Items, Stock, Trading, and Suppliers (no overview hub).
        ("analytics", "items"),
        ("analytics", "stock"),
        ("analytics", "tradings"),
        ("analytics", "suppliers"),
        # MY-SHOP floor.
        ("my-shop", "workspace"),
        ("my-shop", "sale"),
        ("my-shop", "credit"),
        ("my-shop", "quotation"),
        ("my-shop", "trade_out"),
        ("my-shop", "trade_in"),
        ("my-shop", "gift"),
        ("my-shop", "buy_stock"),
        ("my-shop", "stock_count"),
        ("my-shop", "shelf_stock"),
        ("my-shop", "stock_requests"),
        ("my-shop", "respond_stock_request"),
        ("my-shop", "register_expense"),
        ("my-shop", "prepayments"),
        ("my-shop", "receipts"),
        ("my-shop", "return_receipt"),
        ("my-shop", "open_close"),
        ("my-shop", "print"),
        ("my-shop", "shop_settings"),
    }
)

# Home / sidebar module shortcuts for Company Store Manager (empty for now).
STORE_MANAGER_DASHBOARD_MODULES = frozenset()

# Roles sharing the store-ops allow-list as their permission default.
STORE_MANAGER_ROLES = frozenset(
    {
        EmployeeRole.COMPANY_STORE_MANAGER,
        EmployeeRole.SHOP_STORE_MANAGER,
    }
)

# Company accountant: financial oversight. Default-deny like the store
# managers — explicit HR rows still override. Sees the analytics overview
# hub plus every read-only analytics section (revenue, Cashiers, sales,
# credits, items, stock, supply, deliveries, quotations, gifts, tradings,
# clients, employees, suppliers, expenses, receipts), the stock-management
# view / movement / report pages, and the Cashiers report's ?mode=settings
# panel (company defaults for cashier settings — the accountant's
# "Accounts settings" sidebar link points there). confirm-receipts is
# allowed so the accountant lands on and works the confirm-receipts page
# — cancel/undo-confirmed still sit behind return-receipts, which stays
# denied. The other write keys stay denied — edit-balances,
# change-type/return receipts; account_pay (record payments) is allowed
# so the accountant can clear credit receipts from the receipts browse /
# client accounts. finalize-receipts is deliberately NOT in the set —
# under independent receipt confirmation only a designated confirmer's
# (cashier / IT support) check flips the real status; the accountant's
# confirm stays a cross-check tick.
ACCOUNTANT_ALLOWED_KEYS = frozenset(
    {
        ("analytics", "view"),
        ("analytics", "confirm-receipts"),
        ("analytics", "revenue"),
        ("analytics", "balances"),
        ("analytics", "sales"),
        ("analytics", "credits"),
        ("analytics", "items"),
        ("analytics", "stock"),
        ("analytics", "supply"),
        ("analytics", "deliveries"),
        ("analytics", "quotations"),
        ("analytics", "gifts"),
        ("analytics", "tradings"),
        ("analytics", "clients"),
        ("analytics", "employees"),
        ("analytics", "suppliers"),
        ("analytics", "expenses"),
        ("analytics", "receipts"),
        ("analytics", "account_pay"),
        ("stock-management", "view"),
        ("stock-management", "movements"),
        ("stock-management", "report"),
        # Customer prepayments — register + list from the accountant dashboard.
        ("my-shop", "prepayments"),
        # Cashier settings defaults on the Cashiers report (?mode=settings).
        # The same permission also opens Settings → POS by URL, but nothing
        # links there for this role (settings/home stays denied).
        ("settings", "company-pos"),
    }
)

# Roles whose confirm-receipts check also flips the real receipt status while
# independent receipt confirmation is on — the designated confirmers are the
# shop cashier and IT support: their check closes the receipt, and every
# other role's confirm only leaves a cross-check tick. (HR rows can still
# grant/deny the key per employee; SUPER_ADMIN passes every permission check
# anyway.)
FINALIZE_RECEIPT_DEFAULT_ROLES = frozenset(
    {
        EmployeeRole.SHOP_CASHIER,
        EmployeeRole.IT_SUPPORT,
    }
)


def role_default_permission(profile, module_slug: str, submodule_slug: str) -> bool:
    """Default allow/deny when no EmployeeModulePermission row exists."""
    role = getattr(profile, "role", None)
    if role == EmployeeRole.RIDER:
        # Rider dashboard is empty for now — no modules by default.
        return False
    if role in STORE_MANAGER_ROLES:
        return (module_slug, submodule_slug) in STORE_MANAGER_ALLOWED_KEYS
    if role == EmployeeRole.COMPANY_ACCOUNTANT:
        return (module_slug, submodule_slug) in ACCOUNTANT_ALLOWED_KEYS
    if (module_slug, submodule_slug) == ("analytics", "finalize-receipts"):
        return role in FINALIZE_RECEIPT_DEFAULT_ROLES
    return True


def normalize_submodule(module_slug: str, submodule_slug: str) -> str:
    """Map runtime slugs onto catalog submodule keys."""
    slug = (submodule_slug or "").strip()
    if module_slug == "analytics" and slug in {"overview", ""}:
        return "view"
    if module_slug == "stock-management" and slug in {
        "serial-movements",
        "return-clients",
        "request-audits",
        "activity-audits",
        "shop-analytics",
        "online-stock-take",
        "sale-tracking",
        "requisition",
        "requisitions",
        "requisition-doc",
        "requisition-edit",
        "manual-report",
        "usage-report",
        "share",
        "shelf-changes",
    }:
        if slug in (
            "requisition",
            "requisitions",
            "requisition-doc",
            "requisition-edit",
            "manual-report",
            "usage-report",
        ):
            # Shelf read surfaces — printable requisition doc, the daily
            # manual report and the usage report share the Current Stock
            # permission like the shelf tab itself.
            return "view"
        if slug == "shelf-changes":
            # The editable recent-changes log lives on the shelf movements
            # page's sidebar — same gate as the ledger it lists.
            return "movements"
        if slug == "share":
            # Shelf share reports — same gate as the stock report page.
            return "report"
        if slug == "request-audits":
            return "request"
        if slug == "shop-analytics":
            # Shop store analytics is a read-only report — shares the stock
            # report permission.
            return "report"
        if slug == "activity-audits":
            return "view"
        if slug == "online-stock-take":
            # Linked from Print stock; allow anyone who can print or stock-take.
            return "print"
        if slug == "sale-tracking":
            # Per-item sale deduction page lives under Stock Settings.
            return "settings"
        return "serials"
    return slug


def _cache_for(profile) -> dict:
    cache = getattr(profile, REQUEST_PERM_CACHE_ATTR, None)
    if cache is not None:
        return cache
    rows = EmployeeModulePermission.objects.filter(employee_id=profile.pk).values_list(
        "module_slug", "submodule_slug", "allowed"
    )
    cache = {
        (module_slug, submodule_slug): allowed
        for module_slug, submodule_slug, allowed in rows
    }
    setattr(profile, REQUEST_PERM_CACHE_ATTR, cache)
    return cache


def employee_may(profile, module_slug: str, submodule_slug: str) -> bool:
    """Return whether profile may perform module/submodule."""
    if profile is None:
        return False

    module_slug = (module_slug or "").strip()
    submodule_slug = normalize_submodule(module_slug, submodule_slug)

    if not module_slug or not submodule_slug:
        return False

    if getattr(profile, "role", None) == EmployeeRole.SUPER_ADMIN:
        return True

    # Never lock HR staff out of the permissions matrix itself.
    if (
        getattr(profile, "role", None) in HR_STAFF_ROLES
        and module_slug == "hr-management"
        and submodule_slug == "permissions"
    ):
        return True

    if not is_valid_permission_key(module_slug, submodule_slug):
        # Unknown keys are not gated by this matrix.
        return True

    from shops.services import company_pos_permission_visible

    if not company_pos_permission_visible(module_slug, submodule_slug):
        return False

    cache = _cache_for(profile)
    key = (module_slug, submodule_slug)
    if key in cache:
        return cache[key]
    return role_default_permission(profile, module_slug, submodule_slug)


def profile_has_shop_allocation(profile) -> bool:
    """Company-wide roles always pass; shop-scoped roles need allocated shops."""
    if profile is None:
        return False
    if getattr(profile, "role", None) == EmployeeRole.SUPER_ADMIN:
        return True
    if getattr(profile, "role", None) not in SHOP_ASSIGNABLE_ROLES:
        return True
    from items.services import actionable_shops_for_profile

    return bool(actionable_shops_for_profile(profile))


def employee_may_unrestricted(profile, module_slug: str, submodule_slug: str) -> bool:
    """
    Like employee_may but ignores company_pos_permission_visible (POS toggles).

    Used by surfaces explicitly exempt from the company/shop POS switches —
    e.g. the cashier dashboard Sell popup, which always offers sale / credit /
    quotation regardless of the floor toggles. Explicit HR matrix rows and
    role defaults still apply.
    """
    if profile is None:
        return False

    module_slug = (module_slug or "").strip()
    submodule_slug = normalize_submodule(module_slug, submodule_slug)

    if not module_slug or not submodule_slug:
        return False

    if getattr(profile, "role", None) == EmployeeRole.SUPER_ADMIN:
        return True

    if (
        getattr(profile, "role", None) in HR_STAFF_ROLES
        and module_slug == "hr-management"
        and submodule_slug == "permissions"
    ):
        return True

    if not is_valid_permission_key(module_slug, submodule_slug):
        return True

    cache = _cache_for(profile)
    key = (module_slug, submodule_slug)
    if key in cache:
        return cache[key]
    return role_default_permission(profile, module_slug, submodule_slug)


def employee_may_any(profile, module_slug: str) -> bool:
    """True if the employee may use at least one submodule in the module."""
    module = PERMISSION_MODULE_BY_SLUG.get(module_slug)
    if module is None:
        return True
    if getattr(profile, "role", None) == EmployeeRole.SUPER_ADMIN:
        return True
    if not any(
        employee_may(profile, module_slug, submodule["slug"])
        for submodule in module["submodules"]
    ):
        return False
    if (
        module_slug in SHOP_ALLOCATION_GATED_MODULES
        and not profile_has_shop_allocation(profile)
    ):
        return False
    return True


def module_capabilities(profile, module_slug: str) -> dict[str, bool]:
    """Map submodule slug → allowed for one module."""
    module = PERMISSION_MODULE_BY_SLUG.get(module_slug)
    if module is None:
        return {}
    return {
        submodule["slug"]: employee_may(profile, module_slug, submodule["slug"])
        for submodule in module["submodules"]
    }


def permission_denied_response(
    request,
    profile,
    *,
    message: str | None = None,
    as_json: bool = False,
):
    text = message or "You do not have permission to perform this action."
    if as_json:
        return JsonResponse({"ok": False, "error": text, "code": "unauthorized"}, status=403)
    messages.error(request, text, extra_tags="unauthorized")
    if profile is not None:
        return redirect_to_role_home(profile)
    from django.shortcuts import redirect

    return redirect("employees:login")


def require_shop_allocation(
    request,
    profile,
    *,
    as_json: bool = False,
    message: str | None = None,
):
    """Deny when a shop-scoped employee has no allocated shops."""
    if profile_has_shop_allocation(profile):
        return None
    return permission_denied_response(
        request,
        profile,
        message=message or NO_SHOP_ALLOCATION_MESSAGE,
        as_json=as_json,
    )


def require_module_permission(
    request,
    profile,
    module_slug: str,
    submodule_slug: str,
    *,
    as_json: bool = False,
    message: str | None = None,
):
    """Return a deny response when not allowed; otherwise None."""
    if not employee_may(profile, module_slug, submodule_slug):
        label = f"{module_slug}/{normalize_submodule(module_slug, submodule_slug)}"
        return permission_denied_response(
            request,
            profile,
            message=message or f"You do not have permission for {label}.",
            as_json=as_json,
        )
    if (
        module_slug in SHOP_ALLOCATION_GATED_MODULES
        and (module_slug, normalize_submodule(module_slug, submodule_slug))
        not in ALLOCATION_EXEMPT_KEYS
    ):
        denied = require_shop_allocation(request, profile, as_json=as_json)
        if denied is not None:
            return denied
    return None


def module_entry_allowed(request, profile, module_slug: str) -> bool:
    """Module-level gate for the workspace dispatch view.

    Same as employee_may_any, except allocation-exempt modes keep working for
    shop-scoped staff with no allocated shop — checked against the request's
    ?mode so only the exempt page itself opens.
    """
    if employee_may_any(profile, module_slug):
        return True
    mode = (
        request.GET.get("mode") or request.POST.get("mode") or ""
    ).strip().lower()
    key = (module_slug, normalize_submodule(module_slug, mode))
    return key in ALLOCATION_EXEMPT_KEYS and employee_may(profile, *key)


def ensure_employee_may(profile, module_slug: str, submodule_slug: str, *, message=None):
    """Raise ValidationError when profile may not perform the capability."""
    from django.core.exceptions import ValidationError

    if not employee_may(profile, module_slug, submodule_slug):
        label = f"{module_slug}/{normalize_submodule(module_slug, submodule_slug)}"
        raise ValidationError(message or f"You do not have permission for {label}.")
    if (
        module_slug in SHOP_ALLOCATION_GATED_MODULES
        and (module_slug, normalize_submodule(module_slug, submodule_slug))
        not in ALLOCATION_EXEMPT_KEYS
        and not profile_has_shop_allocation(profile)
    ):
        raise ValidationError(message or NO_SHOP_ALLOCATION_MESSAGE)


def my_shop_capabilities(profile) -> dict[str, bool]:
    """Capability map for MY-SHOP UI (staff-code authorisation)."""
    return module_capabilities(profile, "my-shop")
