from decimal import Decimal, InvalidOperation
import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, OuterRef, Subquery
from django.db.models.deletion import ProtectedError

from employees.countries import COUNTRY_DIAL_CODES

from .models import (
    Item,
    ItemComboComponent,
    ItemSerial,
    ItemSerialStatus,
    ShopItemPrice,
    ShopStock,
    StockEntrySource,
    StockMovement,
    StockMovementLine,
    StockMovementType,
    StockRequestStatus,
    StockOutReason,
    StockPaymentStatus,
    Supplier,
)

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
PHONE_RE = re.compile(r"^[\d\s\-()]{7,20}$")
VALID_DIAL_CODES = {country["dial"] for country in COUNTRY_DIAL_CODES}
ISO_BY_DIAL = {country["dial"]: country["iso"] for country in COUNTRY_DIAL_CODES}


def _normalize_phone_digits(phone: str) -> str:
    return re.sub(r"\D+", "", phone or "")


def _normalize_national_phone(phone: str, dial: str = "") -> str:
    digits = _normalize_phone_digits(phone)
    cc = _normalize_phone_digits(dial)
    if cc and digits.startswith(cc) and len(digits) > len(cc):
        digits = digits[len(cc) :]
    digits = digits.lstrip("0")
    return digits[:9]


def item_text_search_q(query: str):
    """
    Build an Item text filter that prefers indexed name/category.

    Multi-word queries avoid scanning description (TEXT) on every token — that
    path dominated stock-catalog search latency.
    """
    from django.db.models import Q

    phrase = (query or "").strip()
    tokens = [t for t in phrase.lower().split() if t]
    if not tokens:
        return Q()
    if len(tokens) == 1:
        token = tokens[0]
        return (
            Q(name__icontains=token)
            | Q(category__icontains=token)
            | Q(description__icontains=token)
        )
    token_q = Q()
    for token in tokens:
        token_q &= Q(name__icontains=token) | Q(category__icontains=token)
    return Q(name__icontains=phrase) | token_q


def _paginate_queryset(qs, *, page: int, page_size: int):
    """Slice pagination with a single COUNT (avoids Django Paginator's second count)."""
    total = qs.count()
    offset = (page - 1) * page_size
    items = list(qs[offset : offset + page_size])
    has_more = offset + page_size < total
    return {
        "total": total,
        "page": page,
        "items": items,
        "has_more": has_more,
        "next_page": page + 1 if has_more else None,
    }


def _money_cost(value) -> Decimal:
    try:
        amount = Decimal(str(value if value is not None else 0))
    except (InvalidOperation, TypeError, ValueError):
        amount = Decimal("0")
    if amount < 0:
        amount = Decimal("0")
    return amount.quantize(Decimal("0.01"))


_QTY_QUANTUM = Decimal("0.001")
_ZERO_QTY = Decimal("0.000")


def _quantize_qty(value) -> Decimal:
    try:
        amount = Decimal(str(value if value is not None else 0))
    except (InvalidOperation, TypeError, ValueError):
        amount = _ZERO_QTY
    if amount < 0:
        amount = _ZERO_QTY
    return amount.quantize(_QTY_QUANTUM)


def _format_qty(value) -> str:
    """JSON/UI-friendly qty string without trailing zeros."""
    text = format(_quantize_qty(value), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _parse_qty(raw_value: str, label: str = "Quantity") -> Decimal:
    value = (raw_value or "").strip()
    if not value:
        raise ValidationError(f"{label} is required.")
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise ValidationError(f"Enter a valid {label.lower()}.") from exc
    if amount <= 0:
        raise ValidationError(f"{label} must be greater than zero.")
    # Reject more than 3 decimal places before quantize rounding hides them.
    if amount != amount.quantize(_QTY_QUANTUM):
        raise ValidationError(f"{label} allows up to 3 decimal places.")
    return amount.quantize(_QTY_QUANTUM)


def weighted_average_cost(
    *,
    old_qty,
    old_avg,
    in_qty,
    in_price,
) -> Decimal:
    """Blend existing average cost with an incoming quantity at a unit price."""
    old_q = _quantize_qty(old_qty)
    new_q = _quantize_qty(in_qty)
    old_avg_dec = _money_cost(old_avg)
    in_price_dec = _money_cost(in_price)
    if new_q <= 0:
        return old_avg_dec
    if old_q <= 0:
        return in_price_dec
    total_qty = old_q + new_q
    blended = (old_avg_dec * old_q) + (in_price_dec * new_q)
    return (blended / total_qty).quantize(Decimal("0.01"))


def apply_stock_in_average_cost(shop_stock: ShopStock, *, qty, unit_cost) -> Decimal:
    """
    Update shop stock weighted average for an inbound quantity.

    Expects ``shop_stock.quantity`` to be the on-hand qty *before* the inbound add.
    Zero/missing unit cost leaves the existing average unchanged so unpriced
    stock-ins do not dilute COGS.
    """
    qty = _quantize_qty(qty)
    unit = _money_cost(unit_cost)
    current = _money_cost(getattr(shop_stock, "average_cost", 0))
    if qty <= 0 or unit <= 0:
        return current
    old_qty = _quantize_qty(shop_stock.quantity)
    new_avg = weighted_average_cost(
        old_qty=old_qty,
        old_avg=current,
        in_qty=qty,
        in_price=unit,
    )
    shop_stock.average_cost = new_avg
    return new_avg


def resolve_sale_unit_cost(
    shop_stock: ShopStock | None, *, fallback=None, sell_ceiling=None
) -> Decimal:
    """Unit cost to stamp on a sale/credit line.

    Prefers shop weighted average, then last non-zero buy. Values above the
    item's list/selling price are treated as implausible (often an invoice total
    typed as a unit cost) and skipped.
    """
    last = _money_cost(fallback)
    avg = (
        _money_cost(getattr(shop_stock, "average_cost", 0))
        if shop_stock is not None
        else Decimal("0.00")
    )
    ceiling = _money_cost(sell_ceiling)

    def _plausible(amount: Decimal) -> bool:
        if amount <= 0:
            return False
        if ceiling > 0 and amount > ceiling:
            return False
        return True

    if _plausible(avg):
        return avg
    if _plausible(last):
        return last
    return Decimal("0.00")


def _effective_in_unit_cost(buying_price, qty, sell_ceiling=None) -> Decimal:
    """Unit buy for WAC. Drops zeros; splits likely invoice totals by qty."""
    buy = _money_cost(buying_price)
    units = _quantize_qty(qty)
    ceiling = _money_cost(sell_ceiling)
    if buy <= 0 or units <= 0:
        return Decimal("0.00")
    if ceiling > 0 and buy > ceiling:
        if units > 1:
            unit = (buy / units).quantize(Decimal("0.01"))
            if unit > 0 and unit <= ceiling:
                return unit
        return Decimal("0.00")
    return buy


def _stock_movement_has_entry_source_column() -> bool:
    """True when items_stockmovement.entry_source exists (after migration 0029)."""
    from django.db import connection

    table = StockMovement._meta.db_table
    with connection.cursor() as cursor:
        columns = {
            col.name
            for col in connection.introspection.get_table_description(cursor, table)
        }
    return "entry_source" in columns


def recalc_shop_stock_average_costs(*, shop_id=None, item_ids=None) -> dict:
    """
    Rebuild ShopStock.average_cost from non-zero stock-in unit buying prices.

    Unpriced ins are ignored. Buys above list price are treated as invoice totals
    when qty > 1. Shops with no priced ins inherit the latest plausible buy
    from any shop.
    """
    stock_qs = ShopStock.objects.all().only(
        "id", "shop_id", "item_id", "average_cost"
    )
    line_qs = StockMovementLine.objects.filter(
        buying_price__isnull=False,
        buying_price__gt=0,
        movement__movement_type=StockMovementType.IN,
    )
    # entry_source is added in items.0029 — skip the exclude on older schemas.
    if _stock_movement_has_entry_source_column():
        line_qs = line_qs.exclude(
            movement__entry_source=StockEntrySource.CUSTOMER_RETURN
        )
    if shop_id is not None:
        stock_qs = stock_qs.filter(shop_id=shop_id)
    if item_ids is not None:
        ids = [int(pk) for pk in item_ids if pk]
        stock_qs = stock_qs.filter(item_id__in=ids)
        line_qs = line_qs.filter(item_id__in=ids)

    stock_item_ids = set(stock_qs.values_list("item_id", flat=True))
    line_item_ids = set(line_qs.values_list("item_id", flat=True))
    item_ids = stock_item_ids | line_item_ids
    sell_ceiling_by_item = {}
    for pk, shop_price, min_price in Item.objects.filter(pk__in=item_ids).values_list(
        "pk", "shop_price", "minimum_selling_price"
    ):
        if shop_price and shop_price > 0:
            sell_ceiling_by_item[pk] = shop_price
        elif min_price and min_price > 0:
            sell_ceiling_by_item[pk] = min_price
    for item_id, price in ShopItemPrice.objects.filter(
        item_id__in=item_ids
    ).values_list("item_id", "price"):
        if price and price > sell_ceiling_by_item.get(item_id, 0):
            sell_ceiling_by_item[item_id] = price

    wac_by_shop_item: dict[tuple[int, int], tuple[Decimal, Decimal]] = {}
    last_by_item: dict[int, Decimal] = {}
    lines = line_qs.order_by("movement__created_at", "id").values_list(
        "movement__shop_id", "item_id", "quantity", "buying_price"
    )
    for sid, iid, qty, buy in lines.iterator():
        unit = _effective_in_unit_cost(buy, qty, sell_ceiling_by_item.get(iid))
        if unit <= 0:
            continue
        units = _quantize_qty(qty)
        key = (int(sid), int(iid))
        old_qty, old_avg = wac_by_shop_item.get(
            key, (_ZERO_QTY, Decimal("0.00"))
        )
        new_avg = weighted_average_cost(
            old_qty=old_qty, old_avg=old_avg, in_qty=units, in_price=unit
        )
        wac_by_shop_item[key] = (old_qty + units, new_avg)
        last_by_item[int(iid)] = unit

    updated = 0
    unchanged = 0
    to_update = []
    for row in stock_qs.iterator():
        key = (int(row.shop_id), int(row.item_id))
        if key in wac_by_shop_item:
            new_avg = wac_by_shop_item[key][1]
        else:
            new_avg = last_by_item.get(int(row.item_id), Decimal("0.00"))
        new_avg = _money_cost(new_avg)
        if _money_cost(row.average_cost) == new_avg:
            unchanged += 1
            continue
        row.average_cost = new_avg
        to_update.append(row)
        updated += 1
        if len(to_update) >= 500:
            ShopStock.objects.bulk_update(to_update, ["average_cost"])
            to_update = []
    if to_update:
        ShopStock.objects.bulk_update(to_update, ["average_cost"])
    return {"updated": updated, "unchanged": unchanged}


def last_buying_prices_for_items(item_ids, *, prefer_shop_id=None) -> dict:
    """
    Latest stock-in buying price per item via subqueries (one Item query).
    Prefer prices from prefer_shop_id when provided, then fall back to any shop.
    """
    ids = [int(pk) for pk in item_ids if pk]
    if not ids:
        return {}

    def _latest_subquery(*, shop_id=None):
        qs = StockMovementLine.objects.filter(
            item_id=OuterRef("pk"),
            buying_price__isnull=False,
            buying_price__gt=0,
            movement__movement_type=StockMovementType.IN,
        )
        if _stock_movement_has_entry_source_column():
            qs = qs.exclude(
                movement__entry_source=StockEntrySource.CUSTOMER_RETURN
            )
        if shop_id is not None:
            qs = qs.filter(movement__shop_id=shop_id)
        return qs.order_by("-movement__created_at", "-id").values("buying_price")[:1]

    annotations = {"any_last_buy": Subquery(_latest_subquery())}
    if prefer_shop_id is not None:
        annotations["shop_last_buy"] = Subquery(
            _latest_subquery(shop_id=prefer_shop_id)
        )

    result = {}
    value_fields = ("pk", "shop_last_buy", "any_last_buy") if prefer_shop_id is not None else (
        "pk",
        "any_last_buy",
    )
    for row in Item.objects.filter(pk__in=ids).annotate(**annotations).values_list(
        *value_fields
    ):
        if prefer_shop_id is not None:
            item_id, shop_price, any_price = row
            price = shop_price if shop_price is not None else any_price
        else:
            item_id, price = row
        if price is not None:
            result[item_id] = price
    return result


def session_average_buying_prices_for_items(item_ids, shop_ids=None) -> dict:
    """Qty-weighted average buying cost from on-hand shop stock.

    Uses ``ShopStock.average_cost`` for the current inventory session. When no
    positive stock average exists, falls back to the latest stock-in buying price.
    """
    from decimal import Decimal

    ids = [int(pk) for pk in (item_ids or []) if pk]
    if not ids:
        return {}

    stock_qs = ShopStock.objects.filter(item_id__in=ids, average_cost__gt=0)
    if shop_ids:
        stock_qs = stock_qs.filter(shop_id__in=list(shop_ids))

    totals: dict[int, list] = {}
    for item_id, qty, avg_cost in stock_qs.values_list(
        "item_id", "quantity", "average_cost"
    ):
        units = _quantize_qty(qty)
        cost = _money_cost(avg_cost)
        if cost <= 0:
            continue
        weight = units if units > 0 else Decimal("1")
        bucket = totals.setdefault(item_id, [Decimal("0"), _ZERO_QTY])
        bucket[0] += cost * weight
        bucket[1] += weight

    result = {}
    for item_id, (cost_sum, weight_sum) in totals.items():
        if weight_sum <= 0:
            continue
        result[item_id] = (cost_sum / weight_sum).quantize(Decimal("0.01"))

    missing = [pk for pk in ids if pk not in result]
    if missing:
        for item_id, price in last_buying_prices_for_items(missing).items():
            result[item_id] = _money_cost(price)

    return result


def build_stock_catalog_page(
    *,
    shop_id=None,
    shop_ids=None,
    requested_from_shop_id=None,
    mode: str = "in",
    q: str = "",
    page=1,
    page_size=48,
    include_suspended: bool = False,
    include_totals: bool = True,
):
    """
    Paginated stock matrix rows for buy-stock / stock-management action modes
    and current-stock (view) mode.
    """
    from django.db.models import Sum

    from shops.models import Shop

    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = int(page_size or 48)
    except (TypeError, ValueError):
        page_size = 48
    # Allow a larger page for one-shot buy-stock preloads (client-side filter).
    page_size = min(max(page_size, 12), 500)
    mode = (mode or "in").strip().lower()
    if mode not in ("in", "out", "request", "view"):
        mode = "in"

    qs = (
        Item.objects.filter(is_combo=False)
        .only(
            "id",
            "category",
            "name",
            "description",
            "track_serial_number",
            "is_suspended",
            "shop_price",
            "minimum_selling_price",
            "use_individual_shop_prices",
            "low_stock_notify",
        )
        .order_by("category", "name")
    )
    if not include_suspended:
        qs = qs.filter(is_suspended=False)

    query = (q or "").strip()
    if query:
        qs = qs.filter(item_text_search_q(query))

    page_data = _paginate_queryset(qs, page=page, page_size=page_size)
    total = page_data["total"]
    items = page_data["items"]
    has_more = page_data["has_more"]
    next_page = page_data["next_page"]
    page = page_data["page"]
    item_ids = [item.pk for item in items]

    # Multi-shop matrix for view and for in/out/request when shop_ids are provided.
    # shop_ids=[] means no shops (do not fall back to every active shop).
    multi_shop_modes = {"view", "in", "out", "request"}
    use_multi_shop = mode in multi_shop_modes and (
        shop_ids is not None or (mode == "view" and not shop_id)
    )
    view_shop_ids = []
    if use_multi_shop:
        if shop_id and not shop_ids:
            view_shop_ids = [int(shop_id)]
        elif shop_ids is not None:
            view_shop_ids = [int(sid) for sid in shop_ids if sid]
        else:
            view_shop_ids = []

    shop_qty_map = {}
    from_qty_map = {}
    multi_qty_map = {}
    multi_cost_map = {}
    unit_cost_map = {}
    alert_map: dict[int, dict] = {}
    if item_ids and shop_id and not use_multi_shop:
        for item_id, qty, avg_cost, alert_at, alert_manual in (
            ShopStock.objects.filter(
                shop_id=shop_id, item_id__in=item_ids
            ).values_list(
                "item_id",
                "quantity",
                "average_cost",
                "low_stock_threshold",
                "low_stock_manual",
            )
        ):
            shop_qty_map[item_id] = qty
            unit_cost_map[item_id] = avg_cost
            alert_map[item_id] = {
                int(shop_id): {"threshold": alert_at, "manual": alert_manual}
            }
    if item_ids and requested_from_shop_id:
        from_qty_map = {
            item_id: qty
            for item_id, qty in ShopStock.objects.filter(
                shop_id=requested_from_shop_id, item_id__in=item_ids
            ).values_list("item_id", "quantity")
        }
    if item_ids and view_shop_ids:
        for item_id, sid, qty, avg_cost, alert_at, alert_manual in (
            ShopStock.objects.filter(
                shop_id__in=view_shop_ids, item_id__in=item_ids
            ).values_list(
                "item_id",
                "shop_id",
                "quantity",
                "average_cost",
                "low_stock_threshold",
                "low_stock_manual",
            )
        ):
            multi_qty_map.setdefault(item_id, {})[sid] = _quantize_qty(qty)
            multi_cost_map.setdefault(item_id, {})[sid] = avg_cost
            alert_map.setdefault(item_id, {})[sid] = {
                "threshold": alert_at,
                "manual": alert_manual,
            }

    # Health column (view mode): per-shop alert state per row. A notified item
    # is low where qty sits at/below that shop's Alert at — manual thresholds
    # directly, unset rows use the weekly-average (same rules as the
    # low-stock alerts / settings table). Cells with hidden quantities stay
    # out of the rollup so the badge never leaks a hidden count.
    health_shop_ids = (
        list(view_shop_ids)
        if use_multi_shop
        else ([int(shop_id)] if shop_id else [])
    )
    health_shop_names = {}
    health_usage = {}
    if mode == "view" and item_ids and health_shop_ids:
        health_shop_names = {
            shop.pk: shop.name
            for shop in Shop.objects.filter(pk__in=health_shop_ids).only(
                "id", "name"
            )
        }
        if any(item.low_stock_notify for item in items):
            health_usage = weekly_usage_avg_by_item_shop(
                item_ids, health_shop_ids
            )

    last_buying = {}
    if mode == "in" and item_ids:
        last_buying = last_buying_prices_for_items(
            item_ids, prefer_shop_id=shop_id
        )

    price_map_by_item: dict[int, dict] = {}
    if item_ids:
        for item_id, sid, price in ShopItemPrice.objects.filter(
            item_id__in=item_ids
        ).values_list("item_id", "shop_id", "price"):
            price_map_by_item.setdefault(item_id, {})[sid] = price

    shops_meta = []
    if view_shop_ids:
        shops_by_id = {
            shop.pk: shop
            for shop in Shop.objects.filter(pk__in=view_shop_ids).only("id", "name")
        }
        for sid in view_shop_ids:
            shop = shops_by_id.get(sid)
            if shop:
                shops_meta.append({"id": shop.pk, "name": shop.name})

    from shops.services import HIDDEN_STOCK_LABEL, item_stock_is_hidden, stock_hide_state

    hide_state = stock_hide_state()
    rows = []
    for item in items:
        description = (item.description or "").strip()
        if len(description) > 120:
            description = description[:117].rstrip() + "..."
        price = last_buying.get(item.pk)
        item_price_map = price_map_by_item.get(item.pk) or {}
        override = (
            item_price_map.get(int(shop_id))
            if shop_id and item.use_individual_shop_prices
            else None
        )
        selling = item.resolve_list_price(override)
        row = {
            "id": item.pk,
            "name": item.name,
            "category": item.category,
            "description": description,
            "shop_qty": _format_qty(shop_qty_map.get(item.pk, 0)),
            "requested_from_qty": _format_qty(from_qty_map.get(item.pk, 0)),
            "track_serial": bool(item.track_serial_number),
            "is_suspended": bool(item.is_suspended),
            "last_buying_price": (
                format(price, "f") if price is not None else None
            ),
            "unit_cost": (
                format(unit_cost_map[item.pk], "f")
                if item.pk in unit_cost_map
                else None
            ),
            "selling_price": format(selling, "f") if selling else None,
        }
        if use_multi_shop:
            quantities = [
                _format_qty(multi_qty_map.get(item.pk, {}).get(sid, 0))
                for sid in view_shop_ids
            ]
            row["shop_quantities"] = quantities
            row["row_total"] = _format_qty(
                sum(
                    (_quantize_qty(q) for q in quantities),
                    _ZERO_QTY,
                )
            )
            if len(view_shop_ids) == 1:
                row["shop_qty"] = quantities[0] if quantities else "0"
            selling_prices = []
            for sid in view_shop_ids:
                shop_override = (
                    item_price_map.get(int(sid))
                    if item.use_individual_shop_prices
                    else None
                )
                selling_prices.append(
                    format(item.resolve_list_price(shop_override), "f")
                )
            row["selling_prices"] = selling_prices
            row["shop_costs"] = [
                format(multi_cost_map.get(item.pk, {}).get(sid) or 0, "f")
                for sid in view_shop_ids
            ]
        if use_multi_shop:
            hidden_by_shop = [
                item_stock_is_hidden(
                    item.pk, item.category, hide_state, shop_id=sid
                )
                for sid in view_shop_ids
            ]
            hidden = any(hidden_by_shop)
            row["stock_hidden_by_shop"] = hidden_by_shop
        else:
            hidden = item_stock_is_hidden(
                item.pk, item.category, hide_state, shop_id=shop_id
            )
            row["stock_hidden_by_shop"] = [hidden] if shop_id else []
        row["stock_hidden"] = hidden
        if mode == "view":
            notify = bool(item.low_stock_notify)
            states = []
            low_names = []
            item_alerts = alert_map.get(item.pk) or {}
            for index, sid in enumerate(health_shop_ids):
                if not notify:
                    states.append("off")
                    continue
                hidden_cell = (
                    hidden_by_shop[index] if use_multi_shop else hidden
                )
                if hidden_cell:
                    states.append(None)
                    continue
                stored = item_alerts.get(sid)
                if stored is None:
                    # No ShopStock row — the alert system only iterates
                    # existing stock rows, so a shop without one can't be low.
                    states.append("ok")
                    continue
                if stored["manual"]:
                    threshold = int(stored["threshold"] or 0)
                else:
                    threshold = threshold_from_weekly_avg(
                        health_usage.get((item.pk, sid), 0)
                    )
                qty = (
                    multi_qty_map.get(item.pk, {}).get(sid)
                    if use_multi_shop
                    else shop_qty_map.get(item.pk)
                ) or _ZERO_QTY
                if _quantize_qty(qty) <= threshold:
                    states.append("low")
                    low_names.append(
                        health_shop_names.get(sid) or "Shop"
                    )
                else:
                    states.append("ok")
            if not notify:
                row["health"] = "off"
                row["health_label"] = "Off"
                row["health_title"] = "Low stock alerts off for this item."
            elif low_names:
                row["health"] = "low"
                row["health_label"] = "Low now"
                row["health_title"] = (
                    f"Low at {', '.join(low_names)} — at or below the "
                    "low-stock alert."
                )
            else:
                row["health"] = "ok"
                row["health_label"] = "Watching"
                row["health_title"] = (
                    "Low stock alerts on — above the alert level at every "
                    "shop shown."
                )
            row["shop_health"] = states
            if use_multi_shop and row.get("shop_quantities") is not None:
                quantities = row["shop_quantities"]
                row["shop_quantities"] = [
                    None if hidden_by_shop[index] else quantities[index]
                    for index in range(len(view_shop_ids))
                ]
                if any(hidden_by_shop):
                    row["row_total"] = None
            elif hidden:
                row["shop_qty"] = None
                row["requested_from_qty"] = None
        rows.append(row)

    total_units = 0
    if include_totals:
        if shop_id and not use_multi_shop:
            total_units = (
                ShopStock.objects.filter(
                    shop_id=shop_id, item__is_suspended=False
                ).aggregate(
                    total=Sum("quantity")
                )["total"]
                or 0
            )
        elif view_shop_ids:
            total_units = (
                ShopStock.objects.filter(
                    shop_id__in=view_shop_ids, item__is_suspended=False
                ).aggregate(
                    total=Sum("quantity")
                )["total"]
                or 0
            )

    return {
        "ok": True,
        "mode": mode,
        "total": total,
        "page": page,
        "page_size": page_size,
        "has_more": has_more,
        "next_page": next_page,
        "total_units": (
            HIDDEN_STOCK_LABEL
            if mode == "view" and hide_state["active"]
            else _format_qty(total_units)
        ),
        "stock_numbers_hidden": bool(hide_state["active"]),
        "items": rows,
        "q": query,
        "shop_id": shop_id,
        "requested_from_shop_id": requested_from_shop_id,
        "shops": shops_meta,
        "show_all_shops": use_multi_shop and len(view_shop_ids) > 1,
        "editable_matrix": mode in ("in", "out", "request") and use_multi_shop,
    }


def _combo_component_rows(item, legs=None):
    """Edit-modal payload for a combo: each leg's item, qty, and list price."""
    if not getattr(item, "is_combo", False):
        return []
    if legs is None:
        legs = item.combo_components.select_related("component")
    rows = []
    for leg in legs:
        component = leg.component
        if component is None:
            continue
        rows.append(
            {
                "id": component.pk,
                "name": component.name,
                "qty": format(leg.qty.normalize(), "f"),
                "price": f"{component.resolve_list_price(None):.2f}",
            }
        )
    return rows


def _item_management_row(
    item,
    *,
    active_shops,
    prices_list,
    item_shop_map,
    item_sold_map,
    stock_rows,
    combo_components=None,
):
    description = (item.description or "").strip()
    if not item.use_individual_shop_prices or not prices_list:
        shop_price_display = f"KSh {item.shop_price:.2f}"
    else:
        low = min(prices_list)
        high = max(prices_list)
        shop_price_display = (
            f"KSh {low:.2f}" if low == high else f"KSh {low:.2f} – {high:.2f}"
        )
    shop_price_rows = []
    for shop in active_shops:
        override = item_shop_map.get(shop.pk)
        resolved = (
            item.resolve_list_price(override)
            if override is not None
            else item.resolve_list_price(None)
        )
        shop_price_rows.append(
            {
                "shop_id": shop.pk,
                "shop_name": shop.name,
                "price": f"{resolved:.2f}",
                "is_sold": item_sold_map.get(shop.pk, True),
            }
        )
    shop_prices = {str(row["shop_id"]): row["price"] for row in shop_price_rows}
    sold_shops = {str(row["shop_id"]): row["is_sold"] for row in shop_price_rows}
    image_url = item.public_image_url()

    from shops.services import (
        HIDDEN_STOCK_LABEL,
        item_stock_is_hidden,
        stock_hide_state,
    )

    hide_state = stock_hide_state()
    stock_total = _ZERO_QTY
    stock_hidden = False
    for row in stock_rows:
        stock_total += _quantize_qty(row["quantity"])
        if item_stock_is_hidden(
            item.pk, item.category, hide_state, shop_id=row["shop_id"]
        ):
            row["hidden"] = True
            row["display"] = HIDDEN_STOCK_LABEL
            stock_hidden = True
        else:
            row["hidden"] = False
            row["display"] = row["quantity"]
    stock_display = (
        HIDDEN_STOCK_LABEL if stock_hidden else _format_qty(stock_total)
    )

    return {
        "id": item.pk,
        "name": item.name,
        "category": item.category,
        "description": description,
        "minimum_selling_price": f"{item.minimum_selling_price:.2f}",
        "shop_price": f"{item.shop_price:.2f}",
        "shop_price_display": shop_price_display,
        "pricing_mode": (
            "individual" if item.use_individual_shop_prices else "single"
        ),
        "shop_prices": shop_prices,
        "shop_price_rows": shop_price_rows,
        "sold_shops": sold_shops,
        "track_serial": bool(item.track_serial_number),
        "is_combo": bool(getattr(item, "is_combo", False)),
        "combo_components": _combo_component_rows(item, legs=combo_components),
        "is_suspended": bool(item.is_suspended),
        "image_url": image_url,
        "stock_rows": stock_rows,
        "stock_display": stock_display,
        "stock_hidden": stock_hidden,
    }


def build_item_management_row(item, *, shops=None):
    """Single row payload in the same shape as the paged management catalog."""
    active_shops = list(shops) if shops is not None else _active_shops()
    allowed_shop_ids = {shop.pk for shop in active_shops}

    prices_list = []
    item_shop_map = {}
    item_sold_map = {}
    for shop_id, price, is_sold in ShopItemPrice.objects.filter(
        item_id=item.pk
    ).values_list("shop_id", "price", "is_sold"):
        if allowed_shop_ids and shop_id not in allowed_shop_ids:
            continue
        prices_list.append(price)
        item_shop_map[shop_id] = price
        item_sold_map[shop_id] = is_sold

    stock_rows = []
    for stock in (
        ShopStock.objects.filter(item_id=item.pk, quantity__gt=0)
        .select_related("shop")
        .order_by("shop__name")
    ):
        if allowed_shop_ids and stock.shop_id not in allowed_shop_ids:
            continue
        stock_rows.append(
            {
                "shop_id": stock.shop_id,
                "shop_name": stock.shop.name,
                "quantity": format(stock.quantity.normalize(), "f"),
            }
        )

    return _item_management_row(
        item,
        active_shops=active_shops,
        prices_list=prices_list,
        item_shop_map=item_shop_map,
        item_sold_map=item_sold_map,
        stock_rows=stock_rows,
    )


def build_item_management_catalog_page(
    *, q: str = "", page=1, page_size=48, sort="category", shops=None
):
    """Paginated item-management rows with shop price display fields."""
    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = int(page_size or 48)
    except (TypeError, ValueError):
        page_size = 48
    page_size = min(max(page_size, 12), 96)

    sort_key = (sort or "category").strip().lower()
    if sort_key not in {"category", "name"}:
        sort_key = "category"
    order_by = ("name", "category") if sort_key == "name" else ("category", "name")

    qs = (
        Item.objects.filter(is_suspended=False)
        .only(
            "id",
            "category",
            "name",
            "description",
            "minimum_selling_price",
            "shop_price",
            "use_individual_shop_prices",
            "track_serial_number",
            "is_combo",
            "is_suspended",
            "image",
        )
        .order_by(*order_by)
    )

    query = (q or "").strip()
    if query:
        qs = qs.filter(item_text_search_q(query))

    page_data = _paginate_queryset(qs, page=page, page_size=page_size)
    total = page_data["total"]
    items = page_data["items"]
    has_more = page_data["has_more"]
    next_page = page_data["next_page"]
    page = page_data["page"]
    item_ids = [item.pk for item in items]
    active_shops = list(shops) if shops is not None else _active_shops()
    allowed_shop_ids = {shop.pk for shop in active_shops}

    prices_list_by_item = {}
    prices_map_by_item = {}
    sold_map_by_item = {}
    if item_ids:
        for item_id, shop_id, price, is_sold in ShopItemPrice.objects.filter(
            item_id__in=item_ids
        ).values_list("item_id", "shop_id", "price", "is_sold"):
            if allowed_shop_ids and shop_id not in allowed_shop_ids:
                continue
            prices_list_by_item.setdefault(item_id, []).append(price)
            prices_map_by_item.setdefault(item_id, {})[shop_id] = price
            sold_map_by_item.setdefault(item_id, {})[shop_id] = is_sold

    stock_rows_by_item = {}
    if item_ids:
        stock_qs = (
            ShopStock.objects.filter(item_id__in=item_ids, quantity__gt=0)
            .select_related("shop")
            .order_by("shop__name")
        )
        for stock in stock_qs:
            if allowed_shop_ids and stock.shop_id not in allowed_shop_ids:
                continue
            stock_rows_by_item.setdefault(stock.item_id, []).append(
                {
                    "shop_id": stock.shop_id,
                    "shop_name": stock.shop.name,
                    "quantity": format(stock.quantity.normalize(), "f"),
                }
            )

    combo_legs_by_item = {}
    if item_ids:
        for leg in ItemComboComponent.objects.filter(
            combo_id__in=item_ids
        ).select_related("component"):
            combo_legs_by_item.setdefault(leg.combo_id, []).append(leg)

    rows = [
        _item_management_row(
            item,
            active_shops=active_shops,
            prices_list=prices_list_by_item.get(item.pk) or [],
            item_shop_map=prices_map_by_item.get(item.pk) or {},
            item_sold_map=sold_map_by_item.get(item.pk) or {},
            stock_rows=stock_rows_by_item.get(item.pk) or [],
            combo_components=combo_legs_by_item.get(item.pk),
        )
        for item in items
    ]

    return {
        "ok": True,
        "total": total,
        "page": page,
        "page_size": page_size,
        "has_more": has_more,
        "next_page": next_page,
        "shops": [
            {"id": shop.pk, "name": shop.name} for shop in active_shops
        ],
        "items": rows,
        "q": query,
        "sort": sort_key,
    }


def search_available_serials(
    *,
    item_id,
    shop_id,
    query: str = "",
    exclude=None,
    limit: int = 10,
    match: str = "contains",
):
    from django.db.models import Case, IntegerField, Value, When
    from django.db.models.functions import Right, Upper

    try:
        item_pk = int(item_id)
        shop_pk = int(shop_id)
    except (TypeError, ValueError):
        return []

    qs = ItemSerial.objects.filter(
        item_id=item_pk,
        item__is_suspended=False,
        shop_id=shop_pk,
        is_available=True,
    )

    exclude = [str(value or "").strip().upper() for value in (exclude or []) if value]
    if exclude:
        qs = qs.exclude(serial_number__in=exclude)

    query = (query or "").strip().upper()
    match_mode = (match or "contains").strip().lower()
    if query:
        if match_mode in ("last4", "endswith", "suffix"):
            # Progressive last-4: match serials whose final 4 chars contain what was typed
            # (not only exact endswith), closest matches first.
            qs = qs.annotate(_suffix=Upper(Right("serial_number", 4))).filter(
                _suffix__contains=query
            ).annotate(
                _rank=Case(
                    When(_suffix=query, then=Value(0)),
                    When(_suffix__startswith=query, then=Value(1)),
                    When(serial_number__iendswith=query, then=Value(2)),
                    default=Value(3),
                    output_field=IntegerField(),
                )
            ).order_by("_rank", "serial_number")
        else:
            qs = qs.filter(serial_number__icontains=query).annotate(
                _rank=Case(
                    When(serial_number__iexact=query, then=Value(0)),
                    When(serial_number__istartswith=query, then=Value(1)),
                    When(serial_number__iendswith=query, then=Value(2)),
                    default=Value(3),
                    output_field=IntegerField(),
                )
            ).order_by("_rank", "serial_number")
    else:
        qs = qs.order_by("serial_number")

    return list(qs.values_list("serial_number", flat=True)[:limit])


def check_serials_already_in_stock(*, item_id, serials) -> dict[str, dict]:
    """Return map of SERIAL -> {shop_id, shop_name} for units already available."""
    try:
        item_pk = int(item_id)
    except (TypeError, ValueError):
        return {}

    wanted = []
    seen = set()
    for raw in serials or []:
        serial = str(raw or "").strip().upper()
        if not serial or serial in seen:
            continue
        seen.add(serial)
        wanted.append(serial)
        # Keep the endpoint cheap for live typing / paste floods.
        if len(wanted) >= 12:
            break
    if not wanted:
        return {}

    rows = ItemSerial.objects.filter(
        item_id=item_pk,
        serial_number__in=wanted,
        is_available=True,
    ).values("serial_number", "shop_id", "shop__name")
    found = {}
    for row in rows:
        found[row["serial_number"]] = {
            "shop_id": row["shop_id"],
            "shop_name": (row["shop__name"] or "") if row["shop_id"] else "",
        }
    return found


SERIAL_AVAILABLE_STATUSES = frozenset(
    {ItemSerialStatus.IN_STOCK, ItemSerialStatus.RETURNED}
)


def _serial_status_key(value) -> str:
    return str(value or "").strip().upper()


def _adjust_serial_shop_stock(serial: ItemSerial, *, delta: int, unit_cost=0) -> None:
    """Move shop + item qty by one when a serial's availability is corrected."""
    if delta == 0 or serial.shop_id is None or serial.item_id is None:
        return
    stock, _ = ShopStock.objects.select_for_update().get_or_create(
        shop_id=serial.shop_id,
        item_id=serial.item_id,
        defaults={"quantity": 0},
    )
    if delta > 0:
        apply_stock_in_average_cost(
            stock,
            qty=1,
            unit_cost=unit_cost if unit_cost else stock.average_cost,
        )
        stock.quantity = _quantize_qty(stock.quantity) + 1
        stock.save(update_fields=["quantity", "average_cost", "updated_at"])
        serial.item.stock = _quantize_qty(serial.item.stock) + 1
        serial.item.save(update_fields=["stock", "updated_at"])
        return
    stock.quantity = max(_ZERO_QTY, _quantize_qty(stock.quantity) - 1)
    stock.save(update_fields=["quantity", "updated_at"])
    serial.item.stock = max(_ZERO_QTY, _quantize_qty(serial.item.stock) - 1)
    serial.item.save(update_fields=["stock", "updated_at"])


def _release_serial_from_open_sale(serial: ItemSerial, *, profile) -> tuple[bool, str]:
    """
    If this serial is still on an active sale/credit, treat it as returned.

    Keeps receipt remaining-serials, qty, and shop stock consistent so the unit
    can be sold again. Returns (released, receipt_number).
    """
    from django.utils import timezone

    from shops.models import (
        ShopPaymentMethod,
        ShopReceiptKind,
        ShopReceiptLine,
        ShopReceiptStatus,
    )

    serial_key = _serial_status_key(serial.serial_number)
    lines = (
        ShopReceiptLine.objects.select_for_update()
        .select_related("receipt", "receipt__shop", "item")
        .filter(
            item_id=serial.item_id,
            receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
        )
        .exclude(receipt__status=ShopReceiptStatus.CANCELLED)
        .order_by("-receipt__created_at", "-id")
    )
    target = None
    matched_serial = ""
    for line in lines:
        remaining = [
            str(value).strip()
            for value in (line.remaining_serial_numbers or [])
            if str(value).strip()
        ]
        matched_serial = next(
            (value for value in remaining if _serial_status_key(value) == serial_key),
            "",
        )
        if matched_serial:
            target = line
            break
    if target is None:
        return False, ""

    receipt = target.receipt
    shop = receipt.shop or serial.shop
    now = timezone.now()
    existing_returned = [
        str(value).strip()
        for value in (target.returned_serial_numbers or [])
        if str(value).strip()
    ]
    target.returned_serial_numbers = existing_returned + [matched_serial]
    target.returned_quantity = _quantize_qty(target.returned_quantity) + 1
    remaining_after = max(
        _ZERO_QTY,
        _quantize_qty(target.quantity) - _quantize_qty(target.returned_quantity),
    )
    target.line_total = (
        Decimal(target.unit_price or 0) * remaining_after
    ).quantize(Decimal("0.01"))
    from shops.services import (
        _append_receipt_return_batch,
        _append_return_payment_event,
        _create_customer_return_stock_movement,
    )

    _append_receipt_return_batch(
        target,
        qty=1,
        serials=[matched_serial],
        at=now,
        by_id=profile.pk if profile else None,
    )
    target.save(
        update_fields=[
            "returned_serial_numbers",
            "returned_quantity",
            "return_batches",
            "line_total",
        ]
    )

    if shop is not None and target.item_id:
        stock, _ = ShopStock.objects.select_for_update().get_or_create(
            shop=shop, item_id=target.item_id, defaults={"quantity": 0}
        )
        apply_stock_in_average_cost(
            stock,
            qty=1,
            unit_cost=Decimal(target.unit_cost or 0),
        )
        stock.quantity = _quantize_qty(stock.quantity) + 1
        stock.save(update_fields=["quantity", "average_cost", "updated_at"])
        item = serial.item
        item.stock = _quantize_qty(item.stock) + 1
        item.save(update_fields=["stock", "updated_at"])
        if serial.shop_id != shop.pk:
            serial.shop = shop
            serial.save(update_fields=["shop", "updated_at"])
        _create_customer_return_stock_movement(
            shop=shop,
            receipt=receipt,
            actor=profile,
            occurred_at=now,
            lines=[
                {
                    "item": item,
                    "qty": 1,
                    "unit_cost": Decimal(target.unit_cost or 0),
                    "serial_numbers": [matched_serial],
                }
            ],
        )

    all_lines = list(receipt.lines.order_by("id"))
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
            _quantize_qty(line.returned_quantity) > 0 for line in all_lines
        )
        status = (
            ShopReceiptStatus.PARTIAL_RETURN
            if any_returned
            else (
                ShopReceiptStatus.CONFIRMED
                if receipt.status == ShopReceiptStatus.CONFIRMED
                else ShopReceiptStatus.ACTIVE
            )
        )
        cash_amount = receipt.cash_amount
        mpesa_amount = receipt.mpesa_amount
        card_amount = getattr(receipt, "card_amount", 0) or Decimal("0.00")
        till_amount = getattr(receipt, "till_amount", 0) or Decimal("0.00")
        if receipt.kind == ShopReceiptKind.SALE:
            from shops.services import _sale_tender_for_total

            cash_amount, mpesa_amount, card_amount, till_amount = (
                _sale_tender_for_total(receipt, total)
            )
        elif receipt.kind != ShopReceiptKind.CREDIT:
            cash_amount = Decimal("0.00")
            mpesa_amount = Decimal("0.00")
            card_amount = Decimal("0.00")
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
    receipt.last_returned_by = profile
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
    # Same paid gate as return_shop_receipt_items: only a receipt whose
    # payment was confirmed can refund — a pending receipt's return just
    # shrinks expected tender, nothing leaves the till.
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
            by_id=profile.pk if profile else None,
        )
    ):
        return_update_fields.append("return_payment_events")
    paid = Decimal(receipt.amount_paid or 0)
    if paid > total:
        receipt.amount_paid = total
        return_update_fields.append("amount_paid")
    receipt.save(update_fields=return_update_fields)

    if receipt.kind == ShopReceiptKind.CREDIT and receipt.client_id:
        from shops.credit_audit import log_credit_return

        log_credit_return(
            receipt=receipt,
            summary=(
                f"Returned serial {matched_serial} on {receipt.receipt_number}. "
                f"Remaining total KSh {total}."
            ),
            actor=profile,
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
                "credit_due_date",
                "settled_from_credit",
                "converted_from_kind",
                "confirmed_payment_at",
            ]
        )
    return True, receipt.receipt_number or ""


def _serial_is_on_sale_or_returned(serial: ItemSerial) -> tuple[bool, bool]:
    from shops.models import ShopReceiptKind, ShopReceiptLine, ShopReceiptStatus

    serial_key = _serial_status_key(serial.serial_number)
    on_sale = False
    was_returned = False
    lines = ShopReceiptLine.objects.filter(
        item_id=serial.item_id,
        receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
    ).select_related("receipt")
    for line in lines:
        remaining = {
            _serial_status_key(value)
            for value in (line.remaining_serial_numbers or [])
            if str(value).strip()
        }
        returned = {
            _serial_status_key(value)
            for value in (line.returned_serial_numbers or [])
            if str(value).strip()
        }
        if (
            serial_key in remaining
            and line.receipt.status != ShopReceiptStatus.CANCELLED
        ):
            on_sale = True
        if serial_key in returned:
            was_returned = True
        if on_sale and was_returned:
            break
    return on_sale, was_returned


def _derived_serial_status(serial: ItemSerial, *, on_sale: bool, was_returned: bool) -> str:
    if on_sale:
        return ItemSerialStatus.SOLD
    if was_returned:
        return ItemSerialStatus.RETURNED
    if serial.is_available:
        return ItemSerialStatus.IN_STOCK
    return ItemSerialStatus.OUT


def apply_serial_status(
    *, profile, serial: ItemSerial, new_status: str, reason: str = ""
) -> str:
    """Correct a serial's displayed status and keep availability/stock consistent."""
    new_status = (new_status or "").strip().lower()
    labels = dict(ItemSerialStatus.choices)
    if new_status not in labels:
        raise ValidationError("Choose a valid serial status.")

    reason_text = (reason or "").strip()
    if len(reason_text) > 500:
        raise ValidationError("Status reason must be 500 characters or fewer.")

    def _guard_serial_shop(locked_serial):
        if locked_serial.shop_id is None:
            from employees.models import SHOP_ASSIGNABLE_ROLES

            if getattr(profile, "role", None) in SHOP_ASSIGNABLE_ROLES:
                raise ValidationError("You are not allocated to the selected shop.")
            return
        _assert_shop_allowed(profile, locked_serial.shop)

    _guard_serial_shop(serial)

    with transaction.atomic():
        serial = (
            ItemSerial.objects.select_for_update()
            .select_related("item", "shop")
            .get(pk=serial.pk)
        )
        _guard_serial_shop(serial)
        was_available = bool(serial.is_available)
        will_be_available = new_status in SERIAL_AVAILABLE_STATUSES
        released_from_sale = False
        receipt_number = ""

        if will_be_available:
            released_from_sale, receipt_number = _release_serial_from_open_sale(
                serial, profile=profile
            )
            serial.refresh_from_db(fields=["shop"])
            _guard_serial_shop(serial)

        serial.is_available = will_be_available
        if will_be_available and not was_available and not released_from_sale:
            _adjust_serial_shop_stock(serial, delta=1)
        elif not will_be_available and was_available:
            _adjust_serial_shop_stock(serial, delta=-1)

        on_sale, was_returned = _serial_is_on_sale_or_returned(serial)
        derived = _derived_serial_status(
            serial, on_sale=on_sale, was_returned=was_returned
        )
        serial.status_override = "" if derived == new_status else new_status
        serial.status_reason = reason_text
        serial.save(
            update_fields=[
                "is_available",
                "shop",
                "status_override",
                "status_reason",
                "updated_at",
            ]
        )

    label = labels[new_status]
    if released_from_sale and receipt_number:
        return (
            f"Status updated to {label}. Removed from active sale {receipt_number} "
            "and returned to stock."
        )
    if released_from_sale:
        return (
            f"Status updated to {label}. Removed from the active sale and returned to stock."
        )
    return f"Status updated to {label}."


def search_suppliers(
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

    qs = Supplier.objects.all()
    if by == "phone":
        digits = _normalize_national_phone(query, dial)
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
            phone_digits = _normalize_phone_digits(supplier.phone_number)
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
    return list(qs.filter(name__icontains=query).order_by("name", "phone_number")[:limit])


def upsert_supplier(
    *,
    name: str,
    dial: str,
    phone: str,
    iso: str = "",
    supplier_id=None,
):
    name = (name or "").strip().upper()
    dial = (dial or "").strip()
    phone = _normalize_national_phone(phone, dial)
    iso = ((iso or "").strip().upper() or ISO_BY_DIAL.get(dial, "KE"))[:2]
    if not name or not dial or not phone:
        return None

    try:
        supplier_pk = int(supplier_id) if supplier_id not in (None, "") else None
    except (TypeError, ValueError):
        supplier_pk = None

    if supplier_pk:
        supplier = Supplier.objects.filter(pk=supplier_pk).first()
        if supplier is not None:
            conflict = (
                Supplier.objects.filter(phone_country_code=dial, phone_number=phone)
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

    supplier, _created = Supplier.objects.update_or_create(
        phone_country_code=dial,
        phone_number=phone,
        defaults={
            "name": name,
            "phone_country_iso": iso or "KE",
        },
    )
    return supplier


def upsert_suppliers_from_lines(lines):
    seen = set()
    for line in lines:
        name = (line.get("supplier_name") or "").strip().upper()
        dial = (line.get("supplier_phone_country_code") or "").strip()
        phone = _normalize_national_phone(line.get("supplier_phone_number") or "", dial)
        supplier_id = line.get("supplier_id") or ""
        key = (str(supplier_id or ""), dial, phone)
        if not name or not dial or not phone or key in seen:
            continue
        seen.add(key)
        upsert_supplier(
            name=name,
            dial=dial,
            phone=phone,
            supplier_id=supplier_id,
        )


def _parse_price(raw_value: str, label: str) -> Decimal:
    value = (raw_value or "").strip()
    if not value:
        raise ValidationError(f"{label} is required.")
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise ValidationError(f"Enter a valid {label.lower()}.")
    if amount < 0:
        raise ValidationError(f"{label} cannot be negative.")
    return amount.quantize(Decimal("0.01"))


def _is_free_price(raw_value) -> bool:
    """True when a price entry means free/unpriced: a bare dash, 0, or negative."""
    value = str(raw_value or "").strip()
    if not value:
        return False
    if set(value) <= {"-"}:
        return True
    try:
        return Decimal(value) <= 0
    except InvalidOperation:
        return False


def _clamp_price(price: Decimal, minimum_price) -> Decimal:
    """Raise a price up to the minimum selling price when needed.

    An explicit 0 (free) price is never raised — the floor only applies to
    positive prices.
    """
    clamped = price
    if minimum_price is not None and 0 < clamped < minimum_price:
        clamped = minimum_price
    return clamped.quantize(Decimal("0.01"))


def _existing_shop_prices(item: Item) -> dict:
    return {
        shop_id: price.quantize(Decimal("0.01"))
        for shop_id, price in ShopItemPrice.objects.filter(item=item).values_list(
            "shop_id", "price"
        )
    }


def _active_shops():
    from shops.models import Shop

    return list(Shop.objects.filter(is_hidden=False, is_suspended=False).order_by("name"))


def _fallback_list_price(item: Item) -> Decimal:
    """Global list price used when a shop has no ShopItemPrice row yet."""
    if item.shop_price is not None and item.shop_price > 0:
        return item.shop_price.quantize(Decimal("0.01"))
    return (item.minimum_selling_price or Decimal("0")).quantize(Decimal("0.01"))


def _materialized_shop_prices(item: Item, shops) -> dict:
    """Per-shop prices with missing shops seeded from the item's global price.

    Ensures a later edit for one shop never relies on mutating shared
    Item.shop_price for shops that do not yet have their own row.
    """
    existing = _existing_shop_prices(item)
    seed = _fallback_list_price(item)
    prices = {}
    for shop in shops:
        if shop.pk in existing:
            prices[shop.pk] = existing[shop.pk]
        else:
            prices[shop.pk] = seed
    return prices


def _pricing_mode_from_data(data) -> str:
    mode = (data.get("pricing_mode") or "single").strip().lower()
    if mode not in ("single", "individual"):
        return "single"
    return mode


def _can_edit_shop_price(shop_id, editable_shop_ids) -> bool:
    return editable_shop_ids is None or shop_id in editable_shop_ids


def _parse_individual_shop_prices(
    data,
    shops,
    minimum_price,
    *,
    existing_item=None,
    existing_shop_prices=None,
    editable_shop_ids=None,
):
    """Parse per-shop prices from POST fields shop_price_<id>.

    On create, every editable shop price is required and must be at least the
    minimum selling price. On update, blank or unchanged prices keep the
    current shop price and are raised to min when the floor increases. Shops
    outside editable_shop_ids always keep their stored (or materialized) price.
    A dash, 0, or negative entry stores 0.00 — the item stays listed and is
    sold free at that shop.
    """
    errors = []
    prices_by_shop = {}

    if not shops:
        errors.append("No shops are available to set individual prices.")
        return prices_by_shop, errors

    if existing_item is not None:
        existing_shop_prices = existing_shop_prices or _materialized_shop_prices(
            existing_item, shops
        )

    for shop in shops:
        raw = data.get(f"shop_price_{shop.pk}")
        raw_str = str(raw).strip() if raw is not None else ""
        existing = (
            existing_shop_prices.get(shop.pk) if existing_shop_prices is not None else None
        )

        if not _can_edit_shop_price(shop.pk, editable_shop_ids):
            if existing is not None:
                prices_by_shop[shop.pk] = _clamp_price(existing, minimum_price)
            continue

        if _is_free_price(raw_str):
            prices_by_shop[shop.pk] = Decimal("0.00")
            continue

        if existing_item is not None and existing is not None:
            if not raw_str:
                prices_by_shop[shop.pk] = _clamp_price(existing, minimum_price)
                continue
            try:
                submitted = _parse_price(raw_str, f"Shop price for {shop.name}")
            except ValidationError as exc:
                errors.append(exc.message)
                continue
            if submitted == existing:
                prices_by_shop[shop.pk] = _clamp_price(existing, minimum_price)
                continue
            if minimum_price is not None and submitted < minimum_price:
                errors.append(
                    f"Shop price for “{shop.name}” cannot be below the minimum selling price."
                )
                continue
            prices_by_shop[shop.pk] = submitted
            continue

        if raw_str == "":
            errors.append(f"Enter a shop price for “{shop.name}”.")
            continue
        try:
            price = _parse_price(raw_str, f"Shop price for {shop.name}")
        except ValidationError as exc:
            errors.append(exc.message)
            continue
        if minimum_price is not None and price < minimum_price:
            errors.append(
                f"Shop price for “{shop.name}” cannot be below the minimum selling price."
            )
            continue
        prices_by_shop[shop.pk] = price

    return prices_by_shop, errors


def _parse_single_shop_price(
    data,
    *,
    existing_item=None,
    minimum_price=None,
):
    """Parse the shared “Set shop price” field into one Decimal (or None).

    A dash, 0, or negative entry becomes 0.00 — the item stays listed and is
    sold free.
    """
    errors = []
    raw_shop_price = data.get("shop_price")
    raw_shop_price_str = str(raw_shop_price).strip() if raw_shop_price is not None else ""
    existing_single_price = (
        existing_item.shop_price.quantize(Decimal("0.01"))
        if existing_item is not None and existing_item.shop_price is not None
        else None
    )
    shop_price = None

    if _is_free_price(raw_shop_price_str):
        return Decimal("0.00"), errors

    if existing_item is not None and existing_single_price is not None:
        if not raw_shop_price_str:
            shop_price = _clamp_price(existing_single_price, minimum_price)
        else:
            try:
                submitted = _parse_price(raw_shop_price_str, "Shop price")
            except ValidationError as exc:
                errors.append(exc.message)
                submitted = None
            if submitted is not None:
                if submitted == existing_single_price:
                    shop_price = _clamp_price(existing_single_price, minimum_price)
                elif minimum_price is not None and submitted < minimum_price:
                    errors.append(
                        "Shop price cannot be below the minimum selling price."
                    )
                else:
                    shop_price = submitted
    elif raw_shop_price_str == "":
        errors.append("Shop price is required.")
    else:
        try:
            shop_price = _parse_price(raw_shop_price_str, "Shop price")
        except ValidationError as exc:
            errors.append(exc.message)
            shop_price = None

        if (
            minimum_price is not None
            and shop_price is not None
            and shop_price < minimum_price
        ):
            errors.append("Shop price cannot be below the minimum selling price.")
            shop_price = None

    return shop_price, errors


def _expand_single_price_to_shops(
    single_price,
    shops,
    *,
    existing_item=None,
    editable_shop_ids=None,
    minimum_price=None,
    baseline_single_price=None,
) -> dict:
    """Map a single submitted price onto per-shop rows without touching others.

    Editable shops receive ``single_price`` when they still match
    ``baseline_single_price`` (the list price shown in the form). Shops that
    already had a higher or lower override keep it so one edit never reprices
    every shop. Non-editable shops keep their existing/materialized price.
    On create, non-editable shops are also seeded with ``single_price`` so
    every active shop starts with an isolated row.
    """
    prices_by_shop = {}
    if not shops or single_price is None:
        return prices_by_shop

    existing = (
        _materialized_shop_prices(existing_item, shops)
        if existing_item is not None
        else {}
    )
    applied = _clamp_price(single_price, minimum_price)
    if baseline_single_price is None and existing_item is not None:
        if existing_item.shop_price is not None:
            baseline_single_price = existing_item.shop_price.quantize(Decimal("0.01"))

    for shop in shops:
        if _can_edit_shop_price(shop.pk, editable_shop_ids):
            if (
                existing_item is not None
                and baseline_single_price is not None
                and shop.pk in existing
                and existing[shop.pk] != baseline_single_price
            ):
                prices_by_shop[shop.pk] = _clamp_price(existing[shop.pk], minimum_price)
            else:
                prices_by_shop[shop.pk] = applied
        elif shop.pk in existing:
            prices_by_shop[shop.pk] = _clamp_price(existing[shop.pk], minimum_price)
        else:
            # New item / shop with no prior price: seed so later edits stay isolated.
            prices_by_shop[shop.pk] = applied

    return prices_by_shop


def _seed_missing_shop_prices(prices_by_shop: dict, shops, seed_price, minimum_price) -> dict:
    """Fill any shop still missing a price (e.g. create + limited editor)."""
    if seed_price is None:
        return prices_by_shop
    seeded = _clamp_price(seed_price, minimum_price)
    for shop in shops:
        if shop.pk not in prices_by_shop:
            prices_by_shop[shop.pk] = seeded
    return prices_by_shop


def _existing_shop_sold(item: Item) -> dict:
    return {
        shop_id: is_sold
        for shop_id, is_sold in ShopItemPrice.objects.filter(item=item).values_list(
            "shop_id", "is_sold"
        )
    }


def _sold_shops_from_data(
    data, shops, *, existing_item=None, editable_shop_ids=None
) -> dict:
    """Per-shop "sold here" flags from sold_in_shop_<id> checkboxes.

    Checkbox state is only applied for editable shops when the form posted
    its ``sold_shops_present`` marker; other shops (and callers that never
    render the section) keep their existing flag — default on for new rows.
    """
    existing = (
        _existing_shop_sold(existing_item) if existing_item is not None else {}
    )
    form_sent = (data.get("sold_shops_present") or "").strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )
    sold = {}
    for shop in shops:
        if form_sent and _can_edit_shop_price(shop.pk, editable_shop_ids):
            sold[shop.pk] = (
                data.get(f"sold_in_shop_{shop.pk}") or ""
            ).strip().lower() in ("1", "true", "on", "yes")
        else:
            sold[shop.pk] = existing.get(shop.pk, True)
    return sold


def _sync_shop_item_prices(item: Item, prices_by_shop: dict, sold_by_shop=None) -> None:
    """Upsert ShopItemPrice rows. Never delete other shops' prices."""
    sold_by_shop = sold_by_shop or {}
    for shop_id, price in prices_by_shop.items():
        defaults = {"price": price}
        if shop_id in sold_by_shop:
            defaults["is_sold"] = sold_by_shop[shop_id]
        ShopItemPrice.objects.update_or_create(
            item=item,
            shop_id=shop_id,
            defaults=defaults,
        )


COMBO_QTY_MAX = Decimal("9999.9999")


def _post_list(data, name) -> list:
    """Read a repeated POST field from a QueryDict or a plain dict."""
    if hasattr(data, "getlist"):
        return list(data.getlist(name))
    value = data.get(name)
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _parse_combo_components(data, *, existing_item=None):
    """Validate ``combo_item_id[]`` / ``combo_qty[]`` pairs.

    Returns ``(components, errors)`` — components is a list of
    ``{"item": Item, "qty": Decimal}`` in posted order.
    """
    raw_ids = _post_list(data, "combo_item_id")
    raw_qtys = _post_list(data, "combo_qty")
    errors = []
    parsed = []
    seen = set()
    for index, raw_id in enumerate(raw_ids):
        try:
            item_id = int(str(raw_id or "").strip())
        except (TypeError, ValueError):
            continue
        if item_id <= 0:
            continue
        raw_qty = raw_qtys[index] if index < len(raw_qtys) else ""
        try:
            qty = Decimal(str(raw_qty).strip())
        except (InvalidOperation, TypeError, ValueError):
            errors.append("Every combo item needs a valid portion quantity.")
            continue
        if qty <= 0 or qty > COMBO_QTY_MAX:
            errors.append("Combo item portions must be between 0 and 9999.")
            continue
        if item_id in seen:
            errors.append("Each item can only appear once in a combo.")
            continue
        seen.add(item_id)
        parsed.append({"item_id": item_id, "qty": qty})
    if not parsed and not errors:
        errors.append("Pick at least one registered item for the combo.")
        return [], errors

    items_by_id = Item.objects.filter(
        pk__in=[row["item_id"] for row in parsed]
    ).in_bulk()
    components = []
    for row in parsed:
        item = items_by_id.get(row["item_id"])
        if item is None:
            errors.append("One of the combo items no longer exists.")
            continue
        if existing_item is not None and item.pk == existing_item.pk:
            errors.append("A combo cannot include itself.")
            continue
        if getattr(item, "is_combo", False):
            errors.append(
                f"“{item.name}” is a combo — combos cannot contain combos."
            )
            continue
        if item.is_suspended:
            errors.append(
                f"“{item.name}” is suspended and cannot join a combo."
            )
            continue
        if item.track_serial_number:
            errors.append(
                f"“{item.name}” tracks serial numbers and cannot join a combo."
            )
            continue
        components.append({"item": item, "qty": row["qty"]})
    if not components and not errors:
        errors.append("Pick at least one registered item for the combo.")
    return components, errors


def _combo_price_map(components, shops) -> dict:
    """``{shop_id: combo price}`` = Σ component price-for-shop × qty."""
    prices = {}
    for shop in shops:
        total = Decimal("0.00")
        for row in components:
            component = row["item"]
            unit = component.price_for_shop(shop) or Decimal("0")
            total += unit * row["qty"]
        prices[shop.pk] = total.quantize(Decimal("0.01"))
    return prices


def _combo_fallback_price(components) -> Decimal:
    """Global combo price when no shops exist — Σ global list price × qty."""
    total = Decimal("0.00")
    for row in components:
        component = row["item"]
        unit = component.resolve_list_price(None) or Decimal("0")
        total += unit * row["qty"]
    return total.quantize(Decimal("0.01"))


def _combo_base_price(components, prices_by_shop) -> Decimal:
    """Lowest computed shop price (global fallback when shops are absent)."""
    if prices_by_shop:
        return min(prices_by_shop.values())
    return _combo_fallback_price(components)


def _parse_combo_shop_prices(
    data,
    shops,
    floor_by_shop,
    *,
    pricing_mode,
    existing_item=None,
    editable_shop_ids=None,
):
    """Per-shop selling prices for a combo.

    Each shop's floor is the combo's computed price there — the sum of its
    components' prices × portions. Blank entries use that floor (the combo
    sells at its items' total unless a selling price is set); shops the
    editor may not touch keep their stored price raised to the floor when
    it moved up. A combo therefore always sells at or above its items'
    total.
    """
    errors = []
    prices_by_shop = {}
    existing_prices = (
        _materialized_shop_prices(existing_item, shops)
        if existing_item is not None
        else {}
    )
    raw_single = data.get("shop_price")
    raw_single = str(raw_single).strip() if raw_single is not None else ""

    single_price = None
    if pricing_mode == "single" and raw_single:
        try:
            single_price = _parse_price(raw_single, "Shop price")
        except ValidationError as exc:
            errors.append(exc.message)

    for shop in shops:
        floor = floor_by_shop.get(shop.pk, Decimal("0.00"))
        current = existing_prices.get(shop.pk)

        if not _can_edit_shop_price(shop.pk, editable_shop_ids):
            keep = max(
                current if current is not None else floor, floor
            ).quantize(Decimal("0.01"))
            prices_by_shop[shop.pk] = keep
            continue

        if pricing_mode == "individual":
            raw = data.get(f"shop_price_{shop.pk}")
            raw = str(raw).strip() if raw is not None else ""
            below_msg = (
                f"Shop price for “{shop.name}” cannot be below the "
                f"combo's minimum (KSh {floor:.2f})."
            )
        else:
            raw = raw_single
            below_msg = (
                f"Shop price cannot be below the combo's minimum at "
                f"“{shop.name}” (KSh {floor:.2f})."
            )

        if raw == "":
            # Blank sells at the items' total — the shop's floor.
            prices_by_shop[shop.pk] = floor
            continue

        if _is_free_price(raw):
            entered = Decimal("0.00")
        elif pricing_mode == "individual":
            try:
                entered = _parse_price(raw, f"Shop price for {shop.name}")
            except ValidationError as exc:
                errors.append(exc.message)
                continue
        else:
            entered = single_price
            if entered is None:
                continue  # the parse error was already reported

        if entered < floor:
            errors.append(below_msg)
            continue
        prices_by_shop[shop.pk] = entered

    return prices_by_shop, errors


def _sync_combo_prices(
    combo: Item,
    *,
    shops=None,
    sold_by_shop=None,
    prices_by_shop=None,
) -> dict:
    """Recompute and store a combo's prices.

    Each shop's floor is the computed combo price there — the sum of its
    components' resolved prices × their portions. ``prices_by_shop`` carries
    the selling prices picked on the form (already floored at the sums);
    when omitted — e.g. a component's price or legs changed — the stored
    per-shop prices are kept and only raised where the new sum moved above
    them. ``Item.minimum_selling_price`` stores the lowest computed sum;
    ``Item.shop_price`` the lowest selling price.
    """
    shops = list(shops) if shops is not None else _active_shops()
    components = [
        {"item": leg.component, "qty": leg.qty}
        for leg in combo.combo_components.select_related("component")
    ]
    sums_by_shop = _combo_price_map(components, shops)
    floor_price = _combo_base_price(components, sums_by_shop)
    updates = []
    if combo.minimum_selling_price != floor_price:
        combo.minimum_selling_price = floor_price
        updates.append("minimum_selling_price")
    if prices_by_shop is None:
        existing = _materialized_shop_prices(combo, shops)
        prices_by_shop = {
            shop.pk: max(
                existing.get(shop.pk, Decimal("0.00")),
                sums_by_shop.get(shop.pk, Decimal("0.00")),
            ).quantize(Decimal("0.01"))
            for shop in shops
        }
    base_price = (
        min(prices_by_shop.values()) if prices_by_shop else floor_price
    )
    if combo.shop_price != base_price:
        combo.shop_price = base_price
        updates.append("shop_price")
    if updates:
        updates.append("updated_at")
        combo.save(update_fields=updates)
    _sync_shop_item_prices(combo, prices_by_shop, sold_by_shop)
    return prices_by_shop


def _sync_dependent_combo_prices(item: Item) -> None:
    """Recompute stored prices of every combo containing *item*."""
    combos = list(
        Item.objects.filter(is_combo=True, combo_components__component=item)
        .distinct()
        .prefetch_related("combo_components__component__shop_prices")
    )
    if not combos:
        return
    shops = _active_shops()
    for combo in combos:
        _sync_combo_prices(combo, shops=shops)


def _write_combo_components(combo: Item, components) -> None:
    """Replace a combo's component legs with the validated set."""
    combo.combo_components.all().delete()
    ItemComboComponent.objects.bulk_create(
        [
            ItemComboComponent(
                combo=combo,
                component=row["item"],
                qty=row["qty"],
                position=index,
            )
            for index, row in enumerate(components)
        ]
    )


def validate_item_payload(data, files, *, existing_item=None, editable_shop_ids=None) -> dict:
    category = (data.get("category") or "").strip()
    name = (data.get("name") or "").strip()
    description = (data.get("description") or "").strip()
    image = files.get("image")
    remove_image = (data.get("remove_image") or "").strip() in ("1", "true", "on", "yes")
    pricing_mode = _pricing_mode_from_data(data)
    is_combo = (data.get("item_type") or "").strip().lower() == "combo"

    errors = []
    cleaned = {}

    if not category:
        errors.append("Item category is required.")
    else:
        cleaned["category"] = category.upper()

    if not name:
        errors.append("Item name is required.")
    else:
        cleaned["name"] = name.upper()

    cleaned["description"] = description
    cleaned["track_serial_number"] = (data.get("track_serial_number") or "").strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )
    cleaned["pricing_mode"] = pricing_mode
    # Prices are always stored per shop so one shop's edit cannot change others.
    cleaned["use_individual_shop_prices"] = True
    cleaned["is_combo"] = is_combo

    shops = _active_shops()
    shop_price = None
    shop_prices = {}

    if is_combo:
        # A combo's minimum is the components' price × portion total; the
        # shop prices are the selling prices on top of it (serial tracking
        # does not apply).
        from shops.services import get_company_pos_settings

        combo_feature_on = getattr(
            get_company_pos_settings(), "enable_combo_items", True
        )
        if not combo_feature_on and not getattr(
            existing_item, "is_combo", False
        ):
            errors.append(
                "Combo items are turned off in Settings → POS — "
                "enable them to register a combo."
            )
        cleaned["track_serial_number"] = False
        combo_components, combo_errors = _parse_combo_components(
            data, existing_item=existing_item
        )
        errors.extend(combo_errors)
        cleaned["combo_components"] = combo_components
        combo_sums = _combo_price_map(combo_components, shops)
        minimum_price = _combo_base_price(combo_components, combo_sums)
        shop_prices, price_errors = _parse_combo_shop_prices(
            data,
            shops,
            combo_sums,
            pricing_mode=pricing_mode,
            existing_item=existing_item,
            editable_shop_ids=editable_shop_ids,
        )
        errors.extend(price_errors)
        shop_price = (
            min(shop_prices.values()) if shop_prices else minimum_price
        )
    else:
        raw_min_price = data.get("minimum_selling_price")
        if _is_free_price(raw_min_price):
            # Dash / 0 / negative = no price floor.
            minimum_price = Decimal("0.00")
        else:
            try:
                minimum_price = _parse_price(raw_min_price, "Minimum selling price")
            except ValidationError as exc:
                errors.append(exc.message)
                minimum_price = None

        if pricing_mode == "individual":
            shop_prices, price_errors = _parse_individual_shop_prices(
                data,
                shops,
                minimum_price,
                existing_item=existing_item,
                editable_shop_ids=editable_shop_ids,
            )
            errors.extend(price_errors)
            seed = min(shop_prices.values()) if shop_prices else None
            shop_prices = _seed_missing_shop_prices(
                shop_prices, shops, seed, minimum_price
            )
            if shop_prices:
                shop_price = min(shop_prices.values())
        else:
            shop_price, price_errors = _parse_single_shop_price(
                data,
                existing_item=existing_item,
                minimum_price=minimum_price,
            )
            errors.extend(price_errors)
            if shop_price is not None:
                shop_prices = _expand_single_price_to_shops(
                    shop_price,
                    shops,
                    existing_item=existing_item,
                    editable_shop_ids=editable_shop_ids,
                    minimum_price=minimum_price,
                )
                # Keep Item.shop_price as the lowest per-shop list price (display/fallback).
                if shop_prices:
                    shop_price = min(shop_prices.values())

    if image:
        if image.content_type not in ALLOWED_IMAGE_TYPES:
            errors.append("Item image must be JPG, PNG, WEBP, or GIF.")
        elif image.size > MAX_IMAGE_BYTES:
            errors.append("Item image must be 5 MB or smaller.")
        else:
            cleaned["image"] = image
    elif remove_image and existing_item and existing_item.image:
        cleaned["remove_image"] = True

    if errors:
        raise ValidationError(errors)

    cleaned["minimum_selling_price"] = minimum_price
    cleaned["shop_price"] = shop_price
    cleaned["shop_prices"] = shop_prices
    cleaned["sold_by_shop"] = _sold_shops_from_data(
        data,
        shops,
        existing_item=existing_item,
        editable_shop_ids=editable_shop_ids,
    )
    return cleaned


def create_item(profile, data, files, *, editable_shop_ids=None) -> Item:
    cleaned = validate_item_payload(data, files, editable_shop_ids=editable_shop_ids)

    # New items register with sale stock tracking off — flip it per item
    # under Stock Management → Settings → "Sale stock tracking". Marked
    # custom so the company-default sync never switches it back on.
    with transaction.atomic():
        item = Item.objects.create(
            category=cleaned["category"],
            name=cleaned["name"],
            description=cleaned["description"],
            minimum_selling_price=cleaned["minimum_selling_price"],
            shop_price=cleaned["shop_price"],
            use_individual_shop_prices=True,
            is_combo=cleaned["is_combo"],
            image=cleaned.get("image"),
            track_serial_number=cleaned["track_serial_number"],
            deduct_stock_on_sale=False,
            stock_count_enabled=False,
            sale_tracking_custom=True,
            created_by=profile,
        )
        if cleaned["is_combo"]:
            _write_combo_components(item, cleaned["combo_components"])
            _sync_combo_prices(
                item,
                sold_by_shop=cleaned["sold_by_shop"],
                prices_by_shop=cleaned["shop_prices"],
            )
        else:
            _sync_shop_item_prices(
                item, cleaned["shop_prices"], cleaned["sold_by_shop"]
            )
        from items.activity_audit import log_item_registered

        log_item_registered(
            item,
            actor=profile,
            shop_ids=list(cleaned["shop_prices"].keys()),
        )
    from communications.automations import maybe_send_new_item_catalogue

    maybe_send_new_item_catalogue(item)
    return item


def sync_sale_tracking_defaults() -> int:
    """Re-apply the company default to items with no manual pick.

    Items never toggled by hand (``sale_tracking_custom=False``) follow
    ``CompanyPosSettings.enable_stock_tracking``: when the default is on the
    item enforces sale stock too, when off it sells without blocking (still
    deducting silently). Manual picks are left alone. The central-store count
    flag (``stock_count_enabled``) moves with it — the item-stock page and
    the Sale stock tracking page drive the same switch. Returns the number
    of items updated.
    """
    from shops.services import get_company_pos_settings

    default = bool(
        getattr(get_company_pos_settings(), "enable_stock_tracking", True)
    )
    return int(
        Item.objects.filter(sale_tracking_custom=False)
        .exclude(
            deduct_stock_on_sale=default,
            stock_count_enabled=default,
        )
        .update(
            deduct_stock_on_sale=default,
            stock_count_enabled=default,
        )
    )


# POS-mirror StoreStockMovement note labels that replay a receipt line's own
# stock effect — notes look like "{receipt_number} · {label} · {shop}".
# "Trade exchange" and "Converted to quotation" are excluded: they move stock
# for events outside the line's issue/return lifecycle.
_RECEIPT_OUT_MOVEMENT_LABELS = frozenset(
    {"sale", "credit", "gift", "trade out", "reopen"}
)
_RECEIPT_IN_MOVEMENT_LABELS = frozenset({"return"})
_TRADE_IN_MOVEMENT_LABELS = frozenset({"trade in"})
_TRADE_IN_RETURN_MOVEMENT_LABELS = frozenset({"trade-in return"})
# Checkout deductions land in the receipt's own transaction, so a movement
# stamped within this window counts even when the shop's name has changed.
_RECEIPT_MOVEMENT_ISSUE_WINDOW_SECONDS = 120


@transaction.atomic
def backfill_item_sale_stock(item: Item, *, actor=None, since=None) -> dict:
    """Replay the stock effect of receipt lines that never moved stock.

    Sale / credit / gift / trade-out lines sold while the item's
    ``deduct_stock_on_sale`` (or company stock tracking) was off left
    ``ShopStock`` / ``Item.stock`` untouched; untracked trade-ins never added
    stock either. Switching tracking on calls this to apply the missing
    delta per line — the receipt's POS-source store movements are the ledger
    of what already moved, so a line that provably deducted at issue is
    skipped and only the gap is applied.

    Only receipts created at/after the first ``source='pos'`` movement are
    judged: before the per-item flag / POS mirror existed every sale
    deducted unconditionally, so an old line without a marker deducted and
    must not be touched. ``since`` overrides that bound for deployments
    whose mirror feature shipped before its first tracked sale.

    Returns ``{"lines": n, "units_out": Decimal, "units_in": Decimal}``.
    """
    from django.utils import timezone

    from shops.models import ShopReceiptKind, ShopReceiptLine

    from .models import StoreStockMovement, StoreStockMovementType
    from .store_stock_services import (
        STORE_SOURCE_POS,
        record_store_receipt_movement,
    )

    # The first POS-mirror movement marks when per-line deduction tracking
    # existed at all — older receipts always deducted and are skipped. With
    # no mirror history at all nothing can be judged; only an explicit
    # ``since`` opens the window.
    from django.db.models import Min

    mirror_since = since
    if mirror_since is None:
        mirror_since = (
            StoreStockMovement.objects.filter(
                source=STORE_SOURCE_POS
            ).aggregate(mn=Min("created_at"))["mn"]
            or timezone.now()
        )

    lines = list(
        ShopReceiptLine.objects.filter(
            item_id=item.pk,
            receipt__kind__in=(
                ShopReceiptKind.SALE,
                ShopReceiptKind.CREDIT,
                ShopReceiptKind.GIFT,
                ShopReceiptKind.TRADE_OUT,
                ShopReceiptKind.TRADE_IN,
            ),
            receipt__created_at__gte=mirror_since,
        )
        .select_related("receipt__shop", "receipt__created_by")
        .order_by("receipt__created_at", "id")
    )
    summary = {"lines": 0, "units_out": Decimal("0"), "units_in": Decimal("0")}
    if not lines:
        return summary

    pos_movements = list(
        StoreStockMovement.objects.filter(
            item_id=item.pk, source=STORE_SOURCE_POS
        ).only("movement_type", "quantity", "note", "created_at")
    )
    # Group movements by their "{receipt_number} · …" note prefix once so the
    # per-line loop only scans that receipt's movements, not the whole list.
    movements_by_receipt = {}
    for mv in pos_movements:
        receipt_key, sep, rest = (mv.note or "").partition(" · ")
        if not sep:
            continue
        label, _, shop_part = rest.partition(" · ")
        movements_by_receipt.setdefault(receipt_key, []).append(
            (mv, label.strip().lower(), shop_part)
        )

    item = Item.objects.select_for_update().get(pk=item.pk)
    stocks_by_shop = {}
    now = timezone.now()

    for line in lines:
        receipt = line.receipt
        if receipt.shop_id is None:
            continue
        is_trade_in = receipt.kind == ShopReceiptKind.TRADE_IN
        shop_name = receipt.shop.name or ""
        actual = Decimal("0")
        issued = False
        for mv, label, shop_part in movements_by_receipt.get(
            receipt.receipt_number, ()
        ):
            if is_trade_in:
                accepted = (
                    mv.movement_type == StoreStockMovementType.IN
                    and label in _TRADE_IN_MOVEMENT_LABELS
                ) or (
                    mv.movement_type == StoreStockMovementType.OUT
                    and label in _TRADE_IN_RETURN_MOVEMENT_LABELS
                )
            else:
                accepted = (
                    mv.movement_type == StoreStockMovementType.OUT
                    and label in _RECEIPT_OUT_MOVEMENT_LABELS
                ) or (
                    mv.movement_type == StoreStockMovementType.IN
                    and label in _RECEIPT_IN_MOVEMENT_LABELS
                )
            if not accepted:
                continue
            # Later writes (returns, reopens, conversions) must carry this
            # shop's name so a same-numbered receipt at another shop can't
            # be miscounted; issue-time writes count regardless.
            same_shop = shop_part.strip() == shop_name
            near_issue = (
                abs(
                    (mv.created_at - receipt.created_at).total_seconds()
                )
                <= _RECEIPT_MOVEMENT_ISSUE_WINDOW_SECONDS
            )
            if not (same_shop or near_issue):
                continue
            if (
                not is_trade_in
                and mv.movement_type == StoreStockMovementType.OUT
                and label != "reopen"
            ):
                issued = True
            elif (
                is_trade_in
                and mv.movement_type == StoreStockMovementType.IN
            ):
                issued = True
            if mv.movement_type == StoreStockMovementType.OUT:
                actual -= Decimal(mv.quantity or 0)
            else:
                actual += Decimal(mv.quantity or 0)

        if issued:
            continue

        expected = (
            line.remaining_quantity
            if is_trade_in
            else -line.remaining_quantity
        )
        delta = expected - actual
        if not delta:
            continue

        stock = stocks_by_shop.get(receipt.shop_id)
        if stock is None:
            stock, _ = ShopStock.objects.select_for_update().get_or_create(
                shop_id=receipt.shop_id,
                item_id=item.pk,
                defaults={"quantity": Decimal("0")},
            )
            stocks_by_shop[receipt.shop_id] = stock
        qty = abs(delta)
        if delta < 0:
            stock.quantity = (stock.quantity or Decimal("0")) - qty
            item.stock = max(
                Decimal("0"), (item.stock or Decimal("0")) - qty
            )
            movement_type = StoreStockMovementType.OUT
            summary["units_out"] += qty
        else:
            apply_stock_in_average_cost(
                stock, qty=qty, unit_cost=line.unit_cost or Decimal("0")
            )
            stock.quantity = (stock.quantity or Decimal("0")) + qty
            item.stock = (item.stock or Decimal("0")) + qty
            movement_type = StoreStockMovementType.IN
            summary["units_in"] += qty
        stock.updated_at = now
        stock.save(update_fields=["quantity", "average_cost", "updated_at"])
        summary["lines"] += 1

        movement_actor = actor or receipt.created_by
        if movement_actor is not None:
            record_store_receipt_movement(
                actor=movement_actor,
                item=item,
                quantity=qty,
                movement_type=movement_type,
                reason=(
                    StockOutReason.TRADE_OUT
                    if receipt.kind == ShopReceiptKind.TRADE_OUT
                    else (
                        StockOutReason.TRADE_IN
                        if is_trade_in
                        else (
                            StockOutReason.GIFT
                            if receipt.kind == ShopReceiptKind.GIFT
                            else ""
                        )
                    )
                ),
                note=(
                    f"{receipt.receipt_number} · "
                    f"{receipt.get_kind_display()} · {receipt.shop.name}"
                ),
            )

    item.updated_at = now
    item.save(update_fields=["stock", "updated_at"])
    return summary


def update_item(item: Item, data, files, *, editable_shop_ids=None, actor=None) -> Item:
    from items.activity_audit import log_item_edited, snapshot_item_for_audit

    before = snapshot_item_for_audit(item)
    cleaned = validate_item_payload(
        data,
        files,
        existing_item=item,
        editable_shop_ids=editable_shop_ids,
    )
    with transaction.atomic():
        old_name = (item.name or "").strip()
        new_name = cleaned["name"]
        item.category = cleaned["category"]
        item.name = new_name
        item.description = cleaned["description"]
        item.minimum_selling_price = cleaned["minimum_selling_price"]
        item.shop_price = cleaned["shop_price"]
        item.use_individual_shop_prices = True
        item.is_combo = cleaned["is_combo"]
        item.track_serial_number = cleaned["track_serial_number"]

        old_image_name = (item.image.name if item.image else "") or ""
        if cleaned.get("image"):
            # Assign first so the new file is stored under a unique name; then
            # remove the previous file (avoids Windows overwrite/lock issues).
            item.image = cleaned["image"]
        elif cleaned.get("remove_image"):
            if item.image:
                item.image.delete(save=False)
            item.image = None
            old_image_name = ""

        item.save()
        if (
            cleaned.get("image")
            and old_image_name
            and item.image
            and old_image_name != item.image.name
        ):
            try:
                item.image.storage.delete(old_image_name)
            except OSError:
                pass
        if old_name and old_name != new_name:
            _sync_item_name_history(item, old_name=old_name, new_name=new_name)
        if cleaned["is_combo"]:
            _write_combo_components(item, cleaned["combo_components"])
            _sync_combo_prices(
                item,
                sold_by_shop=cleaned["sold_by_shop"],
                prices_by_shop=cleaned["shop_prices"],
            )
        else:
            item.combo_components.all().delete()
            _sync_shop_item_prices(
                item, cleaned["shop_prices"], cleaned["sold_by_shop"]
            )
        # A component price change reprices every combo that uses it.
        _sync_dependent_combo_prices(item)
        log_item_edited(
            item,
            actor=actor or item.created_by,
            before=before,
            after=snapshot_item_for_audit(item),
        )
        return item


def apply_image_to_items(items, image, *, actor=None) -> int:
    """Store a fresh copy of *image* on every item; returns how many updated.

    Each item gets its own stored file (unique name via item_image_path) so a
    later single-item replace/remove never deletes a file another item uses.
    """
    from django.core.files.base import ContentFile

    from items.activity_audit import log_item_activity
    from items.models import ItemActivityKind

    items = [item for item in items if getattr(item, "pk", None)]
    if not items:
        return 0

    filename = (
        (getattr(image, "name", "") or "").strip() or "item-image.jpg"
    )
    if hasattr(image, "seek"):
        image.seek(0)
    payload = image.read()

    updated = 0
    with transaction.atomic():
        for item in items:
            old_image_name = (item.image.name if item.image else "") or ""
            item.image = ContentFile(payload, name=filename)
            item.save(update_fields=["image", "updated_at"])
            if (
                old_image_name
                and item.image
                and old_image_name != item.image.name
            ):
                try:
                    item.image.storage.delete(old_image_name)
                except OSError:
                    pass
            log_item_activity(
                kind=ItemActivityKind.EDITED,
                actor=actor or item.created_by,
                item=item,
                detail="Updated item image (bulk upload)",
                meta={
                    "bulk_image": True,
                    "replaced_image": bool(old_image_name),
                },
                shop_ids=[
                    shop_price.shop_id
                    for shop_price in item.shop_prices.all()
                ],
            )
            updated += 1
    return updated


def _sync_item_name_history(item: Item, *, old_name: str, new_name: str) -> None:
    """Keep sale snapshots and legacy POS rows aligned after a rename."""
    from shops.models import ShopReceiptLine

    ShopReceiptLine.objects.filter(item_id=item.pk).exclude(
        item_name=new_name
    ).update(item_name=new_name)

    item.stock_movement_lines.exclude(item_name=new_name).update(
        item_name=new_name
    )

    from pos.models import SaleLine

    SaleLine.objects.filter(product_name=old_name).update(product_name=new_name)


def toggle_item_suspended(item: Item, *, actor=None) -> Item:
    item.is_suspended = not item.is_suspended
    item.save(update_fields=["is_suspended", "updated_at"])
    from items.activity_audit import log_item_suspend_toggled

    log_item_suspend_toggled(item, actor=actor)
    return item


def _write_off_item_stock(item: Item, *, actor=None) -> Decimal:
    """Record stock-out movements for the item's remaining on-hand stock.

    Used when a suspended item is force-deleted: each shop's leftover quantity
    gets a Stock Out movement so the write-off stays visible in stock audits
    after the item row (and its ShopStock/serial rows) are gone.
    """
    total = _ZERO_QTY
    stocks = item.shop_stocks.filter(quantity__gt=0).select_related("shop")
    for stock in stocks:
        qty = _quantize_qty(stock.quantity)
        if qty <= 0:
            continue
        movement = StockMovement.objects.create(
            movement_type=StockMovementType.OUT,
            entry_source=StockEntrySource.STOCK_MANAGEMENT,
            shop=stock.shop,
            notes=f"Stock written off — item “{item.name}” force-deleted.",
            created_by=actor,
        )
        serials = []
        if item.track_serial_number:
            serials = list(
                ItemSerial.objects.filter(
                    item=item, shop=stock.shop, is_available=True
                )
                .order_by("serial_number")
                .values_list("serial_number", flat=True)
            )
        StockMovementLine.objects.create(
            movement=movement,
            item=item,
            item_name=item.name or "",
            quantity=qty,
            unit_cost=_money_cost(stock.average_cost),
            reason=StockOutReason.WASTE,
            note=f"Write-off — “{item.name}” force-deleted from suspended items.",
            serial_numbers=serials,
        )
        total += qty
    return total


def delete_item(item: Item, *, actor=None, force: bool = False) -> Decimal:
    """Delete an item and return the quantity written off (0 when none).

    With ``force=True`` any remaining on-hand stock is written off as stock-out
    movements first; the ShopStock/serial rows then cascade-delete with the item.
    """
    if item.stock_movement_lines.filter(
        movement__movement_type=StockMovementType.REQUEST,
        movement__request_status=StockRequestStatus.PENDING,
    ).exists():
        raise ValidationError(
            f"“{item.name}” cannot be deleted while a stock transfer is still "
            "pending. Complete or decline the transfer first."
        )
    from items.activity_audit import log_item_activity
    from items.models import ItemActivityKind

    item_name = item.name or ""
    item_category = item.category or ""
    item_id = item.pk
    shop_ids = list(item.shop_prices.values_list("shop_id", flat=True))
    # Combos containing this item lose the leg on cascade — capture them now
    # so their stored prices can be recomputed after the delete.
    dependent_combos = list(
        Item.objects.filter(is_combo=True, combo_components__component=item)
        .distinct()
    )
    # Keep the name on stock movement history after the item row is gone.
    item.stock_movement_lines.filter(item_name="").update(item_name=item_name)
    with transaction.atomic():
        written_off = _write_off_item_stock(item, actor=actor) if force else _ZERO_QTY
        if item.image:
            item.image.delete(save=False)
        try:
            item.delete()
        except ProtectedError as exc:
            raise ValidationError(
                f"“{item_name}” cannot be deleted because related records still reference it. "
                "Suspend it instead to hide it from sales."
            ) from exc
        for combo in dependent_combos:
            _sync_combo_prices(combo)
    log_item_activity(
        kind=ItemActivityKind.DELETED,
        actor=actor,
        item=None,
        item_name=item_name,
        item_category=item_category,
        detail=(
            f"Deleted from {item_category}" if item_category else "Deleted item"
        )
        + (f" — {format(written_off.normalize(), 'f')} units written off" if written_off else ""),
        meta=(
            {"item_id": item_id, "stock_written_off": str(written_off)}
            if written_off
            else {"item_id": item_id}
        ),
        shop_ids=shop_ids,
    )
    return written_off


def _parse_serial_numbers(raw_value: str) -> list[str]:
    parts = []
    for chunk in (raw_value or "").replace(",", "\n").splitlines():
        serial = chunk.strip().upper()
        if serial:
            parts.append(serial)
    return parts


def _validate_supplier(
    *,
    name: str,
    dial: str,
    phone: str,
    line_label: str,
):
    name = (name or "").strip().upper()
    dial = (dial or "").strip()
    phone = _normalize_national_phone(phone, dial)
    if not name:
        return None, f"{line_label}: supplier name is required."
    if dial not in VALID_DIAL_CODES:
        return None, f"{line_label}: select a valid supplier country code."
    if not phone:
        return None, f"{line_label}: supplier phone number is required."
    if len(phone) != 9 or not phone.isdigit():
        return None, f"{line_label}: enter a valid 9-digit supplier phone number."
    return (
        {
            "supplier_name": name,
            "supplier_phone_country_code": dial,
            "supplier_phone_number": phone,
        },
        None,
    )


def _parse_movement_lines(data, movement_type: str, *, trade_kind: str = ""):
    raw_ids = data.getlist("item_id") if hasattr(data, "getlist") else data.get("item_id") or []
    raw_qtys = data.getlist("quantity") if hasattr(data, "getlist") else data.get("quantity") or []
    raw_prices = (
        data.getlist("buying_price") if hasattr(data, "getlist") else data.get("buying_price") or []
    )
    raw_reasons = data.getlist("reason") if hasattr(data, "getlist") else data.get("reason") or []
    raw_payments = (
        data.getlist("payment_status")
        if hasattr(data, "getlist")
        else data.get("payment_status") or []
    )
    raw_notes = data.getlist("note") if hasattr(data, "getlist") else data.get("note") or []
    raw_serials = (
        data.getlist("serial_numbers")
        if hasattr(data, "getlist")
        else data.get("serial_numbers") or []
    )
    raw_supplier_names = (
        data.getlist("supplier_name")
        if hasattr(data, "getlist")
        else data.get("supplier_name") or []
    )
    raw_supplier_dials = (
        data.getlist("supplier_phone_country_code")
        if hasattr(data, "getlist")
        else data.get("supplier_phone_country_code") or []
    )
    raw_supplier_phones = (
        data.getlist("supplier_phone_number")
        if hasattr(data, "getlist")
        else data.get("supplier_phone_number") or []
    )
    raw_supplier_ids = (
        data.getlist("supplier_id") if hasattr(data, "getlist") else data.get("supplier_id") or []
    )
    raw_refunds = data.getlist("refund") if hasattr(data, "getlist") else data.get("refund") or []
    raw_refund_amounts = (
        data.getlist("refund_amount")
        if hasattr(data, "getlist")
        else data.get("refund_amount") or []
    )
    raw_line_shops = (
        data.getlist("line_shop_id")
        if hasattr(data, "getlist")
        else data.get("line_shop_id") or []
    )

    if isinstance(raw_ids, str):
        raw_ids = [raw_ids]
    if isinstance(raw_qtys, str):
        raw_qtys = [raw_qtys]
    if isinstance(raw_prices, str):
        raw_prices = [raw_prices]
    if isinstance(raw_reasons, str):
        raw_reasons = [raw_reasons]
    if isinstance(raw_payments, str):
        raw_payments = [raw_payments]
    if isinstance(raw_notes, str):
        raw_notes = [raw_notes]
    if isinstance(raw_serials, str):
        raw_serials = [raw_serials]
    if isinstance(raw_supplier_names, str):
        raw_supplier_names = [raw_supplier_names]
    if isinstance(raw_supplier_dials, str):
        raw_supplier_dials = [raw_supplier_dials]
    if isinstance(raw_supplier_phones, str):
        raw_supplier_phones = [raw_supplier_phones]
    if isinstance(raw_supplier_ids, str):
        raw_supplier_ids = [raw_supplier_ids]
    if isinstance(raw_refunds, str):
        raw_refunds = [raw_refunds]
    if isinstance(raw_refund_amounts, str):
        raw_refund_amounts = [raw_refund_amounts]
    if isinstance(raw_line_shops, str):
        raw_line_shops = [raw_line_shops]

    if not raw_ids:
        raise ValidationError("Enter quantity on at least one item.")

    item_meta_by_id = {}
    override_by_item_shop = {}
    item_rows = list(
        Item.objects.filter(pk__in=raw_ids).values_list(
            "pk",
            "track_serial_number",
            "name",
            "shop_price",
            "minimum_selling_price",
            "use_individual_shop_prices",
        )
    )
    for pk, track, name, shop_price, min_price, individual in item_rows:
        item_meta_by_id[str(pk)] = {
            "track": track,
            "name": name,
            "shop_price": shop_price,
            "min_price": min_price,
            "individual": individual,
        }
    if item_meta_by_id:
        for item_id, shop_id, price in ShopItemPrice.objects.filter(
            item_id__in=[pk for pk, *_ in item_rows]
        ).values_list("item_id", "shop_id", "price"):
            override_by_item_shop[(str(item_id), str(shop_id))] = price

    from shops.services import get_company_stock_settings

    stock_req = get_company_stock_settings()
    confirm_high_buy = str(data.get("confirm_high_buying_price") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    lines = []
    errors = []
    for index, item_id in enumerate(raw_ids):
        item_id = str(item_id).strip()
        item_meta = item_meta_by_id.get(item_id) or {}
        tracks_serial = bool(item_meta.get("track"))
        serials = _parse_serial_numbers(
            raw_serials[index] if index < len(raw_serials) else ""
        )
        note = (raw_notes[index] if index < len(raw_notes) else "").strip()
        line_label = f"Item line {index + 1}"

        if tracks_serial and serials:
            if len(serials) != len(set(serials)):
                errors.append(f"{line_label}: duplicate serial numbers are not allowed.")
                continue
            quantity = _quantize_qty(len(serials))
        elif tracks_serial and movement_type != StockMovementType.REQUEST:
            # Stock in/out for tracked items always go through serials.
            # Transfers (REQUEST) may be submitted by quantity only — the
            # sender's serials are auto-picked in apply_stock_movement.
            continue
        else:
            qty_raw = (raw_qtys[index] if index < len(raw_qtys) else "").strip()
            if not qty_raw:
                continue
            try:
                quantity = _parse_qty(qty_raw)
            except ValidationError as exc:
                message = (
                    exc.messages[0] if getattr(exc, "messages", None) else str(exc)
                )
                errors.append(f"{line_label}: {message}")
                continue
            serials = []

        payment_status = ""
        reason = ""
        refund = ""
        refund_amount = None
        buying_price = None
        supplier = None
        is_trade_in = (
            movement_type == StockMovementType.IN
            and trade_kind == StockOutReason.TRADE_IN
        )
        is_trade_out = (
            movement_type == StockMovementType.OUT
            and trade_kind == StockOutReason.TRADE_OUT
        )

        if movement_type == StockMovementType.IN:
            payment_status = (
                raw_payments[index] if index < len(raw_payments) else ""
            ).strip().lower()
            valid_payments = {choice.value for choice in StockPaymentStatus}
            if is_trade_in:
                # Trade-ins are not purchases — payment status stays optional.
                if payment_status not in valid_payments:
                    payment_status = ""
            elif stock_req.require_payment_status_on_in:
                if payment_status not in valid_payments:
                    errors.append(
                        f"{line_label}: choose a payment status (unpaid, paid, or partial)."
                    )
                    continue
            elif payment_status not in valid_payments:
                payment_status = ""

            price_raw = raw_prices[index] if index < len(raw_prices) else ""
            if stock_req.require_buying_price_on_in or str(price_raw).strip():
                try:
                    buying_price = _parse_price(price_raw, "Unit buying price")
                except ValidationError as exc:
                    if stock_req.require_buying_price_on_in or str(price_raw).strip():
                        message = (
                            exc.messages[0] if getattr(exc, "messages", None) else str(exc)
                        )
                        errors.append(f"{line_label}: {message}")
                        continue
            else:
                buying_price = None
            line_shop = (
                str(raw_line_shops[index]).strip()
                if index < len(raw_line_shops)
                else ""
            )
            override = (
                override_by_item_shop.get((item_id, line_shop))
                if item_meta.get("individual")
                else None
            )
            if override is not None and override > 0:
                sell_ceiling = _money_cost(override)
            else:
                sell_ceiling = _money_cost(
                    item_meta.get("shop_price") or item_meta.get("min_price")
                )
            item_name = (item_meta.get("name") or "").strip() or line_label
            if (
                buying_price
                and sell_ceiling > 0
                and buying_price > sell_ceiling
                and not confirm_high_buy
            ):
                errors.append(
                    f"“{item_name}”: unit buying price KSh {buying_price} is above the "
                    f"selling price (KSh {sell_ceiling}). Enter the cost per unit "
                    f"(not the invoice total), or confirm to keep this price."
                )
                continue

            name_raw = raw_supplier_names[index] if index < len(raw_supplier_names) else ""
            dial_raw = raw_supplier_dials[index] if index < len(raw_supplier_dials) else ""
            phone_raw = (
                raw_supplier_phones[index] if index < len(raw_supplier_phones) else ""
            )
            # Dial defaults to +254 in the UI; only treat name/phone as "provided".
            supplier_any = bool(str(name_raw).strip() or str(phone_raw).strip())
            if is_trade_in and not stock_req.require_supplier_on_in:
                # The trade counterparty is stored as-entered (no supplier
                # validation, and they are not upserted into Suppliers).
                supplier = {
                    "supplier_name": str(name_raw).strip().upper()[:160],
                    "supplier_phone_country_code": str(dial_raw).strip()[:8],
                    "supplier_phone_number": str(phone_raw).strip()[:40],
                }
            elif stock_req.require_supplier_on_in or supplier_any:
                supplier, supplier_error = _validate_supplier(
                    name=name_raw,
                    dial=dial_raw,
                    phone=phone_raw,
                    line_label=line_label,
                )
                if supplier_error:
                    errors.append(supplier_error)
                    continue
            else:
                supplier = {
                    "supplier_name": "",
                    "supplier_phone_country_code": "",
                    "supplier_phone_number": "",
                }

        if movement_type == StockMovementType.OUT:
            reason = (raw_reasons[index] if index < len(raw_reasons) else "").strip().lower()
            if is_trade_out:
                # Trade posts force the trade_out reason on every line.
                reason = StockOutReason.TRADE_OUT
            else:
                valid_reasons = {choice.value for choice in StockOutReason}
                if stock_req.require_reason_on_out:
                    if reason not in valid_reasons:
                        errors.append(
                            f"{line_label}: choose a reason (waste, transfer, display, "
                            "supplier return, trade out, or custom)."
                        )
                        continue
                elif reason not in valid_reasons:
                    reason = ""

            if reason == StockOutReason.CUSTOM:
                if not note:
                    errors.append(f"{line_label}: enter a custom reason.")
                    continue
                if len(note) > 200:
                    errors.append(
                        f"{line_label}: custom reason must be 200 characters or fewer."
                    )
                    continue
            elif is_trade_out:
                # Trade-out lines keep a short free-text context note.
                note = note[:200]
            else:
                # Preset reasons do not carry free-text notes from this form.
                note = ""

            if is_trade_out:
                refund = ""
                refund_amount = None
                # The counterparty rides on the supplier_* fields.
                name_raw = (
                    raw_supplier_names[index] if index < len(raw_supplier_names) else ""
                )
                dial_raw = (
                    raw_supplier_dials[index] if index < len(raw_supplier_dials) else ""
                )
                phone_raw = (
                    raw_supplier_phones[index] if index < len(raw_supplier_phones) else ""
                )
                supplier = {
                    "supplier_name": str(name_raw).strip().upper()[:160],
                    "supplier_phone_country_code": str(dial_raw).strip()[:8],
                    "supplier_phone_number": str(phone_raw).strip()[:40],
                }
            else:
                refund = (raw_refunds[index] if index < len(raw_refunds) else "").strip().lower()
                refund_amount = None
                if stock_req.require_refund_on_out:
                    if refund not in ("yes", "no"):
                        errors.append(
                            f"{line_label}: choose whether a refund applies (yes or no)."
                        )
                        continue
                elif refund not in ("yes", "no"):
                    refund = ""

            if refund == "yes":
                amount_raw = (
                    raw_refund_amounts[index] if index < len(raw_refund_amounts) else ""
                )
                try:
                    refund_amount = _parse_price(amount_raw, "Refund amount")
                except ValidationError as exc:
                    message = (
                        exc.messages[0] if getattr(exc, "messages", None) else str(exc)
                    )
                    errors.append(f"{line_label}: {message}")
                    continue
                if refund_amount <= 0:
                    errors.append(f"{line_label}: refund amount must be greater than zero.")
                    continue

        if movement_type == StockMovementType.REQUEST and stock_req.require_note_on_request:
            if not note:
                errors.append(f"{line_label}: enter a note for this request.")
                continue

        line = {
            "item_id": item_id,
            "quantity": quantity,
            "note": note,
            "serial_numbers": serials,
            "track_serial_number": tracks_serial,
        }
        line_shop = (
            str(raw_line_shops[index]).strip()
            if index < len(raw_line_shops)
            else ""
        )
        if line_shop:
            line["shop_id"] = line_shop
        if movement_type == StockMovementType.IN:
            line["buying_price"] = buying_price
            line["payment_status"] = payment_status
            line.update(supplier or {})
            supplier_id_raw = (
                raw_supplier_ids[index] if index < len(raw_supplier_ids) else ""
            )
            line["supplier_id"] = str(supplier_id_raw or "").strip()
            if is_trade_in:
                line["reason"] = StockOutReason.TRADE_IN
        if movement_type == StockMovementType.OUT:
            line["reason"] = reason
            line["refund"] = refund
            line["refund_amount"] = refund_amount
            if supplier:
                line.update(supplier)
        lines.append(line)

    if errors:
        raise ValidationError(errors)
    if not lines:
        raise ValidationError("Enter quantity or serial numbers on at least one item.")
    return lines


def _get_active_shop(shop_id: str, *, label: str = "shop"):
    from shops.models import Shop

    shop_id = (shop_id or "").strip()
    if not shop_id:
        raise ValidationError(f"Select a {label}.")
    shop = Shop.objects.filter(pk=shop_id, is_hidden=False).first()
    if shop is None:
        raise ValidationError(f"Selected {label} was not found.")
    return shop


def actionable_shops_for_profile(profile):
    """Shops the employee may stock in/out/request for (assigned shops when role is shop-scoped)."""
    from employees.models import SHOP_ASSIGNABLE_ROLES
    from shops.models import Shop

    base = Shop.objects.filter(is_hidden=False, is_suspended=False).order_by("name")
    if profile.role in SHOP_ASSIGNABLE_ROLES:
        assigned = list(base.filter(assigned_employees=profile))
        # Session-only view pick (role picker for unallocated staff, or the
        # "Switch shop" user-menu item): narrows the view to that shop. It may
        # only ever be one of the profile's allocated shops — or any active
        # shop while the profile has no allocations.
        acting = getattr(profile, "acting_shop_id", None)
        if acting:
            acting_shop = base.filter(pk=acting).first()
            if acting_shop is not None and (
                not assigned
                or any(shop.pk == acting_shop.pk for shop in assigned)
            ):
                return [acting_shop]
        return assigned
    return list(base)


def _enrich_stock_request_movements(rows):
    for movement in rows:
        movement.units_total = sum(
            (_quantize_qty(line.quantity) for line in movement.lines.all()),
            _ZERO_QTY,
        )
    return rows


def stock_request_qs_for_profile(profile):
    """Stock requests involving shops this profile may access."""
    from django.db.models import Q

    shop_ids = [shop.pk for shop in actionable_shops_for_profile(profile)]
    if not shop_ids:
        return StockMovement.objects.none()
    return (
        StockMovement.objects.filter(movement_type=StockMovementType.REQUEST)
        .filter(Q(shop_id__in=shop_ids) | Q(requested_from_shop_id__in=shop_ids))
        .select_related(
            "shop",
            "requested_from_shop",
            "created_by",
            "created_by__user",
            "responded_by",
            "responded_by__user",
        )
        .prefetch_related("lines__item")
    )


def list_stock_requests_for_profile(
    profile,
    *,
    status=None,
    limit=None,
    start=None,
    end=None,
    shop_id=None,
    item_id=None,
):
    from django.db.models import Q

    qs = stock_request_qs_for_profile(profile)
    if shop_id:
        qs = qs.filter(Q(shop_id=shop_id) | Q(requested_from_shop_id=shop_id))
    if item_id:
        qs = qs.filter(lines__item_id=item_id).distinct()
    if status:
        if status == "approved":
            qs = qs.filter(request_status=StockRequestStatus.FULFILLED)
        elif status in StockRequestStatus.values:
            qs = qs.filter(request_status=status)
    if start is not None:
        qs = qs.filter(created_at__gte=start)
    if end is not None:
        qs = qs.filter(created_at__lt=end)
    if status in (
        StockRequestStatus.FULFILLED,
        StockRequestStatus.DECLINED,
        "approved",
    ):
        qs = qs.order_by("-responded_at", "-created_at")
    else:
        qs = qs.order_by("-created_at")
    if limit:
        qs = qs[:limit]
    return _enrich_stock_request_movements(list(qs))


def build_request_item_audit_rows(requests, item_id):
    """Flatten request lines for one item into an audit transaction list."""
    from django.utils import timezone

    try:
        item_pk = int(item_id)
    except (TypeError, ValueError):
        return [], None, {
            "pending": _ZERO_QTY,
            "fulfilled": _ZERO_QTY,
            "declined": _ZERO_QTY,
            "total": _ZERO_QTY,
            "count": 0,
        }

    rows = []
    selected_item = None
    units_pending = _ZERO_QTY
    units_fulfilled = _ZERO_QTY
    units_declined = _ZERO_QTY

    for req in requests or []:
        for line in req.lines.all():
            if int(line.item_id or 0) != item_pk:
                continue
            if selected_item is None:
                selected_item = line.item
            qty = _quantize_qty(line.quantity)
            status = (req.request_status or "").strip().lower()
            if status == StockRequestStatus.FULFILLED:
                units_fulfilled += qty
            elif status == StockRequestStatus.DECLINED:
                units_declined += qty
            else:
                units_pending += qty
            when = req.responded_at or req.created_at
            if status == StockRequestStatus.PENDING and req.created_by:
                actor = req.created_by
                actor_label = "Requested"
            elif req.responded_by:
                actor = req.responded_by
                actor_label = (
                    "Approved"
                    if status == StockRequestStatus.FULFILLED
                    else "Declined"
                )
            else:
                actor = req.created_by
                actor_label = "Requested"
            rows.append(
                {
                    "request": req,
                    "line": line,
                    "item": line.item,
                    "quantity": qty,
                    "status": status,
                    "when": when,
                    "actor": actor,
                    "actor_label": actor_label,
                    "note": (line.note or req.notes or "").strip(),
                }
            )

    rows.sort(
        key=lambda row: (
            row["when"] or timezone.now(),
            int(getattr(row["request"], "pk", 0) or 0),
            int(getattr(row["line"], "pk", 0) or 0),
        ),
        reverse=True,
    )
    summary = {
        "pending": units_pending,
        "fulfilled": units_fulfilled,
        "declined": units_declined,
        "total": units_pending + units_fulfilled + units_declined,
        "count": len(rows),
    }
    return rows, selected_item, summary


def summarize_stock_requests_for_profile(profile):
    qs = stock_request_qs_for_profile(profile)
    return {
        "pending": qs.filter(request_status=StockRequestStatus.PENDING).count(),
        "fulfilled": qs.filter(request_status=StockRequestStatus.FULFILLED).count(),
        "declined": qs.filter(request_status=StockRequestStatus.DECLINED).count(),
    }


LOW_STOCK_USAGE_WEEKS = 13


def threshold_from_weekly_avg(avg_week):
    """Whole units from a weekly average.

    Any usage above zero becomes at least 1, so a slow seller is not shown as 0.
    """
    try:
        value = float(avg_week or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value <= 0:
        return 0
    return max(1, int(value + 0.5))


def weekly_usage_avg_by_item_shop(item_ids, shop_ids, *, weeks=LOW_STOCK_USAGE_WEEKS):
    """Typical weekly net sales over a long window, one whole number per item/shop."""
    from datetime import timedelta

    from django.db.models import Sum
    from django.utils import timezone

    from shops.models import (
        ShopReceipt,
        ShopReceiptKind,
        ShopReceiptLine,
        ShopReceiptStatus,
    )

    averages = {}
    if not item_ids or not shop_ids or weeks < 1:
        return averages

    end = timezone.now()
    start = end - timedelta(days=weeks * 7)
    receipt_ids = ShopReceipt.objects.filter(
        shop_id__in=shop_ids,
        created_at__gte=start,
        created_at__lt=end,
        kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
    ).exclude(status=ShopReceiptStatus.CANCELLED)
    rows = (
        ShopReceiptLine.objects.filter(
            item_id__in=item_ids,
            receipt_id__in=receipt_ids,
        )
        .values("item_id", "receipt__shop_id")
        .annotate(sold=Sum("quantity"), returned=Sum("returned_quantity"))
    )
    for row in rows:
        net = max(
            0.0,
            float(row["sold"] or 0) - float(row["returned"] or 0),
        )
        averages[(row["item_id"], row["receipt__shop_id"])] = (
            threshold_from_weekly_avg(net / weeks)
        )
    return averages


def item_wholesale_sale_advice(item_ids, shop_ids=None):
    """Advise wholesale thresholds from sale + credit transactions.

    For each item returns:
    - avg_sold_qty: average net units bought per sale/credit transaction
    - transaction_count: number of sale/credit receipts that include the item
    - suggested_from_qty: recommended wholesale-from quantity
    - suggested_wholesale_price: average unit price on transactions at/above that qty
    """
    from decimal import Decimal
    from statistics import mean

    from django.db.models import Avg, DecimalField, F, Sum, Value
    from django.db.models.functions import Greatest

    from shops.models import ShopReceiptKind, ShopReceiptLine, ShopReceiptStatus

    advice = {}
    ids = [int(pk) for pk in (item_ids or []) if pk]
    if not ids:
        return advice

    net_qty = Greatest(
        F("quantity") - F("returned_quantity"),
        Value(0),
        output_field=DecimalField(max_digits=14, decimal_places=3),
    )
    lines = (
        ShopReceiptLine.objects.filter(
            item_id__in=ids,
            receipt__kind__in=(ShopReceiptKind.SALE, ShopReceiptKind.CREDIT),
        )
        .exclude(receipt__status=ShopReceiptStatus.CANCELLED)
        .annotate(net_qty=net_qty)
        .filter(net_qty__gt=0)
    )
    if shop_ids:
        lines = lines.filter(receipt__shop_id__in=list(shop_ids))

    # Sum qty per receipt first, then average across transactions.
    per_txn = list(
        lines.values("item_id", "receipt_id")
        .annotate(
            txn_qty=Sum("net_qty"),
            txn_unit_price=Avg("unit_price"),
        )
        .order_by()
    )

    by_item: dict[int, list[dict]] = {}
    for row in per_txn:
        item_id = row["item_id"]
        qty = float(row["txn_qty"] or 0)
        if qty <= 0:
            continue
        by_item.setdefault(item_id, []).append(
            {
                "qty": qty,
                "unit_price": row["txn_unit_price"],
            }
        )

    for item_id, txns in by_item.items():
        qtys = [row["qty"] for row in txns]
        avg_qty = mean(qtys) if qtys else 0.0
        suggested = max(1, int(avg_qty + 0.5)) if avg_qty > 0 else 0
        volume_prices = [
            Decimal(str(row["unit_price"]))
            for row in txns
            if row["unit_price"] is not None and row["qty"] >= suggested
        ]
        suggested_price = None
        if volume_prices:
            suggested_price = (
                sum(volume_prices) / Decimal(len(volume_prices))
            ).quantize(Decimal("0.01"))
        advice[item_id] = {
            "avg_sold_qty": round(avg_qty, 1) if avg_qty else 0,
            "transaction_count": len(txns),
            "line_count": len(txns),  # backwards-compatible alias
            "suggested_from_qty": suggested,
            "suggested_wholesale_price": suggested_price,
        }

    return advice


def suggest_wholesale_unit_price(
    *,
    list_price,
    minimum_selling_price,
    avg_buy_price=None,
    historical_price=None,
):
    """Suggest a wholesale unit price between buy cost and selling price.

    Rules:
    - above average buying cost (when known)
    - at or above the minimum selling price
    - below the list/selling price
    Prefers a clamped historical volume price, otherwise the midpoint of the band.
    """
    from decimal import Decimal, ROUND_HALF_UP

    list_p = _money_cost(list_price)
    min_sell = _money_cost(minimum_selling_price)
    buy = _money_cost(avg_buy_price) if avg_buy_price is not None else Decimal("0.00")
    hist = (
        _money_cost(historical_price) if historical_price is not None else Decimal("0.00")
    )

    if list_p <= 0:
        return None

    # Selling ceiling is strictly below list so there is a real discount.
    ceiling = (list_p - Decimal("0.01")).quantize(Decimal("0.01"))
    if ceiling <= 0:
        return None

    floor_candidates = [Decimal("0.01")]
    if buy > 0:
        # Stay above buy cost by at least 1 cent when possible.
        floor_candidates.append((buy + Decimal("0.01")).quantize(Decimal("0.01")))
    if min_sell > 0:
        floor_candidates.append(min_sell)
    floor = max(floor_candidates)

    if floor >= ceiling:
        # No profitable discount band between buy and list.
        return None

    if hist > 0:
        suggested = min(max(hist, floor), ceiling)
    else:
        suggested = ((floor + ceiling) / Decimal("2")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    if suggested <= buy:
        suggested = floor
    if suggested >= list_p:
        suggested = ceiling
    if suggested < floor or suggested > ceiling:
        return None
    return suggested


def _shop_stock_alert_payload(stock, threshold):
    return {
        "item_id": stock.item_id,
        "shop_id": stock.shop_id,
        "name": stock.item.name,
        "category": stock.item.category,
        "quantity": _format_qty(stock.quantity),
        "threshold": int(threshold or 0),
    }


def list_shop_low_stock_alerts(shop, *, limit=80):
    """Items at this shop that are at or below their per-shop alert quantity.

    Manual Alert at values are compared in SQL. Unset rows use the weekly
    average, loaded only for this shop's auto items.
    """
    if shop is None:
        return []
    base = ShopStock.objects.filter(
        shop=shop,
        item__low_stock_notify=True,
        item__is_suspended=False,
    ).select_related("item").only(
        "quantity",
        "low_stock_threshold",
        "low_stock_manual",
        "item_id",
        "item__name",
        "item__category",
        "item__low_stock_notify",
        "item__is_suspended",
    )
    alerts = [
        _shop_stock_alert_payload(stock, stock.low_stock_threshold)
        for stock in base.filter(
            low_stock_manual=True,
            quantity__lte=F("low_stock_threshold"),
        ).order_by("item__name", "item_id")[:limit]
    ]
    remaining = limit - len(alerts)
    if remaining <= 0:
        return alerts[:limit]

    auto_rows = list(
        base.filter(low_stock_manual=False).order_by("item__name", "item_id")
    )
    if not auto_rows:
        return alerts
    usage = weekly_usage_avg_by_item_shop(
        [stock.item_id for stock in auto_rows],
        [shop.pk],
    )
    seen = {row["item_id"] for row in alerts}
    for stock in auto_rows:
        if stock.item_id in seen:
            continue
        threshold = threshold_from_weekly_avg(
            usage.get((stock.item_id, shop.pk), 0)
        )
        if _quantize_qty(stock.quantity) > threshold:
            continue
        alerts.append(_shop_stock_alert_payload(stock, threshold))
        seen.add(stock.item_id)
        if len(alerts) >= limit:
            break
    alerts.sort(key=lambda row: ((row["name"] or "").lower(), row["item_id"]))
    return alerts[:limit]


def shop_has_low_stock_alerts(shop) -> bool:
    """Cheap existence check used after open/close, not a full alert payload."""
    if shop is None:
        return False
    base = ShopStock.objects.filter(
        shop=shop,
        item__low_stock_notify=True,
        item__is_suspended=False,
    )
    if (
        base.filter(low_stock_manual=True, quantity__lte=F("low_stock_threshold"))
        .order_by()
        .exists()
    ):
        return True
    auto_rows = list(
        base.filter(low_stock_manual=False)
        .order_by()
        .values_list("item_id", "quantity")
    )
    if not auto_rows:
        return False
    usage = weekly_usage_avg_by_item_shop(
        [item_id for item_id, _qty in auto_rows],
        [shop.pk],
    )
    for item_id, quantity in auto_rows:
        threshold = threshold_from_weekly_avg(usage.get((item_id, shop.pk), 0))
        if _quantize_qty(quantity) <= threshold:
            return True
    return False


def _assert_shop_allowed(profile, shop, *, label: str = "shop"):
    from employees.models import SHOP_ASSIGNABLE_ROLES

    if profile.role not in SHOP_ASSIGNABLE_ROLES:
        return
    if not profile.assigned_shops.filter(pk=shop.pk).exists():
        raise ValidationError(f"You are not allocated to the selected {label}.")


def apply_stock_movement(
    profile, movement_type: str, data, *, entry_source: str = ""
) -> StockMovement:
    if movement_type not in {
        StockMovementType.IN,
        StockMovementType.OUT,
        StockMovementType.REQUEST,
    }:
        raise ValidationError("Unknown stock action.")

    source = (entry_source or "").strip()
    if source and source not in {choice.value for choice in StockEntrySource}:
        raise ValidationError("Unknown stock entry source.")

    trade_kind = ""
    if source == StockEntrySource.TRADE_OUT:
        trade_kind = StockOutReason.TRADE_OUT
    elif source == StockEntrySource.TRADE_IN:
        trade_kind = StockOutReason.TRADE_IN

    line_payloads = _parse_movement_lines(
        data, movement_type, trade_kind=trade_kind
    )

    if movement_type == StockMovementType.REQUEST:
        # shop_id = sending shop. requested_from_shop_id = receiving shop.
        sending_shop = _get_active_shop(
            data.get("shop_id"), label="sending shop"
        )
        _assert_shop_allowed(profile, sending_shop, label="sending shop")
        dest_id = str(data.get("requested_from_shop_id") or "").strip()
        if not dest_id:
            # Fall back to a single line shop that differs from the sender.
            for line in line_payloads:
                sid = str(line.get("shop_id") or "").strip()
                if sid and sid != str(sending_shop.pk):
                    dest_id = sid
                    break
        if not dest_id:
            raise ValidationError("Select a shop to transfer stock to.")
        if str(dest_id) == str(sending_shop.pk):
            raise ValidationError(
                "Sending shop and receiving shop must be different."
            )
        destination = _get_active_shop(dest_id, label="receiving shop")
        if destination.is_suspended:
            raise ValidationError(f"Shop “{destination.name}” is suspended.")
        for line in line_payloads:
            line["shop_id"] = str(sending_shop.pk)
        shop_groups = [(sending_shop, line_payloads, destination)]
    else:
        # Group lines by shop (per-line shop_id from multi-shop matrix, else form shop_id).
        fallback_shop_id = str(data.get("shop_id") or "").strip()
        grouped: dict[str, list] = {}
        for line in line_payloads:
            sid = str(line.get("shop_id") or fallback_shop_id).strip()
            if not sid:
                raise ValidationError("Select a shop for each stock line.")
            line["shop_id"] = sid
            grouped.setdefault(sid, []).append(line)

        shop_groups = []
        for sid, lines in grouped.items():
            shop = _get_active_shop(sid, label="shop")
            _assert_shop_allowed(profile, shop)
            if shop.is_suspended:
                raise ValidationError(f"Shop “{shop.name}” is suspended.")
            shop_groups.append((shop, lines, None))

    last_movement = None
    with transaction.atomic():
        all_item_ids = [
            line["item_id"] for _shop, lines, _from in shop_groups for line in lines
        ]
        items = {
            str(item.pk): item
            for item in Item.objects.select_for_update().filter(pk__in=all_item_ids)
        }

        for shop, group_lines, requested_from in shop_groups:
            prepared = []
            errors = []
            for line in group_lines:
                item = items.get(line["item_id"])
                if item is None:
                    errors.append("One of the selected items could not be found.")
                    continue
                if item.is_suspended and movement_type != StockMovementType.REQUEST:
                    errors.append(f"“{item.name}” is suspended and cannot be moved.")
                    continue

                shop_stock, _ = ShopStock.objects.select_for_update().get_or_create(
                    shop=shop,
                    item=item,
                    defaults={"quantity": 0},
                )
                line["shop_stock"] = shop_stock

                serials = line.get("serial_numbers") or []
                if item.track_serial_number and movement_type in {
                    StockMovementType.IN,
                    StockMovementType.OUT,
                    StockMovementType.REQUEST,
                }:
                    if movement_type == StockMovementType.REQUEST and not serials:
                        # Transfers may be submitted by quantity only — auto-pick
                        # available serials at the sending shop so the line still
                        # carries specific units for the receiver to confirm.
                        wanted = int(line["quantity"])
                        if line["quantity"] != wanted:
                            errors.append(
                                f"“{item.name}” at {shop.name}: serial items "
                                "transfer in whole units — select serials or "
                                "enter a whole quantity."
                            )
                            continue
                        picked_rows = list(
                            ItemSerial.objects.select_for_update()
                            .filter(item=item, shop=shop, is_available=True)
                            .order_by("serial_number")[:wanted]
                        )
                        if len(picked_rows) != wanted:
                            errors.append(
                                f"“{item.name}”: only {len(picked_rows)} serial"
                                f"{'s' if len(picked_rows) != 1 else ''} in stock at "
                                f"{shop.name} (transfer {wanted}). Select serials "
                                "or lower the quantity."
                            )
                            continue
                        serials = [row.serial_number for row in picked_rows]
                        line["serial_numbers"] = serials
                    if not serials:
                        errors.append(
                            f"“{item.name}” at {shop.name} requires serial numbers."
                        )
                        continue
                    if len(serials) != line["quantity"]:
                        errors.append(
                            f"“{item.name}” at {shop.name}: quantity must match serial count."
                        )
                        continue

                    if movement_type == StockMovementType.IN:
                        existing_rows = list(
                            ItemSerial.objects.select_for_update().filter(
                                item=item, serial_number__in=serials
                            )
                        )
                        available_dupes = [
                            row.serial_number
                            for row in existing_rows
                            if row.is_available
                        ]
                        if available_dupes:
                            errors.append(
                                f"“{item.name}”: serial already in stock "
                                f"({', '.join(sorted(available_dupes)[:5])}"
                                f"{'…' if len(available_dupes) > 5 else ''})."
                            )
                            continue
                        line["reactivate_serials"] = {
                            row.serial_number: row
                            for row in existing_rows
                            if not row.is_available
                        }

                    if movement_type in {
                        StockMovementType.OUT,
                        StockMovementType.REQUEST,
                    }:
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
                        line["serial_objects"] = available

                if movement_type == StockMovementType.OUT:
                    if shop_stock.quantity < line["quantity"]:
                        errors.append(
                            f"Insufficient stock for “{item.name}” at {shop.name} "
                            f"(available {shop_stock.quantity}, requested {line['quantity']})."
                        )
                        continue
                if movement_type == StockMovementType.REQUEST:
                    if shop_stock.quantity < line["quantity"]:
                        errors.append(
                            f"Insufficient stock for “{item.name}” at {shop.name} "
                            f"(available {shop_stock.quantity}, transfer {line['quantity']})."
                        )
                        continue
                prepared.append((item, line))

            if errors:
                raise ValidationError(errors)
            if not prepared:
                raise ValidationError("Select at least one valid item.")

            out_fallback_costs = {}
            if movement_type == StockMovementType.OUT:
                out_fallback_costs = last_buying_prices_for_items(
                    [item.pk for item, _line in prepared],
                    prefer_shop_id=shop.pk,
                )

            movement = StockMovement.objects.create(
                movement_type=movement_type,
                entry_source=source,
                shop=shop,
                requested_from_shop=requested_from,
                request_status=(
                    StockRequestStatus.PENDING
                    if movement_type == StockMovementType.REQUEST
                    else ""
                ),
                supplier_notified=(
                    False if movement_type == StockMovementType.REQUEST else True
                ),
                created_by=profile,
            )
            last_movement = movement

            paid_total = Decimal("0.00")
            for item, line in prepared:
                out_unit_cost = None
                if movement_type == StockMovementType.OUT:
                    out_unit_cost = resolve_sale_unit_cost(
                        line["shop_stock"],
                        fallback=out_fallback_costs.get(item.pk),
                        sell_ceiling=item.price_for_shop(shop),
                    )
                    line["unit_cost"] = out_unit_cost
                StockMovementLine.objects.create(
                    movement=movement,
                    item=item,
                    quantity=line["quantity"],
                    buying_price=line.get("buying_price"),
                    unit_cost=out_unit_cost or Decimal("0.00"),
                    payment_status=line.get("payment_status", ""),
                    reason=line.get("reason", ""),
                    refund=line.get("refund", ""),
                    refund_amount=line.get("refund_amount"),
                    note=line.get("note", ""),
                    serial_numbers=line.get("serial_numbers") or [],
                    supplier_name=line.get("supplier_name", ""),
                    supplier_phone_country_code=line.get(
                        "supplier_phone_country_code", ""
                    ),
                    supplier_phone_number=line.get("supplier_phone_number", ""),
                )
                if movement_type == StockMovementType.IN:
                    status = (line.get("payment_status") or "").strip()
                    if status == StockPaymentStatus.PAID:
                        qty = _quantize_qty(line["quantity"])
                        unit = Decimal(line.get("buying_price") or 0)
                        paid_total += (unit * qty).quantize(Decimal("0.01"))

                shop_stock = line["shop_stock"]

                if movement_type == StockMovementType.IN:
                    if item.track_serial_number:
                        reactivate = line.get("reactivate_serials") or {}
                        create_serials = []
                        for serial in line["serial_numbers"]:
                            existing = reactivate.get(serial)
                            if existing:
                                existing.is_available = True
                                existing.shop = shop
                                existing.save(
                                    update_fields=[
                                        "is_available",
                                        "shop",
                                        "updated_at",
                                    ]
                                )
                            else:
                                create_serials.append(
                                    ItemSerial(
                                        item=item,
                                        shop=shop,
                                        serial_number=serial,
                                        is_available=True,
                                    )
                                )
                        if create_serials:
                            ItemSerial.objects.bulk_create(create_serials)
                    apply_stock_in_average_cost(
                        shop_stock,
                        qty=line["quantity"],
                        unit_cost=line.get("buying_price") or 0,
                    )
                    shop_stock.quantity = _quantize_qty(shop_stock.quantity) + line[
                        "quantity"
                    ]
                    shop_stock.save(
                        update_fields=["quantity", "average_cost", "updated_at"]
                    )
                    item.stock = _quantize_qty(item.stock) + line["quantity"]
                    item.save(update_fields=["stock", "updated_at"])

                elif movement_type == StockMovementType.OUT:
                    if item.track_serial_number:
                        serial_objects = line.get("serial_objects") or {}
                        for serial in line["serial_numbers"]:
                            obj = serial_objects[serial]
                            obj.is_available = False
                            obj.save(update_fields=["is_available", "updated_at"])
                    shop_stock.quantity = _quantize_qty(shop_stock.quantity) - line[
                        "quantity"
                    ]
                    shop_stock.save(update_fields=["quantity", "updated_at"])
                    item.stock = max(
                        _ZERO_QTY, _quantize_qty(item.stock) - line["quantity"]
                    )
                    item.save(update_fields=["stock", "updated_at"])
                    # average_cost is unchanged on outbound; unit_cost was stamped on the line.

            if movement_type == StockMovementType.IN:
                if trade_kind != StockOutReason.TRADE_IN:
                    # Trade counterparties are kept on the lines only — they
                    # are not suppliers.
                    upsert_suppliers_from_lines([line for _item, line in prepared])
                if paid_total > 0:
                    line_statuses = {
                        (line.get("payment_status") or "").strip()
                        for _item, line in prepared
                    }
                    if line_statuses == {StockPaymentStatus.PAID}:
                        movement_status = StockPaymentStatus.PAID
                    else:
                        movement_status = StockPaymentStatus.PARTIAL
                    movement.amount_paid = paid_total
                    movement.payment_status = movement_status
                    movement.save(update_fields=["amount_paid", "payment_status"])

    if (
        last_movement is not None
        and last_movement.movement_type == StockMovementType.IN
        and last_movement.entry_source
        in {StockEntrySource.BUY_ITEMS, StockEntrySource.STOCK_MANAGEMENT}
    ):
        try:
            from communications.automations import maybe_send_stock_supplier_notice

            maybe_send_stock_supplier_notice(last_movement)
        except Exception:
            import logging

            logging.getLogger(__name__).exception("Buy stock WhatsApp share failed")

    if (
        last_movement is not None
        and last_movement.movement_type == StockMovementType.REQUEST
        and last_movement.request_status == StockRequestStatus.PENDING
    ):
        movement_id = last_movement.pk

        def _push_stock_request():
            try:
                from employees.web_push import notify_stock_request_created

                fresh = (
                    StockMovement.objects.select_related("shop", "requested_from_shop")
                    .filter(pk=movement_id)
                    .first()
                )
                if fresh is not None:
                    notify_stock_request_created(fresh)
            except Exception:
                import logging

                logging.getLogger(__name__).exception(
                    "Web Push stock-request alert failed for movement %s",
                    movement_id,
                )

        transaction.on_commit(_push_stock_request)

    return last_movement


def _normalize_serial_list(values) -> list[str]:
    seen = set()
    serials = []
    for value in values or []:
        serial = str(value or "").strip().upper()
        if not serial or serial in seen:
            continue
        seen.add(serial)
        serials.append(serial)
    return serials


def _normalize_transfer_response_reason(reason: str) -> str:
    text = " ".join(str(reason or "").split()).strip()
    if not text:
        raise ValidationError(
            "Enter a reason for cancelling or declining this transfer "
            "(for example: wrong quantity)."
        )
    if len(text) < 3:
        raise ValidationError("Reason must be at least 3 characters.")
    return text[:500]


def cancel_pending_stock_transfer(*, movement: StockMovement, profile, reason: str):
    """Cancel a pending transfer from the sending shop / stock-management side.

    Stock has not moved yet, so this only marks the transfer declined and stores
    the reason for the receiving shop / audit trail.
    """
    from django.utils import timezone

    from employees.module_permissions import employee_may

    note = _normalize_transfer_response_reason(reason)

    with transaction.atomic():
        locked = (
            StockMovement.objects.select_for_update()
            .select_related("shop", "requested_from_shop")
            .filter(pk=movement.pk)
            .first()
        )
        if locked is None:
            raise ValidationError("This stock transfer could not be found.")
        movement = locked

        if (
            movement.movement_type != StockMovementType.REQUEST
            or movement.request_status != StockRequestStatus.PENDING
        ):
            raise ValidationError("This stock transfer is no longer pending.")

        sender = movement.shop
        if sender is None:
            raise ValidationError("This stock transfer is missing the sending shop.")

        _assert_shop_allowed(profile, sender, label="sending shop")
        if not (
            employee_may(profile, "stock-management", "request")
            or employee_may(profile, "my-shop", "respond_stock_request")
        ):
            raise ValidationError(
                "You do not have permission to cancel stock transfers."
            )

        movement.request_status = StockRequestStatus.DECLINED
        movement.response_note = note
        # Sender cancelled — they already know; receiving shop drops it from pending.
        movement.requester_notified = True
        movement.supplier_notified = True
        movement.responded_by = profile
        movement.responded_at = timezone.now()
        movement.save(
            update_fields=[
                "request_status",
                "response_note",
                "requester_notified",
                "supplier_notified",
                "responded_by",
                "responded_at",
            ]
        )
        return movement


def _notify_stock_request_decided(movement):
    try:
        from employees.web_push import notify_stock_request_decided

        notify_stock_request_decided(movement)
    except Exception:
        import logging

        logging.getLogger(__name__).exception(
            "Web Push stock-decision alert failed for movement %s",
            getattr(movement, "pk", None),
        )


@transaction.atomic
def respond_to_stock_request(
    *,
    movement: StockMovement,
    profile,
    decision: str,
    login_code: str,
    serials_by_line: dict | None = None,
    quantities_by_line: dict | None = None,
    reason: str = "",
):
    """Confirm or decline a pending transfer at the receiving shop.

    On accept, received quantities must match what was sent — then stock moves
    from the sending shop to the receiving shop. Decline leaves stock unchanged
    and requires a reason (for example wrong quantity).
    """
    from django.utils import timezone

    from employees.services import verify_active_employee_code

    decision = (decision or "").strip().lower()
    if decision not in ("accept", "decline"):
        raise ValidationError("Choose accept or decline.")

    locked = (
        StockMovement.objects.select_for_update()
        .select_related("shop", "requested_from_shop")
        .filter(pk=movement.pk)
        .first()
    )
    if locked is None:
        raise ValidationError("This stock transfer could not be found.")
    movement = locked

    if (
        movement.movement_type != StockMovementType.REQUEST
        or movement.request_status != StockRequestStatus.PENDING
    ):
        raise ValidationError("This stock transfer is no longer pending.")

    sender = movement.shop
    receiver = movement.requested_from_shop
    if sender is None or receiver is None:
        raise ValidationError("This stock transfer is missing shop details.")

    authorising = verify_active_employee_code(login_code)
    if authorising is None:
        raise ValidationError("Enter a valid active staff 6-digit ID.")

    from employees.module_permissions import employee_may

    # Floor staff confirm via MY-SHOP; IT / managers may also complete from
    # stock-management Transfer Stock.
    if not (
        employee_may(authorising, "my-shop", "respond_stock_request")
        or employee_may(authorising, "stock-management", "request")
    ):
        raise ValidationError(
            "You do not have permission to confirm or decline stock transfers."
        )
    _assert_shop_allowed(authorising, receiver, label="receiving shop")

    # Prefer the authorising employee as responder when available.
    if authorising is not None:
        profile = authorising

    if decision == "decline":
        note = _normalize_transfer_response_reason(reason)
        movement.request_status = StockRequestStatus.DECLINED
        movement.response_note = note
        movement.requester_notified = False
        movement.supplier_notified = True
        movement.responded_by = profile
        movement.responded_at = timezone.now()
        movement.save(
            update_fields=[
                "request_status",
                "response_note",
                "requester_notified",
                "supplier_notified",
                "responded_by",
                "responded_at",
            ]
        )
        transaction.on_commit(lambda: _notify_stock_request_decided(movement))
        return movement

    serials_by_line = serials_by_line or {}
    quantities_by_line = quantities_by_line or {}
    lines = list(
        movement.lines.select_related("item").select_for_update().order_by("pk")
    )
    if not lines:
        raise ValidationError("This stock transfer has no items.")

    prepared = []
    errors = []
    for line in lines:
        item = line.item
        sent_qty = _quantize_qty(line.quantity)
        raw_qty = quantities_by_line.get(str(line.pk))
        if raw_qty in (None, ""):
            errors.append(f"“{item.name}”: enter the quantity received.")
            continue
        try:
            received_qty = _parse_qty(str(raw_qty).strip(), "Received quantity")
        except ValidationError:
            errors.append(f"“{item.name}”: enter a valid received quantity.")
            continue

        if received_qty != sent_qty:
            errors.append(
                f"“{item.name}”: received quantity does not match this transfer. "
                f"Decline if the count is wrong."
            )
            continue

        sender_stock, _ = ShopStock.objects.select_for_update().get_or_create(
            shop=sender,
            item=item,
            defaults={"quantity": 0},
        )
        receiver_stock, _ = ShopStock.objects.select_for_update().get_or_create(
            shop=receiver,
            item=item,
            defaults={"quantity": 0},
        )

        if sender_stock.quantity < sent_qty:
            errors.append(
                f"Insufficient stock for “{item.name}” at {sender.name} "
                f"(available {sender_stock.quantity}, transfer {sent_qty})."
            )
            continue

        serial_objects = {}
        serials = []
        if item.track_serial_number and sent_qty > 0:
            # Prefer serials chosen when the transfer was created; allow an
            # explicit confirm-time override, then legacy auto-pick for older
            # quantity-only transfers that have no serials stored yet.
            posted = _normalize_serial_list(serials_by_line.get(str(line.pk)) or [])
            stored = _normalize_serial_list(line.serial_numbers or [])
            serials = posted or stored
            if not serials:
                available_rows = list(
                    ItemSerial.objects.select_for_update()
                    .filter(item=item, shop=sender, is_available=True)
                    .order_by("serial_number")[: int(sent_qty)]
                )
                serials = [row.serial_number for row in available_rows]
                serial_objects = {row.serial_number: row for row in available_rows}
            if len(serials) != sent_qty:
                errors.append(
                    f"“{item.name}”: need {sent_qty} serial number"
                    f"{'s' if sent_qty != 1 else ''} available at {sender.name}."
                )
                continue
            if not serial_objects:
                available = {
                    serial.serial_number: serial
                    for serial in ItemSerial.objects.select_for_update().filter(
                        item=item,
                        shop=sender,
                        serial_number__in=serials,
                        is_available=True,
                    )
                }
                missing = [s for s in serials if s not in available]
                if missing:
                    errors.append(
                        f"“{item.name}”: serial not in stock at {sender.name} "
                        f"({', '.join(missing[:5])}{'…' if len(missing) > 5 else ''})."
                    )
                    continue
                serial_objects = available

        prepared.append(
            {
                "line": line,
                "item": item,
                "sent_qty": sent_qty,
                "sender_stock": sender_stock,
                "receiver_stock": receiver_stock,
                "serials": serials,
                "serial_objects": serial_objects,
            }
        )

    if errors:
        raise ValidationError(errors)

    for row in prepared:
        line = row["line"]
        item = row["item"]
        qty = row["sent_qty"]
        sender_stock = row["sender_stock"]
        receiver_stock = row["receiver_stock"]

        if qty > 0 and item.track_serial_number:
            for serial in row["serials"]:
                obj = row["serial_objects"][serial]
                obj.shop = receiver
                obj.is_available = True
                obj.save(update_fields=["shop", "is_available", "updated_at"])
            line.serial_numbers = row["serials"]
            line.save(update_fields=["serial_numbers"])

        if qty <= 0:
            continue

        transfer_unit_cost = _money_cost(getattr(sender_stock, "average_cost", 0))
        apply_stock_in_average_cost(
            receiver_stock,
            qty=qty,
            unit_cost=transfer_unit_cost,
        )
        sender_stock.quantity -= qty
        sender_stock.save(update_fields=["quantity", "updated_at"])
        receiver_stock.quantity += qty
        receiver_stock.save(
            update_fields=["quantity", "average_cost", "updated_at"]
        )

    movement.request_status = StockRequestStatus.FULFILLED
    movement.requester_notified = False
    movement.supplier_notified = True
    movement.responded_by = profile
    movement.responded_at = timezone.now()
    movement.save(
        update_fields=[
            "request_status",
            "requester_notified",
            "supplier_notified",
            "responded_by",
            "responded_at",
        ]
    )
    transaction.on_commit(lambda: _notify_stock_request_decided(movement))
    return movement


STOCK_PRINT_LAYOUTS = ("items", "prices", "stock", "balances")

# Dual-column A4 list: 297mm page minus 6mm top and 7mm bottom.
_STOCK_PRINT_A4_PAGE_MM = 284.0
_STOCK_PRINT_A4_HEADER_MM = 18.0
_STOCK_PRINT_A4_FOOTNOTE_MM = 8.0
_STOCK_PRINT_A4_CATEGORY_MM = 6.2
_STOCK_PRINT_A4_ROW_MM = 4.7
_STOCK_PRINT_A4_GAP_MM = 1.5
# Legacy single-column table (item price list) still uses the older rhythm.
_STOCK_PRINT_A4_LEGACY_PAGE_MM = 280.0
_STOCK_PRINT_A4_LEGACY_HEADER_MM = 20.0
_STOCK_PRINT_A4_LEGACY_FOOTNOTE_MM = 6.0
_STOCK_PRINT_A4_LEGACY_CATEGORY_MM = 7.2
_STOCK_PRINT_A4_LEGACY_ROW_MM = 5.0
_STOCK_PRINT_A4_LEGACY_GAP_MM = 1.5


def stock_print_a4_uses_dual_columns(document: dict | None) -> bool:
    """A4 packs two item lists side-by-side when columns still fit."""
    if not document:
        return False
    layout = (document.get("layout") or "").strip().lower()
    if layout not in STOCK_PRINT_LAYOUTS:
        return False
    shop_count = len(document.get("shops") or [])
    # Multi-shop price/stock/balance grids need the full page width.
    if layout in ("prices", "stock", "balances") and shop_count > 1:
        return False
    return True


def pair_stock_print_a4_rows(document: dict | None) -> dict | None:
    """Attach left/right lists for the dual half-page A4 sheet.

    Rows are interleaved so both halves fill together: odd items on the
    left, even items on the right. Also keeps ``pairs`` for PDF/table use.
    """
    if not document:
        return document
    if not stock_print_a4_uses_dual_columns(document):
        document["a4_dual"] = False
        return document
    document["a4_dual"] = True
    for group in document.get("categories") or []:
        rows = list(group.get("rows") or [])
        left_rows = rows[0::2]
        right_rows = rows[1::2]
        pairs = []
        for index in range(max(len(left_rows), len(right_rows))):
            pairs.append(
                {
                    "left": left_rows[index] if index < len(left_rows) else None,
                    "right": right_rows[index] if index < len(right_rows) else None,
                }
            )
        group["left_rows"] = left_rows
        group["right_rows"] = right_rows
        group["pairs"] = pairs
    return document


def estimate_stock_print_a4_pages(document: dict | None) -> int:
    """Estimate how many A4 sheets the stock print document will use."""
    import math

    if not document:
        return 1
    categories = document.get("categories") or []
    item_count = int(document.get("item_count") or 0)
    if item_count <= 0 and not categories:
        return 1

    layout = (document.get("layout") or "").strip().lower()
    if layout not in STOCK_PRINT_LAYOUTS:
        height = _STOCK_PRINT_A4_LEGACY_HEADER_MM + _STOCK_PRINT_A4_LEGACY_FOOTNOTE_MM
        for group in categories:
            rows = len(group.get("rows") or [])
            height += (
                _STOCK_PRINT_A4_LEGACY_CATEGORY_MM
                + rows * _STOCK_PRINT_A4_LEGACY_ROW_MM
                + _STOCK_PRINT_A4_LEGACY_GAP_MM
            )
        return max(1, math.ceil(height / _STOCK_PRINT_A4_LEGACY_PAGE_MM))

    dual = stock_print_a4_uses_dual_columns(document)
    height = _STOCK_PRINT_A4_HEADER_MM + _STOCK_PRINT_A4_FOOTNOTE_MM
    for group in categories:
        rows = len(group.get("rows") or [])
        line_count = math.ceil(rows / 2) if dual and rows else rows
        height += (
            _STOCK_PRINT_A4_CATEGORY_MM
            + line_count * _STOCK_PRINT_A4_ROW_MM
            + _STOCK_PRINT_A4_GAP_MM
        )
    return max(1, math.ceil(height / _STOCK_PRINT_A4_PAGE_MM))


def _format_print_money(value) -> str:
    try:
        amount = Decimal(value or 0)
    except (InvalidOperation, TypeError, ValueError):
        amount = Decimal("0")
    return f"{amount.quantize(Decimal('0.01')):,.2f}"


def _print_today_balances(item_ids, shop_ids):
    """Opening at local midnight, units sold today, and current closing qty.

    Opening is the system on-hand rewound to the start of today. Sold is
    receipt sales (including credit) since then. Closing is on-hand now.
    """
    from datetime import timedelta

    from django.utils import timezone

    from items.views import (
        _current_stock_by_item_shop,
        _item_report_closing_starting,
        _movement_qty_by_item_shop,
        _qty_num,
        _receipt_sale_qty_by_item_shop,
        _return_qty_by_item_shop,
        _transfer_qty_by_item_shop,
    )

    now = timezone.localtime()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    item_ids = list(item_ids or [])
    shop_ids = list(shop_ids or [])
    empty = {
        (item_id, shop_id): {"opening": 0, "sold": 0, "closing": 0}
        for item_id in item_ids
        for shop_id in shop_ids
    }
    if not item_ids or not shop_ids:
        return empty, day_start

    current = _current_stock_by_item_shop(item_ids, shop_ids)
    moves = _movement_qty_by_item_shop(item_ids, shop_ids, day_start, day_end)
    transfers = _transfer_qty_by_item_shop(item_ids, shop_ids, day_start, day_end)
    sales = _receipt_sale_qty_by_item_shop(item_ids, shop_ids, day_start, day_end)
    returns = _return_qty_by_item_shop(item_ids, shop_ids, day_start, day_end)
    balances = {}
    for item_id in item_ids:
        for shop_id in shop_ids:
            key = (item_id, shop_id)
            move = moves.get(key) or {"in": 0, "out": 0}
            transfer = transfers.get(key) or {"in": 0, "out": 0}
            sold = _qty_num(sales.get(key) or 0)
            opening, closing = _item_report_closing_starting(
                current=_qty_num(current.get(key) or 0),
                after_in=0,
                after_out=0,
                after_sale=0,
                after_transfer_in=0,
                after_transfer_out=0,
                after_return=0,
                stock_in=_qty_num(move.get("in")),
                stock_out=_qty_num(move.get("out")),
                stock_sale=sold,
                stock_transfer_in=_qty_num(transfer.get("in")),
                stock_transfer_out=_qty_num(transfer.get("out")),
                stock_return=_qty_num(returns.get(key) or 0),
            )
            balances[key] = {"opening": opening, "sold": sold, "closing": closing}
    return balances, day_start


def build_stock_print_document(*, layout: str, shops) -> dict:
    """Build printable stock list rows for items / prices / stock layouts."""
    layout = (layout or "items").strip().lower()
    if layout not in STOCK_PRINT_LAYOUTS:
        layout = "items"

    shops = list(shops or [])
    shop_ids = [shop.pk for shop in shops]

    items = list(
        Item.objects.filter(is_suspended=False)
        .order_by("category", "name")
        .only(
            "id",
            "name",
            "category",
            "shop_price",
            "minimum_selling_price",
            "use_individual_shop_prices",
        )
    )

    stock_map: dict[tuple[int, int], Decimal] = {}
    if layout == "stock" and shop_ids and items:
        item_ids = [item.pk for item in items]
        for item_id, shop_id, qty in ShopStock.objects.filter(
            item_id__in=item_ids, shop_id__in=shop_ids
        ).values_list("item_id", "shop_id", "quantity"):
            stock_map[(item_id, shop_id)] = _quantize_qty(qty)

    day_balances: dict[tuple[int, int], dict] = {}
    balance_day = ""
    if layout == "balances":
        day_balances, day_start = _print_today_balances(
            [item.pk for item in items], shop_ids
        )
        balance_day = day_start.strftime("%d %b %Y")

    price_overrides: dict[tuple[int, int], Decimal] = {}
    if layout == "prices" and shop_ids and items:
        item_ids = [item.pk for item in items]
        for item_id, shop_id, price in ShopItemPrice.objects.filter(
            item_id__in=item_ids, shop_id__in=shop_ids
        ).values_list("item_id", "shop_id", "price"):
            if price is not None:
                price_overrides[(item_id, shop_id)] = Decimal(price)

    from shops.services import HIDDEN_STOCK_LABEL, item_stock_is_hidden, stock_hide_state

    hide_state = stock_hide_state() if layout in ("stock", "balances") else None
    categories: list[dict] = []
    current_category = None
    current_rows: list[dict] = []

    def flush_category():
        nonlocal current_category, current_rows
        if current_category is None:
            return
        categories.append({"name": current_category, "rows": current_rows})
        current_rows = []

    for item in items:
        if item.category != current_category:
            flush_category()
            current_category = item.category or "Uncategorised"

        row: dict = {
            "name": item.name,
            "category": item.category or "Uncategorised",
        }

        if layout == "prices":
            prices = []
            for shop in shops:
                override = None
                if item.use_individual_shop_prices:
                    override = price_overrides.get((item.pk, shop.pk))
                amount = item.resolve_list_price(override)
                prices.append(
                    {
                        "shop_id": shop.pk,
                        "shop_name": shop.name,
                        "price": _format_print_money(amount),
                    }
                )
            row["prices"] = prices
            if len(shops) == 1:
                row["price"] = prices[0]["price"] if prices else "0.00"
        elif layout == "stock":
            quantities = []
            row_total = _ZERO_QTY
            any_hidden = False
            for shop in shops:
                qty = stock_map.get((item.pk, shop.pk), _ZERO_QTY)
                row_total += qty
                shop_hidden = item_stock_is_hidden(
                    item.pk, item.category, hide_state, shop_id=shop.pk
                )
                any_hidden = any_hidden or shop_hidden
                quantities.append(
                    {
                        "shop_id": shop.pk,
                        "shop_name": shop.name,
                        "qty": HIDDEN_STOCK_LABEL if shop_hidden else _format_qty(qty),
                    }
                )
            row["quantities"] = quantities
            row["total"] = HIDDEN_STOCK_LABEL if any_hidden else _format_qty(row_total)
            if len(shops) == 1:
                row["qty"] = quantities[0]["qty"] if quantities else "0"
        elif layout == "balances":
            quantities = []
            opening_total = 0
            sold_total = 0
            closing_total = 0
            any_hidden = False
            for shop in shops:
                figures = day_balances.get((item.pk, shop.pk)) or {
                    "opening": 0,
                    "sold": 0,
                    "closing": 0,
                }
                opening_total += figures["opening"]
                sold_total += figures["sold"]
                closing_total += figures["closing"]
                shop_hidden = item_stock_is_hidden(
                    item.pk, item.category, hide_state, shop_id=shop.pk
                )
                any_hidden = any_hidden or shop_hidden
                label = HIDDEN_STOCK_LABEL if shop_hidden else None
                quantities.append(
                    {
                        "shop_id": shop.pk,
                        "shop_name": shop.name,
                        "opening": label or _format_qty(figures["opening"]),
                        "sold": label or _format_qty(figures["sold"]),
                        "closing": label or _format_qty(figures["closing"]),
                        "qty": label or _format_qty(figures["closing"]),
                    }
                )

            def _show(total, key):
                if any_hidden:
                    return HIDDEN_STOCK_LABEL
                if len(quantities) <= 1:
                    return quantities[0][key] if quantities else "0"
                parts = [
                    f"{entry['shop_name']}: {entry[key]}" for entry in quantities
                ]
                parts.append(f"Total {_format_qty(total)}")
                return " · ".join(parts)

            row["quantities"] = quantities
            row["opening"] = _show(opening_total, "opening")
            row["sold"] = _show(sold_total, "sold")
            row["closing"] = _show(closing_total, "closing")
            hidden_or = HIDDEN_STOCK_LABEL if any_hidden else None
            row["opening_total"] = hidden_or or _format_qty(opening_total)
            row["sold_total"] = hidden_or or _format_qty(sold_total)
            row["closing_total"] = hidden_or or _format_qty(closing_total)
            row["total"] = row["closing_total"]

        current_rows.append(row)

    flush_category()

    titles = {
        "items": "Items only",
        "prices": "Items and price",
        "stock": "Items with current stock",
        "balances": "Opening, sold, and closing",
    }
    shop_label = ""
    if layout in ("prices", "stock", "balances"):
        if len(shops) == 1:
            shop_label = shops[0].name
        elif shops:
            shop_label = f"{len(shops)} shops"
    if layout == "balances" and balance_day:
        shop_label = f"{shop_label} · {balance_day}" if shop_label else balance_day

    item_count = sum(len(group["rows"]) for group in categories)
    document = {
        "layout": layout,
        "title": titles.get(layout, "Stock list"),
        "shop_label": shop_label,
        "shops": [{"id": shop.pk, "name": shop.name} for shop in shops],
        "categories": categories,
        "item_count": item_count,
        "balance_day": balance_day,
    }
    document = pair_stock_print_a4_rows(document)
    document["a4_page_estimate"] = estimate_stock_print_a4_pages(document)
    return document


def build_stock_print_xlsx(
    *,
    document: dict,
    company_name: str,
    printed_at,
) -> bytes:
    """Render the stock print document as an Excel (.xlsx) workbook."""
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    layout = (document.get("layout") or "items").strip().lower()
    shops = list(document.get("shops") or [])
    item_count = int(document.get("item_count") or 0)
    shop_label = (document.get("shop_label") or "").strip()

    subtitle = document.get("title") or "Stock list"
    if shop_label:
        subtitle = f"{subtitle} · {shop_label}"

    wb = Workbook()
    ws = wb.active
    ws.title = "Stock list"

    header_fill = PatternFill("solid", fgColor="D0D0D0")
    category_fill = PatternFill("solid", fgColor="EFEFEF")
    total_font = Font(bold=True)
    head_font = Font(bold=True, size=10)
    cat_font = Font(bold=True, size=10)
    num_align = Alignment(horizontal="right")
    head_border = Border(bottom=Side(style="thin", color="808080"))

    if layout == "prices":
        if len(shops) == 1:
            columns = ["Category", "Item", "Price"]
        else:
            columns = ["Category", "Item"] + [
                str(shop.get("name") or "Shop") for shop in shops
            ]
    elif layout == "balances":
        if len(shops) <= 1:
            columns = ["Category", "Item", "Opening", "Sold", "Closing"]
        else:
            columns = ["Category", "Item"]
            for shop in shops:
                name = str(shop.get("name") or "Shop")
                columns.extend([f"{name} opening", f"{name} sold", f"{name} closing"])
            columns.extend(["Opening", "Sold", "Closing"])
        columns.append("Actual shop stock")
    elif layout == "stock":
        if len(shops) <= 1:
            columns = ["Category", "Item", "Qty"]
        else:
            columns = ["Category", "Item"] + [
                str(shop.get("name") or "Shop") for shop in shops
            ]
            columns.append("Total")
    else:
        columns = ["Category", "Item", "Qty", "Notes"]

    numeric_columns = (
        set(range(3, len(columns) + 1))
        if layout in ("prices", "stock", "balances")
        else set()
    )
    if layout == "balances" and columns:
        numeric_columns.discard(len(columns))

    ws.cell(row=1, column=1, value=(company_name or "MY-SHOP").strip() or "MY-SHOP").font = Font(
        bold=True, size=14
    )
    item_word = "item" if item_count == 1 else "items"
    meta = f"{subtitle} · {item_count} {item_word}"
    if printed_at:
        meta = f"{meta} · {printed_at.strftime('%d %b %Y · %H:%M')}"
    ws.cell(row=2, column=1, value=meta).font = Font(size=9, color="555555")

    header_row = 4
    for col_idx, label in enumerate(columns, start=1):
        cell = ws.cell(row=header_row, column=col_idx, value=label)
        cell.font = head_font
        cell.fill = header_fill
        cell.border = head_border
        if col_idx in numeric_columns:
            cell.alignment = num_align

    def _number(text) -> float:
        try:
            return float(str(text or "0").replace(",", "").strip() or 0)
        except (TypeError, ValueError):
            return 0.0

    row_idx = header_row
    for group in document.get("categories") or []:
        row_idx += 1
        for col_idx in range(1, len(columns) + 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.fill = category_fill
            if col_idx == 1:
                cell.value = group.get("name") or "Uncategorised"
                cell.font = cat_font
        for row in group.get("rows") or []:
            row_idx += 1
            ws.cell(row=row_idx, column=1, value=row.get("category") or "")
            ws.cell(row=row_idx, column=2, value=row.get("name") or "")
            if layout == "prices":
                if len(shops) == 1:
                    cell = ws.cell(
                        row=row_idx, column=3, value=_number(row.get("price"))
                    )
                    cell.number_format = "#,##0.00"
                else:
                    for offset, entry in enumerate(row.get("prices") or []):
                        cell = ws.cell(
                            row=row_idx,
                            column=3 + offset,
                            value=_number(entry.get("price")),
                        )
                        cell.number_format = "#,##0.00"
            elif layout == "balances":
                def _write_qty(column, value, *, bold=False):
                    text = str(value if value is not None else "0")
                    cell = ws.cell(row=row_idx, column=column)
                    try:
                        cell.value = float(text.replace(",", "").strip() or 0)
                        cell.number_format = "#,##0.###"
                    except ValueError:
                        cell.value = text
                    if bold:
                        cell.font = total_font

                quantities = list(row.get("quantities") or [])
                if len(shops) <= 1:
                    entry = quantities[0] if quantities else {}
                    _write_qty(3, entry.get("opening", row.get("opening")))
                    _write_qty(4, entry.get("sold", row.get("sold")))
                    _write_qty(5, entry.get("closing", row.get("closing")))
                    ws.cell(row=row_idx, column=6, value=None)
                else:
                    column = 3
                    for entry in quantities:
                        _write_qty(column, entry.get("opening"))
                        _write_qty(column + 1, entry.get("sold"))
                        _write_qty(column + 2, entry.get("closing"))
                        column += 3
                    _write_qty(column, row.get("opening_total"), bold=True)
                    _write_qty(column + 1, row.get("sold_total"), bold=True)
                    _write_qty(column + 2, row.get("closing_total"), bold=True)
                    ws.cell(row=row_idx, column=column + 3, value=None)
            elif layout == "stock":
                quantities = list(row.get("quantities") or [])
                if len(shops) <= 1:
                    cell = ws.cell(
                        row=row_idx,
                        column=3,
                        value=_number(row.get("qty") or (quantities[0].get("qty") if quantities else 0)),
                    )
                    cell.number_format = "#,##0.###"
                else:
                    for offset, entry in enumerate(quantities):
                        cell = ws.cell(
                            row=row_idx,
                            column=3 + offset,
                            value=_number(entry.get("qty")),
                        )
                        cell.number_format = "#,##0.###"
                    cell = ws.cell(
                        row=row_idx,
                        column=3 + len(quantities),
                        value=_number(row.get("total")),
                    )
                    cell.number_format = "#,##0.###"
                    cell.font = total_font

    last_col = get_column_letter(len(columns))
    ws.freeze_panes = f"A{header_row + 1}"
    ws.auto_filter.ref = f"A{header_row}:{last_col}{max(row_idx, header_row)}"

    widths = {1: 22, 2: 46}
    for col_idx in range(3, len(columns) + 1):
        widths[col_idx] = 16 if layout != "items" else (30 if col_idx == 4 else 12)
    for col_idx, width in widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def build_stock_print_pdf(
    *,
    document: dict,
    company_name: str,
    printed_at,
) -> bytes:
    """Render the stock print document as a compact A4 table.

    A4 uses two side-by-side item lists so the page fills left and right.
    Items-only sheets add three write-in columns (Shop qty, Count, Note).
    Balance sheets show opening, sold, closing, plus a blank Actual column.
    """
    from io import BytesIO

    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    from core.pdf_fonts import MANROPE_PDF, MANROPE_PDF_BOLD, register_manrope_pdf_fonts

    register_manrope_pdf_fonts()

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=6 * mm,
        rightMargin=6 * mm,
        topMargin=6 * mm,
        bottomMargin=7 * mm,
        title=f"{company_name} — {document.get('title') or 'Stock list'}",
        author=company_name or "MY-SHOP",
    )

    ink = colors.HexColor("#000000")
    muted = colors.HexColor("#1a1a1a")
    line = colors.HexColor("#000000")
    line_soft = colors.HexColor("#333333")
    head_fill = colors.HexColor("#d0d0d0")
    category_fill = colors.HexColor("#b8b8b8")
    accent = colors.HexColor("#000000")
    row_alt = colors.HexColor("#f3f3f3")
    system_fill = colors.HexColor("#fff7e8")
    closing_fill = colors.HexColor("#ecfdf5")

    styles = getSampleStyleSheet()
    kicker = ParagraphStyle(
        "StockKicker",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=7,
        textColor=accent,
        leading=9,
        spaceAfter=1,
    )
    title_style = ParagraphStyle(
        "StockTitle",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=12,
        textColor=ink,
        leading=14,
        spaceAfter=0,
    )
    subtitle_style = ParagraphStyle(
        "StockSubtitle",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=9,
        textColor=ink,
        leading=11,
    )
    meta_style = ParagraphStyle(
        "StockMeta",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=8.5,
        textColor=ink,
        leading=11,
        alignment=TA_RIGHT,
    )
    meta_sub = ParagraphStyle(
        "StockMetaSub",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=7.5,
        textColor=ink,
        leading=10,
        alignment=TA_RIGHT,
    )
    foot_style = ParagraphStyle(
        "StockFoot",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=6.5,
        textColor=ink,
        leading=8,
    )
    hint_style = ParagraphStyle(
        "StockHint",
        parent=styles["Normal"],
        fontName=MANROPE_PDF,
        fontSize=6.5,
        textColor=muted,
        leading=8,
    )
    dual = stock_print_a4_uses_dual_columns(document)
    name_size = 6.4 if dual else 7
    head_size = 4.6 if dual else 5.2
    system_size = 6.4 if dual else 7.5
    card_name = ParagraphStyle(
        "StockCardName",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=name_size,
        textColor=ink,
        leading=name_size + 1.1,
    )
    card_head = ParagraphStyle(
        "StockCardHead",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=head_size,
        textColor=ink,
        leading=head_size + 1.0,
        alignment=TA_CENTER,
    )
    card_system = ParagraphStyle(
        "StockCardSystem",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=system_size,
        textColor=ink,
        leading=system_size + 1.2,
        alignment=TA_CENTER,
    )
    card_system_multi = ParagraphStyle(
        "StockCardSystemMulti",
        parent=card_system,
        fontSize=5.2,
        leading=6.2,
    )
    card_price = ParagraphStyle(
        "StockCardPrice",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=7 if dual else 8,
        textColor=ink,
        leading=8.5 if dual else 10,
        alignment=TA_RIGHT,
    )
    cat_style = ParagraphStyle(
        "StockCat",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=6.5 if dual else 7,
        textColor=ink,
        leading=8,
    )

    layout = (document.get("layout") or "items").strip().lower()
    shops = list(document.get("shops") or [])
    item_count = int(document.get("item_count") or 0)
    page_estimate = int(document.get("a4_page_estimate") or 1)
    shop_label = (document.get("shop_label") or "").strip()
    subtitle = document.get("title") or "Stock list"
    if shop_label:
        subtitle = f"{subtitle} · {shop_label}"

    stamp = printed_at.strftime("%d %b %Y · %H:%M") if printed_at else ""
    page_word = "page" if page_estimate == 1 else "pages"
    item_word = "item" if item_count == 1 else "items"
    meta_bits = f"{item_count} {item_word} · A4 · ≈ {page_estimate} {page_word}"

    def _esc(text: str) -> str:
        return (
            str(text or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )

    header = Table(
        [
            [
                [
                    Paragraph("STOCK MANAGEMENT", kicker),
                    Paragraph(_esc(company_name or "MY-SHOP"), title_style),
                    Paragraph(_esc(subtitle), subtitle_style),
                ],
                [
                    Paragraph(_esc(stamp), meta_style),
                    Paragraph(_esc(meta_bits), meta_sub),
                ],
            ]
        ],
        colWidths=[doc.width * 0.62, doc.width * 0.38],
    )
    header.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                ("LINEBELOW", (0, 0), (-1, -1), 1.1, line),
            ]
        )
    )

    if layout == "balances":
        hint = (
            "Two item lists share each A4 page. Opening, sold, and closing are "
            "system figures; write the counted quantity in Actual."
        )
    elif layout == "stock":
        hint = (
            "Two item lists share each A4 page. Qty is the current system balance."
            if dual
            else "Item names are in the first column. Qty is the current system balance."
        )
    elif layout == "prices":
        hint = (
            "Two item lists share each A4 page, with the selling price beside each name."
            if dual
            else "Item names are in the first column, with the selling price beside each name."
        )
    else:
        hint = (
            "Two item lists share each A4 page. Columns are Item, Shop qty, "
            "Count, and Note."
        )

    story: list = [
        header,
        Spacer(1, 1.1 * mm),
        Paragraph(_esc(hint), hint_style),
        Spacer(1, 1.3 * mm),
    ]

    usable = doc.width
    gutter = 2.2 * mm if dual else 0
    panel_width = (usable - gutter) / 2 if dual else usable

    if layout == "balances":
        labels = ["Item", "Open", "Sold", "Close", "Actual"] if dual else [
            "Item",
            "Opening",
            "Sold",
            "Closing",
            "Actual shop stock",
        ]
        if dual:
            panel_widths = [
                panel_width * 0.36,
                panel_width * 0.13,
                panel_width * 0.12,
                panel_width * 0.13,
                panel_width * 0.26,
            ]
        else:
            panel_widths = [
                usable * 0.34,
                usable * 0.15,
                usable * 0.14,
                usable * 0.15,
                usable * 0.22,
            ]
        system_cols = (1, 3)
    elif layout == "stock":
        if len(shops) <= 1:
            labels = ["Item", "Qty"]
            panel_widths = [panel_width * 0.72, panel_width * 0.28]
        else:
            labels = ["Item"] + [str(shop.get("name") or "Shop") for shop in shops] + ["Total"]
            item_w = usable * (0.28 if len(labels) > 4 else 0.40)
            rest = (usable - item_w) / max(1, len(labels) - 1)
            panel_widths = [item_w] + [rest] * (len(labels) - 1)
        system_cols = ()
    elif layout == "prices":
        if len(shops) <= 1:
            labels = ["Item", "Price"]
            panel_widths = [panel_width * 0.68, panel_width * 0.32]
        else:
            labels = ["Item"] + [str(shop.get("name") or "Shop") for shop in shops]
            item_w = usable * (0.30 if len(labels) > 4 else 0.40)
            rest = (usable - item_w) / max(1, len(labels) - 1)
            panel_widths = [item_w] + [rest] * (len(labels) - 1)
        system_cols = ()
    else:
        labels = ["Item", "Shop qty", "Count", "Note"]
        # Keep the three write-in columns narrow so two lists fit on A4.
        panel_widths = [
            panel_width * 0.52,
            panel_width * 0.16,
            panel_width * 0.16,
            panel_width * 0.16,
        ]
        system_cols = ()

    panel_cols = len(labels)
    if dual:
        col_widths = panel_widths + [gutter] + panel_widths
    else:
        col_widths = panel_widths
    ncols = len(col_widths)

    def _cells(row: dict | None) -> list:
        if row is None:
            return [""] * panel_cols
        cells = [Paragraph(_esc(row.get("name") or ""), card_name)]
        if layout == "balances":
            balance_style = (
                card_system_multi
                if len(row.get("quantities") or []) > 1
                else card_system
            )
            cells.append(Paragraph(_esc(row.get("opening") or "0"), balance_style))
            cells.append(Paragraph(_esc(row.get("sold") or "0"), balance_style))
            cells.append(Paragraph(_esc(row.get("closing") or "0"), balance_style))
            cells.append("")
        elif layout == "stock":
            if len(shops) <= 1:
                cells.append(Paragraph(_esc(row.get("qty") or "0"), card_system))
            else:
                for entry in row.get("quantities") or []:
                    cells.append(Paragraph(_esc(entry.get("qty") or "0"), card_system))
                cells.append(Paragraph(_esc(row.get("total") or "0"), card_system))
        elif layout == "prices":
            if len(shops) <= 1:
                prices = list(row.get("prices") or [])
                amount = row.get("price") or (
                    prices[0].get("price") if prices else "0.00"
                )
                cells.append(Paragraph(_esc(amount), card_price))
            else:
                for entry in row.get("prices") or []:
                    cells.append(
                        Paragraph(_esc(entry.get("price") or "0.00"), card_price)
                    )
        else:
            cells.extend(["", "", ""])
        while len(cells) < panel_cols:
            cells.append("")
        return cells[:panel_cols]

    def _head_row() -> list:
        head = []
        for index, label in enumerate(labels):
            style = card_name if index == 0 else card_head
            head.append(Paragraph(_esc(label).upper(), style))
        if dual:
            return head + [""] + head
        return head

    categories = document.get("categories") or []
    if not categories:
        story.append(Paragraph("No items to print.", foot_style))
    elif dual:
        # One continuous dual list: header once, category as a simple row.
        data = [_head_row()]
        category_rows: list[int] = []
        for group in categories:
            rows = list(group.get("rows") or [])
            category_rows.append(len(data))
            data.append(
                [
                    Paragraph(
                        _esc(str(group.get("name") or "Uncategorised").upper()),
                        cat_style,
                    )
                ]
                + [""] * (ncols - 1)
            )
            for index in range(0, len(rows), 2):
                left = rows[index]
                right = rows[index + 1] if index + 1 < len(rows) else None
                data.append(_cells(left) + [""] + _cells(right))

        table = Table(data, colWidths=col_widths, repeatRows=1)
        left_last = panel_cols - 1
        right_first = panel_cols + 1
        right_last = ncols - 1
        cmds = [
            ("FONTNAME", (0, 0), (-1, -1), MANROPE_PDF),
            ("TEXTCOLOR", (0, 0), (-1, -1), ink),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 1.2),
            ("RIGHTPADDING", (0, 0), (-1, -1), 1.2),
            ("TOPPADDING", (0, 0), (-1, 0), 1.0),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 1.0),
            ("TOPPADDING", (0, 1), (-1, -1), 1.15),
            ("BOTTOMPADDING", (0, 1), (-1, -1), 1.15),
            ("BACKGROUND", (0, 0), (-1, 0), head_fill),
            ("BOX", (0, 0), (-1, -1), 0.55, line),
            ("GRID", (0, 0), (left_last, -1), 0.3, line_soft),
            ("GRID", (right_first, 0), (right_last, -1), 0.3, line_soft),
            ("BACKGROUND", (panel_cols, 0), (panel_cols, -1), colors.white),
            ("ALIGN", (1, 0), (left_last, 0), "CENTER"),
            ("ALIGN", (right_first + 1, 0), (right_last, 0), "CENTER"),
            ("ALIGN", (1, 1), (left_last, -1), "CENTER"),
            ("ALIGN", (right_first + 1, 1), (right_last, -1), "CENTER"),
            ("ALIGN", (0, 1), (0, -1), "LEFT"),
            ("ALIGN", (right_first, 1), (right_first, -1), "LEFT"),
        ]
        for row_index in category_rows:
            cmds.append(("BACKGROUND", (0, row_index), (-1, row_index), category_fill))
            cmds.append(("SPAN", (0, row_index), (-1, row_index)))
            cmds.append(
                ("BACKGROUND", (panel_cols, row_index), (panel_cols, row_index), category_fill)
            )
        if layout == "balances" and len(data) > 1:
            for base in (0, right_first):
                cmds.append(("BACKGROUND", (base + 1, 1), (base + 1, -1), system_fill))
                cmds.append(("BACKGROUND", (base + 3, 1), (base + 3, -1), closing_fill))
            for row_index in category_rows:
                cmds.append(
                    ("BACKGROUND", (0, row_index), (-1, row_index), category_fill)
                )
        table.setStyle(TableStyle(cmds))
        story.append(table)
    else:
        for group in categories:
            rows = list(group.get("rows") or [])
            data = [
                [Paragraph(_esc(str(group.get("name") or "Uncategorised").upper()), cat_style)]
                + [""] * (ncols - 1),
                _head_row(),
            ]
            for row in rows:
                data.append(_cells(row))

            table = Table(data, colWidths=col_widths, repeatRows=2)
            cmds = [
                ("FONTNAME", (0, 0), (-1, -1), MANROPE_PDF),
                ("TEXTCOLOR", (0, 0), (-1, -1), ink),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 2),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2),
                ("TOPPADDING", (0, 0), (-1, 1), 1.1),
                ("BOTTOMPADDING", (0, 0), (-1, 1), 1.0),
                ("TOPPADDING", (0, 2), (-1, -1), 1.6),
                ("BOTTOMPADDING", (0, 2), (-1, -1), 1.6),
                ("BACKGROUND", (0, 0), (-1, 0), category_fill),
                ("SPAN", (0, 0), (-1, 0)),
                ("BACKGROUND", (0, 1), (-1, 1), head_fill),
                ("BOX", (0, 0), (-1, -1), 0.7, line),
                ("GRID", (0, 0), (-1, -1), 0.35, line_soft),
                ("ALIGN", (1, 1), (-1, 1), "CENTER"),
                ("ALIGN", (1, 2), (-1, -1), "CENTER"),
                ("ALIGN", (0, 2), (0, -1), "LEFT"),
            ]
            for r in range(2, len(data)):
                if (r - 2) % 2 == 1:
                    cmds.append(("BACKGROUND", (0, r), (0, r), row_alt))
            if system_cols and len(data) > 2:
                cmds.append(("BACKGROUND", (1, 2), (1, -1), system_fill))
                cmds.append(("BACKGROUND", (3, 2), (3, -1), closing_fill))
            table.setStyle(TableStyle(cmds))
            story.append(table)
            story.append(Spacer(1, 1.6 * mm))

    foot = Table(
        [
            [
                Paragraph(
                    _esc(
                        f"Generated from Stock Management · {document.get('title') or 'Stock list'}"
                    ),
                    foot_style,
                ),
                Paragraph(
                    _esc(company_name or "MY-SHOP"),
                    ParagraphStyle(
                        "StockFootRight",
                        parent=foot_style,
                        alignment=TA_RIGHT,
                    ),
                ),
            ]
        ],
        colWidths=[doc.width * 0.7, doc.width * 0.3],
    )
    foot.setStyle(
        TableStyle(
            [
                ("LINEABOVE", (0, 0), (-1, -1), 0.5, line_soft),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(foot)

    doc.build(story)
    return buffer.getvalue()


def build_item_price_list_document(*, shops=None) -> dict:
    """Build printable item list with minimum and shop selling prices."""
    shops = list(shops or [])
    shop_ids = [shop.pk for shop in shops]

    items = list(
        Item.objects.filter(is_suspended=False)
        .order_by("category", "name")
        .only(
            "id",
            "name",
            "category",
            "shop_price",
            "minimum_selling_price",
            "use_individual_shop_prices",
        )
    )

    price_overrides: dict[tuple[int, int], Decimal] = {}
    if shop_ids and items:
        item_ids = [item.pk for item in items]
        for item_id, shop_id, price in ShopItemPrice.objects.filter(
            item_id__in=item_ids, shop_id__in=shop_ids
        ).values_list("item_id", "shop_id", "price"):
            if price is not None:
                price_overrides[(item_id, shop_id)] = Decimal(price)

    categories: list[dict] = []
    current_category = None
    current_rows: list[dict] = []

    def flush_category():
        nonlocal current_category, current_rows
        if current_category is None:
            return
        categories.append({"name": current_category, "rows": current_rows})
        current_rows = []

    for item in items:
        if item.category != current_category:
            flush_category()
            current_category = item.category or "Uncategorised"

        shop_prices = []
        for shop in shops:
            override = None
            if item.use_individual_shop_prices:
                override = price_overrides.get((item.pk, shop.pk))
            amount = item.resolve_list_price(override)
            shop_prices.append(
                {
                    "shop_id": shop.pk,
                    "shop_name": shop.name,
                    "price": _format_print_money(amount),
                }
            )

        if len(shops) == 1 and shop_prices:
            shop_price_display = shop_prices[0]["price"]
        elif shops:
            shop_price_display = _format_print_money(item.shop_price)
        else:
            shop_price_display = _format_print_money(item.resolve_list_price(None))

        current_rows.append(
            {
                "name": item.name,
                "category": item.category or "Uncategorised",
                "min_price": _format_print_money(item.minimum_selling_price),
                "shop_price": shop_price_display,
                "shop_prices": shop_prices,
            }
        )

    flush_category()

    item_count = sum(len(group["rows"]) for group in categories)
    document = {
        "layout": "item-prices",
        "title": "Item price list",
        "shop_label": "",
        "shops": [{"id": shop.pk, "name": shop.name} for shop in shops],
        "categories": categories,
        "item_count": item_count,
    }
    if len(shops) == 1:
        document["shop_label"] = shops[0].name
    elif shops:
        document["shop_label"] = f"{len(shops)} shops"
    document["a4_page_estimate"] = estimate_stock_print_a4_pages(document)
    return document


def build_item_price_list_pdf(
    *,
    document: dict,
    company_name: str,
    printed_at,
) -> bytes:
    """Render the item price list as an A4 PDF (min + shop prices)."""
    from io import BytesIO

    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    from core.pdf_fonts import MANROPE_PDF, MANROPE_PDF_BOLD, register_manrope_pdf_fonts

    register_manrope_pdf_fonts()

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=8 * mm,
        rightMargin=8 * mm,
        topMargin=8 * mm,
        bottomMargin=9 * mm,
        title=f"{company_name} — Item price list",
        author=company_name or "MY-SHOP",
    )

    ink = colors.HexColor("#000000")
    line = colors.HexColor("#000000")
    line_soft = colors.HexColor("#333333")
    head_fill = colors.HexColor("#d0d0d0")
    category_fill = colors.HexColor("#b8b8b8")
    row_alt = colors.HexColor("#ececec")
    accent = colors.HexColor("#000000")

    styles = getSampleStyleSheet()
    kicker = ParagraphStyle(
        "PriceListKicker",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=7,
        textColor=accent,
        leading=9,
        spaceAfter=1,
    )
    title_style = ParagraphStyle(
        "PriceListTitle",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=14,
        textColor=ink,
        leading=17,
        spaceAfter=1,
    )
    subtitle_style = ParagraphStyle(
        "PriceListSubtitle",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=9,
        textColor=ink,
        leading=11,
    )
    meta_style = ParagraphStyle(
        "PriceListMeta",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=8.5,
        textColor=ink,
        leading=11,
        alignment=TA_RIGHT,
    )
    meta_sub = ParagraphStyle(
        "PriceListMetaSub",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=7.5,
        textColor=ink,
        leading=10,
        alignment=TA_RIGHT,
    )
    cell_style = ParagraphStyle(
        "PriceListCell",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=9,
        textColor=ink,
        leading=11,
    )
    head_cell = ParagraphStyle(
        "PriceListHeadCell",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=7.5,
        textColor=ink,
        leading=9,
    )
    foot_style = ParagraphStyle(
        "PriceListFoot",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=7,
        textColor=ink,
        leading=9,
    )

    shops = list(document.get("shops") or [])
    item_count = int(document.get("item_count") or 0)
    page_estimate = int(document.get("a4_page_estimate") or 1)
    shop_label = (document.get("shop_label") or "").strip()
    subtitle = document.get("title") or "Item price list"
    if shop_label:
        subtitle = f"{subtitle} · {shop_label}"

    stamp = printed_at.strftime("%d %b %Y · %H:%M") if printed_at else ""
    page_word = "page" if page_estimate == 1 else "pages"
    item_word = "item" if item_count == 1 else "items"
    meta_bits = f"{item_count} {item_word} · A4 · ≈ {page_estimate} {page_word}"

    def _esc(text: str) -> str:
        return (
            str(text or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )

    header = Table(
        [
            [
                [
                    Paragraph("ITEM MANAGEMENT", kicker),
                    Paragraph(_esc(company_name or "MY-SHOP"), title_style),
                    Paragraph(_esc(subtitle), subtitle_style),
                ],
                [
                    Paragraph(_esc(stamp), meta_style),
                    Paragraph(_esc(meta_bits), meta_sub),
                ],
            ]
        ],
        colWidths=[doc.width * 0.62, doc.width * 0.38],
    )
    header.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LINEBELOW", (0, 0), (-1, -1), 1.25, line),
            ]
        )
    )

    story: list = [header, Spacer(1, 4 * mm)]

    labels = ["Item", "Min price"]
    if len(shops) <= 1:
        labels.append("Shop price")
    else:
        labels.extend([shop.get("name") or "Shop" for shop in shops])

    ncols = len(labels)
    usable = doc.width
    if ncols <= 3:
        col_widths = [usable * 0.5, usable * 0.25, usable * 0.25]
    else:
        item_w = usable * (0.28 if ncols > 5 else 0.34)
        rest = (usable - item_w) / max(1, ncols - 1)
        col_widths = [item_w] + [rest] * (ncols - 1)

    categories = document.get("categories") or []
    if not categories:
        story.append(Paragraph("No items to print.", foot_style))
    else:
        for group in categories:
            cat_name = _esc(str(group.get("name") or "Uncategorised").upper())
            cat_row = [Paragraph(cat_name, head_cell)] + [""] * (ncols - 1)
            head_row = [Paragraph(_esc(label), head_cell) for label in labels]

            data = [cat_row, head_row]
            for row in group.get("rows") or []:
                values = [
                    Paragraph(_esc(row.get("name") or ""), cell_style),
                    _esc(row.get("min_price") or "0.00"),
                ]
                if len(shops) <= 1:
                    values.append(_esc(row.get("shop_price") or "0.00"))
                else:
                    for price in row.get("shop_prices") or []:
                        values.append(_esc(price.get("price") or "0.00"))
                while len(values) < ncols:
                    values.append("")
                data.append(values[:ncols])

            table = Table(data, colWidths=col_widths[:ncols], repeatRows=2)
            style_cmds = [
                ("FONTNAME", (0, 0), (-1, -1), MANROPE_PDF),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("TEXTCOLOR", (0, 0), (-1, -1), ink),
                ("GRID", (0, 0), (-1, -1), 0.4, line_soft),
                ("BOX", (0, 0), (-1, -1), 0.8, line),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                ("TOPPADDING", (0, 0), (-1, -1), 2.2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2),
                ("BACKGROUND", (0, 0), (-1, 0), category_fill),
                ("SPAN", (0, 0), (-1, 0)),
                ("BACKGROUND", (0, 1), (-1, 1), head_fill),
                ("FONTNAME", (0, 1), (-1, 1), MANROPE_PDF_BOLD),
                ("FONTSIZE", (0, 1), (-1, 1), 7.5),
                ("ALIGN", (1, 1), (-1, 1), "CENTER"),
                ("ALIGN", (1, 2), (-1, -1), "RIGHT"),
                ("LINEBEFORE", (1, 0), (1, -1), 0.7, line),
            ]
            for r in range(2, len(data)):
                if (r - 2) % 2 == 1:
                    style_cmds.append(("BACKGROUND", (0, r), (-1, r), row_alt))

            table.setStyle(TableStyle(style_cmds))
            story.append(table)
            story.append(Spacer(1, 2.2 * mm))

    foot = Table(
        [
            [
                Paragraph(
                    _esc("Generated from Item Management · Item price list"),
                    foot_style,
                ),
                Paragraph(
                    _esc(company_name or "MY-SHOP"),
                    ParagraphStyle(
                        "PriceListFootRight",
                        parent=foot_style,
                        alignment=TA_RIGHT,
                    ),
                ),
            ]
        ],
        colWidths=[doc.width * 0.7, doc.width * 0.3],
    )
    foot.setStyle(
        TableStyle(
            [
                ("LINEABOVE", (0, 0), (-1, -1), 0.5, line_soft),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(foot)

    doc.build(story)
    return buffer.getvalue()


def build_stock_report_pdf(
    *,
    company_name: str,
    page_mode: str,
    period_label: str,
    event_filter: str = "all",
    event_filter_label: str = "All movements",
    view_by: str = "timeline",
    view_label: str = "Timeline",
    shop_label: str = "",
    report_kind: str = "actual",
    generated_at=None,
    logo_path: str = "",
    company_phone: str = "",
    company_email: str = "",
    company_location: str = "",
    summary_rows: list | None = None,
    summary_headers: list | None = None,
    summary_qty_label: str = "Qty",
    detail_rows: list | None = None,
    detail_headers: list | None = None,
    item_summary_rows: list | None = None,
    item_summary_headers: list | None = None,
    report_rows: list | None = None,
    report_headers: list | None = None,
    report_numeric_from: int = 2,
    report_table_title: str = "",
    report_table_subtitle: str = "",
    report_col_weights: list | None = None,
    title_override: str = "",
    approval_label: str = "",
) -> bytes:
    """
    Compact branded A4 PDF for stock movements / stock report downloads.

    Actual reports include item summaries and operational activity columns.
    Audit PDFs are a separate trail document: amber chrome, item KPIs, and a
    per-item summary (System qty plus Actual qty / Missing / Excess / Note
    blanks) — no transaction ledger or buy-price summary.
    """
    from io import BytesIO
    from pathlib import Path

    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as pdf_canvas
    from reportlab.platypus import (
        KeepTogether,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    from core.pdf_fonts import MANROPE_PDF, MANROPE_PDF_BOLD, register_manrope_pdf_fonts

    register_manrope_pdf_fonts()

    is_movements = page_mode == "movements"
    is_serials = page_mode == "serial-movements"
    is_audit = (report_kind or "actual").strip().lower() == "audit"
    # Always portrait A4 for print-friendly downloads.
    page_size = A4

    # Actual report: teal operational palette. Audit trail: slate + amber.
    ink = colors.HexColor("#0b1220")
    muted = colors.HexColor("#5b6b7c")
    mist = colors.HexColor("#94a3b8")
    line = colors.HexColor("#e8eef5")
    line_strong = colors.HexColor("#d0dae6")
    surface = colors.HexColor("#f5f8fb")
    surface_warm = colors.HexColor("#eef6f4")
    head_fill = colors.HexColor("#0b1220")
    white = colors.white
    if is_audit:
        accent = colors.HexColor("#b45309")
        accent_deep = colors.HexColor("#92400e")
        accent_soft = colors.HexColor("#fef3c7")
        accent_mid = colors.HexColor("#fbbf24")
        surface_warm = colors.HexColor("#fffbeb")
        head_fill = colors.HexColor("#1c1917")
        row_alt = colors.HexColor("#fff7ed")
        line = colors.HexColor("#fcd34d")
        line_strong = colors.HexColor("#d97706")
        # Column tints for the printable audit sheet
        col_buy = colors.HexColor("#f3e8ff")  # Avg buy price
        col_tx = colors.HexColor("#eff6ff")  # Transactions
        col_qty = colors.HexColor("#ecfdf5")  # Movement qty
        col_system = colors.HexColor("#fef3c7")  # System qty
        col_actual = colors.HexColor("#e0f2fe")  # Actual qty (fill-in)
        col_missing = colors.HexColor("#fee2e2")  # Missing
        col_excess = colors.HexColor("#dcfce7")  # Excess
        col_note = colors.HexColor("#f5f5f4")  # Note
    else:
        accent = colors.HexColor("#0f766e")
        accent_deep = colors.HexColor("#115e59")
        accent_soft = colors.HexColor("#d9f3ee")
        accent_mid = colors.HexColor("#99e2d4")
        row_alt = colors.HexColor("#f8fafc")
    type_sale = colors.HexColor("#1d4ed8")
    type_out = colors.HexColor("#b91c1c")
    type_in = colors.HexColor("#047857")
    type_return = colors.HexColor("#7c3aed")
    type_transfer = colors.HexColor("#b45309")

    buffer = BytesIO()
    # Compact margins so more report rows fit per page.
    left_m = 8 * mm
    right_m = 8 * mm
    top_m = 16 * mm
    bottom_m = 11 * mm

    if is_audit:
        if is_serials:
            title = "Serial Movement Audit Trail"
        else:
            title = "Stock Movement Audit Trail" if is_movements else "Stock Audit Trail"
    elif is_serials:
        title = "Serial Movement Report"
    elif is_movements:
        title = "Stock Movement Report"
    else:
        title = "Stock Report"
    if (title_override or "").strip():
        title = title_override.strip()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=page_size,
        leftMargin=left_m,
        rightMargin=right_m,
        topMargin=top_m,
        bottomMargin=bottom_m,
        title=f"{company_name} — {title}",
        author=company_name or "MY-SHOP",
    )

    styles = getSampleStyleSheet()

    def _esc(text) -> str:
        return (
            str(text if text is not None else "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )

    section_kicker = ParagraphStyle(
        "ReportSectionKicker",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=5.5,
        textColor=accent,
        leading=6.5,
        spaceAfter=0,
    )
    section_title = ParagraphStyle(
        "ReportSection",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=9,
        textColor=ink,
        leading=11,
        spaceAfter=1,
    )
    section_sub = ParagraphStyle(
        "ReportSectionSub",
        parent=styles["Normal"],
        fontName=MANROPE_PDF,
        fontSize=6.5,
        textColor=muted,
        leading=8,
        spaceAfter=2.5,
    )
    cell = ParagraphStyle(
        "ReportCell",
        parent=styles["Normal"],
        fontName=MANROPE_PDF,
        fontSize=6.4,
        textColor=ink,
        leading=7.8,
    )
    cell_bold = ParagraphStyle(
        "ReportCellBold",
        parent=cell,
        fontName=MANROPE_PDF_BOLD,
    )
    cell_center = ParagraphStyle(
        "ReportCellCenter",
        parent=cell,
        alignment=TA_CENTER,
    )
    cell_center_bold = ParagraphStyle(
        "ReportCellCenterBold",
        parent=cell_bold,
        alignment=TA_CENTER,
    )
    cell_right = ParagraphStyle(
        "ReportCellRight",
        parent=cell,
        alignment=TA_RIGHT,
        fontName=MANROPE_PDF_BOLD,
    )
    head_cell = ParagraphStyle(
        "ReportHeadCell",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=6.0,
        textColor=white,
        leading=7.4,
        alignment=TA_LEFT,
    )
    head_cell_center = ParagraphStyle(
        "ReportHeadCellCenter",
        parent=head_cell,
        alignment=TA_CENTER,
    )
    head_cell_right = ParagraphStyle(
        "ReportHeadCellRight",
        parent=head_cell,
        alignment=TA_RIGHT,
    )
    kpi_label = ParagraphStyle(
        "ReportKpiLabel",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=5.5,
        textColor=muted,
        leading=6.5,
        alignment=TA_LEFT,
    )
    kpi_value = ParagraphStyle(
        "ReportKpiValue",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=8.5,
        textColor=ink,
        leading=10,
        alignment=TA_LEFT,
    )
    hero_title = ParagraphStyle(
        "ReportHeroTitle",
        parent=styles["Normal"],
        fontName=MANROPE_PDF_BOLD,
        fontSize=11,
        textColor=ink,
        leading=13,
        spaceAfter=1,
    )
    hero_sub = ParagraphStyle(
        "ReportHeroSub",
        parent=styles["Normal"],
        fontName=MANROPE_PDF,
        fontSize=7,
        textColor=muted,
        leading=9,
    )
    empty_style = ParagraphStyle(
        "ReportEmpty",
        parent=styles["Normal"],
        fontName=MANROPE_PDF,
        fontSize=8,
        textColor=muted,
        leading=10,
        alignment=TA_CENTER,
    )

    generated = generated_at
    if generated is None:
        from django.utils import timezone as dj_timezone

        generated = dj_timezone.localtime(dj_timezone.now())
    stamp = generated.strftime("%d %b %Y · %H:%M")
    brand = (company_name or "MY-SHOP").strip() or "MY-SHOP"
    resolved_logo = ""
    if logo_path and Path(logo_path).is_file():
        resolved_logo = logo_path

    def _type_color(label: str):
        text = (label or "").lower()
        if "sale" in text or "credit" in text:
            return type_sale
        if "return" in text:
            return type_return
        if "transfer" in text or "request" in text:
            return type_transfer
        if text.strip() in ("stock in", "in") or text.startswith("stock in"):
            return type_in
        if "out" in text:
            return type_out
        return accent

    class _NumberedCanvas(pdf_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            pdf_canvas.Canvas.__init__(self, *args, **kwargs)
            self._saved_page_states = []

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            page_count = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self._draw_chrome(page_count)
                pdf_canvas.Canvas.showPage(self)
            pdf_canvas.Canvas.save(self)

        def _draw_chrome(self, page_count: int):
            width, height = page_size
            page_no = self._pageNumber
            header_h = 14 * mm

            # Soft top wash
            self.setFillColor(surface)
            self.rect(0, height - header_h - 2 * mm, width, header_h + 2 * mm, fill=1, stroke=0)

            # Dark brand bar
            self.setFillColor(head_fill)
            self.roundRect(
                left_m - 1.5 * mm,
                height - header_h,
                width - left_m - right_m + 3 * mm,
                header_h - 1.5 * mm,
                1.6 * mm,
                fill=1,
                stroke=0,
            )
            # Accent rail
            self.setFillColor(accent)
            self.rect(
                left_m - 1.5 * mm,
                height - header_h,
                1.1 * mm,
                header_h - 1.5 * mm,
                fill=1,
                stroke=0,
            )
            # Hairline accent under the brand bar
            self.rect(
                left_m - 1.5 * mm,
                height - header_h - 0.4 * mm,
                width - left_m - right_m + 3 * mm,
                0.4 * mm,
                fill=1,
                stroke=0,
            )

            text_x = left_m + 1.5 * mm
            if resolved_logo:
                try:
                    logo_box = 8 * mm
                    plate_x = left_m + 1.5 * mm
                    plate_y = height - header_h + 1.8 * mm
                    self.setFillColor(white)
                    self.roundRect(
                        plate_x,
                        plate_y,
                        logo_box + 0.8 * mm,
                        logo_box + 0.8 * mm,
                        1.0 * mm,
                        fill=1,
                        stroke=0,
                    )
                    self.drawImage(
                        resolved_logo,
                        plate_x + 0.4 * mm,
                        plate_y + 0.4 * mm,
                        width=logo_box,
                        height=logo_box,
                        preserveAspectRatio=True,
                        mask="auto",
                        anchor="c",
                    )
                    text_x = left_m + 12.5 * mm
                except Exception:
                    text_x = left_m + 1.5 * mm

            self.setFillColor(accent_mid)
            self.setFont(MANROPE_PDF_BOLD, 5.5)
            self.drawString(
                text_x,
                height - 5.2 * mm,
                "AUDIT TRAIL" if is_audit else "STOCK MANAGEMENT",
            )
            self.setFillColor(white)
            self.setFont(MANROPE_PDF_BOLD, 9.5)
            self.drawString(text_x, height - 10.2 * mm, title)

            self.setFillColor(mist)
            self.setFont(MANROPE_PDF, 6.2)
            self.drawRightString(width - right_m - 0.5 * mm, height - 5.2 * mm, brand)
            self.setFillColor(white)
            self.setFont(MANROPE_PDF_BOLD, 7.2)
            self.drawRightString(
                width - right_m - 0.5 * mm,
                height - 10.2 * mm,
                period_label or "—",
            )

            # Footer band
            self.setFillColor(surface)
            self.rect(0, 0, width, 9.5 * mm, fill=1, stroke=0)
            self.setStrokeColor(line_strong)
            self.setLineWidth(0.5)
            self.line(left_m, 9 * mm, width - right_m, 9 * mm)
            self.setFillColor(accent)
            self.circle(left_m + 1.2 * mm, 4.6 * mm, 1.0 * mm, fill=1, stroke=0)

            contact_bits = [bit for bit in (company_phone, company_email, company_location) if bit]
            contact_line = "  ·  ".join(contact_bits[:2]) if contact_bits else brand

            self.setFillColor(muted)
            self.setFont(MANROPE_PDF, 5.8)
            self.drawString(
                left_m + 4 * mm,
                5.6 * mm,
                f"Generated {stamp}",
            )
            self.drawString(
                left_m + 4 * mm,
                2.4 * mm,
                f"{event_filter_label}  ·  {contact_line}",
            )
            self.setFont(MANROPE_PDF_BOLD, 6.5)
            self.setFillColor(ink)
            self.drawRightString(
                width - right_m,
                4.0 * mm,
                f"{page_no} / {page_count}",
            )

    story: list = []

    # Compact meta strip
    if is_audit:
        hero_left = [
            Paragraph(
                _esc("Serial audit trail" if is_serials else "Audit trail"),
                hero_title,
            ),
            Paragraph(
                _esc(
                    f"{event_filter_label} · {shop_label or 'All shops'} · "
                    + ("Per-serial sheet" if is_serials else "Summary by item")
                ),
                hero_sub,
            ),
        ]
        hero_right = [
            Paragraph("PERIOD", kpi_label),
            Paragraph(_esc(period_label or "—"), kpi_value),
            Paragraph(_esc(f"Generated {stamp}"), hero_sub),
        ]
        hero_bg = surface_warm
        hero_box = accent_mid
    else:
        if is_serials:
            hero_sub_text = (
                f"Actual report · {event_filter_label} · "
                f"{shop_label or 'All shops'}"
            )
        else:
            hero_sub_text = (
                f"Actual report · {event_filter_label} · {view_label} · "
                f"{shop_label or 'All shops'}"
            )
            if (approval_label or "").strip():
                hero_sub_text += f" · Approved by {approval_label.strip()}"
        hero_left = [
            Paragraph(_esc(title), hero_title),
            Paragraph(_esc(hero_sub_text), hero_sub),
        ]
        hero_right = [
            Paragraph("PERIOD", kpi_label),
            Paragraph(_esc(period_label or "—"), kpi_value),
            Paragraph(_esc(stamp), hero_sub),
        ]
        hero_bg = surface_warm
        hero_box = accent_mid
    hero = Table(
        [[hero_left, hero_right]],
        colWidths=[doc.width * 0.64, doc.width * 0.36],
    )
    hero.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), hero_bg),
                ("BOX", (0, 0), (-1, -1), 0.6, hero_box),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("BACKGROUND", (1, 0), (1, 0), white),
                ("LINEBEFORE", (1, 0), (1, 0), 1.0, accent),
            ]
        )
    )
    story.append(hero)
    story.append(Spacer(1, 2 * mm))

    # KPI cards
    def _count_rows(rows):
        if not rows:
            return 0
        # Exclude trailing Total row when present
        if rows and str(rows[-1][0]).strip().lower() == "total":
            return max(0, len(rows) - 1)
        return len(rows)

    def _num(value):
        try:
            number = float(value or 0)
        except (TypeError, ValueError):
            return 0
        return int(number) if number.is_integer() else round(number, 3)

    def _sum_qty(rows, col_index=-1):
        total = 0
        if not rows:
            return 0
        usable = rows[:-1] if str(rows[-1][0]).strip().lower() == "total" else rows
        for row in usable:
            try:
                total += _num(row[col_index])
            except (TypeError, ValueError, IndexError):
                continue
        return _num(total)

    if is_serials:
        if is_audit:
            try:
                events_col = (report_headers or []).index("Events")
            except ValueError:
                events_col = 2
            kpi_data = [
                ("SERIALS", str(_count_rows(report_rows))),
                ("EVENTS", str(_sum_qty(report_rows, events_col))),
                ("PERIOD", period_label or "—"),
                ("SHOP", shop_label or "All shops"),
            ]
        else:
            kpi_data = [
                ("MOVEMENTS", str(_count_rows(report_rows))),
                ("TYPE", event_filter_label),
                ("PERIOD", period_label or "—"),
                ("SHOP", shop_label or "All shops"),
            ]
    elif is_audit:
        # Summary columns: Item, Category, Transactions, Qty, System qty, ...
        audit_events = 0
        audit_qty = 0
        audit_system = 0
        usable = summary_rows or []
        if usable and str(usable[-1][0]).strip().lower() == "total":
            try:
                audit_events = _num(usable[-1][2])
                audit_qty = _num(usable[-1][3])
                audit_system = _num(usable[-1][4])
            except (TypeError, ValueError, IndexError):
                pass
        else:
            audit_events = _sum_qty(usable, 2)
            audit_qty = _sum_qty(usable, 3)
            audit_system = _sum_qty(usable, 4)
        kpi_data = [
            ("ITEMS", str(_count_rows(summary_rows))),
            ("EVENTS", str(audit_events)),
            ("SYSTEM QTY", str(audit_system)),
            ("UNITS", str(audit_qty)),
        ]
    elif is_movements and view_by != "item":
        item_count = _count_rows(summary_rows)
        if event_filter == "all" and summary_rows:
            qty_total = 0
            usable = (
                summary_rows[:-1]
                if str(summary_rows[-1][0]).strip().lower() == "total"
                else summary_rows
            )
            for row in usable:
                # Qty columns sit before Buy price / Est. value
                for value in row[2:-2]:
                    try:
                        qty_total += _num(value)
                    except (TypeError, ValueError):
                        pass
        else:
            # Qty is usually column index 2 when Buy price / Est. value follow
            qty_total = _sum_qty(summary_rows, 2)
        est_value_label = "—"
        if summary_rows and str(summary_rows[-1][0]).strip().lower() == "total":
            est_value_label = str(summary_rows[-1][-1] or "—")
        kpi_data = [
            ("ITEMS", str(item_count)),
            ("UNITS", str(_num(qty_total))),
            ("EST. VALUE", est_value_label),
            ("TYPE", event_filter_label),
        ]
    elif is_movements:
        kpi_data = [
            ("ITEMS", str(len(item_summary_rows or []))),
            ("VIEW", view_label),
            ("TYPE", event_filter_label),
            ("SHOP", shop_label or "All shops"),
        ]
    else:
        kpi_data = [
            ("ITEMS", str(_count_rows(report_rows))),
            ("VIEW", "Stock report"),
            ("PERIOD", period_label or "—"),
            ("SHOP", shop_label or "All shops"),
        ]

    kpi_cols = []
    for label, value in kpi_data:
        kpi_cols.append(
            [
                Paragraph(_esc(label), kpi_label),
                Paragraph(_esc(value), kpi_value),
            ]
        )
    kpi_w = doc.width / max(len(kpi_cols), 1)
    kpi_table = Table([kpi_cols], colWidths=[kpi_w] * len(kpi_cols))
    # Modern stat strip: soft tinted band, hairline dividers, accent top rule.
    kpi_cmds = [
        ("BACKGROUND", (0, 0), (-1, -1), surface),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, line_strong),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]
    for idx in range(len(kpi_cols)):
        kpi_cmds.append(
            (
                "LINEABOVE",
                (idx, 0),
                (idx, 0),
                1.6,
                accent if idx % 2 == 0 else accent_deep,
            )
        )
        if idx:
            kpi_cmds.append(
                ("LINEBEFORE", (idx, 0), (idx, 0), 0.4, line_strong)
            )
    kpi_table.setStyle(TableStyle(kpi_cmds))
    story.append(kpi_table)
    story.append(Spacer(1, 2.5 * mm))

    def _section(kicker: str, heading: str, subtitle: str = ""):
        block = [
            Paragraph(_esc(kicker), section_kicker),
            Paragraph(_esc(heading), section_title),
        ]
        if subtitle:
            block.append(Paragraph(_esc(subtitle), section_sub))
        else:
            block.append(Spacer(1, 1 * mm))
        return KeepTogether(block)

    def _styled_table(
        headers,
        data_rows,
        *,
        col_widths=None,
        emphasize_last=False,
        numeric_from=None,
        type_col=None,
        qty_col=None,
        col_fills=None,
        strong_grid=False,
    ):
        if not data_rows:
            return Paragraph("No rows for these filters.", empty_style)

        head = []
        for idx, label in enumerate(headers):
            if numeric_from is not None and idx >= numeric_from:
                head.append(Paragraph(_esc(label).upper(), head_cell_right))
            elif type_col is not None and idx == type_col:
                head.append(Paragraph(_esc(label).upper(), head_cell_center))
            else:
                head.append(Paragraph(_esc(label).upper(), head_cell))

        body = [head]
        for row in data_rows:
            cells = []
            for idx, value in enumerate(row):
                text = _esc(value)
                if type_col is not None and idx == type_col:
                    cells.append(Paragraph(text, cell_center_bold))
                elif qty_col is not None and idx == qty_col:
                    cells.append(Paragraph(text, cell_center_bold))
                elif numeric_from is not None and idx >= numeric_from:
                    cells.append(Paragraph(text, cell_right))
                elif idx == 0:
                    cells.append(Paragraph(text, cell_bold))
                else:
                    cells.append(Paragraph(text, cell))
            body.append(cells)

        # Modern data-table chrome: regular tables get horizontal rules only
        # (no outer box, no verticals); the audit fill-in sheet keeps the
        # full grid so cells can be ticked/annotated on paper.
        cmds = [
            ("BACKGROUND", (0, 0), (-1, 0), head_fill),
            ("TEXTCOLOR", (0, 0), (-1, 0), white),
            ("FONTNAME", (0, 0), (-1, 0), MANROPE_PDF_BOLD),
            ("BACKGROUND", (0, 1), (-1, -1), white),
            ("TEXTCOLOR", (0, 1), (-1, -1), ink),
            ("LINEBELOW", (0, 0), (-1, 0), 1.8 if strong_grid else 1.2, accent),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3.2),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3.2),
            ("TOPPADDING", (0, 0), (-1, -1), 2.4 if strong_grid else 2.8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.4 if strong_grid else 2.8),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [white, row_alt]),
        ]
        if strong_grid:
            cmds += [
                ("LINEBELOW", (0, 1), (-1, -2), 0.55, line_strong),
                ("BOX", (0, 0), (-1, -1), 1.1, line_strong),
                ("INNERGRID", (0, 0), (-1, -1), 0.55, line_strong),
            ]
        else:
            cmds += [
                ("LINEBELOW", (0, 1), (-1, -2), 0.4, line),
                ("LINEBELOW", (0, -1), (-1, -1), 0.8, line_strong),
            ]
        if col_fills:
            last_data = len(body) - (2 if emphasize_last and len(body) > 1 else 1)
            for col_idx, fill in col_fills.items():
                if col_idx < 0 or col_idx >= len(headers):
                    continue
                for r in range(1, last_data + 1):
                    cmds.append(("BACKGROUND", (col_idx, r), (col_idx, r), fill))
        elif qty_col is not None:
            for r in range(1, len(body)):
                cmds.append(("BACKGROUND", (qty_col, r), (qty_col, r), accent_soft))
        if type_col is not None:
            for r, row in enumerate(data_rows, start=1):
                label = str(row[type_col] if type_col < len(row) else "")
                cmds.append(
                    ("TEXTCOLOR", (type_col, r), (type_col, r), _type_color(label))
                )
        if emphasize_last and len(body) > 1:
            last = len(body) - 1
            cmds.append(("BACKGROUND", (0, last), (-1, last), accent_soft))
            cmds.append(("FONTNAME", (0, last), (-1, last), MANROPE_PDF_BOLD))
            cmds.append(("LINEABOVE", (0, last), (-1, last), 1.4 if strong_grid else 1.0, accent))
            cmds.append(("TEXTCOLOR", (0, last), (-1, last), accent_deep))
            if strong_grid:
                cmds.append(("BOX", (0, last), (-1, last), 1.0, accent))
        table = Table(body, colWidths=col_widths, repeatRows=1)
        table.setStyle(TableStyle(cmds))
        return table

    # ---- Serial movements: single ledger or per-serial audit sheet ----
    if is_serials:
        n_cols = len(report_headers or [])
        if is_audit:
            story.append(
                _section(
                    "01  AUDIT SHEET",
                    "Serial audit sheet",
                    "Tick each serial seen in the shop; note variances in the last column.",
                )
            )
            if n_cols >= 8:
                # Shop, Item, Serial, Events, Last event, Expected location, Seen, Note
                widths = [
                    doc.width * 0.12,
                    doc.width * 0.17,
                    doc.width * 0.14,
                    doc.width * 0.07,
                    doc.width * 0.16,
                    doc.width * 0.14,
                    doc.width * 0.07,
                    doc.width * 0.13,
                ]
            else:
                widths = [
                    doc.width * 0.20,
                    doc.width * 0.16,
                    doc.width * 0.08,
                    doc.width * 0.17,
                    doc.width * 0.15,
                    doc.width * 0.08,
                    doc.width * 0.16,
                ]
        else:
            story.append(
                _section(
                    "01  MOVEMENT LEDGER",
                    "Serial movements",
                    "Chronological serial-number events for the selected filters.",
                )
            )
            if n_cols >= 8:
                # Shop, When, Type, Item, Serial, From, To, By
                widths = [
                    doc.width * 0.11,
                    doc.width * 0.13,
                    doc.width * 0.10,
                    doc.width * 0.18,
                    doc.width * 0.16,
                    doc.width * 0.11,
                    doc.width * 0.11,
                    doc.width * 0.10,
                ]
            else:
                widths = [
                    doc.width * 0.15,
                    doc.width * 0.11,
                    doc.width * 0.21,
                    doc.width * 0.17,
                    doc.width * 0.12,
                    doc.width * 0.12,
                    doc.width * 0.12,
                ]
        story.append(
            _styled_table(
                report_headers or [],
                report_rows or [],
                col_widths=widths,
                emphasize_last=bool(report_rows)
                and str(report_rows[-1][0]).strip().lower() == "total",
            )
        )
        doc.build(story, canvasmaker=_NumberedCanvas)
        return buffer.getvalue()

    # ---- Audit trail: summary by item only ----
    if is_audit and is_movements:
        story.append(
            _section(
                "01  SUMMARY",
                "Summary by item",
                "System qty vs count. Fill Actual qty · Missing · Excess · Note during the audit.",
            )
        )
        sum_headers = list(summary_headers) if summary_headers else [
            "Item",
            "Avg buy price",
            "Transactions",
            summary_qty_label or "Qty",
            "System qty",
            "Actual qty",
            "Missing",
            "Excess",
            "Note",
        ]
        sum_rows = [list(row) for row in (summary_rows or [])]
        if not sum_rows:
            story.append(
                Paragraph("No audit activity for these filters.", empty_style)
            )
        else:
            usable = doc.width
            sum_widths = [
                usable * 0.20,
                usable * 0.11,
                usable * 0.09,
                usable * 0.08,
                usable * 0.10,
                usable * 0.10,
                usable * 0.09,
                usable * 0.09,
                usable * 0.14,
            ]
            story.append(
                _styled_table(
                    sum_headers,
                    sum_rows,
                    col_widths=sum_widths,
                    emphasize_last=True,
                    numeric_from=1,
                    qty_col=4,
                    strong_grid=True,
                    col_fills={
                        1: col_buy,
                        2: col_tx,
                        3: col_qty,
                        4: col_system,
                        5: col_actual,
                        6: col_missing,
                        7: col_excess,
                        8: col_note,
                    },
                )
            )
        doc.build(story, canvasmaker=_NumberedCanvas)
        return buffer.getvalue()

    # ---- Movements: item summary view ----
    if is_movements and view_by == "item" and item_summary_headers is not None:
        story.append(
            _section(
                "01  OVERVIEW",
                "Summary by item",
                "Aggregated movement totals for the selected filters.",
            )
        )
        widths = None
        numeric_from = 2
        if item_summary_headers:
            n = len(item_summary_headers)
            if "Shop" in item_summary_headers:
                numeric_from = 3
            item_w = doc.width * 0.20
            rest = (doc.width - item_w) / max(1, n - 1)
            widths = [item_w] + [rest] * (n - 1)
        story.append(
            _styled_table(
                item_summary_headers or [],
                item_summary_rows or [],
                col_widths=widths,
                numeric_from=numeric_from,
            )
        )
        doc.build(story, canvasmaker=_NumberedCanvas)
        return buffer.getvalue()

    # ---- Stock report (non-movements) ----
    if not is_movements:
        story.append(
            _section(
                "01  OVERVIEW",
                (report_table_title or "").strip() or "Item stock summary",
                (report_table_subtitle or "").strip()
                or "Opening, movement, and closing positions for the period.",
            )
        )
        widths = None
        if report_headers:
            n = len(report_headers)
            if report_col_weights and len(report_col_weights) == n:
                total_w = float(sum(report_col_weights)) or 1.0
                widths = [
                    doc.width * float(w) / total_w
                    for w in report_col_weights
                ]
            else:
                item_w = doc.width * 0.22
                rest = (doc.width - item_w) / max(1, n - 1)
                widths = [item_w] + [rest] * (n - 1)
        story.append(
            _styled_table(
                report_headers or [],
                report_rows or [],
                col_widths=widths,
                numeric_from=report_numeric_from,
            )
        )
        doc.build(story, canvasmaker=_NumberedCanvas)
        return buffer.getvalue()

    # ---- Actual movements timeline: summary + operational details ----
    story.append(
        _section(
            "01  SUMMARY",
            "Summary by item",
            f"Quantities and estimated buying value ({_esc(summary_qty_label).lower()} × buy price).",
        )
    )
    sum_headers = summary_headers or ["Item", "Category", summary_qty_label]
    sum_rows = list(summary_rows or [])
    sum_widths = None
    if sum_headers:
        n = len(sum_headers)
        if n <= 3:
            sum_widths = [doc.width * 0.44, doc.width * 0.30, doc.width * 0.26]
        elif n == 5:
            # Item, Category, Qty, Buy price, Est. value
            sum_widths = [
                doc.width * 0.30,
                doc.width * 0.18,
                doc.width * 0.14,
                doc.width * 0.18,
                doc.width * 0.20,
            ]
        else:
            # All-types summary with buy price + est. value
            item_w = doc.width * 0.18
            cat_w = doc.width * 0.12
            rest = (doc.width - item_w - cat_w) / max(1, n - 2)
            sum_widths = [item_w, cat_w] + [rest] * (n - 2)
    # Do not KeepTogether the full summary table — large item lists were
    # pushed to page 2, leaving only the section title on page 1.
    story.append(
        _styled_table(
            sum_headers,
            sum_rows,
            col_widths=sum_widths,
            emphasize_last=bool(sum_rows),
            numeric_from=2,
            qty_col=None,
        )
    )
    story.append(Spacer(1, 3 * mm))

    story.append(
        _section(
            "02  ACTIVITY LEDGER",
            "Activity details",
            "Chronological rows for every filtered movement in this period.",
        )
    )
    headers = list(detail_headers) if detail_headers else [
        "When",
        "Type",
        "Item",
        "Qty",
        "Receipt",
        "From",
        "To",
        "By",
    ]

    detail_data = []
    for row in detail_rows or []:
        # Actual report incoming rows: Date, Time, Type, Item, Qty, Receipt, From, To, Seller
        if len(row) >= 9:
            when = f"{row[0]} {row[1]}".strip()
            detail_data.append(
                [when, row[2], row[3], row[4], row[5], row[6], row[7], row[8]]
            )
        else:
            detail_data.append(list(row))
    if not detail_data:
        story.append(Paragraph("No activity rows for these filters.", empty_style))
    else:
        usable = doc.width
        detail_widths = [
            usable * 0.16,
            usable * 0.12,
            usable * 0.20,
            usable * 0.07,
            usable * 0.13,
            usable * 0.11,
            usable * 0.11,
            usable * 0.10,
        ]
        story.append(
            _styled_table(
                headers,
                detail_data,
                col_widths=detail_widths,
                type_col=1,
                qty_col=3,
            )
        )

    doc.build(story, canvasmaker=_NumberedCanvas)
    return buffer.getvalue()
