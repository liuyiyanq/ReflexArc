"""Small dataset for tests, shared by unit tests (SQLite) and end-to-end tests (MySQL)."""

from datetime import datetime
from decimal import Decimal

from shop_admin.schema import metadata, order_items, orders, products
from sqlalchemy import insert
from sqlalchemy.engine import Engine

T0 = datetime(2026, 3, 11, 10, 0)


def seed(engine: Engine) -> None:
    metadata.drop_all(engine)
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            insert(products),
            [
                {
                    "sku": f"SKU-{i:02d}",
                    "name": f"Product {i:02d}",
                    "category": "Drinkware",
                    "price": Decimal("10.50"),
                    "stock": i,
                    "status": "on" if i % 3 else "off",
                    "created_at": T0,
                }
                for i in range(1, 13)
            ],
        )
        conn.execute(
            insert(orders),
            [
                {
                    "order_no": "20260311-0001",
                    "customer": "Alice Smith",
                    "phone": "13800000001",
                    "address": "Beijing",
                    "status": "paid",
                    "total": Decimal("71.00"),
                    "created_at": datetime(2026, 3, 11, 9),
                },
                {
                    "order_no": "20260310-0002",
                    "customer": "Bob Miller",
                    "phone": "13800000002",
                    "address": "Shanghai",
                    "status": "shipped",
                    "total": Decimal("10.50"),
                    "created_at": datetime(2026, 3, 10, 9),
                },
            ],
        )
        conn.execute(
            insert(order_items),
            [
                {
                    "order_no": "20260311-0001",
                    "sku": "MUG-BLUE",
                    "product_name": "Blue Mug",
                    "unit_price": Decimal("25.00"),
                    "qty": 2,
                },
                {
                    "order_no": "20260311-0001",
                    "sku": "MUG-RED",
                    "product_name": "Red Mug",
                    "unit_price": Decimal("21.00"),
                    "qty": 1,
                },
                {
                    "order_no": "20260310-0002",
                    "sku": "SKU-01",
                    "product_name": "Product 01",
                    "unit_price": Decimal("10.50"),
                    "qty": 1,
                },
            ],
        )
