from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from employees.models import (
    EmployeeProfile,
    EmployeeRole,
    EmployeeStatus,
    WebPushSubscription,
)
from employees.web_push import notify_employees, vapid_public_key


VAPID_PUBLIC = "BBtestpublickeyxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
VAPID_PRIVATE = "testprivatekeyxxxxxxxxxxxxxxxxxxxxxxx"


class WebPushApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="810099", password="pass-web-push", first_name="Push"
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="810099",
            phone_country_code="+254",
            phone_number="700000099",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.RIDER,
        )

    @override_settings(
        WEB_PUSH_VAPID_PUBLIC_KEY=VAPID_PUBLIC,
        WEB_PUSH_VAPID_PRIVATE_KEY=VAPID_PRIVATE,
    )
    def test_vapid_public_key_endpoint(self):
        response = self.client.get(reverse("employees:web_push_vapid_public_key"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["publicKey"], VAPID_PUBLIC)

    @override_settings(
        WEB_PUSH_VAPID_PUBLIC_KEY=VAPID_PUBLIC,
        WEB_PUSH_VAPID_PRIVATE_KEY=VAPID_PRIVATE,
    )
    def test_subscribe_requires_auth(self):
        response = self.client.post(
            reverse("employees:web_push_subscribe"),
            data='{"endpoint":"https://example.com/push/1","keys":{"p256dh":"abc","auth":"def"}}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 401)

    @override_settings(
        WEB_PUSH_VAPID_PUBLIC_KEY=VAPID_PUBLIC,
        WEB_PUSH_VAPID_PRIVATE_KEY=VAPID_PRIVATE,
    )
    def test_subscribe_saves_for_employee(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("employees:web_push_subscribe"),
            data=(
                '{"endpoint":"https://example.com/push/rider-1",'
                '"keys":{"p256dh":"abc123","auth":"def456"}}'
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        row = WebPushSubscription.objects.get(
            endpoint="https://example.com/push/rider-1"
        )
        self.assertEqual(row.employee_id, self.profile.pk)
        self.assertEqual(row.p256dh, "abc123")

    @override_settings(
        WEB_PUSH_VAPID_PUBLIC_KEY=VAPID_PUBLIC,
        WEB_PUSH_VAPID_PRIVATE_KEY=VAPID_PRIVATE,
    )
    def test_unsubscribe_removes_endpoint(self):
        self.client.force_login(self.user)
        WebPushSubscription.objects.create(
            endpoint="https://example.com/push/drop",
            p256dh="a",
            auth="b",
            employee=self.profile,
        )
        response = self.client.post(
            reverse("employees:web_push_unsubscribe"),
            data='{"endpoint":"https://example.com/push/drop"}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["deleted"], 1)
        self.assertFalse(
            WebPushSubscription.objects.filter(
                endpoint="https://example.com/push/drop"
            ).exists()
        )


class WebPushNotifyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="810088", password="pass")
        self.rider = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="810088",
            phone_country_code="+254",
            phone_number="700000088",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.RIDER,
        )
        WebPushSubscription.objects.create(
            endpoint="https://example.com/push/rider-notify",
            p256dh="p256",
            auth="auth",
            employee=self.rider,
        )

    @override_settings(
        WEB_PUSH_VAPID_PUBLIC_KEY=VAPID_PUBLIC,
        WEB_PUSH_VAPID_PRIVATE_KEY=VAPID_PRIVATE,
    )
    @patch("pywebpush.webpush")
    def test_notify_employees_sends_push(self, mock_webpush):
        mock_webpush.return_value = MagicMock()
        sent = notify_employees(
            [self.rider],
            title="New delivery request",
            body="Push Shop · Gate A",
            url="/rider/",
            tag="delivery-1",
        )
        self.assertEqual(sent, 1)
        self.assertEqual(mock_webpush.call_count, 1)
        kwargs = mock_webpush.call_args.kwargs
        self.assertIn("New delivery request", kwargs["data"])


class RequisitionPushTests(TestCase):
    """Requisition events push the approver roles in scope."""

    def _employee(self, employee_id, role, *, shops=(), extra_roles=""):
        user = User.objects.create_user(
            username=employee_id, password="pass"
        )
        profile = EmployeeProfile.objects.create(
            user=user,
            employee_id=employee_id,
            phone_country_code="+254",
            phone_number="700000000",
            status=EmployeeStatus.ACTIVE,
            role=role,
            extra_roles=extra_roles,
        )
        if shops:
            profile.assigned_shops.set(shops)
        WebPushSubscription.objects.create(
            endpoint=f"https://example.com/push/{employee_id}",
            p256dh="p256",
            auth="auth",
            employee=profile,
        )
        return profile

    def setUp(self):
        from django.contrib.auth.hashers import make_password

        from shops.models import Shop

        admin_user = User.objects.create_user(
            username="810001", password="pass"
        )
        self.admin = EmployeeProfile.objects.create(
            user=admin_user,
            employee_id="810001",
            phone_country_code="+254",
            phone_number="700000001",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SUPER_ADMIN,
        )
        self.shop = Shop.objects.create(
            name="SHOP A",
            location="NAIROBI",
            email="a@test.local",
            phone_number="0700000001",
            login_code="800501",
            password_hash=make_password("pass-a"),
            created_by=self.admin,
        )
        self.shop_b = Shop.objects.create(
            name="SHOP B",
            location="NAKURU",
            email="b@test.local",
            phone_number="0700000002",
            login_code="800502",
            password_hash=make_password("pass-b"),
            created_by=self.admin,
        )
        WebPushSubscription.objects.create(
            endpoint="https://example.com/push/810001",
            p256dh="p256",
            auth="auth",
            employee=self.admin,
        )
        # Approver roles in the requisition's shop scope.
        self.manager = self._employee(
            "810002", EmployeeRole.SHOP_MANAGER, shops=[self.shop]
        )
        self.cashier = self._employee(
            "810003", EmployeeRole.SHOP_CASHIER, shops=[self.shop]
        )
        self.accountant = self._employee(
            "810004", EmployeeRole.COMPANY_ACCOUNTANT
        )
        self.raiser = self._employee(
            "810005", EmployeeRole.SHOP_STORE_MANAGER, shops=[self.shop]
        )
        # In scope by role but the wrong shop — never notified.
        self.other_manager = self._employee(
            "810006", EmployeeRole.SHOP_MANAGER, shops=[self.shop_b]
        )
        # In scope by shop but not an approver role.
        self.plain = self._employee(
            "810007", EmployeeRole.EMPLOYEE, shops=[self.shop]
        )

    def _lines(self):
        from decimal import Decimal

        return [
            {
                "item_id": None,
                "shop_id": self.shop.pk,
                "name": "RICE 2KG",
                "category": "",
                "shop_name": "SHOP A",
                "unit": "PACKETS",
                "on_hand_display": "",
                "qty": Decimal("2"),
                "unit_price": Decimal("100"),
                "total": Decimal("200"),
                "custom": True,
            }
        ]

    def _pushed_endpoints(self, mock_webpush):
        endpoints = set()
        for call in mock_webpush.call_args_list:
            endpoints.add(
                call.kwargs["subscription_info"]["endpoint"]
            )
        return endpoints

    @override_settings(
        WEB_PUSH_VAPID_PUBLIC_KEY=VAPID_PUBLIC,
        WEB_PUSH_VAPID_PRIVATE_KEY=VAPID_PRIVATE,
    )
    @patch("pywebpush.webpush")
    def test_pending_requisition_notifies_approver_roles(
        self, mock_webpush
    ):
        from items.models import ShelfRequisitionStatus
        from items.shelf_requisition import create_requisition

        mock_webpush.return_value = MagicMock()
        req = create_requisition(
            lines=self._lines(),
            shop=self.shop,
            shop_label="SHOP A",
            requested_by=self.raiser,
            requested_by_label="810005 — Raiser",
            status=ShelfRequisitionStatus.PENDING,
        )
        endpoints = self._pushed_endpoints(mock_webpush)
        # Company-wide approvers + this shop's manager and cashier.
        self.assertIn("https://example.com/push/810001", endpoints)  # admin
        self.assertIn("https://example.com/push/810002", endpoints)  # manager
        self.assertIn("https://example.com/push/810003", endpoints)  # cashier
        self.assertIn("https://example.com/push/810004", endpoints)  # accountant
        # Raiser, other-shop manager and plain employee get nothing.
        self.assertNotIn("https://example.com/push/810005", endpoints)
        self.assertNotIn("https://example.com/push/810006", endpoints)
        self.assertNotIn("https://example.com/push/810007", endpoints)
        # Each push links the recipient's own store-management doc page
        # and carries the approval headline.
        for call in mock_webpush.call_args_list:
            import json

            payload = json.loads(call.kwargs["data"])
            self.assertEqual(payload["title"], "Requisition awaiting approval")
            self.assertIn(req.number, payload["body"])
            self.assertIn("page=requisition-doc", payload["url"])
            self.assertIn(f"req={req.pk}", payload["url"])

    @override_settings(
        WEB_PUSH_VAPID_PUBLIC_KEY=VAPID_PUBLIC,
        WEB_PUSH_VAPID_PRIVATE_KEY=VAPID_PRIVATE,
    )
    @patch("pywebpush.webpush")
    def test_submit_notifies_roles_except_the_approver(
        self, mock_webpush
    ):
        from items.models import ShelfRequisitionStatus
        from items.shelf_requisition import (
            create_requisition,
            submit_requisition,
        )

        mock_webpush.return_value = MagicMock()
        req = create_requisition(
            lines=self._lines(),
            shop=self.shop,
            shop_label="SHOP A",
            requested_by=self.raiser,
            requested_by_label="810005 — Raiser",
            status=ShelfRequisitionStatus.PENDING,
        )
        mock_webpush.reset_mock()
        submit_requisition(req, approver=self.admin)
        endpoints = self._pushed_endpoints(mock_webpush)
        # Everyone in scope but the approver who just acted.
        self.assertNotIn("https://example.com/push/810001", endpoints)
        self.assertIn("https://example.com/push/810002", endpoints)
        self.assertIn("https://example.com/push/810003", endpoints)
        self.assertIn("https://example.com/push/810004", endpoints)
        self.assertIn("https://example.com/push/810005", endpoints)
        self.assertNotIn("https://example.com/push/810006", endpoints)
        payload = None
        for call in mock_webpush.call_args_list:
            import json

            payload = json.loads(call.kwargs["data"])
            break
        self.assertIn(req.number, payload["title"])
        self.assertIn("approved by", payload["body"])

    @override_settings(
        WEB_PUSH_VAPID_PUBLIC_KEY=VAPID_PUBLIC,
        WEB_PUSH_VAPID_PRIVATE_KEY=VAPID_PRIVATE,
    )
    @patch("pywebpush.webpush")
    def test_extra_role_approver_is_notified(self, mock_webpush):
        """A cashier holding an extra manager role still gets the push."""
        mock_webpush.return_value = MagicMock()
        self._employee(
            "810008",
            EmployeeRole.SHOP_CASHIER,
            shops=[self.shop],
            extra_roles=EmployeeRole.COMPANY_ACCOUNTANT,
        )
        from items.models import ShelfRequisitionStatus
        from items.shelf_requisition import create_requisition

        create_requisition(
            lines=self._lines(),
            shop=self.shop,
            shop_label="SHOP A",
            requested_by=self.raiser,
            requested_by_label="810005 — Raiser",
            status=ShelfRequisitionStatus.PENDING,
        )
        endpoints = self._pushed_endpoints(mock_webpush)
        self.assertIn("https://example.com/push/810008", endpoints)


class WebPushKeyHelperTests(TestCase):
    def test_vapid_public_key_can_auto_generate(self):
        with override_settings(
            WEB_PUSH_VAPID_PUBLIC_KEY="",
            WEB_PUSH_VAPID_PRIVATE_KEY="",
        ):
            key = vapid_public_key()
            self.assertTrue(key)
            self.assertGreater(len(key), 20)
