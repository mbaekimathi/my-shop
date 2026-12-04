"""Store till — sessions, money math, drawings, and value tracking."""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from employees.models import (
    EmployeeProfile,
    EmployeeRole,
    EmployeeStatus,
)
from items.models import (
    Item,
    ShelfItem,
    ShelfRequisition,
    ShelfStockMovement,
    ShelfStockMovementType,
    StockEntrySource,
    StockMovement,
    StockMovementLine,
    StockMovementType,
    StockOutReason,
    StockPaymentStatus,
    StockRequestStatus,
    StoreStockMovement,
    StoreStockMovementType,
)
from shops.models import Shop, StoreTillDrawing, StoreTillSession
from shops.services import (
    _invalidate_pos_settings_cache,
    get_company_pos_settings,
)
from shops.store_till_services import (
    close_store_till,
    get_open_store_till,
    open_store_till,
    register_store_till_drawing,
    store_till_activity_start,
    store_till_report,
)


def _employee(username, *, role, first_name, last_name, password):
    user = User.objects.create_user(
        username=username,
        password=password,
        email=f"{username}@test.local",
        first_name=first_name,
        last_name=last_name,
        is_active=True,
    )
    return EmployeeProfile.objects.create(
        user=user,
        employee_id=username,
        phone_country_code="+254",
        phone_number="700002001",
        status=EmployeeStatus.ACTIVE,
        role=role,
    )


@override_settings(
    ALLOWED_HOSTS=["testserver", "localhost"],
    RATE_LIMITS={
        "login": {"max": 10_000, "window": 60},
        "check_employee_id": {"max": 10_000, "window": 60},
        "register": {"max": 10_000, "window": 60},
        "sync": {"max": 10_000, "window": 60},
    },
)
class StoreTillServiceTests(TestCase):
    PASSWORD = "store-till-pass"

    def setUp(self):
        _invalidate_pos_settings_cache()
        pos = get_company_pos_settings()
        pos.enable_cash = True
        pos.enable_mpesa = True
        pos.enable_card = True
        pos.enable_till = True
        pos.save()
        _invalidate_pos_settings_cache()
        self.company_manager = _employee(
            "880201",
            role=EmployeeRole.COMPANY_STORE_MANAGER,
            first_name="COMPANY",
            last_name="STORE",
            password=self.PASSWORD,
        )
        self.shop_manager = _employee(
            "880202",
            role=EmployeeRole.SHOP_STORE_MANAGER,
            first_name="SHOP",
            last_name="STORE",
            password=self.PASSWORD,
        )
        self.drawer = _employee(
            "880203",
            role=EmployeeRole.SHOP_CASHIER,
            first_name="DRAW",
            last_name="ER",
            password=self.PASSWORD,
        )
        self.shop = Shop.objects.create(
            name="TILL SHOP",
            location="NAIROBI",
            email="till-shop@test.local",
            phone_number="0700088201",
            login_code="880200",
            password_hash=make_password(self.PASSWORD),
            created_by=self.shop_manager,
        )
        self.shop_manager.assigned_shops.add(self.shop)
        self.item = Item.objects.create(
            name="TILL ITEM",
            category="GROCERY",
            description="",
            minimum_selling_price=Decimal("150"),
            shop_price=Decimal("200"),
            stock=Decimal("50"),
            created_by=self.company_manager,
        )

    def _open(self, shop, **amounts):
        payload = {"login_code": self.company_manager.employee_id}
        payload.update(
            {
                "cash_amount": "1000",
                "mpesa_amount": "500",
                "card_amount": "200",
                "till_amount": "100",
            }
        )
        payload.update(amounts)
        return open_store_till(shop=shop, payload=payload)["session"]

    def test_open_central_till_and_reject_second_open(self):
        session = self._open(None)
        self.assertIsNone(session.shop_id)
        self.assertTrue(session.is_open)
        self.assertEqual(session.opening_cash, Decimal("1000"))
        with self.assertRaises(ValidationError):
            self._open(None)
        # A shop till is a different scope — it may still open.
        shop_session = self._open(self.shop)
        self.assertEqual(shop_session.shop_id, self.shop.pk)

    def test_activity_window_bridges_close_and_open(self):
        first = self._open(None)
        close_store_till(
            shop=None,
            payload={
                "cash_amount": "900",
                "mpesa_amount": "500",
                "card_amount": "200",
                "till_amount": "100",
                "login_code": self.company_manager.employee_id,
            },
        )
        first.refresh_from_db()
        second = self._open(None)
        # Gap activity belongs to the next session's window.
        self.assertEqual(
            store_till_activity_start(second), first.closed_at
        )

    def test_central_till_money_math(self):
        session = self._open(None, cash_amount="1000", mpesa_amount="0")
        StoreStockMovement.objects.create(
            movement_type=StoreStockMovementType.IN,
            item=self.item,
            quantity=Decimal("10"),
            created_by=self.company_manager,
            received_by=self.company_manager,
            payment_status=StockPaymentStatus.PAID,
            buying_price=Decimal("80"),
        )
        StoreStockMovement.objects.create(
            movement_type=StoreStockMovementType.OUT,
            item=self.item,
            quantity=Decimal("3"),
            created_by=self.company_manager,
            received_by=self.company_manager,
            reason=StockOutReason.TRADE_OUT,
            buying_price=Decimal("80"),
        )
        StoreStockMovement.objects.create(
            movement_type=StoreStockMovementType.OUT,
            item=self.item,
            quantity=Decimal("2"),
            created_by=self.company_manager,
            received_by=self.company_manager,
            reason=StockOutReason.RETURN,
            refund="yes",
            refund_amount=Decimal("160"),
        )
        register_store_till_drawing(
            shop=None,
            payload={
                "cash_amount": "100",
                "mpesa_amount": "50",
                "login_code": self.company_manager.employee_id,
                "drawer_login_code": self.drawer.employee_id,
            },
        )
        summary = store_till_report(session)["summary"]
        # In value: 10 x 80 = 800; out value: (3+2) x 80 = 400 — OUT rows
        # value at the item's latest recorded buying price (cost basis).
        self.assertEqual(summary["stock_in_value"], Decimal("800.00"))
        self.assertEqual(summary["stock_out_value"], Decimal("400.00"))
        self.assertEqual(summary["trade_out_value"], Decimal("240.00"))
        self.assertEqual(summary["stock_bought"], Decimal("800.00"))
        self.assertEqual(summary["stock_refunds"], Decimal("160"))
        # cash: 1000 - 800 + 160 - 100 = 260; mpesa: 0 - 50 = -50.
        self.assertEqual(summary["expected_cash"], Decimal("260.00"))
        self.assertEqual(summary["expected_mpesa"], Decimal("-50.00"))
        self.assertEqual(summary["drawings_paid"], Decimal("150"))

    def test_shop_till_counts_stock_and_shelf_movements(self):
        session = self._open(self.shop, cash_amount="1000")
        movement = StockMovement.objects.create(
            movement_type=StockMovementType.IN,
            shop=self.shop,
            amount_paid=Decimal("300"),
            payment_status=StockPaymentStatus.PAID,
            created_by=self.shop_manager,
        )
        StockMovementLine.objects.create(
            movement=movement,
            item=self.item,
            quantity=Decimal("5"),
            buying_price=Decimal("60"),
        )
        out = StockMovement.objects.create(
            movement_type=StockMovementType.OUT,
            entry_source=StockEntrySource.TRADE_OUT,
            shop=self.shop,
            created_by=self.shop_manager,
        )
        StockMovementLine.objects.create(
            movement=out,
            item=self.item,
            quantity=Decimal("2"),
            unit_cost=Decimal("70"),
            reason=StockOutReason.TRADE_OUT,
        )
        shelf_item = ShelfItem.objects.create(
            shop=self.shop,
            name="SHELF THING",
            created_by=self.shop_manager,
        )
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.IN,
            quantity=Decimal("4"),
            buying_price=Decimal("25"),
            amount_paid=Decimal("100"),
            payment_status=StockPaymentStatus.PAID,
            created_by=self.shop_manager,
        )
        summary = store_till_report(session)["summary"]
        # In value: items 5x60 + shelf 4x25 = 400.
        self.assertEqual(summary["stock_in_value"], Decimal("400.00"))
        self.assertEqual(summary["stock_out_value"], Decimal("140.00"))
        self.assertEqual(summary["trade_out_value"], Decimal("140.00"))
        self.assertEqual(summary["stock_bought"], Decimal("400"))
        # cash: 1000 - 300 - 100 = 600.
        self.assertEqual(summary["expected_cash"], Decimal("600.00"))

    def test_shop_till_lists_transfers_requisitions_and_trades(self):
        session = self._open(self.shop, cash_amount="1000")
        other_shop = Shop.objects.create(
            name="OTHER SHOP",
            location="ELDORET",
            email="other-shop@test.local",
            phone_number="0700088202",
            login_code="880201",
            password_hash=make_password(self.PASSWORD),
            created_by=self.shop_manager,
        )
        # Sent transfer: this shop is the sender.
        sent = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=self.shop,
            requested_from_shop=other_shop,
            request_status=StockRequestStatus.FULFILLED,
            created_by=self.shop_manager,
        )
        StockMovementLine.objects.create(
            movement=sent,
            item=self.item,
            quantity=Decimal("4"),
            unit_cost=Decimal("50"),
        )
        # Received transfer: this shop is the receiver.
        received = StockMovement.objects.create(
            movement_type=StockMovementType.REQUEST,
            shop=other_shop,
            requested_from_shop=self.shop,
            request_status=StockRequestStatus.PENDING,
            created_by=self.shop_manager,
        )
        StockMovementLine.objects.create(
            movement=received,
            item=self.item,
            quantity=Decimal("2"),
            unit_cost=Decimal("50"),
        )
        # Shelf transfer leg — lives in the out rows, must surface in
        # the Transfers table too.
        shelf_item = ShelfItem.objects.create(
            shop=self.shop,
            name="SHELF JAM",
            created_by=self.shop_manager,
        )
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.OUT,
            quantity=Decimal("3"),
            reason=StockOutReason.TRANSFER,
            note="Sent to OTHER SHOP",
            created_by=self.shop_manager,
        )
        ShelfStockMovement.objects.create(
            shelf_item=shelf_item,
            movement_type=ShelfStockMovementType.OUT,
            quantity=Decimal("1"),
            reason=StockOutReason.TRADE_OUT,
            created_by=self.shop_manager,
        )
        ShelfRequisition.objects.create(
            number="REQ-1",
            shop=self.shop,
            shop_label="TILL SHOP",
            item_count=2,
            grand_total=Decimal("500"),
            requested_by=self.shop_manager,
            requested_by_label="SHOP STORE",
        )
        report = store_till_report(session)
        transfers = report["transfer_rows"]
        self.assertEqual(len(transfers), 3)
        directions = sorted(row["direction"] for row in transfers)
        self.assertEqual(directions, ["in", "out", "out"])
        self.assertEqual(report["summary"]["transfers_count"], 3)
        requisitions = report["requisition_rows"]
        self.assertEqual(len(requisitions), 1)
        self.assertEqual(requisitions[0]["number"], "REQ-1")
        self.assertEqual(report["summary"]["requisitions_count"], 1)
        trades = report["trade_rows"]
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["direction"], "out")
        self.assertEqual(trades[0]["item"], "SHELF JAM")

    def test_drawing_requires_open_till_and_two_codes(self):
        with self.assertRaises(ValidationError):
            register_store_till_drawing(
                shop=self.shop,
                payload={
                    "cash_amount": "50",
                    "login_code": self.company_manager.employee_id,
                    "drawer_login_code": self.drawer.employee_id,
                },
            )
        self._open(self.shop)
        with self.assertRaises(ValidationError):
            register_store_till_drawing(
                shop=self.shop,
                payload={
                    "cash_amount": "50",
                    "login_code": self.company_manager.employee_id,
                    "drawer_login_code": self.company_manager.employee_id,
                },
            )
        result = register_store_till_drawing(
            shop=self.shop,
            payload={
                "cash_amount": "50",
                "login_code": self.company_manager.employee_id,
                "drawer_login_code": self.drawer.employee_id,
            },
        )
        row = result["drawing"]
        self.assertEqual(row.shop_id, self.shop.pk)
        self.assertEqual(row.amount, Decimal("50"))
        self.assertEqual(row.drawn_by, self.drawer)
        self.assertEqual(row.released_by, self.company_manager)

    def test_close_records_variance(self):
        session = self._open(None, cash_amount="1000")
        result = close_store_till(
            shop=None,
            payload={
                "cash_amount": "950",
                "mpesa_amount": "500",
                "card_amount": "200",
                "till_amount": "100",
                "login_code": self.company_manager.employee_id,
            },
        )
        session.refresh_from_db()
        self.assertFalse(session.is_open)
        self.assertEqual(session.closing_cash, Decimal("950"))
        summary = store_till_report(session)["summary"]
        self.assertEqual(summary["variance_cash"], Decimal("-50.00"))
        self.assertEqual(summary["variance_total"], Decimal("-50.00"))


@override_settings(
    ALLOWED_HOSTS=["testserver", "localhost"],
    RATE_LIMITS={
        "login": {"max": 10_000, "window": 60},
        "check_employee_id": {"max": 10_000, "window": 60},
        "register": {"max": 10_000, "window": 60},
        "sync": {"max": 10_000, "window": 60},
    },
)
class StoreTillPageTests(TestCase):
    PASSWORD = "store-till-pass"

    def setUp(self):
        _invalidate_pos_settings_cache()
        self.company_manager = _employee(
            "880301",
            role=EmployeeRole.COMPANY_STORE_MANAGER,
            first_name="COMPANY",
            last_name="STORE",
            password=self.PASSWORD,
        )
        self.shop_manager = _employee(
            "880302",
            role=EmployeeRole.SHOP_STORE_MANAGER,
            first_name="SHOP",
            last_name="STORE",
            password=self.PASSWORD,
        )
        self.cashier = _employee(
            "880303",
            role=EmployeeRole.SHOP_CASHIER,
            first_name="CASH",
            last_name="IER",
            password=self.PASSWORD,
        )
        self.shop = Shop.objects.create(
            name="TILL PAGE SHOP",
            location="NAKURU",
            email="till-page-shop@test.local",
            phone_number="0700088301",
            login_code="880300",
            password_hash=make_password(self.PASSWORD),
            created_by=self.shop_manager,
        )
        self.shop_manager.assigned_shops.add(self.shop)

    def _login(self, profile):
        client = Client()
        response = client.post(
            reverse("employees:login"),
            {"username": profile.employee_id, "password": self.PASSWORD},
        )
        self.assertEqual(response.status_code, 302)
        return client

    def test_company_manager_till_page_open_and_close(self):
        client = self._login(self.company_manager)
        response = client.get(reverse("employees:store_till"))
        self.assertEqual(response.status_code, 200)
        response = client.post(
            reverse("employees:store_till"),
            {
                "cash_amount": "500",
                "mpesa_amount": "100",
                "login_code": self.company_manager.employee_id,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIsNotNone(get_open_store_till(None))
        response = client.post(
            reverse("employees:store_till"),
            {
                "cash_amount": "450",
                "mpesa_amount": "100",
                "login_code": self.company_manager.employee_id,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(get_open_store_till(None))

    def test_shop_manager_single_shop_till_page(self):
        client = self._login(self.shop_manager)
        from employees.access import role_url_segment

        segment = role_url_segment(EmployeeRole.SHOP_STORE_MANAGER)
        response = client.get(
            reverse("employees:role_store_till", kwargs={"role_segment": segment})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "TILL PAGE SHOP")
        response = client.post(
            reverse("employees:role_store_till", kwargs={"role_segment": segment}),
            {
                "cash_amount": "300",
                "mpesa_amount": "0",
                "login_code": self.shop_manager.employee_id,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIsNotNone(get_open_store_till(self.shop))

    def test_cashier_cannot_open_store_till_page(self):
        client = self._login(self.cashier)
        response = client.get(reverse("employees:store_till"))
        # role_required redirects non-store-manager roles home.
        self.assertEqual(response.status_code, 302)
