"""Daily manual shelf reports — the store manager's editable day sheet.

Each row is one shelf item for one shop/day. The system prefills what it
knows — opening from the movement trail, the expected stock-in from the
day's in movements, the system close — and the manager's typed
purchases / usage / total sales / closing are stored on
:class:`ShelfManualReportEntry`.

Two sheets share those saved lines:

- **Purchases** — total = opening + purchases, variation =
  total − usage − closing.
- **Expected** — swaps the typed purchases for the recorded stock-in
  quantity, so typed and expected days can be compared.

Usage is hand-entered for now — linking it to items sold is coming.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Count, Max, Q, Sum
from django.utils import timezone

from items.models import (
    ShelfItem,
    ShelfManualReportApproval,
    ShelfManualReportEntry,
    ShelfStockMovement,
    ShelfStockMovementType,
    StockOutReason,
)

_TRANSFER_IN_NOTE = "received from "


def _qty_display(value) -> str:
    value = Decimal(value or 0)
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


def _money_display(value) -> str:
    return format(Decimal(value or 0).quantize(Decimal("0.01")), "f")


def parse_report_decimal(raw, *, allow_blank=False):
    """Typed sheet input → Decimal. Blank closing stays unset (None)."""
    value = (raw or "").strip()
    if not value:
        return None if allow_blank else Decimal("0")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("not a number") from exc
    if parsed < 0:
        raise ValueError("negative")
    return parsed


def _shelf_qty_at(item_ids, *, at):
    """On-shelf qty per item rewound to ``at`` (live qty minus later legs)."""
    totals = {pk: Decimal("0") for pk in item_ids}
    if not item_ids:
        return totals
    for item_id, qty in (
        ShelfItem.objects.filter(pk__in=item_ids)
        .values_list("id", "quantity")
    ):
        totals[item_id] = qty or Decimal("0")
    if at is None or at >= timezone.now():
        return totals
    for item_id, movement_type, qty in (
        ShelfStockMovement.objects.filter(
            shelf_item_id__in=item_ids, created_at__gte=at
        ).values_list("shelf_item_id", "movement_type", "quantity")
    ):
        signed = qty if movement_type != ShelfStockMovementType.OUT else -qty
        totals[item_id] = totals.get(item_id, Decimal("0")) - signed
    return totals


def _expected_stock_in(*, shop, item_ids, day_start, day_end):
    """Stock the records say arrived that day — ins + registers, no trades
    or transfer receipts (same bucketing as the shelf stock report)."""
    expected = {pk: Decimal("0") for pk in item_ids}
    for item_id, movement_type, reason, note, qty in (
        ShelfStockMovement.objects.filter(
            shelf_item__shop=shop,
            shelf_item_id__in=item_ids,
            created_at__gte=day_start,
            created_at__lt=day_end,
        ).values_list(
            "shelf_item_id", "movement_type", "reason", "note", "quantity"
        )
    ):
        if movement_type == ShelfStockMovementType.OUT:
            continue
        reason = (reason or "").strip().lower()
        note = (note or "").strip().lower()
        if movement_type == ShelfStockMovementType.IN and (
            reason in (StockOutReason.TRADE_IN, StockOutReason.TRANSFER)
            or note.startswith(_TRANSFER_IN_NOTE)
        ):
            continue
        expected[item_id] = expected.get(item_id, Decimal("0")) + qty
    return expected


def build_manual_report_rows(*, shop, day_start, day_end, report_date):
    """Manual-report rows for one shop/day — both sheets share these.

    Every live shelf item is listed so the sheet can be filled; a
    suspended item stays listed only while it already holds a saved
    line for the day.
    """
    saved = {
        entry.shelf_item_id: entry
        for entry in ShelfManualReportEntry.objects.filter(
            shop=shop, report_date=report_date
        )
    }
    items = list(
        ShelfItem.objects.filter(shop=shop, is_archived=False).order_by(
            "category", "name"
        )
    )
    listed = [
        item
        for item in items
        if not item.is_suspended or item.pk in saved
    ]
    item_ids = [item.pk for item in listed]

    starts = _shelf_qty_at(item_ids, at=day_start)
    ends = _shelf_qty_at(item_ids, at=day_end)
    expected_in = _expected_stock_in(
        shop=shop, item_ids=item_ids, day_start=day_start, day_end=day_end
    )

    # Days where the sheet line was actually typed into — usage, sales
    # and opening overrides are the purely hand-entered fields, so they
    # rank the items the manager fills in most often.
    input_days = {
        row["shelf_item_id"]: row["days"]
        for row in (
            ShelfManualReportEntry.objects.filter(shop=shop)
            .filter(
                Q(usage__gt=0)
                | Q(total_sales__gt=0)
                | Q(opening__isnull=False)
            )
            .values("shelf_item_id")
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
        # "Input" means the manager typed something — any non-zero
        # usage/sales, an opening override, or a purchases/closing figure
        # edited away from the prefilled system value. A line saved with
        # untouched prefills is not input and gets no tick.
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
                "unit": item.unit,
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


def _signed_display(value) -> str:
    value = Decimal(value or 0)
    if value > 0:
        return f"+{_qty_display(value)}"
    if value < 0:
        return f"−{_qty_display(-value)}"
    return "0"


def list_saved_report_days(*, shops, shop=None):
    """Days with a saved manual sheet — one row per shop·day, newest first."""
    qs = ShelfManualReportEntry.objects.filter(shop__in=shops)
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
    """Upsert the day's lines. ``posted`` maps shelf-item pk → field dict."""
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
            ShelfManualReportEntry.objects.update_or_create(
                shelf_item_id=item_id,
                report_date=report_date,
                defaults=defaults,
            )
            saved += 1
    return saved


def move_manual_report_day(*, shop, report_date, new_date, actor):
    """Re-date a shop's saved manual-report day — every saved line and
    its approvals move to ``new_date`` (the approval payload's
    ``period_label`` is rewritten to match). Returns the moved line
    count, or ``0`` when nothing is saved for ``report_date``.

    Raises ``ValueError`` when the target day already has saved lines —
    entries are unique per item·day, so moving would collide.
    """
    if new_date == report_date:
        return 0
    entries = ShelfManualReportEntry.objects.filter(
        shop=shop, report_date=report_date
    )
    if not entries.exists():
        return 0
    if ShelfManualReportEntry.objects.filter(
        shop=shop, report_date=new_date
    ).exists():
        raise ValueError("target day already has a saved report")
    with transaction.atomic():
        moved = entries.update(
            report_date=new_date,
            updated_by=actor,
            updated_at=timezone.now(),
        )
        for approval in ShelfManualReportApproval.objects.filter(
            shop=shop, report_date=report_date
        ):
            # Drop any orphaned approval already on the target day for
            # the same sheet, then re-date ours and relabel the payload.
            ShelfManualReportApproval.objects.filter(
                shop=shop, report_date=new_date, sheet=approval.sheet
            ).delete()
            payload = dict(approval.payload or {})
            payload["period_label"] = f"{new_date:%d %b %Y}"
            approval.report_date = new_date
            approval.payload = payload
            approval.save(update_fields=["report_date", "payload"])
    return moved


# ---------------------------------------------------------------------------
# Approvals — a second employee freezes the sheet before it can be printed
# or shared. The approved payload is what prints, never the live rows.
# ---------------------------------------------------------------------------


def _profile_label(profile) -> str:
    if profile is None:
        return ""
    name = profile.user.get_full_name() or profile.user.username
    return f"{profile.employee_id} — {name}"


def build_manual_report_document(*, report, shop, report_date, sheet):
    """Frozen print payload for a manual report — the table the approver
    signs off on (headers + display rows incl. the Total row, all strings).

    Only items with a saved line are listed — the approved report shows
    the day's affected items, not every shelf item.
    """
    expected = sheet == "expected"
    add_label = "Expected" if expected else "Purchases"
    headers = (
        ["Item", "Expected", "Opening", "Total", "Usage", "Sales",
         "Variation", "Closing"]
        if expected
        else ["Item", "Opening", "Purchases", "Total", "Usage", "Sales",
              "Variation", "Closing"]
    )

    def _row_cells(row):
        label = row["name"]
        unit = (row.get("unit") or "").strip()
        if unit:
            label = f"{label} · {unit}"
        if row.get("is_suspended"):
            label = f"{label} (suspended)"
        add_qty = (
            row["expected_display"] if expected else row["purchases_display"]
        )
        total = (
            row["total_expected_display"]
            if expected
            else row["total_purchases_display"]
        )
        variation = (
            row["variation_expected_display"]
            if expected
            else row["variation_purchases_display"]
        )
        pair = (
            [add_qty, row["opening_display"]]
            if expected
            else [row["opening_display"], add_qty]
        )
        return [
            label,
            *pair,
            total,
            row["usage_display"],
            row["total_sales_display"],
            variation,
            row["closing_display"],
        ]

    saved_rows = [
        row for row in report.get("rows") or [] if row.get("saved")
    ]
    rows = [_row_cells(row) for row in saved_rows]
    if rows:
        add_key = "expected" if expected else "purchases"
        total_key = "total_expected" if expected else "total_purchases"
        var_key = (
            "variation_expected" if expected else "variation_purchases"
        )
        sums = {
            key: sum((row[key] for row in saved_rows), Decimal("0"))
            for key in (
                "opening",
                add_key,
                total_key,
                "usage",
                "total_sales",
                var_key,
                "closing",
            )
        }
        totals_pair = (
            [_qty_display(sums[add_key]), _qty_display(sums["opening"])]
            if expected
            else [_qty_display(sums["opening"]), _qty_display(sums[add_key])]
        )
        rows.append(
            [
                "Total",
                *totals_pair,
                _qty_display(sums[total_key]),
                _qty_display(sums["usage"]),
                _money_display(sums["total_sales"]),
                _signed_display(sums[var_key]),
                _qty_display(sums["closing"]),
            ]
        )
    return {
        "sheet": sheet,
        "sheet_label": add_label,
        "shop_label": (getattr(shop, "name", "") or "").strip(),
        "period_label": f"{report_date:%d %b %Y}",
        "item_count": len(saved_rows),
        "headers": headers,
        "rows": rows,
    }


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
    approval, _ = ShelfManualReportApproval.objects.update_or_create(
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
        ShelfManualReportApproval.objects.select_related(
            "approved_by__user", "requested_by__user"
        )
        .filter(shop=shop, report_date=report_date, sheet=sheet)
        .first()
    )
