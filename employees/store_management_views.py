"""Store management workspace — requisitions, shelf stock in, and shelf
reports for the roles that approve and issue shelf requisitions
(accounts, cashiers, managers, store managers).

One role-scoped page (``/<role>/store-management/``) with ``?page=``
tabs:

- ``requisitions`` — the shared requisition inbox (approve / edit /
  issue through the doc page),
- ``requisition-doc`` — the standalone printable doc (same template the
  stock pages use) with approve / edit / issue / cancel actions,
- ``requisition-edit`` — line / price editor prefilled from the saved
  requisition,
- ``stock-in`` — record shelf stock in per shop,
- ``report`` — the per-item shelf stock report.
"""

from __future__ import annotations

from decimal import Decimal
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from employees.access import (
    active_employee_required,
    get_profile_for_request,
    role_from_url_segment,
    role_home_url_name,
    role_url_segment,
)
from employees.models import EmployeeRole
from employees.module_permissions import employee_may
from employees.store_stock_views import (
    _shelf_report_download,
    _stock_requirements,
    profile_can_view_shelf_stock,
    shelf_mode_shops,
)
from employees.workspace import sidebar_for_store_management
from items.models import ShelfStockMovementType
from items.shelf_stock_services import (
    SHELF_UNIT_CHOICES,
    list_shelf_items,
    record_shelf_movement,
)
from items.store_stock_services import (
    parse_store_stock_qty_lines,
    parse_supplier_payment_details,
)

STORE_MANAGEMENT_PAGES = (
    "requisitions",
    "requisition-doc",
    "requisition-edit",
    "stock-in",
    "report",
)


def _store_management_allowed(profile) -> bool:
    """Approver roles or anyone who may stock the shelf — not riders."""
    from items.shelf_requisition import profile_can_approve_requisition

    if profile is None or profile.role == EmployeeRole.RIDER:
        return False
    return profile_can_approve_requisition(profile) or profile_can_view_shelf_stock(
        profile
    )


def _meta_for(page) -> dict:
    if page == "stock-in":
        return {
            "title": "Store Management — Stock in",
            "headline": "Shelf stock in",
            "summary": (
                "Record shelf stock coming into a shop — buying price, "
                "supplier and payment like the store pages."
            ),
            "icon": "package-plus",
        }
    if page == "report":
        return {
            "title": "Store Management — Reports",
            "headline": "Shelf stock report",
            "summary": (
                "Opening, movement and closing shelf stock per item for "
                "the picked shop and period."
            ),
            "icon": "bar-chart-3",
        }
    return {
        "title": "Store Management — Requisitions",
        "headline": "Requisitions",
        "summary": (
            "Shelf and item stock requisitions — accounts, cashiers and "
            "managers approve or edit them, then the store issues the "
            "goods."
        ),
        "icon": "files",
    }


def _render_requisition_doc(request, profile, *, req, base, list_url, can_issue):
    """Printable doc page — same template as the stock pages."""
    from items.shelf_requisition import (
        document_from_requisition,
        profile_can_approve_requisition,
        profile_can_edit_requisition,
        requisition_pdf_filename,
        requisition_pdf_response,
        requisition_share_text,
        whatsapp_share_url,
    )
    from items.models import ShelfRequisitionStatus
    from shops.services import get_company_profile

    document = document_from_requisition(req, get_company_profile())
    doc_url = f"{base}?page=requisition-doc&req={req.pk}"
    if (request.GET.get("download") or "").strip():
        return requisition_pdf_response(document, get_company_profile())
    share_text = requisition_share_text(
        document, request.build_absolute_uri(doc_url)
    )
    document["share_text"] = share_text
    document["whatsapp_url"] = whatsapp_share_url(share_text)
    document["pdf_url"] = f"{doc_url}&download=1"
    document["pdf_filename"] = requisition_pdf_filename(document)
    editable = req.status in (
        ShelfRequisitionStatus.PENDING,
        ShelfRequisitionStatus.SUBMITTED,
    ) and (
        profile_can_edit_requisition(profile)
        or (
            req.requested_by_id == profile.pk
            and req.status == ShelfRequisitionStatus.PENDING
        )
    )
    return render(
        request,
        "items/shelf_requisition_print.html",
        {
            "document": document,
            "company_name": document["company_name"],
            "back_url": list_url,
            "can_approve": True,
            "can_issue": can_issue,
            "can_edit": editable,
            "edit_url": (
                f"{base}?page=requisition-edit&req={req.pk}"
                if editable
                else ""
            ),
            "approve_self": (
                profile_can_approve_requisition(profile)
                and req.requested_by_id != getattr(profile, "pk", None)
            ),
            "action_url": doc_url,
        },
    )


@active_employee_required
@require_http_methods(["GET", "POST"])
def role_store_management(request, role_segment):
    """Shared store management page for the approver / issuer roles."""
    import json

    from items.models import ShelfRequisition, ShelfRequisitionStatus
    from items.services import actionable_shops_for_profile
    from items.shelf_requisition import (
        apply_requisition_action,
        approve_requisition,
        list_requisitions,
        parse_requisition_date,
        parse_requisition_lines,
        profile_can_edit_requisition,
        requisition_edit_context,
        requisition_in_scope,
        update_requisition_lines,
    )

    profile = get_profile_for_request(request)
    role = role_from_url_segment(role_segment)
    if role is None:
        raise Http404("Role portal not found.")
    expected = role_url_segment(profile.role)
    if role_segment != expected:
        return redirect(
            "employees:role_store_management", role_segment=expected
        )
    if not _store_management_allowed(profile):
        messages.error(
            request,
            "Store management is for store, accounts and cashier staff.",
        )
        return redirect(role_home_url_name(profile.role))

    can_edit = profile_can_edit_requisition(profile)
    can_issue_shelf = employee_may(profile, "my-shop", "shelf_stock")
    can_issue_item = employee_may(profile, "stock-management", "in")
    can_issue = can_issue_shelf  # stock-in page gate (shelf stock)

    def _can_issue_req(req):
        """Issue gate is kind-aware — shelf requisitions on the shelf
        perm, item requisitions on the stock-management in/out perm."""
        return (
            can_issue_shelf
            if req.kind == "shelf"
            else can_issue_item
        )

    page = (
        request.POST.get("page") or request.GET.get("page") or "requisitions"
    ).strip().lower()
    if page not in STORE_MANAGEMENT_PAGES:
        page = "requisitions"

    from items.views import _shop_stock_tracking_enabled

    actionable = actionable_shops_for_profile(profile)
    shelf_ids = {shop.pk for shop in shelf_mode_shops()}
    shops = [shop for shop in actionable if shop.pk in shelf_ids]
    # Scope for the shared requisition inbox covers both kinds — shelf
    # shops plus every shop tracking catalog stock.
    scope_shops = [
        shop
        for shop in actionable
        if shop.pk in shelf_ids or _shop_stock_tracking_enabled(shop)
    ]
    item_shops = [
        shop for shop in actionable if _shop_stock_tracking_enabled(shop)
    ]
    wanted = (request.POST.get("shop") or request.GET.get("shop") or "").strip()
    shop = next((row for row in shops if str(row.pk) == wanted), None)
    if shop is None and shops:
        shop = shops[0]

    base = request.path

    def _page_url(key, **params):
        pairs = [("page", key)]
        pairs.extend((k, v) for k, v in params.items() if v not in ("", None))
        return f"{base}?{urlencode(pairs)}"

    list_url = _page_url("requisitions")

    def _doc_url(req):
        return _page_url("requisition-doc", req=req.pk)

    # ── Requisition doc: approve / issue / cancel actions ──
    if page == "requisition-doc":
        raw_req = (
            request.POST.get("req") or request.GET.get("req") or ""
        ).strip()
        req = (
            ShelfRequisition.objects.filter(pk=int(raw_req)).first()
            if raw_req.isdigit()
            else None
        )
        if req is None or not requisition_in_scope(
            req, scope_shops, profile
        ):
            messages.error(request, "That requisition was not found.")
            return redirect(list_url)
        if request.method == "POST":
            action = (request.POST.get("req_action") or "").strip().lower()
            allowed = action == "approve" or (
                action in ("issue", "cancel") and _can_issue_req(req)
            )
            if not allowed:
                messages.error(
                    request,
                    "You do not have permission to action requisitions.",
                )
                return redirect(_doc_url(req))
            try:
                if action == "approve":
                    messages.success(
                        request,
                        approve_requisition(
                            req,
                            actor=profile,
                            code=(
                                request.POST.get("req_approver_code") or ""
                            ),
                        ),
                    )
                else:
                    messages.success(
                        request,
                        apply_requisition_action(
                            req,
                            action=request.POST.get("req_action"),
                            actor=profile,
                        ),
                    )
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
            return redirect(_doc_url(req))
        return _render_requisition_doc(
            request,
            profile,
            req=req,
            base=base,
            list_url=list_url,
            can_issue=_can_issue_req(req),
        )

    # ── Requisition edit: fix line details / prices before issue ──
    if page == "requisition-edit":
        raw_req = (
            request.POST.get("req") or request.GET.get("req") or ""
        ).strip()
        req = (
            ShelfRequisition.objects.filter(pk=int(raw_req)).first()
            if raw_req.isdigit()
            else None
        )
        if req is None or not requisition_in_scope(
            req, scope_shops, profile
        ):
            messages.error(request, "That requisition was not found.")
            return redirect(list_url)
        req_shops = shops if req.kind == "shelf" else item_shops
        doc_url = _doc_url(req)
        editable_status = req.status in (
            ShelfRequisitionStatus.PENDING,
            ShelfRequisitionStatus.SUBMITTED,
        )
        if not editable_status:
            messages.error(
                request,
                f"Requisition {req.number} is already "
                f"{req.get_status_display().lower()} — it can't be "
                "edited.",
            )
            return redirect(doc_url)
        if not (
            can_edit
            or (
                req.requested_by_id == profile.pk
                and req.status == ShelfRequisitionStatus.PENDING
            )
        ):
            messages.error(
                request,
                "Only accounts, a cashier or a manager can edit "
                "requisitions.",
            )
            return redirect(doc_url)
        if request.method == "POST":
            try:
                lines = parse_requisition_lines(
                    request.POST, req_shops, kind=req.kind
                )
                update_requisition_lines(
                    req,
                    lines=lines,
                    note=request.POST.get("req_note") or "",
                    req_date=parse_requisition_date(request.POST),
                )
                messages.success(
                    request, f"Requisition {req.number} updated."
                )
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
            return redirect(doc_url)
        req_ctx = requisition_edit_context(req, shops=req_shops)
        req_ctx.update(
            {
                "req_options_json": json.dumps(req_ctx["req_options"]),
                "req_back_url": doc_url,
            }
        )
        return render(
            request,
            "employees/store_management.html",
            {
                "profile": profile,
                "meta": {
                    "title": f"Edit requisition {req.number}",
                    "headline": f"Edit requisition {req.number}",
                    "summary": (
                        "Fix the line details and prices, then save — "
                        "the goods are issued only after approval."
                    ),
                    "icon": "files",
                },
                "page_sidebar": sidebar_for_store_management(
                    role, profile=profile, active="requisitions"
                ),
                "mgmt_page": "requisition-edit",
                "mgmt_tabs": _mgmt_tabs(base, "requisition-edit"),
                "requisition": req,
                "shelf_unit_choices": SHELF_UNIT_CHOICES,
                **req_ctx,
            },
        )

    # ── Stock in: record shelf stock coming into a shop ──
    if page == "stock-in":
        if not can_issue:
            messages.error(
                request,
                "You do not have permission to record shelf stock.",
            )
            return redirect(list_url)
        if shop is None:
            messages.info(
                request,
                "No shop in your scope runs Shelf mode — turn Shelf or "
                "Both on under Settings → POS → Stock first.",
            )
            return redirect(list_url)
        if request.method == "POST":
            stock_req = _stock_requirements()
            try:
                lines = parse_store_stock_qty_lines(
                    request.POST,
                    require_price=getattr(
                        stock_req,
                        "shelf_require_buying_price_on_in",
                        False,
                    ),
                )
                details = parse_supplier_payment_details(
                    request.POST,
                    stock_req=stock_req,
                    field_prefix="shelf_",
                )
                note = (request.POST.get("note") or "").strip()[:255]
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
                return redirect(_page_url("stock-in", shop=shop.pk))
            done = 0
            total = Decimal("0")
            for shelf_item_id, qty, buying_price in lines:
                try:
                    movement = record_shelf_movement(
                        shop=shop,
                        shelf_item_id=shelf_item_id,
                        mode=ShelfStockMovementType.IN,
                        qty=qty,
                        actor=profile,
                        note=note,
                        buying_price=buying_price,
                        **details,
                    )
                except ValidationError as exc:
                    for message in exc.messages:
                        messages.error(request, message)
                else:
                    done += 1
                    total += movement.quantity
            if done:
                messages.success(
                    request,
                    f"Recorded {done} shelf stock in line"
                    f"{'' if done == 1 else 's'} ({total} units).",
                )
            return redirect(_page_url("stock-in", shop=shop.pk))
        return render(
            request,
            "employees/store_management.html",
            {
                "profile": profile,
                "meta": _meta_for("stock-in"),
                "page_sidebar": sidebar_for_store_management(
                    role, profile=profile, active="stock-in"
                ),
                "mgmt_page": "stock-in",
                "mgmt_tabs": _mgmt_tabs(base, "stock-in"),
                "shops": shops,
                "shop": shop,
                "shelf_items": list_shelf_items(shop=shop),
                "stock_req": _stock_requirements(),
            },
        )

    # ── Report: per-item shelf stock report ──
    if page == "report":
        if shop is None:
            messages.info(
                request,
                "No shop in your scope runs Shelf mode — turn Shelf or "
                "Both on under Settings → POS → Stock first.",
            )
            return redirect(list_url)
        from items.shelf_stock_services import build_shelf_stock_report
        from items.views import _report_range_bounds, _shelf_share_report_params

        audit_range, audit_start, audit_end, audit_filter = (
            _report_range_bounds(request)
        )
        raw_item = (request.GET.get("item") or "").strip()
        shelf_report = build_shelf_stock_report(
            shop=shop,
            day_start=audit_start,
            day_end=audit_end,
            item_id=int(raw_item) if raw_item.isdigit() else None,
        )
        if (request.GET.get("download") or "").strip() == "1":
            return _shelf_report_download(
                shop=shop,
                report=shelf_report,
                filter_context=audit_filter,
            )
        download_params = [
            ("page", "report"),
            ("shop", str(shop.pk)),
            ("range", audit_range),
        ]
        for key in ("date", "date_from", "date_to", "month", "year"):
            value = (request.GET.get(key) or "").strip()
            if value:
                download_params.append((key, value))
        if shelf_report["selected_item_id"] is not None:
            download_params.append(
                ("item", str(shelf_report["selected_item_id"]))
            )
        download_params.append(("download", "1"))
        return render(
            request,
            "employees/store_management.html",
            {
                "profile": profile,
                "meta": _meta_for("report"),
                "page_sidebar": sidebar_for_store_management(
                    role,
                    profile=profile,
                    active="report",
                    report_params=_shelf_share_report_params(
                        audit_range, [shop.pk], audit_filter
                    ),
                ),
                "mgmt_page": "report",
                "mgmt_tabs": _mgmt_tabs(base, "report"),
                "shops": shops,
                "shop": shop,
                "shelf_report": shelf_report,
                "shelf_report_download_url": f"?{urlencode(download_params)}",
                "report_range_label": {
                    "day": "Single day",
                    "period": "Period",
                    "month": "Month",
                    "year": "Year",
                    "last30": "Last 30 days",
                }.get(audit_range, "Period"),
                **audit_filter,
            },
        )

    # ── Requisitions: the shared inbox ──
    return render(
        request,
        "employees/store_management.html",
        {
            "profile": profile,
            "meta": _meta_for("requisitions"),
            "page_sidebar": sidebar_for_store_management(
                role, profile=profile, active="requisitions"
            ),
            "mgmt_page": "requisitions",
            "mgmt_tabs": _mgmt_tabs(base, "requisitions"),
            "requisition_rows": list_requisitions(
                shops=scope_shops,
                profile=profile,
                url_for=_doc_url,
            ),
        },
    )


def _mgmt_tabs(base, active):
    """Tab strip across the store management pages."""
    tabs = [
        ("requisitions", "Requisitions", "files"),
        ("stock-in", "Stock in", "package-plus"),
        ("report", "Reports", "bar-chart-3"),
    ]
    return [
        {
            "key": key,
            "label": label,
            "icon": icon,
            "url": f"{base}?page={key}",
            "active": (
                active == key
                or (active in ("requisition-edit", "requisition-doc") and key == "requisitions")
            ),
        }
        for key, label, icon in tabs
    ]
