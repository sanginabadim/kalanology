"""Business logic for the cart application.

Two carts, one set of rules:

* ``session_cart`` — the guest cart, living in the session;
* ``cart`` — operations shared by both carts, plus availability and totals;
* ``merge`` — the one-time guest → user hand-over at login.

Nothing in this package stores prices or suppliers: both are always read
from the Phase 4 services.
"""