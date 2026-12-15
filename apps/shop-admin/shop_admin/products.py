"""Product management: list, filter, create, edit, and delete."""

from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Form, HTTPException, Request
from sqlalchemy import delete, insert, select, update

from shop_admin.schema import products
from shop_admin.web import app_state, engine, paginate, redirect, render

router = APIRouter()

CATEGORIES = ["Drinkware", "Tableware", "Cookware", "Storage", "Home Textiles"]


@router.get("/products")
def list_products(request: Request, q: str = "", status: str = "", page: int = 1):
    stmt = select(products).order_by(products.c.id)
    if q:
        stmt = stmt.where(products.c.name.contains(q) | products.c.sku.contains(q))
    if status:
        stmt = stmt.where(products.c.status == status)
    with engine(request).connect() as conn:
        result = paginate(conn, stmt, page)
    return render(request, "products.html", result=result, q=q, status=status)


@router.get("/products/new")
def new_product(request: Request):
    return render(request, "product_form.html", product={}, errors={}, categories=CATEGORIES, is_new=True)


@router.post("/products")
def create_product(
    request: Request,
    sku: str = Form(""),
    name: str = Form(""),
    category: str = Form(""),
    price: str = Form(""),
    stock: str = Form(""),
    status: str = Form("on"),
):
    form = {"sku": sku.strip(), "name": name.strip(), "category": category, "price": price, "stock": stock}
    form["status"] = status
    with engine(request).begin() as conn:
        errors, values = validate(form)
        if not errors and conn.execute(select(products.c.id).where(products.c.sku == values["sku"])).first():
            errors["sku"] = "SKU already exists"
        if errors:
            return render(
                request, "product_form.html", 400, product=form, errors=errors, categories=CATEGORIES, is_new=True
            )
        conn.execute(insert(products).values(**values, created_at=app_state(request).now()))
    app_state(request).cache.clear()
    return redirect("/products", "product_created")


@router.get("/products/{sku}/edit")
def edit_product(request: Request, sku: str):
    with engine(request).connect() as conn:
        row = conn.execute(select(products).where(products.c.sku == sku)).mappings().first()
    if row is None:
        raise HTTPException(404, "Product not found")
    return render(request, "product_form.html", product=dict(row), errors={}, categories=CATEGORIES, is_new=False)


@router.post("/products/{sku}")
def update_product(
    request: Request,
    sku: str,
    name: str = Form(""),
    category: str = Form(""),
    price: str = Form(""),
    stock: str = Form(""),
    status: str = Form("on"),
):
    form = {"sku": sku, "name": name.strip(), "category": category, "price": price, "stock": stock, "status": status}
    errors, values = validate(form)
    if errors:
        return render(
            request, "product_form.html", 400, product=form, errors=errors, categories=CATEGORIES, is_new=False
        )
    with engine(request).begin() as conn:
        result = conn.execute(update(products).where(products.c.sku == sku).values(**values))
    if result.rowcount == 0:
        raise HTTPException(404, "Product not found")
    app_state(request).cache.clear()
    return redirect("/products", "product_updated")


@router.post("/products/{sku}/delete")
def delete_product(request: Request, sku: str):
    with engine(request).begin() as conn:
        conn.execute(delete(products).where(products.c.sku == sku))
    app_state(request).cache.clear()
    return redirect("/products", "product_deleted")


def validate(form: dict[str, str]) -> tuple[dict[str, str], dict]:
    errors: dict[str, str] = {}
    if not form["sku"]:
        errors["sku"] = "Please enter a SKU"
    if not form["name"]:
        errors["name"] = "Please enter a product name"
    if form["category"] not in CATEGORIES:
        errors["category"] = "Please select a category"
    if form["status"] not in ("on", "off"):
        errors["status"] = "Invalid status"
    try:
        price = Decimal(form["price"])
        if price < 0 or price != price.quantize(Decimal("0.01")):
            raise InvalidOperation
    except InvalidOperation:
        errors["price"] = "Price must be a non-negative number with at most two decimal places"
        price = Decimal(0)
    try:
        stock = int(form["stock"])
        if stock < 0:
            raise ValueError
    except ValueError:
        errors["stock"] = "Stock must be a non-negative integer"
        stock = 0
    values = {
        "sku": form["sku"],
        "name": form["name"],
        "category": form["category"],
        "price": price,
        "stock": stock,
        "status": form["status"],
    }
    return errors, values
