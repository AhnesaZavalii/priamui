// Повноекранний шар очікування поверх поточної сторінки. Повідомлення змінюються за фактичним етапом
// планування (stage_code зі /status), без вигаданих відсотків і штучних затримок.

const MESSAGES = [
    "Знайомимося з містом…",
    "Шукаємо, куди варто завітати…",
    "Вже прокладаємо маршрут…",
    "Складаємо план вашої подорожі…",
];
// Етапи сервера → номер повідомлення. Пошук квитків і житла — це «прокладання маршруту».
const STAGE_MESSAGE = { queue: 0, places: 1, flights: 2, ground: 2, hotel: 2, schedule: 3 };
const POLL_MS = 1500;
const FINAL = ["completed", "partial", "failed"];

function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
}

function buildOverlay() {
    const overlay = element("div", "loading-overlay");
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.setAttribute("aria-labelledby", "loading-message");
    const logo = element("img", "loading-logo");
    logo.src = document.querySelector(".planner-brand img")?.src ?? "/static/images/logo.svg";
    logo.alt = "Priamui";

    const scene = element("div", "loading-scene");
    scene.setAttribute("aria-hidden", "true");
    scene.innerHTML = `
        <svg viewBox="0 0 420 180" width="420" height="180" focusable="false">
            <path class="loading-trail" d="M10 150 C 90 20, 190 210, 290 80 S 390 40, 410 20"></path>
        </svg>
        <span class="loading-plane"></span>`;

    const message = element("p", "loading-message", MESSAGES[0]);
    message.id = "loading-message";
    message.setAttribute("role", "status");
    message.setAttribute("aria-live", "polite");
    const note = element("p", "loading-note");
    note.hidden = true;

    const problem = element("div", "loading-problem");
    problem.hidden = true;
    problem.append(element("p", "loading-problem-text"), element("div", "loading-actions"));

    overlay.append(logo, scene, message, note, problem);
    return { overlay, message, note, problem };
}

export function showLoading(options) {
    const { statusUrl, resultUrl, retryUrl, listUrl, csrf } = options;
    const { overlay, message, note, problem } = buildOverlay();
    const page = document.querySelector("main");
    document.body.append(overlay);
    page?.setAttribute("inert", "");
    requestAnimationFrame(() => overlay.classList.add("is-visible"));

    let shown = 0;
    let failures = 0;
    let timer;
    let leaving = false;

    function show(index) {
        // Повідомлення йдуть лише вперед: не повертаємося до попереднього етапу.
        if (index <= shown && message.textContent) return;
        shown = index;
        message.classList.add("is-changing");
        setTimeout(() => {
            message.textContent = MESSAGES[index];
            message.classList.remove("is-changing");
        }, 220);
    }

    function leave() {
        if (leaving) return;
        leaving = true;
        overlay.classList.add("is-ready");
        window.location.replace(resultUrl);
    }

    function fail(text, attempt) {
        overlay.classList.add("has-problem");
        message.hidden = true;
        problem.hidden = false;
        problem.querySelector(".loading-problem-text").textContent = text;
        const actions = problem.querySelector(".loading-actions");
        actions.replaceChildren();
        if (retryUrl && csrf) {
            const form = element("form");
            form.method = "post";
            form.action = retryUrl;
            for (const [name, value] of [["csrf_token", csrf], ["attempt", attempt ?? ""]]) {
                const input = element("input");
                input.type = "hidden";
                input.name = name;
                input.value = value;
                form.append(input);
            }
            const button = element("button", "planner-button primary", "Спробувати ще раз");
            button.type = "submit";
            form.append(button);
            actions.append(form);
        }
        if (listUrl) {
            const link = element("a", "planner-button secondary", "До моїх подорожей");
            link.href = listUrl;
            actions.append(link);
        }
        problem.querySelector("a, button")?.focus();
    }

    async function poll() {
        try {
            const response = await fetch(statusUrl, { cache: "no-store", signal: AbortSignal.timeout?.(12000) });
            if (response.redirected) {
                window.location.replace(response.url);
                return;
            }
            if (response.status === 404) {
                fail("Ця подорож недоступна.");
                return;
            }
            if (!response.ok) throw new Error();
            const data = await response.json();
            failures = 0;
            note.hidden = true;
            if (FINAL.includes(data.status)) {
                // Помилка без збереженого плану показується тут. З попереднім планом відкриваємо результат.
                if (data.status === "failed" && !data.saved) fail(data.stage, data.attempt);
                else leave();
                return;
            }
            if (data.stage_code in STAGE_MESSAGE) show(STAGE_MESSAGE[data.stage_code]);
        } catch {
            failures += 1;
            if (failures >= 2) {
                note.textContent = "Перевіряємо з’єднання. Спробуємо ще раз.";
                note.hidden = false;
            }
        }
        timer = setTimeout(poll, failures ? 5000 : POLL_MS);
    }

    window.addEventListener("pagehide", () => clearTimeout(timer));
    poll();
    return { overlay };
}
