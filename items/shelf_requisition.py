"""Shelf stock requisitions — pick shelf items, price the lines, print the doc.

A requisition is a printable request for goods: the manager ticks shelf
items (or types their own lines), enters a requested qty and unit
price per line (the unit label is optional, picked per line), and
generates a branded document. Nothing is stored —
the printed sheet is the record.
"""

from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError

from .shelf_stock_services import _qty_display, list_shelf_items

logger = logging.getLogger(__name__)

MAX_REQUISITION_LINES = 200


def _push_notify(kind: str, requisition) -> None:
    """Best-effort device push — a failed send never blocks a save."""
    try:
        from employees import web_push

        if kind == "pending":
            web_push.notify_requisition_pending(requisition)
        else:
            web_push.notify_requisition_submitted(requisition)
    except Exception:
        logger.exception(
            "Requisition %s push notification failed", requisition.pk
        )


def _money_display(value) -> str:
    from shops.services import _money_ksh

    return _money_ksh(Decimal(value or 0))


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


def _line_from_row(row) -> dict:
    """A requisition line seeded from a shelf item row."""
    return {
        "item_id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "shop_name": row["shop_name"],
        "unit": "",
        "on_hand_display": row["quantity_display"],
        "image_url": row["image_url"],
        "last_buying_price_display": row["last_buying_price_display"],
        "qty": None,
        "qty_input": "",
        "unit_price": None,
        "custom": False,
    }


def _option_from_row(row) -> dict:
    """Picker option the add-item search fills a line from."""
    return {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "unit": row["unit"],
        "shop_name": row["shop_name"],
        "on_hand_display": row["quantity_display"],
        "image_url": row["image_url"],
        "last_buying_price_display": row["last_buying_price_display"],
        "search_text": row["search_text"],
    }


def _item_rows(*, shops) -> list[dict]:
    """Picker rows for catalog items — the item-stock requisition options.

    One row per live ``Item``: on hand is the summed ``ShopStock``
    quantity across the scope shops, and the prefilled price is the
    item's last recorded store stock-in buying price.
    """
    from django.db.models import Sum

    from .models import Item, ShopStock, StoreStockMovement

    items = list(
        Item.objects.filter(is_suspended=False).order_by("category", "name")
    )
    if not items:
        return []
    totals = {
        row["item_id"]: row["qty"] or Decimal("0")
        for row in ShopStock.objects.filter(
            item__in=items, shop__in=list(shops)
        )
        .values("item_id")
        .annotate(qty=Sum("quantity"))
    }
    last_price = {}
    for item_id, price in (
        StoreStockMovement.objects.filter(
            item__in=items, buying_price__isnull=False
        )
        .order_by("item_id", "-created_at", "-id")
        .values_list("item_id", "buying_price")
    ):
        last_price.setdefault(item_id, price)
    rows = []
    for item in items:
        qty = totals.get(item.pk, Decimal("0"))
        price = last_price.get(item.pk)
        rows.append(
            {
                "id": item.pk,
                "name": item.name,
                "category": item.category,
                "shop_id": None,
                "shop_name": "",
                "unit": "",
                "quantity": qty,
                "quantity_display": _qty_display(qty),
                "image_url": item.public_image_url(),
                "last_buying_price_display": (
                    str(price) if price is not None else ""
                ),
                "search_text": f"{item.name} {item.category}".lower(),
            }
        )
    return rows


def shelf_option_for_item(item) -> dict:
    """Picker option for a freshly registered ShelfItem — same shape as
    ``_option_from_row`` so the editor can add it to a line straight
    away (no buying-price history yet)."""
    return {
        "id": item.pk,
        "name": item.name,
        "category": item.category or "",
        "unit": item.unit or "",
        "shop_name": item.shop.name if item.shop_id else "",
        "on_hand_display": _qty_display(item.quantity),
        "image_url": item.public_image_url(),
        "last_buying_price_display": "",
        "search_text": (
            f"{item.name} {item.category or ''} {item.unit or ''}".lower()
        ),
    }


def parse_checked_ids(raw) -> list[int]:
    """`?items=` csv → ordered, de-duplicated shelf item ids."""
    seen = set()
    ids = []
    for part in str(raw or "").split(","):
        part = part.strip()
        if not part.isdigit():
            continue
        pk = int(part)
        if pk in seen:
            continue
        seen.add(pk)
        ids.append(pk)
    return ids


def _requisition_context(
    *, shops, selected_shop=None, raw_items="", kind="shelf"
) -> dict:
    """Template context for the requisition editor.

    ``shops`` is the in-scope shops for the kind (shelf-mode shops for
    shelf requisitions, stock-tracking shops for item ones);
    ``selected_shop`` narrows it to one; ``raw_items`` is the `?items=`
    csv of pre-checked items — resolved against the live list so stale
    ids are ignored.
    """
    scope = [selected_shop] if selected_shop is not None else list(shops)
    if kind == "item":
        rows = _item_rows(shops=scope)
        onhand_label = "In stock"
    else:
        rows = list_shelf_items(shops=scope) if scope else []
        onhand_label = "On shelf"
    rows_by_id = {row["id"]: row for row in rows}
    lines = [
        _line_from_row(rows_by_id[pk])
        for pk in parse_checked_ids(raw_items)
        if pk in rows_by_id
    ]
    return {
        "req_lines": lines,
        "req_options": [_option_from_row(row) for row in rows],
        "req_show_shop": len(scope) > 1 and kind == "shelf",
        "req_scope_shops": scope,
        "req_selected_shop": selected_shop,
        "req_kind": kind,
        "req_onhand_label": onhand_label,
        "req_can_register": kind == "shelf",
    }


def shelf_requisition_context(*, shops, selected_shop=None, raw_items="") -> dict:
    """Shelf-stock requisition editor context (see ``_requisition_context``)."""
    return _requisition_context(
        shops=shops,
        selected_shop=selected_shop,
        raw_items=raw_items,
        kind="shelf",
    )


def item_requisition_context(*, shops, selected_shop=None, raw_items="") -> dict:
    """Item-stock requisition editor context (see ``_requisition_context``)."""
    return _requisition_context(
        shops=shops,
        selected_shop=selected_shop,
        raw_items=raw_items,
        kind="item",
    )


def parse_requisition_lines(data, shops, *, kind="shelf") -> list[dict]:
    """Validate posted requisition lines.

    Shelf-item lines re-resolve the item against the in-scope shops (name,
    shop and on-hand stay authoritative); the unit is taken from the post
    so it can differ from the shelf item's own unit on this document only.
    Item requisitions (``kind="item"``) re-resolve against the live
    catalog — name and the shops' summed on-hand stay authoritative.
    Lines with no item are custom lines — name typed by hand.
    """
    item_by_id = {}
    on_hand_by_id = {}
    if kind == "item":
        from django.db.models import Sum

        from .models import Item, ShopStock

        for item in Item.objects.filter(is_suspended=False):
            item_by_id[item.pk] = item
        for row in (
            ShopStock.objects.filter(
                item__in=item_by_id.keys(), shop__in=list(shops)
            )
            .values("item_id")
            .annotate(qty=Sum("quantity"))
        ):
            on_hand_by_id[row["item_id"]] = row["qty"] or Decimal("0")
    else:
        shop_ids = {shop.pk for shop in shops}
        if shop_ids:
            from .models import ShelfItem

            for item in ShelfItem.objects.filter(
                shop_id__in=shop_ids, is_archived=False
            ).select_related("shop"):
                item_by_id[item.pk] = item

    item_ids = _post_list(data, "line_item_id")
    names = _post_list(data, "line_name")
    units = _post_list(data, "line_unit")
    qtys = _post_list(data, "line_qty")
    prices = _post_list(data, "line_price")
    count = max(len(item_ids), len(names), len(units), len(qtys), len(prices))
    if count > MAX_REQUISITION_LINES:
        raise ValidationError(
            f"Too many lines — keep a requisition to {MAX_REQUISITION_LINES} items."
        )

    def _at(values, idx) -> str:
        return (values[idx] if idx < len(values) else "") or ""

    lines = []
    errors = []
    for idx in range(count):
        raw_item = _at(item_ids, idx).strip()
        name = _at(names, idx).strip()[:200]
        unit = _at(units, idx).strip()[:40]
        raw_qty = _at(qtys, idx).strip()
        raw_price = _at(prices, idx).strip()
        if not any((raw_item, name, raw_qty, raw_price)):
            continue

        item = None
        if raw_item.isdigit():
            item = item_by_id.get(int(raw_item))
            if item is None:
                errors.append(
                    "An item on this requisition is no longer "
                    "available — remove the line and pick it again."
                )
                continue
            name = item.name
        if not name:
            errors.append(f"Line {idx + 1}: enter the item name.")
            continue

        try:
            qty = Decimal(raw_qty)
        except (InvalidOperation, ValueError):
            qty = None
        if qty is None or qty <= 0:
            errors.append(f"{name}: enter a quantity above zero.")
            continue
        # Price is optional — a blank field saves the line unpriced.
        unit_price = None
        if raw_price:
            try:
                unit_price = Decimal(raw_price)
            except (InvalidOperation, ValueError):
                unit_price = None
            if unit_price is None or unit_price < 0:
                errors.append(
                    f"{name}: enter a valid unit price (0 or more), "
                    "or leave it blank."
                )
                continue

        line = {
            "item_id": item.pk if item is not None else None,
            "shop_id": (
                item.shop_id
                if item is not None and kind == "shelf"
                else None
            ),
            "name": name,
            "category": item.category if item is not None else "",
            "shop_name": (
                item.shop.name
                if item is not None and kind == "shelf"
                else ""
            ),
            "unit": unit,
            "on_hand_display": (
                _qty_display(
                    on_hand_by_id.get(item.pk, Decimal("0"))
                    if kind == "item"
                    else item.quantity
                )
                if item is not None
                else ""
            ),
            "qty": qty,
            "unit_price": unit_price,
            "total": (
                qty * unit_price if unit_price is not None else None
            ),
            "custom": item is None,
        }
        line["qty_display"] = _qty_display(qty)
        line["unit_price_display"] = (
            _money_display(unit_price) if unit_price is not None else "—"
        )
        line["total_display"] = (
            _money_display(line["total"]) if line["total"] is not None else "—"
        )
        lines.append(line)

    if errors:
        raise ValidationError(errors)
    if not lines:
        raise ValidationError("Add at least one item to the requisition.")
    return lines


def parse_requisition_date(data):
    """Posted ``req_date`` → ``date``; None when blank (keep as is)."""
    from datetime import date, datetime

    raw = ""
    if hasattr(data, "get"):
        raw = (data.get("req_date") or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        try:
            return datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            raise ValidationError(
                "Enter a valid requisition date, or leave it blank."
            )


def requisition_number(seq, *, kind="shelf") -> str:
    """Human doc number — REQ0042 for shelf, IREQ0007 for item requisitions."""
    from shops.services import DOC_NUMBER_PREFIX, format_simple_doc_number

    prefix_key = (
        "item_requisition" if kind == "item" else "shelf_requisition"
    )
    return format_simple_doc_number(DOC_NUMBER_PREFIX[prefix_key], seq)


def _write_lines(requisition, lines):
    """Replace a requisition's lines and recompute count / grand total."""
    from .models import RequisitionKind, ShelfRequisitionLine

    is_item_kind = requisition.kind == RequisitionKind.ITEM
    requisition.lines.all().delete()
    ShelfRequisitionLine.objects.bulk_create(
        [
            ShelfRequisitionLine(
                requisition=requisition,
                position=idx,
                shelf_item_id=(
                    None if is_item_kind else line["item_id"]
                ),
                item_id=line["item_id"] if is_item_kind else None,
                shop_id=line.get("shop_id"),
                shop_name=line["shop_name"],
                name=line["name"],
                category=line["category"],
                unit=line["unit"],
                on_hand_display=line["on_hand_display"],
                quantity=line["qty"],
                unit_price=line["unit_price"],
                total=line["total"],
                is_custom=line["custom"],
            )
            for idx, line in enumerate(lines, start=1)
        ]
    )
    requisition.item_count = len(lines)
    requisition.grand_total = sum(
        (line["total"] or 0 for line in lines), Decimal("0")
    )


def create_requisition(
    *,
    lines,
    shop=None,
    shop_label: str,
    note: str = "",
    requested_by=None,
    requested_by_label: str = "",
    status=None,
    kind="shelf",
):
    """Persist a requisition + its lines (pending draft or submitted)."""
    from .models import ShelfRequisition, ShelfRequisitionStatus

    requisition = ShelfRequisition.objects.create(
        kind=kind,
        shop=shop,
        shop_label=(shop_label or "").strip()[:200],
        note=(note or "").strip()[:255],
        status=status or ShelfRequisitionStatus.SUBMITTED,
        item_count=len(lines),
        grand_total=sum(
            (line["total"] or 0 for line in lines), Decimal("0")
        ),
        requested_by=requested_by,
        requested_by_label=(requested_by_label or "").strip()[:200],
    )
    requisition.number = requisition_number(requisition.pk, kind=kind)
    requisition.save(update_fields=["number"])
    _write_lines(requisition, lines)
    if requisition.status == ShelfRequisitionStatus.PENDING:
        _push_notify("pending", requisition)
    return requisition


def update_requisition_draft(requisition, *, lines, note: str = ""):
    """Rewrite a pending draft's lines — the shared link stays current."""
    from .models import ShelfRequisitionStatus

    if requisition.status != ShelfRequisitionStatus.PENDING:
        raise ValidationError(
            f"Requisition {requisition.number} is already "
            f"{requisition.get_status_display().lower()} — it can't be "
            "edited."
        )
    _write_lines(requisition, lines)
    requisition.note = (note or "").strip()[:255]
    requisition.save(
        update_fields=[
            "note",
            "item_count",
            "grand_total",
            "updated_at",
        ]
    )
    return requisition


def posted_pending_draft(data, *, profile, kind="shelf"):
    """`req_pk` → the raiser's own pending draft of that kind, or None."""
    from .models import ShelfRequisition, ShelfRequisitionStatus

    raw = ""
    if hasattr(data, "get"):
        raw = (data.get("req_pk") or "").strip()
    if not raw.isdigit():
        return None
    return ShelfRequisition.objects.filter(
        pk=int(raw),
        kind=kind,
        status=ShelfRequisitionStatus.PENDING,
        requested_by=profile,
    ).first()


def _employee_label(profile) -> str:
    name = profile.user.get_full_name() or profile.user.username
    return f"{profile.employee_id} — {name}"


def _requisition_approver_roles():
    """Roles whose staff IDs may approve a requisition — accounts,
    cashiers and managers (plus the super admin)."""
    from employees.models import EmployeeRole

    return frozenset(
        {
            EmployeeRole.COMPANY_ACCOUNTANT,
            EmployeeRole.SHOP_CASHIER,
            EmployeeRole.COMPANY_STORE_MANAGER,
            EmployeeRole.SHOP_STORE_MANAGER,
            EmployeeRole.COMPANY_MANAGER,
            EmployeeRole.SHOP_MANAGER,
            EmployeeRole.SUPER_ADMIN,
        }
    )


def profile_can_approve_requisition(profile) -> bool:
    """Approver-role check — accounts / cashiers / managers, whether held
    as the primary role or an extra role."""
    return (
        profile is not None
        and bool(
            set(profile.role_values()) & _requisition_approver_roles()
        )
    )


def profile_can_edit_requisition(profile) -> bool:
    """The roles that approve may also fix line details and prices."""
    return profile_can_approve_requisition(profile)


def resolve_requisition_approver(code, *, requested_by_id=None):
    """Approve-by-code: an accounts, cashier or manager staff ID other
    than the raiser's."""
    from employees.services import (
        invalid_staff_code_message,
        verify_active_employee_code,
    )

    approver = verify_active_employee_code(code)
    if approver is None:
        raise ValidationError(invalid_staff_code_message(code))
    if requested_by_id and approver.pk == requested_by_id:
        raise ValidationError(
            "The approver can't be the person who raised the "
            "requisition — ask another staff member for their ID."
        )
    if not (
        set(approver.role_values()) & _requisition_approver_roles()
    ):
        raise ValidationError(
            "Requisitions are approved by accounts, a cashier or a "
            "manager — that staff ID isn't one of them."
        )
    return approver


def submit_requisition(requisition, *, approver, lines=None, note=None):
    """Approve + submit: stamp the approver, flip pending → submitted."""
    from django.utils import timezone

    from .models import ShelfRequisitionStatus

    if requisition.status not in (
        ShelfRequisitionStatus.PENDING,
        ShelfRequisitionStatus.SUBMITTED,
    ):
        raise ValidationError(
            f"Requisition {requisition.number} is already "
            f"{requisition.get_status_display().lower()}."
        )
    update_fields = [
        "approved_by",
        "approved_by_label",
        "approved_at",
        "status",
        "updated_at",
    ]
    if lines is not None:
        _write_lines(requisition, lines)
        update_fields += ["item_count", "grand_total"]
    if note is not None:
        requisition.note = (note or "").strip()[:255]
        update_fields.append("note")
    requisition.approved_by = approver
    requisition.approved_by_label = _employee_label(approver)
    requisition.approved_at = timezone.now()
    requisition.status = ShelfRequisitionStatus.SUBMITTED
    requisition.save(update_fields=update_fields)
    _push_notify("submitted", requisition)
    return requisition


def _company_wide_requisition_roles():
    """Roles that receive every requisition — company store manager,
    accounts, and the admins who oversee all shops."""
    from employees.models import EmployeeRole

    return frozenset(
        {
            EmployeeRole.COMPANY_STORE_MANAGER,
            EmployeeRole.COMPANY_ACCOUNTANT,
            EmployeeRole.IT_SUPPORT,
            EmployeeRole.SUPER_ADMIN,
        }
    )


def _company_wide(profile) -> bool:
    if profile is None:
        return False
    return profile.role in _company_wide_requisition_roles()


def requisition_in_scope(requisition, shops, profile) -> bool:
    """Visible to its raiser, company-level roles, or anyone whose shop scope
    covers the requisition's shop / line shops."""
    if profile is None:
        return False
    if requisition.requested_by_id == profile.pk:
        return True
    if _company_wide(profile):
        return True
    scope = {shop.pk for shop in shops}
    if requisition.shop_id is not None and requisition.shop_id in scope:
        return True
    return requisition.lines.filter(shop_id__in=scope).exists()


def whatsapp_share_url(text: str) -> str:
    """wa.me share link — no recipient, WhatsApp's own picker opens."""
    from urllib.parse import quote

    return f"https://wa.me/?text={quote(text or '')}"


def requisition_share_text(document: dict, url: str = "") -> str:
    """Plain-text requisition for WhatsApp — mirrors the printed sheet."""
    lines = [
        f"{document['title']} {document['number']} — {document['company_name']}",
        (
            f"Shop: {document.get('shop_label') or '—'} · "
            f"Requested by: {document.get('requested_by') or '—'}"
        ),
        document.get("generated_display") or "",
        "",
    ]
    for row in document.get("rows") or []:
        unit = f" {row['unit']}" if row.get("unit") else ""
        lines.append(
            f"{row['no']}. {row['name']} — {row['qty_display']}{unit} "
            f"@ {row['unit_price_display']} = {row['total_display']}"
        )
    lines.append(f"Total: {document.get('grand_total_display') or '—'}")
    if document.get("status_label"):
        lines.append(f"Status: {document['status_label']}")
    if url:
        lines += ["", url]
    return "\n".join(lines)


def requisition_row_share_text(requisition, url: str = "") -> str:
    """Compact one-line summary for sharing from the requisitions list."""
    from .models import RequisitionKind

    is_item = requisition.kind == RequisitionKind.ITEM
    count = requisition.item_count
    text = (
        f"{'Item' if is_item else 'Shelf'} stock requisition "
        f"{requisition.number}\n"
        f"{requisition.shop_label or '—'} · "
        f"{requisition.requested_by_label or '—'} · "
        f"{count} item{'s' if count != 1 else ''} · "
        f"{_money_display(requisition.grand_total)} · "
        f"{requisition.get_status_display()}"
    )
    if url:
        text += f"\n{url}"
    return text


def list_requisitions(
    *, shops, profile, url_for, only_shop=None, kind=None
) -> list[dict]:
    """Rows for the Requisitions list, newest first.

    ``url_for`` returns each row's printable doc URL — the doc page owns
    the share / print / action links. ``kind`` narrows the inbox to one
    requisition kind (``"shelf"`` / ``"item"``); ``None`` lists both.
    """
    from django.db.models import Q

    from .models import ShelfRequisition

    qs = ShelfRequisition.objects.all()
    if kind is not None:
        qs = qs.filter(kind=kind)
    if only_shop is not None:
        qs = qs.filter(
            Q(shop_id=only_shop.pk) | Q(lines__shop_id=only_shop.pk)
        ).distinct()
    if not _company_wide(profile):
        scope = {shop.pk for shop in shops}
        qs = qs.filter(
            Q(requested_by_id=getattr(profile, "pk", 0) or 0)
            | Q(shop_id__in=scope)
            | Q(lines__shop_id__in=scope)
        ).distinct()
    rows = []
    for req in qs[:200]:
        rows.append(
            {
                "pk": req.pk,
                "number": req.number,
                "created_display": req.created_at.strftime(
                    "%d %b %Y · %H:%M"
                ),
                "requested_by": req.requested_by_label or "—",
                "shop_label": req.shop_label or "—",
                "item_count": req.item_count,
                "grand_total_display": _money_display(req.grand_total),
                "status": req.status,
                "status_label": req.get_status_display(),
                "mine": req.requested_by_id
                == getattr(profile, "pk", None),
                "doc_url": url_for(req),
            }
        )
    return rows


def _requisitions_in_scope_qs(shops, profile, *, kind=None):
    """Requisitions the profile may see — company-wide roles get all,
    shop-scoped roles get their shops' plus anything they raised."""
    from django.db.models import Q

    from .models import ShelfRequisition

    qs = ShelfRequisition.objects.all()
    if kind is not None:
        qs = qs.filter(kind=kind)
    if not _company_wide(profile):
        scope = {shop.pk for shop in shops}
        qs = qs.filter(
            Q(requested_by_id=getattr(profile, "pk", 0) or 0)
            | Q(shop_id__in=scope)
            | Q(lines__shop_id__in=scope)
        ).distinct()
    return qs


def pending_requisition_count(shops, profile, *, kind=None) -> int:
    """Submitted (unactioned) requisitions in scope — the sidebar badge."""
    from .models import ShelfRequisitionStatus

    return _requisitions_in_scope_qs(shops, profile, kind=kind).filter(
        status=ShelfRequisitionStatus.SUBMITTED
    ).count()


def approvable_requisition_count(shops, profile, *, kind=None) -> int:
    """Pending requisitions awaiting approval in scope — the store
    management badge for approvers."""
    from .models import ShelfRequisitionStatus

    return _requisitions_in_scope_qs(shops, profile, kind=kind).filter(
        status=ShelfRequisitionStatus.PENDING
    ).count()


REQUISITION_ACTIONS = ("issue", "cancel")


def apply_requisition_action(requisition, *, action, actor):
    """Mark a submitted requisition issued or cancelled. Returns a label."""
    from django.utils import timezone

    from .models import ShelfRequisitionStatus

    action = (action or "").strip().lower()
    if action not in REQUISITION_ACTIONS:
        raise ValidationError("Pick a valid action.")
    if requisition.status != ShelfRequisitionStatus.SUBMITTED:
        raise ValidationError(
            f"Requisition {requisition.number} is already "
            f"{requisition.get_status_display().lower()}."
        )
    requisition.status = (
        ShelfRequisitionStatus.ISSUED
        if action == "issue"
        else ShelfRequisitionStatus.CANCELLED
    )
    requisition.actioned_by = actor
    requisition.actioned_at = timezone.now()
    requisition.save(
        update_fields=["status", "actioned_by", "actioned_at", "updated_at"]
    )
    return (
        f"Requisition {requisition.number} marked issued."
        if action == "issue"
        else f"Requisition {requisition.number} cancelled."
    )


def approve_requisition(requisition, *, actor, code=""):
    """Approve a pending requisition from the printable doc page.

    A viewer other than the raiser approves as themselves when they hold
    an approver role (accounts / cashier / manager); anyone else —
    typically the raiser holding the doc open for the approver — keys in
    the approver's staff ID, the same rule the register modal applies.
    """
    code = (code or "").strip()
    if code:
        approver = resolve_requisition_approver(
            code, requested_by_id=requisition.requested_by_id
        )
    elif (
        actor is not None
        and profile_can_approve_requisition(actor)
        and requisition.requested_by_id != actor.pk
    ):
        approver = actor
    else:
        raise ValidationError(
            "Approval needs an accounts, cashier or manager staff ID "
            "other than the person who raised the requisition."
        )
    submit_requisition(requisition, approver=approver)
    return (
        f"Requisition {requisition.number} approved and submitted to the "
        "store managers and accounts."
    )


def update_requisition_lines(requisition, *, lines, note=None, req_date=None):
    """Rewrite a pending/submitted requisition's lines — approvers fix
    details and prices before the goods are issued. ``req_date`` re-dates
    the document (the time-of-day on ``created_at`` is kept)."""
    from django.utils import timezone

    from .models import ShelfRequisitionStatus

    if requisition.status not in (
        ShelfRequisitionStatus.PENDING,
        ShelfRequisitionStatus.SUBMITTED,
    ):
        raise ValidationError(
            f"Requisition {requisition.number} is already "
            f"{requisition.get_status_display().lower()} — it can't be "
            "edited."
        )
    _write_lines(requisition, lines)
    update_fields = ["item_count", "grand_total", "updated_at"]
    if note is not None:
        requisition.note = (note or "").strip()[:255]
        update_fields.append("note")
    if req_date is not None:
        current = timezone.localtime(requisition.created_at)
        requisition.created_at = current.replace(
            year=req_date.year,
            month=req_date.month,
            day=req_date.day,
        )
        update_fields.append("created_at")
    requisition.save(update_fields=update_fields)
    return requisition


def requisition_edit_context(requisition, *, shops) -> dict:
    """Editor context prefilled from a saved requisition — same shape as
    ``_requisition_context`` so the editor partial renders the stored
    lines for adjusting details and prices."""
    from django.utils import timezone

    from .models import RequisitionKind

    is_item = requisition.kind == RequisitionKind.ITEM
    shops = list(shops)
    if is_item:
        rows = _item_rows(shops=shops)
    else:
        rows = list_shelf_items(shops=shops) if shops else []
    related = "item" if is_item else "shelf_item"
    lines = []
    for line in requisition.lines.select_related(related):
        image_url = ""
        picked = getattr(line, related, None)
        item_id = line.item_id if is_item else line.shelf_item_id
        if picked is not None:
            image_url = picked.public_image_url()
        lines.append(
            {
                "item_id": item_id,
                "name": line.name,
                "category": line.category,
                "shop_name": line.shop_name,
                "unit": line.unit,
                "on_hand_display": line.on_hand_display,
                "image_url": image_url,
                "last_buying_price_display": (
                    str(line.unit_price)
                    if line.unit_price is not None
                    else ""
                ),
                "qty": line.quantity,
                "qty_input": _qty_display(line.quantity),
                "unit_price": line.unit_price,
                "custom": line.is_custom,
            }
        )
    return {
        "req_lines": lines,
        "req_options": [_option_from_row(row) for row in rows],
        "req_show_shop": not is_item,
        "req_scope_shops": shops,
        "req_selected_shop": requisition.shop,
        "req_kind": requisition.kind,
        "req_onhand_label": "In stock" if is_item else "On shelf",
        "req_can_register": not is_item,
        "req_note": requisition.note,
        "req_date": timezone.localtime(requisition.created_at).strftime(
            "%Y-%m-%d"
        ),
        "req_editing": True,
        "req_editing_number": requisition.number,
    }


def document_from_requisition(requisition, company) -> dict:
    """Printable document dict built from the persisted requisition."""
    lines = [
        {
            "name": line.name,
            "category": line.category,
            "shop_name": line.shop_name,
            "unit": line.unit,
            "on_hand_display": line.on_hand_display,
            "qty": line.quantity,
            "qty_display": _qty_display(line.quantity),
            "unit_price": line.unit_price,
            "unit_price_display": (
                _money_display(line.unit_price)
                if line.unit_price is not None
                else "—"
            ),
            "total": line.total,
            "total_display": (
                _money_display(line.total)
                if line.total is not None
                else "—"
            ),
        }
        for line in requisition.lines.all()
    ]
    document = build_requisition_document(
        company=company,
        lines=lines,
        requested_by=requisition.requested_by_label,
        shop_label=requisition.shop_label,
        note=requisition.note,
        generated_at=requisition.created_at,
        number=requisition.number,
        kind=requisition.kind,
    )
    document["status"] = requisition.status
    document["status_label"] = requisition.get_status_display()
    document["pk"] = requisition.pk
    if (
        requisition.approved_by_id is not None
        or requisition.actioned_by_id is not None
    ):
        overrides = {}
        if requisition.approved_by_id is not None:
            overrides["Checked / approved by"] = (
                requisition.approved_by_label
                or _employee_label(requisition.approved_by)
            )
            document["approved_display"] = requisition.approved_at.strftime(
                "%d %b %Y · %H:%M"
            )
        if requisition.actioned_by_id is not None:
            actor = requisition.actioned_by
            name = actor.user.get_full_name() or actor.user.username
            overrides["Issued by"] = f"{actor.employee_id} — {name}"
            document["actioned_display"] = requisition.actioned_at.strftime(
                "%d %b %Y · %H:%M"
            )
        document["signatures"] = tuple(
            (role, overrides.get(role, value))
            for role, value in document["signatures"]
        )
    return document


def build_requisition_document(
    *,
    company,
    lines,
    requested_by: str,
    shop_label: str,
    note: str = "",
    generated_at=None,
    number: str = "",
    kind: str = "shelf",
) -> dict:
    """Printable requisition document dict for the print template."""
    from django.utils import timezone

    is_item = kind == "item"
    generated_at = generated_at or timezone.localtime()
    company_name = (getattr(company, "name", None) or "").strip() or "MY-SHOP"
    logo_url = ""
    if getattr(company, "logo", None):
        try:
            logo_url = company.logo.url
        except Exception:
            logo_url = ""
    rows = [
        {"no": idx, **line} for idx, line in enumerate(lines, start=1)
    ]
    return {
        "title": (
            "Item stock requisition" if is_item else "Shelf stock requisition"
        ),
        "onhand_label": "In stock" if is_item else "On shelf",
        "number": number or requisition_number(0, kind=kind),
        "company_name": company_name,
        "company_phone": (getattr(company, "phone_number", None) or "").strip(),
        "company_email": (getattr(company, "email", None) or "").strip(),
        "company_location": (getattr(company, "location", None) or "").strip(),
        "logo_url": logo_url,
        "requested_by": (requested_by or "").strip(),
        "shop_label": shop_label,
        "note": (note or "").strip(),
        "generated_at": generated_at,
        "generated_display": generated_at.strftime("%d %b %Y · %H:%M"),
        "rows": rows,
        "show_shop": (
            len({row["shop_name"] for row in rows if row["shop_name"]}) > 1
        ),
        "grand_total": sum(
            (line["total"] or 0 for line in lines), Decimal("0")
        ),
        "grand_total_display": _money_display(
            sum((line["total"] or 0 for line in lines), Decimal("0"))
        ),
        "item_count": len(rows),
        "signatures": (
            ("Requested by", (requested_by or "").strip()),
            ("Checked / approved by", ""),
            ("Issued by", ""),
            ("Received by", ""),
        ),
    }


def requisition_pdf_filename(document: dict) -> str:
    number = (document.get("number") or "requisition").strip() or "requisition"
    return f"{number}.pdf"


def build_requisition_pdf(document: dict, company=None) -> bytes:
    """Branded A4 PDF mirroring the printable requisition sheet."""
    from io import BytesIO
    from pathlib import Path

    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        Image,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    from core.pdf_fonts import (
        MANROPE_PDF,
        MANROPE_PDF_BOLD,
        register_manrope_pdf_fonts,
    )

    register_manrope_pdf_fonts()

    accent = colors.HexColor("#0f766e")
    accent_deep = colors.HexColor("#115e59")
    amber = colors.HexColor("#b54708")
    red = colors.HexColor("#b42318")
    ink = colors.HexColor("#101828")
    muted = colors.HexColor("#475467")
    line_soft = colors.HexColor("#d0d5dd")
    head_fill = colors.HexColor("#f2f4f7")
    row_alt = colors.HexColor("#f9fafb")

    company_name = (
        (document.get("company_name") or "MY-SHOP").strip() or "MY-SHOP"
    )
    logo_path = ""
    if company is not None and getattr(company, "logo", None):
        try:
            logo_path = company.logo.path
        except Exception:
            logo_path = ""
    if logo_path and not Path(logo_path).is_file():
        logo_path = ""

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=13 * mm,
        bottomMargin=13 * mm,
        title=(
            f"{document.get('title') or 'Requisition'} "
            f"{document.get('number') or ''} — {company_name}"
        ),
        author=company_name,
    )

    base = getSampleStyleSheet()["Normal"]

    def _esc(value) -> str:
        return (
            str(value if value is not None else "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )

    def _style(name, **kw):
        kw.setdefault("parent", base)
        return ParagraphStyle(name, **kw)

    p_company = _style(
        "ReqCompany", fontName=MANROPE_PDF_BOLD, fontSize=13, leading=15,
        textColor=ink,
    )
    p_contacts = _style(
        "ReqContacts", fontName=MANROPE_PDF, fontSize=7, leading=9,
        textColor=muted,
    )
    p_kicker = _style(
        "ReqKicker", fontName=MANROPE_PDF_BOLD, fontSize=6, leading=7.5,
        textColor=accent, alignment=TA_RIGHT,
    )
    p_title = _style(
        "ReqTitle", fontName=MANROPE_PDF_BOLD, fontSize=11.5, leading=14,
        textColor=ink, alignment=TA_RIGHT,
    )
    p_number = _style(
        "ReqNumber", fontName=MANROPE_PDF_BOLD, fontSize=8.5, leading=10.5,
        textColor=ink, alignment=TA_RIGHT,
    )
    p_meta = _style(
        "ReqMeta", fontName=MANROPE_PDF, fontSize=7.5, leading=9.5,
        textColor=muted, alignment=TA_RIGHT,
    )
    p_cell = _style(
        "ReqCell", fontName=MANROPE_PDF, fontSize=7.2, leading=9,
        textColor=ink,
    )
    p_cell_c = _style("ReqCellC", parent=p_cell, alignment=TA_CENTER)
    p_cell_b = _style("ReqCellB", parent=p_cell, fontName=MANROPE_PDF_BOLD)
    p_cell_r = _style("ReqCellR", parent=p_cell_b, alignment=TA_RIGHT)
    p_head = _style(
        "ReqHead", fontName=MANROPE_PDF_BOLD, fontSize=6.2, leading=8,
        textColor=muted,
    )
    p_head_c = _style("ReqHeadC", parent=p_head, alignment=TA_CENTER)
    p_head_r = _style("ReqHeadR", parent=p_head, alignment=TA_RIGHT)
    p_sub = _style(
        "ReqSub", fontName=MANROPE_PDF, fontSize=6.2, leading=8,
        textColor=muted,
    )
    p_fact_label = _style(
        "ReqFactLabel", fontName=MANROPE_PDF_BOLD, fontSize=5.8, leading=7,
        textColor=muted,
    )
    p_fact_value = _style(
        "ReqFactValue", fontName=MANROPE_PDF_BOLD, fontSize=9, leading=11,
        textColor=ink,
    )
    p_note = _style(
        "ReqNote", fontName=MANROPE_PDF, fontSize=7.5, leading=10,
        textColor=ink,
    )
    p_sig_name = _style(
        "ReqSigName", fontName=MANROPE_PDF_BOLD, fontSize=7.2, leading=9,
        textColor=ink,
    )
    p_sig_role = _style(
        "ReqSigRole", fontName=MANROPE_PDF_BOLD, fontSize=6, leading=8,
        textColor=ink,
    )
    p_sig_hint = _style(
        "ReqSigHint", fontName=MANROPE_PDF, fontSize=5.8, leading=7.5,
        textColor=muted,
    )
    p_foot = _style(
        "ReqFoot", fontName=MANROPE_PDF, fontSize=6.2, leading=8,
        textColor=muted,
    )

    story = []

    # ── Header: brand left, doc meta right ──
    contacts = " · ".join(
        bit
        for bit in (
            document.get("company_location"),
            document.get("company_phone"),
            document.get("company_email"),
        )
        if bit
    )
    left_cell = [Paragraph(_esc(company_name), p_company)]
    if contacts:
        left_cell.append(Paragraph(_esc(contacts), p_contacts))
    if logo_path:
        try:
            logo = Image(
                logo_path, width=11 * mm, height=11 * mm,
                kind="proportional",
            )
            left_cell = Table(
                [[logo, left_cell]],
                colWidths=[14 * mm, None],
                style=TableStyle(
                    [
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 0),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                        ("TOPPADDING", (0, 0), (-1, -1), 0),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                    ]
                ),
            )
        except Exception:
            pass

    status_label = (document.get("status_label") or "").strip()
    status_color = {
        "pending": muted,
        "submitted": amber,
        "issued": accent_deep,
        "cancelled": red,
    }.get(document.get("status"), accent_deep)
    right_cell = [
        Paragraph("STOCK DOCUMENT", p_kicker),
        Paragraph(
            _esc(document.get("title") or "Shelf stock requisition"), p_title
        ),
        Paragraph(_esc(document.get("number") or ""), p_number),
    ]
    if status_label:
        right_cell.append(
            Paragraph(
                _esc(status_label.upper()),
                ParagraphStyle(
                    "ReqStatus", parent=p_head_r,
                    fontSize=6.8, textColor=status_color,
                ),
            )
        )
    right_cell.append(
        Paragraph(_esc(document.get("generated_display") or ""), p_meta)
    )

    head = Table(
        [[left_cell, right_cell]],
        colWidths=[doc.width * 0.55, doc.width * 0.45],
    )
    head.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEBELOW", (0, 0), (-1, -1), 1.2, ink),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(head)
    story.append(Spacer(1, 5 * mm))

    # ── Fact boxes ──
    facts = [
        ("SHOP / SECTION", document.get("shop_label") or "—"),
        ("REQUESTED BY", document.get("requested_by") or "—"),
        ("ITEMS", str(document.get("item_count") or 0)),
        ("TOTAL VALUE", document.get("grand_total_display") or "—"),
    ]
    fact_cells = [
        [Paragraph(_esc(label), p_fact_label),
         Paragraph(_esc(value), p_fact_value)]
        for label, value in facts
    ]
    fact_row = Table([fact_cells], colWidths=[doc.width / 4.0] * 4)
    fact_row.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), head_fill),
                ("BOX", (0, 0), (-1, -1), 0.6, line_soft),
                ("INNERGRID", (0, 0), (-1, -1), 0.6, line_soft),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(fact_row)
    story.append(Spacer(1, 4 * mm))

    # ── Lines grid ──
    show_shop = bool(document.get("show_shop"))
    onhand_label = document.get("onhand_label") or "On shelf"
    headers = ["#", "Item"]
    if show_shop:
        headers.append("Shop")
    headers += [onhand_label, "Qty req.", "Unit price", "Total"]
    numeric_idx = len(headers) - 4  # On-hand onward right-aligns

    head_paras = [
        Paragraph(
            _esc(h),
            p_head_c
            if idx == 0
            else (p_head_r if idx >= numeric_idx else p_head),
        )
        for idx, h in enumerate(headers)
    ]
    table_data = [head_paras]
    for row in document.get("rows") or []:
        item_cell = [Paragraph(_esc(row.get("name") or ""), p_cell_b)]
        if row.get("category"):
            item_cell.append(Paragraph(_esc(row["category"]), p_sub))
        cells = [
            Paragraph(_esc(row.get("no") or ""), p_cell_c),
            item_cell,
        ]
        if show_shop:
            cells.append(
                Paragraph(_esc(row.get("shop_name") or "—"), p_cell)
            )
        qty_label = str(row.get("qty_display") or "")
        if row.get("unit"):
            qty_label = f"{qty_label} {row['unit']}"
        cells += [
            Paragraph(_esc(row.get("on_hand_display") or "—"), p_cell_r),
            Paragraph(_esc(qty_label), p_cell_r),
            Paragraph(_esc(row.get("unit_price_display") or ""), p_cell_r),
            Paragraph(_esc(row.get("total_display") or ""), p_cell_r),
        ]
        table_data.append(cells)

    footer = [Paragraph("", p_cell), Paragraph("Grand total", p_cell_b)]
    if show_shop:
        footer.append(Paragraph("", p_cell))
    footer += [
        Paragraph("", p_cell_r),
        Paragraph("", p_cell_r),
        Paragraph("", p_cell_r),
        Paragraph(_esc(document.get("grand_total_display") or "—"), p_cell_r),
    ]
    table_data.append(footer)

    if show_shop:
        widths = [0.05, 0.30, 0.13, 0.12, 0.12, 0.14, 0.14]
    else:
        widths = [0.05, 0.42, 0.14, 0.12, 0.14, 0.13]
    grid = Table(
        table_data,
        colWidths=[doc.width * w for w in widths],
        repeatRows=1,
    )
    grid.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, ink),
                ("BACKGROUND", (0, 0), (-1, 0), head_fill),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("ROWBACKGROUNDS", (0, 1), (-1, -2),
                 [colors.white, row_alt]),
                ("BACKGROUND", (0, -1), (-1, -1), head_fill),
                ("LINEABOVE", (0, -1), (-1, -1), 1.0, ink),
            ]
        )
    )
    story.append(grid)

    if document.get("note"):
        story.append(Spacer(1, 3 * mm))
        note = Table(
            [[
                Paragraph(
                    f"<b>Note:</b> {_esc(document['note'])}", p_note
                )
            ]],
            colWidths=[doc.width],
        )
        note.setStyle(
            TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 0.6, line_soft),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 7),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ]
            )
        )
        story.append(note)

    # ── Signatures ──
    signatures = document.get("signatures") or []
    if signatures:
        story.append(Spacer(1, 8 * mm))
        sig_w = (doc.width - 9 * mm) / len(signatures)
        sig_cells = []
        for role, name in signatures:
            inner = Table(
                [
                    [Paragraph(_esc(name or ""), p_sig_name)],
                    [Paragraph(_esc(role or ""), p_sig_role)],
                    [Paragraph("Name / signature / date", p_sig_hint)],
                ],
                colWidths=[sig_w],
            )
            inner.setStyle(
                TableStyle(
                    [
                        ("LINEBELOW", (0, 0), (-1, 0), 0.8, ink),
                        ("TOPPADDING", (0, 0), (0, 0), 16),
                        ("BOTTOMPADDING", (0, 0), (0, 0), 2),
                        ("TOPPADDING", (0, 1), (-1, -1), 2),
                        ("LEFTPADDING", (0, 0), (-1, -1), 0),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ]
                )
            )
            sig_cells.append(inner)
        sig_table = Table(
            [sig_cells],
            colWidths=[sig_w + 3 * mm] * len(signatures),
        )
        sig_table.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 3 * mm),
                ]
            )
        )
        story.append(sig_table)

    # ── Footer ──
    story.append(Spacer(1, 5 * mm))
    foot = Table(
        [[
            Paragraph(
                _esc(
                    f"{company_name} — generated "
                    f"{document.get('generated_display') or ''}"
                ),
                p_foot,
            ),
            Paragraph(
                _esc(document.get("shop_label") or "Stock"),
                ParagraphStyle(
                    "ReqFootR", parent=p_foot, alignment=TA_RIGHT
                ),
            ),
        ]],
        colWidths=[doc.width * 0.6, doc.width * 0.4],
    )
    foot.setStyle(
        TableStyle(
            [
                ("LINEABOVE", (0, 0), (-1, -1), 0.5, line_soft),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(foot)

    doc.build(story)
    return buffer.getvalue()


def requisition_pdf_response(document: dict, company=None):
    """Attachment response streaming the requisition's A4 PDF."""
    from django.http import HttpResponse

    response = HttpResponse(
        build_requisition_pdf(document, company),
        content_type="application/pdf",
    )
    response["Content-Disposition"] = (
        f'attachment; filename="{requisition_pdf_filename(document)}"'
    )
    return response
