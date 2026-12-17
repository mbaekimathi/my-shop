"""Fully paid credit receipts convert to sales."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from employees.analytics_services import (
    apply_account_payment,
    apply_credit_receipt_payment,
)
from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
from shops.credit_settlement import (
    convert_settled_credit_to_sale,
    record_credit_collection,
)
from shops.models import (
    Client,
    Shop,
    ShopPaymentMethod,
    ShopReceipt,
    ShopReceiptKind,
    ShopReceiptStatus,
)


class DummyReceipt(SimpleNamespace):
    def save(self, update_fields=None):
        self.saved_fields = list(update_fields or [])


class CreditSettlementHelperTests(SimpleTestCase):
    def _receipt(self, **kwargs):
        values = dict(
            kind=ShopReceiptKind.CREDIT,
            status=ShopReceiptStatus.ACTIVE,
            total=Decimal("100.00"),
            amount_paid=Decimal("0.00"),
            cash_amount=Decimal("0.00"),
            mpesa_amount=Decimal("0.00"),
            payment_method=ShopPaymentMethod.NONE,
            mpesa_receipt_number="",
            credit_due_date=date(2026, 9, 1),
            settled_from_credit=False,
        )
        values.update(kwargs)
        return DummyReceipt(**values)

    def test_partial_collection_stays_credit(self):
        receipt = self._receipt()
        converted = record_credit_collection(
            receipt, amount=Decimal("40.00"), payment_method="cash"
        )
        self.assertFalse(converted)
        self.assertEqual(receipt.kind, ShopReceiptKind.CREDIT)
        self.assertEqual(receipt.amount_paid, Decimal("40.00"))
        self.assertEqual(receipt.cash_amount, Decimal("40.00"))
        self.assertEqual(receipt.payment_method, ShopPaymentMethod.NONE)
        self.assertNotIn("kind", receipt.saved_fields)

    def test_full_cash_collection_converts_to_sale(self):
        receipt = self._receipt()
        converted = record_credit_collection(
            receipt, amount=Decimal("100.00"), payment_method="cash"
        )
        self.assertTrue(converted)
        self.assertEqual(receipt.kind, ShopReceiptKind.SALE)
        self.assertEqual(receipt.payment_method, ShopPaymentMethod.CASH)
        self.assertEqual(receipt.cash_amount, Decimal("100.00"))
        self.assertTrue(receipt.settled_from_credit)
        self.assertIsNotNone(receipt.confirmed_payment_at)
        self.assertIn("confirmed_payment_at", receipt.saved_fields)
        self.assertIsNone(receipt.credit_due_date)
        self.assertIn("kind", receipt.saved_fields)

    def test_collection_uses_entered_paid_at(self):
        from django.utils import timezone

        receipt = self._receipt()
        paid_at = timezone.now() - timezone.timedelta(days=3)
        converted = record_credit_collection(
            receipt,
            amount=Decimal("100.00"),
            payment_method="cash",
            paid_at=paid_at,
        )
        self.assertTrue(converted)
        self.assertEqual(receipt.confirmed_payment_at, paid_at)

    def test_partial_collection_stamps_payment_moment(self):
        receipt = self._receipt()
        converted = record_credit_collection(
            receipt, amount=Decimal("40.00"), payment_method="cash"
        )
        self.assertFalse(converted)
        self.assertEqual(receipt.kind, ShopReceiptKind.CREDIT)
        self.assertIsNotNone(receipt.confirmed_payment_at)
        self.assertIn("confirmed_payment_at", receipt.saved_fields)

    def test_split_collections_become_both(self):
        receipt = self._receipt()
        record_credit_collection(
            receipt, amount=Decimal("40.00"), payment_method="cash"
        )
        converted = record_credit_collection(
            receipt,
            amount=Decimal("60.00"),
            payment_method="mpesa",
            mpesa_receipt_number="ABC123",
        )
        self.assertTrue(converted)
        self.assertEqual(receipt.kind, ShopReceiptKind.SALE)
        self.assertEqual(receipt.payment_method, ShopPaymentMethod.BOTH)
        self.assertEqual(receipt.cash_amount, Decimal("40.00"))
        self.assertEqual(receipt.mpesa_amount, Decimal("60.00"))
        self.assertEqual(receipt.mpesa_receipt_number, "ABC123")

    def test_cancelled_credit_is_not_converted(self):
        receipt = self._receipt(
            amount_paid=Decimal("100.00"),
            status=ShopReceiptStatus.CANCELLED,
        )
        self.assertFalse(convert_settled_credit_to_sale(receipt))
        self.assertEqual(receipt.kind, ShopReceiptKind.CREDIT)



class CreditPaymentConversionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="850012",
            password="credit-pay",
            email="credit-pay@test.local",
            is_active=True,
        )
        self.cashier = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="850012",
            phone_country_code="+254",
            phone_number="700000952",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_CASHIER,
        )
        self.shop = Shop.objects.create(
            name="PAY SHOP",
            location="NAIROBI",
            email="pay-shop@test.local",
            phone_number="0700000952",
            login_code="850112",
            password_hash="x",
            created_by=self.cashier,
        )
        self.cashier.assigned_shops.add(self.shop)
        self.client = Client.objects.create(
            full_name="PAY CLIENT",
            phone_number="0700003002",
            phone_normalized="254700003002",
            created_by=self.cashier,
        )
        self._n = 0

    def _receipt(self, **kwargs):
        self._n += 1
        defaults = {
            "shop": self.shop,
            "receipt_number": f"CR-PAY-{self._n}",
            "kind": ShopReceiptKind.CREDIT,
            "total": Decimal("80.00"),
            "amount_paid": Decimal("0.00"),
            "created_by": self.cashier,
            "client": self.client,
            "client_name": self.client.full_name,
            "client_phone": self.client.phone_number,
            "status": ShopReceiptStatus.ACTIVE,
            "payment_method": ShopPaymentMethod.NONE,
        }
        defaults.update(kwargs)
        return ShopReceipt.objects.create(**defaults)

    def test_single_receipt_payment_converts_when_cleared(self):
        receipt = self._receipt(total=Decimal("80.00"))
        result = apply_credit_receipt_payment(
            profile=self.cashier,
            receipt_id=receipt.pk,
            amount="80",
        )
        receipt.refresh_from_db()
        self.assertTrue(result["converted"])
        self.assertEqual(result["receipt_kind"], ShopReceiptKind.SALE)
        self.assertEqual(receipt.kind, ShopReceiptKind.SALE)
        self.assertEqual(receipt.payment_method, ShopPaymentMethod.CASH)
        self.assertTrue(receipt.settled_from_credit)
        self.assertIsNotNone(receipt.confirmed_payment_at)
        self.assertIn("recorded as a sale", result["message"])

    def test_fifo_converts_only_fully_paid_receipts(self):
        first = self._receipt(total=Decimal("50.00"))
        second = self._receipt(total=Decimal("70.00"))
        result = apply_account_payment(
            profile=self.cashier,
            kind="credit",
            account_id=self.client.pk,
            amount="50",
        )
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(result["converted"], 1)
        self.assertEqual(first.kind, ShopReceiptKind.SALE)
        self.assertTrue(first.settled_from_credit)
        self.assertEqual(second.kind, ShopReceiptKind.CREDIT)
        self.assertFalse(second.settled_from_credit)
        self.assertEqual(second.amount_paid, Decimal("0.00"))

    def test_selected_receipts_skip_unselected_older(self):
        first = self._receipt(total=Decimal("50.00"))
        second = self._receipt(total=Decimal("70.00"))
        third = self._receipt(total=Decimal("40.00"))
        result = apply_account_payment(
            profile=self.cashier,
            kind="credit",
            account_id=self.client.pk,
            amount="70",
            receipt_ids=[second.pk, third.pk],
        )
        first.refresh_from_db()
        second.refresh_from_db()
        third.refresh_from_db()
        self.assertEqual(result["cleared"], 1)
        self.assertEqual(result["converted"], 1)
        self.assertEqual(first.kind, ShopReceiptKind.CREDIT)
        self.assertEqual(first.amount_paid, Decimal("0.00"))
        self.assertEqual(second.kind, ShopReceiptKind.SALE)
        self.assertTrue(second.settled_from_credit)
        self.assertEqual(third.kind, ShopReceiptKind.CREDIT)
        self.assertEqual(third.amount_paid, Decimal("0.00"))

    def test_selected_receipts_fifo_within_selection(self):
        first = self._receipt(total=Decimal("50.00"))
        second = self._receipt(total=Decimal("70.00"))
        third = self._receipt(total=Decimal("40.00"))
        result = apply_account_payment(
            profile=self.cashier,
            kind="credit",
            account_id=self.client.pk,
            amount="90",
            receipt_ids=[second.pk, third.pk],
        )
        first.refresh_from_db()
        second.refresh_from_db()
        third.refresh_from_db()
        self.assertEqual(result["cleared"], 2)
        self.assertEqual(result["converted"], 1)
        self.assertEqual(first.amount_paid, Decimal("0.00"))
        self.assertEqual(second.kind, ShopReceiptKind.SALE)
        self.assertEqual(third.kind, ShopReceiptKind.CREDIT)
        self.assertEqual(third.amount_paid, Decimal("20.00"))

    def _walkin_receipt(self, **kwargs):
        kwargs.setdefault("client", None)
        kwargs.setdefault("client_name", "Walk-in")
        kwargs.setdefault("client_phone", "")
        return self._receipt(**kwargs)

    def test_walkin_single_receipt_payment_converts(self):
        receipt = self._walkin_receipt(total=Decimal("80.00"))
        result = apply_credit_receipt_payment(
            profile=self.cashier,
            receipt_id=receipt.pk,
            amount="80",
        )
        receipt.refresh_from_db()
        self.assertTrue(result["converted"])
        self.assertEqual(receipt.kind, ShopReceiptKind.SALE)
        self.assertTrue(receipt.settled_from_credit)

    def test_walkin_account_payment_clears_clientless_credits_fifo(self):
        first = self._walkin_receipt(total=Decimal("50.00"))
        second = self._walkin_receipt(total=Decimal("70.00"))
        named = self._receipt(total=Decimal("30.00"))
        result = apply_account_payment(
            profile=self.cashier,
            kind="credit",
            account_id=0,
            amount="90",
            walkin=True,
        )
        first.refresh_from_db()
        second.refresh_from_db()
        named.refresh_from_db()
        self.assertEqual(result["cleared"], 2)
        self.assertEqual(result["converted"], 1)
        self.assertEqual(first.kind, ShopReceiptKind.SALE)
        self.assertTrue(first.settled_from_credit)
        self.assertEqual(second.kind, ShopReceiptKind.CREDIT)
        self.assertEqual(second.amount_paid, Decimal("40.00"))
        self.assertEqual(named.kind, ShopReceiptKind.CREDIT)
        self.assertEqual(named.amount_paid, Decimal("0.00"))

    def test_walkin_selected_receipts_only(self):
        first = self._walkin_receipt(total=Decimal("50.00"))
        second = self._walkin_receipt(total=Decimal("70.00"))
        result = apply_account_payment(
            profile=self.cashier,
            kind="credit",
            account_id=0,
            amount="70",
            receipt_ids=[second.pk],
            walkin=True,
        )
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(result["converted"], 1)
        self.assertEqual(first.amount_paid, Decimal("0.00"))
        self.assertEqual(second.kind, ShopReceiptKind.SALE)

    def test_clientless_account_payment_without_walkin_errors(self):
        from django.core.exceptions import ValidationError

        self._walkin_receipt(total=Decimal("50.00"))
        with self.assertRaises(ValidationError):
            apply_account_payment(
                profile=self.cashier,
                kind="credit",
                account_id=0,
                amount="50",
            )

    def test_walkin_browse_rows_carry_pay_cells(self):
        from django.utils import timezone

        from employees.analytics_services import (
            _collect_analytics_receipts_browse,
        )

        walk = self._walkin_receipt(total=Decimal("60.00"))
        self._receipt(total=Decimal("30.00"))
        now = timezone.now()
        browse = _collect_analytics_receipts_browse(
            filters={
                "active_shop_ids": [self.shop.pk],
                "filter_shops": [self.shop],
                "start": now - timezone.timedelta(days=1),
                "end": now + timezone.timedelta(days=1),
                "receipt_kind": "credits",
                "receipt_status": "all",
                "client_scope": "walkin",
            },
            include_walkin_pay=True,
        )
        self.assertTrue(browse["walkin_credit_pay"])
        self.assertEqual(browse["walkin_credit_due"], Decimal("60.00"))
        self.assertEqual(browse["receipt_total"], 1)
        pay_cell = browse["receipt_rows"][0]["cells"][-1]
        self.assertEqual(pay_cell["kind"], "pay")
        self.assertEqual(pay_cell["pay_kind"], "credit")
        self.assertEqual(pay_cell["account_id"], "walkin")
        self.assertEqual(pay_cell["pay_id"], walk.pk)
        self.assertTrue(pay_cell["can_pay"])

    def test_credits_browse_without_client_scope_shows_walkin_pay(self):
        from django.utils import timezone

        from employees.analytics_services import (
            _collect_analytics_receipts_browse,
        )

        walk = self._walkin_receipt(total=Decimal("60.00"))
        named = self._receipt(total=Decimal("30.00"))
        settled = self._walkin_receipt(
            total=Decimal("20.00"),
            amount_paid=Decimal("20.00"),
            kind=ShopReceiptKind.SALE,
            settled_from_credit=True,
        )
        now = timezone.now()
        browse = _collect_analytics_receipts_browse(
            filters={
                "active_shop_ids": [self.shop.pk],
                "filter_shops": [self.shop],
                "start": now - timezone.timedelta(days=1),
                "end": now + timezone.timedelta(days=1),
                "receipt_kind": "credits",
                "receipt_status": "all",
            },
            include_walkin_pay=True,
        )
        self.assertTrue(browse["walkin_credit_pay"])
        self.assertEqual(browse["walkin_credit_due"], Decimal("60.00"))
        cells_by_id = {
            row["sort_id"]: row["cells"][-1]
            for row in browse["receipt_rows"]
        }
        self.assertEqual(cells_by_id[walk.pk]["kind"], "pay")
        self.assertEqual(cells_by_id[walk.pk]["account_id"], "walkin")
        self.assertEqual(cells_by_id[named.pk]["kind"], "empty")
        self.assertEqual(cells_by_id[settled.pk]["kind"], "empty")


class SalesAnalyticsPaidCreditsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="850022",
            password="sales-credit",
            email="sales-credit@test.local",
            is_active=True,
        )
        self.cashier = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="850022",
            phone_country_code="+254",
            phone_number="700000962",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_CASHIER,
        )
        self.shop = Shop.objects.create(
            name="SALES CREDIT SHOP",
            location="NAIROBI",
            email="sales-credit-shop@test.local",
            phone_number="0700000962",
            login_code="850122",
            password_hash="x",
            created_by=self.cashier,
        )
        self.cashier.assigned_shops.add(self.shop)
        self.client = Client.objects.create(
            full_name="SALES CREDIT CLIENT",
            phone_number="0700003012",
            phone_normalized="254700003012",
            created_by=self.cashier,
        )

    def test_paid_credits_split_from_cash_and_mpesa(self):
        from django.utils import timezone
        from employees.analytics_services import _build_sales
        from shops.models import ClientCreditAccountEvent, ClientCreditAccountEventKind

        now = timezone.now()
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="SALE-CASH-1",
            kind=ShopReceiptKind.SALE,
            total=Decimal("100.00"),
            amount_paid=Decimal("100.00"),
            cash_amount=Decimal("100.00"),
            mpesa_amount=Decimal("0.00"),
            payment_method=ShopPaymentMethod.CASH,
            created_by=self.cashier,
            settled_from_credit=False,
        )
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="SALE-MPESA-1",
            kind=ShopReceiptKind.SALE,
            total=Decimal("50.00"),
            amount_paid=Decimal("50.00"),
            cash_amount=Decimal("0.00"),
            mpesa_amount=Decimal("50.00"),
            payment_method=ShopPaymentMethod.MPESA,
            created_by=self.cashier,
            settled_from_credit=False,
        )
        settled = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="SALE-CREDIT-1",
            kind=ShopReceiptKind.SALE,
            total=Decimal("80.00"),
            amount_paid=Decimal("80.00"),
            cash_amount=Decimal("30.00"),
            mpesa_amount=Decimal("50.00"),
            payment_method=ShopPaymentMethod.BOTH,
            created_by=self.cashier,
            client=self.client,
            client_name=self.client.full_name,
            settled_from_credit=True,
        )
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="CREDIT-OPEN-1",
            kind=ShopReceiptKind.CREDIT,
            total=Decimal("120.00"),
            amount_paid=Decimal("20.00"),
            cash_amount=Decimal("20.00"),
            mpesa_amount=Decimal("0.00"),
            payment_method=ShopPaymentMethod.NONE,
            created_by=self.cashier,
            client=self.client,
            client_name=self.client.full_name,
        )
        ClientCreditAccountEvent.objects.create(
            client=self.client,
            shop=self.shop,
            receipt=settled,
            kind=ClientCreditAccountEventKind.PAYMENT_CASH,
            amount=Decimal("30.00"),
            actor=self.cashier,
            occurred_at=now,
        )
        ClientCreditAccountEvent.objects.create(
            client=self.client,
            shop=self.shop,
            receipt=settled,
            kind=ClientCreditAccountEventKind.PAYMENT_MPESA,
            amount=Decimal("50.00"),
            actor=self.cashier,
            occurred_at=now,
        )

        page = _build_sales(
            {
                "active_shop_ids": [self.shop.pk],
                "filter_shops": [self.shop],
                "start": None,
                "end": None,
                "prev_start": None,
                "prev_end": None,
                "role": self.cashier.role,
                "query": "",
            }
        )
        board = {tile["label"]: tile["value"] for tile in page["summary_board"]["tiles"]}
        self.assertEqual(board["Cash"], "KSh 100.00")
        self.assertEqual(board["M-Pesa"], "KSh 50.00")
        self.assertEqual(board["Paid cash"], "KSh 30.00")
        self.assertEqual(board["Paid M-Pesa"], "KSh 50.00")
        self.assertEqual(board["Paid total"], "KSh 80.00")
        self.assertEqual(board["Unpaid"], "KSh 100.00")
        self.assertEqual(page["summary_board"]["hero"]["label"], "General total")
        self.assertEqual(page["summary_board"]["hero"]["value"], "KSh 330.00")
        self.assertIn("Expected profit", board)
        self.assertIn("Actual profit", board)

        columns = [
            col["label"] if isinstance(col, dict) else col
            for col in page["tables"][0]["columns"]
        ]
        self.assertEqual(
            columns[:11],
            [
                "Shop",
                "Cash",
                "M-Pesa",
                "Card",
                "M-Pesa Till",
                "Paid cash",
                "Paid M-Pesa",
                "Paid card",
                "Paid M-Pesa Till",
                "Paid total",
                "Unpaid",
            ],
        )
        self.assertIn("Expected profit", columns)
        self.assertIn("Actual profit", columns)
        shop_row = page["tables"][0]["rows"][0]
        self.assertEqual(shop_row[1]["kind"], "money")
        self.assertEqual(shop_row[1]["label"], "100")
        self.assertEqual(shop_row[2]["kind"], "money")
        self.assertEqual(shop_row[2]["label"], "50")
        self.assertEqual(shop_row[3]["kind"], "money")
        self.assertEqual(shop_row[3]["label"], "0")
        self.assertEqual(shop_row[4]["kind"], "money")
        self.assertEqual(shop_row[4]["label"], "0")
        self.assertEqual(shop_row[5]["kind"], "money")
        self.assertEqual(shop_row[5]["label"], "30")
        self.assertEqual(shop_row[6]["kind"], "money")
        self.assertEqual(shop_row[6]["label"], "50")
        self.assertEqual(shop_row[7]["kind"], "money")
        self.assertEqual(shop_row[7]["label"], "0")
        self.assertEqual(shop_row[8]["kind"], "money")
        self.assertEqual(shop_row[8]["label"], "0")
        self.assertEqual(shop_row[9]["amount"], "80")
        self.assertEqual(shop_row[9]["qty"], "2")
        self.assertEqual(shop_row[10]["amount"], "100")
        self.assertEqual(shop_row[10]["qty"], "1")
        self.assertEqual(shop_row[11]["amount"], "330")

    def test_credit_payments_section_lists_collections(self):
        from django.utils import timezone
        from employees.analytics_services import _build_sales
        from shops.models import (
            ClientCreditAccountEvent,
            ClientCreditAccountEventKind,
        )
        from shops.services import receipt_tally_code

        now = timezone.now()
        settled = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="SALE-CREDIT-9",
            kind=ShopReceiptKind.SALE,
            total=Decimal("80.00"),
            amount_paid=Decimal("80.00"),
            cash_amount=Decimal("80.00"),
            mpesa_amount=Decimal("0.00"),
            payment_method=ShopPaymentMethod.CASH,
            created_by=self.cashier,
            client=self.client,
            client_name=self.client.full_name,
            settled_from_credit=True,
            confirmed_payment_at=now,
        )
        ClientCreditAccountEvent.objects.create(
            client=self.client,
            shop=self.shop,
            receipt=settled,
            kind=ClientCreditAccountEventKind.PAYMENT_CASH,
            amount=Decimal("80.00"),
            actor=self.cashier,
            occurred_at=now,
            meta={"cleared": True},
        )
        walkin = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="CREDIT-WALKIN-9",
            kind=ShopReceiptKind.CREDIT,
            total=Decimal("40.00"),
            amount_paid=Decimal("40.00"),
            cash_amount=Decimal("40.00"),
            mpesa_amount=Decimal("0.00"),
            payment_method=ShopPaymentMethod.NONE,
            created_by=self.cashier,
            confirmed_payment_at=now,
        )

        page = _build_sales(
            {
                "active_shop_ids": [self.shop.pk],
                "filter_shops": [self.shop],
                "start": None,
                "end": None,
                "prev_start": None,
                "prev_end": None,
                "role": self.cashier.role,
                "query": "",
            }
        )
        titles = [table["title"] for table in page["tables"]]
        self.assertEqual(titles[0], "Sales by shop")
        self.assertEqual(titles[1], "Credit payments received")

        pay_table = page["tables"][1]
        rows = pay_table["rows"]
        # Two collection rows plus a total row.
        self.assertEqual(len(rows), 3)
        self.assertTrue(rows[-1].get("total_row"))
        numbers = {
            row[1]["label"] if isinstance(row, list) else row["cells"][1]["label"]
            for row in rows[:2]
        }
        self.assertIn(receipt_tally_code(settled), numbers)
        self.assertIn(receipt_tally_code(walkin), numbers)

        board = {
            tile["label"]: tile["value"]
            for tile in page["summary_board"]["tiles"]
        }
        # Walk-in collection lands in the paid columns too — 80 event + 40 walk-in.
        self.assertEqual(board["Paid cash"], "KSh 120.00")
        self.assertEqual(board["Paid total"], "KSh 120.00")


class SettledSaleRevenueDayTests(TestCase):
    """A converted credit is recognised on the paid day, not the issue day."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="850032",
            password="sales-day",
            email="sales-day@test.local",
            is_active=True,
        )
        self.cashier = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="850032",
            phone_country_code="+254",
            phone_number="700000972",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_CASHIER,
        )
        self.shop = Shop.objects.create(
            name="SETTLE DAY SHOP",
            location="NAIROBI",
            email="settle-day-shop@test.local",
            phone_number="0700000972",
            login_code="850132",
            password_hash="x",
            created_by=self.cashier,
        )
        self.cashier.assigned_shops.add(self.shop)
        self.client = Client.objects.create(
            full_name="SETTLE DAY CLIENT",
            phone_number="0700003022",
            phone_normalized="254700003022",
            created_by=self.cashier,
        )
        self._n = 0

    def _receipt(self, **kwargs):
        self._n += 1
        defaults = {
            "shop": self.shop,
            "receipt_number": f"CR-DAY-{self._n}",
            "kind": ShopReceiptKind.CREDIT,
            "total": Decimal("80.00"),
            "amount_paid": Decimal("0.00"),
            "created_by": self.cashier,
            "client": self.client,
            "client_name": self.client.full_name,
            "client_phone": self.client.phone_number,
            "status": ShopReceiptStatus.ACTIVE,
            "payment_method": ShopPaymentMethod.NONE,
        }
        defaults.update(kwargs)
        return ShopReceipt.objects.create(**defaults)

    def _sales_page(self, start, end):
        from employees.analytics_services import _build_sales

        return _build_sales(
            {
                "active_shop_ids": [self.shop.pk],
                "filter_shops": [self.shop],
                "start": start,
                "end": end,
                "prev_start": None,
                "prev_end": None,
                "role": self.cashier.role,
                "query": "",
            }
        )

    def test_paid_day_owns_the_sale_revenue(self):
        from datetime import timedelta

        from django.utils import timezone

        issued = timezone.now() - timedelta(days=5)
        receipt = self._receipt()
        ShopReceipt.objects.filter(pk=receipt.pk).update(created_at=issued)

        result = apply_credit_receipt_payment(
            profile=self.cashier,
            receipt_id=receipt.pk,
            amount="80",
        )
        self.assertTrue(result["converted"])
        receipt.refresh_from_db()
        paid_at = receipt.confirmed_payment_at
        self.assertIsNotNone(paid_at)

        paid_day = self._sales_page(
            paid_at - timedelta(hours=1), paid_at + timedelta(hours=1)
        )
        issue_day = self._sales_page(
            issued - timedelta(hours=1), issued + timedelta(hours=1)
        )

        hero = paid_day["summary_board"]["hero"]["value"]
        self.assertEqual(hero, "KSh 80.00")
        paid_tiles = {
            tile["label"]: tile["value"]
            for tile in paid_day["summary_board"]["tiles"]
        }
        self.assertEqual(paid_tiles["Paid cash"], "KSh 80.00")
        shop_rows = paid_day["tables"][0]["rows"]
        self.assertEqual(shop_rows[0][0], self.shop.name)
        self.assertEqual(shop_rows[0][9]["amount"], "80")

        self.assertEqual(issue_day["summary_board"]["hero"]["value"], "KSh 0.00")

    def test_settled_collection_lands_in_paying_session_till(self):
        from shops.services import (
            day_session_balance_summary,
            get_open_shop_day,
            open_shop_day,
        )

        open_shop_day(
            shop=self.shop,
            payload={
                "cash_amount": "1000",
                "mpesa_amount": "500",
                "credit_amount": "0",
                "stock_confirmed": True,
                "login_code": "850032",
            },
        )
        session = get_open_shop_day(self.shop)
        receipt = self._receipt()
        apply_credit_receipt_payment(
            profile=self.cashier,
            receipt_id=receipt.pk,
            amount="80",
        )
        receipt.refresh_from_db()
        self.assertEqual(receipt.kind, ShopReceiptKind.SALE)
        self.assertEqual(receipt.cash_amount, Decimal("80.00"))
        summary = day_session_balance_summary(session)
        # The settled credit is not an ordinary sale, but the cash collected
        # lands in the till of the session that received it.
        self.assertEqual(summary["cash_sales"], Decimal("0.00"))
        self.assertEqual(summary["credit_collected_total"], Decimal("80.00"))
        self.assertEqual(summary["expected_cash"], Decimal("1080.00"))

    def test_credit_payments_listed_in_day_report_details(self):
        from shops.services import (
            day_session_report_details,
            get_open_shop_day,
            open_shop_day,
        )

        open_shop_day(
            shop=self.shop,
            payload={
                "cash_amount": "1000",
                "mpesa_amount": "500",
                "credit_amount": "0",
                "stock_confirmed": True,
                "login_code": "850032",
            },
        )
        session = get_open_shop_day(self.shop)
        part_paid = self._receipt(total=Decimal("120.00"))
        apply_credit_receipt_payment(
            profile=self.cashier,
            receipt_id=part_paid.pk,
            amount="50",
        )
        fully_paid = self._receipt()
        apply_credit_receipt_payment(
            profile=self.cashier,
            receipt_id=fully_paid.pk,
            amount="80",
        )

        details = day_session_report_details(session)
        payments = details["credit_payments"]
        self.assertEqual(payments["count"], 2)
        self.assertEqual(payments["receipts_converted"], 1)
        self.assertEqual(payments["cash"], Decimal("130.00"))
        self.assertEqual(payments["total"], Decimal("130.00"))
        rows = payments["rows"]
        self.assertEqual(rows[0]["number"], part_paid.receipt_number)
        self.assertFalse(rows[0]["converted"])
        self.assertEqual(rows[0]["due_after"], Decimal("70.00"))
        self.assertEqual(rows[0]["channel"], "cash")
        self.assertEqual(rows[0]["client"], self.client.full_name)
        # A converted credit shows its dual tally code (credit → sale).
        self.assertEqual(rows[1]["number"], "CS2")
        self.assertTrue(rows[1]["converted"])
        self.assertEqual(rows[1]["amount"], Decimal("80.00"))


class WalkinCreditPayViewTests(TestCase):
    """Walk-in credits clear from the analytics receipts browse page."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="850013",
            password="walkin-pay",
            email="walkin-pay@test.local",
            is_active=True,
        )
        self.cashier = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="850013",
            phone_country_code="+254",
            phone_number="700000953",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_CASHIER,
        )
        self.shop = Shop.objects.create(
            name="WALKIN SHOP",
            location="NAIROBI",
            email="walkin-shop@test.local",
            phone_number="0700000953",
            login_code="850113",
            password_hash="x",
            created_by=self.cashier,
        )
        self.cashier.assigned_shops.add(self.shop)
        self.client.force_login(self.user)
        self._n = 0

    def _walkin(self, total):
        self._n += 1
        return ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number=f"WALK-{self._n}",
            kind=ShopReceiptKind.CREDIT,
            total=total,
            amount_paid=Decimal("0.00"),
            created_by=self.cashier,
            client=None,
            client_name="Walk-in",
            client_phone="",
            status=ShopReceiptStatus.ACTIVE,
            payment_method=ShopPaymentMethod.NONE,
        )

    def _pay(self, **data):
        payload = {
            "kind": "credit",
            "account_id": "walkin",
            "amount": "0",
            "payment_method": "cash",
            "shop_id": [str(self.shop.pk)],
        }
        payload.update(data)
        return self.client.post("/shop-cashier/analytics/account-pay/", payload)

    def test_browse_page_shows_walkin_pay_controls(self):
        receipt = self._walkin(Decimal("60.00"))
        for url in (
            "/shop-cashier/analytics/receipts/?receipt_kind=credits",
            "/shop-cashier/analytics/receipts/?client=walkin&receipt_kind=credits",
        ):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)
            self.assertContains(response, "data-ax-pay-open", msg_prefix=url)
            self.assertContains(response, "data-ax-pay-modal", msg_prefix=url)
            self.assertContains(
                response, 'data-account-id="walkin"', msg_prefix=url
            )
            self.assertContains(
                response, f'data-receipt-id="{receipt.pk}"', msg_prefix=url
            )
            self.assertContains(
                response, "analytics-receipt-ledger.js", msg_prefix=url
            )

    def test_pay_amount_clears_clientless_credits_fifo(self):
        first = self._walkin(Decimal("50.00"))
        second = self._walkin(Decimal("70.00"))
        response = self._pay(amount="90")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["converted"], 1)
        self.assertEqual(data["account_id"], "walkin")
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.kind, ShopReceiptKind.SALE)
        self.assertTrue(first.settled_from_credit)
        self.assertEqual(second.kind, ShopReceiptKind.CREDIT)
        self.assertEqual(second.amount_paid, Decimal("40.00"))

    def test_pay_selected_clears_only_selected(self):
        first = self._walkin(Decimal("50.00"))
        second = self._walkin(Decimal("70.00"))
        third = self._walkin(Decimal("30.00"))
        response = self._pay(
            amount="100",
            receipt_ids=[str(first.pk), str(second.pk)],
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        for receipt in (first, second, third):
            receipt.refresh_from_db()
        self.assertEqual(first.kind, ShopReceiptKind.SALE)
        self.assertEqual(second.kind, ShopReceiptKind.CREDIT)
        self.assertEqual(second.amount_paid, Decimal("50.00"))
        self.assertEqual(third.kind, ShopReceiptKind.CREDIT)
        self.assertEqual(third.amount_paid, Decimal("0.00"))

    def test_single_walkin_receipt_pay_button(self):
        receipt = self._walkin(Decimal("60.00"))
        response = self._pay(amount="60", receipt_id=str(receipt.pk))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        receipt.refresh_from_db()
        self.assertEqual(receipt.kind, ShopReceiptKind.SALE)
        self.assertTrue(receipt.settled_from_credit)

    def test_walkin_pay_never_touches_named_client_credits(self):
        named_client = Client.objects.create(
            full_name="REG CLIENT",
            phone_number="0700003003",
            phone_normalized="254700003003",
            created_by=self.cashier,
        )
        self._n += 1
        named = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number=f"WALK-{self._n}",
            kind=ShopReceiptKind.CREDIT,
            total=Decimal("40.00"),
            amount_paid=Decimal("0.00"),
            created_by=self.cashier,
            client=named_client,
            client_name=named_client.full_name,
            client_phone=named_client.phone_number,
            status=ShopReceiptStatus.ACTIVE,
            payment_method=ShopPaymentMethod.NONE,
        )
        self._walkin(Decimal("50.00"))
        response = self._pay(amount="50")
        self.assertEqual(response.status_code, 200)
        named.refresh_from_db()
        self.assertEqual(named.kind, ShopReceiptKind.CREDIT)
        self.assertEqual(named.amount_paid, Decimal("0.00"))
