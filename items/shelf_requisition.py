"""Shelf stock requisitions — pick shelf items, price the lines, print the doc.

A requisition is a printable request for goods: the manager ticks shelf
items (or types their own lines), enters a requested qty, unit and unit
price per line, and generates a branded document. Nothing is stored —
the printed sheet is the record.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError

from .shelf_stock_services import _qty_display, list_shelf_items

MAX_REQUISITION_LINES = 200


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
        "unit": row["unit"],
        "on_hand_display": row["quantity_display"],
        "image_url": row["image_url"],
        "qty": None,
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
        "search_text": row["search_text"],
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


def shelf_requisition_context(*, shops, selected_shop=None, raw_items="") -> dict:
    """Template context for the requisition editor.

    ``shops`` is the shelf-mode scope; ``selected_shop`` narrows it to one
    shop; ``raw_items`` is the `?items=` csv of pre-checked shelf items —
    resolved against the live shelf list so stale ids are ignored.
    """
    scope = [selected_shop] if selected_shop is not None else list(shops)
    rows = list_shelf_items(shops=scope) if scope else []
    rows_by_id = {row["id"]: row for row in rows}
    lines = [
        _line_from_row(rows_by_id[pk])
        for pk in parse_checked_ids(raw_items)
        if pk in rows_by_id
    ]
    return {
        "req_lines": lines,
        "req_options": [_option_from_row(row) for row in rows],
        "req_show_shop": len(scope) > 1,
        "req_scope_shops": scope,
        "req_selected_shop": selected_shop,
    }


def parse_requisition_lines(data, shops) -> list[dict]:
    """Validate posted requisition lines.

    Shelf-item lines re-resolve the item against the in-scope shops (name,
    shop and on-hand stay authoritative); the unit is taken from the post
    so it can differ from the shelf item's own unit on this document only.
    Lines with no shelf item are custom lines — name typed by hand.
    """
    shop_ids = {shop.pk for shop in shops}
    shelf_by_id = {}
    if shop_ids:
        from .models import ShelfItem

        for item in ShelfItem.objects.filter(
            shop_id__in=shop_ids, is_archived=False
        ).select_related("shop"):
            shelf_by_id[item.pk] = item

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
            item = shelf_by_id.get(int(raw_item))
            if item is None:
                errors.append(
                    "A shelf item on this requisition is no longer "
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
        try:
            unit_price = Decimal(raw_price)
        except (InvalidOperation, ValueError):
            unit_price = None
        if unit_price is None or unit_price < 0:
            errors.append(f"{name}: enter a unit price (0 or more).")
            continue

        line = {
            "item_id": item.pk if item is not None else None,
            "shop_id": item.shop_id if item is not None else None,
            "name": name,
            "category": item.category if item is not None else "",
            "shop_name": item.shop.name if item is not None else "",
            "unit": unit,
            "on_hand_display": (
                _qty_display(item.quantity) if item is not None else ""
            ),
            "qty": qty,
            "unit_price": unit_price,
            "total": qty * unit_price,
            "custom": item is None,
        }
        line["qty_display"] = _qty_display(qty)
        line["unit_price_display"] = _money_display(unit_price)
        line["total_display"] = _money_display(line["total"])
        lines.append(line)

    if errors:
        raise ValidationError(errors)
    if not lines:
        raise ValidationError("Add at least one item to the requisition.")
    return lines


def requisition_number(seq) -> str:
    """Human doc number, e.g. REQ0042 — sequential like the other stock docs."""
    from shops.services import DOC_NUMBER_PREFIX, format_simple_doc_number

    return format_simple_doc_number(DOC_NUMBER_PREFIX["shelf_requisition"], seq)


def create_requisition(
    *,
    lines,
    shop=None,
    shop_label: str,
    note: str = "",
    requested_by=None,
    requested_by_label: str = "",
):
    """Persist a submitted requisition + its lines."""
    from .models import ShelfRequisition, ShelfRequisitionLine

    requisition = ShelfRequisition.objects.create(
        shop=shop,
        shop_label=(shop_label or "").strip()[:200],
        note=(note or "").strip()[:255],
        item_count=len(lines),
        grand_total=sum((line["total"] for line in lines), Decimal("0")),
        requested_by=requested_by,
        requested_by_label=(requested_by_label or "").strip()[:200],
    )
    requisition.number = requisition_number(requisition.pk)
    requisition.save(update_fields=["number"])
    ShelfRequisitionLine.objects.bulk_create(
        [
            ShelfRequisitionLine(
                requisition=requisition,
                position=idx,
                shelf_item_id=line["item_id"],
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


def list_requisitions(*, shops, profile, url_for, only_shop=None) -> list[dict]:
    """Rows for the Requisitions list, newest first."""
    from django.db.models import Q

    from .models import ShelfRequisition

    qs = ShelfRequisition.objects.all()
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
                "created_display": req.created_at.strftime("%d %b %Y · %H:%M"),
                "requested_by": req.requested_by_label or "—",
                "shop_label": req.shop_label or "—",
                "item_count": req.item_count,
                "grand_total_display": _money_display(req.grand_total),
                "status": req.status,
                "status_label": req.get_status_display(),
                "mine": req.requested_by_id == getattr(profile, "pk", None),
                "doc_url": url_for(req),
            }
        )
    return rows


def pending_requisition_count(shops, profile) -> int:
    """Submitted (unactioned) requisitions in scope — the sidebar badge."""
    from django.db.models import Q

    from .models import ShelfRequisition, ShelfRequisitionStatus

    qs = ShelfRequisition.objects.filter(
        status=ShelfRequisitionStatus.SUBMITTED
    )
    if not _company_wide(profile):
        scope = {shop.pk for shop in shops}
        qs = qs.filter(
            Q(requested_by_id=getattr(profile, "pk", 0) or 0)
            | Q(shop_id__in=scope)
            | Q(lines__shop_id__in=scope)
        ).distinct()
    return qs.count()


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
            "unit_price_display": _money_display(line.unit_price),
            "total": line.total,
            "total_display": _money_display(line.total),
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
    )
    document["status"] = requisition.status
    document["status_label"] = requisition.get_status_display()
    document["pk"] = requisition.pk
    if requisition.actioned_by_id is not None:
        actor = requisition.actioned_by
        name = actor.user.get_full_name() or actor.user.username
        label = f"{actor.employee_id} — {name}"
        document["signatures"] = tuple(
            (role, label if role == "Issued by" else value)
            for role, value in document["signatures"]
        )
        document["actioned_display"] = requisition.actioned_at.strftime(
            "%d %b %Y · %H:%M"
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
) -> dict:
    """Printable requisition document dict for the print template."""
    from django.utils import timezone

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
        "title": "Shelf stock requisition",
        "number": number or requisition_number(0),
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
        "grand_total": sum((line["total"] for line in lines), Decimal("0")),
        "grand_total_display": _money_display(
            sum((line["total"] for line in lines), Decimal("0"))
        ),
        "item_count": len(rows),
        "signatures": (
            ("Requested by", (requested_by or "").strip()),
            ("Checked / approved by", ""),
            ("Issued by", ""),
            ("Received by", ""),
        ),
    }
