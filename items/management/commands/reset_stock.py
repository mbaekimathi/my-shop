from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from items.models import (
    Item,
    ItemSerial,
    ItemSerialStatus,
    ShelfItem,
    ShelfStockMovement,
    ShopStock,
    StockMovement,
    StoreStock,
    StoreStockMovement,
)


class Command(BaseCommand):
    help = (
        "Reset all stock quantities to 0 and delete stock movement history. "
        "Covers Item.stock, ShopStock, StoreStock, ShelfItem and the "
        "StockMovement / StoreStockMovement / ShelfStockMovement ledgers. "
        "Requires --confirm."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Required. Actually performs the reset (destructive).",
        )
        parser.add_argument(
            "--shop-id",
            type=int,
            default=None,
            help=(
                "Scope the reset to one shop: clears its ShopStock, shelf "
                "items and shop/shelf movements. Item.stock and the central "
                "store are left untouched."
            ),
        )
        parser.add_argument(
            "--keep-movements",
            action="store_true",
            help="Zero the quantities but keep the movement ledgers.",
        )
        parser.add_argument(
            "--reset-serials",
            action="store_true",
            help=(
                "Also mark every available serial as out of stock "
                "(is_available=False, status_override='out')."
            ),
        )

    @transaction.atomic
    def handle(self, *args, **options):
        if not options["confirm"]:
            raise CommandError(
                "Refusing to run without --confirm. This zeroes stock "
                "quantities and deletes movement history."
            )

        shop_id = options.get("shop_id")
        keep_movements = options["keep_movements"]
        stats = {}

        if shop_id:
            shop_stocks = ShopStock.objects.filter(shop_id=shop_id)
            shelf_items = ShelfItem.objects.filter(shop_id=shop_id)
            movements = StockMovement.objects.filter(shop_id=shop_id)
            shelf_movements = ShelfStockMovement.objects.filter(
                shelf_item__shop_id=shop_id
            )
        else:
            shop_stocks = ShopStock.objects.all()
            shelf_items = ShelfItem.objects.all()
            movements = StockMovement.objects.all()
            shelf_movements = ShelfStockMovement.objects.all()

        stats["shop_stock_rows"] = shop_stocks.update(quantity=0, average_cost=0)
        stats["shelf_items"] = shelf_items.update(quantity=0)

        if not shop_id:
            stats["item_stock"] = Item.objects.update(stock=0)
            stats["store_stock_rows"] = StoreStock.objects.update(quantity=0)

        if not keep_movements:
            stats["shelf_movements_deleted"] = shelf_movements.delete()[0]
            stats["shop_movements_deleted"] = movements.delete()[0]
            if not shop_id:
                stats["store_movements_deleted"] = (
                    StoreStockMovement.objects.all().delete()[0]
                )

        if options["reset_serials"]:
            serials = ItemSerial.objects.filter(is_available=True)
            if shop_id:
                serials = serials.filter(shop_id=shop_id)
            stats["serials_marked_out"] = serials.update(
                is_available=False,
                status_override=ItemSerialStatus.OUT,
            )

        for key, value in stats.items():
            self.stdout.write(f"{key}: {value}")
        self.stdout.write(self.style.SUCCESS("Stock reset complete."))
