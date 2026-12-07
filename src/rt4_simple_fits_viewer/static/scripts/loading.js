"use strict";

(() => {
    const form = document.getElementById("upload-form");
    if (!form) return;
    const dialog = document.getElementById("dataset-loader");
    const input = document.getElementById("fits-input");
    const zone = document.getElementById("drop-zone");
    const selection = document.getElementById("selection");
    const list = document.getElementById("selected-files");
    const summary = document.getElementById("file-summary");
    const submit = document.getElementById("submit-files");
    const status = document.getElementById("upload-status");
    const progress = document.getElementById("upload-progress");
    const error = document.getElementById("upload-error");
    const maxFiles = Number(form.dataset.maxFiles ?? Infinity);
    const maxBytes = Number(form.dataset.maxBytes ?? Infinity);
    const pending = [];
    let busy = false;

    const size = bytes => bytes < 1024 ? `${bytes} B` :
        bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KiB` : `${(bytes / 1048576).toFixed(1)} MiB`;

    function showError(message) {
        error.textContent = message;
        error.hidden = !message;
    }

    function renderSelection() {
        const bytes = pending.reduce((total, file) => total + file.size, 0);
        const tooManyFiles = pending.length > maxFiles;
        const tooManyBytes = bytes > maxBytes;
        list.replaceChildren();
        selection.hidden = pending.length === 0;
        summary.textContent = `${pending.length} selected · ${size(bytes)}`;
        for (const [index, file] of pending.entries()) {
            const row = document.createElement("li");
            const name = document.createElement("span");
            const fileSize = document.createElement("span");
            const remove = document.createElement("button");
            name.textContent = file.name;
            name.title = file.name;
            fileSize.textContent = size(file.size);
            fileSize.className = "muted";
            remove.type = "button";
            remove.className = "control";
            remove.textContent = "Remove";
            remove.setAttribute("aria-label", `Remove ${file.name}`);
            remove.disabled = busy;
            remove.addEventListener("click", () => {
                pending.splice(index, 1);
                showError("");
                renderSelection();
                const target = list.children[Math.min(index, list.children.length - 1)];
                (target?.querySelector("button") ?? input).focus();
            });
            row.append(name, fileSize, remove);
            list.append(row);
        }
        input.disabled = busy;
        submit.disabled = busy || !pending.length || tooManyFiles || tooManyBytes;
        if (tooManyFiles) {
            showError(`The selection exceeds ${maxFiles} files. Remove files to continue.`);
        } else if (tooManyBytes) {
            showError(`The selection exceeds ${size(maxBytes)}. Remove files to continue.`);
        }
        form.querySelectorAll("[data-close-loader]").forEach(button => { button.disabled = busy; });
    }

    function addFiles(files) {
        if (busy) return;
        // The server validates contents. Keep distinct files even when their names match.
        for (const file of files) pending.push(file);
        showError("");
        renderSelection();
    }

    if (dialog) {
        document.getElementById("open-loader").addEventListener("click", () => dialog.showModal());
        form.querySelector("[data-close-loader]").addEventListener("click", () => dialog.close());
        dialog.addEventListener("cancel", event => { if (busy) event.preventDefault(); });
        if (dialog.hasAttribute("data-reopen")) dialog.showModal();
    }

    input.addEventListener("change", () => {
        addFiles(input.files);
        input.value = "";
    });
    zone.addEventListener("dragover", event => {
        if (!event.dataTransfer.types.includes("Files")) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = busy ? "none" : "copy";
        zone.dataset.dragging = "true";
    });
    zone.addEventListener("dragleave", event => {
        if (!zone.contains(event.relatedTarget)) delete zone.dataset.dragging;
    });
    zone.addEventListener("drop", event => {
        event.preventDefault();
        delete zone.dataset.dragging;
        addFiles(event.dataTransfer.files);
    });

    form.addEventListener("submit", event => {
        event.preventDefault();
        if (submit.disabled) return;
        const data = new FormData(form);
        data.delete("fits_spectral_file");
        for (const file of pending) data.append("fits_spectral_file", file);
        const request = new XMLHttpRequest();
        busy = true;
        renderSelection();
        showError("");
        progress.hidden = true;
        status.textContent = "Uploading files…";
        request.upload.addEventListener("progress", event => {
            if (!event.lengthComputable) return;
            progress.hidden = false;
            progress.value = 100 * event.loaded / event.total;
        });
        request.upload.addEventListener("load", () => {
            progress.hidden = true;
            status.textContent = "Validating FITS files…";
        });
        request.open("POST", form.action);
        request.setRequestHeader("Accept", "application/json");
        request.responseType = "json";
        request.addEventListener("load", () => {
            if (request.status === 200 && request.response?.location) {
                status.textContent = "Opening dataset…";
                location.assign(request.response.location);
                return;
            }
            const fallback = request.status === 413
                ? "The upload exceeds the request limit. Choose fewer or smaller FITS files."
                : "The dataset could not be opened. Check the files and try again.";
            showError(request.response?.error?.message || fallback);
        });
        request.addEventListener("error", () => showError("The connection was interrupted. Try loading the files again."));
        request.addEventListener("loadend", () => {
            progress.hidden = true;
            if (status.textContent === "Opening dataset…") return;
            busy = false;
            renderSelection();
            status.textContent = "";
        });
        request.send(data);
    });
    renderSelection();
})();
