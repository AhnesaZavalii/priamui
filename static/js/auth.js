document.querySelectorAll("[data-password-toggle]").forEach((button) => {
    const input = document.getElementById(button.getAttribute("aria-controls"));
    const showIcon = button.querySelector("[data-show-icon]");
    const hideIcon = button.querySelector("[data-hide-icon]");

    button.hidden = false;
    button.addEventListener("click", () => {
        const visible = input.type === "password";
        input.type = visible ? "text" : "password";
        button.setAttribute("aria-label", visible ? "Приховати пароль" : "Показати пароль");
        showIcon.hidden = visible;
        hideIcon.hidden = !visible;
    });
});

document.querySelectorAll("[data-password-strength]").forEach((indicator) => {
    const input = document.getElementById(indicator.dataset.passwordStrength);
    const meter = indicator.querySelector("meter");
    const label = indicator.querySelector("[role='status']");
    const ratings = ["", "Слабкий пароль", "Середній пароль", "Надійний пароль"];

    function updateStrength() {
        const password = input.value;
        const length = Array.from(password).length;
        const varied = /\p{L}/u.test(password) && /[^\p{L}\s]/u.test(password);
        let rating = 1;
        if (length >= 12) {
            rating = 2;
        }
        if (length >= 16 || (length >= 12 && varied)) {
            rating = 3;
        }
        indicator.hidden = length === 0;
        meter.value = length === 0 ? 0 : rating;
        if (label.textContent !== ratings[meter.value]) {
            label.textContent = ratings[meter.value];
        }
    }

    input.addEventListener("input", updateStrength);
    updateStrength();
});

const resendButton = document.querySelector("[data-resend-seconds]");
if (resendButton && Number(resendButton.dataset.resendSeconds) > 0) {
    const countdown = document.getElementById("resend-wait");
    const seconds = countdown.querySelector("[data-resend-time]");
    const status = document.querySelector("[data-resend-status]");
    const deadline = Date.now() + Number(resendButton.dataset.resendSeconds) * 1000;

    function updateCountdown() {
        const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
        resendButton.disabled = remaining > 0;
        countdown.hidden = remaining === 0;
        seconds.textContent = remaining;
        if (remaining > 0) {
            window.setTimeout(updateCountdown, 250);
        } else {
            status.textContent = "Тепер можна надіслати лист повторно.";
        }
    }

    updateCountdown();
}
