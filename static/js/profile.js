// Профіль: вікна зміни даних відкриваються кнопками, закриваються плавно.
(function () {
    const CLOSE_MS = 220;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");

    function close(dialog) {
        if (!dialog.open || dialog.classList.contains("is-closing")) return;
        if (reduced.matches) { dialog.close(); return; }
        dialog.classList.add("is-closing");
        setTimeout(() => { dialog.classList.remove("is-closing"); dialog.close(); }, CLOSE_MS);
    }

    function open(dialog, opener) {
        dialog.showModal();
        dialog.opener = opener || null;
        dialog.querySelector("input:not([type=hidden])")?.focus();
    }

    document.querySelectorAll("[data-open]").forEach((button) => {
        if (button.tagName !== "BUTTON") return;
        button.addEventListener("click", () => open(document.getElementById(button.dataset.open), button));
    });

    document.querySelectorAll(".profile-dialog").forEach((dialog) => {
        dialog.querySelectorAll("[data-close]").forEach((button) => button.addEventListener("click", () => close(dialog)));
        dialog.addEventListener("click", (event) => { if (event.target === dialog) close(dialog); });
        // Esc теж закриває плавно.
        dialog.addEventListener("cancel", (event) => { event.preventDefault(); close(dialog); });
        dialog.addEventListener("close", () => {
            dialog.querySelectorAll("input[type=password]").forEach((input) => { input.value = ""; });
            dialog.opener?.focus();
        });
        // Після помилки сервера відкриваємо те саме вікно з повідомленням.
        if (dialog.hasAttribute("data-open")) dialog.showModal();
    });

    // Фото: обрізаємо до квадрата 256 px і стискаємо в JPEG ще в браузері, на сервер іде невеликий файл.
    const fileInput = document.getElementById("avatar-file");
    if (fileInput) {
        const dialog = document.getElementById("dialog-avatar");
        const preview = dialog.querySelector("[data-preview]");
        const error = dialog.querySelector("[data-avatar-error]");
        const submit = dialog.querySelector("button[type=submit]:not([formaction])");
        const SIZE = 256;
        submit.disabled = true;

        const fail = (text) => { error.textContent = text; error.hidden = false; submit.disabled = true; };

        fileInput.addEventListener("change", async () => {
            const file = fileInput.files[0];
            error.hidden = true;
            if (!file) return;
            if (!/^image\/(jpeg|png|webp)$/.test(file.type)) { fileInput.value = ""; fail("Підтримуються лише зображення JPEG, PNG або WebP."); return; }
            if (file.size > 15 * 1024 * 1024) { fileInput.value = ""; fail("Фото завелике. Оберіть менше зображення."); return; }
            try {
                const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
                const side = Math.min(bitmap.width, bitmap.height);
                const canvas = document.createElement("canvas");
                canvas.width = canvas.height = SIZE;
                canvas.getContext("2d").drawImage(bitmap, (bitmap.width - side) / 2, (bitmap.height - side) / 2, side, side, 0, 0, SIZE, SIZE);
                const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.9));
                if (!blob) throw new Error();
                const transfer = new DataTransfer();
                transfer.items.add(new File([blob], "avatar.jpg", { type: "image/jpeg" }));
                fileInput.files = transfer.files;
                const image = document.createElement("img");
                image.alt = "";
                image.src = canvas.toDataURL("image/jpeg", 0.9);
                preview.replaceChildren(image);
                submit.disabled = false;
            } catch {
                fileInput.value = "";
                fail("Не вдалося прочитати це зображення. Оберіть інше фото.");
            }
        });
    }
})();
