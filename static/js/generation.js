// Сторінка стану подорожі (оновлення сторінки під час планування): той самий шар очікування.
import { showLoading } from "./loading.js";

const stage = document.querySelector("[data-status-url]");
if (stage) {
    showLoading({
        statusUrl: stage.dataset.statusUrl, resultUrl: stage.dataset.resultUrl, retryUrl: stage.dataset.retryUrl,
        listUrl: stage.dataset.listUrl, csrf: stage.dataset.csrf,
    });
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) window.location.reload();
    });
}
