import { setupPopupDismissal } from "./popup-motion.js";

export function setupCurrencyPicker(form) {
    const field = form.querySelector("[data-currency]");
    const select = field.querySelector("select");
    const trigger = field.querySelector("button");
    const label = field.querySelector("label");
    const display = field.querySelector("#currency_value");
    const popup = field.querySelector(".currency-popup");
    const choices = Array.from(popup.querySelectorAll('[role="option"]'));
    const motion = setupPopupDismissal(popup, () => { popup.hidden = true; });
    let expanded = false;
    let active = -1;

    function syncSelection() {
        const selected = choices.find((option) => option.dataset.value === select.value);
        display.textContent = selected?.dataset.caption ?? "";
        for (const option of choices) option.setAttribute("aria-selected", String(option === selected));
    }

    function highlight(index) {
        active = Math.max(0, Math.min(choices.length - 1, index));
        for (const [position, option] of choices.entries()) option.classList.toggle("is-active", position === active);
        trigger.setAttribute("aria-activedescendant", choices[active].id);
        const item = choices[active];
        if (item.offsetTop < popup.scrollTop) popup.scrollTop = item.offsetTop;
        else if (item.offsetTop + item.offsetHeight > popup.scrollTop + popup.clientHeight) {
            popup.scrollTop = item.offsetTop + item.offsetHeight - popup.clientHeight;
        }
    }

    function open(index = select.selectedIndex) {
        motion.reset();
        popup.hidden = false;
        expanded = true;
        trigger.setAttribute("aria-expanded", "true");
        highlight(index);
    }

    function close(immediate = false) {
        if (!expanded && !immediate) return;
        expanded = false;
        trigger.setAttribute("aria-expanded", "false");
        trigger.removeAttribute("aria-activedescendant");
        if (immediate) {
            motion.reset();
            popup.hidden = true;
        } else {
            motion.dismiss();
        }
    }

    function choose(option) {
        select.value = option.dataset.value;
        select.dispatchEvent(new Event("change", { bubbles: true }));
        trigger.focus({ preventScroll: true });
        close();
    }

    trigger.addEventListener("click", () => { if (expanded) close(); else open(); });
    trigger.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && expanded) {
            event.preventDefault();
            event.stopPropagation();
            close();
        } else if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            if (expanded) choose(choices[active]);
            else open();
        } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            if (expanded) highlight(active + (event.key === "ArrowDown" ? 1 : -1));
            else open();
        } else if (expanded && (event.key === "Home" || event.key === "End")) {
            event.preventDefault();
            highlight(event.key === "Home" ? 0 : choices.length - 1);
        }
    });
    popup.addEventListener("mousedown", (event) => event.preventDefault());
    popup.addEventListener("click", (event) => {
        const option = event.target.closest("[data-value]");
        if (option && expanded) choose(option);
    });

    document.addEventListener("pointerdown", (event) => { if (!field.contains(event.target)) close(); });
    document.addEventListener("focusin", (event) => { if (!field.contains(event.target)) close(); });
    select.addEventListener("change", syncSelection);
    window.addEventListener("pageshow", syncSelection);

    syncSelection();
    select.hidden = true;
    label.htmlFor = trigger.id;
    trigger.hidden = false;
    return { trigger, close };
}
