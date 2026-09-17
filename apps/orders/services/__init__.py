"""Business logic for the orders application.

* ``checkout`` — turns the current cart into an order, atomically;
* ``numbering`` — builds the human-readable order number.

No pricing or supplier-selection logic lives here: both are read from the
Phase 4 services through the Phase 5 cart lines.
"""