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
    let flag = null, staged = null, countGeneration = 0;
    const isFits = file => /\.(fits|fit|fts|fz)(\.(gz|bz2))?$/i.test(file.name);
    const flagDialog = document.getElementById("flag-dialog");
    const choice = document.getElementById("flag-choice");
    const choose = document.getElementById("choose-flags");
    const flagSummary = document.getElementById("flag-summary");
    let candidates = [];

    function chooseFlags(files) {
        staged = files;
        candidates = files.filter(file => !isFits(file));
        choice.replaceChildren(new Option("No exclusions", ""));
        candidates.forEach((file, index) => choice.add(new Option(file.name + " (" + (index + 1) + ")", String(index))));
        const defaults = candidates.filter(file => file.name === "flagged_obs.dat");
        choice.value = defaults.length === 1 ? String(candidates.indexOf(defaults[0])) :
            flag && candidates.includes(flag) ? String(candidates.indexOf(flag)) : "";
        document.getElementById("flag-note").textContent = defaults.length > 1 ?
            "Multiple flagged_obs.dat files: choose the intended file explicitly." : "";
        flagDialog.showModal();
    }
    choose.addEventListener("click", () => chooseFlags([...pending]));
    document.getElementById("flag-confirm").addEventListener("click", () => {
        flag = choice.value === "" ? null : candidates[Number(choice.value)];
        showError("");
        pending.splice(0, pending.length, ...staged);
        flagDialog.close();
        renderSelection();
    });
    document.getElementById("flag-cancel").addEventListener("click", () => flagDialog.close());

    async function countFlags(fits) {
        const generation = ++countGeneration;
        const selected = flag;
        if (selected) submit.disabled = true;
        flagSummary.textContent = selected ? selected.name + " — checking exclusions…" : fits.length + " FITS observations · no exclusions";
        if (!selected) return;
        try {
            if (selected.size > 1048576) throw Error("Flag list exceeds 1 MiB.");
            const content = new TextDecoder("utf-8", {fatal: true, ignoreBOM: true}).decode(await selected.arrayBuffer());
            const names = new Set(content.split("\n").map(line => {
                line = line.replace(/\r$/, "");
                if (/[\x00-\x08\x0a-\x1f]/.test(line)) throw Error("Invalid control characters in flag list.");
                return line.split("/").at(-1);
            }));
            if (generation !== countGeneration) return;
            const remaining = fits.filter(file => !names.has(file.name));
            const excluded = fits.length - remaining.length;
            flagSummary.textContent = selected.name + " · " + excluded + " matched/excluded · " + (fits.length - excluded) + " remaining";
            const tooMany = remaining.length > maxFiles;
            const tooLarge = remaining.reduce((total, file) => total + file.size, 0) > maxBytes;
            submit.disabled = busy || !remaining.length || tooMany || tooLarge;
            if (tooMany || tooLarge || !remaining.length) flagSummary.textContent += tooMany ?
                " · File limit exceeded" : tooLarge ? " · Dataset byte limit exceeded" : " · No observations remain";
        } catch (error) {
            if (generation !== countGeneration) return;
            flagSummary.textContent = selected.name + " · " + error.message;
            submit.disabled = true;
        }
    }

    const size = bytes => bytes < 1024 ? `${bytes} B` :
        bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KiB` : `${(bytes / 1048576).toFixed(1)} MiB`;

    function showError(message) {
        error.textContent = message;
        error.hidden = !message;
    }

    function renderSelection() {
        const fits = pending.filter(isFits);
        const bytes = pending.reduce((total, file) => total + file.size, 0);
        const tooManyFiles = fits.length > maxFiles;
        const tooManyBytes = fits.reduce((total, file) => total + file.size, 0) > maxBytes;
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
                if (pending[index] === flag) flag = null;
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
        submit.disabled = busy || !fits.length || tooManyFiles || tooManyBytes;
        if (!flag && tooManyFiles) {
            showError(`The selection exceeds ${maxFiles} files. Remove files to continue.`);
        } else if (!flag && tooManyBytes) {
            showError(`The selection exceeds ${size(maxBytes)}. Remove files to continue.`);
        }
        choose.hidden = !pending.some(file => !isFits(file));
        choose.disabled = busy;
        countFlags(fits);
        form.querySelectorAll("[data-close-loader]").forEach(button => { button.disabled = busy; });
    }

    function addFiles(files) {
        if (busy) return;
        // The server validates contents. Keep distinct files even when their names match.
        if ([...files].some(file => !isFits(file))) {
            chooseFlags([...pending, ...files]);
            return;
        }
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
        for (const file of pending.filter(isFits)) data.append("fits_spectral_file", file);
        if (flag) data.append("flag_file", flag);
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
