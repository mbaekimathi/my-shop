"""Store till — open/close sessions and money/value tracking for store managers.

Two scopes share one model: ``shop=None`` is the central store till
(Company Store Manager), a shop row is that shop's store till (Shop Store
Manager). Like shop day sessions, a session's activity replays by time
window — the lower bound is the previous session's ``closed_at`` so work
stamped between close and the next open lands on the next session.

Money rules mirror the day till: paid stock-ins and stock-out refunds
carry no channel so they count against cash; drawings carry their own
per-channel split. Stock in/out and trade values are goods values
(qty x recorded price / unit cost), not till money.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import StoreTillDrawing, StoreTillSession

_TILL_CHANNEL_KEYS = ("cash", "mpesa", "card", "till")


def _scope_q(shop) -> Q:
    """Row filter for a till scope — a shop's till or the central till."""
    return Q(shop=shop) if shop is not None else Q(shop__isnull=True)


def store_till_scope_label(shop) -> str:
    return shop.name if shop is not None else "Central store"


def get_open_store_till(shop):
    return (
        StoreTillSession.objects.filter(
            _scope_q(shop), closed_at__isnull=True
        )
        .select_related("opened_by__user", "closed_by__user")
        .first()
    )


def get_last_closed_store_till(shop):
    return (
        StoreTillSession.objects.filter(
            _scope_q(shop), closed_at__isnull=False
        )
        .select_related("opened_by__user", "closed_by__user")
        .first()
    )


def list_store_till_sessions(shop, *, limit: int = 60):
    """Past sessions for the scope, newest first (open included)."""
    return list(
        StoreTillSession.objects.filter(_scope_q(shop))
        .select_related("opened_by__user", "closed_by__user")[
            : max(1, int(limit or 60))
        ]
    )


def store_till_activity_start(session):
    """Lower bound of a till session's activity window.

    Same till hand-over rule as day sessions: activity stamped after the
    previous session closed is allocated to the next session that opens.
    """
    start = getattr(session, "_activity_start", None)
    if start is not None:
        return start
    start = (
        StoreTillSession.objects.filter(
            _scope_q(session.shop),
            closed_at__isnull=False,
            closed_at__lte=session.opened_at,
        )
        .order_by("-closed_at")
        .values_list("closed_at", flat=True)
        .first()
    ) or session.opened_at
    session._activity_start = start
    return start


def _window_end(session):
    return session.closed_at or timezone.now()


def store_till_stale_open(session) -> bool:
    """Open till started on an earlier local date — "left open" state."""
    if session is None or session.closed_at is not None:
        return False
    return timezone.localtime(session.opened_at).date() < timezone.localdate()


def store_till_channels(shop=None) -> dict:
    """Till channels for open/close — the shop's (or company's) POS methods."""
    from .services import shop_day_balance_channels

    return shop_day_balance_channels(shop=shop)


def _verify_till_code(payload, *, permission: str, message: str):
    from employees.module_permissions import ensure_employee_may
    from employees.services import verify_active_employee_code

    login_code = (payload.get("login_code") or "").strip()
    authorising = verify_active_employee_code(login_code)
    if authorising is None:
        raise ValidationError("Enter a valid active staff 6-digit ID.")
    ensure_employee_may(authorising, "my-shop", permission, message=message)
    return authorising


@transaction.atomic
def open_store_till(*, shop, payload: dict):
    """Open a store till with counted opening balances + staff ID."""
    locked = (
        StoreTillSession.objects.select_for_update()
        .filter(_scope_q(shop), closed_at__isnull=True)
        .first()
    )
    if locked is not None:
        raise ValidationError("This store till is already open.")
    authorising = _verify_till_code(
        payload,
        permission="open_close",
        message="You do not have permission to open this store till.",
    )
    from .services import _parse_balance_fields

    last_closed = get_last_closed_store_till(shop)
    defaults = {}
    if last_closed is not None:
        defaults = {
            "cash": last_closed.closing_cash,
            "mpesa": last_closed.closing_mpesa,
            "card": last_closed.closing_card,
            "till": last_closed.closing_till,
        }
    balances = _parse_balance_fields(payload, shop=shop, defaults=defaults)
    session = StoreTillSession.objects.create(
        shop=shop,
        opening_cash=balances["cash"],
        opening_mpesa=balances["mpesa"],
        opening_card=balances["card"],
        opening_till=balances["till"],
        opened_by=authorising,
    )
    return {
        "session": session,
        "action": "open",
        "authorised_by": authorising.user.get_full_name()
        or authorising.user.username,
        "message": f"{store_till_scope_label(shop)} till opened.",
    }


@transaction.atomic
def close_store_till(*, shop, payload: dict):
    """Close the open store till with counted closing balances + staff ID."""
    session = (
        StoreTillSession.objects.select_for_update()
        .filter(_scope_q(shop), closed_at__isnull=True)
        .first()
    )
    if session is None:
        raise ValidationError("This store till is not open.")
    authorising = _verify_till_code(
        payload,
        permission="open_close",
        message="You do not have permission to close this store till.",
    )
    from .services import _parse_balance_fields

    summary = store_till_balance_summary(session)
    balances = _parse_balance_fields(
        payload,
        shop=shop,
        defaults={
            "cash": summary.get("expected_cash"),
            "mpesa": summary.get("expected_mpesa"),
            "card": summary.get("expected_card"),
            "till": summary.get("expected_till"),
        },
    )
    session.closing_cash = balances["cash"]
    session.closing_mpesa = balances["mpesa"]
    session.closing_card = balances["card"]
    session.closing_till = balances["till"]
    session.closed_by = authorising
    session.closed_at = timezone.now()
    session.save(
        update_fields=[
            "closing_cash",
            "closing_mpesa",
            "closing_card",
            "closing_till",
            "closed_by",
            "closed_at",
        ]
    )
    return {
        "session": session,
        "action": "close",
        "authorised_by": authorising.user.get_full_name()
        or authorising.user.username,
        "message": f"{store_till_scope_label(shop)} till closed.",
    }


@transaction.atomic
def register_store_till_drawing(*, shop, payload: dict):
    """Record a drawing against the open store till.

    Two distinct active employee 6-digit codes, same as owner drawings:
    ``login_code`` releases the money, ``drawer_login_code`` takes it.
    """
    from employees.services import verify_active_employee_code

    open_session = (
        StoreTillSession.objects.select_for_update()
        .filter(_scope_q(shop), closed_at__isnull=True)
        .first()
    )
    if open_session is None:
        raise ValidationError("Open the store till before recording a drawing.")

    login_code = (payload.get("login_code") or "").strip()
    drawer_login_code = (payload.get("drawer_login_code") or "").strip()
    authorising = verify_active_employee_code(login_code)
    if authorising is None:
        raise ValidationError("Enter a valid active employee code.")
    drawer = verify_active_employee_code(drawer_login_code)
    if drawer is None:
        raise ValidationError("Enter a valid active person drawing code.")
    if authorising.pk == drawer.pk:
        raise ValidationError(
            "Employee code and person drawing code must be different."
        )

    from employees.module_permissions import ensure_employee_may

    ensure_employee_may(
        authorising,
        "my-shop",
        "register_expense",
        message="You do not have permission to record drawings.",
    )

    from .services import _money

    channels = store_till_channels(shop)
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

    if min(cash_amount, mpesa_amount, card_amount, till_amount) < 0:
        raise ValidationError("Drawing amounts cannot be negative.")
    amount = cash_amount + mpesa_amount + card_amount + till_amount
    if amount <= 0:
        raise ValidationError("Enter the drawing amount.")

    note = (payload.get("note") or payload.get("name") or "").strip()[:255]
    drawing = StoreTillDrawing.objects.create(
        shop=shop,
        amount=amount,
        cash_amount=cash_amount,
        mpesa_amount=mpesa_amount,
        card_amount=card_amount,
        till_amount=till_amount,
        drawn_by=drawer,
        released_by=authorising,
        note=note,
    )
    drawer_name = (drawer.user.get_full_name() or drawer.user.username).strip()
    return {
        "drawing": drawing,
        "session": open_session,
        "message": f"Recorded drawing of {amount} for {drawer_name}.",
    }


def _employee_label(profile) -> str:
    if profile is None:
        return "—"
    user = getattr(profile, "user", None)
    if user is None:
        return "—"
    return (user.get_full_name() or user.username or "").strip() or "—"


def _qty_price(qty, price) -> Decimal:
    try:
        qty = Decimal(qty or 0)
    except (InvalidOperation, TypeError, ValueError):
        qty = Decimal("0")
    try:
        price = Decimal(price or 0)
    except (InvalidOperation, TypeError, ValueError):
        price = Decimal("0")
    return (qty * price).quantize(Decimal("0.01"))


def _store_unit_value(movement) -> Decimal:
    """Unit value of one central-store movement.

    Cost basis like the day report's ``unit_cost``: the movement's own
    buying price, else the item's latest buying price recorded at the
    time (``_last_buy`` annotation), else its list price.
    """
    if movement.buying_price is not None:
        return Decimal(movement.buying_price)
    last_buy = getattr(movement, "_last_buy", None)
    if last_buy is not None:
        return Decimal(last_buy)
    item = getattr(movement, "item", None)
    return item.resolve_list_price() if item is not None else Decimal("0")


def _store_line_value(movement) -> Decimal:
    return _qty_price(movement.quantity, _store_unit_value(movement))


def _central_stock_window(start, end) -> dict:
    """Central-store movements in the window → totals + display rows."""
    from django.db.models import OuterRef, Subquery

    from items.models import (
        StockOutReason,
        StoreStockMovement,
        StoreStockMovementType,
    )

    last_buy_subquery = StoreStockMovement.objects.filter(
        item=OuterRef("item_id"),
        buying_price__isnull=False,
        created_at__lte=OuterRef("created_at"),
    ).order_by("-created_at", "-id")
    movements = list(
        StoreStockMovement.objects.filter(
            created_at__gte=start, created_at__lt=end
        )
        .select_related("item", "created_by__user")
        .annotate(
            _last_buy=Subquery(last_buy_subquery.values("buying_price")[:1])
        )
        .order_by("created_at", "id")
    )
    in_rows, out_rows = [], []
    stock_in_value = Decimal("0")
    stock_out_value = Decimal("0")
    trade_out_value = Decimal("0")
    trade_in_value = Decimal("0")
    stock_bought = Decimal("0")
    stock_refunds = Decimal("0")
    partial_flagged = False

    for mv in movements:
        value = _store_line_value(mv)
        is_trade_out = mv.reason == StockOutReason.TRADE_OUT
        is_trade_in = mv.reason == StockOutReason.TRADE_IN
        is_transfer = mv.reason == StockOutReason.TRANSFER
        row = {
            "at": mv.created_at,
            "item": mv.item.name if mv.item_id else "—",
            "qty": mv.quantity,
            "unit_value": _store_unit_value(mv),
            "value": value,
            "reason": mv.reason,
            "reason_label": (
                mv.get_reason_display() if mv.reason else ""
            ),
            "note": mv.note or "",
            "supplier": mv.supplier_name or "",
            "person": mv.supplier_name or "",
            "payment_label": (
                mv.get_payment_status_display() if mv.payment_status else ""
            ),
            "refund_amount": mv.refund_amount,
            "source": mv.source or "",
            "source_label": "POS" if mv.source == "pos" else "",
            "is_trade": is_trade_out or is_trade_in,
            "is_transfer": is_transfer,
            "by": _employee_label(mv.created_by),
        }
        if mv.movement_type == StoreStockMovementType.IN:
            stock_in_value += value
            if is_trade_in:
                trade_in_value += value
            paid_status = (mv.payment_status or "").strip().lower()
            if paid_status in {"paid", "partial"}:
                # Store movements carry no amount_paid — a paid/partial
                # stock-in counts at its recorded line value.
                paid_value = _qty_price(
                    mv.quantity, mv.buying_price or 0
                )
                stock_bought += paid_value
                row["money_out"] = paid_value
                if paid_status == "partial":
                    partial_flagged = True
            in_rows.append(row)
        else:
            stock_out_value += value
            if is_trade_out:
                trade_out_value += value
            if (mv.refund or "") == "yes" and mv.refund_amount:
                refund = Decimal(mv.refund_amount)
                stock_refunds += refund
                row["money_in"] = refund
            out_rows.append(row)

    transfer_rows = [
        {
            "at": row["at"],
            "direction": direction,
            "item": row["item"],
            "qty": row["qty"],
            "value": row["value"],
            "detail": row["note"] or row["reason_label"] or "",
            "by": row["by"],
        }
        for direction, rows in (("in", in_rows), ("out", out_rows))
        for row in rows
        if row.get("is_transfer")
    ]

    return {
        "stock_in_value": stock_in_value,
        "stock_out_value": stock_out_value,
        "trade_out_value": trade_out_value,
        "trade_in_value": trade_in_value,
        "stock_bought": stock_bought,
        "stock_refunds": stock_refunds,
        "partial_paid_flagged": partial_flagged,
        "in_rows": in_rows,
        "out_rows": out_rows,
        "transfer_rows": transfer_rows,
    }


def _shop_stock_window(shop, start, end) -> dict:
    """Shop movements + shelf movements in the window → totals + rows."""
    from items.models import (
        ShelfStockMovement,
        ShelfStockMovementType,
        StockEntrySource,
        StockMovement,
        StockMovementType,
        StockOutReason,
    )

    movements = list(
        StockMovement.objects.filter(
            shop=shop,
            created_at__gte=start,
            created_at__lt=end,
            movement_type__in=(
                StockMovementType.IN,
                StockMovementType.OUT,
            ),
        )
        .prefetch_related("lines__item")
        .select_related("created_by__user")
        .order_by("created_at", "id")
    )
    # Transfers are REQUEST movements — the transfer itself, no in/out legs.
    # Both directions land here: shop=sender (sent) or requested_from_shop
    # (received into this shop).
    transfer_moves = list(
        StockMovement.objects.filter(
            Q(shop=shop) | Q(requested_from_shop=shop),
            movement_type=StockMovementType.REQUEST,
            created_at__gte=start,
            created_at__lt=end,
        )
        .prefetch_related("lines__item")
        .select_related("created_by__user", "shop", "requested_from_shop")
        .order_by("created_at", "id")
    )
    shelf_moves = list(
        ShelfStockMovement.objects.filter(
            shelf_item__shop=shop,
            created_at__gte=start,
            created_at__lt=end,
        )
        .select_related("shelf_item", "created_by__user")
        .order_by("created_at", "id")
    )

    in_rows, out_rows = [], []
    stock_in_value = Decimal("0")
    stock_out_value = Decimal("0")
    trade_out_value = Decimal("0")
    trade_in_value = Decimal("0")
    stock_bought = Decimal("0")
    stock_refunds = Decimal("0")

    for mv in movements:
        is_in = mv.movement_type == StockMovementType.IN
        source = (mv.entry_source or "").strip()
        paid = Decimal(mv.amount_paid or 0) if is_in else Decimal("0")
        if paid > 0:
            stock_bought += paid
        paid_shown = False
        for line in mv.lines.all():
            qty = Decimal(line.quantity or 0)
            unit = (
                Decimal(line.buying_price)
                if is_in and line.buying_price is not None
                else Decimal(line.unit_cost or 0)
            )
            if is_in and line.buying_price is None and unit <= 0:
                unit = Decimal(line.unit_cost or 0)
            value = _qty_price(qty, unit)
            is_trade_out = (
                line.reason == StockOutReason.TRADE_OUT
                or source == StockEntrySource.TRADE_OUT
            )
            is_trade_in = (
                line.reason == StockOutReason.TRADE_IN
                or source == StockEntrySource.TRADE_IN
            )
            is_transfer = line.reason == StockOutReason.TRANSFER
            row = {
                "at": mv.created_at,
                "item": line.item.name
                if line.item_id
                else (line.item_name or "—"),
                "qty": qty,
                "unit_value": unit,
                "value": value,
                "reason": line.reason,
                "reason_label": (
                    line.get_reason_display() if line.reason else ""
                ),
                "note": line.note or mv.notes or "",
                "supplier": line.supplier_name or "",
                "person": line.supplier_name or "",
                "payment_label": (
                    line.get_payment_status_display()
                    if line.payment_status
                    else (
                        mv.get_payment_status_display()
                        if mv.payment_status
                        else ""
                    )
                ),
                "refund_amount": line.refund_amount,
                "source": source,
                "source_label": dict(StockEntrySource.choices).get(source, ""),
                "is_trade": is_trade_out or is_trade_in,
                "is_transfer": is_transfer,
                "by": _employee_label(mv.created_by),
            }
            if is_in:
                stock_in_value += value
                if is_trade_in:
                    trade_in_value += value
                if paid > 0 and not paid_shown:
                    # amount_paid is movement-level — tag it once.
                    row["money_out"] = paid
                    paid_shown = True
                in_rows.append(row)
            else:
                stock_out_value += value
                if is_trade_out:
                    trade_out_value += value
                if (line.refund or "") == "yes" and line.refund_amount:
                    refund = Decimal(line.refund_amount)
                    stock_refunds += refund
                    row["money_in"] = refund
                out_rows.append(row)

    for mv in shelf_moves:
        qty = Decimal(mv.quantity or 0)
        unit = Decimal(mv.buying_price or 0)
        value = _qty_price(qty, unit)
        is_in = mv.movement_type in (
            ShelfStockMovementType.IN,
            ShelfStockMovementType.REGISTER,
        )
        is_trade_out = mv.reason == StockOutReason.TRADE_OUT
        is_trade_in = mv.reason == StockOutReason.TRADE_IN
        is_transfer = mv.reason == StockOutReason.TRANSFER
        paid = Decimal(mv.amount_paid or 0) if is_in else Decimal("0")
        row = {
            "at": mv.created_at,
            "item": mv.shelf_item.name if mv.shelf_item_id else "—",
            "qty": qty,
            "unit_value": unit,
            "value": value,
            "reason": mv.reason,
            "reason_label": mv.get_reason_display() if mv.reason else "",
            "note": mv.note or "",
            "supplier": mv.supplier_name or "",
            "person": mv.supplier_name or "",
            "payment_label": (
                mv.get_payment_status_display() if mv.payment_status else ""
            ),
            "refund_amount": mv.refund_amount,
            "source": "shelf",
            "source_label": "Shelf",
            "is_trade": is_trade_out or is_trade_in,
            "is_transfer": is_transfer,
            "by": _employee_label(mv.created_by),
        }
        if is_in:
            stock_in_value += value
            if is_trade_in:
                trade_in_value += value
            if paid > 0:
                stock_bought += paid
                row["money_out"] = paid
            in_rows.append(row)
        else:
            stock_out_value += value
            if is_trade_out:
                trade_out_value += value
            if (mv.refund or "") == "yes" and mv.refund_amount:
                refund = Decimal(mv.refund_amount)
                stock_refunds += refund
                row["money_in"] = refund
            out_rows.append(row)

    transfer_rows = []
    for mv in transfer_moves:
        outgoing = mv.shop_id == shop.pk
        other = mv.requested_from_shop if outgoing else mv.shop
        lines = list(mv.lines.all())
        qty = sum(
            (Decimal(line.quantity or 0) for line in lines), Decimal("0")
        )
        value = sum(
            (
                _qty_price(line.quantity, line.unit_cost or 0)
                for line in lines
            ),
            Decimal("0"),
        )
        items_label = ", ".join(
            (
                line.item.name if line.item_id else (line.item_name or "—")
            )
            + f" × {line.quantity}"
            for line in lines
        )
        status_label = (
            mv.get_request_status_display() if mv.request_status else ""
        )
        detail_parts = [getattr(other, "name", "") or "—"]
        if status_label:
            detail_parts.append(status_label)
        if mv.notes:
            detail_parts.append(mv.notes)
        transfer_rows.append(
            {
                "at": mv.created_at,
                "direction": "out" if outgoing else "in",
                "item": items_label or "—",
                "qty": qty,
                "value": value,
                "detail": " · ".join(detail_parts),
                "by": _employee_label(mv.created_by),
            }
        )
    # Shelf transfer legs live in the in/out rows (reason=transfer) — surface
    # them in the Transfers table too.
    for direction, rows in (("in", in_rows), ("out", out_rows)):
        for row in rows:
            if not row.get("is_transfer"):
                continue
            detail = row["note"] or row["reason_label"] or ""
            transfer_rows.append(
                {
                    "at": row["at"],
                    "direction": direction,
                    "item": row["item"],
                    "qty": row["qty"],
                    "value": row["value"],
                    "detail": detail,
                    "by": row["by"],
                }
            )
    transfer_rows.sort(key=lambda row: row["at"])

    in_rows.sort(key=lambda row: (row["at"], row["item"]))
    out_rows.sort(key=lambda row: (row["at"], row["item"]))
    return {
        "stock_in_value": stock_in_value,
        "stock_out_value": stock_out_value,
        "trade_out_value": trade_out_value,
        "trade_in_value": trade_in_value,
        "stock_bought": stock_bought,
        "stock_refunds": stock_refunds,
        "partial_paid_flagged": False,
        "in_rows": in_rows,
        "out_rows": out_rows,
        "transfer_rows": transfer_rows,
    }


def _scope_stock_window(shop, start, end) -> dict:
    if shop is None:
        return _central_stock_window(start, end)
    return _shop_stock_window(shop, start, end)


def store_till_report(session) -> dict:
    """Balance summary + line rows for one store till session.

    Expected till = opening + stock-out refunds − paid stock-ins −
    drawings, split per channel where the data carries one (drawings);
    stock money has no channel so it counts against cash — the same rule
    the shop day till applies to expenses and supplier payments.
    """
    if session is None:
        return {}
    start = store_till_activity_start(session)
    end = _window_end(session)
    stock = _scope_stock_window(session.shop, start, end)

    drawings = list(
        StoreTillDrawing.objects.filter(
            _scope_q(session.shop),
            created_at__gte=start,
            created_at__lt=end,
        )
        .select_related("drawn_by__user", "released_by__user")
        .order_by("created_at", "id")
    )
    drawings_by_channel = {key: Decimal("0") for key in _TILL_CHANNEL_KEYS}
    drawing_rows = []
    for row in drawings:
        parts = {
            "cash": Decimal(row.cash_amount or 0),
            "mpesa": Decimal(row.mpesa_amount or 0),
            "card": Decimal(row.card_amount or 0),
            "till": Decimal(row.till_amount or 0),
        }
        if not any(parts.values()):
            parts["cash"] = Decimal(row.amount or 0)
        for key, part in parts.items():
            drawings_by_channel[key] += part
        drawing_rows.append(
            {
                "at": row.created_at,
                "amount": Decimal(row.amount or 0),
                "cash": parts["cash"],
                "mpesa": parts["mpesa"],
                "card": parts["card"],
                "till": parts["till"],
                "drawer": _employee_label(row.drawn_by),
                "released_by": _employee_label(row.released_by),
                "note": row.note or "",
            }
        )
    drawings_paid = sum(drawings_by_channel.values(), Decimal("0"))

    opening = {
        key: Decimal(getattr(session, f"opening_{key}") or 0)
        for key in _TILL_CHANNEL_KEYS
    }
    stock_bought = stock["stock_bought"]
    stock_refunds = stock["stock_refunds"]
    expected = {
        "cash": (
            opening["cash"]
            + stock_refunds
            - stock_bought
            - drawings_by_channel["cash"]
        ),
        "mpesa": opening["mpesa"] - drawings_by_channel["mpesa"],
        "card": opening["card"] - drawings_by_channel["card"],
        "till": opening["till"] - drawings_by_channel["till"],
    }
    expected_total = sum(expected.values(), Decimal("0"))

    summary = {
        "window_start": start,
        "window_end": end,
        "opening_cash": opening["cash"],
        "opening_mpesa": opening["mpesa"],
        "opening_card": opening["card"],
        "opening_till": opening["till"],
        "opening_total": sum(opening.values(), Decimal("0")),
        "stock_in_value": stock["stock_in_value"],
        "stock_out_value": stock["stock_out_value"],
        "trade_out_value": stock["trade_out_value"],
        "trade_in_value": stock["trade_in_value"],
        "stock_bought": stock_bought,
        "stock_refunds": stock_refunds,
        "partial_paid_flagged": stock["partial_paid_flagged"],
        "drawings_paid": drawings_paid,
        "drawings_count": len(drawing_rows),
        "drawings_cash": drawings_by_channel["cash"],
        "drawings_mpesa": drawings_by_channel["mpesa"],
        "drawings_card": drawings_by_channel["card"],
        "drawings_till": drawings_by_channel["till"],
        "expected_cash": expected["cash"],
        "expected_mpesa": expected["mpesa"],
        "expected_card": expected["card"],
        "expected_till": expected["till"],
        "expected_total": expected_total,
    }
    if session.closed_at is not None:
        for key in _TILL_CHANNEL_KEYS:
            closing = getattr(session, f"closing_{key}")
            summary[f"closing_{key}"] = closing
            if closing is not None:
                summary[f"variance_{key}"] = Decimal(closing) - expected[key]
        closing_values = [
            getattr(session, f"closing_{key}") for key in _TILL_CHANNEL_KEYS
        ]
        if any(value is not None for value in closing_values):
            summary["closing_total"] = sum(
                (value for value in closing_values if value is not None),
                Decimal("0"),
            )
            summary["variance_total"] = (
                summary["closing_total"] - expected_total
            )

    from items.models import ShelfRequisition

    requisitions = ShelfRequisition.objects.filter(
        created_at__gte=start, created_at__lt=end
    )
    if session.shop is not None:
        requisitions = requisitions.filter(
            Q(shop=session.shop) | Q(shop__isnull=True)
        )
    requisition_rows = [
        {
            "at": req.created_at,
            "number": req.number or f"#{req.pk}",
            "shop_label": req.shop_label or "—",
            "status": req.status or "",
            "status_label": req.get_status_display(),
            "item_count": req.item_count,
            "grand_total": Decimal(req.grand_total or 0),
            "requested_by": req.requested_by_label or "—",
            "note": req.note or "",
        }
        for req in requisitions[:100]
    ]
    summary["transfers_count"] = len(stock["transfer_rows"])
    summary["requisitions_count"] = len(requisition_rows)

    return {
        "summary": summary,
        "stock_in_rows": stock["in_rows"],
        "stock_out_rows": stock["out_rows"],
        "trade_rows": sorted(
            (
                {**row, "direction": direction}
                for direction, rows in (
                    ("in", stock["in_rows"]),
                    ("out", stock["out_rows"]),
                )
                for row in rows
                if row["is_trade"]
            ),
            key=lambda row: row["at"],
        ),
        "transfer_rows": stock["transfer_rows"],
        "requisition_rows": requisition_rows,
        "drawing_rows": drawing_rows,
    }


def store_till_balance_summary(session) -> dict:
    """Money figures only — the summary half of :func:`store_till_report`."""
    return store_till_report(session).get("summary", {})
