"""Shelf mode: separate shelf stock registered and adjusted by hand."""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from employees.models import (
    EmployeeModulePermission,
    EmployeeProfile,
    EmployeeRole,
    EmployeeStatus,
)
from items.models import (
    Item,
    ShelfItem,
    ShelfStockMovement,
    ShopStock,
    StoreStock,
)
from shops.models import CompanyPosSettings, Shop, ShopPosSettings
from shops.services import (
    _invalidate_pos_settings_cache,
    get_effective_pos_settings,
    pos_settings_as_dict,
    set_company_pos_setting,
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
class ShelfStockTests(TestCase):
    def setUp(self):
        self.password = "shelf-pass"
        user = User.objects.create_user(
            username="800031", password=self.password, is_active=True
        )
        self.profile = EmployeeProfile.objects.create(
            user=user,
            employee_id="800031",
            phone_country_code="+254",
            phone_number="700000831",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_CASHIER,
        )
        self.shop = Shop.objects.create(
            name="SHELF SHOP",
            location="NAIROBI",
            email="shelf-shop@test.local",
            phone_number="0700000831",
            login_code="800331",
            password_hash=make_password(self.password),
            created_by=self.profile,
        )
        CompanyPosSettings.objects.update_or_create(
            pk=1, defaults={"enable_shelf_mode": False}
        )
        ShopPosSettings.objects.filter(shop=self.shop).delete()
        _invalidate_pos_settings_cache()
        self.addCleanup(_invalidate_pos_settings_cache)
        from shops.services import _invalidate_stock_settings_cache

        _invalidate_stock_settings_cache()
        self.addCleanup(_invalidate_stock_settings_cache)
        self.staff = {"login_code": self.profile.employee_id}
        self.url = reverse(
            "employees:my_shop_shelf_stock", kwargs={"shop_id": self.shop.pk}
        )

    def _login(self):
        client = Client()
        response = client.post(
            reverse("employees:shop_login"),
            {"login_code": self.shop.login_code, "password": self.password},
        )
        self.assertEqual(response.status_code, 302)
        return client

    def test_shelf_mode_defaults_off_and_toggles(self):
        self.assertFalse(pos_settings_as_dict()["enable_shelf_mode"])
        set_company_pos_setting(field="enable_shelf_mode", enabled=True)
        self.assertTrue(get_effective_pos_settings(self.shop).enable_shelf_mode)
        self.assertTrue(pos_settings_as_dict()["enable_shelf_mode"])

    def test_stock_mode_toggles_switch_each_other_off(self):
        from django.core.exceptions import ValidationError

        from shops.services import pos_toggle_enabled, stock_mode_of

        row = set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        self.assertFalse(row.enable_stock_tracking)
        self.assertTrue(row.enable_shelf_mode)
        self.assertEqual(stock_mode_of(row), "stock_mode_shelf")
        self.assertFalse(pos_toggle_enabled(row, "stock_mode_items"))

        row = set_company_pos_setting(field="stock_mode_both", enabled=True)
        self.assertTrue(row.enable_stock_tracking and row.enable_shelf_mode)

        row = set_company_pos_setting(field="stock_mode_items", enabled=True)
        self.assertTrue(row.enable_stock_tracking)
        self.assertFalse(row.enable_shelf_mode)

        with self.assertRaises(ValidationError):
            set_company_pos_setting(field="stock_mode_items", enabled=False)
        row = set_company_pos_setting(field="stock_mode_shelf", enabled=False)
        self.assertEqual(stock_mode_of(row), "stock_mode_items")

    def test_page_redirects_when_shelf_mode_off(self):
        client = self._login()
        response = client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("shelf-stock", response["Location"])

    def test_register_add_remove_and_archive(self):
        set_company_pos_setting(field="enable_shelf_mode", enabled=True)
        client = self._login()
        response = client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Register shelf stock")

        client.post(
            self.url,
            {"action": "register", "name": "Sugar bag", "unit": "bags", "opening_qty": "5", **self.staff},
        )
        shelf = ShelfItem.objects.get(shop=self.shop, name="SUGAR BAG")
        self.assertEqual(shelf.quantity, Decimal("5"))

        client.post(self.url, {"action": "in", "shelf_item_id": shelf.pk, "qty": "3", "price": "7.50", **self.staff})
        client.post(self.url, {"action": "out", "shelf_item_id": shelf.pk, "qty": "2", **self.staff})
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("6"))

        client.post(self.url, {"action": "out", "shelf_item_id": shelf.pk, "qty": "100", **self.staff})
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("6"))
        self.assertEqual(
            list(
                ShelfStockMovement.objects.filter(shelf_item=shelf)
                .order_by("id")
                .values_list("movement_type", flat=True)
            ),
            ["register", "in", "out"],
        )

        response = client.post(
            self.url, {"action": "register", "name": "sugar BAG", **self.staff}, follow=True
        )
        self.assertContains(response, "already on the shelf list")

        client.post(self.url, {"action": "archive", "shelf_item_id": shelf.pk, **self.staff})
        shelf.refresh_from_db()
        self.assertTrue(shelf.is_archived)
        response = client.get(self.url)
        self.assertContains(response, "No shelf stock yet")

    def test_register_stores_uppercase_name_category_and_unit(self):
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        client = self._login()
        client.post(
            self.url,
            {
                "action": "register",
                "name": "sugar bag",
                "category": "groceries",
                "unit": "bags",
                "opening_qty": "5",
                **self.staff,
            },
        )
        shelf = ShelfItem.objects.get(shop=self.shop)
        self.assertEqual(shelf.name, "SUGAR BAG")
        self.assertEqual(shelf.category, "GROCERIES")
        self.assertEqual(shelf.unit, "BAGS")

    def test_register_via_stock_management_post_covers_multiple_shops(self):
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        admin_user = User.objects.create_user(
            username="800991", password="admin-pass", is_active=True
        )
        admin = EmployeeProfile.objects.create(
            user=admin_user,
            employee_id="800991",
            phone_country_code="+254",
            phone_number="700000991",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SUPER_ADMIN,
        )
        other = Shop.objects.create(
            name="SECOND SHELF SHOP",
            location="NAIROBI",
            email="second-shelf@test.local",
            phone_number="0700000955",
            login_code="830955",
            password_hash="x",
            created_by=admin,
        )
        self.client.force_login(admin_user)
        from employees.workspace import stock_management_url

        response = self.client.post(
            stock_management_url(admin.role, "view"),
            {
                "shelf_action": "register",
                "shelf_shop_id": [str(self.shop.pk), str(other.pk)],
                "name": "gunny bags",
                "category": "packaging",
                "unit": "BAGS",
                "opening_qty": "7",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            ShelfItem.objects.filter(
                name="GUNNY BAGS", category="PACKAGING", quantity=Decimal("7")
            ).count(),
            2,
        )

    def test_stock_in_by_name_via_stock_management(self):
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        admin_user = User.objects.create_user(
            username="800992", password="admin-pass", is_active=True
        )
        admin = EmployeeProfile.objects.create(
            user=admin_user,
            employee_id="800992",
            phone_country_code="+254",
            phone_number="700000992",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SUPER_ADMIN,
        )
        # A second shop keeps the single-shop filter from collapsing to
        # "all shops" (which would show no shelf panel).
        Shop.objects.create(
            name="OTHER SHELF SHOP",
            location="NAIROBI",
            email="other-shelf@test.local",
            phone_number="0700000956",
            login_code="830956",
            password_hash="x",
            created_by=admin,
        )
        self.client.force_login(admin_user)
        from employees.workspace import stock_management_url

        url = (
            f"{stock_management_url(admin.role, 'in', shop_id=self.shop.pk)}"
            "&tab=shelf"
        )
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'data-modal-open="shelf-stock"')

        response = self.client.post(
            url,
            {
                "shelf_action": "in_new",
                "shelf_shop_id": str(self.shop.pk),
                "shelf_new_name": "maize flour 2kg",
                "shelf_new_unit": "PACKETS",
                "shelf_new_qty": "4",
                "shelf_new_price": "120.50",
                "shelf_new_note": "first batch",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("tab=shelf", response["Location"])
        shelf = ShelfItem.objects.get(shop=self.shop)
        self.assertEqual(shelf.name, "MAIZE FLOUR 2KG")
        self.assertEqual(shelf.unit, "PACKETS")
        self.assertEqual(shelf.quantity, Decimal("4"))
        self.assertEqual(
            list(
                ShelfStockMovement.objects.filter(shelf_item=shelf)
                .order_by("id")
                .values_list("movement_type", flat=True)
            ),
            ["register", "in"],
        )
        last = ShelfStockMovement.objects.filter(shelf_item=shelf).latest("id")
        self.assertEqual(last.buying_price, Decimal("120.50"))
        self.assertEqual(last.note, "first batch")

        # Buying price is compulsory on shelf stock-in by default — a post
        # without it is rejected and moves nothing.
        self.client.post(
            url,
            {
                "shelf_action": "in_new",
                "shelf_shop_id": str(self.shop.pk),
                "shelf_new_name": "MAIZE FLOUR 2KG",
                "shelf_new_qty": "2",
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("4"))

        # An existing name stocks into the same item — no duplicate row.
        response = self.client.post(
            url,
            {
                "shelf_action": "in_new",
                "shelf_shop_id": str(self.shop.pk),
                "shelf_new_name": "MAIZE FLOUR 2KG",
                "shelf_new_qty": "2",
                "shelf_new_price": "115",
            },
        )
        self.assertEqual(response.status_code, 302)
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("6"))
        self.assertEqual(ShelfItem.objects.filter(shop=self.shop).count(), 1)

        # Missing name / quantity are rejected without creating anything.
        self.client.post(
            url,
            {
                "shelf_action": "in_new",
                "shelf_shop_id": str(self.shop.pk),
                "shelf_new_qty": "2",
                "shelf_new_price": "50",
            },
        )
        self.client.post(
            url,
            {
                "shelf_action": "in_new",
                "shelf_shop_id": str(self.shop.pk),
                "shelf_new_name": "rice 1kg",
                "shelf_new_price": "50",
            },
        )
        self.assertEqual(
            ShelfItem.objects.filter(shop=self.shop).count(), 1
        )

    def test_shelf_tab_single_shop_still_shows_panel(self):
        """One shelf-mode shop: shop_id collapses to all-shops scope, but the
        shelf panel must still render on the stock-in tab."""
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        ShelfItem.objects.create(
            shop=self.shop, name="MAIZE FLOUR 2KG", unit="PACKETS",
            quantity=Decimal("5"), created_by=self.profile,
        )
        admin_user = User.objects.create_user(
            username="800993", password="admin-pass", is_active=True
        )
        admin = EmployeeProfile.objects.create(
            user=admin_user,
            employee_id="800993",
            phone_country_code="+254",
            phone_number="700000993",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SUPER_ADMIN,
        )
        self.client.force_login(admin_user)
        from employees.workspace import stock_management_url

        url = (
            f"{stock_management_url(admin.role, 'in', shop_id=self.shop.pk)}"
            "&tab=shelf"
        )
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'data-modal-open="shelf-stock"')
        self.assertNotContains(page, "data-search-gated")
        self.assertNotContains(page, "data-item-search-idle")
        self.assertNotContains(page, "Pick a shelf-mode shop above")

        # Rows follow the item stock-in editable matrix: one row per item,
        # one editable cell per shelf shop column, with the floating submit
        # card collecting the lines — no per-row Add/Remove buttons.
        self.assertContains(page, "data-item-category-group")
        self.assertContains(page, "stock-matrix--editable")
        self.assertContains(page, "data-shelf-cell")
        self.assertContains(page, "stock-list-input")
        self.assertContains(page, "data-shelf-float-submit")
        self.assertContains(page, "data-shelf-float-lines")
        self.assertNotContains(page, 'value="in:')
        self.assertNotContains(page, 'value="out:')

        # The stock-out tab lists items the same way; the current-stock
        # view still lists every shelf item.
        out_page = self.client.get(
            f"{stock_management_url(admin.role, 'out', shop_id=self.shop.pk)}"
            "&tab=shelf"
        )
        self.assertContains(out_page, "data-shelf-cell")
        self.assertContains(out_page, "data-shelf-balance")
        self.assertContains(out_page, 'value="out_bulk"')
        view_page = self.client.get(
            f"{stock_management_url(admin.role, 'view', shop_id=self.shop.pk)}"
            "&tab=shelf"
        )
        self.assertContains(view_page, "MAIZE FLOUR 2KG")

    def test_stock_out_by_name_via_stock_management(self):
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        ShelfItem.objects.create(
            shop=self.shop, name="MAIZE FLOUR 2KG", unit="PACKETS",
            quantity=Decimal("5"), created_by=self.profile,
        )
        admin_user = User.objects.create_user(
            username="800994", password="admin-pass", is_active=True
        )
        admin = EmployeeProfile.objects.create(
            user=admin_user,
            employee_id="800994",
            phone_country_code="+254",
            phone_number="700000994",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SUPER_ADMIN,
        )
        self.client.force_login(admin_user)
        from employees.workspace import stock_management_url

        url = (
            f"{stock_management_url(admin.role, 'out', shop_id=self.shop.pk)}"
            "&tab=shelf"
        )
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'data-modal-open="shelf-stock"')

        shelf = ShelfItem.objects.get(shop=self.shop)
        response = self.client.post(
            url,
            {
                "shelf_action": "out_new",
                "shelf_shop_id": str(self.shop.pk),
                "shelf_new_name": "maize flour 2kg",
                "shelf_new_qty": "2",
                "shelf_new_note": "damaged",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("tab=shelf", response["Location"])
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("3"))
        move = ShelfStockMovement.objects.filter(shelf_item=shelf).latest("id")
        self.assertEqual(move.movement_type, "out")
        self.assertEqual(move.note, "damaged")

        # Over-removing and unknown names are rejected without moving stock.
        self.client.post(
            url,
            {
                "shelf_action": "out_new",
                "shelf_shop_id": str(self.shop.pk),
                "shelf_new_name": "MAIZE FLOUR 2KG",
                "shelf_new_qty": "99",
            },
        )
        self.client.post(
            url,
            {
                "shelf_action": "out_new",
                "shelf_shop_id": str(self.shop.pk),
                "shelf_new_name": "rice 1kg",
                "shelf_new_qty": "1",
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("3"))

    def test_bulk_stock_in_via_stock_management(self):
        """The Stock in entered button posts every filled row (and the
        quick-add strip) as one in_bulk action."""
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        item_a = ShelfItem.objects.create(
            shop=self.shop, name="MAIZE FLOUR 2KG", unit="PACKETS",
            quantity=Decimal("5"), created_by=self.profile,
        )
        item_b = ShelfItem.objects.create(
            shop=self.shop, name="RICE 1KG", unit="PACKETS",
            quantity=Decimal("3"), created_by=self.profile,
        )
        admin_user = User.objects.create_user(
            username="800996", password="admin-pass", is_active=True
        )
        admin = EmployeeProfile.objects.create(
            user=admin_user,
            employee_id="800996",
            phone_country_code="+254",
            phone_number="700000996",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SUPER_ADMIN,
        )
        self.client.force_login(admin_user)
        from employees.workspace import stock_management_url

        url = (
            f"{stock_management_url(admin.role, 'in', shop_id=self.shop.pk)}"
            "&tab=shelf"
        )
        page = self.client.get(url)
        self.assertContains(page, 'value="in_bulk"')

        response = self.client.post(
            url,
            {
                "shelf_action": "in_bulk",
                "shelf_shop_id": str(self.shop.pk),
                f"shelf_qty_{item_a.pk}": "4",
                f"shelf_price_{item_a.pk}": "120",
                f"shelf_qty_{item_b.pk}": "2",
                f"shelf_price_{item_b.pk}": "80",
                "shelf_new_name": "sugar 500g",
                "shelf_new_unit": "PACKETS",
                "shelf_new_qty": "6",
                "shelf_new_price": "95",
            },
        )
        self.assertEqual(response.status_code, 302)
        item_a.refresh_from_db()
        item_b.refresh_from_db()
        self.assertEqual(item_a.quantity, Decimal("9"))
        self.assertEqual(item_b.quantity, Decimal("5"))
        new_item = ShelfItem.objects.get(shop=self.shop, name="SUGAR 500G")
        self.assertEqual(new_item.quantity, Decimal("6"))

        # A bad line fails on its own — the good lines still post.
        response = self.client.post(
            url,
            {
                "shelf_action": "in_bulk",
                "shelf_shop_id": str(self.shop.pk),
                f"shelf_qty_{item_a.pk}": "abc",
                f"shelf_price_{item_a.pk}": "120",
                f"shelf_qty_{item_b.pk}": "1",
                f"shelf_price_{item_b.pk}": "80",
            },
        )
        self.assertEqual(response.status_code, 302)
        item_a.refresh_from_db()
        item_b.refresh_from_db()
        self.assertEqual(item_a.quantity, Decimal("9"))
        self.assertEqual(item_b.quantity, Decimal("6"))

        # Nothing filled in is rejected without moving anything.
        self.client.post(
            url,
            {
                "shelf_action": "in_bulk",
                "shelf_shop_id": str(self.shop.pk),
            },
        )
        item_b.refresh_from_db()
        self.assertEqual(item_b.quantity, Decimal("6"))

    def test_bulk_stock_out_via_stock_management(self):
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        item_a = ShelfItem.objects.create(
            shop=self.shop, name="MAIZE FLOUR 2KG", unit="PACKETS",
            quantity=Decimal("5"), created_by=self.profile,
        )
        item_b = ShelfItem.objects.create(
            shop=self.shop, name="RICE 1KG", unit="PACKETS",
            quantity=Decimal("3"), created_by=self.profile,
        )
        admin_user = User.objects.create_user(
            username="800997", password="admin-pass", is_active=True
        )
        admin = EmployeeProfile.objects.create(
            user=admin_user,
            employee_id="800997",
            phone_country_code="+254",
            phone_number="700000997",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SUPER_ADMIN,
        )
        self.client.force_login(admin_user)
        from employees.workspace import stock_management_url

        url = (
            f"{stock_management_url(admin.role, 'out', shop_id=self.shop.pk)}"
            "&tab=shelf"
        )
        page = self.client.get(url)
        self.assertContains(page, 'value="out_bulk"')

        response = self.client.post(
            url,
            {
                "shelf_action": "out_bulk",
                "shelf_shop_id": str(self.shop.pk),
                f"shelf_qty_{item_a.pk}": "2",
                f"shelf_qty_{item_b.pk}": "9",
            },
        )
        self.assertEqual(response.status_code, 302)
        item_a.refresh_from_db()
        item_b.refresh_from_db()
        # item_b over-removes — its line errors, item_a still applies.
        self.assertEqual(item_a.quantity, Decimal("3"))
        self.assertEqual(item_b.quantity, Decimal("3"))

    def test_shelf_tab_all_shops_lists_and_posts_across_shops(self):
        """With All shops selected, the shelf in tab lists every shelf-mode
        shop's items — each row carries its own shop and bulk posts apply
        per line."""
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        admin_user = User.objects.create_user(
            username="800998", password="admin-pass", is_active=True
        )
        admin = EmployeeProfile.objects.create(
            user=admin_user,
            employee_id="800998",
            phone_country_code="+254",
            phone_number="700000998",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SUPER_ADMIN,
        )
        other = Shop.objects.create(
            name="SECOND SHELF SHOP",
            location="NAIROBI",
            email="second-shelf2@test.local",
            phone_number="0700000958",
            login_code="830958",
            password_hash="x",
            created_by=admin,
        )
        item_a = ShelfItem.objects.create(
            shop=self.shop, name="SALT 1KG", unit="PACKETS",
            quantity=Decimal("5"), created_by=self.profile,
        )
        item_b = ShelfItem.objects.create(
            shop=other, name="SUGAR 2KG", unit="PACKETS",
            quantity=Decimal("4"), created_by=self.profile,
        )
        self.client.force_login(admin_user)
        from employees.workspace import stock_management_url

        url = f"{stock_management_url(admin.role, 'in')}&tab=shelf"
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        # No shop pick needed — every shelf-mode shop's items are listed.
        self.assertContains(page, "SALT 1KG")
        self.assertContains(page, "SUGAR 2KG")
        self.assertContains(page, 'data-modal-open="shelf-stock"')
        self.assertContains(page, "data-shelf-float-submit")
        self.assertNotContains(page, "Pick a shelf-mode shop above")

        # One bulk post stocks into rows from different shops, and a posted
        # strip line still carries its own shop pick.
        response = self.client.post(
            url,
            {
                "shelf_action": "in_bulk",
                f"shelf_qty_{item_a.pk}": "2",
                f"shelf_price_{item_a.pk}": "40",
                f"shelf_qty_{item_b.pk}": "3",
                f"shelf_price_{item_b.pk}": "80",
                "shelf_new_shop_id": str(other.pk),
                "shelf_new_name": "honey 500g",
                "shelf_new_qty": "1",
                "shelf_new_price": "150",
            },
        )
        self.assertEqual(response.status_code, 302)
        item_a.refresh_from_db()
        item_b.refresh_from_db()
        self.assertEqual(item_a.quantity, Decimal("7"))
        self.assertEqual(item_b.quantity, Decimal("7"))
        self.assertTrue(
            ShelfItem.objects.filter(shop=other, name="HONEY 500G").exists()
        )

    def test_shelf_view_tab_manage_buttons_edit_and_suspend(self):
        """The Shelf stock view tab carries per-row Edit / Suspend buttons
        instead of requisition pick boxes; a row merged across shops acts on
        every listed item."""
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        admin_user = User.objects.create_user(
            username="800999", password="admin-pass", is_active=True
        )
        admin = EmployeeProfile.objects.create(
            user=admin_user,
            employee_id="800999",
            phone_country_code="+254",
            phone_number="700000999",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SUPER_ADMIN,
        )
        other = Shop.objects.create(
            name="SECOND SHELF SHOP",
            location="NAIROBI",
            email="second-shelf3@test.local",
            phone_number="0700000959",
            login_code="830959",
            password_hash="x",
            created_by=admin,
        )
        item_a = ShelfItem.objects.create(
            shop=self.shop, name="SALT 1KG", unit="PACKETS",
            quantity=Decimal("5"), created_by=self.profile,
        )
        item_b = ShelfItem.objects.create(
            shop=other, name="SALT 1KG", unit="PACKETS",
            quantity=Decimal("4"), created_by=self.profile,
        )
        self.client.force_login(admin_user)
        from employees.workspace import stock_management_url

        url = f"{stock_management_url(admin.role, 'view')}&tab=shelf"
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "SALT 1KG")
        self.assertContains(page, 'data-shelf-edit')
        self.assertContains(page, 'data-modal="shelf-edit"')
        self.assertContains(
            page, f'value="suspend:{item_a.pk},{item_b.pk}"'
        )
        self.assertNotContains(page, "data-req-pick")

        # Suspending the merged row suspends the item in both shops and it
        # drops off the list.
        response = self.client.post(
            url, {"shelf_action": f"suspend:{item_a.pk},{item_b.pk}"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("tab=shelf", response["Location"])
        item_a.refresh_from_db()
        item_b.refresh_from_db()
        self.assertTrue(item_a.is_suspended)
        self.assertTrue(item_b.is_suspended)
        page = self.client.get(url)
        # The merged row is gone — suspended items drop off the list.
        self.assertNotContains(page, f'value="suspend:{item_a.pk}')

        # Editing posts through the same colon action and renames the row.
        response = self.client.post(
            url,
            {
                "shelf_action": f"edit:{item_a.pk},{item_b.pk}",
                "name": "salt 500g",
                "category": "groceries",
                "unit": "pcs",
                "low_stock_threshold": "3",
            },
        )
        self.assertEqual(response.status_code, 302)
        item_a.refresh_from_db()
        item_b.refresh_from_db()
        self.assertEqual(item_a.name, "SALT 500G")
        self.assertEqual(item_a.category, "GROCERIES")
        self.assertEqual(item_a.unit, "PCS")
        self.assertEqual(item_a.low_stock_threshold, Decimal("3"))
        self.assertEqual(item_b.name, "SALT 500G")
        # Suspended items are still edited — and quantities never move.
        self.assertEqual(item_a.quantity, Decimal("5"))
        self.assertEqual(item_b.quantity, Decimal("4"))

    def test_shelf_view_tab_manage_scopes_to_session_shop(self):
        """A shop store manager with several branches only edits/suspends the
        branch their session is in — the merged row's other shops stay put."""
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        mgr_user = User.objects.create_user(
            username="801002", password="mgr-pass", is_active=True
        )
        mgr = EmployeeProfile.objects.create(
            user=mgr_user,
            employee_id="801002",
            phone_country_code="+254",
            phone_number="700001002",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_STORE_MANAGER,
        )
        other = Shop.objects.create(
            name="SECOND SHELF SHOP",
            location="NAIROBI",
            email="second-shelf4@test.local",
            phone_number="0700000960",
            login_code="830960",
            password_hash="x",
            created_by=mgr,
        )
        mgr.assigned_shops.set([self.shop, other])
        item_a = ShelfItem.objects.create(
            shop=self.shop, name="SALT 1KG", unit="PACKETS",
            quantity=Decimal("5"), created_by=self.profile,
        )
        item_b = ShelfItem.objects.create(
            shop=other, name="SALT 1KG", unit="PACKETS",
            quantity=Decimal("4"), created_by=self.profile,
        )
        self.client.force_login(mgr_user)
        from employees.workspace import stock_management_url

        url = f"{stock_management_url(mgr.role, 'view')}&tab=shelf"
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        # No branch in session — the merged row still posts every shop's id.
        self.assertContains(
            page, f'value="suspend:{item_a.pk},{item_b.pk}"'
        )

        # Signing into the shop's floor session makes that the branch in
        # session — the row's manage buttons now post only its copy.
        session = self.client.session
        session["active_shop_id"] = str(self.shop.pk)
        session.save()
        page = self.client.get(url)
        self.assertContains(page, f'value="suspend:{item_a.pk}"')
        self.assertNotContains(
            page, f'value="suspend:{item_a.pk},{item_b.pk}"'
        )

        # Suspending the merged row only suspends the session branch's copy.
        response = self.client.post(
            url, {"shelf_action": f"suspend:{item_a.pk},{item_b.pk}"}
        )
        self.assertEqual(response.status_code, 302)
        item_a.refresh_from_db()
        item_b.refresh_from_db()
        self.assertTrue(item_a.is_suspended)
        self.assertFalse(item_b.is_suspended)

        # Editing also writes only the session branch.
        response = self.client.post(
            url,
            {
                "shelf_action": f"edit:{item_a.pk},{item_b.pk}",
                "name": "salt 500g",
                "category": "groceries",
                "unit": "pcs",
                "low_stock_threshold": "3",
            },
        )
        self.assertEqual(response.status_code, 302)
        item_a.refresh_from_db()
        item_b.refresh_from_db()
        self.assertEqual(item_a.name, "SALT 500G")
        self.assertEqual(item_a.unit, "PCS")
        self.assertEqual(item_b.name, "SALT 1KG")
        self.assertEqual(item_b.unit, "PACKETS")

    def test_recent_changes_page_edit_full_transaction(self):
        """The dedicated Recent shelf changes page lists rows and its edit
        posts can correct qty plus the transaction meta — the qty delta
        still shifts that row's and every later row's balance and the
        item's on-shelf qty."""
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        admin_user = User.objects.create_user(
            username="801003", password="admin-pass", is_active=True
        )
        admin = EmployeeProfile.objects.create(
            user=admin_user,
            employee_id="801003",
            phone_country_code="+254",
            phone_number="700001003",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SUPER_ADMIN,
        )
        # A second shop keeps the shop filter from collapsing to all-shops.
        Shop.objects.create(
            name="SECOND SHELF SHOP",
            location="NAIROBI",
            email="second-shelf5@test.local",
            phone_number="0700000961",
            login_code="830961",
            password_hash="x",
            created_by=admin,
        )
        item = ShelfItem.objects.create(
            shop=self.shop, name="SALT 1KG", unit="PACKETS",
            quantity=Decimal("5"), created_by=self.profile,
        )
        from items.shelf_stock_services import record_shelf_movement

        first = record_shelf_movement(
            shop=self.shop,
            shelf_item_id=item.pk,
            mode="in",
            qty="3",
            buying_price=Decimal("40"),
            actor=self.profile,
        )
        last = record_shelf_movement(
            shop=self.shop,
            shelf_item_id=item.pk,
            mode="in",
            qty="2",
            buying_price=Decimal("45"),
            actor=self.profile,
        )
        item.refresh_from_db()
        self.assertEqual(item.quantity, Decimal("10"))
        self.assertEqual(first.balance_after, Decimal("8"))
        self.assertEqual(last.balance_after, Decimal("10"))

        self.client.force_login(admin_user)
        from employees.workspace import stock_management_url

        url = (
            stock_management_url(
                admin.role,
                "shelf-changes",
                shop_id=self.shop.pk,
                report_params={"range": "day"},
            )
            + "&tab=shelf"
        )
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Recent shelf changes")
        self.assertContains(page, "data-shelf-move-edit")
        self.assertContains(page, 'data-modal="shelf-move-edit"')

        # Editing the first stock-in rewrites qty, price and the IN meta;
        # the delta still cascades through later balances and shelf qty.
        response = self.client.post(
            url,
            {
                "shelf_action": f"edit_movement:{first.pk}",
                "qty": "5",
                "price": "38.50",
                "supplier_name": "karibu supply",
                "supplier_phone": "0712000111",
                "payment_status": "partial",
                "amount_paid": "50",
                "reason": "waste",
                "refund": "yes",
                "refund_amount": "99",
                "note": "corrected invoice",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("mode=shelf-changes", response["Location"])
        self.assertIn("tab=shelf", response["Location"])
        first.refresh_from_db()
        last.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(first.quantity, Decimal("5"))
        self.assertEqual(first.balance_after, Decimal("10"))
        self.assertEqual(first.buying_price, Decimal("38.50"))
        self.assertEqual(first.supplier_name, "KARIBU SUPPLY")
        self.assertEqual(first.supplier_phone, "0712000111")
        self.assertEqual(first.payment_status, "partial")
        self.assertEqual(first.amount_paid, Decimal("50"))
        self.assertEqual(first.reason, "")
        self.assertEqual(first.refund, "")
        self.assertIsNone(first.refund_amount)
        self.assertEqual(first.note, "corrected invoice")
        self.assertEqual(last.balance_after, Decimal("12"))
        self.assertEqual(item.quantity, Decimal("12"))

        # Stock out 4, then try to rewrite the row past the shelf — refused.
        out_move = record_shelf_movement(
            shop=self.shop,
            shelf_item_id=item.pk,
            mode="out",
            qty="4",
            reason="waste",
            actor=self.profile,
        )
        item.refresh_from_db()
        self.assertEqual(item.quantity, Decimal("8"))
        response = self.client.post(
            url,
            {"shelf_action": f"edit_movement:{out_move.pk}", "qty": "20"},
            follow=True,
        )
        self.assertContains(response, "below 0")
        out_move.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(out_move.quantity, Decimal("4"))
        self.assertEqual(item.quantity, Decimal("8"))

        # A valid out-row edit applies: OUT meta changes, while a posted
        # price is ignored because buying price only lives on stock-ins.
        response = self.client.post(
            url,
            {
                "shelf_action": f"edit_movement:{out_move.pk}",
                "qty": "3",
                "price": "99",
                "supplier_name": "SHOULD BE CLEARED",
                "supplier_phone": "999",
                "payment_status": "paid",
                "amount_paid": "999",
                "reason": "return",
                "refund": "yes",
                "refund_amount": "12.50",
                "note": "returned to supplier",
            },
        )
        self.assertEqual(response.status_code, 302)
        out_move.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(out_move.quantity, Decimal("3"))
        self.assertIsNone(out_move.buying_price)
        self.assertEqual(out_move.reason, "return")
        self.assertEqual(out_move.refund, "yes")
        self.assertEqual(out_move.refund_amount, Decimal("12.50"))
        self.assertEqual(out_move.note, "returned to supplier")
        self.assertEqual(out_move.supplier_name, "")
        self.assertEqual(out_move.supplier_phone, "")
        self.assertEqual(out_move.payment_status, "")
        self.assertEqual(out_move.amount_paid, Decimal("0"))
        self.assertEqual(item.quantity, Decimal("9"))

    def test_shelf_movement_edit_locks_portion_trade_out(self):
        """A trade out that stocked portions into the store can't have its
        qty rewritten — the store legs it spawned can't be re-derived."""
        from django.core.exceptions import ValidationError

        from items.shelf_stock_services import (
            record_shelf_movement,
            register_shelf_item,
            update_shelf_movement,
        )

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        item = Item.objects.create(
            name="CABBAGE PORTION",
            category="GROCERIES",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("15"),
        )
        shelf = register_shelf_item(
            shop=self.shop,
            actor=self.profile,
            name="Cabbages",
            unit="PCS",
            opening_qty="10",
            portion_item_ids=[str(item.pk)],
            portion_qtys=["50"],
        )
        move = record_shelf_movement(
            shop=self.shop,
            shelf_item_id=shelf.pk,
            mode="out",
            qty="2",
            reason="trade_out",
            actor=self.profile,
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("8"))
        with self.assertRaises(ValidationError):
            update_shelf_movement(movement=move, qty="3")
        move.refresh_from_db()
        shelf.refresh_from_db()
        self.assertEqual(move.quantity, Decimal("2"))
        self.assertEqual(shelf.quantity, Decimal("8"))
        # A same-qty post still passes — only the qty is locked.
        update_shelf_movement(movement=move, qty="2")

    def test_portal_changes_require_permitted_staff_id(self):
        set_company_pos_setting(field="enable_shelf_mode", enabled=True)
        client = self._login()
        client.post(self.url, {"action": "register", "name": "No code"})
        client.post(
            self.url, {"action": "register", "name": "Bad code", "login_code": "999999"}
        )
        EmployeeModulePermission.objects.create(
            employee=self.profile,
            module_slug="my-shop",
            submodule_slug="shelf_stock",
            allowed=False,
        )
        client.post(self.url, {"action": "register", "name": "Denied", **self.staff})
        self.assertFalse(ShelfItem.objects.filter(shop=self.shop).exists())

        EmployeeModulePermission.objects.filter(employee=self.profile).update(allowed=True)
        client.post(self.url, {"action": "register", "name": "Allowed", **self.staff})
        shelf = ShelfItem.objects.get(shop=self.shop)
        self.assertEqual(shelf.name, "ALLOWED")
        self.assertEqual(shelf.created_by, self.profile)

    def test_shelf_items_do_not_touch_item_stock(self):
        set_company_pos_setting(field="enable_shelf_mode", enabled=True)
        item = Item.objects.create(
            category="GEN",
            name="Sugar bag",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("20"),
            created_by=self.profile,
        )
        ShopStock.objects.create(shop=self.shop, item=item, quantity=Decimal("4"))
        client = self._login()
        client.post(self.url, {"action": "register", "name": "Sugar bag", "opening_qty": "9", **self.staff})
        client.post(
            self.url,
            {
                "action": "in",
                "shelf_item_id": ShelfItem.objects.get(shop=self.shop).pk,
                "qty": "1",
                "price": "4.00",
                **self.staff,
            },
        )
        self.assertEqual(
            ShopStock.objects.get(shop=self.shop, item=item).quantity, Decimal("4")
        )

    def test_shop_override_cannot_change_stock_mode(self):
        from django.core.exceptions import ValidationError

        from shops.services import set_shop_pos_setting

        ShopPosSettings.objects.update_or_create(
            shop=self.shop,
            defaults={
                "override_pos": True,
                "enable_shelf_mode": True,
                "enable_open_close": False,
            },
        )
        _invalidate_pos_settings_cache()
        self.assertFalse(get_effective_pos_settings(self.shop).enable_shelf_mode)
        client = self._login()
        workspace = client.get(
            reverse("employees:my_shop_workspace", kwargs={"shop_id": self.shop.pk})
        )
        self.assertNotContains(workspace, self.url)
        self.assertNotEqual(client.get(self.url).status_code, 200)
        for field in ("stock_mode_shelf", "enable_shelf_mode", "enable_stock_tracking"):
            with self.assertRaises(ValidationError):
                set_shop_pos_setting(shop=self.shop, field=field, enabled=True)

    def test_floor_catalog_matches_stock_mode(self):
        catalog_url = reverse(
            "employees:my_shop_catalog", kwargs={"shop_id": self.shop.pk}
        )
        Item.objects.create(
            category="GEN",
            name="Rice 5kg",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("20"),
            created_by=self.profile,
        )
        client = self._login()

        # Items mode (default): catalog lists items, no shelf rows.
        payload = client.get(catalog_url).json()
        self.assertTrue(payload["ok"])
        self.assertEqual([row["name"] for row in payload["items"]], ["Rice 5kg"])

        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        client.post(
            self.url,
            {
                "action": "register",
                "name": "Sugar bag",
                "opening_qty": "5",
                **self.staff,
            },
        )

        # Shelf mode: catalog items still sell on the floor — only the
        # registered shelf item is excluded (it is never sold).
        payload = client.get(catalog_url).json()
        self.assertEqual(
            [row["name"] for row in payload["items"]], ["Rice 5kg"]
        )
        self.assertEqual(payload["total"], 1)

        # Both mode: only the sellable catalog items show on the floor.
        set_company_pos_setting(field="stock_mode_both", enabled=True)
        payload = client.get(catalog_url).json()
        self.assertEqual([row["name"] for row in payload["items"]], ["Rice 5kg"])
        self.assertEqual(payload["total"], 1)

        # Search hits catalog items only — shelf items are never returned.
        payload = client.get(catalog_url, {"q": "sugar"}).json()
        self.assertEqual(payload["items"], [])
        payload = client.get(catalog_url, {"q": "rice"}).json()
        self.assertEqual([row["name"] for row in payload["items"]], ["Rice 5kg"])


@override_settings(ALLOWED_HOSTS=["testserver", "localhost"])
class ShelfRequestFlowTests(TestCase):
    """The stock-management Shelf transfer page (mode=request&tab=shelf)
    picks a flow per post: transfer to the To shop, or a one-way trade
    out / trade in with a person."""

    def setUp(self):
        user = User.objects.create_user(
            username="800998", password="admin-pass", is_active=True
        )
        self.admin = EmployeeProfile.objects.create(
            user=user,
            employee_id="800998",
            phone_country_code="+254",
            phone_number="700000998",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SUPER_ADMIN,
        )
        self.client.force_login(user)
        self.shop = Shop.objects.create(
            name="SHELF SHOP A",
            location="NAIROBI",
            email="shelf-a@test.local",
            phone_number="0700000001",
            login_code="800341",
            password_hash=make_password("pass-a"),
            created_by=self.admin,
        )
        self.shop_b = Shop.objects.create(
            name="SHELF SHOP B",
            location="NAKURU",
            email="shelf-b@test.local",
            phone_number="0700000002",
            login_code="800342",
            password_hash=make_password("pass-b"),
            created_by=self.admin,
        )
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        _invalidate_pos_settings_cache()
        self.addCleanup(_invalidate_pos_settings_cache)
        from shops.services import _invalidate_stock_settings_cache

        _invalidate_stock_settings_cache()
        self.addCleanup(_invalidate_stock_settings_cache)
        self.item = ShelfItem.objects.create(
            shop=self.shop,
            name="MAIZE FLOUR 2KG",
            unit="PACKETS",
            quantity=Decimal("5"),
            created_by=self.admin,
        )
        from employees.workspace import stock_management_url

        self.url = (
            f"{stock_management_url(self.admin.role, 'request', shop_id=self.shop.pk)}"
            "&tab=shelf"
        )

    def _post(self, **extra):
        data = {
            "shelf_action": "request_bulk",
            "shop_id": str(self.shop.pk),
        }
        data.update(extra)
        return self.client.post(self.url, data)

    def test_request_page_offers_the_flow_picker(self):
        page = self.client.get(self.url)
        self.assertContains(page, 'value="request_bulk"')
        self.assertContains(page, 'name="shelf_flow" value="transfer"')
        self.assertContains(page, 'name="shelf_flow" value="trade_out"')
        self.assertContains(page, 'name="shelf_flow" value="trade_in"')
        self.assertContains(page, f'name="shelf_qty_{self.item.pk}"')
        # The To shop picker offers other shelf shops, not the sender.
        self.assertContains(page, "SHELF SHOP B")

    def test_transfer_sends_qty_to_the_to_shop(self):
        response = self._post(
            shelf_flow="transfer",
            requested_from_shop_id=str(self.shop_b.pk),
            **{f"shelf_qty_{self.item.pk}": "2", "note": "top up"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("print=shelf:", response["Location"])
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("3"))
        target = ShelfItem.objects.get(shop=self.shop_b, name="MAIZE FLOUR 2KG")
        self.assertEqual(target.quantity, Decimal("2"))
        out_leg = ShelfStockMovement.objects.get(
            shelf_item=self.item, movement_type="out"
        )
        self.assertEqual(out_leg.reason, "transfer")

    def test_trade_out_removes_qty_and_keeps_the_person(self):
        response = self._post(
            shelf_flow="trade_out",
            person_name="Jane Trader",
            person_phone="0722000000",
            **{f"shelf_qty_{self.item.pk}": "2"},
        )
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("3"))
        movement = ShelfStockMovement.objects.get(
            shelf_item=self.item, movement_type="out"
        )
        self.assertEqual(movement.reason, "trade_out")
        self.assertEqual(movement.supplier_name, "JANE TRADER")
        self.assertEqual(movement.supplier_phone, "0722000000")

    def test_trade_in_adds_qty_with_a_unit_value(self):
        response = self._post(
            shelf_flow="trade_in",
            person_name="Jane Trader",
            person_phone="0722000000",
            **{
                f"shelf_qty_{self.item.pk}": "3",
                f"shelf_price_{self.item.pk}": "150",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("8"))
        movement = ShelfStockMovement.objects.get(
            shelf_item=self.item, movement_type="in"
        )
        self.assertEqual(movement.reason, "trade_in")
        self.assertEqual(movement.buying_price, Decimal("150.00"))
        self.assertEqual(movement.supplier_name, "JANE TRADER")

    def test_transfer_needs_a_shelf_to_shop(self):
        # No To shop picked — nothing moves.
        response = self._post(
            shelf_flow="transfer",
            **{f"shelf_qty_{self.item.pk}": "2"},
        )
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("5"))
        self.assertFalse(
            ShelfItem.objects.filter(shop=self.shop_b).exists()
        )
        # The sending shop can't be its own target.
        self._post(
            shelf_flow="transfer",
            requested_from_shop_id=str(self.shop.pk),
            **{f"shelf_qty_{self.item.pk}": "2"},
        )
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("5"))

    def test_bad_flow_and_empty_lines_are_rejected(self):
        self._post(**{f"shelf_qty_{self.item.pk}": "2"})
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("5"))
        self._post(shelf_flow="trade_out")
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("5"))

    def test_trade_in_respects_required_person_and_value(self):
        from shops.services import set_company_stock_setting

        set_company_stock_setting(
            field="shelf_require_supplier_on_in", enabled=True
        )
        set_company_stock_setting(
            field="shelf_require_buying_price_on_in", enabled=True
        )
        # Missing person details and unit value — nothing moves.
        self._post(
            shelf_flow="trade_in",
            **{f"shelf_qty_{self.item.pk}": "2"},
        )
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("5"))
        # Person supplied but the unit value is still missing.
        self._post(
            shelf_flow="trade_in",
            person_name="Jane Trader",
            person_phone="0722000000",
            **{f"shelf_qty_{self.item.pk}": "2"},
        )
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("5"))
        # Fully supplied — the trade lands.
        self._post(
            shelf_flow="trade_in",
            person_name="Jane Trader",
            person_phone="0722000000",
            **{
                f"shelf_qty_{self.item.pk}": "2",
                f"shelf_price_{self.item.pk}": "100",
            },
        )
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("7"))


@override_settings(ALLOWED_HOSTS=["testserver", "localhost"])
class StoreManagerShelfStockTests(TestCase):
    def setUp(self):
        user = User.objects.create_user(
            username="830041", password="store-pass", is_active=True
        )
        self.manager = EmployeeProfile.objects.create(
            user=user,
            employee_id="830041",
            phone_country_code="+254",
            phone_number="700000941",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.COMPANY_STORE_MANAGER,
        )
        self.shop = Shop.objects.create(
            name="STORE SHELF SHOP",
            location="NAIROBI",
            email="store-shelf@test.local",
            phone_number="0700000941",
            login_code="830141",
            password_hash="x",
            created_by=self.manager,
        )
        CompanyPosSettings.objects.update_or_create(
            pk=1, defaults={"enable_shelf_mode": False, "enable_stock_tracking": True}
        )
        _invalidate_pos_settings_cache()
        self.addCleanup(_invalidate_pos_settings_cache)
        from shops.services import _invalidate_stock_settings_cache

        _invalidate_stock_settings_cache()
        self.addCleanup(_invalidate_stock_settings_cache)
        self.client.login(username="830041", password="store-pass")
        self.url = reverse("employees:store_shelf_stock")

    def assertRedirectsWithPrint(self, response, expected):
        """Like assertRedirects, but the target may carry a ?print= marker."""
        from urllib.parse import parse_qsl, urlparse

        self.assertEqual(response.status_code, 302)
        location = response["Location"]
        loc, exp = urlparse(location), urlparse(expected)
        self.assertEqual(loc.path, exp.path)
        loc_q = dict(parse_qsl(loc.query))
        exp_q = dict(parse_qsl(exp.query))
        self.assertLessEqual(
            exp_q.items(),
            loc_q.items(),
            f"{location} missing expected query params {exp_q}",
        )
        self.assertTrue(
            loc_q.get("print", "").startswith(("shelf:", "store:", "movement:")),
            f"{location} has no movement print marker",
        )
        self.assertEqual(self.client.get(location).status_code, 200)

    def test_store_manager_registers_shelf_items_for_a_shop(self):
        response = self.client.get("/company-store-manager/")
        self.assertNotContains(response, self.url)
        self.assertContains(self.client.get(self.url), "Shelf mode is off")

        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        self.assertContains(self.client.get("/company-store-manager/"), self.url)
        page = self.client.get(self.url)
        self.assertContains(page, "STORE SHELF SHOP")

        self.client.post(
            f"{self.url}?shop={self.shop.pk}",
            {"action": "register", "name": "Gunny bags", "opening_qty": "20"},
        )
        shelf = ShelfItem.objects.get(shop=self.shop)
        self.assertEqual(shelf.quantity, Decimal("20"))
        self.assertEqual(shelf.created_by, self.manager)
        self.assertFalse(Item.objects.filter(name__iexact="Gunny bags").exists())

        self.client.post(
            self.url,
            {"action": "out", "shelf_item_id": shelf.pk, "qty": "5", "shop": self.shop.pk},
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("15"))

    def test_register_form_lives_in_popup_not_page_body(self):
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        self.client.post(
            self.url,
            {"action": "register", "name": "Gunny bags", "opening_qty": "20", "shop": self.shop.pk},
        )
        page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        # The register trigger lives in the sidebar, not the listing panel.
        self.assertContains(page, 'data-modal-open="shelf-stock"')
        self.assertNotContains(page, "stock-shelf-register-btn")
        self.assertContains(page, 'data-modal="shelf-stock"')
        self.assertContains(page, 'data-shelf-register-form')
        self.assertContains(page, "GUNNY BAGS")
        # Registering is name/category/unit + optional image — no qty fields.
        body = page.content.decode()
        self.assertNotIn('name="opening_qty"', body)
        self.assertIn('name="image"', body)
        # The Manage column edits details (incl. the low-stock alert) and
        # suspends items from the same page.
        self.assertIn('data-modal="shelf-edit"', body)
        self.assertIn('data-shelf-edit-form', body)
        self.assertIn('name="low_stock_threshold"', body)

    def test_shelf_stock_in_suggests_registered_suppliers(self):
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertContains(page, "data-supplier-search-url")
        self.assertContains(page, 'data-supplier-search="name"')
        self.assertContains(page, 'data-supplier-search="phone"')
        self.assertContains(page, "data-supplier-suggest")

    def test_register_shelf_item_accepts_optional_image(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        photo = SimpleUploadedFile(
            "rolls.jpg", b"\xff\xd8\xff\xd9", content_type="image/jpeg"
        )
        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Thermal rolls",
                "shop": self.shop.pk,
                "image": photo,
            },
        )
        shelf = ShelfItem.objects.get(shop=self.shop)
        self.assertEqual(shelf.quantity, Decimal("0"))
        self.assertTrue(shelf.image)

        page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertContains(page, shelf.public_image_url())
        photo_url = reverse("core:shelf_photo", kwargs={"shelf_item_id": shelf.pk})
        self.assertEqual(self.client.get(photo_url).status_code, 200)

    def test_post_rejected_when_company_shelf_mode_off(self):
        other = Shop.objects.create(
            name="OTHER SHELF SHOP",
            location="NAIROBI",
            email="other-shelf@test.local",
            phone_number="0700000942",
            login_code="830142",
            password_hash="x",
            created_by=self.manager,
        )
        self.client.post(
            self.url, {"action": "register", "name": "Wrong", "shop": self.shop.pk}
        )
        self.assertFalse(ShelfItem.objects.exists())
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        self.client.post(self.url, {"action": "register", "name": "Right", "shop": other.pk})
        self.assertEqual(ShelfItem.objects.get().shop, other)

    def test_shelf_only_mode_hides_item_store_pages(self):
        items_url = reverse("employees:store_stock_items")
        in_url = reverse("employees:store_stock_in")
        out_url = reverse("employees:store_stock_out")
        trade_url = reverse("employees:store_stock_trade")
        movement_url = reverse("employees:store_stock_movement")
        report_url = reverse("employees:store_stock_report")
        item_urls = (
            items_url,
            in_url,
            out_url,
            trade_url,
            movement_url,
            report_url,
        )

        page = self.client.get("/company-store-manager/")
        self.assertContains(page, items_url)
        for url in item_urls:
            self.assertEqual(self.client.get(url).status_code, 200)

        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        page = self.client.get("/company-store-manager/")
        self.assertNotContains(page, items_url)
        for url in item_urls:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302)
            self.assertIn("/company-store-manager/shelf-stock/", response["Location"])
        self.assertContains(page, self.url)
        payload = self.client.get(
            reverse("employees:store_stock_item_search")
        ).json()
        self.assertEqual(payload["results"], [])

        # Both mode: items are tracked again — item links and pages return.
        set_company_pos_setting(field="stock_mode_both", enabled=True)
        page = self.client.get("/company-store-manager/")
        self.assertContains(page, items_url)
        for url in item_urls:
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertContains(page, self.url)

    def test_dashboard_links_item_and_shelf_stock_per_mode(self):
        items_url = reverse("employees:store_stock_items")

        page = self.client.get("/company-store-manager/")
        self.assertContains(page, "Item stock")
        self.assertContains(page, items_url)
        self.assertNotContains(page, self.url)

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self.client.post(
            self.url,
            {"action": "register", "name": "Gunny bags", "opening_qty": "20", "shop": self.shop.pk},
        )
        page = self.client.get("/company-store-manager/")
        self.assertContains(page, items_url)
        self.assertContains(page, self.url)
        self.assertContains(page, "Shelf stock")
        # Registering happens from the stock pages' sidebar, not the dashboard.
        self.assertNotContains(page, 'data-modal-open="shelf-stock"')

        # Shelf-only: the item stock link disappears, shelf stays.
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        page = self.client.get("/company-store-manager/")
        self.assertContains(page, self.url)
        self.assertNotContains(page, items_url)
        self.assertNotContains(page, "Item stock")

    def test_edit_and_suspend_shelf_items(self):
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        shelf = ShelfItem.objects.create(
            shop=self.shop,
            name="GUNNY BAGS",
            category="PACKAGING",
            unit="BAGS",
            quantity=Decimal("9"),
            low_stock_threshold=Decimal("2"),
            created_by=self.manager,
        )
        page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertContains(page, "GUNNY BAGS")
        self.assertContains(page, 'data-shelf-edit')
        self.assertContains(page, 'data-modal="shelf-edit"')
        self.assertContains(page, 'value="suspend"')
        # The sidebar carries a Suspended items link for the shop.
        self.assertContains(page, "Suspended items")
        self.assertContains(page, "mode=suspended")

        # Editing updates the details — the quantity never moves by hand.
        response = self.client.post(
            self.url,
            {
                "shop": self.shop.pk,
                "action": "edit",
                "shelf_item_id": shelf.pk,
                "name": "gunny bags small",
                "category": "packaging supplies",
                "unit": "pcs",
                "low_stock_threshold": "4",
            },
        )
        self.assertEqual(response.status_code, 302)
        shelf.refresh_from_db()
        self.assertEqual(shelf.name, "GUNNY BAGS SMALL")
        self.assertEqual(shelf.category, "PACKAGING SUPPLIES")
        self.assertEqual(shelf.unit, "PCS")
        self.assertEqual(shelf.low_stock_threshold, Decimal("4"))
        self.assertEqual(shelf.quantity, Decimal("9"))

        # Renaming onto an existing item is rejected.
        ShelfItem.objects.create(
            shop=self.shop, name="SISAL ROPE", created_by=self.manager
        )
        self.client.post(
            self.url,
            {
                "shop": self.shop.pk,
                "action": "edit",
                "shelf_item_id": shelf.pk,
                "name": "sisal rope",
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.name, "GUNNY BAGS SMALL")

        # Suspending drops the item off the shelf list and blocks moves.
        self.client.post(
            self.url,
            {
                "shop": self.shop.pk,
                "action": "suspend",
                "shelf_item_id": shelf.pk,
            },
        )
        shelf.refresh_from_db()
        self.assertTrue(shelf.is_suspended)
        page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        # Off the item rows — its name still shows in the movement log.
        self.assertNotContains(page, f'data-shelf-row="{shelf.pk}"')
        self.assertNotContains(page, f'data-item-id="{shelf.pk}"')
        self.assertContains(page, "SISAL ROPE")
        self.client.post(
            self.url,
            {
                "shop": self.shop.pk,
                "action": "in",
                "shelf_item_id": shelf.pk,
                "qty": "2",
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("9"))

        # The suspended page lists it; unsuspending puts it back.
        page = self.client.get(
            f"{self.url}?mode=suspended&shop={self.shop.pk}"
        )
        self.assertContains(page, "Suspended shelf items")
        self.assertContains(page, "GUNNY BAGS SMALL")
        self.assertContains(page, 'value="unsuspend"')
        self.client.post(
            self.url,
            {
                "mode": "suspended",
                "shop": self.shop.pk,
                "action": "unsuspend",
                "shelf_item_id": shelf.pk,
            },
        )
        shelf.refresh_from_db()
        self.assertFalse(shelf.is_suspended)
        self.assertContains(
            self.client.get(f"{self.url}?shop={self.shop.pk}"),
            "GUNNY BAGS SMALL",
        )

    def test_stock_page_audits_list_all_transactions_for_the_period(self):
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Gunny bags",
                "opening_qty": "9",
                "shop": self.shop.pk,
            },
        )
        shelf = ShelfItem.objects.get(shop=self.shop)
        self.client.post(
            self.url,
            {
                "action": "in",
                "shop": self.shop.pk,
                "shelf_item_id": shelf.pk,
                "qty": "2",
                "price": "40",
                "note": "audit-top-up",
            },
        )
        self.client.post(
            self.url,
            {
                "action": "out",
                "shop": self.shop.pk,
                "shelf_item_id": shelf.pk,
                "qty": "1",
                "note": "audit-removal",
            },
        )

        # The audits live on their own page (sidebar link ?mode=audits); the
        # stock page shows only the On the shelf list — no Recent changes.
        page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertContains(page, f"{self.url}?mode=audits")
        self.assertContains(page, "On the shelf")
        self.assertNotContains(page, "Recent changes")
        self.assertNotContains(page, "data-stock-report-filters")

        # The audits page lists today's register + in + out transactions by
        # default.
        page = self.client.get(
            f"{self.url}?shop={self.shop.pk}&mode=audits"
        )
        self.assertContains(page, "Shelf stock audits")
        self.assertNotContains(page, "Recent changes")
        self.assertContains(page, 'name="range"')
        self.assertContains(page, "audit-top-up")
        self.assertContains(page, "audit-removal")

        # Backdate one movement: today's filter drops it, the matching
        # period brings it back, and the year filter shows everything.
        from datetime import timedelta

        from django.utils import timezone as dj_timezone

        moved = ShelfStockMovement.objects.get(
            shelf_item=shelf, note="audit-top-up"
        )
        past = dj_timezone.now() - timedelta(days=40)
        ShelfStockMovement.objects.filter(pk=moved.pk).update(
            created_at=past
        )

        page = self.client.get(
            f"{self.url}?shop={self.shop.pk}&mode=audits"
        )
        self.assertNotContains(page, "audit-top-up")
        self.assertContains(page, "audit-removal")

        page = self.client.get(
            f"{self.url}?shop={self.shop.pk}&mode=audits&range=period"
            f"&date_from={past.date():%Y-%m-%d}&date_to={past.date():%Y-%m-%d}"
        )
        self.assertContains(page, "audit-top-up")
        self.assertNotContains(page, "audit-removal")

        page = self.client.get(
            f"{self.url}?shop={self.shop.pk}&mode=audits&range=year&year={past.year}"
        )
        self.assertContains(page, "audit-top-up")
        self.assertContains(page, "audit-removal")

    def test_item_stock_page_lists_central_store_qty_and_tabs(self):
        item = Item.objects.create(
            category="GEN",
            name="Rice 5kg",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("20"),
            created_by=self.manager,
        )
        StoreStock.objects.create(item=item, quantity=Decimal("150"))

        page = self.client.get(reverse("employees:store_stock_items"))
        self.assertContains(page, "Rice 5kg")
        self.assertContains(page, "150.000")
        # The five item-stock links live in the page sidebar.
        for name in (
            "store_stock_in",
            "store_stock_out",
            "store_stock_movement",
            "store_stock_report",
        ):
            self.assertContains(page, reverse(f"employees:{name}"))
        self.assertContains(page, "Item stock in")
        self.assertContains(page, "Item stock movement")
        # Item pages never carry shelf links.
        self.assertNotContains(page, self.url)

    def test_item_stock_movement_page_lists_in_out_ledger(self):
        item = Item.objects.create(
            category="GEN",
            name="Rice 5kg",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("20"),
            created_by=self.manager,
        )
        self.client.post(
            reverse("employees:store_stock_in"),
            {
                f"qty_{item.pk}": "25",
                f"price_{item.pk}": "18.00",
                "received_by_id": self.manager.pk,
                "supplier_name": "Brookside",
                "supplier_phone": "0722000000",
                "payment_status": "paid",
                "note": "Delivery",
            },
        )
        page = self.client.get(reverse("employees:store_stock_movement"))
        self.assertContains(page, "Rice 5kg")
        self.assertContains(page, "Stock in")
        self.assertContains(page, "Delivery")

    def test_shelf_stock_modes_cover_in_out_movement_and_report(self):
        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self.client.post(
            self.url,
            {"action": "register", "name": "Gunny bags", "opening_qty": "20", "shop": self.shop.pk},
        )
        shelf = ShelfItem.objects.get(shop=self.shop)

        # The five shelf-stock links live in the page sidebar; item links
        # never appear on shelf pages.
        stock_page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertContains(stock_page, "Shelf stock in")
        self.assertContains(stock_page, f"{self.url}?mode=out")
        self.assertContains(stock_page, f"{self.url}?mode=movements")
        self.assertContains(stock_page, f"{self.url}?mode=report")
        self.assertContains(stock_page, f"{self.url}?mode=audits")
        self.assertNotContains(stock_page, reverse("employees:store_stock_items"))

        # Stock in: batch form posts qty_<id> lines like the item pages.
        in_page = self.client.get(f"{self.url}?shop={self.shop.pk}&mode=in")
        self.assertContains(in_page, f'name="qty_{shelf.pk}"')
        self.client.post(
            self.url,
            {
                "mode": "in",
                "shop": self.shop.pk,
                f"qty_{shelf.pk}": "7",
                f"price_{shelf.pk}": "12.00",
                "supplier_name": "Kenafric",
                "supplier_phone": "0733111222",
                "payment_status": "unpaid",
                "note": "Top up",
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("27"))

        # Stock out: same batch form with reason + refund, qty capped at
        # what is on the shelf.
        self.client.post(
            self.url,
            {
                "mode": "out",
                "shop": self.shop.pk,
                f"qty_{shelf.pk}": "2",
                "reason": "waste",
                "refund": "no",
            },
        )
        self.client.post(
            self.url,
            {
                "mode": "out",
                "shop": self.shop.pk,
                f"qty_{shelf.pk}": "999",
                "reason": "waste",
                "refund": "no",
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("25"))
        out_move = shelf.movements.get(movement_type="out")
        self.assertEqual(out_move.reason, "waste")
        self.assertEqual(out_move.refund, "no")

        # Movement + report tabs render the ledger and the summary.
        movements = self.client.get(f"{self.url}?shop={self.shop.pk}&mode=movements")
        self.assertContains(movements, "Top up")
        self.assertContains(movements, "GUNNY BAGS")
        report = self.client.get(f"{self.url}?shop={self.shop.pk}&mode=report")
        self.assertContains(report, "GUNNY BAGS")
        self.assertContains(report, "Stock report")

    def test_shelf_trade_is_one_way_with_a_person(self):
        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self.client.post(
            self.url,
            {"action": "register", "name": "Gunny bags", "opening_qty": "20", "shop": self.shop.pk},
        )
        shelf = ShelfItem.objects.get(shop=self.shop)

        # Sidebar action + popup; the trade page shows the direction toggle.
        stock_page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertContains(stock_page, "Shelf stock trade")
        self.assertContains(stock_page, 'data-modal-open="shelf-stock-trade"')
        self.assertContains(stock_page, 'data-modal="shelf-stock-trade"')
        trade_page = self.client.get(f"{self.url}?shop={self.shop.pk}&mode=trade")
        self.assertContains(trade_page, 'name="trade_kind"')
        self.assertContains(trade_page, f'name="qty_{shelf.pk}"')

        # Trade out: the person takes items off the shelf.
        resp = self.client.post(
            self.url,
            {
                "mode": "trade",
                "shop": self.shop.pk,
                "trade_kind": "trade_out",
                f"qty_{shelf.pk}": "4",
                "person_name": "Jane Trader",
                "person_phone": "0722000000",
                "note": "swap deal",
            },
        )
        self.assertRedirectsWithPrint(resp, f"{self.url}?shop={self.shop.pk}")
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("16"))
        trade_out = ShelfStockMovement.objects.get(
            shelf_item=shelf, movement_type="out", reason="trade_out"
        )
        self.assertEqual(trade_out.supplier_name, "JANE TRADER")
        self.assertEqual(trade_out.supplier_phone, "0722000000")
        self.assertEqual(trade_out.note, "swap deal")

        # Trade in: the person brings items onto the shelf (unit value is
        # required while shelf_require_buying_price_on_in is on).
        self.client.post(
            self.url,
            {
                "mode": "trade",
                "shop": self.shop.pk,
                "trade_kind": "trade_in",
                f"qty_{shelf.pk}": "3",
                f"price_{shelf.pk}": "15.00",
                "person_name": "Jane Trader",
                "person_phone": "0722000000",
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("19"))
        trade_in = ShelfStockMovement.objects.get(
            shelf_item=shelf, movement_type="in", reason="trade_in"
        )
        self.assertEqual(trade_in.supplier_name, "JANE TRADER")

        # No direction, no lines, and over-quantity trades are rejected.
        self.client.post(
            self.url,
            {"mode": "trade", "shop": self.shop.pk, f"qty_{shelf.pk}": "1"},
        )
        self.client.post(
            self.url,
            {"mode": "trade", "shop": self.shop.pk, "trade_kind": "trade_out"},
        )
        self.client.post(
            self.url,
            {
                "mode": "trade",
                "shop": self.shop.pk,
                "trade_kind": "trade_out",
                f"qty_{shelf.pk}": "999",
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("19"))
        self.assertEqual(
            ShelfStockMovement.objects.filter(
                shelf_item=shelf, reason__in=("trade_out", "trade_in")
            ).count(),
            2,
        )

    def test_shelf_trade_out_stocks_portions_into_linked_item(self):
        from items.models import StoreStockMovement

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        item = Item.objects.create(
            name="CABBAGE PORTION",
            category="GROCERIES",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("15"),
        )

        # Register with a portions link: each unit gives 50 portions.
        page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertContains(page, 'name="portion_links"')
        self.assertContains(page, "data-portion-picker")
        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Cabbages",
                "opening_qty": "10",
                "shop": self.shop.pk,
                "portion_item_id": [str(item.pk)],
                "portion_qty": ["50"],
            },
        )
        shelf = ShelfItem.objects.get(shop=self.shop)
        self.assertEqual(shelf.portion_targets.get().item_id, item.pk)
        self.assertEqual(shelf.portion_targets.get().portions, Decimal("50"))
        self.assertEqual(shelf.portions_per_unit, Decimal("50"))

        # The linked item shows on the row and inside the trade page.
        page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertContains(page, "Trade out → +50 CABBAGE PORTION")
        self.assertContains(
            self.client.get(f"{self.url}?shop={self.shop.pk}&mode=trade"),
            "Trade out → +50 CABBAGE PORTION",
        )

        # Trade out 2 units → 100 portions stocked into the item's store stock.
        resp = self.client.post(
            self.url,
            {
                "mode": "trade",
                "shop": self.shop.pk,
                "trade_kind": "trade_out",
                f"qty_{shelf.pk}": "2",
                "person_name": "Jane Trader",
                "person_phone": "0722000000",
            },
        )
        self.assertRedirectsWithPrint(resp, f"{self.url}?shop={self.shop.pk}")
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("8"))
        self.assertEqual(
            StoreStock.objects.get(item=item).quantity, Decimal("100")
        )
        portion_movement = StoreStockMovement.objects.get(
            item=item, movement_type="in", reason="trade_in"
        )
        self.assertEqual(portion_movement.quantity, Decimal("100"))
        self.assertEqual(portion_movement.balance_after, Decimal("100"))
        self.assertEqual(portion_movement.supplier_name, "JANE TRADER")
        self.assertEqual(portion_movement.created_by, self.manager)
        self.assertEqual(portion_movement.buying_price, Decimal("15"))
        self.assertIn("CABBAGES", portion_movement.note)

        # Trade in does not move portions back.
        self.client.post(
            self.url,
            {
                "mode": "trade",
                "shop": self.shop.pk,
                "trade_kind": "trade_in",
                f"qty_{shelf.pk}": "1",
            },
        )
        self.assertEqual(
            StoreStockMovement.objects.filter(item=item).count(), 1
        )

        # Editing clears the links — trade out then moves the shelf only.
        self.client.post(
            self.url,
            {
                "action": "edit",
                "shelf_item_id": shelf.pk,
                "shop": self.shop.pk,
                "name": "Cabbages",
                "portion_links": "1",
                "portion_item_id": "",
            },
        )
        shelf.refresh_from_db()
        self.assertFalse(shelf.portion_targets.exists())
        self.assertEqual(shelf.portions_per_unit, Decimal("0"))
        self.client.post(
            self.url,
            {
                "mode": "trade",
                "shop": self.shop.pk,
                "trade_kind": "trade_out",
                f"qty_{shelf.pk}": "1",
            },
        )
        self.assertEqual(
            StoreStockMovement.objects.filter(item=item).count(), 1
        )

    def test_shelf_portion_link_requires_item_and_count(self):
        set_company_pos_setting(field="stock_mode_both", enabled=True)
        item = Item.objects.create(
            name="CABBAGE PORTION",
            category="GROCERIES",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("15"),
        )

        # Portions without a picked item is rejected.
        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Cabbages",
                "shop": self.shop.pk,
                "portion_qty": ["50"],
            },
        )
        self.assertFalse(ShelfItem.objects.exists())

        # A picked item without the portion count is rejected too.
        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Cabbages",
                "shop": self.shop.pk,
                "portion_item_id": str(item.pk),
            },
        )
        self.assertFalse(ShelfItem.objects.exists())

        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Cabbages",
                "opening_qty": "10",
                "shop": self.shop.pk,
                "portion_item_id": [str(item.pk)],
                "portion_qty": ["50"],
            },
        )
        shelf = ShelfItem.objects.get(shop=self.shop)

        # The edit modal can retarget the links.
        other = Item.objects.create(
            name="SPINACH PORTION",
            category="GROCERIES",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("15"),
        )
        page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertContains(page, "data-portion-targets")
        self.assertContains(page, "data-portion-picker")
        self.client.post(
            self.url,
            {
                "action": "edit",
                "shelf_item_id": shelf.pk,
                "shop": self.shop.pk,
                "name": "Cabbages",
                "portion_item_id": [str(other.pk)],
                "portion_qty": ["25"],
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.portion_targets.get().item_id, other.pk)
        self.assertEqual(shelf.portions_per_unit, Decimal("25"))

        # Suspended items are skipped on trade out instead of failing it.
        other.is_suspended = True
        other.save(update_fields=["is_suspended"])
        self.client.post(
            self.url,
            {
                "mode": "trade",
                "shop": self.shop.pk,
                "trade_kind": "trade_out",
                f"qty_{shelf.pk}": "1",
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("9"))
        self.assertFalse(
            StoreStock.objects.filter(item=other).exists()
        )

    def test_shelf_portions_split_across_multiple_items(self):
        from items.models import StoreStockMovement

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        item_a = Item.objects.create(
            name="CABBAGE PORTION",
            category="GROCERIES",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("15"),
        )
        item_b = Item.objects.create(
            name="SPINACH PORTION",
            category="GROCERIES",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("15"),
        )
        item_c = Item.objects.create(
            name="KALE PORTION",
            category="GROCERIES",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("15"),
        )

        # A missing portion count is rejected; duplicate items too.
        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Cabbages",
                "shop": self.shop.pk,
                "portion_item_id": [str(item_a.pk), str(item_b.pk)],
                "portion_qty": ["30", ""],
            },
        )
        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Cabbages",
                "shop": self.shop.pk,
                "portion_item_id": [str(item_a.pk), str(item_a.pk)],
                "portion_qty": ["25", "25"],
            },
        )
        self.assertFalse(ShelfItem.objects.exists())

        # A two-way link registers: 30 + 20 portions per unit.
        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Cabbages",
                "opening_qty": "10",
                "shop": self.shop.pk,
                "portion_item_id": [str(item_a.pk), str(item_b.pk)],
                "portion_qty": ["30", "20"],
            },
        )
        shelf = ShelfItem.objects.get(shop=self.shop)
        self.assertEqual(
            {
                target.item_id: target.portions
                for target in shelf.portion_targets.all()
            },
            {item_a.pk: Decimal("30"), item_b.pk: Decimal("20")},
        )
        self.assertContains(
            self.client.get(f"{self.url}?shop={self.shop.pk}"),
            "Trade out → +30 CABBAGE PORTION · +20 SPINACH PORTION",
        )

        # Trade out 2 units → 60 / 40 portions to the two items.
        self.client.post(
            self.url,
            {
                "mode": "trade",
                "shop": self.shop.pk,
                "trade_kind": "trade_out",
                f"qty_{shelf.pk}": "2",
                "person_name": "Jane Trader",
            },
        )
        self.assertEqual(
            StoreStock.objects.get(item=item_a).quantity, Decimal("60")
        )
        self.assertEqual(
            StoreStock.objects.get(item=item_b).quantity, Decimal("40")
        )
        legs = StoreStockMovement.objects.filter(
            reason="trade_in"
        ).order_by("item__name")
        self.assertEqual(legs.count(), 2)
        self.assertEqual(legs[0].quantity, Decimal("60"))
        self.assertIn("30 per unit", legs[0].note)
        self.assertEqual(legs[0].buying_price, Decimal("15"))
        self.assertEqual(legs[1].quantity, Decimal("40"))

        # A suspended target's leg is skipped — not moved to the others.
        item_a.is_suspended = True
        item_a.save(update_fields=["is_suspended"])
        self.client.post(
            self.url,
            {
                "mode": "trade",
                "shop": self.shop.pk,
                "trade_kind": "trade_out",
                f"qty_{shelf.pk}": "1",
            },
        )
        self.assertEqual(
            StoreStock.objects.get(item=item_a).quantity, Decimal("60")
        )
        self.assertEqual(
            StoreStock.objects.get(item=item_b).quantity, Decimal("60")
        )

        # Three-way link with fractional portions: the shelf's total is
        # just the sum of the legs — no shared count to keep in step.
        self.client.post(
            self.url,
            {
                "action": "edit",
                "shelf_item_id": shelf.pk,
                "shop": self.shop.pk,
                "name": "Cabbages",
                "portion_item_id": [
                    str(item_a.pk),
                    str(item_b.pk),
                    str(item_c.pk),
                ],
                "portion_qty": ["2.333", "2.333", "2.334"],
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(
            sum(
                target.portions for target in shelf.portion_targets.all()
            ),
            Decimal("7"),
        )
        self.assertEqual(shelf.portions_per_unit, Decimal("7"))
        self.client.post(
            self.url,
            {
                "mode": "trade",
                "shop": self.shop.pk,
                "trade_kind": "trade_out",
                f"qty_{shelf.pk}": "1",
            },
        )
        # Cabbage's leg is suspended (skipped); spinach and kale get
        # their exact portions.
        self.assertEqual(
            StoreStock.objects.get(item=item_b).quantity,
            Decimal("60") + Decimal("2.333"),
        )
        self.assertEqual(
            StoreStock.objects.get(item=item_c).quantity, Decimal("2.334")
        )

    def test_shelf_portion_link_only_toggles_in_both_mode(self):
        from items.models import StoreStockMovement

        item = Item.objects.create(
            name="CABBAGE PORTION",
            category="GROCERIES",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("15"),
        )

        # Shelf-only: the pickers are hidden and a crafted link is rejected.
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertNotContains(page, 'name="portion_links"')
        self.assertNotContains(page, "data-portion-picker")
        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Cabbages",
                "shop": self.shop.pk,
                "portion_item_id": [str(item.pk)],
                "portion_qty": ["50"],
            },
        )
        self.assertFalse(ShelfItem.objects.exists())

        # Items-only: no shelf page at all, and registering keeps no link.
        set_company_pos_setting(field="stock_mode_items", enabled=True)
        self.assertNotContains(
            self.client.get(self.url), 'name="portion_links"'
        )

        # Both: the pickers show and the link registers.
        set_company_pos_setting(field="stock_mode_both", enabled=True)
        page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertContains(page, 'name="portion_links"')
        self.assertContains(page, "data-portion-picker")
        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Cabbages",
                "opening_qty": "10",
                "shop": self.shop.pk,
                "portion_item_id": [str(item.pk)],
                "portion_qty": ["50"],
            },
        )
        shelf = ShelfItem.objects.get(shop=self.shop)
        self.assertEqual(shelf.portion_targets.get().item_id, item.pk)

        # Flip back to shelf-only: the link can't be enabled/disabled any
        # more — the edit pickers disappear and a posted clear is refused.
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertNotContains(page, "data-portion-picker")
        self.client.post(
            self.url,
            {
                "action": "edit",
                "shelf_item_id": shelf.pk,
                "shop": self.shop.pk,
                "name": "Cabbages",
                "portion_item_id": "",
                "portion_qty": "",
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.portion_targets.get().item_id, item.pk)

        # Trade out in shelf-only moves the shelf but stocks no portions.
        self.client.post(
            self.url,
            {
                "mode": "trade",
                "shop": self.shop.pk,
                "trade_kind": "trade_out",
                f"qty_{shelf.pk}": "2",
            },
        )
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("8"))
        self.assertFalse(
            StoreStockMovement.objects.filter(item=item).exists()
        )

        # Flip back to Both: the same link stocks portions again.
        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self.client.post(
            self.url,
            {
                "mode": "trade",
                "shop": self.shop.pk,
                "trade_kind": "trade_out",
                f"qty_{shelf.pk}": "2",
            },
        )
        self.assertEqual(
            StoreStock.objects.get(item=item).quantity, Decimal("100")
        )

    def test_both_mode_adds_item_and_shelf_tabs_to_item_management(self):
        page_url = "/company-store-manager/item-management/"

        page = self.client.get(page_url)
        self.assertNotContains(page, 'href="?tab=shelf"')

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Gunny bags",
                "opening_qty": "4",
                "shop": self.shop.pk,
            },
        )

        page = self.client.get(page_url)
        self.assertContains(page, 'href="?tab=shelf"')
        self.assertContains(page, 'href="?tab=items"')
        self.assertContains(page, "data-item-catalog-api")

        shelf_page = self.client.get(f"{page_url}?tab=shelf")
        self.assertContains(shelf_page, "Shelf stock")
        self.assertContains(shelf_page, "STORE SHELF SHOP")
        self.assertContains(shelf_page, "GUNNY BAGS")
        self.assertNotContains(shelf_page, "data-item-catalog-root")

        # Shelf-only mode lands on the shelf list by default.
        set_company_pos_setting(field="stock_mode_shelf", enabled=True)
        page = self.client.get(page_url)
        self.assertContains(page, "GUNNY BAGS")
        self.assertNotContains(page, "data-item-catalog-root")

    def test_stock_in_and_out_live_in_popups(self):
        item = Item.objects.create(
            category="GEN",
            name="Rice 5kg",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("20"),
            created_by=self.manager,
        )

        # Item stock: sidebar triggers open modals on every item-stock page.
        for url in (
            reverse("employees:store_stock_items"),
            reverse("employees:store_stock_movement"),
            reverse("employees:store_stock_report"),
        ):
            page = self.client.get(url)
            self.assertContains(page, 'data-modal-open="store-stock-in"')
            self.assertContains(page, 'data-modal-open="store-stock-out"')
            self.assertContains(page, 'data-modal="store-stock-in"')
            self.assertContains(page, 'data-modal="store-stock-out"')
            self.assertContains(
                page, f'action="{reverse("employees:store_stock_in")}"'
            )
            self.assertContains(
                page, f'action="{reverse("employees:store_stock_out")}"'
            )
            self.assertContains(page, f'name="qty_{item.pk}"')

        # Stock-in popups capture supplier details + payment; stock-out
        # popups do not.
        page = self.client.get(reverse("employees:store_stock_items"))
        body = page.content.decode()
        in_modal = body.split('data-modal="store-stock-in"', 1)[1].split(
            'data-modal="store-stock-out"', 1
        )[0]
        self.assertIn('name="supplier_name"', in_modal)
        self.assertIn('name="supplier_phone"', in_modal)
        self.assertIn('name="payment_status"', in_modal)
        self.assertIn(f'name="price_{item.pk}"', in_modal)
        # Pick-and-add flow: rows offer an Add button into a selected list.
        self.assertIn('data-store-row-add', in_modal)
        self.assertIn('data-store-row-remove', in_modal)
        self.assertIn('data-store-selected-list', in_modal)
        out_modal = body.split('data-modal="store-stock-out"', 1)[1].split(
            'data-modal="store-stock-trade"', 1
        )[0]
        self.assertNotIn(f'name="price_{item.pk}"', out_modal)
        self.assertNotIn('name="supplier_name"', out_modal)
        for field in ("reason", "refund", "refund_amount"):
            self.assertIn(f'name="{field}"', out_modal)

        # A popup POST lands on Current stock, not the standalone form page.
        resp = self.client.post(
            reverse("employees:store_stock_in"),
            {
                f"qty_{item.pk}": "5",
                f"price_{item.pk}": "32.50",
                "received_by_id": self.manager.pk,
                "supplier_name": "Brookside",
                "supplier_phone": "0722000000",
                "payment_status": "partial",
                "note": "Pop up",
            },
        )
        self.assertRedirectsWithPrint(
            resp, reverse("employees:store_stock_items")
        )
        movement = item.store_stock_movements.get()
        self.assertEqual(movement.buying_price, Decimal("32.50"))
        self.assertEqual(movement.supplier_name, "BROOKSIDE")
        self.assertEqual(movement.supplier_phone, "0722000000")
        self.assertEqual(movement.payment_status, "partial")

        # Supplier + payment are required on stock in by default.
        denied = self.client.post(
            reverse("employees:store_stock_in"),
            {
                f"qty_{item.pk}": "1",
                f"price_{item.pk}": "10.00",
                "received_by_id": self.manager.pk,
            },
        )
        self.assertContains(denied, "supplier name", status_code=200)
        self.assertEqual(item.store_stock_movements.count(), 1)

        # Stock in needs no counterpart — it records the acting manager.
        self.assertNotIn('name="received_by_id"', in_modal)
        resp = self.client.post(
            reverse("employees:store_stock_in"),
            {
                f"qty_{item.pk}": "3",
                f"price_{item.pk}": "30.00",
                "supplier_name": "Brookside",
                "supplier_phone": "0722000000",
                "payment_status": "paid",
            },
        )
        self.assertRedirectsWithPrint(resp, reverse("employees:store_stock_items"))
        no_counterpart = item.store_stock_movements.latest("id")
        self.assertEqual(no_counterpart.received_by, self.manager)

        # Stock out needs no receiving employee either — and the popup
        # defaults the reason to Custom with the custom-reason field open.
        self.assertNotIn('name="received_by_id"', out_modal)
        self.assertIn('value="custom" selected', out_modal)
        resp = self.client.post(
            reverse("employees:store_stock_out"),
            {
                f"qty_{item.pk}": "1",
                "reason": "waste",
                "refund": "no",
            },
        )
        self.assertRedirectsWithPrint(resp, reverse("employees:store_stock_items"))
        no_emp_out = item.store_stock_movements.get(movement_type="out")
        self.assertEqual(no_emp_out.received_by, self.manager)

        # Stock out carries reason + refund like the shop-level stock-out
        # panel: custom reason uses the note field, refund=yes needs an amount.
        out = self.client.post(
            reverse("employees:store_stock_out"),
            {
                f"qty_{item.pk}": "2",
                "received_by_id": self.manager.pk,
                "reason": "custom",
                "note": "Damaged in transit",
                "refund": "yes",
                "refund_amount": "45.50",
            },
        )
        self.assertRedirectsWithPrint(out, reverse("employees:store_stock_items"))
        out_move = item.store_stock_movements.filter(
            movement_type="out"
        ).latest("id")
        self.assertEqual(out_move.reason, "custom")
        self.assertEqual(out_move.note, "Damaged in transit")
        self.assertEqual(out_move.refund, "yes")
        self.assertEqual(out_move.refund_amount, Decimal("45.50"))

        # Reason and refund choice are required by default on stock out.
        denied_out = self.client.post(
            reverse("employees:store_stock_out"),
            {f"qty_{item.pk}": "1", "received_by_id": self.manager.pk},
        )
        self.assertContains(denied_out, "Choose a reason", status_code=200)
        self.assertEqual(item.store_stock_movements.count(), 4)

        # Shelf stock: the same popup pattern posts mode + shop + qty_<id>.
        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self.client.post(
            self.url,
            {"action": "register", "name": "Gunny bags", "shop": self.shop.pk},
        )
        shelf = ShelfItem.objects.get(shop=self.shop)

        shelf_page = self.client.get(f"{self.url}?shop={self.shop.pk}")
        self.assertContains(shelf_page, 'data-modal-open="shelf-stock-in"')
        self.assertContains(shelf_page, 'data-modal-open="shelf-stock-out"')
        self.assertContains(shelf_page, 'data-modal="shelf-stock-in"')
        self.assertContains(shelf_page, 'data-modal="shelf-stock-out"')
        self.assertContains(shelf_page, 'name="mode" value="in"')
        self.assertContains(shelf_page, 'name="mode" value="out"')
        self.assertContains(shelf_page, f'name="qty_{shelf.pk}"')
        self.assertContains(shelf_page, 'name="supplier_name"')
        self.assertContains(shelf_page, 'name="payment_status"')
        shelf_body = shelf_page.content.decode()
        shelf_out = shelf_body.split('data-modal="shelf-stock-out"', 1)[1]
        for field in ("reason", "refund", "refund_amount"):
            self.assertIn(f'name="{field}"', shelf_out)
        self.assertNotIn('name="supplier_name"', shelf_out)

        resp = self.client.post(
            self.url,
            {
                "mode": "in",
                "shop": self.shop.pk,
                f"qty_{shelf.pk}": "7",
                f"price_{shelf.pk}": "14.00",
                "supplier_name": "Kenafric",
                "supplier_phone": "0733111222",
                "payment_status": "unpaid",
                "note": "Pop up",
            },
        )
        self.assertRedirectsWithPrint(resp, f"{self.url}?shop={self.shop.pk}")
        shelf.refresh_from_db()
        self.assertEqual(shelf.quantity, Decimal("7"))
        in_move = shelf.movements.get(movement_type="in")
        self.assertEqual(in_move.supplier_name, "KENAFRIC")
        self.assertEqual(in_move.supplier_phone, "0733111222")
        self.assertEqual(in_move.payment_status, "unpaid")

    def test_buying_price_toggle_applies_to_store_manager(self):
        """Stock Settings → Unit buying price also gates the store pages."""
        from shops.services import set_company_stock_setting

        item = Item.objects.create(
            category="GEN",
            name="Rice 5kg",
            minimum_selling_price=Decimal("10"),
            shop_price=Decimal("20"),
            created_by=self.manager,
        )
        in_url = reverse("employees:store_stock_in")

        # On by default: a filled line with no buying price is rejected.
        denied = self.client.post(
            in_url,
            {
                f"qty_{item.pk}": "5",
                "received_by_id": self.manager.pk,
                "supplier_name": "Brookside",
                "supplier_phone": "0722000000",
                "payment_status": "paid",
            },
        )
        self.assertContains(denied, "buying price", status_code=200)
        self.assertFalse(StoreStock.objects.exists())
        page = self.client.get(in_url)
        self.assertContains(page, "Buying price <em>required</em>")

        # With a price the line records.
        ok = self.client.post(
            in_url,
            {
                f"qty_{item.pk}": "5",
                f"price_{item.pk}": "18.00",
                "received_by_id": self.manager.pk,
                "supplier_name": "Brookside",
                "supplier_phone": "0722000000",
                "payment_status": "paid",
            },
        )
        self.assertRedirectsWithPrint(
            ok, reverse("employees:store_stock_items")
        )
        movement = item.store_stock_movements.get()
        self.assertEqual(movement.buying_price, Decimal("18.00"))

        # Trade in applies the same rule to the unit value column; trade
        # out never collects a value.
        denied_trade = self.client.post(
            reverse("employees:store_stock_trade"),
            {"trade_kind": "trade_in", f"qty_{item.pk}": "2"},
        )
        self.assertContains(denied_trade, "buying price", status_code=200)
        self.assertEqual(item.store_stock_movements.count(), 1)

        # Turning the toggle off makes the price optional again.
        set_company_stock_setting(
            field="require_buying_price_on_in", enabled=False
        )
        ok_free = self.client.post(
            in_url,
            {
                f"qty_{item.pk}": "1",
                "received_by_id": self.manager.pk,
                "supplier_name": "Brookside",
                "supplier_phone": "0722000000",
                "payment_status": "paid",
            },
        )
        self.assertRedirectsWithPrint(ok_free, reverse("employees:store_stock_items"))
        self.assertEqual(item.store_stock_movements.count(), 2)

    def test_shelf_settings_are_independent_of_item_settings(self):
        """Shelf stock follows the shelf_require_* flags, not the item ones."""
        from shops.services import set_company_stock_setting

        set_company_pos_setting(field="stock_mode_both", enabled=True)
        self.client.post(
            self.url,
            {
                "action": "register",
                "name": "Gunny bags",
                "opening_qty": "20",
                "shop": self.shop.pk,
            },
        )
        shelf = ShelfItem.objects.get(shop=self.shop)
        payload = {
            "mode": "in",
            "shop": self.shop.pk,
            f"qty_{shelf.pk}": "5",
            "supplier_name": "Kenafric",
            "supplier_phone": "0733111222",
            "payment_status": "unpaid",
        }

        # The item flag being off does not relax the shelf rule.
        set_company_stock_setting(
            field="require_buying_price_on_in", enabled=False
        )
        denied = self.client.post(self.url, payload, follow=True)
        self.assertContains(denied, "buying price", status_code=200)
        self.assertFalse(
            ShelfStockMovement.objects.filter(movement_type="in").exists()
        )

        # The shelf flag is what unlocks the price-free stock in.
        set_company_stock_setting(
            field="shelf_require_buying_price_on_in", enabled=False
        )
        ok = self.client.post(self.url, payload)
        self.assertRedirectsWithPrint(ok, f"{self.url}?shop={self.shop.pk}")
        self.assertEqual(
            ShelfStockMovement.objects.filter(movement_type="in").count(), 1
        )

        # Supplier rules are independent too: item supplier off, shelf
        # supplier on → shelf stock in still needs the supplier.
        set_company_stock_setting(field="require_supplier_on_in", enabled=False)
        denied_supplier = self.client.post(
            self.url,
            {
                "mode": "in",
                "shop": self.shop.pk,
                f"qty_{shelf.pk}": "1",
                "payment_status": "unpaid",
            },
            follow=True,
        )
        self.assertContains(denied_supplier, "supplier name", status_code=200)
        set_company_stock_setting(
            field="shelf_require_supplier_on_in", enabled=False
        )
        ok_supplier = self.client.post(
            self.url,
            {
                "mode": "in",
                "shop": self.shop.pk,
                f"qty_{shelf.pk}": "1",
                "payment_status": "unpaid",
            },
        )
        self.assertRedirectsWithPrint(ok_supplier, f"{self.url}?shop={self.shop.pk}")
        self.assertEqual(
            ShelfStockMovement.objects.filter(movement_type="in").count(), 2
        )


class ShelfManualReportTests(TestCase):
    """Stock Management → Manual reports: the editable shelf day sheet."""

    def setUp(self):
        user = User.objects.create_user(
            username="830055", password="store-pass", is_active=True
        )
        self.manager = EmployeeProfile.objects.create(
            user=user,
            employee_id="830055",
            phone_country_code="+254",
            phone_number="700000955",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.COMPANY_STORE_MANAGER,
        )
        self.shop = Shop.objects.create(
            name="MANUAL SHELF SHOP",
            location="NAIROBI",
            email="manual-shelf@test.local",
            phone_number="0700000955",
            login_code="830155",
            password_hash="x",
            created_by=self.manager,
        )
        CompanyPosSettings.objects.update_or_create(
            pk=1, defaults={"enable_shelf_mode": False, "enable_stock_tracking": True}
        )
        _invalidate_pos_settings_cache()
        self.addCleanup(_invalidate_pos_settings_cache)
        from shops.services import _invalidate_stock_settings_cache

        _invalidate_stock_settings_cache()
        self.addCleanup(_invalidate_stock_settings_cache)
        set_company_pos_setting(field="enable_shelf_mode", enabled=True)
        self.client.login(username="830055", password="store-pass")
        self.url = reverse(
            "employees:workspace_module",
            kwargs={
                "role_segment": "company-store-manager",
                "module_slug": "stock-management",
            },
        )

    def _page_url(self, **params):
        from urllib.parse import urlencode

        query = {
            "mode": "manual-report",
            "tab": "shelf",
            "shop_id": self.shop.pk,
        }
        query.update(params)
        return f"{self.url}?{urlencode(query)}"

    def _stocked_shelf(self):
        """Shelf item with 20 in yesterday (register) + 10 in today (stock in)."""
        from datetime import timedelta

        from django.utils import timezone as dj_timezone

        shelf = ShelfItem.objects.create(
            shop=self.shop, name="Crates", unit="pcs", quantity=30
        )
        register = ShelfStockMovement.objects.create(
            shelf_item=shelf,
            movement_type="register",
            quantity=20,
            balance_after=20,
        )
        ShelfStockMovement.objects.filter(pk=register.pk).update(
            created_at=dj_timezone.now() - timedelta(days=1)
        )
        ShelfStockMovement.objects.create(
            shelf_item=shelf,
            movement_type="in",
            quantity=10,
            balance_after=30,
        )
        return shelf

    def test_manual_report_page_lists_shelf_items(self):
        shelf = self._stocked_shelf()
        page = self.client.get(self._page_url())
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Manual reports")
        self.assertContains(page, "Crates")
        # Opening = yesterday's register balance (20); purchases prefill
        # with the day's recorded stock in (10).
        self.assertContains(page, f'name="purchases-{shelf.pk}"')

    def test_manual_report_sidebar_link_shows_on_shelf_tab(self):
        page = self.client.get(
            f"{self.url}?mode=report&tab=shelf&shop_id={self.shop.pk}"
        )
        self.assertContains(page, "mode=manual-report", status_code=200)
        page = self.client.get(
            f"{self.url}?mode=view&tab=shelf&shop_id={self.shop.pk}"
        )
        self.assertNotContains(page, "mode=manual-report", status_code=200)

    def test_manual_report_save_then_variation(self):
        from django.utils import timezone

        from items.models import ShelfManualReportEntry

        shelf = self._stocked_shelf()
        today = timezone.localdate()
        response = self.client.post(
            self._page_url(),
            {
                "date": today.isoformat(),
                "sheet": "purchases",
                f"purchases-{shelf.pk}": "10",
                f"usage-{shelf.pk}": "5",
                f"sales-{shelf.pk}": "500",
                f"closing-{shelf.pk}": "23",
            },
        )
        self.assertEqual(response.status_code, 302)
        entry = ShelfManualReportEntry.objects.get(shelf_item=shelf)
        self.assertEqual(entry.purchases, Decimal("10"))
        self.assertEqual(entry.usage, Decimal("5"))
        self.assertEqual(entry.total_sales, Decimal("500"))
        self.assertEqual(entry.closing, Decimal("23"))
        self.assertEqual(entry.updated_by, self.manager)
        # Variation = opening 20 + purchases 10 − usage 5 − closing 23 = +2.
        page = self.client.get(self._page_url())
        self.assertContains(page, "+2")

    def test_manual_report_orders_by_input_and_ticks_only_input(self):
        from datetime import timedelta

        from django.utils import timezone

        from items.models import ShelfManualReportEntry

        shelf = self._stocked_shelf()  # Crates — typed into today
        regular = ShelfItem.objects.create(  # typed into on past days
            shop=self.shop, name="Regulars", unit="pcs", quantity=0
        )
        untouched = ShelfItem.objects.create(  # saved line, prefills only
            shop=self.shop, name="AAA Untouched", unit="pcs", quantity=0
        )
        today = timezone.localdate()
        ShelfManualReportEntry.objects.create(
            shelf_item=shelf,
            shop=self.shop,
            report_date=today,
            purchases=10,
            usage=5,
            total_sales=Decimal("500"),
            closing=25,
            updated_by=self.manager,
        )
        for back in (1, 2):
            ShelfManualReportEntry.objects.create(
                shelf_item=regular,
                shop=self.shop,
                report_date=today - timedelta(days=back),
                purchases=0,
                usage=1,
                total_sales=0,
                closing=0,
                updated_by=self.manager,
            )
        ShelfManualReportEntry.objects.create(
            shelf_item=untouched,
            shop=self.shop,
            report_date=today,
            purchases=0,
            usage=0,
            total_sales=0,
            closing=0,
            updated_by=self.manager,
        )
        page = self.client.get(self._page_url())
        rows = page.context["manual_report"]["rows"]
        by_id = {row["id"]: row for row in rows}
        ids = [row["id"] for row in rows]
        # Input today leads; the commonly-input item ranks above the
        # saved-but-untouched line despite sorting later by name.
        self.assertEqual(ids[0], shelf.pk)
        self.assertLess(ids.index(regular.pk), ids.index(untouched.pk))
        self.assertTrue(by_id[shelf.pk]["has_input"])
        self.assertFalse(by_id[regular.pk]["has_input"])
        self.assertFalse(by_id[untouched.pk]["has_input"])
        self.assertEqual(by_id[regular.pk]["input_days"], 2)
        # Only the input row renders the ✓ tick.
        self.assertEqual(page.content.count(b'manual-report-saved'), 1)

    def test_manual_report_expected_sheet_uses_recorded_stock_in(self):
        shelf = self._stocked_shelf()
        page = self.client.get(self._page_url(sheet="expected"))
        self.assertEqual(page.status_code, 200)
        row = [
            row
            for row in page.context["manual_report"]["rows"]
            if row["id"] == shelf.pk
        ][0]
        self.assertEqual(row["expected"], Decimal("10"))
        self.assertEqual(row["total_expected"], Decimal("30"))

    def test_manual_report_usage_prefills_from_linked_item_sales(self):
        """Linked portion targets turn the day's item sales into the
        shelf item's expected usage — sold qty ÷ portions per unit."""
        from items.models import ShelfItemPortionTarget
        from shops.models import (
            ShopPaymentMethod,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptLine,
            ShopReceiptStatus,
        )

        shelf = self._stocked_shelf()
        item = Item.objects.create(
            name="BEEF BIRYANI",
            category="MEALS",
            minimum_selling_price=Decimal("200"),
            shop_price=Decimal("250"),
        )
        ShelfItemPortionTarget.objects.create(
            shelf_item=shelf, item=item, portions=4, position=0
        )
        receipt = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="MR-SALE-1",
            kind=ShopReceiptKind.SALE,
            payment_method=ShopPaymentMethod.CASH,
            subtotal=Decimal("2500"),
            total=Decimal("2500"),
            amount_paid=Decimal("2500"),
            cash_amount=Decimal("2500"),
            status=ShopReceiptStatus.CONFIRMED,
            created_by=self.manager,
        )
        ShopReceiptLine.objects.create(
            receipt=receipt,
            item=item,
            item_name=item.name,
            quantity=10,
            unit_price=Decimal("250"),
            line_total=Decimal("2500"),
        )
        page = self.client.get(self._page_url())
        row = [
            row
            for row in page.context["manual_report"]["rows"]
            if row["id"] == shelf.pk
        ][0]
        # 10 sold ÷ 4 portions per shelf unit = 2.5 expected used.
        self.assertEqual(row["expected_usage"], Decimal("2.500"))
        self.assertEqual(row["usage"], Decimal("2.500"))
        self.assertIn("BEEF BIRYANI", row["usage_hint"])

        # A saved line keeps the typed figure — the sales math only
        # prefills rows that have never been saved.
        from django.utils import timezone

        from items.models import ShelfManualReportEntry

        ShelfManualReportEntry.objects.create(
            shelf_item=shelf,
            shop=self.shop,
            report_date=timezone.localdate(),
            purchases=0,
            usage=1,
            total_sales=0,
            closing=0,
            updated_by=self.manager,
        )
        page = self.client.get(self._page_url())
        row = [
            row
            for row in page.context["manual_report"]["rows"]
            if row["id"] == shelf.pk
        ][0]
        self.assertEqual(row["usage"], Decimal("1"))
        self.assertEqual(row["expected_usage"], Decimal("2.500"))

    def test_usage_report_page_and_sidebar_link(self):
        """mode=usage-report&tab=shelf renders the system-autofilled
        usage sheet; the shelf report's sidebar links to it."""
        from items.models import ShelfItemPortionTarget
        from shops.models import (
            ShopPaymentMethod,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptLine,
            ShopReceiptStatus,
        )

        shelf = self._stocked_shelf()  # 20 registered yesterday + 10 in
        item = Item.objects.create(
            name="BEEF BIRYANI",
            category="MEALS",
            minimum_selling_price=Decimal("200"),
            shop_price=Decimal("250"),
        )
        ShelfItemPortionTarget.objects.create(
            shelf_item=shelf, item=item, portions=4, position=0
        )
        shelf.portions_per_unit = Decimal("4")
        shelf.save(update_fields=["portions_per_unit"])
        receipt = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="UR-SALE-1",
            kind=ShopReceiptKind.SALE,
            payment_method=ShopPaymentMethod.CASH,
            subtotal=Decimal("2500"),
            total=Decimal("2500"),
            amount_paid=Decimal("2500"),
            cash_amount=Decimal("2500"),
            status=ShopReceiptStatus.CONFIRMED,
            created_by=self.manager,
        )
        ShopReceiptLine.objects.create(
            receipt=receipt,
            item=item,
            item_name=item.name,
            quantity=10,
            unit_price=Decimal("250"),
            line_total=Decimal("2500"),
        )
        # One unit stocked out by hand + two traded out →
        # Difference = (1 + 2) − 2.5 = 0.5.
        from items.shelf_stock_services import record_shelf_movement

        record_shelf_movement(
            shop=self.shop,
            shelf_item_id=shelf.pk,
            mode="out",
            qty="1",
            reason="waste",
            actor=self.manager,
        )
        record_shelf_movement(
            shop=self.shop,
            shelf_item_id=shelf.pk,
            mode="out",
            qty="2",
            reason="trade_out",
            actor=self.manager,
        )

        page = self.client.get(
            f"{self.url}?mode=usage-report&tab=shelf&shop_id={self.shop.pk}"
        )
        self.assertEqual(page.status_code, 200)
        report = page.context["usage_report"]
        row = [
            row for row in report["rows"] if row["id"] == shelf.pk
        ][0]
        self.assertEqual(row["opening"], Decimal("20"))
        self.assertEqual(row["in_qty"], Decimal("10"))
        self.assertEqual(row["usage"], Decimal("2.500"))
        self.assertEqual(row["out_qty"], Decimal("1"))
        self.assertEqual(row["trade_qty"], Decimal("2"))
        self.assertEqual(row["closing"], Decimal("27"))
        self.assertEqual(row["difference"], Decimal("0.500"))
        self.assertEqual(report["totals"]["trade_out_display"], "2")
        self.assertContains(page, "BEEF BIRYANI")

        # The shelf report's focused sidebar carries the link.
        report_page = self.client.get(
            f"{self.url}?mode=report&tab=shelf&shop_id={self.shop.pk}"
        )
        self.assertContains(
            report_page, "mode=usage-report", status_code=200
        )

    def test_manual_report_saved_list_shows_saved_days(self):
        from django.utils import timezone

        from items.models import ShelfManualReportEntry

        shelf = self._stocked_shelf()
        today = timezone.localdate()
        ShelfManualReportEntry.objects.create(
            shelf_item=shelf,
            shop=self.shop,
            report_date=today,
            purchases=10,
            usage=5,
            total_sales=Decimal("500"),
            closing=23,
            updated_by=self.manager,
        )
        page = self.client.get(self._page_url(list="saved"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Saved daily reports")
        self.assertContains(page, "MANUAL SHELF SHOP")
        # The saved day links back into the sheet for that shop/day.
        self.assertContains(
            page,
            f"shop_id={self.shop.pk}&amp;date={today.isoformat()}",
        )

    def test_manual_report_sidebar_is_focused(self):
        # The manual report sidebar keeps only the sheet + saved-days links —
        # the full shelf stock menu stays on the other stock pages.
        page = self.client.get(self._page_url())
        self.assertContains(page, "Saved daily reports")
        self.assertContains(page, "list=saved")
        self.assertNotContains(page, "Shelf stock movement")
        self.assertNotContains(page, "Shelf stock settings")

    def test_manual_report_opening_cells_render_locked(self):
        shelf = self._stocked_shelf()
        page = self.client.get(self._page_url())
        self.assertContains(page, "data-opening-unlock")
        self.assertContains(page, f'name="opening-{shelf.pk}"')
        # Locked until the header is clicked five times — the input ships
        # disabled so the value never posts.
        self.assertContains(page, "data-manual-opening")

    def test_manual_report_opening_override_saves_and_drives_totals(self):
        from django.utils import timezone

        from items.models import ShelfManualReportEntry

        shelf = self._stocked_shelf()
        today = timezone.localdate()
        response = self.client.post(
            self._page_url(),
            {
                "date": today.isoformat(),
                "sheet": "purchases",
                f"opening-{shelf.pk}": "25",
                f"purchases-{shelf.pk}": "10",
                f"usage-{shelf.pk}": "5",
                f"sales-{shelf.pk}": "500",
                f"closing-{shelf.pk}": "30",
            },
        )
        self.assertEqual(response.status_code, 302)
        entry = ShelfManualReportEntry.objects.get(shelf_item=shelf)
        self.assertEqual(entry.opening, Decimal("25"))
        # Opening override wins over the system balance (20): the row and
        # variation (25 + 10 − 5 − 30 = 0) follow the saved figure.
        page = self.client.get(self._page_url())
        row = [
            row
            for row in page.context["manual_report"]["rows"]
            if row["id"] == shelf.pk
        ][0]
        self.assertEqual(row["opening"], Decimal("25"))
        self.assertTrue(row["opening_overridden"])
        self.assertEqual(row["system_opening"], Decimal("20"))
        self.assertEqual(row["variation_purchases"], Decimal("0"))

    def test_manual_report_opening_override_survives_locked_save(self):
        from django.utils import timezone

        from items.models import ShelfManualReportEntry

        shelf = self._stocked_shelf()
        today = timezone.localdate()
        ShelfManualReportEntry.objects.create(
            shelf_item=shelf,
            shop=self.shop,
            report_date=today,
            opening=Decimal("25"),
            purchases=10,
            usage=5,
            total_sales=Decimal("500"),
            closing=23,
            updated_by=self.manager,
        )
        # Saving without the opening input posted (locked column) must not
        # wipe the stored override.
        self.client.post(
            self._page_url(),
            {
                "date": today.isoformat(),
                "sheet": "purchases",
                f"purchases-{shelf.pk}": "10",
                f"usage-{shelf.pk}": "6",
                f"sales-{shelf.pk}": "500",
                f"closing-{shelf.pk}": "23",
            },
        )
        entry = ShelfManualReportEntry.objects.get(shelf_item=shelf)
        self.assertEqual(entry.opening, Decimal("25"))
        # And a blank posted opening clears the override back to system.
        self.client.post(
            self._page_url(),
            {
                "date": today.isoformat(),
                "sheet": "purchases",
                f"opening-{shelf.pk}": "",
                f"purchases-{shelf.pk}": "10",
                f"usage-{shelf.pk}": "6",
                f"sales-{shelf.pk}": "500",
                f"closing-{shelf.pk}": "23",
            },
        )
        entry.refresh_from_db()
        self.assertIsNone(entry.opening)

    def test_manual_report_post_requires_shelf_stock_permission(self):
        from django.utils import timezone

        from employees.models import EmployeeModulePermission
        from items.models import ShelfManualReportEntry

        shelf = self._stocked_shelf()
        EmployeeModulePermission.objects.create(
            employee=self.manager,
            module_slug="my-shop",
            submodule_slug="shelf_stock",
            allowed=False,
        )
        self.client.post(
            self._page_url(),
            {
                "date": timezone.localdate().isoformat(),
                f"purchases-{shelf.pk}": "9",
                f"usage-{shelf.pk}": "1",
                f"sales-{shelf.pk}": "0",
                f"closing-{shelf.pk}": "28",
            },
        )
        self.assertFalse(
            ShelfManualReportEntry.objects.filter(shelf_item=shelf).exists()
        )

    def _approver(self, employee_id="910011", password="approver-pass"):
        user = User.objects.create_user(
            username=employee_id, password=password, is_active=True
        )
        return EmployeeProfile.objects.create(
            user=user,
            employee_id=employee_id,
            phone_country_code="+254",
            phone_number="700000011",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.EMPLOYEE,
        )

    def _approve_post(self, approver_id, password, **extra):
        from django.utils import timezone

        payload = {
            "manual_action": "approve",
            "shop_id": self.shop.pk,
            "date": timezone.localdate().isoformat(),
            "sheet": "purchases",
            "approver_id": approver_id,
            "approver_password": password,
        }
        payload.update(extra)
        return self.client.post(self._page_url(), payload)

    def test_manual_report_print_requires_approval(self):
        self._stocked_shelf()
        response = self.client.get(self._page_url(print="1", paper="a4"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("approve=1", response["Location"])
        response = self.client.get(self._page_url(download="1"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("approve=1", response["Location"])

    def test_manual_report_approve_needs_a_saved_line(self):
        from items.models import ShelfManualReportApproval

        self._stocked_shelf()
        self._approver()
        response = self._approve_post("910011", "approver-pass")
        self.assertEqual(response.status_code, 302)
        # Nothing saved → nothing to approve.
        self.assertNotIn("approved=1", response["Location"])
        self.assertFalse(ShelfManualReportApproval.objects.exists())

    def test_manual_report_approve_then_print_and_pdf(self):
        from items.models import ShelfManualReportApproval

        self._saved_day()
        # A second, unsaved shelf item must stay off the approved report —
        # the document lists the day's affected (saved) items only.
        ShelfItem.objects.create(shop=self.shop, name="Extras", unit="pcs")
        approver = self._approver()
        response = self._approve_post("910011", "approver-pass")
        self.assertEqual(response.status_code, 302)
        self.assertIn("approved=1", response["Location"])
        approval = ShelfManualReportApproval.objects.get(shop=self.shop)
        self.assertEqual(approval.approved_by, approver)
        self.assertEqual(approval.requested_by, self.manager)
        self.assertEqual(approval.sheet, "purchases")
        # The frozen document: one saved item + the Total row.
        self.assertEqual(approval.payload["item_count"], 1)
        self.assertEqual(len(approval.payload["rows"]), 2)
        self.assertNotIn(
            "Extras", [row[0] for row in approval.payload["rows"]]
        )

        page = self.client.get(self._page_url(print="1", paper="a4"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Manual shelf report")
        self.assertContains(page, "Crates")
        self.assertContains(page, "Approved by")
        self.assertNotContains(page, "Extras")

        pdf = self.client.get(self._page_url(download="1"))
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.assertIn("manual-report", pdf["Content-Disposition"])

    def test_manual_report_approve_rejects_self_and_bad_credentials(self):
        from items.models import ShelfManualReportApproval

        self._saved_day()
        self._approver()
        # The requesting employee can't approve their own report.
        response = self._approve_post("830055", "store-pass")
        self.assertEqual(response.status_code, 302)
        self.assertIn("approve=1", response["Location"])
        self.assertFalse(ShelfManualReportApproval.objects.exists())
        # Wrong password doesn't approve either.
        self._approve_post("910011", "not-the-pass")
        self.assertFalse(ShelfManualReportApproval.objects.exists())
        # Inactive employees can't approve.
        suspended = self._approver(
            employee_id="910022", password="susp-pass"
        )
        suspended.status = EmployeeStatus.SUSPENDED
        suspended.save()
        self._approve_post("910022", "susp-pass")
        self.assertFalse(ShelfManualReportApproval.objects.exists())

    def test_manual_report_approval_freezes_the_sheet(self):
        """Edits after approval don't leak into the printed document."""
        from django.utils import timezone

        from items.models import (
            ShelfManualReportApproval,
            ShelfManualReportEntry,
        )

        shelf, today, entry = self._saved_day()
        self._approver()
        self._approve_post("910011", "approver-pass")
        approval = ShelfManualReportApproval.objects.get(shop=self.shop)
        crates_row = next(
            row for row in approval.payload["rows"] if "Crates" in row[0]
        )
        # Closing column is the last cell — the saved 23 at approve time.
        self.assertEqual(crates_row[-1], "23")

        # A later save changes the sheet…
        self.client.post(
            self._page_url(),
            {
                "date": today.isoformat(),
                "sheet": "purchases",
                f"purchases-{shelf.pk}": "10",
                f"usage-{shelf.pk}": "4",
                f"sales-{shelf.pk}": "500",
                f"closing-{shelf.pk}": "26",
            },
        )
        self.assertEqual(
            ShelfManualReportEntry.objects.get(
                shelf_item=shelf
            ).closing,
            Decimal("26"),
        )
        # …but the approved snapshot still prints the frozen figures.
        approval.refresh_from_db()
        crates_row = next(
            row for row in approval.payload["rows"] if "Crates" in row[0]
        )
        self.assertEqual(crates_row[-1], "23")
        page = self.client.get(self._page_url(print="1", paper="a4"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Crates")

    def _saved_day(self, **fields):
        from django.utils import timezone

        from items.models import ShelfManualReportEntry

        shelf = self._stocked_shelf()
        today = timezone.localdate()
        defaults = {
            "shelf_item": shelf,
            "shop": self.shop,
            "report_date": today,
            "purchases": 10,
            "usage": 5,
            "total_sales": Decimal("500"),
            "closing": 23,
            "updated_by": self.manager,
        }
        defaults.update(fields)
        entry = ShelfManualReportEntry.objects.create(**defaults)
        return shelf, today, entry

    def test_manual_report_saved_view_edit_mode(self):
        """The report view edits saved lines at ?view=1&edit=1; the
        legacy archive &edit=<key> link forwards there."""
        shelf, today, _ = self._saved_day()
        legacy = self.client.get(
            self._page_url(list="saved")
            + f"&edit={self.shop.pk}-{today.isoformat()}"
        )
        self.assertEqual(legacy.status_code, 302)
        self.assertIn("view=1", legacy["Location"])
        self.assertIn("edit=1", legacy["Location"])

        edit_url = (
            self._page_url(list="saved")
            + f"&date={today.isoformat()}&view=1&edit=1"
        )
        page = self.client.get(edit_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, f'name="usage-{shelf.pk}"')
        self.assertContains(page, "Editing saved lines")
        # Items without a saved line stay out of the editor.
        unsaved = ShelfItem.objects.create(
            shop=self.shop, name="Extras", unit="pcs"
        )
        page = self.client.get(edit_url)
        self.assertNotContains(page, f'name="usage-{unsaved.pk}"')

    def test_manual_report_saved_view_edit_saves(self):
        shelf, today, entry = self._saved_day()
        response = self.client.post(
            self._page_url(list="saved")
            + f"&date={today.isoformat()}&view=1&edit=1",
            {
                "date": today.isoformat(),
                f"purchases-{shelf.pk}": "12",
                f"usage-{shelf.pk}": "6",
                f"sales-{shelf.pk}": "600",
                f"closing-{shelf.pk}": "26",
            },
        )
        self.assertEqual(response.status_code, 302)
        # Saving lands back on the read-only report view.
        self.assertIn("view=1", response["Location"])
        self.assertNotIn("edit=1", response["Location"])
        entry.refresh_from_db()
        self.assertEqual(entry.purchases, Decimal("12"))
        self.assertEqual(entry.usage, Decimal("6"))
        self.assertEqual(entry.total_sales, Decimal("600"))
        self.assertEqual(entry.closing, Decimal("26"))

    def test_manual_report_saved_day_view_page(self):
        """?view=1 opens the saved day as a read-only report page."""
        shelf, today, _entry = self._saved_day()
        # A second saved line with no movement — opening carries to
        # closing untouched, so it sinks below the moved line.
        still = ShelfItem.objects.create(
            shop=self.shop, name="Static", unit="pcs", quantity=0
        )
        from items.models import ShelfManualReportEntry

        ShelfManualReportEntry.objects.create(
            shelf_item=still,
            shop=self.shop,
            report_date=today,
            purchases=0,
            usage=0,
            total_sales=0,
            closing=0,
            updated_by=self.manager,
        )
        view_url = (
            self._page_url(list="saved")
            + f"&date={today.isoformat()}&view=1"
        )
        page = self.client.get(view_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Saved daily report")
        self.assertContains(page, "MANUAL SHELF SHOP")
        self.assertContains(page, "Crates")
        self.assertContains(page, "Awaiting approval")
        # Saved lines only + computed totals (opening 20 + purchases 10
        # − usage 5 − closing 23 = +2 variation).
        self.assertContains(page, "+2")
        # Moved lines group on top of the no-movement lines.
        self.assertEqual(page.context["view_moved"], 1)
        groups = page.context["view_groups"]
        self.assertEqual([g["label"] for g in groups],
                         ["Stock moved", "No movement"])
        self.assertEqual(groups[0]["rows"][0]["name"], "Crates")
        self.assertEqual(groups[1]["rows"][0]["name"], "Static")
        self.assertContains(page, "Stock moved")
        self.assertContains(page, "No movement")
        # The archive row links into the report view.
        archive = self.client.get(self._page_url(list="saved"))
        self.assertContains(archive, "view=1")

    def test_manual_report_saved_day_redate(self):
        """manual_action=redate moves the saved day (and its approval)."""
        from datetime import timedelta

        from items.models import (
            ShelfManualReportApproval,
            ShelfManualReportEntry,
        )

        _shelf, today, entry = self._saved_day()
        approver = self._approver()
        approval = ShelfManualReportApproval.objects.create(
            shop=self.shop,
            report_date=today,
            sheet="purchases",
            payload={
                "period_label": f"{today:%d %b %Y}",
                "approved_by": approver.employee_id,
            },
            approved_by=approver,
        )
        new_date = today - timedelta(days=2)
        response = self.client.post(
            self._page_url(list="saved") + "&view=1",
            {
                "manual_action": "redate",
                "date": today.isoformat(),
                "new_date": new_date.isoformat(),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"date={new_date.isoformat()}", response["Location"])
        self.assertIn("view=1", response["Location"])
        entry.refresh_from_db()
        self.assertEqual(entry.report_date, new_date)
        approval.refresh_from_db()
        self.assertEqual(approval.report_date, new_date)
        self.assertEqual(
            approval.payload["period_label"], f"{new_date:%d %b %Y}"
        )

    def test_manual_report_saved_day_redate_conflict(self):
        """Moving onto a day that already has saved lines is rejected."""
        from datetime import timedelta

        from items.models import ShelfManualReportEntry

        shelf, today, entry = self._saved_day()
        other = today - timedelta(days=3)
        ShelfManualReportEntry.objects.create(
            shelf_item=shelf,
            shop=self.shop,
            report_date=other,
            purchases=1,
            usage=0,
            total_sales=0,
            closing=1,
        )
        response = self.client.post(
            self._page_url(list="saved") + "&view=1",
            {
                "manual_action": "redate",
                "date": today.isoformat(),
                "new_date": other.isoformat(),
            },
        )
        self.assertEqual(response.status_code, 302)
        entry.refresh_from_db()
        self.assertEqual(entry.report_date, today)

    def test_manual_report_saved_day_view_ignores_unsaved_day(self):
        """?view=1 on a day with no saved lines returns to the archive."""
        self._stocked_shelf()
        from django.utils import timezone

        response = self.client.get(
            self._page_url(list="saved")
            + f"&date={timezone.localdate().isoformat()}&view=1"
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("list=saved", response["Location"])

    def test_manual_report_saved_edit_ignores_unsaved_day(self):
        self._stocked_shelf()
        from django.utils import timezone

        # The legacy &edit= link forwards to the report view...
        legacy = self.client.get(
            self._page_url(list="saved")
            + f"&edit={self.shop.pk}-{timezone.localdate().isoformat()}"
        )
        self.assertEqual(legacy.status_code, 302)
        # ...which falls back to the archive — nothing saved to edit.
        page = self.client.get(legacy["Location"])
        self.assertEqual(page.status_code, 302)
        self.assertIn("list=saved", page["Location"])

    def test_manual_report_saved_list_approve_and_share(self):
        """The archive row offers approve → print/PDF/WhatsApp."""
        from items.models import ShelfManualReportApproval

        _shelf, today, _entry = self._saved_day()
        self._approver()

        # Before approval: share affordance, no badge.
        page = self.client.get(self._page_url(list="saved"))
        self.assertContains(page, "data-saved-share")
        self.assertNotContains(page, "manual-report-approved-badge")

        # Approving from the archive returns there with the day flagged.
        response = self._approve_post(
            "910011",
            "approver-pass",
            list="saved",
            filter_shop_id=str(self.shop.pk),
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("list=saved", response["Location"])
        self.assertIn(
            f"approved_day={self.shop.pk}-{today.isoformat()}",
            response["Location"],
        )
        self.assertTrue(
            ShelfManualReportApproval.objects.filter(
                shop=self.shop, report_date=today
            ).exists()
        )

        # The row now carries the badge + the share urls.
        page = self.client.get(self._page_url(list="saved"))
        self.assertContains(page, "manual-report-approved-badge")
        self.assertContains(page, "data-print-url")
        self.assertContains(page, "data-pdf-url")
