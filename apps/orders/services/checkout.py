"""Checkout — turn the current cart into an order (Phase 6)."""

from decimal import Decimal

from django.db import transaction

from apps.cart.models import Cart
from apps.cart.services.cart import clear_cart, get_cart_lines

from ..models import Order, OrderItem, OrderStatus, Shipment
from .numbering import build_order_number, placeholder_number
from .pricing import calculate_shipping_allocations

EMPTY_CART_MESSAGE = "سبد خرید شما خالی است."
UNAVAILABLE_MESSAGE = "این کالاها در حال حاضر قابل خرید نیستند: {titles}"
ORDER_NUMBER_ERROR = "شماره سفارش ساخته نشد؛ دوباره تلاش کنید."
UNDEFINED_SHIPPING_MESSAGE = "هزینهٔ ارسال برای برخی کالاها تعریف نشده است."


class CheckoutError(Exception):
    """Checkout was refused; ``str(error)`` is a Persian message for the user."""


def _unavailable_titles(lines):
    return [line.product.title for line in lines if not line.is_available]


def _build_items(order, lines, allocation_map):
    """Return unsaved ``OrderItem`` rows carrying the full snapshot."""
    items = []
    for line in lines:
        supplier_product = line.supplier_product
        supplier = supplier_product.supplier if supplier_product else None
        share = allocation_map.get(id(line), Decimal("0"))
        items.append(
            OrderItem(
                order=order,
                product=line.product,
                supplier=supplier,
                product_title=line.product.title,
                product_slug=line.product.slug,
                supplier_name=supplier.name if supplier else "",
                supplier_external_id=(
                    supplier_product.external_id if supplier_product else ""
                ),
                purchase_price=(
                    supplier_product.supplier_cost if supplier_product else None
                ),
                unit_price=line.unit_price,
                quantity=line.quantity,
                line_total=line.line_total,
                shipping_share=share,
            )
        )
    return items


def place_order(request, user, data):
    """Create an order for ``user`` from the current cart, then empty it."""
    with transaction.atomic():
        Cart.objects.select_for_update().filter(user=user).first()

        lines = get_cart_lines(request)
        if not lines:
            raise CheckoutError(EMPTY_CART_MESSAGE)

        unavailable = _unavailable_titles(lines)
        if unavailable:
            raise CheckoutError(
                UNAVAILABLE_MESSAGE.format(titles="، ".join(unavailable))
            )

        total = sum((line.line_total for line in lines), Decimal("0"))

        # --- shipping cost calculation (Phase 6) ---
        alloc_lines = []
        for line in lines:
            sp = line.supplier_product
            supplier = sp.supplier if sp else None
            alloc_lines.append({
                "supplier_id": supplier.pk if supplier else None,
                "supplier": supplier,
                "supplier_product": sp,
                "quantity": line.quantity,
                "is_free_shipping": False,
            })

        # Extract customer shipping method choices from form data.
        supplier_cod_choices = {}
        for line in lines:
            sp = line.supplier_product
            supplier = sp.supplier if sp else None
            if supplier is not None:
                choice = data.get(f"shipping_method_{supplier.pk}")
                if choice == "cod":
                    if not supplier.shipping_is_cod:
                        raise CheckoutError(
                            "پس‌کرایه برای تأمین‌کنندهٔ این کالا فعال نیست."
                        )
                    supplier_cod_choices[supplier.pk] = True
                elif choice in ("online", "", None):
                    supplier_cod_choices[supplier.pk] = False
                else:
                    raise CheckoutError("روش ارسال انتخاب‌شده نامعتبر است.")

        allocations = calculate_shipping_allocations(alloc_lines, supplier_cod_choices)

        # Build allocation map: id(line) -> shipping_share
        by_supplier = {}
        for line in lines:
            sp = line.supplier_product
            supplier = sp.supplier if sp else None
            sid = supplier.pk if supplier else None
            by_supplier.setdefault(sid, []).append(line)

        allocation_map = {}
        for alloc in allocations:
            sid = alloc["supplier_id"]
            supplier_lines = by_supplier.get(sid, [])
            shares = alloc["allocations"]
            for idx, line in enumerate(supplier_lines):
                if idx < len(shares):
                    allocation_map[id(line)] = shares[idx]
                else:
                    allocation_map[id(line)] = Decimal("0")

        # Calculate shipping totals.
        shipping_online_total = Decimal("0")
        shipping_cod_total = Decimal("0")
        for alloc in allocations:
            cost = alloc["shipping_cost"]
            if cost is None:
                raise CheckoutError(UNDEFINED_SHIPPING_MESSAGE)
            cod = alloc["is_cod"]
            if cod:
                shipping_cod_total += cost
            else:
                shipping_online_total += cost

        shipping_total = shipping_online_total + shipping_cod_total
        order_total = total + shipping_total
        online_payable = total + shipping_online_total
        cod_due = shipping_cod_total

        order = Order.objects.create(
            number=placeholder_number(),
            user=user,
            status=OrderStatus.PENDING_PAYMENT,
            full_name=data["full_name"],
            phone=data["phone"],
            province=data["province"],
            city=data["city"],
            address=data["address"],
            postal_code=data.get("postal_code", ""),
            note=data.get("note", ""),
            items_total=total,
            total_price=total,
            discount_total=Decimal("0"),
            items_net_total=total,
            shipping_online_total=shipping_online_total,
            shipping_cod_total=shipping_cod_total,
            shipping_total=shipping_total,
            order_total=order_total,
            online_payable=online_payable,
            cod_due=cod_due,
        )
        order.number = build_order_number(order)
        order.save(update_fields=["number"])

        OrderItem.objects.bulk_create(_build_items(order, lines, allocation_map))

        # Create one Shipment per (order, supplier).
        for alloc in allocations:
            sid = alloc["supplier_id"]
            supplier = None
            for line in lines:
                sp = line.supplier_product
                s = sp.supplier if sp else None
                if s is not None and s.pk == sid:
                    supplier = s
                    break
            supplier_name = supplier.name if supplier else ""
            # Determine is_cod for this shipment from allocations.
            alloc_is_cod = False
            for alloc in allocations:
                if alloc["supplier_id"] == sid:
                    alloc_is_cod = alloc["is_cod"]
                    break
            Shipment.objects.create(
                order=order,
                supplier=supplier,
                supplier_name=supplier_name,
                is_cod=alloc_is_cod,
            )

        clear_cart(request)

    return order
