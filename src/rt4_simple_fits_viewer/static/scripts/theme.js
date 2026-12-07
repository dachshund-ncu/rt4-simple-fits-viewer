"use strict";

(() => {
    const key = "rt4-viewer-theme";
    const root = document.documentElement;
    try {
        if (localStorage.getItem(key) === "light") root.dataset.theme = "light";
    } catch { /* The theme is usable when browser storage is unavailable. */ }

    document.addEventListener("DOMContentLoaded", () => {
        const select = document.getElementById("theme-select");
        select.value = root.dataset.theme;
        select.addEventListener("change", () => {
            root.dataset.theme = select.value;
            try { localStorage.setItem(key, select.value); } catch { /* Storage is optional. */ }
            document.dispatchEvent(new Event("viewer-theme"));
        });
    });
})();
