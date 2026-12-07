"use strict";

function bindDownloads(selectionFor) {
    const dialog = document.getElementById("export-dialog");
    const form = document.getElementById("export-form");
    const error = document.getElementById("export-error");
    const submit = form.querySelector("[type=submit]");
    const {format, separator, include_iso: iso} = form.elements;
    let selection;
    let request;

    document.querySelectorAll("[data-export]").forEach(button => button.addEventListener("click", () => {
        selection = selectionFor(button.dataset.export);
        if (!selection) return;
        document.getElementById("export-iso").hidden = !selection.light;
        error.textContent = "";
        dialog.showModal();
    }));
    format.addEventListener("change", () => { separator.disabled = format.value !== "csv"; });
    document.getElementById("cancel-export").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => request?.abort());

    form.addEventListener("submit", async event => {
        event.preventDefault();
        if (submit.disabled) return;
        error.textContent = "";
        submit.disabled = true;
        const controller = new AbortController();
        request = controller;
        try {
            const response = await fetch(selection.url, {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({
                    format: format.value, separator: separator.value,
                    include_iso: selection.light && iso.checked, selection: selection.values,
                }),
                signal: controller.signal,
            });
            if (!response.ok) throw new Error((await response.json()).error.message);
            const disposition = response.headers.get("Content-Disposition") || "";
            const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
            const plain = /filename="((?:[^"\\]|\\.)*)"|filename=([^;]+)/i.exec(disposition);
            const name = utf8 ? decodeURIComponent(utf8[1]) : (plain?.[1]?.replace(/\\(.)/g, "$1") ?? plain?.[2]);
            const blob = await response.blob();
            const link = document.createElement("a");
            const url = URL.createObjectURL(blob);
            link.href = url;
            link.download = name || `rt4.${format.value}`;
            link.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
            dialog.close();
        } catch (failure) {
            if (!controller.signal.aborted) error.textContent = failure.message;
        } finally {
            submit.disabled = false;
            request = null;
        }
    });
}
