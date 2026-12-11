from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from employees.models import (
    EmployeeProfile,
    EmployeeRole,
    EmployeeStatus,
)
from items.models import Item, ShopStock, StockTakeScope, StockTakeStatus
from items.stock_take import (
    close_stock_take,
    create_stock_take,
    open_stock_take_hide_sets,
    stock_take_hides_item,
    stock_take_revision_for_shop,
)
from shops.models import Shop


class CloseUnhideReproTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="860011",
            password="x",
            first_name="T",
            last_name="T",
            is_active=True,
        )
        self.profile = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860011",
            phone_country_code="+254",
            phone_number="700000960",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="REPRO SHOP",
            location="NAIROBI",
            email="repro-shop@test.local",
            phone_number="0700000960",
            login_code="860111",
            password_hash="x",
            created_by=self.profile,
        )
        self.item = Item.objects.create(
            category="CABLES",
            name="REPRO CABLE",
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
        )

    def test_close_unhides_pending_shop_items(self):
        self.assertTrue(
            stock_take_hides_item(self.item.pk, shop_id=self.shop.pk)
        )
        close_stock_take(take=self.take, profile=self.profile)
        self.assertFalse(
            stock_take_hides_item(self.item.pk, shop_id=self.shop.pk)
        )

    def test_close_then_second_open_take_keeps_hiding(self):
        other = create_stock_take(
            profile=self.profile,
            scope_mode=StockTakeScope.ITEMS,
            categories=[],
            item_ids=[self.item.pk],
            shop_ids=[self.shop.pk],
            deadline=timezone.now() + timedelta(hours=3),
        )
        close_stock_take(take=self.take, profile=self.profile)
        # Still hidden — a different open take covers the same item.
        self.assertTrue(
            stock_take_hides_item(self.item.pk, shop_id=self.shop.pk)
        )
        close_stock_take(take=other, profile=self.profile)
        self.assertFalse(
            stock_take_hides_item(self.item.pk, shop_id=self.shop.pk)
        )

    def test_floor_catalog_unhides_after_close(self):
        from shops.views import build_shop_catalog_page

        payload = build_shop_catalog_page(self.shop)
        row = next(r for r in payload["items"] if r["id"] == self.item.pk)
        self.assertTrue(row["stock_hidden"])
        close_stock_take(take=self.take, profile=self.profile)
        payload = build_shop_catalog_page(self.shop)
        row = next(r for r in payload["items"] if r["id"] == self.item.pk)
        self.assertFalse(row["stock_hidden"])
        self.assertEqual(self.take.status, StockTakeStatus.CLOSED)

    def test_revision_changes_when_take_closes(self):
        revision = stock_take_revision_for_shop(self.shop)
        self.assertIn(str(self.item.pk), revision)
        close_stock_take(take=self.take, profile=self.profile)
        self.assertEqual(stock_take_revision_for_shop(self.shop), "")

    def test_revision_closes_take_once_deadline_passes(self):
        StockTake = type(self.take)
        StockTake.objects.filter(pk=self.take.pk).update(
            deadline=timezone.now() - timedelta(minutes=1)
        )
        # The poll path sweeps overdue takes itself — no navigation needed.
        self.assertEqual(stock_take_revision_for_shop(self.shop), "")
        self.take.refresh_from_db()
        self.assertEqual(self.take.status, StockTakeStatus.CLOSED)

    def test_status_payload_carries_revision(self):
        from shops.views import _stock_request_status_payload

        payload = _stock_request_status_payload(self.shop)
        self.assertEqual(
            payload["stock_take_revision"],
            stock_take_revision_for_shop(self.shop),
        )
        self.assertTrue(payload["stock_take_revision"])
        close_stock_take(take=self.take, profile=self.profile)
        payload = _stock_request_status_payload(self.shop)
        self.assertEqual(payload["stock_take_revision"], "")
