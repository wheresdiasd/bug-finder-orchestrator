// Planted bug for verify-bug-finder: clicking join-btn fails to open join-dialog.
const joinBtn = document.querySelector('[data-testid="join-btn"]');
const joinDialog = document.querySelector('[data-testid="join-dialog"]');

if (joinBtn && joinDialog) {
  joinBtn.addEventListener("click", () => {
    // Bug: joinDialog.hidden = false is missing, so join-dialog never opens.
  });
}
