import re
import uuid

from django.db import models

from employees.models import EmployeeRole


def shop_image_path(instance, filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "jpg"
    return f"shops/images/{instance.pk or uuid.uuid4().hex}.{ext}"


def company_logo_path(instance, filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "png"
    return f"company/logo/{instance.pk or uuid.uuid4().hex}.{ext}"


class Shop(models.Model):
    name = models.CharField(max_length=200, db_index=True)
    location = models.CharField(max_length=255)
    latitude = models.DecimalField(
        max_digits=10,
        decimal_places=7,
        null=True,
        blank=True,
    )
    longitude = models.DecimalField(
        max_digits=10,
        decimal_places=7,
        null=True,
        blank=True,
    )
    maps_url = models.URLField(max_length=500, blank=True, default="")
    email = models.EmailField()
    phone_number = models.CharField(max_length=40)
    receipt_phone_number = models.CharField(
        max_length=40,
        blank=True,
        default="",
        help_text="Phone printed on this shop's receipts. Blank uses the company phone.",
    )
    theme = models.CharField(
        max_length=32,
        blank=True,
        default="",
        help_text="Shop brand palette. Blank uses the company theme.",
    )
    login_code = models.CharField(max_length=6, unique=True, db_index=True)
    password_hash = models.CharField(max_length=128)
    image = models.ImageField(upload_to=shop_image_path, blank=True, null=True)
    is_suspended = models.BooleanField(default=False, db_index=True)
    is_hidden = models.BooleanField(default=False, db_index=True)
    active_session_key = models.CharField(
        max_length=40,
        blank=True,
        default="",
        editable=False,
        help_text=(
            "Session key of the most recent shop portal sign-in. "
            "Diagnostic only — concurrent shop sessions are allowed."
        ),
    )
    wifi_printer_host = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text=(
            "Default Wi‑Fi receipt printer IP/host for this shop (LAN only). "
            "Saved when a terminal connects so every device on the same Wi‑Fi can print."
        ),
    )
    wifi_printer_port = models.PositiveIntegerField(
        default=9100,
        help_text="TCP port of the shop's default Wi‑Fi printer (raw ESC/POS is usually 9100).",
    )
    print_agent_token = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text=(
            "Bearer token for the shop's local print agent. Required for Wi‑Fi "
            "printing when MY-SHOP runs on a hosted server that cannot reach the "
            "shop LAN — the agent polls PrintAgentJob rows and prints them locally."
        ),
    )
    print_agent_scan = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Last LAN printer list reported by the shop's local print agent. "
            "Hosted deployments show these in the Wi‑Fi printer Scan."
        ),
    )
    print_agent_scan_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the print agent last reported its LAN printer scan.",
    )
    print_agent_seen_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the print agent last polled for jobs (liveness).",
    )
    print_agent_scan_request = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Pending on-demand scan the print agent picks up on its next "
            'poll: {"at": epoch_seconds, "hosts": [...], "subnets": [...]}.'
        ),
    )
    created_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shops_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({self.location})"

    def has_coordinates(self):
        return self.latitude is not None and self.longitude is not None


class ShopReceiptKind(models.TextChoices):
    SALE = "sale", "Sale"
    CREDIT = "credit", "Credit"
    QUOTATION = "quotation", "Quotation"
    TRADE_OUT = "trade_out", "Trade out"
    TRADE_IN = "trade_in", "Trade in"
    GIFT = "gift", "Gift"


class ShopReceiptStatus(models.TextChoices):
    ACTIVE = "active", "Pending"
    CONFIRMED = "confirmed", "Confirmed"
    PARTIAL_RETURN = "partial_return", "Partially returned"
    CANCELLED = "cancelled", "Cancelled"


# Receipts that still count toward sales / catalogue (not fully cancelled).
COUNTED_RECEIPT_STATUSES = (
    ShopReceiptStatus.ACTIVE,
    ShopReceiptStatus.CONFIRMED,
    ShopReceiptStatus.PARTIAL_RETURN,
)


class ShopPaymentMethod(models.TextChoices):
    CASH = "cash", "Cash"
    MPESA = "mpesa", "M-Pesa"
    CARD = "card", "Card"
    TILL = "till", "M-Pesa Till"
    BOTH = "both", "Cash & M-Pesa"
    CASH_CARD = "cash_card", "Cash & Card"
    CASH_TILL = "cash_till", "Cash & Till"
    MPESA_CARD = "mpesa_card", "M-Pesa & Card"
    MPESA_TILL = "mpesa_till", "M-Pesa & Till"
    CARD_TILL = "card_till", "Card & Till"
    CASH_MPESA_CARD = "cash_mpesa_card", "Cash, M-Pesa & Card"
    CASH_MPESA_TILL = "cash_mpesa_till", "Cash, M-Pesa & Till"
    CASH_CARD_TILL = "cash_card_till", "Cash, Card & Till"
    MPESA_CARD_TILL = "mpesa_card_till", "M-Pesa, Card & Till"
    CASH_MPESA_CARD_TILL = "cash_mpesa_card_till", "Cash, M-Pesa, Card & Till"
    NONE = "none", "None"


# Till channels each payment method feeds, in deterministic order.
PAYMENT_METHOD_CHANNELS = {
    ShopPaymentMethod.CASH: ("cash",),
    ShopPaymentMethod.MPESA: ("mpesa",),
    ShopPaymentMethod.CARD: ("card",),
    ShopPaymentMethod.TILL: ("till",),
    ShopPaymentMethod.BOTH: ("cash", "mpesa"),
    ShopPaymentMethod.CASH_CARD: ("cash", "card"),
    ShopPaymentMethod.CASH_TILL: ("cash", "till"),
    ShopPaymentMethod.MPESA_CARD: ("mpesa", "card"),
    ShopPaymentMethod.MPESA_TILL: ("mpesa", "till"),
    ShopPaymentMethod.CARD_TILL: ("card", "till"),
    ShopPaymentMethod.CASH_MPESA_CARD: ("cash", "mpesa", "card"),
    ShopPaymentMethod.CASH_MPESA_TILL: ("cash", "mpesa", "till"),
    ShopPaymentMethod.CASH_CARD_TILL: ("cash", "card", "till"),
    ShopPaymentMethod.MPESA_CARD_TILL: ("mpesa", "card", "till"),
    ShopPaymentMethod.CASH_MPESA_CARD_TILL: ("cash", "mpesa", "card", "till"),
    ShopPaymentMethod.NONE: (),
}

# Payment method → POS settings toggle that enables it.
PAYMENT_METHOD_TOGGLES = {
    ShopPaymentMethod.CASH: "enable_cash",
    ShopPaymentMethod.MPESA: "enable_mpesa",
    ShopPaymentMethod.CARD: "enable_card",
    ShopPaymentMethod.TILL: "enable_till",
    ShopPaymentMethod.BOTH: "enable_cash_mpesa",
    ShopPaymentMethod.CASH_CARD: "enable_cash_card",
    ShopPaymentMethod.CASH_TILL: "enable_cash_till",
    ShopPaymentMethod.MPESA_CARD: "enable_mpesa_card",
    ShopPaymentMethod.MPESA_TILL: "enable_mpesa_till",
    ShopPaymentMethod.CARD_TILL: "enable_card_till",
    ShopPaymentMethod.CASH_MPESA_CARD: "enable_cash_mpesa_card",
    ShopPaymentMethod.CASH_MPESA_TILL: "enable_cash_mpesa_till",
    ShopPaymentMethod.CASH_CARD_TILL: "enable_cash_card_till",
    ShopPaymentMethod.MPESA_CARD_TILL: "enable_mpesa_card_till",
    ShopPaymentMethod.CASH_MPESA_CARD_TILL: "enable_cash_mpesa_card_till",
}

# Methods a customer can pay a sale with at checkout (all except NONE).
SALE_PAYMENT_METHODS = tuple(PAYMENT_METHOD_TOGGLES)

CHANNEL_LABELS = {
    "cash": "Cash",
    "mpesa": "M-Pesa",
    "card": "Card",
    "till": "M-Pesa Till",
}

# Tender channels in deterministic order (the till columns on receipts,
# day sessions, expenses, and the cashiers report).
TILL_CHANNELS = tuple(CHANNEL_LABELS)

_CHANNEL_SET_TO_METHOD = {
    frozenset(channels): method
    for method, channels in PAYMENT_METHOD_CHANNELS.items()
    if channels
}


def payment_method_channels(method) -> tuple:
    """Till channels (cash/mpesa/card/till) a payment method draws on."""
    return PAYMENT_METHOD_CHANNELS.get((method or "").strip().lower(), ())


def payment_method_for_channels(channels) -> str:
    """Payment method matching an exact set of non-zero till channels."""
    return _CHANNEL_SET_TO_METHOD.get(
        frozenset(str(c) for c in channels if c), ShopPaymentMethod.NONE
    )


class Client(models.Model):
    full_name = models.CharField(max_length=200)
    phone_number = models.CharField(max_length=40)
    phone_normalized = models.CharField(max_length=40, unique=True, db_index=True)
    email = models.EmailField(blank=True, default="")
    credit_follow_up_date = models.DateField(
        null=True,
        blank=True,
        help_text="Follow-up date for this client's open credit account.",
    )
    credit_follow_up_reminder_sent_on = models.DateField(
        null=True,
        blank=True,
        help_text="Local date the morning-of-follow-up client reminder was sent.",
    )
    created_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="clients_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["full_name", "id"]
        indexes = [
            models.Index(fields=["full_name"], name="shops_client_full_name_idx"),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.phone_number})"


class ShopReceipt(models.Model):
    shop = models.ForeignKey(
        Shop,
        on_delete=models.PROTECT,
        related_name="receipts",
    )
    receipt_number = models.CharField(max_length=40, db_index=True)
    kind = models.CharField(
        max_length=16,
        choices=ShopReceiptKind.choices,
        default=ShopReceiptKind.SALE,
        db_index=True,
    )
    payment_method = models.CharField(
        max_length=24,
        choices=ShopPaymentMethod.choices,
        default=ShopPaymentMethod.CASH,
    )
    client = models.ForeignKey(
        Client,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="receipts",
    )
    client_name = models.CharField(max_length=200, blank=True, default="")
    client_phone = models.CharField(max_length=40, blank=True, default="")
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tax_percent = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    amount_paid = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cash_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    mpesa_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    card_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    till_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    mpesa_receipt_number = models.CharField(max_length=40, blank=True, default="")
    confirmed_payment_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Payment date/time entered when confirming the sale in analytics.",
    )
    settled_from_credit = models.BooleanField(
        default=False,
        db_index=True,
        help_text="True when this sale was converted from a fully paid credit receipt.",
    )
    settled_from_trade = models.BooleanField(
        default=False,
        db_index=True,
        help_text="True when this sale was converted from a cleared trade-out receipt.",
    )
    converted_from_kind = models.CharField(
        max_length=16,
        choices=ShopReceiptKind.choices,
        blank=True,
        default="",
        db_index=True,
        help_text=(
            "Receipt kind this receipt was converted from (latest conversion) — "
            "tally lists show both letters, e.g. CS0005 for credit→sale."
        ),
    )
    trade_exchange_value = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Cumulative buying value of items stocked in to clear a trade-out.",
    )
    source_shop = models.ForeignKey(
        Shop,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="trade_ins_sent",
        help_text="Shop that sent the goods on a trade-in receipt.",
    )
    trade_settlements = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Trade settlement events: "
            "[{type, amount|value, method?, item_id?, item_name?, qty?, "
            "buying_price?, stock_movement_id?, at, by_id}, ...]."
        ),
    )
    share_whatsapp = models.BooleanField(default=False)
    status = models.CharField(
        max_length=20,
        choices=ShopReceiptStatus.choices,
        default=ShopReceiptStatus.ACTIVE,
        db_index=True,
    )
    created_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.PROTECT,
        related_name="shop_receipts",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    credit_due_date = models.DateField(
        null=True,
        blank=True,
        help_text="Expected payment date for credit sales.",
    )
    last_returned_at = models.DateTimeField(null=True, blank=True)
    last_returned_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shop_receipts_returned",
    )
    return_payment_events = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Till refund events for customer returns: "
            "[{at, cash, mpesa, by_id}, ...]. "
            "Sale-day till uses original tender; return-day till subtracts these."
        ),
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["shop", "created_at"],
                name="shopreceipt_shop_created_idx",
            ),
            # Till/day windows filter shop + confirmed_payment_at.
            models.Index(
                fields=["shop", "confirmed_payment_at"],
                name="shopreceipt_shop_confirmed_idx",
            ),
            # Return-refund windows filter shop + last_returned_at.
            models.Index(
                fields=["shop", "last_returned_at"],
                name="shopreceipt_shop_returned_idx",
            ),
            # Client-lookup joins deliveries on client_phone.
            models.Index(
                fields=["client_phone"],
                name="shopreceipt_client_phone_idx",
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "receipt_number"],
                name="uniq_shop_receipt_number",
            ),
        ]

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        if "kind" not in instance.get_deferred_fields():
            instance._db_kind = instance.kind
        return instance

    def refresh_from_db(self, *args, **kwargs):
        super().refresh_from_db(*args, **kwargs)
        self._db_kind = self.kind

    def save(self, *args, **kwargs):
        # Conversion guard: any write that changes `kind` must record the
        # source kind so tallies can render the dual code (CS0417-style).
        # Stamps converted_from_kind even when a caller forgets — including
        # save(update_fields=[...]) writes that would otherwise drop it.
        update_fields = kwargs.get("update_fields")
        if self.pk is not None and (
            update_fields is None or "kind" in update_fields
        ):
            previous_kind = getattr(self, "_db_kind", None)
            if previous_kind is None:
                previous_kind = (
                    type(self)
                    ._default_manager.filter(pk=self.pk)
                    .values_list("kind", flat=True)
                    .first()
                )
            if previous_kind and previous_kind != self.kind:
                self.converted_from_kind = previous_kind
                if update_fields is not None and (
                    "converted_from_kind" not in update_fields
                ):
                    kwargs["update_fields"] = set(update_fields) | {
                        "converted_from_kind"
                    }
        super().save(*args, **kwargs)
        self._db_kind = self.kind

    def __str__(self):
        return f"{self.receipt_number} ({self.get_kind_display()})"


class ShopReceiptRoleConfirmation(models.Model):
    """One role's independent check on a receipt from confirm-receipts.

    Only written while CompanyPosSettings.enable_independent_receipt_confirmation
    is on: every role with the confirm permission records its own tick here so
    the page can show which roles checked — the real receipt status still only
    flips when a role holding analytics/finalize-receipts confirms.
    """

    receipt = models.ForeignKey(
        ShopReceipt,
        on_delete=models.CASCADE,
        related_name="role_confirmations",
    )
    role = models.CharField(max_length=40, choices=EmployeeRole.choices)
    confirmed_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="receipt_role_confirmations",
    )
    confirmed_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["confirmed_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["receipt", "role"],
                name="uniq_receipt_role_confirmation",
            ),
        ]

    def __str__(self):
        return f"{self.receipt.receipt_number} · {self.get_role_display()}"


class ShopDeliveryStatus(models.TextChoices):
    OPEN = "open", "Open"
    ACCEPTED = "accepted", "Accepted"
    DELIVERED = "delivered", "Delivered"
    DELIVERED_PAID = "delivered_paid", "Delivered (paid)"
    # Legacy rows created before delivered / delivered_paid.
    COMPLETED = "completed", "Completed"
    CANCELLED = "cancelled", "Cancelled"


# Terminal delivery outcomes shown on the rider completed board.
SHOP_DELIVERY_DONE_STATUSES = frozenset(
    {
        ShopDeliveryStatus.DELIVERED,
        ShopDeliveryStatus.DELIVERED_PAID,
        ShopDeliveryStatus.COMPLETED,
    }
)


class ShopDelivery(models.Model):
    """Customer delivery job created from MY-SHOP checkout."""

    receipt = models.OneToOneField(
        ShopReceipt,
        on_delete=models.CASCADE,
        related_name="delivery",
    )
    shop = models.ForeignKey(
        Shop,
        on_delete=models.PROTECT,
        related_name="deliveries",
    )
    status = models.CharField(
        max_length=16,
        choices=ShopDeliveryStatus.choices,
        default=ShopDeliveryStatus.OPEN,
        db_index=True,
    )
    location_text = models.CharField(max_length=500, blank=True, default="")
    latitude = models.DecimalField(
        max_digits=10,
        decimal_places=7,
        null=True,
        blank=True,
    )
    longitude = models.DecimalField(
        max_digits=10,
        decimal_places=7,
        null=True,
        blank=True,
    )
    maps_url = models.URLField(max_length=500, blank=True, default="")
    fee_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Delivery fee charged on this receipt (0 = free).",
    )
    distance_km = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Estimated road distance from the shop to the drop-off.",
    )
    eta_minutes = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Estimated travel minutes from the shop to the drop-off.",
    )
    expected_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Target complete time once a rider accepts (accepted_at + eta).",
    )
    assigned_riders = models.ManyToManyField(
        "employees.EmployeeProfile",
        blank=True,
        related_name="assigned_deliveries",
        help_text="Optional. Empty = any rider may accept.",
    )
    accepted_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="accepted_deliveries",
    )
    accepted_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    receiver_name = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text="Who received the goods at drop-off (sales).",
    )
    payment_reference = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="M-Pesa or other payment reference collected on credit deliveries.",
    )
    payment_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the customer paid the rider (credit deliveries).",
    )
    payment_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.PROTECT,
        related_name="deliveries_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["status", "created_at"],
                name="shopdeliv_status_created_idx",
            ),
            models.Index(
                fields=["shop", "status"],
                name="shopdeliv_shop_status_idx",
            ),
        ]

    def __str__(self):
        return f"Delivery {self.pk} · {self.receipt.receipt_number}"

    @property
    def client_name(self):
        return (self.receipt.client_name or "").strip()

    @property
    def client_phone(self):
        return (self.receipt.client_phone or "").strip()

    def has_coordinates(self):
        return self.latitude is not None and self.longitude is not None

    @property
    def actual_minutes(self):
        """Minutes from accept to complete, or None if either stamp is missing."""
        if not self.accepted_at or not self.completed_at:
            return None
        seconds = (self.completed_at - self.accepted_at).total_seconds()
        if seconds < 0:
            return None
        return int(round(seconds / 60.0))

    @property
    def expected_minutes(self):
        """Planned travel minutes used for variance (eta_minutes)."""
        if self.eta_minutes is None:
            return None
        return int(self.eta_minutes)

    @property
    def timing_variance_minutes(self):
        """Actual − expected minutes. Negative = early, positive = late."""
        actual = self.actual_minutes
        expected = self.expected_minutes
        if actual is None or expected is None:
            return None
        return int(actual) - int(expected)

    @property
    def timing_variance_label(self):
        variance = self.timing_variance_minutes
        if variance is None:
            return ""
        if variance == 0:
            return "On time"
        if variance < 0:
            return f"{abs(variance)} min early"
        return f"{variance} min late"

    @property
    def timing_variance_tone(self):
        variance = self.timing_variance_minutes
        if variance is None:
            return ""
        if variance <= 0:
            return "early"
        if variance <= 5:
            return "near"
        return "late"


class ShopReceiptLine(models.Model):
    receipt = models.ForeignKey(
        ShopReceipt,
        on_delete=models.CASCADE,
        related_name="lines",
    )
    item = models.ForeignKey(
        "items.Item",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shop_receipt_lines",
    )
    item_name = models.CharField(max_length=200)
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    returned_quantity = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    unit_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Cost per unit at sale (weighted average / last buy snapshot).",
    )
    line_total = models.DecimalField(max_digits=12, decimal_places=2)
    line_cogs = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="unit_cost × original quantity at sale; remaining COGS uses unit_cost × remaining qty.",
    )
    serial_numbers = models.JSONField(default=list, blank=True)
    returned_serial_numbers = models.JSONField(default=list, blank=True)
    return_batches = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Per-return events: [{qty, at, by_id, serials, reason}, ...]. "
            "Used so stock reports attribute returns to the day they happened."
        ),
    )

    class Meta:
        ordering = ["id"]

    def __str__(self):
        qty = self.quantity
        if qty is not None:
            qty = qty.normalize()
        return f"{self.item_name} × {qty}"

    @property
    def remaining_quantity(self):
        from decimal import Decimal

        remaining = Decimal(self.quantity or 0) - Decimal(
            self.returned_quantity or 0
        )
        return max(Decimal("0"), remaining)

    @property
    def remaining_serial_numbers(self) -> list:
        returned = {
            str(s).strip()
            for s in (self.returned_serial_numbers or [])
            if str(s).strip()
        }
        return [
            str(s).strip()
            for s in (self.serial_numbers or [])
            if str(s).strip() and str(s).strip() not in returned
        ]


class ShopDaySession(models.Model):
    """Tracks open/close of a shop trading day with till balances."""

    shop = models.ForeignKey(
        Shop,
        on_delete=models.PROTECT,
        related_name="day_sessions",
    )
    opened_at = models.DateTimeField(auto_now_add=True, db_index=True)
    closed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    opening_cash = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    opening_mpesa = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    opening_card = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    opening_till = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    opening_credit = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    closing_cash = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    closing_mpesa = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    closing_card = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    closing_till = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    closing_credit = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    stock_confirmed_open = models.BooleanField(default=False)
    stock_confirmed_close = models.BooleanField(default=False)
    opened_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.PROTECT,
        related_name="shop_days_opened",
    )
    closed_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="shop_days_closed",
    )
    edit_opened_at = models.DateTimeField(null=True, blank=True)
    edit_opened_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="shop_days_edit_opened",
    )
    edit_open_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-opened_at"]
        indexes = [
            # get_open_shop_day / get_last_closed_shop_day per shop.
            models.Index(
                fields=["shop", "closed_at"], name="shopday_shop_closed_idx"
            ),
        ]

    def __str__(self):
        state = "open" if self.is_open else "closed"
        return f"{self.shop.name} day session ({state})"

    @property
    def is_open(self) -> bool:
        return self.closed_at is None

    @property
    def is_edit_open(self) -> bool:
        return self.edit_opened_at is not None


class StoreTillSession(models.Model):
    """Open/close till for a store workspace (stock money, not POS sales).

    ``shop=None`` scopes the session to the central store till (Company
    Store Manager); a shop row scopes it to that shop's store till (Shop
    Store Manager). Like day sessions, activity attaches by time window —
    the balance summary replays store/shop/shelf stock movements and store
    till drawings stamped inside ``[activity_start, closed_at)``.
    """

    shop = models.ForeignKey(
        Shop,
        on_delete=models.PROTECT,
        related_name="store_till_sessions",
        null=True,
        blank=True,
        help_text="Shop store till; blank means the central store till.",
    )
    opened_at = models.DateTimeField(auto_now_add=True, db_index=True)
    closed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    opening_cash = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    opening_mpesa = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    opening_card = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    opening_till = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    closing_cash = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    closing_mpesa = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    closing_card = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    closing_till = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    opened_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.PROTECT,
        related_name="store_tills_opened",
    )
    closed_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="store_tills_closed",
    )

    class Meta:
        ordering = ["-opened_at"]
        indexes = [
            # get_open_store_till / get_last_closed_store_till per scope.
            models.Index(
                fields=["shop", "closed_at"], name="storetill_shop_closed_idx"
            ),
        ]

    def __str__(self):
        scope = self.shop.name if self.shop_id else "Central store"
        state = "open" if self.is_open else "closed"
        return f"{scope} store till ({state})"

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


class StoreTillDrawing(models.Model):
    """Money drawn from a store till, scoped like :class:`StoreTillSession`.

    ``shop=None`` rows belong to the central store till. Drawn/released by
    follow the owner-drawings audit shape: two distinct employees — the
    person taking the money and the employee releasing it.
    """

    shop = models.ForeignKey(
        Shop,
        on_delete=models.PROTECT,
        related_name="store_till_drawings",
        null=True,
        blank=True,
        help_text="Shop store till; blank means the central store till.",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    cash_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    mpesa_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    card_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    till_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    drawn_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.PROTECT,
        related_name="store_till_drawings_taken",
        help_text="Person taking the money (drawer code).",
    )
    released_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.PROTECT,
        related_name="store_till_drawings_released",
        help_text="Employee releasing the money (authorising code).",
    )
    note = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(
                fields=["shop", "created_at"], name="storetill_draw_scope_idx"
            ),
        ]

    def __str__(self):
        scope = self.shop.name if self.shop_id else "Central store"
        return f"{scope} store till drawing {self.amount}"


class CompanyProfile(models.Model):
    """Company-wide identity details (singleton row)."""

    name = models.CharField(max_length=200, blank=True, default="")
    phone_number = models.CharField(max_length=40, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    location = models.CharField(max_length=255, blank=True, default="")
    logo = models.ImageField(upload_to=company_logo_path, blank=True, null=True)
    theme = models.CharField(
        max_length=32,
        blank=True,
        default="harbor",
        help_text="Company brand palette applied across MY-SHOP (independent of light/dark).",
    )
    main_website_shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Shop catalogue shown on the main (apex) domain.",
    )
    main_website_domain = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Apex domain that should show the main shop website, e.g. richcom.co.ke.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Company profile"
        verbose_name_plural = "Company profile"

    def __str__(self):
        return self.name or "Company profile"


class CompanyPosSettings(models.Model):
    """Company-wide MY-SHOP POS options (singleton row)."""

    enable_sale = models.BooleanField(default=True)
    enable_credit = models.BooleanField(default=True)
    enable_quotation = models.BooleanField(default=True)
    enable_trade_out = models.BooleanField(default=True)
    enable_trade_in = models.BooleanField(default=True)
    enable_gift = models.BooleanField(default=True)
    enable_cash = models.BooleanField(default=True)
    enable_mpesa = models.BooleanField(default=True)
    enable_card = models.BooleanField(default=False)
    enable_till = models.BooleanField(default=False)
    enable_cash_mpesa = models.BooleanField(default=True)
    enable_cash_card = models.BooleanField(default=False)
    enable_cash_till = models.BooleanField(default=False)
    enable_mpesa_card = models.BooleanField(default=False)
    enable_mpesa_till = models.BooleanField(default=False)
    enable_card_till = models.BooleanField(default=False)
    enable_cash_mpesa_card = models.BooleanField(default=False)
    enable_cash_mpesa_till = models.BooleanField(default=False)
    enable_cash_card_till = models.BooleanField(default=False)
    enable_mpesa_card_till = models.BooleanField(default=False)
    enable_cash_mpesa_card_till = models.BooleanField(default=False)
    enable_discount = models.BooleanField(default=True)
    enable_stock_tracking = models.BooleanField(
        default=True,
        help_text="When on, checkout requires enough shop stock. When off, sales can proceed without stock.",
    )
    enable_shelf_mode = models.BooleanField(
        default=False,
        help_text="When on, the shop tracks a separate shelf stock list registered by hand. Shelf items are not sold at the POS.",
    )
    block_negative_stock = models.BooleanField(
        default=True,
        help_text="When on, tracked item sales cannot take shop stock below zero. When off, tracked items can sell into negative stock.",
    )
    enable_combo_items = models.BooleanField(
        default=True,
        help_text="When on, combo items can be registered in Item Management and sold (the sale tallies each component by its portion). When off, combos cannot be registered or sold.",
    )
    enable_open_close = models.BooleanField(
        default=True,
        help_text="When on, staff must open the shop day before selling and are redirected to open/close. When off, open/close is optional.",
    )
    require_clock_in = models.BooleanField(
        default=False,
        help_text="When on, employees must be clocked in before a sale can complete.",
    )
    enable_passwordless_shop_switch = models.BooleanField(
        default=False,
        help_text="When on, a signed-in shop session can switch to another shop without re-entering the shop password.",
    )
    enable_employee_session_timeout = models.BooleanField(
        default=False,
        help_text="When on, employee portal sessions sign out after the set idle time. When off, employees stay signed in until they log out.",
    )
    employee_session_timeout_minutes = models.PositiveIntegerField(
        default=120,
        help_text="Minutes of inactivity before an employee session is signed out.",
    )
    enable_shop_session_timeout = models.BooleanField(
        default=False,
        help_text="When on, shop portal sessions sign out after the set idle time. When off, a shop stays signed in until logout.",
    )
    shop_session_timeout_minutes = models.PositiveIntegerField(
        default=480,
        help_text="Minutes of inactivity before a shop portal session is signed out.",
    )
    enable_client_data = models.BooleanField(
        default=True,
        help_text="When on, cart can collect client name and phone. When off, client fields are hidden.",
    )
    require_client_phone = models.BooleanField(
        default=False,
        help_text="When on (and client data is collected), client phone is required before checkout.",
    )
    require_client_name = models.BooleanField(
        default=False,
        help_text="When on (and client data is collected), client full name is required before checkout.",
    )
    enable_cart_confirm_receipt = models.BooleanField(
        default=True,
        help_text="When on, the cart shows the \"Confirm receipt now\" option. When off, it is hidden.",
    )
    enable_cart_delivery = models.BooleanField(
        default=True,
        help_text="When on, the cart shows the \"Delivery\" option. When off, it is hidden.",
    )
    enable_cart_payment_options = models.BooleanField(
        default=True,
        help_text="When on, the cart shows the payment method options. When off, it is hidden and cash is used by default.",
    )
    enable_tax = models.BooleanField(default=False)
    tax_percent = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    delivery_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Flat delivery fee added to the sale total. 0 = free delivery.",
    )
    enable_sidebar_open_close = models.BooleanField(
        default=True, help_text='Show "Open / Close shop" in the shop floor menu.'
    )
    enable_sidebar_trade = models.BooleanField(
        default=True, help_text='Show "Trade" in the shop floor menu.'
    )
    enable_sidebar_buy_stock = models.BooleanField(
        default=True, help_text='Show "Buy stock items" in the shop floor menu.'
    )
    enable_sidebar_stock_transfers = models.BooleanField(
        default=True, help_text='Show "Stock transfers" in the shop floor menu.'
    )
    enable_sidebar_stock_count = models.BooleanField(
        default=True, help_text='Show "Stock count" in the shop floor menu.'
    )
    enable_sidebar_shelf_stock = models.BooleanField(
        default=True, help_text='Show "Shelf stock" in the shop floor menu.'
    )
    enable_sidebar_expense = models.BooleanField(
        default=True, help_text='Show "Register expense" in the shop floor menu.'
    )
    enable_sidebar_printer = models.BooleanField(
        default=True, help_text='Show "Connect to printer" in the shop floor menu.'
    )
    enable_sidebar_receipts = models.BooleanField(
        default=True, help_text='Show "Receipts" in the shop floor menu.'
    )
    enable_sidebar_website = models.BooleanField(
        default=True, help_text='Show "Shop website" in the shop floor menu.'
    )
    compulsory_print_on_sale = models.BooleanField(default=False)
    enable_print_bluetooth = models.BooleanField(default=True)
    enable_print_usb = models.BooleanField(default=True)
    enable_print_wifi = models.BooleanField(default=True)
    print_customer_receipt = models.BooleanField(
        default=True,
        help_text="Print a customer copy on sale and credit sale checkout.",
    )
    print_staff_receipt = models.BooleanField(
        default=False,
        help_text="Print a staff copy on sale and credit sale checkout.",
    )
    print_cashier_receipt = models.BooleanField(
        default=False,
        help_text="Print a cashier copy on sale and credit sale checkout.",
    )
    enable_receipt_payment_methods = models.BooleanField(
        default=True,
        help_text="Show activated payment methods and M-Pesa collection details on receipts.",
    )
    show_client_phone_on_receipt = models.BooleanField(
        default=True,
        help_text="When on, the full customer phone is printed. When off, only the first 8 digits are printed.",
    )
    receipt_paper_width = models.CharField(
        max_length=8,
        choices=(
            ("80", "80 mm"),
            ("58", "58 mm"),
        ),
        default="80",
    )
    receipt_format_sale = models.CharField(max_length=8, default="S")
    receipt_format_credit = models.CharField(max_length=8, default="C")
    receipt_format_quotation = models.CharField(max_length=8, default="Q")
    receipt_format_trade_out = models.CharField(max_length=8, default="T")
    receipt_format_trade_in = models.CharField(max_length=8, default="TI")
    receipt_format_gift = models.CharField(max_length=8, default="GF")
    mpesa_collection_type = models.CharField(
        max_length=16,
        choices=(
            ("paybill", "Paybill"),
            ("buy_goods", "Buy Goods"),
            ("send_money", "Send Money"),
            ("pochi", "Pochi la Biashara"),
        ),
        blank=True,
        default="",
    )
    mpesa_business_number = models.CharField(max_length=20, blank=True, default="")
    mpesa_account_number = models.CharField(max_length=40, blank=True, default="")
    mpesa_till_number = models.CharField(max_length=20, blank=True, default="")
    mpesa_phone_number = models.CharField(max_length=40, blank=True, default="")
    receipt_font_size = models.CharField(
        max_length=16,
        choices=(
            ("small", "Small"),
            ("medium", "Medium"),
            ("large", "Large"),
            ("xlarge", "Extra large"),
        ),
        default="medium",
    )
    receipt_font_weight = models.CharField(
        max_length=16,
        choices=(
            ("regular", "Regular"),
            ("medium", "Medium"),
            ("bold", "Bold"),
            ("extrabold", "Extra bold"),
        ),
        default="regular",
    )
    enable_receipt_qr = models.BooleanField(default=False)
    receipt_qr_content = models.CharField(
        max_length=32,
        choices=(
            ("website", "Company website"),
            ("receipt_details", "Receipt details"),
        ),
        default="website",
    )
    receipt_qr_website = models.CharField(max_length=255, blank=True, default="")
    show_return_notice_on_receipt = models.BooleanField(
        default=True,
        help_text="When on, sale and credit receipts print the return-policy line.",
    )
    return_notice_text = models.CharField(
        max_length=200,
        blank=True,
        default="Goods once bought cannot be returned",
        help_text="Return-policy line printed on sale and credit receipts when enabled.",
    )
    require_mpesa_reference_on_confirm = models.BooleanField(
        default=False,
        help_text=(
            "When on, confirming a sale requires a reference number for "
            "M-Pesa/Card payments (cash has no reference). "
            "When off, the reference is optional."
        ),
    )
    enable_independent_receipt_confirmation = models.BooleanField(
        default=False,
        help_text=(
            "When on, the confirm-receipts page tracks each role's "
            "confirmation separately (ShopReceiptRoleConfirmation) so roles "
            "can be cross-checked — the receipt status only flips when a "
            "profile holding analytics/finalize-receipts confirms. "
            "When off, the first confirmation marks the receipt confirmed "
            "for everyone."
        ),
    )
    enable_direct_receipt_confirm = models.BooleanField(
        default=False,
        help_text=(
            "When on, clicking a confirmable receipt on confirm-receipts "
            "confirms it straight away — no review popup and no staff "
            "6-digit ID (the confirm runs as the viewing profile). "
            "Receipts that still need details (credits, compulsory "
            "reference/payment time, a receipt-type change) open the popup "
            "for those fields only. When off, the review popup opens first "
            "and a staff ID authorises every confirm."
        ),
    )
    show_maintainer_on_receipt = models.BooleanField(
        default=False,
        help_text="When on, receipts print a 'System maintained by' line with the maintainer phone.",
    )
    maintainer_phone = models.CharField(max_length=40, blank=True, default="")
    enable_analytics_time_filter = models.BooleanField(
        default=False,
        help_text=(
            "When on, analytics date filters also offer from/to time fields. "
            "Left blank they cover the full 24 hours; set times narrow the "
            "day/period window."
        ),
    )
    cashier_default_prefs = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Company-wide defaults for the per-cashier picks on Cashier "
            "settings (dashboard sidebar links, Sell popup options, day "
            "report status and sections). A cashier's own sidebar_prefs "
            "entry still wins where they have set one."
        ),
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Company POS settings"
        verbose_name_plural = "Company POS settings"

    def __str__(self):
        return "Company POS settings"

    def enabled_kinds(self):
        kinds = []
        if self.enable_sale:
            kinds.append(ShopReceiptKind.SALE)
        if self.enable_credit:
            kinds.append(ShopReceiptKind.CREDIT)
        if self.enable_quotation:
            kinds.append(ShopReceiptKind.QUOTATION)
        if getattr(self, "enable_trade_out", True):
            kinds.append(ShopReceiptKind.TRADE_OUT)
        if getattr(self, "enable_trade_in", True):
            kinds.append(ShopReceiptKind.TRADE_IN)
        if getattr(self, "enable_gift", True):
            kinds.append(ShopReceiptKind.GIFT)
        return kinds

    def enabled_payment_methods(self):
        return [
            method
            for method, toggle in PAYMENT_METHOD_TOGGLES.items()
            if getattr(self, toggle, False)
        ]

    def kind_enabled(self, kind: str) -> bool:
        return kind in self.enabled_kinds()

    def payment_method_enabled(self, method: str) -> bool:
        return method in self.enabled_payment_methods()

    def cash_sale_checkout_enabled(self) -> bool:
        return bool(self.enabled_payment_methods())

    def enabled_print_channels(self):
        channels = []
        if self.enable_print_bluetooth:
            channels.append("bluetooth")
        if self.enable_print_usb:
            channels.append("usb")
        if self.enable_print_wifi:
            channels.append("wifi")
        return channels

    def print_channel_enabled(self, channel: str) -> bool:
        return channel in self.enabled_print_channels()

    def effective_tax_percent(self):
        from decimal import Decimal

        if not self.enable_tax:
            return Decimal("0.00")
        rate = Decimal(self.tax_percent or 0)
        if rate < 0:
            return Decimal("0.00")
        if rate > Decimal("100.00"):
            return Decimal("100.00")
        return rate.quantize(Decimal("0.01"))

    def tax_breakdown(self, subtotal):
        from decimal import Decimal

        base = Decimal(subtotal or 0).quantize(Decimal("0.01"))
        rate = self.effective_tax_percent()
        tax_amount = (base * rate / Decimal("100")).quantize(Decimal("0.01"))
        return {
            "subtotal": base,
            "tax_percent": rate,
            "tax_amount": tax_amount,
            "total": (base + tax_amount).quantize(Decimal("0.01")),
        }

    def mpesa_payment_details(self) -> dict:
        """Structured M-Pesa collection details for receipts and settings."""
        kind = (self.mpesa_collection_type or "").strip().lower()
        empty = {
            "type": "",
            "label": "",
            "business_number": "",
            "account_number": "",
            "till_number": "",
            "phone_number": "",
            "lines": [],
        }
        if kind == "paybill":
            business = (self.mpesa_business_number or "").strip()
            account = (self.mpesa_account_number or "").strip()
            if len(business) < 5:
                return empty
            lines = [f"Business No: {business}"]
            if account:
                lines.append(f"Account No: {account}")
            return {
                "type": "paybill",
                "label": "Paybill",
                "business_number": business,
                "account_number": account,
                "till_number": "",
                "phone_number": "",
                "lines": lines,
            }
        if kind == "buy_goods":
            till = (self.mpesa_till_number or "").strip()
            if len(till) < 5:
                return empty
            return {
                "type": "buy_goods",
                "label": "Buy Goods",
                "business_number": "",
                "account_number": "",
                "till_number": till,
                "phone_number": "",
                "lines": [f"Till No: {till}"],
            }
        if kind == "send_money":
            phone = (self.mpesa_phone_number or "").strip()
            if len(re.sub(r"\D", "", phone)) < 9:
                return empty
            return {
                "type": "send_money",
                "label": "Send Money",
                "business_number": "",
                "account_number": "",
                "till_number": "",
                "phone_number": phone,
                "lines": [f"Phone: {phone}"],
            }
        if kind == "pochi":
            phone = (self.mpesa_phone_number or "").strip()
            if len(re.sub(r"\D", "", phone)) < 9:
                return empty
            return {
                "type": "pochi",
                "label": "Pochi la Biashara",
                "business_number": "",
                "account_number": "",
                "till_number": "",
                "phone_number": phone,
                "lines": [f"Phone: {phone}"],
            }
        return empty


class ShopPosSettings(models.Model):
    """Per-shop POS and receipt overrides. When override flags are off, company defaults apply."""

    shop = models.OneToOneField(
        Shop,
        on_delete=models.CASCADE,
        related_name="pos_settings",
    )
    override_pos = models.BooleanField(
        default=False,
        help_text="When on, shop POS values replace company POS defaults.",
    )
    override_receipt = models.BooleanField(
        default=False,
        help_text="When on, shop receipt values replace company receipt defaults.",
    )
    override_messages = models.BooleanField(
        default=False,
        help_text="When on, shop message drafts replace company message drafts.",
    )
    custom_pos_fields = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "POS field names this shop has customised. Fields not listed here "
            "keep following the company value."
        ),
    )
    custom_receipt_fields = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Receipt field names this shop has customised. Fields not listed "
            "here keep following the company value."
        ),
    )
    enable_sale = models.BooleanField(default=True)
    enable_credit = models.BooleanField(default=True)
    enable_quotation = models.BooleanField(default=True)
    enable_trade_out = models.BooleanField(default=True)
    enable_trade_in = models.BooleanField(default=True)
    enable_gift = models.BooleanField(default=True)
    enable_cash = models.BooleanField(default=True)
    enable_mpesa = models.BooleanField(default=True)
    enable_card = models.BooleanField(default=False)
    enable_till = models.BooleanField(default=False)
    enable_cash_mpesa = models.BooleanField(default=True)
    enable_cash_card = models.BooleanField(default=False)
    enable_cash_till = models.BooleanField(default=False)
    enable_mpesa_card = models.BooleanField(default=False)
    enable_mpesa_till = models.BooleanField(default=False)
    enable_card_till = models.BooleanField(default=False)
    enable_cash_mpesa_card = models.BooleanField(default=False)
    enable_cash_mpesa_till = models.BooleanField(default=False)
    enable_cash_card_till = models.BooleanField(default=False)
    enable_mpesa_card_till = models.BooleanField(default=False)
    enable_cash_mpesa_card_till = models.BooleanField(default=False)
    enable_discount = models.BooleanField(default=True)
    enable_stock_tracking = models.BooleanField(
        default=True,
        help_text="When on, checkout requires enough shop stock. When off, sales can proceed without stock.",
    )
    enable_shelf_mode = models.BooleanField(
        default=False,
        help_text="When on, the shop tracks a separate shelf stock list registered by hand. Shelf items are not sold at the POS.",
    )
    enable_open_close = models.BooleanField(
        default=True,
        help_text="When on, staff must open the shop day before selling and are redirected to open/close. When off, open/close is optional.",
    )
    enable_client_data = models.BooleanField(
        default=True,
        help_text="When on, cart can collect client name and phone. When off, client fields are hidden.",
    )
    require_client_phone = models.BooleanField(
        default=False,
        help_text="When on (and client data is collected), client phone is required before checkout.",
    )
    require_client_name = models.BooleanField(
        default=False,
        help_text="When on (and client data is collected), client full name is required before checkout.",
    )
    enable_cart_confirm_receipt = models.BooleanField(
        default=True,
        help_text="When on, the cart shows the \"Confirm receipt now\" option. When off, it is hidden.",
    )
    enable_cart_delivery = models.BooleanField(
        default=True,
        help_text="When on, the cart shows the \"Delivery\" option. When off, it is hidden.",
    )
    enable_cart_payment_options = models.BooleanField(
        default=True,
        help_text="When on, the cart shows the payment method options. When off, it is hidden and cash is used by default.",
    )
    enable_tax = models.BooleanField(default=False)
    tax_percent = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    delivery_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Flat delivery fee added to the sale total. 0 = free delivery.",
    )
    enable_sidebar_open_close = models.BooleanField(
        default=True, help_text='Show "Open / Close shop" in the shop floor menu.'
    )
    enable_sidebar_trade = models.BooleanField(
        default=True, help_text='Show "Trade" in the shop floor menu.'
    )
    enable_sidebar_buy_stock = models.BooleanField(
        default=True, help_text='Show "Buy stock items" in the shop floor menu.'
    )
    enable_sidebar_stock_transfers = models.BooleanField(
        default=True, help_text='Show "Stock transfers" in the shop floor menu.'
    )
    enable_sidebar_stock_count = models.BooleanField(
        default=True, help_text='Show "Stock count" in the shop floor menu.'
    )
    enable_sidebar_shelf_stock = models.BooleanField(
        default=True, help_text='Show "Shelf stock" in the shop floor menu.'
    )
    enable_sidebar_expense = models.BooleanField(
        default=True, help_text='Show "Register expense" in the shop floor menu.'
    )
    enable_sidebar_printer = models.BooleanField(
        default=True, help_text='Show "Connect to printer" in the shop floor menu.'
    )
    enable_sidebar_receipts = models.BooleanField(
        default=True, help_text='Show "Receipts" in the shop floor menu.'
    )
    enable_sidebar_website = models.BooleanField(
        default=True, help_text='Show "Shop website" in the shop floor menu.'
    )
    compulsory_print_on_sale = models.BooleanField(default=False)
    enable_print_bluetooth = models.BooleanField(default=True)
    enable_print_usb = models.BooleanField(default=True)
    enable_print_wifi = models.BooleanField(default=True)
    print_customer_receipt = models.BooleanField(
        default=True,
        help_text="Print a customer copy on sale and credit sale checkout.",
    )
    print_staff_receipt = models.BooleanField(
        default=False,
        help_text="Print a staff copy on sale and credit sale checkout.",
    )
    print_cashier_receipt = models.BooleanField(
        default=False,
        help_text="Print a cashier copy on sale and credit sale checkout.",
    )
    enable_receipt_payment_methods = models.BooleanField(
        default=True,
        help_text="Show activated payment methods and M-Pesa collection details on receipts.",
    )
    show_client_phone_on_receipt = models.BooleanField(
        default=True,
        help_text="When on, the full customer phone is printed. When off, only the first 8 digits are printed.",
    )
    receipt_paper_width = models.CharField(
        max_length=8,
        choices=(
            ("80", "80 mm"),
            ("58", "58 mm"),
        ),
        default="80",
    )
    receipt_format_sale = models.CharField(max_length=8, default="S")
    receipt_format_credit = models.CharField(max_length=8, default="C")
    receipt_format_quotation = models.CharField(max_length=8, default="Q")
    receipt_format_trade_out = models.CharField(max_length=8, default="T")
    receipt_format_trade_in = models.CharField(max_length=8, default="TI")
    receipt_format_gift = models.CharField(max_length=8, default="GF")
    mpesa_collection_type = models.CharField(
        max_length=16,
        choices=(
            ("paybill", "Paybill"),
            ("buy_goods", "Buy Goods"),
            ("send_money", "Send Money"),
            ("pochi", "Pochi la Biashara"),
        ),
        blank=True,
        default="",
    )
    mpesa_business_number = models.CharField(max_length=20, blank=True, default="")
    mpesa_account_number = models.CharField(max_length=40, blank=True, default="")
    mpesa_till_number = models.CharField(max_length=20, blank=True, default="")
    mpesa_phone_number = models.CharField(max_length=40, blank=True, default="")
    receipt_font_size = models.CharField(
        max_length=16,
        choices=(
            ("small", "Small"),
            ("medium", "Medium"),
            ("large", "Large"),
            ("xlarge", "Extra large"),
        ),
        default="medium",
    )
    receipt_font_weight = models.CharField(
        max_length=16,
        choices=(
            ("regular", "Regular"),
            ("medium", "Medium"),
            ("bold", "Bold"),
            ("extrabold", "Extra bold"),
        ),
        default="regular",
    )
    enable_receipt_qr = models.BooleanField(default=False)
    receipt_qr_content = models.CharField(
        max_length=32,
        choices=(
            ("website", "Company website"),
            ("receipt_details", "Receipt details"),
        ),
        default="website",
    )
    receipt_qr_website = models.CharField(max_length=255, blank=True, default="")
    show_return_notice_on_receipt = models.BooleanField(
        default=True,
        help_text="When on, sale and credit receipts print the return-policy line.",
    )
    return_notice_text = models.CharField(
        max_length=200,
        blank=True,
        default="Goods once bought cannot be returned",
        help_text="Return-policy line printed on sale and credit receipts when enabled.",
    )
    require_mpesa_reference_on_confirm = models.BooleanField(
        default=False,
        help_text=(
            "When on, confirming a sale requires a reference number for "
            "M-Pesa/Card payments (cash has no reference). "
            "When off, the reference is optional."
        ),
    )
    show_maintainer_on_receipt = models.BooleanField(
        default=False,
        help_text="When on, receipts print a 'System maintained by' line with the maintainer phone.",
    )
    maintainer_phone = models.CharField(max_length=40, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Shop POS settings"
        verbose_name_plural = "Shop POS settings"

    def __str__(self):
        return f"POS settings — {self.shop.name}"


class StockNumberVisibility(models.TextChoices):
    SHOW = "show", "Show stock numbers"
    ALL = "all", "Hide all"
    CATEGORY = "category", "Hide selected categories"
    ITEMS = "items", "Hide selected items"


class CompanyStockSettings(models.Model):

    """Company-wide compulsory fields for stock in/out/request (singleton row)."""

    # Stock in
    require_buying_price_on_in = models.BooleanField(default=True)
    require_supplier_on_in = models.BooleanField(default=True)
    require_payment_status_on_in = models.BooleanField(default=True)

    # Stock out
    require_reason_on_out = models.BooleanField(default=True)
    require_refund_on_out = models.BooleanField(default=True)

    # Stock request
    require_note_on_request = models.BooleanField(default=False)

    # Shelf stock in
    shelf_require_buying_price_on_in = models.BooleanField(default=True)
    shelf_require_supplier_on_in = models.BooleanField(default=True)
    shelf_require_payment_status_on_in = models.BooleanField(default=True)

    # Shelf stock out
    shelf_require_reason_on_out = models.BooleanField(default=True)
    shelf_require_refund_on_out = models.BooleanField(default=True)

    # Shelf stock request
    shelf_require_note_on_request = models.BooleanField(default=False)

    # Legacy unused column (was phone last-4; last-4 applies to sell serials only).
    enable_supplier_last4_search = models.BooleanField(default=False)

    # Hide the on-hand number only. Movements, sales, and transfers still use the real quantity.
    hide_stock_mode = models.CharField(
        max_length=16,
        choices=StockNumberVisibility.choices,
        default=StockNumberVisibility.SHOW,
    )
    hide_stock_categories = models.JSONField(default=list, blank=True)
    hide_stock_item_ids = models.JSONField(default=list, blank=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Company stock settings"
        verbose_name_plural = "Company stock settings"

    def __str__(self):
        return "Company stock settings"

    def as_requirements_dict(self) -> dict:
        return {
            "in": {
                "buying_price": bool(self.require_buying_price_on_in),
                "supplier": bool(self.require_supplier_on_in),
                "payment_status": bool(self.require_payment_status_on_in),
            },
            "out": {
                "reason": bool(self.require_reason_on_out),
                "refund": bool(self.require_refund_on_out),
            },
            "request": {
                "note": bool(self.require_note_on_request),
            },
        }

    def as_shelf_requirements_dict(self) -> dict:
        return {
            "in": {
                "buying_price": bool(self.shelf_require_buying_price_on_in),
                "supplier": bool(self.shelf_require_supplier_on_in),
                "payment_status": bool(self.shelf_require_payment_status_on_in),
            },
            "out": {
                "reason": bool(self.shelf_require_reason_on_out),
                "refund": bool(self.shelf_require_refund_on_out),
            },
            "request": {
                "note": bool(self.shelf_require_note_on_request),
            },
        }


WORKING_DAY_FIELDS = (
    ("work_monday", "Monday", "Mon"),
    ("work_tuesday", "Tuesday", "Tue"),
    ("work_wednesday", "Wednesday", "Wed"),
    ("work_thursday", "Thursday", "Thu"),
    ("work_friday", "Friday", "Fri"),
    ("work_saturday", "Saturday", "Sat"),
    ("work_sunday", "Sunday", "Sun"),
)


class CompanyWorkingHoursSettings(models.Model):
    """Company-wide working days and hours (singleton row)."""

    enabled = models.BooleanField(
        default=False,
        help_text="Prompt shop staff to open/close the till during working hours.",
    )
    work_monday = models.BooleanField(default=True)
    work_tuesday = models.BooleanField(default=True)
    work_wednesday = models.BooleanField(default=True)
    work_thursday = models.BooleanField(default=True)
    work_friday = models.BooleanField(default=True)
    work_saturday = models.BooleanField(default=False)
    work_sunday = models.BooleanField(default=False)
    start_time = models.TimeField(default="08:00")
    end_time = models.TimeField(default="17:00")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Company working hours"
        verbose_name_plural = "Company working hours"

    def __str__(self):
        return "Company working hours"

    def working_day_labels(self) -> list[str]:
        return [
            short
            for field, _label, short in WORKING_DAY_FIELDS
            if getattr(self, field, False)
        ]


class ShopWorkingHoursSettings(models.Model):
    """Per-shop opening and closing times for working-hours prompts."""

    shop = models.OneToOneField(
        Shop,
        on_delete=models.CASCADE,
        related_name="working_hours_settings",
    )
    start_time = models.TimeField(default="08:00")
    end_time = models.TimeField(default="17:00")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Shop working hours"
        verbose_name_plural = "Shop working hours"

    def __str__(self):
        return f"{self.shop.name} ({self.start_time:%H:%M}–{self.end_time:%H:%M})"


class DarajaEnvironment(models.TextChoices):
    SANDBOX = "sandbox", "Sandbox"
    PRODUCTION = "production", "Production"


class StkProvider(models.TextChoices):
    DARAJA = "daraja", "Safaricom Daraja (your credentials)"
    NEXUS = "nexus", "Nexus collections API"


class DarajaDeployProfile(models.TextChoices):
    LOCAL = "local", "Local development"
    HOSTED = "hosted", "Hosted production"


class CompanyDarajaSettings(models.Model):
    """Safaricom Daraja / Lipa Na M-Pesa STK Push credentials (per deploy profile)."""

    deploy_profile = models.CharField(
        max_length=16,
        choices=DarajaDeployProfile.choices,
        unique=True,
        default=DarajaDeployProfile.LOCAL,
    )
    stk_provider = models.CharField(
        max_length=32,
        choices=StkProvider.choices,
        default=StkProvider.DARAJA,
    )
    nexus_api_key = models.CharField(max_length=255, blank=True, default="")
    nexus_collection_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="C2B BillRefNumber / collection id from Nexus (informational).",
    )
    nexus_key_verified = models.BooleanField(default=False)
    nexus_key_checked_at = models.DateTimeField(null=True, blank=True)
    enable_stk_push = models.BooleanField(default=False)
    environment = models.CharField(
        max_length=16,
        choices=DarajaEnvironment.choices,
        default=DarajaEnvironment.SANDBOX,
    )
    consumer_key = models.CharField(max_length=255, blank=True, default="")
    consumer_secret = models.CharField(max_length=255, blank=True, default="")
    passkey = models.CharField(max_length=255, blank=True, default="")
    shortcode = models.CharField(max_length=20, blank=True, default="")
    callback_base_url = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Public HTTPS base URL for STK callbacks (e.g. https://xxxx.ngrok-free.app).",
    )
    callback_secret = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="Secret token embedded in the Safaricom STK callback URL.",
    )
    credentials_valid = models.BooleanField(default=False)
    credentials_checked_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=255, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Company Daraja settings"
        verbose_name_plural = "Company Daraja settings"

    def __str__(self):
        return f"Company Daraja settings ({self.get_deploy_profile_display()})"

    def nexus_stk_allowed(self) -> bool:
        """Nexus collections STK is production-only; Sandbox uses Safaricom Daraja test apps."""
        return (self.environment or DarajaEnvironment.SANDBOX) == DarajaEnvironment.PRODUCTION

    def uses_nexus_stk(self) -> bool:
        if not self.nexus_stk_allowed():
            return False
        provider = (self.stk_provider or StkProvider.DARAJA).strip()
        return provider in (StkProvider.NEXUS, "nexus_rushtech")

    def has_nexus_credentials(self) -> bool:
        return bool((self.nexus_api_key or "").strip())

    def has_credentials(self) -> bool:
        if self.uses_nexus_stk():
            return self.has_nexus_credentials()
        return bool(
            (self.consumer_key or "").strip()
            and (self.consumer_secret or "").strip()
            and (self.passkey or "").strip()
            and (self.shortcode or "").strip()
        )

    def has_callback_base_url(self) -> bool:
        return bool((self.callback_base_url or "").strip())

    def has_usable_callback_base(self) -> bool:
        """True when a Safaricom-reachable (public HTTPS) callback base is available."""
        from shops.daraja_stk import is_safaricom_callback_base, resolve_callback_base_url

        if is_safaricom_callback_base(self.callback_base_url or ""):
            return True
        resolved = resolve_callback_base_url(request=None, persist=False)
        return is_safaricom_callback_base(resolved)

    def stk_credentials_ready(self) -> bool:
        """Daraja/Nexus verified; does not require STK Push to be enabled on POS."""
        if self.uses_nexus_stk():
            return bool(self.nexus_key_verified and self.has_nexus_credentials())
        return bool(
            self.credentials_valid
            and self.has_credentials()
            and self.has_usable_callback_base()
        )

    def is_ready_for_stk(self) -> bool:
        if not self.enable_stk_push:
            return False
        return self.stk_credentials_ready()

    def stk_not_ready_reason(self) -> str:
        """Short reason shown when STK cannot run (empty when ready)."""
        if self.is_ready_for_stk():
            return ""
        if self.uses_nexus_stk():
            if not self.has_nexus_credentials() or not self.nexus_key_verified:
                return "Open Settings → Daraja and verify your Nexus API key"
            if not self.enable_stk_push:
                return "Enable STK Push in Settings → POS"
            return "STK not ready"
        if not self.has_credentials() or not self.credentials_valid:
            return "Open Settings → Daraja and verify credentials"
        if not self.has_usable_callback_base():
            from shops.daraja_stk import stk_callback_blocked_message

            return stk_callback_blocked_message()
        if not self.enable_stk_push:
            return "Enable STK Push in Settings → POS"
        return "STK not ready"

    def stk_blocker_message(self) -> str:
        """Full explanation when STK cannot prompt the customer."""
        if self.is_ready_for_stk():
            return ""
        issues: list[str] = []
        if self.uses_nexus_stk():
            if not self.has_nexus_credentials():
                issues.append("Nexus collection API key is not saved.")
            elif not self.nexus_key_verified:
                issues.append("Nexus collection API key is not verified.")
        else:
            if not self.has_credentials():
                issues.append("Daraja credentials are not saved.")
            elif not self.credentials_valid:
                issues.append("Daraja credentials are not verified.")
            if not self.has_usable_callback_base():
                from shops.daraja_stk import stk_callback_blocked_message

                issues.append(stk_callback_blocked_message())
        creds_ok = False
        if self.uses_nexus_stk():
            creds_ok = self.nexus_key_verified and self.has_nexus_credentials()
        else:
            creds_ok = (
                self.credentials_valid
                and self.has_credentials()
                and self.has_usable_callback_base()
            )
        if creds_ok and not self.enable_stk_push:
            issues.append("STK Push is turned off in Settings → POS.")
        if not issues:
            issues.append("STK Push is not configured.")
        message = " ".join(issues)
        last = (self.last_error or "").strip()
        if last:
            message = f"{message} Last error: {last}"
        return message


class DeveloperPaymentCadence(models.TextChoices):
    MONTHLY = "monthly", "Monthly"
    QUARTERLY = "quarterly", "Quarterly"
    SEMI_ANNUALLY = "semi_annually", "Semi-annually"
    ANNUALLY = "annually", "Annually"


class DeveloperPaymentPopupLocation(models.TextChoices):
    SHOP = "shop", "Shop page"
    EMPLOYEE = "employee", "Employee page"
    BOTH = "both", "Both"


class CompanyDeveloperPaymentSettings(models.Model):
    """Developer / platform subscription prompts (singleton)."""

    prompts_enabled = models.BooleanField(default=False)
    system_subscription_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=0
    )
    whatsapp_subscription_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=0
    )
    hosting_subscription_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=0
    )
    prompt_cadence = models.CharField(
        max_length=20,
        choices=DeveloperPaymentCadence.choices,
        default=DeveloperPaymentCadence.MONTHLY,
    )
    popup_location = models.CharField(
        max_length=16,
        choices=DeveloperPaymentPopupLocation.choices,
        default=DeveloperPaymentPopupLocation.BOTH,
    )
    allow_dismiss = models.BooleanField(
        default=True,
        help_text="When off, the dismiss control is hidden and payment is compulsory.",
    )
    last_paid_at = models.DateTimeField(null=True, blank=True)
    last_mpesa_receipt = models.CharField(max_length=40, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Company developer payment settings"
        verbose_name_plural = "Company developer payment settings"

    def __str__(self):
        return "Company developer payment settings"

    def total_amount(self):
        from decimal import Decimal

        return (
            (self.system_subscription_amount or Decimal("0"))
            + (self.whatsapp_subscription_amount or Decimal("0"))
            + (self.hosting_subscription_amount or Decimal("0"))
        )


class SmsProvider(models.TextChoices):
    AFRICAS_TALKING = "africas_talking", "Africa's Talking"
    TWILIO = "twilio", "Twilio"
    BLESSED_TEXTS = "blessed_texts", "BlessedTexts"
    CUSTOM = "custom", "Custom HTTP"


class CompanyCommunicationsSettings(models.Model):
    """Company-wide messaging channels, automations, and bulk send (singleton)."""

    # Channels
    enable_whatsapp = models.BooleanField(default=False)
    enable_message = models.BooleanField(default=False)
    enable_sms = models.BooleanField(default=False)

    # Capabilities
    enable_automations = models.BooleanField(default=False)
    enable_bulk_send = models.BooleanField(default=False)

    # Automation triggers (used when enable_automations is on)
    auto_sale_receipt = models.BooleanField(default=False)
    auto_quotation = models.BooleanField(default=False)
    auto_payment_reminder = models.BooleanField(default=False)
    auto_credit_due = models.BooleanField(default=False)
    auto_delivery_on_way = models.BooleanField(default=True)
    auto_delivery_complete = models.BooleanField(default=True)
    auto_shop_website = models.BooleanField(default=False)
    auto_stock_supplier = models.BooleanField(default=False)
    auto_expense_supplier = models.BooleanField(default=False)
    auto_item_catalogue = models.BooleanField(default=False)
    automation_audience_type = models.CharField(max_length=20, blank=True, default="sale")
    automation_last_purchase_days = models.CharField(max_length=8, blank=True, default="")
    automation_shop_id = models.PositiveIntegerField(null=True, blank=True)

    # Twilio (SMS + optional WhatsApp)
    twilio_account_sid = models.CharField(max_length=64, blank=True, default="")
    twilio_auth_token = models.CharField(max_length=128, blank=True, default="")
    twilio_from_number = models.CharField(max_length=32, blank=True, default="")
    twilio_whatsapp_from = models.CharField(max_length=40, blank=True, default="")
    twilio_whatsapp_join_code = models.CharField(max_length=80, blank=True, default="")
    twilio_whatsapp_lids = models.JSONField(default=dict, blank=True)

    # SMS / text
    sms_provider = models.CharField(
        max_length=32,
        choices=SmsProvider.choices,
        default=SmsProvider.AFRICAS_TALKING,
    )
    sms_api_key = models.CharField(max_length=255, blank=True, default="")
    sms_api_secret = models.CharField(max_length=255, blank=True, default="")
    sms_sender_id = models.CharField(max_length=32, blank=True, default="")
    sms_api_base_url = models.CharField(max_length=255, blank=True, default="")

    # In-app / message channel
    message_from_name = models.CharField(max_length=120, blank=True, default="")
    message_reply_to = models.EmailField(blank=True, default="")

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Company Twilio settings"
        verbose_name_plural = "Company Twilio settings"

    def __str__(self):
        return "Company Twilio settings"

    def has_twilio_credentials(self) -> bool:
        return bool(
            (self.twilio_account_sid or "").strip()
            and (self.twilio_auth_token or "").strip()
            and (
                (self.twilio_from_number or "").strip()
                or (self.twilio_whatsapp_from or "").strip()
            )
        )

    def has_whatsapp_credentials(self) -> bool:
        return self.has_twilio_credentials()

    def has_sms_credentials(self) -> bool:
        return bool(
            (self.sms_api_key or "").strip()
            and (self.sms_sender_id or "").strip()
        )


class MpesaStkPurpose(models.TextChoices):
    SALE = "sale", "Sale checkout"
    CREDIT = "credit", "Credit account pay"
    DEVELOPER = "developer", "Developer subscription"


class MpesaStkStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    SUCCESS = "success", "Success"
    FAILED = "failed", "Failed"
    CANCELLED = "cancelled", "Cancelled"
    EXPIRED = "expired", "Expired"


def _new_stk_public_id() -> str:
    return str(uuid.uuid4())


class MpesaStkPayment(models.Model):
    """Tracks a Daraja STK Push request through callback confirmation."""

    stk_provider = models.CharField(
        max_length=32,
        choices=StkProvider.choices,
        blank=True,
        default="",
    )
    public_id = models.CharField(
        max_length=36,
        unique=True,
        editable=False,
        db_index=True,
        default=_new_stk_public_id,
    )
    purpose = models.CharField(
        max_length=16,
        choices=MpesaStkPurpose.choices,
        db_index=True,
    )
    status = models.CharField(
        max_length=16,
        choices=MpesaStkStatus.choices,
        default=MpesaStkStatus.PENDING,
        db_index=True,
    )
    shop = models.ForeignKey(
        Shop,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mpesa_stk_payments",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    phone = models.CharField(max_length=20, db_index=True)
    account_reference = models.CharField(max_length=40, blank=True, default="")
    description = models.CharField(max_length=80, blank=True, default="")
    merchant_request_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    checkout_request_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    stk_business_shortcode = models.CharField(
        max_length=20,
        blank=True,
        default="",
        help_text="BusinessShortCode used when this STK was initiated (for status queries).",
    )
    mpesa_receipt_number = models.CharField(max_length=40, blank=True, default="", db_index=True)
    result_code = models.CharField(max_length=16, blank=True, default="")
    result_desc = models.CharField(max_length=255, blank=True, default="")
    account_kind = models.CharField(max_length=16, blank=True, default="")
    account_id = models.PositiveIntegerField(null=True, blank=True)
    applied = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mpesa_stk_payments",
    )
    receipt = models.ForeignKey(
        "ShopReceipt",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stk_payments",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_status_query_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"STK {self.public_id} ({self.status})"


class ExpensePaymentStatus(models.TextChoices):
    UNPAID = "unpaid", "Unpaid"
    PAID = "paid", "Paid"
    PARTIAL = "partial", "Partial"


class ExpenseCategory(models.TextChoices):
    RENT = "rent", "Rent"
    UTILITIES = "utilities", "Utilities"
    TRANSPORT = "transport", "Transport"
    SALARIES = "salaries", "Salaries"
    PACKAGING = "packaging", "Packaging"
    MAINTENANCE = "maintenance", "Maintenance"
    MARKETING = "marketing", "Marketing"
    OFFICE = "office", "Office supplies"
    SECURITY = "security", "Security"
    FOOD = "food", "Food & refreshments"
    OWNER_DRAWINGS = "owner_drawings", "Owner drawings"
    MISC = "misc", "Miscellaneous"


class ExpenseSupplier(models.Model):
    """Outside vendor used when registering shop expenses (separate from stock suppliers)."""

    name = models.CharField(max_length=160, db_index=True)
    phone_country_code = models.CharField(max_length=8, db_index=True)
    phone_country_iso = models.CharField(max_length=2, blank=True, default="KE")
    phone_number = models.CharField(max_length=20, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "phone_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["phone_country_code", "phone_number"],
                name="uniq_expense_supplier_phone",
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.phone_country_code} {self.phone_number})"


class Expense(models.Model):
    shop = models.ForeignKey(
        Shop,
        on_delete=models.PROTECT,
        related_name="expenses",
    )
    category = models.CharField(
        max_length=32,
        choices=ExpenseCategory.choices,
        db_index=True,
    )
    name = models.CharField(max_length=200)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    amount_paid = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cash_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Cash portion paid from the till (used for owner drawings).",
    )
    mpesa_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="M-Pesa portion paid from the till (used for owner drawings).",
    )
    card_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Card portion paid from the till (used for owner drawings).",
    )
    till_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="M-Pesa Till portion paid from the till (used for owner drawings).",
    )
    payment_status = models.CharField(
        max_length=16,
        choices=ExpensePaymentStatus.choices,
        default=ExpensePaymentStatus.UNPAID,
        db_index=True,
    )
    supplier = models.ForeignKey(
        ExpenseSupplier,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="expenses",
    )
    supplier_name = models.CharField(max_length=160, blank=True, default="")
    supplier_phone_country_code = models.CharField(max_length=8, blank=True, default="")
    supplier_phone_number = models.CharField(max_length=20, blank=True, default="")
    created_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.PROTECT,
        related_name="expenses_created",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    edit_count = models.PositiveIntegerField(
        default=0,
        help_text="Times this record was corrected through the day-session editor.",
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} — {self.amount} ({self.shop.name})"


class CustomerPrepayment(models.Model):
    """Money a customer paid in advance (deposit) — counts as till money in."""

    shop = models.ForeignKey(
        Shop,
        on_delete=models.PROTECT,
        related_name="customer_prepayments",
    )
    client = models.ForeignKey(
        Client,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="prepayments",
    )
    customer_name = models.CharField(max_length=200)
    customer_phone = models.CharField(max_length=40)
    purpose = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    payment_method = models.CharField(
        max_length=24,
        choices=ShopPaymentMethod.choices,
        default=ShopPaymentMethod.CASH,
    )
    cash_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    mpesa_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    card_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    till_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    created_by = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.PROTECT,
        related_name="customer_prepayments_created",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["shop", "created_at"],
                name="custprepay_shop_created_idx",
            ),
        ]

    @property
    def doc_code(self) -> str:
        """Tally code for prepayments/advancements, e.g. A0007."""
        from shops.services import format_simple_doc_number, DOC_NUMBER_PREFIX

        return format_simple_doc_number(
            DOC_NUMBER_PREFIX["prepayment"], self.pk or 0
        )

    def __str__(self):
        return f"{self.customer_name} — {self.amount} ({self.shop.name})"


class ClientCreditAccountEventKind(models.TextChoices):
    CREDIT_ISSUED = "credit_issued", "Credit issued"
    PAYMENT_CASH = "payment_cash", "Cash payment"
    PAYMENT_MPESA = "payment_mpesa", "M-Pesa payment"
    PAYMENT_CARD = "payment_card", "Card payment"
    PAYMENT_TILL = "payment_till", "M-Pesa Till payment"
    DUE_DATE_SET = "due_date_set", "Payment due date set"
    DUE_DATE_CHANGED = "due_date_changed", "Payment due date changed"
    FOLLOW_UP_SET = "follow_up_set", "Follow-up date set"
    FOLLOW_UP_CHANGED = "follow_up_changed", "Follow-up date changed"
    ITEMS_RETURNED = "items_returned", "Items returned"
    CREDIT_CANCELLED = "credit_cancelled", "Credit note cancelled"


class ClientCreditAccountEvent(models.Model):
    """Audit trail for client credit accounts — payments and credit-note changes."""

    client = models.ForeignKey(
        Client,
        on_delete=models.CASCADE,
        related_name="credit_account_events",
    )
    shop = models.ForeignKey(
        Shop,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="client_credit_account_events",
    )
    receipt = models.ForeignKey(
        ShopReceipt,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="credit_account_events",
    )
    stk_payment = models.ForeignKey(
        MpesaStkPayment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="credit_account_events",
    )
    kind = models.CharField(
        max_length=32,
        choices=ClientCreditAccountEventKind.choices,
        db_index=True,
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    detail = models.CharField(max_length=255, blank=True, default="")
    meta = models.JSONField(default=dict, blank=True)
    actor = models.ForeignKey(
        "employees.EmployeeProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="client_credit_account_events",
    )
    occurred_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-occurred_at", "-pk"]
        indexes = [
            models.Index(
                fields=["client", "-occurred_at"],
                name="shops_clien_client__8a0f0d_idx",
            ),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} · client {self.client_id}"


class PrintAgentJob(models.Model):
    """Queued ESC/POS payload for a shop's local print agent (hosted mode).

    When MY-SHOP runs on a hosted server it cannot reach shop LAN printers.
    The print relay queues payloads here; a small agent on the shop network
    polls, writes them to the Wi‑Fi printer, and acks each job.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CLAIMED = "claimed", "Claimed"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    shop = models.ForeignKey(
        Shop,
        on_delete=models.CASCADE,
        related_name="print_agent_jobs",
    )
    host = models.CharField(max_length=255)
    port = models.PositiveIntegerField(default=9100)
    data = models.BinaryField()
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    error = models.CharField(max_length=255, blank=True, default="")
    source = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(
                fields=["shop", "status", "id"],
                name="shops_print_shop_st_idx",
            ),
        ]

    def __str__(self):
        return f"print job {self.pk} · {self.shop_id} · {self.status}"
