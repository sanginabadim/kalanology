"""Business logic for the suppliers application (selection / effective price).

Read-only, dependency-free helpers:

* ``selection.get_effective_supplier_product`` — which supply channel wins;
* ``pricing.get_effective_price`` — the store price clamped into that
  supplier's announced range.

Nothing in this package writes to the database: store prices stay on
``catalog.Product`` and are edited by hand in this phase.
"""