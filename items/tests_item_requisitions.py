"""Item-stock requisitions — the item-kind inbox, raise flow and doc page."""

from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase

from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
from shops.models import Shop


class ItemRequisitionSmokeTests(TestCase):
    def setUp(self):
        from items.models import Item

        self.user = User.objects.create_user(
            username="840061", password="x", is_active=True,
            first_name="IT", last_name="STOCK",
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
        self.item = Item.objects.create(
            category="TOOLS",
            name="IT STOCK ITEM",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("20.00"),
            created_by=self.profile,
        )
        self.url = "/it-support/stock-management/"
        self.client.force_login(self.user)

    def test_view_sidebar_shows_item_requisitions_link(self):
        page = self.client.get(self.url, {"mode": "view"})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Item requisitions")
        self.assertContains(page, "mode=requisitions")

    def test_item_requisition_inbox_and_raise(self):
        page = self.client.get(self.url, {"mode": "requisitions"})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Item requisitions")

        resp = self.client.post(
            self.url + "?mode=requisitions",
            data={
                "mode": "requisitions",
                "req_generate": "1",
                "line_item_id": [str(self.item.pk)],
                "line_name": [self.item.name],
                "line_unit": ["PCS"],
                "line_qty": ["4"],
                "line_price": ["15.00"],
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        payload = resp.json()
        self.assertTrue(payload["ok"], payload)
        number = payload["number"]
        self.assertTrue(number.startswith("IREQ"), number)
        doc_url = payload["doc_url"]
        self.assertIn("mode=requisition-doc", doc_url)
        self.assertNotIn("tab=shelf", doc_url)

        from items.models import ShelfRequisition, RequisitionKind

        req = ShelfRequisition.objects.get(number=number)
        self.assertEqual(req.kind, RequisitionKind.ITEM)
        line = req.lines.get()
        self.assertEqual(line.item_id, self.item.pk)
        self.assertIsNone(line.shelf_item_id)

        # The doc renders with the item title.
        doc = self.client.get(doc_url.replace("http://testserver", ""))
        self.assertEqual(doc.status_code, 200)
        self.assertContains(doc, "Item stock requisition")
        self.assertContains(doc, "In stock")

        # The same doc under tab=shelf still renders its own kind — the
        # document's kind wins over the link's tab param.
        wrong = self.client.get(
            self.url + f"?mode=requisition-doc&tab=shelf&req={req.pk}"
        )
        self.assertEqual(wrong.status_code, 200)
        self.assertContains(wrong, "Item stock requisition")

    def test_item_requisition_submit_flow(self):
        from employees.models import EmployeeRole

        approver = User.objects.create_user(
            username="840071", password="x", is_active=True,
            first_name="ACC", last_name="OUNTS",
        )
        EmployeeProfile.objects.create(
            user=approver,
            employee_id="840071",
            phone_country_code="+254",
            phone_number="700000999",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.COMPANY_ACCOUNTANT,
        )
        resp = self.client.post(
            self.url + "?mode=requisitions",
            data={
                "mode": "requisitions",
                "req_submit": "1",
                "req_approver_code": "840071",
                "line_item_id": [str(self.item.pk)],
                "line_name": [self.item.name],
                "line_unit": ["PCS"],
                "line_qty": ["2"],
                "line_price": [""],
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn("mode=requisition-doc", resp["Location"])
        self.assertNotIn("tab=shelf", resp["Location"])
