"""Seed Raya Hotel menu items, shelf items and portion allocations.

Source: "Raya Full Portions Sheet (2).pdf".
Run: python scripts/seed_raya_portions.py
"""
import os
import sys
from decimal import Decimal

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myshop.settings")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from items.models import (  # noqa: E402
    Item,
    ShelfItem,
    ShelfItemPortionTarget,
    ShelfStockMovement,
    ShelfStockMovementType,
)
from shops.models import Shop  # noqa: E402

D = Decimal

ITEMS = [
    ("Beef 2 Kg", "Beef & Other Meat", 3000, 3000),
    ("Beef Biryani", "Beef & Other Meat", 550, 550),
    ("Beef Curry", "Beef & Other Meat", 550, 550),
    ("Beef Fillet", "Beef & Other Meat", 700, 700),
    ("Beef Kebab", "Beef & Other Meat", 100, 100),
    ("Beef Stroganoff", "Beef & Other Meat", 550, 550),
    ("Beef Wet", "Beef & Other Meat", 450, 450),
    ("Goat Fried", "Beef & Other Meat", 600, 600),
    ("Goat Meat Wet", "Beef & Other Meat", 600, 600),
    ("Goat Sizzler", "Beef & Other Meat", 650, 700),
    ("Lamb Chop", "Beef & Other Meat", 650, 650),
    ("Marinated Beef Steak", "Beef & Other Meat", 750, 750),
    ("Marinated Liver", "Beef & Other Meat", 500, 500),
    ("Marinated Sizzling Lamb Chops", "Beef & Other Meat", 700, 700),
    ("Mutton Biryani", "Beef & Other Meat", 700, 700),
    ("Ossobuco (Osso Buco)", "Beef & Other Meat", 240, 240),
    ("Stir Fried Beef", "Beef & Other Meat", 450, 450),
    ("Valentine Beef", "Beef & Other Meat", 650, 650),
    ("Buffalo Chicken Wings", "Chicken", 550, 550),
    ("Chicken Biryani", "Chicken", 650, 650),
    ("Chicken Boneless", "Chicken", 550, 550),
    ("Chicken Boneless Curry", "Chicken", 600, 600),
    ("Chicken Broiler", "Chicken", 600, 600),
    ("Chicken Curry Broiler", "Chicken", 600, 600),
    ("Chicken Curry Kienyeji", "Chicken", 650, 650),
    ("Chicken Drum Steak", "Chicken", 500, 500),
    ("Chicken Maryland", "Chicken", 600, 600),
    ("Chicken Mushroom", "Chicken", 700, 700),
    ("Chicken Nuggets", "Chicken", 700, 700),
    ("Chicken Nuggets Plain", "Chicken", 400, 400),
    ("Chicken Stir Fry", "Chicken", 1200, 1200),
    ("Chicken Tikka", "Chicken", 700, 700),
    ("Chicken Wings", "Chicken", 500, 500),
    ("Chicken Wings Plain", "Chicken", 400, 400),
    ("Crispy Chicken", "Chicken", 600, 600),
    ("Crispy Chicken Broiler", "Chicken", 400, 400),
    ("Full Chicken Broiler", "Chicken", 2000, 2000),
    ("Full Chicken Kienyeji", "Chicken", 2500, 2500),
    ("Grilled Chicken", "Chicken", 500, 500),
    ("Half Chicken Broiler", "Chicken", 1000, 1000),
    ("Half Chicken Kienyeji", "Chicken", 1000, 1000),
    ("Kuku Kienyeji Dry Fry", "Chicken", 700, 700),
    ("Maryland Chicken Broiler", "Chicken", 550, 550),
    ("Maryland Chicken Kienyeji", "Chicken", 500, 500),
    ("Plain Chicken Broiler", "Chicken", 400, 400),
    ("Plain Chicken Kienyeji", "Chicken", 500, 500),
    ("Roast Chicken Broiler", "Chicken", 550, 550),
    ("Roast Chicken Kienyeji", "Chicken", 550, 550),
    ("Rosemary Chicken", "Chicken", 600, 600),
    ("Valentine Chicken", "Chicken", 600, 600),
    ("Wet Fried Chicken Broiler", "Chicken", 550, 550),
    ("Wet Fried Chicken Kienyeji", "Chicken", 600, 600),
    ("Banana", "Extras & Charges", 20, 20),
    ("Kachumbari", "Extras & Charges", 100, 100),
    ("Onion", "Extras & Charges", 20, 20),
    ("Boneless Tilapia Fillet", "Fish", 1500, 1500),
    ("Coconut Fish", "Fish", 700, 700),
    ("Fish Biryani", "Fish", 650, 650),
    ("Fish Curry", "Fish", 650, 650),
    ("Fish Fingers", "Fish", 550, 550),
    ("Fish Sizzler", "Fish", 600, 600),
    ("Fried Whole Fish", "Fish", 550, 550),
    ("Grilled Fish Fillet", "Fish", 550, 550),
    ("Lemonade Fish Fillet", "Fish", 500, 500),
    ("Marinated Fish Fingers", "Fish", 600, 600),
    ("Pan Fried Fish Fillet", "Fish", 550, 550),
    ("Sizzling Wet Fry Fish", "Fish", 1500, 1500),
    ("Tilapia Fish Size 1", "Fish", 700, 700),
    ("Tilapia Stew Curry", "Fish", 650, 650),
    ("Wet Fried Fish Fillet", "Fish", 600, 600),
    ("Wet Fried Whole Fish", "Fish", 600, 600),
    ("Wet Fry Tilapia Plain", "Fish", 500, 500),
    ("Chips (Hawkers)", "Hawkers (Low-Price Tier)", 150, 150),
    ("Pilau (Hawkers)", "Hawkers (Low-Price Tier)", 300, 300),
    ("African Tea", "Hot Drinks", 70, 70),
    ("Black Chocolate", "Hot Drinks", 100, 100),
    ("Black Coffee", "Hot Drinks", 100, 100),
    ("Black Milo", "Hot Drinks", 100, 100),
    ("Black Tea", "Hot Drinks", 70, 70),
    ("Dawa", "Hot Drinks", 200, 200),
    ("Ginger Tea", "Hot Drinks", 120, 120),
    ("Lemon Tea", "Hot Drinks", 100, 100),
    ("Milo", "Hot Drinks", 100, 100),
    ("Nylon Tea", "Hot Drinks", 100, 100),
    ("Special Tea", "Hot Drinks", 100, 100),
    ("Tea Masala", "Hot Drinks", 150, 150),
    ("White Chocolate", "Hot Drinks", 100, 100),
    ("White Coffee", "Hot Drinks", 100, 100),
    ("Refined Oil For Sale", "Other", 2100, 2100),
    ("Cassava", "Sides & Starches", 150, 150),
    ("Chapati Brown", "Sides & Starches", 80, 100),
    ("Chapati Roti", "Sides & Starches", 100, 100),
    ("Chapati White", "Sides & Starches", 60, 60),
    ("Chips", "Sides & Starches", 200, 200),
    ("Chips Masala", "Sides & Starches", 250, 250),
    ("Fried Rice", "Sides & Starches", 200, 200),
    ("Garlic Chilly Chips", "Sides & Starches", 250, 250),
    ("Garlic Spiced Potatoes", "Sides & Starches", 300, 300),
    ("Groundnut Sauce", "Sides & Starches", 200, 200),
    ("Macaroni", "Sides & Starches", 200, 200),
    ("Mashed Potatoes", "Sides & Starches", 200, 200),
    ("Matoke In Groundnuts Sauce", "Sides & Starches", 300, 300),
    ("Matoke Plain (Room Service)", "Sides & Starches", 300, 300),
    ("Nduma Plain", "Sides & Starches", 150, 150),
    ("Ngwaci Plain", "Sides & Starches", 100, 100),
    ("Pilau Special", "Sides & Starches", 350, 350),
    ("Potato Wedges", "Sides & Starches", 200, 200),
    ("Rice Plain", "Sides & Starches", 150, 150),
    ("Spaghetti Bolognese", "Sides & Starches", 450, 450),
    ("Spaghetti Meatballs", "Sides & Starches", 500, 500),
    ("Spaghetti Plain", "Sides & Starches", 300, 300),
    ("Ugali Brown", "Sides & Starches", 150, 150),
    ("Ugali Plain", "Sides & Starches", 100, 150),
    ("Vegetable Salad", "Sides & Starches", 150, 150),
    ("Andazi", "Snacks, Eggs & Light Meals", 50, 50),
    ("Bacon Plain", "Snacks, Eggs & Light Meals", 250, 250),
    ("Beef Burger", "Snacks, Eggs & Light Meals", 280, 280),
    ("Beef Samosa (Pair)", "Snacks, Eggs & Light Meals", 120, 120),
    ("Beef Sausage (Pair)", "Snacks, Eggs & Light Meals", 180, 180),
    ("Boiled Egg", "Snacks, Eggs & Light Meals", 120, 120),
    ("Chicken Samosa", "Snacks, Eggs & Light Meals", 200, 200),
    ("Chicken Sandwich", "Snacks, Eggs & Light Meals", 350, 350),
    ("Chicken Spring Roll", "Snacks, Eggs & Light Meals", 200, 200),
    ("Doughnut", "Snacks, Eggs & Light Meals", 50, 50),
    ("Eggs Sandwich", "Snacks, Eggs & Light Meals", 300, 300),
    ("French Toast Broiler", "Snacks, Eggs & Light Meals", 150, 150),
    ("French Toast Kienyeji", "Snacks, Eggs & Light Meals", 200, 200),
    ("Fried Egg", "Snacks, Eggs & Light Meals", 100, 100),
    ("Fruit Salad", "Snacks, Eggs & Light Meals", 200, 200),
    ("Hot Dog", "Snacks, Eggs & Light Meals", 250, 250),
    ("Mandazi Special", "Snacks, Eggs & Light Meals", 50, 50),
    ("Pancake", "Snacks, Eggs & Light Meals", 150, 150),
    ("Plain Omelette Broiler", "Snacks, Eggs & Light Meals", 100, 100),
    ("Plain Omelette Kienyeji", "Snacks, Eggs & Light Meals", 150, 150),
    ("Samosa (1)", "Snacks, Eggs & Light Meals", 120, 120),
    ("Samosa Veggie", "Snacks, Eggs & Light Meals", 150, 150),
    ("Sausage (1)", "Snacks, Eggs & Light Meals", 120, 120),
    ("Scrambled Egg", "Snacks, Eggs & Light Meals", 150, 150),
    ("Spanish Omelette Broiler", "Snacks, Eggs & Light Meals", 200, 200),
    ("Spanish Omelette Kienyeji", "Snacks, Eggs & Light Meals", 220, 220),
    ("Spring Rolls", "Snacks, Eggs & Light Meals", 100, 100),
    ("Toast", "Snacks, Eggs & Light Meals", 100, 100),
    ("Toast Butter", "Snacks, Eggs & Light Meals", 100, 100),
    ("Vegetable Sandwich", "Snacks, Eggs & Light Meals", 250, 250),
    ("Vegetable Spring Roll", "Snacks, Eggs & Light Meals", 100, 100),
    ("Milk", "Soft Drinks, Water & Milk", 150, 150),
    ("Beef Soup", "Soups", 200, 200),
    ("Chicken Soup", "Soups", 200, 200),
    ("Anjera Ethiopian Food", "Vegetables & Local Dishes", 600, 600),
    ("Cabbage Veges", "Vegetables & Local Dishes", 150, 150),
    ("Coconut Beans Plain", "Vegetables & Local Dishes", 350, 350),
    ("Coconut Cream", "Vegetables & Local Dishes", 150, 150),
    ("Githeri Plain", "Vegetables & Local Dishes", 200, 200),
    ("Githeri Special", "Vegetables & Local Dishes", 350, 350),
    ("Managu", "Vegetables & Local Dishes", 250, 250),
    ("Managu Special", "Vegetables & Local Dishes", 300, 300),
    ("Njahe Plain", "Vegetables & Local Dishes", 300, 300),
    ("Njahe Special", "Vegetables & Local Dishes", 380, 380),
    ("Spinach", "Vegetables & Local Dishes", 150, 150),
    ("Sukuma", "Vegetables & Local Dishes", 100, 100),
]

SHELVES = [
    ("WHEAT FLOUR", "2KG BAG", "FLOURS"),
    ("MAIZE FLOUR", "2KG BAG", "FLOURS"),
    ("BAKING FLOUR", "2KG BAG", "FLOURS"),
    ("BROILER FULL CHICKEN", "PIECE", "MEAT & POULTRY"),
    ("KIENYEJI FULL CHICKEN", "PIECE", "MEAT & POULTRY"),
    ("BEEF", "KG", "MEAT & POULTRY"),
    ("MINCED MEAT - SAMOSA", "KG", "MEAT & POULTRY"),
    ("MINCED MEAT - KEBAB", "KG", "MEAT & POULTRY"),
    ("MINCED MEAT - MEATBALLS", "KG", "MEAT & POULTRY"),
    ("MINCED MEAT", "KG", "MEAT & POULTRY"),
    ("POTATOES", "KG", "VEGETABLES & FRUITS"),
    ("LIVER", "KG", "MEAT & POULTRY"),
    ("MATUMBO", "KG", "MEAT & POULTRY"),
    ("RICE", "KG", "GRAINS & CEREALS"),
    ("EGGS (BROILER)", "PAIR", "DAIRY & EGGS"),
    ("EGGS (KIENYEJI)", "PAIR", "DAIRY & EGGS"),
    ("EGGS (TRAY)", "TRAY 30", "DAIRY & EGGS"),
    ("SAUSAGE / BACON (BOUGHT-IN)", "PAIR", "MEAT & POULTRY"),
    ("FISH FILLET", "KG", "FISH"),
    ("LAMB CHOPS", "KG", "MEAT & POULTRY"),
    ("BEEF PORTION", "KG", "PREPARED PORTIONS"),
    ("GOAT PORTION", "KG", "PREPARED PORTIONS"),
    ("LAMB / MUTTON PORTION", "KG", "PREPARED PORTIONS"),
    ("FISH (TILAPIA) PORTION", "KG", "PREPARED PORTIONS"),
    ("BROILER CHICKEN PORTION", "PIECE", "PREPARED PORTIONS"),
    ("TEA LEAVES", "KG", "BEVERAGE SUPPLIES"),
    ("MILK", "LITRE", "DAIRY & EGGS"),
    ("CHOCOLATE / MILO", "KG", "BEVERAGE SUPPLIES"),
    ("COFFEE", "KG", "BEVERAGE SUPPLIES"),
    ("GINGER / LEMON / HONEY", "KG", "BEVERAGE SUPPLIES"),
    ("COOKING OIL", "LITRE", "PANTRY"),
    ("TUBERS (CASSAVA / NDUMA / NGWACI)", "KG", "VEGETABLES & FRUITS"),
    ("GROUNDNUTS", "KG", "PANTRY"),
    ("PASTA", "KG", "PANTRY"),
    ("MATOKE (GREEN BANANAS)", "KG", "VEGETABLES & FRUITS"),
    ("MAIZE (WHOLE GRAIN)", "KG", "GRAINS & CEREALS"),
    ("BEANS & LEGUMES", "KG", "GRAINS & CEREALS"),
    ("COCONUT CREAM", "LITRE", "PANTRY"),
    ("BREAD / BUNS", "LOAF", "BAKERY"),
    ("BUTTER", "KG", "DAIRY & EGGS"),
    ("VEGETABLES", "KG", "VEGETABLES & FRUITS"),
    ("FRUITS", "KG", "VEGETABLES & FRUITS"),
]

B = "BROILER FULL CHICKEN"
K = "KIENYEJI FULL CHICKEN"

LINKS = [
    ("BEEF", "Beef Biryani", 5), ("BEEF", "Beef Curry", 5),
    ("BEEF", "Beef Fillet", 5), ("BEEF", "Beef Stroganoff", 5),
    ("BEEF", "Beef Wet", 5), ("BEEF", "Marinated Beef Steak", 5),
    ("BEEF", "Ossobuco (Osso Buco)", 5), ("BEEF", "Stir Fried Beef", 5),
    ("BEEF", "Valentine Beef", 5),
    ("BEEF PORTION", "Beef 2 Kg", 0.5),
    ("LAMB CHOPS", "Lamb Chop", 3),
    ("LAMB CHOPS", "Marinated Sizzling Lamb Chops", 3),
    ("LIVER", "Marinated Liver", 5),
    ("MINCED MEAT - SAMOSA", "Samosa (1)", 75),
    ("MINCED MEAT - SAMOSA", "Beef Samosa (Pair)", 37.5),
    ("MINCED MEAT - KEBAB", "Beef Kebab", 20),
    ("MINCED MEAT - MEATBALLS", "Spaghetti Meatballs", 4),
    ("POTATOES", "Chips", 1.5), ("POTATOES", "Chips (Hawkers)", 1.5),
    ("POTATOES", "Chips Masala", 1.5), ("POTATOES", "Garlic Chilly Chips", 1.5),
    ("POTATOES", "Garlic Spiced Potatoes", 1.5),
    ("POTATOES", "Mashed Potatoes", 1.5), ("POTATOES", "Potato Wedges", 1.5),
    ("RICE", "Fried Rice", 8), ("RICE", "Pilau Special", 8),
    ("RICE", "Rice Plain", 8), ("RICE", "Pilau (Hawkers)", 8),
    ("WHEAT FLOUR", "Chapati Brown", 20), ("WHEAT FLOUR", "Chapati Roti", 20),
    ("WHEAT FLOUR", "Chapati White", 20),
    ("MAIZE FLOUR", "Ugali Brown", 12), ("MAIZE FLOUR", "Ugali Plain", 12),
    ("BAKING FLOUR", "Andazi", 32), ("BAKING FLOUR", "Doughnut", 32),
    ("BAKING FLOUR", "Mandazi Special", 32), ("BAKING FLOUR", "Pancake", 32),
    ("FISH FILLET", "Boneless Tilapia Fillet", 4),
    ("FISH FILLET", "Coconut Fish", 4), ("FISH FILLET", "Fish Biryani", 4),
    ("FISH FILLET", "Fish Curry", 4), ("FISH FILLET", "Fish Fingers", 4),
    ("FISH FILLET", "Fish Sizzler", 4), ("FISH FILLET", "Grilled Fish Fillet", 4),
    ("FISH FILLET", "Lemonade Fish Fillet", 4),
    ("FISH FILLET", "Marinated Fish Fingers", 4),
    ("FISH FILLET", "Pan Fried Fish Fillet", 4),
    ("FISH FILLET", "Wet Fried Fish Fillet", 4),
    ("EGGS (BROILER)", "Boiled Egg", 1), ("EGGS (BROILER)", "Fried Egg", 1),
    ("EGGS (BROILER)", "Plain Omelette Broiler", 1),
    ("EGGS (BROILER)", "Scrambled Egg", 1),
    ("EGGS (BROILER)", "Spanish Omelette Broiler", 1),
    ("EGGS (KIENYEJI)", "Plain Omelette Kienyeji", 1),
    ("EGGS (KIENYEJI)", "Spanish Omelette Kienyeji", 1),
    ("SAUSAGE / BACON (BOUGHT-IN)", "Beef Sausage (Pair)", 1),
    ("SAUSAGE / BACON (BOUGHT-IN)", "Sausage (1)", 2),
    (B, "Chicken Soup", 4), (B, "Full Chicken Broiler", 1),
    (B, "Half Chicken Broiler", 2),
    (K, "Full Chicken Kienyeji", 1), (K, "Half Chicken Kienyeji", 2),
]

for nm in [
    "Buffalo Chicken Wings", "Chicken Biryani", "Chicken Boneless",
    "Chicken Boneless Curry", "Chicken Broiler", "Chicken Curry Broiler",
    "Chicken Drum Steak", "Chicken Maryland", "Chicken Mushroom",
    "Chicken Nuggets", "Chicken Nuggets Plain", "Chicken Stir Fry",
    "Chicken Tikka", "Chicken Wings", "Chicken Wings Plain",
    "Crispy Chicken", "Crispy Chicken Broiler", "Grilled Chicken",
    "Maryland Chicken Broiler", "Plain Chicken Broiler",
    "Roast Chicken Broiler", "Rosemary Chicken", "Valentine Chicken",
    "Wet Fried Chicken Broiler",
]:
    LINKS.append((B, nm, 4))

for nm in [
    "Chicken Curry Kienyeji", "Kuku Kienyeji Dry Fry",
    "Maryland Chicken Kienyeji", "Plain Chicken Kienyeji",
    "Roast Chicken Kienyeji", "Wet Fried Chicken Kienyeji",
]:
    LINKS.append((K, nm, 4))


def main():
    shop = Shop.objects.get(pk=1)
    with transaction.atomic():
        item_map = {}
        for name, cat, mn, sp in ITEMS:
            item_map[name] = Item.objects.create(
                category=cat,
                name=name,
                description="",
                minimum_selling_price=D(mn),
                shop_price=D(sp),
            )

        ppu = {}
        for s, _i, p in LINKS:
            ppu[s] = ppu.get(s, D(0)) + D(str(p))

        shelf_map = {}
        for name, unit, cat in SHELVES:
            sh = ShelfItem.objects.create(
                shop=shop,
                name=name,
                category=cat,
                unit=unit,
                quantity=D(0),
                low_stock_threshold=D(0),
                portions_per_unit=ppu.get(name, D(0)),
            )
            shelf_map[name] = sh
            ShelfStockMovement.objects.create(
                shelf_item=sh,
                movement_type=ShelfStockMovementType.REGISTER,
                quantity=D(0),
                balance_after=D(0),
            )

        pos_map = {}
        for s, i, p in LINKS:
            n = pos_map.get(s, 0)
            ShelfItemPortionTarget.objects.create(
                shelf_item=shelf_map[s],
                item=item_map[i],
                portions=D(str(p)),
                position=n,
            )
            pos_map[s] = n + 1

    print(
        f"items={Item.objects.count()}  shelves={ShelfItem.objects.count()}  "
        f"targets={ShelfItemPortionTarget.objects.count()}  "
        f"movements={ShelfStockMovement.objects.count()}"
    )
    for s in shelf_map.values():
        print(
            f"  {s.name:<30} {s.unit:<8} ppu={s.portions_per_unit}  "
            f"targets={s.portion_targets.count()}"
        )


if __name__ == "__main__":
    main()
