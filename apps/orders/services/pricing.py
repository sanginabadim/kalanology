"""Shipping cost calculation — Phase 6."""

from decimal import Decimal


def resolve_shipping_cost(supplier, supplier_product):
    """Return the effective shipping cost for a given supplier-product pair.

    Priority: SupplierProduct.shipping_cost if non-NULL, else Supplier.shipping_cost.
    Returns None if both are NULL (undefined).
    """
    if supplier_product is not None and supplier_product.shipping_cost is not None:
        return supplier_product.shipping_cost
    if supplier is not None and supplier.shipping_cost is not None:
        return supplier.shipping_cost
    return None


def is_cod(supplier):
    """Whether shipping cost is collected at delivery (COD)."""
    if supplier is None:
        return False
    return bool(supplier.shipping_is_cod)


def calculate_shipping_allocations(lines, supplier_cod_choices=None):
    """Calculate shipping cost allocations per order line.

    Args:
        lines: list of dicts with keys:
            - supplier_id
            - supplier (Supplier instance or None)
            - supplier_product (SupplierProduct instance or None)
            - quantity (int)
            - is_free_shipping (bool, optional, default False)

    Returns:
        list of dicts with keys:
            - supplier_id
            - shipping_cost (Decimal or None)
            - is_cod (bool)
            - allocations: list of Decimal shares (one per line)
    """
    # Group lines by supplier
    by_supplier = {}
    for line in lines:
        sid = line["supplier_id"]
        by_supplier.setdefault(sid, []).append(line)

    result = []
    for sid, supplier_lines in by_supplier.items():
        supplier = supplier_lines[0].get("supplier")
        supplier_product = supplier_lines[0].get("supplier_product")
        cost = resolve_shipping_cost(supplier, supplier_product)
        if supplier_cod_choices is not None and sid in supplier_cod_choices:
            cod = bool(supplier_cod_choices[sid])
        else:
            cod = is_cod(supplier)

        # Determine eligible (non-free) lines
        eligible = [l for l in supplier_lines if not l.get("is_free_shipping", False)]
        total_eligible_qty = sum(l["quantity"] for l in eligible)

        allocations = []
        if cost is None or total_eligible_qty == 0:
            # Undefined or no eligible lines: all shares 0
            for l in supplier_lines:
                allocations.append(Decimal("0"))
        else:
            # Divide cost among eligible units
            if total_eligible_qty == 0:
                for l in supplier_lines:
                    allocations.append(Decimal("0"))
            else:
                # Base share per unit
                base_per_unit = cost / Decimal(total_eligible_qty)
                # Calculate shares with remainder allocation
                remaining = cost
                unit_shares = {}
                for l in eligible:
                    share = base_per_unit * l["quantity"]
                    # Round to integer (since decimal_places=0)
                    share_int = int(share)
                    unit_shares[id(l)] = share_int
                    remaining -= share_int

                # Distribute remainder to first eligible lines
                remainder_int = int(remaining)
                idx = 0
                while remainder_int > 0 and idx < len(eligible):
                    unit_shares[id(eligible[idx])] += 1
                    remainder_int -= 1
                    idx += 1

                for l in supplier_lines:
                    if l.get("is_free_shipping", False):
                        allocations.append(Decimal("0"))
                    else:
                        allocations.append(Decimal(str(unit_shares[id(l)])))

        result.append({
            "supplier_id": sid,
            "shipping_cost": cost,
            "is_cod": cod,
            "allocations": allocations,
        })

    return result
