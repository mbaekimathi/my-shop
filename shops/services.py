import base64
import io
import re
from decimal import Decimal, InvalidOperation
from django.contrib.auth.hashers import check_password, make_password
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import DatabaseError, transaction
from django.utils import timezone

from employees.countries import COUNTRY_DIAL_CODES

from .models import (
    CompanyCommunicationsSettings,
    CompanyDarajaSettings,
    StkProvider,
    CompanyDeveloperPaymentSettings,
    CompanyPosSettings,
    CompanyProfile,
    CompanyStockSettings,
    CompanyWorkingHoursSettings,
    DarajaEnvironment,
    DeveloperPaymentCadence,
    DeveloperPaymentPopupLocation,
    WORKING_DAY_FIELDS,
    ShopPosSettings,
    ShopWorkingHoursSettings,
    Expense,
    ExpenseCategory,
    ExpensePaymentStatus,
    ExpenseSupplier,
    Shop,
    ShopDelivery,
    ShopDeliveryStatus,
    ShopPaymentMethod,
    ShopReceiptKind,
    ShopReceiptStatus,
    SmsProvider,
    CHANNEL_LABELS,
    PAYMENT_METHOD_TOGGLES,
    SALE_PAYMENT_METHODS,
    payment_method_channels,
    payment_method_for_channels,
)

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
PHONE_RE = re.compile(r"^[\d+\-\s()]{7,40}$")
RECEIPT_NO_RETURN_NOTICE = "Goods once bought cannot be returned"
LOGIN_CODE_RE = re.compile(r"^\d{6}$")
MIN_PASSWORD_LENGTH = 6
DEFAULT_COMPANY_NAME = "MY-SHOP"
COMPANY_DISPLAY_NAME_CACHE_KEY = "shops:company-display-name"
COMPANY_DISPLAY_NAME_CACHE_TIMEOUT = 60 * 5
COMPANY_THEME_CACHE_KEY = "shops:company-theme"
COMPANY_THEME_CACHE_TIMEOUT = 60 * 5
_SHOP_LOGIN_DUMMY_HASH = None


def _shop_login_dummy_hash() -> str:
    """Stable dummy hash so missing-shop checks cost about the same as a real miss."""
    global _SHOP_LOGIN_DUMMY_HASH
    if _SHOP_LOGIN_DUMMY_HASH is None:
        _SHOP_LOGIN_DUMMY_HASH = make_password("shop-portal-dummy-not-a-real-secret")
    return _SHOP_LOGIN_DUMMY_HASH

POS_SETTING_FIELDS = {
    "enable_sale",
    "enable_credit",
    "enable_quotation",
    "enable_trade_out",
    "enable_trade_in",
    "enable_gift",
    "enable_cash",
    "enable_mpesa",
    "enable_card",
    "enable_till",
    "enable_cash_mpesa",
    "enable_cash_card",
    "enable_cash_till",
    "enable_mpesa_card",
    "enable_mpesa_till",
    "enable_card_till",
    "enable_cash_mpesa_card",
    "enable_cash_mpesa_till",
    "enable_cash_card_till",
    "enable_mpesa_card_till",
    "enable_cash_mpesa_card_till",
    "enable_discount",
    "enable_stock_tracking",
    "enable_shelf_mode",
    "block_negative_stock",
    "enable_combo_items",
    "enable_open_close",
    "require_clock_in",
    "enable_passwordless_shop_switch",
    "enable_employee_session_timeout",
    "enable_shop_session_timeout",
    "enable_client_data",
    "require_client_phone",
    "require_client_name",
    "enable_cart_confirm_receipt",
    "enable_cart_delivery",
    "enable_cart_payment_options",
    "enable_tax",
    "enable_sidebar_open_close",
    "enable_sidebar_trade",
    "enable_sidebar_buy_stock",
    "enable_sidebar_stock_transfers",
    "enable_sidebar_stock_count",
    "enable_sidebar_shelf_stock",
    "enable_sidebar_expense",
    "enable_sidebar_printer",
    "enable_sidebar_receipts",
    "enable_sidebar_website",
    "compulsory_print_on_sale",
    "enable_print_bluetooth",
    "enable_print_usb",
    "enable_print_wifi",
    "print_customer_receipt",
    "print_staff_receipt",
    "print_cashier_receipt",
    "enable_receipt_payment_methods",
    "show_client_phone_on_receipt",
    "show_return_notice_on_receipt",
    "require_mpesa_reference_on_confirm",
    "enable_independent_receipt_confirmation",
    "enable_direct_receipt_confirm",
    "show_maintainer_on_receipt",
    "enable_analytics_time_filter",
}

# Shop override sections (POS page vs Receipt page).
SHOP_POS_FIELD_NAMES = frozenset(
    {
        "enable_sale",
        "enable_credit",
        "enable_quotation",
        "enable_trade_out",
    "enable_trade_in",
        "enable_gift",
        "enable_cash",
        "enable_mpesa",
        "enable_card",
        "enable_till",
        "enable_cash_mpesa",
        "enable_cash_card",
        "enable_cash_till",
        "enable_mpesa_card",
        "enable_mpesa_till",
        "enable_card_till",
        "enable_cash_mpesa_card",
        "enable_cash_mpesa_till",
        "enable_cash_card_till",
        "enable_mpesa_card_till",
        "enable_cash_mpesa_card_till",
        "enable_discount",
        "enable_open_close",
        "enable_client_data",
        "require_client_phone",
        "require_client_name",
        "enable_cart_confirm_receipt",
        "enable_cart_delivery",
        "enable_cart_payment_options",
        "enable_tax",
        "tax_percent",
        "delivery_amount",
        "enable_sidebar_open_close",
        "enable_sidebar_trade",
        "enable_sidebar_buy_stock",
        "enable_sidebar_stock_transfers",
        "enable_sidebar_stock_count",
        "enable_sidebar_shelf_stock",
        "enable_sidebar_expense",
        "enable_sidebar_printer",
        "enable_sidebar_receipts",
        "enable_sidebar_website",
    }
)
SHOP_RECEIPT_FIELD_NAMES = frozenset(
    {
        "compulsory_print_on_sale",
        "enable_print_bluetooth",
        "enable_print_usb",
        "enable_print_wifi",
        "print_customer_receipt",
        "print_staff_receipt",
        "print_cashier_receipt",
        "enable_receipt_payment_methods",
        "show_client_phone_on_receipt",
        "show_return_notice_on_receipt",
        "require_mpesa_reference_on_confirm",
        "return_notice_text",
        "receipt_paper_width",
        "receipt_format_sale",
        "receipt_format_credit",
        "receipt_format_quotation",
        "receipt_format_trade_out",
        "receipt_format_trade_in",
        "receipt_format_gift",
        "mpesa_collection_type",
        "mpesa_business_number",
        "mpesa_account_number",
        "mpesa_till_number",
        "mpesa_phone_number",
        "receipt_font_size",
        "receipt_font_weight",
        "enable_receipt_qr",
        "receipt_qr_content",
        "receipt_qr_website",
        "show_maintainer_on_receipt",
        "maintainer_phone",
    }
)

# Staff copies print smaller than the other copies (scale applied on top of the
# configured receipt font).
STAFF_RECEIPT_FONT_SCALE = 0.8

RECEIPT_PRINT_COPY_ROLES = (
    {
        "role": "customer",
        "field": "print_customer_receipt",
        "label": "Customer",
        "banner": "CUSTOMER RECEIPT",
        "default": True,
        "footer": "",
        "include_payment_details": True,
        "include_qr": True,
        "qty_only": False,
        "font_scale": 1,
    },
    {
        "role": "staff",
        "field": "print_staff_receipt",
        "label": "Staff",
        "banner": "STAFF RECEIPT",
        "default": False,
        "footer": "Staff copy · Shop floor record",
        "include_payment_details": False,
        "include_qr": False,
        "qty_only": True,
        "font_scale": STAFF_RECEIPT_FONT_SCALE,
    },
    {
        "role": "cashier",
        "field": "print_cashier_receipt",
        "label": "Cashier",
        "banner": "CASHIER RECEIPT",
        "default": False,
        "footer": "Cashier copy · Till record",
        "include_payment_details": True,
        "include_qr": True,
        "qty_only": False,
        "font_scale": 1,
    },
)
SHOP_POS_COPY_FIELDS = tuple(SHOP_POS_FIELD_NAMES | SHOP_RECEIPT_FIELD_NAMES)

PRINT_CHANNELS = ("bluetooth", "usb", "wifi")
RECEIPT_PAPER_WIDTHS = ("80", "58")
RECEIPT_FONT_SIZES = ("small", "medium", "large", "xlarge")
RECEIPT_FONT_WEIGHTS = ("regular", "medium", "bold", "extrabold")
RECEIPT_FONT_SIZE_PX = {
    "small": {"80": "10px", "58": "8.5px"},
    "medium": {"80": "11.5px", "58": "9.5px"},
    "large": {"80": "13px", "58": "11px"},
    "xlarge": {"80": "14.5px", "58": "12px"},
}
RECEIPT_FONT_WEIGHT_CSS = {
    "regular": "400",
    "medium": "600",
    "bold": "700",
    "extrabold": "800",
}
RECEIPT_FORMAT_FIELDS = {
    "sale": "receipt_format_sale",
    "credit": "receipt_format_credit",
    "quotation": "receipt_format_quotation",
    "trade_out": "receipt_format_trade_out",
    "trade_in": "receipt_format_trade_in",
    "gift": "receipt_format_gift",
}
RECEIPT_FORMAT_DEFAULTS = {
    "sale": "S",
    "credit": "C",
    "quotation": "Q",
    "trade_out": "T",
    "trade_in": "TI",
    "gift": "GF",
}
DOC_NUMBER_PREFIX = {
    "stock_in": "I",
    "stock_out": "O",
    "delivery": "D",
    "goods_received": "G",
    "expense": "E",
    "shelf_movement": "ST",
    "shelf_requisition": "REQ",
    "item_requisition": "IREQ",
    "store_movement": "R",
    "prepayment": "A",
}
RECEIPT_FORMAT_RE = re.compile(r"^[A-Za-z0-9]{1,8}$")
RECEIPT_QR_CONTENTS = ("website", "receipt_details")
WEBSITE_URL_RE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)

POS_SETTINGS_CACHE_KEY = "company_pos_settings:v4"
SHOP_POS_SETTINGS_CACHE_KEY = "shop_pos_settings:v3:{shop_id}"
POS_SETTINGS_CACHE_TTL = 300
WORKING_HOURS_SETTINGS_CACHE_KEY = "company_working_hours:v1"
SHOP_WORKING_HOURS_CACHE_KEY = "shop_working_hours:v1"
DARAJA_SETTINGS_CACHE_KEY = "company_daraja_settings:v2"
COMMUNICATIONS_SETTINGS_CACHE_KEY = "company_communications_settings:v1"
RECEIPT_QR_PREVIEW_CACHE_KEY = "receipt_qr_preview:v1"
RECEIPT_QR_PREVIEW_CACHE_TTL = 300
ITEM_ACTIVE_COUNT_CACHE_KEY = "items:active_count:v1"
ITEM_ACTIVE_COUNT_CACHE_TTL = 60

COMMUNICATIONS_TOGGLE_FIELDS = {
    "enable_whatsapp",
    "enable_message",
    "enable_sms",
    "enable_automations",
    "enable_bulk_send",
    "auto_sale_receipt",
    "auto_quotation",
    "auto_payment_reminder",
    "auto_credit_due",
    "auto_delivery_on_way",
    "auto_delivery_complete",
    "auto_shop_website",
    "auto_stock_supplier",
    "auto_expense_supplier",
    "auto_item_catalogue",
}
DARAJA_OAUTH_URLS = {
    DarajaEnvironment.SANDBOX: (
        "https://sandbox.safaricom.co.ke/oauth/v1/generate"
        "?grant_type=client_credentials"
    ),
    DarajaEnvironment.PRODUCTION: (
        "https://api.safaricom.co.ke/oauth/v1/generate"
        "?grant_type=client_credentials"
    ),
}


def _invalidate_pos_settings_cache(*, shop_id: int | None = None) -> None:
    cache.delete(POS_SETTINGS_CACHE_KEY)
    cache.delete(RECEIPT_QR_PREVIEW_CACHE_KEY)
    if shop_id is not None:
        cache.delete(SHOP_POS_SETTINGS_CACHE_KEY.format(shop_id=shop_id))


def _daraja_settings_cache_key(profile: str | None = None) -> str:
    from shops.deploy_profile import current_daraja_deploy_profile

    p = profile or current_daraja_deploy_profile()
    return f"{DARAJA_SETTINGS_CACHE_KEY}:{p}"


def _invalidate_daraja_settings_cache(*, profile: str | None = None) -> None:
    from shops.models import DarajaDeployProfile

    if profile:
        cache.delete(_daraja_settings_cache_key(profile))
        return
    for p in DarajaDeployProfile:
        cache.delete(_daraja_settings_cache_key(p.value))


def get_daraja_settings_db() -> CompanyDarajaSettings:
    from shops.deploy_profile import current_daraja_deploy_profile

    profile = current_daraja_deploy_profile()
    cache_key = _daraja_settings_cache_key(profile)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    settings_row, _ = CompanyDarajaSettings.objects.get_or_create(
        deploy_profile=profile,
        defaults={"deploy_profile": profile},
    )
    cache.set(cache_key, settings_row, POS_SETTINGS_CACHE_TTL)
    return settings_row


def get_daraja_settings() -> CompanyDarajaSettings:
    from shops.deploy_profile import apply_hosted_env_overlays

    return apply_hosted_env_overlays(get_daraja_settings_db())


def _invalidate_communications_settings_cache() -> None:
    cache.delete(COMMUNICATIONS_SETTINGS_CACHE_KEY)


def get_company_pos_settings() -> CompanyPosSettings:
    # Cached with short TTL; writers call _invalidate_pos_settings_cache().
    # LocMemCache is per-process on cPanel, so toggles may lag a few seconds
    # across workers — acceptable vs repeated get_or_create on every permission
    # check / floor render.
    cached = cache.get(POS_SETTINGS_CACHE_KEY)
    if cached is not None:
        return cached
    settings_row, _ = CompanyPosSettings.objects.get_or_create(pk=1)
    cache.set(POS_SETTINGS_CACHE_KEY, settings_row, POS_SETTINGS_CACHE_TTL)
    return settings_row


def _shop_pos_defaults_from_company(company: CompanyPosSettings | None = None) -> dict:
    company = company or get_company_pos_settings()
    return {name: getattr(company, name) for name in SHOP_POS_COPY_FIELDS}


_SHOP_POS_UNSET = object()


def _shop_pos_settings_row(shop: Shop) -> ShopPosSettings | None:
    """Cached no-create read of the shop override row (None = no row yet).

    Floor/analytics pages call this several times per request through
    get_shop_pos_settings / get_effective_pos_settings / shop_stock_mode_flags
    — the cache key is already cleared by every writer via
    _invalidate_pos_settings_cache(shop_id=...).
    """
    cache_key = SHOP_POS_SETTINGS_CACHE_KEY.format(shop_id=shop.pk)
    cached = cache.get(cache_key, _SHOP_POS_UNSET)
    if cached is not _SHOP_POS_UNSET:
        return cached
    row = ShopPosSettings.objects.filter(shop_id=shop.pk).first()
    cache.set(cache_key, row, POS_SETTINGS_CACHE_TTL)
    return row


def get_shop_pos_settings(shop: Shop) -> ShopPosSettings:
    """Return (and lazily create) the shop override row, seeded from company defaults."""
    existing = _shop_pos_settings_row(shop)
    if existing is not None:
        return existing
    defaults = _shop_pos_defaults_from_company()
    settings_row, _ = ShopPosSettings.objects.get_or_create(shop=shop, defaults=defaults)
    cache.set(
        SHOP_POS_SETTINGS_CACHE_KEY.format(shop_id=shop.pk),
        settings_row,
        POS_SETTINGS_CACHE_TTL,
    )
    return settings_row


def get_effective_pos_settings(shop: Shop | None = None) -> CompanyPosSettings:
    """
    Company POS/receipt settings with optional per-shop overrides applied.

    A shop column applies only while the shop's section override is on AND the
    field is listed in the shop's custom_*_fields set — every other field
    keeps following the company value. Returns a CompanyPosSettings instance;
    when shop overrides are active the returned row is an unsaved merge —
    callers must not persist it.
    """
    company = get_company_pos_settings()
    if shop is None:
        return company
    shop_row = _shop_pos_settings_row(shop)
    if shop_row is None or (
        not shop_row.override_pos and not shop_row.override_receipt
    ):
        return company

    custom = set()
    if shop_row.override_pos:
        custom.update(shop_row.custom_pos_fields or [])
    if shop_row.override_receipt:
        custom.update(shop_row.custom_receipt_fields or [])

    values = {}
    for field in company._meta.concrete_fields:
        name = field.attname if field.attname else field.name
        if name in ("id", "pk"):
            continue
        values[name] = getattr(shop_row if name in custom else company, name)
    merged = CompanyPosSettings(**values)
    merged.pk = company.pk
    merged._is_effective_merge = True  # noqa: SLF001 — marker for callers
    return merged


SHOP_OVERRIDE_FLAGS = {
    "pos": "override_pos",
    "receipt": "override_receipt",
    "messages": "override_messages",
}
SHOP_CUSTOM_FIELD_LISTS = {
    "pos": "custom_pos_fields",
    "receipt": "custom_receipt_fields",
}


def _sync_shop_custom_fields(row: ShopPosSettings, *names: str) -> list[str]:
    """Reconcile the shop's custom field lists after a write.

    A field counts as custom while its shop value differs from the company
    value. Fields written back to the company value re-inherit it, which is
    how a shop returns a single setting to the company default.
    """
    company = get_company_pos_settings()
    changed = []
    for name in names:
        if name in SHOP_POS_FIELD_NAMES:
            attr = "custom_pos_fields"
        elif name in SHOP_RECEIPT_FIELD_NAMES:
            attr = "custom_receipt_fields"
        else:
            continue
        current = set(getattr(row, attr) or [])
        differs = getattr(row, name, None) != getattr(company, name, None)
        if differs and name not in current:
            current.add(name)
        elif not differs and name in current:
            current.discard(name)
        else:
            continue
        setattr(row, attr, sorted(current))
        if attr not in changed:
            changed.append(attr)
    return changed


def set_shop_pos_override(*, shop: Shop, section: str, enabled: bool) -> ShopPosSettings:
    """Enable or disable a shop settings override.

    Turning a section off returns it fully to company defaults (the shop's
    custom field list for that section is cleared). Turning it on only allows
    editing — fields keep following the company until the shop changes them.
    """
    section_key = (section or "").strip().lower()
    flag = SHOP_OVERRIDE_FLAGS.get(section_key)
    if flag is None:
        raise ValidationError("Unknown shop settings section.")
    row = get_shop_pos_settings(shop)
    turning_on = bool(enabled) and not getattr(row, flag)
    setattr(row, flag, bool(enabled))
    update_fields = [flag, "updated_at"]
    custom_attr = SHOP_CUSTOM_FIELD_LISTS.get(section_key)
    if not enabled and custom_attr and getattr(row, custom_attr):
        setattr(row, custom_attr, [])
        update_fields.append(custom_attr)
    row.save(update_fields=update_fields)
    if turning_on and section_key == "messages":
        from communications.automations import seed_shop_triggered_messages

        seed_shop_triggered_messages(shop)
    _invalidate_pos_settings_cache(shop_id=shop.pk)
    return row


STOCK_MODE_FIELDS = {
    "stock_mode_items": (True, False),
    "stock_mode_shelf": (False, True),
    "stock_mode_both": (True, True),
}


def stock_mode_of(pos) -> str:
    """Which single stock-mode toggle is on: items, shelf, or both."""
    items = bool(getattr(pos, "enable_stock_tracking", True))
    shelf = bool(getattr(pos, "enable_shelf_mode", False))
    if items and shelf:
        return "stock_mode_both"
    if shelf:
        return "stock_mode_shelf"
    if items:
        return "stock_mode_items"
    return ""


def shop_stock_mode_flags(shop, *, pos=None) -> tuple[bool, bool]:
    """(item stock on, shelf stock on) for a shop's stock transaction lists.

    A stock type counts as enabled only while it is on in the company
    settings AND on the shop's own settings row — the shop flags count only
    while the shop runs custom POS settings (``override_pos``); shops on
    company defaults follow the company mode.
    """
    pos = pos if pos is not None else get_effective_pos_settings(shop)
    items_on = bool(getattr(pos, "enable_stock_tracking", True))
    shelf_on = bool(getattr(pos, "enable_shelf_mode", False))
    shop_row = _shop_pos_settings_row(shop)
    if shop_row is not None and shop_row.override_pos:
        items_on = items_on and bool(shop_row.enable_stock_tracking)
        shelf_on = shelf_on and bool(shop_row.enable_shelf_mode)
    return items_on, shelf_on


def pos_toggle_enabled(pos, field: str) -> bool:
    if field in STOCK_MODE_FIELDS:
        return stock_mode_of(pos) == field
    return bool(getattr(pos, field))


def _apply_stock_mode(row, field: str, enabled: bool) -> list[str]:
    """Turning one stock mode on switches the others off; one must stay on."""
    if not enabled:
        if stock_mode_of(row) == field:
            raise ValidationError(
                "One stock mode must stay on. Turn on another mode instead."
            )
        return []
    row.enable_stock_tracking, row.enable_shelf_mode = STOCK_MODE_FIELDS[field]
    return ["enable_stock_tracking", "enable_shelf_mode"]


def _require_shop_override_for_field(shop_row: ShopPosSettings, field: str) -> None:
    if field in SHOP_POS_FIELD_NAMES:
        if not shop_row.override_pos:
            raise ValidationError(
                "Turn on custom shop POS settings before changing this value."
            )
        return
    if field in SHOP_RECEIPT_FIELD_NAMES:
        if not shop_row.override_receipt:
            raise ValidationError(
                "Turn on custom shop receipt settings before changing this value."
            )
        return
    raise ValidationError("Unknown shop setting.")


def set_shop_pos_setting(*, shop: Shop, field: str, enabled: bool) -> ShopPosSettings:
    if field in STOCK_MODE_FIELDS or field in (
        "enable_stock_tracking",
        "enable_shelf_mode",
        "block_negative_stock",
    ):
        # Stock mode is a company-wide decision — every shop uses the same one.
        raise ValidationError(
            "Stock mode is set in Company POS settings and applies to all shops."
        )
    if field not in POS_SETTING_FIELDS:
        raise ValidationError("Unknown POS setting.")
    row = get_shop_pos_settings(shop)
    _require_shop_override_for_field(row, field)
    setattr(row, field, bool(enabled))
    custom_attrs = _sync_shop_custom_fields(row, field)
    row.save(update_fields=[field, *custom_attrs, "updated_at"])
    _invalidate_pos_settings_cache(shop_id=shop.pk)
    return row


def set_shop_tax_percent(*, shop: Shop, percent) -> ShopPosSettings:
    try:
        rate = Decimal(str(percent).strip())
    except (InvalidOperation, AttributeError, TypeError, ValueError) as exc:
        raise ValidationError("Enter a valid tax percentage.") from exc
    if rate < 0 or rate > Decimal("100"):
        raise ValidationError("Tax percentage must be between 0 and 100.")
    row = get_shop_pos_settings(shop)
    if not row.override_pos:
        raise ValidationError(
            "Turn on custom shop POS settings before changing tax percentage."
        )
    row.tax_percent = rate.quantize(Decimal("0.01"))
    custom_attrs = _sync_shop_custom_fields(row, "tax_percent")
    row.save(update_fields=["tax_percent", *custom_attrs, "updated_at"])
    _invalidate_pos_settings_cache(shop_id=shop.pk)
    return row


def set_shop_delivery_amount(*, shop: Shop, amount) -> ShopPosSettings:
    try:
        fee = Decimal(str(amount).strip() or "0")
    except (InvalidOperation, AttributeError, TypeError, ValueError) as exc:
        raise ValidationError("Enter a valid delivery amount.") from exc
    if fee < 0:
        raise ValidationError("Delivery amount cannot be negative.")
    row = get_shop_pos_settings(shop)
    if not row.override_pos:
        raise ValidationError(
            "Turn on custom shop POS settings before changing delivery amount."
        )
    row.delivery_amount = fee.quantize(Decimal("0.01"))
    custom_attrs = _sync_shop_custom_fields(row, "delivery_amount")
    row.save(update_fields=["delivery_amount", *custom_attrs, "updated_at"])
    _invalidate_pos_settings_cache(shop_id=shop.pk)
    return row


def set_shop_receipt_paper_width(*, shop: Shop, width: str) -> ShopPosSettings:
    value = (width or "").strip()
    if value not in RECEIPT_PAPER_WIDTHS:
        raise ValidationError("Choose 80 mm or 58 mm receipt paper.")
    row = get_shop_pos_settings(shop)
    if not row.override_receipt:
        raise ValidationError(
            "Turn on custom shop receipt settings before changing paper size."
        )
    row.receipt_paper_width = value
    custom_attrs = _sync_shop_custom_fields(row, "receipt_paper_width")
    row.save(
        update_fields=["receipt_paper_width", *custom_attrs, "updated_at"]
    )
    _invalidate_pos_settings_cache(shop_id=shop.pk)
    return row


def set_shop_receipt_font_style(*, shop: Shop, size: str, weight: str) -> ShopPosSettings:
    size_value = (size or "").strip().lower()
    weight_value = (weight or "").strip().lower()
    if size_value not in RECEIPT_FONT_SIZES:
        raise ValidationError("Choose a valid receipt font size.")
    if weight_value not in RECEIPT_FONT_WEIGHTS:
        raise ValidationError("Choose a valid receipt font boldness.")
    row = get_shop_pos_settings(shop)
    if not row.override_receipt:
        raise ValidationError(
            "Turn on custom shop receipt settings before changing font style."
        )
    row.receipt_font_size = size_value
    row.receipt_font_weight = weight_value
    custom_attrs = _sync_shop_custom_fields(
        row, "receipt_font_size", "receipt_font_weight"
    )
    row.save(
        update_fields=[
            "receipt_font_size",
            "receipt_font_weight",
            *custom_attrs,
            "updated_at",
        ]
    )
    _invalidate_pos_settings_cache(shop_id=shop.pk)
    return row


def set_shop_receipt_number_formats(
    *,
    shop: Shop,
    sale: str | None = None,
    credit: str | None = None,
    quotation: str | None = None,
    trade_out: str | None = None,
    trade_in: str | None = None,
    gift: str | None = None,
) -> ShopPosSettings:
    row = get_shop_pos_settings(shop)
    if not row.override_receipt:
        raise ValidationError(
            "Turn on custom shop receipt settings before changing number formats."
        )
    updates = []
    if sale is not None:
        row.receipt_format_sale = _clean_receipt_format(sale, label="Sale")
        updates.append("receipt_format_sale")
    if credit is not None:
        row.receipt_format_credit = _clean_receipt_format(credit, label="Credit")
        updates.append("receipt_format_credit")
    if quotation is not None:
        row.receipt_format_quotation = _clean_receipt_format(
            quotation, label="Quotation"
        )
        updates.append("receipt_format_quotation")
    if trade_out is not None:
        row.receipt_format_trade_out = _clean_receipt_format(
            trade_out, label="Trade out"
        )
        updates.append("receipt_format_trade_out")
    if trade_in is not None:
        row.receipt_format_trade_in = _clean_receipt_format(
            trade_in, label="Trade in"
        )
        updates.append("receipt_format_trade_in")
    if gift is not None:
        row.receipt_format_gift = _clean_receipt_format(gift, label="Gift")
        updates.append("receipt_format_gift")
    if not updates:
        raise ValidationError("No receipt formats to update.")
    custom_attrs = _sync_shop_custom_fields(row, *updates)
    row.save(update_fields=[*updates, *custom_attrs, "updated_at"])
    _invalidate_pos_settings_cache(shop_id=shop.pk)
    return row


def set_shop_mpesa_payment_details(
    *,
    shop: Shop,
    collection_type: str,
    business_number: str = "",
    account_number: str = "",
    till_number: str = "",
    phone_number: str = "",
) -> ShopPosSettings:
    row = get_shop_pos_settings(shop)
    if not row.override_receipt:
        raise ValidationError(
            "Turn on custom shop receipt settings before changing payment details."
        )
    cleaned = _clean_mpesa_payment_payload(
        collection_type=collection_type,
        business_number=business_number,
        account_number=account_number,
        till_number=till_number,
        phone_number=phone_number,
    )
    for field, value in cleaned.items():
        setattr(row, field, value)
    custom_attrs = _sync_shop_custom_fields(row, *cleaned.keys())
    row.save(
        update_fields=[
            "mpesa_collection_type",
            "mpesa_business_number",
            "mpesa_account_number",
            "mpesa_till_number",
            "mpesa_phone_number",
            *custom_attrs,
            "updated_at",
        ]
    )
    _invalidate_pos_settings_cache(shop_id=shop.pk)
    return row


def receipt_phone_for_shop(shop: Shop | None = None) -> str:
    """Phone printed on shop receipts: shop override, else company phone."""
    if shop is not None:
        shop_phone = (getattr(shop, "receipt_phone_number", None) or "").strip()
        if shop_phone:
            return shop_phone
    company = get_company_profile()
    return (company.phone_number or "").strip()


def set_shop_receipt_phone(*, shop: Shop, phone_number: str = "") -> Shop:
    """Set optional receipt contact phone for a shop (blank → company phone)."""
    raw = (phone_number or "").strip()
    if raw and not PHONE_RE.match(raw):
        raise ValidationError("Enter a valid shop phone number.")
    # Prefer a full Kenyan display form when the number is recognizable.
    if raw:
        formatted = format_kenya_phone(raw)
        if formatted and PHONE_RE.match(formatted):
            raw = formatted
    shop.receipt_phone_number = raw
    shop.save(update_fields=["receipt_phone_number", "updated_at"])
    return shop


def set_shop_receipt_qr_settings(
    *,
    shop: Shop,
    enabled: bool,
    content: str = "website",
    website: str = "",
) -> ShopPosSettings:
    row = get_shop_pos_settings(shop)
    if not row.override_receipt:
        raise ValidationError(
            "Turn on custom shop receipt settings before changing QR settings."
        )
    content_value = (content or "").strip().lower() or "website"
    if content_value not in RECEIPT_QR_CONTENTS:
        raise ValidationError("Choose company website or receipt details for the QR code.")

    website_value = (row.receipt_qr_website or "").strip()
    if enabled and content_value == "website":
        website_value = _normalize_website_url(website)
        if not website_value:
            raise ValidationError("Enter the company website URL for the QR code.")
    elif (website or "").strip():
        website_value = _normalize_website_url(website)

    row.enable_receipt_qr = bool(enabled)
    row.receipt_qr_content = content_value
    row.receipt_qr_website = website_value
    custom_attrs = _sync_shop_custom_fields(
        row,
        "enable_receipt_qr",
        "receipt_qr_content",
        "receipt_qr_website",
    )
    row.save(
        update_fields=[
            "enable_receipt_qr",
            "receipt_qr_content",
            "receipt_qr_website",
            *custom_attrs,
            "updated_at",
        ]
    )
    _invalidate_pos_settings_cache(shop_id=shop.pk)
    return row


def set_shop_return_notice_text(*, shop: Shop, text: str = "") -> ShopPosSettings:
    raw = (text or "").strip()[:200]
    if not raw:
        raise ValidationError("Enter the return-policy text to print on receipts.")
    row = get_shop_pos_settings(shop)
    if not row.override_receipt:
        raise ValidationError(
            "Turn on custom shop receipt settings before changing the return policy text."
        )
    row.return_notice_text = raw
    custom_attrs = _sync_shop_custom_fields(row, "return_notice_text")
    row.save(
        update_fields=["return_notice_text", *custom_attrs, "updated_at"]
    )
    _invalidate_pos_settings_cache(shop_id=shop.pk)
    return row


def set_shop_maintainer_phone(
    *, shop: Shop, phone_number: str = ""
) -> ShopPosSettings:
    raw = (phone_number or "").strip()
    if raw and not PHONE_RE.match(raw):
        raise ValidationError("Enter a valid maintainer phone number.")
    row = get_shop_pos_settings(shop)
    if not row.override_receipt:
        raise ValidationError(
            "Turn on custom shop receipt settings before changing the maintainer phone."
        )
    row.maintainer_phone = raw
    custom_attrs = _sync_shop_custom_fields(row, "maintainer_phone")
    row.save(update_fields=["maintainer_phone", *custom_attrs, "updated_at"])
    _invalidate_pos_settings_cache(shop_id=shop.pk)
    return row


STOCK_SETTINGS_CACHE_KEY = "company_stock_settings:v2"
STOCK_SETTING_FIELDS = frozenset(
    {
        "require_buying_price_on_in",
        "require_supplier_on_in",
        "require_payment_status_on_in",
        "require_reason_on_out",
        "require_refund_on_out",
        "require_note_on_request",
        "shelf_require_buying_price_on_in",
        "shelf_require_supplier_on_in",
        "shelf_require_payment_status_on_in",
        "shelf_require_reason_on_out",
        "shelf_require_refund_on_out",
        "shelf_require_note_on_request",
    }
)
def _invalidate_stock_settings_cache() -> None:
    cache.delete(STOCK_SETTINGS_CACHE_KEY)


def get_company_stock_settings() -> CompanyStockSettings:
    cached = cache.get(STOCK_SETTINGS_CACHE_KEY)
    if isinstance(cached, CompanyStockSettings):
        return cached
    settings_row, _ = CompanyStockSettings.objects.get_or_create(pk=1)
    cache.set(STOCK_SETTINGS_CACHE_KEY, settings_row, POS_SETTINGS_CACHE_TTL)
    return settings_row


def set_company_stock_setting(*, field: str, enabled: bool) -> CompanyStockSettings:
    if field not in STOCK_SETTING_FIELDS:
        raise ValidationError("Unknown stock setting.")
    settings_row = get_company_stock_settings()
    setattr(settings_row, field, bool(enabled))
    settings_row.save(update_fields=[field, "updated_at"])
    _invalidate_stock_settings_cache()
    return get_company_stock_settings()


def stock_settings_as_dict(settings_row: CompanyStockSettings | None = None) -> dict:
    row = settings_row or get_company_stock_settings()
    return {
        "require_buying_price_on_in": bool(row.require_buying_price_on_in),
        "require_supplier_on_in": bool(row.require_supplier_on_in),
        "require_payment_status_on_in": bool(row.require_payment_status_on_in),
        "require_reason_on_out": bool(row.require_reason_on_out),
        "require_refund_on_out": bool(row.require_refund_on_out),
        "require_note_on_request": bool(row.require_note_on_request),
        "shelf_require_buying_price_on_in": bool(
            row.shelf_require_buying_price_on_in
        ),
        "shelf_require_supplier_on_in": bool(row.shelf_require_supplier_on_in),
        "shelf_require_payment_status_on_in": bool(
            row.shelf_require_payment_status_on_in
        ),
        "shelf_require_reason_on_out": bool(row.shelf_require_reason_on_out),
        "shelf_require_refund_on_out": bool(row.shelf_require_refund_on_out),
        "shelf_require_note_on_request": bool(
            row.shelf_require_note_on_request
        ),
        "requirements": row.as_requirements_dict(),
        "shelf_requirements": row.as_shelf_requirements_dict(),
    }


HIDDEN_STOCK_LABEL = "Hidden"
BLANK_CATEGORY_TOKEN = "__blank__"


def category_form_token(name: str) -> str:
    text = str(name or "")
    return BLANK_CATEGORY_TOKEN if text == "" else text


def category_from_form_token(token: str) -> str:
    text = str(token or "")
    return "" if text == BLANK_CATEGORY_TOKEN else text.strip()


def stock_hide_state(settings_row: CompanyStockSettings | None = None) -> dict:
    """How current stock numbers are masked. Operations still use the real quantity."""
    row = settings_row or get_company_stock_settings()
    mode = (row.hide_stock_mode or "show").strip().lower()
    categories = []
    for raw in row.hide_stock_categories or []:
        text = "" if raw is None else str(raw).strip()
        if text not in categories:
            categories.append(text)
    item_ids = []
    for raw in row.hide_stock_item_ids or []:
        try:
            item_id = int(raw)
        except (TypeError, ValueError):
            continue
        if item_id not in item_ids:
            item_ids.append(item_id)
    active = mode == "all" or (
        mode == "category" and bool(categories)
    ) or (mode == "items" and bool(item_ids))
    return {
        "mode": mode if mode in {"show", "all", "category", "items"} else "show",
        "categories": categories,
        "category_set": set(categories),
        "item_ids": item_ids,
        "item_id_set": set(item_ids),
        "active": active,
    }


def item_stock_is_hidden(item_id, category="", state=None, shop_id=None, *, take_state=None) -> bool:
    state = state or stock_hide_state()
    mode = state["mode"]
    if mode == "all":
        return True
    if mode == "category":
        if str(category or "").strip() in state["category_set"]:
            return True
    elif mode == "items":
        try:
            if int(item_id) in state["item_id_set"]:
                return True
        except (TypeError, ValueError):
            pass
    # Pending stock takes mask on-hand numbers until that shop submits.
    from items.stock_take import stock_take_hides_item

    return stock_take_hides_item(
        item_id, category, shop_id=shop_id, state=take_state
    )


def save_stock_visibility(*, mode: str, categories, item_ids) -> CompanyStockSettings:
    from items.models import Item

    mode = (mode or "show").strip().lower()
    if mode not in {"show", "all", "category", "items"}:
        raise ValidationError("Choose whether to show or hide stock numbers.")

    cleaned_categories = []
    for raw in categories or []:
        text = category_from_form_token(raw)
        if text not in cleaned_categories:
            cleaned_categories.append(text)

    cleaned_ids = []
    for raw in item_ids or []:
        try:
            item_id = int(raw)
        except (TypeError, ValueError):
            continue
        if item_id not in cleaned_ids:
            cleaned_ids.append(item_id)

    if mode == "category":
        known = set(
            Item.objects.filter(is_suspended=False).values_list("category", flat=True)
        )
        cleaned_categories = [name for name in cleaned_categories if name in known]
        if not cleaned_categories:
            raise ValidationError("Select at least one category to hide.")
        cleaned_ids = []
    elif mode == "items":
        found = set(
            Item.objects.filter(pk__in=cleaned_ids, is_suspended=False).values_list(
                "pk", flat=True
            )
        )
        cleaned_ids = [item_id for item_id in cleaned_ids if item_id in found]
        if not cleaned_ids:
            raise ValidationError("Select at least one item to hide.")
        cleaned_categories = []
    else:
        # show / all — clear any leftover category or item picks
        cleaned_categories = []
        cleaned_ids = []

    row = get_company_stock_settings()
    row.hide_stock_mode = mode
    row.hide_stock_categories = cleaned_categories
    row.hide_stock_item_ids = cleaned_ids
    row.save(
        update_fields=[
            "hide_stock_mode",
            "hide_stock_categories",
            "hide_stock_item_ids",
            "updated_at",
        ]
    )
    _invalidate_stock_settings_cache()
    return get_company_stock_settings()


WORKING_HOURS_DAY_FIELDS = frozenset(field for field, _label, _short in WORKING_DAY_FIELDS)
WEEKDAY_WORK_FIELDS = tuple(field for field, _label, _short in WORKING_DAY_FIELDS)


def _parse_working_time(raw: str):
    from datetime import datetime

    value = (raw or "").strip()
    if not value:
        raise ValidationError("Enter working start and end times.")
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(value, fmt).time()
        except ValueError:
            continue
    raise ValidationError("Use a valid time (HH:MM).")


def _invalidate_working_hours_settings_cache() -> None:
    cache.delete(WORKING_HOURS_SETTINGS_CACHE_KEY)
    cache.delete(SHOP_WORKING_HOURS_CACHE_KEY)


def _refresh_shop_working_hours_cache(rows_by_shop: dict) -> None:
    """Merge saved/created per-shop hours rows into the shared cache map."""
    if not rows_by_shop:
        return
    cached = cache.get(SHOP_WORKING_HOURS_CACHE_KEY)
    if not isinstance(cached, dict):
        cached = {}
    cached.update(rows_by_shop)
    cache.set(SHOP_WORKING_HOURS_CACHE_KEY, cached, POS_SETTINGS_CACHE_TTL)


def get_company_working_hours_settings() -> CompanyWorkingHoursSettings:
    cached = cache.get(WORKING_HOURS_SETTINGS_CACHE_KEY)
    if cached is not None:
        return cached
    settings_row, _ = CompanyWorkingHoursSettings.objects.get_or_create(pk=1)
    cache.set(WORKING_HOURS_SETTINGS_CACHE_KEY, settings_row, POS_SETTINGS_CACHE_TTL)
    return settings_row


def working_hours_as_dict(
    settings_row: CompanyWorkingHoursSettings | None = None,
) -> dict:
    row = settings_row or get_company_working_hours_settings()
    days = {
        field: bool(getattr(row, field, False)) for field, _label, _short in WORKING_DAY_FIELDS
    }
    return {
        **days,
        "enabled": bool(row.enabled),
        "start_time": row.start_time.strftime("%H:%M"),
        "end_time": row.end_time.strftime("%H:%M"),
        "working_day_labels": row.working_day_labels(),
    }


def validate_working_hours_payload(data) -> dict:
    cleaned = {}
    for field, _label, _short in WORKING_DAY_FIELDS:
        cleaned[field] = (data.get(field) or "").strip().lower() in (
            "1",
            "on",
            "true",
            "yes",
        )

    if not any(cleaned.values()):
        raise ValidationError("Select at least one working day.")

    cleaned["enabled"] = (data.get("enabled") or "").strip().lower() in (
        "1",
        "on",
        "true",
        "yes",
    )
    return cleaned


def get_shop_working_hours_settings(shop: Shop) -> ShopWorkingHoursSettings:
    cached = cache.get(SHOP_WORKING_HOURS_CACHE_KEY)
    if isinstance(cached, dict) and shop.pk in cached:
        return cached[shop.pk]
    existing = ShopWorkingHoursSettings.objects.filter(shop_id=shop.pk).first()
    if existing is None:
        company = get_company_working_hours_settings()
        existing, _ = ShopWorkingHoursSettings.objects.get_or_create(
            shop=shop,
            defaults={
                "start_time": company.start_time,
                "end_time": company.end_time,
            },
        )
    _refresh_shop_working_hours_cache({shop.pk: existing})
    return existing


def get_shop_working_hours_map(shops) -> dict[int, ShopWorkingHoursSettings]:
    company = get_company_working_hours_settings()
    shop_ids = [shop.pk for shop in shops]
    cached = cache.get(SHOP_WORKING_HOURS_CACHE_KEY)
    cached_map = cached if isinstance(cached, dict) else {}
    uncached_ids = [pk for pk in shop_ids if pk not in cached_map]
    rows = (
        ShopWorkingHoursSettings.objects.filter(shop_id__in=uncached_ids)
        if uncached_ids
        else []
    )
    existing = {
        pk: cached_map[pk] for pk in shop_ids if pk in cached_map
    }
    for row in rows:
        existing[row.shop_id] = row
    missing = [shop for shop in shops if shop.pk not in existing]
    if missing:
        ShopWorkingHoursSettings.objects.bulk_create(
            [
                ShopWorkingHoursSettings(
                    shop=shop,
                    start_time=company.start_time,
                    end_time=company.end_time,
                )
                for shop in missing
            ]
        )
        for row in ShopWorkingHoursSettings.objects.filter(
            shop_id__in=[shop.pk for shop in missing]
        ):
            existing[row.shop_id] = row
    _refresh_shop_working_hours_cache(
        {pk: existing[pk] for pk in shop_ids if pk in existing}
    )
    return existing


def _shop_hours_from_post(post, shop: Shop, fallback: ShopWorkingHoursSettings) -> tuple[str, str]:
    start_time = (post.get(f"shop_{shop.pk}_start_time") or "").strip()
    end_time = (post.get(f"shop_{shop.pk}_end_time") or "").strip()
    if not start_time:
        start_time = fallback.start_time.strftime("%H:%M")
    if not end_time:
        end_time = fallback.end_time.strftime("%H:%M")
    return start_time, end_time


def update_shop_working_hours_from_post(data, shops) -> None:
    company = get_company_working_hours_settings()
    hours_map = get_shop_working_hours_map(shops)
    for shop in shops:
        hours_row = hours_map[shop.pk]
        start_raw = (data.get(f"shop_{shop.pk}_start_time") or "").strip()
        end_raw = (data.get(f"shop_{shop.pk}_end_time") or "").strip()
        if not start_raw:
            start_raw = hours_row.start_time.strftime("%H:%M")
        if not end_raw:
            end_raw = hours_row.end_time.strftime("%H:%M")
        start_time = _parse_working_time(start_raw)
        end_time = _parse_working_time(end_raw)
        if start_time >= end_time:
            raise ValidationError(
                f"{shop.name}: closing time must be after opening time."
            )
        hours_row.start_time = start_time
        hours_row.end_time = end_time
        hours_row.save(update_fields=["start_time", "end_time", "updated_at"])
    _refresh_shop_working_hours_cache(hours_map)


def update_company_working_hours(data) -> CompanyWorkingHoursSettings:
    _invalidate_working_hours_settings_cache()
    settings_row, _ = CompanyWorkingHoursSettings.objects.get_or_create(pk=1)
    cleaned = validate_working_hours_payload(data)
    for field in WORKING_HOURS_DAY_FIELDS:
        setattr(settings_row, field, cleaned[field])
    settings_row.enabled = cleaned["enabled"]
    settings_row.save(
        update_fields=[
            *WORKING_HOURS_DAY_FIELDS,
            "enabled",
            "updated_at",
        ]
    )
    _invalidate_working_hours_settings_cache()
    return get_company_working_hours_settings()


def save_working_hours_settings(data) -> CompanyWorkingHoursSettings:
    with transaction.atomic():
        settings_row = update_company_working_hours(data)
        update_shop_working_hours_from_post(data, list_active_shops())
    return settings_row


def set_working_hours_enabled(enabled: bool) -> CompanyWorkingHoursSettings:
    """Flip only the schedule on/off — configured days and times stay as set."""
    _invalidate_working_hours_settings_cache()
    row = get_company_working_hours_settings()
    row.enabled = bool(enabled)
    row.save(update_fields=["enabled", "updated_at"])
    _invalidate_working_hours_settings_cache()
    return get_company_working_hours_settings()


def shop_day_compulsory_enabled(
    *, shop: Shop | None = None, pos: CompanyPosSettings | None = None
) -> bool:
    """Whether open/close day is required before selling and on login."""
    settings_row = pos if pos is not None else get_effective_pos_settings(shop)
    return bool(getattr(settings_row, "enable_open_close", True))


def shop_day_floor_state(
    *, shop: Shop, pos: CompanyPosSettings | None = None
) -> dict:
    """Compulsory open/close state for floor trading.

    Trading requires an open day session started today when open/close is
    enabled. A session left open from a previous calendar day must be closed
    before today's day can be opened.
    """
    now = timezone.localtime()
    today = now.date()
    open_session = get_open_shop_day(shop)
    shop_hours = get_shop_working_hours_settings(shop)
    start_time = shop_hours.start_time
    end_time = shop_hours.end_time

    if not shop_day_compulsory_enabled(shop=shop, pos=pos):
        return {
            "is_open": open_session is not None,
            "can_trade": True,
            "needs_action": False,
            "mode": None,
            "stale_open": False,
            "open_session": open_session,
            "start_time": start_time,
            "end_time": end_time,
            "compulsory": False,
        }

    settings_row = get_company_working_hours_settings()

    working_day = False
    if settings_row.enabled:
        weekday_index = now.weekday()
        if 0 <= weekday_index < len(WEEKDAY_WORK_FIELDS):
            working_day = bool(
                getattr(settings_row, WEEKDAY_WORK_FIELDS[weekday_index], False)
            )

    if open_session is None:
        # Till hand-over: once the shop has run at least one day, the floor
        # keeps trading after close — receipts made in the gap land on the
        # next opened session's window, so the next cashier picks them up.
        # A brand-new shop (no day session yet) still needs its first day
        # opened before selling.
        if get_last_closed_shop_day(shop) is not None:
            return {
                "is_open": False,
                "can_trade": True,
                "needs_action": False,
                "mode": None,
                "stale_open": False,
                "open_session": None,
                "start_time": start_time,
                "end_time": end_time,
                "compulsory": True,
            }
        # Always require open to trade. After hours on a configured working day,
        # do not auto-prompt reopen — the day already ended.
        after_hours = bool(
            settings_row.enabled and working_day and now.time() >= end_time
        )
        return {
            "is_open": False,
            "can_trade": False,
            "needs_action": not after_hours,
            "mode": None if after_hours else "open",
            "stale_open": False,
            "open_session": None,
            "start_time": start_time,
            "end_time": end_time,
            "compulsory": True,
        }

    opened_local = timezone.localtime(open_session.opened_at)
    stale_open = opened_local.date() < today
    if stale_open:
        return {
            "is_open": True,
            "can_trade": False,
            "needs_action": True,
            "mode": "close",
            "stale_open": True,
            "open_session": open_session,
            "start_time": start_time,
            "end_time": end_time,
            "compulsory": True,
        }

    needs_close = bool(
        settings_row.enabled and working_day and now.time() >= end_time
    )
    return {
        "is_open": True,
        "can_trade": True,
        "needs_action": needs_close,
        "mode": "close" if needs_close else None,
        "stale_open": False,
        "open_session": open_session,
        "start_time": start_time,
        "end_time": end_time,
        "compulsory": True,
    }


def require_shop_day_for_sale(*, shop: Shop) -> dict:
    """Raise if the shop cannot complete sale/credit/trade-out right now."""
    state = shop_day_floor_state(shop=shop)
    if state["can_trade"]:
        return state
    if state["stale_open"]:
        raise ValidationError(
            "Yesterday’s shop day is still open. Close it, then open today’s day before selling."
        )
    raise ValidationError("Open the shop day before selling.")


def build_shop_day_prompt(
    *, shop: Shop, state: dict | None = None, pos: CompanyPosSettings | None = None
) -> dict:
    """Whether the shop floor should prompt for compulsory open/close."""
    if state is None and not shop_day_compulsory_enabled(shop=shop, pos=pos):
        return {"show": False}

    state = state if state is not None else shop_day_floor_state(shop=shop, pos=pos)
    if not state.get("needs_action") or not state.get("mode"):
        return {"show": False}

    mode = state["mode"]
    start_time = state["start_time"]
    end_time = state["end_time"]

    return {
        "show": True,
        "mode": mode,
        "auto_open": True,
        "stale_open": bool(state.get("stale_open")),
        "compulsory": True,
        "start_time": start_time.strftime("%H:%M"),
        "end_time": end_time.strftime("%H:%M"),
    }


def list_shop_day_prompts(*, shops) -> list[dict]:
    """Shops that currently need an open or close balance action."""
    rows = []
    for shop in shops:
        prompt = build_shop_day_prompt(shop=shop)
        if not prompt.get("show"):
            continue
        rows.append(
            {
                "shop": shop,
                "shop_id": shop.pk,
                "shop_name": shop.name,
                **prompt,
            }
        )
    return rows


def shop_working_hours_status_map(*, shops) -> dict[str, str]:
    """Map shop id → floor status for open/close UI badges."""
    statuses = {}
    for shop in shops:
        state = shop_day_floor_state(shop=shop)
        shop_key = str(shop.pk)
        if state.get("needs_action") and state.get("mode"):
            statuses[shop_key] = state["mode"]
        elif state.get("can_trade"):
            statuses[shop_key] = "trading"
        elif state.get("is_open"):
            statuses[shop_key] = "trading"
        else:
            statuses[shop_key] = "idle"
    return statuses


def active_shop_count() -> int:
    return Shop.objects.filter(is_hidden=False, is_suspended=False).count()


def list_active_shops():
    return list(
        Shop.objects.filter(is_hidden=False, is_suspended=False).order_by("name")
    )


def list_working_hours_shop_rows(*, shops=None, post=None) -> list[dict]:
    """Shops covered by company working hours with live floor status."""
    shops = shops if shops is not None else list_active_shops()
    hours_map = get_shop_working_hours_map(shops)
    status_map = shop_working_hours_status_map(shops=shops)

    rows = []
    for shop in shops:
        hours_row = hours_map[shop.pk]
        if post is not None:
            start_time, end_time = _shop_hours_from_post(post, shop, hours_row)
        else:
            start_time = hours_row.start_time.strftime("%H:%M")
            end_time = hours_row.end_time.strftime("%H:%M")

        status = status_map.get(str(shop.pk), "")
        if status == "open":
            label = "Needs opening"
            tone = "open"
        elif status == "close":
            label = "Needs closing"
            tone = "close"
        elif status == "trading":
            label = "Open"
            tone = "trading"
        elif status == "idle":
            label = "Closed"
            tone = "idle"
        else:
            label = "Closed"
            tone = "idle"

        rows.append(
            {
                "shop": shop,
                "shop_id": shop.pk,
                "shop_name": shop.name,
                "shop_location": shop.location,
                "login_code": shop.login_code,
                "start_time": start_time,
                "end_time": end_time,
                "status": status,
                "status_label": label,
                "status_tone": tone,
                "is_open": get_open_shop_day(shop) is not None,
            }
        )
    return rows


def get_communications_settings_db() -> CompanyCommunicationsSettings:
    cached = cache.get(COMMUNICATIONS_SETTINGS_CACHE_KEY)
    if cached is not None:
        return cached
    settings_row, _ = CompanyCommunicationsSettings.objects.get_or_create(pk=1)
    cache.set(COMMUNICATIONS_SETTINGS_CACHE_KEY, settings_row, POS_SETTINGS_CACHE_TTL)
    return settings_row


def get_communications_settings() -> CompanyCommunicationsSettings:
    from shops.deploy_profile import apply_hosted_comms_env_overlays

    return apply_hosted_comms_env_overlays(get_communications_settings_db())


def communications_settings_as_dict(
    settings_row: CompanyCommunicationsSettings | None = None,
) -> dict:
    from shops.deploy_profile import comms_deploy_meta

    row = settings_row or get_communications_settings()
    payload = {
        "enable_whatsapp": bool(row.enable_whatsapp),
        "enable_message": bool(row.enable_message),
        "enable_sms": bool(row.enable_sms),
        "enable_automations": bool(row.enable_automations),
        "enable_bulk_send": bool(row.enable_bulk_send),
        "auto_sale_receipt": bool(row.auto_sale_receipt),
        "auto_quotation": bool(row.auto_quotation),
        "auto_payment_reminder": bool(row.auto_payment_reminder),
        "auto_credit_due": bool(row.auto_credit_due),
        "auto_delivery_on_way": bool(row.auto_delivery_on_way),
        "auto_delivery_complete": bool(row.auto_delivery_complete),
        "auto_shop_website": bool(row.auto_shop_website),
        "auto_stock_supplier": bool(row.auto_stock_supplier),
        "auto_expense_supplier": bool(row.auto_expense_supplier),
        "auto_item_catalogue": bool(row.auto_item_catalogue),
        "automation_audience_type": row.automation_audience_type or "sale",
        "automation_last_purchase_days": row.automation_last_purchase_days or "",
        "automation_shop_id": row.automation_shop_id or "",
        "twilio_account_sid": row.twilio_account_sid or "",
        "twilio_from_number": row.twilio_from_number or "",
        "twilio_whatsapp_from": row.twilio_whatsapp_from or "",
        "twilio_whatsapp_join_code": row.twilio_whatsapp_join_code or "",
        "twilio_auth_token_set": bool((row.twilio_auth_token or "").strip()),
        "has_twilio_credentials": row.has_twilio_credentials(),
        "has_whatsapp_credentials": row.has_twilio_credentials(),
        "sms_provider": row.sms_provider or SmsProvider.AFRICAS_TALKING,
        "sms_provider_label": dict(SmsProvider.choices).get(row.sms_provider, ""),
        "sms_sender_id": row.sms_sender_id or "",
        "sms_api_base_url": row.sms_api_base_url or "",
        "sms_api_key_set": bool((row.sms_api_key or "").strip()),
        "sms_api_secret_set": bool((row.sms_api_secret or "").strip()),
        "has_sms_credentials": row.has_sms_credentials(),
        "message_from_name": row.message_from_name or "",
        "message_reply_to": row.message_reply_to or "",
        "updated_at": row.updated_at,
    }
    payload.update(comms_deploy_meta())
    return payload


def set_communications_setting(*, field: str, enabled: bool) -> CompanyCommunicationsSettings:
    if field not in COMMUNICATIONS_TOGGLE_FIELDS:
        raise ValidationError("Unknown communications setting.")
    row = get_communications_settings_db()
    if enabled:
        effective = get_communications_settings()
        if field == "enable_whatsapp" and not effective.has_twilio_credentials():
            raise ValidationError(
                "Set Twilio credentials in server .env before enabling WhatsApp."
            )
        if field == "enable_sms" and not effective.has_sms_credentials():
            raise ValidationError(
                "Save SMS credentials (provider, API key, sender ID) before enabling Text."
            )
        if field == "enable_message" and not (effective.message_from_name or "").strip():
            raise ValidationError(
                "Set MESSAGE_FROM_NAME in server .env before enabling Message."
            )
        if field == "enable_bulk_send" and not (
            row.enable_whatsapp or row.enable_sms or row.enable_message
        ):
            raise ValidationError(
                "Enable at least one channel (WhatsApp, Message, or Text) before bulk send."
            )
        if field == "enable_automations" and not (
            effective.has_twilio_credentials()
            or (effective.enable_sms and effective.has_sms_credentials())
        ):
            raise ValidationError(
                "Set Twilio credentials or enable Text/SMS before turning on automations."
            )
        if field.startswith("auto_") and not effective.has_twilio_credentials():
            raise ValidationError(
                "Set Twilio credentials in server .env before turning on automations."
            )
    setattr(row, field, bool(enabled))
    update_fields = [field, "updated_at"]
    if enabled and field.startswith("auto_") and not row.enable_automations:
        row.enable_automations = True
        update_fields.append("enable_automations")
    if field in {"enable_whatsapp", "enable_sms", "enable_message"} and not enabled:
        if not (row.enable_whatsapp or row.enable_sms or row.enable_message):
            row.enable_automations = False
            row.enable_bulk_send = False
            update_fields.extend(["enable_automations", "enable_bulk_send"])
    row.save(update_fields=update_fields)
    _invalidate_communications_settings_cache()
    return get_communications_settings()


def update_automation_audience(
    *,
    audience_type: str = "",
    last_purchase_days: str = "",
    shop_id=None,
) -> CompanyCommunicationsSettings:
    from communications.constants import AUDIENCE_TYPES, AUDIENCE_SALE, AUDIENCE_WHATSAPP

    row = get_communications_settings_db()
    kind = (audience_type or "").strip().lower() or AUDIENCE_SALE
    if kind not in AUDIENCE_TYPES or kind == AUDIENCE_WHATSAPP:
        kind = AUDIENCE_SALE
    days = str(last_purchase_days or "").strip()
    if days and not days.isdigit():
        days = ""
    shop_pk = None
    if shop_id not in (None, "", "0", 0):
        try:
            shop_pk = int(shop_id)
        except (TypeError, ValueError) as exc:
            raise ValidationError("Select a valid shop.") from exc
        if not Shop.objects.filter(
            pk=shop_pk, is_hidden=False, is_suspended=False
        ).exists():
            raise ValidationError("Select a valid shop.")

    row.automation_audience_type = kind
    row.automation_last_purchase_days = days
    row.automation_shop_id = shop_pk
    row.save(
        update_fields=[
            "automation_audience_type",
            "automation_last_purchase_days",
            "automation_shop_id",
            "updated_at",
        ]
    )
    _invalidate_communications_settings_cache()
    return get_communications_settings()


def update_twilio_settings(
    *,
    account_sid: str = "",
    auth_token: str = "",
    from_number: str | None = None,
    whatsapp_from: str | None = None,
    join_code: str | None = None,
) -> CompanyCommunicationsSettings:
    from shops.deploy_profile import hosted_comms_secrets_locked

    if hosted_comms_secrets_locked():
        raise ValidationError(
            "Twilio credentials on hosted are loaded from server .env only "
            "(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_WHATSAPP_FROM, TWILIO_FROM_NUMBER). "
            "Update .env and restart the app."
        )
    row = get_communications_settings_db()
    account_sid = (account_sid or "").strip() or row.twilio_account_sid
    sid_match = re.search(r"AC[0-9a-fA-F]{32}", account_sid or "")
    if sid_match:
        account_sid = sid_match.group(0)
    auth_token = (auth_token or "").strip()
    if from_number is not None:
        row.twilio_from_number = (from_number or "").strip()
    if whatsapp_from is not None:
        row.twilio_whatsapp_from = (whatsapp_from or "").strip()
    if join_code is not None:
        row.twilio_whatsapp_join_code = (join_code or "").strip()
    row.twilio_account_sid = account_sid
    if auth_token:
        row.twilio_auth_token = auth_token
    row.sms_provider = SmsProvider.TWILIO

    if not row.has_twilio_credentials():
        raise ValidationError(
            "Account SID, Auth Token, and a From number are required for Twilio."
        )

    fields = [
        "twilio_account_sid",
        "twilio_auth_token",
        "twilio_from_number",
        "twilio_whatsapp_from",
        "sms_provider",
        "updated_at",
    ]
    if join_code is not None:
        fields.append("twilio_whatsapp_join_code")
    row.save(update_fields=fields)
    _invalidate_communications_settings_cache()
    return get_communications_settings()


def update_whatsapp_settings(**kwargs) -> CompanyCommunicationsSettings:
    """Back-compat alias — WhatsApp Cloud API was replaced by Twilio."""
    return update_twilio_settings(
        account_sid=kwargs.get("account_sid") or kwargs.get("phone_number_id") or "",
        auth_token=kwargs.get("auth_token") or kwargs.get("access_token") or "",
        from_number=kwargs.get("from_number") or "",
        whatsapp_from=kwargs.get("whatsapp_from") or kwargs.get("business_account_id") or "",
    )


def update_sms_settings(
    *,
    provider: str = "",
    api_key: str = "",
    api_secret: str = "",
    sender_id: str = "",
    api_base_url: str = "",
) -> CompanyCommunicationsSettings:
    from shops.deploy_profile import hosted_sms_credentials_locked

    if hosted_sms_credentials_locked():
        raise ValidationError(
            "SMS credentials are pinned to server .env (SMS_PROVIDER, SMS_API_KEY, "
            "SMS_SENDER_ID, …). Remove them to manage SMS here, or update .env and restart."
        )
    row = get_communications_settings_db()
    provider = (provider or "").strip() or row.sms_provider
    if provider not in {choice.value for choice in SmsProvider}:
        raise ValidationError("Select a valid SMS provider.")
    api_key = (api_key or "").strip()
    api_secret = (api_secret or "").strip()
    sender_id = (sender_id or "").strip()
    api_base_url = (api_base_url or "").strip()

    row.sms_provider = provider
    if api_key:
        row.sms_api_key = api_key
    if api_secret:
        row.sms_api_secret = api_secret
    row.sms_sender_id = sender_id
    row.sms_api_base_url = api_base_url

    if not row.has_sms_credentials():
        raise ValidationError("API key and sender ID are required for Text / SMS.")

    row.save(
        update_fields=[
            "sms_provider",
            "sms_api_key",
            "sms_api_secret",
            "sms_sender_id",
            "sms_api_base_url",
            "updated_at",
        ]
    )
    _invalidate_communications_settings_cache()
    return get_communications_settings()


def update_message_channel_settings(
    *,
    from_name: str = "",
    reply_to: str = "",
) -> CompanyCommunicationsSettings:
    from shops.deploy_profile import hosted_comms_secrets_locked

    if hosted_comms_secrets_locked():
        raise ValidationError(
            "Message / email identity on hosted is loaded from server .env only "
            "(MESSAGE_FROM_NAME, MESSAGE_REPLY_TO). Update .env and restart the app."
        )
    row = get_communications_settings_db()
    from_name = (from_name or "").strip()
    reply_to = (reply_to or "").strip().lower()
    if not from_name:
        raise ValidationError("Enter a sender name for the Message channel.")
    if reply_to:
        try:
            validate_email(reply_to)
        except ValidationError as exc:
            raise ValidationError("Enter a valid reply-to email.") from exc
    row.message_from_name = from_name
    row.message_reply_to = reply_to
    row.save(update_fields=["message_from_name", "message_reply_to", "updated_at"])
    _invalidate_communications_settings_cache()
    return get_communications_settings()


def _daraja_deploy_meta() -> dict:
    from shops.deploy_profile import (
        deploy_profile_label,
        hosted_daraja_credentials_locked,
        hosted_env_overrides,
        hosted_nexus_credentials_locked,
        hosted_stk_enable_locked,
        is_hosted_deploy,
    )

    db_row = get_daraja_settings_db()
    return {
        "deploy_profile": db_row.deploy_profile,
        "deploy_profile_label": deploy_profile_label(),
        "is_hosted_deploy": is_hosted_deploy(),
        "credentials_from_env": hosted_daraja_credentials_locked(),
        "nexus_credentials_from_env": hosted_nexus_credentials_locked(),
        "stk_enable_from_env": hosted_stk_enable_locked(),
        "hosted_env_keys": sorted(hosted_env_overrides().keys()),
    }


def daraja_settings_as_dict(
    settings_row: CompanyDarajaSettings | None = None,
    *,
    light: bool = False,
) -> dict:
    row = settings_row or get_daraja_settings()
    deploy_meta = _daraja_deploy_meta()
    from shops.daraja_stk import (
        _callback_url,
        ensure_callback_secret,
        is_safaricom_callback_base,
        resolve_callback_base_url,
    )

    if light:
        callback_base = resolve_callback_base_url() or (row.callback_base_url or "").strip()
        has_callback = row.has_usable_callback_base() or is_safaricom_callback_base(
            callback_base
        )
        return {
            "stk_provider": row.stk_provider or StkProvider.DARAJA,
            "stk_provider_label": row.get_stk_provider_display(),
            "uses_nexus_stk": row.uses_nexus_stk(),
            "nexus_stk_allowed": row.nexus_stk_allowed(),
            "nexus_api_key_set": bool((row.nexus_api_key or "").strip()),
            "nexus_collection_id": row.nexus_collection_id or "",
            "nexus_key_verified": bool(row.nexus_key_verified),
            "enable_stk_push": bool(row.enable_stk_push),
            "environment": row.environment or DarajaEnvironment.SANDBOX,
            "environment_label": row.get_environment_display(),
            "credentials_valid": bool(row.credentials_valid),
            "last_error": row.last_error or "",
            "has_callback_base": has_callback,
            "is_ready_for_stk": row.is_ready_for_stk(),
            "callback_base_url": callback_base,
            **deploy_meta,
        }

    callback_base = resolve_callback_base_url() or (
        (row.callback_base_url or "").strip()
    )
    callback_full = ""
    try:
        if is_safaricom_callback_base(callback_base):
            callback_full = _callback_url()
        elif callback_base:
            secret = ensure_callback_secret(row)
            callback_full = (
                f"{callback_base.rstrip('/')}/mpesa/daraja/callback/{secret}/"
            )
    except Exception:
        callback_full = ""
    return {
        "stk_provider": row.stk_provider or StkProvider.DARAJA,
        "stk_provider_label": row.get_stk_provider_display(),
        "uses_nexus_stk": row.uses_nexus_stk(),
        "nexus_stk_allowed": row.nexus_stk_allowed(),
        "nexus_api_key_set": bool((row.nexus_api_key or "").strip()),
        "nexus_collection_id": row.nexus_collection_id or "",
        "nexus_key_verified": bool(row.nexus_key_verified),
        "nexus_key_checked_at": row.nexus_key_checked_at,
        "enable_stk_push": bool(row.enable_stk_push),
        "environment": row.environment or DarajaEnvironment.SANDBOX,
        "environment_label": row.get_environment_display(),
        "consumer_key": row.consumer_key or "",
        "consumer_key_set": bool((row.consumer_key or "").strip()),
        "consumer_secret_set": bool((row.consumer_secret or "").strip()),
        "passkey_set": bool((row.passkey or "").strip()),
        "shortcode": row.shortcode or "",
        "callback_base_url": callback_base,
        "callback_url": callback_full,
        "callback_is_public": is_safaricom_callback_base(callback_base),
        "credentials_valid": bool(row.credentials_valid),
        "credentials_checked_at": row.credentials_checked_at,
        "last_error": row.last_error or "",
        "has_credentials": row.has_credentials(),
        "has_callback_base": row.has_usable_callback_base(),
        "is_ready_for_stk": row.is_ready_for_stk(),
        "stk_not_ready_reason": row.stk_not_ready_reason(),
        "stk_blocker_message": row.stk_blocker_message(),
        **deploy_meta,
    }


def verify_daraja_oauth(*, consumer_key: str, consumer_secret: str, environment: str) -> dict:
    """Call Safaricom OAuth to confirm consumer key/secret for the environment."""
    import json
    import urllib.error
    import urllib.request

    env = (environment or "").strip().lower()
    if env not in DARAJA_OAUTH_URLS:
        raise ValidationError("Choose Sandbox or Production.")
    key = (consumer_key or "").strip()
    secret = (consumer_secret or "").strip()
    if not key or not secret:
        raise ValidationError("Consumer key and consumer secret are required.")

    token = base64.b64encode(f"{key}:{secret}".encode("utf-8")).decode("ascii")
    request = urllib.request.Request(
        DARAJA_OAUTH_URLS[env],
        method="GET",
        headers={
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            payload = json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="ignore")[:180]
        except Exception:
            detail = ""
        message = "Safaricom rejected these credentials."
        if detail:
            message = f"{message} {detail}"
        raise ValidationError(message) from exc
    except urllib.error.URLError as exc:
        raise ValidationError(
            "Could not reach Safaricom Daraja. Check your internet connection and try again."
        ) from exc
    except Exception as exc:
        raise ValidationError("Could not verify Daraja credentials.") from exc

    access_token = (payload.get("access_token") or "").strip()
    if not access_token:
        raise ValidationError("Safaricom did not return an access token for these credentials.")
    return {
        "ok": True,
        "access_token": access_token,
        "expires_in": payload.get("expires_in"),
    }


def pos_mpesa_checkout_enabled(
    pos: CompanyPosSettings | None = None,
) -> bool:
    row = pos or get_company_pos_settings()
    return pos_channel_enabled(row, "mpesa")


def pos_channel_enabled(row, channel: str) -> bool:
    """True when any enabled payment method draws on this till channel."""
    if row is None:
        return False
    for method, toggle in PAYMENT_METHOD_TOGGLES.items():
        if channel in payment_method_channels(method) and getattr(
            row, toggle, False
        ):
            return True
    return False


def stk_shop_activation_status(
    *,
    pos: CompanyPosSettings | None = None,
) -> dict:
    """Whether STK Push can be enabled from POS settings for shop checkout."""
    from shops.daraja_stk import stk_ready

    pos_row = pos or get_company_pos_settings()
    daraja = get_daraja_settings()
    mpesa_on = pos_mpesa_checkout_enabled(pos_row)
    credentials_ready = daraja.stk_credentials_ready()
    can_enable = bool(mpesa_on and credentials_ready)
    blockers: list[str] = []
    if not mpesa_on:
        blockers.append("Turn on M-Pesa or Cash + M-Pesa under payment methods.")
    if not credentials_ready:
        blockers.append(
            "Configure and verify STK in Settings → Daraja (Sandbox/Production and provider)."
        )
    return {
        "mpesa_checkout_enabled": mpesa_on,
        "stk_credentials_ready": credentials_ready,
        "stk_can_enable_on_pos": can_enable,
        "enable_stk_push": bool(daraja.enable_stk_push),
        "stk_ready_for_shop": bool(stk_ready()),
        "stk_activation_hint": " ".join(blockers),
        "stk_provider_label": daraja.get_stk_provider_display(),
        "uses_nexus_stk": daraja.uses_nexus_stk(),
    }


def set_shop_stk_push_enabled(*, enabled: bool) -> CompanyDarajaSettings:
    if enabled:
        status = stk_shop_activation_status()
        if not status["mpesa_checkout_enabled"]:
            raise ValidationError(
                "Turn on M-Pesa or Cash + M-Pesa before enabling STK Push on the shop."
            )
        if not status["stk_credentials_ready"]:
            raise ValidationError(
                "Configure and verify STK in Settings → Daraja before enabling it on the shop."
            )
    return set_daraja_stk_enabled(enabled=enabled)


def set_daraja_stk_enabled(*, enabled: bool, request=None) -> CompanyDarajaSettings:
    from shops.deploy_profile import hosted_stk_enable_locked

    if hosted_stk_enable_locked():
        raise ValidationError(
            "STK Push enable/disable is controlled by DARAJA_ENABLE_STK_PUSH in server .env."
        )
    effective = get_daraja_settings()
    row = get_daraja_settings_db()
    if effective.uses_nexus_stk():
        if enabled and not effective.nexus_key_verified:
            raise ValidationError(
                "Save and verify your Nexus collection API key before enabling STK Push."
            )
        if enabled and not effective.has_nexus_credentials():
            raise ValidationError(
                "Enter your Nexus collection API key before enabling STK Push."
            )
        row.enable_stk_push = bool(enabled)
        if not enabled:
            row.last_error = ""
        row.save(update_fields=["enable_stk_push", "last_error", "updated_at"])
        _invalidate_daraja_settings_cache()
        return get_daraja_settings()

    if enabled and not effective.credentials_valid:
        raise ValidationError(
            "Save and verify Daraja credentials before enabling STK Push."
        )
    if enabled and not effective.has_credentials():
        raise ValidationError("Complete Daraja credentials before enabling STK Push.")
    if enabled and not effective.has_usable_callback_base():
        from django.conf import settings as dj_settings

        from shops.daraja_stk import sync_callback_base_from_request

        sync_callback_base_from_request(request, persist=True)
        if request is None and not getattr(dj_settings, "IS_HOSTED", False):
            sync_callback_base_from_request(None, persist=True)
        effective = get_daraja_settings()
    if enabled and not effective.has_usable_callback_base():
        from shops.daraja_stk import stk_callback_blocked_message

        raise ValidationError(stk_callback_blocked_message())
    row.enable_stk_push = bool(enabled)
    if not enabled:
        row.last_error = ""
    row.save(update_fields=["enable_stk_push", "last_error", "updated_at"])
    _invalidate_daraja_settings_cache()
    return get_daraja_settings()


def update_daraja_settings(
    *,
    environment: str,
    shortcode: str,
    consumer_key: str = "",
    consumer_secret: str = "",
    passkey: str = "",
    callback_base_url: str = "",
    enable_stk_push=None,
    request=None,
) -> CompanyDarajaSettings:
    """Save Daraja credentials and verify them against Safaricom before keeping them."""
    from django.conf import settings as dj_settings

    from shops.deploy_profile import hosted_daraja_credentials_locked

    if hosted_daraja_credentials_locked():
        raise ValidationError(
            "Daraja credentials on hosted are loaded from server .env only "
            "(DARAJA_CONSUMER_KEY, DARAJA_CONSUMER_SECRET, DARAJA_PASSKEY, DARAJA_SHORTCODE, …). "
            "Update .env and restart the app."
        )

    from shops.daraja_stk import (
        invalidate_daraja_access_token_cache,
        is_safaricom_callback_base,
        sync_callback_base_from_request,
        validate_callback_base_url,
    )

    env = (environment or "").strip().lower()
    if env not in {choice.value for choice in DarajaEnvironment}:
        raise ValidationError("Choose Sandbox or Production.")

    code = (shortcode or "").strip()
    if not code:
        raise ValidationError("Business shortcode / till / paybill is required.")
    if not re.fullmatch(r"\d+", code):
        raise ValidationError("Shortcode must be digits only.")
    if len(code) < 5 or len(code) > 10:
        raise ValidationError("Enter a valid shortcode (5–10 digits).")

    # Callback URL is always derived from the live domain — never from a manual field.
    if request is not None:
        callback = sync_callback_base_from_request(request, persist=True)
    else:
        callback = sync_callback_base_from_request(None, persist=False)
        if not callback:
            callback = validate_callback_base_url(callback_base_url) or ""
    env_callback = (getattr(dj_settings, "DARAJA_CALLBACK_BASE_URL", "") or "").strip()

    effective = get_daraja_settings()
    row = get_daraja_settings_db()
    was_credentials_valid = bool(effective.credentials_valid)
    key = (consumer_key or "").strip() or (effective.consumer_key or "").strip()
    secret = (consumer_secret or "").strip() or (effective.consumer_secret or "").strip()
    lipa_passkey = (passkey or "").strip() or (effective.passkey or "").strip()

    if not key:
        raise ValidationError("Consumer key is required.")
    if not secret:
        raise ValidationError("Consumer secret is required.")
    if not lipa_passkey:
        raise ValidationError("Lipa Na M-Pesa passkey is required.")

    try:
        verify_daraja_oauth(
            consumer_key=key,
            consumer_secret=secret,
            environment=env,
        )
    except ValidationError as exc:
        row.credentials_valid = False
        row.credentials_checked_at = timezone.now()
        row.last_error = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        if enable_stk_push is True:
            row.enable_stk_push = False
        row.save(
            update_fields=[
                "credentials_valid",
                "credentials_checked_at",
                "last_error",
                "enable_stk_push",
                "updated_at",
            ]
        )
        _invalidate_daraja_settings_cache()
        invalidate_daraja_access_token_cache()
        raise

    row.stk_provider = StkProvider.DARAJA
    row.environment = env
    row.shortcode = code
    if callback:
        row.callback_base_url = callback
    if (consumer_key or "").strip():
        row.consumer_key = key
    if (consumer_secret or "").strip():
        row.consumer_secret = secret
    if (passkey or "").strip():
        row.passkey = lipa_passkey
    row.credentials_valid = True
    row.credentials_checked_at = timezone.now()
    row.last_error = ""
    update_fields = [
        "stk_provider",
        "environment",
        "shortcode",
        "callback_base_url",
        "consumer_key",
        "consumer_secret",
        "passkey",
        "credentials_valid",
        "credentials_checked_at",
        "last_error",
        "updated_at",
    ]
    public_callback = is_safaricom_callback_base(callback or "") or is_safaricom_callback_base(
        env_callback
    )
    if enable_stk_push is not None:
        if enable_stk_push and not (key and secret and lipa_passkey and code):
            raise ValidationError("Complete Daraja credentials before enabling STK Push.")
        if enable_stk_push and not public_callback:
            from shops.daraja_stk import stk_callback_blocked_message

            raise ValidationError(stk_callback_blocked_message())
        row.enable_stk_push = bool(enable_stk_push)
        update_fields.append("enable_stk_push")
    elif enable_stk_push is None and public_callback and not was_credentials_valid:
        row.enable_stk_push = True
        update_fields.append("enable_stk_push")
    elif row.enable_stk_push and not public_callback:
        # Still allow credentials save on localhost; just keep STK toggle honest.
        pass
    row.save(update_fields=update_fields)
    _invalidate_daraja_settings_cache()
    invalidate_daraja_access_token_cache()
    return get_daraja_settings()


def set_daraja_environment(*, environment: str) -> CompanyDarajaSettings:
    from shops.deploy_profile import hosted_env_overrides

    if "environment" in hosted_env_overrides():
        raise ValidationError(
            "Daraja environment on hosted is set by DARAJA_ENVIRONMENT in server .env."
        )
    env = (environment or "").strip().lower()
    if env not in {choice.value for choice in DarajaEnvironment}:
        raise ValidationError("Choose Sandbox or Production.")
    row = get_daraja_settings_db()
    row.environment = env
    update_fields = ["environment", "updated_at"]
    if env == DarajaEnvironment.SANDBOX and row.stk_provider in (
        StkProvider.NEXUS,
        "nexus_rushtech",
    ):
        row.stk_provider = StkProvider.DARAJA
        update_fields.append("stk_provider")
    row.save(update_fields=update_fields)
    _invalidate_daraja_settings_cache()
    return get_daraja_settings()


def set_stk_provider(*, provider: str) -> CompanyDarajaSettings:
    from shops.deploy_profile import hosted_env_overrides

    if "stk_provider" in hosted_env_overrides():
        raise ValidationError(
            "STK provider on hosted is set by DARAJA_STK_PROVIDER in server .env."
        )
    value = (provider or "").strip().lower()
    if value == "nexus_rushtech":
        value = StkProvider.NEXUS
    allowed = {choice.value for choice in StkProvider}
    if value not in allowed:
        raise ValidationError("Choose a valid STK provider.")
    row = get_daraja_settings_db()
    if value == StkProvider.NEXUS and not get_daraja_settings().nexus_stk_allowed():
        raise ValidationError(
            "Sandbox uses Safaricom Daraja test credentials only. "
            "Switch to Production to use Nexus collections API."
        )
    if row.stk_provider != value:
        row.stk_provider = value
        row.last_error = ""
        row.save(update_fields=["stk_provider", "last_error", "updated_at"])
        _invalidate_daraja_settings_cache()
    return get_daraja_settings()


def update_nexus_stk_settings(
    *,
    nexus_api_key: str = "",
    nexus_collection_id: str = "",
    enable_stk_push=None,
) -> CompanyDarajaSettings:
    from shops.deploy_profile import hosted_nexus_credentials_locked
    from shops.nexus_stk import verify_nexus_collection_api_key

    if hosted_nexus_credentials_locked():
        raise ValidationError(
            "Nexus API key on hosted is loaded from NEXUS_API_KEY in server .env. "
            "Update that variable and restart the app."
        )

    effective = get_daraja_settings()
    row = get_daraja_settings_db()
    if not effective.nexus_stk_allowed():
        raise ValidationError(
            "Nexus collections API is not available in Sandbox. "
            "Use Safaricom Daraja test credentials or switch to Production."
        )
    key = (nexus_api_key or "").strip() or (effective.nexus_api_key or "").strip()
    if not key:
        raise ValidationError("Nexus collection API key is required.")

    try:
        verified = verify_nexus_collection_api_key(key)
    except ValidationError as exc:
        row.nexus_key_verified = False
        row.nexus_key_checked_at = timezone.now()
        row.last_error = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        if enable_stk_push is True:
            row.enable_stk_push = False
        row.save(
            update_fields=[
                "nexus_key_verified",
                "nexus_key_checked_at",
                "last_error",
                "enable_stk_push",
                "updated_at",
            ]
        )
        _invalidate_daraja_settings_cache()
        raise

    row.stk_provider = StkProvider.NEXUS
    if (nexus_api_key or "").strip():
        row.nexus_api_key = key
    collection_id = (nexus_collection_id or "").strip()
    if collection_id:
        row.nexus_collection_id = collection_id
    elif verified.get("collection_id"):
        row.nexus_collection_id = verified["collection_id"]
    row.nexus_key_verified = True
    row.nexus_key_checked_at = timezone.now()
    row.last_error = ""
    update_fields = [
        "stk_provider",
        "nexus_api_key",
        "nexus_collection_id",
        "nexus_key_verified",
        "nexus_key_checked_at",
        "last_error",
        "updated_at",
    ]
    if enable_stk_push is not None:
        row.enable_stk_push = bool(enable_stk_push)
        update_fields.append("enable_stk_push")
    elif not row.enable_stk_push:
        row.enable_stk_push = True
        update_fields.append("enable_stk_push")
    row.save(update_fields=update_fields)
    _invalidate_daraja_settings_cache()
    return get_daraja_settings()


def get_developer_payment_settings() -> CompanyDeveloperPaymentSettings:
    # Not cached as a model instance: LocMemCache survives Django TestCase
    # rollbacks and setUp deletes, which breaks get_or_create + save flows.
    # One row read per HTML request is cheap next to floor queries.
    settings_row, _ = CompanyDeveloperPaymentSettings.objects.get_or_create(pk=1)
    return settings_row


def _money_amount(value, *, field_label: str) -> Decimal:
    raw = str(value if value is not None else "").strip().replace(",", "")
    if not raw:
        return Decimal("0.00")
    try:
        amount = Decimal(raw)
    except (InvalidOperation, TypeError) as exc:
        raise ValidationError(f"Enter a valid {field_label} amount.") from exc
    if amount < 0:
        raise ValidationError(f"{field_label} cannot be negative.")
    return amount.quantize(Decimal("0.01"))


def _add_months(when, months: int):
    import calendar

    year = when.year + (when.month - 1 + months) // 12
    month = (when.month - 1 + months) % 12 + 1
    day = min(when.day, calendar.monthrange(year, month)[1])
    return when.replace(year=year, month=month, day=day)


def developer_payment_next_due_at(settings_row: CompanyDeveloperPaymentSettings | None = None):
    row = settings_row or get_developer_payment_settings()
    if row.last_paid_at is None:
        return None
    cadence = row.prompt_cadence or DeveloperPaymentCadence.MONTHLY
    months = {
        DeveloperPaymentCadence.MONTHLY: 1,
        DeveloperPaymentCadence.QUARTERLY: 3,
        DeveloperPaymentCadence.SEMI_ANNUALLY: 6,
        DeveloperPaymentCadence.ANNUALLY: 12,
    }.get(cadence, 1)
    return _add_months(row.last_paid_at, months)


def developer_payment_is_due(settings_row: CompanyDeveloperPaymentSettings | None = None) -> bool:
    row = settings_row or get_developer_payment_settings()
    if not row.prompts_enabled:
        return False
    if row.total_amount() <= 0:
        return False
    if row.last_paid_at is None:
        return True
    next_due = developer_payment_next_due_at(row)
    if next_due is None:
        return True
    return timezone.now() >= next_due


def developer_payment_line_items(settings_row: CompanyDeveloperPaymentSettings | None = None) -> list[dict]:
    row = settings_row or get_developer_payment_settings()
    items = [
        {
            "key": "system",
            "label": "System subscription",
            "amount": row.system_subscription_amount or Decimal("0"),
        },
        {
            "key": "whatsapp",
            "label": "WhatsApp subscription",
            "amount": row.whatsapp_subscription_amount or Decimal("0"),
        },
        {
            "key": "hosting",
            "label": "Hosting subscription",
            "amount": row.hosting_subscription_amount or Decimal("0"),
        },
    ]
    return [item for item in items if item["amount"] > 0]


def developer_payment_settings_as_dict(
    settings_row: CompanyDeveloperPaymentSettings | None = None,
) -> dict:
    row = settings_row or get_developer_payment_settings()
    total = row.total_amount()
    next_due = developer_payment_next_due_at(row)
    return {
        "prompts_enabled": bool(row.prompts_enabled),
        "system_subscription_amount": str(row.system_subscription_amount or Decimal("0")),
        "whatsapp_subscription_amount": str(
            row.whatsapp_subscription_amount or Decimal("0")
        ),
        "hosting_subscription_amount": str(
            row.hosting_subscription_amount or Decimal("0")
        ),
        "prompt_cadence": row.prompt_cadence,
        "prompt_cadence_label": row.get_prompt_cadence_display(),
        "popup_location": row.popup_location,
        "popup_location_label": row.get_popup_location_display(),
        "allow_dismiss": bool(row.allow_dismiss),
        "last_paid_at": row.last_paid_at,
        "last_mpesa_receipt": row.last_mpesa_receipt or "",
        "next_due_at": next_due,
        "is_due": developer_payment_is_due(row),
        "total_amount": str(total),
        "line_items": [
            {"key": item["key"], "label": item["label"], "amount": str(item["amount"])}
            for item in developer_payment_line_items(row)
        ],
    }


def update_developer_payment_settings(
    *,
    prompts_enabled: bool | None = None,
    system_subscription_amount=None,
    whatsapp_subscription_amount=None,
    hosting_subscription_amount=None,
    prompt_cadence: str = "",
    popup_location: str = "",
    allow_dismiss: bool | None = None,
) -> CompanyDeveloperPaymentSettings:
    row = get_developer_payment_settings()
    update_fields = ["updated_at"]

    if prompts_enabled is not None:
        row.prompts_enabled = bool(prompts_enabled)
        update_fields.append("prompts_enabled")

    if system_subscription_amount is not None:
        row.system_subscription_amount = _money_amount(
            system_subscription_amount, field_label="System subscription"
        )
        update_fields.append("system_subscription_amount")
    if whatsapp_subscription_amount is not None:
        row.whatsapp_subscription_amount = _money_amount(
            whatsapp_subscription_amount, field_label="WhatsApp subscription"
        )
        update_fields.append("whatsapp_subscription_amount")
    if hosting_subscription_amount is not None:
        row.hosting_subscription_amount = _money_amount(
            hosting_subscription_amount, field_label="Hosting subscription"
        )
        update_fields.append("hosting_subscription_amount")

    cadence = (prompt_cadence or "").strip()
    if cadence:
        valid = {choice.value for choice in DeveloperPaymentCadence}
        if cadence not in valid:
            raise ValidationError("Choose a valid payment prompt schedule.")
        row.prompt_cadence = cadence
        update_fields.append("prompt_cadence")

    location = (popup_location or "").strip()
    if location:
        valid = {choice.value for choice in DeveloperPaymentPopupLocation}
        if location not in valid:
            raise ValidationError("Choose where the payment popup should appear.")
        row.popup_location = location
        update_fields.append("popup_location")

    if allow_dismiss is not None:
        row.allow_dismiss = bool(allow_dismiss)
        update_fields.append("allow_dismiss")

    row.save(update_fields=update_fields)
    return get_developer_payment_settings()


def mark_developer_subscription_paid(
    *,
    mpesa_receipt: str = "",
    paid_at=None,
) -> CompanyDeveloperPaymentSettings:
    row = get_developer_payment_settings()
    row.last_paid_at = paid_at or timezone.now()
    row.last_mpesa_receipt = (mpesa_receipt or "").strip()[:40]
    row.save(update_fields=["last_paid_at", "last_mpesa_receipt", "updated_at"])
    return get_developer_payment_settings()


def developer_payment_prompt_for_request(request) -> dict | None:
    """Return popup payload when a developer subscription prompt should show."""
    if request is None:
        return None
    path = getattr(request, "path", "") or ""
    match = getattr(request, "resolver_match", None)
    if match and match.url_name in {
        "settings",
        "settings_section",
        "role_settings",
        "role_settings_section",
    }:
        return None
    # Path fallback covers any settings page (role-scoped, shop-level, or
    # legacy flat URLs) even when resolver_match is not populated yet.
    if "/settings/" in f"{path.rstrip('/')}/":
        return None
    if path.startswith("/employees/login") or path.startswith("/employees/register"):
        return None

    row = get_developer_payment_settings()
    if not developer_payment_is_due(row):
        return None

    from employees.access import SESSION_PROFILE_KEY, get_employee_meta_for_request
    from employees.models import EmployeeStatus
    from shops.session import resolve_portal_shop

    is_shop = resolve_portal_shop(request) is not None
    meta = get_employee_meta_for_request(request) or request.session.get(
        SESSION_PROFILE_KEY
    ) or {}
    is_employee = (
        not is_shop
        and meta.get("status") == EmployeeStatus.ACTIVE
        and bool(meta.get("role"))
    )

    location = row.popup_location or DeveloperPaymentPopupLocation.BOTH
    if location == DeveloperPaymentPopupLocation.SHOP and not is_shop:
        return None
    if location == DeveloperPaymentPopupLocation.EMPLOYEE and not is_employee:
        return None
    if location == DeveloperPaymentPopupLocation.BOTH and not (is_shop or is_employee):
        return None

    dismiss_until = request.session.get("developer_payment_dismiss_until")
    if row.allow_dismiss and dismiss_until:
        try:
            from django.utils.dateparse import parse_datetime

            until = parse_datetime(str(dismiss_until))
            if until is not None and timezone.is_naive(until):
                until = timezone.make_aware(until, timezone.get_current_timezone())
            if until is not None and timezone.now() < until:
                return None
        except Exception:
            pass

    payload = developer_payment_settings_as_dict(row)
    payload["auto_open"] = True
    payload["stk_ready"] = False
    try:
        from shops.daraja_stk import stk_ready

        payload["stk_ready"] = bool(stk_ready())
    except Exception:
        payload["stk_ready"] = False
    return payload


def get_company_profile() -> CompanyProfile:
    profile_row, _ = CompanyProfile.objects.get_or_create(pk=1)
    return profile_row


def normalize_main_website_domain(value: str) -> str:
    """Normalize apex domain input: strip scheme, path, port, and leading www."""
    from urllib.parse import urlparse

    raw = (value or "").strip().lower()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"https://{raw}"
    parsed = urlparse(raw)
    host = (parsed.hostname or "").strip().lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def main_website_host_matches(request_host: str, configured_domain: str) -> bool:
    """True when the request host is the configured apex domain or its www variant."""
    host = (request_host or "").split(":")[0].strip().lower()
    domain = normalize_main_website_domain(configured_domain)
    if not host or not domain:
        return False
    if host.startswith("www."):
        host = host[4:]
    return host == domain


def get_main_website_shop():
    """Return the active shop selected as the company main website, or None."""
    profile = get_company_profile()
    shop = getattr(profile, "main_website_shop", None)
    if shop is None:
        return None
    if shop.is_hidden or shop.is_suspended:
        return None
    return shop


def update_main_website_settings(*, shop_id=None, domain: str = "") -> CompanyProfile:
    """Persist which shop catalogue appears on the main (apex) domain."""
    profile = get_company_profile()
    cleaned_domain = normalize_main_website_domain(domain)
    shop = None
    if shop_id not in (None, "", 0, "0"):
        try:
            shop = Shop.objects.get(
                pk=int(shop_id),
                is_hidden=False,
                is_suspended=False,
            )
        except (TypeError, ValueError, Shop.DoesNotExist) as exc:
            raise ValidationError("Select an active shop for the main website.") from exc
    profile.main_website_shop = shop
    profile.main_website_domain = cleaned_domain
    profile.save(update_fields=["main_website_shop", "main_website_domain", "updated_at"])
    return profile


def get_company_theme() -> str:
    """Return the active company brand theme slug (cached)."""
    from .themes import DEFAULT_COMPANY_THEME, normalize_company_theme

    cached = cache.get(COMPANY_THEME_CACHE_KEY)
    if cached is not None:
        return normalize_company_theme(cached)
    try:
        raw = getattr(get_company_profile(), "theme", "") or ""
    except DatabaseError:
        return DEFAULT_COMPANY_THEME
    theme = normalize_company_theme(raw)
    cache.set(COMPANY_THEME_CACHE_KEY, theme, COMPANY_THEME_CACHE_TIMEOUT)
    return theme


def set_company_theme(*, theme: str) -> str:
    """Persist and return the selected company brand theme."""
    from .themes import COMPANY_THEME_SLUGS

    slug = (theme or "").strip().lower()
    if slug not in COMPANY_THEME_SLUGS:
        raise ValidationError("Choose a valid company theme.")
    profile = get_company_profile()
    profile.theme = slug
    profile.save(update_fields=["theme", "updated_at"])
    cache.set(COMPANY_THEME_CACHE_KEY, slug, COMPANY_THEME_CACHE_TIMEOUT)
    return slug


def get_theme_for_shop(shop: Shop | None = None) -> str:
    """Effective brand theme for a shop (shop override, else company)."""
    from .themes import COMPANY_THEME_SLUGS, normalize_company_theme

    if shop is not None:
        raw = (getattr(shop, "theme", None) or "").strip().lower()
        if raw in COMPANY_THEME_SLUGS:
            return raw
    return normalize_company_theme(get_company_theme())


def set_shop_theme(*, shop: Shop, theme: str = "") -> dict:
    """Set per-shop theme. Blank / 'company' clears the override."""
    from .themes import COMPANY_THEME_BY_SLUG, COMPANY_THEME_SLUGS

    raw = (theme or "").strip().lower()
    if raw in ("", "company", "default", "company-default"):
        slug = ""
    elif raw in COMPANY_THEME_SLUGS:
        slug = raw
    else:
        raise ValidationError("Choose a valid shop theme.")

    shop.theme = slug
    shop.save(update_fields=["theme", "updated_at"])
    effective = get_theme_for_shop(shop)
    meta = COMPANY_THEME_BY_SLUG.get(effective) or {}
    return {
        "shop_theme": slug,
        "using_company_theme": not bool(slug),
        "theme": effective,
        "label": meta.get("label") or effective,
        "summary": meta.get("summary") or "",
    }


def resolve_theme_for_request(request, *, shop: Shop | None = None) -> str:
    """Resolve brand theme for the current request (shop floor → shop theme)."""
    target = shop
    if target is None:
        match = getattr(request, "resolver_match", None)
        kwargs = getattr(match, "kwargs", None) or {}
        shop_id = kwargs.get("shop_id")
        if shop_id not in (None, ""):
            try:
                target = Shop.objects.only("theme").filter(pk=int(shop_id)).first()
            except (TypeError, ValueError):
                target = None
    return get_theme_for_shop(target)


def get_company_display_name() -> str:
    """Company profile name for branding, with MY-SHOP as fallback."""
    cached_name = cache.get(COMPANY_DISPLAY_NAME_CACHE_KEY)
    if cached_name is not None:
        return cached_name
    try:
        name = (get_company_profile().name or "").strip()
    except DatabaseError:
        return DEFAULT_COMPANY_NAME
    display_name = name or DEFAULT_COMPANY_NAME
    cache.set(
        COMPANY_DISPLAY_NAME_CACHE_KEY,
        display_name,
        COMPANY_DISPLAY_NAME_CACHE_TIMEOUT,
    )
    return display_name


def validate_company_profile_payload(data, files, *, existing: CompanyProfile) -> dict:
    name = (data.get("name") or "").strip()
    phone_number = (data.get("phone_number") or "").strip()
    email = (data.get("email") or "").strip()
    location = (data.get("location") or "").strip()
    logo = files.get("logo")
    remove_logo = (data.get("remove_logo") or "").strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )

    errors = []
    cleaned = {}

    if not name:
        errors.append("Company name is required.")
    else:
        cleaned["name"] = name.upper()

    if not phone_number:
        errors.append("Company phone number is required.")
    elif not PHONE_RE.match(phone_number):
        errors.append("Enter a valid company phone number.")
    else:
        cleaned["phone_number"] = phone_number.upper()

    if not email:
        errors.append("Company email is required.")
    else:
        email_value = email.lower()
        try:
            validate_email(email_value)
        except ValidationError:
            errors.append("Enter a valid company email.")
        else:
            cleaned["email"] = email_value

    if not location:
        errors.append("Company location is required.")
    else:
        cleaned["location"] = location.upper()

    if logo:
        if logo.content_type not in ALLOWED_IMAGE_TYPES:
            errors.append("Company logo must be JPG, PNG, WEBP, or GIF.")
        elif logo.size > MAX_IMAGE_BYTES:
            errors.append("Company logo must be 5 MB or smaller.")
        else:
            cleaned["logo"] = logo
    elif remove_logo and existing.logo:
        cleaned["remove_logo"] = True

    if errors:
        raise ValidationError(errors)

    return cleaned


def update_company_profile(data, files) -> CompanyProfile:
    profile_row = get_company_profile()
    cleaned = validate_company_profile_payload(data, files, existing=profile_row)

    profile_row.name = cleaned["name"]
    profile_row.phone_number = cleaned["phone_number"]
    profile_row.email = cleaned["email"]
    profile_row.location = cleaned["location"]

    update_fields = ["name", "phone_number", "email", "location", "updated_at"]

    if cleaned.get("logo"):
        if profile_row.logo:
            profile_row.logo.delete(save=False)
        profile_row.logo = cleaned["logo"]
        update_fields.append("logo")
    elif cleaned.get("remove_logo"):
        if profile_row.logo:
            profile_row.logo.delete(save=False)
        profile_row.logo = None
        update_fields.append("logo")

    profile_row.save(update_fields=update_fields)
    cache.delete(COMPANY_DISPLAY_NAME_CACHE_KEY)
    return profile_row


def _shop_profile_field(data, shop_id: int, field: str, default: str = "") -> str:
    return (data.get(f"shop_{shop_id}_{field}") or default).strip()


def list_shop_profile_rows(*, shops=None, post=None) -> list[dict]:
    """Active shops with profile fields for the company profile settings page."""
    shops = shops if shops is not None else list_active_shops()
    rows = []
    for shop in shops:
        if post is not None:
            name = _shop_profile_field(post, shop.pk, "name", shop.name)
            location = _shop_profile_field(post, shop.pk, "location", shop.location)
            email = _shop_profile_field(post, shop.pk, "email", shop.email).lower()
            phone_number = _shop_profile_field(
                post, shop.pk, "phone_number", shop.phone_number
            ).upper()
            remove_image = _shop_profile_field(post, shop.pk, "remove_image").lower() in (
                "1",
                "true",
                "on",
                "yes",
            )
        else:
            name = shop.name
            location = shop.location
            email = shop.email
            phone_number = shop.phone_number
            remove_image = False

        rows.append(
            {
                "shop": shop,
                "shop_id": shop.pk,
                "name": name,
                "location": location,
                "email": email,
                "phone_number": phone_number,
                "has_image": bool(shop.image) and not remove_image,
                "image_url": shop.image.url if shop.image else "",
                "remove_image": remove_image,
            }
        )
    return rows


def validate_shop_profile_payload(data, files, *, shop: Shop) -> dict:
    """Validate branch contact/branding fields (no login code or password)."""
    name = _shop_profile_field(data, shop.pk, "name")
    location = _shop_profile_field(data, shop.pk, "location")
    email = _shop_profile_field(data, shop.pk, "email")
    phone_number = _shop_profile_field(data, shop.pk, "phone_number")
    image = files.get(f"shop_{shop.pk}_image") if files is not None else None
    remove_image = _shop_profile_field(data, shop.pk, "remove_image").lower() in (
        "1",
        "true",
        "on",
        "yes",
    )

    errors = []
    cleaned = {"shop": shop}

    if not name:
        errors.append(f"{shop.name}: branch name is required.")
    else:
        cleaned["name"] = name.upper()

    if not location:
        errors.append(f"{shop.name}: branch location is required.")
    else:
        cleaned["location"] = location.upper()

    if not email:
        errors.append(f"{shop.name}: branch email is required.")
    else:
        email_value = email.lower()
        try:
            validate_email(email_value)
        except ValidationError:
            errors.append(f"{shop.name}: enter a valid branch email.")
        else:
            cleaned["email"] = email_value

    if not phone_number:
        errors.append(f"{shop.name}: branch phone number is required.")
    elif not PHONE_RE.match(phone_number):
        errors.append(f"{shop.name}: enter a valid branch phone number.")
    else:
        cleaned["phone_number"] = phone_number.upper()

    if image:
        if image.content_type not in ALLOWED_IMAGE_TYPES:
            errors.append(f"{shop.name}: branch image must be JPG, PNG, WEBP, or GIF.")
        elif image.size > MAX_IMAGE_BYTES:
            errors.append(f"{shop.name}: branch image must be 5 MB or smaller.")
        else:
            cleaned["image"] = image
    elif remove_image and shop.image:
        cleaned["remove_image"] = True

    if errors:
        raise ValidationError(errors)

    return cleaned


def update_shop_profile(shop: Shop, cleaned: dict) -> Shop:
    shop.name = cleaned["name"]
    shop.location = cleaned["location"]
    shop.email = cleaned["email"]
    shop.phone_number = cleaned["phone_number"]

    update_fields = ["name", "location", "email", "phone_number", "updated_at"]

    if cleaned.get("image"):
        if shop.image:
            shop.image.delete(save=False)
        shop.image = cleaned["image"]
        update_fields.append("image")
    elif cleaned.get("remove_image"):
        if shop.image:
            shop.image.delete(save=False)
        shop.image = None
        update_fields.append("image")

    shop.save(update_fields=update_fields)
    return shop


def update_company_and_shop_profiles(data, files, *, shops=None) -> CompanyProfile:
    """Save company profile defaults, then each active shop's profile."""
    shops = shops if shops is not None else list_active_shops()
    errors = []
    company_cleaned = None
    try:
        company_cleaned = validate_company_profile_payload(
            data, files, existing=get_company_profile()
        )
    except ValidationError as exc:
        errors.extend(exc.messages if hasattr(exc, "messages") else [str(exc)])

    shop_cleaned = []
    for shop in shops:
        try:
            shop_cleaned.append(validate_shop_profile_payload(data, files, shop=shop))
        except ValidationError as exc:
            errors.extend(exc.messages if hasattr(exc, "messages") else [str(exc)])

    if errors:
        raise ValidationError(errors)

    with transaction.atomic():
        profile_row = get_company_profile()
        profile_row.name = company_cleaned["name"]
        profile_row.phone_number = company_cleaned["phone_number"]
        profile_row.email = company_cleaned["email"]
        profile_row.location = company_cleaned["location"]
        update_fields = ["name", "phone_number", "email", "location", "updated_at"]

        if company_cleaned.get("logo"):
            if profile_row.logo:
                profile_row.logo.delete(save=False)
            profile_row.logo = company_cleaned["logo"]
            update_fields.append("logo")
        elif company_cleaned.get("remove_logo"):
            if profile_row.logo:
                profile_row.logo.delete(save=False)
            profile_row.logo = None
            update_fields.append("logo")

        profile_row.save(update_fields=update_fields)
        cache.delete(COMPANY_DISPLAY_NAME_CACHE_KEY)

        for cleaned in shop_cleaned:
            update_shop_profile(cleaned["shop"], cleaned)

    return profile_row


def sync_require_mpesa_reference_on_confirm_to_shops(
    *, enabled: bool | None = None
) -> int:
    """
    Copy company compulsory-reference setting onto shop receipt overrides.

    Shops with override_receipt keep their own receipt flags; without this sync,
    turning the company toggle on leaves those shops stuck on the old False value.
    """
    company = get_company_pos_settings()
    value = (
        bool(company.require_mpesa_reference_on_confirm)
        if enabled is None
        else bool(enabled)
    )
    updated = (
        ShopPosSettings.objects.filter(override_receipt=True)
        .exclude(require_mpesa_reference_on_confirm=value)
        .update(require_mpesa_reference_on_confirm=value)
    )
    if updated:
        _invalidate_pos_settings_cache()
    return int(updated)


def _sync_items_to_stock_mode(before: bool, row: CompanyPosSettings) -> None:
    """When the company default flips, items with no manual pick follow it."""
    if bool(row.enable_stock_tracking) == before:
        return
    from items.models import Item
    from items.services import (
        backfill_item_sale_stock,
        sync_sale_tracking_defaults,
    )

    sync_sale_tracking_defaults()
    if not row.enable_stock_tracking:
        return
    # Tracking just switched on — reconcile receipt lines that sold while
    # the default was off and never moved stock.
    for item in Item.objects.filter(
        sale_tracking_custom=False, is_suspended=False
    ):
        backfill_item_sale_stock(item)


def set_company_pos_setting(*, field: str, enabled: bool) -> CompanyPosSettings:
    if field in STOCK_MODE_FIELDS:
        _invalidate_pos_settings_cache()
        settings_row, _ = CompanyPosSettings.objects.get_or_create(pk=1)
        tracking_before = bool(settings_row.enable_stock_tracking)
        changed = _apply_stock_mode(settings_row, field, enabled)
        if changed:
            settings_row.save(update_fields=[*changed, "updated_at"])
        _invalidate_pos_settings_cache()
        _sync_items_to_stock_mode(tracking_before, settings_row)
        return get_company_pos_settings()
    if field in ("enable_stock_tracking", "enable_shelf_mode"):
        # Raw stock-flag writes must not leave a state the one-of stock-mode
        # toggles cannot represent (both off = no stock mode at all).
        _invalidate_pos_settings_cache()
        settings_row, _ = CompanyPosSettings.objects.get_or_create(pk=1)
        tracking_before = bool(settings_row.enable_stock_tracking)
        tracking = (
            bool(enabled)
            if field == "enable_stock_tracking"
            else bool(settings_row.enable_stock_tracking)
        )
        shelf = (
            bool(enabled)
            if field == "enable_shelf_mode"
            else bool(settings_row.enable_shelf_mode)
        )
        if not (tracking or shelf):
            raise ValidationError(
                "One stock mode must stay on. Turn on another mode instead."
            )
        setattr(settings_row, field, bool(enabled))
        settings_row.save(update_fields=[field, "updated_at"])
        _invalidate_pos_settings_cache()
        _sync_items_to_stock_mode(tracking_before, settings_row)
        return get_company_pos_settings()
    if field not in POS_SETTING_FIELDS:
        raise ValidationError("Unknown POS setting.")
    _invalidate_pos_settings_cache()
    settings_row, _ = CompanyPosSettings.objects.get_or_create(pk=1)
    setattr(settings_row, field, bool(enabled))
    settings_row.save(update_fields=[field, "updated_at"])
    if field == "require_mpesa_reference_on_confirm":
        sync_require_mpesa_reference_on_confirm_to_shops(enabled=bool(enabled))
    _invalidate_pos_settings_cache()
    return get_company_pos_settings()


def set_company_tax_percent(*, percent) -> CompanyPosSettings:
    try:
        rate = Decimal(str(percent).strip())
    except (InvalidOperation, AttributeError, TypeError, ValueError) as exc:
        raise ValidationError("Enter a valid tax percentage.") from exc
    if rate < 0 or rate > Decimal("100"):
        raise ValidationError("Tax percentage must be between 0 and 100.")
    settings_row = get_company_pos_settings()
    settings_row.tax_percent = rate.quantize(Decimal("0.01"))
    settings_row.save(update_fields=["tax_percent", "updated_at"])
    _invalidate_pos_settings_cache()
    return settings_row


def set_company_delivery_amount(*, amount) -> CompanyPosSettings:
    try:
        fee = Decimal(str(amount).strip() or "0")
    except (InvalidOperation, AttributeError, TypeError, ValueError) as exc:
        raise ValidationError("Enter a valid delivery amount.") from exc
    if fee < 0:
        raise ValidationError("Delivery amount cannot be negative.")
    settings_row = get_company_pos_settings()
    settings_row.delivery_amount = fee.quantize(Decimal("0.01"))
    settings_row.save(update_fields=["delivery_amount", "updated_at"])
    _invalidate_pos_settings_cache()
    return settings_row


# Session idle timeouts are company-wide only — never overridable per shop.
SESSION_TIMEOUT_MAX_MINUTES = 60 * 24 * 30  # 30 days


def _clean_session_timeout_minutes(value) -> int:
    try:
        minutes = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValidationError("Enter a valid number of minutes.") from exc
    if minutes < 1 or minutes > SESSION_TIMEOUT_MAX_MINUTES:
        raise ValidationError(
            "Session timeout must be between 1 and 43200 minutes (30 days)."
        )
    return minutes


def set_employee_session_timeout_minutes(*, minutes) -> CompanyPosSettings:
    cleaned = _clean_session_timeout_minutes(minutes)
    settings_row = get_company_pos_settings()
    settings_row.employee_session_timeout_minutes = cleaned
    settings_row.save(
        update_fields=["employee_session_timeout_minutes", "updated_at"]
    )
    _invalidate_pos_settings_cache()
    return settings_row


def set_shop_session_timeout_minutes(*, minutes) -> CompanyPosSettings:
    cleaned = _clean_session_timeout_minutes(minutes)
    settings_row = get_company_pos_settings()
    settings_row.shop_session_timeout_minutes = cleaned
    settings_row.save(
        update_fields=["shop_session_timeout_minutes", "updated_at"]
    )
    _invalidate_pos_settings_cache()
    return settings_row


def employee_idle_timeout_seconds() -> int | None:
    """Idle limit for employee sessions, or None when the timeout is off."""
    row = get_company_pos_settings()
    if not getattr(row, "enable_employee_session_timeout", False):
        return None
    minutes = int(getattr(row, "employee_session_timeout_minutes", 0) or 0)
    return minutes * 60 if minutes > 0 else None


def shop_idle_timeout_seconds() -> int | None:
    """Idle limit for shop portal sessions, or None when the timeout is off."""
    row = get_company_pos_settings()
    if not getattr(row, "enable_shop_session_timeout", False):
        return None
    minutes = int(getattr(row, "shop_session_timeout_minutes", 0) or 0)
    return minutes * 60 if minutes > 0 else None


def set_receipt_paper_width(*, width: str) -> CompanyPosSettings:
    value = (width or "").strip()
    if value not in RECEIPT_PAPER_WIDTHS:
        raise ValidationError("Choose 80 mm or 58 mm receipt paper.")
    settings_row = get_company_pos_settings()
    settings_row.receipt_paper_width = value
    settings_row.save(update_fields=["receipt_paper_width", "updated_at"])
    _invalidate_pos_settings_cache()
    return settings_row


def set_receipt_font_style(*, size: str, weight: str) -> CompanyPosSettings:
    size_value = (size or "").strip().lower()
    weight_value = (weight or "").strip().lower()
    if size_value not in RECEIPT_FONT_SIZES:
        raise ValidationError("Choose a valid receipt font size.")
    if weight_value not in RECEIPT_FONT_WEIGHTS:
        raise ValidationError("Choose a valid receipt font boldness.")
    settings_row = get_company_pos_settings()
    settings_row.receipt_font_size = size_value
    settings_row.receipt_font_weight = weight_value
    settings_row.save(
        update_fields=["receipt_font_size", "receipt_font_weight", "updated_at"]
    )
    _invalidate_pos_settings_cache()
    return settings_row


def receipt_font_style(settings_row: CompanyPosSettings | None = None) -> dict:
    row = settings_row or get_company_pos_settings()
    size = row.receipt_font_size if row.receipt_font_size in RECEIPT_FONT_SIZES else "medium"
    weight = (
        row.receipt_font_weight
        if row.receipt_font_weight in RECEIPT_FONT_WEIGHTS
        else "regular"
    )
    return {
        "size": size,
        "weight": weight,
        "size_px_80": RECEIPT_FONT_SIZE_PX[size]["80"],
        "size_px_58": RECEIPT_FONT_SIZE_PX[size]["58"],
        "weight_css": RECEIPT_FONT_WEIGHT_CSS[weight],
    }


def _normalize_website_url(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"https://{raw}"
    if not WEBSITE_URL_RE.match(raw):
        raise ValidationError("Enter a valid website URL (e.g. https://example.com).")
    if len(raw) > 255:
        raise ValidationError("Website URL is too long.")
    return raw


def set_receipt_qr_settings(
    *,
    enabled: bool,
    content: str = "website",
    website: str = "",
) -> CompanyPosSettings:
    content_value = (content or "").strip().lower() or "website"
    if content_value not in RECEIPT_QR_CONTENTS:
        raise ValidationError("Choose company website or receipt details for the QR code.")

    settings_row = get_company_pos_settings()
    website_value = (settings_row.receipt_qr_website or "").strip()
    if enabled and content_value == "website":
        website_value = _normalize_website_url(website)
        if not website_value:
            raise ValidationError("Enter the company website URL for the QR code.")
    elif (website or "").strip():
        website_value = _normalize_website_url(website)

    settings_row.enable_receipt_qr = bool(enabled)
    settings_row.receipt_qr_content = content_value
    settings_row.receipt_qr_website = website_value
    settings_row.save(
        update_fields=[
            "enable_receipt_qr",
            "receipt_qr_content",
            "receipt_qr_website",
            "updated_at",
        ]
    )
    _invalidate_pos_settings_cache()
    return settings_row


def set_maintainer_phone(*, phone_number: str = "") -> CompanyPosSettings:
    raw = (phone_number or "").strip()
    if raw and not PHONE_RE.match(raw):
        raise ValidationError("Enter a valid maintainer phone number.")
    settings_row = get_company_pos_settings()
    settings_row.maintainer_phone = raw
    settings_row.save(update_fields=["maintainer_phone", "updated_at"])
    _invalidate_pos_settings_cache()
    return settings_row


def set_return_notice_text(*, text: str = "") -> CompanyPosSettings:
    raw = (text or "").strip()[:200]
    if not raw:
        raise ValidationError("Enter the return-policy text to print on receipts.")
    settings_row = get_company_pos_settings()
    settings_row.return_notice_text = raw
    settings_row.save(update_fields=["return_notice_text", "updated_at"])
    _invalidate_pos_settings_cache()
    return settings_row


def receipt_details_qr_payload(
    *,
    receipt_number: str,
    kind_label: str,
    shop_name: str,
    client_name: str = "",
    total: str = "",
    date_label: str = "",
    payment: str = "",
) -> str:
    rows = [
        f"{get_company_display_name()} RECEIPT",
        f"No: {receipt_number}",
        f"Type: {kind_label}",
    ]
    if shop_name:
        rows.append(f"Shop: {shop_name}")
    if date_label:
        rows.append(f"Date: {date_label}")
    if client_name:
        rows.append(f"Client: {client_name}")
    if total:
        rows.append(f"Total: KSh {total}")
    if payment:
        rows.append(f"Paid: {payment}")
    return "\n".join(rows)


def qr_code_data_url(payload: str, *, box_size: int = 4, border: int = 1) -> str:
    text = (payload or "").strip()
    if not text:
        return ""
    try:
        import qrcode
    except ImportError as exc:
        raise ValidationError("QR code support is not installed.") from exc

    try:
        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=max(2, int(box_size)),
            border=max(1, int(border)),
        )
        qr.add_data(text)
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        return f"data:image/png;base64,{encoded}"
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError("Could not generate the QR code image.") from exc


def barcode_data_url(
    payload: str,
    *,
    module_width: float = 0.33,
    module_height: float = 12.0,
    write_text: bool = True,
) -> str:
    """Code128 barcode of `payload` as a PNG data URL (thermal-printer friendly)."""
    text = (payload or "").strip()
    if not text:
        return ""
    try:
        import barcode
        from barcode.writer import ImageWriter
    except ImportError as exc:
        raise ValidationError("Barcode support is not installed.") from exc

    try:
        code = barcode.get("code128", text, writer=ImageWriter())
        buffer = io.BytesIO()
        code.write(
            buffer,
            options={
                "module_width": max(0.2, float(module_width)),
                "module_height": max(6.0, float(module_height)),
                "quiet_zone": 2.0,
                "font_size": 8,
                "text_distance": 2.5,
                "write_text": bool(write_text),
            },
        )
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        return f"data:image/png;base64,{encoded}"
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError("Could not generate the barcode image.") from exc


def receipt_qr_for_settings(
    settings_row: CompanyPosSettings | None = None,
    *,
    preview: dict | None = None,
) -> dict:
    row = settings_row or get_company_pos_settings()
    enabled = bool(row.enable_receipt_qr)
    content = (
        row.receipt_qr_content
        if row.receipt_qr_content in RECEIPT_QR_CONTENTS
        else "website"
    )
    website = (row.receipt_qr_website or "").strip()
    preview = preview or {}
    cache_key = (
        f"{RECEIPT_QR_PREVIEW_CACHE_KEY}:"
        f"{int(enabled)}:{content}:{website}:"
        f"{preview.get('receipt_number') or ''}:"
        f"{preview.get('total') or ''}:"
        f"{preview.get('kind') or ''}"
    )
    cached = cache.get(cache_key)
    if isinstance(cached, dict):
        return cached

    payload = ""
    label = ""
    if enabled:
        if content == "website":
            payload = website
            label = "Scan for website"
        else:
            # Receipt content prints a Code128 barcode of the receipt number —
            # a scanner reads the number straight back for confirm-receipts.
            payload = (
                str(preview.get("receipt_number") or "").strip() or "RECEIPT"
            )
            label = "Scan to confirm"
    image = ""
    if payload:
        try:
            image = (
                qr_code_data_url(payload, box_size=6, border=2)
                if content == "website"
                else barcode_data_url(payload)
            )
        except ValidationError:
            image = ""
    result = {
        "enabled": enabled,
        "content": content,
        "website": website,
        "payload": payload,
        "label": label,
        "image_data_url": image,
        "ready": bool(image),
    }
    cache.set(cache_key, result, RECEIPT_QR_PREVIEW_CACHE_TTL)
    return result


def receipt_qr_for_receipt(receipt, settings_row: CompanyPosSettings | None = None) -> dict:
    row = settings_row or get_company_pos_settings()
    # Only hit the DB for QR flags when the caller did not pass settings
    # (cached POS settings can lag right after toggles in the settings UI).
    if settings_row is None:
        try:
            row.refresh_from_db(
                fields=["enable_receipt_qr", "receipt_qr_content", "receipt_qr_website"]
            )
        except Exception:
            row = get_company_pos_settings()
    if not row.enable_receipt_qr:
        return {
            "enabled": False,
            "content": row.receipt_qr_content or "website",
            "website": row.receipt_qr_website or "",
            "payload": "",
            "label": "",
            "image_data_url": "",
            "ready": False,
        }

    content = (
        row.receipt_qr_content
        if row.receipt_qr_content in RECEIPT_QR_CONTENTS
        else "website"
    )
    website = (row.receipt_qr_website or "").strip()
    if content == "website":
        payload = website
        label = "Scan for website"
    else:
        # Code128 barcode of the receipt number — scanned on the
        # confirm-receipts page it reads back exactly this number.
        payload = str(receipt.receipt_number or "").strip()
        label = "Scan to confirm"

    image = ""
    if payload:
        try:
            image = (
                qr_code_data_url(payload, box_size=6, border=2)
                if content == "website"
                else barcode_data_url(payload)
            )
        except ValidationError:
            image = ""
    return {
        "enabled": True,
        "content": content,
        "website": website,
        "payload": payload,
        "label": label,
        "image_data_url": image,
        "ready": bool(image),
    }


def _clean_receipt_format(value: str, *, label: str) -> str:
    cleaned = (value or "").strip().upper()
    if not cleaned:
        raise ValidationError(f"Enter a format for {label}.")
    if not RECEIPT_FORMAT_RE.match(cleaned):
        raise ValidationError(
            f"{label} format must be 1–8 letters or numbers (no spaces or symbols)."
        )
    return cleaned


def set_receipt_number_formats(
    *,
    sale: str | None = None,
    credit: str | None = None,
    quotation: str | None = None,
    trade_out: str | None = None,
    trade_in: str | None = None,
    gift: str | None = None,
) -> CompanyPosSettings:
    settings_row = get_company_pos_settings()
    updates = []
    if sale is not None:
        settings_row.receipt_format_sale = _clean_receipt_format(sale, label="Sale")
        updates.append("receipt_format_sale")
    if credit is not None:
        settings_row.receipt_format_credit = _clean_receipt_format(credit, label="Credit")
        updates.append("receipt_format_credit")
    if quotation is not None:
        settings_row.receipt_format_quotation = _clean_receipt_format(
            quotation, label="Quotation"
        )
        updates.append("receipt_format_quotation")
    if trade_out is not None:
        settings_row.receipt_format_trade_out = _clean_receipt_format(
            trade_out, label="Trade out"
        )
        updates.append("receipt_format_trade_out")
    if trade_in is not None:
        settings_row.receipt_format_trade_in = _clean_receipt_format(
            trade_in, label="Trade in"
        )
        updates.append("receipt_format_trade_in")
    if gift is not None:
        settings_row.receipt_format_gift = _clean_receipt_format(
            gift, label="Gift"
        )
        updates.append("receipt_format_gift")
    if not updates:
        raise ValidationError("No receipt formats to update.")
    settings_row.save(update_fields=[*updates, "updated_at"])
    _invalidate_pos_settings_cache()
    return settings_row


def receipt_format_for_kind(
    kind: str, settings_row: CompanyPosSettings | None = None
) -> str:
    row = settings_row or get_company_pos_settings()
    key = (kind or "").strip().lower()
    field = RECEIPT_FORMAT_FIELDS.get(key)
    if not field:
        return RECEIPT_FORMAT_DEFAULTS["sale"]
    value = (getattr(row, field, None) or RECEIPT_FORMAT_DEFAULTS.get(key, "R")).strip()
    return value.upper() or RECEIPT_FORMAT_DEFAULTS.get(key, "R")


def format_simple_doc_number(prefix: str, seq: int) -> str:
    """Build a short document code like S0001 / I0042 (4+ digit sequence)."""
    code = (prefix or "").strip().upper() or "R"
    n = max(1, int(seq or 1))
    width = 4 if n < 10000 else len(str(n))
    return f"{code}{n:0{width}d}"


def preview_receipt_number(
    *,
    kind: str,
    shop_id: int = 12,
    settings_row: CompanyPosSettings | None = None,
) -> str:
    del shop_id  # Preview is shop-agnostic; sequence is illustrative.
    prefix = receipt_format_for_kind(kind, settings_row)
    return format_simple_doc_number(prefix, 1)


# Canonical letters used when a converted receipt shows both kind codes in
# tallies: CS0005 (credit → sale), SC0007 (sale → credit), SG0003 (sale → gift).
RECEIPT_TALLY_LETTERS = {
    ShopReceiptKind.SALE: "S",
    ShopReceiptKind.CREDIT: "C",
    ShopReceiptKind.GIFT: "G",
    ShopReceiptKind.QUOTATION: "Q",
    ShopReceiptKind.TRADE_OUT: "T",
    ShopReceiptKind.TRADE_IN: "TI",
}
_TALLY_SEQ_RE = re.compile(r"(\d+)\s*$")
_TALLY_PREFIX_RE = re.compile(r"^([A-Za-z]+)")


def _receipt_number_sequence(number: str) -> str:
    match = _TALLY_SEQ_RE.search(number or "")
    return match.group(1) if match else (number or "").strip()


def _infer_receipt_source_kind(receipt, *, settings_row=None) -> str:
    """Best-effort original kind for receipts converted before
    ``converted_from_kind`` existed — read the stored number's prefix."""
    number = (getattr(receipt, "receipt_number", "") or "").strip().upper()
    match = _TALLY_PREFIX_RE.match(number)
    if not match:
        return ""
    prefix = match.group(1)
    kind = (getattr(receipt, "kind", "") or "").strip()
    if not kind or kind not in RECEIPT_FORMAT_FIELDS:
        return ""
    settings = settings_row
    if settings is None:
        shop = getattr(receipt, "shop", None)
        settings = (
            get_effective_pos_settings(shop)
            if shop is not None
            else get_company_pos_settings()
        )
    # The number keeps the format of the kind it was issued as — a prefix that
    # no longer matches the current kind marks a conversion.
    if prefix in {
        receipt_format_for_kind(kind, settings),
        RECEIPT_FORMAT_DEFAULTS.get(kind, ""),
    }:
        return ""
    for key in RECEIPT_FORMAT_FIELDS:
        if key == kind:
            continue
        if prefix in (
            receipt_format_for_kind(key, settings),
            RECEIPT_FORMAT_DEFAULTS.get(key),
        ):
            return key
    return ""


def receipt_tally_code(receipt, *, settings_row=None) -> str:
    """Document code for receipt lists and tallies.

    Converted receipts carry both kind letters plus the original sequence —
    CS0005 (credit → sale), SC0007 (sale → credit), SG0003 (sale → gift).
    Unconverted receipts show their stored number (e.g. S0005).
    """
    number = (getattr(receipt, "receipt_number", "") or "").strip()
    kind = (getattr(receipt, "kind", "") or "").strip()
    source = (getattr(receipt, "converted_from_kind", "") or "").strip()
    if not source:
        if getattr(receipt, "settled_from_credit", False):
            source = ShopReceiptKind.CREDIT
        elif getattr(receipt, "settled_from_trade", False):
            source = ShopReceiptKind.TRADE_OUT
    if not source:
        source = _infer_receipt_source_kind(
            receipt, settings_row=settings_row
        )
    if not source or source == kind:
        return number
    src = RECEIPT_TALLY_LETTERS.get(source)
    dst = RECEIPT_TALLY_LETTERS.get(kind)
    if not src or not dst:
        return number
    return f"{src}{dst}{_receipt_number_sequence(number)}"


def prepayment_doc_code(prepayment) -> str:
    """Tally code for a customer prepayment/advancement, e.g. A0007."""
    return format_simple_doc_number(
        DOC_NUMBER_PREFIX["prepayment"], getattr(prepayment, "pk", 0) or 0
    )


def _next_receipt_sequence(*, shop: Shop, kind: str, prefix: str) -> int:
    """
    Next sequence for shop+kind.

    Serializes on the shop row and caches the high-water mark so concurrent
    checkouts do not rescan every historical receipt number.
    """
    from .models import Shop, ShopReceipt

    prefix = (prefix or "").strip().upper()
    Shop.objects.select_for_update().filter(pk=shop.pk).only("pk").first()

    cache_key = f"receipt_seq:v1:{shop.pk}:{kind}:{prefix}"
    cached = cache.get(cache_key)
    if isinstance(cached, int) and cached >= 0:
        nxt = cached + 1
        cache.set(cache_key, nxt, timeout=60 * 60 * 24)
        return nxt

    max_seq = 0
    matched_prefix = False
    qs = ShopReceipt.objects.filter(shop=shop, kind=kind)
    if prefix:
        qs = qs.filter(receipt_number__istartswith=prefix)
    for raw in qs.values_list("receipt_number", flat=True).iterator(chunk_size=500):
        value = (raw or "").strip().upper()
        if prefix and value.startswith(prefix):
            suffix = value[len(prefix) :]
            if suffix.isdigit():
                matched_prefix = True
                max_seq = max(max_seq, int(suffix))
        elif value.isdigit():
            max_seq = max(max_seq, int(value))
    if not matched_prefix and max_seq == 0:
        max_seq = ShopReceipt.objects.filter(shop=shop, kind=kind).count()
    nxt = max_seq + 1
    cache.set(cache_key, nxt, timeout=60 * 60 * 24)
    return nxt


def _next_receipt_number(shop: Shop, *, kind: str) -> str:
    """Next short receipt code for this shop + kind (e.g. S0001)."""
    from .models import ShopReceipt

    prefix = receipt_format_for_kind(kind, get_effective_pos_settings(shop))
    cache_key = f"receipt_seq:v1:{shop.pk}:{kind}:{prefix}"
    seq = _next_receipt_sequence(shop=shop, kind=kind, prefix=prefix)
    # Guard against rare collisions (manual imports / format changes).
    for _ in range(10000):
        candidate = format_simple_doc_number(prefix, seq)
        if not ShopReceipt.objects.filter(shop=shop, receipt_number=candidate).exists():
            cache.set(cache_key, seq, timeout=60 * 60 * 24)
            return candidate
        seq += 1
    cache.set(cache_key, seq, timeout=60 * 60 * 24)
    # Extremely unlikely fallback.
    return format_simple_doc_number(prefix, seq)


DIGITS_RE = re.compile(r"^\d+$")
MPESA_COLLECTION_TYPES = ("paybill", "buy_goods", "send_money", "pochi")
MPESA_PHONE_DIGITS_RE = re.compile(r"^\d{9,12}$")


def _clean_mpesa_payment_payload(
    *,
    collection_type: str,
    business_number: str = "",
    account_number: str = "",
    till_number: str = "",
    phone_number: str = "",
) -> dict:
    kind = (collection_type or "").strip().lower()
    if kind and kind not in MPESA_COLLECTION_TYPES:
        raise ValidationError(
            "Choose Paybill, Buy Goods, Send Money, or Pochi la Biashara."
        )

    business = (business_number or "").strip()
    account = (account_number or "").strip().upper()
    till = (till_number or "").strip()
    phone = (phone_number or "").strip()

    if kind == "paybill":
        if business:
            if not DIGITS_RE.match(business):
                raise ValidationError("Business number must be digits only.")
            if len(business) > 8:
                raise ValidationError("Business number must be at most 8 digits.")
            if len(business) >= 5 and not (5 <= len(business) <= 8):
                raise ValidationError("Business number must be 5–8 digits.")
        if account and len(account) > 40:
            raise ValidationError("Account number is too long.")
        till = ""
        phone = ""
    elif kind == "buy_goods":
        if till:
            if not DIGITS_RE.match(till):
                raise ValidationError("Till number must be digits only.")
            if len(till) > 8:
                raise ValidationError("Till number must be at most 8 digits.")
        business = ""
        account = ""
        phone = ""
    elif kind in ("send_money", "pochi"):
        if phone:
            digits = re.sub(r"\D", "", phone)
            if not MPESA_PHONE_DIGITS_RE.match(digits):
                raise ValidationError(
                    "Enter a valid M-Pesa phone number (e.g. 07XX XXX XXX)."
                )
            # Prefer display format when we can normalize.
            formatted = format_kenya_phone(phone)
            phone = formatted or phone
            if len(phone) > 40:
                raise ValidationError("Phone number is too long.")
        business = ""
        account = ""
        till = ""
    else:
        business = ""
        account = ""
        till = ""
        phone = ""

    return {
        "mpesa_collection_type": kind,
        "mpesa_business_number": business,
        "mpesa_account_number": account,
        "mpesa_till_number": till,
        "mpesa_phone_number": phone,
    }


def set_mpesa_payment_details(
    *,
    collection_type: str,
    business_number: str = "",
    account_number: str = "",
    till_number: str = "",
    phone_number: str = "",
) -> CompanyPosSettings:
    cleaned = _clean_mpesa_payment_payload(
        collection_type=collection_type,
        business_number=business_number,
        account_number=account_number,
        till_number=till_number,
        phone_number=phone_number,
    )
    settings_row = get_company_pos_settings()
    for field, value in cleaned.items():
        setattr(settings_row, field, value)
    settings_row.save(
        update_fields=[
            "mpesa_collection_type",
            "mpesa_business_number",
            "mpesa_account_number",
            "mpesa_till_number",
            "mpesa_phone_number",
            "updated_at",
        ]
    )
    _invalidate_pos_settings_cache()
    return settings_row


# Company POS toggles that gate HR permission columns / analytics sections.
POS_EMPLOYEE_PERMISSION_LINKS: dict[str, tuple[str, str, str]] = {
    "enable_sale": ("my-shop", "sale", "Cash sale"),
    "enable_credit": ("my-shop", "credit", "Credit sale"),
    "enable_quotation": ("my-shop", "quotation", "Quotation"),
    "enable_trade_out": ("my-shop", "trade_out", "Trade out"),
    "enable_trade_in": ("my-shop", "trade_in", "Trade in"),
    "enable_gift": ("my-shop", "gift", "Gift"),
}

_POS_FIELD_TO_ANALYTICS_SECTION = {
    "enable_sale": "sales",
    "enable_credit": "credits",
    "enable_quotation": "quotations",
    "enable_trade_out": "tradings",
    "enable_gift": "gifts",
}

# Fields with no permission-matrix link still hide their analytics section.
_POS_FIELD_EXTRA_ANALYTICS_SECTION = {
    "enable_cart_delivery": "deliveries",
}

_POS_FIELD_TO_RECEIPT_KIND = {
    "enable_sale": "sale",
    "enable_credit": "credit",
    "enable_quotation": "quotation",
    "enable_trade_out": "trade_out",
    "enable_trade_in": "trade_in",
    "enable_gift": "gift",
}

# The "Shop floor sidebar" toggles only hide menu links on the shop page —
# they never disable employee permissions or block the pages themselves.


def company_pos_disabled_permission_keys(
    pos: CompanyPosSettings | None = None,
) -> frozenset[tuple[str, str]]:
    row = pos or get_company_pos_settings()
    disabled: set[tuple[str, str]] = set()
    for field, (module_slug, submodule_slug, _label) in POS_EMPLOYEE_PERMISSION_LINKS.items():
        if not bool(getattr(row, field, True)):
            disabled.add((module_slug, submodule_slug))
            analytics_slug = _POS_FIELD_TO_ANALYTICS_SECTION.get(field)
            if analytics_slug:
                disabled.add(("analytics", analytics_slug))
    if getattr(row, "enable_trade_out", True) or getattr(row, "enable_trade_in", True):
        disabled.discard(("analytics", "tradings"))
    else:
        disabled.add(("analytics", "tradings"))
    for field, analytics_slug in _POS_FIELD_EXTRA_ANALYTICS_SECTION.items():
        if not bool(getattr(row, field, True)):
            disabled.add(("analytics", analytics_slug))
    if not row.enabled_print_channels():
        disabled.add(("my-shop", "print"))
    return frozenset(disabled)


def company_pos_permission_visible(
    module_slug: str,
    submodule_slug: str,
    *,
    pos: CompanyPosSettings | None = None,
) -> bool:
    return (module_slug, submodule_slug) not in company_pos_disabled_permission_keys(pos)


def company_pos_analytics_section_visible(
    section_slug: str,
    *,
    pos: CompanyPosSettings | None = None,
) -> bool:
    slug = (section_slug or "").strip().lower()
    row = pos or get_company_pos_settings()
    if slug == "tradings":
        # Trade in and trade out share one section; either flow keeps it live.
        return bool(getattr(row, "enable_trade_out", True)) or bool(
            getattr(row, "enable_trade_in", True)
        )
    for field, analytics_slug in {
        **_POS_FIELD_TO_ANALYTICS_SECTION,
        **_POS_FIELD_EXTRA_ANALYTICS_SECTION,
    }.items():
        if slug == analytics_slug and not bool(getattr(row, field, True)):
            return False
    return True


def company_pos_receipt_kind_visible(
    kind: str,
    *,
    pos: CompanyPosSettings | None = None,
) -> bool:
    key = (kind or "").strip().lower()
    row = pos or get_company_pos_settings()
    for field, receipt_kind in _POS_FIELD_TO_RECEIPT_KIND.items():
        if key == receipt_kind and not bool(getattr(row, field, True)):
            return False
    return True


def filter_submodules_for_company_pos(
    module_slug: str,
    submodules,
    *,
    pos: CompanyPosSettings | None = None,
):
    disabled = company_pos_disabled_permission_keys(pos)
    return [
        sub
        for sub in submodules
        if (module_slug, sub["slug"]) not in disabled
    ]


def receipt_print_copy_meta(role: str) -> dict | None:
    key = (role or "").strip().lower()
    for row in RECEIPT_PRINT_COPY_ROLES:
        if row["role"] == key:
            return row
    return None


def receipt_print_copies(settings_row=None) -> list[dict]:
    """Customer / staff / cashier copy toggles for sale & credit printing."""
    row = settings_row or get_company_pos_settings()
    copies = []
    for meta in RECEIPT_PRINT_COPY_ROLES:
        enabled = bool(getattr(row, meta["field"], meta["default"]))
        copies.append(
            {
                "role": meta["role"],
                "field": meta["field"],
                "label": meta["label"],
                "banner": meta["banner"],
                "enabled": enabled,
                "include_payment_details": meta["include_payment_details"],
                "include_qr": meta["include_qr"],
                "footer": meta["footer"],
            }
        )
    return copies


def enabled_receipt_print_roles(settings_row=None) -> list[str]:
    return [c["role"] for c in receipt_print_copies(settings_row) if c["enabled"]]


def _copy_document_title(role: str, ticket: dict | None = None) -> str:
    """Single title line, e.g. STAFF RECEIPT / CUSTOMER CREDIT."""
    role_key = str(role or "").strip().lower()
    role_word = {
        "customer": "CUSTOMER",
        "staff": "STAFF",
        "cashier": "CASHIER",
    }.get(role_key, "")
    base = _compact_document_title(ticket or {})
    if role_word:
        return f"{role_word} {base}"
    return base


def apply_receipt_copy(
    ticket: dict | None,
    role: str,
    *,
    settings_row=None,
) -> dict:
    """Return a ticket adjusted for a customer / staff / cashier print copy."""
    base = dict(ticket or {})
    meta = receipt_print_copy_meta(role) or RECEIPT_PRINT_COPY_ROLES[0]
    out = dict(base)
    out["copy_role"] = meta["role"]
    out["font_scale"] = meta.get("font_scale") or 1
    # Fold copy type into the document title so we never print both
    # "RECEIPT" and "CUSTOMER COPY".
    out["document_title"] = _copy_document_title(meta["role"], out)
    out["copy_label"] = ""
    if meta.get("qty_only"):
        # Amount-free copy (staff record): item + qty lines and a UNITS total
        # instead of the priced Total column.
        out["qty_only"] = True
        out["total_units"] = _qty_number(
            sum(
                (_qty(line.get("qty") or 0) for line in (out.get("lines") or [])),
                Decimal("0"),
            )
        )
    if meta["footer"]:
        out["footer"] = meta["footer"]
    if not meta["include_payment_details"]:
        out["payment_details"] = {"label": "", "lines": []}
    out["include_qr"] = bool(meta["include_qr"])
    # Always refresh from live settings so every copy keeps the maintainer line
    # when "Show System maintained by on receipt" is enabled.
    out["maintainer"] = receipt_maintainer_line(settings_row)
    return out


def build_receipt_print_copies(
    ticket: dict | None,
    *,
    settings_row=None,
    qr: dict | None = None,
    kind: str | None = None,
) -> list[dict]:
    """
    Build the list of receipt copies to print for a checkout.

    Sale and credit use the configured toggles. If none are on but compulsory
    printing is enabled, a customer copy is used. Other kinds print one copy.
    """
    row = settings_row or get_company_pos_settings()
    maintainer = receipt_maintainer_line(row)
    kind_key = (kind or "").strip().lower()
    paper = (
        row.receipt_paper_width
        if getattr(row, "receipt_paper_width", None) in RECEIPT_PAPER_WIDTHS
        else "80"
    )
    if kind_key not in ("sale", "credit"):
        base = dict(ticket or {})
        base["maintainer"] = maintainer
        return [
            {
                "role": "customer",
                "label": "Receipt",
                "banner": "",
                "ticket": base,
                "text": _render_receipt_text(base, paper_width=paper),
                "qr": qr or {},
            }
        ]
    roles = enabled_receipt_print_roles(row)
    if not roles and bool(getattr(row, "compulsory_print_on_sale", False)):
        roles = ["customer"]
    copies = []
    for role in roles:
        copy_ticket = apply_receipt_copy(ticket, role, settings_row=row)
        meta = receipt_print_copy_meta(role) or RECEIPT_PRINT_COPY_ROLES[0]
        copy_qr = qr if meta["include_qr"] else None
        copies.append(
            {
                "role": role,
                "label": meta["label"],
                "banner": meta["banner"],
                "ticket": copy_ticket,
                "text": _render_receipt_text(copy_ticket, paper_width=paper),
                "qr": copy_qr or {},
            }
        )
    return copies


def pos_settings_as_dict(settings_row: CompanyPosSettings | None = None) -> dict:
    row = settings_row or get_company_pos_settings()
    tax_percent = (
        row.effective_tax_percent() if row.enable_tax else Decimal(row.tax_percent or 0)
    )
    paper = row.receipt_paper_width if row.receipt_paper_width in RECEIPT_PAPER_WIDTHS else "80"
    payment = row.mpesa_payment_details()
    font = receipt_font_style(row)
    return {
        "enable_sale": row.enable_sale,
        "enable_credit": row.enable_credit,
        "enable_quotation": row.enable_quotation,
        "enable_trade_out": getattr(row, "enable_trade_out", True),
        "enable_trade_in": getattr(row, "enable_trade_in", True),
        "enable_gift": getattr(row, "enable_gift", True),
        "enable_cash": row.enable_cash,
        "enable_mpesa": row.enable_mpesa,
        "enable_card": bool(getattr(row, "enable_card", False)),
        "enable_till": bool(getattr(row, "enable_till", False)),
        "enable_cash_mpesa": row.enable_cash_mpesa,
        "enable_cash_card": bool(getattr(row, "enable_cash_card", False)),
        "enable_cash_till": bool(getattr(row, "enable_cash_till", False)),
        "enable_mpesa_card": bool(getattr(row, "enable_mpesa_card", False)),
        "enable_mpesa_till": bool(getattr(row, "enable_mpesa_till", False)),
        "enable_card_till": bool(getattr(row, "enable_card_till", False)),
        "enable_cash_mpesa_card": bool(
            getattr(row, "enable_cash_mpesa_card", False)
        ),
        "enable_cash_mpesa_till": bool(
            getattr(row, "enable_cash_mpesa_till", False)
        ),
        "enable_cash_card_till": bool(
            getattr(row, "enable_cash_card_till", False)
        ),
        "enable_mpesa_card_till": bool(
            getattr(row, "enable_mpesa_card_till", False)
        ),
        "enable_cash_mpesa_card_till": bool(
            getattr(row, "enable_cash_mpesa_card_till", False)
        ),
        "enable_discount": row.enable_discount,
        "enable_stock_tracking": bool(getattr(row, "enable_stock_tracking", True)),
        "enable_shelf_mode": bool(getattr(row, "enable_shelf_mode", False)),
        "block_negative_stock": bool(
            getattr(row, "block_negative_stock", True)
        ),
        "enable_combo_items": bool(getattr(row, "enable_combo_items", True)),
        "enable_open_close": bool(getattr(row, "enable_open_close", True)),
        "require_clock_in": bool(getattr(row, "require_clock_in", False)),
        "enable_client_data": bool(getattr(row, "enable_client_data", True)),
        "require_client_phone": bool(getattr(row, "require_client_phone", False)),
        "require_client_name": bool(getattr(row, "require_client_name", False)),
        "enable_analytics_time_filter": bool(
            getattr(row, "enable_analytics_time_filter", False)
        ),
        "enable_cart_confirm_receipt": bool(
            getattr(row, "enable_cart_confirm_receipt", True)
        ),
        "enable_cart_delivery": bool(getattr(row, "enable_cart_delivery", True)),
        "enable_cart_payment_options": bool(
            getattr(row, "enable_cart_payment_options", True)
        ),
        "enable_tax": row.enable_tax,
        "tax_percent": str(Decimal(row.tax_percent or 0).quantize(Decimal("0.01"))),
        "effective_tax_percent": str(tax_percent.quantize(Decimal("0.01"))),
        "delivery_amount": str(
            Decimal(getattr(row, "delivery_amount", 0) or 0).quantize(
                Decimal("0.01")
            )
        ),
        "enable_sidebar_open_close": bool(
            getattr(row, "enable_sidebar_open_close", True)
        ),
        "enable_sidebar_trade": bool(getattr(row, "enable_sidebar_trade", True)),
        "enable_sidebar_buy_stock": bool(
            getattr(row, "enable_sidebar_buy_stock", True)
        ),
        "enable_sidebar_stock_transfers": bool(
            getattr(row, "enable_sidebar_stock_transfers", True)
        ),
        "enable_sidebar_stock_count": bool(
            getattr(row, "enable_sidebar_stock_count", True)
        ),
        "enable_sidebar_shelf_stock": bool(
            getattr(row, "enable_sidebar_shelf_stock", True)
        ),
        "enable_sidebar_expense": bool(
            getattr(row, "enable_sidebar_expense", True)
        ),
        "enable_sidebar_printer": bool(
            getattr(row, "enable_sidebar_printer", True)
        ),
        "enable_sidebar_receipts": bool(
            getattr(row, "enable_sidebar_receipts", True)
        ),
        "enable_sidebar_website": bool(
            getattr(row, "enable_sidebar_website", True)
        ),
        "compulsory_print_on_sale": row.compulsory_print_on_sale,
        "enable_print_bluetooth": row.enable_print_bluetooth,
        "enable_print_usb": row.enable_print_usb,
        "enable_print_wifi": row.enable_print_wifi,
        "print_customer_receipt": bool(getattr(row, "print_customer_receipt", True)),
        "print_staff_receipt": bool(getattr(row, "print_staff_receipt", False)),
        "print_cashier_receipt": bool(getattr(row, "print_cashier_receipt", False)),
        "print_copies": enabled_receipt_print_roles(row),
        "enable_receipt_payment_methods": bool(
            getattr(row, "enable_receipt_payment_methods", True)
        ),
        "show_client_phone_on_receipt": bool(
            getattr(row, "show_client_phone_on_receipt", True)
        ),
        "receipt_paper_width": paper,
        "receipt_font_size": font["size"],
        "receipt_font_weight": font["weight"],
        "receipt_font_size_px_80": font["size_px_80"],
        "receipt_font_size_px_58": font["size_px_58"],
        "receipt_font_weight_css": font["weight_css"],
        "receipt_format_sale": receipt_format_for_kind("sale", row),
        "receipt_format_credit": receipt_format_for_kind("credit", row),
        "receipt_format_quotation": receipt_format_for_kind("quotation", row),
        "receipt_format_trade_out": receipt_format_for_kind("trade_out", row),
        "receipt_format_trade_in": receipt_format_for_kind("trade_in", row),
        "mpesa_collection_type": payment.get("type") or row.mpesa_collection_type or "",
        "mpesa_business_number": row.mpesa_business_number or "",
        "mpesa_account_number": row.mpesa_account_number or "",
        "mpesa_till_number": row.mpesa_till_number or "",
        "mpesa_phone_number": getattr(row, "mpesa_phone_number", "") or "",
        "mpesa_payment_details": payment,
        "enable_receipt_qr": bool(row.enable_receipt_qr),
        "receipt_qr_content": (
            row.receipt_qr_content
            if row.receipt_qr_content in RECEIPT_QR_CONTENTS
            else "website"
        ),
        "receipt_qr_website": row.receipt_qr_website or "",
        "show_return_notice_on_receipt": bool(
            getattr(row, "show_return_notice_on_receipt", True)
        ),
        "return_notice_text": (
            (getattr(row, "return_notice_text", "") or "").strip()
            or RECEIPT_NO_RETURN_NOTICE
        ),
        "require_mpesa_reference_on_confirm": bool(
            getattr(row, "require_mpesa_reference_on_confirm", False)
        ),
        "show_maintainer_on_receipt": bool(
            getattr(row, "show_maintainer_on_receipt", False)
        ),
        "maintainer_phone": getattr(row, "maintainer_phone", "") or "",
        "kinds": row.enabled_kinds(),
        "payment_methods": row.enabled_payment_methods(),
        "cash_sale_checkout": row.cash_sale_checkout_enabled(),
        "print_channels": row.enabled_print_channels(),
    }

def _parse_shop_location_coords(data) -> dict:
    """Optional lat/lng/maps_url from register/edit shop forms."""
    from urllib.parse import quote

    lat = data.get("latitude")
    lng = data.get("longitude")
    if lat in ("", None):
        lat = None
    if lng in ("", None):
        lng = None
    try:
        latitude = Decimal(str(lat)) if lat is not None else None
        longitude = Decimal(str(lng)) if lng is not None else None
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError("Shop map coordinates are invalid.") from exc

    if (latitude is None) != (longitude is None):
        raise ValidationError("Shop location needs both latitude and longitude.")

    if latitude is not None and not (Decimal("-90") <= latitude <= Decimal("90")):
        raise ValidationError("Shop latitude must be between -90 and 90.")
    if longitude is not None and not (
        Decimal("-180") <= longitude <= Decimal("180")
    ):
        raise ValidationError("Shop longitude must be between -180 and 180.")

    maps_url = (data.get("maps_url") or "").strip()
    location = (data.get("location") or "").strip()
    if not maps_url and latitude is not None and longitude is not None:
        maps_url = (
            "https://www.google.com/maps/search/?api=1"
            f"&query={latitude},{longitude}"
        )
    elif not maps_url and location:
        maps_url = (
            "https://www.google.com/maps/search/?api=1"
            f"&query={quote(location)}"
        )

    return {
        "latitude": latitude,
        "longitude": longitude,
        "maps_url": (maps_url or "")[:500],
    }


def validate_shop_payload(data, files, *, existing_shop=None) -> dict:
    name = (data.get("name") or "").strip()
    location = (data.get("location") or "").strip()
    email = (data.get("email") or "").strip()
    phone_number = (data.get("phone_number") or "").strip()
    login_code = (data.get("login_code") or "").strip()
    password = data.get("password") or ""
    password_confirm = data.get("password_confirm") or ""
    image = files.get("image")
    remove_image = (data.get("remove_image") or "").strip().lower() in ("1", "true", "on", "yes")

    errors = []
    cleaned = {}

    if not name:
        errors.append("Branch name is required.")
    else:
        cleaned["name"] = name.upper()

    if not location:
        errors.append("Branch location is required.")
    else:
        cleaned["location"] = location.upper()
        try:
            cleaned.update(_parse_shop_location_coords(data))
        except ValidationError as exc:
            errors.extend(
                exc.messages if hasattr(exc, "messages") else [str(exc)]
            )

    if not email:
        errors.append("Branch email is required.")
    else:
        email_value = email.lower()
        try:
            validate_email(email_value)
        except ValidationError:
            errors.append("Enter a valid branch email.")
        else:
            cleaned["email"] = email_value

    if not phone_number:
        errors.append("Branch phone number is required.")
    elif not PHONE_RE.match(phone_number):
        errors.append("Enter a valid branch phone number.")
    else:
        cleaned["phone_number"] = phone_number.upper()

    if not login_code:
        errors.append("Branch login code is required.")
    elif not LOGIN_CODE_RE.match(login_code):
        errors.append("Branch login code must be exactly 6 digits.")
    else:
        conflict = Shop.objects.filter(login_code=login_code)
        if existing_shop is not None:
            conflict = conflict.exclude(pk=existing_shop.pk)
        if conflict.exists():
            errors.append("Branch login code is already in use.")
        else:
            cleaned["login_code"] = login_code

    if existing_shop is None:
        if not password:
            errors.append("Password is required.")
        elif len(password) < MIN_PASSWORD_LENGTH:
            errors.append(
                "Password must be at least 6 characters. "
                "Letters, numbers, and symbols are allowed."
            )
        if password != password_confirm:
            errors.append("Password and confirm password do not match.")
        if password and len(password) >= MIN_PASSWORD_LENGTH and password == password_confirm:
            cleaned["password"] = password
    elif password or password_confirm:
        if len(password) < MIN_PASSWORD_LENGTH:
            errors.append(
                "Password must be at least 6 characters. "
                "Letters, numbers, and symbols are allowed."
            )
        if password != password_confirm:
            errors.append("Password and confirm password do not match.")
        if password and len(password) >= MIN_PASSWORD_LENGTH and password == password_confirm:
            cleaned["password"] = password

    if image:
        if image.content_type not in ALLOWED_IMAGE_TYPES:
            errors.append("Branch image must be JPG, PNG, WEBP, or GIF.")
        elif image.size > MAX_IMAGE_BYTES:
            errors.append("Branch image must be 5 MB or smaller.")
        else:
            cleaned["image"] = image
    elif remove_image and existing_shop and existing_shop.image:
        cleaned["remove_image"] = True

    if errors:
        raise ValidationError(errors)

    return cleaned


def create_shop(profile, data, files) -> Shop:
    cleaned = validate_shop_payload(data, files)
    company_hours = get_company_working_hours_settings()
    shop = Shop.objects.create(
        name=cleaned["name"],
        location=cleaned["location"],
        latitude=cleaned.get("latitude"),
        longitude=cleaned.get("longitude"),
        maps_url=cleaned.get("maps_url") or "",
        email=cleaned["email"],
        phone_number=cleaned["phone_number"],
        login_code=cleaned["login_code"],
        password_hash=make_password(cleaned["password"]),
        image=cleaned.get("image"),
        created_by=profile,
    )
    ShopWorkingHoursSettings.objects.create(
        shop=shop,
        start_time=company_hours.start_time,
        end_time=company_hours.end_time,
    )
    ShopPosSettings.objects.create(
        shop=shop,
        **_shop_pos_defaults_from_company(),
    )
    return shop


def update_shop(shop: Shop, data, files) -> Shop:
    cleaned = validate_shop_payload(data, files, existing_shop=shop)
    shop.name = cleaned["name"]
    shop.location = cleaned["location"]
    shop.latitude = cleaned.get("latitude")
    shop.longitude = cleaned.get("longitude")
    shop.maps_url = cleaned.get("maps_url") or ""
    shop.email = cleaned["email"]
    shop.phone_number = cleaned["phone_number"]
    shop.login_code = cleaned["login_code"]

    if cleaned.get("password"):
        shop.password_hash = make_password(cleaned["password"])

    if cleaned.get("image"):
        if shop.image:
            shop.image.delete(save=False)
        shop.image = cleaned["image"]
    elif cleaned.get("remove_image"):
        if shop.image:
            shop.image.delete(save=False)
        shop.image = None

    shop.save()
    return shop


def toggle_shop_suspended(shop: Shop) -> Shop:
    shop.is_suspended = not shop.is_suspended
    shop.save(update_fields=["is_suspended", "updated_at"])
    return shop


def toggle_shop_hidden(shop: Shop) -> Shop:
    shop.is_hidden = not shop.is_hidden
    shop.save(update_fields=["is_hidden", "updated_at"])
    return shop


def delete_shop(shop: Shop) -> None:
    if shop.image:
        shop.image.delete(save=False)
    shop.delete()


def verify_shop_password(shop: Shop, password: str) -> bool:
    """Return True when the plain password matches the shop credential."""
    if not shop or not password:
        return False
    return check_password(password, shop.password_hash)


def verify_shop_login_code(shop: Shop, code: str) -> bool:
    """Return True when the 6-digit branch login code matches."""
    if not shop or not code:
        return False
    return bool(LOGIN_CODE_RE.match(code.strip()) and shop.login_code == code.strip())


def authenticate_shop_login(login_code: str, password: str):
    """
    Authenticate a shop portal sign-in.

    Returns the Shop on success, or None when credentials are invalid /
    the shop is suspended or hidden. Uses a dummy password check when the
    shop is missing so timing does not leak existence of a login code.
    """
    code = (login_code or "").strip()
    password = password or ""
    if not LOGIN_CODE_RE.match(code) or len(password) < 1:
        return None

    shop = (
        Shop.objects.filter(login_code=code)
        .only(
            "id",
            "name",
            "location",
            "login_code",
            "password_hash",
            "is_suspended",
            "is_hidden",
        )
        .first()
    )
    if shop is None:
        check_password(password, _shop_login_dummy_hash())
        return None
    if shop.is_hidden or shop.is_suspended:
        check_password(password, shop.password_hash or _shop_login_dummy_hash())
        return None
    if not verify_shop_password(shop, password):
        return None
    return shop


def authenticate_shop_selection(shop_id, password: str):
    """
    Authenticate a shop portal sign-in from a shop chosen on the login page.

    Returns the Shop on success, or None when the id is missing, the shop is
    hidden or suspended, or the password is wrong. A dummy password check
    runs when the shop is missing so timing does not reveal which ids exist.
    """
    password = password or ""
    if len(password) < 1:
        return None
    try:
        pk = int(shop_id)
    except (TypeError, ValueError):
        check_password(password, _shop_login_dummy_hash())
        return None
    if pk < 1:
        check_password(password, _shop_login_dummy_hash())
        return None

    shop = (
        Shop.objects.filter(pk=pk)
        .only(
            "id",
            "name",
            "location",
            "login_code",
            "password_hash",
            "is_suspended",
            "is_hidden",
        )
        .first()
    )
    if shop is None:
        check_password(password, _shop_login_dummy_hash())
        return None
    if shop.is_hidden or shop.is_suspended:
        check_password(password, shop.password_hash or _shop_login_dummy_hash())
        return None
    if not verify_shop_password(shop, password):
        return None
    return shop


def public_login_shops():
    """Active shops a visitor can choose on the public sign-in page."""
    return list(
        Shop.objects.filter(is_hidden=False, is_suspended=False)
        .only("id", "name", "location")
        .order_by("name", "id")
    )


def _money(value) -> Decimal:
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError("Enter a valid amount.") from None
    if amount < 0:
        raise ValidationError("Amounts cannot be negative.")
    return amount


_QTY_QUANTUM = Decimal("0.001")


def _qty(value) -> Decimal:
    """Coerce to a non-negative quantity with at most 3 decimal places."""
    try:
        amount = Decimal(str(value if value is not None else 0))
    except (InvalidOperation, TypeError, ValueError):
        amount = Decimal("0")
    if amount < 0:
        amount = Decimal("0")
    return amount.quantize(_QTY_QUANTUM)


def _parse_qty(value) -> Decimal:
    """Validate a user-entered quantity: > 0, up to 3 decimal places."""
    try:
        amount = Decimal(str(value if value is not None else ""))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError("Enter a valid quantity.") from None
    if amount <= 0:
        raise ValidationError("Quantity must be greater than zero.")
    if amount != amount.quantize(_QTY_QUANTUM):
        raise ValidationError("Quantity allows up to 3 decimal places.")
    return amount.quantize(_QTY_QUANTUM)


def _qty_number(value):
    """int-or-float quantity for JSON payloads (2 -> 2, 2.5 -> 2.5)."""
    amount = _qty(value)
    if amount == amount.to_integral_value():
        return int(amount)
    return float(amount)


def _qty_label(value) -> str:
    """Display-friendly qty without trailing zeros."""
    text = format(_qty(value), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _normalize_phone(value: str) -> str:
    """Return digits-only Kenyan MSISDN (254XXXXXXXXX) when possible."""
    raw = (value or "").strip()
    if not raw:
        return ""
    digits = re.sub(r"\D+", "", raw)
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("0") and len(digits) == 10:
        digits = f"254{digits[1:]}"
    elif digits.startswith("7") and len(digits) == 9:
        digits = f"254{digits}"
    elif digits.startswith("1") and len(digits) == 9:
        digits = f"254{digits}"
    if digits.startswith("254") and len(digits) == 12:
        return digits
    return ""


def format_kenya_phone(value: str) -> str:
    """Display/storage form with Kenyan country code, e.g. +2547XXXXXXXX."""
    normalized = _normalize_phone(value)
    if not normalized:
        return (value or "").strip()
    return f"+{normalized}"


def client_phone_for_receipt(phone: str, *, show_full: bool) -> str:
    """Full client phone, or the first 7 digits with the rest masked by ``*``."""
    value = (phone or "").strip()
    if not value or show_full:
        return value
    chars = list(value)
    digits = 0
    for index, char in enumerate(chars):
        if char.isdigit():
            digits += 1
            if digits > 7:
                chars[index] = "*"
    return "".join(chars)


def mask_client_phone_for_print(phone: str, digits: int = 6) -> str:
    """Hide the last numerals of a client phone on a printed receipt.

    Other characters stay in place, so ``0712345678`` prints as ``0712******``
    and ``+254 712 555 010`` prints as ``+254 712 *** ***``.
    """
    value = str(phone or "")
    if digits <= 0 or not value:
        return value
    chars = list(value)
    remaining = digits
    for index in range(len(chars) - 1, -1, -1):
        if chars[index].isdigit():
            chars[index] = "*"
            remaining -= 1
            if remaining == 0:
                break
    return "".join(chars)


def find_client_by_phone(phone: str):
    """Return a Client when the phone matches a registered number."""
    from .models import Client

    normalized = _normalize_phone(phone)
    if not normalized:
        return None
    return Client.objects.filter(phone_normalized=normalized).first()


def search_clients_by_name(query: str, *, limit: int = 8):
    """Live-search registered clients by name (case-insensitive contains)."""
    from .models import Client

    q = (query or "").strip().upper()
    if len(q) < 2:
        return []
    return list(
        Client.objects.filter(full_name__icontains=q).order_by("full_name", "id")[
            : max(1, min(limit, 20))
        ]
    )


def _delivery_location_payload(delivery: ShopDelivery | None) -> dict | None:
    if delivery is None:
        return None
    return {
        "location_text": delivery.location_text,
        "lat": (
            str(delivery.latitude) if delivery.latitude is not None else None
        ),
        "lng": (
            str(delivery.longitude) if delivery.longitude is not None else None
        ),
        "maps_url": delivery.maps_url or "",
    }


def last_delivery_for_client(client) -> dict | None:
    """Most recent delivery location for a registered client (editable default)."""
    from django.db.models import Q

    if client is None:
        return None
    phone = format_kenya_phone(
        getattr(client, "phone_number", "")
        or getattr(client, "phone_normalized", "")
        or ""
    )
    filters = Q(receipt__client_id=client.pk)
    if phone:
        filters |= Q(receipt__client_phone=phone)
    raw_phone = (getattr(client, "phone_number", "") or "").strip()
    if raw_phone and raw_phone != phone:
        filters |= Q(receipt__client_phone=raw_phone)
    delivery = (
        ShopDelivery.objects.filter(filters)
        .order_by("-created_at")
        .first()
    )
    return _delivery_location_payload(delivery)


def last_deliveries_for_clients(clients) -> dict[int, dict]:
    """Map client pk → latest delivery location payload."""
    from django.db.models import Q

    rows = list(clients or [])
    if not rows:
        return {}
    client_ids = [client.pk for client in rows]
    phones = set()
    for client in rows:
        phone = format_kenya_phone(
            client.phone_number or client.phone_normalized or ""
        )
        if phone:
            phones.add(phone)
        raw = (client.phone_number or "").strip()
        if raw:
            phones.add(raw)

    deliveries = (
        ShopDelivery.objects.filter(
            Q(receipt__client_id__in=client_ids)
            | Q(receipt__client_phone__in=phones)
        )
        .select_related("receipt")
        .order_by("-created_at")
    )
    by_client_id = {}
    by_phone = {}
    for delivery in deliveries:
        payload = _delivery_location_payload(delivery)
        client_id = delivery.receipt.client_id
        if client_id and client_id not in by_client_id:
            by_client_id[client_id] = payload
        phone = (delivery.receipt.client_phone or "").strip()
        if phone and phone not in by_phone:
            by_phone[phone] = payload

    result = {}
    for client in rows:
        payload = by_client_id.get(client.pk)
        if payload is None:
            phone = format_kenya_phone(
                client.phone_number or client.phone_normalized or ""
            )
            payload = by_phone.get(phone) or by_phone.get(
                (client.phone_number or "").strip()
            )
        if payload is not None:
            result[client.pk] = payload
    return result


def serialize_client_lookup(client, *, last_delivery=None) -> dict:
    """JSON payload for MY-SHOP client autofill."""
    payload = {
        "id": client.pk,
        "full_name": (client.full_name or "").upper(),
        "phone_number": format_kenya_phone(
            client.phone_number or client.phone_normalized
        ),
        "last_delivery": last_delivery
        if last_delivery is not None
        else last_delivery_for_client(client),
    }
    return payload


def upsert_client(*, full_name: str, phone: str, profile=None):
    """Create or update a client from checkout details."""
    from django.db import IntegrityError

    from .models import Client

    name = (full_name or "").strip().upper()
    phone_display = format_kenya_phone(phone)
    normalized = _normalize_phone(phone)
    if not name or not normalized:
        return None

    try:
        client, created = Client.objects.get_or_create(
            phone_normalized=normalized,
            defaults={
                "full_name": name,
                "phone_number": phone_display,
                "created_by": profile,
            },
        )
    except IntegrityError:
        client = Client.objects.filter(phone_normalized=normalized).first()
        created = False
        if client is None:
            raise

    if created:
        return client

    updates = []
    if name != client.full_name:
        client.full_name = name
        updates.append("full_name")
    if phone_display and phone_display != client.phone_number:
        client.phone_number = phone_display
        updates.append("phone_number")
    if updates:
        updates.append("updated_at")
        client.save(update_fields=updates)
    return client


def _whatsapp_url(*, phone: str, text: str) -> str:
    from urllib.parse import quote

    number = _normalize_phone(phone)
    if not number:
        return ""
    return f"https://wa.me/{number}?text={quote(text)}"


def _receipt_char_width(settings_row: CompanyPosSettings | None = None) -> int:
    row = settings_row or get_company_pos_settings()
    paper = row.receipt_paper_width if row.receipt_paper_width in RECEIPT_PAPER_WIDTHS else "80"
    return 32 if paper == "58" else 42


def _receipt_money(value) -> str:
    """Format receipt amounts as whole shillings (no decimals)."""
    try:
        amount = Decimal(value or 0)
    except (InvalidOperation, TypeError, ValueError):
        amount = Decimal("0")
    return f"{amount.quantize(Decimal('1')):,.0f}"


def _receipt_pad_line(left: str, right: str, width: int) -> str:
    left = str(left or "")
    right = str(right or "")
    space = width - len(left) - len(right)
    if space < 1:
        keep = max(0, width - len(right) - 1)
        left = left[:keep]
        space = width - len(left) - len(right)
    return f"{left}{' ' * max(1, space)}{right}"


def _receipt_center(text: str, width: int) -> str:
    value = str(text or "").strip()
    if len(value) >= width:
        return value[:width]
    pad = width - len(value)
    return f"{' ' * (pad // 2)}{value}"


def receipt_maintainer_line(settings_row: CompanyPosSettings | None = None) -> str:
    """'System maintained by <phone>' footer line, or "" when off/unset."""
    row = settings_row or get_company_pos_settings()
    if not getattr(row, "show_maintainer_on_receipt", False):
        return ""
    phone = (getattr(row, "maintainer_phone", "") or "").strip()
    if not phone:
        return ""
    return f"System maintained by {phone}"


def receipt_accepted_payment_methods_label(
    settings_row: CompanyPosSettings | None = None,
) -> str:
    """Activated checkout methods for receipts, e.g. 'Cash · M-Pesa'."""
    row = settings_row or get_company_pos_settings()
    if not getattr(row, "enable_receipt_payment_methods", True):
        return ""
    names: list[str] = []
    for channel in ("cash", "mpesa", "card", "till"):
        if pos_channel_enabled(row, channel):
            names.append(CHANNEL_LABELS[channel])
    return " · ".join(names)


def receipt_return_notice_line(
    settings_row: CompanyPosSettings | None = None,
    *,
    notice: str = "",
) -> str:
    """Return-policy line for sale/credit receipts, or "" when the toggle is off."""
    row = settings_row or get_company_pos_settings()
    if not getattr(row, "show_return_notice_on_receipt", True):
        return ""
    text = (notice or getattr(row, "return_notice_text", "") or "").strip()
    return text or RECEIPT_NO_RETURN_NOTICE


def employee_display_name(profile) -> str:
    """Human name for receipt 'Served by' (full name first, never Staff + id)."""
    if not profile:
        return ""
    user = getattr(profile, "user", None)
    if user is not None:
        full = (user.get_full_name() or "").strip()
        if full:
            return full
        first = (getattr(user, "first_name", "") or "").strip()
        last = (getattr(user, "last_name", "") or "").strip()
        combined = f"{first} {last}".strip()
        if combined:
            return combined
        username = (getattr(user, "username", "") or "").strip()
        if username and not username.isdigit():
            return username
    return (getattr(profile, "employee_id", "") or "").strip()


def _receipt_center_wrap(text: str, width: int) -> list[str]:
    """Center a sentence, wrapping onto extra lines when the paper is narrow."""
    words = str(text or "").split()
    if not words or width < 1:
        return []
    raw: list[str] = []
    current = ""
    for word in words:
        candidate = word if not current else f"{current} {word}"
        if len(candidate) <= width:
            current = candidate
            continue
        if current:
            raw.append(current)
        current = word[:width]
    if current:
        raw.append(current)
    if len(raw) >= 2:
        previous = raw[-2].split()
        if len(raw[-1].split()) == 1 and len(previous) > 1:
            joined = f"{previous[-1]} {raw[-1]}"
            if len(joined) <= width:
                raw[-2] = " ".join(previous[:-1])
                raw[-1] = joined
    return [_receipt_center(line, width) for line in raw if line]


def _sales_ticket_document_meta(receipt) -> dict:
    """Professional document labels for sale / credit / quotation / trade tickets."""
    kind = receipt.kind
    if kind == ShopReceiptKind.CREDIT:
        return {
            "doc_type": "credit",
            "document_title": "Credit receipt",
            "doc_number_label": "No.",
            "party_label": "Customer",
            "authorised_label": "Served by",
            "footer": "Thank you for your business",
            "include_return_notice": True,
        }
    if kind == ShopReceiptKind.QUOTATION:
        return {
            "doc_type": "quotation",
            "document_title": "Quotation",
            "doc_number_label": "No.",
            "party_label": "Customer",
            "authorised_label": "Prepared by",
            "footer": "This quotation is not a tax invoice",
        }
    if kind == ShopReceiptKind.TRADE_OUT:
        return {
            "doc_type": "trade_out",
            "document_title": "Trade out note",
            "doc_number_label": "No.",
            "party_label": "Client",
            "authorised_label": "Served by",
            "footer": "Items released on trade — settle by payment or exchange",
        }
    if kind == ShopReceiptKind.TRADE_IN:
        return {
            "doc_type": "trade_in",
            "document_title": "Trade in note",
            "doc_number_label": "No.",
            "party_label": "Client",
            "authorised_label": "Served by",
            "footer": "Items received on trade — settle the amount owed later",
        }
    if kind == ShopReceiptKind.GIFT:
        return {
            "doc_type": "gift",
            "document_title": "Gift note",
            "doc_number_label": "No.",
            "party_label": "Recipient",
            "authorised_label": "Issued by",
            "footer": "Items issued as a gift — no payment collected",
        }
    return {
        "doc_type": "sale",
        "document_title": "Receipt",
        "doc_number_label": "No.",
        "party_label": "Customer",
        "authorised_label": "Served by",
        "footer": "Thank you for shopping with us",
        "include_return_notice": True,
    }


def _delivery_ticket_fields(receipt) -> dict:
    """Rider + location lines for customer receipts that include delivery."""
    delivery = getattr(receipt, "delivery", None)
    if delivery is None:
        try:
            delivery = ShopDelivery.objects.select_related(
                "accepted_by__user"
            ).prefetch_related("assigned_riders__user").get(receipt_id=receipt.pk)
        except ShopDelivery.DoesNotExist:
            return {
                "has_delivery": False,
                "delivery_rider": "",
                "delivery_location": "",
                "delivery_fee": Decimal("0.00"),
            }

    rider_name = ""
    if delivery.accepted_by_id and delivery.accepted_by:
        rider_name = employee_display_name(delivery.accepted_by)
    else:
        assigned = list(delivery.assigned_riders.all()[:1])
        if assigned:
            rider_name = employee_display_name(assigned[0])

    return {
        "has_delivery": True,
        "delivery_rider": rider_name,
        "delivery_location": (delivery.location_text or "").strip(),
        "delivery_fee": Decimal(delivery.fee_amount or 0).quantize(Decimal("0.01")),
    }


def _build_receipt_ticket_data(receipt, lines) -> dict:
    """
    Structured receipt payload matching the Receipt settings HTML preview.

    Used for browser/HTML print and as the source for plain-text ESC/POS.
    """
    shop = receipt.shop
    pos = get_effective_pos_settings(shop)
    company = get_company_profile()
    kind = receipt.get_kind_display()
    doc_meta = _sales_ticket_document_meta(receipt)
    company_name = (company.name or "").strip() or (shop.name if shop else DEFAULT_COMPANY_NAME)
    company_location = (company.location or "").strip()
    company_phone = receipt_phone_for_shop(shop)
    if not company_location and shop:
        company_location = (shop.location or "").strip()

    shop_branch = ""
    if shop and shop.name and shop.name.strip().upper() != company_name.upper():
        shop_branch = shop.name.strip()

    cashier = ""
    if receipt.created_by_id and receipt.created_by:
        cashier = employee_display_name(receipt.created_by)
    delivery_fields = _delivery_ticket_fields(receipt)

    created = timezone.localtime(receipt.created_at)
    date_label = created.strftime("%d %b %Y · %H:%M")
    status = getattr(receipt, "status", ShopReceiptStatus.ACTIVE) or ShopReceiptStatus.ACTIVE
    status_label = ""
    if status != ShopReceiptStatus.ACTIVE:
        status_label = (
            receipt.get_status_display()
            if hasattr(receipt, "get_status_display")
            else status.replace("_", " ").title()
        )

    ticket_lines = []
    for line in lines:
        remaining_qty = getattr(line, "remaining_quantity", None)
        if remaining_qty is None:
            returned_qty = _qty(getattr(line, "returned_quantity", 0))
            remaining_qty = max(Decimal("0"), _qty(line.quantity) - returned_qty)
        if remaining_qty <= 0:
            continue
        unit = Decimal(line.unit_price or 0)
        line_total = (unit * remaining_qty).quantize(Decimal("0.01"))
        serials = list(
            getattr(line, "remaining_serial_numbers", None)
            or getattr(line, "serial_numbers", None)
            or []
        )
        ticket_lines.append(
            {
                "name": str(line.item_name or "Item"),
                "detail": "",
                "qty": _qty_number(remaining_qty),
                "price": _receipt_money(unit),
                "total": _receipt_money(line_total),
                "serials": [str(s) for s in serials[:12]],
                "serials_extra": max(0, len(serials) - 12),
            }
        )

    show_payment_methods = bool(
        getattr(pos, "enable_receipt_payment_methods", True)
    )
    # Show activated methods customers can use — not how this sale was paid.
    payment = (
        receipt_accepted_payment_methods_label(pos) if show_payment_methods else ""
    )

    # How this document was actually paid: method label, tender split, and the
    # amount received (credit tracks partial payments on amount_paid).
    payment_method_label = ""
    payment_split = []
    amount_paid_value = Decimal("0.00")
    balance_due = ""
    show_amount_paid = False
    if receipt.kind == ShopReceiptKind.SALE:
        tender = {
            "cash": Decimal(receipt.cash_amount or 0),
            "mpesa": Decimal(receipt.mpesa_amount or 0),
            "card": Decimal(getattr(receipt, "card_amount", 0) or 0),
            "till": Decimal(getattr(receipt, "till_amount", 0) or 0),
        }
        amount_paid_value = sum(tender.values(), Decimal("0.00"))
        if amount_paid_value <= 0:
            amount_paid_value = Decimal(
                getattr(receipt, "amount_paid", 0) or 0
            )
        if (
            receipt.payment_method
            and receipt.payment_method != ShopPaymentMethod.NONE
        ):
            payment_method_label = receipt.get_payment_method_display()
        else:
            payment_method_label = " · ".join(
                CHANNEL_LABELS[channel]
                for channel in ("cash", "mpesa", "card", "till")
                if tender[channel] > 0
            )
        nonzero_tenders = [c for c in ("cash", "mpesa", "card", "till") if tender[c] > 0]
        if len(nonzero_tenders) > 1:
            payment_split = [
                {
                    "label": CHANNEL_LABELS[channel],
                    "amount": _receipt_money(tender[channel]),
                }
                for channel in nonzero_tenders
            ]
        show_amount_paid = True
    elif receipt.kind == ShopReceiptKind.CREDIT:
        payment_method_label = "Credit"
        amount_paid_value = Decimal(receipt.amount_paid or 0)
        show_amount_paid = True
        due = Decimal(receipt.total or 0) - amount_paid_value
        if due > 0:
            balance_due = _receipt_money(due)
    payment_reference = (receipt.mpesa_receipt_number or "").strip()

    credit_due_label = ""
    if receipt.kind == ShopReceiptKind.CREDIT and receipt.credit_due_date:
        credit_due_label = receipt.credit_due_date.strftime("%d %b %Y")

    show_tax = bool(receipt.tax_amount and receipt.tax_amount > 0)
    tax_pct = (
        f"{receipt.tax_percent.quantize(Decimal('1')):.0f}" if show_tax else "0"
    )
    payment_details = (
        pos.mpesa_payment_details()
        if show_payment_methods
        else {"type": "", "label": "", "lines": []}
    )
    logo_url = ""
    try:
        if company.logo:
            logo_url = company.logo.url
    except (ValueError, AttributeError):
        logo_url = ""

    party_phone = client_phone_for_receipt(
        getattr(receipt, "client_phone", None) or "",
        show_full=bool(getattr(pos, "show_client_phone_on_receipt", True)),
    )

    return {
        "mark": (company_name or DEFAULT_COMPANY_NAME).upper(),
        "shop_name": company_name.upper(),
        "shop_location": company_location,
        "shop_phone": company_phone,
        "shop_branch": shop_branch,
        "logo_url": logo_url,
        "receipt_number": receipt_tally_code(receipt),
        "kind": kind,
        "doc_type": doc_meta["doc_type"],
        "document_title": doc_meta["document_title"],
        "doc_number_label": doc_meta["doc_number_label"],
        "party_label": doc_meta["party_label"],
        "authorised_label": doc_meta["authorised_label"],
        "date": date_label,
        "client": receipt.client_name or "—",
        "party_phone": party_phone,
        "cashier": cashier,
        "has_delivery": delivery_fields["has_delivery"],
        "delivery_rider": delivery_fields["delivery_rider"],
        "delivery_location": delivery_fields["delivery_location"],
        "delivery_fee": _receipt_money(delivery_fields["delivery_fee"]),
        "show_delivery_fee": delivery_fields["delivery_fee"] > 0,
        "status": status_label,
        "lines": ticket_lines,
        "cancelled": bool(
            not ticket_lines and status == ShopReceiptStatus.CANCELLED
        ),
        "subtotal": _receipt_money(receipt.subtotal),
        "tax_percent": tax_pct,
        "tax_amount": _receipt_money(receipt.tax_amount),
        "show_tax": show_tax,
        "total": _receipt_money(receipt.total),
        "payment": payment,
        "payment_method_label": payment_method_label,
        "payment_split": payment_split,
        "amount_paid": _receipt_money(amount_paid_value),
        "show_amount_paid": show_amount_paid,
        "balance_due": balance_due,
        "payment_reference": payment_reference,
        "credit_due_date": credit_due_label,
        "payment_details": {
            "label": payment_details.get("label") or "",
            "lines": list(payment_details.get("lines") or []),
        },
        "footer": doc_meta["footer"],
        "return_notice": (
            receipt_return_notice_line(pos)
            if doc_meta.get("include_return_notice")
            else ""
        ),
        "maintainer": receipt_maintainer_line(pos),
    }


def _compact_document_title(ticket: dict) -> str:
    doc_type = str(ticket.get("doc_type") or "").strip().lower()
    if doc_type == "credit":
        return "CREDIT"
    if doc_type == "quotation":
        return "QUOTE"
    if doc_type == "trade_out":
        return "TRADE OUT"
    if doc_type == "trade_in":
        return "TRADE IN"
    return "RECEIPT"


def _render_receipt_text(ticket: dict, *, paper_width: str | None = None) -> str:
    """Render plain-text receipt (ESC/POS / WhatsApp) from ticket data."""
    pos = get_company_pos_settings()
    if paper_width in RECEIPT_PAPER_WIDTHS:
        width = 32 if paper_width == "58" else 42
    else:
        width = _receipt_char_width(pos)
    compact = width <= 32
    rule = "-" * width
    mark = (ticket.get("mark") or DEFAULT_COMPANY_NAME).strip()
    shop_name = (ticket.get("shop_name") or "").strip()
    rows = []
    if mark and mark.upper() != shop_name.upper():
        rows.append(_receipt_center(mark, width))
    rows.append(_receipt_center(shop_name, width))
    if ticket.get("shop_location"):
        rows.append(_receipt_center(ticket["shop_location"], width))
    if ticket.get("shop_phone"):
        rows.append(_receipt_center(ticket["shop_phone"], width))
    if ticket.get("shop_branch"):
        rows.append(_receipt_center(ticket["shop_branch"], width))

    document_title = (ticket.get("document_title") or "").strip()
    if not document_title:
        document_title = _compact_document_title(ticket)
    elif compact:
        document_title = document_title.upper()
    if document_title:
        rows.extend([rule, _receipt_center(document_title, width)])

    doc_number_label = (ticket.get("doc_number_label") or "No.").strip() or "No."
    authorised_label = (
        ticket.get("authorised_label") or "Served by"
    ).strip() or "Served by"
    rows.extend(
        [
            rule,
            _receipt_pad_line(doc_number_label, ticket.get("receipt_number") or "", width),
            _receipt_pad_line("Date", ticket.get("date") or "", width),
        ]
    )
    if ticket.get("route_from"):
        rows.append(_receipt_pad_line("From", ticket["route_from"], width))
    if ticket.get("route_to"):
        rows.append(_receipt_pad_line("To", ticket["route_to"], width))
    if ticket.get("rider"):
        rows.append(_receipt_pad_line("Rider", ticket["rider"], width))
    if ticket.get("receiving_branch"):
        rows.append(
            _receipt_pad_line("Branch", ticket["receiving_branch"], width)
        )
    if ticket.get("client") or (
        ticket.get("party_label") and not ticket.get("route_from")
    ):
        rows.append(
            _receipt_pad_line(
                ticket.get("party_label") or "Client",
                ticket.get("client") or "—",
                width,
            )
        )
    if ticket.get("party_phone"):
        rows.append(_receipt_pad_line("Phone", ticket["party_phone"], width))
    if ticket.get("expense_category"):
        rows.append(
            _receipt_pad_line("Category", ticket["expense_category"], width)
        )
    if ticket.get("status"):
        rows.append(_receipt_pad_line("Status", ticket["status"], width))
    if ticket.get("credit_due_date"):
        rows.append(_receipt_pad_line("Pay by", ticket["credit_due_date"], width))
    if ticket.get("cashier"):
        rows.append(_receipt_pad_line(authorised_label, ticket["cashier"], width))
    if ticket.get("has_delivery") or ticket.get("delivery_location"):
        if ticket.get("delivery_rider"):
            rows.append(
                _receipt_pad_line("Rider", ticket["delivery_rider"], width)
            )
        if ticket.get("delivery_location"):
            rows.append(
                _receipt_pad_line(
                    "Delivery", ticket["delivery_location"], width
                )
            )

    qty_only = bool(ticket.get("qty_only"))

    # Column widths tuned to mirror the HTML preview grid: Item | Qty | Total.
    qty_w, total_w = (3, 0) if qty_only else (3, 8 if compact else 7)
    right_w = qty_w if qty_only else qty_w + 1 + total_w
    if qty_only:
        rows.extend([rule, _receipt_pad_line("Item", "Qty", width)])
    else:
        rows.extend(
            [
                rule,
                _receipt_pad_line(
                    "Item",
                    f"{'Qty':<{qty_w}} {'Total':>{total_w}}",
                    width,
                ),
            ]
        )

    if ticket.get("cancelled"):
        rows.append(_receipt_center("*** CANCELLED / RETURNED ***", width))
    else:
        for line in ticket.get("lines") or []:
            name = str(line.get("name") or "Item")
            detail = str(line.get("detail") or "").strip()
            qty_label = _qty_label(line.get("qty") or 0)
            if qty_only:
                left_max = max(6, width - 4)
                if len(name) > left_max:
                    rows.append(name[:width])
                    rows.append(_receipt_pad_line("", qty_label, width))
                else:
                    rows.append(_receipt_pad_line(name, qty_label, width))
            else:
                total_label = str(line.get("total") or "0")
                right = f"{qty_label:<{qty_w}} {total_label:>{total_w}}"
                left_max = max(6, width - right_w - 1)
                if len(name) > left_max:
                    rows.append(name[:width])
                    rows.append(_receipt_pad_line("", right, width))
                else:
                    rows.append(_receipt_pad_line(name, right, width))
            if detail:
                rows.append(f"  {detail[: max(8, width - 2)]}")
            for serial in line.get("serials") or []:
                rows.append(f"  SN {str(serial)[: max(8, width - 5)]}")
            extra = int(line.get("serials_extra") or 0)
            if extra > 0:
                rows.append(f"  +{extra} more serials")

    rows.append(rule)
    if qty_only:
        units = ticket.get("total_units")
        if units is None:
            units = sum(
                (_qty(line.get("qty") or 0) for line in (ticket.get("lines") or [])),
                Decimal("0"),
            )
        rows.append(_receipt_pad_line("UNITS", _qty_label(units), width))
    else:
        if ticket.get("show_tax") or ticket.get("show_delivery_fee"):
            rows.append(
                _receipt_pad_line(
                    "Subtotal", f"KSh {ticket.get('subtotal') or '0'}", width
                )
            )
        if ticket.get("show_tax"):
            rows.append(
                _receipt_pad_line(
                    f"Tax ({ticket.get('tax_percent') or '0'}%)",
                    f"KSh {ticket.get('tax_amount') or '0'}",
                    width,
                )
            )
        if ticket.get("show_delivery_fee"):
            rows.append(
                _receipt_pad_line(
                    "Delivery", f"KSh {ticket.get('delivery_fee') or '0'}", width
                )
            )
        rows.append(
            _receipt_pad_line("TOTAL", f"KSh {ticket.get('total') or '0'}", width)
        )
        paid_label = (ticket.get("payment_method_label") or "").strip()
        if paid_label:
            rows.append(_receipt_pad_line("Paid via", paid_label, width))
        for part in ticket.get("payment_split") or []:
            rows.append(
                _receipt_pad_line(
                    str(part.get("label") or ""),
                    f"KSh {part.get('amount') or '0'}",
                    width,
                )
            )
        if ticket.get("show_amount_paid"):
            rows.append(
                _receipt_pad_line(
                    "Paid", f"KSh {ticket.get('amount_paid') or '0'}", width
                )
            )
        if ticket.get("balance_due"):
            rows.append(
                _receipt_pad_line(
                    "Balance", f"KSh {ticket.get('balance_due')}", width
                )
            )
        payment_ref = (ticket.get("payment_reference") or "").strip()
        if payment_ref:
            rows.append(_receipt_pad_line("M-Pesa ref", payment_ref, width))

    payment_details = ticket.get("payment_details") or {}
    if payment_details.get("lines"):
        rows.extend(
            [
                rule,
                _receipt_center(
                    f"M-Pesa {payment_details.get('label') or ''}".strip(), width
                ),
            ]
        )
        rows.extend(payment_details["lines"])

    rows.extend(
        [
            rule,
            _receipt_center(ticket.get("footer") or "Thank you for shopping with us", width),
        ]
    )
    notice = (ticket.get("return_notice") or "").strip()
    if notice:
        rows.extend(_receipt_center_wrap(notice, width))
    maintainer = (ticket.get("maintainer") or "").strip()
    if maintainer:
        rows.extend(_receipt_center_wrap(maintainer, width))
    return "\n".join(rows)


def _build_receipt_message(receipt, lines) -> str:
    """Build plain-text receipt matching Receipt settings preview layout."""
    return _render_receipt_text(_build_receipt_ticket_data(receipt, lines))


def _supplier_receipt_shop_header(shop: Shop) -> dict:
    """Company / shop header fields shared by supplier receipts."""
    company = get_company_profile()
    company_name = (company.name or "").strip() or (shop.name if shop else DEFAULT_COMPANY_NAME)
    company_location = (company.location or "").strip()
    company_phone = receipt_phone_for_shop(shop)
    if not company_location and shop:
        company_location = (shop.location or "").strip()
    shop_branch = ""
    if shop and shop.name and shop.name.strip().upper() != company_name.upper():
        shop_branch = shop.name.strip()
    logo_url = ""
    try:
        if company.logo:
            logo_url = company.logo.url
    except (ValueError, AttributeError):
        logo_url = ""
    return {
        "mark": (company_name or DEFAULT_COMPANY_NAME).upper(),
        "shop_name": company_name.upper(),
        "shop_location": company_location,
        "shop_phone": company_phone,
        "shop_branch": shop_branch,
        "logo_url": logo_url,
    }


def _supplier_receipt_print_meta(pos_settings: CompanyPosSettings | None = None) -> dict:
    row = pos_settings or get_company_pos_settings()
    paper = (
        row.receipt_paper_width
        if row.receipt_paper_width in RECEIPT_PAPER_WIDTHS
        else "80"
    )
    channels = list(pos_settings_as_dict(row).get("print_channels") or [])
    return {
        "receipt_font": receipt_font_style(row),
        "receipt_paper_width": paper,
        "print_via": channels[0] if channels else "",
        "print_channels": channels,
        "receipt_qr": {"payload": "", "label": "", "ready": False, "image_data_url": ""},
    }


def build_stock_in_supplier_receipt(movement, *, shop: Shop, authorised_by=None) -> dict:
    """Build a supplier copy receipt after buying / stocking in items."""
    from items.models import StockPaymentStatus

    pos = get_effective_pos_settings(shop)
    lines = list(movement.lines.select_related("item").all())
    first = lines[0] if lines else None
    supplier_name = (getattr(first, "supplier_name", None) or "").strip() or "—"
    supplier_phone = ""
    if first:
        dial = (first.supplier_phone_country_code or "").strip()
        phone = (first.supplier_phone_number or "").strip()
        supplier_phone = f"{dial} {phone}".strip()

    payment_status = (getattr(first, "payment_status", None) or "").strip()
    payment_label = ""
    if payment_status:
        payment_label = dict(StockPaymentStatus.choices).get(
            payment_status, payment_status.replace("_", " ").title()
        )

    cashier = employee_display_name(
        authorised_by or getattr(movement, "created_by", None)
    )

    ticket_lines = []
    total = Decimal("0")
    for line in lines:
        unit = Decimal(line.buying_price or 0)
        qty = _qty(line.quantity)
        line_total = (unit * qty).quantize(Decimal("0.01"))
        total += line_total
        serials = list(line.serial_numbers or [])
        ticket_lines.append(
            {
                "name": str(getattr(line.item, "name", None) or "Item"),
                "detail": "",
                "qty": _qty_number(qty),
                "price": _receipt_money(unit),
                "total": _receipt_money(line_total),
                "serials": [str(s) for s in serials[:12]],
                "serials_extra": max(0, len(serials) - 12),
            }
        )

    created = timezone.localtime(movement.created_at)
    receiving_branch = (shop.name or "").strip() if shop else ""
    ticket = {
        **_supplier_receipt_shop_header(shop),
        "receipt_number": format_simple_doc_number(
            DOC_NUMBER_PREFIX["stock_in"], movement.pk
        ),
        "kind": "Stock purchase",
        "doc_type": "stock_in",
        "document_title": "Supplier goods received / purchase invoice",
        "doc_number_label": "GRN No.",
        "authorised_label": "Authorised by",
        "date": created.strftime("%d %b %Y · %H:%M"),
        "party_label": "Supplier",
        "client": supplier_name,
        "party_phone": supplier_phone if supplier_phone != supplier_name else "",
        "receiving_branch": receiving_branch,
        "cashier": cashier,
        "status": "",
        "lines": ticket_lines,
        "cancelled": False,
        "subtotal": _receipt_money(total),
        "tax_percent": "0",
        "tax_amount": _receipt_money(0),
        "show_tax": False,
        "total": _receipt_money(total),
        "payment": payment_label,
        "payment_details": {"label": "", "lines": []},
        "footer": "Supplier copy · Goods received",
        "maintainer": receipt_maintainer_line(pos),
    }

    paper = (
        pos.receipt_paper_width
        if pos.receipt_paper_width in RECEIPT_PAPER_WIDTHS
        else "80"
    )
    meta = _supplier_receipt_print_meta(pos)
    return {
        "receipt_number": ticket["receipt_number"],
        "receipt_text": _render_receipt_text(ticket, paper_width=paper),
        "receipt_ticket": ticket,
        **meta,
    }


def build_stock_request_delivery_note(
    movement,
    *,
    shop: Shop,
    authorised_by=None,
    variant: str = "received",
) -> dict:
    """Build a transfer slip for dispatch (send) or goods received (confirm).

    variant:
      - \"dispatch\": printed when the sending shop creates the transfer
      - \"received\": printed when the receiving shop confirms receipt
    """
    pos = get_effective_pos_settings(shop)
    lines = list(movement.lines.select_related("item").all())
    from_shop = movement.shop or shop
    to_shop = movement.requested_from_shop
    from_name = (getattr(from_shop, "name", None) or "").strip() or "—"
    to_name = (getattr(to_shop, "name", None) or "").strip() or "—"
    rider = (getattr(movement, "rider_name", None) or "").strip()
    is_dispatch = (variant or "").strip().lower() == "dispatch"

    profile = authorised_by
    if profile is None:
        profile = (
            getattr(movement, "created_by", None)
            if is_dispatch
            else getattr(movement, "responded_by", None)
        )
    cashier = employee_display_name(profile)

    ticket_lines = []
    total_units = Decimal("0")
    for line in lines:
        qty = _qty(line.quantity)
        if qty <= 0:
            continue
        total_units += qty
        serials = list(line.serial_numbers or [])
        ticket_lines.append(
            {
                "name": str(getattr(line.item, "name", None) or "Item"),
                "detail": "",
                "qty": _qty_number(qty),
                "price": "0",
                "total": "0",
                "serials": [str(s) for s in serials[:12]],
                "serials_extra": max(0, len(serials) - 12),
            }
        )

    if is_dispatch:
        stamped = movement.created_at
        header_shop = from_shop
        prefix = DOC_NUMBER_PREFIX["delivery"]
        kind = "Delivery note"
        doc_type = "delivery"
        document_title = "Delivery note / dispatch voucher"
        doc_number_label = "Delivery No."
        status = "In transit"
        footer = "Delivery note · Awaiting confirmation"
    else:
        stamped = getattr(movement, "responded_at", None) or movement.created_at
        header_shop = to_shop or shop
        prefix = DOC_NUMBER_PREFIX["goods_received"]
        kind = "Goods received"
        doc_type = "goods_received"
        document_title = "Goods received / transfer receipt"
        doc_number_label = "GRN No."
        status = "Received"
        footer = "Goods received · Transfer confirmed"

    stamped = timezone.localtime(stamped)
    ticket = {
        **_supplier_receipt_shop_header(header_shop),
        "receipt_number": format_simple_doc_number(prefix, movement.pk),
        "kind": kind,
        "doc_type": doc_type,
        "document_title": document_title,
        "doc_number_label": doc_number_label,
        "authorised_label": "Authorised by",
        "date": stamped.strftime("%d %b %Y · %H:%M"),
        "party_label": "",
        "client": "",
        "party_phone": "",
        "route_from": from_name,
        "route_to": to_name,
        "rider": rider,
        "cashier": cashier,
        "status": status,
        "lines": ticket_lines,
        "cancelled": False,
        "qty_only": True,
        "total_units": _qty_number(total_units),
        "subtotal": "0",
        "tax_percent": "0",
        "tax_amount": "0",
        "show_tax": False,
        "total": "0",
        "payment": "",
        "payment_details": {"label": "", "lines": []},
        "footer": footer,
        "maintainer": receipt_maintainer_line(pos),
    }
    paper = (
        pos.receipt_paper_width
        if pos.receipt_paper_width in RECEIPT_PAPER_WIDTHS
        else "80"
    )
    meta = _supplier_receipt_print_meta(pos)
    return {
        "receipt_number": ticket["receipt_number"],
        "receipt_text": _render_receipt_text(ticket, paper_width=paper),
        "receipt_ticket": ticket,
        **meta,
    }


def build_stock_request_dispatch_note(
    movement, *, shop: Shop, authorised_by=None
) -> dict:
    """Delivery note printed when the sending shop dispatches a transfer."""
    return build_stock_request_delivery_note(
        movement,
        shop=shop,
        authorised_by=authorised_by,
        variant="dispatch",
    )


def build_stock_request_goods_received(
    movement, *, shop: Shop, authorised_by=None
) -> dict:
    """Receipt printed when the receiving shop confirms goods received."""
    return build_stock_request_delivery_note(
        movement,
        shop=shop,
        authorised_by=authorised_by,
        variant="received",
    )


def build_expense_supplier_receipt(
    expense=None, *, shop: Shop, authorised_by: str = "", expenses=None
) -> dict:
    """Build a supplier copy receipt after registering one or more expenses."""
    rows = [row for row in (expenses or []) if row is not None]
    if not rows and expense is not None:
        rows = [expense]
    first = rows[0] if rows else expense
    pos = get_effective_pos_settings(shop)
    supplier_name = ((first.supplier_name if first else "") or "").strip() or "—"
    dial = ((first.supplier_phone_country_code if first else "") or "").strip()
    phone = ((first.supplier_phone_number if first else "") or "").strip()
    supplier_phone = f"{dial} {phone}".strip()
    client = supplier_name

    categories = []
    for row in rows:
        if hasattr(row, "get_category_display"):
            label = row.get_category_display()
            if label and label not in categories:
                categories.append(label)
    category = categories[0] if len(categories) == 1 else (
        f"{len(rows)} expenses" if len(rows) > 1 else (categories[0] if categories else "")
    )
    payment_label = ""
    if first and hasattr(first, "get_payment_status_display"):
        payment_label = first.get_payment_status_display()

    created = timezone.localtime(first.created_at if first else timezone.now())
    total = Decimal("0.00")
    ticket_lines = []
    for row in rows:
        amount = row.amount
        total += amount
        line_category = ""
        if hasattr(row, "get_category_display"):
            line_category = row.get_category_display() or ""
        ticket_lines.append(
            {
                "name": str(row.name or "Expense"),
                "detail": line_category,
                "qty": 1,
                "price": _receipt_money(amount),
                "total": _receipt_money(amount),
                "serials": [],
                "serials_extra": 0,
            }
        )
    receipt_number = format_simple_doc_number(
        DOC_NUMBER_PREFIX["expense"], getattr(first, "pk", 0) or 0
    )
    if len(rows) > 1 and getattr(rows[-1], "pk", None):
        receipt_number = f"{receipt_number}-{rows[-1].pk}"
    ticket = {
        **_supplier_receipt_shop_header(shop),
        "receipt_number": receipt_number,
        "kind": "Expense",
        "doc_type": "expense",
        "document_title": "Expense claim / payment voucher",
        "doc_number_label": "Claim No.",
        "authorised_label": "Authorised by",
        "date": created.strftime("%d %b %Y · %H:%M"),
        "party_label": "Supplier",
        "client": client,
        "party_phone": supplier_phone,
        "expense_category": category,
        "cashier": authorised_by or "",
        "status": "",
        "lines": ticket_lines or [
            {
                "name": "Expense",
                "detail": "",
                "qty": 1,
                "price": _receipt_money(0),
                "total": _receipt_money(0),
                "serials": [],
                "serials_extra": 0,
            }
        ],
        "cancelled": False,
        "subtotal": _receipt_money(total),
        "tax_percent": "0",
        "tax_amount": _receipt_money(0),
        "show_tax": False,
        "total": _receipt_money(total),
        "payment": payment_label,
        "payment_details": {"label": "", "lines": []},
        "footer": "Expense claim · Payment voucher",
        "maintainer": receipt_maintainer_line(pos),
    }
    paper = (
        pos.receipt_paper_width
        if pos.receipt_paper_width in RECEIPT_PAPER_WIDTHS
        else "80"
    )
    meta = _supplier_receipt_print_meta(pos)
    return {
        "receipt_number": ticket["receipt_number"],
        "receipt_text": _render_receipt_text(ticket, paper_width=paper),
        "receipt_ticket": ticket,
        **meta,
    }


_MOVEMENT_BATCH_META = {
    "in": {
        "title": "Stock in / goods received voucher",
        "doc": "GRN No.",
        "party_label": "Supplier",
        "qty_only": False,
        "footer": "Goods received · Stock in",
    },
    "out": {
        "title": "Stock out / issue voucher",
        "doc": "Voucher No.",
        "party_label": "",
        "qty_only": True,
        "footer": "Stock out · Issue voucher",
    },
    "trade_out": {
        "title": "Trade out voucher",
        "doc": "Trade No.",
        "party_label": "Traded to",
        "qty_only": True,
        "footer": "Trade out · Items released",
    },
    "trade_in": {
        "title": "Trade in / goods received",
        "doc": "Trade No.",
        "party_label": "Received from",
        "qty_only": False,
        "footer": "Trade in · Items received",
    },
    "transfer_out": {
        "title": "Stock transfer / dispatch note",
        "doc": "Transfer No.",
        "party_label": "",
        "qty_only": True,
        "footer": "Transfer sent · Dispatch note",
    },
    "transfer_in": {
        "title": "Stock transfer / goods received",
        "doc": "GRN No.",
        "party_label": "",
        "qty_only": True,
        "footer": "Transfer received · Goods received",
    },
}


def _movement_batch_kind(movements) -> str:
    """Classify a same-post batch of shelf/store ledger movements."""
    from items.models import StockOutReason

    first = movements[0]
    is_in = (getattr(first, "movement_type", "") or "").strip().lower() == "in"
    reason = (getattr(first, "reason", "") or "").strip().lower()
    if is_in:
        if reason == StockOutReason.TRADE_IN:
            return "trade_in"
        if reason == StockOutReason.TRANSFER:
            return "transfer_in"
        return "in"
    if reason == StockOutReason.TRADE_OUT:
        return "trade_out"
    if reason == StockOutReason.TRANSFER:
        return "transfer_out"
    return "out"


def _stock_out_reason_label(reason: str) -> str:
    from items.models import StockOutReason

    return dict(StockOutReason.choices).get(
        (reason or "").strip().lower(), ""
    )


def _movement_transfer_party(movement) -> str:
    """Shop name embedded in the auto transfer note (Sent to / Received from)."""
    note = (getattr(movement, "note", "") or "").strip()
    for lead in ("Sent to", "Received from"):
        if note.lower().startswith(lead.lower()):
            return note[len(lead):].strip()
    return ""


def _movement_batch_receipt(
    movements,
    *,
    shop: Shop | None,
    prefix: str,
    branch_label: str = "",
    authorised_by=None,
    route_from: str = "",
    route_to: str = "",
) -> dict:
    """Print payload for a batch of shelf/store ledger movements posted together."""
    from items.models import StockOutReason, StockPaymentStatus

    movements = [m for m in movements if m is not None]
    pos = get_effective_pos_settings(shop)
    first = movements[0] if movements else None
    kind = _movement_batch_kind(movements) if movements else "in"
    meta = _MOVEMENT_BATCH_META[kind]
    reason = (getattr(first, "reason", "") or "").strip().lower()
    is_transfer = kind in ("transfer_out", "transfer_in")

    other_party = _movement_transfer_party(first) if is_transfer and first else ""
    if is_transfer:
        if kind == "transfer_out":
            route_from = route_from or (shop.name if shop else branch_label)
            route_to = route_to or other_party
        else:
            route_to = route_to or (shop.name if shop else branch_label)
            route_from = route_from or other_party

    supplier_name = (getattr(first, "supplier_name", "") or "").strip()
    supplier_phone = (getattr(first, "supplier_phone", "") or "").strip()
    payment_status = (getattr(first, "payment_status", "") or "").strip()
    payment_label = dict(StockPaymentStatus.choices).get(payment_status, "")

    counterpart_label = ""
    if first is not None and getattr(first, "received_by", None) is not None:
        label = (
            "Delivered by"
            if kind in ("in", "trade_in", "transfer_in")
            else "Received by"
        )
        counterpart_label = (
            f"{label} {employee_display_name(first.received_by)}"
        )

    ticket_lines = []
    total = Decimal("0")
    total_units = Decimal("0")
    total_paid = Decimal("0")
    notes = []
    for line in movements:
        qty = _qty(line.quantity)
        total_units += qty
        priced = not meta["qty_only"] and line.buying_price is not None
        unit = Decimal(line.buying_price or 0) if priced else Decimal("0")
        line_total = (unit * qty).quantize(Decimal("0.01"))
        total += line_total
        name = str(
            getattr(getattr(line, "shelf_item", None), "name", None)
            or getattr(getattr(line, "item", None), "name", None)
            or "Item"
        )
        unit_label = str(getattr(getattr(line, "shelf_item", None), "unit", "") or "").strip()
        detail = f"{unit_label} · " if unit_label else ""
        detail += f"Bal {_qty_number(line.balance_after)}"
        ticket_lines.append(
            {
                "name": name,
                "detail": detail,
                "qty": _qty_number(qty),
                "price": _receipt_money(unit),
                "total": _receipt_money(line_total),
                "serials": [],
                "serials_extra": 0,
            }
        )
        total_paid += Decimal(getattr(line, "amount_paid", 0) or 0)
        note = (getattr(line, "note", "") or "").strip()
        if note and not is_transfer and note not in notes:
            notes.append(note)

    status = ""
    if kind == "out" and reason and reason != StockOutReason.CUSTOM:
        status = _stock_out_reason_label(reason)
    elif kind == "out" and reason == StockOutReason.CUSTOM:
        status = "Custom"
    elif payment_label:
        status = payment_label

    refund = (getattr(first, "refund", "") or "").strip().lower()
    refund_amount = getattr(first, "refund_amount", None)
    if kind == "out" and refund == "yes" and refund_amount:
        notes.append(f"Refund issued: KSh {_receipt_money(refund_amount)}")

    created = timezone.localtime(first.created_at) if first else timezone.localtime()
    receipt_number = format_simple_doc_number(
        prefix, getattr(first, "pk", 0) or 0
    )
    if len(movements) > 1 and getattr(movements[-1], "pk", None):
        receipt_number = f"{receipt_number}-{movements[-1].pk}"

    cashier = employee_display_name(
        authorised_by or getattr(first, "created_by", None)
    )

    ticket = {
        **_supplier_receipt_shop_header(shop),
        "receipt_number": receipt_number,
        "kind": meta["title"],
        "doc_type": kind,
        "document_title": meta["title"],
        "doc_number_label": meta["doc"],
        "authorised_label": "Recorded by",
        "date": created.strftime("%d %b %Y · %H:%M"),
        "party_label": meta["party_label"],
        "client": supplier_name,
        "party_phone": supplier_phone if supplier_phone != supplier_name else "",
        "route_from": route_from,
        "route_to": route_to,
        "receiving_branch": branch_label or ((shop.name or "").strip() if shop else ""),
        "cashier": cashier,
        "status": status,
        "lines": ticket_lines,
        "cancelled": False,
        "qty_only": meta["qty_only"],
        "total_units": _qty_number(total_units),
        "subtotal": _receipt_money(total),
        "tax_percent": "0",
        "tax_amount": _receipt_money(0),
        "show_tax": False,
        "total": _receipt_money(total),
        "payment": payment_label,
        "payment_details": {"label": "", "lines": []},
        "footer": meta["footer"],
        "maintainer": receipt_maintainer_line(pos),
    }
    if counterpart_label:
        ticket["return_notice"] = " · ".join([counterpart_label, *notes])
    elif notes:
        ticket["return_notice"] = " · ".join(notes)
    if not meta["qty_only"] and payment_status in (
        StockPaymentStatus.PAID,
        StockPaymentStatus.PARTIAL,
    ) and total_paid > 0:
        ticket["show_amount_paid"] = True
        ticket["amount_paid"] = _receipt_money(total_paid)
    if (
        not meta["qty_only"]
        and payment_status != StockPaymentStatus.PAID
        and total > 0
    ):
        ticket["balance_due"] = _receipt_money(total - total_paid)

    paper = (
        pos.receipt_paper_width
        if pos.receipt_paper_width in RECEIPT_PAPER_WIDTHS
        else "80"
    )
    meta_out = _supplier_receipt_print_meta(pos)
    return {
        "receipt_number": ticket["receipt_number"],
        "receipt_text": _render_receipt_text(ticket, paper_width=paper),
        "receipt_ticket": ticket,
        **meta_out,
    }


def build_shelf_movement_receipt(
    movements, *, authorised_by=None, route_from: str = "", route_to: str = ""
) -> dict:
    """Print payload after shelf stock in / out / trade / transfer posts."""
    movements = [m for m in movements if m is not None]
    shop = getattr(getattr(movements[0], "shelf_item", None), "shop", None) if movements else None
    return _movement_batch_receipt(
        movements,
        shop=shop,
        prefix=DOC_NUMBER_PREFIX["shelf_movement"],
        authorised_by=authorised_by,
        route_from=route_from,
        route_to=route_to,
    )


def build_store_movement_receipt(
    movements, *, authorised_by=None
) -> dict:
    """Print payload after central-store stock in / out / trade posts."""
    return _movement_batch_receipt(
        movements,
        shop=None,
        prefix=DOC_NUMBER_PREFIX["store_movement"],
        branch_label="Central store",
        authorised_by=authorised_by,
    )


def build_stock_out_voucher(
    movement, *, shop: Shop, authorised_by=None
) -> dict:
    """Issue voucher printed after a shop-floor stock out is submitted."""
    pos = get_effective_pos_settings(shop)
    lines = list(movement.lines.select_related("item").all())
    first = lines[0] if lines else None

    reason = (getattr(first, "reason", "") or "").strip().lower()
    status = _stock_out_reason_label(reason) or "Stock out"
    notes = []
    for line in lines:
        note = (line.note or "").strip()
        if note and note not in notes:
            notes.append(note)
    refund = (getattr(first, "refund", "") or "").strip().lower()
    refund_amount = getattr(first, "refund_amount", None)
    if refund == "yes" and refund_amount:
        notes.append(f"Refund issued: KSh {_receipt_money(refund_amount)}")

    ticket_lines = []
    total_units = Decimal("0")
    for line in lines:
        qty = _qty(line.quantity)
        if qty <= 0:
            continue
        total_units += qty
        serials = list(line.serial_numbers or [])
        ticket_lines.append(
            {
                "name": str(
                    getattr(line.item, "name", None) or line.item_name or "Item"
                ),
                "detail": "",
                "qty": _qty_number(qty),
                "price": "0",
                "total": "0",
                "serials": [str(s) for s in serials[:12]],
                "serials_extra": max(0, len(serials) - 12),
            }
        )

    cashier = employee_display_name(
        authorised_by or getattr(movement, "created_by", None)
    )
    created = timezone.localtime(movement.created_at)
    ticket = {
        **_supplier_receipt_shop_header(shop),
        "receipt_number": format_simple_doc_number(
            DOC_NUMBER_PREFIX["stock_out"], movement.pk
        ),
        "kind": "Stock out",
        "doc_type": "stock_out",
        "document_title": "Stock out / issue voucher",
        "doc_number_label": "Voucher No.",
        "authorised_label": "Authorised by",
        "date": created.strftime("%d %b %Y · %H:%M"),
        "party_label": "",
        "client": "",
        "party_phone": "",
        "receiving_branch": (shop.name or "").strip() if shop else "",
        "cashier": cashier,
        "status": status,
        "lines": ticket_lines,
        "cancelled": False,
        "qty_only": True,
        "total_units": _qty_number(total_units),
        "subtotal": "0",
        "tax_percent": "0",
        "tax_amount": "0",
        "show_tax": False,
        "total": "0",
        "payment": "",
        "payment_details": {"label": "", "lines": []},
        "footer": "Stock out · Issue voucher",
        "maintainer": receipt_maintainer_line(pos),
    }
    if notes:
        ticket["return_notice"] = " · ".join(notes)

    paper = (
        pos.receipt_paper_width
        if pos.receipt_paper_width in RECEIPT_PAPER_WIDTHS
        else "80"
    )
    meta = _supplier_receipt_print_meta(pos)
    return {
        "receipt_number": ticket["receipt_number"],
        "receipt_text": _render_receipt_text(ticket, paper_width=paper),
        "receipt_ticket": ticket,
        **meta,
    }


SHOP_CHECKOUT_CLIENT_CACHE_TTL = 60 * 60 * 24 * 7


def shop_checkout_client_cache_key(client_id: str) -> str:
    return f"shop_checkout_client:{(client_id or '').strip()}"


def get_idempotent_shop_checkout(client_id: str) -> dict | None:
    """Return a prior successful checkout result for this client_id, if any."""
    key = (client_id or "").strip()
    if not key:
        return None
    cached = cache.get(shop_checkout_client_cache_key(key))
    if isinstance(cached, dict) and cached.get("ok"):
        return cached
    return None


def store_idempotent_shop_checkout(client_id: str, result: dict) -> None:
    """Cache a successful checkout so retries with the same client_id do not double-insert."""
    key = (client_id or "").strip()
    if not key or not isinstance(result, dict) or not result.get("ok"):
        return
    cache.set(
        shop_checkout_client_cache_key(key),
        result,
        SHOP_CHECKOUT_CLIENT_CACHE_TTL,
    )


def list_active_riders():
    """Active employees with the Rider role, for POS delivery assignment."""
    from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus

    return list(
        EmployeeProfile.objects.filter(
            role=EmployeeRole.RIDER,
            status=EmployeeStatus.ACTIVE,
        )
        .select_related("user")
        .order_by("employee_id")
    )


def active_riders_payload():
    """JSON-serialisable rider options for the MY-SHOP cart."""
    rows = []
    for profile in list_active_riders():
        name = (
            profile.user.get_full_name()
            or profile.user.first_name
            or profile.user.username
        )
        rows.append(
            {
                "id": profile.pk,
                "employee_id": profile.employee_id,
                "name": name,
                "label": name,
            }
        )
    return rows


def _haversine_km(lat1, lon1, lat2, lon2) -> Decimal:
    """Great-circle distance in kilometres between two WGS84 points."""
    from math import asin, cos, radians, sin, sqrt

    r_km = 6371.0
    phi1, phi2 = radians(float(lat1)), radians(float(lat2))
    d_phi = radians(float(lat2) - float(lat1))
    d_lambda = radians(float(lon2) - float(lon1))
    a = (
        sin(d_phi / 2) ** 2
        + cos(phi1) * cos(phi2) * sin(d_lambda / 2) ** 2
    )
    return Decimal(str(round(2 * r_km * asin(sqrt(a)), 2)))


def _estimate_eta_minutes(distance_km) -> int:
    """Urban bike/moto estimate: ~22 km/h plus a short prep buffer."""
    try:
        km = Decimal(str(distance_km or 0))
    except (InvalidOperation, TypeError, ValueError):
        return 0
    if km <= 0:
        return 0
    travel = (km / Decimal("22")) * Decimal("60")
    return max(5, int(travel.quantize(Decimal("1"))) + 3)


def _route_estimate_from_shop(shop, *, latitude, longitude) -> dict:
    """Fill distance/eta from shop pin when the client did not send them."""
    if (
        latitude is None
        or longitude is None
        or not getattr(shop, "has_coordinates", lambda: False)()
    ):
        return {"distance_km": None, "eta_minutes": None}
    distance_km = _haversine_km(shop.latitude, shop.longitude, latitude, longitude)
    return {
        "distance_km": distance_km,
        "eta_minutes": _estimate_eta_minutes(distance_km),
    }


def _parse_delivery_payload(payload: dict, *, shop=None) -> dict:
    location = (payload.get("delivery_location") or payload.get("location_text") or "").strip()

    lat = payload.get("delivery_lat")
    lng = payload.get("delivery_lng")
    if lat in ("", None):
        lat = None
    if lng in ("", None):
        lng = None
    try:
        latitude = Decimal(str(lat)) if lat is not None else None
        longitude = Decimal(str(lng)) if lng is not None else None
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError("Delivery map coordinates are invalid.")

    if (latitude is None) != (longitude is None):
        raise ValidationError("Delivery needs both latitude and longitude.")

    maps_url = (payload.get("delivery_maps_url") or "").strip()
    if not maps_url and latitude is not None and longitude is not None:
        maps_url = (
            "https://www.google.com/maps/search/?api=1"
            f"&query={latitude},{longitude}"
        )
    elif not maps_url and location:
        from urllib.parse import quote

        maps_url = (
            "https://www.google.com/maps/search/?api=1"
            f"&query={quote(location)}"
        )

    distance_km = None
    eta_minutes = None
    raw_distance = payload.get("delivery_distance_km")
    raw_eta = payload.get("delivery_eta_minutes")
    if raw_distance not in ("", None):
        try:
            distance_km = Decimal(str(raw_distance)).quantize(Decimal("0.01"))
        except (InvalidOperation, TypeError, ValueError):
            raise ValidationError("Delivery distance is invalid.")
        if distance_km < 0:
            raise ValidationError("Delivery distance cannot be negative.")
    if raw_eta not in ("", None):
        try:
            eta_minutes = int(raw_eta)
        except (TypeError, ValueError):
            raise ValidationError("Delivery ETA is invalid.")
        if eta_minutes < 0:
            raise ValidationError("Delivery ETA cannot be negative.")
    if distance_km is None or eta_minutes is None:
        fallback = _route_estimate_from_shop(
            shop, latitude=latitude, longitude=longitude
        )
        if distance_km is None:
            distance_km = fallback["distance_km"]
        if eta_minutes is None:
            eta_minutes = fallback["eta_minutes"]

    rider_ids = payload.get("delivery_rider_ids") or payload.get("rider_ids") or []
    if isinstance(rider_ids, str):
        rider_ids = [part for part in rider_ids.split(",") if part.strip()]
    if not isinstance(rider_ids, (list, tuple)):
        raise ValidationError("Rider selection is invalid.")

    parsed_ids = []
    for raw in rider_ids:
        try:
            rid = int(raw)
        except (TypeError, ValueError):
            raise ValidationError("Rider selection is invalid.")
        if rid > 0:
            parsed_ids.append(rid)

    riders = []
    if parsed_ids:
        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus

        riders = list(
            EmployeeProfile.objects.filter(
                pk__in=parsed_ids,
                role=EmployeeRole.RIDER,
                status=EmployeeStatus.ACTIVE,
            )
        )
        if len(riders) != len(set(parsed_ids)):
            raise ValidationError("One or more selected riders are unavailable.")

    return {
        "location_text": location[:500],
        "latitude": latitude,
        "longitude": longitude,
        "maps_url": maps_url[:500],
        "distance_km": distance_km,
        "eta_minutes": eta_minutes,
        "riders": riders,
    }


def _create_shop_delivery(*, receipt, shop, actor, delivery_payload: dict):
    delivery = ShopDelivery.objects.create(
        receipt=receipt,
        shop=shop,
        status=ShopDeliveryStatus.OPEN,
        location_text=delivery_payload["location_text"],
        latitude=delivery_payload["latitude"],
        longitude=delivery_payload["longitude"],
        maps_url=delivery_payload["maps_url"],
        fee_amount=delivery_payload.get("fee_amount") or Decimal("0.00"),
        distance_km=delivery_payload.get("distance_km"),
        eta_minutes=delivery_payload.get("eta_minutes"),
        created_by=actor,
    )
    riders = delivery_payload.get("riders") or []
    if riders:
        delivery.assigned_riders.set(riders)

    delivery_id = delivery.pk

    def _push_delivery():
        try:
            from employees.web_push import notify_new_delivery

            fresh = (
                ShopDelivery.objects.select_related("receipt", "shop")
                .prefetch_related("assigned_riders")
                .filter(pk=delivery_id)
                .first()
            )
            if fresh is not None:
                notify_new_delivery(fresh)
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "Web Push delivery alert failed for delivery %s", delivery_id
            )

    transaction.on_commit(_push_delivery)
    return delivery


def delivery_available_to_rider(delivery: ShopDelivery, rider) -> bool:
    """True when an open delivery is on this rider's board."""
    if delivery.status != ShopDeliveryStatus.OPEN:
        return False
    assigned = list(delivery.assigned_riders.all())
    if not assigned:
        return True
    return any(int(row.pk) == int(rider.pk) for row in assigned)


def open_deliveries_for_rider(rider):
    """Open jobs this rider may still accept."""
    qs = (
        ShopDelivery.objects.filter(status=ShopDeliveryStatus.OPEN)
        .select_related(
            "receipt",
            "shop",
            "created_by__user",
        )
        .prefetch_related("assigned_riders")
        .order_by("-created_at")
    )
    return [row for row in qs if delivery_available_to_rider(row, rider)]


def rider_delivery_alert_payload(rider) -> dict:
    """Compact open-board snapshot for rider device polling / sound alerts."""
    rows = []
    for delivery in open_deliveries_for_rider(rider):
        assigned_ids = {int(r.pk) for r in delivery.assigned_riders.all()}
        rows.append(
            {
                "id": int(delivery.pk),
                "assigned": bool(assigned_ids) and int(rider.pk) in assigned_ids,
                "shop": delivery.shop.name,
                "receipt_number": delivery.receipt.receipt_number,
                "location_text": delivery.location_text,
                "created_at": delivery.created_at.isoformat()
                if delivery.created_at
                else "",
            }
        )
    return {
        "ok": True,
        "open": rows,
        "open_count": len(rows),
    }


def rider_owned_deliveries(rider, *, statuses=None):
    """Deliveries this rider has accepted (optionally filtered by status)."""
    qs = ShopDelivery.objects.filter(accepted_by=rider).select_related(
        "receipt",
        "shop",
        "accepted_by__user",
    )
    if statuses is not None:
        qs = qs.filter(status__in=statuses)
    return list(qs.order_by("-accepted_at", "-created_at"))


def accept_shop_delivery(*, delivery_id: int, rider) -> ShopDelivery:
    """First rider to accept claims the job; others no longer see it."""
    with transaction.atomic():
        delivery = (
            ShopDelivery.objects.select_for_update()
            .select_related("receipt", "shop")
            .prefetch_related("assigned_riders")
            .filter(pk=delivery_id)
            .first()
        )
        if delivery is None:
            raise ValidationError("Delivery request was not found.")
        if delivery.status != ShopDeliveryStatus.OPEN:
            raise ValidationError("That delivery was already accepted.")
        if not delivery_available_to_rider(delivery, rider):
            raise ValidationError("You are not assigned to this delivery.")
        delivery.status = ShopDeliveryStatus.ACCEPTED
        delivery.accepted_by = rider
        delivery.accepted_at = timezone.now()
        if delivery.eta_minutes:
            from datetime import timedelta

            delivery.expected_at = delivery.accepted_at + timedelta(
                minutes=int(delivery.eta_minutes)
            )
        else:
            delivery.expected_at = None
        delivery.save(
            update_fields=[
                "status",
                "accepted_by",
                "accepted_at",
                "expected_at",
                "updated_at",
            ]
        )
    try:
        from communications.automations import (
            maybe_send_delivery_on_way,
            maybe_send_delivery_triggered_messages,
        )

        maybe_send_delivery_on_way(delivery)
        maybe_send_delivery_triggered_messages(delivery)
    except Exception:
        import logging

        logging.getLogger(__name__).exception(
            "Delivery on-way customer notice failed for delivery %s",
            getattr(delivery, "pk", None),
        )
    return delivery


def _parse_delivery_payment_at(raw):
    """Parse HTML datetime-local / ISO values into an aware datetime."""
    from datetime import datetime

    text = (raw or "").strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    if "T" not in normalized and " " in normalized:
        normalized = normalized.replace(" ", "T", 1)
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValidationError("Enter a valid payment date and time.") from exc
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
    return parsed


def complete_shop_delivery(
    *,
    delivery_id: int,
    rider,
    receiver_name: str = "",
    payment_reference: str = "",
    payment_at=None,
    payment_amount=None,
) -> ShopDelivery:
    """Mark an accepted delivery as delivered (does not change receipt kind/status).

    Sales require a receiver name (defaults to the client name when blank).
    Credits become ``delivered_paid`` when a payment reference is provided,
    otherwise ``delivered`` (not paid).
    """
    from decimal import Decimal, InvalidOperation

    from shops.models import ShopReceiptKind

    with transaction.atomic():
        delivery = (
            ShopDelivery.objects.select_for_update()
            .select_related("receipt", "shop", "receipt__client")
            .filter(pk=delivery_id)
            .first()
        )
        if delivery is None:
            raise ValidationError("Delivery request was not found.")
        if delivery.accepted_by_id != rider.pk:
            raise ValidationError("Only the accepting rider can complete this delivery.")
        if delivery.status != ShopDeliveryStatus.ACCEPTED:
            raise ValidationError("Only accepted deliveries can be marked done.")

        receipt = delivery.receipt
        kind = receipt.kind
        receiver = (receiver_name or "").strip()
        if not receiver and kind == ShopReceiptKind.SALE:
            receiver = (receipt.client_name or "").strip()
        if kind == ShopReceiptKind.SALE and not receiver:
            raise ValidationError("Enter the name of the person who received the goods.")

        reference = (payment_reference or "").strip()[:64]
        paid_at = payment_at
        if isinstance(paid_at, str):
            paid_at = _parse_delivery_payment_at(paid_at)
        amount = None
        if payment_amount not in (None, ""):
            try:
                amount = Decimal(str(payment_amount)).quantize(Decimal("0.01"))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise ValidationError("Enter a valid payment amount.") from exc
            if amount < 0:
                raise ValidationError("Payment amount cannot be negative.")

        if kind == ShopReceiptKind.CREDIT:
            if reference:
                status = ShopDeliveryStatus.DELIVERED_PAID
                if paid_at is None:
                    paid_at = timezone.now()
                if amount is None:
                    due = Decimal(receipt.total or 0) - Decimal(receipt.amount_paid or 0)
                    amount = due if due > 0 else Decimal(receipt.total or 0)
            else:
                status = ShopDeliveryStatus.DELIVERED
                # Unpaid drop-off — clear any accidental payment fields.
                reference = ""
                paid_at = None
                amount = None
        else:
            # Sales are already paid at checkout; capture who received them.
            status = ShopDeliveryStatus.DELIVERED
            reference = ""
            paid_at = None
            amount = None

        delivery.status = status
        delivery.completed_at = timezone.now()
        delivery.receiver_name = receiver[:200]
        delivery.payment_reference = reference
        delivery.payment_at = paid_at
        delivery.payment_amount = amount
        delivery.save(
            update_fields=[
                "status",
                "completed_at",
                "receiver_name",
                "payment_reference",
                "payment_at",
                "payment_amount",
                "updated_at",
            ]
        )
    try:
        from communications.automations import (
            maybe_send_delivery_complete,
            maybe_send_delivery_complete_triggered_messages,
        )

        maybe_send_delivery_complete(delivery)
        maybe_send_delivery_complete_triggered_messages(delivery)
    except Exception:
        import logging

        logging.getLogger(__name__).exception(
            "Delivery complete customer notice failed for delivery %s",
            getattr(delivery, "pk", None),
        )
    return delivery


def initiate_rider_delivery_stk(
    *,
    delivery_id: int,
    rider,
    phone: str = "",
    amount=None,
    request=None,
):
    """STK prompt for collecting credit payment on delivery (does not settle the receipt)."""
    from decimal import Decimal

    from shops.daraja_stk import initiate_stk_push, stk_ready
    from shops.models import ShopReceiptKind

    if not stk_ready():
        raise ValidationError("STK Push is not available right now.")

    delivery = (
        ShopDelivery.objects.select_related("receipt", "shop", "receipt__client")
        .filter(pk=delivery_id)
        .first()
    )
    if delivery is None:
        raise ValidationError("Delivery request was not found.")
    if delivery.accepted_by_id != rider.pk:
        raise ValidationError("Only the accepting rider can prompt payment.")
    if delivery.status != ShopDeliveryStatus.ACCEPTED:
        raise ValidationError("Only active deliveries can collect payment.")
    receipt = delivery.receipt
    if receipt.kind != ShopReceiptKind.CREDIT:
        raise ValidationError("STK collection is only for credit deliveries.")

    due = Decimal(receipt.total or 0) - Decimal(receipt.amount_paid or 0)
    if due <= 0:
        due = Decimal(receipt.total or 0)
    pay_phone = (phone or "").strip() or (receipt.client_phone or "").strip()
    if not pay_phone and receipt.client_id:
        pay_phone = (getattr(receipt.client, "phone_number", "") or "").strip()
    if not pay_phone:
        raise ValidationError("Enter the customer M-Pesa phone number.")

    return initiate_stk_push(
        purpose="credit",
        amount=amount if amount not in (None, "") else due,
        phone=pay_phone,
        account_reference=f"DLV{delivery.pk}"[:12],
        description=f"Delivery {receipt.receipt_number}"[:40],
        shop=delivery.shop,
        profile=rider,
        account_kind="delivery",
        account_id=delivery.pk,
        receipt=receipt,
        request=request,
    )


def complete_shop_checkout(*, shop: Shop, profile, payload: dict, request=None, pos_unrestricted=False) -> dict:
    """
    Complete a MY-SHOP cart checkout.

    Validates the authorising staff 6-digit ID, creates a receipt, and for
    sale/credit deducts shop stock. Quotations never touch stock.

    `pos_unrestricted` (dashboard Sell popup only) skips the company/shop POS
    feature toggles — kind availability, payment-method gates, client-data
    requirement, discount flag, and compulsory printing. HR permission rows
    and role defaults still apply.
    """
    from employees.services import invalid_staff_code_message, verify_active_employee_code
    from items.models import (
        Item,
        ItemComboComponent,
        ItemSerial,
        ShopItemPrice,
        ShopStock,
        StockOutReason,
        StoreStockMovementType,
    )
    from items.store_stock_services import record_store_receipt_movement

    from .models import ShopReceipt, ShopReceiptLine

    kind = (payload.get("kind") or ShopReceiptKind.SALE).strip().lower()
    if kind not in ShopReceiptKind.values:
        raise ValidationError(
            "Choose sale, credit, quotation, trade out, trade in, or gift."
        )

    if kind in (
        ShopReceiptKind.SALE,
        ShopReceiptKind.CREDIT,
        ShopReceiptKind.TRADE_OUT,
        ShopReceiptKind.TRADE_IN,
        ShopReceiptKind.GIFT,
    ):
        require_shop_day_for_sale(shop=shop)

    pos_settings = get_effective_pos_settings(shop)
    if (
        not pos_settings.kind_enabled(kind)
        and not (
            pos_unrestricted
            and kind
            in (
                ShopReceiptKind.SALE,
                ShopReceiptKind.CREDIT,
                ShopReceiptKind.QUOTATION,
                ShopReceiptKind.GIFT,
            )
        )
    ):
        raise ValidationError("That transaction type is disabled in POS settings.")

    # Price editing: floor follows enable_discount; the dashboard Sell popup
    # follows the employee's own "Edit item prices" toggle instead.
    if pos_unrestricted:
        from employees.workspace import cashier_sell_pref_enabled

        price_editable = cashier_sell_pref_enabled(profile, "sell_edit_prices")
    else:
        price_editable = bool(getattr(pos_settings, "enable_discount", True))

    print_via = (payload.get("print_via") or "").strip().lower()
    if (
        kind in (ShopReceiptKind.SALE, ShopReceiptKind.CREDIT)
        and pos_settings.compulsory_print_on_sale
        and not pos_unrestricted
    ):
        if not print_via:
            raise ValidationError("Select a print method before completing the sale.")
        if not pos_settings.print_channel_enabled(print_via):
            raise ValidationError("That print method is disabled in POS settings.")
    elif print_via and not pos_settings.print_channel_enabled(print_via):
        raise ValidationError("That print method is disabled in POS settings.")

    login_code = (payload.get("login_code") or "").strip()
    authorising = verify_active_employee_code(login_code)
    if authorising is None:
        raise ValidationError(invalid_staff_code_message(login_code, shop=shop))

    if kind in (
        ShopReceiptKind.SALE,
        ShopReceiptKind.CREDIT,
        ShopReceiptKind.TRADE_OUT,
        ShopReceiptKind.TRADE_IN,
        ShopReceiptKind.GIFT,
    ):
        from employees.attendance import clock_in_block_message

        block_message = clock_in_block_message(authorising, pos=pos_settings)
        if block_message:
            raise ValidationError(block_message, code="clock_in_required")

    from employees.module_permissions import (
        employee_may_unrestricted,
        ensure_employee_may,
    )

    if pos_unrestricted:
        if not employee_may_unrestricted(authorising, "my-shop", kind):
            raise ValidationError(
                f"You do not have permission to complete a {kind}."
            )
    else:
        ensure_employee_may(
            authorising,
            "my-shop",
            kind,
            message=f"You do not have permission to complete a {kind}.",
        )

    confirm_raw = payload.get("confirm")
    confirm_requested = confirm_raw is True or str(
        confirm_raw or ""
    ).strip().lower() in {"1", "true", "on", "yes"}
    if confirm_requested and not bool(
        getattr(pos_settings, "enable_cart_confirm_receipt", True)
    ):
        raise ValidationError(
            "Confirm receipt at checkout is disabled in POS settings."
        )
    if confirm_requested:
        if kind not in {ShopReceiptKind.SALE, ShopReceiptKind.CREDIT}:
            raise ValidationError(
                "Only sales and credits can be confirmed at checkout."
            )
        ensure_employee_may(
            authorising,
            "my-shop",
            "receipts",
            message="You do not have permission to confirm receipts.",
        )

    client_name = (payload.get("client_name") or "").strip().upper()
    client_phone_raw = (payload.get("client_phone") or "").strip()
    client_phone = format_kenya_phone(client_phone_raw) if client_phone_raw else ""
    collect_client_data = pos_unrestricted or bool(
        getattr(pos_settings, "enable_client_data", True)
    )
    require_client_phone = not pos_unrestricted and collect_client_data and bool(
        getattr(pos_settings, "require_client_phone", False)
    )
    require_client_name = not pos_unrestricted and collect_client_data and bool(
        getattr(pos_settings, "require_client_name", False)
    )
    delivery_wanted = bool(payload.get("delivery"))
    if delivery_wanted and not bool(getattr(pos_settings, "enable_cart_delivery", True)):
        raise ValidationError("Delivery is disabled in POS settings.")
    if delivery_wanted and kind not in {ShopReceiptKind.SALE, ShopReceiptKind.CREDIT}:
        raise ValidationError("Delivery is only available for sales and credits.")

    if (
        not collect_client_data
        and not delivery_wanted
        and kind
        not in {
            ShopReceiptKind.TRADE_OUT,
            ShopReceiptKind.TRADE_IN,
            ShopReceiptKind.GIFT,
        }
    ):
        client_name = ""
        client_phone_raw = ""
        client_phone = ""

    share_whatsapp = bool(payload.get("share_whatsapp"))
    if kind != ShopReceiptKind.QUOTATION:
        share_whatsapp = False
    if share_whatsapp and not collect_client_data:
        raise ValidationError(
            "Client data collection is disabled in POS settings, so WhatsApp share is unavailable."
        )
    if share_whatsapp and not client_phone_raw:
        raise ValidationError("Client phone is required to share on WhatsApp.")

    delivery_payload = None
    if delivery_wanted:
        if not client_name:
            raise ValidationError("Client full name is required for delivery.")
        if not client_phone_raw:
            raise ValidationError("Client phone is required for delivery.")
        delivery_payload = _parse_delivery_payload(payload, shop=shop)

    raw_lines = payload.get("lines") or []
    if not isinstance(raw_lines, list) or not raw_lines:
        raise ValidationError("Add at least one item to the cart.")

    from items.services import _normalize_serial_list

    parsed_lines = []
    errors = []
    item_ids = set()
    for raw in raw_lines:
        try:
            item_id = int(raw.get("id") or raw.get("item_id") or 0)
        except (TypeError, ValueError):
            item_id = 0
        try:
            qty = _parse_qty(raw.get("qty") or raw.get("quantity") or 0)
        except ValidationError:
            qty = Decimal("0")
        try:
            unit_price = _money(raw.get("price") or raw.get("unit_price") or 0)
        except ValidationError as exc:
            errors.extend(exc.messages)
            continue

        serials = _normalize_serial_list(
            raw.get("serials") or raw.get("serial_numbers") or []
        )
        if serials and qty <= 0:
            qty = _qty(len(serials))
        elif serials and qty != len(serials):
            errors.append(
                "Serial-tracked items need one serial number per unit sold."
            )
            continue

        if item_id <= 0 or qty <= 0:
            errors.append("Each cart line needs a valid item and quantity.")
            continue

        item_ids.add(item_id)
        parsed_lines.append(
            {
                "item_id": item_id,
                "qty": qty,
                "unit_price": unit_price,
                "serial_numbers": serials,
            }
        )

    with transaction.atomic():
        # Batch-load items, shop prices, and locked stock rows (avoids N+1 under lock).
        items_by_id = Item.objects.filter(
            pk__in=item_ids, is_suspended=False
        ).in_bulk()

        # Combo cart lines explode into their component items — a combo sale
        # tallies each single item by its portion qty of the combo (price
        # and stock). Component ids join the price/stock lookups below.
        combo_legs = {}
        combo_item_ids = [
            pk
            for pk, item in items_by_id.items()
            if getattr(item, "is_combo", False)
        ]
        if combo_item_ids:
            for leg in (
                ItemComboComponent.objects.filter(combo_id__in=combo_item_ids)
                .select_related("component")
                .order_by("position", "id")
            ):
                combo_legs.setdefault(leg.combo_id, []).append(leg)
            component_ids = {
                leg.component_id
                for legs in combo_legs.values()
                for leg in legs
            }
            if component_ids:
                item_ids = item_ids | component_ids
                items_by_id.update(
                    Item.objects.filter(pk__in=component_ids).in_bulk()
                )
        price_row_by_item = {
            item_id: (price, is_sold)
            for item_id, price, is_sold in ShopItemPrice.objects.filter(
                shop=shop, item_id__in=item_ids
            ).values_list("item_id", "price", "is_sold")
        }
        stock_by_item = {
            row.item_id: row
            for row in ShopStock.objects.select_for_update()
            .filter(shop=shop, item_id__in=item_ids)
            # PK order avoids the Meta.ordering join+filesort under lock and
            # gives a consistent lock-acquisition order across checkouts.
            .order_by("pk")
        }
        missing_stock_ids = [
            item_id for item_id in item_ids if item_id not in stock_by_item
        ]
        if missing_stock_ids:
            ShopStock.objects.bulk_create(
                [
                    ShopStock(shop=shop, item_id=item_id, quantity=0)
                    for item_id in missing_stock_ids
                ],
                ignore_conflicts=True,
            )
            for row in (
                ShopStock.objects.select_for_update()
                .filter(shop=shop, item_id__in=missing_stock_ids)
                .order_by("pk")
            ):
                stock_by_item[row.item_id] = row

        from items.services import last_buying_prices_for_items, resolve_sale_unit_cost

        fallback_costs = {}
        if kind != ShopReceiptKind.QUOTATION:
            fallback_costs = last_buying_prices_for_items(
                item_ids, prefer_shop_id=shop.pk
            )

        # Expand combo lines into their component lines. The combo itself is
        # validated like a normal line (sold-here flag, price floor, trade-in
        # amount); each component then goes through the standard stock,
        # serial, and cost checks below so a combo sale tallies the single
        # items by their portion qtys.
        expanded_lines = []
        for row in parsed_lines:
            item = items_by_id.get(row["item_id"])
            if item is None or not getattr(item, "is_combo", False):
                expanded_lines.append(row)
                continue

            item_id = row["item_id"]
            qty = row["qty"]
            unit_price = row["unit_price"]
            if not getattr(pos_settings, "enable_combo_items", True):
                errors.append(
                    f"“{item.name}” is a combo — combo items are turned off "
                    "in Settings → POS."
                )
                continue
            price_row = price_row_by_item.get(item_id)
            if (
                price_row is not None
                and not price_row[1]
                and kind != ShopReceiptKind.TRADE_IN
            ):
                errors.append(
                    f"“{item.name}” is not sold at {shop.name}."
                )
                continue
            override = price_row[0] if price_row else None
            combo_list_price = item.resolve_list_price(override)
            legs = combo_legs.get(item_id) or []
            if not legs:
                errors.append(
                    f"Combo “{item.name}” has no items — "
                    "set its items in item management."
                )
                continue

            def comp_list_price_of(component):
                comp_price_row = price_row_by_item.get(component.pk)
                comp_override = (
                    comp_price_row[0]
                    if comp_price_row and component.use_individual_shop_prices
                    else None
                )
                return component.resolve_list_price(comp_override)

            # The combo's minimum at this shop is the sum of its
            # components' list prices × their portions — it can never sell
            # below what its items would cost there.
            combo_min = sum(
                comp_list_price_of(leg.component) * leg.qty
                for leg in legs
                if leg.component is not None
            ).quantize(Decimal("0.01"))
            if kind == ShopReceiptKind.TRADE_IN:
                if unit_price <= 0:
                    errors.append(
                        f"Enter the amount owed for “{item.name}”."
                    )
                    continue
            elif not price_editable:
                unit_price = combo_list_price
            elif unit_price < combo_min and (
                unit_price > 0 or combo_list_price > 0
            ):
                errors.append(
                    f"“{item.name}” is below the minimum selling price "
                    f"(KSh {combo_min})."
                )
                continue

            factor = unit_price / combo_min if combo_min > 0 else None
            total_qty = sum(leg.qty for leg in legs)
            target_total = (unit_price * qty).quantize(Decimal("0.01"))

            valid_legs = []
            for leg in legs:
                component = leg.component
                leg_qty = (qty * leg.qty).quantize(_QTY_QUANTUM)
                if leg_qty <= 0:
                    continue
                if component is None or component.is_suspended:
                    errors.append(
                        f"An item in combo “{item.name}” is no longer available."
                    )
                    continue
                valid_legs.append((leg, component, leg_qty))
            running_total = Decimal("0.00")
            for index, (leg, component, leg_qty) in enumerate(valid_legs):
                if index == len(valid_legs) - 1:
                    # Last leg absorbs any rounding drift so the component
                    # line totals always add up to the charged combo total.
                    residual = target_total - running_total
                    comp_unit = (
                        (residual / leg_qty).quantize(Decimal("0.01"))
                        if residual > 0
                        else Decimal("0.00")
                    )
                elif factor is not None:
                    comp_unit = (comp_list_price_of(component) * factor).quantize(
                        Decimal("0.01")
                    )
                else:
                    # Zero-list-price combo with a typed amount: give every
                    # leg the same unit price; the last leg takes the drift.
                    comp_unit = (unit_price / total_qty).quantize(
                        Decimal("0.01")
                    )
                expanded_lines.append(
                    {
                        "item_id": component.pk,
                        "qty": leg_qty,
                        "unit_price": comp_unit,
                        "serial_numbers": [],
                        "from_combo": True,
                    }
                )
                running_total += (comp_unit * leg_qty).quantize(
                    Decimal("0.01")
                )
        parsed_lines = expanded_lines

        prepared = []
        for row in parsed_lines:
            item_id = row["item_id"]
            qty = row["qty"]
            unit_price = row["unit_price"]
            serials = row["serial_numbers"]
            item = items_by_id.get(item_id)
            if item is None:
                errors.append(f"Item #{item_id} is unavailable.")
                continue

            from_combo = bool(row.get("from_combo"))
            price_row = price_row_by_item.get(item_id)
            if (
                not from_combo
                and price_row is not None
                and not price_row[1]
                and kind != ShopReceiptKind.TRADE_IN
            ):
                errors.append(
                    f"“{item.name}” is not sold at {shop.name}."
                )
                continue

            override = price_row[0] if price_row and item.use_individual_shop_prices else None
            list_price = item.resolve_list_price(override)

            if kind == ShopReceiptKind.TRADE_IN:
                if unit_price <= 0 and not from_combo:
                    errors.append(
                        f"Enter the amount owed for “{item.name}”."
                    )
                    continue
            elif not price_editable:
                unit_price = list_price
            elif (
                not from_combo
                and unit_price < item.minimum_selling_price
                and (unit_price > 0 or list_price > 0)
            ):
                # A typed 0 on a deliberately free item (list price 0) is
                # allowed; any other price below the floor is not.
                errors.append(
                    f"“{item.name}” is below the minimum selling price "
                    f"(KSh {item.minimum_selling_price})."
                )
                continue

            stock = stock_by_item.get(item_id)
            track_stock = bool(getattr(pos_settings, "enable_stock_tracking", True))
            item_tracks_stock = track_stock and bool(
                getattr(item, "deduct_stock_on_sale", True)
            )
            if stock is None and item_tracks_stock:
                errors.append(f"Item #{item_id} is unavailable.")
                continue
            if kind != ShopReceiptKind.TRADE_IN and (
                item_tracks_stock
                and kind != ShopReceiptKind.QUOTATION
                and bool(getattr(pos_settings, "block_negative_stock", True))
                and stock.quantity < qty
            ):
                errors.append(
                    f"Insufficient stock for “{item.name}” "
                    f"(available {_qty_label(stock.quantity)}, requested {_qty_label(qty)})."
                )
                continue

            serial_objects = {}
            if item.track_serial_number and kind == ShopReceiptKind.TRADE_IN:
                if not serials:
                    errors.append(f"“{item.name}” requires serial numbers.")
                    continue
                if len(serials) != qty:
                    errors.append(
                        f"“{item.name}”: quantity must match serial count."
                    )
                    continue
                held = list(
                    ItemSerial.objects.select_for_update().filter(
                        item=item,
                        serial_number__in=serials,
                        is_available=True,
                    )
                )
                if held:
                    shown = ", ".join(row.serial_number for row in held[:5])
                    errors.append(
                        f"“{item.name}”: serial already in stock ({shown})."
                    )
                    continue
            elif item.track_serial_number and kind != ShopReceiptKind.QUOTATION:
                if not serials:
                    errors.append(f"“{item.name}” requires serial numbers.")
                    continue
                if len(serials) != qty:
                    errors.append(
                        f"“{item.name}”: quantity must match serial count."
                    )
                    continue
                available = {
                    serial.serial_number: serial
                    for serial in ItemSerial.objects.select_for_update().filter(
                        item=item,
                        shop=shop,
                        serial_number__in=serials,
                        is_available=True,
                    )
                }
                missing = [s for s in serials if s not in available]
                if missing:
                    errors.append(
                        f"“{item.name}”: serial not in stock at {shop.name} "
                        f"({', '.join(missing[:5])}{'…' if len(missing) > 5 else ''})."
                    )
                    continue
                serial_objects = available
            elif serials and not item.track_serial_number:
                serials = []

            unit_cost = Decimal("0.00")
            line_cogs = Decimal("0.00")
            if kind == ShopReceiptKind.TRADE_IN:
                unit_cost = unit_price
                line_cogs = (unit_cost * qty).quantize(Decimal("0.01"))
            elif kind != ShopReceiptKind.QUOTATION:
                last_buy = fallback_costs.get(item_id)
                unit_cost = resolve_sale_unit_cost(
                    stock,
                    fallback=last_buy,
                    sell_ceiling=list_price,
                )
                line_cogs = (unit_cost * qty).quantize(Decimal("0.01"))
                # Free sales (price 0, e.g. items listed as '-' / 0) skip the
                # below-cost guard; positive prices are still floored at cost.
                if unit_cost > 0 and 0 < unit_price < unit_cost:
                    extra = ""
                    try:
                        last_dec = _money(last_buy) if last_buy is not None else Decimal("0.00")
                    except ValidationError:
                        last_dec = Decimal("0.00")
                    if last_dec > 0 and last_dec != unit_cost:
                        extra = f", last buy KSh {last_dec}"
                    errors.append(
                        f"“{item.name}” is below unit cost "
                        f"(sell KSh {unit_price}, cost KSh {unit_cost}{extra})."
                    )
                    continue

            prepared.append(
                {
                    "item": item,
                    "stock": stock,
                    "qty": qty,
                    "unit_price": unit_price,
                    "unit_cost": unit_cost,
                    "line_total": (unit_price * qty).quantize(Decimal("0.01")),
                    "line_cogs": line_cogs,
                    "serial_numbers": serials,
                    "serial_objects": serial_objects,
                }
            )

        if errors:
            raise ValidationError(errors)
        if not prepared:
            raise ValidationError("Add at least one valid item to the cart.")

        requires_client = collect_client_data and kind in {
            ShopReceiptKind.CREDIT,
            ShopReceiptKind.QUOTATION,
        }
        if require_client_phone and not client_phone_raw:
            raise ValidationError("Enter the client phone number before completing.")
        if require_client_name and not client_name:
            raise ValidationError("Enter the client full name before completing.")
        if requires_client and not client_name and not client_phone_raw:
            raise ValidationError(
                "Enter a client name, a phone number, or both for credit and quotation."
            )
        if collect_client_data and kind == ShopReceiptKind.CREDIT:
            from communications.automations import credit_whatsapp_required

            if credit_whatsapp_required() and not client_phone_raw:
                raise ValidationError(
                    "Enter the client phone number so the credit sale can be sent on WhatsApp."
                )
        if collect_client_data and kind in {
            ShopReceiptKind.TRADE_OUT,
            ShopReceiptKind.TRADE_IN,
        }:
            if not client_name:
                raise ValidationError("Enter the client full name.")
            if not client_phone_raw:
                raise ValidationError("Enter the client phone number.")

        if client_phone_raw:
            normalized = _normalize_phone(client_phone_raw)
            if not normalized:
                raise ValidationError(
                    "Enter a valid Kenyan phone number (e.g. 07XX XXX XXX or +2547XXXXXXXX)."
                )
            client_phone = format_kenya_phone(client_phone_raw)
        if share_whatsapp and not client_phone:
            raise ValidationError("Client phone is required to share on WhatsApp.")

        subtotal = sum((row["line_total"] for row in prepared), Decimal("0.00"))
        tax = pos_settings.tax_breakdown(subtotal)
        total = tax["total"]

        delivery_fee = Decimal("0.00")
        if delivery_payload is not None:
            delivery_fee = Decimal(
                getattr(pos_settings, "delivery_amount", 0) or 0
            ).quantize(Decimal("0.01"))
            if delivery_fee < 0:
                delivery_fee = Decimal("0.00")
            delivery_payload["fee_amount"] = delivery_fee
            total = (total + delivery_fee).quantize(Decimal("0.01"))

        payment_method = ShopPaymentMethod.NONE
        tender = {
            "cash": Decimal("0.00"),
            "mpesa": Decimal("0.00"),
            "card": Decimal("0.00"),
            "till": Decimal("0.00"),
        }

        if kind == ShopReceiptKind.SALE:
            if not pos_unrestricted and not pos_settings.cash_sale_checkout_enabled():
                raise ValidationError("No payment methods are enabled in POS settings.")
            payment_method = (payload.get("payment_method") or "").strip().lower()
            if payment_method not in SALE_PAYMENT_METHODS:
                raise ValidationError("Choose an enabled payment method.")
            if not pos_unrestricted and not pos_settings.payment_method_enabled(
                payment_method
            ):
                raise ValidationError("That payment method is disabled in POS settings.")

            channels = payment_method_channels(payment_method)
            if len(channels) == 1:
                tender[channels[0]] = total
            else:
                for channel in channels:
                    tender[channel] = _money(payload.get(f"{channel}_amount") or 0)
                paid = sum(tender.values()).quantize(Decimal("0.01"))
                if paid != total:
                    # Tolerate 1-cent drift from client rounding.
                    if abs(paid - total) <= Decimal("0.01"):
                        last = channels[-1]
                        tender[last] = (tender[last] + (total - paid)).quantize(
                            Decimal("0.01")
                        )
                    else:
                        labels = ", ".join(
                            CHANNEL_LABELS[channel] for channel in channels
                        )
                        raise ValidationError(
                            f"{labels} amounts must add up to the cart total."
                        )
                if any(tender[channel] <= 0 for channel in channels):
                    labels = ", ".join(
                        CHANNEL_LABELS[channel] for channel in channels
                    )
                    raise ValidationError(
                        f"For split payment, {labels} amounts must each be greater than zero."
                    )

        cash_amount = tender["cash"]
        mpesa_amount = tender["mpesa"]
        card_amount = tender["card"]
        till_amount = tender["till"]

        if kind == ShopReceiptKind.SALE:

            mpesa_receipt_number = ""
            from .daraja_stk import require_successful_stk, stk_ready

            stk_id = (payload.get("stk_payment_id") or "").strip()
            if mpesa_amount > 0 and stk_id:
                # STK is optional — only validate when the cashier sent a prompt.
                if not stk_ready():
                    raise ValidationError(
                        "STK Push is not enabled. Clear the STK payment or enable Daraja."
                    )
                if not client_phone_raw:
                    raise ValidationError(
                        "Client phone is required when completing a sale with STK Push."
                    )
                stk_payment = require_successful_stk(
                    public_id=stk_id,
                    expected_amount=mpesa_amount,
                    expected_phone=client_phone_raw,
                    purpose="sale",
                )
                mpesa_receipt_number = stk_payment.mpesa_receipt_number or ""
            else:
                mpesa_receipt_number = (payload.get("mpesa_receipt_number") or "").strip()
        else:
            mpesa_receipt_number = ""

        credit_due_date = None
        if kind == ShopReceiptKind.CREDIT:
            raw_due = (payload.get("credit_due_date") or "").strip()
            if raw_due:
                try:
                    from datetime import date

                    credit_due_date = date.fromisoformat(raw_due)
                except ValueError:
                    raise ValidationError("Enter a valid payment due date.")
                if credit_due_date < timezone.localdate():
                    raise ValidationError("Payment due date cannot be in the past.")

        client = None
        if client_phone and client_name:
            client = upsert_client(
                full_name=client_name,
                phone=client_phone,
                profile=authorising,
            )
        elif kind in {
            ShopReceiptKind.CREDIT,
            ShopReceiptKind.TRADE_OUT,
            ShopReceiptKind.TRADE_IN,
        } and client_phone:
            client = find_client_by_phone(client_phone)
            if client is None:
                client = upsert_client(
                    full_name=client_name or "CUSTOMER",
                    phone=client_phone,
                    profile=authorising,
                )
        receipt = ShopReceipt.objects.create(
            shop=shop,
            receipt_number=_next_receipt_number(shop, kind=kind),
            kind=kind,
            payment_method=payment_method,
            client=client,
            client_name=client_name,
            client_phone=client_phone,
            subtotal=tax["subtotal"],
            tax_percent=tax["tax_percent"],
            tax_amount=tax["tax_amount"],
            total=total,
            cash_amount=cash_amount,
            mpesa_amount=mpesa_amount,
            card_amount=card_amount,
            till_amount=till_amount,
            mpesa_receipt_number=mpesa_receipt_number,
            share_whatsapp=share_whatsapp,
            credit_due_date=credit_due_date,
            created_by=authorising,
            status=(
                ShopReceiptStatus.CONFIRMED
                if kind == ShopReceiptKind.GIFT
                else ShopReceiptStatus.ACTIVE
            ),
        )

        if delivery_payload is not None:
            _create_shop_delivery(
                receipt=receipt,
                shop=shop,
                actor=authorising,
                delivery_payload=delivery_payload,
            )

        if kind == ShopReceiptKind.SALE:
            stk_id = (payload.get("stk_payment_id") or "").strip()
            if stk_id:
                from .daraja_stk import get_stk_payment
                from .models import MpesaStkStatus

                stk_row = get_stk_payment(stk_id)
                if stk_row and stk_row.status == MpesaStkStatus.SUCCESS:
                    stk_row.receipt = receipt
                    stk_row.applied = True
                    stk_row.save(update_fields=["receipt", "applied", "updated_at"])

        line_rows = ShopReceiptLine.objects.bulk_create(
            [
                ShopReceiptLine(
                    receipt=receipt,
                    item=row["item"],
                    item_name=row["item"].name,
                    quantity=row["qty"],
                    unit_price=row["unit_price"],
                    unit_cost=row.get("unit_cost") or Decimal("0.00"),
                    line_total=row["line_total"],
                    line_cogs=row.get("line_cogs") or Decimal("0.00"),
                    serial_numbers=row.get("serial_numbers") or [],
                )
                for row in prepared
            ]
        )

        if kind == ShopReceiptKind.CREDIT and receipt.client_id:
            from shops.credit_audit import log_credit_receipt_issued

            log_credit_receipt_issued(receipt=receipt)

        stock_updates = []
        if kind == ShopReceiptKind.TRADE_IN:
            from items.services import apply_stock_in_average_cost

            now = timezone.now()
            stocks_to_update = []
            items_to_update = []
            serials_to_update = []
            track_stock = bool(getattr(pos_settings, "enable_stock_tracking", True))
            for row in prepared:
                stock = row["stock"]
                item = row["item"]
                qty = row["qty"]
                if track_stock:
                    apply_stock_in_average_cost(
                        stock,
                        qty=qty,
                        unit_cost=row.get("unit_cost") or row["unit_price"],
                    )
                    stock.quantity += qty
                    stock.updated_at = now
                    item.stock += qty
                    item.updated_at = now
                    stocks_to_update.append(stock)
                    items_to_update.append(item)
                    record_store_receipt_movement(
                        actor=authorising,
                        item=item,
                        quantity=qty,
                        movement_type=StoreStockMovementType.IN,
                        reason=StockOutReason.TRADE_IN,
                        note=(
                            f"{receipt.receipt_number} · Trade in · {shop.name}"
                        ),
                    )
                for serial in row.get("serial_numbers") or []:
                    existing = (
                        ItemSerial.objects.select_for_update()
                        .filter(item=item, serial_number=serial)
                        .first()
                    )
                    if existing is None:
                        serials_to_update.append(
                            ItemSerial(
                                item=item,
                                shop=shop,
                                serial_number=serial,
                                is_available=True,
                            )
                        )
                    else:
                        existing.shop = shop
                        existing.is_available = True
                        existing.updated_at = now
                        existing.save(
                            update_fields=["shop", "is_available", "updated_at"]
                        )
                stock_updates.append(
                    {
                        "id": item.pk,
                        "quantity": _qty_number(
                            stock.quantity if stock is not None else 0
                        ),
                    }
                )
            if stocks_to_update:
                ShopStock.objects.bulk_update(
                    stocks_to_update,
                    ["quantity", "average_cost", "updated_at"],
                )
            if items_to_update:
                Item.objects.bulk_update(items_to_update, ["stock", "updated_at"])
            if serials_to_update:
                ItemSerial.objects.bulk_create(serials_to_update)
            if track_stock:
                _create_trade_in_stock_movements(
                    shop=shop,
                    receipt=receipt,
                    actor=authorising,
                    lines=prepared,
                )
        elif kind != ShopReceiptKind.QUOTATION:
            now = timezone.now()
            stocks_to_update = []
            items_to_update = []
            serials_to_update = []
            track_stock = bool(getattr(pos_settings, "enable_stock_tracking", True))
            for row in prepared:
                stock = row["stock"]
                item = row["item"]
                if track_stock:
                    stock.quantity -= row["qty"]
                    stock.updated_at = now
                    item.stock = max(0, item.stock - row["qty"])
                    item.updated_at = now
                    stocks_to_update.append(stock)
                    items_to_update.append(item)
                    record_store_receipt_movement(
                        actor=authorising,
                        item=item,
                        quantity=row["qty"],
                        movement_type=StoreStockMovementType.OUT,
                        reason=(
                            StockOutReason.TRADE_OUT
                            if kind == ShopReceiptKind.TRADE_OUT
                            else (
                                StockOutReason.GIFT
                                if kind == ShopReceiptKind.GIFT
                                else ""
                            )
                        ),
                        note=(
                            f"{receipt.receipt_number} · "
                            f"{receipt.get_kind_display()} · {shop.name}"
                        ),
                    )
                stock_updates.append(
                    {
                        "id": item.pk,
                        "quantity": _qty_number(
                            stock.quantity if stock is not None else 0
                        ),
                    }
                )
                serial_objects = row.get("serial_objects") or {}
                for serial in row.get("serial_numbers") or []:
                    obj = serial_objects.get(serial)
                    if obj is None:
                        continue
                    obj.is_available = False
                    obj.updated_at = now
                    serials_to_update.append(obj)
            if stocks_to_update:
                ShopStock.objects.bulk_update(
                    stocks_to_update, ["quantity", "updated_at"]
                )
            if items_to_update:
                Item.objects.bulk_update(items_to_update, ["stock", "updated_at"])
            if serials_to_update:
                ItemSerial.objects.bulk_update(
                    serials_to_update, ["is_available", "updated_at"]
                )

            if track_stock and kind == ShopReceiptKind.TRADE_OUT:
                _create_trade_out_stock_movement(
                    shop=shop,
                    receipt=receipt,
                    actor=authorising,
                    lines=prepared,
                )

        confirm_result = None
        if confirm_requested:
            confirm_result = confirm_shop_receipt(
                shop=shop,
                receipt_id=receipt.pk,
                actor=authorising,
                mpesa_receipt_number=(
                    payload.get("confirm_mpesa_receipt_number")
                    or payload.get("mpesa_receipt_number")
                    or ""
                ).strip(),
                payment_at=(payload.get("confirm_payment_at") or "").strip()
                or None,
                amount=payload.get("confirm_amount"),
                payment_method=(
                    payload.get("confirm_payment_method") or ""
                ).strip(),
            )
            receipt.refresh_from_db()

    ticket = _build_receipt_ticket_data(receipt, line_rows)
    message = _render_receipt_text(ticket)
    qr = receipt_qr_for_receipt(receipt, pos_settings)
    print_copies = build_receipt_print_copies(
        ticket, settings_row=pos_settings, qr=qr, kind=receipt.kind
    )
    whatsapp_url = ""
    if share_whatsapp:
        whatsapp_url = _whatsapp_url(phone=client_phone, text=message)

    try:
        from communications.automations import maybe_send_receipt_share

        maybe_send_receipt_share(receipt, message=message, request=request)
    except Exception:
        import logging

        logging.getLogger(__name__).exception("WhatsApp receipt share failed")

    try:
        from communications.automations import maybe_send_triggered_messages

        maybe_send_triggered_messages(receipt, request=request)
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Triggered messages failed")

    return {
        "receipt": receipt,
        "receipt_number": receipt.receipt_number,
        "kind": receipt.kind,
        "kind_label": receipt.get_kind_display(),
        "total": str(receipt.total),
        "delivery_fee": str(delivery_fee),
        "whatsapp_url": whatsapp_url,
        "message": message,
        "receipt_ticket": ticket,
        "print_copies": print_copies,
        "print_via": print_via,
        "print_required": bool(
            kind in (ShopReceiptKind.SALE, ShopReceiptKind.CREDIT)
            and pos_settings.compulsory_print_on_sale
        ),
        "authorised_by": authorising.user.get_full_name()
        or authorising.user.username,
        "receipt_qr": qr,
        "receipt_font": receipt_font_style(pos_settings),
        "receipt_paper_width": (
            pos_settings.receipt_paper_width
            if pos_settings.receipt_paper_width in RECEIPT_PAPER_WIDTHS
            else "80"
        ),
        "stock_updates": stock_updates,
        "mpesa_receipt_number": receipt.mpesa_receipt_number or "",
        "confirmed": receipt.status == ShopReceiptStatus.CONFIRMED,
        "receipt_status": receipt.status,
        "receipt_status_label": receipt.get_status_display(),
        "confirm_message": (confirm_result or {}).get("message") or "",
    }


def get_open_shop_day(shop: Shop):
    """Return the currently open day session for a shop, if any."""
    from .models import ShopDaySession

    return (
        ShopDaySession.objects.filter(shop=shop, closed_at__isnull=True)
        .select_related("opened_by__user")
        .first()
    )


def get_last_closed_shop_day(shop: Shop):
    """Most recently closed day session for a shop (for opening balance hints)."""
    from .models import ShopDaySession

    return (
        ShopDaySession.objects.filter(shop=shop, closed_at__isnull=False)
        .select_related("closed_by__user", "opened_by__user")
        .order_by("-closed_at")
        .first()
    )


def get_last_shop_day_for(shop: Shop, profile):
    """Most recent day session this employee opened (open or closed).

    A shop day belongs to the cashier who opened it — their day report and
    day history cover their own sessions, not a colleague's.
    """
    from .models import ShopDaySession

    return (
        ShopDaySession.objects.filter(shop=shop, opened_by=profile)
        .select_related("closed_by__user", "opened_by__user")
        .order_by("-opened_at")
        .first()
    )


def session_activity_start(session):
    """Lower bound of a day session's activity window.

    Till hand-over: receipts (and other till activity) stamped after the
    previous session closed are allocated to the next session that opens,
    so the window reaches back to that close instead of ``opened_at``.
    A shop's first-ever session starts at ``opened_at``. The result is
    cached on the instance as ``_activity_start`` — bulk callers should
    pre-stamp it with :func:`stamp_session_activity_starts`.
    """
    start = getattr(session, "_activity_start", None)
    if start is not None:
        return start
    from .models import ShopDaySession

    start = (
        ShopDaySession.objects.filter(
            shop_id=session.shop_id,
            closed_at__isnull=False,
            closed_at__lte=session.opened_at,
        )
        .order_by("-closed_at")
        .values_list("closed_at", flat=True)
        .first()
    ) or session.opened_at
    session._activity_start = start
    return start


def stamp_session_activity_starts(sessions) -> None:
    """Bulk-set ``_activity_start`` for :func:`session_activity_start`.

    One query for every shop covered — for each session the window opens
    at the latest ``closed_at`` on or before its ``opened_at``.
    """
    sessions = [s for s in sessions if s is not None]
    if not sessions:
        return
    from bisect import bisect_right

    from .models import ShopDaySession

    closes = {}
    for shop_id, closed_at in ShopDaySession.objects.filter(
        shop_id__in={s.shop_id for s in sessions},
        closed_at__isnull=False,
    ).values_list("shop_id", "closed_at"):
        closes.setdefault(shop_id, []).append(closed_at)
    for stamps in closes.values():
        stamps.sort()
    for session in sessions:
        stamps = closes.get(session.shop_id) or []
        idx = bisect_right(stamps, session.opened_at)
        session._activity_start = (
            stamps[idx - 1] if idx else session.opened_at
        )


def _session_window_end(session):
    """Exclusive upper bound for a session's activity window.

    A live session's bound is "now" — nudged a microsecond so rows stamped in
    the same clock tick (coarse timer granularity) still count.
    """
    if session.closed_at is not None:
        return session.closed_at
    from datetime import timedelta

    return timezone.now() + timedelta(microseconds=1)


def _money_or_zero(value) -> Decimal:
    try:
        return Decimal(str(value or 0)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0.00")


def _receipt_original_tender(
    cash_amount, mpesa_amount, return_payment_events, card_amount=0,
    till_amount=0,
):
    """Rebuild cash/M-Pesa/card/till taken at sale time (current + refunded)."""
    cash = _money_or_zero(cash_amount)
    mpesa = _money_or_zero(mpesa_amount)
    card = _money_or_zero(card_amount)
    till = _money_or_zero(till_amount)
    for event in return_payment_events or []:
        if not isinstance(event, dict):
            continue
        cash += _money_or_zero(event.get("cash"))
        mpesa += _money_or_zero(event.get("mpesa"))
        card += _money_or_zero(event.get("card"))
        till += _money_or_zero(event.get("till"))
    return cash, mpesa, card, till


def _parse_return_payment_at(raw):
    from django.utils.dateparse import parse_datetime

    if raw is None:
        return None
    if hasattr(raw, "tzinfo"):
        return raw
    text = str(raw).strip()
    if not text:
        return None
    return parse_datetime(text)


def _iter_return_payment_events(return_payment_events):
    for event in return_payment_events or []:
        if not isinstance(event, dict):
            continue
        happened_at = _parse_return_payment_at(event.get("at"))
        if happened_at is None:
            continue
        cash = _money_or_zero(event.get("cash"))
        mpesa = _money_or_zero(event.get("mpesa"))
        card = _money_or_zero(event.get("card"))
        till = _money_or_zero(event.get("till"))
        if cash <= 0 and mpesa <= 0 and card <= 0 and till <= 0:
            continue
        yield {
            "at": happened_at,
            "cash": cash,
            "mpesa": mpesa,
            "card": card,
            "till": till,
            "by_id": event.get("by_id"),
        }


def _append_return_payment_event(
    receipt, *, at, cash, mpesa, by_id, card=0, till=0
) -> bool:
    """Record a till refund for a customer return. Returns True if anything stored."""
    cash = _money_or_zero(cash)
    mpesa = _money_or_zero(mpesa)
    card = _money_or_zero(card)
    till = _money_or_zero(till)
    if cash <= 0 and mpesa <= 0 and card <= 0 and till <= 0:
        return False
    events = [
        event
        for event in (receipt.return_payment_events or [])
        if isinstance(event, dict)
    ]
    events.append(
        {
            "at": at.isoformat(),
            "cash": str(cash),
            "mpesa": str(mpesa),
            "card": str(card),
            "till": str(till),
            "by_id": by_id,
        }
    )
    receipt.return_payment_events = events
    return True


# Receipt statuses whose tender counts as money in the till — a pending
# (active) receipt is not money at hand; its tender lands in the session
# where it clears (confirmed_payment_at).
TILL_MONEY_STATUSES = frozenset(
    {ShopReceiptStatus.CONFIRMED, ShopReceiptStatus.PARTIAL_RETURN}
)


def _receipt_paid_q():
    """Receipts whose tender was actually collected.

    A partial return on a still-pending receipt flips it to PARTIAL_RETURN
    without any money changing hands, so status alone is not enough — the
    receipt needs a payment marker (confirmed_payment_at, or a settled
    credit/trade origin). Confirmed receipts count outright.
    """
    from django.db.models import Q

    return (
        Q(status=ShopReceiptStatus.CONFIRMED)
        | Q(confirmed_payment_at__isnull=False)
        | Q(settled_from_credit=True)
        | Q(settled_from_trade=True)
    )


def _collect_return_payment_events(
    *, shop_id, start, end, counted_statuses=None
) -> list:
    """Flat refund events for a shop whose timestamp falls in [start, end)."""
    return _collect_return_payment_events_for_shops(
        shop_ids=[shop_id], start=start, end=end,
        counted_statuses=counted_statuses,
    ).get(shop_id, [])


def _collect_return_payment_events_for_shops(
    *, shop_ids, start, end, counted_statuses=None
) -> dict:
    """``shop_id -> flat refund events`` in one query.

    Same result as calling _collect_return_payment_events per shop, but a
    single receipt scan — analytics pages iterate every active shop.

    Only receipts whose payment was confirmed can refund: a pending
    receipt's return shrinks expected tender, it is not money out — so
    events recorded on never-paid receipts are skipped here too.
    """
    from .models import ShopReceipt

    events_by_shop = {shop_id: [] for shop_id in shop_ids}
    if start >= end or not shop_ids:
        return events_by_shop
    qs = ShopReceipt.objects.filter(
        shop_id__in=shop_ids,
        kind=ShopReceiptKind.SALE,
        last_returned_at__gte=start,
    ).filter(_receipt_paid_q())
    if counted_statuses is not None:
        qs = qs.filter(status__in=counted_statuses)
    rows = qs.exclude(return_payment_events=[]).values(
        "shop_id", "return_payment_events"
    )
    for row in rows:
        for event in _iter_return_payment_events(row.get("return_payment_events")):
            if start <= event["at"] < end:
                events_by_shop.setdefault(row["shop_id"], []).append(event)
    return events_by_shop


def _session_cleared_pending_sales(*, shop_id, start, end, counted_statuses=None):
    """Pending sales printed before `start` and confirmed inside [start, end).

    These are receipts a previous session showed as pending — the money is
    tendered when the receipt clears (`confirmed_payment_at`), so it lands in
    the session that collected it, not the session that printed it. The
    collecting session counts it in Expected; the printing session keeps the
    sale but drops the money expectation.
    """
    from .models import ShopReceipt

    qs = ShopReceipt.objects.filter(
        shop_id=shop_id,
        kind=ShopReceiptKind.SALE,
        settled_from_credit=False,
        settled_from_trade=False,
        status__in=TILL_MONEY_STATUSES,
        created_at__lt=start,
        confirmed_payment_at__gte=start,
        confirmed_payment_at__lt=end,
    )
    if counted_statuses is not None:
        qs = qs.filter(status__in=counted_statuses)
    return qs


def _session_credit_collections(*, shop_id, start, end):
    """Money collected against credit receipts inside [start, end).

    Client-linked credits log a PAYMENT_* account event per collection.
    Credits with no client only stamp ``confirmed_payment_at`` on each
    collection, so their running paid total attributes to whichever session
    holds the latest payment.
    """
    from django.db.models import Q

    from .models import (
        ClientCreditAccountEvent,
        ClientCreditAccountEventKind,
        ShopReceipt,
    )

    channel_for = {
        ClientCreditAccountEventKind.PAYMENT_CASH: "cash",
        ClientCreditAccountEventKind.PAYMENT_MPESA: "mpesa",
        ClientCreditAccountEventKind.PAYMENT_CARD: "card",
        ClientCreditAccountEventKind.PAYMENT_TILL: "till",
    }
    event_qs = ClientCreditAccountEvent.objects.filter(
        shop_id=shop_id,
        kind__in=tuple(channel_for),
    )
    if start is not None:
        event_qs = event_qs.filter(occurred_at__gte=start)
    if end is not None:
        event_qs = event_qs.filter(occurred_at__lt=end)
    rows = []
    for event in event_qs.select_related(
        "receipt", "client", "actor__user"
    ).order_by("occurred_at", "pk"):
        rows.append(
            {
                "at": event.occurred_at,
                "channel": channel_for[event.kind],
                "amount": _money_or_zero(event.amount),
                "receipt": event.receipt,
                "event": event,
            }
        )
    walkin_qs = ShopReceipt.objects.filter(
        Q(kind=ShopReceiptKind.CREDIT)
        | Q(kind=ShopReceiptKind.SALE, settled_from_credit=True),
        shop_id=shop_id,
        client__isnull=True,
        amount_paid__gt=0,
        confirmed_payment_at__isnull=False,
    )
    if start is not None:
        walkin_qs = walkin_qs.filter(confirmed_payment_at__gte=start)
    if end is not None:
        walkin_qs = walkin_qs.filter(confirmed_payment_at__lt=end)
    for receipt in walkin_qs:
        cash, mpesa, card, till = _receipt_original_tender(
            receipt.cash_amount,
            receipt.mpesa_amount,
            receipt.return_payment_events,
            card_amount=receipt.card_amount,
            till_amount=receipt.till_amount,
        )
        rows.append(
            {
                "at": receipt.confirmed_payment_at,
                "channel": "",
                "amount": cash + mpesa + card + till,
                "cash": cash,
                "mpesa": mpesa,
                "card": card,
                "till": till,
                "receipt": receipt,
                "event": None,
            }
        )
    rows.sort(key=lambda row: row["at"])
    return rows


def credit_collection_rows(*, shop_id, start, end) -> dict:
    """Line-level credit collections inside ``[start, end)``.

    Itemises every collection — client-account PAYMENT_* events plus the
    running paid total on client-less credits — so money that cleared a
    credit slip can sit beside sales without counting as a sale. Shared by
    the day session report and the analytics Sales page.
    """
    credit_channel_labels = {
        "cash": "Cash",
        "mpesa": "M-Pesa",
        "card": "Card",
        "till": "M-Pesa Till",
    }
    credit_payment_rows = []
    credit_pay_totals = {
        "cash": Decimal("0.00"),
        "mpesa": Decimal("0.00"),
        "card": Decimal("0.00"),
        "till": Decimal("0.00"),
    }
    converted_receipt_ids = set()
    for collection in _session_credit_collections(
        shop_id=shop_id,
        start=start,
        end=end,
    ):
        receipt = collection["receipt"]
        converted = bool(
            receipt is not None and receipt.settled_from_credit
        )
        if converted:
            converted_receipt_ids.add(receipt.pk)
        event = collection["event"]
        if event is not None:
            channel = collection["channel"]
            amount = collection["amount"]
            credit_pay_totals[channel] += amount
            meta = event.meta or {}
            due_after = None
            raw_due = meta.get("due_after")
            if raw_due not in (None, ""):
                try:
                    due_after = Decimal(str(raw_due)).quantize(Decimal("0.01"))
                except (InvalidOperation, TypeError, ValueError):
                    due_after = None
            collected_by = ""
            if event.actor_id and event.actor.user_id:
                actor_user = event.actor.user
                collected_by = (
                    f"{actor_user.first_name or ''} "
                    f"{actor_user.last_name or ''}".strip()
                    or actor_user.username
                )
            client_label = (
                (event.client.full_name or "").strip()
                if event.client_id
                else ""
            )
            if not client_label and receipt is not None:
                client_label = (receipt.client_name or "").strip()
            credit_payment_rows.append(
                {
                    "at": collection["at"],
                    "number": (
                        receipt_tally_code(receipt)
                        if receipt is not None
                        else "—"
                    ),
                    "printed_at": (
                        receipt.created_at if receipt is not None else None
                    ),
                    "client": client_label or "—",
                    "channel": channel,
                    "channel_label": credit_channel_labels[channel],
                    "ref": (meta.get("mpesa_receipt_number") or "").strip(),
                    "by": collected_by or "—",
                    "converted": converted,
                    "cleared": bool(meta.get("cleared")),
                    "due_after": due_after,
                    "amount": amount,
                }
            )
            continue
        # Client-less credit — no account events; the row is the receipt's
        # running paid total attributed to its latest payment.
        cash = collection["cash"]
        mpesa = collection["mpesa"]
        card = collection["card"]
        till = collection.get("till", Decimal("0.00"))
        credit_pay_totals["cash"] += cash
        credit_pay_totals["mpesa"] += mpesa
        credit_pay_totals["card"] += card
        credit_pay_totals["till"] += till
        used_channels = [
            credit_channel_labels[key]
            for key, value in (
                ("cash", cash),
                ("mpesa", mpesa),
                ("card", card),
                ("till", till),
            )
            if value > 0
        ]
        paid_total, due_total = _credit_paid_and_due(receipt)
        credit_payment_rows.append(
            {
                "at": collection["at"],
                "number": receipt_tally_code(receipt),
                "printed_at": receipt.created_at,
                "client": (receipt.client_name or "").strip() or "—",
                "channel": "",
                "channel_label": " + ".join(used_channels) or "—",
                "ref": (receipt.mpesa_receipt_number or "").strip(),
                "by": "—",
                "converted": converted,
                "cleared": due_total <= 0,
                "due_after": due_total if due_total > 0 else None,
                "amount": paid_total,
            }
        )
    return {
        "rows": credit_payment_rows,
        "count": len(credit_payment_rows),
        "receipts_converted": len(converted_receipt_ids),
        "cash": credit_pay_totals["cash"],
        "mpesa": credit_pay_totals["mpesa"],
        "card": credit_pay_totals["card"],
        "till": credit_pay_totals["till"],
        "total": sum(credit_pay_totals.values(), Decimal("0.00")),
    }


def _session_trade_payments(*, shop_id, start, end):
    """Cash/M-Pesa/card settlement events on trade receipts inside [start, end).

    Trade-out collections are money into the till; trade-in payouts are money
    out (the shop pays the customer for the goods traded in).
    """
    from django.db.models import Q

    from .models import ShopReceipt

    rows = []
    for receipt in (
        ShopReceipt.objects.filter(
            Q(kind__in=(ShopReceiptKind.TRADE_OUT, ShopReceiptKind.TRADE_IN))
            | Q(settled_from_trade=True),
            shop_id=shop_id,
            created_at__lt=end,
        )
        .exclude(trade_settlements=[])
        .select_related("created_by__user")
    ):
        direction = (
            "out" if receipt.kind == ShopReceiptKind.TRADE_IN else "in"
        )
        for event in receipt.trade_settlements or []:
            if not isinstance(event, dict) or event.get("type") != "payment":
                continue
            happened_at = _parse_return_payment_at(event.get("at"))
            if happened_at is None or not (start <= happened_at < end):
                continue
            amount = _money_or_zero(event.get("amount"))
            if amount <= 0:
                continue
            method = str(event.get("method") or "").strip().lower()
            if method not in ("cash", "mpesa", "card", "till"):
                method = "cash"
            rows.append(
                {
                    "at": happened_at,
                    "channel": method,
                    "amount": amount,
                    "direction": direction,
                    "receipt": receipt,
                    "by_id": event.get("by_id"),
                    "ref": (event.get("mpesa_receipt_number") or "").strip(),
                }
            )
    rows.sort(key=lambda row: row["at"])
    return rows


def _session_activity_totals(
    session,
    *,
    sales=None,
    expenses=None,
    supplier_payments=None,
    refunds=None,
    prepayments=None,
    cleared_sales=None,
    credit_collections=None,
    trade_payments=None,
) -> dict:
    """Cash/M-Pesa sales and paid outflows inside a day session window.

    Cashbox expected cash = opening cash + cash sales + credit/trade
    collections + customer prepayments (cash) − return refunds − expenses
    paid − owner drawings (cash) − suppliers paid − trade-in payouts.
    M-Pesa/card follow the same shape. Owner drawings are equity, not
    operating expense.

    Sales use original tender (including later-returned receipts). A pending
    receipt confirmed in a *different* session keeps its sale on the
    printing session but its tender is deducted from that session's
    Expected — the money moved to the collecting till, which counts it in
    its own Expected. Refunds are subtracted on the day the return happened.
    """
    from .models import ExpenseCategory

    opened = session_activity_start(session)
    closed = _session_window_end(session)
    cash_sales = Decimal("0.00")
    mpesa_sales = Decimal("0.00")
    card_sales = Decimal("0.00")
    till_sales = Decimal("0.00")
    sales_count = 0
    elsewhere_cash = Decimal("0.00")
    elsewhere_mpesa = Decimal("0.00")
    elsewhere_card = Decimal("0.00")
    elsewhere_till = Decimal("0.00")
    elsewhere_count = 0
    cash_refunds = Decimal("0.00")
    mpesa_refunds = Decimal("0.00")
    card_refunds = Decimal("0.00")
    till_refunds = Decimal("0.00")
    cleared_cash = Decimal("0.00")
    cleared_mpesa = Decimal("0.00")
    cleared_card = Decimal("0.00")
    cleared_till = Decimal("0.00")
    cleared_count = 0
    credit_cash = Decimal("0.00")
    credit_mpesa = Decimal("0.00")
    credit_card = Decimal("0.00")
    credit_till = Decimal("0.00")
    credit_count = 0
    trade_collected_cash = Decimal("0.00")
    trade_collected_mpesa = Decimal("0.00")
    trade_collected_card = Decimal("0.00")
    trade_collected_till = Decimal("0.00")
    trade_collected_count = 0
    trade_paid_cash = Decimal("0.00")
    trade_paid_mpesa = Decimal("0.00")
    trade_paid_card = Decimal("0.00")
    trade_paid_till = Decimal("0.00")
    trade_paid_count = 0
    expenses_paid = Decimal("0.00")
    drawings_paid = Decimal("0.00")
    drawings_cash = Decimal("0.00")
    drawings_mpesa = Decimal("0.00")
    drawings_card = Decimal("0.00")
    drawings_till = Decimal("0.00")
    suppliers_paid = Decimal("0.00")
    prepayments_cash = Decimal("0.00")
    prepayments_mpesa = Decimal("0.00")
    prepayments_card = Decimal("0.00")
    prepayments_till = Decimal("0.00")
    prepayments_count = 0

    for sale in sales or []:
        when = sale["created_at"]
        if opened <= when < closed:
            cash, mpesa, card, till = _receipt_original_tender(
                sale.get("cash_amount"),
                sale.get("mpesa_amount"),
                sale.get("return_payment_events"),
                card_amount=sale.get("card_amount"),
                till_amount=sale.get("till_amount"),
            )
            cash_sales += cash
            mpesa_sales += mpesa
            card_sales += card
            till_sales += till
            sales_count += 1
            cleared_at = sale.get("confirmed_payment_at")
            # Pending receipt confirmed outside this window — collected
            # into another session's till. The sale stays attributed here
            # but the money is owed by the collecting till, so the tender
            # is deducted from this session's Expected (the deficit is
            # cleared — the report only notes who collected it).
            if cleared_at is not None and not (opened <= cleared_at < closed):
                elsewhere_cash += cash
                elsewhere_mpesa += mpesa
                elsewhere_card += card
                elsewhere_till += till
                elsewhere_count += 1

    for event in refunds or []:
        when = event.get("at")
        if when is None:
            continue
        if opened <= when < closed:
            cash_refunds += _money_or_zero(event.get("cash"))
            mpesa_refunds += _money_or_zero(event.get("mpesa"))
            card_refunds += _money_or_zero(event.get("card"))
            till_refunds += _money_or_zero(event.get("till"))

    for row in cleared_sales or []:
        # Cleared in this window but printed before it — otherwise the
        # receipt is already a normal in-window sale.
        when = row.get("at") or row.get("confirmed_payment_at")
        created = row.get("created_at")
        if when is None or created is None:
            continue
        if opened <= when < closed and created < opened:
            cash, mpesa, card, till = _receipt_original_tender(
                row.get("cash_amount"),
                row.get("mpesa_amount"),
                row.get("return_payment_events"),
                card_amount=row.get("card_amount"),
                till_amount=row.get("till_amount"),
            )
            cleared_cash += cash
            cleared_mpesa += mpesa
            cleared_card += card
            cleared_till += till
            cleared_count += 1

    for row in credit_collections or []:
        when = row.get("at")
        if when is None or not (opened <= when < closed):
            continue
        credit_count += 1
        if row.get("channel"):
            # Single-channel account event.
            amount = _money_or_zero(row.get("amount"))
            if row["channel"] == "mpesa":
                credit_mpesa += amount
            elif row["channel"] == "card":
                credit_card += amount
            elif row["channel"] == "till":
                credit_till += amount
            else:
                credit_cash += amount
        else:
            credit_cash += _money_or_zero(row.get("cash"))
            credit_mpesa += _money_or_zero(row.get("mpesa"))
            credit_card += _money_or_zero(row.get("card"))
            credit_till += _money_or_zero(row.get("till"))

    for row in trade_payments or []:
        when = row.get("at")
        if when is None or not (opened <= when < closed):
            continue
        channel = row.get("channel") or "cash"
        amount = _money_or_zero(row.get("amount"))
        if row.get("direction") == "out":
            trade_paid_count += 1
            if channel == "mpesa":
                trade_paid_mpesa += amount
            elif channel == "card":
                trade_paid_card += amount
            elif channel == "till":
                trade_paid_till += amount
            else:
                trade_paid_cash += amount
        else:
            trade_collected_count += 1
            if channel == "mpesa":
                trade_collected_mpesa += amount
            elif channel == "card":
                trade_collected_card += amount
            elif channel == "till":
                trade_collected_till += amount
            else:
                trade_collected_cash += amount

    for expense in expenses or []:
        when = expense["created_at"]
        if opened <= when < closed:
            # Prefer amount_paid (cash that left the till); fall back to amount
            # only when older rows lack amount_paid.
            if "amount_paid" in expense:
                paid = Decimal(expense.get("amount_paid") or 0)
            else:
                paid = Decimal(expense.get("amount") or 0)
            if (
                str(expense.get("category") or "").strip().lower()
                == ExpenseCategory.OWNER_DRAWINGS
            ):
                cash_part = Decimal(expense.get("cash_amount") or 0)
                mpesa_part = Decimal(expense.get("mpesa_amount") or 0)
                card_part = Decimal(expense.get("card_amount") or 0)
                till_part = Decimal(expense.get("till_amount") or 0)
                if (
                    cash_part == 0
                    and mpesa_part == 0
                    and card_part == 0
                    and till_part == 0
                ):
                    cash_part = paid
                drawings_cash += cash_part
                drawings_mpesa += mpesa_part
                drawings_card += card_part
                drawings_till += till_part
                drawings_paid += cash_part + mpesa_part + card_part + till_part
            else:
                expenses_paid += paid

    for payment in supplier_payments or []:
        when = payment["created_at"]
        if opened <= when < closed:
            suppliers_paid += Decimal(payment.get("amount_paid") or 0)

    for row in prepayments or []:
        when = row["created_at"]
        if opened <= when < closed:
            prepayments_cash += _money_or_zero(row.get("cash_amount"))
            prepayments_mpesa += _money_or_zero(row.get("mpesa_amount"))
            prepayments_card += _money_or_zero(row.get("card_amount"))
            prepayments_till += _money_or_zero(row.get("till_amount"))
            prepayments_count += 1
    prepayments_total = (
        prepayments_cash + prepayments_mpesa + prepayments_card
        + prepayments_till
    )

    opening_cash = Decimal(session.opening_cash or 0)
    opening_mpesa = Decimal(session.opening_mpesa or 0)
    opening_card = Decimal(getattr(session, "opening_card", None) or 0)
    opening_till = Decimal(getattr(session, "opening_till", None) or 0)
    opening_credit = Decimal(session.opening_credit or 0)
    # Cleared-pending money is collected into this till: the sale stays on
    # the earlier session that printed it, but the cash sits in this drawer
    # so it counts toward this Expected. The matching tender is deducted
    # from the printing session's Expected — its deficit is cleared.
    expected_cash = (
        opening_cash
        + cash_sales
        + cleared_cash
        - elsewhere_cash
        + credit_cash
        + trade_collected_cash
        + prepayments_cash
        - cash_refunds
        - expenses_paid
        - drawings_cash
        - suppliers_paid
        - trade_paid_cash
    )
    expected_mpesa = (
        opening_mpesa
        + mpesa_sales
        + cleared_mpesa
        - elsewhere_mpesa
        + credit_mpesa
        + trade_collected_mpesa
        + prepayments_mpesa
        - mpesa_refunds
        - drawings_mpesa
        - trade_paid_mpesa
    )
    expected_card = (
        opening_card
        + card_sales
        + cleared_card
        - elsewhere_card
        + credit_card
        + trade_collected_card
        + prepayments_card
        - card_refunds
        - drawings_card
        - trade_paid_card
    )
    expected_till = (
        opening_till
        + till_sales
        + cleared_till
        - elsewhere_till
        + credit_till
        + trade_collected_till
        + prepayments_till
        - till_refunds
        - drawings_till
        - trade_paid_till
    )
    # Till tracks physical channels only (cash + M-Pesa + card + M-Pesa Till).
    # Credit sales are receivables, not money in the drawer.
    expected_total = expected_cash + expected_mpesa + expected_card + expected_till

    closing_cash = (
        Decimal(session.closing_cash)
        if session.closing_cash is not None
        else None
    )
    closing_mpesa = (
        Decimal(session.closing_mpesa)
        if session.closing_mpesa is not None
        else None
    )
    closing_card = (
        Decimal(session.closing_card)
        if getattr(session, "closing_card", None) is not None
        else None
    )
    closing_till = (
        Decimal(session.closing_till)
        if getattr(session, "closing_till", None) is not None
        else None
    )
    closing_credit = (
        Decimal(session.closing_credit)
        if session.closing_credit is not None
        else None
    )
    closing_total = (
        None
        if (
            closing_cash is None
            and closing_mpesa is None
            and closing_card is None
            and closing_till is None
        )
        else (
            (closing_cash or 0)
            + (closing_mpesa or 0)
            + (closing_card or 0)
            + (closing_till or 0)
        )
    )

    return {
        "opening_cash": opening_cash,
        "opening_mpesa": opening_mpesa,
        "opening_card": opening_card,
        "opening_till": opening_till,
        "opening_credit": opening_credit,
        "opening_total": (
            opening_cash + opening_mpesa + opening_card + opening_till
        ),
        "closing_cash": closing_cash,
        "closing_mpesa": closing_mpesa,
        "closing_card": closing_card,
        "closing_till": closing_till,
        "closing_credit": closing_credit,
        "closing_total": closing_total,
        "cash_sales": cash_sales,
        "mpesa_sales": mpesa_sales,
        "card_sales": card_sales,
        "till_sales": till_sales,
        "cash_refunds": cash_refunds,
        "mpesa_refunds": mpesa_refunds,
        "card_refunds": card_refunds,
        "till_refunds": till_refunds,
        "sales_total": cash_sales + mpesa_sales + card_sales + till_sales,
        "sales_count": sales_count,
        "cleared_elsewhere_cash": elsewhere_cash,
        "cleared_elsewhere_mpesa": elsewhere_mpesa,
        "cleared_elsewhere_card": elsewhere_card,
        "cleared_elsewhere_till": elsewhere_till,
        "cleared_elsewhere_total": (
            elsewhere_cash + elsewhere_mpesa + elsewhere_card + elsewhere_till
        ),
        "cleared_elsewhere_count": elsewhere_count,
        "cleared_pending_cash": cleared_cash,
        "cleared_pending_mpesa": cleared_mpesa,
        "cleared_pending_card": cleared_card,
        "cleared_pending_till": cleared_till,
        "cleared_pending_total": (
            cleared_cash + cleared_mpesa + cleared_card + cleared_till
        ),
        "cleared_pending_count": cleared_count,
        "credit_collected_cash": credit_cash,
        "credit_collected_mpesa": credit_mpesa,
        "credit_collected_card": credit_card,
        "credit_collected_till": credit_till,
        "credit_collected_total": (
            credit_cash + credit_mpesa + credit_card + credit_till
        ),
        "credit_collected_count": credit_count,
        "trade_collected_cash": trade_collected_cash,
        "trade_collected_mpesa": trade_collected_mpesa,
        "trade_collected_card": trade_collected_card,
        "trade_collected_till": trade_collected_till,
        "trade_collected_total": (
            trade_collected_cash
            + trade_collected_mpesa
            + trade_collected_card
            + trade_collected_till
        ),
        "trade_collected_count": trade_collected_count,
        "trade_paid_cash": trade_paid_cash,
        "trade_paid_mpesa": trade_paid_mpesa,
        "trade_paid_card": trade_paid_card,
        "trade_paid_till": trade_paid_till,
        "trade_paid_total": (
            trade_paid_cash + trade_paid_mpesa + trade_paid_card
            + trade_paid_till
        ),
        "trade_paid_count": trade_paid_count,
        "expenses": expenses_paid,
        "expenses_paid": expenses_paid,
        "drawings_paid": drawings_paid,
        "drawings_cash": drawings_cash,
        "drawings_mpesa": drawings_mpesa,
        "drawings_card": drawings_card,
        "drawings_till": drawings_till,
        "suppliers_paid": suppliers_paid,
        "prepayments_cash": prepayments_cash,
        "prepayments_mpesa": prepayments_mpesa,
        "prepayments_card": prepayments_card,
        "prepayments_till": prepayments_till,
        "prepayments_total": prepayments_total,
        "prepayments_count": prepayments_count,
        "expected_cash": expected_cash,
        "expected_mpesa": expected_mpesa,
        "expected_card": expected_card,
        "expected_till": expected_till,
        "expected_credit": opening_credit,
        "expected_total": expected_total,
        "cash_variance": (
            None if closing_cash is None else closing_cash - expected_cash
        ),
        "mpesa_variance": (
            None if closing_mpesa is None else closing_mpesa - expected_mpesa
        ),
        "card_variance": (
            None if closing_card is None else closing_card - expected_card
        ),
        "till_variance": (
            None if closing_till is None else closing_till - expected_till
        ),
        "credit_variance": (
            None if closing_credit is None else closing_credit - opening_credit
        ),
        "total_variance": (
            None
            if closing_total is None
            else closing_total - expected_total
        ),
    }


def _prepayment_window_values(*, shop_id, start, end) -> list:
    """Till-channel values for customer prepayments in [start, end)."""
    from .models import CustomerPrepayment

    if start >= end:
        return []
    return list(
        CustomerPrepayment.objects.filter(
            shop_id=shop_id,
            created_at__gte=start,
            created_at__lt=end,
        ).values(
            "created_at", "cash_amount", "mpesa_amount", "card_amount",
            "till_amount",
        )
    )


def list_shop_day_sessions(shop: Shop, *, limit: int = 30, opened_by=None):
    """Recent open/closed day sessions for a shop (newest first), with balances.

    `opened_by` narrows the list to one employee's sessions — a cashier's day
    history only shows the days they opened.
    """
    from .models import CustomerPrepayment, Expense, ShopDaySession, ShopReceipt

    try:
        limit_n = max(1, min(int(limit or 30), 100))
    except (TypeError, ValueError):
        limit_n = 30

    session_qs = ShopDaySession.objects.filter(shop=shop)
    if opened_by is not None:
        session_qs = session_qs.filter(opened_by=opened_by)
    sessions = list(
        session_qs.select_related("opened_by__user", "closed_by__user")
        .order_by("-opened_at")[:limit_n]
    )
    if not sessions:
        return []

    from items.models import (
        ShelfStockMovement,
        ShelfStockMovementType,
        StockMovement,
        StockMovementType,
    )

    stamp_session_activity_starts(sessions)
    min_opened = min(session_activity_start(session) for session in sessions)
    max_closed = max(_session_window_end(session) for session in sessions)
    sales = list(
        ShopReceipt.objects.filter(
            shop=shop,
            kind=ShopReceiptKind.SALE,
            settled_from_credit=False,
            settled_from_trade=False,
            status__in=TILL_MONEY_STATUSES,
            created_at__gte=min_opened,
            created_at__lt=max_closed,
        )
        # A still-pending receipt that was partially returned sits in
        # TILL_MONEY_STATUSES without ever collecting — it joins the till
        # where it clears like any other pending receipt.
        .filter(_receipt_paid_q())
        .values(
            "created_at",
            "confirmed_payment_at",
            "cash_amount",
            "mpesa_amount",
            "card_amount",
            "till_amount",
            "return_payment_events",
        )
    )
    refunds = _collect_return_payment_events(
        shop_id=shop.pk, start=min_opened, end=max_closed
    )
    expenses = list(
        Expense.objects.filter(
            shop=shop,
            created_at__gte=min_opened,
            created_at__lt=max_closed,
        ).values(
            "created_at",
            "amount_paid",
            "cash_amount",
            "mpesa_amount",
            "card_amount",
            "till_amount",
            "category",
        )
    )
    supplier_payments = list(
        StockMovement.objects.filter(
            shop=shop,
            movement_type=StockMovementType.IN,
            created_at__gte=min_opened,
            created_at__lt=max_closed,
            amount_paid__gt=0,
        ).values("created_at", "amount_paid")
    )
    supplier_payments += list(
        ShelfStockMovement.objects.filter(
            shelf_item__shop=shop,
            movement_type__in=(
                ShelfStockMovementType.IN,
                ShelfStockMovementType.REGISTER,
            ),
            created_at__gte=min_opened,
            created_at__lt=max_closed,
            amount_paid__gt=0,
        ).values("created_at", "amount_paid")
    )
    prepayments = list(
        CustomerPrepayment.objects.filter(
            shop=shop,
            created_at__gte=min_opened,
            created_at__lt=max_closed,
        ).values("created_at", "cash_amount", "mpesa_amount", "card_amount", "till_amount")
    )
    cleared_sales = list(
        ShopReceipt.objects.filter(
            shop=shop,
            kind=ShopReceiptKind.SALE,
            settled_from_credit=False,
            settled_from_trade=False,
            status__in=TILL_MONEY_STATUSES,
            created_at__lt=max_closed,
            confirmed_payment_at__gte=min_opened,
            confirmed_payment_at__lt=max_closed,
        ).values(
            "created_at",
            "confirmed_payment_at",
            "cash_amount",
            "mpesa_amount",
            "card_amount",
            "till_amount",
            "return_payment_events",
        )
    )
    credit_collections = _session_credit_collections(
        shop_id=shop.pk, start=min_opened, end=max_closed
    )
    trade_payments = _session_trade_payments(
        shop_id=shop.pk, start=min_opened, end=max_closed
    )

    rows = []
    for session in sessions:
        activity = _session_activity_totals(
            session,
            sales=sales,
            expenses=expenses,
            supplier_payments=supplier_payments,
            refunds=refunds,
            prepayments=prepayments,
            cleared_sales=cleared_sales,
            credit_collections=credit_collections,
            trade_payments=trade_payments,
        )
        rows.append(
            {
                "session": session,
                "is_open": session.is_open,
                "opened_at": session.opened_at,
                "closed_at": session.closed_at,
                "opened_by": session.opened_by,
                "closed_by": session.closed_by,
                **activity,
            }
        )
    return rows


def day_session_balance_summary(
    session,
    *,
    item_stock_from_till=True,
    shelf_stock_from_till=True,
) -> dict:
    """Live expected balances for one session (open or closed).

    The money flow counts money at hand only — sale receipts in
    ``TILL_MONEY_STATUSES`` (confirmed / partially returned); a pending
    receipt's tender joins the till where it clears. Report-scope picks
    (``counted_statuses``) live in :func:`day_session_report_details`, not
    here — the till's expected money doesn't follow a view filter.
    `item_stock_from_till` / `shelf_stock_from_till` control whether paid
    stock-ins are treated as money that left the till — when off, those
    supplier payments are excluded from `suppliers_paid` and Expected in
    till (the day-report "Stocked in & out" toggles double as this switch).
    """
    from items.models import (
        ShelfStockMovement,
        ShelfStockMovementType,
        StockMovement,
        StockMovementType,
    )

    from .models import Expense, ShopReceipt

    if session is None:
        return {}

    closed = _session_window_end(session)
    window_start = session_activity_start(session)
    # Settled credits/trades are excluded — their money lands via in-window
    # collection/settlement events, not the receipt's print time.
    sales_qs = ShopReceipt.objects.filter(
        shop_id=session.shop_id,
        kind=ShopReceiptKind.SALE,
        settled_from_credit=False,
        settled_from_trade=False,
        status__in=TILL_MONEY_STATUSES,
        created_at__gte=window_start,
        created_at__lt=closed,
    ).filter(_receipt_paid_q())
    sales = list(
        sales_qs.values(
            "created_at",
            "confirmed_payment_at",
            "cash_amount",
            "mpesa_amount",
            "card_amount",
            "till_amount",
            "return_payment_events",
        )
    )
    refunds = _collect_return_payment_events(
        shop_id=session.shop_id,
        start=window_start,
        end=closed,
    )
    expenses = list(
        Expense.objects.filter(
            shop_id=session.shop_id,
            created_at__gte=window_start,
            created_at__lt=closed,
        ).values(
            "created_at",
            "amount_paid",
            "cash_amount",
            "mpesa_amount",
            "card_amount",
            "till_amount",
            "category",
        )
    )
    supplier_payments = []
    if item_stock_from_till:
        supplier_payments += list(
            StockMovement.objects.filter(
                shop_id=session.shop_id,
                movement_type=StockMovementType.IN,
                created_at__gte=window_start,
                created_at__lt=closed,
                amount_paid__gt=0,
            ).values("created_at", "amount_paid")
        )
    if shelf_stock_from_till:
        supplier_payments += list(
            ShelfStockMovement.objects.filter(
                shelf_item__shop_id=session.shop_id,
                movement_type__in=(
                    ShelfStockMovementType.IN,
                    ShelfStockMovementType.REGISTER,
                ),
                created_at__gte=window_start,
                created_at__lt=closed,
                amount_paid__gt=0,
            ).values("created_at", "amount_paid")
        )
    cleared_sales = list(
        _session_cleared_pending_sales(
            shop_id=session.shop_id,
            start=window_start,
            end=closed,
        ).values(
            "created_at",
            "confirmed_payment_at",
            "cash_amount",
            "mpesa_amount",
            "card_amount",
            "till_amount",
            "return_payment_events",
        )
    )
    return _session_activity_totals(
        session,
        sales=sales,
        expenses=expenses,
        supplier_payments=supplier_payments,
        refunds=refunds,
        prepayments=_prepayment_window_values(
            shop_id=session.shop_id, start=window_start, end=closed
        ),
        cleared_sales=cleared_sales,
        credit_collections=_session_credit_collections(
            shop_id=session.shop_id, start=window_start, end=closed
        ),
        trade_payments=_session_trade_payments(
            shop_id=session.shop_id, start=window_start, end=closed
        ),
    )


def day_session_report_details(session, counted_statuses=None) -> dict:
    """Line-level rows for the day accounting report (PDF preview).

    `counted_statuses` narrows which receipt statuses count toward items sold
    and the sales count; the flagged (pending/cancelled) list is unaffected.
    Till money is untouched by the pick — `pending_sales` lists every still
    pending receipt (``counted`` marks those the pick also counts as sold).
    """
    from items.models import (
        ShelfStockMovement,
        ShelfStockMovementType,
        StockMovement,
        StockMovementType,
        StockOutReason,
    )

    from .models import ShopReceipt

    if session is None:
        return {}

    closed = _session_window_end(session)
    window = {
        "shop_id": session.shop_id,
        "created_at__gte": session_activity_start(session),
        "created_at__lt": closed,
    }

    def _supplier_phone(dial, number) -> str:
        return " ".join(
            part
            for part in ((dial or "").strip(), (number or "").strip())
            if part
        )

    category_labels = dict(ExpenseCategory.choices)
    status_labels = dict(ExpensePaymentStatus.choices)
    expense_rows = []
    drawing_rows = []
    for row in (
        Expense.objects.filter(**window)
        .order_by("created_at")
        .values(
            "id",
            "created_at",
            "name",
            "category",
            "amount",
            "amount_paid",
            "payment_status",
            "cash_amount",
            "mpesa_amount",
            "card_amount",
            "till_amount",
            "edit_count",
            "supplier_name",
            "supplier_phone_country_code",
            "supplier_phone_number",
            "created_by__user__first_name",
            "created_by__user__last_name",
            "created_by__user__username",
        )
    ):
        paid = row["amount_paid"]
        if paid is None:
            paid = row["amount"] or Decimal("0.00")
        entry = {
            "id": row["id"],
            "at": row["created_at"],
            "name": row["name"],
            "category": row["category"],
            "category_label": category_labels.get(
                row["category"], row["category"] or "Expense"
            ),
            "qty": Decimal("1"),
            "amount": Decimal(row["amount"] or 0),
            "paid": paid,
            "status": row["payment_status"] or "",
            "status_label": status_labels.get(row["payment_status"], ""),
            "supplier_name": (row["supplier_name"] or "").strip(),
            "supplier_phone": _supplier_phone(
                row["supplier_phone_country_code"],
                row["supplier_phone_number"],
            ),
            "cash": Decimal(row["cash_amount"] or 0),
            "mpesa": Decimal(row["mpesa_amount"] or 0),
            "card": Decimal(row["card_amount"] or 0),
            "till": Decimal(row["till_amount"] or 0),
            "edits": int(row["edit_count"] or 0),
        }
        if row["category"] == ExpenseCategory.OWNER_DRAWINGS:
            # Drawing names are stamped "OWNER DRAWING · <drawer> · <split>".
            name = row["name"] or ""
            drawer = ""
            parts = [part.strip() for part in name.split("·")]
            if len(parts) >= 2 and parts[0].upper() == "OWNER DRAWING":
                drawer = parts[1]
            entry["drawer"] = drawer or name
            entry["by"] = (
                f"{row['created_by__user__first_name'] or ''} "
                f"{row['created_by__user__last_name'] or ''}"
            ).strip() or (row["created_by__user__username"] or "")
            drawing_rows.append(entry)
        else:
            expense_rows.append(entry)

    stock_rows = []
    movements = (
        StockMovement.objects.filter(
            movement_type=StockMovementType.IN,
            **window,
        )
        .prefetch_related("lines__item")
        .order_by("created_at")
    )
    for movement in movements:
        lines = []
        for line in movement.lines.all():
            item = (
                line.item_name
                or (line.item.name if line.item else "")
                or ""
            ).strip() or "Stock item"
            qty = _qty(line.quantity)
            unit = line.buying_price
            lines.append(
                {
                    "item": item,
                    "qty": qty,
                    "unit_cost": unit,
                    "total": (
                        (unit * qty).quantize(Decimal("0.01"))
                        if unit is not None
                        else None
                    ),
                    "payment_status": (line.payment_status or "").strip(),
                    "payment_label": (
                        line.get_payment_status_display()
                        if line.payment_status
                        else ""
                    ),
                    "supplier_name": (line.supplier_name or "").strip(),
                    "supplier_phone": _supplier_phone(
                        line.supplier_phone_country_code,
                        line.supplier_phone_number,
                    ),
                }
            )
        stock_rows.append(
            {
                "at": movement.created_at,
                "paid": movement.amount_paid,
                "payment_label": (
                    movement.get_payment_status_display()
                    if movement.payment_status
                    else ""
                ),
                "source_label": (
                    movement.get_entry_source_display()
                    if movement.entry_source
                    else ""
                ),
                "lines": lines,
            }
        )

    stock_out_rows = []
    stock_out_est_total = Decimal("0.00")
    stock_out_reason_labels = dict(StockOutReason.choices)
    for movement in (
        StockMovement.objects.filter(
            movement_type=StockMovementType.OUT,
            **window,
        )
        .prefetch_related("lines__item")
        .order_by("created_at")
    ):
        for line in movement.lines.all():
            item = (
                line.item_name
                or (line.item.name if line.item else "")
                or ""
            ).strip() or "Stock item"
            qty = _qty(line.quantity)
            unit = _money_or_zero(line.unit_cost)
            est = (unit * qty).quantize(Decimal("0.01"))
            stock_out_est_total += est
            stock_out_rows.append(
                {
                    "at": movement.created_at,
                    "item": item,
                    "qty": qty,
                    "unit_cost": unit,
                    "est_value": est,
                    "reason": line.reason or "",
                    "reason_label": stock_out_reason_labels.get(
                        line.reason, ""
                    ),
                    "note": (line.note or "").strip(),
                    "refund_amount": line.refund_amount,
                }
            )

    shelf_groups = []
    shelf_out_rows = []
    for movement in (
        ShelfStockMovement.objects.filter(
            shelf_item__shop_id=session.shop_id,
            created_at__gte=window["created_at__gte"],
            created_at__lt=window["created_at__lt"],
        )
        .select_related("shelf_item")
        .order_by("created_at")
    ):
        item_name = (
            (movement.shelf_item.name or "").strip()
            if movement.shelf_item_id
            else ""
        ) or "Shelf item"
        qty = _qty(movement.quantity)
        if movement.movement_type == ShelfStockMovementType.OUT:
            shelf_out_rows.append(
                {
                    "at": movement.created_at,
                    "item": item_name,
                    "qty": qty,
                    "unit_cost": None,
                    "est_value": None,
                    "reason": movement.reason or "",
                    "reason_label": stock_out_reason_labels.get(
                        movement.reason, ""
                    ),
                    "note": (movement.note or "").strip(),
                    "refund_amount": movement.refund_amount,
                }
            )
            continue
        unit = movement.buying_price
        shelf_groups.append(
            {
                "at": movement.created_at,
                "paid": movement.amount_paid,
                "payment_label": (
                    movement.get_payment_status_display()
                    if movement.payment_status
                    else ""
                ),
                "source_label": (
                    movement.get_movement_type_display()
                    if movement.movement_type
                    else "Shelf stock"
                ),
                "lines": [
                    {
                        "item": item_name,
                        "qty": qty,
                        "unit_cost": unit,
                        "total": (
                            (unit * qty).quantize(Decimal("0.01"))
                            if unit is not None
                            else None
                        ),
                        "payment_status": (
                            movement.payment_status or ""
                        ).strip(),
                        "payment_label": (
                            movement.get_payment_status_display()
                            if movement.payment_status
                            else ""
                        ),
                        "supplier_name": (
                            movement.supplier_name or ""
                        ).strip(),
                        "supplier_phone": (
                            movement.supplier_phone or ""
                        ).strip(),
                    }
                ],
            }
        )

    counted = (
        set(counted_statuses)
        if counted_statuses is not None
        else {
            ShopReceiptStatus.ACTIVE,
            ShopReceiptStatus.CONFIRMED,
            ShopReceiptStatus.PARTIAL_RETURN,
        }
    )
    flagged_statuses = {
        ShopReceiptStatus.ACTIVE,
        ShopReceiptStatus.CANCELLED,
    }
    receipt_status_labels = dict(ShopReceiptStatus.choices)
    item_totals = {}
    seller_totals = {}
    flagged_receipts = []
    pending_sales_count = 0
    pending_sales_counted = 0
    pending_sales_total = Decimal("0.00")
    pending_sales_cash = Decimal("0.00")
    pending_sales_mpesa = Decimal("0.00")
    pending_sales_card = Decimal("0.00")
    pending_sales_till = Decimal("0.00")
    issued_cogs = Decimal("0.00")
    receipts = (
        ShopReceipt.objects.filter(kind=ShopReceiptKind.SALE, **window)
        .select_related("created_by__user")
        .prefetch_related("lines")
        .order_by("created_at")
    )
    for receipt in receipts:
        seller = ""
        if receipt.created_by_id:
            user = receipt.created_by.user
            seller = (
                f"{user.first_name or ''} {user.last_name or ''}".strip()
                or user.username
            )
        # A pending receipt keeps its "not yet collected" treatment after a
        # partial return — PARTIAL_RETURN alone is no proof of payment; the
        # receipt needs confirmed_payment_at or a settled credit/trade origin.
        receipt_is_pending = receipt.status == ShopReceiptStatus.ACTIVE or (
            receipt.status == ShopReceiptStatus.PARTIAL_RETURN
            and receipt.confirmed_payment_at is None
            and not receipt.settled_from_credit
            and not receipt.settled_from_trade
        )
        if receipt_is_pending:
            # Pending (unconfirmed) receipts — never money in the till, so
            # they all add to expected sales. `counted` only notes the ones
            # the status pick also lists inside sales_count/items sold.
            pending_sales_count += 1
            pending_sales_total += Decimal(receipt.total or 0)
            pend_cash, pend_mpesa, pend_card, pend_till = (
                _receipt_original_tender(
                    receipt.cash_amount,
                    receipt.mpesa_amount,
                    receipt.return_payment_events,
                    card_amount=receipt.card_amount,
                    till_amount=receipt.till_amount,
                )
            )
            pending_sales_cash += pend_cash
            pending_sales_mpesa += pend_mpesa
            pending_sales_card += pend_card
            pending_sales_till += pend_till
            if receipt.status in counted:
                pending_sales_counted += 1
        if receipt.status in counted:
            seller_agg = seller_totals.setdefault(
                receipt.created_by_id or 0,
                {
                    "seller": seller or "—",
                    "receipts": 0,
                    "qty": Decimal("0"),
                    "amount": Decimal("0"),
                },
            )
            seller_agg["receipts"] += 1
            for line in receipt.lines.all():
                qty = _qty(line.quantity) - _qty(line.returned_quantity)
                if qty <= 0:
                    continue
                issued_cogs += qty * Decimal(line.unit_cost or 0)
                name = (line.item_name or "").strip() or "Item"
                amount = (qty * Decimal(line.unit_price or 0)).quantize(
                    Decimal("0.01")
                )
                agg = item_totals.setdefault(
                    name, {"qty": Decimal("0"), "amount": Decimal("0")}
                )
                agg["qty"] += qty
                agg["amount"] += amount
                seller_agg["qty"] += qty
                seller_agg["amount"] += amount
        elif receipt_is_pending:
            # Pending receipts excluded by the status pick still add their
            # value to expected sales — keep their goods cost in step.
            for line in receipt.lines.all():
                qty = _qty(line.quantity) - _qty(line.returned_quantity)
                if qty > 0:
                    issued_cogs += qty * Decimal(line.unit_cost or 0)
        if receipt_is_pending or receipt.status in flagged_statuses:
            lines = list(receipt.lines.all())
            labels = [
                f"{(line.item_name or '').strip() or 'Item'}"
                f" ×{_qty_label(line.quantity)}"
                for line in lines[:2]
            ]
            extra = len(lines) - len(labels)
            items_label = ", ".join(labels)
            if extra > 0:
                items_label += f" +{extra} more"
            flagged_receipts.append(
                {
                    "at": receipt.created_at,
                    "number": receipt_tally_code(receipt),
                    "items_label": items_label or "—",
                    "seller": seller or "—",
                    "status": receipt.status,
                    "status_label": receipt_status_labels.get(
                        receipt.status, receipt.status
                    ),
                    "total": receipt.total,
                }
            )
    credit_gift_receipts = []
    for receipt in (
        ShopReceipt.objects.filter(
            kind__in=(ShopReceiptKind.CREDIT, ShopReceiptKind.GIFT), **window
        )
        .select_related("created_by__user")
        .prefetch_related("lines")
        .order_by("created_at")
    ):
        seller = ""
        if receipt.created_by_id:
            user = receipt.created_by.user
            seller = (
                f"{user.first_name or ''} {user.last_name or ''}".strip()
                or user.username
            )
        lines = list(receipt.lines.all())
        if receipt.status != ShopReceiptStatus.CANCELLED:
            for line in lines:
                qty = _qty(line.quantity) - _qty(line.returned_quantity)
                if qty > 0:
                    issued_cogs += qty * Decimal(line.unit_cost or 0)
        labels = [
            f"{(line.item_name or '').strip() or 'Item'}"
            f" ×{_qty_label(line.quantity)}"
            for line in lines[:2]
        ]
        extra = len(lines) - len(labels)
        items_label = ", ".join(labels)
        if extra > 0:
            items_label += f" +{extra} more"
        credit_gift_receipts.append(
            {
                "at": receipt.created_at,
                "number": receipt_tally_code(receipt),
                "items_label": items_label or "—",
                "seller": seller or "—",
                "kind": receipt.kind,
                "kind_label": receipt.get_kind_display(),
                "status": receipt.status,
                "status_label": receipt_status_labels.get(
                    receipt.status, receipt.status
                ),
                "total": receipt.total,
                "paid": receipt.amount_paid,
            }
        )

    # Credit collections during the session window — account-level payments
    # that settled (or part-paid) credit notes, plus collections on credits
    # with no client account. The money lands in this session's till (see the
    # money-flow row); fully paid credits converted to sales.
    credit_payments = credit_collection_rows(
        shop_id=session.shop_id,
        start=window["created_at__gte"],
        end=window["created_at__lt"],
    )

    # Pending sales printed before this session and confirmed inside it —
    # their money lands in this till, listed with the day they were printed.
    cleared_pending_rows = []
    for receipt in (
        _session_cleared_pending_sales(
            shop_id=session.shop_id,
            start=window["created_at__gte"],
            end=window["created_at__lt"],
            counted_statuses=counted_statuses,
        )
        .select_related("created_by__user")
        .order_by("confirmed_payment_at", "pk")
    ):
        seller = ""
        if receipt.created_by_id:
            user = receipt.created_by.user
            seller = (
                f"{user.first_name or ''} {user.last_name or ''}".strip()
                or user.username
            )
        cash, mpesa, card, till = _receipt_original_tender(
            receipt.cash_amount,
            receipt.mpesa_amount,
            receipt.return_payment_events,
            card_amount=receipt.card_amount,
            till_amount=receipt.till_amount,
        )
        cleared_pending_rows.append(
            {
                "at": receipt.confirmed_payment_at,
                "printed_at": receipt.created_at,
                "number": receipt_tally_code(receipt),
                "seller": seller or "—",
                "status": receipt.status,
                "status_label": receipt_status_labels.get(
                    receipt.status, "—"
                ),
                "client": (receipt.client_name or "").strip(),
                "cash": cash,
                "mpesa": mpesa,
                "card": card,
                "till": till,
                "total": cash + mpesa + card + till,
            }
        )

    # Pending sales this session printed but a later session cleared — the
    # money went into that till, so this session's Expected is reduced by
    # it. `cleared_by` names the cashier whose session collected it.
    cleared_elsewhere_rows = []
    elsewhere_qs = (
        ShopReceipt.objects.filter(
            kind=ShopReceiptKind.SALE,
            settled_from_credit=False,
            settled_from_trade=False,
            status__in=counted,
            confirmed_payment_at__isnull=False,
            **window,
        )
        .exclude(
            confirmed_payment_at__gte=window["created_at__gte"],
            confirmed_payment_at__lt=window["created_at__lt"],
        )
        .select_related("created_by__user")
        .order_by("confirmed_payment_at", "pk")
    )
    elsewhere_receipts = list(elsewhere_qs)
    clearing_sessions = []
    if elsewhere_receipts:
        from django.db.models import Q

        from .models import ShopDaySession

        earliest_cleared = min(
            receipt.confirmed_payment_at for receipt in elsewhere_receipts
        )
        clearing_sessions = list(
            ShopDaySession.objects.filter(
                Q(closed_at__gt=earliest_cleared) | Q(closed_at__isnull=True),
                shop_id=session.shop_id,
            )
            .select_related("opened_by__user")
            .order_by("opened_at")
        )

    def _clearing_cashier_name(cleared_at):
        # Earliest session whose window ends after the payment stamp — its
        # activity window reaches back to the previous close, so it holds
        # any stamp between its predecessor's close and its own.
        for row in clearing_sessions:
            if row.closed_at is None or cleared_at < row.closed_at:
                break
        else:
            return "—"
        owner = row.opened_by
        if owner is None or owner.user_id is None:
            return "—"
        user = owner.user
        return (
            f"{user.first_name or ''} {user.last_name or ''}".strip()
            or user.username
        )

    for receipt in elsewhere_receipts:
        seller = ""
        if receipt.created_by_id:
            user = receipt.created_by.user
            seller = (
                f"{user.first_name or ''} {user.last_name or ''}".strip()
                or user.username
            )
        cash, mpesa, card, till = _receipt_original_tender(
            receipt.cash_amount,
            receipt.mpesa_amount,
            receipt.return_payment_events,
            card_amount=receipt.card_amount,
            till_amount=receipt.till_amount,
        )
        cleared_elsewhere_rows.append(
            {
                "at": receipt.confirmed_payment_at,
                "printed_at": receipt.created_at,
                "number": receipt_tally_code(receipt),
                "seller": seller or "—",
                "status": receipt.status,
                "status_label": receipt_status_labels.get(
                    receipt.status, "—"
                ),
                "cleared_by": _clearing_cashier_name(
                    receipt.confirmed_payment_at
                ),
                "client": (receipt.client_name or "").strip(),
                "cash": cash,
                "mpesa": mpesa,
                "card": card,
                "till": till,
                "total": cash + mpesa + card + till,
            }
        )

    # Trade settlement payments inside the session window — trade-out
    # collections are money in, trade-in payouts are money out.
    trade_pay_rows = []
    trade_payer_ids = set()
    for payment in _session_trade_payments(
        shop_id=session.shop_id,
        start=window["created_at__gte"],
        end=window["created_at__lt"],
    ):
        if payment["by_id"]:
            trade_payer_ids.add(payment["by_id"])
        trade_pay_rows.append(payment)
    trade_payer_names = {}
    if trade_payer_ids:
        from employees.models import EmployeeProfile

        for profile in EmployeeProfile.objects.filter(
            pk__in=trade_payer_ids
        ).select_related("user"):
            if profile.user_id:
                trade_payer_names[profile.pk] = (
                    f"{profile.user.first_name or ''} "
                    f"{profile.user.last_name or ''}".strip()
                    or profile.user.username
                )
    trade_payment_rows = []
    for payment in trade_pay_rows:
        receipt = payment["receipt"]
        trade_payment_rows.append(
            {
                "at": payment["at"],
                "number": receipt_tally_code(receipt),
                "printed_at": receipt.created_at,
                "client": (receipt.client_name or "").strip() or "—",
                "channel_label": CHANNEL_LABELS.get(
                    payment["channel"], payment["channel"]
                ),
                "direction": payment["direction"],
                "ref": payment["ref"],
                "by": trade_payer_names.get(payment["by_id"]) or "—",
                "amount": payment["amount"],
            }
        )

    prepayment_rows = []
    from .models import CustomerPrepayment

    for row in (
        CustomerPrepayment.objects.filter(**window)
        .select_related("created_by__user")
        .order_by("created_at")
    ):
        recorded_by = ""
        if row.created_by_id and row.created_by.user_id:
            user = row.created_by.user
            recorded_by = (
                f"{user.first_name or ''} {user.last_name or ''}".strip()
                or user.username
            )
        prepayment_rows.append(
            {
                "at": row.created_at,
                "number": prepayment_doc_code(row),
                "customer_name": (row.customer_name or "").strip() or "—",
                "customer_phone": (row.customer_phone or "").strip(),
                "purpose": (row.purpose or "").strip() or "—",
                "method": row.payment_method or "",
                "method_label": (
                    row.get_payment_method_display()
                    if row.payment_method
                    else ""
                ),
                "cash": Decimal(row.cash_amount or 0),
                "mpesa": Decimal(row.mpesa_amount or 0),
                "card": Decimal(row.card_amount or 0),
                "till": Decimal(row.till_amount or 0),
                "amount": Decimal(row.amount or 0),
                "by": recorded_by or "—",
            }
        )

    # Receivables ledger for the money-flow Pending / Credit columns.
    # Opening = what the session started still owed — pending receipts
    # printed before the window and unpaid at its start (either still
    # unpaid now, or paid at/after it), plus the unsettled balance of
    # credit slips printed before it. Closing = what is still owed now
    # on documents printed before the window closed. Collections inside
    # the window are the money-flow rows that shrink the balances.
    from django.db.models import Q, Sum

    win_start = window["created_at__gte"]
    win_end = window["created_at__lt"]
    pending_unpaid_q = Q(status=ShopReceiptStatus.ACTIVE) | (
        Q(status=ShopReceiptStatus.PARTIAL_RETURN)
        & Q(confirmed_payment_at__isnull=True)
        & Q(settled_from_credit=False)
        & Q(settled_from_trade=False)
    )
    pending_base = ShopReceipt.objects.filter(
        kind=ShopReceiptKind.SALE, shop_id=session.shop_id
    )
    opening_pending = (
        pending_base.filter(created_at__lt=win_start)
        .filter(
            pending_unpaid_q | Q(confirmed_payment_at__gte=win_start)
        )
        .aggregate(t=Sum("total"))["t"]
        or Decimal("0.00")
    )
    closing_pending = (
        pending_base.filter(created_at__lt=win_end)
        .filter(pending_unpaid_q)
        .aggregate(t=Sum("total"))["t"]
        or Decimal("0.00")
    )

    # A credit slip's live due is total − paid; slips created by
    # settling a sale on credit (settled_from_credit) carry due too.
    credit_doc_q = Q(kind=ShopReceiptKind.CREDIT) | Q(
        kind=ShopReceiptKind.SALE, settled_from_credit=True
    )

    def _credit_due(before):
        # Owed receivables, not "sales" — the sale-status pick must not
        # reach them: a still-pending credit slip stays owed and only a
        # cancelled document drops out.
        agg = (
            ShopReceipt.objects.filter(credit_doc_q)
            .filter(
                shop_id=session.shop_id,
                created_at__lt=before,
            )
            .exclude(status=ShopReceiptStatus.CANCELLED)
            .aggregate(t=Sum("total"), p=Sum("amount_paid"))
        )
        due = (agg["t"] or Decimal("0.00")) - (agg["p"] or Decimal("0.00"))
        return max(Decimal("0.00"), due)

    # Payments at/after the window start on credit debt printed before
    # it — this session's collections plus whatever later sessions
    # settled — get added back to today's due so the opening balance is
    # what the session actually opened still owed.
    from .models import (
        ClientCreditAccountEvent,
        ClientCreditAccountEventKind,
    )

    old_credit_paid = (
        ClientCreditAccountEvent.objects.filter(
            Q(receipt__isnull=True)
            | Q(receipt__created_at__lt=win_start),
            shop_id=session.shop_id,
            kind__in=(
                ClientCreditAccountEventKind.PAYMENT_CASH,
                ClientCreditAccountEventKind.PAYMENT_MPESA,
                ClientCreditAccountEventKind.PAYMENT_CARD,
                ClientCreditAccountEventKind.PAYMENT_TILL,
            ),
            occurred_at__gte=win_start,
        ).aggregate(t=Sum("amount"))["t"]
        or Decimal("0.00")
    )
    # Client-less credits carry no account events — their running paid
    # total attributes to the session holding the latest payment stamp.
    old_credit_paid += (
        ShopReceipt.objects.filter(credit_doc_q)
        .filter(
            shop_id=session.shop_id,
            client__isnull=True,
            amount_paid__gt=0,
            created_at__lt=win_start,
            confirmed_payment_at__gte=win_start,
        )
        .aggregate(p=Sum("amount_paid"))["p"]
        or Decimal("0.00")
    )
    opening_credit = _credit_due(win_start) + _money_or_zero(
        old_credit_paid
    )
    closing_credit = _credit_due(win_end)
    # This session's collections on debt printed before the window —
    # the money-flow row's relief on the Credit balance. Collections on
    # slips printed today already net inside the day's due figure.
    credit_collected_old = sum(
        (
            row["amount"]
            for row in credit_payments["rows"]
            if row["printed_at"] is None or row["printed_at"] < win_start
        ),
        Decimal("0.00"),
    )

    items_sold = sorted(
        (
            {"item": name, "qty": agg["qty"], "amount": agg["amount"]}
            for name, agg in item_totals.items()
        ),
        key=lambda row: (-row["amount"], row["item"]),
    )
    sellers = sorted(
        seller_totals.values(),
        key=lambda row: (-row["amount"], row["seller"]),
    )
    sales_count = sum(
        1 for receipt in receipts if receipt.status in counted
    )

    def _kind_totals(kind):
        from django.db.models import Count, Sum

        # Credit/gift slips are expected value however the sales-status
        # pick scopes sale receipts — a still-pending credit stays owed,
        # only a cancelled document drops out.
        row = (
            ShopReceipt.objects.filter(kind=kind, **window)
            .exclude(status=ShopReceiptStatus.CANCELLED)
            .aggregate(
                count=Count("pk"),
                total=Sum("total"),
                paid=Sum("amount_paid"),
            )
        )
        total = row["total"] or Decimal("0.00")
        paid = row["paid"] or Decimal("0.00")
        return {
            "count": row["count"] or 0,
            "total": total,
            "paid": paid,
            "due": max(Decimal("0.00"), total - paid),
        }

    return {
        "sales_count": sales_count,
        "pending_sales": {
            "count": pending_sales_count,
            "counted": pending_sales_counted,
            "total": pending_sales_total,
            "cash": pending_sales_cash,
            "mpesa": pending_sales_mpesa,
            "card": pending_sales_card,
            "till": pending_sales_till,
        },
        "items_sold": items_sold,
        "sellers": sellers,
        "flagged_receipts": flagged_receipts,
        "credit_gift_receipts": credit_gift_receipts,
        "credit_sales": _kind_totals(ShopReceiptKind.CREDIT),
        "credit_payments": credit_payments,
        "receivables": {
            "opening_pending": opening_pending,
            "closing_pending": closing_pending,
            "opening_credit": opening_credit,
            "closing_credit": closing_credit,
            "credit_collected_old": credit_collected_old,
        },
        "cleared_pending": cleared_pending_rows,
        "cleared_elsewhere": cleared_elsewhere_rows,
        "trade_payments": trade_payment_rows,
        "gifts": _kind_totals(ShopReceiptKind.GIFT),
        # Net buying cost of every item issued on the receipts feeding
        # expected sales (sale + pending + credit + gift, returns netted).
        "cogs": issued_cogs.quantize(Decimal("0.01")),
        "expenses": expense_rows,
        "drawings": drawing_rows,
        "prepayments": prepayment_rows,
        "stock_purchases": stock_rows,
        "stock_out": stock_out_rows,
        "stock_out_est_total": stock_out_est_total,
        "shelf_purchases": shelf_groups,
        "shelf_out": shelf_out_rows,
    }


def day_report_not_till_lines(*, summary, details, pos=None, shop=None):
    """Credit & gift figures for the day report — value, not till money.

    Cash/M-Pesa/card live in the money flow; credit is collected later and
    gifts are free issues, so they report separately as "not in the till".
    Each line carries ``key`` (``credit`` / ``gift``) so callers can render
    the two kinds as separate tables; a line is emitted only while that POS
    feature is enabled. `slips` is the counted credit-notes trail (opening
    count → closing count → variance) from `day_session_balance_summary`,
    when credit is enabled.
    """
    if pos is None and shop is not None:
        pos = get_effective_pos_settings(shop)

    lines = []
    slips = None
    if pos is not None and getattr(pos, "enable_credit", False):
        credit = details.get("credit_sales") or {}
        lines.append(
            {
                "key": "credit",
                "label": "Credit sales",
                "count": int(credit.get("count") or 0),
                "value": credit.get("total"),
                "collected": credit.get("paid"),
                "due": credit.get("due"),
            }
        )
        slips = {
            "opened": summary.get("opening_credit") or Decimal("0.00"),
            "counted": summary.get("closing_credit"),
            "variance": summary.get("credit_variance"),
        }
    gifts = details.get("gifts") or {}
    if pos is not None and (
        getattr(pos, "enable_gift", True) or gifts.get("count")
    ):
        lines.append(
            {
                "key": "gift",
                "label": "Gift items",
                "count": int(gifts.get("count") or 0),
                "value": gifts.get("total"),
                "collected": None,
                "due": None,
            }
        )
    return {"lines": lines, "slips": slips}


def day_session_sales_profit(
    *, summary, details, item_stock=True, shelf_stock=True
) -> dict:
    """Expected vs actual sales & profit rollup for the day report.

    Expected sales = confirmed till sales + all still-pending receipts
    (``details["pending_sales"]`` — pending tender is never till money)
    + credit sales + gift issues. Actual sales = the money
    that reached the till (``summary["sales_total"]``). Profit is true
    margin: sales value net of returns (gift value is never revenue —
    gifts charge their goods cost only) minus the cost of goods issued
    (``details["cogs"]``) minus expenses. Stock purchases stay an asset
    and prepayments are deposits — neither is deducted. Expected charges
    every expense (paid + unpaid); actual charges paid costs only. Credit
    and gift figures are sale value — never till money.

    `item_stock`/`shelf_stock` mirror the report's stock-section toggles —
    an off section's purchases are left out of both paid and unpaid stock,
    matching ``suppliers_paid`` in the money flow.
    """

    def _money(value):
        try:
            return Decimal(value or 0)
        except (InvalidOperation, TypeError, ValueError):
            return Decimal("0.00")

    pending = details.get("pending_sales") or {}
    credit = details.get("credit_sales") or {}
    gifts = details.get("gifts") or {}
    expense_rows = details.get("expenses") or []
    expenses_unpaid = sum(
        (
            max(
                _money(row.get("amount")) - _money(row.get("paid")),
                Decimal("0.00"),
            )
            for row in expense_rows
        ),
        Decimal("0.00"),
    )
    stock_groups = []
    if item_stock:
        stock_groups += list(details.get("stock_purchases") or [])
    if shelf_stock:
        stock_groups += list(details.get("shelf_purchases") or [])
    stock_unpaid = Decimal("0.00")
    for group in stock_groups:
        group_value = sum(
            (
                _money(line.get("total"))
                for line in group.get("lines") or []
                if line.get("total") is not None
            ),
            Decimal("0.00"),
        )
        stock_unpaid += max(
            group_value - _money(group.get("paid")), Decimal("0.00")
        )

    expenses_paid = _money(summary.get("expenses_paid"))
    stock_paid = _money(summary.get("suppliers_paid"))
    prepayments_total = _money(summary.get("prepayments_total"))
    actual_sales = _money(summary.get("sales_total"))
    gift_total = _money(gifts.get("total"))
    expected_sales = (
        actual_sales
        + _money(pending.get("total"))
        + _money(credit.get("total"))
        + gift_total
    )
    refunds_total = (
        _money(summary.get("cash_refunds"))
        + _money(summary.get("mpesa_refunds"))
        + _money(summary.get("card_refunds"))
    )
    cogs = _money(details.get("cogs"))
    expenses_total = expenses_paid + expenses_unpaid
    stock_total = stock_paid + stock_unpaid
    expected_profit = (
        expected_sales - gift_total - refunds_total - cogs - expenses_total
    )
    actual_profit = (
        actual_sales - refunds_total - cogs - expenses_paid
    )
    return {
        # The counted-sales doc count pairs with ``counted_sales`` — both
        # are the confirmed receipts whose tender reached the till; a
        # pending receipt is expected, never a counted sale.
        "sales_count": int(summary.get("sales_count") or 0),
        "counted_sales": actual_sales,
        "pending_count": int(pending.get("count") or 0),
        "pending_counted": int(pending.get("counted") or 0),
        "pending_total": _money(pending.get("total")),
        "credit_count": int(credit.get("count") or 0),
        "credit_total": _money(credit.get("total")),
        "credit_paid": _money(credit.get("paid")),
        "credit_due": _money(credit.get("due")),
        "gift_count": int(gifts.get("count") or 0),
        "gift_total": gift_total,
        "cogs": cogs,
        "refunds_total": refunds_total,
        "expected_sales": expected_sales,
        "actual_sales": actual_sales,
        "outstanding": expected_sales - actual_sales,
        "expense_count": len(expense_rows),
        "expenses_paid": expenses_paid,
        "expenses_unpaid": expenses_unpaid,
        "expenses_total": expenses_total,
        "stock_doc_count": len(stock_groups),
        "stock_paid": stock_paid,
        "stock_unpaid": stock_unpaid,
        "stock_total": stock_total,
        "prepayments_count": int(summary.get("prepayments_count") or 0),
        "prepayments_total": prepayments_total,
        "expected_profit": expected_profit,
        "actual_profit": actual_profit,
        "profit_gap": expected_profit - actual_profit,
        "unpaid_obligations": expenses_unpaid + stock_unpaid,
    }


def _summary_channel_touched(summary: dict, key: str) -> bool:
    """True when any summary figure names this till channel with a non-zero
    amount (``cash_sales``, ``opening_cash``, ``mpesa_variance``, …)."""
    prefix, suffix = f"{key}_", f"_{key}"
    for name, value in (summary or {}).items():
        if not (name.startswith(prefix) or name.endswith(suffix)):
            continue
        try:
            if Decimal(value or 0) != 0:
                return True
        except (InvalidOperation, TypeError, ValueError):
            continue
    return False


def day_report_channel_columns(*, summary: dict, channels: dict) -> list:
    """Money-flow channel columns for the day report.

    Every activated till channel, plus any channel the session actually
    moved money through — a disabled channel with figures must stay visible
    or the flow rows stop reconciling with Total.
    """
    return [
        (key, label)
        for key, label in (
            ("cash", "Cash"),
            ("mpesa", "M-Pesa"),
            ("card", "Card"),
            ("till", "M-Pesa Till"),
        )
        if channels.get(key) or _summary_channel_touched(summary, key)
    ]


def build_shop_day_report_pdf(
    *,
    shop: Shop,
    session,
    printed_by: str = "",
    company_name: str = "",
    counted_statuses=None,
    sales_scope_label: str = "",
    section_visible=None,
) -> bytes:
    """Branded A4 portrait PDF — the shop day's accounting preview/summary.

    `counted_statuses` narrows which receipt statuses count as sales for
    items sold and the counted-sales figure (the employee's day-report
    status pick); the money flow always counts confirmed receipts only —
    `sales_count` in the summary is that money-receipt count.
    `sales_scope_label` is printed under the title when set.
    `section_visible` is an optional ``(section_key) -> bool`` predicate —
    sections whose key it rejects are left out of the PDF entirely.
    """
    from io import BytesIO

    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        KeepTogether,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )
    from reportlab.platypus.flowables import HRFlowable

    from core.pdf_fonts import (
        MANROPE_PDF,
        MANROPE_PDF_BOLD,
        register_manrope_pdf_fonts,
    )

    register_manrope_pdf_fonts()

    brand = (company_name or "MY-SHOP").strip() or "MY-SHOP"
    _sec = section_visible or (lambda _key: True)
    summary = day_session_balance_summary(
        session,
        item_stock_from_till=_sec("day_report_sec_item_stock"),
        shelf_stock_from_till=_sec("day_report_sec_shelf_stock"),
    )
    details = day_session_report_details(
        session, counted_statuses=counted_statuses
    )
    pos = get_effective_pos_settings(shop)
    channels = shop_day_balance_channels(shop=shop, pos=pos)
    printed_at = timezone.localtime()
    is_open = session.closed_at is None
    opened_by = (
        session.opened_by.user.get_full_name()
        or session.opened_by.user.username
        if session.opened_by
        else "—"
    )
    closed_by = (
        session.closed_by.user.get_full_name()
        or session.closed_by.user.username
        if session.closed_by
        else ""
    )

    # The day's expected sales — the opener's Cashier-settings target; the
    # header KPI and each employee's "% of target" share it as the base.
    from employees.workspace import daily_sales_target

    sales_target = daily_sales_target(session.opened_by)
    day_sales_for_target = sum(
        (
            Decimal(row.get("amount") or 0)
            for row in details.get("sellers") or []
        ),
        Decimal("0"),
    )

    def _pct(part, whole):
        """part ÷ whole as '72%' / '72.4%' — '—' when there's no base."""
        whole = Decimal(whole or 0)
        if whole <= 0:
            return "—"
        pct = (Decimal(part or 0) / whole * Decimal("100")).quantize(
            Decimal("0.1")
        )
        if pct == pct.to_integral_value():
            pct = pct.quantize(Decimal("1"))
        return f"{pct}%"

    ink = colors.HexColor("#0b1220")
    muted = colors.HexColor("#5b6b7c")
    line = colors.HexColor("#e2e8f0")
    surface = colors.HexColor("#f8fafc")
    head_fill = colors.HexColor("#0f172a")
    accent = colors.HexColor("#0f766e")
    accent_soft = colors.HexColor("#ccfbf1")
    white = colors.white
    money_out = colors.HexColor("#b45309")

    def _esc(text) -> str:
        return (
            str(text if text is not None else "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )

    def _fmt(amount) -> str:
        if amount is None:
            return "—"
        value = Decimal(amount or 0)
        if value == value.quantize(Decimal("1")):
            return f"{value.quantize(Decimal('1')):,}"
        return f"{value.quantize(Decimal('0.01')):,}"

    styles = getSampleStyleSheet()
    brand_style = ParagraphStyle(
        "DayBrand", parent=styles["Normal"], fontName=MANROPE_PDF_BOLD,
        fontSize=8, textColor=accent, leading=10, spaceAfter=1,
    )
    title_style = ParagraphStyle(
        "DayTitle", parent=styles["Normal"], fontName=MANROPE_PDF_BOLD,
        fontSize=17, textColor=ink, leading=20, spaceAfter=1,
    )
    subtitle_style = ParagraphStyle(
        "DaySubtitle", parent=styles["Normal"], fontName=MANROPE_PDF,
        fontSize=9, textColor=muted, leading=12,
    )
    meta_right = ParagraphStyle(
        "DayMetaRight", parent=styles["Normal"], fontName=MANROPE_PDF,
        fontSize=8, textColor=muted, leading=10, alignment=TA_RIGHT,
    )
    kpi_label = ParagraphStyle(
        "DayKpiLabel", parent=styles["Normal"], fontName=MANROPE_PDF,
        fontSize=7, textColor=muted, leading=9, alignment=TA_LEFT,
    )
    kpi_value = ParagraphStyle(
        "DayKpiValue", parent=styles["Normal"], fontName=MANROPE_PDF_BOLD,
        fontSize=12, textColor=ink, leading=14, alignment=TA_LEFT,
    )
    head_cell = ParagraphStyle(
        "DayHead", parent=styles["Normal"], fontName=MANROPE_PDF_BOLD,
        fontSize=7.5, textColor=white, leading=9.5,
    )
    head_cell_right = ParagraphStyle(
        "DayHeadRight", parent=head_cell, alignment=TA_RIGHT,
    )
    cell = ParagraphStyle(
        "DayCell", parent=styles["Normal"], fontName=MANROPE_PDF,
        fontSize=8, textColor=ink, leading=10,
    )
    cell_right = ParagraphStyle(
        "DayCellRight", parent=cell, alignment=TA_RIGHT,
    )
    cell_strong = ParagraphStyle(
        "DayCellStrong", parent=styles["Normal"], fontName=MANROPE_PDF_BOLD,
        fontSize=8, textColor=ink, leading=10,
    )
    cell_strong_right = ParagraphStyle(
        "DayCellStrongRight", parent=cell_strong, alignment=TA_RIGHT,
    )
    cell_out = ParagraphStyle(
        "DayCellOut", parent=cell_right, textColor=money_out,
    )
    cell_muted = ParagraphStyle(
        "DayCellMuted", parent=cell, fontSize=7, textColor=muted, leading=9,
    )
    cell_sm = ParagraphStyle(
        "DayCellSm", parent=styles["Normal"], fontName=MANROPE_PDF,
        fontSize=7.5, textColor=ink, leading=9,
    )
    cell_sm_right = ParagraphStyle(
        "DayCellSmRight", parent=cell_sm, alignment=TA_RIGHT,
    )
    cell_sm_strong = ParagraphStyle(
        "DayCellSmStrong", parent=cell_sm, fontName=MANROPE_PDF_BOLD,
    )
    cell_sm_strong_right = ParagraphStyle(
        "DayCellSmStrongRight", parent=cell_sm_strong, alignment=TA_RIGHT,
    )
    head_cell_sm = ParagraphStyle(
        "DayHeadSm", parent=head_cell, fontSize=7, leading=9,
    )
    head_cell_sm_right = ParagraphStyle(
        "DayHeadSmRight", parent=head_cell_sm, alignment=TA_RIGHT,
    )
    section_style = ParagraphStyle(
        "DaySection", parent=styles["Normal"], fontName=MANROPE_PDF_BOLD,
        fontSize=10, textColor=ink, leading=13,
    )
    pill_style = ParagraphStyle(
        "DayPill", parent=styles["Normal"], fontName=MANROPE_PDF_BOLD,
        fontSize=7, textColor=ink, leading=9, alignment=TA_CENTER,
    )
    note_style = ParagraphStyle(
        "DayNote", parent=styles["Normal"], fontName=MANROPE_PDF,
        fontSize=8, textColor=muted, leading=11,
    )

    buffer = BytesIO()
    page_size = A4
    left_m = right_m = 12 * mm
    top_m = 12 * mm
    bottom_m = 14 * mm
    doc = SimpleDocTemplate(
        buffer,
        pagesize=page_size,
        leftMargin=left_m,
        rightMargin=right_m,
        topMargin=top_m,
        bottomMargin=bottom_m,
        title=f"{brand} — Day report · {shop.name}",
        author=brand,
    )

    story = []
    opened_local = timezone.localtime(session.opened_at)
    closed_local = (
        timezone.localtime(session.closed_at) if session.closed_at else None
    )
    if is_open:
        period_label = (
            f"{opened_local:%d %b %Y} · {opened_local:%H:%M} — still open"
        )
    elif closed_local.date() == opened_local.date():
        period_label = (
            f"{opened_local:%d %b %Y} · "
            f"{opened_local:%H:%M} — {closed_local:%H:%M}"
        )
    else:
        period_label = (
            f"{opened_local:%d %b %Y %H:%M} — "
            f"{closed_local:%d %b %Y %H:%M}"
        )
    status_label = "Open — preview" if is_open else "Closed"
    status_fg = money_out if is_open else accent
    status_bg = colors.HexColor("#fef3c7") if is_open else accent_soft
    status_pill = Table(
        [
            [
                Paragraph(
                    _esc(status_label.upper()),
                    ParagraphStyle(
                        "DayPillText", parent=pill_style, textColor=status_fg
                    ),
                )
            ]
        ],
        colWidths=[33 * mm],
    )
    status_pill.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), status_bg),
                ("ROUNDEDCORNERS", [9, 9, 9, 9]),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    status_pill.hAlign = "RIGHT"
    header = Table(
        [
            [
                [
                    Paragraph(_esc(brand.upper()), brand_style),
                    Paragraph("Day accounting report", title_style),
                    Paragraph(
                        _esc(shop.name)
                        + f" · {period_label}"
                        + (
                            f" · {_esc(sales_scope_label)}"
                            if sales_scope_label
                            else ""
                        ),
                        subtitle_style,
                    ),
                ],
                [
                    status_pill,
                    Spacer(1, 3),
                    Paragraph(
                        "Opened "
                        + timezone.localtime(session.opened_at).strftime("%H:%M")
                        + f" by {_esc(opened_by)}",
                        meta_right,
                    ),
                    Paragraph(
                        (
                            "Closed "
                            + timezone.localtime(session.closed_at).strftime("%H:%M")
                            + (f" by {_esc(closed_by)}" if closed_by else "")
                        )
                        if not is_open
                        else "Not yet closed",
                        meta_right,
                    ),
                    Paragraph(
                        "Generated "
                        + printed_at.strftime("%d %b %Y %H:%M")
                        + (f" · {_esc(printed_by)}" if printed_by else ""),
                        meta_right,
                    ),
                ],
            ]
        ],
        colWidths=[doc.width * 0.62, doc.width * 0.38],
    )
    header.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(header)
    story.append(
        HRFlowable(
            width="100%", thickness=1.4, color=accent,
            spaceBefore=7, spaceAfter=0,
        )
    )
    story.append(Spacer(1, 8))

    outflows = (
        (summary.get("expenses_paid") or 0)
        + (summary.get("suppliers_paid") or 0)
        + (summary.get("drawings_paid") or 0)
        + (summary.get("cash_refunds") or 0)
        + (summary.get("mpesa_refunds") or 0)
        + (summary.get("card_refunds") or 0)
        + (summary.get("trade_paid_total") or 0)
    )
    closing_label = "Expected closing" if is_open else "Counted closing"
    closing_value = (
        summary.get("expected_total")
        if is_open
        else summary.get("closing_total")
    )
    kpis = [
        ("Opened with", summary.get("opening_total")),
        ("Sales collected", summary.get("sales_total")),
        ("Paid out", outflows),
        (closing_label, closing_value),
    ]
    kpi_cells = []
    for label, value in kpis:
        kpi_cells.append(
            [
                Paragraph(_esc(label.upper()), kpi_label),
                Paragraph(f"KSh {_fmt(value)}", kpi_value),
            ]
        )
    if sales_target:
        kpi_cells.append(
            [
                Paragraph("DAY TARGET", kpi_label),
                Paragraph(
                    _esc(_pct(day_sales_for_target, sales_target)),
                    kpi_value,
                ),
                Paragraph(f"of KSh {_fmt(sales_target)}", kpi_label),
            ]
        )
    kpi_table = Table(
        [kpi_cells],
        colWidths=[doc.width / len(kpi_cells)] * len(kpi_cells),
    )
    kpi_table.setStyle(
        TableStyle(
            [
                ("LINEABOVE", (0, 0), (-1, 0), 1.5, accent),
                ("LINEBELOW", (0, 0), (-1, -1), 0.75, line),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("LEFTPADDING", (0, 0), (0, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(kpi_table)
    story.append(Spacer(1, 10))

    # ---- Sales & profit overview ------------------------------------------
    if _sec("day_report_sec_sales_profit"):
        sp = day_session_sales_profit(
            summary=summary,
            details=details,
            item_stock=_sec("day_report_sec_item_stock"),
            shelf_stock=_sec("day_report_sec_shelf_stock"),
        )
        sp_section_style = ParagraphStyle(
            "DaySpSection", parent=cell_sm_strong, textColor=muted
        )
        sp_scope = (
            sales_scope_label.lower()
            if sales_scope_label
            else "all receipt statuses"
        )
        counted_sub = f"collected at the till · {sp_scope}"
        sp_rows = []
        sp_spans = []
        sp_strong = []

        def _sp_section(label):
            sp_rows.append(
                [Paragraph(_esc(label), sp_section_style), "", ""]
            )
            sp_spans.append(len(sp_rows) - 1)

        def _sp_row(label, docs, amount, *, strong=False, sub="", minus=False):
            html = _esc(label)
            if sub:
                html += (
                    "<br/><font size='6.8' color='#5b6b7c'>"
                    + _esc(sub)
                    + "</font>"
                )
            style_l = cell_sm_strong if strong else cell_sm
            style_r = cell_sm_strong_right if strong else cell_sm_right
            value = _fmt(amount)
            if minus and amount is not None and Decimal(amount) != 0:
                value = f"−{value}"
            sp_rows.append(
                [
                    Paragraph(html, style_l),
                    Paragraph(_esc(docs), style_r),
                    Paragraph(value, style_r),
                ]
            )
            if strong:
                sp_strong.append(len(sp_rows) - 1)

        _sp_section("Sales")
        _sp_row(
            "Counted sales",
            str(sp["sales_count"]),
            sp["counted_sales"],
            sub=counted_sub,
        )
        _sp_row(
            "Pending receipts",
            str(sp["pending_count"]),
            sp["pending_total"],
            sub="awaiting confirmation — not counted above",
        )
        if getattr(pos, "enable_credit", False):
            _sp_row(
                "Credit sales",
                str(sp["credit_count"]),
                sp["credit_total"],
                sub=(
                    "collected later — outside the till · "
                    f"paid {_fmt(sp['credit_paid'])} · "
                    f"due {_fmt(sp['credit_due'])}"
                ),
            )
        if getattr(pos, "enable_gift", True) or sp["gift_count"]:
            _sp_row(
                "Gift issues",
                str(sp["gift_count"]),
                sp["gift_total"],
                sub="free issues — outside the till",
            )
        _sp_row("Expected sales", "", sp["expected_sales"], strong=True)
        _sp_row(
            "Actual sales",
            "",
            sp["actual_sales"],
            sub="money that reached the till",
        )
        _sp_row(
            "Still to collect",
            "",
            sp["outstanding"],
            sub="expected sales − actual sales",
        )
        _sp_section("Costs & profit")
        _sp_row(
            "Cost of goods sold",
            "",
            sp["cogs"],
            sub="buying cost of items issued · net of returns",
            minus=True,
        )
        _sp_row(
            "Returns paid",
            "",
            sp["refunds_total"],
            sub="money refunded on returned sales",
            minus=True,
        )
        _sp_row(
            "Expenses",
            str(sp["expense_count"]),
            sp["expenses_total"],
            sub=(
                f"paid {_fmt(sp['expenses_paid'])}"
                f" · unpaid {_fmt(sp['expenses_unpaid'])}"
            ),
            minus=True,
        )
        _sp_row(
            "Stock bought",
            str(sp["stock_doc_count"]),
            sp["stock_total"],
            sub=(
                f"paid {_fmt(sp['stock_paid'])}"
                f" · unpaid {_fmt(sp['stock_unpaid'])}"
                " · inventory — not deducted from profit"
            ),
        )
        _sp_row(
            "Customer prepayments",
            str(sp["prepayments_count"]),
            sp["prepayments_total"],
            sub="deposits — till money, not profit",
        )
        _sp_row(
            "Expected profit",
            "",
            sp["expected_profit"],
            strong=True,
            sub="net sales − cost of goods − all expenses",
        )
        _sp_row(
            "Actual profit",
            "",
            sp["actual_profit"],
            strong=True,
            sub="collected sales − cost of goods − expenses paid",
        )
        _sp_row(
            "Unpaid obligations",
            "",
            sp["unpaid_obligations"],
            sub="unpaid expenses + unpaid stock",
        )
        _sp_row(
            "Expected − actual gap",
            "",
            sp["profit_gap"],
            sub="profit riding on uncollected sales less unpaid expenses",
        )

        sp_head = [
            Paragraph("Sales & profit", head_cell),
            Paragraph("Docs", head_cell_right),
            Paragraph("Amount", head_cell_right),
        ]
        sp_table = Table(
            [sp_head, *sp_rows],
            colWidths=[doc.width * 0.6, doc.width * 0.12, doc.width * 0.28],
            repeatRows=1,
        )
        sp_commands = [
            ("BACKGROUND", (0, 0), (-1, 0), head_fill),
            ("LINEBELOW", (0, 0), (-1, 0), 0.75, head_fill),
            ("LINEBELOW", (0, 1), (-1, -1), 0.4, line),
            ("LINEABOVE", (0, 0), (-1, 0), 0.75, line),
            ("LINEBELOW", (0, -1), (-1, -1), 0.75, line),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [white, surface]),
        ]
        for index in sp_spans:
            sp_commands += [
                ("SPAN", (0, index + 1), (-1, index + 1)),
                ("BACKGROUND", (0, index + 1), (-1, index + 1), surface),
            ]
        for index in sp_strong:
            sp_commands.append(
                ("BACKGROUND", (0, index + 1), (-1, index + 1), accent_soft)
            )
        sp_table.setStyle(TableStyle(sp_commands))
        story.append(sp_table)
        story.append(Spacer(1, 10))

    # ---- Money summary table ------------------------------------------------
    channel_cols = day_report_channel_columns(
        summary=summary, channels=channels
    )
    ncol = len(channel_cols) + 4
    col_widths = [doc.width * 0.28] + [
        doc.width * 0.72 / (ncol - 1)
    ] * (ncol - 1)

    head = [Paragraph("Money flow", head_cell)]
    for _key, label in channel_cols:
        head.append(Paragraph(_esc(label), head_cell_right))
    head.append(Paragraph("Pending", head_cell_right))
    head.append(Paragraph("Credit", head_cell_right))
    head.append(Paragraph("Total", head_cell_right))

    def _money_row(label, cash_v, mpesa_v, card_v, till_v, total_v, *, pending_v=None, credit_v=None, strong=False, minus=False, color=None):
        style_r = cell_strong_right if strong else cell_right
        style_l = cell_strong if strong else cell
        values = {"cash": cash_v, "mpesa": mpesa_v, "card": card_v, "till": till_v}

        def _ink(text):
            return f"<font color='{color}'>{text}</font>" if color else text

        def _cell(value):
            if minus and value is not None and Decimal(value) != 0:
                return _ink(f"−{_fmt(value)}")
            return _ink(_fmt(value))

        def _owed_cell(value):
            # A negative cell is receivable relief — money collected for
            # earlier sessions — rendered with the out-row minus.
            if value is None:
                return _ink(_fmt(None))
            amount = Decimal(value)
            text = _fmt(-amount if amount < 0 else amount)
            if (minus or amount < 0) and amount != 0:
                text = f"−{text}"
            return _ink(text)

        row = [Paragraph(_ink(_esc(label)), style_l)]
        for key, _lbl in channel_cols:
            row.append(Paragraph(_cell(values.get(key)), style_r))
        row.append(Paragraph(_owed_cell(pending_v), style_r))
        row.append(Paragraph(_owed_cell(credit_v), style_r))
        # Total sums the whole row — channels plus the pending / credit
        # cells (signed: a relief cell subtracts again).
        if pending_v is None and credit_v is None:
            row_total = total_v
        else:
            row_total = (
                Decimal(total_v or 0)
                + Decimal(pending_v or 0)
                + Decimal(credit_v or 0)
            )
        row.append(Paragraph(_cell(row_total), style_r))
        return row

    refunds_total = (
        (summary.get("cash_refunds") or 0)
        + (summary.get("mpesa_refunds") or 0)
        + (summary.get("card_refunds") or 0)
        + (summary.get("till_refunds") or 0)
    )
    # Cross-session pending clears: each money-flow row names the cashier
    # on the other side of the hand-off.
    def _party_names(detail_rows, key):
        names = []
        for row in detail_rows:
            name = (row.get(key) or "").strip()
            if name and name != "—" and name not in names:
                names.append(name)
        return ", ".join(names)

    elsewhere_names = _party_names(
        details.get("cleared_elsewhere") or [], "cleared_by"
    )
    collected_for_names = _party_names(
        details.get("cleared_pending") or [], "seller"
    )
    # The day-report section toggles gate every money-flow row that
    # itemizes a toggled section (same picks as the report page).
    sec_credit = _sec("day_report_sec_credit_payments")
    sec_prepay = _sec("day_report_sec_prepayments")
    sec_cleared = _sec("day_report_sec_cleared")
    sec_expenses = _sec("day_report_sec_expenses")
    sec_drawings = _sec("day_report_sec_drawings")
    sec_stock = _sec("day_report_sec_item_stock") or _sec(
        "day_report_sec_shelf_stock"
    )
    # Pending-receipt value still to collect and credit-sale balance
    # still owed — the Sales row itemizes the day's new ones. The
    # columns run as a receivables ledger: the Opening float row carries
    # the balances inherited at start, the collection rows subtract what
    # this session gathered for earlier days, and the check rows show
    # what is still owed now.
    pending_sales_total = Decimal(
        (details.get("pending_sales") or {}).get("total") or 0
    )
    credit_due_total = (details.get("credit_sales") or {}).get("due")
    receivables = details.get("receivables") or {}
    opening_pending = receivables.get("opening_pending")
    opening_credit = receivables.get("opening_credit")
    closing_pending = receivables.get("closing_pending")
    closing_credit = receivables.get("closing_credit")
    credit_collected_old = Decimal(
        receivables.get("credit_collected_old") or 0
    )
    rows = [
        _money_row(
            "Opening float",
            summary.get("opening_cash"),
            summary.get("opening_mpesa"),
            summary.get("opening_card"),
            summary.get("opening_till"),
            summary.get("opening_total"),
            pending_v=opening_pending,
            credit_v=opening_credit,
        ),
        _money_row(
            f"Sales collected ({summary.get('sales_count') or 0} receipts)",
            summary.get("cash_sales"),
            summary.get("mpesa_sales"),
            summary.get("card_sales"),
            summary.get("till_sales"),
            summary.get("sales_total"),
            pending_v=pending_sales_total,
            credit_v=credit_due_total,
        ),
        *(
            [
                _money_row(
                    f"Credit payments collected "
                    f"({summary.get('credit_collected_count') or 0})",
                    summary.get("credit_collected_cash"),
                    summary.get("credit_collected_mpesa"),
                    summary.get("credit_collected_card"),
                    summary.get("credit_collected_till"),
                    summary.get("credit_collected_total"),
                    # Paybacks relieve the Credit balance — only the
                    # part collected for slips printed before this
                    # session.
                    credit_v=-credit_collected_old,
                )
            ]
            if sec_credit
            else []
        ),
        *(
            [
                _money_row(
                    f"Trade payments collected "
                    f"({summary.get('trade_collected_count') or 0})",
                    summary.get("trade_collected_cash"),
                    summary.get("trade_collected_mpesa"),
                    summary.get("trade_collected_card"),
                    summary.get("trade_collected_till"),
                    summary.get("trade_collected_total"),
                )
            ]
            if sec_cleared
            else []
        ),
        *(
            [
                _money_row(
                    f"Customer prepayments "
                    f"({summary.get('prepayments_count') or 0})",
                    summary.get("prepayments_cash"),
                    summary.get("prepayments_mpesa"),
                    summary.get("prepayments_card"),
                    summary.get("prepayments_till"),
                    summary.get("prepayments_total"),
                )
            ]
            if sec_prepay
            else []
        ),
        *(
            [
                _money_row(
                    f"Pending cleared here "
                    f"({summary.get('cleared_pending_count') or 0})"
                    + (
                        f" — collected for {collected_for_names}"
                        if collected_for_names
                        else ""
                    ),
                    summary.get("cleared_pending_cash"),
                    summary.get("cleared_pending_mpesa"),
                    summary.get("cleared_pending_card"),
                    summary.get("cleared_pending_till"),
                    summary.get("cleared_pending_total"),
                    # These receipts were still owed at open — the
                    # collection relieves the Pending balance.
                    pending_v=-Decimal(
                        summary.get("cleared_pending_total") or 0
                    ),
                )
            ]
            if sec_cleared and summary.get("cleared_pending_count")
            else []
        ),
        _money_row(
            "Returns paid",
            summary.get("cash_refunds"),
            summary.get("mpesa_refunds"),
            summary.get("card_refunds"),
            summary.get("till_refunds"),
            refunds_total,
            minus=True,
        ),
        *(
            [
                _money_row(
                    "Expenses paid",
                    summary.get("expenses_paid"),
                    None,
                    None,
                    None,
                    summary.get("expenses_paid"),
                    minus=True,
                )
            ]
            if sec_expenses
            else []
        ),
        *(
            [
                _money_row(
                    "Stock bought",
                    summary.get("suppliers_paid"),
                    None,
                    None,
                    None,
                    summary.get("suppliers_paid"),
                    minus=True,
                )
            ]
            if sec_stock
            else []
        ),
        *(
            [
                _money_row(
                    "Owner drawings",
                    summary.get("drawings_cash"),
                    summary.get("drawings_mpesa"),
                    summary.get("drawings_card"),
                    summary.get("drawings_till"),
                    summary.get("drawings_paid"),
                    minus=True,
                )
            ]
            if sec_drawings
            else []
        ),
        *(
            [
                _money_row(
                    f"Trade-in payouts "
                    f"({summary.get('trade_paid_count') or 0})",
                    summary.get("trade_paid_cash"),
                    summary.get("trade_paid_mpesa"),
                    summary.get("trade_paid_card"),
                    summary.get("trade_paid_till"),
                    summary.get("trade_paid_total"),
                    minus=True,
                )
            ]
            if sec_cleared
            else []
        ),
        _money_row(
            "Expected in till",
            summary.get("expected_cash"),
            summary.get("expected_mpesa"),
            summary.get("expected_card"),
            summary.get("expected_till"),
            summary.get("expected_total"),
            pending_v=closing_pending,
            credit_v=closing_credit,
            strong=True,
        ),
    ]
    # Pending receipts this session printed but a later session collected:
    # the money moved to that till, so it is deducted from this Expected —
    # the deficit is cleared and the row names the collector.
    if sec_cleared and summary.get("cleared_elsewhere_count"):
        elsewhere_label = (
            f"Pending cleared in later sessions "
            f"({summary.get('cleared_elsewhere_count') or 0})"
        )
        if elsewhere_names:
            elsewhere_label += f" — collected by {elsewhere_names}"
        rows.insert(
            -1,
            _money_row(
                elsewhere_label,
                summary.get("cleared_elsewhere_cash"),
                summary.get("cleared_elsewhere_mpesa"),
                summary.get("cleared_elsewhere_card"),
                summary.get("cleared_elsewhere_till"),
                summary.get("cleared_elsewhere_total"),
                minus=True,
            ),
        )
    strong_rows = {len(rows)}
    variance_index = None
    variance_tone = None
    _vt = summary.get("total_variance")
    if _vt is not None:
        if _vt > 0:
            variance_tone = (colors.HexColor("#dcfce7"), "#15803d")
        elif _vt < 0:
            variance_tone = (colors.HexColor("#fee2e2"), "#b91c1c")
        else:
            variance_tone = (colors.HexColor("#dbeafe"), "#1d4ed8")
    if not is_open:
        rows.append(
            _money_row(
                "Counted closing",
                summary.get("closing_cash"),
                summary.get("closing_mpesa"),
                summary.get("closing_card"),
                summary.get("closing_till"),
                summary.get("closing_total"),
                pending_v=closing_pending,
                credit_v=closing_credit,
                strong=True,
            )
        )
        variance_index = len(rows)
        rows.append(
            _money_row(
                "Variance",
                summary.get("cash_variance"),
                summary.get("mpesa_variance"),
                summary.get("card_variance"),
                summary.get("till_variance"),
                summary.get("total_variance"),
                strong=True,
                color=variance_tone[1] if variance_tone else None,
            )
        )
        strong_rows.update({len(rows) - 1, len(rows)})
    credit_payments = details.get("credit_payments") or {}
    credit_pay_rows = credit_payments.get("rows") or []
    credit_payments_sec = getattr(
        pos, "enable_credit", False
    ) and _sec("day_report_sec_credit_payments")

    money_table = Table([head, *rows], colWidths=col_widths, repeatRows=1)
    money_style = [
        ("BACKGROUND", (0, 0), (-1, 0), head_fill),
        ("LINEBELOW", (0, 0), (-1, 0), 0.75, head_fill),
        ("LINEBELOW", (0, 1), (-1, -1), 0.4, line),
        ("LINEABOVE", (0, 0), (-1, 0), 0.75, line),
        ("LINEBELOW", (0, -1), (-1, -1), 0.75, line),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [white, surface]),
    ]
    for index in sorted(strong_rows):
        money_style.append(("BACKGROUND", (0, index), (-1, index), accent_soft))
    if variance_tone is not None and variance_index is not None:
        money_style.append(
            (
                "BACKGROUND",
                (0, variance_index),
                (-1, variance_index),
                variance_tone[0],
            )
        )
    money_table.setStyle(TableStyle(money_style))
    if _sec("day_report_sec_money_flow"):
        story.append(money_table)

    # ---- Detail tables -------------------------------------------------------
    def _p(text, style=cell):
        return Paragraph(_esc(text), style)

    def _pr(text, strong=False):
        return Paragraph(_esc(text), cell_strong_right if strong else cell_right)

    def _supplier_cell(name, phone):
        name = (name or "").strip()
        phone = (phone or "").strip()
        if not name and not phone:
            return _p("—", cell_muted)
        html = f"<b>{_esc(name) or '—'}</b>"
        if phone:
            html += (
                "<br/><font size='6.8' color='#5b6b7c'>"
                + _esc(phone)
                + "</font>"
            )
        return Paragraph(html, cell)

    status_colors = {
        ExpensePaymentStatus.PAID: "#0f766e",
        ExpensePaymentStatus.PARTIAL: "#b45309",
        ExpensePaymentStatus.UNPAID: "#b91c1c",
    }

    def _status_cell(status, label):
        if not label:
            return _p("—", cell_muted)
        color = status_colors.get(status, "#5b6b7c")
        return Paragraph(
            f"<font color='{color}'><b>{_esc(label)}</b></font>", cell
        )

    def _section_heading(title):
        bar = Table(
            [["", Paragraph(_esc(title), section_style)]],
            colWidths=[2.2 * mm, doc.width - 2.2 * mm],
        )
        bar.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (0, 0), accent),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("LEFTPADDING", (1, 0), (1, 0), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 1),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ]
            )
        )
        return bar

    def _detail_table(
        title,
        headers,
        rows,
        widths,
        *,
        aligns=None,
        footer=None,
        dense=False,
        empty_note="None recorded.",
        section="",
    ):
        """Modern horizontal-rule detail table; cells may be str or Paragraph."""
        if section and not _sec(section):
            return
        story.append(Spacer(1, 9))
        if not rows:
            story.append(_section_heading(title))
            story.append(Spacer(1, 5))
            story.append(Paragraph(_esc(empty_note), note_style))
            return
        ncol = len(headers)
        aligns = aligns or ["l"] * ncol
        head_l = head_cell_sm if dense else head_cell
        head_r = head_cell_sm_right if dense else head_cell_right
        body_l = cell_sm if dense else cell
        body_r = cell_sm_right if dense else cell_right
        foot_l = cell_sm_strong if dense else cell_strong
        foot_r = cell_sm_strong_right if dense else cell_strong_right
        pad_v = 3
        pad_h = 4

        def _head(i, text):
            return _p(text, head_r if aligns[i] == "r" else head_l)

        def _body_cell(i, value):
            if isinstance(value, Paragraph):
                return value
            return _p(value, body_r if aligns[i] == "r" else body_l)

        data = [[_head(i, h) for i, h in enumerate(headers)]]
        data.extend(
            [[_body_cell(i, value) for i, value in enumerate(row)] for row in rows]
        )
        has_footer = footer is not None
        if has_footer:
            data.append(
                [
                    value
                    if isinstance(value, Paragraph)
                    else _p(value, foot_r if i else foot_l)
                    for i, value in enumerate(footer)
                ]
            )
        table = Table(data, colWidths=widths, repeatRows=1)
        body_end = -2 if has_footer else -1
        commands = [
            ("BACKGROUND", (0, 0), (-1, 0), head_fill),
            ("LINEBELOW", (0, 0), (-1, 0), 0.75, head_fill),
            ("LINEBELOW", (0, 1), (-1, body_end), 0.4, line),
            ("LINEABOVE", (0, 0), (-1, 0), 0.75, line),
            ("LINEBELOW", (0, -1), (-1, -1), 0.75, line),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), pad_h),
            ("RIGHTPADDING", (0, 0), (-1, -1), pad_h),
            ("TOPPADDING", (0, 0), (-1, -1), pad_v),
            ("BOTTOMPADDING", (0, 0), (-1, -1), pad_v),
        ]
        commands.append(
            ("ROWBACKGROUNDS", (0, 1), (-1, body_end), [white, surface])
        )
        if has_footer:
            commands += [
                ("BACKGROUND", (0, -1), (-1, -1), accent_soft),
                ("LINEABOVE", (0, -1), (-1, -1), 0.75, head_fill),
            ]
        table.setStyle(TableStyle(commands))
        story.append(
            KeepTogether([_section_heading(title), Spacer(1, 5), table])
        )

    # "Dates" day-report pick (off by default, opt-in): row times gain the
    # date. Only a caller that passes a section_visible predicate can turn
    # it on — bare callers keep the time-only layout.
    show_dates = bool(section_visible) and _sec("day_report_sec_dates")
    time_head = "Date · time" if show_dates else "Time"

    def _time(at):
        local = timezone.localtime(at)
        if show_dates:
            return local.strftime("%d %b · %H:%M")
        return local.strftime("%H:%M")

    receipt_status_colors = {
        ShopReceiptStatus.ACTIVE: "#b45309",
        ShopReceiptStatus.CANCELLED: "#b91c1c",
    }

    def _receipt_status_cell(row):
        color = receipt_status_colors.get(row["status"], "#5b6b7c")
        return Paragraph(
            f"<font color='{color}'><b>{_esc(row['status_label'])}</b></font>",
            cell_sm,
        )

    def _receipt_cell(row):
        return Paragraph(
            f"<b>{_esc(row['number'])}</b>"
            f"<br/><font size='6.8' color='#5b6b7c'>"
            f"{_esc(_time(row['at']))}</font>",
            cell_sm,
        )

    # -- Credit payments collected (account-level, outside the till) ---------
    if credit_payments_sec:
        credit_pay_rows_pdf = []
        for pay in credit_pay_rows:
            if pay["converted"]:
                outcome = "Converted to sale"
                outcome_color = "#0f766e"
            elif pay["cleared"]:
                outcome = "Paid in full"
                outcome_color = "#0f766e"
            else:
                outcome = (
                    f"Part — {_fmt(pay['due_after'])} due"
                    if pay["due_after"] is not None
                    else "Part payment"
                )
                outcome_color = "#b45309"
            receipt_sub = pay["client"]
            if pay["ref"]:
                receipt_sub += f" · Ref {pay['ref']}"
            printed_label = (
                timezone.localtime(pay["printed_at"]).strftime(
                    "%d %b %Y · %H:%M"
                )
                if pay.get("printed_at")
                else "—"
            )
            credit_pay_rows_pdf.append(
                [
                    _p(_time(pay["at"]), cell_sm),
                    Paragraph(
                        f"<b>{_esc(pay['number'])}</b>"
                        f"<br/><font size='6.8' color='#5b6b7c'>"
                        f"{_esc(receipt_sub)}</font>",
                        cell_sm,
                    ),
                    _p(printed_label, cell_sm),
                    _p(pay["channel_label"], cell_sm),
                    Paragraph(
                        f"<font color='{outcome_color}'><b>"
                        f"{_esc(outcome)}</b></font>",
                        cell_sm,
                    ),
                    _p(pay["by"], cell_sm),
                    _p(_fmt(pay["amount"]), cell_sm_right),
                ]
            )
        converted_count = credit_payments.get("receipts_converted") or 0
        pay_count = credit_payments.get("count") or 0
        credit_pay_note = (
            f"{pay_count} payment{'s' if pay_count != 1 else ''}"
            f" · {_fmt(credit_payments.get('total'))} collected"
        )
        if converted_count:
            credit_pay_note += (
                f" · {converted_count} credit"
                f"{'s' if converted_count != 1 else ''} converted to sales"
            )
        credit_pay_note += (
            ". Collected into this session's till — part of Expected in till."
        )
        _detail_table(
            "Credit payments collected",
            [
                time_head,
                "Receipt",
                "Printed",
                "Channel",
                "Outcome",
                "Collected by",
                "Amount",
            ],
            credit_pay_rows_pdf,
            [
                doc.width * 0.07,
                doc.width * 0.25,
                doc.width * 0.13,
                doc.width * 0.09,
                doc.width * 0.20,
                doc.width * 0.12,
                doc.width * 0.14,
            ],
            aligns=["l", "l", "l", "l", "l", "l", "r"],
            dense=True,
            empty_note="No credit payments collected this day.",
            section="day_report_sec_credit_payments",
        )
        if credit_pay_rows_pdf:
            story.append(Paragraph(_esc(credit_pay_note), note_style))

    receipt_status_colors = {
        ShopReceiptStatus.CONFIRMED: "#0f766e",
        ShopReceiptStatus.ACTIVE: "#b45309",
        ShopReceiptStatus.PARTIAL_RETURN: "#b45309",
        ShopReceiptStatus.CANCELLED: "#b91c1c",
    }

    def _receipt_status_pdf(row):
        color = receipt_status_colors.get(row.get("status"), "#5b6b7c")
        return Paragraph(
            f"<font color='{color}'><b>{_esc(row['status_label'])}</b></font>",
            cell_sm,
        )

    # -- Cleared pending receipts (printed earlier, collected now) ----------
    cleared_rows = details.get("cleared_pending") or []
    cleared_total = sum(
        (Decimal(row.get("total") or 0) for row in cleared_rows),
        Decimal("0.00"),
    )
    _detail_table(
        "Cleared pending receipts",
        ["Cleared", "Receipt", "Sold by", "Status", "Amount"],
        [
            [
                _p(_time(row["at"]), cell_sm),
                Paragraph(
                    f"<b>{_esc(row['number'])}</b>"
                    f"<br/><font size='6.8' color='#5b6b7c'>Printed "
                    f"{_esc(timezone.localtime(row['printed_at']).strftime('%d %b %Y · %H:%M'))}</font>",
                    cell_sm,
                ),
                _p(row["seller"], cell_sm),
                _receipt_status_pdf(row),
                _p(_fmt(row["total"]), cell_sm_right),
            ]
            for row in cleared_rows
        ],
        [
            doc.width * 0.10,
            doc.width * 0.34,
            doc.width * 0.20,
            doc.width * 0.18,
            doc.width * 0.18,
        ],
        aligns=["l", "l", "l", "l", "r"],
        footer=["Total", "", "", "", _fmt(cleared_total)],
        dense=True,
        empty_note="No earlier pending receipts cleared this session.",
        section="day_report_sec_cleared",
    )

    # -- Pending cleared in later sessions (printed here, collected there) --
    elsewhere_rows = details.get("cleared_elsewhere") or []
    elsewhere_total = sum(
        (Decimal(row.get("total") or 0) for row in elsewhere_rows),
        Decimal("0.00"),
    )
    _detail_table(
        "Pending cleared in later sessions",
        ["Cleared", "Receipt", "Cleared by", "Status", "Amount"],
        [
            [
                _p(_time(row["at"]), cell_sm),
                Paragraph(
                    f"<b>{_esc(row['number'])}</b>"
                    f"<br/><font size='6.8' color='#5b6b7c'>Printed "
                    f"{_esc(timezone.localtime(row['printed_at']).strftime('%d %b %Y · %H:%M'))}</font>",
                    cell_sm,
                ),
                _p(row["cleared_by"], cell_sm),
                _receipt_status_pdf(row),
                _p(_fmt(row["total"]), cell_sm_right),
            ]
            for row in elsewhere_rows
        ],
        [
            doc.width * 0.10,
            doc.width * 0.36,
            doc.width * 0.20,
            doc.width * 0.16,
            doc.width * 0.18,
        ],
        aligns=["l", "l", "l", "l", "r"],
        footer=["Total", "", "", "", _fmt(elsewhere_total)],
        dense=True,
        empty_note="No pending receipts cleared in later sessions.",
        section="day_report_sec_cleared",
    )

    # -- Trade settlements (collections in, payouts out) --------------------
    trade_pay_rows_pdf = details.get("trade_payments") or []
    trade_rows_pdf = []
    for pay in trade_pay_rows_pdf:
        if pay["direction"] == "in":
            flow_label, flow_color = "Collected", "#0f766e"
        else:
            flow_label, flow_color = "Paid out", "#b45309"
        receipt_sub = pay["client"]
        if pay["ref"]:
            receipt_sub += f" · Ref {pay['ref']}"
        receipt_sub += (
            f" · Printed "
            f"{timezone.localtime(pay['printed_at']).strftime('%d %b %Y · %H:%M')}"
        )
        trade_rows_pdf.append(
            [
                _p(_time(pay["at"]), cell_sm),
                Paragraph(
                    f"<b>{_esc(pay['number'])}</b>"
                    f"<br/><font size='6.8' color='#5b6b7c'>"
                    f"{_esc(receipt_sub)}</font>",
                    cell_sm,
                ),
                _p(pay["channel_label"], cell_sm),
                Paragraph(
                    f"<font color='{flow_color}'><b>"
                    f"{_esc(flow_label)}</b></font>",
                    cell_sm,
                ),
                _p(pay["by"], cell_sm),
                _p(_fmt(pay["amount"]), cell_sm_right),
            ]
        )
    _detail_table(
        "Trade settlements",
        [time_head, "Receipt", "Channel", "Flow", "Settled by", "Amount"],
        trade_rows_pdf,
        [
            doc.width * 0.07,
            doc.width * 0.36,
            doc.width * 0.11,
            doc.width * 0.14,
            doc.width * 0.15,
            doc.width * 0.17,
        ],
        aligns=["l", "l", "l", "l", "l", "r"],
        dense=True,
        empty_note="No trade settlements this day.",
        section="day_report_sec_cleared",
    )
    if trade_rows_pdf and _sec("day_report_sec_cleared"):
        story.append(
            Paragraph(
                _esc(
                    "Trade collections are part of Expected in till; "
                    "trade-in payouts subtract from it."
                ),
                note_style,
            )
        )

    # -- Customer prepayments (money in ahead of orders) ---------------------
    prepay_rows = details.get("prepayments") or []
    prepay_total = sum(
        (r["amount"] or Decimal("0")) for r in prepay_rows
    )
    _detail_table(
        "Customer prepayments",
        [
            time_head,
            "Doc",
            "Customer",
            "Purpose",
            "Channel",
            "Recorded by",
            "Amount",
        ],
        [
            [
                _p(_time(r["at"]), cell_sm),
                _p(r.get("number") or "—", cell_sm),
                Paragraph(
                    f"<b>{_esc(r['customer_name'])}</b>"
                    + (
                        f"<br/><font size='6.8' color='#5b6b7c'>"
                        f"{_esc(r['customer_phone'])}</font>"
                        if r.get("customer_phone")
                        else ""
                    ),
                    cell_sm,
                ),
                _p(r["purpose"], cell_sm),
                _p(r["method_label"], cell_sm),
                _p(r["by"], cell_sm),
                _p(_fmt(r["amount"]), cell_sm_right),
            ]
            for r in prepay_rows
        ],
        [
            doc.width * 0.07,
            doc.width * 0.09,
            doc.width * 0.22,
            doc.width * 0.24,
            doc.width * 0.08,
            doc.width * 0.13,
            doc.width * 0.17,
        ],
        aligns=["l", "l", "l", "l", "l", "l", "r"],
        footer=["Total", "", "", "", "", "", _fmt(prepay_total)],
        dense=True,
        empty_note="No customer prepayments recorded this day.",
        section="day_report_sec_prepayments",
    )
    if prepay_rows and _sec("day_report_sec_prepayments"):
        story.append(
            Paragraph(
                _esc(
                    "Prepayments are money received in advance — they are "
                    "part of Expected in till."
                ),
                note_style,
            )
        )

    # -- Credit / gifts (not in the till) — reported separately --------------
    not_till = day_report_not_till_lines(
        summary=summary, details=details, pos=pos
    )
    not_till_by_key = {
        line_row["key"]: line_row for line_row in not_till.get("lines") or []
    }
    credit_gift_rows = details.get("credit_gift_receipts") or []

    def _receipt_rows_pdf(kind):
        return [
            r for r in credit_gift_rows if r["kind"] == kind
        ]

    def _kind_receipt_table(title, kind, section):
        rows = _receipt_rows_pdf(kind)
        if not rows:
            return
        total = sum((r["total"] or Decimal("0")) for r in rows)
        _detail_table(
            title,
            ["Receipt", "Sold by", "Status", "Amount"],
            [
                [
                    _receipt_cell(r),
                    _p(r["seller"], cell_sm),
                    _receipt_status_cell(r),
                    _p(_fmt(r["total"]), cell_sm_right),
                ]
                for r in rows
            ],
            [
                doc.width * 0.34,
                doc.width * 0.28,
                doc.width * 0.16,
                doc.width * 0.22,
            ],
            aligns=["l", "l", "l", "r"],
            footer=["Total", "", "", _fmt(total)],
            dense=True,
            section=section,
        )

    if _sec("day_report_sec_not_till"):
        credit_line = not_till_by_key.get("credit")
        if credit_line is not None:
            _detail_table(
                "Credit — not in the till",
                ["Document", "Docs", "Value", "Collected", "Still due"],
                [
                    [
                        _p(credit_line["label"], cell_sm),
                        _p(str(credit_line.get("count") or 0), cell_sm_right),
                        _p(_fmt(credit_line.get("value")), cell_sm_right),
                        _p(
                            _fmt(credit_line["collected"])
                            if credit_line.get("collected") is not None
                            else "—",
                            cell_sm_right,
                        ),
                        _p(
                            _fmt(credit_line["due"])
                            if credit_line.get("due") is not None
                            else "—",
                            cell_sm_right,
                        ),
                    ]
                ],
                [
                    doc.width * 0.4,
                    doc.width * 0.11,
                    doc.width * 0.17,
                    doc.width * 0.16,
                    doc.width * 0.16,
                ],
                aligns=["l", "r", "r", "r", "r"],
                dense=True,
            )
            slips_text = ""
            slips = not_till.get("slips")
            if slips:
                slips_text = (
                    f" Credit slips counted: opened {_fmt(slips.get('opened'))}"
                )
                if not is_open:
                    slips_text += f" · counted {_fmt(slips.get('counted'))}"
                    if slips.get("variance") is not None:
                        slips_text += f" · diff {_fmt(slips['variance'])}"
                slips_text += "."
            story.append(
                Paragraph(
                    _esc(
                        "Credit is collected later — it does not add to "
                        "Expected in till."
                        + slips_text
                    ),
                    note_style,
                )
            )
        _kind_receipt_table(
            "Credit receipts",
            ShopReceiptKind.CREDIT,
            "day_report_sec_not_till",
        )

    if _sec("day_report_sec_gift"):
        gift_line = not_till_by_key.get("gift")
        if gift_line is not None:
            _detail_table(
                "Gifts — not in the till",
                ["Document", "Docs", "Value"],
                [
                    [
                        _p(gift_line["label"], cell_sm),
                        _p(str(gift_line.get("count") or 0), cell_sm_right),
                        _p(_fmt(gift_line.get("value")), cell_sm_right),
                    ]
                ],
                [
                    doc.width * 0.4,
                    doc.width * 0.18,
                    doc.width * 0.42,
                ],
                aligns=["l", "r", "r"],
                dense=True,
            )
            story.append(
                Paragraph(
                    _esc(
                        "Gifts are free issues — they do not add to "
                        "Expected in till."
                    ),
                    note_style,
                )
            )
        _kind_receipt_table(
            "Gift receipts",
            ShopReceiptKind.GIFT,
            "day_report_sec_gift",
        )

    # -- Items sold -----------------------------------------------------------
    sold_rows = details.get("items_sold") or []
    sold_qty_total = sum(
        (r["qty"] or Decimal("0")) for r in sold_rows
    )
    sold_amount_total = sum(
        (r["amount"] or Decimal("0")) for r in sold_rows
    )
    _detail_table(
        "Items sold",
        ["Item", "Qty", "Amount"],
        [
            [
                _p(r["item"], cell_sm),
                _p(_qty_label(r["qty"]), cell_sm_right),
                _p(_fmt(r["amount"]), cell_sm_right),
            ]
            for r in sold_rows
        ],
        [doc.width * 0.68, doc.width * 0.13, doc.width * 0.19],
        aligns=["l", "r", "r"],
        footer=["Total", _qty_label(sold_qty_total), _fmt(sold_amount_total)],
        dense=True,
        empty_note="No items sold this day.",
        section="day_report_sec_items_sold",
    )

    # -- Sales by employee -----------------------------------------------------
    seller_rows = details.get("sellers") or []
    seller_receipt_total = sum(
        (r["receipts"] or 0) for r in seller_rows
    )
    seller_qty_total = sum(
        (r["qty"] or Decimal("0")) for r in seller_rows
    )
    seller_amount_total = sum(
        (r["amount"] or Decimal("0")) for r in seller_rows
    )
    def _seller_sub(row):
        return (
            f"{row['receipts']} sales · "
            f"{_qty_label(row['qty'])} units · "
            f"{_fmt(row['amount'])}"
        )

    _detail_table(
        "Sales by employee",
        ["Employee", "% of sales", "% of target"],
        [
            [
                Paragraph(
                    f"<b>{_esc(r['seller'])}</b>"
                    f"<br/><font size='6.8' color='#5b6b7c'>"
                    f"{_esc(_seller_sub(r))}</font>",
                    cell_sm,
                ),
                _p(_pct(r["amount"], seller_amount_total), cell_sm_right),
                _p(
                    _pct(r["amount"], sales_target)
                    if sales_target
                    else "—",
                    cell_sm_right,
                ),
            ]
            for r in seller_rows
        ],
        [doc.width * 0.52, doc.width * 0.24, doc.width * 0.24],
        aligns=["l", "r", "r"],
        footer=[
            f"Total · {seller_receipt_total} sales · "
            f"{_qty_label(seller_qty_total)} units · "
            f"{_fmt(seller_amount_total)}",
            _pct(seller_amount_total, seller_amount_total),
            _pct(seller_amount_total, sales_target)
            if sales_target
            else "—",
        ],
        dense=True,
        empty_note="No sales recorded this day.",
        section="day_report_sec_sellers",
    )

    # -- Pending & cancelled sales --------------------------------------------
    flagged_rows = details.get("flagged_receipts") or []
    flagged_total = sum(
        (r["total"] or Decimal("0")) for r in flagged_rows
    )
    _detail_table(
        "Pending & cancelled sales",
        ["Receipt", "Sold by", "Status", "Amount"],
        [
            [
                _receipt_cell(r),
                _p(r["seller"], cell_sm),
                _receipt_status_cell(r),
                _p(_fmt(r["total"]), cell_sm_right),
            ]
            for r in flagged_rows
        ],
        [
            doc.width * 0.34,
            doc.width * 0.28,
            doc.width * 0.16,
            doc.width * 0.22,
        ],
        aligns=["l", "l", "l", "r"],
        footer=["Total", "", "", _fmt(flagged_total)],
        dense=True,
        empty_note="No pending or cancelled sales this day.",
        section="day_report_sec_flagged",
    )

    # -- Drawings -------------------------------------------------------------
    drawing_rows = details.get("drawings") or []
    drawing_headers = (
        [f"{time_head} · detail"]
        + [label for _k, label in channel_cols]
        + ["Total"]
    )
    drawing_ncol = len(drawing_headers)
    drawing_widths = [doc.width * 0.46] + [
        doc.width * 0.54 / (drawing_ncol - 1)
    ] * (drawing_ncol - 1)
    channel_totals = {
        "cash": summary.get("drawings_cash"),
        "mpesa": summary.get("drawings_mpesa"),
        "card": summary.get("drawings_card"),
        "till": summary.get("drawings_till"),
    }
    _detail_table(
        "Drawings done",
        drawing_headers,
        [
            [
                f"{_time(r['at'])} · {r['name']}",
                *[
                    _fmt(
                        {
                            "cash": r["cash"],
                            "mpesa": r["mpesa"],
                            "card": r["card"],
                            "till": r["till"],
                        }.get(key)
                    )
                    for key, _lbl in channel_cols
                ],
                _fmt(r["paid"]),
            ]
            for r in drawing_rows
        ],
        drawing_widths,
        aligns=["l"] + ["r"] * (drawing_ncol - 1),
        footer=(
            ["Total"]
            + [_fmt(channel_totals.get(key)) for key, _lbl in channel_cols]
            + [_fmt(summary.get("drawings_paid"))]
        ),
        empty_note="No drawings recorded this day.",
        section="day_report_sec_drawings",
    )

    # -- Expenses -------------------------------------------------------------
    expense_rows = details.get("expenses") or []
    expenses_paid_total = sum(
        (r["paid"] or Decimal("0")) for r in expense_rows
    )
    _detail_table(
        "Expenses incurred",
        [time_head, "Expense", "Category", "Qty", "Supplier", "Status", "Paid"],
        [
            [
                _p(_time(r["at"])),
                _p(r["name"]),
                _p(r["category_label"]),
                _pr(_qty_label(r["qty"])),
                _supplier_cell(r["supplier_name"], r["supplier_phone"]),
                _status_cell(r["status"], r["status_label"]),
                _pr(_fmt(r["paid"])),
            ]
            for r in expense_rows
        ],
        [
            doc.width * 0.07,
            doc.width * 0.24,
            doc.width * 0.14,
            doc.width * 0.06,
            doc.width * 0.25,
            doc.width * 0.09,
            doc.width * 0.15,
        ],
        aligns=["l", "l", "l", "r", "l", "l", "r"],
        footer=["Total", "", "", "", "", "", _fmt(expenses_paid_total)],
        empty_note="No expenses recorded this day.",
        section="day_report_sec_expenses",
    )

    # -- Stocked in / out (item + shelf ledgers share the row shapes) ---------
    stock_in_sources = {"Buy items", "Stock management"}

    def _stock_in_item_cell(stock_line, group):
        source = group.get("source_label") or ""
        if not source or source in stock_in_sources:
            return _p(stock_line["item"])
        html = (
            f"<b>{_esc(stock_line['item'])}</b>"
            f"<br/><font size='6.8' color='#5b6b7c'>{_esc(source)}</font>"
        )
        return Paragraph(html, cell)

    def _stock_in_paid_cell(group):
        if group["paid"]:
            return _pr(_fmt(group["paid"]), strong=True)
        return _pr(group.get("payment_label") or "—")

    def _stocked_in_detail(title, groups, empty_note, section=""):
        stock_rows = []
        qty_total = Decimal("0")
        value_total = Decimal("0")
        has_total = False
        for group in groups:
            lines = group.get("lines") or []
            if not lines:
                lines = [
                    {
                        "item": "Stock purchase",
                        "qty": None,
                        "unit_cost": None,
                        "total": None,
                        "supplier_name": "",
                        "supplier_phone": "",
                    }
                ]
            for i, stock_line in enumerate(lines):
                if stock_line.get("qty") is not None:
                    qty_total += Decimal(stock_line["qty"])
                if stock_line.get("total") is not None:
                    value_total += Decimal(stock_line["total"])
                    has_total = True
                stock_rows.append(
                    [
                        _p(_time(group["at"])),
                        _stock_in_item_cell(stock_line, group),
                        _pr(
                            _qty_label(stock_line["qty"])
                            if stock_line["qty"] is not None
                            else "—"
                        ),
                        _pr(
                            _fmt(stock_line["unit_cost"])
                            if stock_line["unit_cost"] is not None
                            else "—"
                        ),
                        _pr(
                            _fmt(stock_line["total"])
                            if stock_line["total"] is not None
                            else "—"
                        ),
                        _supplier_cell(
                            stock_line["supplier_name"],
                            stock_line["supplier_phone"],
                        ),
                        _stock_in_paid_cell(group) if i == 0 else "",
                    ]
                )
        paid_total = sum(
            (g.get("paid") or Decimal("0")) for g in groups
        )
        _detail_table(
            title,
            [time_head, "Item", "Qty", "Amount", "Total", "Supplier", "Paid"],
            stock_rows,
            [
                doc.width * 0.07,
                doc.width * 0.24,
                doc.width * 0.07,
                doc.width * 0.10,
                doc.width * 0.11,
                doc.width * 0.26,
                doc.width * 0.15,
            ],
            aligns=["l", "l", "r", "r", "r", "l", "r"],
            footer=[
                "Total",
                "",
                _qty_label(qty_total) if groups else "",
                "",
                _fmt(value_total) if has_total else "",
                "",
                _fmt(paid_total),
            ],
            empty_note=empty_note,
            section=section,
        )

    def _stock_out_reason_cell(row):
        label = row["reason_label"] or "—"
        extras = []
        if row.get("note"):
            extras.append(_esc(row["note"]))
        if row.get("refund_amount"):
            extras.append(f"Refund KSh {_fmt(row['refund_amount'])}")
        html = f"<b>{_esc(label)}</b>"
        if extras:
            html += (
                "<br/><font size='6.8' color='#5b6b7c'>"
                + " · ".join(extras)
                + "</font>"
            )
        return Paragraph(html, cell_sm)

    def _stocked_out_detail(title, out_rows, est_total, empty_note, section=""):
        value_total = (
            Decimal(est_total)
            if est_total is not None
            else sum(
                (Decimal(r["est_value"]) for r in out_rows if r.get("est_value") is not None),
                Decimal("0"),
            )
        )
        has_value = est_total is not None or any(
            r.get("est_value") is not None for r in out_rows
        )
        _detail_table(
            title,
            [time_head, "Item", "Qty", "Reason", "Amount", "Total"],
            [
                [
                    _p(_time(r["at"]), cell_sm),
                    _p(r["item"], cell_sm),
                    _p(_qty_label(r["qty"]), cell_sm_right),
                    _stock_out_reason_cell(r),
                    _p(
                        _fmt(r["unit_cost"])
                        if r.get("unit_cost") is not None
                        else "—",
                        cell_sm_right,
                    ),
                    _p(
                        _fmt(r["est_value"])
                        if r.get("est_value") is not None
                        else "—",
                        cell_sm_right,
                    ),
                ]
                for r in out_rows
            ],
            [
                doc.width * 0.07,
                doc.width * 0.31,
                doc.width * 0.08,
                doc.width * 0.24,
                doc.width * 0.12,
                doc.width * 0.18,
            ],
            aligns=["l", "l", "r", "l", "r", "r"],
            footer=[
                "Estimated value lost" if has_value else "Total",
                "",
                _qty_label(
                    sum(
                        (Decimal(r["qty"] or 0) for r in out_rows),
                        Decimal("0"),
                    )
                )
                if out_rows
                else "",
                "",
                "",
                _fmt(value_total) if has_value else "",
            ],
            dense=True,
            empty_note=empty_note,
            section=section,
        )

    items_stock_on, shelf_stock_on = shop_stock_mode_flags(shop, pos=pos)

    stock_groups = details.get("stock_purchases") or []
    stock_out_rows = details.get("stock_out") or []
    if items_stock_on or (stock_groups or stock_out_rows):
        _stocked_in_detail(
            "Stocked in",
            stock_groups,
            "No stock added this day.",
            section="day_report_sec_item_stock",
        )
        _stocked_out_detail(
            "Stocked out",
            stock_out_rows,
            details.get("stock_out_est_total"),
            "No stock taken out this day.",
            section="day_report_sec_item_stock",
        )

    shelf_groups = details.get("shelf_purchases") or []
    shelf_out_rows = details.get("shelf_out") or []
    if shelf_stock_on or (shelf_groups or shelf_out_rows):
        _stocked_in_detail(
            "Shelf stocked in",
            shelf_groups,
            "No shelf stock added this day.",
            section="day_report_sec_shelf_stock",
        )
        _stocked_out_detail(
            "Shelf stocked out",
            shelf_out_rows,
            None,
            "No shelf stock removed this day.",
            section="day_report_sec_shelf_stock",
        )

    if is_open:
        story.append(Spacer(1, 4))
        story.append(
            Paragraph(
                "Preview only — the day is still open. “Expected in till” is "
                "what the counted closing should match.",
                note_style,
            )
        )

    doc.build(story)
    return buffer.getvalue()


def day_sales_status_summary(session) -> dict:
    """Pending vs confirmed sale money + paid expenses inside a day session.

    Pending = sale receipts awaiting confirmation; confirmed = confirmed or
    partially returned sales (cancelled receipts are excluded). The method
    rows use the receipt tender split (cash/mpesa/card amounts). Revenue is
    all counted sales minus expenses paid; owner drawings are equity and are
    not counted as expenses.
    """
    if session is None:
        return {}
    from .models import ShopReceipt

    zero = Decimal("0.00")
    closed = _session_window_end(session)
    window_start = session_activity_start(session)
    status_bucket = {
        ShopReceiptStatus.ACTIVE: "pending",
        ShopReceiptStatus.CONFIRMED: "confirmed",
        ShopReceiptStatus.PARTIAL_RETURN: "confirmed",
    }
    methods = [
        {
            "key": key,
            "label": CHANNEL_LABELS[key],
            "pending": zero,
            "confirmed": zero,
            "total": zero,
        }
        for key in ("cash", "mpesa", "card", "till")
    ]
    method_by_key = {row["key"]: row for row in methods}
    totals = {"pending": zero, "confirmed": zero}
    counts = {"pending": 0, "confirmed": 0}
    sales = (
        ShopReceipt.objects.filter(
            shop_id=session.shop_id,
            kind=ShopReceiptKind.SALE,
            created_at__gte=window_start,
            created_at__lt=closed,
        )
        .values("status", "total", "cash_amount", "mpesa_amount", "card_amount", "till_amount")
    )
    for sale in sales:
        bucket = status_bucket.get(sale["status"])
        if bucket is None:
            continue
        totals[bucket] += _money_or_zero(sale.get("total"))
        counts[bucket] += 1
        for key, field in (
            ("cash", "cash_amount"),
            ("mpesa", "mpesa_amount"),
            ("card", "card_amount"),
            ("till", "till_amount"),
        ):
            amount = _money_or_zero(sale.get(field))
            method_by_key[key][bucket] += amount
            method_by_key[key]["total"] += amount

    expenses_paid = zero
    for expense in (
        Expense.objects.filter(
            shop_id=session.shop_id,
            created_at__gte=window_start,
            created_at__lt=closed,
        )
        .exclude(category=ExpenseCategory.OWNER_DRAWINGS)
        .values("amount_paid")
    ):
        expenses_paid += _money_or_zero(expense.get("amount_paid"))

    sales_total = totals["pending"] + totals["confirmed"]
    return {
        "pending_total": totals["pending"],
        "confirmed_total": totals["confirmed"],
        "pending_count": counts["pending"],
        "confirmed_count": counts["confirmed"],
        "sales_total": sales_total,
        "methods": methods,
        "expenses_paid": expenses_paid,
        "revenue": sales_total - expenses_paid,
    }


def shop_day_balance_channels(*, shop: Shop | None = None, pos=None) -> dict:
    """Which till channels to show on open/close, from activated POS methods.

    Cash / M-Pesa follow payment-method toggles (including Cash+M-Pesa).
    Credit is never a till channel — it is not money in the drawer.
    """
    row = pos if pos is not None else get_effective_pos_settings(shop)
    show_cash = pos_channel_enabled(row, "cash") if row is not None else True
    show_mpesa = pos_channel_enabled(row, "mpesa")
    show_card = pos_channel_enabled(row, "card")
    show_till = pos_channel_enabled(row, "till")
    # Keep open/close usable if every till toggle is off.
    if not (show_cash or show_mpesa or show_card or show_till):
        show_cash = True
    labels = []
    if show_cash:
        labels.append("cash")
    if show_mpesa:
        labels.append("M-Pesa")
    if show_card:
        labels.append("card")
    if show_till:
        labels.append("M-Pesa Till")
    if len(labels) == 1:
        count_copy = labels[0]
    else:
        count_copy = f"{', '.join(labels[:-1])} and {labels[-1]}"
    return {
        "cash": show_cash,
        "mpesa": show_mpesa,
        "card": show_card,
        "till": show_till,
        "credit": False,
        "multi": len(labels) > 1,
        "count_copy": count_copy,
        "labels": labels,
    }


def till_summary_payload(summary: dict, *, channels: dict | None = None) -> dict:
    """JSON-friendly live till figures for the open shop day UI."""
    if not summary:
        return {}

    def _int_money(value) -> int:
        try:
            return int(Decimal(value or 0).quantize(Decimal("1")))
        except Exception:
            return 0

    payload = {
        "expected_total": _int_money(summary.get("expected_total")),
        "expected_cash": _int_money(summary.get("expected_cash")),
        "expected_mpesa": _int_money(summary.get("expected_mpesa")),
        "expected_card": _int_money(summary.get("expected_card")),
        "expected_till": _int_money(summary.get("expected_till")),
        "opening_total": _int_money(summary.get("opening_total")),
        "cash_sales": _int_money(summary.get("cash_sales")),
        "mpesa_sales": _int_money(summary.get("mpesa_sales")),
        "card_sales": _int_money(summary.get("card_sales")),
        "till_sales": _int_money(summary.get("till_sales")),
        "cash_refunds": _int_money(summary.get("cash_refunds")),
        "mpesa_refunds": _int_money(summary.get("mpesa_refunds")),
        "card_refunds": _int_money(summary.get("card_refunds")),
        "till_refunds": _int_money(summary.get("till_refunds")),
        "expenses_paid": _int_money(summary.get("expenses_paid")),
        "drawings_paid": _int_money(summary.get("drawings_paid")),
        "drawings_cash": _int_money(summary.get("drawings_cash")),
        "drawings_mpesa": _int_money(summary.get("drawings_mpesa")),
        "drawings_card": _int_money(summary.get("drawings_card")),
        "drawings_till": _int_money(summary.get("drawings_till")),
        "suppliers_paid": _int_money(summary.get("suppliers_paid")),
    }
    if channels is not None:
        payload["channels"] = {
            "cash": bool(channels.get("cash")),
            "mpesa": bool(channels.get("mpesa")),
            "card": bool(channels.get("card")),
            "till": bool(channels.get("till")),
        }
    return payload


def _required_balance_amount(payload: dict, *, keys: tuple[str, ...], label: str) -> Decimal:
    """Require an explicit balance entry (0 is allowed; blank is not)."""
    raw = None
    for key in keys:
        if key in payload and payload.get(key) is not None:
            raw = payload.get(key)
            break
    text = "" if raw is None else str(raw).strip()
    if text == "":
        raise ValidationError(f"Enter the {label} balance.")
    return _money(text)


def _parse_balance_fields(
    payload: dict, *, shop: Shop | None = None, defaults: dict | None = None
) -> dict:
    channels = shop_day_balance_channels(shop=shop)
    defaults = defaults or {}
    zero = Decimal("0.00")

    def _default(key: str) -> Decimal:
        if key not in defaults or defaults.get(key) is None:
            return zero
        return _money(defaults.get(key))

    return {
        "cash": (
            _required_balance_amount(
                payload, keys=("cash_amount", "cash"), label="cash"
            )
            if channels["cash"]
            else _default("cash")
        ),
        "mpesa": (
            _required_balance_amount(
                payload, keys=("mpesa_amount", "mpesa"), label="M-Pesa"
            )
            if channels["mpesa"]
            else _default("mpesa")
        ),
        "card": (
            _required_balance_amount(
                payload, keys=("card_amount", "card"), label="card"
            )
            if channels["card"]
            else _default("card")
        ),
        "till": (
            _required_balance_amount(
                payload, keys=("till_amount", "till"), label="M-Pesa Till"
            )
            if channels["till"]
            else _default("till")
        ),
        # Credit is not a till channel; keep the column at zero.
        "credit": zero,
    }


@transaction.atomic
def open_shop_day(*, shop: Shop, payload: dict):
    """Open a shop day with opening balances and staff authorisation."""
    from employees.services import verify_active_employee_code

    from .models import ShopDaySession

    locked_open = (
        ShopDaySession.objects.select_for_update()
        .filter(shop=shop, closed_at__isnull=True)
        .first()
    )
    if locked_open is not None:
        raise ValidationError("This shop is already open.")

    login_code = (payload.get("login_code") or "").strip()
    authorising = verify_active_employee_code(login_code)
    if authorising is None:
        raise ValidationError("Enter a valid active staff 6-digit ID.")

    from employees.module_permissions import ensure_employee_may

    ensure_employee_may(
        authorising,
        "my-shop",
        "open_close",
        message="You do not have permission to open this shop.",
    )

    last_closed = get_last_closed_shop_day(shop)
    defaults = {}
    if last_closed is not None:
        defaults = {
            "cash": last_closed.closing_cash,
            "mpesa": last_closed.closing_mpesa,
            "card": last_closed.closing_card,
            "till": last_closed.closing_till,
            "credit": last_closed.closing_credit,
        }
    balances = _parse_balance_fields(payload, shop=shop, defaults=defaults)
    session = ShopDaySession.objects.create(
        shop=shop,
        opening_cash=balances["cash"],
        opening_mpesa=balances["mpesa"],
        opening_card=balances["card"],
        opening_till=balances["till"],
        opening_credit=balances["credit"],
        opened_by=authorising,
    )
    return {
        "session": session,
        "action": "open",
        "authorised_by": authorising.user.get_full_name()
        or authorising.user.username,
        "message": f"{shop.name} opened successfully.",
    }


@transaction.atomic
def close_shop_day(*, shop: Shop, payload: dict):
    """Close the open shop day with closing balances and staff authorisation."""
    from employees.services import verify_active_employee_code

    from .models import ShopDaySession

    session = (
        ShopDaySession.objects.select_for_update()
        .filter(shop=shop, closed_at__isnull=True)
        .first()
    )
    if session is None:
        raise ValidationError("This shop is not open.")

    login_code = (payload.get("login_code") or "").strip()
    authorising = verify_active_employee_code(login_code)
    if authorising is None:
        raise ValidationError("Enter a valid active staff 6-digit ID.")

    from employees.module_permissions import ensure_employee_may

    ensure_employee_may(
        authorising,
        "my-shop",
        "open_close",
        message="You do not have permission to close this shop.",
    )

    summary = day_session_balance_summary(session)
    balances = _parse_balance_fields(
        payload,
        shop=shop,
        defaults={
            "cash": summary.get("expected_cash"),
            "mpesa": summary.get("expected_mpesa"),
            "card": summary.get("expected_card"),
            "till": summary.get("expected_till"),
            "credit": summary.get("expected_credit"),
        },
    )
    session.closing_cash = balances["cash"]
    session.closing_mpesa = balances["mpesa"]
    session.closing_card = balances["card"]
    session.closing_till = balances["till"]
    session.closing_credit = balances["credit"]
    session.closed_by = authorising
    session.closed_at = timezone.now()
    session.save(
        update_fields=[
            "closing_cash",
            "closing_mpesa",
            "closing_card",
            "closing_till",
            "closing_credit",
            "closed_by",
            "closed_at",
        ]
    )
    return {
        "session": session,
        "action": "close",
        "authorised_by": authorising.user.get_full_name()
        or authorising.user.username,
        "message": f"{shop.name} closed successfully.",
    }


@transaction.atomic
def update_shop_day_balances(*, session, payload: dict):
    """Correct a day session's recorded opening / closing balances or one
    of its expenses.

    Used by the Cashiers report "Edit session" action — the posted
    ``edit_scope`` picks which part the form covers (``opening``,
    ``closing`` or ``expense``; a missing scope is the legacy combined
    balances form). Till channels follow the shop's active POS methods
    (same rules as open/close): a channel that is off is not editable and
    keeps its stored value, including a NULL closing count. Every other
    report figure is recalculated from the day's records.
    """
    from .models import ShopDaySession

    locked = (
        ShopDaySession.objects.select_for_update().filter(pk=session.pk).first()
    )
    if locked is None:
        raise ValidationError("Day session not found.")

    scope = (payload.get("edit_scope") or "").strip().lower()
    if scope == "expense":
        _update_session_expense(locked, payload)
        return locked
    if scope == "drawing":
        _update_session_drawing(locked, payload)
        return locked
    if scope not in ("", "opening", "closing"):
        raise ValidationError(
            "Pick what to edit — opening, closing, an expense, or a drawing."
        )

    channels = shop_day_balance_channels(shop=locked.shop)
    update_fields = []
    if scope in ("", "opening"):
        opening = _parse_balance_fields(
            {
                "cash_amount": payload.get("opening_cash"),
                "mpesa_amount": payload.get("opening_mpesa"),
                "card_amount": payload.get("opening_card"),
                "till_amount": payload.get("opening_till"),
            },
            shop=locked.shop,
        )
        for key in ("cash", "mpesa", "card", "till"):
            if not channels[key]:
                continue
            setattr(locked, f"opening_{key}", opening[key])
            update_fields.append(f"opening_{key}")

    # The scoped "closing" editor is always usable (an open day can record a
    # provisional count); the legacy combined form still skips closing while
    # the day is open.
    if scope == "closing" or (scope == "" and not locked.is_open):
        closing = _parse_balance_fields(
            {
                "cash_amount": payload.get("closing_cash"),
                "mpesa_amount": payload.get("closing_mpesa"),
                "card_amount": payload.get("closing_card"),
                "till_amount": payload.get("closing_till"),
            },
            shop=locked.shop,
        )
        for key in ("cash", "mpesa", "card", "till"):
            if not channels[key]:
                continue
            setattr(locked, f"closing_{key}", closing[key])
            update_fields.append(f"closing_{key}")

    locked.save(update_fields=update_fields)
    return locked


def open_shop_day_till_edit(*, session, actor):
    """Flag a day session's till as open for editing.

    The Cashiers report "Open till" action — while flagged, the session
    page unlocks receipt management (confirm / cancel / reopen) on top of
    the usual balance corrections, and the shop's staff are notified. The
    day session itself is untouched: ``closed_at``/``opened_by`` stay as
    recorded, so activity windows and the open-day floor rules do not
    change. ``edit_open_count`` keeps a running audit of how many times
    the till has been opened this way.
    """
    from .models import ShopDaySession

    locked = (
        ShopDaySession.objects.select_for_update().filter(pk=session.pk).first()
    )
    if locked is None:
        raise ValidationError("Day session not found.")
    if locked.edit_opened_at is not None:
        raise ValidationError("That till is already open for editing.")
    locked.edit_opened_at = timezone.now()
    locked.edit_opened_by = actor
    locked.edit_open_count = (locked.edit_open_count or 0) + 1
    locked.save(
        update_fields=["edit_opened_at", "edit_opened_by", "edit_open_count"]
    )
    session.edit_opened_at = locked.edit_opened_at
    session.edit_opened_by = locked.edit_opened_by
    session.edit_open_count = locked.edit_open_count
    return locked


def close_shop_day_till_edit(*, session, actor):
    """Clear a day session's open-for-editing flag (the "Close till" action)."""
    from .models import ShopDaySession

    locked = (
        ShopDaySession.objects.select_for_update().filter(pk=session.pk).first()
    )
    if locked is None:
        raise ValidationError("Day session not found.")
    if locked.edit_opened_at is None:
        raise ValidationError("That till is not open for editing.")
    locked.edit_opened_at = None
    locked.edit_opened_by = None
    locked.save(update_fields=["edit_opened_at", "edit_opened_by"])
    session.edit_opened_at = None
    session.edit_opened_by = None
    return locked


def _locked_session_expense(session, payload: dict, *, drawings: bool):
    """Fetch the expense/drawing the posted edit form targets.

    The row must belong to the session's shop and sit inside the
    session's [opened, closed) window; ``drawings`` switches between
    owner-drawing rows and regular expenses so each editor can only
    reach its own kind.
    """
    try:
        expense_id = int(payload.get("expense_id") or "")
    except (TypeError, ValueError):
        expense_id = 0
    qs = Expense.objects.select_for_update().filter(
        pk=expense_id, shop_id=session.shop_id
    )
    if drawings:
        qs = qs.filter(category=ExpenseCategory.OWNER_DRAWINGS)
    else:
        qs = qs.exclude(category=ExpenseCategory.OWNER_DRAWINGS)
    expense = qs.first()
    label = "Drawing" if drawings else "Expense"
    if expense is None:
        raise ValidationError(f"{label} not found for this shop.")
    opened = session_activity_start(session)
    closed = _session_window_end(session)
    if not (opened <= expense.created_at < closed):
        raise ValidationError(
            f"That {label.lower()} is outside this session."
        )
    return expense


def _update_session_expense(session, payload: dict):
    """Correct one expense recorded inside a day session's window.

    Payment status is re-stamped from the corrected amounts; the paid
    part stays as till cash (``cash_amount``) like the register form
    assumes.
    """
    expense = _locked_session_expense(session, payload, drawings=False)

    name = (payload.get("expense_name") or "").strip().upper()
    if not name:
        raise ValidationError("Expense name is required.")
    if len(name) > 200:
        raise ValidationError("Expense name is too long.")
    category = (payload.get("expense_category") or "").strip().lower()
    valid_categories = {choice.value for choice in ExpenseCategory}
    if (
        category not in valid_categories
        or category == ExpenseCategory.OWNER_DRAWINGS
    ):
        raise ValidationError("Choose a valid expense category.")
    amount_text = (payload.get("expense_amount") or "").strip()
    if not amount_text:
        raise ValidationError("Enter the expense amount.")
    amount = _money(amount_text)
    paid_text = (payload.get("expense_paid") or "").strip()
    if not paid_text:
        raise ValidationError("Enter the amount paid.")
    amount_paid = _money(paid_text)
    if amount <= 0:
        raise ValidationError("Expense amount must be greater than zero.")
    if amount_paid < 0 or amount_paid > amount:
        raise ValidationError(
            "Amount paid must be between zero and the expense amount."
        )

    if amount_paid >= amount:
        status = ExpensePaymentStatus.PAID
    elif amount_paid > 0:
        status = ExpensePaymentStatus.PARTIAL
    else:
        status = ExpensePaymentStatus.UNPAID

    expense.name = name
    expense.category = category
    expense.amount = amount
    expense.amount_paid = amount_paid
    expense.cash_amount = amount_paid
    expense.payment_status = status
    expense.edit_count = (expense.edit_count or 0) + 1
    expense.save(
        update_fields=[
            "name",
            "category",
            "amount",
            "amount_paid",
            "cash_amount",
            "payment_status",
            "edit_count",
        ]
    )
    return expense


def _update_session_drawing(session, payload: dict):
    """Correct the channel amounts of one owner drawing in the session.

    Drawings are always fully paid, so ``amount``/``amount_paid`` become
    the channel sum and the stamped ``OWNER DRAWING · <drawer> · <split>``
    name is rebuilt to match (a custom-stamped name is left untouched).
    Only drawings inside the session window are reachable — the editor
    lists the same rows the day report shows.
    """
    drawing = _locked_session_expense(session, payload, drawings=True)

    channels = shop_day_balance_channels(shop=session.shop)
    zero = Decimal("0.00")

    def _optional_amount(raw, *, label: str) -> Decimal:
        text = "" if raw is None else str(raw).strip()
        if text == "":
            return zero
        try:
            return _money(text)
        except ValidationError as exc:
            raise ValidationError(f"Enter a valid {label} amount.") from exc

    cash_amount = (
        _optional_amount(payload.get("drawing_cash"), label="cash")
        if channels["cash"]
        else zero
    )
    mpesa_amount = (
        _optional_amount(payload.get("drawing_mpesa"), label="M-Pesa")
        if channels["mpesa"]
        else zero
    )
    card_amount = (
        _optional_amount(payload.get("drawing_card"), label="card")
        if channels.get("card")
        else zero
    )
    till_amount = (
        _optional_amount(payload.get("drawing_till"), label="M-Pesa Till")
        if channels.get("till")
        else zero
    )
    if cash_amount < 0 or mpesa_amount < 0 or card_amount < 0 or till_amount < 0:
        raise ValidationError("Drawing amounts cannot be negative.")
    amount = cash_amount + mpesa_amount + card_amount + till_amount
    if amount <= 0:
        raise ValidationError("Enter a drawing amount.")

    name = drawing.name or ""
    parts = [part.strip() for part in name.split("·")]
    if len(parts) >= 2 and parts[0].upper() == "OWNER DRAWING":
        stamped = [f"OWNER DRAWING · {parts[1]}"]
        if cash_amount > 0:
            stamped.append(f"CASH {cash_amount.quantize(Decimal('1'))}")
        if mpesa_amount > 0:
            stamped.append(f"MPESA {mpesa_amount.quantize(Decimal('1'))}")
        if card_amount > 0:
            stamped.append(f"CARD {card_amount.quantize(Decimal('1'))}")
        if till_amount > 0:
            stamped.append(f"TILL {till_amount.quantize(Decimal('1'))}")
        name = " · ".join(stamped).upper()

    drawing.name = name
    drawing.amount = amount
    drawing.amount_paid = amount
    drawing.cash_amount = cash_amount
    drawing.mpesa_amount = mpesa_amount
    drawing.card_amount = card_amount
    drawing.till_amount = till_amount
    drawing.edit_count = (drawing.edit_count or 0) + 1
    drawing.save(
        update_fields=[
            "name",
            "amount",
            "amount_paid",
            "cash_amount",
            "mpesa_amount",
            "card_amount",
            "till_amount",
            "edit_count",
        ]
    )
    return drawing


# ---------------------------------------------------------------------------
# Shop expenses (outside purchases / operating costs)
# ---------------------------------------------------------------------------

_EXPENSE_VALID_DIALS = {country["dial"] for country in COUNTRY_DIAL_CODES}
_EXPENSE_ISO_BY_DIAL = {country["dial"]: country["iso"] for country in COUNTRY_DIAL_CODES}


def _expense_phone_digits(phone: str) -> str:
    return re.sub(r"\D+", "", phone or "")


def _expense_normalize_national_phone(phone: str, dial: str = "") -> str:
    digits = _expense_phone_digits(phone)
    cc = _expense_phone_digits(dial)
    if cc and digits.startswith(cc) and len(digits) > len(cc):
        digits = digits[len(cc) :]
    digits = digits.lstrip("0")
    return digits[:9]


def search_expense_suppliers(
    *,
    query: str,
    by: str = "name",
    dial: str = "",
    limit: int = 8,
    match: str = "contains",
):
    query = (query or "").strip().upper()
    by = (by or "name").strip().lower()
    match_mode = (match or "contains").strip().lower()

    qs = ExpenseSupplier.objects.all()
    if by == "phone":
        digits = _expense_normalize_national_phone(query, dial)
        last4_mode = match_mode in ("last4", "endswith", "suffix")
        min_digits = 1 if last4_mode else 3
        if len(digits) < min_digits:
            return []
        if last4_mode:
            digits = digits[-4:]
        dial = (dial or "").strip()
        if dial:
            qs = qs.filter(phone_country_code=dial)
        matches = []
        for supplier in qs.order_by("name", "phone_number")[:120]:
            phone_digits = _expense_phone_digits(supplier.phone_number)
            if last4_mode:
                if phone_digits.endswith(digits):
                    matches.append(supplier)
            elif digits in phone_digits:
                matches.append(supplier)
            if len(matches) >= limit:
                break
        return matches

    if len(query) < 2:
        return []
    return list(
        qs.filter(name__icontains=query).order_by("name", "phone_number")[:limit]
    )


def upsert_expense_supplier(
    *,
    name: str,
    dial: str,
    phone: str,
    iso: str = "",
    supplier_id=None,
):
    name = (name or "").strip().upper()
    dial = (dial or "").strip()
    phone = _expense_normalize_national_phone(phone, dial)
    iso = ((iso or "").strip().upper() or _EXPENSE_ISO_BY_DIAL.get(dial, "KE"))[:2]
    if not name or not dial or not phone:
        return None

    try:
        supplier_pk = int(supplier_id) if supplier_id not in (None, "") else None
    except (TypeError, ValueError):
        supplier_pk = None

    if supplier_pk:
        supplier = ExpenseSupplier.objects.filter(pk=supplier_pk).first()
        if supplier is not None:
            conflict = (
                ExpenseSupplier.objects.filter(
                    phone_country_code=dial, phone_number=phone
                )
                .exclude(pk=supplier.pk)
                .first()
            )
            if conflict is not None:
                conflict.name = name
                conflict.phone_country_iso = iso or "KE"
                conflict.save(update_fields=["name", "phone_country_iso", "updated_at"])
                return conflict
            supplier.name = name
            supplier.phone_country_code = dial
            supplier.phone_number = phone
            supplier.phone_country_iso = iso or "KE"
            supplier.save(
                update_fields=[
                    "name",
                    "phone_country_code",
                    "phone_number",
                    "phone_country_iso",
                    "updated_at",
                ]
            )
            return supplier

    supplier, _created = ExpenseSupplier.objects.update_or_create(
        phone_country_code=dial,
        phone_number=phone,
        defaults={
            "name": name,
            "phone_country_iso": iso or "KE",
        },
    )
    return supplier


def _payload_values(payload, key):
    if hasattr(payload, "getlist"):
        values = list(payload.getlist(key))
        if values:
            return values
    value = payload.get(key) if hasattr(payload, "get") else None
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _parse_expense_lines(payload) -> list[dict]:
    categories = _payload_values(payload, "category")
    names = _payload_values(payload, "name")
    amounts = _payload_values(payload, "amount")
    count = max(len(categories), len(names), len(amounts))
    if count == 0:
        raise ValidationError("Add at least one expense.")
    valid_categories = {choice.value for choice in ExpenseCategory}
    label_categories = {}
    for choice in ExpenseCategory:
        label_categories[choice.label.lower()] = choice.value
        label_categories[re.sub(r"[\s\-]+", "_", choice.label.lower())] = (
            choice.value
        )
    lines = []
    for index in range(count):
        category = (
            categories[index] if index < len(categories) else ""
        )
        name = names[index] if index < len(names) else ""
        amount_raw = amounts[index] if index < len(amounts) else ""
        raw_category = str(category or "").strip()
        slug = re.sub(r"[\s\-]+", "_", raw_category).lower()
        if slug in valid_categories:
            category = slug
        elif slug in label_categories:
            category = label_categories[slug]
        else:
            category = re.sub(r"\s+", " ", raw_category).upper()
        name = str(name or "").strip().upper()
        label = f"Expense {index + 1}"
        if not category or not re.search(r"[a-z0-9]", category, re.I):
            raise ValidationError(f"{label}: choose a category.")
        if category == ExpenseCategory.OWNER_DRAWINGS:
            raise ValidationError(
                f"{label}: owner drawings are recorded on the Day page."
            )
        if len(category) > 32:
            raise ValidationError(
                f"{label}: category is too long (32 characters max)."
            )
        if not name:
            raise ValidationError(f"{label}: name is required.")
        if len(name) > 200:
            raise ValidationError(f"{label}: name is too long.")
        try:
            amount = _money(amount_raw)
        except ValidationError:
            raise ValidationError(f"{label}: enter a valid amount.")
        if amount <= 0:
            raise ValidationError(f"{label}: amount must be greater than zero.")
        lines.append({"category": category, "name": name, "amount": amount})
    return lines


def register_shop_expense(*, shop: Shop, profile, payload: dict) -> dict:
    """Validate expense payload, upsert expense supplier, and save expense line(s)."""
    from employees.services import verify_active_employee_code

    if shop.is_suspended:
        raise ValidationError(f"Shop “{shop.name}” is suspended.")

    login_code = (payload.get("login_code") or "").strip()
    authorising = verify_active_employee_code(login_code)
    if authorising is None:
        raise ValidationError("Enter a valid active staff 6-digit ID.")

    from employees.module_permissions import ensure_employee_may

    ensure_employee_may(
        authorising,
        "my-shop",
        "register_expense",
        message="You do not have permission to register expenses.",
    )

    lines = _parse_expense_lines(payload)

    payment_status = (payload.get("payment_status") or "").strip().lower()
    if payment_status not in {choice.value for choice in ExpensePaymentStatus}:
        raise ValidationError("Choose a payment status (unpaid, paid, or partial).")

    dial = (payload.get("supplier_phone_country_code") or "+254").strip()
    phone = _expense_normalize_national_phone(
        payload.get("supplier_phone_number") or "", dial
    )
    supplier_name = (payload.get("supplier_name") or "").strip().upper()
    supplier_iso = (payload.get("supplier_phone_country_iso") or "").strip().upper()
    supplier_id = payload.get("supplier_id") or ""

    if dial not in _EXPENSE_VALID_DIALS:
        raise ValidationError("Select a valid supplier country code.")
    if not supplier_name:
        raise ValidationError("Supplier name is required.")
    if not phone or len(phone) != 9 or not phone.isdigit():
        raise ValidationError("Enter a valid 9-digit supplier phone number.")

    with transaction.atomic():
        supplier = upsert_expense_supplier(
            name=supplier_name,
            dial=dial,
            phone=phone,
            iso=supplier_iso,
            supplier_id=supplier_id,
        )
        expenses = [
            Expense.objects.create(
                shop=shop,
                category=line["category"],
                name=line["name"],
                amount=line["amount"],
                amount_paid=(
                    line["amount"]
                    if payment_status == ExpensePaymentStatus.PAID
                    else _money(0)
                ),
                cash_amount=(
                    line["amount"]
                    if payment_status == ExpensePaymentStatus.PAID
                    else _money(0)
                ),
                mpesa_amount=_money(0),
                payment_status=payment_status,
                supplier=supplier,
                supplier_name=supplier_name,
                supplier_phone_country_code=dial,
                supplier_phone_number=phone,
                created_by=authorising,
            )
            for line in lines
        ]

    expense = expenses[0]
    if len(expenses) == 1:
        message = f"Expense “{expense.name}” recorded for {shop.name}."
    else:
        message = f"Recorded {len(expenses)} expenses for {shop.name}."
    try:
        from communications.automations import maybe_send_expense_supplier_notice

        maybe_send_expense_supplier_notice(
            expense=expense, expenses=expenses, shop=shop
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Expense WhatsApp share failed")
    return {
        "expense": expense,
        "expenses": expenses,
        "authorised_by": authorising.user.get_full_name()
        or authorising.user.username,
        "message": message,
    }


# Payment methods a customer prepayment can arrive on — one till channel each.
PREPAYMENT_PAYMENT_METHODS = (
    (ShopPaymentMethod.CASH, "cash_amount"),
    (ShopPaymentMethod.MPESA, "mpesa_amount"),
    (ShopPaymentMethod.CARD, "card_amount"),
    (ShopPaymentMethod.TILL, "till_amount"),
)


def prepayment_payment_options(*, shop: Shop | None = None, pos=None) -> list:
    """(method, label) pairs the register-prepayment form may offer.

    Mirrors the shop's active till channels — a disabled channel can't take
    prepayment money (cash stays as fallback when every channel is off).
    """
    channels = shop_day_balance_channels(shop=shop, pos=pos)
    labels = dict(ShopPaymentMethod.choices)
    options = [
        (method, labels.get(method, method))
        for method, _field in PREPAYMENT_PAYMENT_METHODS
        if channels.get(_field.removesuffix("_amount"))
    ]
    return options or [(ShopPaymentMethod.CASH, labels[ShopPaymentMethod.CASH])]


@transaction.atomic
def register_customer_prepayment(*, shop: Shop, profile, payload: dict) -> dict:
    """Validate the popup payload and save one customer prepayment.

    The signed-in profile records it directly; a posted ``login_code`` (staff
    6-digit ID) overrides the actor for shared-floor / portal sessions.
    """
    from employees.services import verify_active_employee_code

    from .models import CustomerPrepayment

    if shop.is_suspended:
        raise ValidationError(f"Shop “{shop.name}” is suspended.")

    login_code = (payload.get("login_code") or "").strip()
    authorising = None
    if login_code:
        authorising = verify_active_employee_code(login_code)
        if authorising is None:
            raise ValidationError("Enter a valid active staff 6-digit ID.")
    elif profile is not None:
        authorising = profile
    if authorising is None:
        raise ValidationError("Enter a valid active staff 6-digit ID.")

    from employees.module_permissions import ensure_employee_may

    ensure_employee_may(
        authorising,
        "my-shop",
        "prepayments",
        message="You do not have permission to register customer prepayments.",
    )

    customer_name = (payload.get("customer_name") or "").strip().upper()
    if not customer_name:
        raise ValidationError("Customer name is required.")
    customer_name = customer_name[:200]

    customer_phone_raw = (payload.get("customer_phone") or "").strip()
    phone_digits = re.sub(r"\D+", "", customer_phone_raw)
    if len(phone_digits) < 7:
        raise ValidationError("Enter a valid customer phone number.")
    customer_phone = format_kenya_phone(customer_phone_raw)

    purpose = (payload.get("purpose") or "").strip()
    if not purpose:
        raise ValidationError("Enter the prepayment purpose.")
    if len(purpose) > 255:
        purpose = purpose[:255]

    try:
        amount = _money(payload.get("amount"))
    except ValidationError as exc:
        raise ValidationError("Enter a valid prepayment amount.") from exc
    if amount <= 0:
        raise ValidationError("Prepayment amount must be greater than zero.")

    allowed = {method for method, _label in prepayment_payment_options(shop=shop)}
    method = (payload.get("payment_method") or "").strip().lower()
    if method not in allowed:
        raise ValidationError("Choose how the customer paid.")
    channel_field = dict(PREPAYMENT_PAYMENT_METHODS)[method]

    amounts = {
        "cash_amount": 0,
        "mpesa_amount": 0,
        "card_amount": 0,
        "till_amount": 0,
    }
    amounts[channel_field] = amount

    client = None
    try:
        client = upsert_client(
            full_name=customer_name,
            phone=customer_phone,
            profile=authorising,
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception(
            "Prepayment client upsert failed"
        )

    prepayment = CustomerPrepayment.objects.create(
        shop=shop,
        client=client,
        customer_name=customer_name,
        customer_phone=customer_phone,
        purpose=purpose,
        amount=amount,
        payment_method=method,
        **amounts,
        created_by=authorising,
    )

    return {
        "prepayment": prepayment,
        "doc_code": prepayment_doc_code(prepayment),
        "authorised_by": authorising.user.get_full_name()
        or authorising.user.username,
        "message": (
            f"Prepayment of KSh {_money_ksh(amount)} recorded for "
            f"{customer_name} ({shop.name}) — {prepayment_doc_code(prepayment)}."
        ),
    }


def _money_ksh(amount) -> str:
    value = Decimal(amount or 0)
    if value == value.quantize(Decimal("1")):
        return f"{value.quantize(Decimal('1')):,}"
    return f"{value.quantize(Decimal('0.01')):,}"


@transaction.atomic
def register_owner_drawing(*, shop: Shop, profile, payload: dict) -> dict:
    """Record an owner drawing against the open shop day (equity, not opex).

    Cash and/or M-Pesa amounts can be drawn from the counter. Requires two
    distinct active employee 6-digit codes:
    - login_code: employee releasing funds from the counter
    - drawer_login_code: person taking the drawing
    """
    from employees.services import verify_active_employee_code

    from .models import Expense, ShopDaySession

    if shop.is_suspended:
        raise ValidationError(f"Shop “{shop.name}” is suspended.")

    open_session = (
        ShopDaySession.objects.select_for_update()
        .filter(shop=shop, closed_at__isnull=True)
        .first()
    )
    if open_session is None:
        raise ValidationError("Open the shop day before recording a drawing.")

    login_code = (payload.get("login_code") or "").strip()
    drawer_login_code = (payload.get("drawer_login_code") or "").strip()
    authorising = verify_active_employee_code(login_code)
    if authorising is None:
        raise ValidationError("Enter a valid active employee code.")

    drawer = verify_active_employee_code(drawer_login_code)
    if drawer is None:
        raise ValidationError(
            "Enter a valid active person drawing code."
        )

    if authorising.pk == drawer.pk:
        raise ValidationError(
            "Employee code and person drawing code must be different."
        )

    from employees.module_permissions import ensure_employee_may

    ensure_employee_may(
        authorising,
        "my-shop",
        "register_expense",
        message="You do not have permission to record owner drawings.",
    )

    staff_name = (
        authorising.user.get_full_name() or authorising.user.username
    ).strip()
    drawer_name = (drawer.user.get_full_name() or drawer.user.username).strip()

    channels = shop_day_balance_channels(shop=shop)
    zero = Decimal("0.00")

    def _optional_amount(raw, *, label: str) -> Decimal:
        text = "" if raw is None else str(raw).strip()
        if text == "":
            return zero
        try:
            return _money(text)
        except ValidationError as exc:
            raise ValidationError(f"Enter a valid {label} amount.") from exc

    cash_amount = (
        _optional_amount(payload.get("cash_amount"), label="cash")
        if channels["cash"]
        else zero
    )
    mpesa_amount = (
        _optional_amount(payload.get("mpesa_amount"), label="M-Pesa")
        if channels["mpesa"]
        else zero
    )
    card_amount = (
        _optional_amount(payload.get("card_amount"), label="card")
        if channels.get("card")
        else zero
    )
    till_amount = (
        _optional_amount(payload.get("till_amount"), label="M-Pesa Till")
        if channels.get("till")
        else zero
    )

    # Backward-compatible single "amount" field → first enabled till channel.
    legacy_raw = payload.get("amount")
    if (
        cash_amount == zero
        and mpesa_amount == zero
        and card_amount == zero
        and till_amount == zero
        and legacy_raw is not None
        and str(legacy_raw).strip() != ""
    ):
        try:
            legacy_amount = _money(legacy_raw)
        except ValidationError as exc:
            raise ValidationError("Enter a valid drawing amount.") from exc
        if channels["cash"]:
            cash_amount = legacy_amount
        elif channels["mpesa"]:
            mpesa_amount = legacy_amount
        elif channels.get("card"):
            card_amount = legacy_amount
        elif channels.get("till"):
            till_amount = legacy_amount
        else:
            cash_amount = legacy_amount

    if cash_amount < 0 or mpesa_amount < 0 or card_amount < 0 or till_amount < 0:
        raise ValidationError("Drawing amounts cannot be negative.")
    amount = cash_amount + mpesa_amount + card_amount + till_amount
    if amount <= 0:
        enabled_labels = [
            label
            for key, label in (
                ("cash", "cash"),
                ("mpesa", "M-Pesa"),
                ("card", "card"),
                ("till", "M-Pesa Till"),
            )
            if channels.get(key)
        ]
        raise ValidationError(
            f"Enter a {' and/or '.join(enabled_labels)} amount to draw."
            if enabled_labels
            else "Enter a drawing amount."
        )

    name = (payload.get("name") or payload.get("note") or "").strip().upper()
    parts = [f"OWNER DRAWING · {drawer_name}"]
    if cash_amount > 0:
        parts.append(f"CASH {cash_amount.quantize(Decimal('1'))}")
    if mpesa_amount > 0:
        parts.append(f"MPESA {mpesa_amount.quantize(Decimal('1'))}")
    if card_amount > 0:
        parts.append(f"CARD {card_amount.quantize(Decimal('1'))}")
    if till_amount > 0:
        parts.append(f"TILL {till_amount.quantize(Decimal('1'))}")
    if not name or name == "OWNER DRAWING":
        name = " · ".join(parts).upper()
    if len(name) > 200:
        raise ValidationError("Drawing note is too long.")

    expense = Expense.objects.create(
        shop=shop,
        category=ExpenseCategory.OWNER_DRAWINGS,
        name=name,
        amount=amount,
        amount_paid=amount,
        cash_amount=cash_amount,
        mpesa_amount=mpesa_amount,
        card_amount=card_amount,
        till_amount=till_amount,
        payment_status=ExpensePaymentStatus.PAID,
        supplier=None,
        supplier_name="",
        supplier_phone_country_code="",
        supplier_phone_number="",
        created_by=authorising,
    )
    amount_label = amount.quantize(Decimal("1"))
    breakdown = []
    if cash_amount > 0:
        breakdown.append(f"cash KSh {cash_amount.quantize(Decimal('1'))}")
    if mpesa_amount > 0:
        breakdown.append(f"M-Pesa KSh {mpesa_amount.quantize(Decimal('1'))}")
    if card_amount > 0:
        breakdown.append(f"card KSh {card_amount.quantize(Decimal('1'))}")
    if till_amount > 0:
        breakdown.append(f"M-Pesa Till KSh {till_amount.quantize(Decimal('1'))}")
    breakdown_label = " + ".join(breakdown) if breakdown else f"KSh {amount_label}"
    return {
        "expense": expense,
        "session": open_session,
        "authorised_by": staff_name,
        "drawn_by": drawer_name,
        "cash_amount": cash_amount,
        "mpesa_amount": mpesa_amount,
        "card_amount": card_amount,
        "till_amount": till_amount,
        "message": (
            f"Owner drawing of {breakdown_label} recorded for {shop.name} "
            f"(released by {staff_name}, taken by {drawer_name})."
        ),
    }


def _parse_iso_date(value, *, field_label: str):
    from datetime import datetime

    raw = (value or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValidationError(f"Enter a valid {field_label} (YYYY-MM-DD).") from exc


def _shop_receipt_date_bounds(
    *,
    filter_mode: str,
    day: str = "",
    date_from: str = "",
    date_to: str = "",
    month: str = "",
    year: str = "",
):
    """Resolve inclusive local-date bounds for receipt filters."""
    from calendar import monthrange
    from datetime import date, datetime

    mode = (filter_mode or "day").strip().lower()
    today = timezone.localdate()

    if mode == "day":
        target = _parse_iso_date(day, field_label="date") or today
        return target, target

    if mode == "period":
        start = _parse_iso_date(date_from, field_label="from date")
        end = _parse_iso_date(date_to, field_label="to date")
        if start is None and end is None:
            return today, today
        if start is None:
            start = end
        if end is None:
            end = start
        if start > end:
            raise ValidationError("From date must be on or before to date.")
        return start, end

    if mode == "month":
        raw = (month or "").strip()
        if not raw:
            raw = today.strftime("%Y-%m")
        try:
            year_n, month_n = [int(part) for part in raw.split("-", 1)]
            if month_n < 1 or month_n > 12:
                raise ValueError
        except ValueError as exc:
            raise ValidationError("Enter a valid month (YYYY-MM).") from exc
        start = date(year_n, month_n, 1)
        end = date(year_n, month_n, monthrange(year_n, month_n)[1])
        return start, end

    if mode == "year":
        raw = (year or "").strip()
        if not raw:
            year_n = today.year
        else:
            try:
                year_n = int(raw)
            except ValueError as exc:
                raise ValidationError("Enter a valid year.") from exc
        if year_n < 2000 or year_n > today.year + 1:
            raise ValidationError("Enter a valid year.")
        return date(year_n, 1, 1), date(year_n, 12, 31)

    raise ValidationError("Choose day, period, month, or year.")


def _receipt_sold_as_payload(receipt) -> dict:
    """Shop vs delivery for customer sales/credits; blank for other receipt kinds."""
    kind = getattr(receipt, "kind", None)
    if kind not in {ShopReceiptKind.SALE, ShopReceiptKind.CREDIT}:
        return {"sold_as": "", "sold_as_label": "—"}
    if hasattr(receipt, "has_customer_delivery"):
        is_delivery = bool(getattr(receipt, "has_customer_delivery"))
    else:
        try:
            is_delivery = getattr(receipt, "delivery", None) is not None
        except ShopDelivery.DoesNotExist:
            is_delivery = False
    if is_delivery:
        return {"sold_as": "delivery", "sold_as_label": "Delivery"}
    return {"sold_as": "shop", "sold_as_label": "Shop"}


def _receipt_list_item(receipt, *, settings_row=None) -> dict:
    created = timezone.localtime(receipt.created_at)
    confirmed_payment = getattr(receipt, "confirmed_payment_at", None)
    confirmed_local = (
        timezone.localtime(confirmed_payment) if confirmed_payment else None
    )
    cashier = employee_display_name(
        receipt.created_by if receipt.created_by_id else None
    )
    return {
        "id": receipt.pk,
        "source": "pos",
        "receipt_number": receipt.receipt_number,
        "tally_code": receipt_tally_code(receipt, settings_row=settings_row),
        "kind": receipt.kind,
        "kind_label": receipt.get_kind_display(),
        "status": receipt.status,
        "status_label": receipt.get_status_display(),
        "payment_method": receipt.payment_method,
        "payment_label": receipt.get_payment_method_display(),
        "mpesa_receipt_number": receipt.mpesa_receipt_number or "",
        "client_name": receipt.client_name or "",
        "client_phone": receipt.client_phone or "",
        "shop_name": receipt.shop.name if getattr(receipt, "shop", None) else "",
        "total": str(receipt.total),
        "created_at": created.isoformat(),
        "created_at_local": created.strftime("%Y-%m-%dT%H:%M"),
        "created_label": created.strftime("%d %b %Y · %H:%M"),
        "confirmed_payment_at": (
            confirmed_local.isoformat() if confirmed_local else ""
        ),
        "confirmed_payment_at_local": (
            confirmed_local.strftime("%Y-%m-%dT%H:%M") if confirmed_local else ""
        ),
        "confirmed_payment_label": (
            confirmed_local.strftime("%d %b %Y · %H:%M") if confirmed_local else ""
        ),
        "cashier": cashier,
        **_receipt_sold_as_payload(receipt),
        "can_return": (
            receipt.kind
            in {
                ShopReceiptKind.SALE,
                ShopReceiptKind.CREDIT,
                ShopReceiptKind.TRADE_OUT,
                ShopReceiptKind.GIFT,
            }
            and receipt.status != ShopReceiptStatus.CANCELLED
        ),
        "can_confirm": _receipt_can_confirm(receipt),
        "can_cancel": (
            receipt.kind == ShopReceiptKind.SALE
            and receipt.status
            in {
                ShopReceiptStatus.ACTIVE,
                ShopReceiptStatus.CONFIRMED,
                ShopReceiptStatus.PARTIAL_RETURN,
            }
        ),
        "can_set_pending": (
            receipt.kind == ShopReceiptKind.SALE
            and receipt.status
            in {ShopReceiptStatus.CONFIRMED, ShopReceiptStatus.CANCELLED}
        ),
        "can_edit_status": _receipt_can_edit_confirm_status(receipt),
        **_credit_confirm_payload(receipt),
    }


def _stock_receipt_list_item(movement) -> dict:
    from items.models import StockPaymentStatus

    created = timezone.localtime(movement.created_at)
    lines = list(movement.lines.all())
    first = lines[0] if lines else None
    supplier_name = (getattr(first, "supplier_name", None) or "").strip()
    dial = (getattr(first, "supplier_phone_country_code", None) or "").strip()
    phone = (getattr(first, "supplier_phone_number", None) or "").strip()
    supplier_phone = f"{dial} {phone}".strip()
    total = Decimal("0.00")
    for line in lines:
        qty = _qty(line.quantity)
        unit = Decimal(line.buying_price or 0)
        total += (unit * qty).quantize(Decimal("0.01"))
    cashier = employee_display_name(
        movement.created_by if movement.created_by_id else None
    )
    pay_status = (
        getattr(first, "payment_status", None) or movement.payment_status or ""
    ).strip()
    status_label = dict(StockPaymentStatus.choices).get(
        pay_status,
        pay_status.replace("_", " ").title() if pay_status else "Recorded",
    )
    return {
        "id": movement.pk,
        "source": "stock",
        "receipt_number": format_simple_doc_number(
            DOC_NUMBER_PREFIX["stock_in"], movement.pk
        ),
        "kind": "stock",
        "kind_label": "Stock purchase",
        "status": pay_status or "recorded",
        "status_label": status_label,
        "payment_method": "",
        "payment_label": status_label,
        "client_name": supplier_name,
        "client_phone": supplier_phone,
        "total": str(total),
        "created_at": created.isoformat(),
        "created_label": created.strftime("%d %b %Y · %H:%M"),
        "cashier": cashier,
        "sold_as": "",
        "sold_as_label": "—",
        "can_return": False,
    }


def _expense_receipt_list_item(expense) -> dict:
    created = timezone.localtime(expense.created_at)
    dial = (expense.supplier_phone_country_code or "").strip()
    phone = (expense.supplier_phone_number or "").strip()
    supplier_phone = f"{dial} {phone}".strip()
    cashier = employee_display_name(
        expense.created_by if expense.created_by_id else None
    )
    return {
        "id": expense.pk,
        "source": "expense",
        "receipt_number": format_simple_doc_number(
            DOC_NUMBER_PREFIX["expense"], expense.pk
        ),
        "kind": "expense",
        "kind_label": "Expense",
        "status": expense.payment_status,
        "status_label": expense.get_payment_status_display(),
        "payment_method": "",
        "payment_label": expense.get_payment_status_display(),
        "client_name": (expense.supplier_name or "").strip(),
        "client_phone": supplier_phone,
        "total": str(expense.amount),
        "created_at": created.isoformat(),
        "created_label": created.strftime("%d %b %Y · %H:%M"),
        "cashier": cashier,
        "sold_as": "",
        "sold_as_label": "—",
        "can_return": False,
    }


def _prepayment_receipt_list_item(prepayment) -> dict:
    created = timezone.localtime(prepayment.created_at)
    cashier = employee_display_name(
        prepayment.created_by if prepayment.created_by_id else None
    )
    purpose = (prepayment.purpose or "").strip()
    return {
        "id": prepayment.pk,
        "source": "prepayment",
        "receipt_number": prepayment_doc_code(prepayment),
        "tally_code": prepayment_doc_code(prepayment),
        "kind": "advancement",
        "kind_label": "Advancement",
        "status": "recorded",
        "status_label": "Recorded",
        "payment_method": prepayment.payment_method or "",
        "payment_label": (
            prepayment.get_payment_method_display()
            if prepayment.payment_method
            else "—"
        ),
        "mpesa_receipt_number": "",
        "client_name": (prepayment.customer_name or "").strip(),
        "client_phone": (prepayment.customer_phone or "").strip(),
        "shop_name": prepayment.shop.name if getattr(prepayment, "shop", None) else "",
        "purpose": purpose,
        "total": str(prepayment.amount),
        "created_at": created.isoformat(),
        "created_label": created.strftime("%d %b %Y · %H:%M"),
        "cashier": cashier,
        "sold_as": "",
        "sold_as_label": "—",
        "can_return": False,
        "can_confirm": False,
        "can_cancel": False,
        "can_set_pending": False,
    }


def _receipt_line_payload(line, *, sold_serials_by_item=None) -> dict:
    remaining = line.remaining_quantity
    remaining_serials = line.remaining_serial_numbers
    if sold_serials_by_item is not None and (line.serial_numbers or remaining_serials):
        allowed = sold_serials_by_item.get(line.item_id) or set()
        remaining_serials = [s for s in remaining_serials if s in allowed]
    return {
        "id": line.pk,
        "item_id": line.item_id,
        "item_name": line.item_name,
        "quantity": _qty_number(line.quantity),
        "returned_quantity": _qty_number(line.returned_quantity),
        "remaining_quantity": _qty_number(remaining),
        "unit_price": str(line.unit_price),
        "line_total": str(line.line_total),
        "remaining_total": str(
            (Decimal(line.unit_price or 0) * remaining).quantize(Decimal("0.01"))
        ),
        "serial_numbers": list(line.serial_numbers or []),
        "returned_serial_numbers": list(line.returned_serial_numbers or []),
        "remaining_serial_numbers": remaining_serials,
        "track_serial": bool(remaining_serials or line.serial_numbers),
    }


def _sold_serials_by_item_for_lines(lines) -> dict:
    """item_id → serials that exist and are sold (eligible to return)."""
    from items.models import ItemSerial

    item_ids = set()
    serials = set()
    for line in lines:
        if not line.item_id:
            continue
        for serial in line.remaining_serial_numbers:
            item_ids.add(line.item_id)
            serials.add(serial)
    if not item_ids or not serials:
        return {}
    rows = ItemSerial.objects.filter(
        item_id__in=item_ids,
        serial_number__in=serials,
        is_available=False,
    ).values_list("item_id", "serial_number")
    out = {}
    for item_id, serial in rows:
        out.setdefault(item_id, set()).add(serial)
    return out


def list_shop_receipts(
    *,
    shop: Shop,
    query: str = "",
    filter_mode: str = "day",
    day: str = "",
    date_from: str = "",
    date_to: str = "",
    month: str = "",
    year: str = "",
    kind: str = "all",
    limit: int = 200,
) -> dict:
    """List POS, stock-supplier, and expense-supplier receipts for a shop."""
    from datetime import datetime, time

    from django.db.models import Exists, OuterRef, Q

    from items.models import StockMovement, StockMovementType

    from .models import ShopReceipt

    start_date, end_date = _shop_receipt_date_bounds(
        filter_mode=filter_mode,
        day=day,
        date_from=date_from,
        date_to=date_to,
        month=month,
        year=year,
    )
    tz = timezone.get_current_timezone()
    start_dt = timezone.make_aware(datetime.combine(start_date, time.min), tz)
    end_dt = timezone.make_aware(datetime.combine(end_date, time.max), tz)

    try:
        limit_n = max(1, min(int(limit or 200), 500))
    except (TypeError, ValueError):
        limit_n = 200

    q = (query or "").strip()
    q_l = q.lower()
    kind_key = (kind or "all").strip().lower()
    if kind_key in ("", "all", "any"):
        kind_key = "all"
    elif kind_key in (
        "sales_credits",
        "sale_credit",
        "sales-and-credits",
        "sale_and_credit",
        "sales-credits",
    ):
        kind_key = "sales_credits"
    elif kind_key in ("sales", "sale"):
        kind_key = "sale"
    elif kind_key in ("credits", "credit"):
        kind_key = "credit"
    elif kind_key in ("quotations", "quotation", "quote"):
        kind_key = "quotation"
    elif kind_key in ("trade_out", "trade-out", "trades", "tradings", "trade"):
        kind_key = "trade_out"
    elif kind_key in ("trade_in", "trade-in"):
        kind_key = "trade_in"
    elif kind_key in ("gift", "gifts"):
        kind_key = "gift"
    elif kind_key in ("stock", "stock-suppliers", "stock_suppliers"):
        kind_key = "stock"
    elif kind_key in ("expense", "expenses", "expense-suppliers", "expense_suppliers"):
        kind_key = "expense"
    elif kind_key in (
        "advancement",
        "advancements",
        "advance",
        "advances",
        "prepayment",
        "prepayments",
        "deposit",
        "deposits",
    ):
        kind_key = "advancement"
    else:
        raise ValidationError("Unknown receipt type filter.")

    include_pos = kind_key in (
        "all",
        "sale",
        "credit",
        "quotation",
        "trade_out",
        "trade_in",
        "gift",
        "sales_credits",
    )
    include_stock = kind_key in ("all", "stock")
    include_expense = kind_key in ("all", "expense")
    include_advancement = kind_key in ("all", "advancement")

    merged = []
    total_count = 0
    pos_settings_row = get_effective_pos_settings(shop) if include_pos else None

    if include_pos:
        pos_qs = (
            ShopReceipt.objects.filter(
                shop=shop,
                created_at__gte=start_dt,
                created_at__lte=end_dt,
            )
            .select_related("created_by__user", "shop")
            .annotate(
                has_customer_delivery=Exists(
                    ShopDelivery.objects.filter(receipt_id=OuterRef("pk"))
                )
            )
            .order_by("-created_at", "-id")
        )
        if kind_key == "sales_credits":
            # Converted receipts keep both identities: a credit→sale shows
            # under credits too, a sale→credit under sales.
            pos_qs = pos_qs.filter(
                Q(kind__in=("sale", "credit"))
                | Q(converted_from_kind__in=("sale", "credit"))
                | Q(settled_from_credit=True)
            )
        elif kind_key in (
            "sale",
            "credit",
            "quotation",
            "trade_out",
            "trade_in",
            "gift",
        ):
            kind_match = Q(kind=kind_key) | Q(converted_from_kind=kind_key)
            if kind_key == "credit":
                kind_match |= Q(settled_from_credit=True)
            elif kind_key == "trade_out":
                kind_match |= Q(settled_from_trade=True)
            pos_qs = pos_qs.filter(kind_match)
        if q:
            pos_qs = pos_qs.filter(
                Q(receipt_number__icontains=q)
                | Q(client_name__icontains=q)
                | Q(client_phone__icontains=q)
                | Q(kind__icontains=q)
                | Q(converted_from_kind__icontains=q)
            )
        total_count += pos_qs.count()
        # Every source sorts by (-created_at, -id) like the final merge, so
        # per-source top-N preserves the merged top-N.
        merged.extend(
            _receipt_list_item(row, settings_row=pos_settings_row)
            for row in pos_qs[:limit_n]
        )

    if include_stock:
        stock_qs = (
            StockMovement.objects.filter(
                shop=shop,
                movement_type=StockMovementType.IN,
                created_at__gte=start_dt,
                created_at__lte=end_dt,
            )
            .select_related("created_by__user")
            .prefetch_related("lines")
            .order_by("-created_at", "-id")
        )
        if not q_l:
            total_count += stock_qs.count()
            stock_qs = stock_qs[:limit_n]
        matched = len(merged)
        for movement in stock_qs:
            item = _stock_receipt_list_item(movement)
            if q_l:
                hay = " ".join(
                    [
                        item["receipt_number"],
                        item["client_name"],
                        item["client_phone"],
                        item["kind_label"],
                        item["cashier"],
                        "stock",
                        "supplier",
                    ]
                ).lower()
                if q_l not in hay:
                    continue
            merged.append(item)
        if q_l:
            total_count += len(merged) - matched

    if include_expense:
        expense_qs = (
            Expense.objects.filter(
                shop=shop,
                created_at__gte=start_dt,
                created_at__lte=end_dt,
            )
            .select_related("created_by__user")
            .order_by("-created_at", "-id")
        )
        if not q_l:
            total_count += expense_qs.count()
            expense_qs = expense_qs[:limit_n]
        matched = len(merged)
        for expense in expense_qs:
            item = _expense_receipt_list_item(expense)
            if q_l:
                hay = " ".join(
                    [
                        item["receipt_number"],
                        item["client_name"],
                        item["client_phone"],
                        item["kind_label"],
                        item["cashier"],
                        expense.name or "",
                        "expense",
                        "supplier",
                    ]
                ).lower()
                if q_l not in hay:
                    continue
            merged.append(item)
        if q_l:
            total_count += len(merged) - matched

    if include_advancement:
        from .models import CustomerPrepayment

        prepay_qs = (
            CustomerPrepayment.objects.filter(
                shop=shop,
                created_at__gte=start_dt,
                created_at__lte=end_dt,
            )
            .select_related("created_by__user", "shop")
            .order_by("-created_at", "-id")
        )
        if not q_l:
            total_count += prepay_qs.count()
            prepay_qs = prepay_qs[:limit_n]
        matched = len(merged)
        for prepay in prepay_qs:
            item = _prepayment_receipt_list_item(prepay)
            if q_l:
                hay = " ".join(
                    [
                        item["receipt_number"],
                        item["client_name"],
                        item["client_phone"],
                        item["kind_label"],
                        item["cashier"],
                        item["purpose"],
                        "advancement",
                        "prepayment",
                        "deposit",
                    ]
                ).lower()
                if q_l not in hay:
                    continue
            merged.append(item)
        if q_l:
            total_count += len(merged) - matched

    merged.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
    receipts = merged[:limit_n]
    return {
        "ok": True,
        "count": total_count,
        "returned": len(receipts),
        "filter_mode": (filter_mode or "day").strip().lower(),
        "kind": kind_key,
        "date_from": start_date.isoformat(),
        "date_to": end_date.isoformat(),
        "receipts": receipts,
    }


def _supplier_detail_from_print(
    *,
    print_payload: dict,
    source: str,
    record_id: int,
    client_name: str,
    client_phone: str,
    status: str,
    status_label: str,
    total,
    created_at,
    cashier: str,
    can_return: bool = False,
    line_rows: list | None = None,
) -> dict:
    ticket = print_payload.get("receipt_ticket") or {}
    lines = []
    raw_lines = line_rows or []
    if raw_lines:
        for idx, line in enumerate(raw_lines, start=1):
            qty = _qty(line.get("qty") or 1)
            unit = Decimal(line.get("unit") or 0)
            line_total = (unit * qty).quantize(Decimal("0.01"))
            serials = list(line.get("serials") or [])
            lines.append(
                {
                    "id": idx,
                    "item_id": None,
                    "item_name": line.get("name") or "Item",
                    "quantity": _qty_number(qty),
                    "returned_quantity": 0,
                    "remaining_quantity": _qty_number(qty),
                    "unit_price": str(unit),
                    "line_total": str(line_total),
                    "remaining_total": str(line_total),
                    "serial_numbers": serials,
                    "returned_serial_numbers": [],
                    "remaining_serial_numbers": serials,
                    "track_serial": bool(serials),
                }
            )
    else:
        for idx, line in enumerate(ticket.get("lines") or [], start=1):
            qty = _qty(line.get("qty") or 1)
            serials = list(line.get("serials") or [])
            lines.append(
                {
                    "id": idx,
                    "item_id": None,
                    "item_name": line.get("name") or "Item",
                    "quantity": _qty_number(qty),
                    "returned_quantity": 0,
                    "remaining_quantity": _qty_number(qty),
                    "unit_price": str(line.get("price") or "0").replace(",", ""),
                    "line_total": str(line.get("total") or "0").replace(",", ""),
                    "remaining_total": str(line.get("total") or "0").replace(",", ""),
                    "serial_numbers": serials,
                    "returned_serial_numbers": [],
                    "remaining_serial_numbers": serials,
                    "track_serial": bool(serials),
                }
            )
    created = timezone.localtime(created_at)
    kind_label = ticket.get("kind") or (
        "Stock purchase"
        if source == "stock"
        else "Delivery note"
        if source == "delivery"
        else "Goods received"
        if source == "goods_received"
        else "Expense"
    )
    return {
        "ok": True,
        "receipt": {
            "id": record_id,
            "source": source,
            "receipt_number": print_payload.get("receipt_number")
            or ticket.get("receipt_number")
            or "",
            "kind": source,
            "kind_label": kind_label,
            "status": status,
            "status_label": status_label,
            "payment_method": "",
            "payment_label": ticket.get("payment") or status_label,
            "client_name": client_name,
            "client_phone": client_phone,
            "total": str(total),
            "created_at": created.isoformat(),
            "created_label": created.strftime("%d %b %Y · %H:%M"),
            "cashier": cashier,
            "can_return": can_return,
            "subtotal": str(total),
            "tax_percent": "0",
            "tax_amount": "0",
            "cash_amount": "0",
            "mpesa_amount": "0",
            "card_amount": "0",
            "till_amount": "0",
            "lines": lines,
            "returnable_lines": [],
        },
        "receipt_text": print_payload.get("receipt_text") or "",
        "receipt_ticket": ticket,
        "receipt_qr": print_payload.get("receipt_qr")
        or {"payload": "", "label": "", "ready": False, "image_data_url": ""},
        "receipt_font": print_payload.get("receipt_font"),
        "receipt_paper_width": print_payload.get("receipt_paper_width") or "80",
        "print_via": print_payload.get("print_via") or "",
        "print_channels": print_payload.get("print_channels") or [],
    }


def get_shop_receipt_detail(*, shop: Shop, receipt_id: int, source: str = "pos") -> dict:
    """Full receipt payload for the receipts modal (details + reprint text)."""
    from items.models import StockMovement, StockMovementType

    from .models import ShopReceipt

    source_key = (source or "pos").strip().lower()
    if source_key in ("", "pos", "sale", "credit", "quotation"):
        try:
            receipt = (
                ShopReceipt.objects.select_related("created_by__user", "client", "shop")
                .prefetch_related("lines")
                .get(pk=receipt_id, shop=shop)
            )
        except ShopReceipt.DoesNotExist as exc:
            raise ValidationError("Receipt not found for this shop.") from exc

        lines = list(receipt.lines.all())
        sold_serials_by_item = _sold_serials_by_item_for_lines(lines)
        pos_settings = get_effective_pos_settings(shop)
        ticket = _build_receipt_ticket_data(receipt, lines)
        message = _render_receipt_text(ticket)
        item = _receipt_list_item(receipt)
        line_payloads = [
            _receipt_line_payload(line, sold_serials_by_item=sold_serials_by_item)
            for line in lines
        ]
        returnable_lines = []
        for line, payload in zip(lines, line_payloads):
            if line.remaining_quantity <= 0:
                continue
            if receipt.kind not in {
                ShopReceiptKind.SALE,
                ShopReceiptKind.CREDIT,
                ShopReceiptKind.TRADE_OUT,
            }:
                continue
            if receipt.status == ShopReceiptStatus.CANCELLED:
                continue
            # Serial sale lines are only returnable when a sold serial still exists.
            if line.serial_numbers and not payload["remaining_serial_numbers"]:
                continue
            returnable_lines.append(payload)
        return {
            "ok": True,
            "receipt": {
                **item,
                "subtotal": str(receipt.subtotal),
                "tax_percent": str(receipt.tax_percent),
                "tax_amount": str(receipt.tax_amount),
                "cash_amount": str(receipt.cash_amount),
                "mpesa_amount": str(receipt.mpesa_amount),
                "card_amount": str(getattr(receipt, "card_amount", 0) or 0),
                "till_amount": str(getattr(receipt, "till_amount", 0) or 0),
                "payment_methods": [
                    str(method) for method in pos_settings.enabled_payment_methods()
                ],
                "require_mpesa_reference_on_confirm": bool(
                    getattr(pos_settings, "require_mpesa_reference_on_confirm", False)
                ),
                "lines": line_payloads,
                "returnable_lines": returnable_lines,
            },
            "receipt_text": message,
            "receipt_ticket": ticket,
            "receipt_qr": receipt_qr_for_receipt(receipt, pos_settings),
            "receipt_font": receipt_font_style(pos_settings),
            "receipt_paper_width": (
                pos_settings.receipt_paper_width
                if pos_settings.receipt_paper_width in RECEIPT_PAPER_WIDTHS
                else "80"
            ),
        }

    if source_key == "stock":
        try:
            movement = (
                StockMovement.objects.select_related("created_by__user", "shop")
                .prefetch_related("lines__item")
                .get(
                    pk=receipt_id,
                    shop=shop,
                    movement_type=StockMovementType.IN,
                )
            )
        except StockMovement.DoesNotExist as exc:
            raise ValidationError("Stock receipt not found for this shop.") from exc
        print_payload = build_stock_in_supplier_receipt(
            movement, shop=shop, authorised_by=movement.created_by
        )
        list_item = _stock_receipt_list_item(movement)
        line_rows = []
        for line in movement.lines.all():
            serials = list(line.serial_numbers or [])
            line_rows.append(
                {
                    "name": str(getattr(line.item, "name", None) or "Item"),
                    "qty": _qty_number(line.quantity),
                    "unit": Decimal(line.buying_price or 0),
                    "serials": [str(s) for s in serials],
                }
            )
        return _supplier_detail_from_print(
            print_payload=print_payload,
            source="stock",
            record_id=movement.pk,
            client_name=list_item["client_name"],
            client_phone=list_item["client_phone"],
            status=list_item["status"],
            status_label=list_item["status_label"],
            total=list_item["total"],
            created_at=movement.created_at,
            cashier=list_item["cashier"],
            line_rows=line_rows,
        )

    if source_key == "expense":
        try:
            expense = Expense.objects.select_related("created_by__user", "shop").get(
                pk=receipt_id, shop=shop
            )
        except Expense.DoesNotExist as exc:
            raise ValidationError("Expense receipt not found for this shop.") from exc
        cashier = employee_display_name(
            expense.created_by if expense.created_by_id else None
        )
        print_payload = build_expense_supplier_receipt(
            expense, shop=shop, authorised_by=cashier, expenses=[expense]
        )
        list_item = _expense_receipt_list_item(expense)
        return _supplier_detail_from_print(
            print_payload=print_payload,
            source="expense",
            record_id=expense.pk,
            client_name=list_item["client_name"],
            client_phone=list_item["client_phone"],
            status=list_item["status"],
            status_label=list_item["status_label"],
            total=list_item["total"],
            created_at=expense.created_at,
            cashier=list_item["cashier"],
            line_rows=[
                {
                    "name": str(expense.name or "Expense"),
                    "qty": 1,
                    "unit": Decimal(expense.amount or 0),
                    "serials": [],
                }
            ],
        )

    if source_key in ("prepayment", "advancement"):
        from .models import CustomerPrepayment

        try:
            prepay = CustomerPrepayment.objects.select_related(
                "created_by__user", "shop"
            ).get(pk=receipt_id, shop=shop)
        except CustomerPrepayment.DoesNotExist as exc:
            raise ValidationError(
                "Advancement not found for this shop."
            ) from exc
        item = _prepayment_receipt_list_item(prepay)
        purpose = item["purpose"] or "Customer prepayment"
        return {
            "ok": True,
            "receipt": {
                **item,
                "subtotal": str(prepay.amount),
                "tax_percent": "0",
                "tax_amount": "0",
                "cash_amount": str(prepay.cash_amount),
                "mpesa_amount": str(prepay.mpesa_amount),
                "card_amount": str(prepay.card_amount),
                "till_amount": str(prepay.till_amount),
                "payment_methods": [],
                "require_mpesa_reference_on_confirm": False,
                "lines": [
                    {
                        "id": 1,
                        "item_id": None,
                        "item_name": purpose,
                        "quantity": 1,
                        "returned_quantity": 0,
                        "remaining_quantity": 1,
                        "unit_price": str(prepay.amount),
                        "line_total": str(prepay.amount),
                        "remaining_total": str(prepay.amount),
                        "serial_numbers": [],
                        "returned_serial_numbers": [],
                        "remaining_serial_numbers": [],
                        "track_serial": False,
                    }
                ],
                "returnable_lines": [],
            },
            "receipt_text": "",
            "receipt_ticket": None,
            "receipt_qr": {"enabled": False},
            "receipt_font": {},
            "receipt_paper_width": "80",
        }

    if source_key in ("delivery", "goods_received", "transfer"):
        from items.models import StockRequestStatus

        from django.db.models import Q

        try:
            movement = (
                StockMovement.objects.select_related(
                    "created_by__user",
                    "responded_by__user",
                    "shop",
                    "requested_from_shop",
                )
                .prefetch_related("lines__item")
                .get(
                    Q(shop=shop) | Q(requested_from_shop=shop),
                    pk=receipt_id,
                    movement_type=StockMovementType.REQUEST,
                )
            )
        except StockMovement.DoesNotExist as exc:
            raise ValidationError(
                "Transfer delivery receipt not found for this shop."
            ) from exc

        is_fulfilled = movement.request_status == StockRequestStatus.FULFILLED
        is_declined = movement.request_status == StockRequestStatus.DECLINED
        # Prefer explicit source; otherwise pick variant from movement status.
        if source_key == "delivery" or (
            source_key == "transfer" and not is_fulfilled
        ):
            variant = "dispatch"
            source_out = "delivery"
            if is_declined:
                status, status_label = "cancelled", "Declined"
            elif is_fulfilled:
                status, status_label = "confirmed", "Received"
            else:
                status, status_label = "pending", "In transit"
            stamp = movement.created_at
            actor = movement.created_by
        else:
            variant = "received"
            source_out = "goods_received"
            status, status_label = "confirmed", "Received"
            stamp = movement.responded_at or movement.created_at
            actor = movement.responded_by or movement.created_by

        print_payload = build_stock_request_delivery_note(
            movement, shop=shop, authorised_by=actor, variant=variant
        )
        from_name = movement.shop.name if movement.shop else "—"
        to_name = (
            movement.requested_from_shop.name if movement.requested_from_shop else "—"
        )
        line_rows = []
        for line in movement.lines.all():
            serials = list(line.serial_numbers or [])
            line_rows.append(
                {
                    "name": str(getattr(line.item, "name", None) or "Item"),
                    "qty": _qty_number(line.quantity),
                    "unit": Decimal("0"),
                    "serials": [str(s) for s in serials],
                }
            )
        cashier = employee_display_name(actor)
        return _supplier_detail_from_print(
            print_payload=print_payload,
            source=source_out,
            record_id=movement.pk,
            client_name=f"{from_name} → {to_name}",
            client_phone=(getattr(movement, "rider_name", None) or "").strip(),
            status=status,
            status_label=status_label,
            total="0",
            created_at=stamp,
            cashier=cashier,
            line_rows=line_rows,
        )

    raise ValidationError("Unknown receipt source.")


def _append_receipt_return_batch(
    line, *, qty, serials: list, at, by_id, reason: str = ""
) -> None:
    """Record one return event on the line for date-accurate stock reports."""
    batches = [
        batch
        for batch in (line.return_batches or [])
        if isinstance(batch, dict)
    ]
    batch = {
        "qty": _qty_number(qty),
        "at": at.isoformat(),
        "by_id": by_id,
        "serials": [str(s).strip() for s in (serials or []) if str(s).strip()],
    }
    reason_text = (reason or "").strip()
    if reason_text:
        batch["reason"] = reason_text
    batches.append(batch)
    line.return_batches = batches


def _create_trade_out_stock_movement(*, shop: Shop, receipt, actor, lines: list[dict]):
    """
    Ledger-only stock-out for a trade-out checkout.

    Stock quantities are already updated by the caller; this creates movement
    rows so trade outs appear in stock movement and reports.
    """
    from items.models import (
        StockEntrySource,
        StockMovement,
        StockMovementLine,
        StockMovementType,
        StockOutReason,
    )

    prepared = [
        row for row in lines if row.get("item") is not None and _qty(row.get("qty")) > 0
    ]
    if not prepared:
        return None

    movement = StockMovement.objects.create(
        movement_type=StockMovementType.OUT,
        entry_source=StockEntrySource.TRADE_OUT,
        shop=shop,
        created_by=actor,
        notes=f"Trade out {receipt.receipt_number}",
        supplier_notified=True,
    )
    for row in prepared:
        item = row["item"]
        qty = _qty(row["qty"])
        unit_cost = Decimal(row.get("unit_cost") or 0)
        serials = [
            str(s).strip() for s in (row.get("serial_numbers") or []) if str(s).strip()
        ]
        StockMovementLine.objects.create(
            movement=movement,
            item=item,
            quantity=qty,
            unit_cost=unit_cost,
            reason=StockOutReason.TRADE_OUT,
            note=f"Trade out · {receipt.receipt_number}",
            serial_numbers=serials,
        )
    return movement


def _create_trade_in_stock_movements(*, shop: Shop, receipt, actor, lines: list[dict]):
    """Ledger-only stock-in for a trade-in. Quantities are already updated."""
    from items.models import (
        StockEntrySource,
        StockMovement,
        StockMovementLine,
        StockMovementType,
    )

    prepared = [
        row for row in lines if row.get("item") is not None and _qty(row.get("qty")) > 0
    ]
    if not prepared:
        return None

    client = (getattr(receipt, "client_name", None) or "").strip()
    notes = f"Trade in {receipt.receipt_number}"
    if client:
        notes = f"{notes} · {client}"
    movement = StockMovement.objects.create(
        movement_type=StockMovementType.IN,
        entry_source=StockEntrySource.TRADE_IN,
        shop=shop,
        created_by=actor,
        notes=notes,
        supplier_notified=True,
    )
    for row in prepared:
        item = row["item"]
        qty = _qty(row["qty"])
        unit_cost = Decimal(row.get("unit_cost") or 0)
        serials = [
            str(s).strip() for s in (row.get("serial_numbers") or []) if str(s).strip()
        ]
        StockMovementLine.objects.create(
            movement=movement,
            item=item,
            quantity=qty,
            unit_cost=unit_cost,
            buying_price=unit_cost,
            note=f"Trade in · {receipt.receipt_number}",
            serial_numbers=serials,
        )
    return movement


def _create_customer_return_stock_movement(
    *,
    shop: Shop,
    receipt,
    actor,
    occurred_at,
    lines: list[dict],
    reason: str = "",
):
    """
    Ledger-only stock-in for a customer return.

    Stock quantities are already updated by the caller; this creates the
    StockMovement / StockMovementLine rows so returns appear in stock movement.
    """
    from items.models import (
        StockEntrySource,
        StockMovement,
        StockMovementLine,
        StockMovementType,
    )

    prepared = [row for row in lines if row.get("item") is not None and _qty(row.get("qty")) > 0]
    if not prepared:
        return None

    reason_text = (reason or "").strip()
    kind = getattr(receipt, "kind", "") or ""
    if kind == ShopReceiptKind.TRADE_OUT or getattr(receipt, "settled_from_trade", False):
        movement_notes = f"Trade return on {receipt.receipt_number}"
        line_note_prefix = "Trade return on"
    else:
        movement_notes = f"Customer return on {receipt.receipt_number}"
        line_note_prefix = "Return on"
    if reason_text:
        movement_notes = f"{movement_notes}: {reason_text}"

    movement = StockMovement.objects.create(
        movement_type=StockMovementType.IN,
        entry_source=StockEntrySource.CUSTOMER_RETURN,
        shop=shop,
        created_by=actor,
        notes=movement_notes,
        supplier_notified=True,
    )
    # Stamp created_at to the return moment (auto_now_add otherwise uses DB now).
    StockMovement.objects.filter(pk=movement.pk).update(created_at=occurred_at)
    movement.created_at = occurred_at

    for row in prepared:
        item = row["item"]
        qty = _qty(row["qty"])
        unit_cost = Decimal(row.get("unit_cost") or 0)
        serials = [
            str(s).strip() for s in (row.get("serial_numbers") or []) if str(s).strip()
        ]
        line_note = f"{line_note_prefix} {receipt.receipt_number}"
        if reason_text:
            line_note = f"{line_note}: {reason_text}"
        StockMovementLine.objects.create(
            movement=movement,
            item=item,
            quantity=qty,
            buying_price=unit_cost,
            unit_cost=unit_cost,
            note=line_note,
            serial_numbers=serials,
        )
    return movement


def _create_trade_in_return_stock_movement(
    *,
    shop: Shop,
    receipt,
    actor,
    occurred_at,
    lines: list[dict],
    reason: str = "",
):
    """Ledger-only stock-out when a trade-in item is returned to the client."""
    from items.models import (
        StockEntrySource,
        StockMovement,
        StockMovementLine,
        StockMovementType,
        StockOutReason,
    )

    prepared = [
        row for row in lines if row.get("item") is not None and _qty(row.get("qty")) > 0
    ]
    if not prepared:
        return None

    reason_text = (reason or "").strip()
    notes = f"Trade in return on {receipt.receipt_number}"
    if reason_text:
        notes = f"{notes}: {reason_text}"
    movement = StockMovement.objects.create(
        movement_type=StockMovementType.OUT,
        entry_source=StockEntrySource.TRADE_IN,
        shop=shop,
        created_by=actor,
        notes=notes,
        supplier_notified=True,
    )
    StockMovement.objects.filter(pk=movement.pk).update(created_at=occurred_at)
    movement.created_at = occurred_at

    for row in prepared:
        item = row["item"]
        qty = _qty(row["qty"])
        unit_cost = Decimal(row.get("unit_cost") or 0)
        serials = [
            str(s).strip() for s in (row.get("serial_numbers") or []) if str(s).strip()
        ]
        line_note = f"Trade in return on {receipt.receipt_number}"
        if reason_text:
            line_note = f"{line_note}: {reason_text}"
        StockMovementLine.objects.create(
            movement=movement,
            item=item,
            quantity=qty,
            unit_cost=unit_cost,
            reason=StockOutReason.TRADE_IN,
            note=line_note,
            serial_numbers=serials,
        )
    return movement


@transaction.atomic
def return_trade_in_receipt_items(
    *, shop: Shop, receipt_id: int, payload: dict, actor=None
) -> dict:
    """
    Reverse a trade-in: remove returned goods from shop stock and lower the
    amount owed on the trade-in receipt.
    """
    from employees.services import verify_active_employee_code
    from items.models import Item, ItemSerial, ShopStock, StoreStockMovementType
    from items.services import _normalize_serial_list
    from items.store_stock_services import record_store_receipt_movement

    from .models import ShopReceipt, ShopReceiptLine

    if actor is not None:
        authorising = actor
    else:
        login_code = (payload.get("login_code") or "").strip()
        authorising = verify_active_employee_code(login_code)
        if authorising is None:
            raise ValidationError("Enter a valid active staff 6-digit ID.")

        from employees.module_permissions import ensure_employee_may

        ensure_employee_may(
            authorising,
            "my-shop",
            "return_receipt",
            message="You do not have permission to return receipts.",
        )

    try:
        receipt = (
            ShopReceipt.objects.select_for_update()
            .select_related("shop")
            .prefetch_related("lines")
            .get(pk=receipt_id, shop=shop)
        )
    except ShopReceipt.DoesNotExist as exc:
        raise ValidationError("Receipt not found for this shop.") from exc

    if receipt.kind != ShopReceiptKind.TRADE_IN:
        raise ValidationError("Only trade-in receipts can use this return path.")
    if receipt.status == ShopReceiptStatus.CANCELLED:
        raise ValidationError("This trade-in is already fully returned.")

    reason = (payload.get("reason") or payload.get("return_reason") or "").strip()
    if not reason:
        raise ValidationError("Enter a reason for the return.")
    if len(reason) > 500:
        raise ValidationError("Return reason must be 500 characters or fewer.")

    raw_lines = payload.get("lines") or []
    if not isinstance(raw_lines, list) or not raw_lines:
        raise ValidationError("Select at least one item to return.")

    lines_by_id = {line.pk: line for line in receipt.lines.all()}
    prepared = []
    errors = []
    item_ids = set()

    for raw in raw_lines:
        try:
            line_id = int(raw.get("line_id") or raw.get("id") or 0)
        except (TypeError, ValueError):
            line_id = 0
        try:
            qty = _parse_qty(raw.get("qty") or raw.get("quantity") or 0)
        except ValidationError:
            qty = Decimal("0")
        serials = _normalize_serial_list(
            raw.get("serials") or raw.get("serial_numbers") or []
        )
        if serials and qty <= 0:
            qty = _qty(len(serials))
        elif serials and qty != len(serials):
            errors.append("Serial-tracked returns need one serial per unit.")
            continue
        if line_id <= 0 or qty <= 0:
            errors.append("Each return line needs a valid item and quantity.")
            continue
        line = lines_by_id.get(line_id)
        if line is None:
            errors.append(f"Receipt line #{line_id} was not found.")
            continue
        remaining = line.remaining_quantity
        if qty > remaining:
            errors.append(
                f"“{line.item_name}”: only {_qty_label(remaining)} unit(s) left to return."
            )
            continue

        remaining_serials = line.remaining_serial_numbers
        if remaining_serials:
            if not serials:
                errors.append(f"“{line.item_name}” requires serial numbers to return.")
                continue
            if len(serials) != qty:
                errors.append(
                    f"“{line.item_name}”: return quantity must match serial count."
                )
                continue
            missing = [s for s in serials if s not in remaining_serials]
            if missing:
                errors.append(
                    f"“{line.item_name}”: serial not on this receipt "
                    f"({', '.join(missing[:5])}{'…' if len(missing) > 5 else ''})."
                )
                continue
        elif serials:
            serials = []

        serial_objects = {}
        if serials:
            if not line.item_id:
                errors.append(
                    f"“{line.item_name}”: cannot verify serial numbers for this line."
                )
                continue
            found = {
                row.serial_number: row
                for row in ItemSerial.objects.select_for_update().filter(
                    item_id=line.item_id,
                    serial_number__in=serials,
                )
            }
            not_in_system = [s for s in serials if s not in found]
            if not_in_system:
                errors.append(
                    f"“{line.item_name}”: serial not in the system "
                    f"({', '.join(not_in_system[:5])}"
                    f"{'…' if len(not_in_system) > 5 else ''})."
                )
                continue
            not_in_stock = [
                s
                for s in serials
                if not found[s].is_available or found[s].shop_id != shop.pk
            ]
            if not_in_stock:
                errors.append(
                    f"“{line.item_name}”: serial is no longer in this shop's stock "
                    f"({', '.join(not_in_stock[:5])}"
                    f"{'…' if len(not_in_stock) > 5 else ''})."
                )
                continue
            serial_objects = found

        if line.item_id:
            item_ids.add(line.item_id)
        prepared.append(
            {
                "line": line,
                "qty": qty,
                "serial_numbers": serials,
                "serial_objects": serial_objects,
            }
        )

    if errors:
        raise ValidationError(errors)
    if not prepared:
        raise ValidationError("Select at least one valid item to return.")

    items_by_id = Item.objects.select_for_update().filter(pk__in=item_ids).in_bulk()
    stock_by_item = {
        row.item_id: row
        for row in ShopStock.objects.select_for_update().filter(
            shop=shop, item_id__in=item_ids
        )
    }

    track_store = bool(
        getattr(get_effective_pos_settings(shop), "enable_stock_tracking", True)
    )

    now = timezone.now()
    stocks_to_update = []
    items_to_update = []
    serials_to_update = []
    lines_to_update = []
    stock_updates = []
    movement_lines = []

    for row in prepared:
        line = row["line"]
        qty = row["qty"]
        serials = row["serial_numbers"]
        line.returned_quantity = _qty(line.returned_quantity) + qty
        if serials:
            existing_returned = [
                str(s).strip()
                for s in (line.returned_serial_numbers or [])
                if str(s).strip()
            ]
            line.returned_serial_numbers = existing_returned + serials
        remaining_after = line.remaining_quantity
        line.line_total = (
            Decimal(line.unit_price or 0) * remaining_after
        ).quantize(Decimal("0.01"))
        _append_receipt_return_batch(
            line,
            qty=qty,
            serials=serials,
            at=now,
            by_id=authorising.pk if authorising else None,
            reason=reason,
        )
        lines_to_update.append(line)

        item = items_by_id.get(line.item_id) if line.item_id else None
        if item is None:
            continue
        item_enforces_stock = getattr(item, "deduct_stock_on_sale", True)
        stock = stock_by_item.get(item.pk)
        if stock is None:
            if item_enforces_stock:
                raise ValidationError(
                    f"“{line.item_name}” has no stock record at {shop.name}."
                )
        elif item_enforces_stock and stock.quantity < qty:
            raise ValidationError(
                f"Insufficient stock for “{line.item_name}” "
                f"(available {_qty_label(stock.quantity)}, returning {_qty_label(qty)})."
            )
        if stock is not None:
            unit_cost = Decimal(line.unit_cost or stock.average_cost or 0)
            stock.quantity = _qty(stock.quantity) - qty
            stock.updated_at = now
            item.stock = max(_qty(0), _qty(item.stock) - qty)
            item.updated_at = now
            stocks_to_update.append(stock)
            items_to_update.append(item)
            if track_store:
                record_store_receipt_movement(
                    actor=authorising,
                    item=item,
                    quantity=qty,
                    movement_type=StoreStockMovementType.OUT,
                    note=(
                        f"{receipt.receipt_number} · Trade-in return · {shop.name}"
                    ),
                )
            stock_updates.append(
                {"id": item.pk, "quantity": _qty_number(stock.quantity)}
            )
            movement_lines.append(
                {
                    "item": item,
                    "qty": qty,
                    "unit_cost": unit_cost,
                    "serial_numbers": serials,
                }
            )

        if serials:
            found = row.get("serial_objects") or {}
            for serial_no in serials:
                obj = found.get(serial_no)
                if obj is None:
                    raise ValidationError(
                        f"“{line.item_name}”: serial not in the system ({serial_no})."
                    )
                obj.is_available = False
                obj.updated_at = now
                serials_to_update.append(obj)

    ShopReceiptLine.objects.bulk_update(
        lines_to_update,
        [
            "returned_quantity",
            "returned_serial_numbers",
            "return_batches",
            "line_total",
        ],
    )
    if stocks_to_update:
        ShopStock.objects.bulk_update(stocks_to_update, ["quantity", "updated_at"])
    if items_to_update:
        Item.objects.bulk_update(items_to_update, ["stock", "updated_at"])
    if serials_to_update:
        ItemSerial.objects.bulk_update(
            serials_to_update, ["is_available", "updated_at"]
        )

    _create_trade_in_return_stock_movement(
        shop=shop,
        receipt=receipt,
        actor=authorising,
        occurred_at=now,
        lines=movement_lines,
        reason=reason,
    )

    all_lines = list(ShopReceiptLine.objects.filter(receipt=receipt).order_by("id"))
    remaining_subtotal = sum(
        (
            (Decimal(line.unit_price or 0) * line.remaining_quantity).quantize(
                Decimal("0.01")
            )
            for line in all_lines
        ),
        Decimal("0.00"),
    )
    tax_percent = Decimal(receipt.tax_percent or 0)
    if remaining_subtotal <= 0:
        tax_amount = Decimal("0.00")
        total = Decimal("0.00")
        status = ShopReceiptStatus.CANCELLED
    else:
        tax_amount = (remaining_subtotal * tax_percent / Decimal("100")).quantize(
            Decimal("0.01")
        )
        total = (remaining_subtotal + tax_amount).quantize(Decimal("0.01"))
        any_returned = any(_qty(line.returned_quantity) > 0 for line in all_lines)
        if any_returned:
            status = ShopReceiptStatus.PARTIAL_RETURN
        elif receipt.status == ShopReceiptStatus.CONFIRMED:
            status = ShopReceiptStatus.CONFIRMED
        else:
            status = ShopReceiptStatus.ACTIVE

    receipt.subtotal = remaining_subtotal
    receipt.tax_amount = tax_amount
    receipt.total = total
    receipt.status = status
    receipt.last_returned_at = now
    receipt.last_returned_by = authorising
    return_update_fields = [
        "subtotal",
        "tax_amount",
        "total",
        "status",
        "last_returned_at",
        "last_returned_by",
    ]
    paid = Decimal(receipt.amount_paid or 0)
    if paid > total:
        receipt.amount_paid = total
        return_update_fields.append("amount_paid")
    receipt.save(update_fields=return_update_fields)

    returned_units = _qty_label(
        sum((row["qty"] for row in prepared), Decimal("0"))
    )
    if status == ShopReceiptStatus.CANCELLED:
        summary = (
            f"Trade in {receipt.receipt_number} fully returned "
            f"({returned_units} unit(s) removed from stock)."
        )
    else:
        summary = (
            f"Returned {returned_units} unit(s) on {receipt.receipt_number}. "
            f"Remaining total KSh {total}."
        )

    detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)
    return {
        **detail,
        "ok": True,
        "message": summary,
        "authorised_by": authorising.user.get_full_name()
        or authorising.user.username,
        "stock_updates": stock_updates,
        "status": status,
        "status_label": receipt.get_status_display(),
        "total": str(total),
    }


@transaction.atomic
def return_shop_receipt_items(
    *, shop: Shop, receipt_id: int, payload: dict, actor=None
) -> dict:
    """
    Return one or more lines from a sale/credit receipt.

    Restocks shop + global inventory, reactivates returned serials, and
    recalculates (or cancels) the receipt totals.

    Pass ``actor`` to skip login-code verification (trusted portal callers).
    """
    from employees.services import verify_active_employee_code
    from items.models import Item, ItemSerial, ShopStock, StoreStockMovementType
    from items.services import _normalize_serial_list, apply_stock_in_average_cost
    from items.store_stock_services import record_store_receipt_movement

    from .models import ShopReceipt, ShopReceiptLine

    if actor is not None:
        authorising = actor
    else:
        login_code = (payload.get("login_code") or "").strip()
        authorising = verify_active_employee_code(login_code)
        if authorising is None:
            raise ValidationError("Enter a valid active staff 6-digit ID.")

        from employees.module_permissions import ensure_employee_may

        ensure_employee_may(
            authorising,
            "my-shop",
            "return_receipt",
            message="You do not have permission to return receipts.",
        )

    try:
        receipt = (
            ShopReceipt.objects.select_for_update()
            .select_related("shop")
            .prefetch_related("lines")
            .get(pk=receipt_id, shop=shop)
        )
    except ShopReceipt.DoesNotExist as exc:
        raise ValidationError("Receipt not found for this shop.") from exc

    if receipt.kind == ShopReceiptKind.QUOTATION:
        raise ValidationError("Quotations cannot be returned.")
    if receipt.status == ShopReceiptStatus.CANCELLED:
        raise ValidationError("This receipt is already fully returned.")

    reason = (payload.get("reason") or payload.get("return_reason") or "").strip()
    if not reason:
        raise ValidationError("Enter a reason for the return.")
    if len(reason) > 500:
        raise ValidationError("Return reason must be 500 characters or fewer.")

    raw_lines = payload.get("lines") or []
    if not isinstance(raw_lines, list) or not raw_lines:
        raise ValidationError("Select at least one item to return.")

    lines_by_id = {line.pk: line for line in receipt.lines.all()}
    prepared = []
    errors = []
    item_ids = set()

    for raw in raw_lines:
        try:
            line_id = int(raw.get("line_id") or raw.get("id") or 0)
        except (TypeError, ValueError):
            line_id = 0
        try:
            qty = _parse_qty(raw.get("qty") or raw.get("quantity") or 0)
        except ValidationError:
            qty = Decimal("0")
        serials = _normalize_serial_list(
            raw.get("serials") or raw.get("serial_numbers") or []
        )
        if serials and qty <= 0:
            qty = _qty(len(serials))
        elif serials and qty != len(serials):
            errors.append("Serial-tracked returns need one serial per unit.")
            continue
        if line_id <= 0 or qty <= 0:
            errors.append("Each return line needs a valid item and quantity.")
            continue
        line = lines_by_id.get(line_id)
        if line is None:
            errors.append(f"Receipt line #{line_id} was not found.")
            continue
        remaining = line.remaining_quantity
        if qty > remaining:
            errors.append(
                f"“{line.item_name}”: only {_qty_label(remaining)} unit(s) left to return."
            )
            continue

        remaining_serials = line.remaining_serial_numbers
        if remaining_serials:
            if not serials:
                errors.append(f"“{line.item_name}” requires serial numbers to return.")
                continue
            if len(serials) != qty:
                errors.append(
                    f"“{line.item_name}”: return quantity must match serial count."
                )
                continue
            missing = [s for s in serials if s not in remaining_serials]
            if missing:
                errors.append(
                    f"“{line.item_name}”: serial not on this receipt "
                    f"({', '.join(missing[:5])}{'…' if len(missing) > 5 else ''})."
                )
                continue
        elif serials:
            serials = []

        serial_objects = {}
        if serials:
            if not line.item_id:
                errors.append(
                    f"“{line.item_name}”: cannot verify serial numbers for this line."
                )
                continue
            found = {
                row.serial_number: row
                for row in ItemSerial.objects.select_for_update().filter(
                    item_id=line.item_id,
                    serial_number__in=serials,
                )
            }
            not_in_system = [s for s in serials if s not in found]
            if not_in_system:
                errors.append(
                    f"“{line.item_name}”: serial not in the system "
                    f"({', '.join(not_in_system[:5])}"
                    f"{'…' if len(not_in_system) > 5 else ''})."
                )
                continue
            already_in_stock = [s for s in serials if found[s].is_available]
            if already_in_stock:
                errors.append(
                    f"“{line.item_name}”: serial already in stock (not sold) "
                    f"({', '.join(already_in_stock[:5])}"
                    f"{'…' if len(already_in_stock) > 5 else ''}). Cannot return."
                )
                continue
            serial_objects = found

        if line.item_id:
            item_ids.add(line.item_id)
        prepared.append(
            {
                "line": line,
                "qty": qty,
                "serial_numbers": serials,
                "serial_objects": serial_objects,
            }
        )

    if errors:
        raise ValidationError(errors)
    if not prepared:
        raise ValidationError("Select at least one valid item to return.")

    items_by_id = Item.objects.select_for_update().filter(pk__in=item_ids).in_bulk()
    stock_by_item = {
        row.item_id: row
        for row in ShopStock.objects.select_for_update().filter(
            shop=shop, item_id__in=item_ids
        )
    }
    missing_stock_ids = [
        item_id for item_id in item_ids if item_id not in stock_by_item
    ]
    if missing_stock_ids:
        ShopStock.objects.bulk_create(
            [
                ShopStock(shop=shop, item_id=item_id, quantity=0)
                for item_id in missing_stock_ids
            ],
            ignore_conflicts=True,
        )
        for row in ShopStock.objects.select_for_update().filter(
            shop=shop, item_id__in=missing_stock_ids
        ):
            stock_by_item[row.item_id] = row

    track_store = bool(
        getattr(get_effective_pos_settings(shop), "enable_stock_tracking", True)
    )

    now = timezone.now()
    stocks_to_update = []
    items_to_update = []
    serials_to_update = []
    lines_to_update = []
    stock_updates = []
    movement_lines = []

    for row in prepared:
        line = row["line"]
        qty = row["qty"]
        serials = row["serial_numbers"]
        line.returned_quantity = _qty(line.returned_quantity) + qty
        if serials:
            existing_returned = [
                str(s).strip()
                for s in (line.returned_serial_numbers or [])
                if str(s).strip()
            ]
            line.returned_serial_numbers = existing_returned + serials
        remaining_after = line.remaining_quantity
        line.line_total = (
            Decimal(line.unit_price or 0) * remaining_after
        ).quantize(Decimal("0.01"))
        _append_receipt_return_batch(
            line,
            qty=qty,
            serials=serials,
            at=now,
            by_id=authorising.pk if authorising else None,
            reason=reason,
        )
        lines_to_update.append(line)

        item = items_by_id.get(line.item_id) if line.item_id else None
        if item is None:
            continue
        stock = stock_by_item.get(item.pk)
        if stock is None:
            continue
        return_unit_cost = Decimal(line.unit_cost or 0)
        apply_stock_in_average_cost(
            stock,
            qty=qty,
            unit_cost=return_unit_cost,
        )
        stock.quantity += qty
        stock.updated_at = now
        item.stock = _qty(item.stock) + qty
        item.updated_at = now
        stocks_to_update.append(stock)
        items_to_update.append(item)
        if track_store:
            record_store_receipt_movement(
                actor=authorising,
                item=item,
                quantity=qty,
                movement_type=StoreStockMovementType.IN,
                note=f"{receipt.receipt_number} · Return · {shop.name}",
            )
        stock_updates.append(
            {"id": item.pk, "quantity": _qty_number(stock.quantity)}
        )
        movement_lines.append(
            {
                "item": item,
                "qty": qty,
                "unit_cost": return_unit_cost,
                "serial_numbers": serials,
            }
        )

        if serials:
            found = row.get("serial_objects") or {}
            for serial_no in serials:
                obj = found.get(serial_no)
                if obj is None:
                    raise ValidationError(
                        f"“{line.item_name}”: serial not in the system ({serial_no})."
                    )
                if obj.is_available:
                    raise ValidationError(
                        f"“{line.item_name}”: serial already in stock ({serial_no}). "
                        "Cannot return."
                    )
                obj.is_available = True
                obj.shop = shop
                obj.updated_at = now
                serials_to_update.append(obj)

    ShopReceiptLine.objects.bulk_update(
        lines_to_update,
        [
            "returned_quantity",
            "returned_serial_numbers",
            "return_batches",
            "line_total",
        ],
    )
    if stocks_to_update:
        ShopStock.objects.bulk_update(
            stocks_to_update, ["quantity", "average_cost", "updated_at"]
        )
    if items_to_update:
        Item.objects.bulk_update(items_to_update, ["stock", "updated_at"])
    if serials_to_update:
        ItemSerial.objects.bulk_update(
            serials_to_update, ["is_available", "shop", "updated_at"]
        )

    _create_customer_return_stock_movement(
        shop=shop,
        receipt=receipt,
        actor=authorising,
        occurred_at=now,
        lines=movement_lines,
        reason=reason,
    )

    # Refresh remaining totals from all lines on this receipt.
    all_lines = list(ShopReceiptLine.objects.filter(receipt=receipt).order_by("id"))
    remaining_subtotal = sum(
        (
            (Decimal(line.unit_price or 0) * line.remaining_quantity).quantize(
                Decimal("0.01")
            )
            for line in all_lines
        ),
        Decimal("0.00"),
    )

    # Preserve the original tax rate stored on the receipt.
    tax_percent = Decimal(receipt.tax_percent or 0)
    prior_status = receipt.status
    prior_cash = Decimal(receipt.cash_amount or 0)
    prior_mpesa = Decimal(receipt.mpesa_amount or 0)
    prior_card = Decimal(getattr(receipt, "card_amount", None) or 0)
    prior_till = Decimal(getattr(receipt, "till_amount", None) or 0)
    if remaining_subtotal <= 0:
        tax_amount = Decimal("0.00")
        total = Decimal("0.00")
        cash_amount = Decimal("0.00")
        mpesa_amount = Decimal("0.00")
        card_amount = Decimal("0.00")
        till_amount = Decimal("0.00")
        status = ShopReceiptStatus.CANCELLED
    else:
        tax_amount = (remaining_subtotal * tax_percent / Decimal("100")).quantize(
            Decimal("0.01")
        )
        total = (remaining_subtotal + tax_amount).quantize(Decimal("0.01"))
        any_returned = any(
            _qty(line.returned_quantity) > 0 for line in all_lines
        )
        if any_returned:
            status = ShopReceiptStatus.PARTIAL_RETURN
        elif receipt.status == ShopReceiptStatus.CONFIRMED:
            status = ShopReceiptStatus.CONFIRMED
        else:
            status = ShopReceiptStatus.ACTIVE
        cash_amount = receipt.cash_amount
        mpesa_amount = receipt.mpesa_amount
        card_amount = getattr(receipt, "card_amount", 0) or Decimal("0.00")
        till_amount = getattr(receipt, "till_amount", 0) or Decimal("0.00")
        if receipt.kind == ShopReceiptKind.SALE:
            cash_amount, mpesa_amount, card_amount, till_amount = (
                _sale_tender_for_total(receipt, total)
            )
        elif receipt.kind not in {
            ShopReceiptKind.CREDIT,
            ShopReceiptKind.TRADE_OUT,
        }:
            # Credits and open trade-outs keep existing till splits; others reset.
            cash_amount = Decimal("0.00")
            mpesa_amount = Decimal("0.00")
            till_amount = Decimal("0.00")

    receipt.subtotal = remaining_subtotal
    receipt.tax_amount = tax_amount
    receipt.total = total
    receipt.cash_amount = cash_amount
    receipt.mpesa_amount = mpesa_amount
    receipt.card_amount = card_amount
    receipt.till_amount = till_amount
    receipt.status = status
    receipt.last_returned_at = now
    receipt.last_returned_by = authorising
    return_update_fields = [
        "subtotal",
        "tax_amount",
        "total",
        "cash_amount",
        "mpesa_amount",
        "card_amount",
        "till_amount",
        "status",
        "last_returned_at",
        "last_returned_by",
    ]
    # A till refund is money out — only a receipt whose payment had already
    # been confirmed can refund. A still-pending receipt was never collected,
    # so its return only shrinks expected tender; nothing leaves the till.
    # Partially returned receipts sit on both sides of that line (a pending
    # receipt flips to PARTIAL_RETURN on return) — they count as paid only
    # with a payment marker: confirmed_payment_at, or a settled credit/trade.
    receipt_was_paid = prior_status == ShopReceiptStatus.CONFIRMED or (
        prior_status == ShopReceiptStatus.PARTIAL_RETURN
        and (
            receipt.confirmed_payment_at is not None
            or receipt.settled_from_credit
            or receipt.settled_from_trade
        )
    )
    if (
        receipt.kind == ShopReceiptKind.SALE
        and receipt_was_paid
        and _append_return_payment_event(
            receipt,
            at=now,
            cash=prior_cash - Decimal(cash_amount or 0),
            mpesa=prior_mpesa - Decimal(mpesa_amount or 0),
            card=prior_card - Decimal(card_amount or 0),
            till=prior_till - Decimal(till_amount or 0),
            by_id=authorising.pk if authorising else None,
        )
    ):
        return_update_fields.append("return_payment_events")
    paid = Decimal(receipt.amount_paid or 0)
    if paid > total:
        receipt.amount_paid = total
        return_update_fields.append("amount_paid")
    receipt.save(update_fields=return_update_fields)

    returned_units = _qty_label(
        sum((row["qty"] for row in prepared), Decimal("0"))
    )
    if status == ShopReceiptStatus.CANCELLED:
        summary = (
            f"Receipt {receipt.receipt_number} fully returned and cancelled "
            f"({returned_units} unit(s) restocked)."
        )
    else:
        summary = (
            f"Returned {returned_units} unit(s) on {receipt.receipt_number}. "
            f"Remaining total KSh {total}."
        )

    if receipt.kind == ShopReceiptKind.CREDIT and receipt.client_id:
        from shops.credit_audit import log_credit_return

        log_credit_return(
            receipt=receipt,
            summary=summary,
            actor=authorising,
            occurred_at=now,
        )

    from shops.credit_settlement import convert_settled_credit_to_sale

    if convert_settled_credit_to_sale(receipt, paid_at=now):
        receipt.save(
            update_fields=[
                "kind",
                "payment_method",
                "cash_amount",
                "mpesa_amount",
                "card_amount",
                "till_amount",
                "credit_due_date",
                "settled_from_credit",
                "converted_from_kind",
                "confirmed_payment_at",
            ]
        )

    detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)

    return {
        **detail,
        "ok": True,
        "message": summary,
        "authorised_by": authorising.user.get_full_name()
        or authorising.user.username,
        "stock_updates": stock_updates,
        "status": status,
        "status_label": receipt.get_status_display(),
        "total": str(total),
    }


def _parse_confirm_payment_split(channels, raws: dict, *, total: Decimal) -> dict:
    """Split amounts across a combo method's channels.

    One missing channel is filled with the remainder of the receipt total.
    """
    labels = " + ".join(CHANNEL_LABELS[ch] for ch in channels)
    values: dict[str, Decimal | None] = {}
    missing: list[str] = []
    for channel in channels:
        text = str(raws.get(channel) or "").strip()
        if not text:
            values[channel] = None
            missing.append(channel)
            continue
        try:
            values[channel] = Decimal(text).quantize(Decimal("0.01"))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValidationError(f"Enter valid {labels} amounts.") from exc
    if len(missing) == len(channels):
        raise ValidationError(f"Enter how much was paid by {labels}.")
    if len(missing) > 1:
        raise ValidationError(
            f"Enter at least {len(channels) - 1} of the {labels} amounts."
        )
    if missing:
        ch = missing[0]
        values[ch] = (
            total - sum(v for v in values.values() if v is not None)
        ).quantize(Decimal("0.01"))
    if any(values[ch] < 0 for ch in channels):
        raise ValidationError(f"{labels} amounts cannot be negative.")
    if sum(values[ch] for ch in channels).quantize(Decimal("0.01")) != total:
        raise ValidationError(
            f"{labels} must add up to the receipt total (KSh {total:,.2f})."
        )
    return values


def _resolve_confirm_receipt_status(raw: str | None) -> str:
    key = (raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    mapping = {
        "pending": ShopReceiptStatus.ACTIVE,
        "active": ShopReceiptStatus.ACTIVE,
        "confirmed": ShopReceiptStatus.CONFIRMED,
        "cancelled": ShopReceiptStatus.CANCELLED,
        "cancel": ShopReceiptStatus.CANCELLED,
    }
    if key not in mapping:
        raise ValidationError("Choose pending, confirmed, or cancelled.")
    return mapping[key]


def _sale_tender_for_total(
    receipt, total: Decimal
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Rebuild (cash, M-Pesa, card, till) split for a receipt's (new) sale total."""
    total = Decimal(total or 0).quantize(Decimal("0.01"))
    zero = Decimal("0.00")
    channels = payment_method_channels(receipt.payment_method)
    orig_cash, orig_mpesa, orig_card, orig_till = _receipt_original_tender(
        receipt.cash_amount,
        receipt.mpesa_amount,
        getattr(receipt, "return_payment_events", None),
        card_amount=getattr(receipt, "card_amount", 0),
        till_amount=getattr(receipt, "till_amount", 0),
    )
    original = {
        "cash": orig_cash,
        "mpesa": orig_mpesa,
        "card": orig_card,
        "till": orig_till,
    }
    orig_total = (orig_cash + orig_mpesa + orig_card + orig_till).quantize(
        Decimal("0.01")
    )

    def _blank() -> tuple[Decimal, Decimal, Decimal, Decimal]:
        return zero, zero, zero, zero

    def _result(mapping: dict) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        return (
            mapping.get("cash", zero),
            mapping.get("mpesa", zero),
            mapping.get("card", zero),
            mapping.get("till", zero),
        )

    if not channels:
        return _blank()
    if orig_total > 0 and total > 0:
        if orig_total == total:
            return orig_cash, orig_mpesa, orig_card, orig_till
        ratio = total / orig_total
        scaled = {}
        # Last channel absorbs rounding drift so the split sums to total.
        for channel in channels[:-1]:
            scaled[channel] = (original[channel] * ratio).quantize(
                Decimal("0.01")
            )
        last = channels[-1]
        scaled[last] = (total - sum(scaled.values())).quantize(Decimal("0.01"))
        return _result(scaled)

    if len(channels) == 1:
        result = {channels[0]: total}
        return _result(result)

    # No original split to scale (legacy rows): spread evenly across channels.
    share = (total / Decimal(len(channels))).quantize(Decimal("0.01"))
    result = {channel: share for channel in channels[:-1]}
    result[channels[-1]] = (total - share * (len(channels) - 1)).quantize(
        Decimal("0.01")
    )
    return _result(result)


@transaction.atomic
def reopen_cancelled_shop_receipt(
    *,
    shop: Shop,
    receipt_id: int,
    actor,
    target_status: str = ShopReceiptStatus.ACTIVE,
) -> dict:
    """Reopen a cancelled sale: reverse restocks and restore pending/confirmed."""
    from items.models import Item, ItemSerial, ShopStock, StoreStockMovementType
    from items.store_stock_services import record_store_receipt_movement

    from .models import ShopReceipt, ShopReceiptLine

    if actor is None:
        raise ValidationError("Sign in to update receipt status.")

    if target_status not in {
        ShopReceiptStatus.ACTIVE,
        ShopReceiptStatus.CONFIRMED,
    }:
        raise ValidationError("Cancelled receipts can only reopen as pending or confirmed.")

    try:
        receipt = (
            ShopReceipt.objects.select_for_update()
            .select_related("shop")
            .prefetch_related("lines")
            .get(pk=receipt_id, shop=shop)
        )
    except ShopReceipt.DoesNotExist as exc:
        raise ValidationError("Receipt not found for this shop.") from exc

    if receipt.kind != ShopReceiptKind.SALE:
        raise ValidationError("Only sales receipts can be reopened here.")
    if receipt.status != ShopReceiptStatus.CANCELLED:
        raise ValidationError("Only cancelled receipts can be reopened.")

    lines = list(receipt.lines.all())
    pos = get_effective_pos_settings(shop)
    track_stock = bool(getattr(pos, "enable_stock_tracking", True))
    now = timezone.now()
    item_ids = {line.item_id for line in lines if line.item_id}
    items_by_id = Item.objects.select_for_update().filter(pk__in=item_ids).in_bulk()
    stock_by_item = {
        row.item_id: row
        for row in ShopStock.objects.select_for_update().filter(
            shop=shop, item_id__in=item_ids
        )
    }
    missing_stock_ids = [item_id for item_id in item_ids if item_id not in stock_by_item]
    if missing_stock_ids:
        ShopStock.objects.bulk_create(
            [
                ShopStock(shop=shop, item_id=item_id, quantity=0)
                for item_id in missing_stock_ids
            ],
            ignore_conflicts=True,
        )
        for row in ShopStock.objects.select_for_update().filter(
            shop=shop, item_id__in=missing_stock_ids
        ):
            stock_by_item[row.item_id] = row

    stocks_to_update = []
    items_to_update = []
    serials_to_update = []
    lines_to_update = []
    errors = []

    for line in lines:
        restore_qty = _qty(line.returned_quantity)
        serials = [
            str(s).strip()
            for s in (line.returned_serial_numbers or [])
            if str(s).strip()
        ]
        if serials and restore_qty <= 0:
            restore_qty = _qty(len(serials))
        if restore_qty > 0 and track_stock and line.item_id:
            item = items_by_id.get(line.item_id)
            stock = stock_by_item.get(line.item_id)
            if item is None:
                errors.append(f"“{line.item_name}”: stock record missing; cannot reopen.")
                continue
            item_enforces = getattr(item, "deduct_stock_on_sale", True)
            if item_enforces and stock is None:
                errors.append(f"“{line.item_name}”: stock record missing; cannot reopen.")
                continue
            available = _qty(stock.quantity) if stock is not None else _qty(0)
            if item_enforces and available < restore_qty:
                errors.append(
                    f"“{line.item_name}”: need {_qty_label(restore_qty)} in stock to "
                    f"reopen, but only {_qty_label(available)} available."
                )
                continue
            serial_objects = {}
            if serials:
                found = {
                    row.serial_number: row
                    for row in ItemSerial.objects.select_for_update().filter(
                        item_id=line.item_id,
                        serial_number__in=serials,
                    )
                }
                missing = [s for s in serials if s not in found]
                if missing:
                    errors.append(
                        f"“{line.item_name}”: serial not in the system "
                        f"({', '.join(missing[:5])}{'…' if len(missing) > 5 else ''})."
                    )
                    continue
                not_in_stock = [s for s in serials if not found[s].is_available]
                if not_in_stock:
                    errors.append(
                        f"“{line.item_name}”: serial already sold again "
                        f"({', '.join(not_in_stock[:5])}"
                        f"{'…' if len(not_in_stock) > 5 else ''}). Cannot reopen."
                    )
                    continue
                serial_objects = found
                for serial_no in serials:
                    obj = serial_objects[serial_no]
                    obj.is_available = False
                    obj.updated_at = now
                    serials_to_update.append(obj)

            if stock is not None:
                stock.quantity = available - restore_qty
                stock.updated_at = now
                item.stock = max(Decimal("0"), _qty(item.stock) - restore_qty)
                item.updated_at = now
                stocks_to_update.append(stock)
                items_to_update.append(item)
                record_store_receipt_movement(
                    actor=actor,
                    item=item,
                    quantity=restore_qty,
                    movement_type=StoreStockMovementType.OUT,
                    note=f"{receipt.receipt_number} · Reopen · {shop.name}",
                )

        line.returned_quantity = Decimal("0")
        line.returned_serial_numbers = []
        line.return_batches = []
        qty = _qty(line.quantity)
        line.line_total = (Decimal(line.unit_price or 0) * qty).quantize(Decimal("0.01"))
        lines_to_update.append(line)

    if errors:
        raise ValidationError(errors)

    if lines_to_update:
        ShopReceiptLine.objects.bulk_update(
            lines_to_update,
            [
                "returned_quantity",
                "returned_serial_numbers",
                "return_batches",
                "line_total",
            ],
        )
    if stocks_to_update:
        ShopStock.objects.bulk_update(
            stocks_to_update, ["quantity", "updated_at"]
        )
    if items_to_update:
        Item.objects.bulk_update(items_to_update, ["stock", "updated_at"])
    if serials_to_update:
        ItemSerial.objects.bulk_update(
            serials_to_update, ["is_available", "updated_at"]
        )

    subtotal = sum(
        (Decimal(line.unit_price or 0) * _qty(line.quantity)).quantize(Decimal("0.01"))
        for line in lines
    )
    tax_percent = Decimal(receipt.tax_percent or 0)
    tax_amount = (subtotal * tax_percent / Decimal("100")).quantize(Decimal("0.01"))
    total = (subtotal + tax_amount).quantize(Decimal("0.01"))
    cash_amount, mpesa_amount, card_amount, till_amount = (
        _sale_tender_for_total(receipt, total)
    )

    receipt.subtotal = subtotal
    receipt.tax_amount = tax_amount
    receipt.total = total
    receipt.cash_amount = cash_amount
    receipt.mpesa_amount = mpesa_amount
    receipt.card_amount = card_amount
    receipt.till_amount = till_amount
    receipt.amount_paid = total
    receipt.status = target_status
    receipt.return_payment_events = []
    receipt.last_returned_at = None
    receipt.last_returned_by = None
    receipt.save(
        update_fields=[
            "subtotal",
            "tax_amount",
            "total",
            "cash_amount",
            "mpesa_amount",
            "card_amount",
            "till_amount",
            "amount_paid",
            "status",
            "return_payment_events",
            "last_returned_at",
            "last_returned_by",
        ]
    )

    detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)
    label = "pending" if target_status == ShopReceiptStatus.ACTIVE else "confirmed"
    return {
        **detail,
        "ok": True,
        "message": f"Receipt {receipt.receipt_number} reopened as {label}.",
        "status": receipt.status,
        "status_label": receipt.get_status_display(),
    }


def _credit_paid_and_due(receipt) -> tuple[Decimal, Decimal]:
    total = Decimal(receipt.total or 0)
    paid = Decimal(receipt.amount_paid or 0)
    due = total - paid
    if due < 0:
        due = Decimal("0.00")
    return paid.quantize(Decimal("0.01")), due.quantize(Decimal("0.01"))


def credit_confirm_state(receipt) -> dict:
    """Confirm eligibility for a credit receipt (amount decides full vs partial)."""
    paid, due = _credit_paid_and_due(receipt)
    partially_paid = paid > 0 and due > 0
    fully_paid = due <= 0 and (paid > 0 or Decimal(receipt.total or 0) <= 0)
    if partially_paid:
        status_label = "Partial confirmation"
    elif receipt.status == ShopReceiptStatus.ACTIVE:
        status_label = "Pending"
    else:
        status_label = receipt.get_status_display()
    if fully_paid:
        notice = (
            "This credit is already fully paid. Confirming clears it and converts "
            "it to a confirmed sale."
        )
        clear_mode = "fully"
    elif partially_paid:
        notice = (
            f"Enter an amount up to KSh {due:,.2f}. "
            "A full balance clears and confirms the credit; a smaller amount "
            "records a partial confirmation."
        )
        clear_mode = "partially"
    else:
        notice = (
            f"Enter the amount received (due KSh {due:,.2f}). "
            "Confirm the full balance to clear the credit, or a smaller amount "
            "for a partial confirmation."
        )
        clear_mode = ""
    return {
        "paid": paid,
        "due": due,
        "fully_paid": fully_paid,
        "partially_paid": partially_paid,
        "status_label": status_label,
        "clears_on_confirm": True,
        "clear_mode": clear_mode,
        "confirm_notice": notice,
    }


def _credit_confirm_payload(receipt) -> dict:
    if getattr(receipt, "kind", None) != ShopReceiptKind.CREDIT:
        return {
            "is_credit": False,
            "is_partial_confirmation": False,
            "credit_clear_on_confirm": False,
            "credit_clear_mode": "",
            "credit_confirm_notice": "",
            "credit_due": "0.00",
            "amount_paid": str(Decimal(getattr(receipt, "amount_paid", 0) or 0)),
        }
    state = credit_confirm_state(receipt)
    return {
        "is_credit": True,
        "is_partial_confirmation": state["partially_paid"],
        # Pending credits can always open confirm; amount decides full vs partial.
        "credit_clear_on_confirm": True,
        "credit_clear_mode": state["clear_mode"],
        "credit_confirm_notice": state["confirm_notice"],
        "credit_due": str(state["due"]),
        "amount_paid": str(state["paid"]),
        "status_label": state["status_label"],
    }


def _receipt_can_confirm(receipt) -> bool:
    """Whether the Confirm action should appear (submit still enforces credit rules)."""
    if receipt.status not in {
        ShopReceiptStatus.ACTIVE,
        ShopReceiptStatus.CANCELLED,
        ShopReceiptStatus.PARTIAL_RETURN,
    }:
        return False
    if receipt.kind in {ShopReceiptKind.SALE, ShopReceiptKind.CREDIT}:
        return True
    return False


def _receipt_can_edit_confirm_status(receipt) -> bool:
    if receipt.status not in {
        ShopReceiptStatus.ACTIVE,
        ShopReceiptStatus.CONFIRMED,
        ShopReceiptStatus.CANCELLED,
        ShopReceiptStatus.PARTIAL_RETURN,
    }:
        return False
    if receipt.kind in {ShopReceiptKind.SALE, ShopReceiptKind.CREDIT}:
        return True
    return False


def _parse_confirm_credit_amount(raw, *, due: Decimal) -> Decimal:
    text = str(raw if raw is not None else "").strip()
    if not text:
        raise ValidationError("Enter the amount to confirm for this credit.")
    try:
        amount = Decimal(text).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError("Enter a valid confirm amount.") from exc
    if amount <= 0:
        raise ValidationError("Confirm amount must be greater than zero.")
    if amount > due:
        raise ValidationError(
            f"Confirm amount cannot exceed the balance due (KSh {due:,.2f})."
        )
    return amount


def independent_receipt_confirmation_enabled(*, pos=None) -> bool:
    """Whether confirm-receipts tracks each role's check separately."""
    row = pos or get_company_pos_settings()
    return bool(getattr(row, "enable_independent_receipt_confirmation", False))


def direct_receipt_confirm_enabled(*, pos=None) -> bool:
    """Whether confirm-receipts skips the review popup and staff code."""
    row = pos or get_company_pos_settings()
    return bool(getattr(row, "enable_direct_receipt_confirm", False))


def record_receipt_role_confirmation(*, receipt, actor):
    """Upsert the actor's role check on a receipt (independent mode)."""
    from .models import ShopReceiptRoleConfirmation

    obj, _created = ShopReceiptRoleConfirmation.objects.update_or_create(
        receipt=receipt,
        role=actor.role,
        defaults={"confirmed_by": actor},
    )
    return obj


def remove_receipt_role_confirmation(*, receipt, role) -> int:
    """Drop a role's check on a receipt; returns rows deleted."""
    deleted, _ = receipt.role_confirmations.filter(role=role).delete()
    return int(deleted)


def receipt_role_confirmation_rows(receipt) -> list[dict]:
    """Display rows for the per-role checks recorded on a receipt."""
    from employees.models import EmployeeRole

    checks = list(receipt.role_confirmations.all())
    role_labels = dict(EmployeeRole.choices)
    rows = []
    for check in checks:
        at = check.confirmed_at
        rows.append(
            {
                "role": check.role,
                "label": role_labels.get(check.role, check.role),
                "by": employee_display_name(check.confirmed_by),
                "at": (
                    timezone.localtime(at).strftime("%d %b %Y · %H:%M")
                    if at
                    else ""
                ),
            }
        )
    return rows


def _receipt_role_check_target(receipt) -> bool:
    """Receipts a role may independently check on confirm-receipts —
    the sale/credit kinds the page confirms (quotations/gifts/trades stay
    review-only there), while not cancelled."""
    return (
        receipt.kind in {ShopReceiptKind.SALE, ShopReceiptKind.CREDIT}
        and receipt.status != ShopReceiptStatus.CANCELLED
    )


def stamp_receipt_role_checks(payload: dict, *, profile, shop, receipt_id) -> dict:
    """Attach independent-confirmation fields to a detail payload's receipt —
    per-role checks, the viewer's own check state, and the simplified
    check-only flag for roles without analytics/finalize-receipts."""
    receipt = payload.get("receipt")
    if not isinstance(receipt, dict):
        return payload
    from employees.module_permissions import employee_may

    independent = independent_receipt_confirmation_enabled()
    receipt["independent_confirm"] = independent
    if not independent:
        return payload
    from .models import ShopReceipt

    obj = ShopReceipt.objects.filter(pk=receipt_id, shop=shop).first()
    checks = receipt_role_confirmation_rows(obj) if obj else []
    checked_roles = {check["role"] for check in checks}
    my_checked = profile is not None and profile.role in checked_roles
    can_finalize = profile is not None and employee_may(
        profile, "analytics", "finalize-receipts"
    )
    checkable = bool(obj and _receipt_role_check_target(obj))
    check_only = bool(checkable and not can_finalize and not my_checked)
    receipt["role_checks"] = checks
    receipt["my_role_checked"] = my_checked
    receipt["my_role_label"] = (
        profile.get_role_display()
        if profile is not None and hasattr(profile, "get_role_display")
        else ""
    )
    receipt["can_finalize"] = can_finalize
    receipt["check_only"] = check_only
    receipt["can_uncheck"] = my_checked
    if not can_finalize:
        # The Confirm button is the check action for non-authority roles —
        # offer it even on an already-confirmed receipt so late reviews
        # still register their tick.
        receipt["can_confirm"] = check_only
    return payload


@transaction.atomic
def confirm_receipt_review(
    *,
    shop: Shop,
    receipt_id: int,
    actor,
    mpesa_receipt_number: str = "",
    payment_at=None,
    amount=None,
    payment_method: str = "",
    cash_amount=None,
    mpesa_amount=None,
    card_amount=None,
    till_amount=None,
) -> dict:
    """Confirm-receipts page confirm honoring independent-confirmation mode.

    Off: identical to confirm_shop_receipt — the first confirm flips status.
    On: the authorising role's check is recorded first; only a profile
    holding analytics/finalize-receipts (shop cashier / IT support by
    default) also flips the real status — everyone else's confirm stays a
    per-role marker on the receipt.
    """
    from .models import ShopReceipt

    if not independent_receipt_confirmation_enabled():
        return confirm_shop_receipt(
            shop=shop,
            receipt_id=receipt_id,
            actor=actor,
            mpesa_receipt_number=mpesa_receipt_number,
            payment_at=payment_at,
            amount=amount,
            payment_method=payment_method,
            cash_amount=cash_amount,
            mpesa_amount=mpesa_amount,
            card_amount=card_amount,
            till_amount=till_amount,
        )

    try:
        receipt = ShopReceipt.objects.select_for_update().get(
            pk=receipt_id, shop=shop
        )
    except ShopReceipt.DoesNotExist as exc:
        raise ValidationError("Receipt not found for this shop.") from exc

    from employees.module_permissions import employee_may

    if employee_may(actor, "analytics", "finalize-receipts"):
        # Authority check: run the real confirm first so a failed confirm
        # leaves no stray tick, then record the role's marker on top.
        result = confirm_shop_receipt(
            shop=shop,
            receipt_id=receipt_id,
            actor=actor,
            mpesa_receipt_number=mpesa_receipt_number,
            payment_at=payment_at,
            amount=amount,
            payment_method=payment_method,
            cash_amount=cash_amount,
            mpesa_amount=mpesa_amount,
            card_amount=card_amount,
            till_amount=till_amount,
        )
        receipt.refresh_from_db()
        if _receipt_role_check_target(receipt):
            record_receipt_role_confirmation(receipt=receipt, actor=actor)
        return result

    if not _receipt_role_check_target(receipt):
        raise ValidationError(
            "This receipt cannot be checked here."
        )

    record_receipt_role_confirmation(receipt=receipt, actor=actor)
    detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)
    role_label = actor.get_role_display() if hasattr(actor, "get_role_display") else actor.role
    return {
        **detail,
        "ok": True,
        "checked_only": True,
        "message": (
            f"{receipt.receipt_number} checked as {role_label} — "
            "awaiting a final confirmation."
        ),
        "status": receipt.status,
        "status_label": receipt.get_status_display(),
    }


@transaction.atomic
def confirm_shop_receipt(
    *,
    shop: Shop,
    receipt_id: int,
    actor,
    mpesa_receipt_number: str = "",
    payment_at=None,
    amount=None,
    payment_method: str = "",
    cash_amount=None,
    mpesa_amount=None,
    card_amount=None,
    till_amount=None,
) -> dict:
    """Mark a pending sale as confirmed, or apply a credit confirm amount."""
    from .models import ShopReceipt

    if actor is None:
        raise ValidationError("Sign in to confirm receipts.")

    try:
        receipt = (
            ShopReceipt.objects.select_for_update()
            .select_related("created_by__user", "client", "shop")
            .get(pk=receipt_id, shop=shop)
        )
    except ShopReceipt.DoesNotExist as exc:
        raise ValidationError("Receipt not found for this shop.") from exc

    is_credit = receipt.kind == ShopReceiptKind.CREDIT
    is_gift = receipt.kind == ShopReceiptKind.GIFT
    if not (is_credit or is_gift) and receipt.kind != ShopReceiptKind.SALE:
        raise ValidationError(
            "Only sales, credits, and gifts can be confirmed."
        )

    if receipt.status == ShopReceiptStatus.CANCELLED:
        # Release lock; reopen re-locks the same row.
        receipt_pk = receipt.pk
        del receipt
        reopen_cancelled_shop_receipt(
            shop=shop,
            receipt_id=receipt_pk,
            actor=actor,
            target_status=ShopReceiptStatus.ACTIVE,
        )
        receipt = (
            ShopReceipt.objects.select_for_update()
            .select_related("created_by__user", "client", "shop")
            .get(pk=receipt_pk, shop=shop)
        )
        is_credit = receipt.kind == ShopReceiptKind.CREDIT
        is_gift = receipt.kind == ShopReceiptKind.GIFT
    elif receipt.status == ShopReceiptStatus.CONFIRMED and not is_credit:
        detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)
        return {
            **detail,
            "ok": True,
            "message": f"Receipt {receipt.receipt_number} is already confirmed.",
            "status": receipt.status,
            "status_label": receipt.get_status_display(),
            "mpesa_receipt_number": receipt.mpesa_receipt_number or "",
        }
    elif receipt.status not in {
        ShopReceiptStatus.ACTIVE,
        ShopReceiptStatus.PARTIAL_RETURN,
    }:
        raise ValidationError(
            "Only pending, cancelled, or partially returned receipts can be confirmed."
        )

    # A partially returned receipt keeps that status on confirm — the return
    # marker must survive so it still shows in the returns audit.
    keep_partial_return = receipt.status == ShopReceiptStatus.PARTIAL_RETURN

    ref = (mpesa_receipt_number or "").strip()[:40]
    existing_ref = (receipt.mpesa_receipt_number or "").strip()
    pos = get_effective_pos_settings(shop)
    require_details = bool(
        getattr(pos, "require_mpesa_reference_on_confirm", False)
    )
    # A reference only makes sense for M-Pesa/Card channels — a cash-only
    # confirm has nothing to reference.
    if is_credit:
        ref_method = (payment_method or "").strip().lower()
        ref_applies = ref_method in {"mpesa", "card", "till"} or (
            ref_method != "cash" and bool(ref or existing_ref)
        )
    else:
        confirm_method = (payment_method or "").strip().lower() or (
            receipt.payment_method or ""
        ).strip().lower()
        ref_applies = any(
            channel != "cash"
            for channel in payment_method_channels(confirm_method)
        )
    if (
        require_details
        and ref_applies
        and not ref
        and not existing_ref
        and not is_gift
    ):
        raise ValidationError(
            "Enter the reference number before confirming this receipt."
        )

    paid_at = payment_at
    if paid_at in (None, ""):
        paid_at = None
    elif not hasattr(paid_at, "tzinfo"):
        paid_at = _parse_delivery_payment_at(paid_at)
    elif timezone.is_naive(paid_at):
        paid_at = timezone.make_aware(paid_at, timezone.get_current_timezone())
    if require_details and paid_at is None and not is_gift:
        raise ValidationError(
            "Enter the payment date and time before confirming this receipt."
        )
    # No entered payment moment → treat the payment as happening now so the
    # "Paid (entered)" stamp is never blank on a confirmed receipt.
    if paid_at is None:
        paid_at = timezone.now()

    cleared_credit = False
    partial_credit = False
    if is_credit:
        state = credit_confirm_state(receipt)
        due = state["due"]
        if due <= 0:
            # Already fully paid — just clear/convert and confirm.
            apply_amount = Decimal("0.00")
        else:
            apply_amount = _parse_confirm_credit_amount(amount, due=due)
        method = (payment_method or "").strip().lower()
        if method not in {"cash", "mpesa", "card", "till"}:
            method = "mpesa" if ref or existing_ref else "cash"
        if apply_amount > 0:
            if method == "mpesa" and not pos_channel_enabled(pos, "mpesa"):
                raise ValidationError(
                    "M-Pesa payments are disabled for this company."
                )
            if method == "cash" and not pos_channel_enabled(pos, "cash"):
                raise ValidationError(
                    "Cash payments are disabled for this company."
                )
            if method == "card" and not pos_channel_enabled(pos, "card"):
                raise ValidationError(
                    "Card payments are disabled for this company."
                )
            if method == "till" and not pos_channel_enabled(pos, "till"):
                raise ValidationError(
                    "M-Pesa Till payments are disabled for this company."
                )
            from shops.credit_settlement import record_credit_collection

            cleared_credit = record_credit_collection(
                receipt,
                amount=apply_amount,
                payment_method=method,
                mpesa_receipt_number=ref,
                paid_at=paid_at,
            )
            # record_credit_collection saves; reload locked row for further updates.
            receipt = (
                ShopReceipt.objects.select_for_update()
                .select_related("created_by__user", "client", "shop")
                .get(pk=receipt.pk, shop=shop)
            )
            if receipt.client_id:
                try:
                    from shops.credit_audit import log_credit_payment

                    log_credit_payment(
                        client_id=receipt.client_id,
                        receipt=receipt,
                        amount=apply_amount,
                        payment_method=method,
                        actor=actor,
                        mpesa_receipt_number=ref,
                        occurred_at=paid_at,
                    )
                except Exception:
                    import logging

                    logging.getLogger(__name__).exception(
                        "Credit confirm payment audit failed for receipt %s",
                        receipt.pk,
                    )
                from communications.automations import maybe_send_credit_paid

                transaction.on_commit(
                    lambda: maybe_send_credit_paid(
                        receipt.client, amount=apply_amount, shop=shop
                    )
                )
        else:
            from shops.credit_settlement import convert_settled_credit_to_sale

            cleared_credit = convert_settled_credit_to_sale(
                receipt, paid_at=paid_at
            )
            if cleared_credit:
                receipt.save(
                    update_fields=[
                        "kind",
                        "payment_method",
                        "credit_due_date",
                        "cash_amount",
                        "mpesa_amount",
                        "card_amount",
                        "till_amount",
                        "settled_from_credit",
                        "converted_from_kind",
                        "confirmed_payment_at",
                    ]
                )

        if not cleared_credit and receipt.kind == ShopReceiptKind.CREDIT:
            # Partial confirmation — keep as open credit with updated paid balance.
            partial_credit = True
            if ref and not (receipt.mpesa_receipt_number or "").strip():
                receipt.mpesa_receipt_number = ref
                receipt.save(update_fields=["mpesa_receipt_number"])
            if paid_at is not None:
                receipt.confirmed_payment_at = paid_at
                receipt.save(update_fields=["confirmed_payment_at"])
            detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)
            paid_now, due_now = _credit_paid_and_due(receipt)
            return {
                **detail,
                "ok": True,
                "message": (
                    f"Credit {receipt.receipt_number} partially confirmed "
                    f"(paid KSh {paid_now:,.2f}, balance KSh {due_now:,.2f})."
                ),
                "status": receipt.status,
                "status_label": "Partial confirmation",
                "mpesa_receipt_number": receipt.mpesa_receipt_number or "",
                "cleared_credit": False,
                "partial_credit": True,
            }

        if not cleared_credit and receipt.kind != ShopReceiptKind.SALE:
            raise ValidationError("Could not clear this credit receipt.")

    receipt.status = (
        ShopReceiptStatus.PARTIAL_RETURN
        if keep_partial_return
        else ShopReceiptStatus.CONFIRMED
    )
    update_fields = ["status"]
    if not is_credit and not is_gift:
        # The confirmer may correct how the sale was paid (incl. card combos).
        method_key = (payment_method or "").strip().lower()
        if method_key:
            if method_key not in SALE_PAYMENT_METHODS:
                raise ValidationError("Choose an enabled payment method.")
            if not pos.payment_method_enabled(method_key):
                raise ValidationError(
                    "That payment method is not enabled for this shop."
                )
            total = Decimal(receipt.total or 0).quantize(Decimal("0.01"))
            channels = payment_method_channels(method_key)
            receipt.cash_amount = Decimal("0.00")
            receipt.mpesa_amount = Decimal("0.00")
            receipt.card_amount = Decimal("0.00")
            receipt.till_amount = Decimal("0.00")
            if len(channels) == 1:
                setattr(receipt, f"{channels[0]}_amount", total)
            else:
                split = _parse_confirm_payment_split(
                    channels,
                    {
                        "cash": cash_amount,
                        "mpesa": mpesa_amount,
                        "card": card_amount,
                        "till": till_amount,
                    },
                    total=total,
                )
                for channel in channels:
                    setattr(receipt, f"{channel}_amount", split[channel])
            receipt.payment_method = method_key
            update_fields += [
                "payment_method",
                "cash_amount",
                "mpesa_amount",
                "card_amount",
                "till_amount",
            ]
    if cleared_credit:
        for field in (
            "kind",
            "payment_method",
            "credit_due_date",
            "cash_amount",
            "mpesa_amount",
            "card_amount",
            "till_amount",
            "settled_from_credit",
            "converted_from_kind",
        ):
            if field not in update_fields:
                update_fields.append(field)
    # Only overwrite when the user provided a reference — a gift is a free
    # issue, so it never takes a payment reference or a paid moment.
    if ref and not is_gift:
        receipt.mpesa_receipt_number = ref
        update_fields.append("mpesa_receipt_number")
    # Keep payment moment on confirmed_payment_at; leave created_at as print time.
    if paid_at is not None and not is_gift:
        receipt.confirmed_payment_at = paid_at
        update_fields.append("confirmed_payment_at")
    receipt.save(update_fields=update_fields)

    detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)
    message = f"Receipt {receipt.receipt_number} confirmed."
    if cleared_credit:
        message = (
            f"Credit {receipt.receipt_number} cleared fully and confirmed as a sale."
        )
    return {
        **detail,
        "ok": True,
        "message": message,
        "status": receipt.status,
        "status_label": receipt.get_status_display(),
        "mpesa_receipt_number": receipt.mpesa_receipt_number or "",
        "cleared_credit": cleared_credit,
        "partial_credit": partial_credit,
    }


# Receipt kinds that can be swapped on the confirm-receipts modal. Trades are
# excluded — they carry settlement/stock machinery that can't be relabelled.
KIND_CHANGE_TYPES = {
    ShopReceiptKind.SALE,
    ShopReceiptKind.CREDIT,
    ShopReceiptKind.GIFT,
    ShopReceiptKind.QUOTATION,
}


def _receipt_kind_change_deduct_stock(*, shop: Shop, receipt, actor, now) -> None:
    """Deduct stock when a quotation (no stock move) becomes a stocked kind."""
    from items.models import (
        Item,
        ItemSerial,
        ShopStock,
        StockOutReason,
        StoreStockMovementType,
    )
    from items.store_stock_services import record_store_receipt_movement

    pos_settings = get_effective_pos_settings(shop)
    if not getattr(pos_settings, "enable_stock_tracking", True):
        return
    lines = list(receipt.lines.all().select_related("item"))
    item_ids = [line.item_id for line in lines if line.item_id]
    if not item_ids:
        return
    items_by_id = Item.objects.select_for_update().filter(pk__in=item_ids).in_bulk()
    stock_by_item = {
        row.item_id: row
        for row in ShopStock.objects.select_for_update().filter(
            shop=shop, item_id__in=item_ids
        )
    }
    missing_stock_ids = [
        item_id for item_id in item_ids if item_id not in stock_by_item
    ]
    if missing_stock_ids:
        ShopStock.objects.bulk_create(
            [
                ShopStock(shop=shop, item_id=item_id, quantity=0)
                for item_id in missing_stock_ids
            ],
            ignore_conflicts=True,
        )
        for row in ShopStock.objects.select_for_update().filter(
            shop=shop, item_id__in=missing_stock_ids
        ):
            stock_by_item[row.item_id] = row

    serial_rows = list(
        ItemSerial.objects.select_for_update().filter(
            item_id__in=item_ids,
            serial_number__in=[
                serial
                for line in lines
                for serial in (line.remaining_serial_numbers or [])
            ],
        )
    )
    serials_by_item = {}
    for serial in serial_rows:
        serials_by_item.setdefault((serial.item_id, serial.serial_number), serial)

    stocks_to_update = []
    items_to_update = []
    serials_to_update = []
    for line in lines:
        item = items_by_id.get(line.item_id) if line.item_id else None
        if item is None:
            continue
        qty = line.remaining_quantity
        if qty <= 0:
            continue
        stock = stock_by_item.get(item.pk)
        if stock is not None:
            stock.quantity -= qty
            stock.updated_at = now
            stocks_to_update.append(stock)
        item.stock = max(0, _qty(item.stock) - qty)
        item.updated_at = now
        items_to_update.append(item)
        record_store_receipt_movement(
            actor=actor,
            item=item,
            quantity=qty,
            movement_type=StoreStockMovementType.OUT,
            reason=(
                StockOutReason.GIFT
                if receipt.kind == ShopReceiptKind.GIFT
                else ""
            ),
            note=(
                f"{receipt.receipt_number} · "
                f"{receipt.get_kind_display()} · {shop.name}"
            ),
        )
        for serial_no in line.remaining_serial_numbers or []:
            obj = serials_by_item.get((item.pk, str(serial_no).strip()))
            if obj is None:
                continue
            obj.is_available = False
            obj.updated_at = now
            serials_to_update.append(obj)
    if stocks_to_update:
        ShopStock.objects.bulk_update(stocks_to_update, ["quantity", "updated_at"])
    if items_to_update:
        Item.objects.bulk_update(items_to_update, ["stock", "updated_at"])
    if serials_to_update:
        ItemSerial.objects.bulk_update(
            serials_to_update, ["is_available", "updated_at"]
        )


def _receipt_kind_change_restock(*, shop: Shop, receipt, actor, now) -> None:
    """Return every remaining line to stock when a receipt becomes a quotation."""
    from items.models import (
        Item,
        ItemSerial,
        ShopStock,
        StoreStockMovementType,
    )
    from items.services import apply_stock_in_average_cost
    from items.store_stock_services import record_store_receipt_movement

    pos_settings = get_effective_pos_settings(shop)
    if not getattr(pos_settings, "enable_stock_tracking", True):
        return
    lines = list(receipt.lines.all().select_related("item"))
    item_ids = [line.item_id for line in lines if line.item_id]
    if not item_ids:
        return
    items_by_id = Item.objects.select_for_update().filter(pk__in=item_ids).in_bulk()
    stock_by_item = {
        row.item_id: row
        for row in ShopStock.objects.select_for_update().filter(
            shop=shop, item_id__in=item_ids
        )
    }
    missing_stock_ids = [
        item_id for item_id in item_ids if item_id not in stock_by_item
    ]
    if missing_stock_ids:
        ShopStock.objects.bulk_create(
            [
                ShopStock(shop=shop, item_id=item_id, quantity=0)
                for item_id in missing_stock_ids
            ],
            ignore_conflicts=True,
        )
        for row in ShopStock.objects.select_for_update().filter(
            shop=shop, item_id__in=missing_stock_ids
        ):
            stock_by_item[row.item_id] = row

    serial_rows = list(
        ItemSerial.objects.select_for_update().filter(
            item_id__in=item_ids,
            serial_number__in=[
                serial
                for line in lines
                for serial in (line.remaining_serial_numbers or [])
            ],
        )
    )
    serials_by_item = {}
    for serial in serial_rows:
        serials_by_item.setdefault((serial.item_id, serial.serial_number), serial)

    stocks_to_update = []
    items_to_update = []
    serials_to_update = []
    for line in lines:
        item = items_by_id.get(line.item_id) if line.item_id else None
        if item is None:
            continue
        qty = line.remaining_quantity
        if qty <= 0:
            continue
        stock = stock_by_item.get(item.pk)
        if stock is not None:
            apply_stock_in_average_cost(
                stock,
                qty=qty,
                unit_cost=Decimal(line.unit_cost or 0),
            )
            stock.quantity += qty
            stock.updated_at = now
            stocks_to_update.append(stock)
        item.stock = _qty(item.stock) + qty
        item.updated_at = now
        items_to_update.append(item)
        record_store_receipt_movement(
            actor=actor,
            item=item,
            quantity=qty,
            movement_type=StoreStockMovementType.IN,
            note=(
                f"{receipt.receipt_number} · Converted to quotation · "
                f"{shop.name}"
            ),
        )
        for serial_no in line.remaining_serial_numbers or []:
            obj = serials_by_item.get((item.pk, str(serial_no).strip()))
            if obj is None:
                continue
            obj.is_available = True
            obj.shop = shop
            obj.updated_at = now
            serials_to_update.append(obj)
    if stocks_to_update:
        ShopStock.objects.bulk_update(stocks_to_update, ["quantity", "updated_at"])
    if items_to_update:
        Item.objects.bulk_update(items_to_update, ["stock", "updated_at"])
    if serials_to_update:
        ItemSerial.objects.bulk_update(
            serials_to_update, ["is_available", "shop", "updated_at"]
        )


@transaction.atomic
def change_shop_receipt_kind(
    *,
    shop: Shop,
    receipt_id: int,
    actor,
    target: str,
    credit_due_date=None,
    payment_method: str = "",
    cash_amount=None,
    mpesa_amount=None,
    card_amount=None,
    till_amount=None,
    mpesa_receipt_number: str = "",
    payment_at=None,
    client_name=None,
    client_phone=None,
) -> dict:
    """Convert a pending sale/credit receipt to another receipt kind."""
    from .models import ShopReceipt

    if actor is None:
        raise ValidationError("Sign in to change receipt types.")

    target_kind = (target or "").strip().lower()
    if target_kind not in KIND_CHANGE_TYPES:
        raise ValidationError(
            "Choose sale, credit, gift, or quotation as the new receipt type."
        )

    try:
        receipt = (
            ShopReceipt.objects.select_for_update()
            .select_related("created_by__user", "client", "shop")
            .prefetch_related("lines")
            .get(pk=receipt_id, shop=shop)
        )
    except ShopReceipt.DoesNotExist as exc:
        raise ValidationError("Receipt not found for this shop.") from exc

    if receipt.status != ShopReceiptStatus.ACTIVE:
        raise ValidationError(
            "Only pending receipts can change type — confirmed, cancelled, or "
            "partially returned receipts must be reverted first."
        )
    if receipt.kind not in KIND_CHANGE_TYPES:
        raise ValidationError("This receipt type cannot be changed here.")
    source_kind = receipt.kind
    if target_kind == source_kind:
        detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)
        return {
            **detail,
            "ok": True,
            "message": (
                f"Receipt {receipt.receipt_number} is already "
                f"{receipt.get_kind_display()}."
            ),
            "status": receipt.status,
            "status_label": receipt.get_status_display(),
        }

    if (
        source_kind == ShopReceiptKind.CREDIT
        and target_kind != ShopReceiptKind.SALE
        and Decimal(receipt.amount_paid or 0) > 0
    ):
        raise ValidationError(
            "This credit already has payments — confirm it to a sale or "
            "return it instead of changing its type."
        )
    if (
        source_kind == ShopReceiptKind.GIFT
        and target_kind == ShopReceiptKind.SALE
    ):
        # A gift is a free issue — confirming it keeps it a gift; only a
        # credit converts into a sale once it is paid.
        raise ValidationError("A gift cannot be converted to a sale.")

    pos = get_effective_pos_settings(shop)
    now = timezone.now()
    ref = (mpesa_receipt_number or "").strip()[:40]

    paid_at = payment_at
    if paid_at in (None, ""):
        paid_at = None
    elif not hasattr(paid_at, "tzinfo"):
        paid_at = _parse_delivery_payment_at(paid_at)
    elif timezone.is_naive(paid_at):
        paid_at = timezone.make_aware(paid_at, timezone.get_current_timezone())

    # Client details can be refreshed on any conversion. Credit and
    # quotation targets need them whenever client data collection is on —
    # the same rules checkout applies to those kinds.
    new_client_name = (receipt.client_name or "").strip().upper()
    new_client_phone = (receipt.client_phone or "").strip()
    client_obj = receipt.client
    client_fields_changed = False
    if bool(getattr(pos, "enable_client_data", True)):
        posted_client = client_name is not None or client_phone is not None
        if client_name is not None:
            new_client_name = (client_name or "").strip().upper()
        if client_phone is not None:
            new_client_phone = (client_phone or "").strip()
        if new_client_phone:
            if not _normalize_phone(new_client_phone):
                raise ValidationError(
                    "Enter a valid Kenyan phone number "
                    "(e.g. 07XX XXX XXX or +2547XXXXXXXX)."
                )
            new_client_phone = format_kenya_phone(new_client_phone)
        if getattr(pos, "require_client_phone", False) and not new_client_phone:
            raise ValidationError(
                "Enter the client phone number before completing."
            )
        if getattr(pos, "require_client_name", False) and not new_client_name:
            raise ValidationError(
                "Enter the client full name before completing."
            )
        if target_kind in {ShopReceiptKind.CREDIT, ShopReceiptKind.QUOTATION}:
            if not new_client_name and not new_client_phone:
                raise ValidationError(
                    "Enter a client name, a phone number, or both for "
                    "credit and quotation."
                )
            if target_kind == ShopReceiptKind.CREDIT:
                from communications.automations import credit_whatsapp_required

                if credit_whatsapp_required() and not new_client_phone:
                    raise ValidationError(
                        "Enter the client phone number so the credit sale "
                        "can be sent on WhatsApp."
                    )
        if posted_client:
            client_fields_changed = (
                new_client_name != (receipt.client_name or "").strip().upper()
                or new_client_phone != (receipt.client_phone or "").strip()
            )
        if client_fields_changed:
            client_obj = None
            if new_client_phone:
                if new_client_name:
                    client_obj = upsert_client(
                        full_name=new_client_name,
                        phone=new_client_phone,
                        profile=actor,
                    )
                elif target_kind == ShopReceiptKind.CREDIT:
                    client_obj = find_client_by_phone(new_client_phone)
                    if client_obj is None:
                        client_obj = upsert_client(
                            full_name="CUSTOMER",
                            phone=new_client_phone,
                            profile=actor,
                        )
                else:
                    client_obj = find_client_by_phone(new_client_phone)

    if target_kind == ShopReceiptKind.SALE:
        # Converting into a sale confirms it — payment details are required.
        require_details = bool(
            getattr(pos, "require_mpesa_reference_on_confirm", False)
        )
        method = (payment_method or "").strip().lower()
        if source_kind == ShopReceiptKind.CREDIT:
            if method not in {"cash", "mpesa", "card", "till"}:
                raise ValidationError("Choose cash, M-Pesa, card, or M-Pesa Till.")
            if not pos_channel_enabled(pos, method):
                raise ValidationError(
                    f"{CHANNEL_LABELS.get(method, method)} payments are "
                    "disabled for this company."
                )
            ref_applies = method != "cash"
            if require_details and ref_applies and not ref and not (
                receipt.mpesa_receipt_number or ""
            ).strip():
                raise ValidationError(
                    "Enter the reference number before converting this credit."
                )
            if require_details and paid_at is None:
                raise ValidationError(
                    "Enter the payment date and time before converting "
                    "this credit."
                )
            from shops.credit_settlement import record_credit_collection

            due = credit_confirm_state(receipt)["due"]
            if due > 0:
                record_credit_collection(
                    receipt,
                    amount=due,
                    payment_method=method,
                    mpesa_receipt_number=ref,
                    paid_at=paid_at,
                )
                receipt = (
                    ShopReceipt.objects.select_for_update()
                    .select_related("created_by__user", "client", "shop")
                    .get(pk=receipt.pk, shop=shop)
                )
                if receipt.client_id:
                    try:
                        from shops.credit_audit import log_credit_payment

                        log_credit_payment(
                            client_id=receipt.client_id,
                            receipt=receipt,
                            amount=due,
                            payment_method=method,
                            actor=actor,
                            mpesa_receipt_number=ref,
                            occurred_at=paid_at,
                        )
                    except Exception:
                        import logging

                        logging.getLogger(__name__).exception(
                            "Credit payment audit failed for receipt %s",
                            receipt.pk,
                        )
                    from communications.automations import (
                        maybe_send_credit_paid,
                    )

                    transaction.on_commit(
                        lambda: maybe_send_credit_paid(
                            receipt.client, amount=due, shop=shop
                        )
                    )
            else:
                from shops.credit_settlement import (
                    convert_settled_credit_to_sale,
                )

                converted = convert_settled_credit_to_sale(
                    receipt, paid_at=paid_at
                )
            update_fields = ["status"]
            if receipt.kind != ShopReceiptKind.SALE:
                receipt.kind = ShopReceiptKind.SALE
                update_fields.append("kind")
            if due <= 0 and converted:
                for field in (
                    "payment_method",
                    "cash_amount",
                    "mpesa_amount",
                    "card_amount",
                    "till_amount",
                    "credit_due_date",
                    "settled_from_credit",
                ):
                    if field not in update_fields:
                        update_fields.append(field)
        else:
            if method not in SALE_PAYMENT_METHODS:
                raise ValidationError("Choose an enabled payment method.")
            if not pos.payment_method_enabled(method):
                raise ValidationError(
                    "That payment method is not enabled for this shop."
                )
            channels = payment_method_channels(method)
            ref_applies = any(channel != "cash" for channel in channels)
            if require_details and ref_applies and not ref and not (
                receipt.mpesa_receipt_number or ""
            ).strip():
                raise ValidationError(
                    "Enter the reference number before converting "
                    "this receipt."
                )
            if require_details and paid_at is None:
                raise ValidationError(
                    "Enter the payment date and time before converting "
                    "this receipt."
                )
            total = Decimal(receipt.total or 0).quantize(Decimal("0.01"))
            receipt.cash_amount = Decimal("0.00")
            receipt.mpesa_amount = Decimal("0.00")
            receipt.card_amount = Decimal("0.00")
            receipt.till_amount = Decimal("0.00")
            if len(channels) == 1:
                setattr(receipt, f"{channels[0]}_amount", total)
            else:
                split = _parse_confirm_payment_split(
                    channels,
                    {
                        "cash": cash_amount,
                        "mpesa": mpesa_amount,
                        "card": card_amount,
                        "till": till_amount,
                    },
                    total=total,
                )
                for channel in channels:
                    setattr(receipt, f"{channel}_amount", split[channel])
            receipt.kind = ShopReceiptKind.SALE
            receipt.payment_method = method
            update_fields = [
                "status",
                "kind",
                "payment_method",
                "cash_amount",
                "mpesa_amount",
                "card_amount",
                "till_amount",
            ]
        if source_kind == ShopReceiptKind.QUOTATION:
            _receipt_kind_change_deduct_stock(
                shop=shop, receipt=receipt, actor=actor, now=now
            )
        receipt.converted_from_kind = source_kind
        if "converted_from_kind" not in update_fields:
            update_fields.append("converted_from_kind")
        receipt.status = ShopReceiptStatus.CONFIRMED
        if ref:
            receipt.mpesa_receipt_number = ref
            if "mpesa_receipt_number" not in update_fields:
                update_fields.append("mpesa_receipt_number")
        receipt.confirmed_payment_at = paid_at if paid_at is not None else now
        if "confirmed_payment_at" not in update_fields:
            update_fields.append("confirmed_payment_at")
        if client_fields_changed:
            receipt.client = client_obj
            receipt.client_name = new_client_name
            receipt.client_phone = new_client_phone
            update_fields += ["client", "client_name", "client_phone"]
        receipt.save(update_fields=update_fields)
        detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)
        return {
            **detail,
            "ok": True,
            "message": (
                f"Receipt {receipt.receipt_number} converted to a sale "
                "and confirmed."
            ),
            "status": receipt.status,
            "status_label": receipt.get_status_display(),
            "mpesa_receipt_number": receipt.mpesa_receipt_number or "",
        }

    update_fields = [
        "kind",
        "payment_method",
        "cash_amount",
        "mpesa_amount",
        "card_amount",
        "till_amount",
        "mpesa_receipt_number",
        "amount_paid",
        "settled_from_credit",
        "converted_from_kind",
    ]
    receipt.kind = target_kind
    receipt.payment_method = ShopPaymentMethod.NONE
    receipt.cash_amount = Decimal("0.00")
    receipt.mpesa_amount = Decimal("0.00")
    receipt.card_amount = Decimal("0.00")
    receipt.till_amount = Decimal("0.00")
    receipt.mpesa_receipt_number = ""
    receipt.amount_paid = Decimal("0.00")
    receipt.settled_from_credit = False
    receipt.converted_from_kind = source_kind

    if source_kind == ShopReceiptKind.QUOTATION:
        # Quotation stock was never deducted — deduct it for the new kind.
        _receipt_kind_change_deduct_stock(
            shop=shop, receipt=receipt, actor=actor, now=now
        )
    elif target_kind == ShopReceiptKind.QUOTATION:
        # Quotations don't move stock — return the receipt's lines to stock.
        _receipt_kind_change_restock(
            shop=shop, receipt=receipt, actor=actor, now=now
        )

    if target_kind == ShopReceiptKind.CREDIT:
        due_date = None
        raw_due = str(credit_due_date or "").strip()
        if raw_due:
            try:
                from datetime import date

                due_date = date.fromisoformat(raw_due)
            except ValueError:
                raise ValidationError("Enter a valid payment due date.")
            if due_date < timezone.localdate():
                raise ValidationError("Payment due date cannot be in the past.")
        receipt.credit_due_date = due_date
        receipt.confirmed_payment_at = None
        update_fields += ["credit_due_date", "confirmed_payment_at"]
        message = f"Receipt {receipt.receipt_number} converted to a credit."
    elif target_kind == ShopReceiptKind.GIFT:
        # Gifts issue free of charge and are confirmed on creation.
        receipt.credit_due_date = None
        receipt.status = ShopReceiptStatus.CONFIRMED
        update_fields += ["credit_due_date", "status"]
        message = (
            f"Receipt {receipt.receipt_number} converted to a gift "
            "and confirmed."
        )
    else:
        receipt.credit_due_date = None
        receipt.confirmed_payment_at = None
        update_fields += ["credit_due_date", "confirmed_payment_at"]
        message = f"Receipt {receipt.receipt_number} converted to a quotation."

    if client_fields_changed:
        receipt.client = client_obj
        receipt.client_name = new_client_name
        receipt.client_phone = new_client_phone
        update_fields += ["client", "client_name", "client_phone"]

    receipt.save(update_fields=update_fields)

    if target_kind == ShopReceiptKind.CREDIT and receipt.client_id:
        from shops.credit_audit import log_credit_receipt_issued

        log_credit_receipt_issued(receipt=receipt)

    detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)
    return {
        **detail,
        "ok": True,
        "message": message,
        "status": receipt.status,
        "status_label": receipt.get_status_display(),
    }


@transaction.atomic
def set_confirm_receipt_status(
    *,
    shop: Shop,
    receipt_id: int,
    actor,
    status: str,
    mpesa_receipt_number: str = "",
    payment_at=None,
    amount=None,
    payment_method: str = "",
    cash_amount=None,
    mpesa_amount=None,
    card_amount=None,
    till_amount=None,
) -> dict:
    """Set a sales/credit receipt status from confirm-receipts."""
    from .models import ShopReceipt

    if actor is None:
        raise ValidationError("Sign in to update receipt status.")

    target = _resolve_confirm_receipt_status(status)

    try:
        receipt = (
            ShopReceipt.objects.select_for_update()
            .select_related("shop")
            .get(pk=receipt_id, shop=shop)
        )
    except ShopReceipt.DoesNotExist as exc:
        raise ValidationError("Receipt not found for this shop.") from exc

    if receipt.kind == ShopReceiptKind.CREDIT:
        if target != ShopReceiptStatus.CONFIRMED:
            raise ValidationError(
                "Credits are confirmed with an amount here "
                "(full balance clears; a smaller amount is a partial confirmation)."
            )
        # Fall through to confirm_shop_receipt below after releasing this lock path.
    elif receipt.kind not in (
        ShopReceiptKind.SALE,
        ShopReceiptKind.GIFT,
    ):
        raise ValidationError(
            "Only sales, credits, and gifts can change status here."
        )

    current = receipt.status
    if current == ShopReceiptStatus.PARTIAL_RETURN and target not in {
        ShopReceiptStatus.CANCELLED,
        ShopReceiptStatus.CONFIRMED,
    }:
        raise ValidationError(
            "Partially returned receipts can only be confirmed or fully cancelled here."
        )

    if target == ShopReceiptStatus.CONFIRMED and (
        independent_receipt_confirmation_enabled()
    ):
        # Independent mode routes every confirm through the review wrapper so
        # a role's check registers even when the shared status already matches.
        receipt_pk = receipt.pk
        del receipt
        return confirm_receipt_review(
            shop=shop,
            receipt_id=receipt_pk,
            actor=actor,
            mpesa_receipt_number=mpesa_receipt_number,
            payment_at=payment_at,
            amount=amount,
            payment_method=payment_method,
            cash_amount=cash_amount,
            mpesa_amount=mpesa_amount,
            card_amount=card_amount,
            till_amount=till_amount,
        )

    if current == target:
        detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)
        return {
            **detail,
            "ok": True,
            "message": f"Receipt {receipt.receipt_number} is already {receipt.get_status_display().lower()}.",
            "status": receipt.status,
            "status_label": receipt.get_status_display(),
        }

    receipt_pk = receipt.pk
    del receipt

    if target == ShopReceiptStatus.CONFIRMED:
        return confirm_receipt_review(
            shop=shop,
            receipt_id=receipt_pk,
            actor=actor,
            mpesa_receipt_number=mpesa_receipt_number,
            payment_at=payment_at,
            amount=amount,
            payment_method=payment_method,
            cash_amount=cash_amount,
            mpesa_amount=mpesa_amount,
            card_amount=card_amount,
            till_amount=till_amount,
        )

    if target == ShopReceiptStatus.CANCELLED:
        return cancel_pending_shop_receipt(
            shop=shop, receipt_id=receipt_pk, actor=actor
        )

    # target == pending (ACTIVE)
    if current == ShopReceiptStatus.CONFIRMED:
        # Reverting a confirmed sale is held to the same elevated toggle as
        # returns/cancels — confirm-receipts alone may not undo it.
        from employees.module_permissions import ensure_employee_may

        ensure_employee_may(
            actor,
            "analytics",
            "return-receipts",
            message="You do not have permission to change confirmed receipts.",
        )
        locked = ShopReceipt.objects.select_for_update().get(pk=receipt_pk, shop=shop)
        locked.status = ShopReceiptStatus.ACTIVE
        locked.save(update_fields=["status"])
        # A fresh confirmation cycle — per-role checks restart too.
        locked.role_confirmations.all().delete()
        detail = get_shop_receipt_detail(shop=shop, receipt_id=locked.pk)
        return {
            **detail,
            "ok": True,
            "message": f"Receipt {locked.receipt_number} set back to pending.",
            "status": locked.status,
            "status_label": locked.get_status_display(),
        }
    if current == ShopReceiptStatus.CANCELLED:
        return reopen_cancelled_shop_receipt(
            shop=shop,
            receipt_id=receipt_pk,
            actor=actor,
            target_status=ShopReceiptStatus.ACTIVE,
        )
    raise ValidationError("That status change is not allowed.")


@transaction.atomic
def cancel_pending_shop_receipt(*, shop: Shop, receipt_id: int, actor) -> dict:
    """Cancel a sales receipt from confirm-receipts (restock remaining sale lines)."""
    from .models import ShopReceipt

    if actor is None:
        raise ValidationError("Sign in to cancel receipts.")

    # Cancelling restocks the remaining lines — the same capability as
    # returning a receipt, so it follows the "Return receipt" toggle.
    from employees.module_permissions import ensure_employee_may

    ensure_employee_may(
        actor,
        "analytics",
        "return-receipts",
        message="You do not have permission to cancel receipts.",
    )

    try:
        receipt = (
            ShopReceipt.objects.select_for_update()
            .select_related("shop")
            .prefetch_related("lines")
            .get(pk=receipt_id, shop=shop)
        )
    except ShopReceipt.DoesNotExist as exc:
        raise ValidationError("Receipt not found for this shop.") from exc

    if receipt.kind != ShopReceiptKind.SALE:
        raise ValidationError("Only sales receipts can be cancelled here.")

    if receipt.status == ShopReceiptStatus.CANCELLED:
        detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)
        return {
            **detail,
            "ok": True,
            "message": f"Receipt {receipt.receipt_number} is already cancelled.",
            "status": receipt.status,
            "status_label": receipt.get_status_display(),
        }

    if receipt.status not in {
        ShopReceiptStatus.ACTIVE,
        ShopReceiptStatus.CONFIRMED,
        ShopReceiptStatus.PARTIAL_RETURN,
    }:
        raise ValidationError(
            "Only pending, confirmed, or partially returned receipts can be cancelled here."
        )

    # A cancelled receipt ends the check cycle — drop per-role confirmations.
    receipt.role_confirmations.all().delete()

    lines_payload = []
    for line in receipt.lines.all():
        remaining = line.remaining_quantity
        if remaining <= 0:
            continue
        serials = list(line.remaining_serial_numbers or [])
        entry = {"line_id": line.pk, "quantity": remaining}
        if serials:
            entry["serial_numbers"] = serials
        lines_payload.append(entry)

    if not lines_payload:
        receipt.status = ShopReceiptStatus.CANCELLED
        receipt.last_returned_at = timezone.now()
        receipt.last_returned_by = actor
        receipt.save(
            update_fields=["status", "last_returned_at", "last_returned_by"]
        )
        detail = get_shop_receipt_detail(shop=shop, receipt_id=receipt.pk)
        return {
            **detail,
            "ok": True,
            "message": f"Receipt {receipt.receipt_number} cancelled.",
            "status": receipt.status,
            "status_label": receipt.get_status_display(),
        }

    # Release the lock before the nested return path re-locks the same row.
    receipt_pk = receipt.pk
    del receipt
    return return_shop_receipt_items(
        shop=shop,
        receipt_id=receipt_pk,
        payload={"lines": lines_payload, "reason": "Receipt cancelled"},
        actor=actor,
    )

