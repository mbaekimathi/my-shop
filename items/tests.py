from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
from shops.models import Shop


class ItemStockReportRowsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="840011",
            password="report-pass",
            email="stock-report@test.local",
            first_name="STOCK",
            last_name="REPORT",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840011",
            phone_country_code="+254",
            phone_number="700000941",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop_a = Shop.objects.create(
            name="REPORT SHOP A",
            location="NAIROBI",
            email="report-a@test.local",
            phone_number="0700000941",
            login_code="840111",
            password_hash="x",
            created_by=self.profile,
        )
        self.shop_b = Shop.objects.create(
            name="REPORT SHOP B",
            location="MOMBASA",
            email="report-b@test.local",
            phone_number="0700000942",
            login_code="840112",
            password_hash="x",
            created_by=self.profile,
        )
        from items.models import Item, ShopStock

        self.item = Item.objects.create(
            category="CABLES",
            name="REPORT CABLE",
            minimum_selling_price=Decimal("100.00"),
            shop_price=Decimal("150.00"),
            created_by=self.profile,
        )
        ShopStock.objects.create(shop=self.shop_a, item=self.item, quantity=2)
        ShopStock.objects.create(shop=self.shop_b, item=self.item, quantity=8)
        self.now = timezone.now()
        self.day_start = self.now - timedelta(hours=1)
        self.day_end = self.now + timedelta(hours=1)

    def _fulfill_transfer(self, *, qty=2):
        from items.models import (
            StockMovement,
            StockMovementLine,
            StockMovementType,
            StockRequestStatus,
        )

        movement = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop_a,
            requested_from_shop=self.shop_b,
            request_status=StockRequestStatus.FULFILLED,
            responded_at=self.now,
            created_by=self.profile,
            responded_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=movement,
            item=self.item,
            quantity=qty,
        )
        return movement

    def test_catalog_page_lists_per_shop_stock_rows(self):
        from items.models import ShopStock
        from items.services import build_item_management_catalog_page

        ShopStock.objects.filter(shop=self.shop_b, item=self.item).update(quantity=0)
        payload = build_item_management_catalog_page(q="REPORT CABLE")
        row = next(r for r in payload["items"] if r["id"] == self.item.pk)
        self.assertEqual(
            row["stock_rows"],
            [
                {
                    "shop_id": self.shop_a.pk,
                    "shop_name": "REPORT SHOP A",
                    "quantity": "2",
                    "hidden": False,
                    "display": "2",
                }
            ],
        )
        self.assertEqual(row["stock_display"], "2")
        self.assertFalse(row["stock_hidden"])

    def test_catalog_page_masks_hidden_item_stock(self):
        from items.services import build_item_management_catalog_page
        from shops.services import (
            _invalidate_stock_settings_cache,
            save_stock_visibility,
        )

        self.addCleanup(_invalidate_stock_settings_cache)
        save_stock_visibility(
            mode="items", categories=[], item_ids=[self.item.pk]
        )
        payload = build_item_management_catalog_page(q="REPORT CABLE")
        row = next(r for r in payload["items"] if r["id"] == self.item.pk)
        self.assertTrue(row["stock_hidden"])
        self.assertEqual(row["stock_display"], "Hidden")
        self.assertEqual(
            [entry["display"] for entry in row["stock_rows"]],
            ["Hidden", "Hidden"],
        )

    def test_destination_shop_counts_transfer_in(self):
        from items.views import _build_item_report_rows

        self._fulfill_transfer(qty=2)
        rows = _build_item_report_rows(
            [self.item],
            [self.shop_b.pk],
            self.day_start,
            self.day_end,
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["stock_transfer_in"], 2)
        self.assertEqual(row["stock_transfer_out"], 0)
        self.assertEqual(row["starting_stock"], 6)
        self.assertEqual(row["closing_stock"], 8)

    def test_source_shop_counts_transfer_out(self):
        from items.views import _build_item_report_rows

        self._fulfill_transfer(qty=2)
        rows = _build_item_report_rows(
            [self.item],
            [self.shop_a.pk],
            self.day_start,
            self.day_end,
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["stock_transfer_in"], 0)
        self.assertEqual(row["stock_transfer_out"], 2)
        self.assertEqual(row["starting_stock"], 4)
        self.assertEqual(row["closing_stock"], 2)

    def test_all_shops_show_each_shop_transfer_side(self):
        from items.views import _build_item_report_rows

        self._fulfill_transfer(qty=2)
        rows = _build_item_report_rows(
            [self.item],
            [self.shop_a.pk, self.shop_b.pk],
            self.day_start,
            self.day_end,
        )
        by_shop = {row["shop_name"]: row for row in rows}
        self.assertEqual(set(by_shop), {self.shop_a.name, self.shop_b.name, "Total"})
        self.assertEqual(rows[0]["shop_name"], self.shop_a.name)
        self.assertTrue(rows[0]["is_item_start"])
        self.assertEqual(rows[1]["shop_name"], self.shop_b.name)
        self.assertFalse(rows[1]["is_item_start"])
        self.assertTrue(rows[-1]["is_item_total"])
        self.assertEqual(rows[-1]["stock_transfer_in"], 2)
        self.assertEqual(rows[-1]["stock_transfer_out"], 2)
        self.assertEqual(by_shop[self.shop_a.name]["stock_transfer_in"], 0)
        self.assertEqual(by_shop[self.shop_a.name]["stock_transfer_out"], 2)
        self.assertEqual(by_shop[self.shop_b.name]["stock_transfer_in"], 2)
        self.assertEqual(by_shop[self.shop_b.name]["stock_transfer_out"], 0)

    def test_all_shops_list_only_active_shops_under_the_item(self):
        from items.models import ShopStock
        from items.views import _build_item_report_rows

        shop_c = Shop.objects.create(
            name="REPORT SHOP C",
            location="KISUMU",
            email="report-c@test.local",
            phone_number="0700000943",
            login_code="840113",
            password_hash="x",
            created_by=self.profile,
        )
        ShopStock.objects.create(shop=shop_c, item=self.item, quantity=0)
        self._fulfill_transfer(qty=2)
        rows = _build_item_report_rows(
            [self.item],
            [self.shop_a.pk, self.shop_b.pk, shop_c.pk],
            self.day_start,
            self.day_end,
        )
        # shop_c was untouched in the period, so it stays hidden.
        self.assertEqual(
            [row["shop_name"] for row in rows],
            [self.shop_a.name, self.shop_b.name, "Total"],
        )
        self.assertTrue(rows[0]["is_item_start"])
        self.assertTrue(rows[-1]["is_item_total"])
        self.assertEqual(rows[-1]["stock_transfer_in"], 2)
        self.assertEqual(rows[-1]["stock_transfer_out"], 2)
        self.assertEqual(rows[-1]["starting_stock"], 10)
        self.assertEqual(rows[-1]["closing_stock"], 10)

    def test_idle_stock_is_hidden(self):
        from items.views import _build_item_report_rows

        rows = _build_item_report_rows(
            [self.item],
            [self.shop_b.pk],
            self.day_start,
            self.day_end,
        )
        self.assertEqual(rows, [])

    def test_report_row_net_sale_subtracts_returns(self):
        from decimal import Decimal

        from shops.models import (
            ShopPaymentMethod,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptLine,
            ShopReceiptStatus,
        )
        from items.views import _build_item_report_rows

        receipt = ShopReceipt.objects.create(
            shop=self.shop_a,
            receipt_number="REP-SALE-1",
            kind=ShopReceiptKind.SALE,
            payment_method=ShopPaymentMethod.CASH,
            subtotal=Decimal("500.00"),
            total=Decimal("500.00"),
            amount_paid=Decimal("500.00"),
            cash_amount=Decimal("500.00"),
            created_by=self.profile,
            status=ShopReceiptStatus.PARTIAL_RETURN,
            last_returned_at=self.now,
        )
        ShopReceiptLine.objects.create(
            receipt=receipt,
            item=self.item,
            item_name=self.item.name,
            quantity=5,
            returned_quantity=2,
            unit_price=Decimal("100.00"),
            line_total=Decimal("300.00"),
            return_batches=[
                {
                    "qty": 2,
                    "at": self.now.isoformat(),
                    "by_id": self.profile.pk,
                    "serials": [],
                }
            ],
        )
        rows = _build_item_report_rows(
            [self.item],
            [self.shop_a.pk],
            self.day_start,
            self.day_end,
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["stock_sale"], 5)
        self.assertEqual(row["stock_return"], 2)
        self.assertEqual(row["net_sale"], 3)

    def test_pending_request_is_not_a_transfer(self):
        from items.models import (
            ShopStock,
            StockMovement,
            StockMovementLine,
            StockMovementType,
            StockRequestStatus,
        )
        from items.views import _build_item_report_rows

        movement = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop_a,
            requested_from_shop=self.shop_b,
            request_status=StockRequestStatus.PENDING,
            created_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=movement,
            item=self.item,
            quantity=3,
        )
        # A pending request alone is not period activity, so the item stays
        # hidden; add a real stock-in to keep the row visible for the check.
        self.assertEqual(
            _build_item_report_rows(
                [self.item],
                [self.shop_a.pk],
                self.day_start,
                self.day_end,
            ),
            [],
        )
        self._stock_in(shop=self.shop_a, qty=3, at=self.now)
        ShopStock.objects.filter(shop=self.shop_a, item=self.item).update(
            quantity=5
        )
        dest_rows = _build_item_report_rows(
            [self.item],
            [self.shop_a.pk],
            self.day_start,
            self.day_end,
        )
        self.assertEqual(dest_rows[0]["stock_transfer_in"], 0)
        self.assertEqual(dest_rows[0]["stock_transfer_out"], 0)
        self.assertEqual(dest_rows[0]["stock_in"], 3)
        self.assertEqual(dest_rows[0]["closing_stock"], 5)

    def _stock_in(self, *, shop, qty, at):
        from items.models import StockMovement, StockMovementLine, StockMovementType

        movement = StockMovement.objects.create(
            movement_type=StockMovementType.IN,
            shop=shop,
            created_by=self.profile,
        )
        StockMovement.objects.filter(pk=movement.pk).update(created_at=at)
        StockMovementLine.objects.create(
            movement=movement,
            item=self.item,
            quantity=qty,
        )
        return movement

    def test_daily_rows_chain_start_close_and_skip_quiet_days(self):
        from datetime import datetime, time, timedelta

        from django.utils import timezone
        from items.models import Item, ShopStock
        from items.views import _build_item_report_daily_rows

        tz = timezone.get_current_timezone()
        day1 = timezone.localdate() - timedelta(days=4)
        day2 = day1 + timedelta(days=2)  # quiet day in between
        period_start = timezone.make_aware(datetime.combine(day1, time.min), tz)
        period_end = timezone.make_aware(
            datetime.combine(day2 + timedelta(days=1), time.min), tz
        )

        # Reset known stock so starting is deterministic after movements.
        ShopStock.objects.filter(item=self.item, shop=self.shop_a).update(quantity=10)
        self._stock_in(
            shop=self.shop_a,
            qty=3,
            at=timezone.make_aware(datetime.combine(day1, time(10, 0)), tz),
        )
        self._stock_in(
            shop=self.shop_a,
            qty=2,
            at=timezone.make_aware(datetime.combine(day2, time(11, 0)), tz),
        )
        # Current stock already includes both ins in live DB? ShopStock is manual
        # in tests — bump it to match "after" both receipts for closing math.
        ShopStock.objects.filter(item=self.item, shop=self.shop_a).update(quantity=15)

        rows = _build_item_report_daily_rows(
            [self.item],
            [self.shop_a.pk],
            period_start,
            period_end,
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["report_date"], day1)
        self.assertEqual(rows[1]["report_date"], day2)
        self.assertNotIn(day1 + timedelta(days=1), [row["report_date"] for row in rows])
        self.assertEqual(rows[0]["stock_in"], 3)
        self.assertEqual(rows[1]["stock_in"], 2)
        self.assertEqual(rows[0]["starting_stock"], 10)
        self.assertEqual(rows[0]["closing_stock"], 13)
        self.assertEqual(rows[1]["starting_stock"], 13)
        self.assertEqual(rows[1]["closing_stock"], 15)
        self.assertTrue(rows[0]["is_daily_row"])

        other = Item.objects.create(
            category="ROUTERS",
            name="TENDA F6",
            minimum_selling_price=Decimal("100.00"),
            shop_price=Decimal("150.00"),
            created_by=self.profile,
        )
        from items.views import _filter_items_by_search

        matched = _filter_items_by_search([self.item, other], "tenda")
        self.assertEqual([item.pk for item in matched], [other.pk])
        empty = _build_item_report_daily_rows(
            matched,
            [self.shop_a.pk],
            period_start,
            period_end,
        )
        self.assertEqual(empty, [])

    def test_parse_report_view_by_forces_item_for_single_day(self):
        from items.views import _parse_report_view_by, _parse_stock_view_by

        self.assertEqual(_parse_report_view_by("day", range_type="period"), "day")
        self.assertEqual(_parse_report_view_by("day", range_type="day"), "item")
        self.assertEqual(_parse_report_view_by("bogus", range_type="month"), "item")
        # Report: legacy event timeline maps to daily breakdown (labeled Timeline).
        self.assertEqual(
            _parse_stock_view_by("timeline", range_type="year", page_mode="report"),
            "day",
        )
        self.assertEqual(
            _parse_stock_view_by("timeline", range_type="day", page_mode="report"),
            "item",
        )
        # Movements: daily breakdown removed — maps to event timeline.
        self.assertEqual(
            _parse_stock_view_by("day", range_type="year", page_mode="movements"),
            "timeline",
        )
        self.assertEqual(
            _parse_stock_view_by("item", range_type="year", page_mode="movements"),
            "item",
        )
        self.assertEqual(
            _parse_stock_view_by("day", range_type="day", page_mode="movements"),
            "timeline",
        )
        self.assertEqual(
            _parse_stock_view_by("timeline", range_type="year", page_mode="movements"),
            "timeline",
        )

    def test_movement_event_filters_support_multi_select(self):
        from items.views import (
            MOVEMENT_EVENT_TYPE_ORDER,
            _event_filters_query_value,
            _filter_movement_events,
            _movement_event_filter_label,
            _parse_movement_event_filters,
        )

        self.assertEqual(_parse_movement_event_filters([]), frozenset({"all"}))
        self.assertEqual(
            _parse_movement_event_filters(["out", "sale"]),
            frozenset({"out", "sale"}),
        )
        self.assertEqual(
            _parse_movement_event_filters(["out,sale"]),
            frozenset({"out", "sale"}),
        )
        self.assertEqual(
            _parse_movement_event_filters(list(MOVEMENT_EVENT_TYPE_ORDER)),
            frozenset({"all"}),
        )
        events = [
            {"event_type": "out", "quantity": 1, "receipt_number": ""},
            {"event_type": "sale", "quantity": 2, "receipt_number": "R1"},
            {"event_type": "return", "quantity": 1, "receipt_number": "R1"},
            {"event_type": "in", "quantity": 3, "receipt_number": ""},
        ]
        filtered = _filter_movement_events(events, frozenset({"out", "sale"}))
        self.assertEqual(
            [event["event_type"] for event in filtered],
            ["out", "sale", "return"],
        )
        self.assertEqual(
            _movement_event_filter_label(frozenset({"out", "sale"})),
            "Stock out + Sale",
        )
        self.assertEqual(
            _event_filters_query_value(frozenset({"out", "sale"})),
            ["out", "sale"],
        )

    def test_audit_pdf_summary_by_item_includes_system_qty(self):
        from django.utils import timezone
        from items.services import build_stock_report_pdf
        from items.views import _build_audit_summary_rows

        now = timezone.now()
        events = [
            {
                "happened_at": now,
                "event_type": "out",
                "event_label": "Stock out",
                "item_id": self.item.pk,
                "item_name": self.item.name,
                "item_category": self.item.category,
                "quantity": 3,
                "note": "Damaged",
            },
            {
                "happened_at": now,
                "event_type": "out",
                "event_label": "Stock out",
                "item_id": self.item.pk,
                "item_name": self.item.name,
                "item_category": self.item.category,
                "quantity": 2,
                "reason": "Expired",
            },
        ]
        summary_headers, summary_rows = _build_audit_summary_rows(
            events,
            event_filter="out",
            qty_label="Stocked out",
            shop_ids=[self.shop_a.pk],
        )
        self.assertEqual(
            summary_headers,
            [
                "Item",
                "Avg buy price",
                "Transactions",
                "Stocked out",
                "System qty",
                "Actual qty",
                "Missing",
                "Excess",
                "Note",
            ],
        )
        # Shop A on-hand for this item is 2; buy price formats as money.
        self.assertEqual(summary_rows[0][0], self.item.name)
        self.assertRegex(str(summary_rows[0][1]), r"^\d[\d,]*\.\d{2}$")
        self.assertEqual(summary_rows[0][2:5], [2, 5, 2])
        self.assertEqual(summary_rows[0][5:], ["", "", "", ""])
        self.assertEqual(summary_rows[-1][:5], ["Total", "", 2, 5, 2])

        pdf = build_stock_report_pdf(
            company_name="TEST SHOP",
            page_mode="movements",
            period_label="2026",
            event_filter="out",
            event_filter_label="Stock out",
            view_by="timeline",
            view_label="Timeline",
            shop_label=self.shop_a.name,
            report_kind="audit",
            generated_at=now,
            summary_rows=summary_rows,
            summary_headers=summary_headers,
            summary_qty_label="Stocked out",
            detail_rows=None,
            detail_headers=None,
        )
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertGreater(len(pdf), 500)

    def test_movements_item_view_splits_shops_and_totals(self):
        from django.utils import timezone
        from items.views import _group_movement_events_by_item

        now = timezone.now()
        events = [
            {
                "happened_at": now,
                "event_type": "in",
                "item_id": self.item.pk,
                "item_name": self.item.name,
                "item_category": self.item.category,
                "shop_id": self.shop_a.pk,
                "source_shop_id": None,
                "quantity": 5,
                "transfer_direction": "",
            },
            {
                "happened_at": now,
                "event_type": "transfer_fulfilled",
                "item_id": self.item.pk,
                "item_name": self.item.name,
                "item_category": self.item.category,
                # Sender B → receiver A (same shape as timeline events).
                "shop_id": self.shop_b.pk,
                "source_shop_id": self.shop_b.pk,
                "destination_shop_id": self.shop_a.pk,
                "quantity": 2,
                "transfer_direction": "both",
            },
        ]
        rows = _group_movement_events_by_item(
            events,
            [self.shop_a.pk, self.shop_b.pk],
            shops_by_id={self.shop_a.pk: self.shop_a, self.shop_b.pk: self.shop_b},
        )
        self.assertEqual(
            [row["shop_name"] for row in rows],
            [self.shop_a.name, self.shop_b.name, "Total"],
        )
        self.assertEqual(rows[0]["units_in"], 5)
        self.assertEqual(rows[0]["units_transfer_in"], 2)
        self.assertEqual(rows[1]["units_transfer_out"], 2)
        self.assertEqual(rows[-1]["units_in"], 5)
        self.assertEqual(rows[-1]["units_transfer_in"], 2)
        self.assertEqual(rows[-1]["units_transfer_out"], 2)
        self.assertTrue(rows[-1]["is_item_total"])

    def test_movements_item_view_does_not_double_count_same_day_transfer(self):
        from items.views import (
            _build_movement_timeline,
            _filter_item_summary_movement_events,
            _group_movement_events_by_item,
            _transfer_qty_by_item_shop,
        )

        qty = 2
        self._fulfill_transfer(qty=qty)
        shop_ids = [self.shop_a.pk, self.shop_b.pk]
        events, *_ = _build_movement_timeline(
            shop_ids=shop_ids,
            day_start=self.day_start,
            day_end=self.day_end,
            item_mode="all",
            selected_categories=[],
            selected_item_ids=[],
            report_items=[],
        )
        self.assertGreaterEqual(
            sum(
                1
                for event in events
                if event.get("event_type") == "transfer_fulfilled"
                and event.get("movement_id")
            ),
            1,
        )
        filtered = _filter_item_summary_movement_events(events)
        rows = _group_movement_events_by_item(
            filtered,
            shop_ids,
            shops_by_id={self.shop_a.pk: self.shop_a, self.shop_b.pk: self.shop_b},
        )
        by_shop = {
            row["shop_name"]: row
            for row in rows
            if not row.get("is_item_total")
        }
        truth = _transfer_qty_by_item_shop(
            [self.item.pk],
            shop_ids,
            self.day_start,
            self.day_end,
        )
        # shop_a sends, shop_b receives (_fulfill_transfer).
        self.assertEqual(
            by_shop[self.shop_a.name]["units_transfer_out"],
            truth[(self.item.pk, self.shop_a.pk)]["out"],
        )
        self.assertEqual(
            by_shop[self.shop_b.name]["units_transfer_in"],
            truth[(self.item.pk, self.shop_b.pk)]["in"],
        )
        self.assertEqual(by_shop[self.shop_a.name]["units_transfer_out"], qty)
        self.assertEqual(by_shop[self.shop_b.name]["units_transfer_in"], qty)
        self.assertEqual(by_shop[self.shop_a.name]["units_transfer_in"], 0)
        self.assertEqual(by_shop[self.shop_b.name]["units_transfer_out"], 0)

    def test_movements_item_view_lists_idle_stock_for_all_shops(self):
        from items.models import Item, ShopStock
        from items.views import _group_movement_events_by_item

        idle = Item.objects.create(
            category="CABLES",
            name="IDLE CABLE",
            minimum_selling_price=Decimal("100.00"),
            shop_price=Decimal("150.00"),
            created_by=self.profile,
        )
        ShopStock.objects.create(shop=self.shop_a, item=idle, quantity=4)

        rows = _group_movement_events_by_item(
            [],
            [self.shop_a.pk, self.shop_b.pk],
            shops_by_id={self.shop_a.pk: self.shop_a, self.shop_b.pk: self.shop_b},
            extra_items=[idle],
        )
        self.assertEqual(
            [row["shop_name"] for row in rows],
            [self.shop_a.name, self.shop_b.name, "Total"],
        )
        self.assertEqual(rows[0]["current_stock"], 4)
        self.assertEqual(rows[1]["current_stock"], 0)
        self.assertEqual(rows[-1]["current_stock"], 4)
        self.assertTrue(rows[-1]["is_item_total"])

    def test_movements_item_view_require_events_skips_idle_stock(self):
        from items.models import Item, ShopStock
        from items.views import _group_movement_events_by_item

        idle = Item.objects.create(
            category="CABLES",
            name="FILTER IDLE CABLE",
            minimum_selling_price=Decimal("100.00"),
            shop_price=Decimal("150.00"),
            created_by=self.profile,
        )
        ShopStock.objects.create(shop=self.shop_a, item=idle, quantity=4)

        rows = _group_movement_events_by_item(
            [],
            [self.shop_a.pk, self.shop_b.pk],
            shops_by_id={self.shop_a.pk: self.shop_a, self.shop_b.pk: self.shop_b},
            extra_items=[idle],
            require_events=True,
        )
        self.assertEqual(rows, [])

    def test_movements_item_summary_all_type_includes_idle_stock(self):
        from items.models import Item, ShopStock

        idle = Item.objects.create(
            category="CABLES",
            name="ALL FILTER IDLE",
            minimum_selling_price=Decimal("100.00"),
            shop_price=Decimal("150.00"),
            created_by=self.profile,
        )
        ShopStock.objects.create(shop=self.shop_a, item=idle, quantity=4)

        self.client.force_login(self.user)
        all_types = self.client.get(
            "/it-support/stock-management/",
            {
                "mode": "movements",
                "range": "day",
                "item_mode": "all",
                "view_by": "item",
                "date": timezone.localdate().isoformat(),
            },
        )
        self.assertEqual(all_types.status_code, 200)
        idle_names = {
            row["item_name"]
            for row in all_types.context["movement_item_rows"]
            if not row.get("is_item_total")
        }
        self.assertIn("ALL FILTER IDLE", idle_names)

        stock_in_only = self.client.get(
            "/it-support/stock-management/",
            {
                "mode": "movements",
                "range": "day",
                "item_mode": "all",
                "view_by": "item",
                "date": timezone.localdate().isoformat(),
                "event_type": "in",
            },
        )
        self.assertEqual(stock_in_only.status_code, 200)
        filtered_names = {
            row["item_name"]
            for row in stock_in_only.context["movement_item_rows"]
            if not row.get("is_item_total")
        }
        self.assertNotIn("ALL FILTER IDLE", filtered_names)

    def _movements_summary_rows(self, events, period_start, period_end, shop_ids):
        from items.views import _group_movement_events_by_item, _shop_stock_at_bounds

        return _group_movement_events_by_item(
            events,
            shop_ids,
            shops_by_id={self.shop_a.pk: self.shop_a, self.shop_b.pk: self.shop_b},
            day_start=period_start,
            day_end=period_end,
            stock_at_bounds_item_shop=(
                lambda ids, sids: _shop_stock_at_bounds(
                    ids, sids, period_start, period_end
                )
            ),
        )

    def test_movements_item_summary_period_bounds_and_days(self):
        from datetime import datetime, time

        from items.models import (
            ShopStock,
            StockMovement,
            StockMovementLine,
            StockMovementType,
        )
        from items.views import (
            _build_movement_timeline,
            _filter_item_summary_movement_events,
        )

        tz = timezone.get_current_timezone()
        day1 = timezone.localdate() - timedelta(days=4)
        day2 = day1 + timedelta(days=2)
        period_start = timezone.make_aware(
            datetime.combine(day1, time.min), tz
        )
        period_end = timezone.make_aware(
            datetime.combine(day2 + timedelta(days=1), time.min), tz
        )

        ShopStock.objects.filter(item=self.item, shop=self.shop_a).update(
            quantity=10
        )
        self._stock_in(
            shop=self.shop_a,
            qty=5,
            at=period_start + timedelta(hours=10),
        )
        out = StockMovement.objects.create(
            movement_type=StockMovementType.OUT,
            shop=self.shop_a,
            created_by=self.profile,
        )
        StockMovement.objects.filter(pk=out.pk).update(
            created_at=period_start + timedelta(days=2, hours=11)
        )
        StockMovementLine.objects.create(
            movement=out, item=self.item, quantity=3
        )
        # ShopStock is manual in tests — land it on the true closing balance.
        ShopStock.objects.filter(item=self.item, shop=self.shop_a).update(
            quantity=12
        )

        shop_ids = [self.shop_a.pk, self.shop_b.pk]
        events, *_ = _build_movement_timeline(
            shop_ids=shop_ids,
            day_start=period_start,
            day_end=period_end,
            item_mode="all",
            selected_categories=[],
            selected_item_ids=[],
            report_items=[],
        )
        events = _filter_item_summary_movement_events(events)
        rows = self._movements_summary_rows(
            events, period_start, period_end, shop_ids
        )
        by_shop = {
            row["shop_name"]: row
            for row in rows
            if not row.get("is_item_total")
        }
        row_a = by_shop[self.shop_a.name]
        self.assertEqual(row_a["starting_stock"], 10)
        self.assertEqual(row_a["closing_stock"], 12)
        self.assertEqual(row_a["units_in"], 5)
        self.assertEqual(row_a["units_out"], 3)

        day_rows = row_a["day_rows"]
        self.assertEqual(
            [day["report_date"] for day in day_rows], [day1, day2]
        )
        self.assertEqual(day_rows[0]["starting_stock"], 10)
        self.assertEqual(day_rows[0]["closing_stock"], 15)
        self.assertEqual(day_rows[0]["units_in"], 5)
        self.assertEqual(day_rows[1]["starting_stock"], 15)
        self.assertEqual(day_rows[1]["closing_stock"], 12)
        self.assertEqual(day_rows[1]["units_out"], 3)

        row_b = by_shop[self.shop_b.name]
        self.assertEqual(row_b["starting_stock"], 8)
        self.assertEqual(row_b["closing_stock"], 8)
        self.assertEqual(row_b["day_rows"], [])

        total = rows[-1]
        self.assertTrue(total["is_item_total"])
        self.assertEqual(total["starting_stock"], 18)
        self.assertEqual(total["closing_stock"], 20)

    def test_movements_summary_page_start_close_and_days(self):
        from datetime import datetime, time

        from items.models import ShopStock

        tz = timezone.get_current_timezone()
        day1 = timezone.localdate() - timedelta(days=4)
        day2 = day1 + timedelta(days=2)
        day1_end = day2 + timedelta(days=1)

        ShopStock.objects.filter(item=self.item, shop=self.shop_a).update(
            quantity=10
        )
        self._stock_in(
            shop=self.shop_a,
            qty=5,
            at=timezone.make_aware(
                datetime.combine(day1, time(10, 0)), tz
            ),
        )
        ShopStock.objects.filter(item=self.item, shop=self.shop_a).update(
            quantity=15
        )

        self.client.force_login(self.user)
        response = self.client.get(
            "/it-support/stock-management/",
            {
                "mode": "movements",
                "range": "period",
                "item_mode": "all",
                "view_by": "item",
                "date_from": day1.isoformat(),
                "date_to": day1_end.isoformat(),
            },
        )
        self.assertEqual(response.status_code, 200)
        row = next(
            row
            for row in response.context["movement_item_rows"]
            if row.get("item_id") == self.item.pk
            and row.get("shop_id") == self.shop_a.pk
        )
        self.assertEqual(row["starting_stock"], 10)
        self.assertEqual(row["closing_stock"], 15)
        self.assertEqual(
            [day["report_date"] for day in row["day_rows"]], [day1]
        )
        self.assertEqual(row["day_rows"][0]["closing_stock"], 15)

    def test_movements_summary_type_filter_keeps_true_day_balances(self):
        from datetime import datetime, time

        from items.models import (
            ShopStock,
            StockMovement,
            StockMovementLine,
            StockMovementType,
        )
        from items.views import (
            _build_movement_timeline,
            _filter_item_summary_movement_events,
            _filter_movement_events,
        )

        tz = timezone.get_current_timezone()
        day1 = timezone.localdate() - timedelta(days=4)
        day2 = day1 + timedelta(days=2)
        period_start = timezone.make_aware(
            datetime.combine(day1, time.min), tz
        )
        period_end = timezone.make_aware(
            datetime.combine(day2 + timedelta(days=1), time.min), tz
        )

        ShopStock.objects.filter(item=self.item, shop=self.shop_a).update(
            quantity=10
        )
        self._stock_in(
            shop=self.shop_a,
            qty=5,
            at=period_start + timedelta(hours=10),
        )
        out = StockMovement.objects.create(
            movement_type=StockMovementType.OUT,
            shop=self.shop_a,
            created_by=self.profile,
        )
        StockMovement.objects.filter(pk=out.pk).update(
            created_at=period_start + timedelta(days=2, hours=11)
        )
        StockMovementLine.objects.create(
            movement=out, item=self.item, quantity=3
        )
        ShopStock.objects.filter(item=self.item, shop=self.shop_a).update(
            quantity=12
        )

        shop_ids = [self.shop_a.pk, self.shop_b.pk]
        all_events, *_ = _build_movement_timeline(
            shop_ids=shop_ids,
            day_start=period_start,
            day_end=period_end,
            item_mode="all",
            selected_categories=[],
            selected_item_ids=[],
            report_items=[],
        )
        shown_events = _filter_item_summary_movement_events(
            _filter_movement_events(all_events, "out")
        )
        balance_events = _filter_item_summary_movement_events(all_events)
        from items.views import (
            _group_movement_events_by_item,
            _shop_stock_at_bounds,
        )

        rows = _group_movement_events_by_item(
            shown_events,
            shop_ids,
            shops_by_id={self.shop_a.pk: self.shop_a, self.shop_b.pk: self.shop_b},
            day_start=period_start,
            day_end=period_end,
            stock_at_bounds_item_shop=(
                lambda ids, sids: _shop_stock_at_bounds(
                    ids, sids, period_start, period_end
                )
            ),
            balance_events=balance_events,
        )
        by_shop = {
            row["shop_name"]: row
            for row in rows
            if not row.get("is_item_total")
        }
        row_a = by_shop[self.shop_a.name]
        self.assertEqual(row_a["units_out"], 3)
        self.assertEqual(row_a["units_in"], 0)
        self.assertEqual(row_a["starting_stock"], 10)
        self.assertEqual(row_a["closing_stock"], 12)
        # Only the day with an out event is listed; its balances stay true.
        self.assertEqual(
            [day["report_date"] for day in row_a["day_rows"]], [day2]
        )
        self.assertEqual(row_a["day_rows"][0]["starting_stock"], 15)
        self.assertEqual(row_a["day_rows"][0]["closing_stock"], 12)

    def test_all_event_filter_includes_stock_in_and_out(self):
        from items.models import StockMovement, StockMovementLine, StockMovementType
        from items.views import _build_movement_timeline

        StockMovementLine.objects.create(
            movement=StockMovement.objects.create(
                movement_type=StockMovementType.IN,
                shop=self.shop_a,
                created_by=self.profile,
            ),
            item=self.item,
            quantity=3,
        )
        StockMovementLine.objects.create(
            movement=StockMovement.objects.create(
                movement_type=StockMovementType.OUT,
                shop=self.shop_a,
                created_by=self.profile,
            ),
            item=self.item,
            quantity=2,
        )
        events, units_in, units_out, *_ = _build_movement_timeline(
            shop_ids=[self.shop_a.pk, self.shop_b.pk],
            day_start=self.day_start,
            day_end=self.day_end,
            item_mode="all",
            selected_categories=[],
            selected_item_ids=[],
            report_items=[self.item],
            event_filter="all",
        )
        types = {event["event_type"] for event in events}
        self.assertIn("in", types)
        self.assertIn("out", types)
        self.assertEqual(units_in, 3)
        self.assertEqual(units_out, 2)

    def test_transfer_event_filter_matches_fulfilled_only(self):
        from items.views import MOVEMENT_EVENT_FILTER_TYPES, _filter_movement_events

        events = [
            {"event_type": "request", "quantity": 2},
            {"event_type": "transfer_fulfilled", "quantity": 3},
        ]
        filtered = _filter_movement_events(events, "transfer")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["event_type"], "transfer_fulfilled")
        self.assertEqual(
            MOVEMENT_EVENT_FILTER_TYPES["transfer"],
            frozenset({"transfer_fulfilled"}),
        )

    def test_transfer_in_out_filters_split_by_direction(self):
        from items.views import _filter_movement_events

        events = [
            {
                "event_type": "transfer_fulfilled",
                "quantity": 1,
                "transfer_direction": "in",
            },
            {
                "event_type": "transfer_fulfilled",
                "quantity": 2,
                "transfer_direction": "out",
            },
            {
                "event_type": "transfer_fulfilled",
                "quantity": 3,
                "transfer_direction": "both",
            },
            {
                "event_type": "request",
                "quantity": 4,
                "transfer_direction": "out",
            },
        ]
        self.assertEqual(
            [
                event["quantity"]
                for event in _filter_movement_events(events, "transfer_in")
            ],
            [1, 3],
        )
        self.assertEqual(
            [
                event["quantity"]
                for event in _filter_movement_events(events, "transfer_out")
            ],
            [2, 3],
        )

    def test_trade_in_out_filters_match_trade_label_and_direction(self):
        from items.views import _filter_movement_events

        events = [
            {"event_type": "out", "quantity": 1, "trade": "Trade out"},
            {"event_type": "sale", "quantity": 2, "trade": "Trade sale"},
            {"event_type": "in", "quantity": 3, "trade": "Trade in"},
            {"event_type": "in", "quantity": 4, "trade": "Trade exchange"},
            {"event_type": "return", "quantity": 5, "trade": "Trade return"},
            {"event_type": "in", "quantity": 6, "trade": ""},
            {"event_type": "out", "quantity": 7},
        ]
        self.assertEqual(
            [
                event["quantity"]
                for event in _filter_movement_events(events, "trade_in")
            ],
            [3, 4, 5],
        )
        self.assertEqual(
            [
                event["quantity"]
                for event in _filter_movement_events(events, "trade_out")
            ],
            [1, 2],
        )

    def test_trade_and_direction_filters_parse_with_labels(self):
        from items.views import (
            _movement_event_filter_label,
            _parse_movement_event_filters,
        )

        filters = _parse_movement_event_filters(["trade_in", "transfer_out"])
        self.assertEqual(filters, frozenset({"trade_in", "transfer_out"}))
        self.assertEqual(
            _movement_event_filter_label(filters),
            "Transfer out + Trade in",
        )

    def test_trade_and_direction_filters_drive_timeline_sources(self):
        from items.models import (
            StockEntrySource,
            StockMovement,
            StockMovementLine,
            StockMovementType,
        )
        from items.views import (
            _build_movement_timeline,
            _filter_movement_events,
        )

        self._fulfill_transfer(qty=2)
        trade_out_movement = StockMovement.objects.create(
            movement_type=StockMovementType.OUT,
            entry_source=StockEntrySource.TRADE_OUT,
            shop=self.shop_a,
            created_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=trade_out_movement, item=self.item, quantity=3
        )
        trade_in_movement = StockMovement.objects.create(
            movement_type=StockMovementType.IN,
            entry_source=StockEntrySource.TRADE_IN,
            shop=self.shop_a,
            created_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=trade_in_movement, item=self.item, quantity=5
        )
        plain_in = StockMovement.objects.create(
            movement_type=StockMovementType.IN,
            shop=self.shop_a,
            created_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=plain_in, item=self.item, quantity=7
        )

        kwargs = dict(
            day_start=self.day_start,
            day_end=self.day_end,
            item_mode="all",
            selected_categories=[],
            selected_item_ids=[],
            report_items=[self.item],
        )

        # trade_in loads trade-tagged IN movements only.
        events, *_ = _build_movement_timeline(
            shop_ids=[self.shop_a.pk], event_filter="trade_in", **kwargs
        )
        kept = _filter_movement_events(events, "trade_in")
        self.assertEqual(
            [(event["event_type"], event["trade"]) for event in kept],
            [("in", "Trade in")],
        )

        # trade_out loads trade-tagged OUT movements only.
        events, *_ = _build_movement_timeline(
            shop_ids=[self.shop_a.pk], event_filter="trade_out", **kwargs
        )
        kept = _filter_movement_events(events, "trade_out")
        self.assertEqual(
            [(event["event_type"], event["trade"]) for event in kept],
            [("out", "Trade out")],
        )

        # transfer_in scoped to the receiver shop catches the fulfilled leg.
        events, *_ = _build_movement_timeline(
            shop_ids=[self.shop_b.pk], event_filter="transfer_in", **kwargs
        )
        kept = _filter_movement_events(events, "transfer_in")
        self.assertEqual(
            [
                (event["event_type"], event["transfer_direction"])
                for event in kept
            ],
            [("transfer_fulfilled", "in")],
        )

        # transfer_out scoped to the sender shop catches the same fulfilment.
        events, *_ = _build_movement_timeline(
            shop_ids=[self.shop_a.pk], event_filter="transfer_out", **kwargs
        )
        kept = _filter_movement_events(events, "transfer_out")
        self.assertEqual(
            [
                (event["event_type"], event["transfer_direction"])
                for event in kept
            ],
            [("transfer_fulfilled", "out")],
        )

    def _trade_receipt(self, *, kind, number, qty):
        from shops.models import ShopReceipt, ShopReceiptLine

        receipt = ShopReceipt.objects.create(
            shop=self.shop_a,
            receipt_number=number,
            kind=kind,
            total=Decimal("100.00") * qty,
            amount_paid=Decimal("100.00") * qty,
            created_by=self.profile,
            client_name="TRADE CLIENT",
        )
        ShopReceiptLine.objects.create(
            receipt=receipt,
            item=self.item,
            item_name=self.item.name,
            quantity=qty,
            unit_price=Decimal("100.00"),
            line_total=Decimal("100.00") * qty,
        )
        return receipt

    def _timeline_kwargs(self, **overrides):
        kwargs = dict(
            shop_ids=[self.shop_a.pk],
            day_start=self.day_start,
            day_end=self.day_end,
            item_mode="all",
            selected_categories=[],
            selected_item_ids=[],
            report_items=[self.item],
        )
        kwargs.update(overrides)
        return kwargs

    def test_trade_receipts_emit_events_for_untracked_items(self):
        from items.views import _build_movement_timeline, _filter_movement_events
        from shops.models import ShopReceiptKind

        # Untracked items write no StockMovement on trade checkout — the
        # receipt lines must become the movement events.
        self._trade_receipt(kind=ShopReceiptKind.TRADE_OUT, number="T0001", qty=2)
        self._trade_receipt(kind=ShopReceiptKind.TRADE_IN, number="TI0001", qty=1)

        events, *_ = _build_movement_timeline(
            event_filter="trade_out", **self._timeline_kwargs()
        )
        kept = _filter_movement_events(events, "trade_out")
        self.assertEqual(
            [
                (
                    event["event_type"],
                    event["trade"],
                    event["receipt_number"],
                    float(event["quantity"]),
                )
                for event in kept
            ],
            [("out", "Trade out", "T0001", 2.0)],
        )

        events, *_ = _build_movement_timeline(
            event_filter="trade_in", **self._timeline_kwargs()
        )
        kept = _filter_movement_events(events, "trade_in")
        self.assertEqual(
            [
                (
                    event["event_type"],
                    event["trade"],
                    event["receipt_number"],
                    float(event["quantity"]),
                )
                for event in kept
            ],
            [("in", "Trade in", "TI0001", 1.0)],
        )

    def test_trade_receipt_dedupes_against_stock_movement(self):
        from items.models import (
            StockEntrySource,
            StockMovement,
            StockMovementLine,
            StockMovementType,
        )
        from items.views import _build_movement_timeline, _filter_movement_events
        from shops.models import ShopReceiptKind

        self._trade_receipt(kind=ShopReceiptKind.TRADE_OUT, number="T0002", qty=3)
        movement = StockMovement.objects.create(
            movement_type=StockMovementType.OUT,
            entry_source=StockEntrySource.TRADE_OUT,
            shop=self.shop_a,
            created_by=self.profile,
            notes="Trade out T0002",
        )
        StockMovementLine.objects.create(
            movement=movement,
            item=self.item,
            quantity=3,
            note="Trade out · T0002",
        )

        events, *_ = _build_movement_timeline(
            event_filter="trade_out", **self._timeline_kwargs()
        )
        kept = _filter_movement_events(events, "trade_out")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["receipt_number"], "T0002")
        self.assertEqual(float(kept[0]["quantity"]), 3.0)
        self.assertIsNotNone(kept[0]["movement_id"])

    def test_untracked_trade_in_return_emits_out_event(self):
        from items.views import _build_movement_timeline, _filter_movement_events
        from shops.models import ShopReceiptKind

        receipt = self._trade_receipt(
            kind=ShopReceiptKind.TRADE_IN, number="TI0002", qty=3
        )
        line = receipt.lines.get()
        line.returned_quantity = 1
        line.return_batches = [
            {"qty": 1, "at": self.now.isoformat(), "serials": []}
        ]
        receipt.last_returned_at = self.now
        receipt.save(update_fields=["last_returned_at"])
        line.save(update_fields=["returned_quantity", "return_batches"])

        events, *_ = _build_movement_timeline(
            event_filter="trade_out", **self._timeline_kwargs()
        )
        kept = _filter_movement_events(events, "trade_out")
        self.assertEqual(
            [
                (
                    event["event_type"],
                    event["event_label"],
                    event["trade"],
                    event["receipt_number"],
                    float(event["quantity"]),
                )
                for event in kept
            ],
            [("out", "Trade in return", "Trade in", "TI0002", 1.0)],
        )

    def test_timeline_display_keeps_transfer_out(self):
        from items.views import _filter_timeline_display_events

        events = [
            {"event_type": "request", "quantity": 1},
            {
                "event_type": "transfer_fulfilled",
                "quantity": 2,
                "transfer_direction": "out",
            },
            {
                "event_type": "transfer_fulfilled",
                "quantity": 3,
                "transfer_direction": "in",
            },
        ]
        kept = _filter_timeline_display_events(events)
        self.assertEqual(len(kept), 2)
        self.assertEqual(
            {row["transfer_direction"] for row in kept},
            {"in", "out"},
        )

    def test_timeline_transfer_shows_requester_and_receiver(self):
        from items.views import (
            _build_movement_timeline,
            _filter_timeline_display_events,
            _group_timeline_events_by_receipt,
            _timeline_type_css_class,
        )

        receiver = User.objects.create_user(
            username="840012",
            password="report-pass",
            email="stock-receiver@test.local",
            first_name="STOCK",
            last_name="RECEIVER",
            is_active=True,
        )
        receiver_profile = EmployeeProfile.objects.create(
            user=receiver,
            employee_id="840012",
            phone_country_code="+254",
            phone_number="700000942",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        from items.models import (
            StockMovement,
            StockMovementLine,
            StockMovementType,
            StockRequestStatus,
        )

        movement = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop_a,
            requested_from_shop=self.shop_b,
            request_status=StockRequestStatus.FULFILLED,
            responded_at=self.now,
            created_by=self.profile,
            responded_by=receiver_profile,
        )
        StockMovementLine.objects.create(
            movement=movement,
            item=self.item,
            quantity=2,
        )
        # Sender shop: Transfer (Sent), From=sender → To=receiver
        out_events, *_ = _build_movement_timeline(
            shop_ids=[self.shop_a.pk],
            day_start=self.day_start,
            day_end=self.day_end,
            item_mode="all",
            selected_categories=[],
            selected_item_ids=[],
            report_items=[self.item],
        )
        out_transfers = [
            event
            for event in _filter_timeline_display_events(out_events)
            if event.get("event_type") == "transfer_fulfilled"
        ]
        self.assertEqual(len(out_transfers), 1)
        out_event = out_transfers[0]
        self.assertEqual(out_event["transfer_direction"], "out")
        self.assertEqual(out_event["event_label"], "Transfer (Sent)")
        self.assertEqual(out_event["from_label"], self.shop_a.name)
        self.assertEqual(out_event["to_label"], self.shop_b.name)
        self.assertEqual(out_event["from_shop_name"], self.shop_a.name)
        self.assertEqual(out_event["to_shop_name"], self.shop_b.name)
        # From/Sent = sender shop + sender person; To/Received = receiver.
        self.assertEqual(out_event["sent_by"], "STOCK REPORT")
        self.assertEqual(out_event["requested_by"], "STOCK REPORT")
        self.assertEqual(out_event["received_by"], "STOCK RECEIVER")
        self.assertEqual(_timeline_type_css_class(out_event), "transfer-out")

        # Receiver shop: Transfer (Received), same From → To parties
        in_events, *_ = _build_movement_timeline(
            shop_ids=[self.shop_b.pk],
            day_start=self.day_start,
            day_end=self.day_end,
            item_mode="all",
            selected_categories=[],
            selected_item_ids=[],
            report_items=[self.item],
        )
        in_transfers = [
            event
            for event in _filter_timeline_display_events(in_events)
            if event.get("event_type") == "transfer_fulfilled"
        ]
        self.assertEqual(len(in_transfers), 1)
        in_event = in_transfers[0]
        self.assertEqual(in_event["transfer_direction"], "in")
        self.assertEqual(in_event["event_label"], "Transfer (Received)")
        self.assertEqual(in_event["from_label"], self.shop_a.name)
        self.assertEqual(in_event["to_label"], self.shop_b.name)
        self.assertEqual(in_event["sent_by"], "STOCK REPORT")
        self.assertEqual(in_event["received_by"], "STOCK RECEIVER")
        self.assertEqual(_timeline_type_css_class(in_event), "transfer-in")

        groups = _group_timeline_events_by_receipt(in_transfers)
        self.assertEqual(groups[0]["activities"][0]["type_class"], "transfer-in")

    def test_legacy_transfer_people_swap_pairs_sent_with_from(self):
        """Pre-send/confirm rows: after shop swap, people must also swap."""
        import importlib
        from datetime import timedelta

        from items.models import (
            StockMovement,
            StockMovementLine,
            StockMovementType,
            StockRequestStatus,
        )
        from items.views import _build_movement_timeline, _filter_timeline_display_events

        people_migration = importlib.import_module(
            "items.migrations.0043_swap_legacy_transfer_people"
        )
        NEW_TRANSFER_SEMANTICS_AT = people_migration.NEW_TRANSFER_SEMANTICS_AT
        swap_legacy_transfer_people = people_migration.swap_legacy_transfer_people

        # Already shop-swapped (sender=A, receiver=B) but people still on old
        # request semantics (created_by=receiver staff, responded_by=sender staff).
        receiver_user = User.objects.create_user(
            username="840013",
            password="report-pass",
            email="legacy-recv@test.local",
            first_name="LEGACY",
            last_name="RECV",
            is_active=True,
        )
        receiver_profile = EmployeeProfile.objects.create(
            user=receiver_user,
            employee_id="840013",
            phone_country_code="+254",
            phone_number="700000943",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        movement = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop_a,
            requested_from_shop=self.shop_b,
            request_status=StockRequestStatus.FULFILLED,
            responded_at=self.now,
            created_by=receiver_profile,
            responded_by=self.profile,
        )
        StockMovement.objects.filter(pk=movement.pk).update(
            created_at=NEW_TRANSFER_SEMANTICS_AT - timedelta(days=1)
        )
        StockMovementLine.objects.create(
            movement=movement,
            item=self.item,
            quantity=1,
        )

        class _Apps:
            @staticmethod
            def get_model(app_label, model_name):
                from django.apps import apps

                return apps.get_model(app_label, model_name)

        swap_legacy_transfer_people(_Apps(), None)
        movement.refresh_from_db()
        self.assertEqual(movement.created_by_id, self.profile.pk)
        self.assertEqual(movement.responded_by_id, receiver_profile.pk)

        events, *_ = _build_movement_timeline(
            shop_ids=[self.shop_a.pk],
            day_start=self.day_start,
            day_end=self.day_end,
            item_mode="all",
            selected_categories=[],
            selected_item_ids=[],
            report_items=[self.item],
        )
        transfers = [
            event
            for event in _filter_timeline_display_events(events)
            if event.get("movement_id") == movement.pk
        ]
        self.assertEqual(len(transfers), 1)
        event = transfers[0]
        self.assertEqual(event["from_shop_name"], self.shop_a.name)
        self.assertEqual(event["to_shop_name"], self.shop_b.name)
        self.assertEqual(event["sent_by"], "STOCK REPORT")
        self.assertEqual(event["received_by"], "LEGACY RECV")

    def test_timeline_sale_keeps_item_after_rename(self):
        from shops.models import (
            ShopPaymentMethod,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptLine,
            ShopReceiptStatus,
        )
        from items.views import (
            _build_movement_timeline,
            _filter_movement_events_by_search,
            _item_qty_summary_by_type_rows,
        )

        receipt = ShopReceipt.objects.create(
            shop=self.shop_a,
            receipt_number="REP-RENAME-1",
            kind=ShopReceiptKind.SALE,
            payment_method=ShopPaymentMethod.CASH,
            subtotal=Decimal("300.00"),
            total=Decimal("300.00"),
            amount_paid=Decimal("300.00"),
            cash_amount=Decimal("300.00"),
            created_by=self.profile,
            status=ShopReceiptStatus.ACTIVE,
        )
        ShopReceiptLine.objects.create(
            receipt=receipt,
            item=self.item,
            item_name="OLD CABLE NAME",
            quantity=2,
            unit_price=Decimal("150.00"),
            line_total=Decimal("300.00"),
        )
        self.item.name = "NEW CABLE NAME"
        self.item.save(update_fields=["name", "updated_at"])

        events, *_ = _build_movement_timeline(
            shop_ids=[self.shop_a.pk],
            day_start=self.day_start,
            day_end=self.day_end,
            item_mode="all",
            selected_categories=[],
            selected_item_ids=[],
            report_items=[self.item],
        )
        sales = [event for event in events if event.get("event_type") == "sale"]
        self.assertEqual(len(sales), 1)
        self.assertEqual(sales[0]["item_id"], self.item.pk)
        self.assertEqual(sales[0]["item_name"], "NEW CABLE NAME")
        self.assertEqual(sales[0]["item_name_snapshot"], "OLD CABLE NAME")

        searched = _filter_movement_events_by_search(events, "NEW CABLE")
        self.assertEqual(
            [event["event_type"] for event in searched if event.get("event_type") == "sale"],
            ["sale"],
        )
        old_searched = _filter_movement_events_by_search(events, "OLD CABLE")
        self.assertEqual(
            [event["event_type"] for event in old_searched if event.get("event_type") == "sale"],
            ["sale"],
        )

        summary = _item_qty_summary_by_type_rows(
            [
                {
                    "event_type": "in",
                    "item_id": self.item.pk,
                    "item_name": "NEW CABLE NAME",
                    "item_category": self.item.category,
                    "quantity": 5,
                },
                {
                    "event_type": "sale",
                    "item_id": self.item.pk,
                    "item_name": "OLD CABLE NAME",
                    "item_category": self.item.category,
                    "quantity": 2,
                },
            ]
        )
        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0]["in"], 5)
        self.assertEqual(summary[0]["sale"], 2)

    def test_update_item_renames_receipt_and_pos_snapshots(self):
        from pos.models import Product, Sale, SaleLine, SaleSource
        from shops.models import (
            ShopPaymentMethod,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptLine,
            ShopReceiptStatus,
        )
        from items.services import update_item

        receipt = ShopReceipt.objects.create(
            shop=self.shop_a,
            receipt_number="REP-RENAME-2",
            kind=ShopReceiptKind.SALE,
            payment_method=ShopPaymentMethod.CASH,
            subtotal=Decimal("150.00"),
            total=Decimal("150.00"),
            amount_paid=Decimal("150.00"),
            cash_amount=Decimal("150.00"),
            created_by=self.profile,
            status=ShopReceiptStatus.ACTIVE,
        )
        line = ShopReceiptLine.objects.create(
            receipt=receipt,
            item=self.item,
            item_name=self.item.name,
            quantity=1,
            unit_price=Decimal("150.00"),
            line_total=Decimal("150.00"),
        )
        product = Product.objects.create(
            sku="POS-RENAME-1",
            name=self.item.name,
            price=Decimal("150.00"),
            stock=1,
        )
        sale = Sale.objects.create(
            client_id="rename-sale-1",
            employee=self.profile,
            total=Decimal("150.00"),
            source=SaleSource.ONLINE,
            sold_at=self.now,
        )
        pos_line = SaleLine.objects.create(
            sale=sale,
            product=product,
            product_sku=product.sku,
            product_name=self.item.name,
            quantity=1,
            unit_price=Decimal("150.00"),
            line_total=Decimal("150.00"),
        )

        update_item(
            self.item,
            {
                "category": self.item.category,
                "name": "RENAMED REPORT CABLE",
                "description": "",
                "minimum_selling_price": "100.00",
                "shop_price": "150.00",
                "pricing_mode": "single",
            },
            {},
        )
        self.item.refresh_from_db()
        line.refresh_from_db()
        pos_line.refresh_from_db()
        self.assertEqual(self.item.name, "RENAMED REPORT CABLE")
        self.assertEqual(line.item_name, "RENAMED REPORT CABLE")
        self.assertEqual(pos_line.product_name, "RENAMED REPORT CABLE")

    def test_timeline_groups_sale_and_return_by_receipt(self):
        from datetime import timedelta

        from django.utils import timezone
        from items.views import (
            _filter_movement_events,
            _group_timeline_events_by_receipt,
        )

        now = timezone.now()
        sale = {
            "happened_at": now,
            "event_type": "sale",
            "event_label": "Stock sale",
            "item_name": "Item A",
            "item_category": "Phones",
            "from_label": "Shop",
            "to_label": "Client",
            "by": "Cashier",
            "quantity": 2,
            "receipt_number": "RCP-100",
            "receipt_status": "partial_return",
            "serial_numbers": ["SN1"],
            "note": "",
        }
        other_sale = {
            "happened_at": now + timedelta(minutes=5),
            "event_type": "sale",
            "event_label": "Stock sale",
            "item_name": "Item B",
            "item_category": "Phones",
            "from_label": "Shop",
            "to_label": "Client",
            "by": "Cashier",
            "quantity": 1,
            "receipt_number": "RCP-100",
            "receipt_status": "partial_return",
            "serial_numbers": [],
            "note": "",
        }
        returned = {
            "happened_at": now + timedelta(days=2),
            "event_type": "return",
            "event_label": "Return",
            "item_name": "Item A",
            "item_category": "Phones",
            "from_label": "Client",
            "to_label": "Shop",
            "by": "Cashier",
            "quantity": 1,
            "receipt_number": "RCP-100",
            "receipt_status": "partial_return",
            "serial_numbers": ["SN1"],
            "note": "Return on RCP-100",
        }
        stock_out = {
            "happened_at": now + timedelta(hours=1),
            "event_type": "out",
            "event_label": "Stock out",
            "item_name": "Item C",
            "item_category": "Accessories",
            "from_label": "Shop",
            "to_label": "Damage",
            "by": "Manager",
            "quantity": 1,
            "receipt_number": "",
            "receipt_status": "",
            "serial_numbers": [],
            "note": "",
        }

        groups = _group_timeline_events_by_receipt(
            [sale, stock_out, other_sale, returned]
        )
        self.assertEqual(len(groups), 2)
        receipt_group = groups[0]
        self.assertTrue(receipt_group["is_receipt_group"])
        self.assertTrue(receipt_group["is_multi"])
        self.assertEqual(receipt_group["receipt_number"], "RCP-100")
        self.assertEqual(
            [row["event_type"] for row in receipt_group["activities"]],
            ["sale", "sale", "return"],
        )
        self.assertEqual(groups[1]["activities"][0]["event_type"], "out")

        sale_filtered = _filter_movement_events(
            [sale, other_sale, returned, stock_out], "sale"
        )
        self.assertEqual(
            {row["event_type"] for row in sale_filtered},
            {"sale", "return"},
        )
        self.assertNotIn("out", {row["event_type"] for row in sale_filtered})

    def test_low_stock_rows_are_per_shop_not_company_total(self):
        from items.views import _build_low_stock_rows

        self.item.low_stock_notify = True
        self.item.low_stock_threshold = 5
        self.item.save(update_fields=["low_stock_notify", "low_stock_threshold"])
        from items.models import ShopStock

        ShopStock.objects.filter(item=self.item).update(
            low_stock_threshold=5, low_stock_manual=True
        )

        rows, notify_count, group_by_shop = _build_low_stock_rows(
            [self.item],
            [self.shop_a, self.shop_b],
        )
        self.assertTrue(group_by_shop)
        self.assertEqual(notify_count, 1)
        self.assertEqual(
            [row["shop_name"] for row in rows],
            [self.shop_a.name, self.shop_b.name, "Total"],
        )
        self.assertEqual(rows[0]["total_units"], 2)
        self.assertTrue(rows[0]["is_low"])
        self.assertEqual(rows[1]["total_units"], 8)
        self.assertFalse(rows[1]["is_low"])
        self.assertEqual(rows[-1]["total_units"], 10)
        self.assertTrue(rows[-1]["is_low"])
        self.assertTrue(rows[0]["show_notify"])
        self.assertTrue(rows[0]["show_threshold"])
        self.assertTrue(rows[1]["show_threshold"])
        self.assertFalse(rows[1]["show_notify"])

    def test_shop_selling_alerts_use_per_shop_threshold(self):
        from items.models import ShopStock
        from items.services import list_shop_low_stock_alerts

        self.item.low_stock_notify = True
        self.item.save(update_fields=["low_stock_notify"])
        ShopStock.objects.filter(item=self.item, shop=self.shop_a).update(
            low_stock_threshold=5, low_stock_manual=True
        )
        ShopStock.objects.filter(item=self.item, shop=self.shop_b).update(
            low_stock_threshold=5, low_stock_manual=True
        )

        alerts_a = list_shop_low_stock_alerts(self.shop_a)
        alerts_b = list_shop_low_stock_alerts(self.shop_b)
        self.assertEqual([row["item_id"] for row in alerts_a], [self.item.pk])
        self.assertEqual(alerts_a[0]["quantity"], "2")
        self.assertEqual(alerts_a[0]["threshold"], 5)
        self.assertEqual(alerts_b, [])

        from items.services import shop_has_low_stock_alerts

        self.assertTrue(shop_has_low_stock_alerts(self.shop_a))
        self.assertFalse(shop_has_low_stock_alerts(self.shop_b))

    def test_notify_all_turns_every_item_on(self):
        from items.models import Item

        other = Item.objects.create(
            category="CABLES",
            name="OTHER CABLE",
            minimum_selling_price=Decimal("100.00"),
            shop_price=Decimal("150.00"),
            created_by=self.profile,
        )
        self.item.low_stock_notify = False
        self.item.save(update_fields=["low_stock_notify"])
        other.low_stock_notify = False
        other.save(update_fields=["low_stock_notify"])

        Item.objects.update(low_stock_notify=True)
        self.item.refresh_from_db()
        other.refresh_from_db()
        self.assertTrue(self.item.low_stock_notify)
        self.assertTrue(other.low_stock_notify)

    def test_low_stock_sync_copies_average_into_shop_alert(self):
        from items.models import ShopStock
        from items.views import (
            _build_low_stock_rows,
            _sync_shop_thresholds_from_usage,
            _threshold_from_weekly_avg,
        )

        self.assertEqual(_threshold_from_weekly_avg(0.1), 1)
        self.assertEqual(_threshold_from_weekly_avg(0.4), 1)
        self.assertEqual(_threshold_from_weekly_avg(0), 0)

        for week in range(13):
            self._sale(self.shop_a, 2, weeks_ago=week, number="STEADY")
        self._sale(self.shop_b, 4, weeks_ago=1, number="B-ONLY")

        _sync_shop_thresholds_from_usage(
            [self.item], [self.shop_a, self.shop_b]
        )
        self.assertEqual(
            ShopStock.objects.get(item=self.item, shop=self.shop_a).low_stock_threshold,
            _threshold_from_weekly_avg(2.0),
        )
        self.assertTrue(
            ShopStock.objects.get(item=self.item, shop=self.shop_a).low_stock_manual
        )
        self.assertEqual(
            ShopStock.objects.get(item=self.item, shop=self.shop_b).low_stock_threshold,
            _threshold_from_weekly_avg(0.3),
        )

        rows, _notify_count, _group = _build_low_stock_rows(
            [self.item],
            [self.shop_a, self.shop_b],
        )
        shop_a = next(row for row in rows if row["shop_id"] == self.shop_a.pk)
        shop_b = next(row for row in rows if row["shop_id"] == self.shop_b.pk)
        self.assertEqual(shop_a["threshold"], 2)
        self.assertTrue(shop_a["threshold_manual"])
        self.assertEqual(shop_b["threshold"], 1)
        self.assertTrue(shop_b["threshold_manual"])

        from items.views import _low_stock_payloads_from_rows

        refresh_rows, _, _ = _build_low_stock_rows(
            [self.item],
            [self.shop_a, self.shop_b],
            include_usage=False,
        )
        payload = _low_stock_payloads_from_rows(refresh_rows)[0]
        self.assertEqual(payload["item_id"], self.item.pk)
        self.assertEqual(len(payload["shops"]), 2)
        by_shop = {row["shop_id"]: row for row in payload["shops"]}
        self.assertEqual(by_shop[self.shop_a.pk]["threshold"], 2)
        self.assertEqual(by_shop[self.shop_b.pk]["threshold"], 1)

    def _sale(self, shop, qty, *, weeks_ago=0, returned=0, number="R"):
        from shops.models import ShopReceipt, ShopReceiptKind, ShopReceiptLine, ShopReceiptStatus

        when = timezone.now() - timedelta(days=weeks_ago * 7 + 1)
        receipt = ShopReceipt.objects.create(
            shop=shop,
            receipt_number=f"{number}-{shop.pk}-{weeks_ago}-{qty}",
            kind=ShopReceiptKind.SALE,
            total=Decimal("150.00") * qty,
            amount_paid=Decimal("150.00") * qty,
            created_by=self.profile,
            status=ShopReceiptStatus.ACTIVE,
        )
        ShopReceipt.objects.filter(pk=receipt.pk).update(created_at=when)
        ShopReceiptLine.objects.create(
            receipt=receipt,
            item=self.item,
            item_name=self.item.name,
            quantity=qty,
            returned_quantity=returned,
            unit_price=Decimal("150.00"),
            line_total=Decimal("150.00") * qty,
        )

    def test_low_stock_usage_is_long_run_weekly_average(self):
        from items.views import LOW_STOCK_USAGE_WEEKS, _build_low_stock_rows

        for week in range(LOW_STOCK_USAGE_WEEKS):
            self._sale(self.shop_a, 2, weeks_ago=week, number="STEADY")
        self._sale(self.shop_a, 20, weeks_ago=0, number="SPIKE")
        self._sale(self.shop_b, 4, weeks_ago=1, number="B-ONLY")

        rows, _notify_count, _group = _build_low_stock_rows(
            [self.item],
            [self.shop_a, self.shop_b],
        )
        shop_a = next(row for row in rows if row["shop_id"] == self.shop_a.pk)
        shop_b = next(row for row in rows if row["shop_id"] == self.shop_b.pk)
        total = next(row for row in rows if row["is_item_total"])

        # 13 weeks of 2, plus one extra 20: (26+20)/13 ≈ 3.5 → 4 whole units
        self.assertEqual(shop_a["avg_week"], 4)
        self.assertLess(shop_a["avg_week"], 10)
        self.assertEqual(shop_b["avg_week"], 1)
        self.assertEqual(total["avg_week"], 5)

    def test_blank_alert_uses_average_until_manually_set(self):
        from items.models import ShopStock
        from items.services import list_shop_low_stock_alerts
        from items.views import (
            _build_low_stock_rows,
            _set_shop_low_stock_threshold,
            _sync_shop_thresholds_from_usage,
        )

        self.item.low_stock_notify = True
        self.item.save(update_fields=["low_stock_notify"])
        for week in range(13):
            self._sale(self.shop_a, 2, weeks_ago=week, number="STEADY")

        rows, _notify_count, _group = _build_low_stock_rows(
            [self.item],
            [self.shop_a, self.shop_b],
        )
        shop_a = next(row for row in rows if row["shop_id"] == self.shop_a.pk)
        shop_b = next(row for row in rows if row["shop_id"] == self.shop_b.pk)
        self.assertFalse(shop_a["threshold_manual"])
        self.assertEqual(shop_a["threshold"], 2)
        self.assertTrue(shop_a["is_low"])
        self.assertFalse(shop_b["threshold_manual"])
        self.assertEqual(shop_b["threshold"], 0)

        alerts = list_shop_low_stock_alerts(self.shop_a)
        self.assertEqual([row["item_id"] for row in alerts], [self.item.pk])
        self.assertEqual(alerts[0]["threshold"], 2)

        _set_shop_low_stock_threshold(self.item, self.shop_a, 1, manual=True)
        _sync_shop_thresholds_from_usage(
            [self.item], [self.shop_a, self.shop_b]
        )
        stock_a = ShopStock.objects.get(item=self.item, shop=self.shop_a)
        self.assertEqual(stock_a.low_stock_threshold, 2)
        self.assertTrue(stock_a.low_stock_manual)

        rows, _notify_count, _group = _build_low_stock_rows(
            [self.item],
            [self.shop_a, self.shop_b],
        )
        shop_a = next(row for row in rows if row["shop_id"] == self.shop_a.pk)
        self.assertTrue(shop_a["threshold_manual"])
        self.assertEqual(shop_a["threshold"], 2)
        self.assertTrue(shop_a["is_low"])

        alerts = list_shop_low_stock_alerts(self.shop_a)
        self.assertEqual(alerts[0]["threshold"], 2)


class ItemImageUrlTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="840021",
            password="img-pass",
            email="item-image@test.local",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840021",
            phone_country_code="+254",
            phone_number="700000951",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        from items.models import Item

        self.item = Item.objects.create(
            category="PHONES",
            name="MISSING PHOTO",
            minimum_selling_price=Decimal("100.00"),
            shop_price=Decimal("150.00"),
            created_by=self.profile,
        )

    def test_public_image_url_skips_missing_file(self):
        self.item.image = "items/images/25.jpeg"
        self.item.save(update_fields=["image"])
        self.assertEqual(self.item.public_image_url(), "")

    def test_public_image_url_uses_app_route_when_file_exists(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.urls import reverse
        from urllib.parse import quote

        upload = SimpleUploadedFile(
            "photo.jpg", b"\xff\xd8\xff\xd9", content_type="image/jpeg"
        )
        self.item.image = upload
        self.item.save(update_fields=["image"])
        token = quote(self.item.image.name.rsplit("/", 1)[-1], safe="")
        self.assertEqual(
            self.item.public_image_url(),
            f"{reverse('core:item_photo', kwargs={'item_id': self.item.pk})}?v={token}",
        )

    def test_update_item_replaces_image_and_busts_url(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from items.services import update_item

        first = SimpleUploadedFile(
            "first.jpg", b"\xff\xd8\xff\xd9", content_type="image/jpeg"
        )
        self.item.image = first
        self.item.save(update_fields=["image"])
        old_name = self.item.image.name
        old_url = self.item.public_image_url()

        second = SimpleUploadedFile(
            "second.jpg", b"\xff\xd8\xff\xd9\x00\x01", content_type="image/jpeg"
        )
        update_item(
            self.item,
            {
                "category": self.item.category,
                "name": self.item.name,
                "description": "",
                "minimum_selling_price": "100.00",
                "shop_price": "150.00",
                "pricing_mode": "single",
            },
            {"image": second},
        )
        self.item.refresh_from_db()
        self.assertTrue(self.item.image)
        self.assertNotEqual(self.item.image.name, old_name)
        self.assertNotEqual(self.item.public_image_url(), old_url)
        self.assertFalse(self.item.image.storage.exists(old_name))

    def test_item_photo_view_serves_upload(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.urls import reverse

        upload = SimpleUploadedFile(
            "photo.jpg", b"\xff\xd8\xff\xd9", content_type="image/jpeg"
        )
        self.item.image = upload
        self.item.save(update_fields=["image"])
        url = reverse("core:item_photo", kwargs={"item_id": self.item.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")

    def test_item_management_catalog_omits_missing_file(self):
        from items.services import build_item_management_catalog_page

        self.item.image = "items/images/30.jpeg"
        self.item.save(update_fields=["image"])
        payload = build_item_management_catalog_page(q="MISSING PHOTO")
        rows = [row for row in payload["items"] if row["id"] == self.item.pk]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["image_url"], "")


class ShopPriceIsolationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="840031",
            password="price-pass",
            email="price-isolation@test.local",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840031",
            phone_country_code="+254",
            phone_number="700000961",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop_a = Shop.objects.create(
            name="PRICE SHOP A",
            location="NAIROBI",
            email="price-a@test.local",
            phone_number="0700000961",
            login_code="840131",
            password_hash="x",
            created_by=self.profile,
        )
        self.shop_b = Shop.objects.create(
            name="PRICE SHOP B",
            location="MOMBASA",
            email="price-b@test.local",
            phone_number="0700000962",
            login_code="840132",
            password_hash="x",
            created_by=self.profile,
        )

    def test_create_single_mode_writes_per_shop_prices(self):
        from items.models import ShopItemPrice
        from items.services import create_item

        item = create_item(
            self.profile,
            {
                "category": "DRINKS",
                "name": "SODA 500ML",
                "description": "",
                "minimum_selling_price": "100",
                "shop_price": "150",
                "pricing_mode": "single",
            },
            {},
        )
        self.assertTrue(item.use_individual_shop_prices)
        prices = {
            row.shop_id: row.price
            for row in ShopItemPrice.objects.filter(item=item)
        }
        self.assertEqual(prices[self.shop_a.pk], Decimal("150.00"))
        self.assertEqual(prices[self.shop_b.pk], Decimal("150.00"))
        self.assertEqual(item.price_for_shop(self.shop_a), Decimal("150.00"))
        self.assertEqual(item.price_for_shop(self.shop_b), Decimal("150.00"))

    def test_limited_single_edit_does_not_change_other_shop(self):
        from items.models import Item, ShopItemPrice
        from items.services import update_item

        item = Item.objects.create(
            category="DRINKS",
            name="JUICE 1L",
            minimum_selling_price=Decimal("100.00"),
            shop_price=Decimal("150.00"),
            use_individual_shop_prices=False,
            created_by=self.profile,
        )
        ShopItemPrice.objects.create(shop=self.shop_a, item=item, price=Decimal("150.00"))
        ShopItemPrice.objects.create(shop=self.shop_b, item=item, price=Decimal("180.00"))

        update_item(
            item,
            {
                "category": "DRINKS",
                "name": "JUICE 1L",
                "description": "",
                "minimum_selling_price": "100",
                "shop_price": "200",
                "pricing_mode": "single",
            },
            {},
            editable_shop_ids={self.shop_a.pk},
        )
        item.refresh_from_db()
        self.assertTrue(item.use_individual_shop_prices)
        self.assertEqual(item.price_for_shop(self.shop_a), Decimal("200.00"))
        self.assertEqual(item.price_for_shop(self.shop_b), Decimal("180.00"))
        self.assertEqual(
            ShopItemPrice.objects.get(item=item, shop=self.shop_b).price,
            Decimal("180.00"),
        )

    def test_limited_individual_edit_preserves_other_shop_override(self):
        from items.models import Item, ShopItemPrice
        from items.services import update_item

        item = Item.objects.create(
            category="DRINKS",
            name="WATER 1L",
            minimum_selling_price=Decimal("50.00"),
            shop_price=Decimal("80.00"),
            use_individual_shop_prices=True,
            created_by=self.profile,
        )
        ShopItemPrice.objects.create(shop=self.shop_a, item=item, price=Decimal("80.00"))
        ShopItemPrice.objects.create(shop=self.shop_b, item=item, price=Decimal("95.00"))

        update_item(
            item,
            {
                "category": "DRINKS",
                "name": "WATER 1L",
                "description": "",
                "minimum_selling_price": "50",
                "pricing_mode": "individual",
                f"shop_price_{self.shop_a.pk}": "120",
            },
            {},
            editable_shop_ids={self.shop_a.pk},
        )
        item.refresh_from_db()
        self.assertEqual(item.price_for_shop(self.shop_a), Decimal("120.00"))
        self.assertEqual(item.price_for_shop(self.shop_b), Decimal("95.00"))
        self.assertEqual(ShopItemPrice.objects.filter(item=item).count(), 2)

    def test_single_edit_with_all_shops_keeps_other_shop_override(self):
        from items.models import Item, ShopItemPrice
        from items.services import update_item

        item = Item.objects.create(
            category="DRINKS",
            name="TEA 500ML",
            minimum_selling_price=Decimal("50.00"),
            shop_price=Decimal("100.00"),
            use_individual_shop_prices=True,
            created_by=self.profile,
        )
        ShopItemPrice.objects.create(shop=self.shop_a, item=item, price=Decimal("100.00"))
        ShopItemPrice.objects.create(shop=self.shop_b, item=item, price=Decimal("130.00"))

        update_item(
            item,
            {
                "category": "DRINKS",
                "name": "TEA 500ML",
                "description": "",
                "minimum_selling_price": "50",
                "shop_price": "115",
                "pricing_mode": "single",
            },
            {},
            editable_shop_ids={self.shop_a.pk, self.shop_b.pk},
        )
        item.refresh_from_db()
        self.assertEqual(item.price_for_shop(self.shop_a), Decimal("115.00"))
        self.assertEqual(item.price_for_shop(self.shop_b), Decimal("130.00"))

    def test_register_defaults_all_shops_sold(self):
        from items.models import ShopItemPrice
        from items.services import create_item

        item = create_item(
            self.profile,
            {
                "category": "DRINKS",
                "name": "COLA 500ML",
                "description": "",
                "minimum_selling_price": "80",
                "shop_price": "120",
                "pricing_mode": "single",
            },
            {},
        )
        flags = {
            row.shop_id: row.is_sold
            for row in ShopItemPrice.objects.filter(item=item)
        }
        self.assertEqual(flags.get(self.shop_a.pk), True)
        self.assertEqual(flags.get(self.shop_b.pk), True)

    def test_register_toggle_off_marks_shop_not_sold(self):
        from items.models import ShopItemPrice
        from items.services import create_item

        item = create_item(
            self.profile,
            {
                "category": "DRINKS",
                "name": "FANTA 500ML",
                "description": "",
                "minimum_selling_price": "80",
                "shop_price": "120",
                "pricing_mode": "single",
                "sold_shops_present": "1",
                f"sold_in_shop_{self.shop_a.pk}": "1",
                # shop_b checkbox absent = toggled off
            },
            {},
        )
        flags = {
            row.shop_id: row.is_sold
            for row in ShopItemPrice.objects.filter(item=item)
        }
        self.assertEqual(flags.get(self.shop_a.pk), True)
        self.assertEqual(flags.get(self.shop_b.pk), False)
        # Prices are still stored for every shop — the flag only gates selling.
        self.assertEqual(item.price_for_shop(self.shop_b), Decimal("120.00"))

    def test_edit_toggles_sold_shops(self):
        from items.models import Item, ShopItemPrice
        from items.services import update_item

        item = Item.objects.create(
            category="DRINKS",
            name="SPRITE 500ML",
            minimum_selling_price=Decimal("80.00"),
            shop_price=Decimal("120.00"),
            use_individual_shop_prices=True,
            created_by=self.profile,
        )
        ShopItemPrice.objects.create(
            shop=self.shop_a, item=item, price=Decimal("120.00"), is_sold=True
        )
        ShopItemPrice.objects.create(
            shop=self.shop_b, item=item, price=Decimal("120.00"), is_sold=True
        )

        update_item(
            item,
            {
                "category": "DRINKS",
                "name": "SPRITE 500ML",
                "description": "",
                "minimum_selling_price": "80",
                "shop_price": "120",
                "pricing_mode": "single",
                "sold_shops_present": "1",
                # shop_a unchecked, shop_b checked
                f"sold_in_shop_{self.shop_b.pk}": "1",
            },
            {},
        )
        flags = {
            row.shop_id: row.is_sold
            for row in ShopItemPrice.objects.filter(item=item)
        }
        self.assertEqual(flags.get(self.shop_a.pk), False)
        self.assertEqual(flags.get(self.shop_b.pk), True)

    def test_limited_edit_preserves_non_editable_sold_flag(self):
        from items.models import Item, ShopItemPrice
        from items.services import update_item

        item = Item.objects.create(
            category="DRINKS",
            name="MIRINDA 500ML",
            minimum_selling_price=Decimal("80.00"),
            shop_price=Decimal("120.00"),
            use_individual_shop_prices=True,
            created_by=self.profile,
        )
        ShopItemPrice.objects.create(
            shop=self.shop_a, item=item, price=Decimal("120.00"), is_sold=True
        )
        ShopItemPrice.objects.create(
            shop=self.shop_b, item=item, price=Decimal("120.00"), is_sold=False
        )

        update_item(
            item,
            {
                "category": "DRINKS",
                "name": "MIRINDA 500ML",
                "description": "",
                "minimum_selling_price": "80",
                "shop_price": "120",
                "pricing_mode": "single",
                "sold_shops_present": "1",
                # shop_a remains checked; shop_b is outside editable scope
                f"sold_in_shop_{self.shop_a.pk}": "1",
            },
            {},
            editable_shop_ids={self.shop_a.pk},
        )
        flags = {
            row.shop_id: row.is_sold
            for row in ShopItemPrice.objects.filter(item=item)
        }
        self.assertEqual(flags.get(self.shop_a.pk), True)
        # Non-editable shop keeps its previous flag untouched.
        self.assertEqual(flags.get(self.shop_b.pk), False)

    def test_shop_floor_catalog_excludes_unsold_item(self):
        from items.models import Item, ShopItemPrice
        from items.services import create_item
        from shops.views import build_shop_catalog_page

        item = create_item(
            self.profile,
            {
                "category": "DRINKS",
                "name": "PEPSI 500ML",
                "description": "",
                "minimum_selling_price": "80",
                "shop_price": "120",
                "pricing_mode": "single",
                "sold_shops_present": "1",
                f"sold_in_shop_{self.shop_a.pk}": "1",
            },
            {},
        )
        page_a = build_shop_catalog_page(self.shop_a, q="PEPSI 500ML")
        page_b = build_shop_catalog_page(self.shop_b, q="PEPSI 500ML")
        self.assertIn(item.pk, {row["id"] for row in page_a["items"]})
        self.assertNotIn(item.pk, {row["id"] for row in page_b["items"]})

    def test_checkout_rejects_item_not_sold_at_shop(self):
        from django.core.exceptions import ValidationError
        from items.services import create_item
        from shops.services import complete_shop_checkout

        item = create_item(
            self.profile,
            {
                "category": "DRINKS",
                "name": "STING 500ML",
                "description": "",
                "minimum_selling_price": "80",
                "shop_price": "120",
                "pricing_mode": "single",
                "sold_shops_present": "1",
                f"sold_in_shop_{self.shop_a.pk}": "1",
            },
            {},
        )
        payload = {
            "kind": "quotation",
            "login_code": "840031",
            "lines": [{"id": item.pk, "qty": 1, "price": "120"}],
        }
        with self.assertRaises(ValidationError) as ctx:
            complete_shop_checkout(
                shop=self.shop_b, profile=self.profile, payload=payload
            )
        self.assertIn("not sold at", str(ctx.exception.messages))

    def test_zero_prices_make_item_free_and_sellable(self):
        from items.models import ShopItemPrice
        from items.services import create_item

        item = create_item(
            self.profile,
            {
                "category": "DRINKS",
                "name": "FREE SAMPLE 500ML",
                "description": "",
                "minimum_selling_price": "0",
                "shop_price": "0",
                "pricing_mode": "single",
            },
            {},
        )
        item.refresh_from_db()
        self.assertEqual(item.minimum_selling_price, Decimal("0.00"))
        self.assertEqual(item.shop_price, Decimal("0.00"))
        rows = {
            row.shop_id: row
            for row in ShopItemPrice.objects.filter(item=item)
        }
        self.assertEqual(rows[self.shop_a.pk].is_sold, True)
        self.assertEqual(rows[self.shop_a.pk].price, Decimal("0.00"))
        self.assertEqual(rows[self.shop_b.pk].is_sold, True)
        self.assertEqual(item.price_for_shop(self.shop_a), Decimal("0.00"))

    def test_dash_prices_make_item_free_and_sellable(self):
        from items.models import ShopItemPrice
        from items.services import create_item

        item = create_item(
            self.profile,
            {
                "category": "DRINKS",
                "name": "FREE BONUS",
                "description": "",
                "minimum_selling_price": "-",
                "shop_price": "-",
                "pricing_mode": "single",
            },
            {},
        )
        rows = {
            row.shop_id: row
            for row in ShopItemPrice.objects.filter(item=item)
        }
        self.assertEqual(rows[self.shop_a.pk].is_sold, True)
        self.assertEqual(rows[self.shop_a.pk].price, Decimal("0.00"))
        self.assertEqual(rows[self.shop_b.pk].is_sold, True)

    def test_zero_price_item_appears_on_shop_floor(self):
        from items.services import create_item
        from shops.views import build_shop_catalog_page

        item = create_item(
            self.profile,
            {
                "category": "DRINKS",
                "name": "GIFT VOUCHER",
                "description": "",
                "minimum_selling_price": "0",
                "shop_price": "0",
                "pricing_mode": "single",
            },
            {},
        )
        page = build_shop_catalog_page(self.shop_a, q="GIFT VOUCHER")
        self.assertIn(item.pk, {row["id"] for row in page["items"]})

    def test_individual_dash_prices_that_shop_free(self):
        from items.models import ShopItemPrice
        from items.services import create_item

        item = create_item(
            self.profile,
            {
                "category": "DRINKS",
                "name": "REGIONAL SODA",
                "description": "",
                "minimum_selling_price": "80",
                "pricing_mode": "individual",
                f"shop_price_{self.shop_a.pk}": "-",
                f"shop_price_{self.shop_b.pk}": "150",
            },
            {},
        )
        rows = {
            row.shop_id: row
            for row in ShopItemPrice.objects.filter(item=item)
        }
        self.assertEqual(rows[self.shop_a.pk].is_sold, True)
        self.assertEqual(rows[self.shop_a.pk].price, Decimal("0.00"))
        self.assertEqual(rows[self.shop_b.pk].is_sold, True)
        self.assertEqual(item.price_for_shop(self.shop_a), Decimal("0.00"))
        self.assertEqual(item.price_for_shop(self.shop_b), Decimal("150.00"))

    def test_edit_dash_price_makes_item_free(self):
        from items.models import Item, ShopItemPrice
        from items.services import update_item

        item = Item.objects.create(
            category="DRINKS",
            name="SEASONAL 500ML",
            minimum_selling_price=Decimal("80.00"),
            shop_price=Decimal("120.00"),
            use_individual_shop_prices=True,
            created_by=self.profile,
        )
        ShopItemPrice.objects.create(
            shop=self.shop_a, item=item, price=Decimal("120.00"), is_sold=True
        )
        ShopItemPrice.objects.create(
            shop=self.shop_b, item=item, price=Decimal("120.00"), is_sold=True
        )

        update_item(
            item,
            {
                "category": "DRINKS",
                "name": "SEASONAL 500ML",
                "description": "",
                "minimum_selling_price": "80",
                "shop_price": "-",
                "pricing_mode": "single",
            },
            {},
        )
        rows = {
            row.shop_id: row
            for row in ShopItemPrice.objects.filter(item=item)
        }
        self.assertEqual(rows[self.shop_a.pk].is_sold, True)
        self.assertEqual(rows[self.shop_a.pk].price, Decimal("0.00"))
        self.assertEqual(rows[self.shop_b.pk].is_sold, True)
        self.assertEqual(rows[self.shop_b.pk].price, Decimal("0.00"))
        self.assertEqual(item.price_for_shop(self.shop_a), Decimal("0.00"))

    def test_free_item_sells_at_zero_and_counts_in_analytics(self):
        from django.test import RequestFactory
        from django.utils import timezone
        from employees.analytics_services import build_analytics_page
        from items.models import ShopStock
        from items.services import create_item
        from shops.models import ShopDaySession
        from shops.services import complete_shop_checkout

        item = create_item(
            self.profile,
            {
                "category": "DRINKS",
                "name": "FREE GIFT",
                "description": "",
                "minimum_selling_price": "0",
                "shop_price": "0",
                "pricing_mode": "single",
            },
            {},
        )
        ShopDaySession.objects.create(shop=self.shop_a, opened_by=self.profile)
        ShopStock.objects.create(
            shop=self.shop_a, item=item, quantity=10, average_cost=Decimal("50.00")
        )

        # A zero-price sale is allowed even when the stock has a cost.
        complete_shop_checkout(
            shop=self.shop_a,
            profile=self.profile,
            payload={
                "kind": "sale",
                "login_code": "840031",
                "payment_method": "cash",
                "lines": [{"id": item.pk, "qty": 1, "price": "0"}],
            },
        )

        request = RequestFactory().get(
            "/it-support/analytics/items/",
            {"range": "day", "date": timezone.localdate().isoformat()},
        )
        request.user = self.user
        context = build_analytics_page(
            profile=self.profile, request=request, section_slug="items"
        )
        names = {
            row[0]
            for table in context["page"]["tables"]
            for row in table["rows"]
        }
        self.assertIn("FREE GIFT", names)

    def test_sold_item_counts_in_analytics_after_flag_off(self):
        from django.test import RequestFactory
        from django.utils import timezone
        from employees.analytics_services import build_analytics_page
        from items.models import ShopItemPrice, ShopStock
        from items.services import create_item
        from shops.models import ShopDaySession
        from shops.services import complete_shop_checkout

        item = create_item(
            self.profile,
            {
                "category": "DRINKS",
                "name": "COUNTED 500ML",
                "description": "",
                "minimum_selling_price": "80",
                "shop_price": "120",
                "pricing_mode": "single",
            },
            {},
        )
        ShopDaySession.objects.create(shop=self.shop_a, opened_by=self.profile)
        ShopStock.objects.create(shop=self.shop_a, item=item, quantity=10)

        complete_shop_checkout(
            shop=self.shop_a,
            profile=self.profile,
            payload={
                "kind": "sale",
                "login_code": "840031",
                "payment_method": "cash",
                "lines": [{"id": item.pk, "qty": 2, "price": "120"}],
            },
        )

        # Flagging the item not-sold afterwards must not erase the recorded sale.
        ShopItemPrice.objects.filter(item=item, shop=self.shop_a).update(
            is_sold=False
        )

        request = RequestFactory().get(
            "/it-support/analytics/items/",
            {"range": "day", "date": timezone.localdate().isoformat()},
        )
        request.user = self.user
        context = build_analytics_page(
            profile=self.profile, request=request, section_slug="items"
        )
        names = {
            row[0]
            for table in context["page"]["tables"]
            for row in table["rows"]
        }
        self.assertIn("COUNTED 500ML", names)


class ItemPriceListTests(TestCase):
    def setUp(self):
        from items.models import Item, ShopItemPrice

        self.password = "price-list-pass"
        self.user = User.objects.create_user(
            username="840033",
            password=self.password,
            email="price-list@test.local",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840033",
            phone_country_code="+254",
            phone_number="700000963",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="PRICE LIST SHOP",
            location="NAIROBI",
            email="price-list@test.local",
            phone_number="0700000963",
            login_code="840133",
            password_hash="x",
            created_by=self.profile,
        )
        self.item = Item.objects.create(
            category="DRINKS",
            name="JUICE 1L",
            minimum_selling_price=Decimal("80.00"),
            shop_price=Decimal("100.00"),
            use_individual_shop_prices=True,
            created_by=self.profile,
        )
        ShopItemPrice.objects.create(
            shop=self.shop,
            item=self.item,
            price=Decimal("110.00"),
        )

    def test_build_item_price_list_includes_min_and_shop_prices(self):
        from items.services import build_item_price_list_document

        document = build_item_price_list_document(shops=[self.shop])
        rows = [
            row
            for group in document["categories"]
            for row in group["rows"]
            if row["name"] == "JUICE 1L"
        ]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["min_price"], "80.00")
        self.assertEqual(rows[0]["shop_price"], "110.00")

    def test_price_list_page_and_pdf_download(self):
        from django.urls import reverse

        self.client.login(username="840033", password=self.password)
        page_url = reverse(
            "employees:item_management_price_list",
            kwargs={"role_segment": "it-support"},
        )
        page = self.client.get(page_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "JUICE 1L")
        self.assertContains(page, "Min price")
        self.assertContains(page, "Shop price")

        pdf = self.client.get(page_url, {"download": "1"})
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertIn("item-price-list-", pdf["Content-Disposition"])
        self.assertTrue(pdf.content.startswith(b"%PDF"))

    def test_item_management_shows_download_price_list(self):
        self.client.login(username="840033", password=self.password)
        response = self.client.get("/it-support/item-management/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Download price list")
        self.assertContains(response, "/it-support/item-management/price-list/")


class ItemDeleteWithStockTests(TestCase):
    def setUp(self):
        from items.models import Item

        self.password = "delete-stock-pass"
        self.user = User.objects.create_user(
            username="840051",
            password=self.password,
            email="delete-stock@test.local",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840051",
            phone_country_code="+254",
            phone_number="700000981",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="DELETE STOCK SHOP",
            location="NAIROBI",
            email="delete-stock@test.local",
            phone_number="0700000981",
            login_code="840151",
            password_hash="x",
            created_by=self.profile,
        )
        self.item = Item.objects.create(
            category="DRINKS",
            name="DELETE STOCK ITEM",
            minimum_selling_price=Decimal("80.00"),
            shop_price=Decimal("100.00"),
            created_by=self.profile,
        )
        self.url = "/it-support/item-management/"
        self.client.login(username="840051", password=self.password)

    def _delete(self, item):
        return self.client.post(
            self.url, {"action": "delete", "item_id": item.pk}
        )

    def _suspended_delete(self, item):
        return self.client.post(
            "/it-support/item-management/?mode=suspended",
            {"action": "delete", "item_id": item.pk},
        )

    def test_delete_with_stock_suspends_instead(self):
        from items.models import Item, ShopStock

        ShopStock.objects.create(shop=self.shop, item=self.item, quantity=4)
        response = self._delete(self.item)
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_suspended)
        self.assertTrue(
            ShopStock.objects.filter(item=self.item, shop=self.shop).exists()
        )
        self.assertTrue(Item.objects.filter(pk=self.item.pk).exists())

    def test_delete_always_suspends_first(self):
        from items.models import Item

        response = self._delete(self.item)
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_suspended)
        self.assertTrue(Item.objects.filter(pk=self.item.pk).exists())

    def test_suspended_page_delete_removes_item(self):
        from items.models import Item

        self.item.is_suspended = True
        self.item.save(update_fields=["is_suspended"])
        response = self._suspended_delete(self.item)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Item.objects.filter(pk=self.item.pk).exists())

    def test_suspended_page_delete_force_writes_off_stock(self):
        from decimal import Decimal as D

        from items.models import (
            Item,
            ShopStock,
            StockMovement,
            StockMovementLine,
            StockMovementType,
            StockOutReason,
        )

        ShopStock.objects.create(
            shop=self.shop, item=self.item, quantity=4, average_cost=D("55.00")
        )
        self.item.is_suspended = True
        self.item.save(update_fields=["is_suspended"])
        response = self._suspended_delete(self.item)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Item.objects.filter(pk=self.item.pk).exists())
        self.assertFalse(ShopStock.objects.filter(item_id=self.item.pk).exists())

        movement = StockMovement.objects.get(
            movement_type=StockMovementType.OUT, shop=self.shop
        )
        line = StockMovementLine.objects.get(movement=movement)
        self.assertIsNone(line.item_id)
        self.assertEqual(line.item_name, "DELETE STOCK ITEM")
        self.assertEqual(line.quantity, D("4.000"))
        self.assertEqual(line.unit_cost, D("55.00"))
        self.assertEqual(line.reason, StockOutReason.WASTE)

    def test_suspended_page_delete_all_removes_every_suspended_item(self):
        from items.models import Item, ShopStock, StockMovement, StockMovementType

        other = Item.objects.create(
            category="DRINKS",
            name="SECOND SUSPENDED",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
            is_suspended=True,
        )
        ShopStock.objects.create(shop=self.shop, item=other, quantity=2)
        self.item.is_suspended = True
        self.item.save(update_fields=["is_suspended"])
        active = Item.objects.create(
            category="DRINKS",
            name="STILL ACTIVE",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )

        response = self.client.post(
            "/it-support/item-management/?mode=suspended",
            {"action": "delete_all"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Item.objects.filter(is_suspended=True).exists())
        self.assertTrue(Item.objects.filter(pk=active.pk).exists())
        self.assertEqual(
            StockMovement.objects.filter(movement_type=StockMovementType.OUT).count(),
            1,
        )

    def test_suspended_page_bulk_unsuspend(self):
        from items.models import Item

        other = Item.objects.create(
            category="DRINKS",
            name="SECOND SUSPENDED",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
            is_suspended=True,
        )
        self.item.is_suspended = True
        self.item.save(update_fields=["is_suspended"])
        active = Item.objects.create(
            category="DRINKS",
            name="STILL ACTIVE",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )

        response = self.client.post(
            "/it-support/item-management/?mode=suspended",
            {
                "action": "unsuspend_bulk",
                "item_id": [str(self.item.pk), str(other.pk)],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Item.objects.filter(is_suspended=True).exists())
        active.refresh_from_db()
        self.assertFalse(active.is_suspended)

    def test_suspended_page_bulk_delete_selected_only(self):
        from items.models import Item, ShopStock, StockMovement, StockMovementType

        other = Item.objects.create(
            category="DRINKS",
            name="SECOND SUSPENDED",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
            is_suspended=True,
        )
        keep = Item.objects.create(
            category="DRINKS",
            name="KEEP SUSPENDED",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
            is_suspended=True,
        )
        ShopStock.objects.create(shop=self.shop, item=other, quantity=3)
        self.item.is_suspended = True
        self.item.save(update_fields=["is_suspended"])

        response = self.client.post(
            "/it-support/item-management/?mode=suspended",
            {
                "action": "delete_bulk",
                "item_id": [str(self.item.pk), str(other.pk)],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Item.objects.filter(pk__in=[self.item.pk, other.pk]).exists())
        self.assertTrue(Item.objects.filter(pk=keep.pk).exists())
        self.assertEqual(
            StockMovement.objects.filter(movement_type=StockMovementType.OUT).count(),
            1,
        )

    def test_suspended_page_bulk_delete_empty_selection(self):
        self.item.is_suspended = True
        self.item.save(update_fields=["is_suspended"])

        response = self.client.post(
            "/it-support/item-management/?mode=suspended",
            {"action": "delete_bulk"},
        )
        self.assertEqual(response.status_code, 302)
        from items.models import Item

        self.assertTrue(Item.objects.filter(pk=self.item.pk).exists())

    def test_suspended_page_delete_all_skips_pending_transfer_items(self):
        from items.models import (
            Item,
            StockMovement,
            StockMovementLine,
            StockMovementType,
            StockRequestStatus,
        )

        self.item.is_suspended = True
        self.item.save(update_fields=["is_suspended"])
        movement = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop,
            request_status=StockRequestStatus.PENDING,
            created_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=movement, item=self.item, quantity=2
        )

        response = self.client.post(
            "/it-support/item-management/?mode=suspended",
            {"action": "delete_all"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Item.objects.filter(pk=self.item.pk).exists())

    def test_suspended_page_delete_rejects_active_item(self):
        response = self._suspended_delete(self.item)
        self.assertEqual(response.status_code, 404)
        self.item.refresh_from_db()
        self.assertFalse(self.item.is_suspended)

    def test_delete_with_movement_history_and_no_stock_removes_item(self):
        from items.models import (
            Item,
            StockMovement,
            StockMovementLine,
            StockMovementType,
        )

        movement = StockMovement.objects.create(
            movement_type=StockMovementType.IN,
            shop=self.shop,
            created_by=self.profile,
        )
        line = StockMovementLine.objects.create(
            movement=movement, item=self.item, quantity=3
        )
        self.item.is_suspended = True
        self.item.save(update_fields=["is_suspended"])
        response = self._suspended_delete(self.item)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Item.objects.filter(pk=self.item.pk).exists())
        line.refresh_from_db()
        self.assertIsNone(line.item_id)
        self.assertEqual(line.item_name, "DELETE STOCK ITEM")

    def test_delete_with_pending_transfer_is_blocked(self):
        from items.models import (
            Item,
            StockMovement,
            StockMovementLine,
            StockMovementType,
            StockRequestStatus,
        )

        movement = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop,
            request_status=StockRequestStatus.PENDING,
            created_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=movement, item=self.item, quantity=2
        )
        self.item.is_suspended = True
        self.item.save(update_fields=["is_suspended"])
        response = self._suspended_delete(self.item)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Item.objects.filter(pk=self.item.pk).exists())

    def test_serial_search_excludes_suspended_items(self):
        from items.models import ItemSerial
        from items.services import search_available_serials

        ItemSerial.objects.create(
            item=self.item, shop=self.shop, serial_number="SN-DEL-1"
        )
        results = search_available_serials(
            item_id=self.item.pk, shop_id=self.shop.pk
        )
        self.assertEqual(len(results), 1)

        self.item.is_suspended = True
        self.item.save(update_fields=["is_suspended"])
        self.assertEqual(
            search_available_serials(
                item_id=self.item.pk, shop_id=self.shop.pk
            ),
            [],
        )


class ItemEditAjaxTests(TestCase):
    def setUp(self):
        from items.models import Item

        self.password = "edit-ajax-pass"
        self.user = User.objects.create_user(
            username="840061",
            password=self.password,
            email="edit-ajax@test.local",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840061",
            phone_country_code="+254",
            phone_number="700000991",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="EDIT AJAX SHOP",
            location="NAIROBI",
            email="edit-ajax-shop@test.local",
            phone_number="0700000991",
            login_code="840161",
            password_hash="x",
            created_by=self.profile,
        )
        self.item = Item.objects.create(
            category="DRINKS",
            name="EDIT AJAX ITEM",
            minimum_selling_price=Decimal("80.00"),
            shop_price=Decimal("100.00"),
            created_by=self.profile,
        )
        self.url = "/it-support/item-management/"
        self.client.login(username="840061", password=self.password)

    def _edit(self, **overrides):
        payload = {
            "action": "edit",
            "item_id": self.item.pk,
            "category": "GROCERY",
            "name": "EDIT AJAX ITEM RENAMED",
            "description": "Updated in place",
            "minimum_selling_price": "90",
            "shop_price": "120",
            "pricing_mode": "single",
        }
        payload.update(overrides)
        return self.client.post(
            self.url, payload, HTTP_ACCEPT="application/json"
        )

    def test_ajax_edit_returns_updated_row(self):
        response = self._edit()
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertIn("message", data)
        self.assertEqual(data["item"]["id"], self.item.pk)
        self.assertEqual(data["item"]["name"], "EDIT AJAX ITEM RENAMED")
        self.assertEqual(data["item"]["category"], "GROCERY")
        self.assertEqual(data["item"]["shop_price"], "120.00")
        self.assertIn("shop_price_rows", data["item"])
        self.item.refresh_from_db()
        self.assertEqual(self.item.name, "EDIT AJAX ITEM RENAMED")

    def test_ajax_edit_validation_error_returns_400(self):
        response = self._edit(name="")
        self.assertEqual(response.status_code, 400)
        data = response.json()
        self.assertFalse(data["ok"])
        self.assertTrue(data["errors"])
        self.item.refresh_from_db()
        self.assertEqual(self.item.name, "EDIT AJAX ITEM")

    def test_ajax_edit_missing_item_returns_json_404(self):
        response = self._edit(item_id="999999")
        self.assertEqual(response.status_code, 404)
        data = response.json()
        self.assertFalse(data["ok"])
        self.assertEqual(data["code"], "item_missing")
        self.assertEqual(data["item_id"], "999999")

    def test_ajax_edit_blank_item_id_returns_json_404(self):
        # Previously a blank/garbage id leaked a ValueError 500.
        response = self._edit(item_id="")
        self.assertEqual(response.status_code, 404)
        self.assertFalse(response.json()["ok"])


class ItemBulkImageTests(TestCase):
    def setUp(self):
        from items.models import Item

        self.password = "bulk-img-pass"
        self.user = User.objects.create_user(
            username="840071",
            password=self.password,
            email="bulk-img@test.local",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840071",
            phone_country_code="+254",
            phone_number="700000992",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.item_a = Item.objects.create(
            category="DRINKS",
            name="BULK DRINK A",
            minimum_selling_price=Decimal("50.00"),
            shop_price=Decimal("80.00"),
            created_by=self.profile,
        )
        self.item_b = Item.objects.create(
            category="DRINKS",
            name="BULK DRINK B",
            minimum_selling_price=Decimal("60.00"),
            shop_price=Decimal("90.00"),
            created_by=self.profile,
        )
        self.item_c = Item.objects.create(
            category="SNACKS",
            name="BULK SNACK",
            minimum_selling_price=Decimal("20.00"),
            shop_price=Decimal("35.00"),
            created_by=self.profile,
        )
        self.url = "/it-support/item-management/?mode=images"
        self.client.login(username="840071", password=self.password)

    def _upload(self, name="bulk.jpg", content_type="image/jpeg"):
        from django.core.files.uploadedfile import SimpleUploadedFile

        return SimpleUploadedFile(
            name, b"\xff\xd8\xff\xd9\x00\x02", content_type=content_type
        )

    def test_images_page_lists_items_grouped_by_category(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "BULK DRINK A")
        self.assertContains(response, "BULK DRINK B")
        self.assertContains(response, "BULK SNACK")
        self.assertContains(response, 'name="apply_scope"')
        self.assertContains(response, 'name="item_id"')

    def test_item_management_page_links_to_images_mode(self):
        response = self.client.get("/it-support/item-management/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "mode=images")

    def test_bulk_update_applies_image_to_selected_items(self):
        response = self.client.post(
            self.url,
            {
                "action": "update_images",
                "apply_scope": "items",
                "item_id": [str(self.item_a.pk), str(self.item_b.pk)],
                "image": self._upload(),
            },
        )
        self.assertEqual(response.status_code, 302)
        for item in (self.item_a, self.item_b, self.item_c):
            item.refresh_from_db()
        self.assertTrue(self.item_a.image)
        self.assertTrue(self.item_b.image)
        self.assertFalse(self.item_c.image)
        # Each item stores its own copy so later replaces can't break siblings.
        self.assertNotEqual(self.item_a.image.name, self.item_b.image.name)

    def test_bulk_update_applies_image_to_whole_category(self):
        response = self.client.post(
            self.url,
            {
                "action": "update_images",
                "apply_scope": "category",
                "category": "DRINKS",
                "image": self._upload(),
            },
        )
        self.assertEqual(response.status_code, 302)
        for item in (self.item_a, self.item_b, self.item_c):
            item.refresh_from_db()
        self.assertTrue(self.item_a.image)
        self.assertTrue(self.item_b.image)
        self.assertFalse(self.item_c.image)

    def test_bulk_update_replaces_existing_image_and_removes_old_file(self):
        first = self._upload(name="first.jpg")
        self.item_a.image = first
        self.item_a.save(update_fields=["image"])
        old_name = self.item_a.image.name

        response = self.client.post(
            self.url,
            {
                "action": "update_images",
                "apply_scope": "items",
                "item_id": [str(self.item_a.pk)],
                "image": self._upload(),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.item_a.refresh_from_db()
        self.assertTrue(self.item_a.image)
        self.assertNotEqual(self.item_a.image.name, old_name)
        self.assertFalse(self.item_a.image.storage.exists(old_name))

    def test_bulk_update_requires_image_and_items(self):
        response = self.client.post(
            self.url,
            {
                "action": "update_images",
                "apply_scope": "items",
                "item_id": [str(self.item_a.pk)],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.item_a.refresh_from_db()
        self.assertFalse(self.item_a.image)

        response = self.client.post(
            self.url,
            {
                "action": "update_images",
                "apply_scope": "items",
                "image": self._upload(),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.item_a.refresh_from_db()
        self.assertFalse(self.item_a.image)

    def test_bulk_update_rejects_non_image_upload(self):
        response = self.client.post(
            self.url,
            {
                "action": "update_images",
                "apply_scope": "items",
                "item_id": [str(self.item_a.pk)],
                "image": self._upload(
                    name="bulk.txt", content_type="text/plain"
                ),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.item_a.refresh_from_db()
        self.assertFalse(self.item_a.image)

    def test_bulk_update_writes_activity_events(self):
        from items.models import ItemActivityEvent, ItemActivityKind

        self.client.post(
            self.url,
            {
                "action": "update_images",
                "apply_scope": "items",
                "item_id": [str(self.item_a.pk), str(self.item_b.pk)],
                "image": self._upload(),
            },
        )
        events = ItemActivityEvent.objects.filter(
            kind=ItemActivityKind.EDITED,
            item__in=[self.item_a, self.item_b],
        )
        self.assertEqual(events.count(), 2)
        self.assertTrue(
            all("image" in (event.detail or "") for event in events)
        )


class ItemActivityAuditTests(TestCase):
    def setUp(self):
        self.password = "activity-pass"
        self.user = User.objects.create_user(
            username="840041",
            password=self.password,
            email="item-activity@test.local",
            first_name="Audit",
            last_name="User",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840041",
            phone_country_code="+254",
            phone_number="700000971",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop_a = Shop.objects.create(
            name="AUDIT SHOP A",
            location="NAIROBI",
            email="audit-a@test.local",
            phone_number="0700000971",
            login_code="840141",
            password_hash="x",
            created_by=self.profile,
        )
        self.shop_b = Shop.objects.create(
            name="AUDIT SHOP B",
            location="KISUMU",
            email="audit-b@test.local",
            phone_number="0700000972",
            login_code="840142",
            password_hash="x",
            created_by=self.profile,
        )

    def test_create_edit_suspend_delete_write_activity_events(self):
        from items.models import ItemActivityEvent, ItemActivityKind
        from items.services import create_item, delete_item, toggle_item_suspended, update_item

        item = create_item(
            self.profile,
            {
                "category": "DRINKS",
                "name": "SODA AUDIT",
                "description": "",
                "minimum_selling_price": "100",
                "shop_price": "150",
                "pricing_mode": "single",
            },
            {},
        )
        self.assertTrue(
            ItemActivityEvent.objects.filter(
                item=item, kind=ItemActivityKind.REGISTERED, actor=self.profile
            ).exists()
        )

        update_item(
            item,
            {
                "category": "DRINKS",
                "name": "SODA AUDIT XL",
                "description": "",
                "minimum_selling_price": "100",
                "shop_price": "160",
                "pricing_mode": "single",
            },
            {},
            actor=self.profile,
            editable_shop_ids={self.shop_a.pk},
        )
        edited = ItemActivityEvent.objects.filter(
            item=item, kind=ItemActivityKind.EDITED, actor=self.profile
        ).latest("pk")
        self.assertIn("name", edited.detail.lower())

        toggle_item_suspended(item, actor=self.profile)
        self.assertTrue(
            ItemActivityEvent.objects.filter(
                item=item, kind=ItemActivityKind.SUSPENDED, actor=self.profile
            ).exists()
        )

        delete_item(item, actor=self.profile)
        deleted = ItemActivityEvent.objects.filter(
            kind=ItemActivityKind.DELETED, actor=self.profile, item_name="SODA AUDIT XL"
        ).latest("pk")
        self.assertIsNone(deleted.item_id)

    def test_activity_audits_page_filters_by_employee_and_period(self):
        from django.utils import timezone

        from items.activity_audit import log_item_activity
        from items.models import ItemActivityKind

        now = timezone.now()
        log_item_activity(
            kind=ItemActivityKind.REGISTERED,
            actor=self.profile,
            item_name="FILTER ITEM",
            item_category="TOOLS",
            detail="Registered item",
            shop_ids=[self.shop_a.pk],
            occurred_at=now,
        )
        other_user = User.objects.create_user(
            username="840042",
            password="x",
            email="other-activity@test.local",
            is_active=True,
        )
        other = EmployeeProfile.objects.create(
            user=other_user,
            employee_id="840042",
            phone_country_code="+254",
            phone_number="700000973",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        log_item_activity(
            kind=ItemActivityKind.EDITED,
            actor=other,
            item_name="OTHER ITEM",
            item_category="TOOLS",
            detail="Updated name",
            shop_ids=[self.shop_b.pk],
            occurred_at=now,
        )

        self.client.login(username="840041", password=self.password)
        response = self.client.get(
            "/it-support/item-management/",
            {
                "mode": "activity-audits",
                "range": "day",
                "date": timezone.localdate().isoformat(),
                "employee_id": self.profile.pk,
                "shop_id": self.shop_a.pk,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Activity analytics")
        self.assertContains(response, "FILTER ITEM")
        self.assertNotContains(response, "OTHER ITEM")
        self.assertContains(response, "Activity analytics")


class StockActivityAnalyticsTests(TestCase):
    def setUp(self):
        from items.models import Item

        self.password = "stock-act-pass"
        self.user = User.objects.create_user(
            username="840051",
            password=self.password,
            email="stock-activity@test.local",
            first_name="Stock",
            last_name="Audit",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840051",
            phone_country_code="+254",
            phone_number="700000981",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="STOCK ACT SHOP",
            location="NAIROBI",
            email="stock-act@test.local",
            phone_number="0700000981",
            login_code="840151",
            password_hash="x",
            created_by=self.profile,
        )
        self.item = Item.objects.create(
            category="TOOLS",
            name="STOCK ACT ITEM",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )

    def test_stock_activity_page_lists_movements_and_filters(self):
        from django.utils import timezone

        from items.models import StockMovement, StockMovementLine, StockMovementType
        from items.stock_activity_audit import build_stock_activity_audits

        movement = StockMovement.objects.create(
            movement_type=StockMovementType.IN,
            shop=self.shop,
            created_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=movement,
            item=self.item,
            quantity=3,
        )
        other_user = User.objects.create_user(
            username="840052",
            password="x",
            email="stock-other@test.local",
            is_active=True,
        )
        other = EmployeeProfile.objects.create(
            user=other_user,
            employee_id="840052",
            phone_country_code="+254",
            phone_number="700000982",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        StockMovement.objects.create(
            movement_type=StockMovementType.OUT,
            shop=self.shop,
            created_by=other,
        )

        page = build_stock_activity_audits(
            profile=self.profile,
            shops=[self.shop],
            employee_id=self.profile.pk,
            kind="in",
        )
        self.assertEqual(page["event_count"], 1)
        self.assertIn("Stock In", page["rows"][0]["kind_label"])

        self.client.login(username="840051", password=self.password)
        response = self.client.get(
            "/it-support/stock-management/",
            {
                "mode": "activity-audits",
                "range": "day",
                "date": timezone.localdate().isoformat(),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Activity analytics")
        self.assertContains(response, "STOCK ACT SHOP")


class ShopStoreAnalyticsTests(TestCase):
    """Shop store analytics — trade-out usage per item at buying price,
    rolled up per supplier (amount supposed to be given to suppliers)."""

    def setUp(self):
        from items.models import Item

        self.password = "shop-analytics-pass"
        self.user = User.objects.create_user(
            username="840071",
            password=self.password,
            email="shop-analytics@test.local",
            first_name="Shop",
            last_name="Analytics",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840071",
            phone_country_code="+254",
            phone_number="700000991",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_STORE_MANAGER,
        )
        self.shop = Shop.objects.create(
            name="ANALYTICS SHOP",
            location="NAIROBI",
            email="shop-analytics-shop@test.local",
            phone_number="0700000991",
            login_code="840171",
            password_hash="x",
            created_by=self.profile,
        )
        self.shop.assigned_employees.add(self.profile)
        self.item = Item.objects.create(
            category="TOOLS",
            name="ANALYTICS ITEM",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        self.item_b = Item.objects.create(
            category="TOOLS",
            name="ORPHAN ITEM",
            minimum_selling_price=Decimal("5.00"),
            shop_price=Decimal("8.00"),
            created_by=self.profile,
        )

    def _seed_movements(self):
        from items.models import (
            StockMovement,
            StockMovementLine,
            StockMovementType,
            StockOutReason,
        )

        stock_in = StockMovement.objects.create(
            movement_type=StockMovementType.IN,
            shop=self.shop,
            created_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=stock_in,
            item=self.item,
            quantity=10,
            buying_price=Decimal("8.50"),
            supplier_name="ACME SUPPLIES",
            supplier_phone_country_code="+254",
            supplier_phone_number="700111222",
        )
        trade_out = StockMovement.objects.create(
            movement_type=StockMovementType.OUT,
            shop=self.shop,
            created_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=trade_out,
            item=self.item,
            quantity=2,
            unit_cost=Decimal("8.50"),
            reason=StockOutReason.TRADE_OUT,
        )
        StockMovementLine.objects.create(
            movement=trade_out,
            item=self.item_b,
            quantity=3,
            unit_cost=Decimal("4.00"),
            reason=StockOutReason.TRADE_OUT,
        )
        # A waste stock-out must not count as trade-out usage.
        StockMovementLine.objects.create(
            movement=trade_out,
            item=self.item_b,
            quantity=5,
            unit_cost=Decimal("4.00"),
            reason=StockOutReason.WASTE,
        )
        return stock_in, trade_out

    def test_builder_groups_trade_outs_by_item_and_supplier(self):
        from datetime import timedelta

        from django.utils import timezone

        from items.views import _build_shop_store_analytics

        self._seed_movements()
        end = timezone.now() + timedelta(minutes=1)
        start = end - timedelta(days=1)
        page = _build_shop_store_analytics(
            shop_ids=[self.shop.pk], start=start, end=end, role=self.profile.role
        )
        rows = {row["name"]: row for row in page["trade_item_rows"]}
        self.assertEqual(rows["ANALYTICS ITEM"]["quantity_label"], "2")
        self.assertEqual(rows["ANALYTICS ITEM"]["value_label"], "17")
        self.assertEqual(rows["ANALYTICS ITEM"]["supplier"], "ACME SUPPLIES")
        self.assertEqual(rows["ORPHAN ITEM"]["quantity_label"], "3")
        self.assertEqual(rows["ORPHAN ITEM"]["value_label"], "12")
        self.assertEqual(rows["ORPHAN ITEM"]["supplier"], "")

        suppliers = {row["name"]: row for row in page["trade_supplier_rows"]}
        self.assertEqual(suppliers["ACME SUPPLIES"]["value_label"], "17")
        self.assertEqual(
            suppliers["Supplier not recorded"]["value_label"], "12"
        )
        self.assertEqual(page["trade_totals"]["value_label"], "29")
        self.assertEqual(page["trade_totals"]["items"], 2)
        self.assertEqual(page["trade_totals"]["suppliers"], 1)

    def test_builder_includes_shelf_trade_outs(self):
        from datetime import timedelta

        from django.utils import timezone

        from items.models import (
            ShelfItem,
            ShelfStockMovement,
            ShelfStockMovementType,
            StockOutReason,
        )
        from items.views import _build_shop_store_analytics

        self._seed_movements()
        shelf_item = ShelfItem.objects.create(
            shop=self.shop,
            name="GAS CYLINDER",
            quantity=20,
        )
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=10,
            balance_after=10,
            buying_price=Decimal("3.00"),
            supplier_name="SHELF SUPPLIER",
            supplier_phone="0712000222",
        )
        # Second batch at a higher price — the 12-unit trade out draws
        # the cheap batch first (FIFO): 10×3.00 + 2×6.00 = 42.
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=10,
            balance_after=20,
            buying_price=Decimal("6.00"),
        )
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.OUT,
            quantity=12,
            balance_after=8,
            reason=StockOutReason.TRADE_OUT,
            supplier_name="JOHN COLLECTOR",
            supplier_phone="0712000111",
        )
        # The recorded trade person wins over the stock-in supplier.
        shelf_plain = ShelfItem.objects.create(
            shop=self.shop,
            name="CRATE",
            quantity=8,
        )
        ShelfStockMovement.objects.create(
            shelf_item=shelf_plain,
            movement_type=ShelfStockMovementType.IN,
            quantity=8,
            balance_after=8,
            buying_price=Decimal("5.00"),
            supplier_name="SHELF SUPPLIER",
            supplier_phone="0712000222",
        )
        ShelfStockMovement.objects.create(
            shelf_item=shelf_plain,
            movement_type=ShelfStockMovementType.OUT,
            quantity=2,
            balance_after=6,
            reason=StockOutReason.TRADE_OUT,
        )

        end = timezone.now() + timedelta(minutes=1)
        start = end - timedelta(days=1)
        page = _build_shop_store_analytics(
            shop_ids=[self.shop.pk], start=start, end=end, role=self.profile.role
        )
        rows = {row["name"]: row for row in page["trade_item_rows"]}
        self.assertTrue(rows["GAS CYLINDER"]["is_shelf"])
        self.assertEqual(rows["GAS CYLINDER"]["quantity_label"], "12")
        self.assertEqual(rows["GAS CYLINDER"]["value_label"], "42")
        self.assertEqual(rows["GAS CYLINDER"]["avg_price_label"], "3.50")
        self.assertEqual(rows["GAS CYLINDER"]["supplier"], "SHELF SUPPLIER")
        self.assertEqual(rows["CRATE"]["quantity_label"], "2")
        self.assertEqual(rows["CRATE"]["value_label"], "10")
        self.assertEqual(rows["CRATE"]["supplier"], "SHELF SUPPLIER")

        suppliers = {row["name"]: row for row in page["trade_supplier_rows"]}
        # The trade-out receiver is not the supplier — the supplier is
        # the name/phone recorded at stock-in.
        self.assertNotIn("JOHN COLLECTOR", suppliers)
        self.assertEqual(suppliers["SHELF SUPPLIER"]["value_label"], "52")

        # The shelf matrix's cost column is the FIFO price of the oldest
        # batch still on the shelf — after the 12-unit trade out the
        # remaining 8 units are all from the second (6.00) batch.
        from items.views import _shelf_view_matrix

        cells = {
            row["name"]: cell
            for group in _shelf_view_matrix([self.shop])
            for row in group["items"]
            for cell in row["cells"]
            if cell
        }
        self.assertEqual(
            cells["GAS CYLINDER"]["unit_cost"], Decimal("6.00")
        )
        self.assertEqual(
            cells["GAS CYLINDER"]["unit_cost_display"], "6"
        )

    def test_page_renders_and_sidebar_links_it(self):
        from django.utils import timezone

        self._seed_movements()
        self.client.login(username="840071", password=self.password)
        response = self.client.get(
            "/shop-store-manager/stock-management/",
            {
                "mode": "shop-analytics",
                "range": "day",
                "date": timezone.localdate().isoformat(),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Shop store analytics")
        self.assertContains(response, "ANALYTICS ITEM")
        self.assertContains(response, "ACME SUPPLIES")
        self.assertContains(response, "Supplier not recorded")
        # The focused analytics page keeps the minimal sidebar.
        self.assertEqual(response.context["page_sidebar"]["primary"], [])


class ItSupportItemStockPagesTests(TestCase):
    """IT support stock pages are item-stock only — shelf stock lives on the
    Shelf stock management tab (mode=view&tab=shelf)."""

    def setUp(self):
        from items.models import Item
        from shops.models import CompanyPosSettings, ShopPosSettings
        from shops.services import _invalidate_pos_settings_cache

        self.password = "it-stock-pass"
        self.user = User.objects.create_user(
            username="840061",
            password=self.password,
            email="it-stock@test.local",
            first_name="IT",
            last_name="STOCK",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840061",
            phone_country_code="+254",
            phone_number="700000982",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="IT STOCK SHOP",
            location="NAIROBI",
            email="it-stock-shop@test.local",
            phone_number="0700000982",
            login_code="840161",
            password_hash="x",
            created_by=self.profile,
        )
        self.shop_b = Shop.objects.create(
            name="IT STOCK SHOP B",
            location="MOMBASA",
            email="it-stock-shop-b@test.local",
            phone_number="0700000983",
            login_code="840162",
            password_hash="x",
            created_by=self.profile,
        )
        self.item = Item.objects.create(
            category="TOOLS",
            name="IT STOCK ITEM",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        CompanyPosSettings.objects.update_or_create(
            pk=1, defaults={"enable_shelf_mode": False}
        )
        ShopPosSettings.objects.filter(shop=self.shop).delete()
        _invalidate_pos_settings_cache()
        self.url = "/it-support/stock-management/"
        self.client.force_login(self.user)

    def _labels(self, response):
        return [
            item["label"] for item in response.context["page_sidebar"]["primary"]
        ]

    def _shelf_item(self):
        from items.models import ShelfItem

        return ShelfItem.objects.create(
            shop=self.shop,
            name="IT SHELF WIDGET",
            unit="BAGS",
            quantity=Decimal("8"),
            created_by=self.profile,
        )

    def test_view_sidebar_labels_are_item_stock_specific(self):
        page = self.client.get(self.url, {"mode": "view"})
        self.assertEqual(page.status_code, 200)
        labels = self._labels(page)
        self.assertIn("Item stock", labels)
        self.assertIn("Item stock movement", labels)
        self.assertIn("Item stock report", labels)
        # The in / out / transfer links collapse into the single "Item stock"
        # entry — the page's own "Do with stock" switcher carries the flows.
        self.assertNotIn("Item stock in", labels)
        self.assertNotIn("Item stock out", labels)
        self.assertNotIn("Item stock transfer", labels)
        self.assertNotIn("Current Stock", labels)
        self.assertNotIn("Stock In", labels)
        self.assertNotIn("Stock Out", labels)
        self.assertNotIn("Shelf stock", labels)

    def test_item_action_tabs_switch_flows(self):
        page = self.client.get(self.url, {"mode": "view"})
        self.assertEqual(page.status_code, 200)
        tabs = {tab["key"]: tab for tab in page.context["item_action_tabs"]}
        self.assertEqual(set(tabs), {"view", "in", "out", "request", "trade"})
        for tab in tabs.values():
            self.assertNotIn("tab=shelf", tab["url"])
        self.assertIn("mode=in", tabs["in"]["url"])
        self.assertIn("mode=out", tabs["out"]["url"])
        self.assertIn("mode=request", tabs["request"]["url"])
        self.assertIn("mode=request", tabs["trade"]["url"])
        self.assertIn("flow=trade_out", tabs["trade"]["url"])
        self.assertTrue(tabs["view"]["active"])
        self.assertFalse(tabs["in"]["active"])
        self.assertContains(page, 'data-stock-action-nav')
        self.assertContains(page, ">Current stock<")

        # The same switcher renders on the action pages with the right tab
        # highlighted, and the collapsed sidebar link stays active.
        in_page = self.client.get(self.url, {"mode": "in"})
        in_tabs = {
            tab["key"]: tab for tab in in_page.context["item_action_tabs"]
        }
        self.assertTrue(in_tabs["in"]["active"])
        self.assertContains(in_page, 'data-stock-action-nav')
        items = {
            item["label"]: item
            for item in in_page.context["page_sidebar"]["primary"]
        }
        self.assertTrue(items["Item stock"]["active"])

    def test_view_page_hides_shelf_panel_but_shelf_tab_still_works(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()

        item_page = self.client.get(
            self.url, {"mode": "view", "shop_id": self.shop.pk}
        )
        self.assertEqual(item_page.status_code, 200)
        self.assertNotContains(item_page, "IT SHELF WIDGET")

        shelf_page = self.client.get(
            self.url,
            {"mode": "view", "shop_id": self.shop.pk, "tab": "shelf"},
        )
        self.assertEqual(shelf_page.status_code, 200)
        self.assertContains(shelf_page, "IT SHELF WIDGET")

    def test_shelf_only_shop_shows_placeholder_not_shelf_panel(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        self._shelf_item()

        page = self.client.get(
            self.url, {"mode": "in", "shop_id": self.shop.pk}
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(
            page, "This shop tracks shelf stock instead of item stock."
        )
        self.assertNotContains(page, "IT SHELF WIDGET")

    def test_movements_page_skips_shelf_report(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        self._shelf_item()

        page = self.client.get(
            self.url,
            {
                "mode": "movements",
                "range": "day",
                "date": timezone.localdate().isoformat(),
                "shop_id": self.shop.pk,
            },
        )
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Shelf stock movement")
        self.assertNotContains(page, "IT SHELF WIDGET")

    def test_shelf_tab_sidebar_uses_shelf_labels(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()

        page = self.client.get(self.url, {"mode": "view", "tab": "shelf"})
        self.assertEqual(page.status_code, 200)
        labels = self._labels(page)
        self.assertIn("Shelf stock", labels)
        self.assertIn("Shelf stock movement", labels)
        self.assertIn("Shelf stock report", labels)
        # The in / out / transfer / trade links collapse into the single
        # "Shelf stock" entry — the page's own tab bar switches flows.
        self.assertNotIn("Shelf stock in", labels)
        self.assertNotIn("Shelf stock out", labels)
        self.assertNotIn("Shelf stock transfer", labels)
        self.assertNotIn("Shelf stock trade", labels)
        self.assertNotIn("Serials", labels)
        self.assertNotIn("Item stock", labels)
        self.assertNotIn("Item stock in", labels)
        self.assertNotIn("Item stock out", labels)
        self.assertNotIn("Item stock transfer", labels)
        self.assertNotIn("Item stock movement", labels)
        self.assertNotIn("Item stock report", labels)

    def test_shelf_tab_action_tabs_switch_flows(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()

        page = self.client.get(self.url, {"mode": "view", "tab": "shelf"})
        self.assertEqual(page.status_code, 200)
        hrefs = {
            item["label"]: item.get("href", "")
            for item in page.context["page_sidebar"]["primary"]
        }
        self.assertIn("tab=shelf", hrefs["Shelf stock"])
        self.assertIn("tab=shelf", hrefs["Shelf stock movement"])
        self.assertIn("tab=shelf", hrefs["Shelf stock report"])

        tabs = {tab["key"]: tab for tab in page.context["shelf_action_tabs"]}
        self.assertEqual(
            set(tabs), {"view", "in", "out", "request", "trade"}
        )
        for key, tab in tabs.items():
            self.assertIn("tab=shelf", tab["url"], key)
        self.assertIn("mode=in", tabs["in"]["url"])
        self.assertIn("mode=out", tabs["out"]["url"])
        self.assertIn("mode=request", tabs["request"]["url"])
        self.assertIn("mode=request", tabs["trade"]["url"])
        self.assertIn("flow=trade_out", tabs["trade"]["url"])
        self.assertTrue(tabs["view"]["active"])
        self.assertFalse(tabs["in"]["active"])

        # The same switcher renders on the action pages with the right tab
        # highlighted.
        in_page = self.client.get(self.url, {"mode": "in", "tab": "shelf"})
        in_tabs = {
            tab["key"]: tab
            for tab in in_page.context["shelf_action_tabs"]
        }
        self.assertTrue(in_tabs["in"]["active"])
        self.assertFalse(in_tabs["view"]["active"])

    def test_shelf_trade_flow_marks_trade_tab_active(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()

        page = self.client.get(
            self.url,
            {"mode": "request", "tab": "shelf", "flow": "trade_out"},
        )
        self.assertEqual(page.status_code, 200)
        items = {
            item["label"]: item
            for item in page.context["page_sidebar"]["primary"]
        }
        # The collapsed "Shelf stock" sidebar link stays active on every
        # shelf workspace page.
        self.assertTrue(items["Shelf stock"]["active"])

        tabs = {
            tab["key"]: tab for tab in page.context["shelf_action_tabs"]
        }
        self.assertTrue(tabs["trade"]["active"])
        self.assertFalse(tabs["request"]["active"])

    def test_shelf_tab_stock_in_shows_shelf_panel_only(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()

        # No shop picked: the all-shops shelf panel renders, no item catalog.
        page = self.client.get(self.url, {"mode": "in", "tab": "shelf"})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "IT SHELF WIDGET")
        self.assertNotContains(page, "data-stock-catalog-api")

        # Shelf-mode shop picked: the shelf panel renders its shelf items
        # exactly once — the trailing both-shops append must not repeat it.
        page = self.client.get(
            self.url,
            {"mode": "in", "tab": "shelf", "shop_id": self.shop.pk},
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "IT SHELF WIDGET")
        self.assertContains(page, "Shelf stock in")
        self.assertEqual(
            page.content.decode().count('aria-label="Shelf items"'), 1
        )

    def test_shelf_tab_view_lists_shop_column_matrix(self):
        from items.models import ShelfItem
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()
        ShelfItem.objects.create(
            shop=self.shop_b,
            name="IT SHELF WIDGET",
            unit="BAGS",
            quantity=Decimal("4"),
            created_by=self.profile,
        )
        ShelfItem.objects.create(
            shop=self.shop_b,
            name="IT SHELF GADGET",
            unit="PCS",
            quantity=Decimal("2"),
            created_by=self.profile,
        )

        page = self.client.get(self.url, {"mode": "view", "tab": "shelf"})
        self.assertEqual(page.status_code, 200)
        # Shop columns + total, same shape as the item stock matrix.
        self.assertContains(page, 'class="stock-matrix')
        self.assertContains(page, "IT STOCK SHOP")
        self.assertContains(page, "IT STOCK SHOP B")
        self.assertContains(page, "IT SHELF WIDGET")
        self.assertContains(page, "IT SHELF GADGET")
        self.assertContains(page, ">Total<")
        # No item-catalog surface on the shelf tab — the register modal's
        # trade-out portions picker is the only catalog reference allowed.
        self.assertNotContains(page, "data-stock-catalog-api")
        import re

        body = re.sub(
            r'<datalist[^>]*data-portion-source[^>]*>.*?</datalist>',
            "",
            page.content.decode(),
            flags=re.S,
        )
        body = re.sub(
            r'<option value="\d+">[^<]*</option>',
            "",
            body,
        )
        self.assertNotIn("IT STOCK ITEM", body)

        groups = page.context["shelf_matrix_groups"]
        rows = [row for group in groups for row in group["items"]]
        widget = next(row for row in rows if row["name"] == "IT SHELF WIDGET")
        self.assertEqual(widget["total"], Decimal("12"))
        self.assertEqual(len(widget["cells"]), 2)

        # A picked shop narrows the matrix to one column.
        page = self.client.get(
            self.url,
            {"mode": "view", "tab": "shelf", "shop_id": self.shop_b.pk},
        )
        self.assertEqual(page.status_code, 200)
        self.assertEqual(len(page.context["shelf_matrix_shops"]), 1)
        self.assertContains(page, "IT SHELF GADGET")

    def test_shelf_tab_movements_uses_shelf_report(self):
        from items.models import ShelfStockMovement, ShelfStockMovementType
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        shelf_item = self._shelf_item()
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=Decimal("8"),
            balance_after=Decimal("8"),
            created_by=self.profile,
        )

        page = self.client.get(
            self.url,
            {
                "mode": "movements",
                "range": "day",
                "date": timezone.localdate().isoformat(),
                "shop_id": self.shop.pk,
                "tab": "shelf",
            },
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Shelf stock movement")
        self.assertContains(page, "IT SHELF WIDGET")
        # The focused movements page keeps the minimal shelf sidebar.
        items = {
            item["label"]: item
            for item in page.context["page_sidebar"]["primary"]
        }
        self.assertEqual(
            set(items), {"Shelf stock movement", "Recent shelf changes"}
        )
        self.assertTrue(items["Shelf stock movement"]["active"])
        self.assertFalse(items["Recent shelf changes"]["active"])

    def test_shelf_tab_movements_print_and_estimate(self):
        from items.models import ShelfStockMovement, ShelfStockMovementType
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        shelf_item = self._shelf_item()
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=Decimal("8"),
            balance_after=Decimal("8"),
            created_by=self.profile,
        )
        params = {
            "mode": "movements",
            "range": "day",
            "date": timezone.localdate().isoformat(),
            "shop_id": self.shop.pk,
            "tab": "shelf",
        }

        # The page exposes the print popup and a Print trigger.
        page = self.client.get(self.url, params)
        self.assertContains(page, 'data-modal="print-receipts"')
        self.assertContains(page, 'data-modal-open="print-receipts"')
        self.assertContains(page, 'data-receipts-print-url="/it-support/stock-management/"')

        # ?paper=a4/80/58 render the print sheet instead of the workspace page.
        for paper, body_class in (
            ("a4", "paper-a4"),
            ("80", "paper-80"),
            ("58", "paper-58"),
        ):
            sheet = self.client.get(self.url, {**params, "paper": paper})
            self.assertEqual(sheet.status_code, 200)
            self.assertContains(sheet, body_class)
            self.assertContains(sheet, "IT SHELF WIDGET")
            self.assertContains(sheet, "Summary by item")
            self.assertContains(sheet, "Activity details")

        # ?estimate=1 answers the modal's A4 page-count JSON.
        estimate = self.client.get(self.url, {**params, "estimate": "1"})
        self.assertEqual(estimate.status_code, 200)
        payload = estimate.json()
        self.assertTrue(payload["ok"])
        self.assertGreaterEqual(payload["a4_page_estimate"], 1)
        self.assertEqual(payload["receipt_count"], 1)
        self.assertEqual(payload["count_label"], "movement")

        # ?download=1 still streams the PDF.
        pdf = self.client.get(self.url, {**params, "download": "1"})
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")

    def test_shelf_tab_movements_audit_print_sheet(self):
        from items.models import ShelfStockMovement, ShelfStockMovementType
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        shelf_item = self._shelf_item()
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=Decimal("8"),
            balance_after=Decimal("8"),
            created_by=self.profile,
        )
        sheet = self.client.get(
            self.url,
            {
                "mode": "movements",
                "range": "day",
                "date": timezone.localdate().isoformat(),
                "shop_id": self.shop.pk,
                "tab": "shelf",
                "report_kind": "audit",
                "paper": "a4",
            },
        )
        self.assertEqual(sheet.status_code, 200)
        self.assertContains(sheet, "audit trail")
        self.assertContains(sheet, "Actual qty")
        self.assertNotContains(sheet, "Activity details")

    def test_shelf_tab_report_shows_all_scope_shops(self):
        from items.models import (
            ShelfItem,
            ShelfStockMovement,
            ShelfStockMovementType,
        )
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        widget = self._shelf_item()
        gadget = ShelfItem.objects.create(
            shop=self.shop_b,
            name="IT SHELF GADGET",
            unit="PCS",
            quantity=Decimal("2"),
            created_by=self.profile,
        )
        idle = ShelfItem.objects.create(
            shop=self.shop_b,
            name="IT SHELF IDLE",
            unit="PCS",
            quantity=Decimal("5"),
            created_by=self.profile,
        )
        for shelf_item in (widget, gadget):
            ShelfStockMovement.objects.create(
                shelf_item=shelf_item,
                movement_type=ShelfStockMovementType.REGISTER,
                quantity=shelf_item.quantity,
                balance_after=shelf_item.quantity,
                created_by=self.profile,
            )

        # No shop picked: the report covers every in-scope shelf shop, and
        # the idle item (untouched in the period) stays hidden.
        page = self.client.get(
            self.url,
            {
                "mode": "report",
                "range": "day",
                "date": timezone.localdate().isoformat(),
                "tab": "shelf",
            },
        )
        self.assertEqual(page.status_code, 200)
        report = page.context["shelf_report"]
        self.assertIsNotNone(report)
        self.assertTrue(report["multi_shop"])
        self.assertEqual(
            {row["item"].pk for row in report["rows"]},
            {widget.pk, gadget.pk},
        )
        self.assertContains(page, "IT SHELF WIDGET")
        self.assertContains(page, "IT SHELF GADGET")
        self.assertContains(page, "IT STOCK SHOP B")
        self.assertNotContains(page, "IT SHELF IDLE")

        # A picked shop narrows the report to that shop only.
        page = self.client.get(
            self.url,
            {
                "mode": "report",
                "range": "day",
                "date": timezone.localdate().isoformat(),
                "tab": "shelf",
                "shop_id": self.shop.pk,
            },
        )
        self.assertEqual(page.status_code, 200)
        report = page.context["shelf_report"]
        self.assertFalse(report["multi_shop"])
        self.assertEqual(
            {row["item"].shop_id for row in report["rows"]},
            {self.shop.pk},
        )
        self.assertContains(page, "IT SHELF WIDGET")
        self.assertNotContains(page, "IT SHELF GADGET")

    def test_shelf_tab_report_print_and_estimate(self):
        from items.models import ShelfStockMovement, ShelfStockMovementType
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        shelf_item = self._shelf_item()
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.REGISTER,
            quantity=Decimal("8"),
            balance_after=Decimal("8"),
            created_by=self.profile,
        )
        params = {
            "mode": "report",
            "range": "day",
            "date": timezone.localdate().isoformat(),
            "shop_id": self.shop.pk,
            "tab": "shelf",
        }

        # The page exposes the print popup and a Print trigger.
        page = self.client.get(self.url, params)
        self.assertContains(page, 'data-modal="print-receipts"')
        self.assertContains(page, 'data-modal-open="print-receipts"')
        self.assertContains(
            page, 'data-receipts-print-url="/it-support/stock-management/"'
        )

        # ?paper=a4/80/58 render the print sheet instead of the workspace.
        for paper, body_class in (
            ("a4", "paper-a4"),
            ("80", "paper-80"),
            ("58", "paper-58"),
        ):
            sheet = self.client.get(self.url, {**params, "paper": paper})
            self.assertEqual(sheet.status_code, 200)
            self.assertContains(sheet, body_class)
            self.assertContains(sheet, "Shelf stock report")
            self.assertContains(sheet, "IT SHELF WIDGET")
            self.assertContains(sheet, "Shelf items")

        # No shop picked: the multi-shop sheet gains a Shop column.
        multi = self.client.get(
            self.url,
            {
                key: value
                for key, value in params.items()
                if key != "shop_id"
            }
            | {"paper": "a4"},
        )
        self.assertEqual(multi.status_code, 200)
        self.assertContains(multi, "IT STOCK SHOP")

        # ?estimate=1 answers the modal's A4 page-count JSON.
        estimate = self.client.get(self.url, {**params, "estimate": "1"})
        self.assertEqual(estimate.status_code, 200)
        payload = estimate.json()
        self.assertTrue(payload["ok"])
        self.assertGreaterEqual(payload["a4_page_estimate"], 1)
        self.assertEqual(payload["receipt_count"], 1)
        self.assertEqual(payload["count_label"], "item")

        # ?download=1 streams the A4 PDF.
        pdf = self.client.get(self.url, {**params, "download": "1"})
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")

    def _issued_requisition(self):
        from items.models import ShelfRequisitionStatus
        from items.shelf_requisition import (
            apply_requisition_action,
            create_requisition,
        )

        req = create_requisition(
            lines=[
                {
                    "item_id": None,
                    "shop_id": self.shop.pk,
                    "shop_name": self.shop.name,
                    "name": "SUGAR 1KG",
                    "category": "GROCERY",
                    "unit": "PCS",
                    "on_hand_display": "4",
                    "qty": Decimal("2"),
                    "unit_price": Decimal("150.00"),
                    "total": Decimal("300.00"),
                    "custom": True,
                }
            ],
            shop=self.shop,
            shop_label=self.shop.name,
            requested_by=self.profile,
            requested_by_label="840061 — IT STOCK",
            status=ShelfRequisitionStatus.SUBMITTED,
        )
        apply_requisition_action(req, action="issue", actor=self.profile)
        return req

    def test_shelf_tab_report_links_to_share_reports(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()

        page = self.client.get(
            self.url, {"mode": "report", "tab": "shelf"}
        )
        self.assertEqual(page.status_code, 200)
        share_url = page.context["share_reports_url"]
        self.assertIn("mode=share", share_url)
        self.assertIn("tab=shelf", share_url)
        self.assertContains(page, "Share reports")
        self.assertContains(page, share_url.replace("&", "&amp;"))

    def test_share_page_without_tab_lists_item_reports(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()

        # mode=share without tab=shelf is the item-scope share surface.
        page = self.client.get(self.url, {"mode": "share"})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Fulfilled transfers")
        self.assertContains(page, "Purchases")

    def test_shelf_tab_share_page_lists_reports(self):
        from items.models import ShelfStockMovement, ShelfStockMovementType
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        shelf_item = self._shelf_item()
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=Decimal("3"),
            balance_after=Decimal("11"),
            buying_price=Decimal("120.00"),
            created_by=self.profile,
        )
        req = self._issued_requisition()

        page = self.client.get(
            self.url, {"mode": "share", "tab": "shelf"}
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Issued requisitions")
        self.assertContains(page, "Purchases")
        self.assertContains(page, "data-share-wa")
        self.assertContains(page, req.number)
        # Rows drill into the requisition's own share sheet, which lists
        # the items it requests.
        self.assertContains(page, "share=requisitions")
        self.assertContains(page, f"req={req.pk}")
        # Purchases previews days, not movements — the item shows on the
        # day's own sheet.
        self.assertContains(
            page, f"day={timezone.localdate().isoformat()}"
        )

        cards = {card["key"]: card for card in page.context["share_reports"]}
        self.assertEqual(
            set(cards), {"requisitions", "purchases", "suppliers"}
        )
        self.assertEqual(cards["requisitions"]["count"], 1)
        self.assertEqual(cards["purchases"]["count"], 1)
        # The stock-in carried no supplier — the suppliers index is empty.
        self.assertEqual(cards["suppliers"]["count"], 0)
        for key in ("requisitions", "purchases", "suppliers"):
            self.assertIn(f"share={key}", cards[key]["pdf_url"])
            self.assertIn("download=1", cards[key]["pdf_url"])
            self.assertIn("paper=a4", cards[key]["print_url"])

    def test_shelf_tab_share_requisition_outputs(self):
        from items.models import ShelfRequisitionStatus
        from items.shelf_requisition import create_requisition
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()
        req = self._issued_requisition()
        # A submitted (not yet issued) requisition stays off the report.
        pending = create_requisition(
            lines=[
                {
                    "item_id": None,
                    "shop_id": self.shop.pk,
                    "shop_name": self.shop.name,
                    "name": "RICE 2KG",
                    "category": "GROCERY",
                    "unit": "PCS",
                    "on_hand_display": "1",
                    "qty": Decimal("1"),
                    "unit_price": Decimal("90.00"),
                    "total": Decimal("90.00"),
                    "custom": True,
                }
            ],
            shop=self.shop,
            shop_label=self.shop.name,
            requested_by=self.profile,
            requested_by_label="840061 — IT STOCK",
            status=ShelfRequisitionStatus.SUBMITTED,
        )

        params = {
            "mode": "share",
            "tab": "shelf",
            "share": "requisitions",
            "range": "day",
            "date": timezone.localdate().isoformat(),
        }
        sheet = self.client.get(self.url, {**params, "paper": "a4"})
        self.assertEqual(sheet.status_code, 200)
        self.assertContains(sheet, "Issued requisitions")
        self.assertContains(sheet, req.number)
        self.assertNotContains(sheet, pending.number)

        pdf = self.client.get(self.url, {**params, "download": "1"})
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertIn("issued-requisitions", pdf["Content-Disposition"])

        estimate = self.client.get(self.url, {**params, "estimate": "1"})
        self.assertEqual(estimate.status_code, 200)
        payload = estimate.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["receipt_count"], 1)
        self.assertEqual(payload["count_label"], "requisition")

    def test_shelf_tab_share_requisition_item_list(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()
        req = self._issued_requisition()

        params = {
            "mode": "share",
            "tab": "shelf",
            "share": "requisitions",
            "range": "day",
            "date": timezone.localdate().isoformat(),
        }
        # The index row links into the requisition's own share sheet.
        page = self.client.get(self.url, params)
        self.assertEqual(page.status_code, 200)
        card = page.context["share_reports"][0]
        drill_url = card["preview_rows"][0]["cells"][0]["url"]
        self.assertIn("share=requisitions", drill_url)
        self.assertIn(f"req={req.pk}", drill_url)

        # The drilled page lists the items the requisition requests and
        # the share actions send that item list.
        page = self.client.get(self.url, {**params, "req": req.pk})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "SUGAR 1KG")
        card = page.context["share_reports"][0]
        self.assertTrue(card["drilled"])
        self.assertEqual(card["count"], 1)  # one line on the requisition
        rows = card["document"]["report_rows"]
        self.assertEqual(len(rows), 2)  # one item + the Total row
        self.assertIn("SUGAR 1KG", rows[0][1])
        self.assertIn("300.00", rows[0][-1])
        self.assertIn(f"req={req.pk}", card["pdf_url"])
        self.assertIn(f"req={req.pk}", card["print_url"])
        self.assertIn(
            "share=requisitions", page.context["share_req_index_url"]
        )
        self.assertNotIn("req=", page.context["share_req_index_url"])

        pdf = self.client.get(
            self.url, {**params, "req": req.pk, "download": "1"}
        )
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertIn("requisition-", pdf["Content-Disposition"])

    def test_shelf_tab_share_purchases_outputs(self):
        from items.models import (
            ShelfStockMovement,
            ShelfStockMovementType,
            StockOutReason,
        )
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        shelf_item = self._shelf_item()
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=Decimal("3"),
            balance_after=Decimal("11"),
            buying_price=Decimal("120.00"),
            amount_paid=Decimal("360.00"),
            supplier_name="ACME",
            created_by=self.profile,
        )
        # Trade-ins and transfer receipts are not purchases — excluded.
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=Decimal("5"),
            balance_after=Decimal("16"),
            reason=StockOutReason.TRADE_IN,
            created_by=self.profile,
        )
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=Decimal("2"),
            balance_after=Decimal("18"),
            reason=StockOutReason.TRANSFER,
            note="Received from IT STOCK SHOP B",
            created_by=self.profile,
        )

        params = {
            "mode": "share",
            "tab": "shelf",
            "share": "purchases",
            "range": "day",
            "date": timezone.localdate().isoformat(),
        }
        page = self.client.get(self.url, params)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(
            [card["key"] for card in page.context["share_reports"]],
            ["purchases"],
        )
        self.assertEqual(page.context["share_key"], "purchases")
        self.assertEqual(page.context["share_page_title"], "Purchases")

        # The card opens on the per-day index — one row per day that had
        # purchases, each linking into that day's purchases sheet. The
        # shared document carries the itemized sheet, not the dates.
        card = page.context["share_reports"][0]
        self.assertEqual(card["count"], 1)  # one day with purchases
        self.assertIn(
            "Shelf item", card["document"]["report_headers"]
        )
        rows = card["document"]["report_rows"]
        self.assertEqual(len(rows), 2)  # one stock-in + the Total row
        self.assertIn("IT SHELF WIDGET", rows[0][1])
        self.assertIn("360.00", rows[0][-3])
        self.assertIn("ACME", rows[0][-2])
        day_url = card["preview_rows"][0]["cells"][0]["url"]
        day_iso = timezone.localdate().isoformat()
        self.assertIn("share=purchases", day_url)
        self.assertIn(f"day={day_iso}", day_url)

        # Drilling into the day lists its purchases and shares them.
        day_page = self.client.get(self.url, {**params, "day": day_iso})
        self.assertEqual(day_page.status_code, 200)
        day_card = day_page.context["share_reports"][0]
        self.assertEqual(day_card["count"], 1)
        day_rows = day_card["document"]["report_rows"]
        self.assertEqual(len(day_rows), 2)  # one purchase + the Total row
        self.assertIn("360.00", day_rows[0])
        self.assertIn("ACME", day_rows[0][-2])
        self.assertIn("day=", day_card["pdf_url"])
        self.assertIn("day=", day_card["print_url"])
        self.assertIn(
            "share=purchases", day_page.context["share_day_index_url"]
        )
        self.assertNotIn(
            "day=", day_page.context["share_day_index_url"]
        )

        sheet = self.client.get(
            self.url, {**params, "day": day_iso, "paper": "80"}
        )
        self.assertEqual(sheet.status_code, 200)
        self.assertContains(sheet, "Purchases")
        self.assertContains(sheet, "IT SHELF WIDGET")

        pdf = self.client.get(
            self.url,
            {**params, "day": day_iso, "download": "1"},
        )
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertIn("shelf-purchases", pdf["Content-Disposition"])

    def test_shelf_tab_share_suppliers_report(self):
        from items.models import ShelfStockMovement, ShelfStockMovementType
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        shelf_item = self._shelf_item()
        # Two stock-ins from the same supplier — the differently formatted
        # phones still merge into one supplier identity.
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=Decimal("3"),
            balance_after=Decimal("11"),
            buying_price=Decimal("120.00"),
            amount_paid=Decimal("360.00"),
            supplier_name="ACME",
            supplier_phone="0722000111",
            created_by=self.profile,
        )
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=Decimal("2"),
            balance_after=Decimal("13"),
            buying_price=Decimal("100.00"),
            amount_paid=Decimal("50.00"),
            supplier_name="ACME",
            supplier_phone="0722 000 111",
            created_by=self.profile,
        )
        # Supplier-free stock-ins stay off the report.
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=Decimal("4"),
            balance_after=Decimal("17"),
            buying_price=Decimal("80.00"),
            created_by=self.profile,
        )

        params = {
            "mode": "share",
            "tab": "shelf",
            "share": "suppliers",
            "range": "day",
            "date": timezone.localdate().isoformat(),
        }
        page = self.client.get(self.url, params)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(
            [card["key"] for card in page.context["share_reports"]],
            ["suppliers"],
        )
        self.assertEqual(page.context["share_key"], "suppliers")
        self.assertEqual(page.context["share_page_title"], "Suppliers")

        # The card opens on the per-supplier index — one row per supplier,
        # each linking into that supplier's supplies sheet.
        card = page.context["share_reports"][0]
        self.assertEqual(card["count"], 1)
        rows = card["document"]["report_rows"]
        self.assertEqual(len(rows), 2)  # one supplier + the Total row
        self.assertIn("ACME", rows[0][0])
        self.assertEqual(rows[0][1], 2)  # two stock-ins
        self.assertEqual(rows[0][-1], "Partial")  # 560 supplied, 410 paid
        self.assertIn("560.00", rows[0][4])
        self.assertIn("150.00", rows[0][6])
        drill_url = card["preview_rows"][0]["cells"][0]["url"]
        self.assertIn("share=suppliers", drill_url)
        self.assertIn("supplier=", drill_url)

        # Drilling into the supplier lists the items they supplied.
        from urllib.parse import parse_qs, urlparse

        supplier_key = parse_qs(urlparse(drill_url).query)["supplier"][0]
        drill = self.client.get(
            self.url, {**params, "supplier": supplier_key}
        )
        self.assertEqual(drill.status_code, 200)
        drill_card = drill.context["share_reports"][0]
        self.assertEqual(drill_card["count"], 2)
        self.assertTrue(drill_card["drilled"])
        drill_rows = drill_card["document"]["report_rows"]
        self.assertEqual(len(drill_rows), 3)  # two lines + the Total row
        self.assertIn("IT SHELF WIDGET", drill_rows[0][1])
        # Newest first — the underpaid line leads, the paid one follows.
        self.assertEqual(drill_rows[0][-1], "Partial")
        self.assertEqual(drill_rows[1][-1], "Paid")
        self.assertIn("supplier=", drill_card["pdf_url"])
        self.assertIn("supplier=", drill_card["print_url"])
        self.assertIn(
            "share=suppliers", drill.context["share_supplier_index_url"]
        )
        self.assertNotIn(
            "supplier=", drill.context["share_supplier_index_url"]
        )

        sheet = self.client.get(
            self.url, {**params, "supplier": supplier_key, "paper": "a4"}
        )
        self.assertEqual(sheet.status_code, 200)
        self.assertContains(sheet, "Supplies — ACME")
        self.assertContains(sheet, "IT SHELF WIDGET")

        pdf = self.client.get(self.url, {**params, "download": "1"})
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertIn("shelf-suppliers", pdf["Content-Disposition"])

        estimate = self.client.get(self.url, {**params, "estimate": "1"})
        self.assertEqual(estimate.status_code, 200)
        payload = estimate.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["receipt_count"], 1)
        self.assertEqual(payload["count_label"], "supplier")

    def test_shelf_tab_share_sidebar_link(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()

        page = self.client.get(self.url, {"mode": "view", "tab": "shelf"})
        self.assertEqual(page.status_code, 200)
        labels = {
            item["label"] for item in page.context["page_sidebar"]["primary"]
        }
        self.assertNotIn("Issued requisitions", labels)
        self.assertNotIn("Purchases", labels)

        # The share links live on the shelf report page's sidebar.
        page = self.client.get(
            self.url, {"mode": "report", "tab": "shelf"}
        )
        self.assertEqual(page.status_code, 200)
        hrefs = {
            item["label"]: item.get("href", "")
            for item in page.context["page_sidebar"]["primary"]
        }
        for label, key in (
            ("Issued requisitions", "requisitions"),
            ("Purchases", "purchases"),
            ("Suppliers", "suppliers"),
        ):
            self.assertIn(label, hrefs)
            self.assertIn("mode=share", hrefs[label])
            self.assertIn("tab=shelf", hrefs[label])
            self.assertIn(f"share={key}", hrefs[label])

        # The share page itself keeps a focused sidebar without them.
        page = self.client.get(self.url, {"mode": "share", "tab": "shelf"})
        self.assertEqual(page.status_code, 200)
        labels = {
            item["label"] for item in page.context["page_sidebar"]["primary"]
        }
        self.assertNotIn("Issued requisitions", labels)
        self.assertNotIn("Purchases", labels)

    def test_shelf_tab_share_single_report_page(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()
        req = self._issued_requisition()

        page = self.client.get(
            self.url,
            {"mode": "share", "tab": "shelf", "share": "requisitions"},
        )
        self.assertEqual(page.status_code, 200)
        self.assertEqual(
            [card["key"] for card in page.context["share_reports"]],
            ["requisitions"],
        )
        self.assertEqual(
            page.context["share_page_title"], "Issued requisitions"
        )
        self.assertEqual(page.context["share_key"], "requisitions")
        self.assertContains(page, req.number)
        self.assertContains(page, 'name="share" value="requisitions"')
        # The Purchases card is not rendered on the requisitions page.
        self.assertNotContains(page, "Shelf stock in for the period")
        # Share links live on the shelf report sidebar, not the share page.
        sidebar_labels = {
            item["label"] for item in page.context["page_sidebar"]["primary"]
        }
        self.assertNotIn("Issued requisitions", sidebar_labels)
        self.assertNotIn("Purchases", sidebar_labels)

    def test_settings_sidebar_splits_item_and_shelf_links(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)

        page = self.client.get(self.url, {"mode": "settings"})
        self.assertEqual(page.status_code, 200)
        labels = self._labels(page)
        self.assertIn("Item stock settings", labels)
        self.assertIn("Shelf stock settings", labels)
        self.assertIn("Item low stock alerts", labels)
        self.assertIn("Item stock take", labels)
        self.assertIn("Item online stock take", labels)
        self.assertIn("Print item stock", labels)
        self.assertNotIn("Stock Settings", labels)
        self.assertNotIn("Low Stock Alerts", labels)
        self.assertNotIn("Stock Take", labels)
        self.assertNotIn("Online stock take", labels)
        self.assertNotIn("Print stock", labels)

        hrefs = {
            item["label"]: item.get("href", "")
            for item in page.context["page_sidebar"]["primary"]
        }
        self.assertIn("stock=item", hrefs["Item stock settings"])
        self.assertIn("stock=shelf", hrefs["Shelf stock settings"])

        # Each filtered settings page keeps only its own settings link.
        item_page = self.client.get(
            self.url, {"mode": "settings", "stock": "item"}
        )
        labels = self._labels(item_page)
        self.assertIn("Item stock settings", labels)
        self.assertNotIn("Shelf stock settings", labels)

        shelf_page = self.client.get(
            self.url, {"mode": "settings", "stock": "shelf"}
        )
        labels = self._labels(shelf_page)
        self.assertIn("Shelf stock settings", labels)
        self.assertNotIn("Item stock settings", labels)

    def test_settings_stock_param_filters_sections(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)

        item_page = self.client.get(
            self.url, {"mode": "settings", "stock": "item"}
        )
        self.assertEqual(item_page.status_code, 200)
        self.assertContains(item_page, ">Item stock<")
        self.assertNotContains(item_page, ">Shelf stock<")

        shelf_page = self.client.get(
            self.url, {"mode": "settings", "stock": "shelf"}
        )
        self.assertEqual(shelf_page.status_code, 200)
        self.assertContains(shelf_page, ">Shelf stock<")
        self.assertNotContains(shelf_page, ">Item stock<")
        sidebar = {
            item["label"]: item.get("active")
            for item in shelf_page.context["page_sidebar"]["primary"]
        }
        self.assertTrue(sidebar["Shelf stock settings"])
        self.assertNotIn("Item stock settings", sidebar)

        # Unfiltered keeps the previous behaviour — both sections render.
        both_page = self.client.get(self.url, {"mode": "settings"})
        self.assertContains(both_page, ">Item stock<")
        self.assertContains(both_page, ">Shelf stock<")

    def test_shelf_settings_sidebar_shows_shelf_links(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self._shelf_item()

        page = self.client.get(
            self.url, {"mode": "settings", "stock": "shelf"}
        )
        self.assertEqual(page.status_code, 200)
        hrefs = {
            item["label"]: item.get("href", "")
            for item in page.context["page_sidebar"]["primary"]
        }
        for label in (
            "Shelf low stock alerts",
            "Shelf stock take",
            "Shelf online stock take",
            "Print shelf stock",
        ):
            self.assertIn(label, hrefs)
        self.assertIn("mode=low-stock", hrefs["Shelf low stock alerts"])
        self.assertIn("stock=shelf", hrefs["Shelf low stock alerts"])
        self.assertIn("mode=stock-take", hrefs["Shelf stock take"])
        self.assertIn("stock=shelf", hrefs["Shelf stock take"])
        self.assertIn("mode=online-stock-take", hrefs["Shelf online stock take"])
        self.assertIn("stock=shelf", hrefs["Shelf online stock take"])
        self.assertIn("layout=shelf", hrefs["Print shelf stock"])
        for label in (
            "Item stock settings",
            "Item low stock alerts",
            "Item stock take",
            "Item online stock take",
            "Print item stock",
        ):
            self.assertNotIn(label, hrefs)

        # The item settings page keeps the item link set only.
        item_page = self.client.get(
            self.url, {"mode": "settings", "stock": "item"}
        )
        item_labels = self._labels(item_page)
        self.assertIn("Item low stock alerts", item_labels)
        self.assertNotIn("Shelf low stock alerts", item_labels)
        self.assertNotIn("Shelf stock take", item_labels)

    def test_shelf_low_stock_page_lists_items_and_saves_threshold(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        shelf_item = self._shelf_item()

        page = self.client.get(
            self.url, {"mode": "low-stock", "stock": "shelf"}
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "IT SHELF WIDGET")
        self.assertNotContains(page, "IT STOCK ITEM")

        page = self.client.post(
            f"{self.url}?mode=low-stock&stock=shelf",
            {
                "action": "save_shelf_low_stock",
                "shop_id": str(self.shop.pk),
                "shelf_item_id": str(shelf_item.pk),
                "threshold": "10",
            },
        )
        self.assertEqual(page.status_code, 302)
        shelf_item.refresh_from_db()
        self.assertEqual(shelf_item.low_stock_threshold, Decimal("10"))

        # qty 8 <= alert 10 → flagged low on the next render.
        page = self.client.get(
            self.url, {"mode": "low-stock", "stock": "shelf"}
        )
        self.assertContains(page, "is-low")

        # The item page is unchanged — no shelf rows.
        page = self.client.get(self.url, {"mode": "low-stock"})
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "IT SHELF WIDGET")

    def test_shelf_stock_take_create_count_close_adjust(self):
        from shops.services import set_company_pos_setting
        from items.models import ShelfStockTake, StockTakeStatus

        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        shelf_item = self._shelf_item()  # system qty 8

        page = self.client.post(
            f"{self.url}?mode=stock-take&stock=shelf",
            {
                "action": "create_shelf_take",
                "shop_id": str(self.shop.pk),
                "note": "count test",
            },
        )
        self.assertEqual(page.status_code, 302)
        take = ShelfStockTake.objects.get()
        entry = take.entries.get()
        self.assertEqual(entry.system_qty, Decimal("8"))

        page = self.client.get(
            self.url,
            {"mode": "stock-take", "stock": "shelf", "take_id": take.pk},
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "IT SHELF WIDGET")

        page = self.client.post(
            f"{self.url}?mode=stock-take&stock=shelf",
            {
                "action": "submit_shelf_take",
                "take_id": str(take.pk),
                f"count_{entry.pk}": "5",
            },
        )
        self.assertEqual(page.status_code, 302)
        take.refresh_from_db()
        self.assertEqual(take.status, StockTakeStatus.CLOSED)
        entry.refresh_from_db()
        self.assertEqual(entry.counted_qty, Decimal("5"))
        # Book qty is untouched until adjustments are applied.
        shelf_item.refresh_from_db()
        self.assertEqual(shelf_item.quantity, Decimal("8"))

        page = self.client.post(
            f"{self.url}?mode=stock-take&stock=shelf",
            {"action": "apply_shelf_take", "take_id": str(take.pk)},
        )
        self.assertEqual(page.status_code, 302)
        shelf_item.refresh_from_db()
        self.assertEqual(shelf_item.quantity, Decimal("5"))

    def test_shelf_online_stock_take_save_and_sync(self):
        from shops.services import set_company_pos_setting
        from items.models import ShelfOnlineStockTakeEntry

        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        shelf_item = self._shelf_item()

        page = self.client.get(
            self.url,
            {
                "mode": "online-stock-take",
                "stock": "shelf",
                "shop_id": self.shop.pk,
            },
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "IT SHELF WIDGET")

        page = self.client.post(
            f"{self.url}?mode=online-stock-take&stock=shelf",
            {
                "mode": "online-stock-take",
                "shop_id": str(self.shop.pk),
                "item_id": str(shelf_item.pk),
                "qty": "6",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(page.status_code, 200)
        data = page.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["line"]["physical_qty"], "6")
        entry = ShelfOnlineStockTakeEntry.objects.get()
        self.assertEqual(entry.shelf_item_id, shelf_item.pk)
        self.assertEqual(entry.physical_qty, Decimal("6"))

        page = self.client.get(
            f"{self.url}?mode=online-stock-take&stock=shelf"
            f"&shop_id={self.shop.pk}&sync=1",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        data = page.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["filled_count"], 1)
        self.assertEqual(data["lines"][0]["item_id"], shelf_item.pk)
        self.assertEqual(
            data["system"][f"{self.shop.pk}:{shelf_item.pk}"], "8"
        )

    def test_shelf_print_page_lists_shelf_items_only(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        self._shelf_item()

        page = self.client.get(
            "/it-support/stock-management/print/", {"layout": "shelf"}
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Shelf stock list")
        self.assertContains(page, "IT SHELF WIDGET")
        self.assertNotContains(page, "IT STOCK ITEM")

    def _count_online_item(self, qty="5"):
        return self.client.post(
            f"{self.url}?mode=online-stock-take",
            {
                "mode": "online-stock-take",
                "shop_id": str(self.shop.pk),
                "item_id": str(self.item.pk),
                "qty": qty,
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

    def test_online_stock_take_save_count_snapshot_list_and_outputs(self):
        from items.models import OnlineStockTakeSavedCount

        page = self._count_online_item("5")
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.json()["ok"])

        # Saving with no more pending counts snapshots the day's count.
        page = self.client.post(
            f"{self.url}?mode=online-stock-take",
            {
                "mode": "online-stock-take",
                "action": "save_count",
                "shop_id": str(self.shop.pk),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(page.status_code, 200)
        data = page.json()
        self.assertTrue(data["ok"])
        saved = OnlineStockTakeSavedCount.objects.get()
        self.assertEqual(saved.stock_kind, "item")
        self.assertEqual(saved.shop_id, self.shop.pk)
        self.assertEqual(saved.filled_count, 1)
        self.assertEqual(saved.item_count, 1)
        self.assertEqual(saved.payload["lines"][0]["name"], "IT STOCK ITEM")
        self.assertEqual(saved.payload["lines"][0]["physical_qty"], "5")

        # Recount + save again the same day → the day's record is updated,
        # not duplicated.
        self._count_online_item("7")
        page = self.client.post(
            f"{self.url}?mode=online-stock-take",
            {
                "mode": "online-stock-take",
                "action": "save_count",
                "shop_id": str(self.shop.pk),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.json()["ok"])
        self.assertEqual(OnlineStockTakeSavedCount.objects.count(), 1)
        saved.refresh_from_db()
        self.assertEqual(saved.payload["lines"][0]["physical_qty"], "7")

        # The saved list renders on the landing page and the shop view.
        for params in (
            {"mode": "online-stock-take"},
            {"mode": "online-stock-take", "shop_id": self.shop.pk},
        ):
            page = self.client.get(self.url, params)
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, "Saved counts")
            self.assertContains(page, f"&saved={saved.pk}&download=1")
            self.assertContains(
                page,
                f"shop_id={saved.shop_id}&date={saved.count_date.isoformat()}",
            )

        # Live count print sheet, A4 estimate and PDF download.
        page = self.client.get(
            self.url,
            {
                "mode": "online-stock-take",
                "shop_id": self.shop.pk,
                "paper": "a4",
            },
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Counted items")
        self.assertContains(page, "IT STOCK ITEM")

        page = self.client.get(
            self.url,
            {
                "mode": "online-stock-take",
                "shop_id": self.shop.pk,
                "estimate": "1",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.json()["ok"])
        self.assertGreaterEqual(page.json()["a4_page_estimate"], 1)

        page = self.client.get(
            self.url,
            {
                "mode": "online-stock-take",
                "shop_id": self.shop.pk,
                "download": "1",
            },
        )
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page["Content-Type"], "application/pdf")
        self.assertIn("attachment", page["Content-Disposition"])
        self.assertTrue(page.content.startswith(b"%PDF"))

        # Saved snapshot prints/downloads without shop/date params.
        page = self.client.get(
            self.url,
            {
                "mode": "online-stock-take",
                "saved": saved.pk,
                "download": "1",
            },
        )
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page["Content-Type"], "application/pdf")

        page = self.client.get(
            self.url,
            {
                "mode": "online-stock-take",
                "saved": saved.pk,
                "paper": "a4",
            },
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "IT STOCK ITEM")
        self.assertContains(page, "Saved")

    def test_online_stock_take_sheet_orders_uncounted_zero_then_counted(self):
        from items.models import Item

        counted_gadget = Item.objects.create(
            category="GADGETS",
            name="BBB GADGET",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        zero_gadget = Item.objects.create(
            category="GADGETS",
            name="MMM GADGET",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        Item.objects.create(
            category="GADGETS",
            name="ZZZ GADGET",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        Item.objects.create(
            category="TOOLS",
            name="AAA TOOL",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        for item, qty in (
            (self.item, "5"),
            (counted_gadget, "5"),
            (zero_gadget, "0"),
        ):
            page = self.client.post(
                f"{self.url}?mode=online-stock-take",
                {
                    "mode": "online-stock-take",
                    "shop_id": str(self.shop.pk),
                    "item_id": str(item.pk),
                    "qty": qty,
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertTrue(page.json()["ok"])

        page = self.client.get(
            self.url,
            {"mode": "online-stock-take", "shop_id": self.shop.pk},
        )
        self.assertEqual(page.status_code, 200)
        catalog = page.context["online_catalog"]
        self.assertEqual(
            [line["name"] for line in catalog["lines"]],
            [
                "AAA TOOL",
                "ZZZ GADGET",
                "MMM GADGET",
                "BBB GADGET",
                "IT STOCK ITEM",
            ],
        )
        groups = {
            group["category"]: [line["name"] for line in group["lines"]]
            for group in catalog["groups"]
        }
        self.assertEqual(
            groups["GADGETS"], ["ZZZ GADGET", "MMM GADGET", "BBB GADGET"]
        )
        self.assertEqual(groups["TOOLS"], ["AAA TOOL", "IT STOCK ITEM"])

    def test_online_stock_take_sync_includes_live_system_map(self):
        from items.models import Item, ShopStock

        extra = Item.objects.create(
            category="TOOLS",
            name="IT EXTRA ITEM",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        ShopStock.objects.create(shop=self.shop, item=self.item, quantity=4)
        ShopStock.objects.create(shop=self.shop, item=extra, quantity=9)

        page = self.client.get(
            f"{self.url}?mode=online-stock-take"
            f"&shop_id={self.shop.pk}&sync=1",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(page.status_code, 200)
        data = page.json()
        self.assertTrue(data["ok"])
        self.assertEqual(
            data["system"][f"{self.shop.pk}:{self.item.pk}"], "4"
        )
        self.assertEqual(data["system"][f"{self.shop.pk}:{extra.pk}"], "9")

    def test_online_stock_take_report_orders_excess_then_short_then_match(self):
        from items.models import Item, OnlineStockTakeSavedCount, ShopStock

        excess = Item.objects.create(
            category="TOOLS",
            name="ZZ EXCESS ITEM",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        short = Item.objects.create(
            category="TOOLS",
            name="ZZ SHORT ITEM",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        match = Item.objects.create(
            category="TOOLS",
            name="ZZ MATCH ITEM",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        for item in (excess, short, match):
            ShopStock.objects.create(shop=self.shop, item=item, quantity=10)

        # Excess is counted first, so the natural -updated_at line order is
        # match/short/excess — the report must still lead with excess.
        for item, qty in ((excess, "16"), (short, "4"), (match, "10")):
            page = self.client.post(
                f"{self.url}?mode=online-stock-take",
                {
                    "mode": "online-stock-take",
                    "shop_id": str(self.shop.pk),
                    "item_id": str(item.pk),
                    "qty": qty,
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertTrue(page.json()["ok"])

        page = self.client.post(
            f"{self.url}?mode=online-stock-take",
            {
                "mode": "online-stock-take",
                "action": "save_count",
                "shop_id": str(self.shop.pk),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertTrue(page.json()["ok"])
        saved = OnlineStockTakeSavedCount.objects.get()

        page = self.client.get(
            self.url,
            {
                "mode": "online-stock-take",
                "saved": saved.pk,
                "paper": "a4",
            },
        )
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        excess_at = body.find("ZZ EXCESS ITEM")
        short_at = body.find("ZZ SHORT ITEM")
        match_at = body.find("ZZ MATCH ITEM")
        self.assertGreater(excess_at, -1)
        self.assertGreater(short_at, -1)
        self.assertGreater(match_at, -1)
        self.assertLess(excess_at, short_at)
        self.assertLess(short_at, match_at)

        # Same ordering on a live (unsaved) print of the day.
        page = self.client.get(
            self.url,
            {
                "mode": "online-stock-take",
                "shop_id": self.shop.pk,
                "paper": "a4",
            },
        )
        body = page.content.decode()
        self.assertLess(
            body.find("ZZ EXCESS ITEM"), body.find("ZZ SHORT ITEM")
        )
        self.assertLess(
            body.find("ZZ SHORT ITEM"), body.find("ZZ MATCH ITEM")
        )

    def test_online_stock_take_save_count_rejects_empty_count(self):
        from items.models import OnlineStockTakeSavedCount

        page = self.client.post(
            f"{self.url}?mode=online-stock-take",
            {
                "mode": "online-stock-take",
                "action": "save_count",
                "shop_id": str(self.shop.pk),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(page.status_code, 400)
        self.assertFalse(page.json()["ok"])
        self.assertEqual(OnlineStockTakeSavedCount.objects.count(), 0)

    def test_online_stock_take_past_day_is_editable(self):
        from datetime import timedelta

        from items.models import (
            OnlineStockTakeEntry,
            OnlineStockTakeSavedCount,
        )

        yesterday = timezone.localdate() - timedelta(days=1)

        # Counting and saving work for a day other than today.
        page = self.client.post(
            f"{self.url}?mode=online-stock-take",
            {
                "mode": "online-stock-take",
                "shop_id": str(self.shop.pk),
                "item_id": str(self.item.pk),
                "qty": "5",
                "date": yesterday.isoformat(),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.json()["ok"])
        entry = OnlineStockTakeEntry.objects.get()
        self.assertEqual(entry.count_date, yesterday)

        page = self.client.post(
            f"{self.url}?mode=online-stock-take",
            {
                "mode": "online-stock-take",
                "action": "save_count",
                "shop_id": str(self.shop.pk),
                "date": yesterday.isoformat(),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.json()["ok"])
        saved = OnlineStockTakeSavedCount.objects.get()
        self.assertEqual(saved.count_date, yesterday)

        # The day opens fully editable — no locked marker, inputs enabled,
        # Save count present.
        page = self.client.get(
            self.url,
            {
                "mode": "online-stock-take",
                "shop_id": self.shop.pk,
                "date": yesterday.isoformat(),
            },
        )
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "data-online-take-locked")
        self.assertNotContains(page, "View only")
        self.assertContains(page, "data-online-take-save-count")
        body = page.content.decode()
        self.assertIn("data-online-take-qty", body)
        self.assertNotRegex(body, r"<input[^>]*disabled[^>]*data-online-take-qty")

    def test_online_stock_take_merged_all_shops_matrix(self):
        from items.models import OnlineStockTakeSavedCount, ShopStock

        ShopStock.objects.create(shop=self.shop, item=self.item, quantity=4)
        ShopStock.objects.create(shop=self.shop_b, item=self.item, quantity=9)

        # No shop filter → the merged sheet: one row per item, a count cell
        # per shop, and a column header per shop.
        page = self.client.get(self.url, {"mode": "online-stock-take"})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "All shops")
        catalog = page.context["online_catalog"]
        self.assertEqual(catalog["item_count"], 2)  # 1 item × 2 shops
        line = catalog["lines"][0]
        cells = {cell["shop_id"]: cell for cell in line["cells"]}
        self.assertEqual(cells[self.shop.pk]["system_qty"], "4")
        self.assertEqual(cells[self.shop_b.pk]["system_qty"], "9")

        # The merged sync poll covers every shop column at once.
        page = self.client.get(
            f"{self.url}?mode=online-stock-take&sync=1",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        data = page.json()
        self.assertTrue(data["ok"])
        self.assertEqual(
            data["system"][f"{self.shop.pk}:{self.item.pk}"], "4"
        )
        self.assertEqual(
            data["system"][f"{self.shop_b.pk}:{self.item.pk}"], "9"
        )

        # Count at both shops, then one Save count writes a record per shop.
        for shop_id, qty in ((self.shop.pk, "4"), (self.shop_b.pk, "0")):
            page = self.client.post(
                f"{self.url}?mode=online-stock-take",
                {
                    "mode": "online-stock-take",
                    "shop_id": str(shop_id),
                    "item_id": str(self.item.pk),
                    "qty": qty,
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertTrue(page.json()["ok"])
        page = self.client.post(
            f"{self.url}?mode=online-stock-take",
            {"mode": "online-stock-take", "action": "save_count"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(page.status_code, 200)
        data = page.json()
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["saved"]), 2)
        self.assertEqual(OnlineStockTakeSavedCount.objects.count(), 2)

        # Merged print/download = one variance column per shop; the
        # counted-0/system-9 cell is short, counted-4/system-4 matches.
        page = self.client.get(
            self.url, {"mode": "online-stock-take", "paper": "a4"}
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "IT STOCK SHOP")
        self.assertContains(page, "IT STOCK SHOP B")

        page = self.client.get(
            self.url, {"mode": "online-stock-take", "download": "1"}
        )
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page["Content-Type"], "application/pdf")
        self.assertTrue(page.content.startswith(b"%PDF"))

    def test_online_stock_take_nil_variance_on_zero_zero(self):
        from items.models import Item, OnlineStockTakeSavedCount

        empty = Item.objects.create(
            category="TOOLS",
            name="IT EMPTY ITEM",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        page = self.client.post(
            f"{self.url}?mode=online-stock-take",
            {
                "mode": "online-stock-take",
                "shop_id": str(self.shop.pk),
                "item_id": str(empty.pk),
                "qty": "0",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertTrue(page.json()["ok"])
        page = self.client.post(
            f"{self.url}?mode=online-stock-take",
            {
                "mode": "online-stock-take",
                "action": "save_count",
                "shop_id": str(self.shop.pk),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertTrue(page.json()["ok"])
        saved = OnlineStockTakeSavedCount.objects.get()

        # A 0 count against 0 book stock prints as Nil — live and saved.
        for params in (
            {
                "mode": "online-stock-take",
                "shop_id": self.shop.pk,
                "paper": "a4",
            },
            {"mode": "online-stock-take", "saved": saved.pk, "paper": "a4"},
            {"mode": "online-stock-take", "paper": "a4"},
        ):
            page = self.client.get(self.url, params)
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, "Nil")

    def test_shelf_online_stock_take_save_count(self):
        from shops.services import set_company_pos_setting
        from items.models import OnlineStockTakeSavedCount

        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        shelf_item = self._shelf_item()

        page = self.client.post(
            f"{self.url}?mode=online-stock-take&stock=shelf",
            {
                "mode": "online-stock-take",
                "shop_id": str(self.shop.pk),
                "item_id": str(shelf_item.pk),
                "qty": "4",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.json()["ok"])

        page = self.client.post(
            f"{self.url}?mode=online-stock-take&stock=shelf",
            {
                "mode": "online-stock-take",
                "action": "save_count",
                "shop_id": str(self.shop.pk),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.json()["ok"])
        saved = OnlineStockTakeSavedCount.objects.get()
        self.assertEqual(saved.stock_kind, "shelf")
        self.assertEqual(saved.payload["lines"][0]["name"], "IT SHELF WIDGET")

        page = self.client.get(
            self.url,
            {
                "mode": "online-stock-take",
                "stock": "shelf",
                "saved": saved.pk,
                "download": "1",
            },
        )
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page["Content-Type"], "application/pdf")

        page = self.client.get(
            self.url,
            {
                "mode": "online-stock-take",
                "stock": "shelf",
                "saved": saved.pk,
                "paper": "a4",
            },
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "IT SHELF WIDGET")
        self.assertContains(page, "Shelf stock count")


class StockSerialMovementsShopFilterTests(TestCase):
    def setUp(self):
        self.password = "serial-mov-pass"
        self.user = User.objects.create_user(
            username="840031",
            password=self.password,
            email="serial-mov@test.local",
            first_name="SERIAL",
            last_name="MOV",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840031",
            phone_country_code="+254",
            phone_number="700000943",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop_a = Shop.objects.create(
            name="SERIAL SHOP A",
            location="NAIROBI",
            email="serial-a@test.local",
            phone_number="0700000943",
            login_code="840131",
            password_hash="x",
            created_by=self.profile,
        )
        self.shop_b = Shop.objects.create(
            name="SERIAL SHOP B",
            location="MOMBASA",
            email="serial-b@test.local",
            phone_number="0700000944",
            login_code="840132",
            password_hash="x",
            created_by=self.profile,
        )
        from items.models import Item, StockMovement, StockMovementLine, StockMovementType

        self.item = Item.objects.create(
            category="PHONES",
            name="SERIAL HANDSET",
            minimum_selling_price=Decimal("1000.00"),
            shop_price=Decimal("1500.00"),
            track_serial_number=True,
            created_by=self.profile,
        )
        for shop, serial in ((self.shop_a, "SNA-001"), (self.shop_b, "SNB-001")):
            movement = StockMovement.objects.create(
                movement_type=StockMovementType.IN,
                shop=shop,
                created_by=self.profile,
            )
            StockMovementLine.objects.create(
                movement=movement,
                item=self.item,
                quantity=1,
                serial_numbers=[serial],
            )

    def test_shop_dropdown_and_filter(self):
        self.client.login(username="840031", password=self.password)
        year = timezone.localdate().year
        all_resp = self.client.get(
            "/it-support/stock-management/",
            {"mode": "serial-movements", "range": "year", "year": year},
        )
        self.assertEqual(all_resp.status_code, 200)
        self.assertContains(all_resp, 'name="shop_id"')
        self.assertContains(all_resp, "All shops")
        self.assertContains(all_resp, "SERIAL SHOP A")
        self.assertContains(all_resp, "SERIAL SHOP B")
        self.assertContains(all_resp, "SNA-001")
        self.assertContains(all_resp, "SNB-001")
        self.assertEqual(all_resp.context["selected_shop_ids"], set())

        filtered = self.client.get(
            "/it-support/stock-management/",
            {
                "mode": "serial-movements",
                "range": "year",
                "year": year,
                "shop_id": self.shop_a.pk,
            },
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(filtered.context["selected_shop_ids"], {self.shop_a.pk})
        self.assertContains(filtered, "SNA-001")
        self.assertNotContains(filtered, "SNB-001")
        serials = [row["serial_number"] for row in filtered.context["rows"]]
        self.assertEqual(serials, ["SNA-001"])

    def test_status_filter(self):
        from items.models import StockMovement, StockMovementLine, StockMovementType

        out_movement = StockMovement.objects.create(
            movement_type=StockMovementType.OUT,
            shop=self.shop_a,
            created_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=out_movement,
            item=self.item,
            quantity=1,
            serial_numbers=["SNA-OUT-1"],
        )

        self.client.login(username="840031", password=self.password)
        year = timezone.localdate().year
        page = self.client.get(
            "/it-support/stock-management/",
            {"mode": "serial-movements", "range": "year", "year": year},
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="event_type"')
        self.assertContains(page, "Status")
        self.assertEqual(page.context["event_filter"], "all")
        self.assertContains(page, "SNA-001")
        self.assertContains(page, "SNA-OUT-1")

        stock_in = self.client.get(
            "/it-support/stock-management/",
            {
                "mode": "serial-movements",
                "range": "year",
                "year": year,
                "event_type": "in",
            },
        )
        self.assertEqual(stock_in.status_code, 200)
        self.assertEqual(stock_in.context["event_filter"], "in")
        self.assertContains(stock_in, "SNA-001")
        self.assertNotContains(stock_in, "SNA-OUT-1")

        stock_out = self.client.get(
            "/it-support/stock-management/",
            {
                "mode": "serial-movements",
                "range": "year",
                "year": year,
                "event_type": "out",
            },
        )
        self.assertEqual(stock_out.status_code, 200)
        self.assertEqual(stock_out.context["event_filter"], "out")
        self.assertContains(stock_out, "SNA-OUT-1")
        self.assertNotContains(stock_out, "SNA-001")


class StockSerialDetailShopFilterTests(TestCase):
    def setUp(self):
        self.password = "serial-detail-pass"
        self.user = User.objects.create_user(
            username="840032",
            password=self.password,
            email="serial-detail@test.local",
            first_name="SERIAL",
            last_name="DETAIL",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840032",
            phone_country_code="+254",
            phone_number="700000945",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop_a = Shop.objects.create(
            name="DETAIL SHOP A",
            location="NAIROBI",
            email="detail-a@test.local",
            phone_number="0700000945",
            login_code="840145",
            password_hash="x",
            created_by=self.profile,
        )
        self.shop_b = Shop.objects.create(
            name="DETAIL SHOP B",
            location="MOMBASA",
            email="detail-b@test.local",
            phone_number="0700000946",
            login_code="840146",
            password_hash="x",
            created_by=self.profile,
        )
        from items.models import Item, ItemSerial, ItemSerialStatus

        self.item = Item.objects.create(
            category="PHONES",
            name="DETAIL HANDSET",
            minimum_selling_price=Decimal("1000.00"),
            shop_price=Decimal("1500.00"),
            track_serial_number=True,
            created_by=self.profile,
        )
        ItemSerial.objects.create(
            item=self.item,
            shop=self.shop_a,
            serial_number="SDA-IN-1",
            is_available=True,
        )
        ItemSerial.objects.create(
            item=self.item,
            shop=self.shop_b,
            serial_number="SDB-IN-1",
            is_available=True,
        )
        ItemSerial.objects.create(
            item=self.item,
            shop=self.shop_a,
            serial_number="SDA-OUT-1",
            is_available=False,
            status_override=ItemSerialStatus.OUT,
        )
        ItemSerial.objects.create(
            item=self.item,
            shop=self.shop_b,
            serial_number="SDB-OUT-1",
            is_available=False,
            status_override=ItemSerialStatus.OUT,
        )
        self.detail_url = f"/it-support/stock-management/serials/{self.item.pk}/"

    def test_shop_dropdown_and_filter(self):
        self.client.login(username="840032", password=self.password)
        all_resp = self.client.get(self.detail_url, {"status": "out", "q": ""})
        self.assertEqual(all_resp.status_code, 200)
        self.assertContains(all_resp, 'name="shop_id"')
        self.assertContains(all_resp, "All shops")
        self.assertContains(all_resp, "DETAIL SHOP A")
        self.assertContains(all_resp, "DETAIL SHOP B")
        self.assertEqual(all_resp.context["selected_shop_ids"], set())
        self.assertContains(all_resp, "SDA-OUT-1")
        self.assertContains(all_resp, "SDB-OUT-1")
        self.assertNotContains(all_resp, "SDA-IN-1")
        self.assertNotContains(all_resp, "SDB-IN-1")
        self.assertEqual(all_resp.context["out_count"], 2)

        filtered = self.client.get(
            self.detail_url,
            {"status": "out", "q": "", "shop_id": self.shop_a.pk},
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(filtered.context["selected_shop_ids"], {self.shop_a.pk})
        self.assertContains(filtered, "SDA-OUT-1")
        self.assertNotContains(filtered, "SDB-OUT-1")
        self.assertEqual(filtered.context["out_count"], 1)
        self.assertEqual(filtered.context["in_stock_count"], 1)
        serials = [row["serial_number"] for row in filtered.context["rows"]]
        self.assertEqual(serials, ["SDA-OUT-1"])

    def test_time_range_filter(self):
        from datetime import datetime

        from django.utils import timezone

        from items.models import ItemSerial

        tz = timezone.get_current_timezone()
        ItemSerial.objects.filter(serial_number="SDA-OUT-1").update(
            updated_at=timezone.make_aware(datetime(2025, 3, 10, 12, 0), tz)
        )
        ItemSerial.objects.filter(serial_number="SDB-OUT-1").update(
            updated_at=timezone.make_aware(datetime(2025, 5, 2, 9, 0), tz)
        )
        self.client.login(username="840032", password=self.password)

        all_time = self.client.get(self.detail_url, {"status": "out"})
        self.assertEqual(all_time.context["report_range"], "all")
        self.assertEqual(all_time.context["out_count"], 2)
        self.assertContains(all_time, 'name="range"')

        cases = [
            ({"range": "day", "date": "2025-03-10"}, ["SDA-OUT-1"]),
            ({"range": "month", "month": "2025-05"}, ["SDB-OUT-1"]),
            (
                {"range": "period", "date_from": "2025-03-01", "date_to": "2025-05-31"},
                ["SDA-OUT-1", "SDB-OUT-1"],
            ),
            ({"range": "year", "year": "2024"}, []),
        ]
        for params, expected in cases:
            resp = self.client.get(self.detail_url, {"status": "out", **params})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.context["report_range"], params["range"])
            serials = [row["serial_number"] for row in resp.context["rows"]]
            self.assertEqual(serials, expected, params)
            self.assertEqual(resp.context["out_count"], len(expected))

    def test_returned_serials_show_where_they_are_now(self):
        from shops.models import (
            ShopPaymentMethod,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptLine,
            ShopReceiptStatus,
        )

        from items.models import ItemSerial

        now = timezone.now()
        returned_at = now - timedelta(days=5)
        for serial_number, available in (
            ("RET-IN-1", True),
            ("RET-OUT-1", False),
            ("RET-SOLD-1", False),
        ):
            ItemSerial.objects.create(
                item=self.item,
                shop=self.shop_a,
                serial_number=serial_number,
                is_available=available,
            )

        def make_receipt(number, serials, returned, created_at):
            receipt = ShopReceipt.objects.create(
                shop=self.shop_a,
                receipt_number=number,
                kind=ShopReceiptKind.SALE,
                payment_method=ShopPaymentMethod.CASH,
                subtotal=Decimal("1500.00"),
                total=Decimal("1500.00"),
                amount_paid=Decimal("1500.00"),
                cash_amount=Decimal("1500.00"),
                created_by=self.profile,
                status=(
                    ShopReceiptStatus.PARTIAL_RETURN
                    if returned
                    else ShopReceiptStatus.ACTIVE
                ),
                last_returned_at=returned_at if returned else None,
            )
            ShopReceipt.objects.filter(pk=receipt.pk).update(created_at=created_at)
            ShopReceiptLine.objects.create(
                receipt=receipt,
                item=self.item,
                item_name=self.item.name,
                quantity=len(serials),
                returned_quantity=len(returned),
                unit_price=Decimal("1500.00"),
                line_total=Decimal("0.00"),
                serial_numbers=serials,
                returned_serial_numbers=returned,
            )

        returned_serials = ["RET-IN-1", "RET-OUT-1", "RET-SOLD-1"]
        make_receipt(
            "RET-SALE-1", returned_serials, returned_serials, now - timedelta(days=10)
        )
        make_receipt("RET-SALE-2", ["RET-SOLD-1"], [], now - timedelta(days=1))

        self.client.login(username="840032", password=self.password)
        resp = self.client.get(self.detail_url, {"status": "returned"})
        self.assertEqual(resp.status_code, 200)
        by_serial = {row["serial_number"]: row for row in resp.context["rows"]}
        self.assertEqual(set(by_serial), set(returned_serials))
        self.assertEqual(by_serial["RET-IN-1"]["returned_after"], "in_stock")
        self.assertEqual(by_serial["RET-OUT-1"]["returned_after"], "out")
        self.assertEqual(by_serial["RET-SOLD-1"]["returned_after"], "sold")
        self.assertEqual(by_serial["RET-SOLD-1"]["receipt_number"], "RET-SALE-2")
        self.assertEqual(resp.context["returned_count"], 3)
        self.assertEqual(resp.context["returned_in_stock_count"], 1)
        self.assertEqual(resp.context["returned_out_count"], 1)
        self.assertEqual(resp.context["returned_sold_count"], 1)
        self.assertContains(resp, "Now stocked out")

        for status, expected in (
            ("returned_in_stock", ["RET-IN-1"]),
            ("returned_out", ["RET-OUT-1"]),
            ("returned_sold", ["RET-SOLD-1"]),
        ):
            filtered = self.client.get(self.detail_url, {"status": status})
            serials = [row["serial_number"] for row in filtered.context["rows"]]
            self.assertEqual(serials, expected, status)

        sold = self.client.get(self.detail_url, {"status": "sold"})
        self.assertEqual(sold.context["rows"], [])


class StockSerialsIndexScanSearchTests(TestCase):
    def setUp(self):
        self.password = "serial-index-pass"
        self.user = User.objects.create_user(
            username="840033",
            password=self.password,
            email="serial-index@test.local",
            first_name="SERIAL",
            last_name="INDEX",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840033",
            phone_country_code="+254",
            phone_number="700000946",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="INDEX SHOP",
            location="NAIROBI",
            email="index-shop@test.local",
            phone_number="0700000947",
            login_code="840147",
            password_hash="x",
            created_by=self.profile,
        )
        from items.models import Item, ItemSerial

        self.item = Item.objects.create(
            category="PHONES",
            name="INDEX HANDSET",
            minimum_selling_price=Decimal("1000.00"),
            shop_price=Decimal("1500.00"),
            track_serial_number=True,
            created_by=self.profile,
        )
        ItemSerial.objects.create(
            item=self.item,
            shop=self.shop,
            serial_number="SIX-001",
            is_available=True,
        )
        self.index_url = "/it-support/stock-management/"
        self.detail_url = f"/it-support/stock-management/serials/{self.item.pk}/"

    def test_exact_serial_redirects_to_item_detail(self):
        self.client.login(username="840033", password=self.password)
        resp = self.client.get(
            self.index_url, {"mode": "serials", "q": "SIX-001"}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp["Location"], f"{self.detail_url}?q=SIX-001"
        )

    def test_partial_serial_shows_owning_item(self):
        self.client.login(username="840033", password=self.password)
        resp = self.client.get(self.index_url, {"mode": "serials", "q": "SIX-"})
        self.assertEqual(resp.status_code, 200)
        rows = resp.context["rows"]
        self.assertEqual([row["item"].pk for row in rows], [self.item.pk])
        self.assertTrue(rows[0]["serial_match"])
        self.assertContains(resp, f"{self.detail_url}?q=SIX-")

    def test_item_name_search_does_not_redirect(self):
        self.client.login(username="840033", password=self.password)
        resp = self.client.get(self.index_url, {"mode": "serials", "q": "HANDSET"})
        self.assertEqual(resp.status_code, 200)
        rows = resp.context["rows"]
        self.assertEqual([row["item"].pk for row in rows], [self.item.pk])
        self.assertFalse(rows[0]["serial_match"])


class DecimalStockQuantityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="840099",
            password="decimal-pass",
            email="decimal-stock@test.local",
            first_name="DECIMAL",
            last_name="STOCK",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840099",
            phone_country_code="+254",
            phone_number="700000999",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="DECIMAL SHOP",
            location="NAIROBI",
            email="decimal-shop@test.local",
            phone_number="0700000999",
            login_code="840999",
            password_hash="x",
            created_by=self.profile,
        )
        from items.models import Item
        from shops.models import CompanyStockSettings

        settings_row, _ = CompanyStockSettings.objects.get_or_create(pk=1)
        settings_row.require_buying_price_on_in = True
        settings_row.require_supplier_on_in = False
        settings_row.require_payment_status_on_in = False
        settings_row.require_reason_on_out = False
        settings_row.require_refund_on_out = False
        settings_row.save()
        from shops.services import _invalidate_stock_settings_cache

        _invalidate_stock_settings_cache()
        self.addCleanup(_invalidate_stock_settings_cache)

        self.item = Item.objects.create(
            category="BULK",
            name="DECIMAL RICE",
            minimum_selling_price=Decimal("20.00"),
            shop_price=Decimal("30.00"),
            created_by=self.profile,
        )
        self.serial_item = Item.objects.create(
            category="PHONES",
            name="SERIAL PHONE",
            minimum_selling_price=Decimal("1000.00"),
            shop_price=Decimal("1200.00"),
            track_serial_number=True,
            created_by=self.profile,
        )

    def test_decimal_stock_in_updates_qty_and_average_cost(self):
        from django.http import QueryDict

        from items.models import ShopStock, StockMovementType
        from items.services import apply_stock_movement

        data = QueryDict(mutable=True)
        data.update(
            {
                "shop_id": str(self.shop.pk),
                "item_id": str(self.item.pk),
                "quantity": "1.5",
                "buying_price": "12.50",
            }
        )
        apply_stock_movement(self.profile, StockMovementType.IN, data)

        stock = ShopStock.objects.get(shop=self.shop, item=self.item)
        self.item.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal("1.500"))
        self.assertEqual(self.item.stock, Decimal("1.500"))
        self.assertEqual(stock.average_cost, Decimal("12.50"))

    def test_decimal_stock_out_after_decimal_in(self):
        from django.http import QueryDict

        from items.models import ShopStock, StockMovementType
        from items.services import apply_stock_movement

        inbound = QueryDict(mutable=True)
        inbound.update(
            {
                "shop_id": str(self.shop.pk),
                "item_id": str(self.item.pk),
                "quantity": "1.5",
                "buying_price": "12.50",
            }
        )
        apply_stock_movement(self.profile, StockMovementType.IN, inbound)

        outbound = QueryDict(mutable=True)
        outbound.update(
            {
                "shop_id": str(self.shop.pk),
                "item_id": str(self.item.pk),
                "quantity": "0.5",
            }
        )
        apply_stock_movement(self.profile, StockMovementType.OUT, outbound)

        stock = ShopStock.objects.get(shop=self.shop, item=self.item)
        self.item.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal("1.000"))
        self.assertEqual(self.item.stock, Decimal("1.000"))

    def test_serial_stock_in_stays_whole_units_from_serial_count(self):
        from django.core.exceptions import ValidationError
        from django.http import QueryDict

        from items.models import ShopStock, StockMovementType
        from items.services import apply_stock_movement

        missing_serials = QueryDict(mutable=True)
        missing_serials.update(
            {
                "shop_id": str(self.shop.pk),
                "item_id": str(self.serial_item.pk),
                "quantity": "1.5",
                "buying_price": "900.00",
            }
        )
        with self.assertRaises(ValidationError):
            apply_stock_movement(self.profile, StockMovementType.IN, missing_serials)

        too_precise = QueryDict(mutable=True)
        too_precise.update(
            {
                "shop_id": str(self.shop.pk),
                "item_id": str(self.item.pk),
                "quantity": "1.2345",
                "buying_price": "12.50",
            }
        )
        with self.assertRaises(ValidationError):
            apply_stock_movement(self.profile, StockMovementType.IN, too_precise)

        good = QueryDict(mutable=True)
        good.update(
            {
                "shop_id": str(self.shop.pk),
                "item_id": str(self.serial_item.pk),
                "quantity": "1",
                "serial_numbers": "SN-A1",
                "buying_price": "900.00",
            }
        )
        apply_stock_movement(self.profile, StockMovementType.IN, good)
        stock = ShopStock.objects.get(shop=self.shop, item=self.serial_item)
        self.assertEqual(stock.quantity, Decimal("1.000"))

    def test_serial_transfer_requires_selected_serials(self):
        from django.core.exceptions import ValidationError
        from django.http import QueryDict

        from items.models import (
            ItemSerial,
            ShopStock,
            StockMovementType,
            StockRequestStatus,
        )
        from items.services import apply_stock_movement, respond_to_stock_request

        destination = Shop.objects.create(
            name="DECIMAL DEST",
            location="MOMBASA",
            email="decimal-dest@test.local",
            phone_number="0700000998",
            login_code="840998",
            password_hash="x",
            created_by=self.profile,
        )
        inbound = QueryDict(mutable=True)
        inbound.update(
            {
                "shop_id": str(self.shop.pk),
                "item_id": str(self.serial_item.pk),
                "serial_numbers": "SN-TX-1\nSN-TX-2",
                "buying_price": "900.00",
            }
        )
        apply_stock_movement(self.profile, StockMovementType.IN, inbound)
        self.assertEqual(
            ShopStock.objects.get(shop=self.shop, item=self.serial_item).quantity,
            Decimal("2.000"),
        )

        # Quantity-only transfer of more than the serials in stock fails.
        shortfall = QueryDict(mutable=True)
        shortfall.update(
            {
                "shop_id": str(self.shop.pk),
                "requested_from_shop_id": str(destination.pk),
                "item_id": str(self.serial_item.pk),
                "quantity": "3",
            }
        )
        with self.assertRaises(ValidationError):
            apply_stock_movement(self.profile, StockMovementType.REQUEST, shortfall)

        transfer = QueryDict(mutable=True)
        transfer.update(
            {
                "shop_id": str(self.shop.pk),
                "requested_from_shop_id": str(destination.pk),
                "item_id": str(self.serial_item.pk),
                "serial_numbers": "SN-TX-1\nSN-TX-2",
            }
        )
        movement = apply_stock_movement(
            self.profile, StockMovementType.REQUEST, transfer
        )
        line = movement.lines.get()
        self.assertEqual(line.quantity, Decimal("2.000"))
        self.assertEqual(line.serial_numbers, ["SN-TX-1", "SN-TX-2"])
        self.assertEqual(movement.request_status, StockRequestStatus.PENDING)
        # Pending transfer does not move stock yet.
        self.assertEqual(
            ShopStock.objects.get(shop=self.shop, item=self.serial_item).quantity,
            Decimal("2.000"),
        )

        respond_to_stock_request(
            movement=movement,
            profile=self.profile,
            decision="accept",
            login_code=self.profile.employee_id,
            quantities_by_line={str(line.pk): "2"},
        )
        self.assertEqual(
            ShopStock.objects.get(shop=self.shop, item=self.serial_item).quantity,
            Decimal("0.000"),
        )
        self.assertEqual(
            ShopStock.objects.get(shop=destination, item=self.serial_item).quantity,
            Decimal("2.000"),
        )
        self.assertEqual(
            set(
                ItemSerial.objects.filter(
                    item=self.serial_item, shop=destination, is_available=True
                ).values_list("serial_number", flat=True)
            ),
            {"SN-TX-1", "SN-TX-2"},
        )

    def test_serial_transfer_quantity_only_autopicks_serials(self):
        from django.http import QueryDict

        from items.models import (
            ItemSerial,
            ShopStock,
            StockMovementType,
            StockRequestStatus,
        )
        from items.services import apply_stock_movement, respond_to_stock_request

        destination = Shop.objects.create(
            name="DECIMAL DEST",
            location="MOMBASA",
            email="decimal-dest@test.local",
            phone_number="0700000998",
            login_code="840998",
            password_hash="x",
            created_by=self.profile,
        )
        inbound = QueryDict(mutable=True)
        inbound.update(
            {
                "shop_id": str(self.shop.pk),
                "item_id": str(self.serial_item.pk),
                "serial_numbers": "SN-AP-1\nSN-AP-2\nSN-AP-3",
                "buying_price": "900.00",
            }
        )
        apply_stock_movement(self.profile, StockMovementType.IN, inbound)

        transfer = QueryDict(mutable=True)
        transfer.update(
            {
                "shop_id": str(self.shop.pk),
                "requested_from_shop_id": str(destination.pk),
                "item_id": str(self.serial_item.pk),
                "quantity": "2",
            }
        )
        movement = apply_stock_movement(
            self.profile, StockMovementType.REQUEST, transfer
        )
        line = movement.lines.get()
        self.assertEqual(line.quantity, Decimal("2.000"))
        self.assertEqual(len(line.serial_numbers), 2)
        self.assertTrue(
            set(line.serial_numbers).issubset({"SN-AP-1", "SN-AP-2", "SN-AP-3"})
        )
        self.assertEqual(movement.request_status, StockRequestStatus.PENDING)

        respond_to_stock_request(
            movement=movement,
            profile=self.profile,
            decision="accept",
            login_code=self.profile.employee_id,
            quantities_by_line={str(line.pk): "2"},
        )
        self.assertEqual(
            ShopStock.objects.get(shop=self.shop, item=self.serial_item).quantity,
            Decimal("1.000"),
        )
        self.assertEqual(
            ShopStock.objects.get(shop=destination, item=self.serial_item).quantity,
            Decimal("2.000"),
        )
        self.assertEqual(
            set(
                ItemSerial.objects.filter(
                    item=self.serial_item, shop=destination, is_available=True
                ).values_list("serial_number", flat=True)
            ),
            set(line.serial_numbers),
        )

    def test_serial_transfer_quantity_only_rejects_fractional_qty(self):
        from django.core.exceptions import ValidationError
        from django.http import QueryDict

        from items.models import StockMovementType
        from items.services import apply_stock_movement

        destination = Shop.objects.create(
            name="DECIMAL DEST",
            location="MOMBASA",
            email="decimal-dest@test.local",
            phone_number="0700000998",
            login_code="840998",
            password_hash="x",
            created_by=self.profile,
        )
        inbound = QueryDict(mutable=True)
        inbound.update(
            {
                "shop_id": str(self.shop.pk),
                "item_id": str(self.serial_item.pk),
                "serial_numbers": "SN-FR-1\nSN-FR-2",
                "buying_price": "900.00",
            }
        )
        apply_stock_movement(self.profile, StockMovementType.IN, inbound)

        fractional = QueryDict(mutable=True)
        fractional.update(
            {
                "shop_id": str(self.shop.pk),
                "requested_from_shop_id": str(destination.pk),
                "item_id": str(self.serial_item.pk),
                "quantity": "1.5",
            }
        )
        with self.assertRaises(ValidationError):
            apply_stock_movement(self.profile, StockMovementType.REQUEST, fractional)


class RequestItemAuditTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="840088",
            password="audit-pass",
            email="request-audit@test.local",
            first_name="REQUEST",
            last_name="AUDIT",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840088",
            phone_country_code="+254",
            phone_number="700000888",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop_a = Shop.objects.create(
            name="AUDIT SHOP A",
            location="NAIROBI",
            email="audit-a@test.local",
            phone_number="0700000888",
            login_code="840888",
            password_hash="x",
            created_by=self.profile,
        )
        self.shop_b = Shop.objects.create(
            name="AUDIT SHOP B",
            location="MOMBASA",
            email="audit-b@test.local",
            phone_number="0700000889",
            login_code="840889",
            password_hash="x",
            created_by=self.profile,
        )
        from items.models import Item, StockMovement, StockMovementLine, StockMovementType, StockRequestStatus

        self.item = Item.objects.create(
            category="BULK",
            name="AUDIT CABLE",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        self.other = Item.objects.create(
            category="BULK",
            name="OTHER CABLE",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        self.movement = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop_a,
            requested_from_shop=self.shop_b,
            request_status=StockRequestStatus.FULFILLED,
            created_by=self.profile,
            responded_by=self.profile,
            responded_at=timezone.now(),
        )
        StockMovementLine.objects.create(
            movement=self.movement,
            item=self.item,
            quantity=Decimal("2.500"),
        )
        StockMovementLine.objects.create(
            movement=self.movement,
            item=self.other,
            quantity=Decimal("1"),
        )

    def test_list_requests_filters_by_item(self):
        from items.services import list_stock_requests_for_profile

        rows = list_stock_requests_for_profile(self.profile, item_id=self.item.pk)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].pk, self.movement.pk)

        empty = list_stock_requests_for_profile(self.profile, item_id=999999)
        self.assertEqual(empty, [])

    def test_build_request_item_audit_rows(self):
        from items.services import (
            build_request_item_audit_rows,
            list_stock_requests_for_profile,
        )

        requests = list_stock_requests_for_profile(self.profile, item_id=self.item.pk)
        rows, item, summary = build_request_item_audit_rows(requests, self.item.pk)
        self.assertEqual(item.pk, self.item.pk)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["quantity"], Decimal("2.500"))
        self.assertEqual(summary["fulfilled"], Decimal("2.500"))
        self.assertEqual(summary["count"], 1)

    def test_request_audits_page_includes_transfer_view_eye(self):
        from items.models import StockMovement, StockMovementLine, StockMovementType, StockRequestStatus

        declined = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop_a,
            requested_from_shop=self.shop_b,
            request_status=StockRequestStatus.DECLINED,
            created_by=self.profile,
            responded_by=self.profile,
            responded_at=timezone.now(),
        )
        StockMovementLine.objects.create(
            movement=declined,
            item=self.item,
            quantity=Decimal("1"),
        )

        self.client.force_login(self.user)
        response = self.client.get(
            "/it-support/stock-management/",
            {
                "mode": "request-audits",
                "range": "year",
                "year": str(timezone.localdate().year),
                "status": "all",
            },
        )
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('data-stock-request-view', body)
        self.assertIn('data-stock-request-view-modal', body)
        self.assertIn(f'data-request-id="{self.movement.pk}"', body)
        self.assertIn(f'data-request-status="fulfilled"', body)
        self.assertIn(f'data-request-id="{declined.pk}"', body)
        self.assertIn('data-request-status="declined"', body)
        self.assertIn("AUDIT CABLE", body)

    def test_cancel_pending_transfer_requires_reason_and_keeps_stock(self):
        from items.models import (
            ShopStock,
            StockMovement,
            StockMovementLine,
            StockMovementType,
            StockRequestStatus,
        )
        from items.services import cancel_pending_stock_transfer

        ShopStock.objects.create(shop=self.shop_a, item=self.item, quantity=Decimal("5"))
        pending = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop_a,
            requested_from_shop=self.shop_b,
            request_status=StockRequestStatus.PENDING,
            created_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=pending,
            item=self.item,
            quantity=Decimal("2"),
        )

        with self.assertRaises(Exception):
            cancel_pending_stock_transfer(
                movement=pending, profile=self.profile, reason=""
            )

        self.client.force_login(self.user)
        page = self.client.get("/it-support/stock-management/", {"mode": "request"})
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertIn("data-stock-request-cancel-modal", body)
        self.assertIn("data-stock-request-confirm-modal", body)
        self.assertIn('data-stock-request-confirm', body)
        self.assertIn(f'data-request-id="{pending.pk}"', body)
        self.assertIn("Cancel transfer", body)
        self.assertIn("Confirm receipt", body)

        cancel_pending_stock_transfer(
            movement=pending,
            profile=self.profile,
            reason="Wrong quantity",
        )
        pending.refresh_from_db()
        self.assertEqual(pending.request_status, StockRequestStatus.DECLINED)
        self.assertEqual(pending.response_note, "Wrong quantity")
        self.assertEqual(
            ShopStock.objects.get(shop=self.shop_a, item=self.item).quantity,
            Decimal("5.000"),
        )

        other = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop_a,
            requested_from_shop=self.shop_b,
            request_status=StockRequestStatus.PENDING,
            created_by=self.profile,
        )
        StockMovementLine.objects.create(
            movement=other,
            item=self.item,
            quantity=Decimal("1"),
        )
        response = self.client.post(
            "/it-support/stock-management/?mode=request",
            {
                "action": "cancel_transfer",
                "mode": "request",
                "movement_id": str(other.pk),
                "cancel_reason": "Wrong quantity — sent 1 instead of 3",
                "ajax": "1",
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        other.refresh_from_db()
        self.assertEqual(other.request_status, StockRequestStatus.DECLINED)
        self.assertIn("Wrong quantity", other.response_note)

    def test_confirm_pending_transfer_from_stock_management(self):
        from items.models import (
            ShopStock,
            StockMovement,
            StockMovementLine,
            StockMovementType,
            StockRequestStatus,
        )

        ShopStock.objects.create(shop=self.shop_a, item=self.item, quantity=Decimal("5"))
        pending = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop_a,
            requested_from_shop=self.shop_b,
            request_status=StockRequestStatus.PENDING,
            created_by=self.profile,
        )
        line = StockMovementLine.objects.create(
            movement=pending,
            item=self.item,
            quantity=Decimal("2"),
        )

        self.client.force_login(self.user)
        mismatch = self.client.post(
            "/it-support/stock-management/?mode=request",
            {
                "action": "respond_transfer",
                "mode": "request",
                "movement_id": str(pending.pk),
                "decision": "accept",
                "login_code": self.profile.employee_id,
                f"qty_{line.pk}": "1",
                "ajax": "1",
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(mismatch.status_code, 400)
        pending.refresh_from_db()
        self.assertEqual(pending.request_status, StockRequestStatus.PENDING)

        response = self.client.post(
            "/it-support/stock-management/?mode=request",
            {
                "action": "respond_transfer",
                "mode": "request",
                "movement_id": str(pending.pk),
                "decision": "accept",
                "login_code": self.profile.employee_id,
                f"qty_{line.pk}": "2",
                "ajax": "1",
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        pending.refresh_from_db()
        self.assertEqual(pending.request_status, StockRequestStatus.FULFILLED)
        self.assertEqual(
            ShopStock.objects.get(shop=self.shop_a, item=self.item).quantity,
            Decimal("3.000"),
        )
        self.assertEqual(
            ShopStock.objects.get(shop=self.shop_b, item=self.item).quantity,
            Decimal("2.000"),
        )

    def test_decline_transfer_requires_reason(self):
        from django.core.exceptions import ValidationError

        from items.models import StockMovement, StockMovementLine, StockMovementType, StockRequestStatus
        from items.services import respond_to_stock_request

        pending = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop_a,
            requested_from_shop=self.shop_b,
            request_status=StockRequestStatus.PENDING,
            created_by=self.profile,
        )
        line = StockMovementLine.objects.create(
            movement=pending,
            item=self.item,
            quantity=Decimal("2"),
        )

        with self.assertRaises(ValidationError):
            respond_to_stock_request(
                movement=pending,
                profile=self.profile,
                decision="decline",
                login_code=self.profile.employee_id,
                reason="",
            )

        respond_to_stock_request(
            movement=pending,
            profile=self.profile,
            decision="decline",
            login_code=self.profile.employee_id,
            reason="Wrong quantity",
            quantities_by_line={str(line.pk): "1"},
        )
        pending.refresh_from_db()
        self.assertEqual(pending.request_status, StockRequestStatus.DECLINED)
        self.assertEqual(pending.response_note, "Wrong quantity")


class StockSerialReturnClientStatusTests(TestCase):
    def setUp(self):
        from items.models import Item, ItemSerial, ShopStock
        from shops.models import (
            Client,
            ShopPaymentMethod,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptLine,
            ShopReceiptStatus,
        )

        self.password = "return-status-pass"
        self.user = User.objects.create_user(
            username="840099",
            password=self.password,
            email="return-status@test.local",
            first_name="RETURN",
            last_name="STATUS",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840099",
            phone_country_code="+254",
            phone_number="700000999",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="RETURN STATUS SHOP",
            location="NAIROBI",
            email="return-status-shop@test.local",
            phone_number="0700000999",
            login_code="840199",
            password_hash="x",
            created_by=self.profile,
        )
        self.customer = Client.objects.create(
            full_name="RETURN STATUS CLIENT",
            phone_number="0700004999",
            phone_normalized="254700004999",
            created_by=self.profile,
        )
        self.item = Item.objects.create(
            category="ROUTERS",
            name="RETURN STATUS ROUTER",
            minimum_selling_price=Decimal("80.00"),
            shop_price=Decimal("100.00"),
            track_serial_number=True,
            created_by=self.profile,
        )
        ShopStock.objects.create(
            shop=self.shop,
            item=self.item,
            quantity=Decimal("1"),
            average_cost=Decimal("60.00"),
        )
        self.serial = ItemSerial.objects.create(
            item=self.item,
            shop=self.shop,
            serial_number="RTR-RET-1",
            is_available=True,
        )
        receipt = ShopReceipt.objects.create(
            shop=self.shop,
            client=self.customer,
            receipt_number="SALE-RTR-1",
            kind=ShopReceiptKind.SALE,
            payment_method=ShopPaymentMethod.CASH,
            subtotal=Decimal("100.00"),
            tax_percent=Decimal("0.00"),
            tax_amount=Decimal("0.00"),
            total=Decimal("100.00"),
            amount_paid=Decimal("100.00"),
            cash_amount=Decimal("100.00"),
            mpesa_amount=Decimal("0.00"),
            created_by=self.profile,
            status=ShopReceiptStatus.ACTIVE,
            last_returned_by=self.profile,
        )
        ShopReceiptLine.objects.create(
            receipt=receipt,
            item=self.item,
            item_name=self.item.name,
            quantity=1,
            returned_quantity=1,
            unit_price=Decimal("100.00"),
            unit_cost=Decimal("60.00"),
            line_total=Decimal("100.00"),
            line_cogs=Decimal("60.00"),
            serial_numbers=["RTR-RET-1"],
            returned_serial_numbers=["RTR-RET-1"],
            return_batches=[
                {
                    "qty": 1,
                    "at": timezone.now().isoformat(),
                    "by_id": self.profile.pk,
                    "serials": ["RTR-RET-1"],
                    "reason": "Faulty unit",
                }
            ],
        )
        self.url = f"/it-support/stock-management/serials/returns/{self.customer.pk}/"

    def test_page_shows_status_reason_and_action(self):
        self.client.login(username="840099", password=self.password)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "RTR-RET-1")
        self.assertContains(response, "Returned")
        self.assertContains(response, "Faulty unit")
        self.assertContains(response, "Change status")
        self.assertContains(response, 'name="reason"')

    def test_post_updates_status_and_reason(self):
        from items.models import ItemSerial, ItemSerialStatus

        self.client.login(username="840099", password=self.password)
        response = self.client.post(
            self.url,
            {
                "item_id": self.item.pk,
                "serial_number": "RTR-RET-1",
                "status": ItemSerialStatus.IN_STOCK,
                "reason": "Repaired and restocked",
            },
        )
        self.assertEqual(response.status_code, 302)
        serial = ItemSerial.objects.get(pk=self.serial.pk)
        self.assertTrue(serial.is_available)
        self.assertEqual(serial.status_reason, "Repaired and restocked")
        page = self.client.get(self.url)
        self.assertContains(page, "In stock")
        self.assertContains(page, "Repaired and restocked")
class SuspendedItemsPageTests(TestCase):
    def setUp(self):
        from items.models import Item, ShopStock

        self.password = "susp-pass"
        self.user = User.objects.create_user(
            username="840077",
            password=self.password,
            email="susp@test.local",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840077",
            phone_country_code="+254",
            phone_number="700000991",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop_a = Shop.objects.create(
            name="SUSP SHOP A",
            location="NAIROBI",
            email="susp-a@test.local",
            phone_number="0700000991",
            login_code="840171",
            password_hash="x",
            created_by=self.profile,
        )
        self.shop_b = Shop.objects.create(
            name="SUSP SHOP B",
            location="MOMBASA",
            email="susp-b@test.local",
            phone_number="0700000992",
            login_code="840172",
            password_hash="x",
            created_by=self.profile,
        )
        self.item = Item.objects.create(
            category="CABLES",
            name="SUSPENDED CABLE",
            minimum_selling_price=Decimal("100.00"),
            shop_price=Decimal("150.00"),
            is_suspended=True,
            created_by=self.profile,
        )
        self.active_item = Item.objects.create(
            category="CABLES",
            name="ACTIVE CABLE",
            minimum_selling_price=Decimal("50.00"),
            shop_price=Decimal("70.00"),
            created_by=self.profile,
        )
        ShopStock.objects.create(shop=self.shop_a, item=self.item, quantity=3)
        ShopStock.objects.create(shop=self.shop_b, item=self.item, quantity=7)
        self.client.login(username="840077", password=self.password)

    def test_item_management_links_to_suspended_page(self):
        response = self.client.get("/it-support/item-management/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Suspended items")
        self.assertContains(response, "mode=suspended")

    def test_suspended_page_lists_stock_per_shop(self):
        response = self.client.get("/it-support/item-management/?mode=suspended")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "SUSPENDED CABLE")
        self.assertContains(response, "SUSP SHOP A")
        self.assertContains(response, "SUSP SHOP B")
        self.assertNotContains(response, "ACTIVE CABLE")
        content = response.content.decode()
        self.assertIn("<strong>3</strong>", content)
        self.assertIn("<strong>7</strong>", content)
        self.assertIn("<strong>10</strong>", content)

    def test_unsuspend_action_reactivates_item(self):
        response = self.client.post(
            "/it-support/item-management/?mode=suspended",
            {"action": "unsuspend", "item_id": self.item.pk},
        )
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertFalse(self.item.is_suspended)
        page = self.client.get("/it-support/item-management/?mode=suspended")
        self.assertContains(page, "No suspended items")
        self.assertNotContains(page, "data-item-row")

    def test_main_list_toggle_suspend_cannot_unsuspend(self):
        response = self.client.post(
            "/it-support/item-management/",
            {"action": "toggle_suspend", "item_id": self.item.pk},
        )
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_suspended)

    def test_main_list_toggle_suspend_still_suspends(self):
        response = self.client.post(
            "/it-support/item-management/",
            {"action": "toggle_suspend", "item_id": self.active_item.pk},
        )
        self.assertEqual(response.status_code, 302)
        self.active_item.refresh_from_db()
        self.assertTrue(self.active_item.is_suspended)

    def test_suspended_item_hidden_from_main_catalog(self):
        response = self.client.get("/it-support/item-management/catalog/")
        self.assertEqual(response.status_code, 200)
        names = [row["name"] for row in response.json()["items"]]
        self.assertIn("ACTIVE CABLE", names)
        self.assertNotIn("SUSPENDED CABLE", names)
        page = self.client.get("/it-support/item-management/")
        self.assertContains(page, 'data-item-total="1"')

    def test_suspended_item_hidden_from_discounts_and_images(self):
        for mode in ("discounts", "images"):
            response = self.client.get(f"/it-support/item-management/?mode={mode}")
            self.assertEqual(response.status_code, 200, mode)
            self.assertNotContains(response, "SUSPENDED CABLE")
            self.assertContains(response, "ACTIVE CABLE")

    def test_suspended_item_hidden_from_price_list(self):
        response = self.client.get("/it-support/item-management/price-list/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "SUSPENDED CABLE")
        self.assertContains(response, "ACTIVE CABLE")


class StockTakeDeadlineLockTests(TestCase):
    def setUp(self):
        from items.models import Item, ShopStock, StockTakeScope
        from items.stock_take import create_stock_take

        self.user = User.objects.create_user(
            username="850011",
            password="stock-take-pass",
            email="stock-take@test.local",
            first_name="STOCK",
            last_name="TAKE",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="850011",
            phone_country_code="+254",
            phone_number="700000950",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="STOCK TAKE SHOP",
            location="NAIROBI",
            email="stock-take-shop@test.local",
            phone_number="0700000950",
            login_code="850111",
            password_hash="x",
            created_by=self.profile,
        )
        self.item = Item.objects.create(
            category="CABLES",
            name="STOCK TAKE CABLE",
            minimum_selling_price=Decimal("100.00"),
            shop_price=Decimal("150.00"),
            created_by=self.profile,
        )
        ShopStock.objects.create(shop=self.shop, item=self.item, quantity=5)
        self.take = create_stock_take(
            profile=self.profile,
            scope_mode=StockTakeScope.ITEMS,
            categories=[],
            item_ids=[self.item.pk],
            shop_ids=[self.shop.pk],
            deadline=timezone.now() + timedelta(hours=2),
            note="Deadline lock test",
        )
        self.assignment = self.take.assignments.select_related("stock_take").get(
            shop=self.shop
        )
        self.count = self.assignment.counts.get(item=self.item)

    def test_submit_all_rejected_after_deadline(self):
        from django.core.exceptions import ValidationError
        from items.stock_take import submit_stock_take_counts

        self.take.deadline = timezone.now() - timedelta(minutes=1)
        self.take.save(update_fields=["deadline"])
        with self.assertRaises(ValidationError) as ctx:
            submit_stock_take_counts(
                assignment=self.assignment,
                counts={str(self.count.pk): "5"},
                submitted_by_label="Tester",
            )
        self.assertIn("deadline has passed", str(ctx.exception).lower())
        self.assignment.refresh_from_db()
        self.count.refresh_from_db()
        self.assertEqual(self.assignment.status, "pending")
        self.assertIsNone(self.count.counted_qty)

    def test_submit_one_rejected_after_deadline(self):
        from django.core.exceptions import ValidationError
        from items.stock_take import submit_stock_take_one

        self.take.deadline = timezone.now() - timedelta(minutes=1)
        self.take.save(update_fields=["deadline"])
        with self.assertRaises(ValidationError) as ctx:
            submit_stock_take_one(
                assignment=self.assignment,
                count_id=self.count.pk,
                qty="5",
                submitted_by_label="Tester",
            )
        self.assertIn("deadline has passed", str(ctx.exception).lower())
        self.count.refresh_from_db()
        self.assertIsNone(self.count.counted_qty)

    def test_submit_allowed_before_deadline(self):
        from items.stock_take import submit_stock_take_counts

        result = submit_stock_take_counts(
            assignment=self.assignment,
            counts={str(self.count.pk): "5"},
            submitted_by_label="Tester",
        )
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.status, "submitted")
        self.assertEqual(result["assignment_id"], self.assignment.pk)

    def test_sweep_closes_take_once_deadline_passes(self):
        from items.models import StockTakeStatus
        from items.stock_take import close_overdue_stock_takes

        self.take.deadline = timezone.now() - timedelta(minutes=1)
        self.take.save(update_fields=["deadline"])
        self.assertEqual(close_overdue_stock_takes(), 1)
        self.take.refresh_from_db()
        self.assertEqual(self.take.status, StockTakeStatus.CLOSED)
        self.assertIsNotNone(self.take.closed_at)
        # Assignment stays pending; nothing new closes.
        self.assertEqual(close_overdue_stock_takes(), 0)

    def test_future_deadline_left_open_by_sweep(self):
        from items.models import StockTakeStatus
        from items.stock_take import close_overdue_stock_takes

        self.assertEqual(close_overdue_stock_takes(), 0)
        self.take.refresh_from_db()
        self.assertEqual(self.take.status, StockTakeStatus.OPEN)

    def test_pending_assignment_stops_once_deadline_passes(self):
        from items.models import StockTakeStatus
        from items.stock_take import pending_stock_take_for_shop

        self.assertIsNotNone(pending_stock_take_for_shop(self.shop))
        self.take.deadline = timezone.now() - timedelta(minutes=1)
        self.take.save(update_fields=["deadline"])
        self.assertIsNone(pending_stock_take_for_shop(self.shop))
        self.take.refresh_from_db()
        self.assertEqual(self.take.status, StockTakeStatus.CLOSED)

    def test_hidden_stock_unhides_once_deadline_passes(self):
        from items.stock_take import (
            pending_stock_take_for_shop,
            stock_take_hides_item,
        )

        self.assertTrue(
            stock_take_hides_item(self.item.pk, shop_id=self.shop.pk)
        )
        self.take.deadline = timezone.now() - timedelta(minutes=1)
        self.take.save(update_fields=["deadline"])
        # Any read path sweeps the overdue take, which clears the hide map.
        pending_stock_take_for_shop(self.shop)
        self.assertFalse(
            stock_take_hides_item(self.item.pk, shop_id=self.shop.pk)
        )

    def test_late_submit_path_closes_the_take(self):
        from django.core.exceptions import ValidationError
        from items.models import StockTakeStatus
        from items.stock_take import (
            close_overdue_stock_takes,
            submit_stock_take_counts,
        )

        self.take.deadline = timezone.now() - timedelta(minutes=1)
        self.take.save(update_fields=["deadline"])
        # The submit endpoint sweeps first, so the take is closed before
        # the assignment is even looked up.
        close_overdue_stock_takes()
        self.take.refresh_from_db()
        self.assertEqual(self.take.status, StockTakeStatus.CLOSED)
        with self.assertRaises(ValidationError) as ctx:
            submit_stock_take_counts(
                assignment=self.assignment,
                counts={str(self.count.pk): "5"},
                submitted_by_label="Tester",
            )
        self.assertIn("closed", str(ctx.exception).lower())


class StockTakeLiveSystemQtyTests(TestCase):
    """System column: live for uncounted lines, frozen at each line's submit."""

    def setUp(self):
        from items.models import Item, ShopStock, StockTakeScope
        from items.stock_take import create_stock_take

        self.user = User.objects.create_user(
            username="850031",
            password="live-qty-pass",
            email="live-qty@test.local",
            first_name="LIVE",
            last_name="QTY",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="850031",
            phone_country_code="+254",
            phone_number="700000970",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="LIVE QTY SHOP",
            location="NAIROBI",
            email="live-qty-shop@test.local",
            phone_number="0700000970",
            login_code="850131",
            password_hash="x",
            created_by=self.profile,
        )
        self.item = Item.objects.create(
            category="CABLES",
            name="LIVE ITEM A",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        self.item_b = Item.objects.create(
            category="CABLES",
            name="LIVE ITEM B",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        ShopStock.objects.create(shop=self.shop, item=self.item, quantity=5)
        ShopStock.objects.create(shop=self.shop, item=self.item_b, quantity=7)
        self.take = create_stock_take(
            profile=self.profile,
            scope_mode=StockTakeScope.ITEMS,
            categories=[],
            item_ids=[self.item.pk, self.item_b.pk],
            shop_ids=[self.shop.pk],
            deadline=timezone.now() + timedelta(hours=2),
        )
        self.assignment = self.take.assignments.get(shop=self.shop)

    def _cells(self):
        from items.stock_take import build_stock_take_comparison

        comparison = build_stock_take_comparison(self.take)
        return {
            row["item"].pk: row["cells"][0] for row in comparison["rows"]
        }

    def test_pending_cells_show_live_system_qty(self):
        from items.models import ShopStock

        ShopStock.objects.filter(shop=self.shop, item=self.item).update(
            quantity=9
        )
        cells = self._cells()
        self.assertEqual(cells[self.item.pk]["system_qty"], Decimal("9"))
        self.assertEqual(cells[self.item_b.pk]["system_qty"], Decimal("7"))

    def test_counted_line_freezes_while_uncounted_stays_live(self):
        from items.models import ShopStock
        from items.stock_take import submit_stock_take_counts, submit_stock_take_one

        count = self.assignment.counts.get(item=self.item)
        count_b = self.assignment.counts.get(item=self.item_b)
        ShopStock.objects.filter(shop=self.shop, item=self.item).update(
            quantity=9
        )
        submit_stock_take_one(
            assignment=self.assignment,
            count_id=count.pk,
            qty="9",
            submitted_by_label="Tester",
        )
        count.refresh_from_db()
        self.assertEqual(count.system_qty, Decimal("9"))

        # Stock moves again: counted line stays frozen, uncounted tracks live.
        ShopStock.objects.filter(shop=self.shop, item=self.item).update(
            quantity=12
        )
        ShopStock.objects.filter(shop=self.shop, item=self.item_b).update(
            quantity=20
        )
        cells = self._cells()
        self.assertEqual(cells[self.item.pk]["system_qty"], Decimal("9"))
        self.assertEqual(cells[self.item_b.pk]["system_qty"], Decimal("20"))

        # Bulk finish re-stamps every resubmitted line at this moment's qty.
        submit_stock_take_counts(
            assignment=self.assignment,
            counts={str(count.pk): "9", str(count_b.pk): "18"},
            submitted_by_label="Tester",
        )
        count.refresh_from_db()
        count_b.refresh_from_db()
        self.assertEqual(count.system_qty, Decimal("12"))
        self.assertEqual(count_b.system_qty, Decimal("20"))

        ShopStock.objects.filter(shop=self.shop, item=self.item_b).update(
            quantity=30
        )
        cells = self._cells()
        self.assertEqual(cells[self.item.pk]["system_qty"], Decimal("12"))
        self.assertEqual(cells[self.item_b.pk]["system_qty"], Decimal("20"))


class StockTakeItemScoreReportTests(TestCase):
    """Score report lists counted items by average score, lowest first."""

    def setUp(self):
        from items.models import Item, ShopStock

        self.user = User.objects.create_user(
            username="850021",
            password="score-report-pass",
            email="score-report@test.local",
            first_name="SCORE",
            last_name="REPORT",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="850021",
            phone_country_code="+254",
            phone_number="700000960",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="SCORE SHOP",
            location="NAIROBI",
            email="score-shop@test.local",
            phone_number="0700000960",
            login_code="850121",
            password_hash="x",
            created_by=self.profile,
        )
        self.shop_b = Shop.objects.create(
            name="SCORE SHOP B",
            location="MOMBASA",
            email="score-shop-b@test.local",
            phone_number="0700000961",
            login_code="850122",
            password_hash="x",
            created_by=self.profile,
        )
        self.item_a = Item.objects.create(
            category="CABLES",
            name="SCORE ITEM A",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        self.item_b = Item.objects.create(
            category="CABLES",
            name="SCORE ITEM B",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        self.item_c = Item.objects.create(
            category="CABLES",
            name="SCORE ITEM C",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        for shop in (self.shop, self.shop_b):
            for item in (self.item_a, self.item_b, self.item_c):
                ShopStock.objects.create(shop=shop, item=item, quantity=5)
        self.url = "/it-support/stock-management/"
        self.client.force_login(self.user)

    def _scored_take(self):
        """Take over A + B at both shops; A counts right, B counts short."""
        from items.models import StockTakeScope
        from items.stock_take import create_stock_take, submit_stock_take_counts

        take = create_stock_take(
            profile=self.profile,
            scope_mode=StockTakeScope.ITEMS,
            categories=[],
            item_ids=[self.item_a.pk, self.item_b.pk],
            shop_ids=[self.shop.pk, self.shop_b.pk],
            deadline=timezone.now() + timedelta(hours=2),
        )
        for assignment in take.assignments.select_related("stock_take"):
            submit_stock_take_counts(
                assignment=assignment,
                counts={
                    str(count.pk): (
                        "5" if count.item_id == self.item_a.pk else "4"
                    )
                    for count in assignment.counts.all()
                },
                submitted_by_label="Tester",
            )
        return take

    def test_item_scores_sort_lowest_first(self):
        from items.stock_take import build_stock_take_item_scores

        self._scored_take()
        report = build_stock_take_item_scores()
        self.assertEqual(
            [row["item"].pk for row in report["items"]],
            [self.item_b.pk, self.item_a.pk],
        )
        low, high = report["items"]
        self.assertEqual(low["percent"], 0)
        self.assertEqual(low["marks"], 0)
        self.assertEqual(low["max_marks"], 2)
        self.assertEqual(low["short_count"], 2)
        self.assertEqual(low["take_count"], 1)
        self.assertEqual(high["percent"], 100)
        self.assertEqual(report["scored_item_count"], 2)
        self.assertEqual(report["overall_percent"], 50)

    def test_pending_counts_do_not_score(self):
        from items.models import StockTakeScope
        from items.stock_take import (
            build_stock_take_item_scores,
            create_stock_take,
        )

        create_stock_take(
            profile=self.profile,
            scope_mode=StockTakeScope.ITEMS,
            categories=[],
            item_ids=[self.item_c.pk],
            shop_ids=[self.shop.pk],
            deadline=timezone.now() + timedelta(hours=2),
        )
        report = build_stock_take_item_scores()
        self.assertEqual(len(report["items"]), 1)
        row = report["items"][0]
        self.assertFalse(row["has_score"])
        self.assertIsNone(row["percent"])
        self.assertEqual(row["pending_count"], 1)
        self.assertEqual(report["scored_item_count"], 0)

    def test_score_report_page_lists_items_lowest_first(self):
        self._scored_take()
        page = self.client.get(
            self.url, {"mode": "stock-take", "view": "scores"}
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Item score report")
        self.assertContains(page, "SCORE ITEM A")
        self.assertContains(page, "SCORE ITEM B")
        content = page.content.decode()
        self.assertLess(
            content.index("SCORE ITEM B"), content.index("SCORE ITEM A")
        )
        self.assertContains(page, "view=scores")

    def test_score_report_sidebar_link_marks_active(self):
        page = self.client.get(
            self.url, {"mode": "stock-take", "view": "scores"}
        )
        self.assertEqual(page.status_code, 200)
        links = page.context["page_sidebar"]["primary"]
        score_link = next(
            link for link in links if link["label"] == "Item score report"
        )
        self.assertTrue(score_link["active"])
        self.assertIn("view=scores", score_link["href"])

    def test_score_report_rows_offer_item_selection(self):
        self._scored_take()
        page = self.client.get(
            self.url, {"mode": "stock-take", "view": "scores"}
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(
            page, 'name="item_ids" value="%d"' % self.item_a.pk
        )
        self.assertContains(
            page, 'name="item_ids" value="%d"' % self.item_b.pk
        )
        self.assertContains(page, "data-score-items-submit")
        self.assertContains(page, "Initiate stock count")

    def test_init_items_preselects_create_form(self):
        page = self.client.get(
            self.url,
            {
                "mode": "stock-take",
                "item_ids": [self.item_a.pk, self.item_c.pk],
            },
        )
        self.assertEqual(page.status_code, 200)
        # Create panel opens on the "By item" scope with both items ticked.
        self.assertContains(page, "data-stock-take-create-panel>")
        self.assertContains(page, 'value="items" checked')
        self.assertNotContains(page, 'value="category" checked')
        self.assertContains(
            page, 'name="item_ids" value="%d" checked' % self.item_a.pk
        )
        self.assertContains(
            page, 'name="item_ids" value="%d" checked' % self.item_c.pk
        )
        self.assertNotContains(
            page, 'name="item_ids" value="%d" checked' % self.item_b.pk
        )


class ShelfRequisitionDocTests(TestCase):
    """The printable requisition doc owns the share/print actions — the
    list rows only link to it — and carries the approve trigger for
    pending requisitions."""

    def setUp(self):
        from items.models import ShelfRequisitionStatus
        from items.shelf_requisition import create_requisition
        from shops.models import CompanyPosSettings, ShopPosSettings
        from shops.services import (
            _invalidate_pos_settings_cache,
            _invalidate_stock_settings_cache,
        )

        self.password = "req-doc-pass"
        self.user = User.objects.create_user(
            username="850011",
            password=self.password,
            first_name="Req",
            last_name="Raiser",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="850011",
            phone_country_code="+254",
            phone_number="700001011",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_STORE_MANAGER,
        )
        self.approver_user = User.objects.create_user(
            username="850012",
            password=self.password,
            first_name="Req",
            last_name="Approver",
            is_active=True,
        )
        self.approver = EmployeeProfile.objects.create(
            user=self.approver_user,
            employee_id="850012",
            phone_country_code="+254",
            phone_number="700001012",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_STORE_MANAGER,
        )
        self.shop = Shop.objects.create(
            name="REQ DOC SHOP",
            location="NAIROBI",
            email="req-doc-shop@test.local",
            phone_number="0700001011",
            login_code="850111",
            password_hash="x",
            created_by=self.profile,
        )
        self.shop.assigned_employees.add(self.profile, self.approver)
        CompanyPosSettings.objects.update_or_create(
            pk=1, defaults={"enable_shelf_mode": True}
        )
        ShopPosSettings.objects.filter(shop=self.shop).delete()
        _invalidate_pos_settings_cache()
        _invalidate_stock_settings_cache()
        self.addCleanup(_invalidate_pos_settings_cache)
        self.addCleanup(_invalidate_stock_settings_cache)

        self.req = create_requisition(
            lines=[
                {
                    "item_id": None,
                    "shop_id": self.shop.pk,
                    "shop_name": self.shop.name,
                    "name": "SUGAR 1KG",
                    "category": "GROCERY",
                    "unit": "PCS",
                    "on_hand_display": "4",
                    "qty": Decimal("2"),
                    "unit_price": Decimal("150.00"),
                    "total": Decimal("300.00"),
                    "custom": True,
                }
            ],
            shop=self.shop,
            shop_label=self.shop.name,
            requested_by=self.profile,
            requested_by_label="850011 — Req Raiser",
            status=ShelfRequisitionStatus.PENDING,
        )
        self.url = (
            "/shop-store-manager/stock-management/"
            f"?mode=requisition-doc&tab=shelf&req={self.req.pk}"
        )

    def _approve_post(self, **extra):
        data = {
            "mode": "requisition-doc",
            "req": str(self.req.pk),
            "req_action": "approve",
        }
        data.update(extra)
        return self.client.post(self.url, data)

    def test_list_rows_only_link_to_the_doc(self):
        self.client.login(username="850011", password=self.password)
        response = self.client.get(
            "/shop-store-manager/stock-management/",
            {"mode": "requisitions", "tab": "shelf"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="req-list-link"')
        self.assertNotContains(response, "req-actions")
        self.assertNotContains(response, "data-share-wa")

    def test_doc_page_approve_control_depends_on_viewer(self):
        # The raiser can't self-approve — they get the approver staff-ID
        # popover instead of a one-click button.
        self.client.login(username="850011", password=self.password)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-approve-open")
        self.assertContains(response, 'name="req_approver_code"')
        self.assertNotContains(response, "Approve and submit requisition")

        # Anyone else in scope approves as themselves in one click.
        self.client.login(username="850012", password=self.password)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Approve and submit requisition")
        self.assertNotContains(response, 'name="req_approver_code"')

    def test_doc_post_approve_stamps_viewer_as_approver(self):
        self.client.login(username="850012", password=self.password)
        response = self._approve_post()
        self.assertEqual(response.status_code, 302)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "submitted")
        self.assertEqual(self.req.approved_by_id, self.approver.pk)
        self.assertIsNotNone(self.req.approved_at)

    def test_doc_post_approve_with_staff_id(self):
        self.client.login(username="850011", password=self.password)
        response = self._approve_post(
            req_approver_code=self.approver.employee_id
        )
        self.assertEqual(response.status_code, 302)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "submitted")
        self.assertEqual(self.req.approved_by_id, self.approver.pk)

    def test_doc_post_approve_rejects_raiser(self):
        self.client.login(username="850011", password=self.password)
        # No code and the raiser's own code both leave it pending.
        self._approve_post()
        self._approve_post(req_approver_code=self.profile.employee_id)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "pending")
        self.assertIsNone(self.req.approved_by_id)

    def test_approve_rejects_a_non_approver_staff_id(self):
        """Only accounts / cashiers / managers count as approvers."""
        staff_user = User.objects.create_user(
            username="850013",
            password=self.password,
            first_name="Plain",
            last_name="Staff",
            is_active=True,
        )
        staff = EmployeeProfile.objects.create(
            user=staff_user,
            employee_id="850013",
            phone_country_code="+254",
            phone_number="700001013",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.EMPLOYEE,
        )
        self.client.login(username="850011", password=self.password)
        self._approve_post(req_approver_code=staff.employee_id)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "pending")
        self.assertIsNone(self.req.approved_by_id)

    def test_approve_accepts_an_approver_extra_role_staff_id(self):
        """An approver role held as an extra role still counts — the
        primary role alone isn't the whole picture."""
        staff_user = User.objects.create_user(
            username="850015",
            password=self.password,
            first_name="Part",
            last_name="Timer",
            is_active=True,
        )
        staff = EmployeeProfile.objects.create(
            user=staff_user,
            employee_id="850015",
            phone_country_code="+254",
            phone_number="700001015",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.EMPLOYEE,
            extra_roles=EmployeeRole.SHOP_CASHIER,
        )
        self.client.login(username="850011", password=self.password)
        self._approve_post(req_approver_code=staff.employee_id)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "submitted")
        self.assertEqual(self.req.approved_by_id, staff.pk)

    def test_approver_extra_role_viewer_can_self_approve(self):
        """IT support holding an accounts extra role gets the one-click
        approve, not the staff-ID popover."""
        staff_user = User.objects.create_user(
            username="850016",
            password=self.password,
            first_name="Tech",
            last_name="Accounts",
            is_active=True,
        )
        EmployeeProfile.objects.create(
            user=staff_user,
            employee_id="850016",
            phone_country_code="+254",
            phone_number="700001016",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
            extra_roles=EmployeeRole.COMPANY_ACCOUNTANT,
        )
        self.client.login(username="850016", password=self.password)
        response = self.client.get(
            "/it-support/stock-management/"
            f"?mode=requisition-doc&tab=shelf&req={self.req.pk}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Approve and submit requisition")
        self.client.post(
            "/it-support/stock-management/"
            f"?mode=requisition-doc&tab=shelf&req={self.req.pk}",
            {
                "mode": "requisition-doc",
                "req": str(self.req.pk),
                "req_action": "approve",
            },
        )
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "submitted")

    def test_non_approver_viewer_cannot_self_approve(self):
        """A non-approver role holding the doc still needs a staff ID —
        IT support can open the doc but isn't an approver role."""
        staff_user = User.objects.create_user(
            username="850014",
            password=self.password,
            first_name="Tech",
            last_name="Support",
            is_active=True,
        )
        EmployeeProfile.objects.create(
            user=staff_user,
            employee_id="850014",
            phone_country_code="+254",
            phone_number="700001014",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.client.login(username="850014", password=self.password)
        # The doc shows the approver-code popover, not one-click approve.
        response = self.client.get(
            "/it-support/stock-management/"
            f"?mode=requisition-doc&tab=shelf&req={self.req.pk}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="req_approver_code"')
        self.assertNotContains(response, "Approve and submit requisition")
        self.assertNotContains(response, "Edit this requisition")
        self.client.post(
            "/it-support/stock-management/"
            f"?mode=requisition-doc&tab=shelf&req={self.req.pk}",
            {
                "mode": "requisition-doc",
                "req": str(self.req.pk),
                "req_action": "approve",
            },
        )
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "pending")

    def test_doc_edit_link_only_for_approver_roles(self):
        self.client.login(username="850012", password=self.password)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Edit this requisition")
        self.assertContains(response, "mode=requisition-edit")

        # The raiser can also edit while it's still pending.
        self.client.login(username="850011", password=self.password)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Edit this requisition")

    def test_requisition_edit_prefills_and_saves(self):
        from datetime import date

        from items.models import ShelfItem

        item = ShelfItem.objects.create(
            shop=self.shop,
            name="RICE",
            unit="KG",
            quantity=Decimal("5"),
            created_by=self.profile,
        )
        self.client.login(username="850012", password=self.password)
        edit_url = (
            "/shop-store-manager/stock-management/"
            f"?mode=requisition-edit&tab=shelf&req={self.req.pk}"
        )
        page = self.client.get(edit_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'value="2"')
        self.assertContains(page, "Save changes")

        response = self.client.post(
            edit_url,
            {
                "mode": "requisition-edit",
                "req": str(self.req.pk),
                "line_item_id": [str(item.pk), ""],
                "line_name": ["", "CUSTOM LINE"],
                "line_unit": ["KG", "PCS"],
                "line_qty": ["4", "1"],
                "line_price": ["120.50", ""],
                "req_note": "Adjusted",
                "req_date": "2026-01-15",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.req.refresh_from_db()
        self.assertEqual(self.req.item_count, 2)
        self.assertEqual(self.req.note, "Adjusted")
        # The doc re-dates to the posted day, keeping the time-of-day.
        self.assertEqual(
            timezone.localtime(self.req.created_at).date(),
            date(2026, 1, 15),
        )
        first = self.req.lines.get(shelf_item=item)
        self.assertEqual(first.quantity, Decimal("4"))
        self.assertEqual(first.unit_price, Decimal("120.50"))
        self.assertEqual(self.req.grand_total, Decimal("482.00"))

    def test_submitted_requisition_stays_editable_for_approvers(self):
        from items.shelf_requisition import submit_requisition

        submit_requisition(self.req, approver=self.approver)
        self.client.login(username="850012", password=self.password)
        page = self.client.get(
            "/shop-store-manager/stock-management/"
            f"?mode=requisition-edit&tab=shelf&req={self.req.pk}"
        )
        self.assertEqual(page.status_code, 200)

    def test_issued_requisition_cannot_be_edited(self):
        from items.shelf_requisition import (
            apply_requisition_action,
            submit_requisition,
        )

        submit_requisition(self.req, approver=self.approver)
        apply_requisition_action(
            self.req, action="issue", actor=self.approver
        )
        self.client.login(username="850012", password=self.password)
        page = self.client.get(
            "/shop-store-manager/stock-management/"
            f"?mode=requisition-edit&tab=shelf&req={self.req.pk}"
        )
        self.assertEqual(page.status_code, 302)

    def _save_post(self, **extra):
        data = {
            "req_generate": "1",
            "line_item_id": [""],
            "line_name": ["CUSTOM LINE"],
            "line_unit": ["PCS"],
            "line_qty": ["3"],
            "line_price": ["140.00"],
            "req_note": "Restock",
        }
        data.update(extra)
        return self.client.post(
            "/shop-store-manager/stock-management/"
            "?mode=requisitions&tab=shelf",
            data,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

    def test_list_page_offers_save_for_approval(self):
        """The raise popup saves the requisition pending — approval
        stays with accounts / managers on the doc page."""
        self.client.login(username="850011", password=self.password)
        response = self.client.get(
            "/shop-store-manager/stock-management/",
            {"mode": "requisitions", "tab": "shelf"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-req-save")
        self.assertContains(response, "Save for approval")

    def test_save_for_approval_creates_a_pending_requisition(self):
        from items.models import ShelfRequisition

        self.client.login(username="850011", password=self.password)
        response = self._save_post()
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        req = ShelfRequisition.objects.get(pk=payload["pk"])
        self.assertEqual(req.status, "pending")
        self.assertEqual(req.requested_by_id, self.profile.pk)
        self.assertIsNone(req.approved_by_id)
        self.assertEqual(req.note, "Restock")
        self.assertIn(str(req.pk), payload["doc_url"])

    def test_saving_again_updates_the_same_pending_draft(self):
        from items.models import ShelfRequisition

        self.client.login(username="850011", password=self.password)
        first = self._save_post().json()
        second = self._save_post(
            req_pk=str(first["pk"]), line_qty=["9"]
        ).json()
        self.assertEqual(second["pk"], first["pk"])
        req = ShelfRequisition.objects.get(pk=first["pk"])
        self.assertEqual(req.status, "pending")
        self.assertEqual(req.lines.get().quantity, Decimal("9"))

    def test_saved_requisition_is_approved_from_the_doc(self):
        from items.models import ShelfRequisition

        self.client.login(username="850011", password=self.password)
        req_pk = self._save_post(line_price=[""]).json()["pk"]
        # The approver opens the shared doc and approves it as themselves.
        self.client.login(username="850012", password=self.password)
        response = self.client.post(
            "/shop-store-manager/stock-management/"
            f"?mode=requisition-doc&tab=shelf&req={req_pk}",
            {
                "mode": "requisition-doc",
                "req": str(req_pk),
                "req_action": "approve",
            },
        )
        self.assertEqual(response.status_code, 302)
        req = ShelfRequisition.objects.get(pk=req_pk)
        self.assertEqual(req.status, "submitted")
        self.assertEqual(req.approved_by_id, self.approver.pk)


class StoreManagementPageTests(TestCase):
    """The shared store management workspace — requisitions / stock in /
    reports for the approver roles (accounts, cashiers, managers)."""

    def setUp(self):
        from items.models import ShelfRequisitionStatus
        from items.shelf_requisition import create_requisition
        from shops.models import CompanyPosSettings, ShopPosSettings
        from shops.services import (
            _invalidate_pos_settings_cache,
            _invalidate_stock_settings_cache,
        )

        self.password = "mgmt-pass"
        self.cashier_user = User.objects.create_user(
            username="850021",
            password=self.password,
            first_name="Till",
            last_name="Cashier",
            is_active=True,
        )
        self.cashier = EmployeeProfile.objects.create(
            user=self.cashier_user,
            employee_id="850021",
            phone_country_code="+254",
            phone_number="700001021",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_CASHIER,
        )
        self.raiser_user = User.objects.create_user(
            username="850022",
            password=self.password,
            first_name="Shelf",
            last_name="Raiser",
            is_active=True,
        )
        self.raiser = EmployeeProfile.objects.create(
            user=self.raiser_user,
            employee_id="850022",
            phone_country_code="+254",
            phone_number="700001022",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_STORE_MANAGER,
        )
        self.shop = Shop.objects.create(
            name="MGMT SHOP",
            location="NAIROBI",
            email="mgmt-shop@test.local",
            phone_number="0700001021",
            login_code="850221",
            password_hash="x",
            created_by=self.cashier,
        )
        self.shop.assigned_employees.add(self.cashier, self.raiser)
        CompanyPosSettings.objects.update_or_create(
            pk=1, defaults={"enable_shelf_mode": True}
        )
        ShopPosSettings.objects.filter(shop=self.shop).delete()
        _invalidate_pos_settings_cache()
        _invalidate_stock_settings_cache()
        self.addCleanup(_invalidate_pos_settings_cache)
        self.addCleanup(_invalidate_stock_settings_cache)
        self.req = create_requisition(
            lines=[
                {
                    "item_id": None,
                    "shop_id": self.shop.pk,
                    "shop_name": self.shop.name,
                    "name": "SUGAR 1KG",
                    "category": "GROCERY",
                    "unit": "PCS",
                    "on_hand_display": "4",
                    "qty": Decimal("2"),
                    "unit_price": Decimal("150.00"),
                    "total": Decimal("300.00"),
                    "custom": True,
                }
            ],
            shop=self.shop,
            shop_label=self.shop.name,
            requested_by=self.raiser,
            requested_by_label="850022 — Shelf Raiser",
            status=ShelfRequisitionStatus.PENDING,
        )
        self.url = "/shop-cashier/store-management/"

    def test_cashier_reaches_the_workspace(self):
        self.client.login(username="850021", password=self.password)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.req.number)
        self.assertContains(response, "Requisitions")
        self.assertContains(response, "Stock in")
        self.assertContains(response, "Reports")

    def test_cashier_approves_from_the_doc_page(self):
        self.client.login(username="850021", password=self.password)
        doc_url = f"{self.url}?page=requisition-doc&req={self.req.pk}"
        response = self.client.get(doc_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Approve requisition")

        response = self.client.post(
            doc_url,
            {
                "page": "requisition-doc",
                "req": str(self.req.pk),
                "req_action": "approve",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "submitted")
        self.assertEqual(self.req.approved_by_id, self.cashier.pk)

    def test_cashier_edits_line_details_and_prices(self):
        self.client.login(username="850021", password=self.password)
        edit_url = f"{self.url}?page=requisition-edit&req={self.req.pk}"
        response = self.client.get(edit_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Save changes")

        response = self.client.post(
            edit_url,
            {
                "page": "requisition-edit",
                "req": str(self.req.pk),
                "line_item_id": [""],
                "line_name": ["SUGAR 1KG"],
                "line_unit": ["PCS"],
                "line_qty": ["3"],
                "line_price": ["140.00"],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.req.refresh_from_db()
        line = self.req.lines.get()
        self.assertEqual(line.quantity, Decimal("3"))
        self.assertEqual(line.unit_price, Decimal("140.00"))
        self.assertEqual(self.req.grand_total, Decimal("420.00"))

    def test_cashier_cannot_issue_the_goods(self):
        """Issuing stays with staff holding shelf stock permission."""
        from items.shelf_requisition import submit_requisition

        from employees.models import EmployeeModulePermission

        submit_requisition(self.req, approver=self.cashier)
        # Take the cashier's shelf stock write away — approval roles
        # alone never issue goods.
        EmployeeModulePermission.objects.create(
            employee=self.cashier,
            module_slug="my-shop",
            submodule_slug="shelf_stock",
            allowed=False,
        )
        self.client.login(username="850021", password=self.password)
        doc_url = f"{self.url}?page=requisition-doc&req={self.req.pk}"
        response = self.client.get(doc_url)
        self.assertNotContains(response, "Mark as issued")
        self.client.post(
            doc_url,
            {
                "page": "requisition-doc",
                "req": str(self.req.pk),
                "req_action": "issue",
            },
        )
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "submitted")

    def test_stock_in_records_a_shelf_movement(self):
        from items.models import ShelfItem, ShelfStockMovement

        item = ShelfItem.objects.create(
            shop=self.shop,
            name="RICE",
            unit="KG",
            quantity=Decimal("5"),
            created_by=self.cashier,
        )
        self.client.login(username="850021", password=self.password)
        page = self.client.get(f"{self.url}?page=stock-in")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Record shelf stock in")

        response = self.client.post(
            f"{self.url}?page=stock-in",
            {
                "page": "stock-in",
                "shop": str(self.shop.pk),
                f"qty_{item.pk}": "4",
                f"price_{item.pk}": "95.00",
                "supplier_name": "KAMAU FARMS",
                "supplier_phone": "+254700001099",
                "payment_status": "paid",
                "note": "Morning delivery",
            },
        )
        self.assertEqual(response.status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.quantity, Decimal("9"))
        movement = ShelfStockMovement.objects.get(shelf_item=item)
        self.assertEqual(movement.quantity, Decimal("4"))
        self.assertEqual(movement.buying_price, Decimal("95.00"))

    def test_report_page_renders(self):
        from items.models import ShelfItem

        item = ShelfItem.objects.create(
            shop=self.shop,
            name="RICE",
            unit="KG",
            quantity=Decimal("5"),
            created_by=self.cashier,
        )
        self.client.login(username="850021", password=self.password)
        page = self.client.get(f"{self.url}?page=report&shop={self.shop.pk}")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Stock report")

    def test_report_sidebar_links_to_share_and_manual_reports(self):
        """Full-workflow roles get the share / manual-report links on the
        Reports tab, carrying the current shop and period."""
        self.client.login(username="850022", password=self.password)
        page = self.client.get(
            "/shop-store-manager/store-management/"
            f"?page=report&shop={self.shop.pk}&range=day&date=2026-12-10"
        )
        self.assertEqual(page.status_code, 200)
        stock_base = "/shop-store-manager/stock-management/"
        self.assertContains(
            page,
            f"{stock_base}?mode=share&amp;range=day"
            f"&amp;shop_id={self.shop.pk}&amp;date=2026-12-10"
            "&amp;tab=shelf&amp;share=requisitions",
        )
        self.assertContains(
            page,
            f"{stock_base}?mode=share&amp;range=day"
            f"&amp;shop_id={self.shop.pk}&amp;date=2026-12-10"
            "&amp;tab=shelf&amp;share=purchases",
        )
        self.assertContains(
            page,
            f"{stock_base}?mode=manual-report&amp;shop_id={self.shop.pk}"
            "&amp;tab=shelf&amp;date=2026-12-10",
        )

    def test_unauthorised_role_is_sent_home(self):
        rider_user = User.objects.create_user(
            username="850023",
            password=self.password,
            first_name="Road",
            last_name="Rider",
            is_active=True,
        )
        EmployeeProfile.objects.create(
            user=rider_user,
            employee_id="850023",
            phone_country_code="+254",
            phone_number="700001023",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.RIDER,
        )
        self.client.login(username="850023", password=self.password)
        response = self.client.get("/rider/store-management/")
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("store-management", response["Location"])


class ShelfRequisitionLineParseTests(TestCase):
    """Requisition lines may save without a unit price — and a keyed
    price lands on the requisition line only, never on the shelf item."""

    def setUp(self):
        from items.models import ShelfItem

        self.user = User.objects.create_user(
            username="850020",
            password="req-parse-pass",
            first_name="Req",
            last_name="Parse",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="850020",
            phone_country_code="+254",
            phone_number="700001020",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_STORE_MANAGER,
        )
        self.shop = Shop.objects.create(
            name="REQ PARSE SHOP",
            location="NAIROBI",
            email="req-parse-shop@test.local",
            phone_number="0700001020",
            login_code="850120",
            password_hash="x",
            created_by=self.profile,
        )
        self.item = ShelfItem.objects.create(
            shop=self.shop,
            name="SUGAR",
            unit="KG",
            quantity=Decimal("10"),
            created_by=self.profile,
        )

    def _data(self, price="", qty="3", name=""):
        data = {
            "line_item_id": [str(self.item.pk)],
            "line_name": [name],
            "line_unit": ["KG"],
            "line_qty": [qty],
            "line_price": [price],
        }
        if name:
            data["line_item_id"] = [""]
        return data

    def test_blank_price_saves_an_unpriced_line(self):
        from items.shelf_requisition import parse_requisition_lines

        lines = parse_requisition_lines(self._data(), [self.shop])
        self.assertEqual(len(lines), 1)
        self.assertIsNone(lines[0]["unit_price"])
        self.assertIsNone(lines[0]["total"])
        self.assertEqual(lines[0]["unit_price_display"], "—")
        self.assertEqual(lines[0]["total_display"], "—")

    def test_invalid_price_is_still_rejected(self):
        from django.core.exceptions import ValidationError

        from items.shelf_requisition import parse_requisition_lines

        for bad in ("abc", "-5"):
            with self.assertRaises(ValidationError):
                parse_requisition_lines(self._data(price=bad), [self.shop])

    def test_edited_price_lands_on_the_requisition_only(self):
        from items.shelf_requisition import (
            create_requisition,
            parse_requisition_lines,
        )

        lines = parse_requisition_lines(self._data(price="57.50"), [self.shop])
        req = create_requisition(
            lines=lines, shop=self.shop, shop_label=self.shop.name
        )
        line = req.lines.get()
        self.assertEqual(line.unit_price, Decimal("57.50"))
        self.assertEqual(line.total, Decimal("172.50"))
        self.assertEqual(req.grand_total, Decimal("172.50"))
        # The shelf item itself is untouched — no price fields change.
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("10"))

    def test_unpriced_lines_drop_out_of_the_grand_total(self):
        from items.shelf_requisition import (
            create_requisition,
            document_from_requisition,
            parse_requisition_lines,
        )

        data = {
            "line_item_id": [str(self.item.pk), ""],
            "line_name": ["", "CUSTOM LINE"],
            "line_unit": ["KG", "PCS"],
            "line_qty": ["3", "2"],
            "line_price": ["100", ""],
        }
        lines = parse_requisition_lines(data, [self.shop])
        req = create_requisition(
            lines=lines, shop=self.shop, shop_label=self.shop.name
        )
        self.assertEqual(req.grand_total, Decimal("300.00"))
        document = document_from_requisition(req, None)
        self.assertEqual(document["rows"][0]["total_display"], "300")
        self.assertEqual(document["rows"][1]["unit_price_display"], "—")
        self.assertEqual(document["rows"][1]["total_display"], "—")
        self.assertEqual(document["grand_total"], Decimal("300.00"))


class ItemTradeStockManagementTests(TestCase):
    """Item-stock trades on the stock-management request page (?flow=trade_*)."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="840091",
            password="trade-pass",
            email="item-trade@test.local",
            first_name="ITEM",
            last_name="TRADE",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="840091",
            phone_country_code="+254",
            phone_number="700000891",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="TRADE SHOP",
            location="NAIROBI",
            email="trade-shop@test.local",
            phone_number="0700000891",
            login_code="840991",
            password_hash="x",
            created_by=self.profile,
        )
        from items.models import Item, ShopStock

        self.item = Item.objects.create(
            category="BULK",
            name="TRADE CABLE",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        ShopStock.objects.create(shop=self.shop, item=self.item, quantity=5)
        self.url = "/it-support/stock-management/"
        self.client.force_login(self.user)

    def tearDown(self):
        from shops.services import (
            _invalidate_pos_settings_cache,
            get_company_pos_settings,
        )

        row = get_company_pos_settings()
        if not row.enable_trade_out or not row.enable_trade_in:
            row.enable_trade_out = True
            row.enable_trade_in = True
            row.save(update_fields=["enable_trade_out", "enable_trade_in", "updated_at"])
        _invalidate_pos_settings_cache()

    def _post(self, **extra):
        payload = {
            "mode": "request",
            "shop_id": str(self.shop.pk),
            "requested_from_shop_id": "",
            "item_id": [str(self.item.pk)],
            "line_shop_id": [str(self.shop.pk)],
            "quantity": ["2"],
            "serial_numbers": [""],
            "note": ["swap deal"],
            "supplier_name": ["JOHN DOE"],
            "supplier_phone_country_code": ["+254"],
            "supplier_phone_number": ["722000000"],
            "ajax": "1",
        }
        payload.update(extra)
        return self.client.post(
            f"{self.url}?mode=request", payload, HTTP_ACCEPT="application/json"
        )

    def test_trade_out_records_out_movement_with_person(self):
        from items.models import (
            ShopStock,
            StockEntrySource,
            StockMovementType,
            StockOutReason,
        )

        response = self._post(flow="trade_out")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"], payload)

        movement = (
            self.item.stock_movement_lines.filter(movement__shop=self.shop)
            .select_related("movement")
            .latest("pk")
        )
        self.assertEqual(
            movement.movement.movement_type, StockMovementType.OUT
        )
        self.assertEqual(
            movement.movement.entry_source, StockEntrySource.TRADE_OUT
        )
        self.assertIsNone(movement.movement.requested_from_shop)
        self.assertEqual(movement.reason, StockOutReason.TRADE_OUT)
        self.assertEqual(movement.quantity, Decimal("2.000"))
        self.assertEqual(movement.supplier_name, "JOHN DOE")
        self.assertEqual(movement.supplier_phone_number, "722000000")
        self.assertEqual(movement.note, "swap deal")
        self.assertEqual(
            ShopStock.objects.get(shop=self.shop, item=self.item).quantity,
            Decimal("3.000"),
        )

    def test_trade_in_records_in_movement_with_person_and_price(self):
        from items.models import (
            ShopStock,
            StockEntrySource,
            StockMovementType,
            StockOutReason,
        )

        response = self._post(
            flow="trade_in",
            buying_price=["15"],
            payment_status=[""],
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"], payload)

        line = (
            self.item.stock_movement_lines.filter(movement__shop=self.shop)
            .select_related("movement")
            .latest("pk")
        )
        self.assertEqual(line.movement.movement_type, StockMovementType.IN)
        self.assertEqual(
            line.movement.entry_source, StockEntrySource.TRADE_IN
        )
        self.assertEqual(line.reason, StockOutReason.TRADE_IN)
        self.assertEqual(line.quantity, Decimal("2.000"))
        self.assertEqual(line.buying_price, Decimal("15.00"))
        self.assertEqual(line.supplier_name, "JOHN DOE")
        self.assertEqual(line.supplier_phone_number, "722000000")
        self.assertEqual(
            ShopStock.objects.get(shop=self.shop, item=self.item).quantity,
            Decimal("7.000"),
        )

    def test_trade_post_rejected_when_toggle_off(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="enable_trade_out", enabled=False)
        response = self._post(flow="trade_out")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])

    def test_request_page_renders_trade_flow(self):
        response = self.client.get(
            self.url,
            {"mode": "request", "shop_id": str(self.shop.pk), "flow": "trade_out"},
        )
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('data-stock-trade-flow="trade_out"', body)
        self.assertIn('data-stock-trade-flow-pick', body)
        self.assertIn('data-stock-float-person-name', body)
        self.assertIn('name="flow" value="trade_out"', body)

    def test_trade_tab_entry_in_action_switcher(self):
        response = self.client.get(
            self.url,
            {"mode": "request", "shop_id": str(self.shop.pk)},
        )
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("Trade", body)
        self.assertIn("flow=trade_out", body)

    def test_catalog_api_single_shop_for_trade(self):
        response = self.client.get(
            "/it-support/stock-management/catalog/",
            {
                "mode": "request",
                "shop_id": str(self.shop.pk),
                "flow": "trade_out",
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"], payload)
        names = [item["name"] for item in payload.get("items", [])]
        self.assertIn("TRADE CABLE", names)

    def test_catalog_api_trade_rejected_when_toggle_off(self):
        from shops.services import set_company_pos_setting

        set_company_pos_setting(field="enable_trade_in", enabled=False)
        response = self.client.get(
            "/it-support/stock-management/catalog/",
            {
                "mode": "request",
                "shop_id": str(self.shop.pk),
                "flow": "trade_in",
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 400)
