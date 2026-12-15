// «Мої подорожі»: підтвердження перед видаленням подорожі.
(function () {
    // Фото, яке не завантажилось, прибираємо: під ним лишається фірмовий градієнт картки.
    const drop = (image) => { image.remove(); };
    document.querySelectorAll(".trip-photo img").forEach((image) => {
        if (image.complete && image.naturalWidth === 0) drop(image);
        else image.addEventListener("error", () => drop(image), { once: true });
    });
    const dialog = document.getElementById("delete-dialog");
    if (!dialog) return;
    const form = document.getElementById("delete-form");
    const text = document.getElementById("delete-text");
    let opener = null;

    document.addEventListener("click", (event) => {
        const button = event.target.closest("[data-delete]");
        if (!button) return;
        opener = button;
        form.action = button.dataset.action;
        text.textContent = `Подорож до міста ${button.dataset.city}, її маршрут і витрати буде видалено без можливості відновлення.`;
        dialog.showModal();
    });
    dialog.querySelector("[data-cancel]").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
    dialog.addEventListener("close", () => opener?.focus());
})();
