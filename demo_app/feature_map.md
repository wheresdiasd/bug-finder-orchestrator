# Demo App Feature Map

## Checkout Promo Flow
- Route: `/`
- UI markup: `demo_app/index.html` (`#subtotal`, `#total`, `#promo-code`, `#apply-promo`, `#promo-status`)
- Client logic: `demo_app/app.js` (`applyPromo` sends `POST /api/apply-promo` and updates `#total`)
- Backend endpoint: `demo_app/server.py` (`CheckoutHandler.do_POST` -> `calculate_discounted_total` for `/api/apply-promo`)
- Expected behavior: Starting total `$100.00`; entering `SAVE20` and clicking **Apply Promo** applies a 20% discount and updates the total to `$80.00`.
