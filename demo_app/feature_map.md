# Feature map: demo shop

## Promo code

The user enters a promo code at checkout and gets a lower total.

Ways in:
- Checkout page, route `/`: `#promo-code` shows without a click.

Elements:
- `#subtotal`: the price before the discount.
- `#total`: the price to pay. It starts at "$100.00".
- `#promo-code`: the text box for the code.
- `#apply-promo`: the button "Apply Promo".
- `#promo-status`: where the result or an error appears.

Expected behavior: the user types SAVE20 and clicks `#apply-promo`. The page takes 20% off, and `#total` shows "$80.00".

Needs: the shop's own server, which answers `POST /api/apply-promo`.

Source files:
- `index.html`: the page and its elements
- `app.js`: the function applyPromo, which sends the code and updates `#total`
- `server.py`: the function calculate_discounted_total, which works out the new total
