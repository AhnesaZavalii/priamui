const DAY = 86_400_000;
const LAST_DATE = "9999-12-31";
const monthFormat = new Intl.DateTimeFormat("uk-UA", { month: "long", year: "numeric", timeZone: "UTC" });
const dayFormat = new Intl.DateTimeFormat("uk-UA", { dateStyle: "full", timeZone: "UTC" });
const valueFormat = new Intl.DateTimeFormat("uk-UA", { dateStyle: "medium", timeZone: "UTC" });
const plural = new Intl.PluralRules("uk-UA");

function utcDate(iso) {
    return Date.parse(`${iso}T00:00:00Z`);
}

function isoDate(time) {
    return new Date(time).toISOString().slice(0, 10);
}

function monthStart(time) {
    const date = new Date(time);
    date.setUTCDate(1);
    return date.getTime();
}

function weekday(time) {
    return (new Date(time).getUTCDay() + 6) % 7;
}

export function moveMonth(time, offset) {
    const originalDay = new Date(time).getUTCDate();
    const date = new Date(monthStart(time));
    date.setUTCMonth(date.getUTCMonth() + offset + 1, 0);
    date.setUTCDate(Math.min(originalDay, date.getUTCDate()));
    return date.getTime();
}

export function calendarMonth(time) {
    const first = monthStart(time);
    const last = moveMonth(first, 1);
    const firstWeekday = weekday(first);
    return Array.from({ length: 42 }, (_, index) => {
        const day = first + (index - firstWeekday) * DAY;
        return day < first || day >= last ? null : day;
    });
}

export function endDateLimit(start, maxDays) {
    const first = utcDate(start);
    return Number.isFinite(first)
        ? isoDate(Math.min(utcDate(LAST_DATE), first + (maxDays - 1) * DAY))
        : LAST_DATE;
}

export function travelDays(start, end) {
    return (utcDate(end) - utcDate(start)) / DAY + 1;
}

export function durationText(days) {
    const nights = days - 1;
    const dayWord = { one: "день", few: "дні", many: "днів" }[plural.select(days)] ?? "дня";
    const nightWord = { one: "ніч", few: "ночі", many: "ночей" }[plural.select(nights)] ?? "ночі";
    return `${days} ${dayWord}, ${nights} ${nightWord}`;
}

export function setupTripCalendar(form, maxDays) {
    const root = form.querySelector("[data-calendar]");
    const popup = root.querySelector(".calendar-popup");
    const instruction = root.querySelector("[data-calendar-instruction]");
    const heading = root.querySelector("[data-calendar-month]");
    const grid = root.querySelector("[data-calendar-days]");
    const fields = [form.elements.start_date, form.elements.end_date];
    const buttons = Array.from(root.querySelectorAll("[data-calendar-date]"));
    const today = utcDate(form.dataset.today);
    let activeIndex = null;
    let activeDate = today;

    function bounds() {
        if (activeIndex === 1 && fields[0].validity.valid) {
            return [utcDate(fields[0].value), utcDate(endDateLimit(fields[0].value, maxDays))];
        }
        return [today, utcDate(LAST_DATE)];
    }

    function clamp(time) {
        const [min, max] = bounds();
        return Math.max(min, Math.min(max, time));
    }

    function syncLabels() {
        for (const [index, button] of buttons.entries()) {
            const field = fields[index];
            const time = utcDate(field.value);
            const label = button.querySelector("span");
            button.disabled = index === 1 && !fields[0].validity.valid;
            label.textContent = Number.isFinite(time) ? valueFormat.format(time)
                : button.disabled ? "Спочатку виберіть початок" : "Виберіть дату";
            label.classList.toggle("calendar-placeholder", !Number.isFinite(time));
        }
    }

    function close(restoreFocus = false) {
        if (activeIndex === null) return;
        const button = buttons[activeIndex];
        popup.hidden = true;
        activeIndex = null;
        button.setAttribute("aria-expanded", "false");
        if (restoreFocus) button.focus({ preventScroll: true });
    }

    function render(focusDay = false) {
        const [min, max] = bounds();
        const first = utcDate(fields[0].value);
        const last = utcDate(fields[1].value);
        const month = monthFormat.format(activeDate);
        if (heading.textContent !== month) heading.textContent = month;

        for (const button of root.querySelectorAll("[data-month-offset]")) {
            const target = monthStart(moveMonth(activeDate, Number(button.dataset.monthOffset)));
            button.disabled = target < monthStart(min) || target > monthStart(max);
        }

        const days = calendarMonth(activeDate);
        const rows = [];
        for (let index = 0; index < days.length; index += 7) {
            const row = document.createElement("tr");
            for (const time of days.slice(index, index + 7)) {
                const cell = document.createElement("td");
                if (time !== null) {
                    const selected = time === first || time === last;
                    const inRange = first < time && time < last;
                    const button = document.createElement("button");
                    button.type = "button";
                    button.dataset.date = isoDate(time);
                    button.textContent = new Date(time).getUTCDate();
                    button.setAttribute("aria-label", dayFormat.format(time));
                    cell.setAttribute("aria-selected", String(selected || inRange));
                    if (time === today) button.setAttribute("aria-current", "date");
                    button.disabled = time < min || time > max;
                    button.tabIndex = time === activeDate ? 0 : -1;
                    cell.classList.toggle("calendar-in-range", inRange);
                    cell.classList.toggle("calendar-selected", selected);
                    cell.append(button);
                }
                row.append(cell);
            }
            rows.push(row);
        }
        grid.replaceChildren(...rows);
        if (focusDay) grid.querySelector('[tabindex="0"]')?.focus({ preventScroll: true });
    }

    function open(index) {
        close();
        activeIndex = index;
        const current = utcDate(fields[index].value);
        activeDate = clamp(Number.isFinite(current) ? current : bounds()[0]);
        instruction.textContent = index === 0 ? "Виберіть дату початку" : "Виберіть дату завершення";
        popup.classList.toggle("calendar-align-end", index === 1);
        popup.hidden = false;
        buttons[index].setAttribute("aria-expanded", "true");
        render(true);
        popup.scrollIntoView({ block: "nearest" });
    }

    function selectDate(iso) {
        const field = fields[activeIndex];
        field.value = iso;
        if (activeIndex === 0 && fields[1].value &&
                (fields[1].value < iso || fields[1].value > endDateLimit(iso, maxDays))) {
            fields[1].value = "";
            fields[1].dispatchEvent(new Event("input", { bubbles: true }));
        }
        field.dispatchEvent(new Event("input", { bubbles: true }));
        close(true);
    }

    for (const [index, button] of buttons.entries()) {
        const field = fields[index];
        root.querySelector(`label[for="${field.id}"]`).htmlFor = button.id;
        button.addEventListener("click", () => {
            if (activeIndex === index) close();
            else open(index);
        });
        field.addEventListener("input", syncLabels);
        field.hidden = true;
        button.hidden = false;
    }

    popup.addEventListener("click", (event) => {
        const dayButton = event.target.closest("[data-date]");
        const navigation = event.target.closest("[data-month-offset]");
        if (dayButton && !dayButton.disabled) {
            selectDate(dayButton.dataset.date);
        } else if (navigation && !navigation.disabled) {
            activeDate = clamp(moveMonth(activeDate, Number(navigation.dataset.monthOffset)));
            render();
            if (navigation.disabled) grid.querySelector('[tabindex="0"]')?.focus({ preventScroll: true });
        }
    });

    root.addEventListener("keydown", (event) => {
        if (activeIndex === null) return;
        if (event.key === "Escape") {
            event.preventDefault();
            close(true);
            return;
        }
        const dayButton = event.target.closest("[data-date]");
        if (!dayButton) return;
        if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            if (!dayButton.disabled) selectDate(dayButton.dataset.date);
            return;
        }
        const current = utcDate(dayButton.dataset.date);
        const direction = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
        let next;
        if (Object.hasOwn(direction, event.key)) {
            next = current + direction[event.key] * DAY;
        } else if (event.key === "Home" || event.key === "End") {
            next = current + ((event.key === "Home" ? 0 : 6) - weekday(current)) * DAY;
        } else if (event.key === "PageUp" || event.key === "PageDown") {
            next = moveMonth(current, (event.key === "PageUp" ? -1 : 1) * (event.shiftKey ? 12 : 1));
        } else {
            return;
        }
        event.preventDefault();
        activeDate = clamp(next);
        render(true);
    });

    document.addEventListener("pointerdown", (event) => {
        if (!root.contains(event.target)) close();
    });
    document.addEventListener("focusin", (event) => {
        if (!root.contains(event.target)) close();
    });

    syncLabels();
    return { buttons, close };
}
