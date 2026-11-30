"""Cashier day report/history is scoped to the sessions that cashier opened.

/my-shop/<id>/day/report/ shows the day the acting cashier opened → closed —
a colleague's session never fills the report, and ?session=<id> only picks
one of the cashier's own days. Portal sessions and non-cashier roles keep the
shop-wide view (open session, else last closed).
"""

from __future__ import annotations

from unittest.mock import patch

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from decimal import Decimal

from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
from shops.models import (
    Expense,
    ExpenseCategory,
    ExpensePaymentStatus,
    Shop,
)
from shops.services import close_shop_day, open_shop_day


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
        phone_number="700001001",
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
class CashierDayReportScopeTests(TestCase):
    PASSWORD = "day-report-pass"

    def setUp(self):
        self.previous = _employee(
            "870001",
            role=EmployeeRole.SHOP_CASHIER,
            first_name="PREVIOUS",
            last_name="CASHIER",
            password=self.PASSWORD,
        )
        self.next = _employee(
            "870002",
            role=EmployeeRole.SHOP_CASHIER,
            first_name="NEXT",
            last_name="CASHIER",
            password=self.PASSWORD,
        )
        self.manager = _employee(
            "870003",
            role=EmployeeRole.SHOP_MANAGER,
            first_name="SHOP",
            last_name="MANAGER",
            password=self.PASSWORD,
        )
        self.shop = Shop.objects.create(
            name="REPORT SHOP",
            location="NAIROBI",
            email="report-shop@test.local",
            phone_number="0700008701",
            login_code="880870",
            password_hash=make_password(self.PASSWORD),
            created_by=self.previous,
        )
        for profile in (self.previous, self.next, self.manager):
            profile.assigned_shops.add(self.shop)

    def _login(self, profile, client=None):
        client = client or Client()
        response = client.post(
            reverse("employees:login"),
            {"username": profile.employee_id, "password": self.PASSWORD},
        )
        self.assertEqual(response.status_code, 302)
        return client

    def _login_shop(self, client=None):
        client = client or Client()
        response = client.post(
            reverse("employees:shop_login"),
            {"login_code": self.shop.login_code, "password": self.PASSWORD},
        )
        self.assertEqual(response.status_code, 302)
        return client

    def _open_day(self, profile):
        return open_shop_day(
            shop=self.shop,
            payload={
                "cash_amount": "1000",
                "mpesa_amount": "500",
                "credit_amount": "0",
                "stock_confirmed": True,
                "login_code": profile.employee_id,
            },
        )["session"]

    def _close_day(self, profile):
        close_shop_day(
            shop=self.shop,
            payload={
                "cash_amount": "1000",
                "mpesa_amount": "500",
                "card_amount": "0",
                "credit_amount": "0",
                "stock_confirmed": True,
                "login_code": profile.employee_id,
            },
        )

    def _report_url(self, session=None):
        url = reverse(
            "employees:my_shop_day_report", kwargs={"shop_id": self.shop.pk}
        )
        if session is not None:
            url = f"{url}?session={session.pk}"
        return url

    def _report_session(self, client, url):
        """GET the report PDF with the builder mocked; return its session."""
        sep = "&" if "?" in url else "?"
        with patch(
            "shops.views.build_shop_day_report_pdf",
            return_value=b"%PDF-fake",
        ) as pdf:
            response = client.get(f"{url}{sep}download=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(pdf.called)
        return pdf.call_args.kwargs["session"]

    def test_report_uses_cashier_own_session(self):
        """Shop-latest session is a colleague's — report still picks mine."""
        own = self._open_day(self.next)
        self._close_day(self.next)
        colleague = self._open_day(self.previous)
        self._close_day(self.previous)

        client = self._login(self.next)
        session = self._report_session(client, self._report_url())
        self.assertEqual(session.pk, own.pk)
        self.assertNotEqual(session.pk, colleague.pk)

    def test_report_live_preview_of_own_open_session(self):
        own = self._open_day(self.next)
        client = self._login(self.next)
        session = self._report_session(client, self._report_url())
        self.assertEqual(session.pk, own.pk)

    def test_report_without_own_session_redirects_to_open(self):
        self._open_day(self.previous)
        self._close_day(self.previous)
        client = self._login(self.next)
        response = client.get(self._report_url())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            reverse(
                "employees:my_shop_day_toggle",
                kwargs={"shop_id": self.shop.pk},
            ),
        )

    def test_session_param_scoped_to_cashier(self):
        colleague = self._open_day(self.previous)
        self._close_day(self.previous)
        client = self._login(self.next)
        response = client.get(self._report_url(session=colleague))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            reverse(
                "employees:my_shop_day_history",
                kwargs={"shop_id": self.shop.pk},
            ),
        )

    def test_session_param_accepts_own_session(self):
        own = self._open_day(self.next)
        self._close_day(self.next)
        self._open_day(self.previous)
        self._close_day(self.previous)
        client = self._login(self.next)
        session = self._report_session(client, self._report_url(session=own))
        self.assertEqual(session.pk, own.pk)

    def test_default_get_pins_session_then_renders_page(self):
        """No ?session= → redirect pins the resolved day, then the page renders."""
        own = self._open_day(self.next)
        client = self._login(self.next)

        response = client.get(self._report_url())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url, f"{self._report_url()}?session={own.pk}"
        )

        response = client.get(response.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"], "text/html; charset=utf-8"
        )
        page = response.context["page"]
        self.assertTrue(page["receipts_print_modal"])
        self.assertEqual(
            page["receipts_print_url"],
            reverse(
                "employees:my_shop_day_report",
                kwargs={"shop_id": self.shop.pk},
            ),
        )

    def test_paper_param_renders_print_sheet(self):
        own = self._open_day(self.next)
        client = self._login(self.next)
        response = client.get(f"{self._report_url(session=own)}&paper=58")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="paper-58"')
        # Money flow keeps real rows & columns on every paper — never
        # the stacked ledger blob.
        self.assertContains(response, 'class="sheet-grid keep-grid"')
        self.assertContains(response, "Money flow — Actual")
        self.assertContains(response, "Money flow — Expected")
        # Header leads with the session, not the print stamp: opened
        # date bold on top, close state small, cashier name bold.
        opened_date = timezone.localtime(own.opened_at).strftime("%d %b %Y")
        self.assertContains(response, 'class="meta-opened"')
        self.assertContains(response, f"Opened {opened_date}")
        self.assertContains(response, "Open — live preview")
        self.assertContains(response, "<strong>NEXT CASHIER</strong>")

        self._close_day(self.next)
        own.refresh_from_db()
        response = client.get(f"{self._report_url(session=own)}&paper=58")
        self.assertEqual(response.status_code, 200)
        closed_date = timezone.localtime(own.closed_at).strftime("%d %b %Y")
        self.assertContains(response, f"Closed {closed_date}")

    def test_report_lists_credit_and_gift_not_in_till(self):
        """Credit sales and gift issues show as not-in-till lines."""
        from decimal import Decimal

        from shops.models import (
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )

        session = self._open_day(self.next)
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="CR-TEST-1",
            kind=ShopReceiptKind.CREDIT,
            status=ShopReceiptStatus.CONFIRMED,
            total=Decimal("5000.00"),
            amount_paid=Decimal("1200.00"),
            created_by=self.next,
        )
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="GF-TEST-1",
            kind=ShopReceiptKind.GIFT,
            status=ShopReceiptStatus.CONFIRMED,
            total=Decimal("800.00"),
            created_by=self.next,
        )

        client = self._login(self.next)
        response = client.get(self._report_url(session=session))
        self.assertEqual(response.status_code, 200)
        tables = response.context["page"]["tables"]
        credit_table = next(
            t for t in tables if t["title"] == "Credit — not in the till"
        )
        credit_row = credit_table["rows"][0]
        self.assertEqual(credit_row[0], "Credit sales")
        self.assertEqual(credit_row[1], "1")
        self.assertIn("5,000", credit_row[2])
        self.assertIn("1,200", credit_row[3])
        self.assertIn("3,800", credit_row[4])
        self.assertIn("Expected in till", credit_table["footnote"])
        self.assertIn("Credit slips counted", credit_table["footnote"])
        gift_table = next(
            t for t in tables if t["title"] == "Gifts — not in the till"
        )
        gift_row = gift_table["rows"][0]
        self.assertEqual(gift_row[0], "Gift items")
        self.assertEqual(gift_row[1], "1")
        self.assertIn("800", gift_row[2])
        self.assertIn("Expected in till", gift_table["footnote"])

    def test_money_flow_shows_shop_activated_mpesa(self):
        """A shop-level M-Pesa override survives the company flag strip."""
        from shops.services import (
            _invalidate_pos_settings_cache,
            get_company_pos_settings,
            get_shop_pos_settings,
        )

        company = get_company_pos_settings()
        company.enable_mpesa = False
        company.enable_cash_mpesa = False
        company.enable_mpesa_card = False
        company.enable_cash_mpesa_card = False
        company.save(
            update_fields=[
                "enable_mpesa",
                "enable_cash_mpesa",
                "enable_mpesa_card",
                "enable_cash_mpesa_card",
            ]
        )
        shop_row = get_shop_pos_settings(self.shop)
        shop_row.override_pos = True
        shop_row.enable_mpesa = True
        shop_row.custom_pos_fields = ["enable_mpesa"]
        shop_row.save(
            update_fields=[
                "override_pos",
                "enable_mpesa",
                "custom_pos_fields",
            ]
        )
        _invalidate_pos_settings_cache(shop_id=self.shop.pk)
        self.addCleanup(
            _invalidate_pos_settings_cache, shop_id=self.shop.pk
        )

        session = self._open_day(self.next)
        client = self._login(self.next)
        response = client.get(self._report_url(session=session))
        self.assertEqual(response.status_code, 200)
        tables = response.context["page"]["tables"]
        money = next(t for t in tables if t["title"] == "Money flow")
        labels = [
            (c.get("label") if isinstance(c, dict) else c)
            for c in money["columns"]
        ]
        self.assertEqual(
            labels,
            ["Flow", "Cash", "M-Pesa", "Pending", "Credit", "Total"],
        )

    def test_money_flow_shows_disabled_channel_with_money(self):
        """A channel with actual figures stays visible even when off."""
        from decimal import Decimal

        from shops.models import (
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )
        from shops.services import (
            _invalidate_pos_settings_cache,
            get_company_pos_settings,
        )

        company = get_company_pos_settings()
        company.enable_mpesa = False
        company.enable_cash_mpesa = False
        company.enable_mpesa_card = False
        company.enable_cash_mpesa_card = False
        company.save(
            update_fields=[
                "enable_mpesa",
                "enable_cash_mpesa",
                "enable_mpesa_card",
                "enable_cash_mpesa_card",
            ]
        )
        _invalidate_pos_settings_cache(shop_id=self.shop.pk)
        self.addCleanup(
            _invalidate_pos_settings_cache, shop_id=self.shop.pk
        )

        session = self._open_day(self.next)
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="SALE-MPESA-1",
            kind=ShopReceiptKind.SALE,
            status=ShopReceiptStatus.CONFIRMED,
            total=Decimal("300.00"),
            amount_paid=Decimal("300.00"),
            mpesa_amount=Decimal("300.00"),
            created_by=self.next,
        )

        client = self._login(self.next)
        response = client.get(self._report_url(session=session))
        self.assertEqual(response.status_code, 200)
        tables = response.context["page"]["tables"]
        money = next(t for t in tables if t["title"] == "Money flow")
        labels = [
            (c.get("label") if isinstance(c, dict) else c)
            for c in money["columns"]
        ]
        self.assertIn("M-Pesa", labels)

    def test_money_flow_expected_and_actual_bodies(self):
        """Expected tab adds pending tender + unpaid bills; actual stays
        the realized flow."""
        from shops.models import (
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )

        session = self._open_day(self.next)
        self._sale("SALE-CONF-T1", status=ShopReceiptStatus.CONFIRMED,
                   cash="1000", total="1000")
        # Still-pending tender is owed to the till — Expected only.
        self._sale("SALE-PEND-T1", status=ShopReceiptStatus.ACTIVE,
                   cash="200", total="200")
        Expense.objects.create(
            shop=self.shop,
            category=ExpenseCategory.MISC,
            name="Supplies on account",
            amount=Decimal("70"),
            amount_paid=Decimal("0"),
            payment_status=ExpensePaymentStatus.UNPAID,
            created_by=self.next,
        )

        client = self._login(self.next)
        response = client.get(self._report_url(session=session))
        self.assertEqual(response.status_code, 200)
        money = next(
            t for t in response.context["page"]["tables"]
            if t["title"] == "Money flow"
        )
        self.assertEqual(
            [(b["key"], b["label"]) for b in money["bodies"]],
            [("actual", "Actual"), ("expected", "Expected")],
        )
        bodies = {b["key"]: b for b in money["bodies"]}
        expected, actual = bodies["expected"], bodies["actual"]
        self.assertTrue(actual["active"])
        self.assertFalse(expected["active"])

        # The tab strip + both panels render in the page.
        self.assertContains(response, 'data-ax-card-tab="expected"')
        self.assertContains(response, 'data-ax-card-tab="actual"')
        self.assertContains(response, 'data-ax-card-panel="actual"')

        # Pending tender sits in the Pending column — on the Sales row
        # (both tabs); there is no dedicated pending row any more.
        # cells = label + channels + Pending + Credit + Total, so
        # Pending is [-3].
        for body in (expected, actual):
            sales_row = self._sp_row(
                body, "Sales collected", prefix=True
            )
            self.assertIsNotNone(sales_row)
            self.assertIn("200", sales_row[-3]["label"])
            self.assertIn("1,200", sales_row[-1]["label"])
            self.assertIsNone(
                self._sp_row(body, "Pending sales awaiting payment (1)")
            )
        unpaid_row = self._sp_row(expected, "Unpaid expenses")
        self.assertIsNotNone(unpaid_row)
        self.assertIn("70", unpaid_row[-1]["label"])
        self.assertIsNone(self._sp_row(actual, "Unpaid expenses"))

        # Till totals: actual = 1000 open + 1000 confirmed (cash) →
        # 2000 cash / 2500 total; expected cash drops the 70 unpaid
        # expense → 1,930 / 2,430. Expected in till's Pending / Credit
        # cells carry the receivables still owed — the ledger's closing
        # balance — so both tabs' row Totals add them: 2,630 expected,
        # 2,700 actual.
        exp_till = self._sp_row(expected, "Expected in till")
        act_till = self._sp_row(actual, "Expected in till")
        self.assertIn("1,930", exp_till[1]["label"])
        self.assertIn("200", exp_till[-3]["label"])
        self.assertIn("0.00", exp_till[-2]["label"])
        self.assertIn("2,630", exp_till[-1]["label"])
        self.assertIn("2,000", act_till[1]["label"])
        self.assertIn("200", act_till[-3]["label"])
        self.assertIn("2,700", act_till[-1]["label"])

        # The print sheet expands the tabs into labelled sections.
        sheet_titles = [
            t["title"] for t in response.context["page"]["sheet_tables"]
        ]
        self.assertIn("Money flow — Expected", sheet_titles)
        self.assertIn("Money flow — Actual", sheet_titles)

    def test_pending_partial_return_moves_no_till_money(self):
        """A return on a still-pending receipt is not money out — no refund
        is recorded, and the remaining tender stays 'awaiting payment'
        instead of counting as collected."""
        from shops.models import (
            ShopReceiptLine,
            ShopReceiptStatus,
        )
        from shops.services import return_shop_receipt_items

        session = self._open_day(self.next)
        self._sale("SALE-CONF-R1", status=ShopReceiptStatus.CONFIRMED,
                   cash="1000", total="1000")
        pending = self._sale("SALE-PEND-R1", status=ShopReceiptStatus.ACTIVE,
                             cash="200", total="200")
        line = ShopReceiptLine.objects.create(
            receipt=pending,
            item_name="Widget",
            quantity=Decimal("2"),
            unit_price=Decimal("100.00"),
            line_total=Decimal("200.00"),
        )
        return_shop_receipt_items(
            shop=self.shop,
            receipt_id=pending.pk,
            payload={
                "login_code": self.next.employee_id,
                "reason": "Customer changed mind",
                "lines": [{"line_id": line.pk, "qty": 1}],
            },
        )
        pending.refresh_from_db()
        self.assertEqual(pending.status, ShopReceiptStatus.PARTIAL_RETURN)
        self.assertIsNone(pending.confirmed_payment_at)
        self.assertEqual(pending.return_payment_events, [])

        client = self._login(self.next)
        response = client.get(self._report_url(session=session))
        self.assertEqual(response.status_code, 200)
        money = next(
            t for t in response.context["page"]["tables"]
            if t["title"] == "Money flow"
        )
        bodies = {b["key"]: b for b in money["bodies"]}
        expected, actual = bodies["expected"], bodies["actual"]

        # The remaining 100 is still owed — the Pending column carries
        # it on the Sales row and inside Expected in till (the
        # receivables closing balance).
        for body in (expected, actual):
            sales_row = self._sp_row(
                body, "Sales collected", prefix=True
            )
            self.assertIsNotNone(sales_row)
            self.assertIn("100", sales_row[-3]["label"])
        exp_till = self._sp_row(expected, "Expected in till")
        self.assertIn("100", exp_till[-3]["label"])

        # Actual till = opening 1000 + confirmed 1000 → 2000 cash / 2500
        # total — no phantom refund; the row's Total adds the 100 still
        # owed in the Pending column → 2,600.
        act_till = self._sp_row(actual, "Expected in till")
        self.assertIn("2,000", act_till[1]["label"])
        self.assertIn("100", act_till[-3]["label"])
        self.assertIn("2,600", act_till[-1]["label"])

    def test_money_flow_pending_credit_ledger(self):
        """Pending/Credit columns open on the receivables inherited from
        earlier days, shrink on this session's collections for them, and
        close on what is still owed now."""
        from shops.models import (
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )

        # Before the day opens: a pending receipt, an unpaid credit
        # slip, and an unpaid credit slip this session will settle.
        old_pending = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="SALE-PEND-OLD",
            kind=ShopReceiptKind.SALE,
            status=ShopReceiptStatus.ACTIVE,
            total=Decimal("250.00"),
            amount_paid=Decimal("0.00"),
            cash_amount=Decimal("250.00"),
            created_by=self.next,
        )
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="CR-OLD-OPEN",
            kind=ShopReceiptKind.CREDIT,
            status=ShopReceiptStatus.ACTIVE,
            total=Decimal("400.00"),
            amount_paid=Decimal("0.00"),
            created_by=self.next,
        )
        paid_old = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="CR-OLD-PAID",
            kind=ShopReceiptKind.CREDIT,
            status=ShopReceiptStatus.CONFIRMED,
            total=Decimal("300.00"),
            amount_paid=Decimal("300.00"),
            cash_amount=Decimal("300.00"),
            created_by=self.next,
        )

        session = self._open_day(self.next)
        # Both older documents get collected inside this session's
        # window — the pending receipt confirms, the client-less credit
        # slip stamps its payment.
        old_pending.status = ShopReceiptStatus.CONFIRMED
        old_pending.confirmed_payment_at = timezone.now()
        old_pending.save(
            update_fields=["status", "confirmed_payment_at"]
        )
        paid_old.confirmed_payment_at = timezone.now()
        paid_old.save(update_fields=["confirmed_payment_at"])

        # The day's own new receivables: a pending receipt and an
        # unpaid credit slip.
        self._sale("SALE-PEND-L1", status=ShopReceiptStatus.ACTIVE,
                   cash="150", total="150")
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="CR-TODAY",
            kind=ShopReceiptKind.CREDIT,
            status=ShopReceiptStatus.ACTIVE,
            total=Decimal("200.00"),
            amount_paid=Decimal("0.00"),
            created_by=self.next,
        )

        client = self._login(self.next)
        response = client.get(self._report_url(session=session))
        self.assertEqual(response.status_code, 200)
        money = next(
            t for t in response.context["page"]["tables"]
            if t["title"] == "Money flow"
        )
        actual = next(
            b for b in money["bodies"] if b["key"] == "actual"
        )

        # cells = label + channels + Pending(-3) + Credit(-2) + Total(-1).
        opening = self._sp_row(actual, "Opening float")
        # Inherited: 250 pending + (400 due + 300 the slip was owed when
        # the session opened — this session collected it) = 700 credit.
        self.assertIn("250.00", opening[-3]["label"])
        self.assertIn("700.00", opening[-2]["label"])

        sales = self._sp_row(actual, "Sales collected", prefix=True)
        self.assertIn("150.00", sales[-3]["label"])
        self.assertIn("200.00", sales[-2]["label"])

        # Collections for earlier days relieve the balances — a minus
        # cell beside the till money that came in.
        cleared = self._sp_row(
            actual, "Pending cleared here", prefix=True
        )
        self.assertIsNotNone(cleared)
        self.assertIn("−", cleared[-3]["label"])
        self.assertIn("250.00", cleared[-3]["label"])
        self.assertIn("250.00", cleared[1]["label"])
        # Till in 250, receivable −250 → the row's Total nets to 0.
        self.assertIn("0.00", cleared[-1]["label"])

        collected = self._sp_row(
            actual, "Credit payments collected", prefix=True
        )
        self.assertIsNotNone(collected)
        self.assertIn("−", collected[-2]["label"])
        self.assertIn("300.00", collected[-2]["label"])

        # Closing balances: only today's still-open receivables remain —
        # pending 150; credit 400 unpaid slip + 200 today's = 600.
        till = self._sp_row(actual, "Expected in till")
        self.assertIn("150.00", till[-3]["label"])
        self.assertIn("600.00", till[-2]["label"])

    def test_foreign_open_session_still_blocks(self):
        self._open_day(self.previous)
        client = self._login(self.next)
        response = client.get(self._report_url())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("employees:role_shop_cashier"))

    def test_manager_sees_shop_latest_session(self):
        own = self._open_day(self.next)
        self._close_day(self.next)
        colleague = self._open_day(self.previous)
        self._close_day(self.previous)
        client = self._login(self.manager)
        session = self._report_session(client, self._report_url())
        self.assertEqual(session.pk, colleague.pk)
        self.assertNotEqual(session.pk, own.pk)

    def test_portal_sees_shop_latest_session(self):
        own = self._open_day(self.next)
        self._close_day(self.next)
        colleague = self._open_day(self.previous)
        self._close_day(self.previous)
        client = self._login_shop()
        session = self._report_session(client, self._report_url())
        self.assertEqual(session.pk, colleague.pk)
        self.assertNotEqual(session.pk, own.pk)

    def test_employee_section_prefs_apply_with_portal_session(self):
        """Employee + portal session in one browser: the portal branch of
        _require_allocated_shop_access resolves profile=None, but the
        employee's day-report section picks must still hide tables."""
        session = self._open_day(self.next)
        self.next.sidebar_prefs = {"day_report_sec_item_stock": False}
        self.next.save(update_fields=["sidebar_prefs"])

        client = self._login(self.next)
        portal = client.session
        portal["shop_portal_auth"] = True
        portal["shop_portal_shop_id"] = str(self.shop.pk)
        portal.save()

        response = client.get(self._report_url(session=session))
        self.assertEqual(response.status_code, 200)
        titles = [t["title"] for t in response.context["page"]["tables"]]
        self.assertNotIn("Stocked in", titles)
        self.assertNotIn("Stocked out", titles)
        self.assertIn("Money flow", titles)

    def test_portal_view_shows_all_sections(self):
        """A portal-only visitor has no employee prefs — every section stays."""
        session = self._open_day(self.next)
        client = self._login_shop()
        response = client.get(self._report_url(session=session))
        self.assertEqual(response.status_code, 200)
        titles = [t["title"] for t in response.context["page"]["tables"]]
        self.assertIn("Stocked in", titles)
        self.assertIn("Stocked out", titles)

    def test_history_lists_only_cashier_own_days(self):
        own = self._open_day(self.next)
        self._close_day(self.next)
        colleague = self._open_day(self.previous)
        self._close_day(self.previous)

        url = reverse(
            "employees:my_shop_day_history", kwargs={"shop_id": self.shop.pk}
        )
        client = self._login(self.next)
        response = client.get(url)
        self.assertEqual(response.status_code, 200)
        session_ids = {
            row["session"].pk for row in response.context["day_sessions"]
        }
        self.assertEqual(session_ids, {own.pk})

        manager = self._login(self.manager)
        response = manager.get(url)
        self.assertEqual(response.status_code, 200)
        session_ids = {
            row["session"].pk for row in response.context["day_sessions"]
        }
        self.assertEqual(session_ids, {own.pk, colleague.pk})

    def _sale(self, number, *, status, cash="0", total):
        from shops.models import (
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )

        return ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number=number,
            kind=ShopReceiptKind.SALE,
            status=status,
            total=Decimal(total),
            amount_paid=Decimal(total),
            cash_amount=Decimal(cash),
            created_by=self.next,
        )

    def _sp_row(self, table, label, *, prefix=False):
        for row in table["rows"]:
            if isinstance(row, dict):
                cells = row.get("cells")
                if cells is None:
                    continue
            else:
                cells = row
            first = cells[0]
            text = first.get("label") if isinstance(first, dict) else first
            if text == label or (prefix and str(text).startswith(label)):
                return cells
        return None

    def _sp_amount(self, table, label):
        cells = self._sp_row(table, label)
        self.assertIsNotNone(cells, f"row {label!r} missing")
        return cells[-1]

    def test_sales_profit_overview_breakdown(self):
        """Expected/actual sales & profit rows add up per the formulas."""
        from django.utils import timezone

        from shops.models import (
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptLine,
            ShopReceiptStatus,
        )

        session = self._open_day(self.next)
        # cash_amount holds what's left after the 500 refund — original
        # tender rebuilds to 500 + 500 = 1000.
        confirmed = self._sale(
            "SALE-CONF-1",
            status=ShopReceiptStatus.PARTIAL_RETURN,
            cash="500",
            total="1000",
        )
        # 2 units @500 sold (1000) costing 300 each; one came back —
        # remaining COGS 300 and a 500 cash refund left the till.
        ShopReceiptLine.objects.create(
            receipt=confirmed,
            item_name="Profit Item",
            quantity=Decimal("2"),
            returned_quantity=Decimal("1"),
            unit_price=Decimal("500.00"),
            unit_cost=Decimal("300.00"),
            line_total=Decimal("1000.00"),
        )
        now = timezone.now()
        confirmed.last_returned_at = now
        # Paid receipts only — returns paid counts money that actually
        # left the till, so the refund source must look confirmed-paid.
        confirmed.confirmed_payment_at = now
        confirmed.return_payment_events = [
            {
                "at": now.isoformat(),
                "cash": "500",
                "mpesa": "0",
                "card": "0",
                "by_id": self.next.user_id,
            }
        ]
        confirmed.save(
            update_fields=[
                "last_returned_at",
                "confirmed_payment_at",
                "return_payment_events",
            ]
        )
        # Pending receipt — still counted as sold in "all" mode, but its
        # tender is not money at hand until it clears.
        self._sale("SALE-PEND-1", status=ShopReceiptStatus.ACTIVE,
                   cash="200", total="200")
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="CR-SP-1",
            kind=ShopReceiptKind.CREDIT,
            status=ShopReceiptStatus.CONFIRMED,
            total=Decimal("5000.00"),
            amount_paid=Decimal("1200.00"),
            created_by=self.next,
        )
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="GF-SP-1",
            kind=ShopReceiptKind.GIFT,
            status=ShopReceiptStatus.CONFIRMED,
            total=Decimal("800.00"),
            created_by=self.next,
        )
        Expense.objects.create(
            shop=self.shop,
            category=ExpenseCategory.TRANSPORT,
            name="Fuel",
            amount=Decimal("40"),
            amount_paid=Decimal("40"),
            payment_status=ExpensePaymentStatus.PAID,
            created_by=self.next,
        )
        Expense.objects.create(
            shop=self.shop,
            category=ExpenseCategory.MISC,
            name="Supplies on account",
            amount=Decimal("70"),
            amount_paid=Decimal("0"),
            payment_status=ExpensePaymentStatus.UNPAID,
            created_by=self.next,
        )

        client = self._login(self.next)
        response = client.get(self._report_url(session=session))
        self.assertEqual(response.status_code, 200)
        tables = response.context["page"]["tables"]
        self.assertEqual(tables[0]["title"], "Expected vs actual")
        sp = tables[0]

        # expected = confirmed 1000 + pending 200 + credit 5000 + gift 800
        sales = self._sp_row(sp, "Sales")
        self.assertIn("7,000", sales[1]["label"])
        self.assertIn("1,000", sales[2]["label"])
        self.assertIn("6,000", sales[3]["label"])  # still to collect
        # credit 5000 issued · 1200 paid back · 3800 still owed
        credit = self._sp_row(sp, "Credit sales collected")
        self.assertIn("5,000", credit[1]["label"])
        self.assertIn("1,200", credit[2]["label"])
        self.assertIn("3,800", credit[3]["label"])  # still owed
        # expenses 40 paid + 70 unpaid = 110
        expenses = self._sp_row(sp, "Expenses")
        self.assertIn("110", expenses[1]["label"])
        self.assertIn("40", expenses[2]["label"])
        self.assertIn("70", expenses[3]["label"])  # unpaid
        # profit = net sales − COGS − expenses:
        #   expected = 7000 − 800 gift − 500 refund − 300 cogs − 110
        #   actual   = 1000 − 500 refund − 300 cogs − 40 paid
        profit = self._sp_row(sp, "Profit")
        self.assertIn("5,290", profit[1]["label"])
        self.assertIn("160", profit[2]["label"])
        self.assertIn("5,130", profit[3]["label"])  # gap

        labels = [m["label"] for m in response.context["page"]["metrics"]]
        self.assertIn("Cashier", labels)
        self.assertIn("Status", labels)
        self.assertIn("Session start", labels)
        self.assertIn("Session end", labels)

    def test_sales_profit_pending_uncounted_in_confirmed_mode(self):
        """With the "confirmed" pick, still-pending receipts add to expected."""
        from shops.models import (
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )

        session = self._open_day(self.next)
        self._sale("SALE-CONF-2", status=ShopReceiptStatus.CONFIRMED,
                   cash="1000", total="1000")
        self._sale("SALE-PEND-2", status=ShopReceiptStatus.ACTIVE,
                   cash="200", total="200")
        self.next.sidebar_prefs = {"day_report_status": "confirmed"}
        self.next.save(update_fields=["sidebar_prefs"])

        client = self._login(self.next)
        response = client.get(self._report_url(session=session))
        self.assertEqual(response.status_code, 200)
        sp = response.context["page"]["tables"][0]
        self.assertEqual(sp["title"], "Expected vs actual")
        sales = self._sp_row(sp, "Sales")
        # Pending 200 still counts toward expected…
        self.assertIn("1,200", sales[1]["label"])
        # …but actual sales stays the money that reached the till.
        self.assertIn("1,000", sales[2]["label"])

    def test_sales_profit_section_toggle_hides_table_and_metrics(self):
        session = self._open_day(self.next)
        self.next.sidebar_prefs = {"day_report_sec_sales_profit": False}
        self.next.save(update_fields=["sidebar_prefs"])

        client = self._login(self.next)
        response = client.get(self._report_url(session=session))
        self.assertEqual(response.status_code, 200)
        titles = [t["title"] for t in response.context["page"]["tables"]]
        self.assertNotIn("Expected vs actual", titles)
        self.assertIn("Money flow", titles)
        labels = [m["label"] for m in response.context["page"]["metrics"]]
        self.assertNotIn("Expected sales", labels)
        self.assertNotIn("Expected profit", labels)

    def test_day_report_pdf_builds_with_sales_profit(self):
        """The real PDF builder renders the Sales & profit section."""
        from shops.services import build_shop_day_report_pdf

        session = self._open_day(self.next)
        pdf = build_shop_day_report_pdf(
            shop=self.shop, session=session, company_name="TESTCO"
        )
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertGreater(len(pdf), 4000)

    def _expense_in_session(self):
        return Expense.objects.create(
            shop=self.shop,
            category=ExpenseCategory.TRANSPORT,
            name="Fuel",
            amount=Decimal("40"),
            amount_paid=Decimal("40"),
            payment_status=ExpensePaymentStatus.PAID,
            created_by=self.next,
        )

    def _expense_time_cell(self, client, session):
        response = client.get(self._report_url(session=session))
        self.assertEqual(response.status_code, 200)
        table = next(
            t
            for t in response.context["page"]["tables"]
            if t["title"] == "Expenses incurred"
        )
        return table["columns"][0], table["rows"][0][0]

    def test_dates_toggle_adds_date_to_row_times(self):
        """The opt-in "Dates" pick renders row times as date · time."""
        session = self._open_day(self.next)
        self._expense_in_session()
        self.next.sidebar_prefs = {"day_report_sec_dates": True}
        self.next.save(update_fields=["sidebar_prefs"])

        client = self._login(self.next)
        column, cell = self._expense_time_cell(client, session)
        self.assertEqual(column, "Date · time")
        self.assertRegex(cell, r"^\d{2} \w{3} · \d{2}:\d{2}$")

    def test_dates_default_off_keeps_time_only(self):
        """No pref stored — rows keep the plain HH:MM time."""
        session = self._open_day(self.next)
        self._expense_in_session()

        client = self._login(self.next)
        column, cell = self._expense_time_cell(client, session)
        self.assertEqual(column, "Time")
        self.assertRegex(cell, r"^\d{2}:\d{2}$")
