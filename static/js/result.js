// Сторінка результату: вкладки, перемикач днів, карта Leaflet і редагування маршруту.
(function () {
    const root = document.querySelector("[data-result]");
    if (!root) return;

    const state = { tab: "route", day: 1 };
    const tabs = [...root.querySelectorAll("[data-tab]")];
    const panels = [...root.querySelectorAll("[data-panel]")];
    const dayTabs = [...root.querySelectorAll("[data-day]")];
    const dayPanels = [...root.querySelectorAll("[data-day-panel]")];
    let mapView = null;

    function readHash() {
        const params = new URLSearchParams(location.hash.slice(1));
        const tab = params.get("tab");
        const day = Number(params.get("day"));
        if (tabs.some((item) => item.dataset.tab === tab)) state.tab = tab;
        if (dayTabs.some((item) => Number(item.dataset.day) === day)) state.day = day;
        else {
            // Без адреси відкриваємо перший день, у якому є місця (день прильоту може бути порожнім).
            const first = dayPanels.find((panel) => panel.querySelector(".visit-card"));
            if (first) state.day = Number(first.dataset.dayPanel);
        }
    }

    function writeHash() {
        history.replaceState(null, "", `#tab=${state.tab}&day=${state.day}`);
    }

    function select(items, isActive) {
        items.forEach((item) => {
            const active = isActive(item);
            item.setAttribute("aria-selected", active ? "true" : "false");
            item.tabIndex = active ? 0 : -1;
        });
    }

    function showTab(name, focus) {
        state.tab = name;
        select(tabs, (item) => item.dataset.tab === name);
        panels.forEach((panel) => { panel.hidden = panel.dataset.panel !== name; });
        if (focus) tabs.find((item) => item.dataset.tab === name).focus();
        if (name === "route" && mapView) mapView.refresh();
        writeHash();
    }

    function showDay(number, focus) {
        state.day = number;
        select(dayTabs, (item) => Number(item.dataset.day) === number);
        dayPanels.forEach((panel) => { panel.hidden = Number(panel.dataset.dayPanel) !== number; });
        if (focus) dayTabs.find((item) => Number(item.dataset.day) === number).focus();
        if (mapView) mapView.show(number);
        writeHash();
    }

    // Навігація стрілками за шаблоном WAI-ARIA tabs.
    function arrowKeys(items, current, move) {
        items.forEach((item, index) => item.addEventListener("keydown", (event) => {
            const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
            const target = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
                : step ? (index + step + items.length) % items.length : null;
            if (target === null) return;
            event.preventDefault();
            move(items[target]);
        }));
    }

    function node(tag, className, text) {
        const element = document.createElement(tag);
        if (className) element.className = className;
        if (text) element.textContent = text;
        return element;
    }

    // ---- Карта ----
    function setupMap() {
        const element = document.getElementById("route-map");
        const dataElement = document.getElementById("map-data");
        if (!element || !dataElement || !window.L) return null;
        const data = JSON.parse(dataElement.textContent);
        const map = L.map(element, { scrollWheelZoom: false }).setView([48.85, 2.35], 12);
        const failed = root.querySelector(".map-fail");
        const tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
            maxZoom: 19, attribution: "© <a href=\"https://www.openstreetmap.org/copyright\">OpenStreetMap</a>",
        }).addTo(map);
        let errors = 0;
        tiles.on("tileerror", () => { errors += 1; if (errors > 3 && failed) failed.hidden = false; });
        tiles.on("tileload", () => { errors = 0; if (failed) failed.hidden = true; });
        element.addEventListener("focusin", () => map.scrollWheelZoom.enable());
        element.addEventListener("focusout", () => map.scrollWheelZoom.disable());

        const layer = L.layerGroup().addTo(map);
        const markers = new Map();
        const empty = root.querySelector(".map-empty");

        function icon(label, extra) {
            return L.divIcon({ className: "", html: `<div class="map-pin ${extra || ""}">${label}</div>`,
                iconSize: [32, 32], iconAnchor: [16, 16], popupAnchor: [0, -16] });
        }

        function popup(item) {
            const box = node("div", "map-popup");
            if (item.image) {
                const image = node("img");
                image.src = item.image;
                image.alt = item.name;
                image.referrerPolicy = "no-referrer";
                image.addEventListener("error", () => image.remove());
                box.append(image);
            }
            box.append(node("strong", "", `${item.n}. ${item.name}`));
            const details = [item.time, item.category, item.price].filter(Boolean).join(" · ");
            if (details) box.append(node("span", "", details));
            if (item.website) {
                const link = node("a", "", "Офіційний сайт");
                link.href = item.website;
                link.target = "_blank";
                link.rel = "noopener noreferrer";
                box.append(link);
            }
            return box;
        }

        function show(number) {
            layer.clearLayers();
            markers.clear();
            const points = (data.days[number] || []).filter((item) => item.lat !== null && item.lon !== null);
            if (empty) empty.hidden = points.length > 0;
            const bounds = [];
            const path = [];
            points.forEach((item) => {
                const position = [Number(item.lat), Number(item.lon)];
                const marker = L.marker(position, { icon: icon(item.n), title: item.name, keyboard: true }).addTo(layer);
                marker.bindPopup(popup(item));
                markers.set(item.id, marker);
                bounds.push(position);
                path.push(position);
            });
            if (path.length > 1) {
                L.polyline(path, { color: "#A64A7B", weight: 3, opacity: .8, dashArray: "8 8" }).addTo(layer)
                    .bindTooltip("Схематичний маршрут", { sticky: true });
            }
            if (data.hotel && points.length) {
                const position = [Number(data.hotel.lat), Number(data.hotel.lon)];
                L.marker(position, { icon: icon("⌂", "hotel"), title: data.hotel.name }).addTo(layer)
                    .bindPopup(node("strong", "", `Житло: ${data.hotel.name}`));
                bounds.push(position);
            }
            if (bounds.length) map.fitBounds(bounds, { padding: [32, 32], maxZoom: 16 });
        }

        return {
            show,
            refresh() { map.invalidateSize(); show(state.day); },
            focus(id) {
                const marker = markers.get(id);
                if (!marker) return;
                map.flyTo(marker.getLatLng(), Math.max(map.getZoom(), 15), { duration: .6 });
                marker.openPopup();
            },
        };
    }

    // ---- Редагування ----
    const dialog = document.getElementById("edit-dialog");
    const title = document.getElementById("edit-title");
    const text = document.getElementById("edit-text");
    const options = document.getElementById("edit-options");
    const status = document.getElementById("edit-status");
    const confirm = document.getElementById("edit-confirm");

    function setStatus(message, error) {
        status.textContent = message;
        status.classList.toggle("error", Boolean(error));
    }

    async function send(body) {
        const response = await fetch(root.dataset.editUrl, {
            method: "POST", headers: { "X-CSRFToken": root.dataset.csrf }, body: new URLSearchParams(body),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || "Не вдалося зберегти зміни. Спробуйте ще раз.");
    }

    async function apply(body) {
        setStatus("Перераховуємо розклад і витрати…");
        confirm.disabled = true;
        options.querySelectorAll("button").forEach((button) => { button.disabled = true; });
        try {
            await send(body);
            writeHash();
            location.reload();
        } catch (error) {
            setStatus(error.message, true);
            confirm.disabled = false;
            options.querySelectorAll("button").forEach((button) => { button.disabled = false; });
        }
    }

    function openDialog(heading, description) {
        title.textContent = heading;
        text.textContent = description;
        options.replaceChildren();
        confirm.hidden = true;
        confirm.disabled = false;
        setStatus("");
        dialog.showModal();
    }

    function askRemove(placeId, name) {
        openDialog("Видалити місце?", `«${name}» буде прибрано з маршруту. Розклад дня, витрати та карта оновляться.`);
        confirm.hidden = false;
        confirm.onclick = () => apply({ action: "remove", place_id: placeId });
    }

    async function askReplace(placeId, name) {
        openDialog("Замінити місце", `Підбираємо варіанти замість «${name}» з урахуванням ваших інтересів, бюджету, відстані та годин роботи…`);
        try {
            const response = await fetch(`${root.dataset.alternativesUrl}?place_id=${encodeURIComponent(placeId)}`);
            const data = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(data.error || "Не вдалося підібрати варіанти.");
            if (!data.options.length) {
                text.textContent = "Підходящих варіантів для заміни не знайшлося. Можна видалити це місце.";
                return;
            }
            text.textContent = `Оберіть, що відвідати замість «${name}»:`;
            data.options.forEach((item) => {
                const button = node("button", "option-button");
                button.type = "button";
                button.append(node("strong", "", item.name));
                const price = item.price === null ? "ціну не підтверджено"
                    : (Number(item.price) === 0 ? "безкоштовно" : `${item.state === "відомо" ? "" : "≈ "}${Math.round(Number(item.price))} для групи`);
                button.append(node("small", "", [item.category, `початок ${item.start}`, price,
                    item.distance_km ? `${String(item.distance_km).replace(".", ",")} км від замінюваного місця` : ""]
                    .filter(Boolean).join(" · ")));
                button.addEventListener("click", () => apply({ action: "replace", place_id: placeId, replacement_id: item.id }));
                const entry = node("li");
                entry.append(button);
                options.append(entry);
            });
        } catch (error) {
            text.textContent = "";
            setStatus(error.message, true);
        }
    }

    root.addEventListener("click", (event) => {
        const edit = event.target.closest("[data-edit]");
        if (edit && root.dataset.editable === "true") {
            const { place, name } = edit.dataset;
            (edit.dataset.edit === "remove" ? askRemove : askReplace)(place, name);
            return;
        }
        const focus = event.target.closest("[data-focus-marker]");
        if (focus && mapView) {
            const target = document.getElementById("route-map");
            target.scrollIntoView({ behavior: "smooth", block: "center" });
            mapView.focus(Number(focus.dataset.focusMarker));
        }
    });

    // Фото, які не завантажились, прибираємо: під ними вже є заглушка або градієнт обкладинки.
    function dropBrokenImage(image) {
        const hero = image.closest(".result-hero");
        image.remove();
        if (hero) hero.classList.add("no-cover");
    }
    root.querySelectorAll(".visit-photo img, .hero-image").forEach((image) => {
        if (image.complete && image.naturalWidth === 0) dropBrokenImage(image);
    });
    root.addEventListener("error", (event) => {
        if (event.target.matches && event.target.matches(".visit-photo img, .hero-image")) dropBrokenImage(event.target);
    }, true);

    // ---- Запуск ----
    readHash();
    tabs.forEach((item) => item.addEventListener("click", () => showTab(item.dataset.tab)));
    dayTabs.forEach((item) => item.addEventListener("click", () => showDay(Number(item.dataset.day))));
    arrowKeys(tabs, null, (item) => showTab(item.dataset.tab, true));
    arrowKeys(dayTabs, null, (item) => showDay(Number(item.dataset.day), true));
    mapView = setupMap();
    showDay(state.day);
    showTab(state.tab);
    document.documentElement.dataset.resultReady = "true";
})();
