const subtotalValue = 100.0;
const promoInput = document.getElementById("promo-code");
const applyButton = document.getElementById("apply-promo");
const totalEl = document.getElementById("total");
const statusEl = document.getElementById("promo-status");

async function applyPromo() {
  const code = promoInput.value.trim();
  statusEl.textContent = "";

  try {
    const response = await fetch("/api/apply-promo", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code, subtotal: subtotalValue }),
    });

    if (!response.ok) {
      const errorMessage = `Promo request failed with status ${response.status}`;
      console.error(errorMessage);
      statusEl.textContent = "Unable to apply promo code. Please try again.";
      return;
    }

    const data = await response.json();
    totalEl.textContent = `$${Number(data.total).toFixed(2)}`;
    statusEl.textContent = "Promo applied.";
  } catch (err) {
    console.error("Promo request error:", err);
    statusEl.textContent = "Unable to apply promo code. Please try again.";
  }
}

applyButton.addEventListener("click", applyPromo);
