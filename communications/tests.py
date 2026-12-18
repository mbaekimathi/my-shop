from django.test import SimpleTestCase, TestCase, override_settings

from shops.services import update_twilio_settings


class FakeJsonResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TwilioNumberTests(SimpleTestCase):
    def test_e164_kenya_and_international(self):
        from communications.twilio import _e164

        self.assertEqual(_e164("0712345678"), "+254712345678")
        self.assertEqual(_e164("+14155552671"), "+14155552671")
        self.assertEqual(_e164("whatsapp:+14155238886"), "+14155238886")

    def test_whatsapp_lid_is_detected(self):
        from communications.twilio import _looks_like_wa_lid, _strip_whatsapp_prefix

        self.assertTrue(_looks_like_wa_lid("KE.1033669479277157"))
        self.assertTrue(_looks_like_wa_lid("whatsapp:KE.1033669479277157"))
        self.assertFalse(_looks_like_wa_lid("+254795606115"))
        self.assertEqual(
            _strip_whatsapp_prefix("254795606115@c.us"),
            "254795606115",
        )

    def test_fake_message_sids_are_not_twilio_sids(self):
        from communications.twilio import is_twilio_message_sid

        self.assertTrue(is_twilio_message_sid("SM" + "a" * 32))
        self.assertTrue(is_twilio_message_sid("MM" + "b" * 32))
        self.assertFalse(is_twilio_message_sid("SM_FAKE_142570218000000"))
        self.assertFalse(is_twilio_message_sid("SMTESTREAD1"))
        self.assertFalse(is_twilio_message_sid(""))

    def test_fetch_skips_fake_message_sids(self):
        from unittest.mock import patch

        from communications.twilio import fetch_twilio_message

        with patch("communications.twilio.urlopen") as mocked:
            self.assertIsNone(
                fetch_twilio_message(
                    "ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                    "token",
                    "SM_FAKE_142570218000000",
                )
            )
            mocked.assert_not_called()


class TwilioDeliverySyncTests(TestCase):
    def test_sync_skips_fake_sids_and_updates_real_ones(self):
        from unittest.mock import patch

        from communications.constants import CAMPAIGN_QUEUED, MSG_SENT
        from communications.models import BroadcastCampaign, OutboundMessage
        from communications.twilio import sync_outbound_delivery_status
        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
        from django.contrib.auth.models import User

        user = User.objects.create_user(
            username="860099",
            password="wa-sync",
            email="wa-sync@test.local",
            is_active=True,
        )
        it = EmployeeProfile.objects.create(
            user=user,
            employee_id="860099",
            phone_country_code="+254",
            phone_number="700000999",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        campaign = BroadcastCampaign.objects.create(
            created_by=it,
            body_template="Hi",
            status=CAMPAIGN_QUEUED,
            recipient_count=2,
        )
        fake = OutboundMessage.objects.create(
            campaign=campaign,
            client_name="FAKE",
            phone="254700000001",
            body="Hi",
            status=MSG_SENT,
            wa_message_id="SM_FAKE_142570218000000",
        )
        real_sid = "SM" + "c" * 32
        real = OutboundMessage.objects.create(
            campaign=campaign,
            client_name="REAL",
            phone="254700000002",
            body="Hi",
            status=MSG_SENT,
            wa_message_id=real_sid,
        )

        class DeliveredResponse:
            def read(self):
                return b'{"status":"delivered"}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch("communications.twilio.urlopen", return_value=DeliveredResponse()):
            updated = sync_outbound_delivery_status(force=True)
        self.assertEqual(updated, 1)
        fake.refresh_from_db()
        real.refresh_from_db()
        self.assertIsNone(fake.delivered_at)
        self.assertIsNotNone(real.delivered_at)
        self.assertEqual(fake.provider_status, "local")

    def test_sync_marks_twilio_404_and_does_not_retry(self):
        from io import BytesIO
        from unittest.mock import patch
        from urllib.error import HTTPError

        from django.contrib.auth.models import User
        from django.core.cache import cache

        from communications.constants import CAMPAIGN_QUEUED, MSG_SENT
        from communications.models import BroadcastCampaign, OutboundMessage
        from communications.twilio import sync_outbound_delivery_status
        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus

        cache.clear()
        user = User.objects.create_user(
            username="860098",
            password="wa-404",
            email="wa-404@test.local",
            is_active=True,
        )
        it = EmployeeProfile.objects.create(
            user=user,
            employee_id="860098",
            phone_country_code="+254",
            phone_number="700000998",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        campaign = BroadcastCampaign.objects.create(
            created_by=it,
            body_template="Hi",
            status=CAMPAIGN_QUEUED,
            recipient_count=1,
        )
        sid = "SM" + "d" * 32
        row = OutboundMessage.objects.create(
            campaign=campaign,
            client_name="GONE",
            phone="254700000003",
            body="Hi",
            status=MSG_SENT,
            wa_message_id=sid,
        )

        def fake_urlopen(request, timeout=15):
            raise HTTPError(request.full_url, 404, "Not Found", hdrs=None, fp=BytesIO())

        with patch("communications.twilio.urlopen", side_effect=fake_urlopen) as mocked:
            self.assertEqual(sync_outbound_delivery_status(force=True), 0)
            self.assertEqual(mocked.call_count, 1)
            row.refresh_from_db()
            self.assertEqual(row.provider_status, "missing")
            self.assertEqual(sync_outbound_delivery_status(force=True), 0)
            self.assertEqual(mocked.call_count, 1)

    def test_sync_cooldown_skips_repeat_fetch(self):
        from unittest.mock import patch

        from django.contrib.auth.models import User
        from django.core.cache import cache

        from communications.constants import CAMPAIGN_QUEUED, MSG_SENT
        from communications.models import BroadcastCampaign, OutboundMessage
        from communications.twilio import sync_outbound_delivery_status
        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus

        cache.clear()
        user = User.objects.create_user(
            username="860097",
            password="wa-cool",
            email="wa-cool@test.local",
            is_active=True,
        )
        it = EmployeeProfile.objects.create(
            user=user,
            employee_id="860097",
            phone_country_code="+254",
            phone_number="700000997",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        campaign = BroadcastCampaign.objects.create(
            created_by=it,
            body_template="Hi",
            status=CAMPAIGN_QUEUED,
            recipient_count=1,
        )
        OutboundMessage.objects.create(
            campaign=campaign,
            client_name="REAL",
            phone="254700000004",
            body="Hi",
            status=MSG_SENT,
            wa_message_id="SM" + "e" * 32,
        )
        with patch("communications.twilio.urlopen") as mocked:
            mocked.return_value.__enter__.return_value.read.return_value = b'{"status":"queued"}'
            sync_outbound_delivery_status()
            self.assertEqual(mocked.call_count, 1)
            self.assertEqual(sync_outbound_delivery_status(), 0)
            self.assertEqual(mocked.call_count, 1)


class TwilioSendChannelTests(TestCase):
    def test_geo_permission_error_is_explained(self):
        from communications.twilio import friendly_send_error, is_retryable_error

        raw = (
            "Permission to send an SMS has not been enabled for the region "
            "indicated by the 'To' number: +254795606115 (21408)"
        )
        self.assertFalse(is_retryable_error(raw))
        text = friendly_send_error(raw)
        self.assertIn("WhatsApp", text)
        self.assertIn("21408", text)

    def test_send_uses_whatsapp_not_sms(self):
        from unittest.mock import patch
        from urllib.parse import parse_qs

        from communications.twilio import send_whatsapp_message

        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
            whatsapp_from="",
        )

        class FakeResponse:
            def read(self):
                return b'{"sid":"SMWHATSAPP1","status":"queued"}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        captured = {}

        def fake_urlopen(request, timeout=30):
            url = request.full_url
            if "/Messages/" in url and not url.endswith("Messages.json"):
                class DeliveredResponse:
                    def read(self):
                        return b'{"sid":"SMWHATSAPP1","status":"delivered"}'

                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        return False

                return DeliveredResponse()
            captured["body"] = parse_qs(request.data.decode("utf-8"))
            return FakeResponse()

        with patch("communications.twilio.urlopen", fake_urlopen), patch(
            "communications.twilio.time.sleep"
        ):
            result = send_whatsapp_message(phone="0795606115", text="Hi Kim")
        self.assertTrue(result["ok"])
        self.assertEqual(captured["body"]["To"], ["whatsapp:+254795606115"])
        self.assertEqual(captured["body"]["From"], ["whatsapp:+14155552671"])

    def test_localhost_media_url_is_not_sent(self):
        from unittest.mock import patch
        from urllib.parse import parse_qs

        from communications.twilio import is_twilio_fetchable_url, send_whatsapp_message

        self.assertFalse(is_twilio_fetchable_url("http://localhost:8000/media/a.jpg"))
        self.assertFalse(is_twilio_fetchable_url("http://127.0.0.1/media/a.jpg"))
        self.assertTrue(is_twilio_fetchable_url("https://cdn.example.com/a.jpg"))

        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
            whatsapp_from="",
        )

        class FakeResponse:
            def read(self):
                return b'{"sid":"SMTEXT1","status":"queued"}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        captured = {}

        def fake_urlopen(request, timeout=30):
            captured["body"] = parse_qs(request.data.decode("utf-8"))
            return FakeResponse()

        with patch("communications.twilio.urlopen", fake_urlopen), patch(
            "communications.twilio.time.sleep"
        ):
            result = send_whatsapp_message(
                phone="0795606115",
                text="PIXEL 9",
                media_path="http://localhost:8000/media/items/pixel.jpg",
            )
        self.assertTrue(result["ok"])
        self.assertNotIn("MediaUrl", captured["body"])

    def test_invalid_media_retries_text_only(self):
        from io import BytesIO
        from unittest.mock import patch
        from urllib.error import HTTPError
        from urllib.parse import parse_qs

        from communications.twilio import (
            friendly_send_error,
            is_retryable_error,
            send_whatsapp_message,
        )

        self.assertIn("photo", friendly_send_error("Invalid media URL(s) (21620)").lower())
        self.assertFalse(is_retryable_error("Invalid media URL(s) (21620)"))

        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
            whatsapp_from="",
        )

        class FakeResponse:
            def read(self):
                return b'{"sid":"SMTEXT2","status":"queued"}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        calls = []

        def fake_urlopen(request, timeout=30):
            body = parse_qs(request.data.decode("utf-8"))
            calls.append(body)
            if body.get("MediaUrl"):
                raise HTTPError(
                    request.full_url,
                    400,
                    "Bad Request",
                    hdrs=None,
                    fp=BytesIO(b'{"code":21620,"message":"Invalid media URL(s)"}'),
                )
            return FakeResponse()

        with patch("communications.twilio.urlopen", fake_urlopen), patch(
            "communications.twilio.time.sleep"
        ):
            result = send_whatsapp_message(
                phone="0795606115",
                text="PIXEL 9",
                media_path="https://example.com/missing.jpg",
            )
        self.assertTrue(result["ok"])
        self.assertEqual(len(calls), 2)
        self.assertIn("MediaUrl", calls[0])
        self.assertNotIn("MediaUrl", calls[1])

    def test_sandbox_join_info_builds_phrase(self):
        from communications.twilio import friendly_send_error, sandbox_join_info

        row = update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            whatsapp_from="whatsapp:+14155238886",
            from_number="+14155552671",
            join_code="happy-tiger",
        )
        info = sandbox_join_info(row)
        self.assertEqual(info["phrase"], "join happy-tiger")
        self.assertIn("join%20happy-tiger", info["wa_link"])
        self.assertIn("join happy-tiger", friendly_send_error("63015"))

    def test_send_fails_when_sandbox_not_joined(self):
        from unittest.mock import patch

        from communications.twilio import send_whatsapp_message

        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            whatsapp_from="whatsapp:+14155238886",
            from_number="+14155552671",
        )

        class FakeResponse:
            def __init__(self, body):
                self._body = body

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        fail_sid = "SM" + "a" * 32

        def fake_urlopen(request, timeout=30):
            url = request.full_url
            if url.endswith("Messages.json") and request.method == "POST":
                return FakeResponse(
                    f'{{"sid":"{fail_sid}","status":"queued"}}'.encode("ascii")
                )
            if fail_sid in url:
                return FakeResponse(
                    f'{{"sid":"{fail_sid}","status":"failed","error_code":63015,"error_message":null}}'.encode(
                        "ascii"
                    )
                )
            return FakeResponse(b'{"messages":[]}')

        with patch("communications.twilio.urlopen", fake_urlopen), patch(
            "communications.twilio.time.sleep"
        ):
            result = send_whatsapp_message(phone="0795606115", text="Hi Kim")
        self.assertFalse(result["ok"])
        self.assertIn("sandbox", result["error"].lower())


class TwilioSettingsTests(TestCase):
    def test_save_twilio_credentials(self):
        row = update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
            whatsapp_from="",
        )
        self.assertTrue(row.has_twilio_credentials())
        self.assertEqual(row.twilio_account_sid, "ACtest")
        self.assertEqual(row.twilio_from_number, "+14155552671")


class SmsSettingsPageTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
        from shops.services import _invalidate_communications_settings_cache

        _invalidate_communications_settings_cache()
        self.user = User.objects.create_user(
            username="860022",
            password="sms-page",
            email="sms-page@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860022",
            phone_country_code="+254",
            phone_number="700000022",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )

    def test_sms_settings_page(self):
        self.client.force_login(self.user)
        response = self.client.get("/it-support/settings/sms/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "SMS settings")
        self.assertContains(response, "Sender ID")
        self.assertContains(response, "Save SMS")
        self.assertContains(response, "Test connection")
        self.assertContains(response, "Not connected")
        self.assertContains(response, "BlessedTexts")
        labels = [item["label"] for item in response.context["page_sidebar"]["primary"]]
        self.assertIn("Twilio settings", labels)
        self.assertIn("SMS settings", labels)
        self.assertIn("WhatsApp settings", labels)

    def test_hub_lists_sms_settings(self):
        self.client.force_login(self.user)
        response = self.client.get("/it-support/settings/communication-settings/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "SMS settings")
        self.assertContains(response, 'href="/it-support/settings/sms/"')

    def test_save_sms_settings(self):
        self.client.force_login(self.user)
        response = self.client.post(
            "/it-support/settings/sms/",
            {
                "action": "save_sms_settings",
                "sms_provider": "custom",
                "sms_api_key": "key-123",
                "sms_api_secret": "secret-123",
                "sms_sender_id": "MYSHOP",
                "sms_api_base_url": "https://sms.example.com",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["has_sms_credentials"])
        self.assertEqual(data["sms_sender_id"], "MYSHOP")

        response = self.client.get("/it-support/settings/sms/")
        self.assertContains(response, "Connected")

    def test_save_sms_settings_requires_sender_id(self):
        self.client.force_login(self.user)
        response = self.client.post(
            "/it-support/settings/sms/",
            {
                "action": "save_sms_settings",
                "sms_provider": "custom",
                "sms_api_key": "key-123",
                "sms_sender_id": "",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])

    def test_sms_connection_test_custom_provider_skips_probe(self):
        self.client.force_login(self.user)
        response = self.client.post(
            "/it-support/settings/sms/",
            {
                "action": "test_sms_connection",
                "sms_provider": "custom",
                "sms_api_key": "key-123",
                "sms_sender_id": "MYSHOP",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertFalse(data["connected"])
        self.assertTrue(data["skipped"])

    def test_save_sms_settings_blessed_texts_checks_balance(self):
        from unittest.mock import patch

        self.client.force_login(self.user)
        with patch(
            "communications.sms.urlopen",
            lambda request, timeout=30: FakeJsonResponse(
                b'{"status_code":"1000","balance":"200"}'
            ),
        ):
            response = self.client.post(
                "/it-support/settings/sms/",
                {
                    "action": "save_sms_settings",
                    "sms_provider": "blessed_texts",
                    "sms_api_key": "bt-key",
                    "sms_sender_id": "23107",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["connected"])
        self.assertIn("200", data["message"])
        self.assertTrue(data["has_sms_credentials"])

    def test_save_sms_settings_blessed_texts_bad_key_blocked(self):
        from unittest.mock import patch

        self.client.force_login(self.user)
        with patch(
            "communications.sms.urlopen",
            lambda request, timeout=30: FakeJsonResponse(
                b'{"status_code":"1002","status_desc":"Invalid API Key"}'
            ),
        ):
            response = self.client.post(
                "/it-support/settings/sms/",
                {
                    "action": "save_sms_settings",
                    "sms_provider": "blessed_texts",
                    "sms_api_key": "bad-key",
                    "sms_sender_id": "23107",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Invalid API Key", response.json()["error"])

    def test_connection_test_blessed_texts_shows_balance(self):
        from unittest.mock import patch

        self.client.force_login(self.user)
        with patch(
            "communications.sms.urlopen",
            lambda request, timeout=30: FakeJsonResponse(
                b'{"status_code":"1000","balance":"350"}'
            ),
        ):
            response = self.client.post(
                "/it-support/settings/sms/",
                {
                    "action": "test_sms_connection",
                    "sms_provider": "blessed_texts",
                    "sms_api_key": "bt-key",
                    "sms_sender_id": "23107",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["connected"])
        self.assertIn("350", data["message"])

    def test_sms_balance_action_returns_credits(self):
        from unittest.mock import patch

        from shops.services import update_sms_settings

        update_sms_settings(
            provider="blessed_texts", api_key="bt-key", sender_id="23107"
        )
        self.client.force_login(self.user)
        with patch(
            "communications.sms.urlopen",
            lambda request, timeout=30: FakeJsonResponse(
                b'{"status_code":"1000","balance":"425"}'
            ),
        ):
            response = self.client.post(
                "/it-support/settings/sms/",
                {"action": "sms_balance"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["connected"])
        self.assertEqual(data["balance"], "425")
        self.assertIn("425 SMS left", data["detail"])
        self.assertEqual(data["sms_provider_label"], "BlessedTexts")
        self.assertEqual(data["sms_sender_id"], "23107")

    def test_sms_settings_page_has_balance_slot_when_connected(self):
        from shops.services import update_sms_settings

        update_sms_settings(
            provider="blessed_texts", api_key="bt-key", sender_id="23107"
        )
        self.client.force_login(self.user)
        response = self.client.get("/it-support/settings/sms/")
        self.assertContains(response, "data-comms-sms-autocheck")
        self.assertContains(response, "data-comms-sms-balance")

    def test_send_sms_blessed_texts(self):
        import json
        from unittest.mock import patch

        from communications.sms import send_sms
        from shops.services import update_sms_settings

        update_sms_settings(
            provider="blessed_texts",
            api_key="bt-key",
            sender_id="23107",
        )
        captured = {}

        def fake_urlopen(request, timeout=30):
            captured["url"] = request.full_url
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return FakeJsonResponse(
                b'[{"status_code":"1000","status_desc":"Success",'
                b'"message_id":"abc123","phone":"254721111111","message_cost":"0.5"}]'
            )

        with patch("communications.sms.urlopen", fake_urlopen):
            result = send_sms(phone="0721111111", message="Hello world!")
        self.assertTrue(result["ok"])
        self.assertEqual(result["messageId"], "abc123")
        self.assertEqual(captured["url"], "https://sms.blessedtexts.com/api/sms/v1/sendsms")
        self.assertEqual(captured["body"]["api_key"], "bt-key")
        self.assertEqual(captured["body"]["sender_id"], "23107")
        self.assertEqual(captured["body"]["phone"], "254721111111")
        self.assertEqual(captured["body"]["message"], "Hello world!")


class WhatsAppAutomationsPageTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
        from shops.models import (
            Client,
            Shop,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )

        self.user = User.objects.create_user(
            username="860011",
            password="wa-auto",
            email="wa-auto@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860011",
            phone_country_code="+254",
            phone_number="700000961",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="WA AUTO SHOP",
            location="NAIROBI",
            email="wa-shop@test.local",
            phone_number="0700000961",
            login_code="860111",
            password_hash="x",
            created_by=self.it,
        )
        self.customer = Client.objects.create(
            full_name="JANE DOE",
            phone_number="0712345678",
            phone_normalized="254712345678",
            created_by=self.it,
        )
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="WA-1",
            kind=ShopReceiptKind.SALE,
            total=500,
            amount_paid=500,
            created_by=self.it,
            client=self.customer,
            client_name=self.customer.full_name,
            client_phone=self.customer.phone_number,
            status=ShopReceiptStatus.ACTIVE,
        )

    def test_page_shows_what_to_send(self):
        self.client.force_login(self.user)
        response = self.client.get("/it-support/settings/whatsapp/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "WhatsApp settings")
        self.assertContains(response, "What to send")
        self.assertContains(response, "Cash sale receipts")
        self.assertContains(response, "Credit sales")
        self.assertContains(response, "Buy stock")
        self.assertContains(response, "Register expense")
        self.assertContains(
            response,
            "Message the supplier after stock is bought",
        )
        self.assertContains(
            response,
            "Send a credit sale notice (WhatsApp, SMS, and email when those channels are on).",
        )
        self.assertNotContains(response, "Who to share with")
        self.assertNotContains(response, "Join Twilio sandbox")
        self.assertNotContains(response, "Sent &amp; viewed")
        self.assertNotContains(response, "Share items")
        labels = [item["label"] for item in response.context["page_sidebar"]["primary"]]
        self.assertNotIn("Marketing links", labels)
        self.assertNotIn("Communication settings", labels)
        self.assertIn("Twilio settings", labels)
        self.assertIn("WhatsApp settings", labels)

    def test_workspace_page_redirects_to_communications_settings(self):
        self.client.force_login(self.user)
        response = self.client.get("/it-support/whatsapp/")
        self.assertRedirects(response, "/it-support/settings/communication-settings/")

    def test_message_drafts_page_uses_marketing_sidebar(self):
        self.client.force_login(self.user)
        response = self.client.get("/it-support/settings/message-drafts/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Message drafts")
        labels = [item["label"] for item in response.context["page_sidebar"]["primary"]]
        self.assertEqual(
            labels,
            ["Dashboard", "Communication settings", "Message drafts", "Share items", "Contacts", "Inbox", "Activities"],
        )
        self.assertTrue(response.context["page_sidebar"]["primary"][2].get("active"))

    def test_message_drafts_page_seeds_credit_draft_with_account_link(self):
        from communications.constants import (
            TRIGGER_CREDIT,
            TRIGGER_CREDIT_FOLLOW_UP,
            TRIGGER_CREDIT_FOLLOW_UP_TODAY,
            TRIGGER_CREDIT_PAID,
        )
        from communications.models import TriggeredMessage

        self.assertFalse(
            TriggeredMessage.objects.filter(
                shop__isnull=True, trigger=TRIGGER_CREDIT
            ).exists()
        )
        self.client.force_login(self.user)
        response = self.client.get("/it-support/settings/message-drafts/")
        self.assertEqual(response.status_code, 200)
        draft = TriggeredMessage.objects.get(
            shop__isnull=True, trigger=TRIGGER_CREDIT
        )
        self.assertEqual(draft.link, "{account_link}")
        self.assertIn("Credit sale", draft.body)
        self.assertIn("{balance}", draft.body)
        self.assertIn("{due_date}", draft.body)
        drafts = response.context["drafts"]
        credit = next(row for row in drafts if row["trigger"] == TRIGGER_CREDIT)
        self.assertEqual(credit["link"], "{account_link}")
        self.assertTrue(credit["link_is_account"])
        self.assertIn("credit account link", credit["link_label"].lower())
        follow_up = TriggeredMessage.objects.get(
            shop__isnull=True, trigger=TRIGGER_CREDIT_FOLLOW_UP
        )
        self.assertEqual(follow_up.link, "{account_link}")
        self.assertIn("{follow_up_date}", follow_up.body)
        follow_today = TriggeredMessage.objects.get(
            shop__isnull=True, trigger=TRIGGER_CREDIT_FOLLOW_UP_TODAY
        )
        self.assertEqual(follow_today.link, "{account_link}")
        self.assertIn("following up", follow_today.body.lower())
        paid = TriggeredMessage.objects.get(
            shop__isnull=True, trigger=TRIGGER_CREDIT_PAID
        )
        self.assertEqual(paid.link, "{account_link}")
        self.assertIn("{amount_paid}", paid.body)
        self.assertIn("{balance}", paid.body)
        # Idempotent — reload does not create a second credit draft.
        self.client.get("/it-support/settings/message-drafts/")
        self.assertEqual(
            TriggeredMessage.objects.filter(
                shop__isnull=True, trigger=TRIGGER_CREDIT
            ).count(),
            1,
        )
        self.assertEqual(
            TriggeredMessage.objects.filter(
                shop__isnull=True, trigger=TRIGGER_CREDIT_FOLLOW_UP
            ).count(),
            1,
        )
        self.assertEqual(
            TriggeredMessage.objects.filter(
                shop__isnull=True, trigger=TRIGGER_CREDIT_FOLLOW_UP_TODAY
            ).count(),
            1,
        )
        self.assertEqual(
            TriggeredMessage.objects.filter(
                shop__isnull=True, trigger=TRIGGER_CREDIT_PAID
            ).count(),
            1,
        )

    def test_communications_hub_links_to_twilio_and_whatsapp(self):
        self.client.force_login(self.user)
        response = self.client.get("/it-support/settings/communication-settings/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Twilio settings")
        self.assertContains(response, "WhatsApp settings")
        self.assertContains(response, 'href="/it-support/settings/twilio/"')
        self.assertContains(response, 'href="/it-support/settings/whatsapp/"')
        labels = [item["label"] for item in response.context["page_sidebar"]["primary"]]
        self.assertNotIn("Marketing links", labels)
        self.assertNotIn("Communication settings", labels)
        self.assertIn("Twilio settings", labels)
        self.assertIn("WhatsApp settings", labels)
        self.assertNotIn("Share items", labels)

    def test_old_communications_url_redirects(self):
        self.client.force_login(self.user)
        response = self.client.get("/it-support/settings/communications/")
        self.assertRedirects(response, "/it-support/settings/communication-settings/")

    def test_twilio_settings_page(self):
        self.client.force_login(self.user)
        response = self.client.get("/it-support/settings/twilio/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Account SID")
        self.assertContains(response, "Save Twilio")
        self.assertContains(response, "Join Twilio sandbox on the customer phone")
        self.assertContains(response, "Open WhatsApp on this phone")
        self.assertContains(response, "When a message comes in")
        labels = [item["label"] for item in response.context["page_sidebar"]["primary"]]
        self.assertNotIn("Marketing links", labels)
        self.assertNotIn("Communication settings", labels)
        self.assertIn("Twilio settings", labels)
        self.assertIn("WhatsApp settings", labels)

    def test_save_audience(self):
        self.client.force_login(self.user)
        response = self.client.post(
            "/it-support/settings/whatsapp/",
            {
                "action": "save_audience",
                "audience_type": "sale",
                "last_purchase_days": "30",
                "shop_id": "",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["automation_audience_type"], "sale")
        self.assertEqual(data["automation_last_purchase_days"], "30")
        self.assertGreaterEqual(data["recipient_count"], 1)
        names = [row["full_name"] for row in data["recipients"]]
        phones = [row["phone"] for row in data["recipients"]]
        self.assertIn("JANE DOE", names)
        self.assertTrue(any("712345678" in phone for phone in phones))
        self.assertTrue(any(row.get("client_id") for row in data["recipients"]))

    def test_send_requires_selected_people(self):
        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        self.client.force_login(self.user)
        response = self.client.post(
            "/it-support/settings/whatsapp/",
            {"action": "send_website"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Select at least one", response.json()["error"])

    def test_send_only_selected_person(self):
        from django.test import override_settings

        from communications.models import BroadcastCampaign
        from shops.models import Client, ShopReceipt, ShopReceiptKind, ShopReceiptStatus

        other = Client.objects.create(
            full_name="JOHN DOE",
            phone_number="0700000002",
            phone_normalized="254700000002",
            created_by=self.it,
        )
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="WA-2",
            kind=ShopReceiptKind.SALE,
            total=200,
            amount_paid=200,
            created_by=self.it,
            client=other,
            client_name=other.full_name,
            client_phone=other.phone_number,
            status=ShopReceiptStatus.ACTIVE,
        )
        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        self.client.force_login(self.user)
        with override_settings(COMMS_SEND_MODE="cron"):
            response = self.client.post(
                "/it-support/settings/whatsapp/",
                {
                    "action": "send_website",
                    "client_ids": [str(self.customer.pk)],
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        campaign = BroadcastCampaign.objects.latest("id")
        self.assertEqual(campaign.recipient_count, 1)
        self.assertEqual(
            list(campaign.messages.values_list("client_id", flat=True)),
            [self.customer.pk],
        )

    def _credit_client(self, suffix, name, total, paid, days_ago=None):
        from datetime import timedelta
        from decimal import Decimal

        from django.utils import timezone
        from shops.models import (
            Client,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )

        tail = str(suffix).zfill(8)
        client = Client.objects.create(
            full_name=name,
            phone_number=f"07{tail}",
            phone_normalized=f"2547{tail}",
            created_by=self.it,
        )
        receipt = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number=f"CR-{suffix}",
            kind=ShopReceiptKind.CREDIT,
            total=Decimal(str(total)),
            amount_paid=Decimal(str(paid)),
            created_by=self.it,
            client=client,
            client_name=client.full_name,
            client_phone=client.phone_number,
            status=ShopReceiptStatus.ACTIVE,
        )
        if days_ago is not None:
            ShopReceipt.objects.filter(pk=receipt.pk).update(
                created_at=timezone.now() - timedelta(days=days_ago)
            )
        return client, receipt

    def _post_group_send(self, **overrides):
        payload = {
            "action": "send_group",
            "audience_type": "credit",
            "payment_status": "",
            "date_from": "",
            "date_to": "",
            "channel": "sms",
            "send_status": "send",
            "body": "Hi {first_name}, you owe {balance}.",
        }
        payload.update(overrides)
        return self.client.post(
            "/it-support/settings/message-drafts/", payload
        )

    def test_send_group_partial_vs_unpaid(self):
        from django.test import override_settings

        from communications.constants import CAMPAIGN_QUEUED
        from communications.models import BroadcastCampaign

        self.client.force_login(self.user)
        partial_client, _ = self._credit_client("001", "PART PAID", 1000, 400)
        unpaid_client, _ = self._credit_client("002", "NOT PAID", 800, 0)
        self._credit_client("003", "ALL PAID", 500, 500)

        with override_settings(COMMS_SEND_MODE="cron"):
            response = self._post_group_send(payment_status="partial")
        self.assertEqual(response.status_code, 302)
        campaign = BroadcastCampaign.objects.latest("id")
        self.assertEqual(campaign.status, CAMPAIGN_QUEUED)
        self.assertEqual(campaign.filters["source"], "message_drafts")
        self.assertEqual(campaign.recipient_count, 1)
        message = campaign.messages.get()
        self.assertEqual(message.client_id, partial_client.pk)
        self.assertEqual(message.channel, "sms")
        self.assertIn("600.00", message.body)

        with override_settings(COMMS_SEND_MODE="cron"):
            self._post_group_send(payment_status="unpaid")
        campaign = BroadcastCampaign.objects.latest("id")
        self.assertEqual(
            [row.client_id for row in campaign.messages.all()],
            [unpaid_client.pk],
        )

        # Default payment status = anyone still owing → both, not the settled one.
        with override_settings(COMMS_SEND_MODE="cron"):
            self._post_group_send()
        campaign = BroadcastCampaign.objects.latest("id")
        self.assertEqual(
            sorted(row.client_id for row in campaign.messages.all()),
            sorted([partial_client.pk, unpaid_client.pk]),
        )

    def test_send_group_date_range(self):
        from datetime import timedelta

        from django.test import override_settings
        from django.utils import timezone

        from communications.models import BroadcastCampaign

        self.client.force_login(self.user)
        self._credit_client("010", "OLD DEBT", 300, 0, days_ago=40)
        new_client, _ = self._credit_client("011", "NEW DEBT", 250, 0)

        today = timezone.localdate()
        with override_settings(COMMS_SEND_MODE="cron"):
            self._post_group_send(
                payment_status="unpaid",
                date_from=(today - timedelta(days=7)).isoformat(),
                date_to=today.isoformat(),
            )
        campaign = BroadcastCampaign.objects.latest("id")
        self.assertEqual(
            [row.client_id for row in campaign.messages.all()],
            [new_client.pk],
        )

    def test_send_group_draft_then_dispatch(self):
        from django.test import override_settings

        from communications.constants import CAMPAIGN_DRAFT, CAMPAIGN_QUEUED
        from communications.models import BroadcastCampaign

        self.client.force_login(self.user)
        client, _ = self._credit_client("020", "DRAFT DEBT", 700, 0)

        # A WhatsApp draft saves fine even without Twilio configured.
        self._post_group_send(channel="whatsapp", send_status="draft")
        campaign = BroadcastCampaign.objects.latest("id")
        self.assertEqual(campaign.status, CAMPAIGN_DRAFT)
        self.assertEqual(campaign.recipient_count, 1)
        self.assertEqual(
            [row.client_id for row in campaign.messages.all()], [client.pk]
        )

        # Activating still needs Twilio — stays a draft, shows the error.
        response = self.client.post(
            "/it-support/settings/message-drafts/",
            {"action": "dispatch_send", "campaign_id": campaign.pk},
        )
        self.assertEqual(response.status_code, 302)
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, CAMPAIGN_DRAFT)

        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        with override_settings(COMMS_SEND_MODE="cron"):
            self.client.post(
                "/it-support/settings/message-drafts/",
                {"action": "dispatch_send", "campaign_id": campaign.pk},
            )
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, CAMPAIGN_QUEUED)

        # Queued send can be cancelled, then deleted.
        self.client.post(
            "/it-support/settings/message-drafts/",
            {"action": "cancel_send", "campaign_id": campaign.pk},
        )
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, "cancelled")
        self.client.post(
            "/it-support/settings/message-drafts/",
            {"action": "delete_send", "campaign_id": campaign.pk},
        )
        self.assertFalse(
            BroadcastCampaign.objects.filter(pk=campaign.pk).exists()
        )

    def test_group_send_actions_ignore_other_campaigns(self):
        from communications.campaigns import create_campaign
        from communications.models import BroadcastCampaign

        self.client.force_login(self.user)
        credit_client, _ = self._credit_client("030", "OTHER SOURCE", 200, 0)
        other = create_campaign(
            profile=self.it,
            body_template="Not from drafts page",
            filters={
                "audience_type": "credit",
                "client_ids": [credit_client.pk],
            },
            channels=["sms"],
            draft=True,
        )
        # Untagged campaigns are invisible to the page's send actions.
        self.client.post(
            "/it-support/settings/message-drafts/",
            {"action": "delete_send", "campaign_id": other.pk},
        )
        self.assertTrue(BroadcastCampaign.objects.filter(pk=other.pk).exists())

    def test_group_counts_endpoint(self):
        self.client.force_login(self.user)
        self._credit_client("040", "PARTIAL ONE", 1000, 250)
        self._credit_client("041", "UNPAID ONE", 500, 0)

        response = self.client.get(
            "/it-support/settings/message-drafts/",
            {
                "group_counts": "1",
                "audience_type": "credit",
                "payment_status": "partial",
            },
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["total_balance"], "750.00")

        response = self.client.get(
            "/it-support/settings/message-drafts/",
            {"group_counts": "1", "audience_type": "credit"},
        )
        data = response.json()
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["total_balance"], "1,250.00")

    def test_group_pdf_download(self):
        self.client.force_login(self.user)
        self._credit_client("050", "PDF DEBTOR", 900, 100)

        response = self.client.get(
            "/it-support/settings/message-drafts/",
            {"group_pdf": "1", "audience_type": "credit"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("client-list-credit", response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"%PDF"))

    def test_branch_balances_split_owed_per_shop(self):
        from decimal import Decimal

        from communications.services import (
            branch_balances_for_clients,
            parse_filters,
        )
        from shops.models import (
            Shop,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )

        client, _ = self._credit_client("060", "TWO BRANCH", 1000, 400)
        other_shop = Shop.objects.create(
            name="SECOND SHOP",
            location="MOMBASA",
            email="second-shop@test.local",
            phone_number="0700000962",
            login_code="860222",
            password_hash="x",
            created_by=self.it,
        )
        ShopReceipt.objects.create(
            shop=other_shop,
            receipt_number="CR-060-B",
            kind=ShopReceiptKind.CREDIT,
            total=Decimal("500"),
            amount_paid=Decimal("100"),
            created_by=self.it,
            client=client,
            client_name=client.full_name,
            client_phone=client.phone_number,
            status=ShopReceiptStatus.ACTIVE,
        )
        # Owes at one branch only — the PDF Total row must not KeyError.
        self._credit_client("061", "ONE BRANCH", 700, 200)

        parsed = parse_filters(
            {
                "audience_type": "credit",
                "payment_status": "",
                "date_from": "",
                "date_to": "",
            }
        )
        balances = branch_balances_for_clients(parsed, [client.pk])
        self.assertEqual(
            balances[client.pk],
            {"WA AUTO SHOP": Decimal("600"), "SECOND SHOP": Decimal("400")},
        )

        self.client.force_login(self.user)
        response = self.client.get(
            "/it-support/settings/message-drafts/",
            {"group_pdf": "1", "audience_type": "credit"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"%PDF"))

    def test_message_drafts_page_shows_group_composer(self):
        self.client.force_login(self.user)
        response = self.client.get("/it-support/settings/message-drafts/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Send to a group")
        self.assertContains(response, "Group sends")
        self.assertContains(response, 'name="payment_status"')
        self.assertContains(response, 'name="date_from"')
        self.assertContains(response, 'name="date_to"')
        self.assertContains(response, "Download PDF")
        self.assertContains(response, "data-share-wa")


class WhatsAppCataloguePageTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
        from items.models import Item
        from shops.models import (
            Client,
            Shop,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )

        self.user = User.objects.create_user(
            username="860021",
            password="wa-cat",
            email="wa-cat@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860021",
            phone_country_code="+254",
            phone_number="700000971",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="WA CAT SHOP",
            location="NAIROBI",
            email="wa-cat@test.local",
            phone_number="0700000971",
            login_code="860121",
            password_hash="x",
            created_by=self.it,
        )
        self.customer = Client.objects.create(
            full_name="JANE DOE",
            phone_number="0712345678",
            phone_normalized="254712345678",
            created_by=self.it,
        )
        ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="WAC-1",
            kind=ShopReceiptKind.SALE,
            total=500,
            amount_paid=500,
            created_by=self.it,
            client=self.customer,
            client_name=self.customer.full_name,
            client_phone=self.customer.phone_number,
            status=ShopReceiptStatus.ACTIVE,
        )
        self.item = Item.objects.create(
            category="PHONES",
            name="PIXEL 9",
            minimum_selling_price=80000,
            shop_price=85000,
            created_by=self.it,
        )

    def test_page_and_sidebar(self):
        self.client.force_login(self.user)
        home = self.client.get("/it-support/marketing/")
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "Share items")
        self.assertContains(home, 'href="/it-support/whatsapp/catalogue/"')
        response = self.client.get("/it-support/whatsapp/catalogue/")
        self.assertEqual(response.status_code, 200)
        labels = [item["label"] for item in response.context["page_sidebar"]["primary"]]
        self.assertEqual(labels, ["Dashboard", "Message drafts", "Share items", "Contacts", "Inbox", "Activities"])
        self.assertTrue(response.context["page_sidebar"]["primary"][2].get("active"))
        self.assertFalse(response.context["page_sidebar"]["primary"][3].get("active"))
        self.assertIn(
            "/it-support/whatsapp/contacts/",
            response.context["page_sidebar"]["primary"][3]["href"],
        )
        self.assertIn(
            "/it-support/whatsapp/inbox/",
            response.context["page_sidebar"]["primary"][4]["href"],
        )
        self.assertIn(
            "/it-support/marketing/activities/",
            response.context["page_sidebar"]["primary"][5]["href"],
        )
        self.assertContains(response, "Who to share with")
        self.assertContains(response, "Pick items")
        self.assertContains(response, "When to send")
        self.assertContains(response, "Edit message")
        self.assertContains(response, "card image")
        self.assertContains(response, "data-wa-message-body")
        self.assertContains(response, "{items}")
        self.assertContains(response, "PIXEL 9")
        self.assertContains(response, "KSh 85,000")
        self.assertNotContains(response, "New items")
        self.assertNotContains(response, "Sent &amp; viewed")
        self.assertContains(response, "Send selected items now")
        self.assertContains(response, "data-wa-item-pick")
        self.assertContains(response, "JANE DOE")
        self.assertContains(response, "filter_item_id")
        self.assertContains(response, "Add matching items")

    def test_missing_item_image_file_is_not_rendered(self):
        self.item.image = "items/images/25.jpeg"
        self.item.save(update_fields=["image"])
        self.client.force_login(self.user)
        response = self.client.get("/it-support/whatsapp/catalogue/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "/media/items/images/25.jpeg")
        self.assertContains(response, "PIXEL 9")

    def test_catalogue_get_does_not_poll_twilio(self):
        from unittest.mock import patch

        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        self.client.force_login(self.user)
        with patch("communications.views.sync_outbound_delivery_status") as mocked:
            response = self.client.get("/it-support/whatsapp/catalogue/")
        self.assertEqual(response.status_code, 200)
        mocked.assert_not_called()

    def test_activities_page_and_sidebar(self):
        self.client.force_login(self.user)
        response = self.client.get("/it-support/marketing/activities/")
        self.assertEqual(response.status_code, 200)
        labels = [item["label"] for item in response.context["page_sidebar"]["primary"]]
        self.assertEqual(labels, ["Dashboard", "Communication settings", "Message drafts", "Share items", "Contacts", "Inbox", "Activities"])
        self.assertTrue(response.context["page_sidebar"]["primary"][6].get("active"))
        self.assertContains(response, "Message activity")
        self.assertContains(response, "Waiting and failed rows show the reason")
        self.assertContains(response, "Nothing on this channel yet. Queued and sent messages will show up here.")
        self.assertContains(response, 'href="/it-support/whatsapp/catalogue/"')
        self.assertContains(response, 'href="/it-support/whatsapp/contacts/"')
        self.assertContains(response, "whatsapp-activities.js")
        self.assertIn("pending", response.context["activities"])
        self.assertIn("history", response.context["activities"])
        channels = response.context["activities"]["channels"]
        self.assertEqual(
            [chan["slug"] for chan in channels], ["whatsapp", "sms", "message"]
        )

    def test_caption_includes_name_and_price(self):
        from communications.automations import build_item_catalogue_caption

        text = build_item_catalogue_caption(self.item)
        self.assertIn("PIXEL 9", text)
        self.assertIn("PHONES", text)
        self.assertIn("KSh 85,000", text)
        self.assertIn("{first_name}", text)

    def test_combined_caption_lists_every_item(self):
        from communications.automations import build_catalogue_share_caption
        from items.models import Item

        cable = Item.objects.create(
            category="CABLES",
            name="USB-C CABLE",
            minimum_selling_price=200,
            shop_price=350,
            created_by=self.it,
        )
        text = build_catalogue_share_caption([self.item, cable])
        self.assertEqual(text, "Hi {first_name},")

    def test_custom_template_keeps_intro_and_items(self):
        from communications.automations import apply_catalogue_message_template
        from items.models import Item

        cable = Item.objects.create(
            category="CABLES",
            name="USB-C CABLE",
            minimum_selling_price=200,
            shop_price=350,
            created_by=self.it,
        )
        text = apply_catalogue_message_template(
            "Hello {first_name},\n\nNew stock:\n{items}\n\nReply YES.",
            [self.item, cable],
        )
        self.assertIn("Hello {first_name}", text)
        self.assertIn("New stock:", text)
        self.assertIn("PIXEL 9", text)
        self.assertIn("USB-C CABLE", text)
        self.assertIn("Reply YES.", text)
        self.assertNotIn("{items}", text)

        card_caption = apply_catalogue_message_template(
            "Hello {first_name},\n\nNew stock:\n{items}\n\nReply YES.",
            [self.item, cable],
            card=True,
        )
        self.assertEqual(card_caption, "Hello {first_name},\n\nNew stock:\n\nReply YES.")
        self.assertNotIn("PIXEL 9", card_caption)

    def test_catalogue_card_builds_jpeg(self):
        from communications.catalogue_card import compose_catalogue_card
        from items.models import Item

        cable = Item.objects.create(
            category="CABLES",
            name="USB-C CABLE",
            minimum_selling_price=200,
            shop_price=350,
            created_by=self.it,
        )
        card = compose_catalogue_card([self.item, cable])
        self.assertIsNotNone(card)
        data = card.read()
        self.assertTrue(data.startswith(b"\xff\xd8\xff"))
        from PIL import Image as PILImage
        from io import BytesIO

        image = PILImage.open(BytesIO(data))
        self.assertEqual(image.size[0], 1080)
        self.assertGreater(image.size[1], 900)

    def test_localhost_item_image_is_omitted(self):
        from unittest.mock import patch

        from django.test import RequestFactory, override_settings

        from communications.campaigns import item_whatsapp_media_url

        class FakeImage:
            url = "/media/items/pixel.jpg"

        self.item.image = FakeImage()
        request = RequestFactory().get("/it-support/whatsapp/catalogue/")
        request.META["HTTP_HOST"] = "localhost:8000"
        with (
            patch("shops.daraja_stk.detect_ngrok_public_base_url", return_value=""),
            patch("shops.daraja_stk.resolve_callback_base_url", return_value=""),
        ):
            self.assertEqual(item_whatsapp_media_url(self.item, request=request), "")
            with override_settings(DARAJA_CALLBACK_BASE_URL="https://shop.example.com"):
                url = item_whatsapp_media_url(self.item, request=request)
        self.assertEqual(url, "https://shop.example.com/media/items/pixel.jpg")

    def test_send_requires_items_and_people(self):
        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        self.client.force_login(self.user)
        missing_items = self.client.post(
            "/it-support/whatsapp/catalogue/",
            {"action": "send_catalogue", "client_ids": [str(self.customer.pk)]},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(missing_items.status_code, 400)
        self.assertIn("item", missing_items.json()["error"].lower())
        missing_people = self.client.post(
            "/it-support/whatsapp/catalogue/",
            {"action": "send_catalogue", "item_ids": [str(self.item.pk)]},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(missing_people.status_code, 400)
        self.assertIn("person", missing_people.json()["error"].lower())

    def test_send_selected_item_to_selected_person(self):
        from django.test import override_settings

        from communications.models import BroadcastCampaign, OutboundMessage

        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        self.client.force_login(self.user)
        with override_settings(COMMS_SEND_MODE="cron"):
            response = self.client.post(
                "/it-support/whatsapp/catalogue/",
                {
                    "action": "send_catalogue",
                    "item_ids": [str(self.item.pk)],
                    "client_ids": [str(self.customer.pk)],
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        campaign = BroadcastCampaign.objects.latest("id")
        self.assertEqual(campaign.recipient_count, 1)
        message = OutboundMessage.objects.get(campaign=campaign)
        self.assertEqual(message.client_id, self.customer.pk)
        self.assertIn("Hi JANE", message.body)
        self.assertTrue((campaign.image.name or "").lower().endswith(".jpg"))
        self.assertTrue(campaign.image.read().startswith(b"\xff\xd8\xff"))
        campaign.image.seek(0)

    def test_send_multiple_items_as_one_message(self):
        from io import BytesIO

        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings
        from PIL import Image as PILImage

        from communications.models import BroadcastCampaign, OutboundMessage
        from items.models import Item

        def jpeg(name, color):
            buf = BytesIO()
            PILImage.new("RGB", (48, 48), color).save(buf, format="JPEG")
            return SimpleUploadedFile(name, buf.getvalue(), content_type="image/jpeg")

        cable = Item.objects.create(
            category="CABLES",
            name="USB-C CABLE",
            minimum_selling_price=200,
            shop_price=350,
            created_by=self.it,
            image=jpeg("cable.jpg", (20, 80, 160)),
        )
        self.item.image = jpeg("pixel.jpg", (180, 40, 40))
        self.item.save(update_fields=["image"])
        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        self.client.force_login(self.user)
        with override_settings(
            COMMS_SEND_MODE="cron",
            DARAJA_CALLBACK_BASE_URL="https://shop.example.com",
        ):
            response = self.client.post(
                "/it-support/whatsapp/catalogue/",
                {
                    "action": "send_catalogue",
                    "item_ids": [str(self.item.pk), str(cable.pk)],
                    "client_ids": [str(self.customer.pk)],
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        campaign = BroadcastCampaign.objects.latest("id")
        self.assertEqual(campaign.recipient_count, 1)
        self.assertTrue(campaign.image)
        self.assertTrue((campaign.image.name or "").lower().endswith(".jpg"))
        messages = list(OutboundMessage.objects.filter(campaign=campaign))
        self.assertEqual(len(messages), 1)
        body = messages[0].body
        self.assertIn("Hi JANE", body)
        self.assertNotIn("USB-C CABLE", body)
        self.assertNotIn("PIXEL 9", body)
        self.assertTrue(messages[0].image_path.startswith("https://shop.example.com/"))
        self.assertTrue(messages[0].image_path.lower().endswith(".jpg"))
        card = campaign.image.read()
        self.assertTrue(card.startswith(b"\xff\xd8\xff"))

    def test_send_uses_custom_message_template(self):
        from django.test import override_settings

        from communications.models import BroadcastCampaign, OutboundMessage

        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        self.client.force_login(self.user)
        with override_settings(COMMS_SEND_MODE="cron"):
            response = self.client.post(
                "/it-support/whatsapp/catalogue/",
                {
                    "action": "send_catalogue",
                    "item_ids": [str(self.item.pk)],
                    "client_ids": [str(self.customer.pk)],
                    "message_body": "Hello {first_name},\n\nHot deal:\n{items}\n\nReply YES.",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        body = OutboundMessage.objects.get(
            campaign=BroadcastCampaign.objects.latest("id")
        ).body
        self.assertIn("Hello JANE", body)
        self.assertIn("Hot deal:", body)
        self.assertIn("Reply YES.", body)
        self.assertNotIn("{items}", body)
        self.assertNotIn("{first_name}", body)
        self.assertNotIn("PIXEL 9", body)

    def test_preview_includes_share_items(self):
        self.client.force_login(self.user)
        response = self.client.post(
            "/it-support/whatsapp/catalogue/",
            {
                "action": "preview_audience",
                "audience_type": "sale",
                "last_purchase_days": "",
                "shop_id": "",
                "filter_item_id": "",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        names = [row["name"] for row in data.get("share_items") or []]
        self.assertIn("PIXEL 9", names)

    def test_schedule_creates_later_waves(self):
        from django.test import override_settings

        from communications.constants import CAMPAIGN_DRAFT, CAMPAIGN_QUEUED
        from communications.models import BroadcastCampaign

        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        self.client.force_login(self.user)
        with override_settings(COMMS_SEND_MODE="cron"):
            response = self.client.post(
                "/it-support/whatsapp/catalogue/",
                {
                    "action": "send_catalogue",
                    "item_ids": [str(self.item.pk)],
                    "client_ids": [str(self.customer.pk)],
                    "schedule_period": "7",
                    "schedule_times": "3",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload.get("scheduled_sends"), 2)
        self.assertEqual(BroadcastCampaign.objects.count(), 3)
        self.assertEqual(
            BroadcastCampaign.objects.filter(status=CAMPAIGN_QUEUED).count(), 1
        )
        self.assertEqual(
            BroadcastCampaign.objects.filter(status=CAMPAIGN_DRAFT).count(), 2
        )

    def test_activities_lists_unsent_scheduled_sends(self):
        from django.test import override_settings

        from communications.campaigns import activities_payload, campaign_as_dict
        from communications.constants import CAMPAIGN_DRAFT
        from communications.models import BroadcastCampaign

        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        self.client.force_login(self.user)
        with override_settings(COMMS_SEND_MODE="cron"):
            response = self.client.post(
                "/it-support/whatsapp/catalogue/",
                {
                    "action": "send_catalogue",
                    "item_ids": [str(self.item.pk)],
                    "client_ids": [str(self.customer.pk)],
                    "schedule_period": "7",
                    "schedule_times": "3",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json().get("ok"))

        payload = activities_payload()
        self.assertEqual(len(payload["pending"]), 3)
        self.assertEqual(payload["summary"]["waiting_messages"], 3)
        self.assertGreaterEqual(payload["summary"]["scheduled_batches"], 2)
        draft = BroadcastCampaign.objects.filter(status=CAMPAIGN_DRAFT).first()
        self.assertIsNotNone(draft)
        row = campaign_as_dict(draft)
        self.assertTrue(row["is_pending"])
        self.assertTrue(row["is_scheduled"])
        self.assertTrue(row["can_cancel"])
        self.assertIn("Item share", row["kind_label"])
        self.assertTrue(row["timing_label"].startswith("Sends "))

        page = self.client.get("/it-support/marketing/activities/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Message activity")
        self.assertContains(page, "WhatsApp")
        self.assertContains(page, "Item share")
        cancel = self.client.post(
            "/it-support/marketing/activities/",
            {"action": "cancel_campaign", "campaign_id": str(draft.pk)},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(cancel.status_code, 200)
        self.assertTrue(cancel.json().get("ok"))
        self.assertIn("activities", cancel.json())
        draft.refresh_from_db()
        from communications.constants import CAMPAIGN_CANCELLED

        self.assertEqual(draft.status, CAMPAIGN_CANCELLED)

    def test_auto_skip_when_toggle_off(self):
        from communications.automations import maybe_send_new_item_catalogue
        from communications.models import BroadcastCampaign

        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        maybe_send_new_item_catalogue(self.item)
        self.assertFalse(BroadcastCampaign.objects.exists())

    def test_auto_sends_new_item_when_toggle_on(self):
        from django.test import override_settings

        from communications.automations import maybe_send_new_item_catalogue
        from communications.models import BroadcastCampaign, OutboundMessage
        from shops.services import set_communications_setting

        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        set_communications_setting(field="enable_automations", enabled=True)
        set_communications_setting(field="auto_item_catalogue", enabled=True)
        with override_settings(COMMS_SEND_MODE="cron"):
            maybe_send_new_item_catalogue(self.item)
        campaign = BroadcastCampaign.objects.latest("id")
        self.assertEqual(campaign.recipient_count, 1)
        body = OutboundMessage.objects.get(campaign=campaign).body
        self.assertIn("Hi", body)
        self.assertTrue((campaign.image.name or "").lower().endswith(".jpg"))
        card = campaign.image.read()
        self.assertTrue(card.startswith(b"\xff\xd8\xff"))

    def _enable_blessed_texts(self):
        from shops.services import set_communications_setting, update_sms_settings

        update_sms_settings(
            provider="blessed_texts", api_key="bt-key", sender_id="23107"
        )
        set_communications_setting(field="enable_sms", enabled=True)

    def test_send_via_sms_channel(self):
        from django.test import override_settings

        from communications.models import BroadcastCampaign, OutboundMessage

        self._enable_blessed_texts()
        self.client.force_login(self.user)
        with override_settings(COMMS_SEND_MODE="cron"):
            response = self.client.post(
                "/it-support/whatsapp/catalogue/",
                {
                    "action": "send_catalogue",
                    "item_ids": [str(self.item.pk)],
                    "client_ids": [str(self.customer.pk)],
                    "channels": ["sms"],
                    "message_body": "Hi {first_name},\n{items}",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        campaign = BroadcastCampaign.objects.latest("id")
        self.assertFalse(campaign.image)
        message = OutboundMessage.objects.get(campaign=campaign)
        self.assertEqual(message.channel, "sms")
        self.assertEqual(message.phone, "254712345678")
        self.assertFalse(message.image_path)
        self.assertIn("Hi JANE", message.body)
        self.assertIn("PIXEL 9", message.body)

    def test_send_via_whatsapp_and_sms_channels(self):
        from django.test import override_settings

        from communications.models import BroadcastCampaign, OutboundMessage

        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        self._enable_blessed_texts()
        self.client.force_login(self.user)
        with override_settings(COMMS_SEND_MODE="cron"):
            response = self.client.post(
                "/it-support/whatsapp/catalogue/",
                {
                    "action": "send_catalogue",
                    "item_ids": [str(self.item.pk)],
                    "client_ids": [str(self.customer.pk)],
                    "channels": ["whatsapp", "sms"],
                    "message_body": "Hi {first_name},\n{items}",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        campaign = BroadcastCampaign.objects.latest("id")
        self.assertEqual(campaign.recipient_count, 1)
        messages = list(OutboundMessage.objects.filter(campaign=campaign))
        self.assertEqual(len(messages), 2)
        by_channel = {row.channel: row for row in messages}
        self.assertEqual(set(by_channel), {"whatsapp", "sms"})
        sms_row = by_channel["sms"]
        self.assertEqual(sms_row.phone, "254712345678")
        self.assertFalse(sms_row.image_path)
        self.assertIn("PIXEL 9", sms_row.body)

    def test_send_sms_channel_requires_setup(self):
        update_twilio_settings(
            account_sid="ACtest",
            auth_token="secret-token",
            from_number="+14155552671",
        )
        self.client.force_login(self.user)
        response = self.client.post(
            "/it-support/whatsapp/catalogue/",
            {
                "action": "send_catalogue",
                "item_ids": [str(self.item.pk)],
                "client_ids": [str(self.customer.pk)],
                "channels": ["sms"],
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("sms", response.json()["error"].lower())

    def test_send_sms_channel_must_be_enabled(self):
        from shops.services import update_sms_settings

        update_sms_settings(
            provider="blessed_texts", api_key="bt-key", sender_id="23107"
        )
        self.client.force_login(self.user)
        response = self.client.post(
            "/it-support/whatsapp/catalogue/",
            {
                "action": "send_catalogue",
                "item_ids": [str(self.item.pk)],
                "client_ids": [str(self.customer.pk)],
                "channels": ["sms"],
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("sms", response.json()["error"].lower())

    def test_worker_routes_sms_channel_to_send_sms(self):
        from unittest.mock import patch

        from django.test import override_settings

        from communications.models import BroadcastCampaign, OutboundMessage
        from communications.tasks import _send_one

        self._enable_blessed_texts()
        self.client.force_login(self.user)
        with override_settings(COMMS_SEND_MODE="cron"):
            response = self.client.post(
                "/it-support/whatsapp/catalogue/",
                {
                    "action": "send_catalogue",
                    "item_ids": [str(self.item.pk)],
                    "client_ids": [str(self.customer.pk)],
                    "channels": ["sms"],
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        campaign = BroadcastCampaign.objects.latest("id")
        message = OutboundMessage.objects.get(campaign=campaign)
        expected_body = message.body
        with patch("communications.sms.send_sms") as send_sms:
            send_sms.return_value = {
                "ok": True,
                "messageId": "msg-1",
                "status": "queued",
                "error": "",
            }
            _send_one(message)
        send_sms.assert_called_once_with(
            phone="254712345678",
            message=expected_body,
        )
        message.refresh_from_db()
        self.assertEqual(message.status, "sent")
        self.assertEqual(message.wa_message_id, "msg-1")

    def test_create_item_calls_catalogue_share(self):
        from unittest.mock import patch

        from items.services import create_item

        with patch(
            "communications.automations.maybe_send_new_item_catalogue"
        ) as share:
            item = create_item(
                self.it,
                {
                    "category": "CABLES",
                    "name": "USB-C CABLE",
                    "minimum_selling_price": "200",
                    "shop_price": "350",
                },
                {},
            )
        share.assert_called_once()
        self.assertEqual(share.call_args.args[0].pk, item.pk)
        self.assertEqual(item.name, "USB-C CABLE")


class WhatsAppContactsPageTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
        from shops.models import Client

        self.user = User.objects.create_user(
            username="860031",
            password="wa-contacts",
            email="wa-contacts@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860031",
            phone_country_code="+254",
            phone_number="700000981",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.customer = Client.objects.create(
            full_name="JANE DOE",
            phone_number="0712345678",
            phone_normalized="254712345678",
            created_by=self.it,
        )
        self.lead = Client.objects.create(
            full_name="LEAD ONLY",
            phone_number="0798765432",
            phone_normalized="254798765432",
            created_by=self.it,
        )

    def test_page_lists_every_contact_and_sidebar(self):
        self.client.force_login(self.user)
        catalogue = self.client.get("/it-support/whatsapp/catalogue/")
        self.assertContains(catalogue, 'href="/it-support/whatsapp/contacts/"')
        response = self.client.get("/it-support/whatsapp/contacts/")
        self.assertEqual(response.status_code, 200)
        labels = [item["label"] for item in response.context["page_sidebar"]["primary"]]
        self.assertEqual(
            labels, ["Dashboard", "Communication settings", "Message drafts", "Share items", "Contacts", "Inbox", "Activities"]
        )
        self.assertTrue(response.context["page_sidebar"]["primary"][4].get("active"))
        names = [row["full_name"] for row in response.context["contacts"]]
        self.assertEqual(response.context["contact_count"], 2)
        self.assertIn("JANE DOE", names)
        self.assertIn("LEAD ONLY", names)
        self.assertContains(response, "LEAD ONLY")
        self.assertContains(response, "Add contact")
        self.assertContains(response, "Create group")
        self.assertContains(response, "Join group")

    def test_add_contact(self):
        from shops.models import Client

        self.client.force_login(self.user)
        response = self.client.post(
            "/it-support/whatsapp/contacts/",
            {
                "action": "add_contact",
                "full_name": "Sam Otieno",
                "phone": "0711002200",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        saved = Client.objects.get(phone_normalized="254711002200")
        self.assertEqual(saved.full_name, "SAM OTIENO")
        self.assertContains(response, "SAM OTIENO")

    def test_create_and_join_group(self):
        from communications.models import WhatsAppGroup

        self.client.force_login(self.user)
        created = self.client.post(
            "/it-support/whatsapp/contacts/",
            {
                "action": "create_group",
                "name": "Sales team",
                "member_ids": [str(self.customer.pk), str(self.lead.pk)],
            },
            follow=True,
        )
        self.assertEqual(created.status_code, 200)
        group = WhatsAppGroup.objects.get(name="Sales team")
        self.assertEqual(group.members.count(), 2)
        self.assertContains(created, "Sales team")

        joined = self.client.post(
            "/it-support/whatsapp/contacts/",
            {
                "action": "join_group",
                "name": "Promo blast",
                "invite_link": "https://chat.whatsapp.com/AbCdEfGhIjK",
                "open_whatsapp": "1",
            },
        )
        self.assertEqual(joined.status_code, 302)
        self.assertEqual(joined["Location"], "https://chat.whatsapp.com/AbCdEfGhIjK")
        promo = WhatsAppGroup.objects.get(name="Promo blast")
        self.assertEqual(promo.source, "joined")
        self.assertEqual(promo.invite_link, "https://chat.whatsapp.com/AbCdEfGhIjK")

        bad = self.client.post(
            "/it-support/whatsapp/contacts/",
            {
                "action": "join_group",
                "invite_link": "https://example.com/not-whatsapp",
            },
            follow=True,
        )
        self.assertContains(bad, "Paste a WhatsApp group invite link")


class WhatsAppSendLogTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from communications.constants import CAMPAIGN_QUEUED, MSG_PENDING, MSG_SENT
        from communications.models import BroadcastCampaign, OutboundMessage
        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus

        self.user = User.objects.create_user(
            username="860012",
            password="wa-send",
            email="wa-send@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860012",
            phone_country_code="+254",
            phone_number="700000962",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.campaign = BroadcastCampaign.objects.create(
            created_by=self.it,
            body_template="Hi {first_name}, browse our shop.",
            status=CAMPAIGN_QUEUED,
            recipient_count=2,
        )
        self.pending = OutboundMessage.objects.create(
            campaign=self.campaign,
            client_name="JANE DOE",
            phone="254712345678",
            body="Hi Jane",
            status=MSG_PENDING,
        )
        self.sent = OutboundMessage.objects.create(
            campaign=self.campaign,
            client_name="JOHN DOE",
            phone="254700000001",
            body="Hi John",
            status=MSG_SENT,
            wa_message_id="SMTESTREAD1",
        )

    def test_cancel_stops_pending_and_keeps_sent(self):
        from communications.constants import CAMPAIGN_CANCELLED, MSG_CANCELLED, MSG_SENT

        self.client.force_login(self.user)
        response = self.client.post(
            "/it-support/marketing/activities/",
            {"action": "cancel_campaign", "campaign_id": str(self.campaign.pk)},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.pending.refresh_from_db()
        self.sent.refresh_from_db()
        self.campaign.refresh_from_db()
        self.assertEqual(self.campaign.status, CAMPAIGN_CANCELLED)
        self.assertEqual(self.pending.status, MSG_CANCELLED)
        self.assertEqual(self.sent.status, MSG_SENT)

    def test_twilio_read_marks_viewed(self):
        from communications.campaigns import outbound_display_status
        from communications.twilio import apply_message_status

        self.assertTrue(
            apply_message_status(message_sid="SMTESTREAD1", status="read")
        )
        self.sent.refresh_from_db()
        self.assertIsNotNone(self.sent.read_at)
        self.assertIsNotNone(self.sent.delivered_at)
        self.assertEqual(
            outbound_display_status(
                status=self.sent.status,
                read_at=self.sent.read_at,
                delivered_at=self.sent.delivered_at,
            ),
            "viewed",
        )

    def test_activity_reason_explains_waiting_and_failed(self):
        from datetime import timedelta

        from django.utils import timezone

        from communications.campaigns import _message_activity_reason
        from communications.constants import CAMPAIGN_DRAFT, CAMPAIGN_QUEUED

        self.assertEqual(
            _message_activity_reason(
                display_status="queued",
                error="",
                campaign_status=CAMPAIGN_QUEUED,
                filters={},
            ),
            "Waiting in queue",
        )
        due = timezone.now() + timedelta(hours=2)
        self.assertTrue(
            _message_activity_reason(
                display_status="queued",
                error="",
                campaign_status=CAMPAIGN_DRAFT,
                filters={"send_after": due.isoformat()},
            ).startswith("Scheduled — sends ")
        )
        self.assertEqual(
            _message_activity_reason(
                display_status="failed",
                error="Twilio rejected the Auth Token.",
                campaign_status=CAMPAIGN_QUEUED,
                filters={},
            ),
            "Twilio rejected the Auth Token.",
        )

    def test_activity_detail_shows_message_recipients_and_status(self):
        from communications.campaigns import campaign_as_dict

        payload = campaign_as_dict(self.campaign)
        self.assertEqual(payload["messages"][0]["body"], "Hi Jane")
        self.assertEqual(payload["messages"][0]["status_label"], "Waiting")
        self.assertEqual(payload["messages"][1]["body"], "Hi John")
        self.assertEqual(payload["messages"][1]["status_label"], "Sent")

        self.client.force_login(self.user)
        url = f"/it-support/marketing/activities/{self.campaign.pk}/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Hi {first_name}, browse our shop.")
        self.assertContains(response, "JANE DOE")
        self.assertContains(response, "JOHN DOE")
        self.assertContains(response, "Hi Jane")
        self.assertContains(response, "Hi John")
        self.assertContains(response, "254712345678")
        self.assertContains(response, "Waiting")
        self.assertContains(response, "Sent")
        self.assertContains(response, "Back to activities")
        self.assertContains(response, 'href="/it-support/marketing/activities/"')
        self.assertTrue(response.context["page_sidebar"]["primary"][6].get("active"))

        json_page = self.client.get(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(json_page.status_code, 200)
        body = json_page.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["campaign"]["id"], self.campaign.pk)
        self.assertEqual(len(body["campaign"]["messages"]), 2)

        missing = self.client.get("/it-support/marketing/activities/999999/")
        self.assertEqual(missing.status_code, 404)

    def test_twilio_sandbox_failure_marks_failed(self):
        from communications.constants import MSG_FAILED
        from communications.twilio import apply_message_status

        self.assertTrue(
            apply_message_status(
                message_sid="SMTESTREAD1",
                status="failed",
                error_code="63015",
                error_message="",
            )
        )
        self.sent.refresh_from_db()
        self.assertEqual(self.sent.status, MSG_FAILED)
        self.assertIn("sandbox", self.sent.error.lower())

    def test_cannot_cancel_finished_send(self):
        from communications.constants import CAMPAIGN_DONE

        self.campaign.status = CAMPAIGN_DONE
        self.campaign.save(update_fields=["status"])
        self.client.force_login(self.user)
        response = self.client.post(
            "/it-support/marketing/activities/",
            {"action": "cancel_campaign", "campaign_id": str(self.campaign.pk)},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 400)


class WhatsAppRetryTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from communications.constants import CAMPAIGN_DONE, MSG_FAILED
        from communications.models import BroadcastCampaign, OutboundMessage
        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus

        self.user = User.objects.create_user(
            username="860013",
            password="wa-retry",
            email="wa-retry@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860013",
            phone_country_code="+254",
            phone_number="700000963",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.campaign = BroadcastCampaign.objects.create(
            created_by=self.it,
            body_template="Hi {first_name}, browse our shop.",
            status=CAMPAIGN_DONE,
            recipient_count=1,
            failed_count=1,
        )
        self.failed = OutboundMessage.objects.create(
            campaign=self.campaign,
            client_name="KIM",
            phone="254795606115",
            body="",
            status=MSG_FAILED,
            error="Authenticate",
        )

    def test_auth_error_is_detected(self):
        from communications.twilio import is_auth_error, is_retryable_error

        self.assertTrue(is_auth_error("Authenticate"))
        self.assertTrue(is_auth_error("Twilio rejected the Account SID or Auth Token."))
        self.assertFalse(is_retryable_error("Authenticate"))
        self.assertFalse(is_retryable_error("63015"))
        self.assertFalse(
            is_retryable_error("Twilio still does not see this customer in your sandbox.")
        )
        self.assertTrue(is_retryable_error("Could not reach Twilio: timed out"))

    def test_retry_failed_requeues_and_restores_body(self):
        from django.test import override_settings

        from communications.constants import CAMPAIGN_QUEUED, MSG_PENDING

        self.client.force_login(self.user)
        with override_settings(COMMS_SEND_MODE="cron"):
            response = self.client.post(
                "/it-support/marketing/activities/",
                {"action": "retry_failed", "campaign_id": str(self.campaign.pk)},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.failed.refresh_from_db()
        self.campaign.refresh_from_db()
        self.assertEqual(self.failed.status, MSG_PENDING)
        self.assertEqual(self.failed.error, "")
        self.assertEqual(self.failed.body, "Hi {first_name}, browse our shop.")
        self.assertEqual(self.campaign.status, CAMPAIGN_QUEUED)
        self.assertTrue(data["campaign"]["can_retry"] is False)
        self.assertEqual(data["campaign"]["pending_count"], 1)

    def test_auth_failure_does_not_loop(self):
        from unittest.mock import patch

        from communications.constants import MSG_FAILED, MSG_PENDING
        from communications.tasks import _send_one

        self.failed.status = MSG_PENDING
        self.failed.error = ""
        self.failed.body = "Hi Kim"
        self.failed.save(update_fields=["status", "error", "body"])
        with (
            patch("communications.tasks.time.sleep") as sleep,
            patch("communications.tasks.send_whatsapp_message") as send,
        ):
            send.return_value = {
                "ok": False,
                "retryable": False,
                "error": "Twilio rejected the Account SID or Auth Token.",
            }
            _send_one(self.failed)
        self.assertEqual(send.call_count, 1)
        sleep.assert_not_called()
        self.failed.refresh_from_db()
        self.assertEqual(self.failed.status, MSG_FAILED)
        self.assertIn("Auth Token", self.failed.error)

    def test_retryable_failure_loops_until_success(self):
        from unittest.mock import patch

        from communications.constants import MSG_PENDING, MSG_SENT
        from communications.tasks import _send_one

        self.failed.status = MSG_PENDING
        self.failed.error = ""
        self.failed.body = "Hi Kim"
        self.failed.save(update_fields=["status", "error", "body"])
        with (
            patch("communications.tasks.time.sleep"),
            patch("communications.tasks.send_whatsapp_message") as send,
        ):
            send.side_effect = [
                {"ok": False, "retryable": True, "error": "Could not reach Twilio: timed out"},
                {"ok": False, "retryable": True, "error": "HTTP 429"},
                {"ok": True, "messageId": "SMRETRY1", "chatId": "whatsapp:+254795606115"},
            ]
            _send_one(self.failed)
        self.assertEqual(send.call_count, 3)
        self.failed.refresh_from_db()
        self.assertEqual(self.failed.status, MSG_SENT)
        self.assertEqual(self.failed.wa_message_id, "SMRETRY1")


class ImmediateThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        self._target = target
        self._args = args
        self._kwargs = kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)


@override_settings(DARAJA_CALLBACK_BASE_URL="https://pay.myshop.test")
class CreditSaleNotificationTests(TestCase):
    def setUp(self):
        from datetime import date
        from decimal import Decimal

        from django.contrib.auth.models import User

        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
        from shops.models import (
            Client,
            Shop,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptLine,
            ShopReceiptStatus,
        )
        from shops.services import set_communications_setting, update_twilio_settings

        self.user = User.objects.create_user(
            username="860021",
            password="wa-credit",
            email="wa-credit@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860021",
            phone_country_code="+254",
            phone_number="700000971",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="CREDIT WA SHOP",
            location="NAIROBI",
            email="credit-wa@test.local",
            phone_number="0700000971",
            login_code="860121",
            password_hash="x",
            created_by=self.it,
        )
        self.customer = Client.objects.create(
            full_name="KIM OTIENO",
            phone_number="+254795606115",
            phone_normalized="254795606115",
            created_by=self.it,
        )
        self.receipt = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="CR-WA-1",
            kind=ShopReceiptKind.CREDIT,
            total=Decimal("250.00"),
            amount_paid=Decimal("0.00"),
            created_by=self.it,
            client=self.customer,
            client_name="KIM OTIENO",
            client_phone="+254795606115",
            credit_due_date=date(2026, 9, 1),
            status=ShopReceiptStatus.ACTIVE,
        )
        ShopReceiptLine.objects.create(
            receipt=self.receipt,
            item_name="USB CABLE",
            quantity=2,
            unit_price=Decimal("125.00"),
            line_total=Decimal("250.00"),
        )
        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
            whatsapp_from="whatsapp:+14155238886",
        )
        set_communications_setting(field="enable_automations", enabled=True)
        set_communications_setting(field="auto_payment_reminder", enabled=True)

    def tearDown(self):
        from shops.services import _invalidate_communications_settings_cache

        _invalidate_communications_settings_cache()
        super().tearDown()

    def test_credit_notice_text(self):
        from communications.automations import build_credit_sale_notification
        from shops.credit_note import client_credit_note_url, unsign_client_credit_token

        body = build_credit_sale_notification(self.receipt)
        self.assertIn("Hi Kim,", body)
        self.assertIn("Credit sale at CREDIT WA SHOP.", body)
        self.assertIn("USB CABLE x2", body)
        self.assertIn("Total due: KSh 250", body)
        self.assertIn("Pay by: 01 Sep 2026", body)
        self.assertIn("Receipt CR-WA-1", body)
        pay_url = client_credit_note_url(self.customer.pk)
        self.assertTrue(pay_url.startswith("https://pay.myshop.test/credit-note/"))
        self.assertIn("You can view your credit account and pay with M-Pesa using this link:", body)
        self.assertIn(pay_url, body)
        self.assertIn("https://", body)
        token = pay_url.rstrip("/").rsplit("/", 1)[-1]
        self.assertEqual(unsign_client_credit_token(token), self.customer.pk)

    def test_credit_notice_omits_pay_link_without_client(self):
        from communications.automations import build_credit_sale_notification

        self.receipt.client = None
        self.receipt.save(update_fields=["client"])
        body = build_credit_sale_notification(self.receipt)
        self.assertNotIn("/credit-note/", body)
        self.assertNotIn("view your credit account", body)

    def test_credit_checkout_sends_whatsapp(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_receipt_share

        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.twilio.send_whatsapp_message") as send,
        ):
            send.return_value = {"ok": True, "messageId": "SMCREDIT1"}
            maybe_send_receipt_share(self.receipt)

        send.assert_called_once()
        kwargs = send.call_args.kwargs
        self.assertEqual(kwargs["phone"], "+254795606115")
        self.assertIn("Credit sale at CREDIT WA SHOP.", kwargs["text"])
        self.assertIn("USB CABLE x2", kwargs["text"])
        self.assertIn("https://pay.myshop.test/credit-note/", kwargs["text"])
        self.assertIn("You can view your credit account and pay with M-Pesa using this link:", kwargs["text"])

    def test_credit_send_skipped_when_toggle_off(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_receipt_share
        from shops.services import set_communications_setting

        set_communications_setting(field="auto_payment_reminder", enabled=False)
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.twilio.send_whatsapp_message") as send,
        ):
            maybe_send_receipt_share(self.receipt)
        send.assert_not_called()

    def test_credit_whatsapp_required_follows_toggles(self):
        from communications.automations import credit_whatsapp_required
        from shops.services import set_communications_setting

        self.assertTrue(credit_whatsapp_required())
        set_communications_setting(field="auto_payment_reminder", enabled=False)
        self.assertFalse(credit_whatsapp_required())

    def test_sale_notice_uses_friendly_body_and_sms(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_receipt_share
        from shops.models import ShopReceiptKind
        from shops.services import set_communications_setting

        self.receipt.kind = ShopReceiptKind.SALE
        self.receipt.save(update_fields=["kind"])
        set_communications_setting(field="auto_sale_receipt", enabled=True)
        set_communications_setting(field="auto_payment_reminder", enabled=False)

        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.twilio.send_whatsapp_message") as send_wa,
            patch("communications.sms.send_sms") as send_sms,
        ):
            send_wa.return_value = {"ok": True, "messageId": "SMSALE1"}
            send_sms.return_value = {"ok": True}
            # SMS not enabled yet — WhatsApp only.
            maybe_send_receipt_share(self.receipt)

        send_wa.assert_called_once()
        self.assertIn("Sale at CREDIT WA SHOP.", send_wa.call_args.kwargs["text"])
        send_sms.assert_not_called()

        from shops.models import SmsProvider
        from shops.services import update_sms_settings

        update_sms_settings(
            provider=SmsProvider.BLESSED_TEXTS,
            api_key="sms-key",
            sender_id="23107",
        )
        set_communications_setting(field="enable_sms", enabled=True)
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.twilio.send_whatsapp_message") as send_wa,
            patch("communications.sms.send_sms") as send_sms,
        ):
            send_wa.return_value = {"ok": True, "messageId": "SMSALE2"}
            send_sms.return_value = {"ok": True}
            maybe_send_receipt_share(self.receipt)

        send_wa.assert_called_once()
        send_sms.assert_called_once()
        self.assertIn("Sale at CREDIT WA SHOP.", send_sms.call_args.kwargs["message"])


@override_settings(DARAJA_CALLBACK_BASE_URL="https://pay.myshop.test")
class CreditDueDateReminderTests(TestCase):
    def setUp(self):
        from datetime import date
        from decimal import Decimal

        from django.contrib.auth.models import User

        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
        from shops.models import (
            Client,
            Shop,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )
        from shops.services import set_communications_setting, update_twilio_settings

        self.user = User.objects.create_user(
            username="860041",
            password="wa-due",
            email="wa-due@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860041",
            phone_country_code="+254",
            phone_number="700000981",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="DUE DATE SHOP",
            location="NAIROBI",
            email="due-wa@test.local",
            phone_number="0700000981",
            login_code="860141",
            password_hash="x",
            created_by=self.it,
        )
        self.customer = Client.objects.create(
            full_name="ANN WAMBUI",
            phone_number="+254711223344",
            phone_normalized="254711223344",
            created_by=self.it,
        )
        self.today = date(2026, 11, 11)
        self.customer.credit_follow_up_date = self.today
        self.customer.save(update_fields=["credit_follow_up_date"])
        self.receipt = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="CR-DUE-1",
            kind=ShopReceiptKind.CREDIT,
            total=Decimal("500.00"),
            amount_paid=Decimal("0.00"),
            created_by=self.it,
            client=self.customer,
            client_name="ANN WAMBUI",
            client_phone="+254711223344",
            credit_due_date=date(2026, 12, 1),
            status=ShopReceiptStatus.ACTIVE,
        )
        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
            whatsapp_from="whatsapp:+14155238886",
        )
        set_communications_setting(field="enable_automations", enabled=True)
        set_communications_setting(field="auto_credit_due", enabled=True)

    def tearDown(self):
        from shops.services import _invalidate_communications_settings_cache

        _invalidate_communications_settings_cache()
        super().tearDown()

    def test_follow_up_updated_notice_text(self):
        from datetime import date
        from decimal import Decimal

        from communications.automations import build_credit_follow_up_updated_notification

        self.customer.credit_follow_up_date = date(2026, 12, 15)
        body = build_credit_follow_up_updated_notification(
            self.customer, old_date=self.today, balance=Decimal("500")
        )
        self.assertIn("Hi Ann,", body)
        self.assertIn("follow-up was scheduled", body)
        self.assertIn("Previous follow-up: 11 Nov 2026", body)
        self.assertIn("Follow-up date: 15 Dec 2026", body)
        self.assertIn("Amount due: KSh 500", body)

    def test_follow_up_today_notice_text(self):
        from decimal import Decimal

        from communications.automations import build_credit_follow_up_today_notification

        body = build_credit_follow_up_today_notification(
            self.customer, balance=Decimal("500")
        )
        self.assertIn("Hi Ann,", body)
        self.assertIn("following up", body)
        self.assertIn("Amount due: KSh 500", body)
        self.assertIn("Follow-up date: 11 Nov 2026", body)

    def test_update_follow_up_sends_notice(self):
        from decimal import Decimal
        from unittest.mock import patch

        from communications.automations import maybe_send_credit_follow_up_updated

        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.twilio.send_whatsapp_message") as send,
        ):
            send.return_value = {"ok": True, "messageId": "SMDUE1"}
            maybe_send_credit_follow_up_updated(
                self.customer, old_date=self.today, balance=Decimal("500")
            )

        send.assert_called_once()
        self.assertIn("follow-up", send.call_args.kwargs["text"].lower())

    def test_update_follow_up_uses_saved_draft(self):
        from decimal import Decimal
        from unittest.mock import patch

        from communications.automations import maybe_send_credit_follow_up_updated
        from communications.constants import (
            MESSAGE_STATUS_ACTIVE,
            TRIGGER_CHANNEL_WHATSAPP,
            TRIGGER_CREDIT_FOLLOW_UP,
        )
        from communications.models import TriggeredMessage
        from shops.services import set_communications_setting

        set_communications_setting(field="enable_whatsapp", enabled=True)
        TriggeredMessage.objects.create(
            shop=None,
            trigger=TRIGGER_CREDIT_FOLLOW_UP,
            delay_minutes=0,
            body="Draft follow-up for {first_name}: {balance} by {follow_up_date}.",
            link="{account_link}",
            channel=TRIGGER_CHANNEL_WHATSAPP,
            status=MESSAGE_STATUS_ACTIVE,
        )
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
            patch("communications.twilio.send_whatsapp_message") as send,
        ):
            send.return_value = {"ok": True, "messageId": "SMDRAFT1"}
            result = maybe_send_credit_follow_up_updated(
                self.customer, old_date=self.today, balance=Decimal("500")
            )

        self.assertTrue(result["sent"])
        dispatch.assert_called_once()
        from communications.models import OutboundMessage

        outbound = OutboundMessage.objects.latest("id")
        self.assertIn("Draft follow-up for Ann", outbound.body)
        self.assertIn("KSh 500", outbound.body)
        send.assert_not_called()

    def test_update_follow_up_skipped_when_toggle_off_and_no_draft(self):
        from decimal import Decimal
        from unittest.mock import patch

        from communications.automations import maybe_send_credit_follow_up_updated
        from communications.constants import (
            MESSAGE_STATUS_DRAFT,
            TRIGGER_CREDIT_FOLLOW_UP,
        )
        from communications.models import TriggeredMessage
        from shops.services import set_communications_setting

        set_communications_setting(field="auto_credit_due", enabled=False)
        TriggeredMessage.objects.filter(
            shop__isnull=True, trigger=TRIGGER_CREDIT_FOLLOW_UP
        ).update(status=MESSAGE_STATUS_DRAFT)
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.twilio.send_whatsapp_message") as send,
        ):
            result = maybe_send_credit_follow_up_updated(
                self.customer, old_date=self.today, balance=Decimal("500")
            )
        send.assert_not_called()
        self.assertFalse(result["sent"])
        self.assertIn("Credit follow-up", result["reason"])

    def test_update_follow_up_sends_when_saved_message_active_even_if_toggle_off(self):
        from decimal import Decimal
        from unittest.mock import patch

        from communications.automations import maybe_send_credit_follow_up_updated
        from communications.constants import (
            MESSAGE_STATUS_ACTIVE,
            TRIGGER_CHANNEL_WHATSAPP,
            TRIGGER_CREDIT_FOLLOW_UP,
        )
        from communications.models import TriggeredMessage
        from shops.services import set_communications_setting

        set_communications_setting(field="auto_credit_due", enabled=False)
        set_communications_setting(field="enable_whatsapp", enabled=True)
        TriggeredMessage.objects.filter(
            shop__isnull=True, trigger=TRIGGER_CREDIT_FOLLOW_UP
        ).delete()
        TriggeredMessage.objects.create(
            shop=None,
            trigger=TRIGGER_CREDIT_FOLLOW_UP,
            delay_minutes=0,
            body="Saved follow-up for {first_name}.",
            link="",
            channel=TRIGGER_CHANNEL_WHATSAPP,
            status=MESSAGE_STATUS_ACTIVE,
        )
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
            patch("communications.twilio.send_whatsapp_message") as send,
        ):
            send.return_value = {"ok": True, "messageId": "SMDRAFT2"}
            result = maybe_send_credit_follow_up_updated(
                self.customer, old_date=self.today, balance=Decimal("500")
            )
        self.assertTrue(result["sent"])
        dispatch.assert_called_once()

    def test_follow_up_today_processor_sends_once_and_stamps(self):
        from unittest.mock import patch

        from communications.automations import send_credit_due_today_reminders

        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.twilio.send_whatsapp_message") as send,
        ):
            send.return_value = {"ok": True, "messageId": "SMDUE2"}
            first = send_credit_due_today_reminders(today=self.today)
            second = send_credit_due_today_reminders(today=self.today)

        self.assertEqual(first["sent"], 1)
        self.assertEqual(second["sent"], 0)
        send.assert_called_once()
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.credit_follow_up_reminder_sent_on, self.today)
        self.assertIn("following up", send.call_args.kwargs["text"])

    def test_follow_up_today_skips_paid_accounts(self):
        from decimal import Decimal
        from unittest.mock import patch

        from communications.automations import send_credit_due_today_reminders

        self.receipt.amount_paid = Decimal("500.00")
        self.receipt.save(update_fields=["amount_paid"])
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.twilio.send_whatsapp_message") as send,
        ):
            result = send_credit_due_today_reminders(today=self.today)

        self.assertEqual(result["sent"], 0)
        send.assert_not_called()
        self.customer.refresh_from_db()
        self.assertIsNone(self.customer.credit_follow_up_reminder_sent_on)


@override_settings(DARAJA_CALLBACK_BASE_URL="https://pay.myshop.test")
class CreditPaidNoticeTests(TestCase):
    def setUp(self):
        from decimal import Decimal

        from django.contrib.auth.models import User

        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
        from shops.models import (
            Client,
            Shop,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )
        from shops.services import set_communications_setting, update_twilio_settings

        self.user = User.objects.create_user(
            username="860045",
            password="wa-paid",
            email="wa-paid@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860045",
            phone_country_code="+254",
            phone_number="700000982",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="PAID SHOP",
            location="NAIROBI",
            email="paid@test.local",
            phone_number="0700000982",
            login_code="860145",
            password_hash="x",
            created_by=self.it,
        )
        self.customer = Client.objects.create(
            full_name="ANN WAMBUI",
            phone_number="+254711223344",
            phone_normalized="254711223344",
            created_by=self.it,
        )
        self.receipt = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="CR-PAID-1",
            kind=ShopReceiptKind.CREDIT,
            total=Decimal("500.00"),
            amount_paid=Decimal("300.00"),
            created_by=self.it,
            client=self.customer,
            client_name="ANN WAMBUI",
            client_phone="+254711223344",
            status=ShopReceiptStatus.ACTIVE,
        )
        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
            whatsapp_from="whatsapp:+14155238886",
        )
        set_communications_setting(field="enable_whatsapp", enabled=True)
        set_communications_setting(field="enable_automations", enabled=True)

    def tearDown(self):
        from shops.services import _invalidate_communications_settings_cache

        _invalidate_communications_settings_cache()
        super().tearDown()

    def test_credit_paid_render_uses_amount_paid_and_balance(self):
        from decimal import Decimal

        from communications.automations import (
            render_credit_account_trigger_message,
        )

        body = render_credit_account_trigger_message(
            "Got {amount_paid} ({total}); balance {balance}.",
            self.customer,
            balance=Decimal("200"),
            paid=Decimal("300"),
            shop=self.shop,
        )
        self.assertIn("KSh 300", body)
        self.assertIn("KSh 200", body)
        self.assertNotIn("{amount_paid}", body)

    def test_credit_paid_uses_saved_draft(self):
        from decimal import Decimal
        from unittest.mock import patch

        from communications.automations import maybe_send_credit_paid
        from communications.constants import (
            MESSAGE_STATUS_ACTIVE,
            TRIGGER_CHANNEL_WHATSAPP,
            TRIGGER_CREDIT_PAID,
        )
        from communications.models import OutboundMessage, TriggeredMessage

        TriggeredMessage.objects.create(
            shop=None,
            trigger=TRIGGER_CREDIT_PAID,
            delay_minutes=0,
            body="Thanks {first_name} — got {amount_paid}. Balance: {balance}.",
            link="",
            channel=TRIGGER_CHANNEL_WHATSAPP,
            status=MESSAGE_STATUS_ACTIVE,
        )
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            result = maybe_send_credit_paid(
                self.customer, amount=Decimal("300"), shop=self.shop
            )
        self.assertTrue(result["sent"])
        dispatch.assert_called_once()
        outbound = OutboundMessage.objects.latest("id")
        self.assertIn("Thanks Ann", outbound.body)
        self.assertIn("KSh 300", outbound.body)
        self.assertIn("KSh 200", outbound.body)

    def test_credit_paid_skipped_without_active_draft(self):
        from decimal import Decimal

        from communications.automations import maybe_send_credit_paid

        result = maybe_send_credit_paid(
            self.customer, amount=Decimal("300"), shop=self.shop
        )
        self.assertFalse(result["sent"])
        self.assertIn("Credit paid", result["reason"])

    def test_credit_paid_off_when_automations_disabled(self):
        from decimal import Decimal

        from communications.automations import maybe_send_credit_paid
        from communications.constants import (
            MESSAGE_STATUS_ACTIVE,
            TRIGGER_CREDIT_PAID,
        )
        from communications.models import TriggeredMessage
        from shops.services import set_communications_setting

        TriggeredMessage.objects.create(
            shop=None,
            trigger=TRIGGER_CREDIT_PAID,
            body="Thanks {first_name}.",
            status=MESSAGE_STATUS_ACTIVE,
        )
        set_communications_setting(field="enable_automations", enabled=False)
        result = maybe_send_credit_paid(
            self.customer, amount=Decimal("300"), shop=self.shop
        )
        self.assertFalse(result["sent"])

    def test_credit_acknowledgment_uses_saved_draft(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_credit_acknowledgment
        from communications.constants import (
            MESSAGE_STATUS_ACTIVE,
            TRIGGER_CHANNEL_WHATSAPP,
            TRIGGER_CREDIT_ACKNOWLEDGMENT,
        )
        from communications.models import OutboundMessage, TriggeredMessage

        TriggeredMessage.objects.create(
            shop=None,
            trigger=TRIGGER_CREDIT_ACKNOWLEDGMENT,
            delay_minutes=0,
            body=(
                "Thank you {first_name}! Your credit balance is {balance}. "
                "We look forward to working with you."
            ),
            link="",
            channel=TRIGGER_CHANNEL_WHATSAPP,
            status=MESSAGE_STATUS_ACTIVE,
        )
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            result = maybe_send_credit_acknowledgment(
                self.customer, shop=self.shop
            )
        self.assertTrue(result["sent"])
        dispatch.assert_called_once()
        outbound = OutboundMessage.objects.latest("id")
        self.assertIn("Thank you Ann", outbound.body)
        self.assertIn("KSh 200", outbound.body)
        self.assertIn("look forward", outbound.body)

    def test_credit_acknowledgment_skipped_without_active_draft(self):
        from communications.automations import maybe_send_credit_acknowledgment

        result = maybe_send_credit_acknowledgment(
            self.customer, shop=self.shop
        )
        self.assertFalse(result["sent"])
        self.assertIn("Credit acknowledgment", result["reason"])


class TriggeredMessageTests(TestCase):
    def setUp(self):
        from decimal import Decimal

        from django.contrib.auth.models import User

        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
        from shops.models import (
            Client,
            Shop,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )
        from shops.services import set_communications_setting, update_twilio_settings

        self.user = User.objects.create_user(
            username="860031",
            password="wa-trig",
            email="wa-trig@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860031",
            phone_country_code="+254",
            phone_number="700000972",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="TRIG SHOP",
            location="NAIROBI",
            email="trig@test.local",
            phone_number="0700000972",
            login_code="860131",
            password_hash="x",
            created_by=self.it,
        )
        self.customer = Client.objects.create(
            full_name="KIM OTIENO",
            phone_number="+254795606116",
            phone_normalized="254795606116",
            created_by=self.it,
        )
        self.receipt = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="SL-TRIG-1",
            kind=ShopReceiptKind.SALE,
            total=Decimal("400.00"),
            amount_paid=Decimal("400.00"),
            created_by=self.it,
            client=self.customer,
            client_name="KIM OTIENO",
            client_phone="+254795606116",
            status=ShopReceiptStatus.ACTIVE,
        )
        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
            whatsapp_from="whatsapp:+14155238886",
        )
        set_communications_setting(field="enable_whatsapp", enabled=True)
        set_communications_setting(field="enable_automations", enabled=True)

    def tearDown(self):
        from shops.services import _invalidate_communications_settings_cache

        _invalidate_communications_settings_cache()
        super().tearDown()

    def _draft(self, **kwargs):
        from communications.constants import MESSAGE_STATUS_ACTIVE, TRIGGER_SALE
        from communications.models import TriggeredMessage

        data = {
            "trigger": TRIGGER_SALE,
            "body": "Hi {first_name}, thanks for shopping at {shop_name}.",
            "link": "",
            "status": MESSAGE_STATUS_ACTIVE,
            "delay_minutes": 0,
        }
        data.update(kwargs)
        return TriggeredMessage.objects.create(**data)

    def test_render_replaces_placeholders_and_appends_link(self):
        from communications.automations import render_trigger_message

        body = render_trigger_message(
            "Hi {first_name}, paid {total} at {shop_name}. Ref {receipt_number}. Balance {balance}.",
            self.receipt,
            link="https://shop.test/offer",
        )
        self.assertIn("Hi Kim,", body)
        self.assertIn("KSh 400", body)
        self.assertIn("TRIG SHOP", body)
        self.assertIn("SL-TRIG-1", body)
        self.assertTrue(body.endswith("https://shop.test/offer"))

        credit = self.receipt
        credit.amount_paid = 150
        credit.save(update_fields=["amount_paid"])
        body = render_trigger_message("Owe {balance}", self.receipt)
        self.assertIn("KSh 250", body)

    @override_settings(DARAJA_CALLBACK_BASE_URL="https://pay.myshop.test")
    def test_account_link_placeholder_resolves_per_client(self):
        from communications.automations import render_trigger_message
        from shops.credit_note import unsign_client_credit_token

        body = render_trigger_message(
            "Hi {first_name}, view your account.",
            self.receipt,
            link="{account_link}",
        )
        url = body.rsplit("\n", 1)[-1].strip()
        self.assertTrue(url.startswith("https://pay.myshop.test/credit-note/"))
        token = url.rstrip("/").rsplit("/", 1)[-1]
        self.assertEqual(unsign_client_credit_token(token), self.customer.pk)

    def test_account_link_placeholder_omitted_without_client(self):
        from communications.automations import render_trigger_message

        self.receipt.client = None
        self.receipt.save(update_fields=["client"])
        body = render_trigger_message(
            "Hi {first_name}.", self.receipt, link="{account_link}"
        )
        self.assertNotIn("/credit-note/", body)

    def test_save_draft_keeps_account_link_token_verbatim(self):
        from communications.automations import save_triggered_message

        draft = save_triggered_message(
            {
                "trigger": "sale",
                "body": "Hi {first_name}.",
                "link": "{account_link}",
                "status": "draft",
            }
        )
        self.assertEqual(draft.link, "{account_link}")

    @override_settings(DARAJA_CALLBACK_BASE_URL="https://pay.myshop.test")
    def test_receipt_link_placeholder_resolves_per_receipt(self):
        from communications.automations import render_trigger_message
        from shops.receipt_link import unsign_receipt_doc_token

        body = render_trigger_message(
            "Hi {first_name}, view your receipt.",
            self.receipt,
            link="{receipt_link}",
        )
        url = body.rsplit("\n", 1)[-1].strip()
        self.assertTrue(url.startswith("https://pay.myshop.test/receipt/"))
        token = url.rstrip("/").rsplit("/", 1)[-1]
        self.assertEqual(unsign_receipt_doc_token(token), self.receipt.pk)

    @override_settings(DARAJA_CALLBACK_BASE_URL="https://pay.myshop.test")
    def test_receipt_link_not_duplicated_when_also_in_body(self):
        from communications.automations import render_trigger_message

        body = render_trigger_message(
            "Hi {first_name}, open {receipt_link}",
            self.receipt,
            link="{receipt_link}",
        )
        self.assertEqual(body.count("https://pay.myshop.test/receipt/"), 1)

    @override_settings(DARAJA_CALLBACK_BASE_URL="https://pay.myshop.test")
    def test_quotation_link_resolves_only_for_quotations(self):
        from decimal import Decimal

        from communications.automations import render_trigger_message
        from shops.models import ShopReceipt, ShopReceiptKind, ShopReceiptStatus
        from shops.receipt_link import unsign_receipt_doc_token

        body = render_trigger_message(
            "Hi {first_name}.", self.receipt, link="{quotation_link}"
        )
        self.assertNotIn("/quotation/", body)

        quotation = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="QT-TRIG-1",
            kind=ShopReceiptKind.QUOTATION,
            total=Decimal("900.00"),
            created_by=self.it,
            client=self.customer,
            client_name="KIM OTIENO",
            client_phone="+254795606116",
            status=ShopReceiptStatus.ACTIVE,
        )
        body = render_trigger_message(
            "Hi {first_name}.", quotation, link="{quotation_link}"
        )
        url = body.rsplit("\n", 1)[-1].strip()
        self.assertTrue(url.startswith("https://pay.myshop.test/quotation/"))
        token = url.rstrip("/").rsplit("/", 1)[-1]
        self.assertEqual(unsign_receipt_doc_token(token), quotation.pk)

    def test_public_receipt_page_shows_signed_document_only(self):
        from decimal import Decimal

        from shops.models import ShopReceiptLine
        from shops.receipt_link import sign_receipt_doc_token

        ShopReceiptLine.objects.create(
            receipt=self.receipt,
            item_name="CEMENT BAG",
            quantity=Decimal("1"),
            unit_price=Decimal("400.00"),
            line_total=Decimal("400.00"),
        )
        token = sign_receipt_doc_token(self.receipt.pk)
        response = self.client.get(f"/receipt/{token}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "SL-TRIG-1")
        self.assertContains(response, "CEMENT BAG")
        self.assertContains(response, "KIM OTIENO")
        # Wrong door: a sale document is not a quotation.
        self.assertEqual(self.client.get(f"/quotation/{token}/").status_code, 404)
        # Unsigned/tampered tokens cannot reach any document.
        self.assertEqual(self.client.get("/receipt/bogus-token/").status_code, 404)

    def test_public_quotation_page_renders(self):
        from decimal import Decimal

        from shops.models import ShopReceipt, ShopReceiptKind, ShopReceiptStatus
        from shops.receipt_link import sign_receipt_doc_token

        quotation = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="QT-TRIG-2",
            kind=ShopReceiptKind.QUOTATION,
            total=Decimal("900.00"),
            created_by=self.it,
            client=self.customer,
            client_name="KIM OTIENO",
            client_phone="+254795606116",
            status=ShopReceiptStatus.ACTIVE,
        )
        token = sign_receipt_doc_token(quotation.pk)
        response = self.client.get(f"/quotation/{token}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Quotation")
        self.assertContains(response, "QT-TRIG-2")
        self.assertEqual(self.client.get(f"/receipt/{token}/").status_code, 404)

    @override_settings(DARAJA_CALLBACK_BASE_URL="https://pay.myshop.test")
    def test_trade_link_placeholder_resolves_per_client(self):
        from communications.automations import render_trigger_message
        from shops.trade_link import unsign_client_trade_token

        body = render_trigger_message(
            "Hi {first_name}, view your trades.",
            self.receipt,
            link="{trade_link}",
        )
        url = body.rsplit("\n", 1)[-1].strip()
        self.assertTrue(url.startswith("https://pay.myshop.test/trades/"))
        token = url.rstrip("/").rsplit("/", 1)[-1]
        self.assertEqual(unsign_client_trade_token(token), self.customer.pk)

    def test_trade_link_placeholder_omitted_without_client(self):
        from communications.automations import render_trigger_message

        self.receipt.client = None
        self.receipt.save(update_fields=["client"])
        body = render_trigger_message(
            "Hi {first_name}.", self.receipt, link="{trade_link}"
        )
        self.assertNotIn("/trades/", body)

    def test_public_trade_page_shows_only_that_clients_trades(self):
        from decimal import Decimal

        from shops.models import (
            Client,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptLine,
            ShopReceiptStatus,
        )
        from shops.trade_link import sign_client_trade_token

        trade = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="TO-TRIG-1",
            kind=ShopReceiptKind.TRADE_OUT,
            total=Decimal("500.00"),
            amount_paid=Decimal("200.00"),
            created_by=self.it,
            client=self.customer,
            client_name="KIM OTIENO",
            client_phone="+254795606116",
            status=ShopReceiptStatus.ACTIVE,
        )
        ShopReceiptLine.objects.create(
            receipt=trade,
            item_name="DRILL MACHINE",
            quantity=Decimal("1"),
            unit_price=Decimal("500.00"),
            line_total=Decimal("500.00"),
        )
        other_client = Client.objects.create(
            full_name="JANE DOE",
            phone_number="+254722000111",
            phone_normalized="254722000111",
            created_by=self.it,
        )
        other_trade = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="TO-OTHER-1",
            kind=ShopReceiptKind.TRADE_OUT,
            total=Decimal("900.00"),
            created_by=self.it,
            client=other_client,
            client_name="JANE DOE",
            status=ShopReceiptStatus.ACTIVE,
        )

        token = sign_client_trade_token(self.customer.pk)
        response = self.client.get(f"/trades/{token}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "TO-TRIG-1")
        self.assertContains(response, "DRILL MACHINE")
        self.assertContains(response, "KSh 300")
        self.assertNotContains(response, "TO-OTHER-1")
        # Tampered/foreign tokens cannot reach a trade account.
        self.assertEqual(self.client.get("/trades/bogus-token/").status_code, 404)

    def test_draft_save_keeps_trade_link_token_verbatim(self):
        from communications.automations import save_triggered_message

        draft = save_triggered_message(
            {
                "trigger": "trade_out",
                "body": "Hi {first_name}.",
                "link": "{trade_link}",
                "status": "draft",
            }
        )
        self.assertEqual(draft.link, "{trade_link}")

        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import BroadcastCampaign, OutboundMessage

        self._draft(
            body="Hi {first_name}, receipt {receipt_number}.",
            link="https://shop.test/thanks",
        )
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(self.receipt)

        dispatch.assert_called_once()
        campaign = BroadcastCampaign.objects.get()
        self.assertEqual(campaign.status, "queued")
        self.assertEqual(campaign.filters["trigger_label"], "Auto message · Sale")
        message = OutboundMessage.objects.get()
        self.assertEqual(message.phone, "+254795606116")
        self.assertIn("Hi Kim,", message.body)
        self.assertIn("SL-TRIG-1", message.body)
        self.assertIn("https://shop.test/thanks", message.body)

    def test_whatsapp_draft_skipped_when_whatsapp_channel_off(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import OutboundMessage
        from shops.services import set_communications_setting

        set_communications_setting(field="enable_whatsapp", enabled=False)
        self._draft(channel="whatsapp")
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(self.receipt)

        dispatch.assert_not_called()
        self.assertFalse(OutboundMessage.objects.exists())

    def test_active_draft_suppresses_legacy_receipt_share(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_receipt_share
        from shops.services import set_communications_setting

        set_communications_setting(field="auto_sale_receipt", enabled=True)
        self._draft(channel="whatsapp")
        with patch("communications.automations._queue_customer_notice") as queue_send:
            maybe_send_receipt_share(self.receipt, message="receipt text")

        queue_send.assert_not_called()

    def test_legacy_receipt_share_sends_when_no_active_draft(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_receipt_share
        from shops.services import set_communications_setting

        set_communications_setting(field="auto_sale_receipt", enabled=True)
        with patch("communications.automations._queue_customer_notice") as queue_send:
            maybe_send_receipt_share(self.receipt, message="receipt text")

        queue_send.assert_called_once()
        kwargs = queue_send.call_args.kwargs
        self.assertIn("Sale at", kwargs["body"])

    def _enable_sms(self):
        from shops.models import SmsProvider
        from shops.services import set_communications_setting, update_sms_settings

        update_sms_settings(
            provider=SmsProvider.BLESSED_TEXTS,
            api_key="sms-key",
            sender_id="23107",
        )
        set_communications_setting(field="enable_sms", enabled=True)

    def test_trade_out_draft_queues_message(self):
        from decimal import Decimal
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import OutboundMessage
        from shops.models import ShopReceipt, ShopReceiptKind, ShopReceiptStatus

        trade_receipt = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="TO-TRIG-1",
            kind=ShopReceiptKind.TRADE_OUT,
            total=Decimal("150.00"),
            amount_paid=Decimal("150.00"),
            created_by=self.it,
            client=self.customer,
            client_name="KIM OTIENO",
            client_phone="+254795606116",
            status=ShopReceiptStatus.ACTIVE,
        )
        self._draft(trigger="trade_out", channel="whatsapp")
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(trade_receipt)

        dispatch.assert_called_once()
        message = OutboundMessage.objects.get()
        self.assertEqual(message.channel, "whatsapp")
        self.assertEqual(message.phone, "+254795606116")
        self.assertIn("Auto message · Trade out", str(
            message.campaign.filters.get("trigger_label")
        ))

    def test_sms_channel_draft_queues_sms_message(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import OutboundMessage

        self._enable_sms()
        self._draft(channel="sms", body="SMS for {first_name}.")
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(self.receipt)

        dispatch.assert_called_once()
        message = OutboundMessage.objects.get()
        self.assertEqual(message.channel, "sms")
        self.assertIn("SMS for Kim.", message.body)

    def test_both_channel_draft_queues_two_messages(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import OutboundMessage

        self._enable_sms()
        self._draft(channel="both")
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(self.receipt)

        dispatch.assert_called_once()
        self.assertCountEqual(
            OutboundMessage.objects.values_list("channel", flat=True),
            ["whatsapp", "sms"],
        )

    def test_activities_feed_lists_triggered_sms_with_status(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.campaigns import activities_payload

        self._enable_sms()
        self._draft(channel="sms", body="SMS for {first_name}.")
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send"),
        ):
            maybe_send_triggered_messages(self.receipt)

        feeds = {chan["slug"]: chan for chan in activities_payload()["channels"]}
        sms_feed = feeds["sms"]["messages"]
        self.assertEqual(len(sms_feed), 1)
        row = sms_feed[0]
        self.assertIn("SMS for Kim.", row["body"])
        self.assertEqual(row["display_status"], "queued")
        self.assertEqual(row["reason"], "Waiting in queue")
        self.assertEqual(row["client_name"], "KIM OTIENO")
        self.assertTrue(row["is_triggered"])
        self.assertIn("Sale", row["kind_label"])
        self.assertEqual(feeds["sms"]["waiting"], 1)
        self.assertEqual(feeds["whatsapp"]["messages"], [])

    def test_activities_feed_shows_shop_and_filters_by_it(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.campaigns import channel_activities_payload
        from shops.models import Shop

        self._enable_sms()
        self._draft(channel="sms", body="SMS for {first_name}.")
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send"),
        ):
            maybe_send_triggered_messages(self.receipt)

        feeds = {c["slug"]: c for c in channel_activities_payload()}
        row = feeds["sms"]["messages"][0]
        self.assertEqual(row["shop_id"], self.shop.pk)
        self.assertEqual(row["shop_label"], "TRIG SHOP")

        other = Shop.objects.create(
            name="OTHER SHOP",
            location="NAIROBI",
            email="other@test.local",
            phone_number="0700000999",
            login_code="860132",
            password_hash="x",
        )
        own = {c["slug"]: c for c in channel_activities_payload(shop=str(self.shop.pk))}
        self.assertEqual(len(own["sms"]["messages"]), 1)
        elsewhere = {c["slug"]: c for c in channel_activities_payload(shop=str(other.pk))}
        self.assertEqual(elsewhere["sms"]["messages"], [])

    def test_sms_draft_skipped_without_sms_setup(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import OutboundMessage

        self._draft(channel="sms")
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(self.receipt)

        dispatch.assert_not_called()
        self.assertFalse(OutboundMessage.objects.exists())

    def test_delayed_draft_waits_as_scheduled_campaign(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import BroadcastCampaign

        self._draft(delay_minutes=90)
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations.threading.Timer") as timer,
        ):
            maybe_send_triggered_messages(self.receipt)

        campaign = BroadcastCampaign.objects.get()
        self.assertEqual(campaign.status, "draft")
        self.assertTrue(campaign.filters.get("send_after"))
        timer.assert_called_once()
        self.assertEqual(timer.call_args.args[0], 90 * 60)

    def test_draft_and_wrong_trigger_send_nothing(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.constants import MESSAGE_STATUS_DRAFT, TRIGGER_QUOTATION
        from communications.models import OutboundMessage

        self._draft(status=MESSAGE_STATUS_DRAFT)
        self._draft(trigger=TRIGGER_QUOTATION)
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(self.receipt)
        dispatch.assert_not_called()
        self.assertFalse(OutboundMessage.objects.exists())

    def test_automations_off_sends_nothing(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import OutboundMessage
        from shops.services import set_communications_setting

        self._draft()
        set_communications_setting(field="enable_automations", enabled=False)
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(self.receipt)
        dispatch.assert_not_called()
        self.assertFalse(OutboundMessage.objects.exists())

    def test_shop_override_on_uses_shop_drafts(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import OutboundMessage
        from shops.models import ShopPosSettings

        self._draft(body="COMPANY message")
        self._draft(shop=self.shop, body="SHOP message")
        ShopPosSettings.objects.create(
            shop=self.shop, override_messages=True
        )
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(self.receipt)

        dispatch.assert_called_once()
        message = OutboundMessage.objects.get()
        self.assertIn("SHOP message", message.body)
        self.assertNotIn("COMPANY message", message.body)

    def test_shop_override_off_falls_back_to_company_drafts(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import OutboundMessage

        self._draft(body="COMPANY message")
        self._draft(shop=self.shop, body="SHOP message")
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(self.receipt)

        dispatch.assert_called_once()
        message = OutboundMessage.objects.get()
        self.assertIn("COMPANY message", message.body)
        self.assertNotIn("SHOP message", message.body)

    def test_shop_drafts_do_not_leak_to_other_shops(self):
        from decimal import Decimal
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import OutboundMessage
        from shops.models import (
            Shop,
            ShopPosSettings,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )

        other_shop = Shop.objects.create(
            name="OTHER SHOP",
            location="MOMBASA",
            email="other@test.local",
            phone_number="0700000333",
            login_code="860133",
            password_hash="x",
            created_by=self.it,
        )
        other_receipt = ShopReceipt.objects.create(
            shop=other_shop,
            receipt_number="SL-OTHER-1",
            kind=ShopReceiptKind.SALE,
            total=Decimal("100.00"),
            amount_paid=Decimal("100.00"),
            created_by=self.it,
            client=self.customer,
            client_name="KIM OTIENO",
            client_phone="+254795606116",
            status=ShopReceiptStatus.ACTIVE,
        )
        self._draft(shop=self.shop, body="SHOP A message")
        ShopPosSettings.objects.create(
            shop=self.shop, override_messages=True
        )
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(other_receipt)
        dispatch.assert_not_called()
        self.assertFalse(OutboundMessage.objects.exists())

    def test_enabling_messages_override_seeds_company_drafts(self):
        from communications.constants import MESSAGE_STATUS_DRAFT
        from communications.models import TriggeredMessage
        from shops.services import set_shop_pos_override

        self._draft(body="COMPANY sale")
        self._draft(body="COMPANY draft", status=MESSAGE_STATUS_DRAFT)
        set_shop_pos_override(
            shop=self.shop, section="messages", enabled=True
        )

        shop_drafts = TriggeredMessage.objects.filter(shop=self.shop)
        self.assertEqual(shop_drafts.count(), 2)
        self.assertTrue(
            shop_drafts.filter(body="COMPANY sale").exists()
        )
        # Turning off falls back to company drafts; re-enabling does not re-seed.
        set_shop_pos_override(
            shop=self.shop, section="messages", enabled=False
        )
        set_shop_pos_override(
            shop=self.shop, section="messages", enabled=True
        )
        self.assertEqual(
            TriggeredMessage.objects.filter(shop=self.shop).count(), 2
        )

    def _second_employee(self):
        from django.contrib.auth.models import User

        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus

        user = User.objects.create_user(
            username="860033",
            password="x",
            first_name="Amina",
            last_name="Store",
            is_active=True,
        )
        return EmployeeProfile.objects.create(
            user=user,
            employee_id="860033",
            phone_country_code="+254",
            phone_number="711222333",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.SHOP_MANAGER,
        )

    def test_staff_draft_sends_to_picked_users_only(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import OutboundMessage

        self._second_employee()  # active but not picked — gets nothing
        draft = self._draft(recipient_mode="staff", channel="whatsapp")
        draft.recipients.set([self.it])
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(self.receipt)

        dispatch.assert_called_once()
        message = OutboundMessage.objects.get()
        # Goes to the picked employee — not the customer, not other staff.
        self.assertEqual(message.phone, "+254700000972")
        self.assertNotEqual(message.phone, "+254795606116")
        self.assertEqual(message.client_name, self.user.get_full_name() or "860031")

    def test_staff_draft_with_no_recipients_sends_nothing(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_triggered_messages
        from communications.models import OutboundMessage

        self._draft(recipient_mode="staff")
        with (
            patch("communications.automations.threading.Thread", ImmediateThread),
            patch("communications.automations._dispatch_triggered_send") as dispatch,
        ):
            maybe_send_triggered_messages(self.receipt)
        dispatch.assert_not_called()
        self.assertFalse(OutboundMessage.objects.exists())

    def test_save_draft_specific_users_requires_a_pick(self):
        from django.core.exceptions import ValidationError

        from communications.automations import save_triggered_message

        with self.assertRaises(ValidationError):
            save_triggered_message(
                {
                    "trigger": "sale",
                    "body": "Hi {first_name}.",
                    "status": "draft",
                    "recipient_mode": "staff",
                }
            )

        draft = save_triggered_message(
            {
                "trigger": "sale",
                "body": "Hi {first_name}.",
                "status": "draft",
                "recipient_mode": "staff",
                "recipient_id": [str(self.it.pk)],
            }
        )
        self.assertEqual(draft.recipient_mode, "staff")
        self.assertEqual(list(draft.recipients.all()), [self.it])

    def test_save_draft_anyone_clears_recipients(self):
        from communications.automations import save_triggered_message

        draft = self._draft(recipient_mode="staff")
        draft.recipients.set([self.it])
        save_triggered_message(
            {
                "draft_id": str(draft.pk),
                "trigger": "sale",
                "body": "Hi {first_name}.",
                "status": "draft",
                "recipient_mode": "party",
            }
        )
        draft.refresh_from_db()
        self.assertEqual(draft.recipient_mode, "party")
        self.assertFalse(draft.recipients.exists())


class TriggeredDispatchTests(TestCase):
    @override_settings(COMMS_SEND_MODE="cron")
    def test_cron_mode_sends_triggered_campaign_inline(self):
        from unittest.mock import patch

        from communications.automations import _dispatch_triggered_send

        with (
            patch("communications.tasks.process_campaign_sync") as process,
            patch("communications.campaigns.enqueue_campaign") as enqueue,
        ):
            _dispatch_triggered_send(42)
        process.assert_called_once_with(42)
        enqueue.assert_not_called()

    @override_settings(COMMS_SEND_MODE="auto", REDIS_ENABLED=True)
    def test_celery_ready_uses_normal_enqueue(self):
        from unittest.mock import patch

        from communications.automations import _dispatch_triggered_send

        with (
            patch("communications.tasks.process_campaign_sync") as process,
            patch("communications.campaigns.enqueue_campaign") as enqueue,
        ):
            _dispatch_triggered_send(42)
        enqueue.assert_called_once_with(42)
        process.assert_not_called()


class SmsBatchSendTests(TestCase):
    def _campaign(self):
        from communications.models import BroadcastCampaign

        return BroadcastCampaign.objects.create(
            body_template="Sale alert",
            status="queued",
            recipient_count=3,
        )

    def _message(self, campaign, phone, body="Sale alert"):
        from communications.models import OutboundMessage

        return OutboundMessage.objects.create(
            campaign=campaign,
            channel="sms",
            phone=phone,
            body=body,
            status="pending",
        )

    def test_sms_recipients_send_in_batched_provider_calls(self):
        from unittest.mock import patch

        from communications.models import OutboundMessage
        from communications.tasks import process_campaign_sync

        campaign = self._campaign()
        self._message(campaign, "+254700000001")
        self._message(campaign, "+254700000002")
        self._message(campaign, "+254700000003", body="Different body")

        def fake_send(*, phone, message, **kwargs):
            numbers = str(phone).split(",")
            return {
                "ok": True,
                "results": [
                    {
                        "ok": True,
                        "phone": number,
                        "status": "1000",
                        "message_id": f"id-{number}",
                    }
                    for number in numbers
                ],
            }

        with patch("communications.sms.send_sms", side_effect=fake_send) as send:
            process_campaign_sync(campaign.pk)

        # One API call per distinct body — not one per recipient.
        self.assertEqual(send.call_count, 2)
        for message in OutboundMessage.objects.all():
            self.assertEqual(message.status, "sent")
            self.assertTrue(message.wa_message_id.startswith("id-"))
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, "done")

    def test_sms_batch_permanent_error_fails_without_retry(self):
        from unittest.mock import patch

        from communications.models import OutboundMessage
        from communications.tasks import process_campaign_sync

        campaign = self._campaign()
        self._message(campaign, "+254700000001")

        with patch(
            "communications.sms.send_sms",
            return_value={
                "ok": False,
                "results": [
                    {
                        "ok": False,
                        "phone": "254700000001",
                        "status": "1002",
                        "error": "Invalid API Key (1002)",
                        "retryable": False,
                    }
                ],
                "error": "Invalid API Key (1002)",
            },
        ) as send:
            process_campaign_sync(campaign.pk)

        send.assert_called_once()
        message = OutboundMessage.objects.get()
        self.assertEqual(message.status, "failed")
        self.assertIn("Invalid API Key", message.error)


class SmsResultTests(TestCase):
    def test_sms_result_surfaces_retryable_only_when_all_rows_flagged(self):
        from communications.sms import _sms_result

        result = _sms_result([{"ok": False, "error": "Insufficient balance", "retryable": False}])
        self.assertFalse(result["retryable"])
        unflagged = _sms_result([{"ok": False, "error": "Could not reach SMS provider"}])
        self.assertNotIn("retryable", unflagged)

    def test_send_sms_validation_errors_are_not_retried(self):
        from communications.sms import send_sms

        self.assertFalse(send_sms(phone="", message="hi")["retryable"])
        self.assertFalse(send_sms(phone="+254700000001", message="")["retryable"])

    def test_failure_retryable_classification(self):
        from communications.sms import _sms_failure_retryable

        self.assertFalse(_sms_failure_retryable("Invalid API Key", "1002"))
        self.assertFalse(_sms_failure_retryable("Insufficient balance"))
        self.assertFalse(_sms_failure_retryable("InvalidPhoneNumber"))
        self.assertTrue(_sms_failure_retryable("Could not reach provider"))
        self.assertTrue(_sms_failure_retryable("Request timed out"))


@override_settings(DARAJA_CALLBACK_BASE_URL="https://pay.myshop.test")
class CreditNotePublicPayTests(TestCase):
    def setUp(self):
        from decimal import Decimal

        from django.contrib.auth.models import User

        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
        from shops.models import (
            Client,
            Shop,
            ShopReceipt,
            ShopReceiptKind,
            ShopReceiptStatus,
        )

        self.user = User.objects.create_user(
            username="860031",
            password="cn-pay",
            email="cn-pay@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860031",
            phone_country_code="+254",
            phone_number="700000981",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="CREDIT NOTE SHOP",
            location="NAIROBI",
            email="cn-shop@test.local",
            phone_number="0700000981",
            login_code="860131",
            password_hash="x",
            created_by=self.it,
        )
        self.customer = Client.objects.create(
            full_name="KIM OTIENO",
            phone_number="+254795606115",
            phone_normalized="254795606115",
            created_by=self.it,
        )
        self.receipt = ShopReceipt.objects.create(
            shop=self.shop,
            receipt_number="CN-PAY-1",
            kind=ShopReceiptKind.CREDIT,
            total=Decimal("250.00"),
            amount_paid=Decimal("0.00"),
            created_by=self.it,
            client=self.customer,
            client_name="KIM OTIENO",
            client_phone="+254795606115",
            status=ShopReceiptStatus.ACTIVE,
        )
        self._enable_stk()

    def tearDown(self):
        from shops.services import _invalidate_daraja_settings_cache

        _invalidate_daraja_settings_cache()
        super().tearDown()

    def _enable_stk(self):
        from shops.services import _invalidate_daraja_settings_cache, get_daraja_settings

        row = get_daraja_settings()
        row.enable_stk_push = True
        row.credentials_valid = True
        row.consumer_key = "test-key"
        row.consumer_secret = "test-secret"
        row.passkey = "test-pass"
        row.shortcode = "174379"
        row.callback_base_url = "https://pay.myshop.test"
        row.save()
        _invalidate_daraja_settings_cache()

    def test_signed_link_opens_client_credit_account(self):
        from shops.credit_note import client_credit_note_path, client_credit_note_url

        url = client_credit_note_url(self.customer.pk)
        self.assertTrue(url.startswith("https://pay.myshop.test/credit-note/"))
        response = self.client.get(client_credit_note_path(self.customer.pk))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Your credit account")
        self.assertContains(response, "KIM OTIENO")
        self.assertContains(response, "data-stk-initiate-url")
        self.assertContains(response, "Pay")

    def test_pay_without_stk_does_not_update_balance(self):
        from decimal import Decimal

        from django.core.exceptions import ValidationError

        from shops.credit_note import apply_client_credit_note_payment

        with self.assertRaises(ValidationError):
            apply_client_credit_note_payment(
                client_id=self.customer.pk,
                amount="250",
                phone="+254795606115",
            )
        self.receipt.refresh_from_db()
        self.assertEqual(self.receipt.amount_paid, Decimal("0.00"))

    def test_pending_stk_does_not_update_balance(self):
        from decimal import Decimal

        from django.core.exceptions import ValidationError

        from shops.credit_note import apply_client_credit_note_payment
        from shops.models import MpesaStkPayment, MpesaStkPurpose, MpesaStkStatus

        pending = MpesaStkPayment.objects.create(
            purpose=MpesaStkPurpose.CREDIT,
            status=MpesaStkStatus.PENDING,
            amount=Decimal("250.00"),
            phone="254795606115",
            account_kind="credit",
            account_id=self.customer.pk,
        )
        with self.assertRaises(ValidationError):
            apply_client_credit_note_payment(
                client_id=self.customer.pk,
                amount="250",
                phone="+254795606115",
                stk_payment_id=pending.public_id,
            )
        self.receipt.refresh_from_db()
        self.assertEqual(self.receipt.amount_paid, Decimal("0.00"))

    def test_successful_stk_updates_balance(self):
        from decimal import Decimal

        from shops.credit_note import apply_client_credit_note_payment
        from shops.models import MpesaStkPayment, MpesaStkPurpose, MpesaStkStatus

        success = MpesaStkPayment.objects.create(
            purpose=MpesaStkPurpose.CREDIT,
            status=MpesaStkStatus.SUCCESS,
            amount=Decimal("250.00"),
            phone="254795606115",
            account_kind="credit",
            account_id=self.customer.pk,
            mpesa_receipt_number="RHLTEST1",
        )
        result = apply_client_credit_note_payment(
            client_id=self.customer.pk,
            amount="250",
            phone="+254795606115",
            stk_payment_id=success.public_id,
        )
        self.assertTrue(result["ok"])
        self.receipt.refresh_from_db()
        self.assertEqual(self.receipt.amount_paid, Decimal("250.00"))
        success.refresh_from_db()
        self.assertTrue(success.applied)


class SupplierAutomationTests(TestCase):
    def setUp(self):
        from decimal import Decimal

        from django.contrib.auth.models import User

        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
        from items.models import (
            Item,
            StockEntrySource,
            StockMovement,
            StockMovementLine,
            StockMovementType,
            StockPaymentStatus,
        )
        from shops.models import (
            Expense,
            ExpenseCategory,
            ExpensePaymentStatus,
            Shop,
        )
        from shops.services import set_communications_setting, update_twilio_settings

        self.user = User.objects.create_user(
            username="860041",
            password="wa-sup",
            email="wa-sup@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860041",
            phone_country_code="+254",
            phone_number="700000991",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.shop = Shop.objects.create(
            name="SUPPLIER WA SHOP",
            location="NAIROBI",
            email="sup-wa@test.local",
            phone_number="0700000991",
            login_code="860141",
            password_hash="x",
            created_by=self.it,
        )
        self.item = Item.objects.create(
            name="RICE 5KG",
            category="GROCERY",
            description="Supplier automation fixture",
            minimum_selling_price=Decimal("10.00"),
            shop_price=Decimal("25.00"),
            stock=10,
            track_serial_number=False,
            created_by=self.it,
        )
        self.movement = StockMovement.objects.create(
            movement_type=StockMovementType.IN,
            entry_source=StockEntrySource.BUY_ITEMS,
            shop=self.shop,
            created_by=self.it,
        )
        StockMovementLine.objects.create(
            movement=self.movement,
            item=self.item,
            quantity=2,
            buying_price=Decimal("400.00"),
            payment_status=StockPaymentStatus.PAID,
            supplier_name="KIM SUPPLIES",
            supplier_phone_country_code="+254",
            supplier_phone_number="795606115",
        )
        self.expense = Expense.objects.create(
            shop=self.shop,
            category=ExpenseCategory.RENT,
            name="SHOP RENT",
            amount=Decimal("5000.00"),
            amount_paid=Decimal("0.00"),
            payment_status=ExpensePaymentStatus.UNPAID,
            supplier_name="KIM LANDLORD",
            supplier_phone_country_code="+254",
            supplier_phone_number="712345678",
            created_by=self.it,
        )
        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
            whatsapp_from="whatsapp:+14155238886",
        )
        set_communications_setting(field="enable_automations", enabled=True)
        set_communications_setting(field="enable_whatsapp", enabled=True)
        set_communications_setting(field="auto_stock_supplier", enabled=True)
        set_communications_setting(field="auto_expense_supplier", enabled=True)

    def tearDown(self):
        from shops.services import _invalidate_communications_settings_cache

        _invalidate_communications_settings_cache()
        super().tearDown()

    def test_stock_supplier_notice_text(self):
        from communications.automations import build_stock_supplier_notification

        body = build_stock_supplier_notification(self.movement)
        self.assertIn("Hi Kim,", body)
        self.assertIn("We received stock at SUPPLIER WA SHOP.", body)
        self.assertIn("RICE 5KG x2", body)
        self.assertIn("Total: KSh 800", body)
        self.assertIn("Payment: Paid in full", body)
        self.assertIn("Ref I", body)

    def test_unpaid_supply_notice_states_balance(self):
        from decimal import Decimal

        from communications.automations import build_stock_supplier_notification
        from items.models import StockMovement, StockMovementLine

        movement = StockMovement.objects.create(
            movement_type=self.movement.movement_type,
            entry_source=self.movement.entry_source,
            shop=self.shop,
            created_by=self.it,
        )
        StockMovementLine.objects.create(
            movement=movement,
            item=self.item,
            quantity=1,
            buying_price=Decimal("300.00"),
            payment_status="unpaid",
            supplier_name="KIM SUPPLIES",
            supplier_phone_country_code="+254",
            supplier_phone_number="795606115",
        )
        body = build_stock_supplier_notification(movement)
        self.assertIn("Payment: Unpaid — balance KSh 300", body)
        self.assertIn("once it's settled", body)

    def test_expense_supplier_notice_text(self):
        from communications.automations import build_expense_supplier_notification

        body = build_expense_supplier_notification([self.expense])
        self.assertIn("Hi Kim,", body)
        self.assertIn("We recorded an expense at SUPPLIER WA SHOP.", body)
        self.assertIn("SHOP RENT", body)
        self.assertIn("Total: KSh 5,000", body)
        self.assertIn("Payment: Unpaid", body)
        self.assertIn("Ref E", body)

    def test_buy_stock_queues_supplier_notice(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_stock_supplier_notice
        from communications.models import OutboundMessage

        with patch(
            "communications.automations._dispatch_triggered_send"
        ) as dispatch:
            maybe_send_stock_supplier_notice(self.movement)
        dispatch.assert_called_once()
        message = OutboundMessage.objects.get()
        self.assertEqual(message.channel, "whatsapp")
        self.assertEqual(message.phone, "+254795606115")
        self.assertIn("We received stock at SUPPLIER WA SHOP.", message.body)
        self.assertIn("Payment: Paid in full", message.body)
        self.assertEqual(message.client_name, "KIM SUPPLIES")

    def test_register_expense_queues_supplier_notice(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_expense_supplier_notice
        from communications.models import OutboundMessage

        with patch(
            "communications.automations._dispatch_triggered_send"
        ) as dispatch:
            maybe_send_expense_supplier_notice(expense=self.expense)
        dispatch.assert_called_once()
        message = OutboundMessage.objects.get()
        self.assertEqual(message.channel, "whatsapp")
        self.assertEqual(message.phone, "+254712345678")
        self.assertIn("We recorded an expense at SUPPLIER WA SHOP.", message.body)

    def test_stock_send_skipped_when_toggle_off(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_stock_supplier_notice
        from communications.models import OutboundMessage
        from shops.services import set_communications_setting

        set_communications_setting(field="auto_stock_supplier", enabled=False)
        with patch(
            "communications.automations._dispatch_triggered_send"
        ) as dispatch:
            maybe_send_stock_supplier_notice(self.movement)
        dispatch.assert_not_called()
        self.assertFalse(OutboundMessage.objects.exists())

    def test_stock_management_stock_in_sends(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_stock_supplier_notice
        from communications.models import OutboundMessage
        from items.models import StockEntrySource

        self.movement.entry_source = StockEntrySource.STOCK_MANAGEMENT
        self.movement.save(update_fields=["entry_source"])
        with patch(
            "communications.automations._dispatch_triggered_send"
        ) as dispatch:
            maybe_send_stock_supplier_notice(self.movement)
        dispatch.assert_called_once()
        self.assertTrue(OutboundMessage.objects.exists())

    def test_customer_return_stock_in_does_not_send(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_stock_supplier_notice
        from communications.models import OutboundMessage
        from items.models import StockEntrySource

        self.movement.entry_source = StockEntrySource.CUSTOMER_RETURN
        self.movement.save(update_fields=["entry_source"])
        with patch(
            "communications.automations._dispatch_triggered_send"
        ) as dispatch:
            maybe_send_stock_supplier_notice(self.movement)
        dispatch.assert_not_called()
        self.assertFalse(OutboundMessage.objects.exists())

    def test_supplier_payment_notice_text(self):
        from communications.automations import build_supplier_payment_notification

        body = build_supplier_payment_notification(
            "KIM SUPPLIES", amount="400", balance_after="600", receipt_ref="I7"
        )
        self.assertIn("Hi Kim,", body)
        self.assertIn("We paid KSh 400 for your supplies.", body)
        self.assertIn("Ref I7", body)
        self.assertIn("Balance left: KSh 600", body)

        settled = build_supplier_payment_notification(
            "KIM SUPPLIES", amount="400", balance_after="0"
        )
        self.assertIn("Your account is now fully settled.", settled)

    def test_supplier_payment_notice_queues_message(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_supplier_payment_notice
        from communications.models import OutboundMessage
        from items.models import Supplier

        supplier = Supplier.objects.create(
            name="KIM SUPPLIES",
            phone_country_code="+254",
            phone_number="795606115",
        )
        with patch(
            "communications.automations._dispatch_triggered_send"
        ) as dispatch:
            maybe_send_supplier_payment_notice(
                supplier,
                kind="stock",
                amount="400",
                balance_after="600",
                receipt_ref="I7",
            )
        dispatch.assert_called_once()
        message = OutboundMessage.objects.get()
        self.assertEqual(message.phone, "+254795606115")
        self.assertIn("We paid KSh 400 for your supplies.", message.body)
        self.assertIn("Balance left: KSh 600", message.body)
        self.assertEqual(message.client_name, "KIM SUPPLIES")

    def test_supplier_payment_notice_skipped_when_toggle_off(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_supplier_payment_notice
        from communications.models import OutboundMessage
        from items.models import Supplier
        from shops.services import set_communications_setting

        supplier = Supplier.objects.create(
            name="KIM SUPPLIES",
            phone_country_code="+254",
            phone_number="795606115",
        )
        set_communications_setting(field="auto_stock_supplier", enabled=False)
        with patch(
            "communications.automations._dispatch_triggered_send"
        ) as dispatch:
            maybe_send_supplier_payment_notice(
                supplier, kind="stock", amount="400", balance_after="0"
            )
        dispatch.assert_not_called()
        self.assertFalse(OutboundMessage.objects.exists())

    def test_paying_unpaid_supply_notifies_supplier(self):
        """End-to-end: paying a stock supplier queues them a payment notice."""
        from unittest.mock import patch

        from communications.models import OutboundMessage
        from employees.analytics_services import apply_supplier_receipt_payment
        from items.models import Supplier, StockPaymentStatus

        supplier = Supplier.objects.create(
            name="KIM SUPPLIES",
            phone_country_code="+254",
            phone_number="795606115",
        )
        self.it.assigned_shops.add(self.shop)
        self.movement.lines.update(payment_status=StockPaymentStatus.UNPAID)
        with (
            patch(
                "django.db.transaction.on_commit",
                side_effect=lambda cb: cb(),
            ),
            patch(
                "communications.automations._dispatch_triggered_send"
            ) as dispatch,
        ):
            result = apply_supplier_receipt_payment(
                profile=self.it,
                kind="stock",
                account_id=supplier.pk,
                receipt_id=self.movement.pk,
                amount="800",
            )
        self.assertTrue(result["ok"])
        dispatch.assert_called_once()
        message = OutboundMessage.objects.get()
        self.assertEqual(message.phone, "+254795606115")
        self.assertIn("We paid KSh 800 for your supplies.", message.body)
        self.assertIn("fully settled", message.body)

    def test_supply_draft_sends_custom_message(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_stock_supplier_notice
        from communications.models import OutboundMessage, TriggeredMessage

        TriggeredMessage.objects.create(
            trigger="supply",
            body="Supply received {first_name}: {total} ({balance} unpaid) ref {receipt_number} at {shop_name}.",
            channel="whatsapp",
            status="active",
        )
        with patch(
            "communications.automations._dispatch_triggered_send"
        ) as dispatch:
            maybe_send_stock_supplier_notice(self.movement)
        dispatch.assert_called_once()
        message = OutboundMessage.objects.get()
        self.assertEqual(message.channel, "whatsapp")
        self.assertEqual(message.phone, "+254795606115")
        self.assertIn("Supply received Kim:", message.body)
        self.assertIn("KSh 800", message.body)
        self.assertIn("ref I", message.body)
        self.assertNotIn("We received stock", message.body)
        self.assertEqual(message.client_name, "KIM SUPPLIES")

    def test_supply_draft_sends_even_when_legacy_toggle_off(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_stock_supplier_notice
        from communications.models import OutboundMessage, TriggeredMessage
        from shops.services import set_communications_setting

        set_communications_setting(field="auto_stock_supplier", enabled=False)
        TriggeredMessage.objects.create(
            trigger="supply",
            body="Custom supply note.",
            channel="whatsapp",
            status="active",
        )
        with patch(
            "communications.automations._dispatch_triggered_send"
        ) as dispatch:
            maybe_send_stock_supplier_notice(self.movement)
        dispatch.assert_called_once()
        self.assertEqual(OutboundMessage.objects.get().body, "Custom supply note.")

    def test_supply_draft_specific_users_notifies_staff_not_supplier(self):
        from unittest.mock import patch

        from communications.automations import (
            maybe_send_stock_supplier_notice,
            maybe_send_supplier_payment_notice,
        )
        from communications.models import OutboundMessage, TriggeredMessage
        from items.models import Supplier

        draft = TriggeredMessage.objects.create(
            trigger="supply",
            body="Stock in: {total} ref {receipt_number} at {shop_name}.",
            channel="whatsapp",
            status="active",
            recipient_mode="staff",
        )
        draft.recipients.set([self.it])
        pay_draft = TriggeredMessage.objects.create(
            trigger="supplier_payment",
            body="Paid {total} ref {receipt_number}.",
            channel="whatsapp",
            status="active",
            recipient_mode="staff",
        )
        pay_draft.recipients.set([self.it])
        supplier = Supplier.objects.create(
            name="KIM SUPPLIES",
            phone_country_code="+254",
            phone_number="795606115",
        )
        with patch(
            "communications.automations._dispatch_triggered_send"
        ) as dispatch:
            maybe_send_stock_supplier_notice(self.movement)
            maybe_send_supplier_payment_notice(
                supplier,
                kind="stock",
                amount="400",
                balance_after="0",
                receipt_ref="I7",
            )
        self.assertEqual(dispatch.call_count, 2)
        # Both supplier triggers went to the picked employee — the supplier
        # phone never received anything.
        self.assertEqual(
            set(OutboundMessage.objects.values_list("phone", flat=True)),
            {"+254700000991"},
        )
        bodies = list(OutboundMessage.objects.values_list("body", flat=True))
        self.assertTrue(any("Stock in: KSh 800" in body for body in bodies))
        self.assertTrue(any("Paid KSh 400 ref I7." in body for body in bodies))

    def test_supplier_payment_draft_sends_custom_message(self):
        from unittest.mock import patch

        from communications.automations import maybe_send_supplier_payment_notice
        from communications.models import OutboundMessage, TriggeredMessage
        from items.models import Supplier

        supplier = Supplier.objects.create(
            name="KIM SUPPLIES",
            phone_country_code="+254",
            phone_number="795606115",
        )
        TriggeredMessage.objects.create(
            trigger="supplier_payment",
            body="Paid {total} to {full_name}; {balance} left. {receipt_number}",
            channel="whatsapp",
            status="active",
        )
        with patch(
            "communications.automations._dispatch_triggered_send"
        ) as dispatch:
            maybe_send_supplier_payment_notice(
                supplier,
                kind="stock",
                amount="400",
                balance_after="600",
                receipt_ref="I7",
            )
        dispatch.assert_called_once()
        message = OutboundMessage.objects.get()
        self.assertEqual(
            message.body, "Paid KSh 400 to KIM SUPPLIES; KSh 600 left. I7"
        )
        self.assertEqual(message.phone, "+254795606115")

    def test_render_supplier_message_placeholders(self):
        from communications.automations import render_supplier_trigger_message

        body = render_supplier_trigger_message(
            "Hi {first_name} ({full_name}), total {total}, balance {balance}, ref {receipt_number}, {shop_name}.",
            supplier_name="KIM SUPPLIES LTD",
            total="800",
            balance="300",
            receipt_ref="I7",
            shop_name="SUPPLIER WA SHOP",
            link="https://shop.test/docs",
        )
        self.assertIn("Hi Kim (KIM SUPPLIES LTD)", body)
        self.assertIn("total KSh 800", body)
        self.assertIn("balance KSh 300", body)
        self.assertIn("ref I7", body)
        self.assertIn("SUPPLIER WA SHOP.", body)
        self.assertTrue(body.endswith("https://shop.test/docs"))


class WhatsAppInboxTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from employees.models import EmployeeProfile, EmployeeRole, EmployeeStatus
        from shops.models import Client

        self.user = User.objects.create_user(
            username="860088",
            password="wa-inbox",
            email="wa-inbox@test.local",
            is_active=True,
        )
        self.it = EmployeeProfile.objects.create(
            user=self.user,
            employee_id="860088",
            phone_country_code="+254",
            phone_number="700000888",
            status=EmployeeStatus.ACTIVE,
            role=EmployeeRole.IT_SUPPORT,
        )
        self.customer = Client.objects.create(
            full_name="JANE DOE",
            phone_number="0712345678",
            phone_normalized="254712345678",
            created_by=self.it,
        )

    @override_settings(DEBUG=True)
    def test_webhook_stores_reply_and_inbox_shows_it(self):
        from communications.models import InboundReply

        response = self.client.post(
            "/twilio/incoming/",
            {
                "MessageSid": "SM" + "d" * 32,
                "From": "whatsapp:+254712345678",
                "WaId": "254712345678",
                "Body": "I want the Pixel 9",
                "ProfileName": "Jane",
            },
        )
        self.assertEqual(response.status_code, 200)
        row = InboundReply.objects.get(wa_message_id="SM" + "d" * 32)
        self.assertEqual(row.phone, "254712345678")
        self.assertEqual(row.body, "I want the Pixel 9")
        self.assertEqual(row.client_id, self.customer.pk)

        self.client.force_login(self.user)
        page = self.client.get("/it-support/whatsapp/inbox/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "I want the Pixel 9")
        self.assertContains(page, "JANE DOE")
        self.assertContains(page, "Type a message")
        self.assertContains(page, "New chat")
        self.assertContains(page, 'data-wa-app')
        labels = [item["label"] for item in page.context["page_sidebar"]["primary"]]
        self.assertEqual(
            labels,
            ["Dashboard", "Communication settings", "Message drafts", "Share items", "Contacts", "Inbox", "Activities"],
        )
        self.assertTrue(page.context["page_sidebar"]["primary"][5].get("active"))
        self.assertEqual(page.context["inbox"]["count"], 1)

    def test_join_messages_are_not_stored(self):
        from communications.models import InboundReply
        from communications.replies import record_inbound_reply
        from shops.services import get_communications_settings

        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            whatsapp_from="whatsapp:+14155238886",
            join_code="control-did",
        )
        self.assertIsNone(
            record_inbound_reply(
                message_sid="SM" + "e" * 32,
                from_value="whatsapp:ke.123456789",
                wa_id="254712345678",
                body="join control-did",
            )
        )
        self.assertEqual(InboundReply.objects.count(), 0)
        row = get_communications_settings()
        self.assertEqual(row.twilio_whatsapp_lids.get("254712345678"), "ke.123456789")

    def test_sandbox_join_lid_matches_recipient_not_latest_stranger(self):
        from unittest.mock import patch

        from communications.twilio import _sandbox_join_lid_for_phone

        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            whatsapp_from="whatsapp:+14155238886",
            join_code="control-did",
        )

        class ListResponse:
            def read(self):
                return (
                    b'{"messages":['
                    b'{"direction":"inbound","to":"whatsapp:+14155238886",'
                    b'"from":"whatsapp:ke.999999999","body":"join control-did","wa_id":"254700000001"},'
                    b'{"direction":"inbound","to":"whatsapp:+14155238886",'
                    b'"from":"whatsapp:ke.123456789","body":"join control-did","wa_id":"254712345678"}'
                    b"]}"
                )

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch("communications.twilio.urlopen", return_value=ListResponse()):
            lid = _sandbox_join_lid_for_phone(
                "ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "secret-token",
                "whatsapp:+14155238886",
                "+254712345678",
            )
        self.assertEqual(lid, "ke.123456789")

    def test_sync_pulls_inbound_from_twilio_list(self):
        from unittest.mock import patch

        from communications.models import InboundReply
        from communications.twilio import sync_inbound_replies

        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
        )

        class ListResponse:
            def read(self):
                return (
                    b'{"messages":[{"sid":"SM'
                    + b"f" * 32
                    + b'","direction":"inbound","from":"whatsapp:+254712345678",'
                    + b'"body":"Is this in stock?","date_sent":"Wed, 19 Aug 2026 08:00:00 +0000"}]}'
                )

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch("communications.twilio.urlopen", return_value=ListResponse()):
            saved = sync_inbound_replies(force=True)
        self.assertEqual(saved, 1)
        row = InboundReply.objects.get(wa_message_id="SM" + "f" * 32)
        self.assertEqual(row.body, "Is this in stock?")
        self.assertEqual(row.client_id, self.customer.pk)

    def test_send_reply_joins_the_same_chat(self):
        from unittest.mock import patch

        from communications.models import InboundReply, OutboundMessage
        from communications.replies import record_inbound_reply
        from django.utils import timezone

        record_inbound_reply(
            message_sid="SM" + "d" * 32,
            from_value="whatsapp:+254712345678",
            wa_id="254712345678",
            body="Do you have stock?",
            created_at=timezone.now(),
        )
        update_twilio_settings(
            account_sid="ACaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            auth_token="secret-token",
            from_number="+14155552671",
            whatsapp_from="whatsapp:+14155238886",
        )
        self.client.force_login(self.user)
        with patch("communications.twilio.send_whatsapp_message") as send:
            send.return_value = {
                "ok": True,
                "messageId": "SM" + "a" * 32,
                "chatId": "whatsapp:+254712345678",
                "status": "queued",
            }
            response = self.client.post(
                "/it-support/whatsapp/api/inbox/",
                data='{"action":"send","phone":"254712345678","body":"Yes, it is in stock"}',
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200, response.content.decode()[:500])
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["count"], 1)
        bodies = [msg["body"] for msg in payload["threads"][0]["messages"]]
        self.assertIn("Do you have stock?", bodies)
        self.assertIn("Yes, it is in stock", bodies)
        self.assertTrue(
            OutboundMessage.objects.filter(body="Yes, it is in stock").exists()
        )
        self.assertEqual(InboundReply.objects.count(), 1)

