"""Shelf mode: a shop's own stock list, registered and adjusted by hand."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q

from items.models import (
    Item,
    ShelfItem,
    ShelfItemPortionTarget,
    ShelfStockMovement,
    ShelfStockMovementType,
    StockOutReason,
    StockPaymentStatus,
)
from items.store_stock_services import (
    _parse_buying_price,
    record_store_stock_in,
    register_supplier_from_stock_in,
)

_MAX_QTY = Decimal("999999999.999")


def _qty_display(value) -> str:
    value = Decimal(value or 0)
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


SHELF_UNIT_CHOICES = (
    "PCS",
    "KG",
    "G",
    "LITRES",
    "ML",
    "BOXES",
    "BAGS",
    "SACKS",
    "PACKETS",
    "BOTTLES",
    "CRATES",
    "TRAYS",
    "DOZEN",
    "TINS",
    "CARTONS",
    "BUNDLES",
    "ROLLS",
    "METRES",
    "SETS",
    "PAIRS",
    "PORTIONS",
    "CUPS",
)


def shelf_categories() -> list[str]:
    return list(
        ShelfItem.objects.exclude(category="")
        .order_by("category")
        .values_list("category", flat=True)
        .distinct()
    )


def shelf_portions_enabled() -> bool:
    """Trade-out portions need the company Both stock mode (items + shelf)."""
    from shops.services import get_company_pos_settings

    pos = get_company_pos_settings()
    return bool(
        getattr(pos, "enable_stock_tracking", False)
        and getattr(pos, "enable_shelf_mode", False)
    )


def portion_item_options() -> list[dict]:
    """Catalog items the trade-out portions can stock into (item stock page)."""
    if not shelf_portions_enabled():
        return []
    return [
        {"id": item.pk, "name": item.name, "category": item.category}
        for item in Item.objects.filter(is_suspended=False).order_by(
            "category", "name"
        )
    ]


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


def _resolve_portion_targets(
    portion_item_ids,
    portion_qtys,
    *,
    current_item_ids=(),
):
    """Validate ``portion_item_id[]``/``portion_qty[]`` posts.

    Returns ``(targets, portions)`` — targets is a list of
    ``{"item": Item, "portions": Decimal}`` where ``portions`` is how
    many of that item each shelf unit gives on a trade out, and
    ``portions`` (the second return) is their total — stamped onto
    ``ShelfItem.portions_per_unit`` as a derived value.
    """
    raw_ids = [str(raw or "").strip() for raw in (portion_item_ids or [])]
    raw_qtys = [str(raw or "").strip() for raw in (portion_qtys or [])]
    parsed = []
    seen = set()
    current = set(current_item_ids or ())
    for index, raw_id in enumerate(raw_ids):
        if not raw_id:
            continue
        try:
            item_id = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                "Pick a valid item for the trade-out portions."
            ) from exc
        if item_id in seen:
            raise ValidationError(
                "Each item can only receive portions once."
            )
        seen.add(item_id)
        raw_qty = raw_qtys[index] if index < len(raw_qtys) else ""
        portions = parse_shelf_qty(raw_qty, label="Portions per unit")
        parsed.append({"item_id": item_id, "portions": portions})

    if not parsed and any(raw for raw in raw_qtys):
        raise ValidationError(
            "Pick the item that trade-out portions stock into."
        )

    targets = []
    if parsed:
        items_by_id = Item.objects.filter(
            pk__in=[row["item_id"] for row in parsed]
        ).in_bulk()
        for row in parsed:
            item = items_by_id.get(row["item_id"])
            if item is None:
                raise ValidationError(
                    "One of the portion items no longer exists."
                )
            if item.is_suspended and item.pk not in current:
                raise ValidationError(
                    f"“{item.name}” is suspended — pick another item."
                )
            targets.append({"item": item, "portions": row["portions"]})

    portions = sum(
        (row["portions"] for row in targets), Decimal("0")
    )
    return targets, portions


def _write_portion_targets(shelf_item, targets) -> None:
    """Replace a shelf item's portion targets with the validated set."""
    shelf_item.portion_targets.all().delete()
    ShelfItemPortionTarget.objects.bulk_create(
        [
            ShelfItemPortionTarget(
                shelf_item=shelf_item,
                item=row["item"],
                portions=row["portions"],
                position=index,
            )
            for index, row in enumerate(targets)
        ]
    )


def parse_shelf_qty(raw, *, allow_zero=False, label="Quantity") -> Decimal:
    text = str(raw if raw is not None else "").strip().replace(",", "")
    if not text:
        if allow_zero:
            return Decimal("0")
        raise ValidationError(f"Enter a {label.lower()}.")
    try:
        qty = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"{label} must be a number.") from exc
    if not qty.is_finite():
        raise ValidationError(f"{label} must be a number.")
    qty = qty.quantize(Decimal("0.001"))
    if qty < 0 or (qty == 0 and not allow_zero):
        raise ValidationError(f"{label} must be more than 0.")
    if qty > _MAX_QTY:
        raise ValidationError(f"{label} is too large.")
    return qty


def _shelf_item_queryset(*, shop=None, shops=None, suspended: bool = False):
    qs = (
        ShelfItem.objects.filter(is_archived=False, is_suspended=suspended)
        .select_related("shop")
        .prefetch_related("portion_targets__item")
    )
    if shop is not None:
        return qs.filter(shop=shop).order_by("category", "name")
    if shops is not None:
        return qs.filter(shop__in=shops).order_by(
            "category", "shop__name", "name"
        )
    raise ValidationError("Pick a shelf-mode shop.")


def _shelf_item_rows(items) -> list[dict]:
    last_price = {}
    for shelf_item_id, price in (
        ShelfStockMovement.objects.filter(
            shelf_item__in=items, buying_price__isnull=False
        )
        .order_by("shelf_item_id", "-created_at", "-id")
        .values_list("shelf_item_id", "buying_price")
    ):
        last_price.setdefault(shelf_item_id, price)
    rows = []
    for item in items:
        threshold = Decimal(item.low_stock_threshold or 0)
        is_low = threshold > 0 and item.quantity <= threshold
        if is_low:
            health, health_label, health_title = (
                "low",
                "Low now",
                f"At or below the low stock alert ({_qty_display(threshold)}).",
            )
        elif threshold > 0:
            health, health_label, health_title = (
                "ok",
                "Watching",
                f"Above the low stock alert ({_qty_display(threshold)}).",
            )
        else:
            health, health_label, health_title = (
                "off",
                "Off",
                "No low-stock alert set for this item.",
            )
        price = last_price.get(item.pk)
        portion_targets = [
            {
                "id": target.item_id,
                "name": target.item.name,
                "portions": _qty_display(target.portions),
                "suspended": bool(target.item.is_suspended),
                "qty_display": _qty_display(target.portions),
            }
            for target in item.portion_targets.all()
        ]
        portion_hint = " · ".join(
            f"+{row['qty_display']} {row['name']}"
            + (" (suspended)" if row["suspended"] else "")
            for row in portion_targets
        )
        rows.append(
            {
                "id": item.pk,
                "name": item.name,
                "shop_id": item.shop_id,
                "shop_name": item.shop.name,
                "category": item.category,
                "unit": item.unit,
                "portion_targets": portion_targets,
                "portion_targets_json": json.dumps(
                    [
                        {
                            "id": row["id"],
                            "name": row["name"],
                            "portions": row["portions"],
                            "suspended": row["suspended"],
                        }
                        for row in portion_targets
                    ]
                ),
                "portion_hint": portion_hint,
                "portions_display": (
                    _qty_display(item.portions_per_unit)
                    if portion_targets and item.portions_per_unit
                    else ""
                ),
                "quantity": item.quantity,
                "quantity_display": _qty_display(item.quantity),
                "low_stock_threshold_display": _qty_display(threshold),
                "is_low": is_low,
                "health": health,
                "health_label": health_label,
                "health_title": health_title,
                "image_url": item.public_image_url(),
                "last_buying_price": price,
                "last_buying_price_display": (
                    str(price) if price is not None else ""
                ),
                "search_text": f"{item.name} {item.category} {item.unit}".lower(),
            }
        )
    return rows


def list_shelf_items(*, shop=None, shops=None) -> list[dict]:
    return _shelf_item_rows(
        list(_shelf_item_queryset(shop=shop, shops=shops, suspended=False))
    )


def list_suspended_shelf_items(*, shop=None, shops=None) -> list[dict]:
    return _shelf_item_rows(
        list(_shelf_item_queryset(shop=shop, shops=shops, suspended=True))
    )


def recent_shelf_movements(
    *, shop=None, shops=None, limit: int = 30
) -> list[ShelfStockMovement]:
    qs = ShelfStockMovement.objects.select_related(
        "shelf_item", "shelf_item__shop", "created_by__user"
    )
    if shop is not None:
        qs = qs.filter(shelf_item__shop=shop)
    elif shops is not None:
        qs = qs.filter(shelf_item__shop__in=shops)
    return list(qs.order_by("-created_at", "-id")[:limit])


def shelf_movements_in_period(
    *, shop=None, shops=None, day_start, day_end
) -> list[ShelfStockMovement]:
    """Every shelf transaction in [day_start, day_end), newest first."""
    qs = ShelfStockMovement.objects.filter(
        created_at__gte=day_start,
        created_at__lt=day_end,
    ).select_related("shelf_item", "shelf_item__shop", "created_by__user")
    if shop is not None:
        qs = qs.filter(shelf_item__shop=shop)
    elif shops is not None:
        qs = qs.filter(shelf_item__shop__in=shops)
    return list(qs.order_by("-created_at", "-id"))


def _signed_qty(value) -> str:
    value = Decimal(value or 0)
    if value > 0:
        return f"+{_qty_display(value)}"
    if value < 0:
        return f"−{_qty_display(-value)}"
    return "0"


def build_shelf_stock_report(*, shop, day_start, day_end, item_id=None) -> dict:
    """Opening / in / transfers / trades / out / closing per shelf item.

    ``day_start``/``day_end`` bound the report period (end exclusive).
    Starting and closing balances come from each item's ``balance_after``
    trail; movements inside the period bucket as:

    - ``in`` — stock ins and register entries, excluding trade-ins and
      transfer receipts.
    - ``transfers`` — inter-shop transfer legs (``reason='transfer'``),
      shown net: received − sent. Pre-stamp rows fall back to the
      auto "Sent to" / "Received from" note.
    - ``trades`` — ``trade_in`` − ``trade_out``, shown net.
    - ``out`` — stock outs that are neither trades nor transfers.

    ``item_id`` narrows the rows to one shelf item for this shop. Only
    items that moved inside the period are listed — a row whose whole
    content is a carried start/close balance is hidden.
    """
    items = list(
        ShelfItem.objects.filter(shop=shop).order_by("category", "name")
    )
    item_options = [
        {"id": item.pk, "name": item.name}
        for item in items
        if not item.is_archived
    ]
    selected_item_id = (
        item_id if item_id in {item.pk for item in items} else None
    )
    report_items = (
        [item for item in items if item.pk == selected_item_id]
        if selected_item_id is not None
        else items
    )

    bounds = {}  # shelf_item_id -> [balance before day_start, balance before day_end]
    buckets = {}  # shelf_item_id -> per-kind period sums
    for mv in (
        ShelfStockMovement.objects.filter(
            shelf_item__shop=shop,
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
            mv.shelf_item_id,
            {
                "in": Decimal("0"),
                "out": Decimal("0"),
                "transfer_in": Decimal("0"),
                "transfer_out": Decimal("0"),
                "trade_in": Decimal("0"),
                "trade_out": Decimal("0"),
            },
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
                bucket["out"] += mv.quantity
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
            bucket["in"] += mv.quantity

    rows = []
    totals = {
        key: Decimal("0")
        for key in ("start", "in", "transfers", "trades", "out", "close")
    }
    for item in report_items:
        bucket = buckets.get(item.pk)
        if bucket is None:
            continue  # untouched in the filtered period
        slot = bounds.get(item.pk) or [None, None]
        start = slot[0] if slot[0] is not None else Decimal("0")
        close = slot[1] if slot[1] is not None else Decimal("0")
        bucket = bucket or {}
        in_qty = bucket.get("in", Decimal("0"))
        out_qty = bucket.get("out", Decimal("0"))
        transfers = bucket.get("transfer_in", Decimal("0")) - bucket.get(
            "transfer_out", Decimal("0")
        )
        trades = bucket.get("trade_in", Decimal("0")) - bucket.get(
            "trade_out", Decimal("0")
        )
        rows.append(
            {
                "id": item.pk,
                "name": item.name,
                "category": item.category,
                "unit": item.unit,
                "is_suspended": item.is_suspended,
                "is_archived": item.is_archived,
                "image_url": item.public_image_url(),
                "start": start,
                "in": in_qty,
                "transfers": transfers,
                "trades": trades,
                "out": out_qty,
                "close": close,
                "start_display": _qty_display(start),
                "in_display": _qty_display(in_qty),
                "transfers_display": _signed_qty(transfers),
                "trades_display": _signed_qty(trades),
                "out_display": _qty_display(out_qty),
                "close_display": _qty_display(close),
            }
        )
        totals["start"] += start
        totals["in"] += in_qty
        totals["transfers"] += transfers
        totals["trades"] += trades
        totals["out"] += out_qty
        totals["close"] += close

    return {
        "rows": rows,
        "row_count": len(rows),
        "item_options": item_options,
        "selected_item_id": selected_item_id,
        "totals": {
            "start_display": _qty_display(totals["start"]),
            "in_display": _qty_display(totals["in"]),
            "transfers_display": _signed_qty(totals["transfers"]),
            "trades_display": _signed_qty(totals["trades"]),
            "out_display": _qty_display(totals["out"]),
            "close_display": _qty_display(totals["close"]),
        },
    }


@transaction.atomic
def register_shelf_item(
    *,
    shop,
    actor=None,
    name,
    category="",
    unit="",
    opening_qty=None,
    low_stock_threshold=None,
    image=None,
    portion_item_ids=None,
    portion_qtys=None,
) -> ShelfItem:
    name = " ".join(str(name or "").split()).upper()
    if not name:
        raise ValidationError("Enter the shelf item name.")
    if len(name) > 200:
        raise ValidationError("Shelf item name is too long.")
    category = " ".join(str(category or "").split()).upper()[:120]
    unit = " ".join(str(unit or "").split()).upper()[:40]
    qty = parse_shelf_qty(opening_qty, allow_zero=True, label="Opening quantity")
    threshold = parse_shelf_qty(
        low_stock_threshold, allow_zero=True, label="Low stock alert"
    )
    link_given = portion_item_ids is not None or portion_qtys is not None
    if link_given and not shelf_portions_enabled():
        raise ValidationError(
            "Trade-out portions need the Both stock mode — turn on "
            "items and shelf under Settings → POS → Stock."
        )
    portion_targets, portions = (
        _resolve_portion_targets(portion_item_ids or [], portion_qtys or [])
        if link_given
        else ([], Decimal("0"))
    )

    existing = (
        ShelfItem.objects.select_for_update()
        .filter(shop=shop, name__iexact=name)
        .first()
    )
    if (
        existing is not None
        and not existing.is_archived
        and not existing.is_suspended
    ):
        raise ValidationError(f"“{existing.name}” is already on the shelf list.")
    try:
        if existing is not None:
            existing.name = name
            existing.category = category
            existing.unit = unit
            existing.quantity = qty
            existing.low_stock_threshold = threshold
            existing.is_archived = False
            existing.is_suspended = False
            update_fields = [
                "name",
                "category",
                "unit",
                "quantity",
                "low_stock_threshold",
                "is_archived",
                "is_suspended",
                "updated_at",
            ]
            if link_given:
                # Re-register posts can retarget or clear the links;
                # name-only stock-ins leave them untouched.
                existing.portions_per_unit = portions
                update_fields.append("portions_per_unit")
            if image is not None:
                existing.image = image
                update_fields.append("image")
            existing.save(update_fields=update_fields)
            if link_given:
                _write_portion_targets(existing, portion_targets)
            item = existing
        else:
            item = ShelfItem.objects.create(
                shop=shop,
                name=name,
                category=category,
                unit=unit,
                quantity=qty,
                low_stock_threshold=threshold,
                portions_per_unit=portions,
                image=image,
                created_by=actor,
            )
            if link_given:
                _write_portion_targets(item, portion_targets)
    except IntegrityError as exc:
        raise ValidationError(f"“{name}” is already on the shelf list.") from exc
    ShelfStockMovement.objects.create(
        shelf_item=item,
        movement_type=ShelfStockMovementType.REGISTER,
        quantity=qty,
        balance_after=qty,
        created_by=actor,
    )
    return item


@transaction.atomic
def record_shelf_movement(
    *,
    shop,
    shelf_item_id,
    mode,
    qty,
    actor=None,
    note="",
    supplier_name: str = "",
    supplier_phone: str = "",
    payment_status: str = "",
    buying_price=None,
    reason: str = "",
    refund: str = "",
    refund_amount=None,
) -> ShelfStockMovement:
    if mode not in (ShelfStockMovementType.IN, ShelfStockMovementType.OUT):
        raise ValidationError("Choose stock in or stock out.")
    amount = parse_shelf_qty(qty)
    item = (
        ShelfItem.objects.select_for_update()
        .filter(
            pk=shelf_item_id,
            shop=shop,
            is_archived=False,
            is_suspended=False,
        )
        .first()
    )
    if item is None:
        raise ValidationError("Shelf item not found for this shop.")
    reason_clean = (reason or "").strip().lower()
    keep_person = (
        mode == ShelfStockMovementType.IN
        or reason_clean == StockOutReason.TRADE_OUT
    )
    if mode == ShelfStockMovementType.OUT:
        if amount > item.quantity:
            raise ValidationError(
                f"Only {_qty_display(item.quantity)} of “{item.name}” on the shelf."
            )
        item.quantity -= amount
    else:
        item.quantity += amount
    item.save(update_fields=["quantity", "updated_at"])
    status_clean = (
        (payment_status or "").strip().lower()[:16]
        if mode == ShelfStockMovementType.IN
        else ""
    )
    paid_amount = Decimal("0")
    if (
        status_clean == StockPaymentStatus.PAID
        and buying_price is not None
    ):
        paid_amount = (Decimal(buying_price) * amount).quantize(
            Decimal("0.01")
        )
    if mode == ShelfStockMovementType.IN and not reason_clean:
        # Plain stock-in: remember the supplier so later forms can suggest it.
        register_supplier_from_stock_in(
            supplier_name=supplier_name,
            supplier_phone=supplier_phone,
        )
    movement = ShelfStockMovement.objects.create(
        shelf_item=item,
        movement_type=mode,
        quantity=amount,
        balance_after=item.quantity,
        supplier_name=(
            (supplier_name or "").strip().upper()[:160] if keep_person else ""
        ),
        supplier_phone=(
            (supplier_phone or "").strip()[:40] if keep_person else ""
        ),
        payment_status=status_clean,
        amount_paid=paid_amount,
        buying_price=(
            buying_price if mode == ShelfStockMovementType.IN else None
        ),
        reason=(
            reason_clean[:16]
            if reason_clean in {choice.value for choice in StockOutReason}
            and (
                mode == ShelfStockMovementType.OUT
                or reason_clean
                in (StockOutReason.TRADE_IN, StockOutReason.TRANSFER)
            )
            else ""
        ),
        refund=(
            (refund or "").strip().lower()[:8]
            if mode == ShelfStockMovementType.OUT
            and (refund or "").strip().lower() in ("yes", "no")
            else ""
        ),
        refund_amount=(
            refund_amount
            if mode == ShelfStockMovementType.OUT
            and (refund or "").strip().lower() == "yes"
            else None
        ),
        note=str(note or "").strip()[:255],
        created_by=actor,
    )
    if (
        mode == ShelfStockMovementType.OUT
        and reason_clean == StockOutReason.TRADE_OUT
        and (item.portions_per_unit or 0) > 0
        and actor is not None
        and shelf_portions_enabled()
    ):
        targets = list(item.portion_targets.select_related("item"))
        if targets:
            # Trade out stocks each linked item's portions into the
            # central store — tagged trade_in so they land under Trades,
            # valued at the item's list price. A suspended target's leg
            # is skipped, not moved elsewhere.
            quant = Decimal("0.001")
            movement.portion_movements = []
            for target in targets:
                leg_qty = (amount * target.portions).quantize(quant)
                if target.item.is_suspended or leg_qty <= 0:
                    continue
                movement.portion_movements.append(
                    record_store_stock_in(
                        actor=actor,
                        item_id=target.item_id,
                        quantity=leg_qty,
                        received_by_id=None,
                        supplier_name=supplier_name,
                        supplier_phone=supplier_phone,
                        buying_price=target.item.resolve_list_price(),
                        reason=StockOutReason.TRADE_IN,
                        note=(
                            f"Portions from shelf trade out · "
                            f"{_qty_display(amount)} "
                            f"{item.unit or 'units'} of {item.name} · "
                            f"{_qty_display(target.portions)} per unit"
                        )[:255],
                    )
                )
    return movement


@transaction.atomic
def stock_in_shelf_item_by_name(
    *,
    shop,
    actor=None,
    name,
    unit="",
    qty,
    buying_price=None,
    note="",
    supplier_name: str = "",
    supplier_phone: str = "",
    payment_status: str = "",
) -> tuple[ShelfItem, ShelfStockMovement, bool]:
    """Stock in by name: reuse the matching shelf item, else register it."""
    amount = parse_shelf_qty(qty)
    clean = " ".join(str(name or "").split())
    if not clean:
        raise ValidationError("Enter the shelf item name.")
    item = (
        ShelfItem.objects.select_for_update()
        .filter(shop=shop, name__iexact=clean, is_archived=False)
        .first()
    )
    registered = False
    if item is not None and item.is_suspended:
        item.is_suspended = False
        item.save(update_fields=["is_suspended", "updated_at"])
    if item is None:
        item = register_shelf_item(
            shop=shop,
            actor=actor,
            name=clean,
            unit=unit,
            opening_qty=0,
        )
        registered = True
    movement = record_shelf_movement(
        shop=shop,
        shelf_item_id=item.pk,
        mode=ShelfStockMovementType.IN,
        qty=amount,
        actor=actor,
        note=note,
        supplier_name=supplier_name,
        supplier_phone=supplier_phone,
        payment_status=payment_status,
        buying_price=buying_price,
    )
    return item, movement, registered


@transaction.atomic
def stock_out_shelf_item_by_name(
    *,
    shop,
    actor=None,
    name,
    qty,
    note="",
    reason: str = "",
    refund: str = "",
    refund_amount=None,
) -> tuple[ShelfItem, ShelfStockMovement]:
    """Stock out by name: the item must already be on the shop's shelf list."""
    amount = parse_shelf_qty(qty)
    clean = " ".join(str(name or "").split())
    if not clean:
        raise ValidationError("Enter the shelf item name.")
    item = (
        ShelfItem.objects.select_for_update()
        .filter(
            shop=shop,
            name__iexact=clean,
            is_archived=False,
            is_suspended=False,
        )
        .first()
    )
    if item is None:
        raise ValidationError(f"“{clean.upper()}” is not on the shelf list.")
    movement = record_shelf_movement(
        shop=shop,
        shelf_item_id=item.pk,
        mode=ShelfStockMovementType.OUT,
        qty=amount,
        actor=actor,
        note=note,
        reason=reason,
        refund=refund,
        refund_amount=refund_amount,
    )
    return item, movement


@transaction.atomic
def transfer_shelf_item(
    *, from_shop, to_shop, shelf_item_id, qty, actor=None, note=""
) -> tuple[ShelfItem, ShelfItem, ShelfStockMovement, ShelfStockMovement]:
    """Move shelf qty between shops: stock out at source, stock in at target.

    Auto-registers the item on the target shelf (qty 0 + REGISTER entry) when
    it is not already listed there.
    """
    item = (
        ShelfItem.objects.select_for_update()
        .filter(
            pk=shelf_item_id,
            shop=from_shop,
            is_archived=False,
            is_suspended=False,
        )
        .first()
    )
    if item is None:
        raise ValidationError("Shelf item not found for this shop.")
    amount = parse_shelf_qty(qty)
    out_movement = record_shelf_movement(
        shop=from_shop,
        shelf_item_id=item.pk,
        mode=ShelfStockMovementType.OUT,
        qty=amount,
        actor=actor,
        note=note or f"Sent to {to_shop.name}",
        reason=StockOutReason.TRANSFER,
    )
    target = (
        ShelfItem.objects.filter(shop=to_shop, name__iexact=item.name).first()
    )
    if target is None or target.is_archived:
        copy_link = (
            item.portions_per_unit > 0 and shelf_portions_enabled()
        )
        source_targets = (
            [
                {"item": row.item, "portions": row.portions}
                for row in item.portion_targets.select_related("item")
            ]
            if copy_link
            else []
        )
        target = register_shelf_item(
            shop=to_shop,
            actor=actor,
            name=item.name,
            unit=item.unit,
            opening_qty=0,
            low_stock_threshold=item.low_stock_threshold,
        )
        if source_targets:
            # Copy the links verbatim (suspended legs included) — they
            # stay dormant and just skip on trade out.
            target.portions_per_unit = item.portions_per_unit
            target.save(update_fields=["portions_per_unit", "updated_at"])
            _write_portion_targets(target, source_targets)
    elif target.is_suspended:
        target.is_suspended = False
        target.save(update_fields=["is_suspended", "updated_at"])
    in_movement = record_shelf_movement(
        shop=to_shop,
        shelf_item_id=target.pk,
        mode=ShelfStockMovementType.IN,
        qty=amount,
        actor=actor,
        note=note or f"Received from {from_shop.name}",
        reason=StockOutReason.TRANSFER,
    )
    return item, target, out_movement, in_movement


@transaction.atomic
def archive_shelf_item(*, shop, shelf_item_id) -> ShelfItem:
    item = (
        ShelfItem.objects.select_for_update()
        .filter(pk=shelf_item_id, shop=shop, is_archived=False)
        .first()
    )
    if item is None:
        raise ValidationError("Shelf item not found for this shop.")
    item.is_archived = True
    item.save(update_fields=["is_archived", "updated_at"])
    return item


@transaction.atomic
def update_shelf_item(
    *,
    shop,
    shelf_item_id,
    name,
    category="",
    unit="",
    low_stock_threshold=None,
    image=None,
    clear_image=False,
    portion_item_ids=None,
    portion_qtys=None,
) -> ShelfItem:
    """Edit a shelf item's details (not its quantity — use in/out for that)."""
    item = (
        ShelfItem.objects.select_for_update()
        .filter(pk=shelf_item_id, shop=shop, is_archived=False)
        .first()
    )
    if item is None:
        raise ValidationError("Shelf item not found for this shop.")
    name = " ".join(str(name or "").split()).upper()
    if not name:
        raise ValidationError("Enter the shelf item name.")
    if len(name) > 200:
        raise ValidationError("Shelf item name is too long.")
    clash = (
        ShelfItem.objects.filter(shop=shop, name__iexact=name)
        .exclude(pk=item.pk)
        .first()
    )
    if clash is not None:
        raise ValidationError(f"“{clash.name}” is already on the shelf list.")
    item.name = name
    item.category = " ".join(str(category or "").split()).upper()[:120]
    item.unit = " ".join(str(unit or "").split()).upper()[:40]
    item.low_stock_threshold = parse_shelf_qty(
        low_stock_threshold, allow_zero=True, label="Low stock alert"
    )
    update_fields = [
        "name",
        "category",
        "unit",
        "low_stock_threshold",
        "updated_at",
    ]
    link_given = portion_item_ids is not None or portion_qtys is not None
    portion_targets = None
    if link_given:
        # Posted (possibly blank) portion fields retarget or clear the
        # links; posts that omit them leave them untouched. Enabling or
        # disabling is only allowed in the Both stock mode; a suspended
        # item stays pickable only while it is a current target.
        if not shelf_portions_enabled():
            raise ValidationError(
                "Trade-out portions need the Both stock mode — turn on "
                "items and shelf under Settings → POS → Stock."
            )
        portion_targets, item.portions_per_unit = _resolve_portion_targets(
            portion_item_ids or [],
            portion_qtys or [],
            current_item_ids=item.portion_targets.values_list(
                "item_id", flat=True
            ),
        )
        update_fields.append("portions_per_unit")
    if image is not None:
        item.image = image
        update_fields.append("image")
    elif clear_image and item.image:
        item.image = None
        update_fields.append("image")
    item.save(update_fields=update_fields)
    if portion_targets is not None:
        _write_portion_targets(item, portion_targets)
    return item


@transaction.atomic
def set_shelf_item_suspended(
    *, shop, shelf_item_id, suspended: bool
) -> ShelfItem:
    item = (
        ShelfItem.objects.select_for_update()
        .filter(pk=shelf_item_id, shop=shop, is_archived=False)
        .first()
    )
    if item is None:
        raise ValidationError("Shelf item not found for this shop.")
    if item.is_suspended == suspended:
        raise ValidationError(
            f"“{item.name}” is already "
            f"{'suspended' if suspended else 'on the shelf list'}."
        )
    item.is_suspended = suspended
    item.save(update_fields=["is_suspended", "updated_at"])
    return item


@transaction.atomic
def update_shelf_movement(
    *,
    movement,
    qty,
    price=None,
    note=None,
    supplier_name=None,
    supplier_phone=None,
    payment_status=None,
    amount_paid=None,
    reason=None,
    refund=None,
    refund_amount=None,
) -> ShelfStockMovement:
    """Correct a recorded shelf change — qty, price and the transaction meta.

    The qty delta rewrites the ledger: this row's and every later
    movement's ``balance_after`` shift together, and the shelf item's
    current quantity follows. Rejected when any resulting balance dips
    below 0. Trade outs that stocked portions into the store can't be
    re-derived, so their qty is locked.

    Every other kwarg is ``None``-gated: ``None`` leaves the recorded
    value untouched while a posted value (blank included) rewrites it.
    Which fields apply follows the row's type — supplier / payment /
    buying price only live on stock ins, reason / refund only on stock
    outs (an out leg keeps its person fields while its reason is
    trade out, exactly like ``record_shelf_movement``).
    """
    from items.services import _parse_price

    movement = (
        ShelfStockMovement.objects.select_for_update()
        .select_related("shelf_item")
        .get(pk=movement.pk)
    )
    item = ShelfItem.objects.select_for_update().get(
        pk=movement.shelf_item_id
    )
    amount = parse_shelf_qty(qty)
    removes = movement.movement_type == ShelfStockMovementType.OUT
    delta = (
        movement.quantity - amount if removes else amount - movement.quantity
    )

    if (
        delta
        and removes
        and movement.reason == StockOutReason.TRADE_OUT
        and item.portion_targets.exists()
    ):
        raise ValidationError(
            "Trade-out portions were already stocked into the store — "
            "that leg can't be re-derived, so this row's qty can't change."
        )

    new_balance = movement.balance_after + delta
    later = list(
        ShelfStockMovement.objects.select_for_update()
        .filter(shelf_item_id=item.pk)
        .filter(
            Q(created_at__gt=movement.created_at)
            | Q(created_at=movement.created_at, pk__gt=movement.pk)
        )
        .order_by("created_at", "pk")
    )
    if delta:
        lowest = min(
            [new_balance, item.quantity + delta]
            + [row.balance_after + delta for row in later]
        )
        if lowest < 0:
            raise ValidationError(
                f"That change would take “{item.name}” below 0 on the shelf."
            )
    is_in = movement.movement_type == ShelfStockMovementType.IN
    is_out = movement.movement_type == ShelfStockMovementType.OUT
    update_fields = ["quantity", "balance_after"]

    if is_out and reason is not None:
        reason_clean = str(reason).strip().lower()
        valid_reasons = {choice.value for choice in StockOutReason}
        if reason_clean and reason_clean not in valid_reasons:
            raise ValidationError("Choose a valid reason.")
        movement.reason = reason_clean[:16]
        update_fields.append("reason")

    # Person fields live on stock ins and trade-out legs only — switching
    # an out row to any other reason drops them like a fresh record would.
    keep_person = is_in or (
        is_out and movement.reason == StockOutReason.TRADE_OUT
    )
    if not keep_person and (
        movement.supplier_name or movement.supplier_phone
    ):
        movement.supplier_name = ""
        movement.supplier_phone = ""
        update_fields += ["supplier_name", "supplier_phone"]
    if keep_person:
        if supplier_name is not None:
            movement.supplier_name = str(supplier_name).strip().upper()[:160]
            update_fields.append("supplier_name")
        if supplier_phone is not None:
            movement.supplier_phone = str(supplier_phone).strip()[:40]
            update_fields.append("supplier_phone")

    if is_in:
        if payment_status is not None:
            status_clean = str(payment_status).strip().lower()[:16]
            valid_status = {choice.value for choice in StockPaymentStatus}
            if status_clean and status_clean not in valid_status:
                raise ValidationError(
                    "Choose a payment status (unpaid, paid, or partial)."
                )
            movement.payment_status = status_clean
            update_fields.append("payment_status")
        if price is not None:
            new_price = _parse_buying_price(price, item.name)
            if new_price is None and _shelf_requirement(
                "require_buying_price_on_in"
            ):
                raise ValidationError("Enter the unit buying price.")
            movement.buying_price = new_price
            update_fields.append("buying_price")
        # Amount paid follows the payment status: paid recomputes off the
        # unit price, partial takes the typed figure, unpaid/none is 0.
        if (
            payment_status is not None
            or price is not None
            or amount_paid is not None
            or movement.payment_status == StockPaymentStatus.PAID
        ):
            if movement.payment_status == StockPaymentStatus.PAID:
                unit = movement.buying_price or Decimal("0")
                movement.amount_paid = (unit * amount).quantize(
                    Decimal("0.01")
                )
            elif (
                movement.payment_status == StockPaymentStatus.PARTIAL
                and amount_paid is not None
            ):
                movement.amount_paid = (
                    _parse_price(amount_paid, "Amount paid")
                    if str(amount_paid or "").strip()
                    else Decimal("0")
                )
            elif movement.payment_status != StockPaymentStatus.PARTIAL:
                movement.amount_paid = Decimal("0")
            update_fields.append("amount_paid")
    elif is_out:
        if refund is not None:
            refund_clean = str(refund).strip().lower()
            if refund_clean not in ("", "yes", "no"):
                raise ValidationError(
                    "Choose whether a refund applies (yes or no)."
                )
            movement.refund = refund_clean[:8]
            update_fields.append("refund")
        if refund_amount is not None or refund is not None:
            if movement.refund == "yes":
                if refund_amount is not None:
                    movement.refund_amount = (
                        _parse_price(refund_amount, "Refund amount")
                        if str(refund_amount or "").strip()
                        else None
                    )
            else:
                movement.refund_amount = None
            update_fields.append("refund_amount")

    if note is not None:
        movement.note = str(note).strip()[:255]
        update_fields.append("note")

    movement.quantity = amount
    movement.balance_after = new_balance
    movement.save(update_fields=list(dict.fromkeys(update_fields)))
    if delta:
        for row in later:
            row.balance_after += delta
        ShelfStockMovement.objects.bulk_update(later, ["balance_after"])
        item.quantity += delta
        item.save(update_fields=["quantity", "updated_at"])
    return movement


def _shelf_requirement(name: str) -> bool:
    """Read a shelf-mode compulsory-field flag from CompanyStockSettings."""
    from shops.services import get_company_stock_settings

    return bool(
        getattr(get_company_stock_settings(), f"shelf_{name}", False)
    )


class ShelfActionResult(str):
    """Success message str plus the movements the action recorded (for receipts)."""

    def __new__(cls, message, movements=None, *, print_from="", print_to=""):
        obj = super().__new__(cls, message)
        obj.movements = [m for m in (movements or []) if m is not None]
        obj.print_from = print_from
        obj.print_to = print_to
        return obj


def apply_shelf_action(
    *, shop, actor, data, files=None, to_shop=None
) -> ShelfActionResult:
    """Run one shelf page action (register / in / out / transfer / archive); returns a success message."""
    action = (data.get("action") or "").strip()

    def _portion_kwargs():
        """Portion fields count as posted when any of the keys exists —
        repeated ``portion_item_id``/``portion_qty`` rows only appear once
        items are picked, while the picker's ``portion_links`` marker
        always posts so a cleared picker still retargets."""
        given = any(
            key in data
            for key in ("portion_item_id", "portion_qty", "portion_links")
        )
        if not given:
            return {}
        return {
            "portion_item_ids": _post_list(data, "portion_item_id"),
            "portion_qtys": _post_list(data, "portion_qty"),
        }

    if action == "register":
        item = register_shelf_item(
            shop=shop,
            actor=actor,
            name=data.get("name"),
            category=data.get("category"),
            unit=data.get("unit"),
            opening_qty=data.get("opening_qty"),
            low_stock_threshold=data.get("low_stock_threshold"),
            image=files.get("image") if files else None,
            **_portion_kwargs(),
        )
        return ShelfActionResult(f"“{item.name}” added to the shelf list.")
    if action == "in_new":
        if (
            _shelf_requirement("require_buying_price_on_in")
            and not str(data.get("price") or "").strip()
        ):
            raise ValidationError("Enter the unit buying price.")
        item, movement, registered = stock_in_shelf_item_by_name(
            shop=shop,
            actor=actor,
            name=data.get("name"),
            unit=data.get("unit"),
            qty=data.get("qty"),
            buying_price=_parse_buying_price(
                data.get("price"), data.get("name") or "item"
            ),
            note=data.get("note") or "",
        )
        qty_text = f"{movement.quantity.normalize():f}"
        if registered:
            return ShelfActionResult(
                f"“{item.name}” added to the shelf list — "
                f"{qty_text} stocked in.",
                [movement],
            )
        return ShelfActionResult(
            f"Added {qty_text} to “{item.name}”.", [movement]
        )
    if action == "out_new":
        item, movement = stock_out_shelf_item_by_name(
            shop=shop,
            actor=actor,
            name=data.get("name"),
            qty=data.get("qty"),
            note=data.get("note") or "",
        )
        return ShelfActionResult(
            f"Removed {movement.quantity.normalize():f} "
            f"from “{item.name}”.",
            [movement],
        )
    if action in (ShelfStockMovementType.IN, ShelfStockMovementType.OUT):
        if (
            action == ShelfStockMovementType.IN
            and _shelf_requirement("require_buying_price_on_in")
            and not str(data.get("price") or "").strip()
        ):
            raise ValidationError("Enter the unit buying price.")
        movement = record_shelf_movement(
            shop=shop,
            shelf_item_id=data.get("shelf_item_id"),
            mode=action,
            qty=data.get("qty"),
            actor=actor,
            note=data.get("note") or "",
            buying_price=(
                _parse_buying_price(
                    data.get("price"), data.get("shelf_item_id")
                )
                if action == ShelfStockMovementType.IN
                else None
            ),
        )
        is_in = action == ShelfStockMovementType.IN
        return ShelfActionResult(
            f"{'Added' if is_in else 'Removed'} {movement.quantity.normalize():f} "
            f"{'to' if is_in else 'from'} “{movement.shelf_item.name}”.",
            [movement],
        )
    if action == "transfer":
        if to_shop is None or to_shop.pk == shop.pk:
            raise ValidationError("Pick another shop to send the shelf stock to.")
        if (
            _shelf_requirement("require_note_on_request")
            and not str(data.get("note") or "").strip()
        ):
            raise ValidationError("Enter a transfer note.")
        item, _target, out_movement, _in_movement = transfer_shelf_item(
            from_shop=shop,
            to_shop=to_shop,
            shelf_item_id=data.get("shelf_item_id"),
            qty=data.get("qty"),
            actor=actor,
            note=data.get("note") or "",
        )
        return ShelfActionResult(
            f"Sent “{item.name}” to {to_shop.name}.",
            [out_movement],
            print_from=shop.name,
            print_to=to_shop.name,
        )
    if action == "archive":
        item = archive_shelf_item(shop=shop, shelf_item_id=data.get("shelf_item_id"))
        return ShelfActionResult(f"“{item.name}” removed from the shelf list.")
    if action == "edit":
        item = update_shelf_item(
            shop=shop,
            shelf_item_id=data.get("shelf_item_id"),
            name=data.get("name"),
            category=data.get("category"),
            unit=data.get("unit"),
            low_stock_threshold=data.get("low_stock_threshold"),
            image=files.get("image") if files else None,
            clear_image=(data.get("clear_image") or "").strip() in ("1", "on"),
            **_portion_kwargs(),
        )
        return ShelfActionResult(f"“{item.name}” updated.")
    if action == "suspend":
        item = set_shelf_item_suspended(
            shop=shop, shelf_item_id=data.get("shelf_item_id"), suspended=True
        )
        return ShelfActionResult(
            f"“{item.name}” suspended — find it under Suspended items."
        )
    if action == "unsuspend":
        item = set_shelf_item_suspended(
            shop=shop, shelf_item_id=data.get("shelf_item_id"), suspended=False
        )
        return ShelfActionResult(f"“{item.name}” is back on the shelf list.")
    raise ValidationError("Unknown shelf action.")


def apply_shelf_stock_lines(
    *, shop=None, actor, mode, lines, allowed_shop_ids=None, details=None
) -> dict:
    """Stock in/out many shelf lines in one post.

    Each ``line`` is either a table row (``shelf_item_id`` + qty/price/note)
    or the quick-add strip (``name`` + ``shop`` + unit/qty/price/note).
    ``shop`` may be None on an all-shops page — the row's shelf item (or the
    line's ``shop`` pick) then carries the target shop. ``allowed_shop_ids``
    bounds the scope when given. Per-line errors are collected and returned
    with a done count and total moved.
    """
    if mode not in (ShelfStockMovementType.IN, ShelfStockMovementType.OUT):
        raise ValidationError("Choose stock in or stock out.")
    extra = dict(details or {})
    done = 0
    total = Decimal("0")
    errors: list[str] = []
    movements = []
    price_required = (
        mode == ShelfStockMovementType.IN
        and _shelf_requirement("require_buying_price_on_in")
    )
    for line in lines:
        name = " ".join(str(line.get("name") or "").split())
        label = name or f"Item {line.get('shelf_item_id')}"
        try:
            if mode == ShelfStockMovementType.IN:
                if price_required and not str(line.get("price") or "").strip():
                    raise ValidationError("Enter the unit buying price.")
            if name:
                line_shop = line.get("shop") or shop
                if line_shop is None:
                    raise ValidationError("Pick the shop for this item.")
                if (
                    allowed_shop_ids is not None
                    and line_shop.pk not in allowed_shop_ids
                ):
                    raise ValidationError("That shop is not in your shelf scope.")
                if mode == ShelfStockMovementType.IN:
                    _item, movement, _registered = stock_in_shelf_item_by_name(
                        shop=line_shop,
                        actor=actor,
                        name=name,
                        unit=line.get("unit") or "",
                        qty=line.get("qty"),
                        buying_price=_parse_buying_price(
                            line.get("price"), label
                        ),
                        note=line.get("note") or "",
                        **extra,
                    )
                else:
                    _item, movement = stock_out_shelf_item_by_name(
                        shop=line_shop,
                        actor=actor,
                        name=name,
                        qty=line.get("qty"),
                        note=line.get("note") or "",
                        **extra,
                    )
            elif not str(line.get("shelf_item_id") or "").strip():
                raise ValidationError("Enter the shelf item name.")
            else:
                item = (
                    ShelfItem.objects.filter(
                        pk=line.get("shelf_item_id"), is_archived=False
                    )
                    .select_related("shop")
                    .first()
                )
                if item is None or (
                    shop is not None and item.shop_id != shop.pk
                ):
                    raise ValidationError("Shelf item not found for this shop.")
                if (
                    allowed_shop_ids is not None
                    and item.shop_id not in allowed_shop_ids
                ):
                    raise ValidationError(
                        "Shelf item is not in your shop scope."
                    )
                movement = record_shelf_movement(
                    shop=item.shop,
                    shelf_item_id=item.pk,
                    mode=mode,
                    qty=line.get("qty"),
                    actor=actor,
                    note=line.get("note") or "",
                    buying_price=(
                        _parse_buying_price(line.get("price"), label)
                        if mode == ShelfStockMovementType.IN
                        else None
                    ),
                    **extra,
                )
        except ValidationError as exc:
            for message in getattr(exc, "messages", [str(exc)]):
                errors.append(f"{label}: {message}")
        else:
            done += 1
            total += movement.quantity
            movements.append(movement)
    return {
        "done": done,
        "total": total,
        "errors": errors,
        "movements": movements,
    }
