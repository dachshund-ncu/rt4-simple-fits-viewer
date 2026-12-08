"use strict";

const shortcutGroups = [
    {title: "Dataset", keys: [
        {key: "h", modifiers: "Control+Alt", label: "Back to welcome screen", action: "welcome"},
    ]},
    {title: "Dynamic Spectrum", keys: [
        {key: "ArrowLeft", label: "Previous epoch", move: [-1, 0]},
        {key: "ArrowRight", label: "Next epoch", move: [1, 0]},
        {key: "ArrowDown", label: "Previous channel", move: [0, -1]},
        {key: "ArrowUp", label: "Next channel", move: [0, 1]},
        {key: "l", label: "Set first epoch to the selection", action: "first-epoch"},
        {key: "p", label: "Set last epoch to the selection", action: "last-epoch"},
        {key: "d", label: "Set lower velocity to the selection", action: "lower-velocity"},
        {key: "g", label: "Set upper velocity to the selection", action: "upper-velocity"},
        {key: "b", label: "Restore full analysis bounds", action: "reset-range"},
    ]},
    {title: "Observation Properties", keys: [
        {key: "c", modifiers: "Control", alternate: "Meta", label: "Copy selected table cells", action: "copy"},
    ]},
    {title: "Scientific Views tabs", keys: [
        {key: "ArrowLeft", label: "Previous tab", tab: -1},
        {key: "ArrowRight", label: "Next tab", tab: 1},
        {key: "ArrowUp", label: "Previous tab", tab: -1, clamp: true},
        {key: "ArrowDown", label: "Next tab", tab: 1, clamp: true},
        {key: "Home", label: "First tab", tab: "first"},
        {key: "End", label: "Last tab", tab: "last"},
    ]},
    {title: "Plots", keys: [
        {key: "Escape", label: "Cancel an active box zoom", cancelZoom: true},
    ]},
    {title: "Export dialog", keys: [
        {key: "f", modifiers: "Alt+Shift", label: "Focus export format", action: "export-format", focus: true},
        {key: "s", modifiers: "Alt+Shift", label: "Focus CSV separator", action: "export-separator", focus: true},
        {key: "i", modifiers: "Alt+Shift", label: "Toggle ISO time", action: "export-iso"},
    ]},
];

function shortcutLabel({key, modifiers, alternate}) {
    const arrows = {ArrowLeft: "←", ArrowRight: "→", ArrowDown: "↓", ArrowUp: "↑"};
    const letter = key.length === 1 ? key.toUpperCase() : arrows[key] ?? key;
    if (alternate) return `Ctrl+${letter} / ⌘+${letter}`;
    return modifiers ? `${modifiers.replace("Control", "Ctrl")}+${letter}` : letter;
}

const help = document.getElementById("shortcut-help");
document.getElementById("open-help").addEventListener("click", () => help.showModal());
const shortcutReference = document.getElementById("shortcut-reference");
const shortcutControls = new Map([...document.querySelectorAll("[data-shortcut]")].map(control =>
    [control.dataset.shortcut, control]));

for (const {title, keys} of shortcutGroups) {
    const group = document.createElement("div");
    const heading = document.createElement("dt");
    heading.textContent = title;
    group.append(heading);
    for (const binding of keys) {
        const label = shortcutLabel(binding);
        const row = document.createElement("dd");
        const key = document.createElement("kbd");
        key.textContent = label;
        row.append(key, binding.label);
        group.append(row);
        const target = shortcutControls.get(binding.action);
        if (!target) continue;
        target.title = `${binding.label} (${label})`;
        const keyNames = binding.key.toUpperCase();
        const aria = [binding.modifiers, binding.alternate].filter(Boolean).map(mod => `${mod}+${keyNames}`);
        target.setAttribute("aria-keyshortcuts", aria.length ? aria.join(" ") : keyNames);
    }
    shortcutReference.append(group);
}

function registerViewerShortcuts({move, dynamicActive, blocked, cancelZoom}, signal) {
    const [dataset, dynamic, , tabs, plots, exports] = shortcutGroups.map(group => group.keys);
    const map = document.getElementById("dynamic-spectrum-chart");
    map.title = dynamic.filter(item => item.move).map(item =>
        `${shortcutLabel(item)} ${item.label.toLowerCase()}`).join(" · ");

    document.addEventListener("keydown", event => {
        if (event.defaultPrevented || event.isComposing || event.getModifierState("AltGraph") ||
            event.target.isContentEditable || event.target.closest?.("textarea, [role=textbox]")) return;
        const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
        const modifiers = [
            event.ctrlKey && "Control", event.altKey && "Alt",
            event.shiftKey && "Shift", event.metaKey && "Meta",
        ].filter(Boolean).join("+");
        const match = list => list.find(item => item.key === key && (item.modifiers ?? "") === modifiers);
        const modal = document.querySelector("dialog[open]");
        if (modal) {
            const binding = modal.id === "export-dialog" && match(exports);
            if (!binding) return;
            const control = shortcutControls.get(binding.action);
            if (control.disabled || !control.getClientRects().length) return;
            event.preventDefault();
            if (binding.focus) control.focus();
            else if (!event.repeat) control.click();
            return;
        }
        if (event.target.closest?.("input, select") || blocked()) return;
        const tab = event.target.closest?.("[role=tab]");
        const binding = match(dataset) ?? match(plots) ?? (tab ? match(tabs) : dynamicActive() && match(dynamic));
        if (!binding) return;

        if (binding.cancelZoom) {
            if (cancelZoom()) event.preventDefault();
        } else if (binding.tab !== undefined) {
            const peers = [...tab.parentElement.querySelectorAll("[role=tab]")];
            const next = peers.indexOf(tab) + binding.tab;
            const index = binding.tab === "first" ? 0 : binding.tab === "last" ? peers.length - 1
                : binding.clamp ? Math.max(0, Math.min(next, peers.length - 1))
                : (next + peers.length) % peers.length;
            event.preventDefault();
            peers[index].focus();
            peers[index].click();
        } else if (binding.move) {
            event.preventDefault();
            move(...binding.move);
        } else {
            const control = shortcutControls.get(binding.action);
            if (!control || control.disabled || control.hidden) return;
            event.preventDefault();
            if (!event.repeat || binding.action !== "welcome") control.click();
        }
    }, {signal});

    const metadata = shortcutControls.get("copy");
    document.addEventListener("copy", event => {
        const cell = metadata.querySelector("td[aria-selected=true]");
        if (cell && document.activeElement === cell && document.getSelection().isCollapsed) {
            event.clipboardData.setData("text/plain", cell.textContent);
            event.preventDefault();
            return;
        }
        const selection = document.getSelection();
        if (!metadata.getClientRects().length || !selection?.rangeCount || selection.isCollapsed ||
            !metadata.contains(selection.anchorNode) || !metadata.contains(selection.focusNode)) return;
        const range = selection.getRangeAt(0);
        const rows = [...metadata.querySelectorAll("tr")].map(row =>
            [...row.cells].map(cell => range.intersectsNode(cell) ? cell.textContent : null));
        const activeRows = rows.filter(row => row.some(cell => cell !== null));
        const columns = [0, 1].filter(column => activeRows.some(row => row[column] !== null));
        if (!columns.length) return;
        event.clipboardData.setData("text/plain", activeRows.map(row =>
            columns.map(column => row[column] ?? "").join("\t")).join("\n"));
        event.preventDefault();
    }, {signal});
}
