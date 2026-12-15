export function setupLocationPickers(form) {
    const pickers = new Map();

    for (const field of form.querySelectorAll("[data-location]")) {
        const input = field.querySelector('[role="combobox"]');
        const value = field.querySelector('input[type="hidden"]');
        const popup = field.querySelector(".location-popup");
        const options = field.querySelector('[role="listbox"]');
        const status = field.querySelector('[role="status"]');
        const country = field.dataset.country;
        let results = [];
        let active = -1;
        let selected = null;
        let timer;
        let pending;

        function cancelSearch() {
            clearTimeout(timer);
            pending?.abort();
            pending = null;
        }

        function close() {
            cancelSearch();
            popup.hidden = true;
            input.setAttribute("aria-expanded", "false");
            input.removeAttribute("aria-activedescendant");
        }

        function notify() {
            value.dispatchEvent(new Event("change", { bubbles: true }));
        }

        function reset() {
            close();
            selected = null;
            value.value = "";
            input.value = "";
            input.disabled = Boolean(country && !pickers.get(country)?.value.value);
            input.placeholder = input.disabled ? "Спочатку виберіть країну" : input.dataset.searchPlaceholder;
            notify();
        }

        // Програмне вибір значення (редагування подорожі): без запиту до сервера й без скидання залежних полів.
        function set(item) {
            close();
            selected = item;
            value.value = item.id;
            input.value = item.name;
            input.disabled = false;
            input.placeholder = input.dataset.searchPlaceholder;
        }

        function activate(index) {
            if (!results.length) return;
            active = (index + results.length) % results.length;
            for (const [position, option] of Array.from(options.children).entries()) {
                const highlighted = position === active;
                option.classList.toggle("is-active", highlighted);
                option.setAttribute("aria-selected", String(highlighted));
            }
            const option = options.children[active];
            input.setAttribute("aria-activedescendant", option.id);
            option.scrollIntoView({ block: "nearest" });
        }

        function choose(index) {
            selected = results[index];
            value.value = selected.id;
            input.value = selected.caption ? `${selected.name} · ${selected.caption}` : selected.name;
            close();
            notify();
        }

        function render(items) {
            const nameCounts = new Map();
            for (const item of items) {
                nameCounts.set(item.name, (nameCounts.get(item.name) ?? 0) + 1);
            }
            results = items.map((item) => {
                let caption = item.code ?? "";
                if (country && nameCounts.get(item.name) > 1) {
                    const coordinates = [item.latitude, item.longitude];
                    caption = coordinates.every(Number.isFinite)
                        ? coordinates.map((coordinate) => coordinate.toLocaleString("uk", {
                            maximumFractionDigits: 6,
                        })).join(" / ")
                        : "";
                    const samePoint = items.some((other) => other.id !== item.id &&
                        other.name === item.name && other.latitude === item.latitude &&
                        other.longitude === item.longitude);
                    if (!caption || samePoint) {
                        caption = [caption, `№ ${item.id}`].filter(Boolean).join(" · ");
                    }
                }
                return { ...item, caption };
            });
            const elements = results.map((item, index) => {
                const option = document.createElement("li");
                option.id = `${options.id}-${index}`;
                option.setAttribute("role", "option");
                option.setAttribute("aria-selected", "false");
                option.dataset.index = index;
                option.append(item.name);
                if (item.caption) {
                    const small = document.createElement("small");
                    small.textContent = item.caption;
                    option.append(small);
                }
                return option;
            });
            options.replaceChildren(...elements);
            status.textContent = elements.length ? "" : "Нічого не знайдено. Спробуйте іншу назву.";
        }

        async function search() {
            const controller = new AbortController();
            pending = controller;
            const url = new URL(field.dataset.endpoint, window.location.origin);
            url.searchParams.set("q", selected?.name ?? input.value.trim());
            if (country) {
                url.searchParams.set("country_id", pickers.get(country).value.value);
            }
            try {
                const response = await fetch(url, {
                    signal: controller.signal, headers: { Accept: "application/json" },
                });
                if (!response.ok || response.redirected) throw new Error();
                const { results: items } = await response.json();
                if (pending === controller) render(items);
            } catch {
                if (pending === controller) status.textContent = "Не вдалося завантажити. Спробуйте пошук ще раз.";
            }
        }

        function open(delay = 0) {
            if (input.disabled) return;
            cancelSearch();
            active = -1;
            results = [];
            options.replaceChildren();
            status.textContent = "Завантажуємо…";
            popup.hidden = false;
            input.setAttribute("aria-expanded", "true");
            input.removeAttribute("aria-activedescendant");
            timer = setTimeout(search, delay);
        }

        input.addEventListener("focus", () => {
            if (input.getAttribute("aria-invalid") !== "true") open();
        });
        input.addEventListener("click", () => { if (popup.hidden) open(); });
        input.addEventListener("input", () => {
            if (selected) {
                selected = null;
                value.value = "";
                notify();
            }
            open(250);
        });
        input.addEventListener("keydown", (event) => {
            if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                event.preventDefault();
                if (popup.hidden) open();
                else if (event.key === "ArrowDown") activate(active + 1);
                else activate(active < 0 ? results.length - 1 : active - 1);
            } else if (event.key === "Enter" && !popup.hidden) {
                event.preventDefault();
                if (active >= 0) choose(active);
            } else if (event.key === "Escape" && !popup.hidden) {
                event.preventDefault();
                close();
            }
        });
        input.addEventListener("blur", () => close());
        options.addEventListener("mousedown", (event) => event.preventDefault());
        options.addEventListener("click", (event) => {
            const option = event.target.closest("[data-index]");
            if (option) choose(Number(option.dataset.index));
        });

        const parent = pickers.get(country);
        parent?.value.addEventListener("change", reset);
        pickers.set(value.name, { input, value, close, set });
    }

    return pickers;
}
