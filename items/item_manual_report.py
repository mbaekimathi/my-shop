"""Daily manual item reports — the same editable day sheet the shelf
report runs, but for catalog items at a shop.

Each row is one item for one shop/day. The system prefills what it
knows — opening from the shop's stock trail (``ShopStock`` rewound over
the movement / sale / transfer / return buckets the item stock report
uses), the expected stock-in from the day's in movements, the system
close — and the manager's typed purchases / usage / total sales /
closing are stored on :class:`ItemManualReportEntry`.

Two sheets share those saved lines:

- **Purchases** — total = opening + purchases, variation =
  total − usage − closing.
- **Expected** — swaps the typed purchases for the recorded stock-in
  quantity, so typed and expected days can be compared.

Usage is hand-entered for now — linking it to items sold is coming.
"""

from __future__ import annotations

from decimal import Decimal
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Max, Q, Sum
from django.utils import timezone

from items.models import (
    Item,
    ItemManualReportApproval,
    ItemManualReportEntry,
    ShopStock,
    StockEntrySource,
    StockMovementLine,
    StockMovementType,
    StockOutReason,
)
from items.shelf_manual_report import (
    _money_display,
    _profile_label,
    _qty_display,
    _signed_display,
    build_manual_report_document,
    parse_report_decimal,
)

__all__ = [
    "build_manual_report_rows",
    "save_manual_report_rows",
    "move_manual_report_day",
    "list_saved_report_days",
    "approve_manual_report",
    "manual_report_approval_for",
    "parse_report_decimal",
]

# Non-purchase stock-in sources — a customer return or a trade-in adds
# stock back but is never bought stock (same bucketing as the item
# stock report's "in" split).
_NON_PURCHASE_SOURCES = (
    StockEntrySource.CUSTOMER_RETURN,
    StockEntrySource.TRADE_IN,
    StockEntrySource.TRADE_EXCHANGE,
)
_NON_PURCHASE_REASONS = (
    StockOutReason.TRADE_IN,
    StockOutReason.TRANSFER,
)


def _dec(value) -> Decimal:
    """``_qty_num`` output (int/float/Decimal) → Decimal for sheet math."""
    try:
        return Decimal(str(value if value is not None else 0))
    except Exception:
        return Decimal("0")


def _item_qty_at(shop, item_ids, *, at):
    """On-hand qty per item rewound to ``at``.

    Live ``ShopStock`` minus every leg after ``at`` — the same signed
    buckets the item stock report rewinds: stock in/out movements,
    receipt sales, fulfilled transfers in/out and customer returns.
    """
    from items.views import (
        _current_stock_by_item_shop,
        _movement_qty_by_item_shop,
        _receipt_sale_qty_by_item_shop,
        _return_qty_by_item_shop,
        _transfer_qty_by_item_shop,
    )

    totals = {pk: Decimal("0") for pk in item_ids}
    if not item_ids:
        return totals
    shop_ids = [shop.pk]
    current = _current_stock_by_item_shop(item_ids, shop_ids)
    for item_id in item_ids:
        totals[item_id] = _dec(current.get((item_id, shop.pk)))
    if at is None or at >= timezone.now():
        return totals

    far = timezone.now() + timedelta(days=3650)
    moves = _movement_qty_by_item_shop(item_ids, shop_ids, at, far)
    transfers = _transfer_qty_by_item_shop(item_ids, shop_ids, at, far)
    sales = _receipt_sale_qty_by_item_shop(item_ids, shop_ids, at, far)
    returns = _return_qty_by_item_shop(item_ids, shop_ids, at, far)
    for item_id in item_ids:
        key = (item_id, shop.pk)
        move = moves.get(key) or {"in": 0, "out": 0}
        transfer = transfers.get(key) or {"in": 0, "out": 0}
        delta = (
            _dec(move["in"])
            - _dec(move["out"])
            - _dec(sales.get(key))
            + _dec(transfer["in"])
            - _dec(transfer["out"])
            + _dec(returns.get(key))
        )
        totals[item_id] = totals.get(item_id, Decimal("0")) - delta
    return totals


def _expected_item_stock_in(*, shop, item_ids, day_start, day_end):
    """Stock the records say arrived that day — in movements only;
    returns, trades and transfer receipts are not purchases."""
    expected = {pk: Decimal("0") for pk in item_ids}
    for item_id, qty in (
        StockMovementLine.objects.filter(
            movement__shop=shop,
            movement__movement_type=StockMovementType.IN,
            item_id__in=item_ids,
            movement__created_at__gte=day_start,
            movement__created_at__lt=day_end,
        )
        .exclude(movement__entry_source__in=_NON_PURCHASE_SOURCES)
        .exclude(reason__in=_NON_PURCHASE_REASONS)
        .values_list("item_id", "quantity")
    ):
        expected[item_id] = expected.get(item_id, Decimal("0")) + qty
    return expected


def _sheet_items(shop, report_date):
    """Items listed on the shop's sheet — anything stocked there (a
    ``ShopStock`` row) or holding a saved line; a suspended item stays
    listed only while it already holds a saved line."""
    saved_ids = set(
        ItemManualReportEntry.objects.filter(
            shop=shop, report_date=report_date
        ).values_list("item_id", flat=True)
    )
    stocked_ids = set(
        ShopStock.objects.filter(shop=shop).values_list("item_id", flat=True)
    )
    items = list(
        Item.objects.filter(pk__in=(stocked_ids | saved_ids)).order_by(
            "category", "name"
        )
    )
    return [
        item
        for item in items
        if not item.is_suspended or item.pk in saved_ids
    ]


def build_manual_report_rows(*, shop, day_start, day_end, report_date):
    """Manual-report rows for one shop/day — both sheets share these."""
    saved = {
        entry.item_id: entry
        for entry in ItemManualReportEntry.objects.filter(
            shop=shop, report_date=report_date
        )
    }
    listed = _sheet_items(shop, report_date)
    item_ids = [item.pk for item in listed]

    starts = _item_qty_at(shop, item_ids, at=day_start)
    ends = _item_qty_at(shop, item_ids, at=day_end)
    expected_in = _expected_item_stock_in(
        shop=shop, item_ids=item_ids, day_start=day_start, day_end=day_end
    )

    # Days where the sheet line was actually typed into — usage, sales
    # and opening overrides are the purely hand-entered fields, so they
    # rank the items the manager fills in most often.
    input_days = {
        row["item_id"]: row["days"]
        for row in (
            ItemManualReportEntry.objects.filter(shop=shop)
            .filter(
                Q(usage__gt=0)
                | Q(total_sales__gt=0)
                | Q(opening__isnull=False)
            )
            .values("item_id")
            .annotate(days=Count("pk"))
        )
    }

    rows = []
    totals = {
        key: Decimal("0")
        for key in (
            "opening",
            "expected",
            "purchases",
            "total_purchases",
            "total_expected",
            "usage",
            "total_sales",
            "variation_purchases",
            "variation_expected",
            "closing",
        )
    }
    last_saved = None
    for item in listed:
        entry = saved.get(item.pk)
        system_opening = starts.get(item.pk, Decimal("0"))
        opening = (
            entry.opening
            if entry and entry.opening is not None
            else system_opening
        )
        system_close = ends.get(item.pk, Decimal("0"))
        expected_qty = expected_in.get(item.pk, Decimal("0"))
        purchases = entry.purchases if entry else expected_qty
        usage = entry.usage if entry else Decimal("0")
        sales = entry.total_sales if entry else Decimal("0")
        closing = (
            entry.closing
            if entry and entry.closing is not None
            else system_close
        )
        has_input = bool(
            entry
            and (
                entry.usage
                or entry.total_sales
                or entry.opening is not None
                or entry.purchases != expected_qty
                or Decimal(entry.closing or 0) != system_close
            )
        )
        total_purchases = opening + purchases
        total_expected = opening + expected_qty
        variation_purchases = total_purchases - usage - closing
        variation_expected = total_expected - usage - closing
        rows.append(
            {
                "id": item.pk,
                "name": item.name,
                "category": item.category,
                "unit": "",
                "is_suspended": item.is_suspended,
                "saved": entry is not None,
                "has_input": has_input,
                "input_days": input_days.get(item.pk, 0),
                "opening": opening,
                "opening_overridden": bool(
                    entry and entry.opening is not None
                ),
                "system_opening": system_opening,
                "expected": expected_qty,
                "purchases": purchases,
                "usage": usage,
                "total_sales": sales,
                "closing": closing,
                "system_close": system_close,
                "total_purchases": total_purchases,
                "total_expected": total_expected,
                "variation_purchases": variation_purchases,
                "variation_expected": variation_expected,
                "opening_display": _qty_display(opening),
                "system_opening_display": _qty_display(system_opening),
                "expected_display": _qty_display(expected_qty),
                "purchases_display": _qty_display(purchases),
                "usage_display": _qty_display(usage),
                "total_sales_display": _money_display(sales),
                "closing_display": _qty_display(closing),
                "system_close_display": _qty_display(system_close),
                "total_purchases_display": _qty_display(total_purchases),
                "total_expected_display": _qty_display(total_expected),
                "variation_purchases_display": _signed_display(
                    variation_purchases
                ),
                "variation_expected_display": _signed_display(
                    variation_expected
                ),
            }
        )
        totals["opening"] += opening
        totals["expected"] += expected_qty
        totals["purchases"] += purchases
        totals["total_purchases"] += total_purchases
        totals["total_expected"] += total_expected
        totals["usage"] += usage
        totals["total_sales"] += sales
        totals["variation_purchases"] += variation_purchases
        totals["variation_expected"] += variation_expected
        totals["closing"] += closing
        if entry is not None and (
            last_saved is None or entry.updated_at > last_saved
        ):
            last_saved = entry.updated_at

    # Order of input: lines filled in for this day first, then the items
    # most commonly input across past days — the rest keep the
    # category/name order the items were listed in.
    rows.sort(key=lambda row: (not row["has_input"], -row["input_days"]))

    return {
        "rows": rows,
        "row_count": len(rows),
        "saved_count": len(saved),
        "last_saved": last_saved,
        "totals": {
            "opening_display": _qty_display(totals["opening"]),
            "expected_display": _qty_display(totals["expected"]),
            "purchases_display": _qty_display(totals["purchases"]),
            "total_purchases_display": _qty_display(totals["total_purchases"]),
            "total_expected_display": _qty_display(totals["total_expected"]),
            "usage_display": _qty_display(totals["usage"]),
            "total_sales_display": _money_display(totals["total_sales"]),
            "variation_purchases_display": _signed_display(
                totals["variation_purchases"]
            ),
            "variation_expected_display": _signed_display(
                totals["variation_expected"]
            ),
            "closing_display": _qty_display(totals["closing"]),
        },
    }


def list_saved_report_days(*, shops, shop=None):
    """Days with a saved manual sheet — one row per shop·day, newest first."""
    qs = ItemManualReportEntry.objects.filter(shop__in=shops)
    if shop is not None:
        qs = qs.filter(shop=shop)
    shops_by_id = {s.pk: s for s in shops}
    days = []
    for row in (
        qs.values("shop_id", "report_date")
        .annotate(
            line_count=Count("pk"),
            last_saved=Max("updated_at"),
            sales_total=Sum("total_sales"),
        )
        .order_by("-report_date", "shop_id")
    ):
        days.append(
            {
                "shop": shops_by_id.get(row["shop_id"]),
                "report_date": row["report_date"],
                "line_count": row["line_count"],
                "last_saved": row["last_saved"],
                "sales_total": row["sales_total"] or Decimal("0"),
                "sales_total_display": _money_display(row["sales_total"]),
            }
        )
    return days


def save_manual_report_rows(*, shop, report_date, posted, actor):
    """Upsert the day's lines. ``posted`` maps item pk → field dict."""
    saved = 0
    with transaction.atomic():
        for item_id, fields in posted.items():
            defaults = {
                "shop": shop,
                "purchases": fields["purchases"],
                "usage": fields["usage"],
                "total_sales": fields["total_sales"],
                "closing": fields["closing"],
                "updated_by": actor,
            }
            # Opening is only posted once the column is unlocked — an
            # unposted key leaves a saved override untouched.
            if "opening" in fields:
                defaults["opening"] = fields["opening"]
            ItemManualReportEntry.objects.update_or_create(
                item_id=item_id,
                report_date=report_date,
                defaults=defaults,
            )
            saved += 1
    return saved


def move_manual_report_day(*, shop, report_date, new_date, actor):
    """Re-date a shop's saved manual-report day — every saved line and
    its approvals move to ``new_date``. Returns the moved line count,
    or ``0`` when nothing is saved for ``report_date``.

    Raises ``ValueError`` when the target day already has saved lines —
    entries are unique per item·day, so moving would collide.
    """
    if new_date == report_date:
        return 0
    entries = ItemManualReportEntry.objects.filter(
        shop=shop, report_date=report_date
    )
    if not entries.exists():
        return 0
    if ItemManualReportEntry.objects.filter(
        shop=shop, report_date=new_date
    ).exists():
        raise ValueError("target day already has a saved report")
    with transaction.atomic():
        moved = entries.update(
            report_date=new_date,
            updated_by=actor,
            updated_at=timezone.now(),
        )
        for approval in ItemManualReportApproval.objects.filter(
            shop=shop, report_date=report_date
        ):
            ItemManualReportApproval.objects.filter(
                shop=shop, report_date=new_date, sheet=approval.sheet
            ).delete()
            payload = dict(approval.payload or {})
            payload["period_label"] = f"{new_date:%d %b %Y}"
            approval.report_date = new_date
            approval.payload = payload
            approval.save(update_fields=["report_date", "payload"])
    return moved


def approve_manual_report(
    *, shop, report_date, sheet, report, requester, approver
):
    """Freeze the current sheet as the approved document for printing.

    One approval per shop·day·sheet — a new approval replaces the
    snapshot and the approver.
    """
    payload = build_manual_report_document(
        report=report, shop=shop, report_date=report_date, sheet=sheet
    )
    now = timezone.localtime(timezone.now())
    payload.update(
        {
            "requested_by": _profile_label(requester),
            "approved_by": _profile_label(approver),
            "approved_at": now.strftime("%d %b %Y · %H:%M"),
        }
    )
    approval, _ = ItemManualReportApproval.objects.update_or_create(
        shop=shop,
        report_date=report_date,
        sheet=sheet,
        defaults={
            "payload": payload,
            "requested_by": requester,
            "approved_by": approver,
        },
    )
    return approval


def manual_report_approval_for(*, shop, report_date, sheet):
    """The current approval for the shop·day·sheet, or None."""
    if shop is None:
        return None
    return (
        ItemManualReportApproval.objects.select_related(
            "approved_by__user", "requested_by__user"
        )
        .filter(shop=shop, report_date=report_date, sheet=sheet)
        .first()
    )
