import { setupLocationPickers } from "./location-picker.js";
import { durationText, endDateLimit, setupTripCalendar, travelDays } from "./trip-calendar.js";
import { setupCurrencyPicker } from "./currency-picker.js";
import { setupPopupDismissal } from "./popup-motion.js";
import { showLoading } from "./loading.js";

const profile = document.querySelector(".planner-profile");
if (profile) {
    const trigger = profile.querySelector("summary");
    const popup = profile.querySelector(".profile-menu");
    const motion = setupPopupDismissal(popup, () => { profile.open = false; });

    trigger.addEventListener("click", (event) => {
        event.preventDefault();
        if (profile.open && !popup.inert) motion.dismiss();
        else {
            motion.reset();
            profile.open = true;
        }
    });
    function closeOutside(event) {
        if (profile.open && !profile.contains(event.target)) motion.dismiss();
    }
    document.addEventListener("pointerdown", closeOutside);
    document.addEventListener("focusin", closeOutside);
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && profile.open) {
            event.preventDefault();
            trigger.focus({ preventScroll: true });
            motion.dismiss();
        }
    });
}

const form = document.getElementById("trip-form");
if (form) setupPlanner(form);

function setupPlanner(form) {
    const pickers = setupLocationPickers(form);
    const currency = setupCurrencyPicker(form);
    const panels = Array.from(form.querySelectorAll("[data-step]"));
    const steps = Array.from(form.querySelectorAll(".planner-steps li"));
    const progress = form.querySelector(".planner-progress span");
    const feedback = form.querySelector("[data-feedback]");
    const submit = form.querySelector("[data-submit]");
    const maxTravelers = Number(form.dataset.maxTravelers);
    const maxDays = Number(form.dataset.maxDays);
    const start = form.elements.start_date;
    const end = form.elements.end_date;
    const adults = form.elements.adults;
    const children = form.elements.children;
    const ageFieldset = form.querySelector("[data-child-fields]");
    const ages = form.querySelector("[data-ages]");
    const ageInputs = [];
    const needsAccommodation = form.elements.need_accommodation;
    const needsTransport = form.elements.need_transport;
    const accommodation = form.querySelector("[data-accommodation]");
    const transport = form.querySelector("[data-transport]");
    const accommodationHint = document.getElementById("need_accommodation_hint");
    const budget = form.elements.budget;
    const calendar = setupTripCalendar(form, maxDays);
    const submitLabel = submit.firstChild.textContent;
    let step = 0;
    let saving = false;

    function showStep(index) {
        const top = form.getBoundingClientRect().top;
        step = index;
        for (const panel of panels) panel.classList.add("motion-step");
        panels.forEach((panel, position) => { panel.hidden = position !== index; });
        steps.forEach((item, position) => {
            if (position === index) item.setAttribute("aria-current", "step");
            else item.removeAttribute("aria-current");
        });
        progress.style.setProperty("--progress", `${(index + 1) * 100 / panels.length}%`);
        for (const picker of pickers.values()) picker.close();
        currency.close(true);
        calendar.close();
        panels[index].querySelector("h2").focus({ preventScroll: true });
        if (top < 0 || top >= window.innerHeight) {
            const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
            form.scrollIntoView({ block: "start", behavior: reducedMotion ? "instant" : "smooth" });
        }
    }

    function duration() {
        if (!start.value || !end.value) return 0;
        return travelDays(start.value, end.value);
    }

    function updateDetails() {
        const oneDay = duration() === 1;
        needsAccommodation.disabled = oneDay;
        needsAccommodation.setAttribute("aria-describedby", "need_accommodation_hint need_accommodation_error");
        accommodationHint.hidden = !oneDay;
        accommodation.hidden = accommodation.disabled = oneDay || !needsAccommodation.checked;
        transport.hidden = transport.disabled = !needsTransport.checked;
    }

    function updateDates() {
        end.min = start.value || form.dataset.today;
        end.max = endDateLimit(start.value, maxDays);
        const days = duration();
        const output = form.querySelector("[data-duration]");
        output.textContent = days >= 1 && days <= maxDays
            ? durationText(days)
            : "Оберіть дати подорожі";
        updateDetails();
    }

    function count(input) {
        return Number.isInteger(input.valueAsNumber) ? input.valueAsNumber : Number(input.min);
    }

    function createAge(index) {
        const field = document.createElement("div");
        field.className = "planner-field";
        const input = document.createElement("input");
        input.id = `child_age_${index + 1}`;
        input.name = "child_ages";
        input.type = "number";
        input.inputMode = "numeric";
        input.min = 0;
        input.max = 17;
        input.step = 1;
        input.required = true;
        input.setAttribute("aria-describedby", "child_ages_error");
        const label = document.createElement("label");
        label.htmlFor = input.id;
        label.textContent = `Дитина ${index + 1} · вік`;
        field.append(label, input);
        return field;
    }

    function updateCounts() {
        adults.max = Math.max(1, maxTravelers - Math.max(0, count(children)));
        children.max = Math.max(0, maxTravelers - Math.max(1, count(adults)));
        for (const input of [adults, children]) {
            const buttons = input.parentElement.querySelectorAll("[data-count]");
            buttons[0].disabled = count(input) <= Number(input.min);
            buttons[1].disabled = count(input) >= Number(input.max);
        }

        const total = Math.max(0, Math.min(maxTravelers - 1, count(children)));
        if (ages.children.length !== total) {
            for (let index = ageInputs.length; index < total; index++) ageInputs.push(createAge(index));
            ages.replaceChildren(...ageInputs.slice(0, total));
        }
        ageFieldset.hidden = total === 0;
    }

    function controls(name) {
        if (pickers.has(name)) return [pickers.get(name).input];
        if (name === "currency") return [currency.trigger];
        if (name === "start_date" || name === "end_date") {
            return [calendar.buttons[name === "start_date" ? 0 : 1]];
        }
        return Array.from(form.querySelectorAll(`[name="${name}"]:not([type="hidden"])`));
    }

    function errorTargets() {
        return Array.from(form.querySelectorAll("[data-error]"));
    }

    function clearErrors() {
        feedback.hidden = true;
        for (const target of errorTargets()) {
            target.hidden = true;
            target.textContent = "";
            for (const element of controls(target.dataset.error)) element.removeAttribute("aria-invalid");
        }
    }

    function showErrors(errors) {
        clearErrors();
        const targets = errorTargets().filter((target) => Object.hasOwn(errors, target.dataset.error));
        if (targets.length) {
            const index = panels.indexOf(targets[0].closest("[data-step]"));
            if (index !== step) showStep(index);
            for (const target of targets) {
                target.textContent = errors[target.dataset.error].join(" ");
                target.hidden = false;
                for (const element of controls(target.dataset.error)) element.setAttribute("aria-invalid", "true");
            }
            const first = controls(targets[0].dataset.error).find((element) => !element.matches(":disabled"));
            if (first) first.focus();
            else panels[step].querySelector("h2").focus();
        } else {
            feedback.textContent = errors.form?.join(" ") ??
                "Не вдалося зберегти подорож. Оновіть сторінку, якщо сеанс завершився.";
            feedback.hidden = false;
            feedback.focus();
        }
    }

    function validatePanel(index) {
        const errors = {};
        const requireLocation = (name, message) => {
            const { value } = pickers.get(name);
            if (!value.value) errors[name] = [message];
        };

        if (index === 0) {
            requireLocation("country_id", "Виберіть країну зі списку.");
            requireLocation("city_id", "Виберіть місто зі списку.");
            if (!start.validity.valid) errors.start_date = ["Вкажіть дату, не раніше сьогодні."];
            if (!end.validity.valid || duration() < 1 || duration() > maxDays) {
                errors.end_date = [`Вкажіть дату завершення. Подорож може тривати від 1 до ${maxDays} днів.`];
            }
        } else if (index === 1) {
            if (!adults.validity.valid) errors.adults = [`Потрібен щонайменше один дорослий. Максимум у групі — ${maxTravelers}.`];
            if (!children.validity.valid) errors.children = [`Вкажіть кількість дітей. Максимум у групі — ${maxTravelers}.`];
            if (Array.from(ages.querySelectorAll("input")).some((input) => !input.validity.valid)) {
                errors.child_ages = ["Вкажіть вік від 0 до 17 років для кожної дитини."];
            }
        } else {
            const amount = budget.value.trim().replace(",", ".");
            if (!/^\d{1,10}(?:\.\d{1,2})?$/.test(amount) || Number(amount) <= 0) {
                errors.budget = ["Вкажіть додатний бюджет із точністю до двох знаків після коми."];
            }
            if (!form.elements.travel_pace.value) errors.travel_pace = ["Оберіть темп подорожі."];
            if (!accommodation.disabled && !form.elements.rooms_count.validity.valid) {
                errors.rooms_count = ["Вкажіть кількість кімнат від 1."];
            }
            if (!transport.disabled) {
                if (!transport.querySelector('input[name="transport_types"]:checked')) {
                    errors.transport_types = ["Виберіть щонайменше один вид транспорту."];
                }
                requireLocation("departure_country_id", "Виберіть країну відправлення зі списку.");
                requireLocation("departure_city_id", "Виберіть місто відправлення зі списку.");
            }
        }
        return errors;
    }

    async function save() {
        if (saving) return;
        for (let index = 0; index < panels.length; index++) {
            const errors = validatePanel(index);
            if (Object.keys(errors).length) {
                showErrors(errors);
                return;
            }
        }

        saving = true;
        submit.disabled = true;
        clearErrors();
        submit.firstChild.textContent = "Зберігаємо… ";
        form.setAttribute("aria-busy", "true");
        const values = new FormData(form);
        values.set("budget", budget.value.trim().replace(",", "."));
        try {
            const response = await fetch(form.action, { method: "POST", body: values });
            if (response.redirected) {
                window.location.assign(response.url);
                return;
            }
            if (response.status === 400 && !response.headers.get("content-type")?.includes("application/json")) {
                showErrors({ form: ["Сеанс форми завершився. Оновіть сторінку й спробуйте ще раз."] });
            } else if (response.status === 400) {
                const data = await response.json();
                showErrors(data.errors);
            } else if (response.status === 201 || response.status === 200) {
                const data = await response.json();
                // Екран очікування відкривається поверх анкети. Адреса сторінки стану потрібна для перезавантаження.
                history.pushState(null, "", data.summary_url);
                showLoading({
                    statusUrl: data.status_url, resultUrl: data.result_url, retryUrl: data.retry_url,
                    listUrl: data.list_url, csrf: values.get("csrf_token"),
                });
                return;
            } else if (response.status === 409) {
                showErrors((await response.json()).errors);
            } else {
                showErrors({ form: ["Не вдалося зберегти подорож. Спробуйте ще раз."] });
            }
        } catch {
            showErrors({ form: ["З’єднання перервано. Перевірте підключення та спробуйте ще раз."] });
        }
        saving = false;
        submit.disabled = false;
        submit.firstChild.textContent = submitLabel;
        form.removeAttribute("aria-busy");
    }

    for (const date of [start, end]) date.addEventListener("input", updateDates);
    for (const input of [adults, children]) input.addEventListener("input", updateCounts);
    for (const toggle of [needsAccommodation, needsTransport]) toggle.addEventListener("change", updateDetails);

    form.addEventListener("click", (event) => {
        const button = event.target.closest("button");
        if (!button || saving) return;
        if (button.hasAttribute("data-next")) {
            const errors = validatePanel(step);
            if (Object.keys(errors).length) showErrors(errors);
            else { clearErrors(); showStep(step + 1); }
        } else if (button.hasAttribute("data-back")) {
            clearErrors();
            showStep(step - 1);
        } else if (button.hasAttribute("data-count")) {
            const input = button.parentElement.querySelector("input");
            input.value = Math.max(Number(input.min), Math.min(Number(input.max), count(input) + Number(button.dataset.count)));
            updateCounts();
        }
    });

    form.addEventListener("submit", (event) => {
        event.preventDefault();
        if (step < panels.length - 1) panels[step].querySelector("[data-next]").click();
        else save();
    });

    window.addEventListener("pageshow", (event) => {
        if (event.persisted && saving) {
            saving = false;
            submit.disabled = false;
            submit.firstChild.textContent = submitLabel;
            form.removeAttribute("aria-busy");
        }
    });

    updateDates();
    updateCounts();
    const edit = form.dataset.edit ? JSON.parse(form.dataset.edit) : null;
    if (edit) fillForm(edit);
    setupInterests(form, edit?.category_ids ?? []);

    // Редагування: форма заповнюється даними збереженої подорожі, далі діє та сама перевірка.
    function fillForm(data) {
        pickers.get("country_id").set(data.country);
        pickers.get("city_id").set(data.city);
        start.value = data.start_date;
        end.value = data.end_date;
        for (const date of [start, end]) date.dispatchEvent(new Event("input", { bubbles: true }));
        adults.value = data.adults;
        children.value = data.child_ages.length;
        updateCounts();
        ages.querySelectorAll("input").forEach((input, index) => { input.value = data.child_ages[index]; });
        form.elements.has_pets.checked = data.has_pets;
        budget.value = data.budget.replace(/\.00$/, "");
        form.elements.currency.value = data.currency;
        form.elements.currency.dispatchEvent(new Event("change", { bubbles: true }));
        for (const radio of form.elements.travel_pace) radio.checked = radio.value === data.travel_pace;
        needsAccommodation.checked = data.need_accommodation;
        form.elements.rooms_count.value = data.rooms_count;
        needsTransport.checked = data.transport_types.length > 0;
        for (const box of form.querySelectorAll('input[name="transport_types"]')) {
            box.checked = data.transport_types.includes(box.value);
        }
        if (data.departure_country) pickers.get("departure_country_id").set(data.departure_country);
        if (data.departure_city) pickers.get("departure_city_id").set(data.departure_city);
        updateDetails();
    }
}

function setupInterests(form, selectedIds = []) {
    const grid = form.querySelector("[data-interests]");
    const status = form.querySelector("[data-interests-status]");
    const retry = form.querySelector("[data-interests-retry]");
    // Назви та описи приходять з PostgreSQL. Тут лише іконки для seed-ідентифікаторів.
    const icons = ["landmark", "castle", "palette", "trees", "utensils", "ferris-wheel",
        "shopping-bag", "umbrella", "binoculars", "bike", "moon"];

    async function load() {
        status.textContent = "Завантажуємо інтереси…";
        retry.hidden = true;
        try {
            const response = await fetch(form.dataset.metadata, { headers: { Accept: "application/json" } });
            if (!response.ok || response.redirected) throw new Error();
            const { categories } = await response.json();
            for (const category of categories) {
                const label = document.createElement("label");
                label.className = "planner-option";
                const input = document.createElement("input");
                input.type = "checkbox";
                input.name = "category_ids";
                input.value = category.id;
                input.checked = selectedIds.includes(category.id);
                input.setAttribute("aria-describedby", "category_ids_error");
                const icon = document.createElement("span");
                icon.className = "planner-icon";
                icon.setAttribute("aria-hidden", "true");
                icon.style.setProperty("--icon", `url("${grid.dataset.iconTemplate.replace("ICON", icons[category.id - 1] ?? "map-pin")}")`);
                const title = document.createElement("strong");
                title.textContent = category.name;
                const description = document.createElement("small");
                description.textContent = category.description ?? "";
                label.append(input, icon, title, description);
                grid.append(label);
            }
            status.textContent = categories.length ? "" : "Інтереси поки недоступні.";
        } catch {
            status.textContent = "Не вдалося завантажити інтереси.";
            retry.hidden = false;
        }
    }

    retry.addEventListener("click", load);
    load();
}
