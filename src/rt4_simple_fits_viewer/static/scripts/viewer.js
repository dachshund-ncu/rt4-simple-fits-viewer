"use strict";

const byId = (id) => document.getElementById(id);
const datasetUrl = byId("viewer").dataset.datasetUrl;
if (datasetUrl) startViewer(datasetUrl);

async function startViewer(url) {
    const lifetime = new AbortController();
    const {signal} = lifetime;
    const on = (target, type, listener, options) => target.addEventListener(type, listener, {...options, signal});
    const traceColors = () => document.documentElement.dataset.theme === "light"
        ? {I: "#167846", V: "#833b9c", LHC: "#b22636", RHC: "#235ba4"}
        : {I: "#50d187", V: "#d8a2fb", LHC: "#ff727c", RHC: "#76aaff"};
    const plots = {
        dynamic: {node: byId("dynamic-spectrum-chart"), status: byId("dynamic-status")},
        spectrum: {node: byId("spectrum-chart"), status: byId("spectrum-status")},
        light: {node: byId("light-curve-chart"), status: byId("light-status")},
    };
    const workspaces = Object.fromEntries(["spectrum", "light"].map(key => [key, {
        node: byId(`${key}-workspace-chart`), tools: byId(`${key}-workspace-tools`),
        curves: [], requests: new Set(), generation: 0, dirty: true,
    }]));
    const state = {
        dataset: null, observations: new Map(), id: null, polarization: "I", velocity: null,
        channel: null, epochRange: null, velocityRange: null,
        separateEpochs: false, buttons: new Map(), selectionBounds: null,
    };
    const panels = byId("view-panels");
    const tabs = [...document.querySelectorAll("[data-view][role=tab]")];
    const reset = byId("reset-zoom");
    const readout = byId("channel-readout");
    const menu = byId("dynamic-menu");
    const actionStatus = byId("workspace-action");
    const workspacePanel = byId("workspace");
    const rangeMenu = byId("range-menu");
    const logColors = byId("log-colors");
    const colorPalette = byId("color-palette");
    const connectPreview = byId("connect-preview");
    let menuSelection = null;
    let nextCurveId = 0;
    let cachedMatrix = null;
    let colorTimer;
    const allPlots = [...Object.values(plots), ...Object.values(workspaces)];

    window.addEventListener("pagehide", () => {
        lifetime.abort();
        clearTimeout(colorTimer);
        for (const plot of allPlots) {
            plot.request?.abort();
            for (const request of plot.requests ?? []) request.abort();
            plot.requests?.clear();
            plot.chart?.dispose();
            plot.node.scientificPlot = plot.chart = plot.data = null;
            if (plot.curves) plot.curves.length = 0;
        }
        cachedMatrix = null;
        state.observations.clear();
        state.buttons.clear();
        state.observationIds = state.ordinals = null;
        state.dataset = null;
    }, {once: true});
    window.addEventListener("pageshow", event => {
        if (event.persisted) location.reload();
    });

    function selectView(button) {
        const view = button.dataset.view;
        for (const tab of tabs) {
            tab.setAttribute("aria-selected", String(tab === button));
            tab.tabIndex = tab === button ? 0 : -1;
        }
        panels.dataset.view = view;
        panels.setAttribute("aria-labelledby", button.id);
        panels.querySelectorAll("[data-panel]").forEach(panel =>
            panel.toggleAttribute("data-active", panel.dataset.panel === view));
        byId("polarization").parentElement.hidden = view !== "dynamic";
        reset.hidden = view === "properties";
        closeMenu();
        rangeMenu.open = false;
        if (workspaces[view]) renderWorkspace(view);
    }

    tabs.forEach(tab => on(tab, "click", () => selectView(tab)));

    function showWelcome(show) {
        workspacePanel.hidden = show;
        byId("workspace-status").hidden = show;
        byId("back-to-welcome").hidden = show;
        byId("welcome").hidden = !show;
        closeMenu();
        rangeMenu.open = false;
        (show ? byId("resume-workspace") : tabs.find(tab => tab.tabIndex === 0)).focus();
    }

    on(byId("back-to-welcome"), "click", () => showWelcome(true));
    on(byId("resume-workspace"), "click", () => showWelcome(false));
    registerViewerShortcuts({
        move: moveSelection,
        dynamicActive: () => !workspacePanel.hidden && panels.dataset.view === "dynamic" &&
            plots.dynamic.ready && !plots.dynamic.node.hidden,
        blocked: () => !menu.hidden || rangeMenu.open,
        cancelZoom: () => !workspacePanel.hidden && allPlots.some(({node, chart}) =>
            node.getClientRects().length && chart?.frame.cancelZoom()),
    }, signal);

    on(reset, "click", () => {
        const workspace = workspaces[panels.dataset.view];
        const linked = !workspace && applySelectionBounds();
        for (const plot of workspace ? [workspace] : [plots.spectrum, plots.light]) {
            if (plot.ready) plot.chart.frame.setRange(linked ? {y: null} : {x: null, y: null});
        }
    });

    bindDownloads(key => {
        if (!state.dataset) return null;
        const values = {
            "spectrum-preview": () => [state.id],
            "light-preview": () => [plots.light.data.channel],
            spectrum: () => workspaces.spectrum.curves.map(curve => curve.data.observation.id),
            light: () => workspaces.light.curves.map(curve => curve.data.channel),
        }[key]();
        const light = key.startsWith("light");
        return {url: state.dataset.export_urls[light ? "light" : key], light, values};
    }, signal);

    function failureText(error) {
        if (error instanceof RangeError) return "The browser could not allocate or render this result. Free browser memory and reload the workspace.";
        return error.message || "The viewer could not render this result.";
    }

    async function readJSON(endpoint, signal) {
        const response = await fetch(endpoint, {signal});
        let data;
        try {
            data = await response.json();
        } catch (error) {
            if (signal?.aborted || error instanceof RangeError) throw error;
            throw new Error(response.ok ? "The browser could not read the scientific response. Reload the workspace to retry."
                : `The viewer request failed (HTTP ${response.status}). Try again.`);
        }
        if (!response.ok) throw new Error(data.error?.message || "The viewer request failed.");
        return data;
    }

    function failPlot(key, error) {
        const plot = plots[key];
        plot.node.hidden = true;
        plot.status.dataset.error = "";
        plot.status.textContent = failureText(error);
        setPlotControls(key, false);
        if (key === "light") {
            readout.textContent = "Channel unavailable";
            state.velocity = null;
        }
        if (key === "dynamic") clearTimeout(colorTimer);
        plot.chart?.dispose();
        plot.chart = plot.node.scientificPlot = null;
        plot.ready = false;
        plot.data = null;
    }

    function failWorkspace(workspace, error) {
        workspace.chart?.dispose();
        workspace.chart = workspace.node.scientificPlot = null;
        workspace.node.hidden = true;
        workspace.ready = false;
        workspace.dirty = true;
        actionStatus.textContent = failureText(error);
    }

    function amplitudeLabel(data) {
        const {unit, declared} = data.amplitude_unit;
        if (unit) return `Amplitude (${unit})`;
        return declared.length ? "Amplitude (conflicting units)" : "Amplitude (unit undeclared)";
    }

    function selectionMarker(key, data) {
        const matrix = plots.dynamic.data;
        const channel = state.channel;
        let x = null;
        let y = null;
        if (matrix?.polarization === state.polarization && channel !== null) {
            const column = state.observations.get(state.id).ordinal - 1;
            const intensity = plots.dynamic.chart.sample({column, channel});
            if (Number.isFinite(intensity)) {
                if (key === "spectrum" && data.observation.id === state.id) {
                    x = data.velocity[channel];
                    y = intensity;
                } else if (key === "light" && data.channel === channel + 1) {
                    const observation = state.observations.get(state.id);
                    x = state.separateEpochs ? observation.ordinal : data.mjd[column];
                    y = intensity;
                }
            }
        }
        return {x, y};
    }

    function updateMarkers() {
        const map = plots.dynamic.node;
        if (plots.dynamic.ready && !map.hidden) {
            const column = state.observations.get(state.id).ordinal - 1;
            plots.dynamic.chart.setSelection(column, state.channel);
        }
        for (const key of ["spectrum", "light"]) {
            const plot = plots[key];
            if (!plot.ready || plot.node.hidden || !plot.data) continue;
            plot.chart.setMarker(selectionMarker(key, plot.data));
        }
    }

    on(document, "viewer-theme", () => {
        for (const key of ["spectrum", "light"]) {
            const trace = plots[key].chart?.traces[0];
            if (trace) trace.color = traceColors()[state.polarization];
        }
        for (const plot of allPlots) plot.chart?.frame.schedule();
    });

    function readArrays(kind, endpoint, identifier, requestSignal) {
        return scienceArrays.read(endpoint, {
            kind, datasetId: state.dataset.dataset_id, revision: state.dataset.revision,
            observationIds: state.observationIds,
            ...(kind === "spectrum" ? {observationId: identifier} : {velocity: identifier}),
        }, requestSignal ? AbortSignal.any([signal, requestSignal]) : signal);
    }

    async function refresh(key, endpoint, identifier, apply) {
        const plot = plots[key];
        plot.request?.abort();
        const controller = new AbortController();
        plot.request = controller;
        plot.status.textContent = "Loading…";
        setPlotControls(key, false);
        delete plot.status.dataset.error;
        try {
            const data = await readArrays(key, endpoint, identifier, controller.signal);
            if (signal.aborted || controller.signal.aborted) return;
            apply(data);
            plot.data = data;
            plot.chart ??= new LinePlot(plot.node, {
                click: index => {
                    if (key === "light") selectObservation(plot.data.observation_ids[index]);
                    else selectChannel(index, plots.dynamic.data?.velocity ?? plot.data.velocity);
                },
                error: error => failPlot(key, error),
            });
            plot.node.scientificPlot = plot.chart;
            plot.node.hidden = false;
            drawPreview(key);
            plot.chart.frame.draw();
            plot.ready = true;
            reset.disabled = false;
            plot.status.textContent = data.warnings.join(" ");
            setPlotControls(key, true);
            updateMarkers();
        } catch (error) {
            if (signal.aborted || controller.signal.aborted) return;
            failPlot(key, error);
        }
    }

    function setPlotControls(key, enabled) {
        if (key === "dynamic") {
            for (const control of [logColors, colorPalette, ...rangeMenu.querySelectorAll("button")]) {
                control.disabled = !enabled;
            }
        } else {
            document.querySelector(`[data-export="${key}-preview"]`).disabled = !enabled;
            if (key === "light") connectPreview.disabled = !enabled;
        }
    }

    function previewName(key, data) {
        if (key === "light") return `Channel ${data.channel} · ${data.selected_velocity.toFixed(3)} km/s`;
        const ordinal = state.observations.get(data.observation.id).ordinal;
        return `[${ordinal - 1}] ${data.observation.utc} · ${state.polarization}`;
    }

    function canvasTrace(data, polarization, scatter, color, connected) {
        return {
            x: scatter ? (state.separateEpochs ? Float64Array.from(data.observation_ids,
                id => state.observations.get(id).ordinal) : data.mjd) : data.velocity,
            y: data.amplitude[polarization],
            error: scatter ? data.rms[polarization] : null,
            mjd: scatter ? data.mjd : null,
            points: scatter,
            connected: !scatter || connected,
            color,
        };
    }

    const canvasVelocity = {title: "Radio velocity (km/s)"};

    function drawPreview(key) {
        const {chart, data} = plots[key];
        const scatter = key === "light";
        const trace = canvasTrace(data, state.polarization, scatter, traceColors()[state.polarization], connectPreview.checked);
        chart.setData([{...trace, id: "preview", name: previewName(key, data)}],
            {x: scatter ? canvasTimeAxis() : canvasVelocity, y: {title: amplitudeLabel(data)}}, true);
        if (!plots[key].ready) chart.frame.setRange({x: scatter ? state.epochRange : state.velocityRange});
    }

    on(connectPreview, "change", () => {
        const plot = plots.light;
        if (plot.ready && !plot.node.hidden) {
            plot.chart.setConnected(connectPreview.checked);
        }
    });

    function recolorPreviews() {
        for (const key of ["spectrum", "light"]) {
            const plot = plots[key];
            if (!plot.ready || plot.node.hidden) continue;
            drawPreview(key);
        }
        updateMarkers();
    }

    const curveColors = ["#467fbd", "#bf497a", "#36895a", "#b57521", "#9164bf", "#b14e48"];

    function renderWorkspace(key) {
        const workspace = workspaces[key];
        const {tools, curves} = workspace;
        const legend = tools.querySelector("[data-legend]");
        for (const control of tools.querySelectorAll("button, input")) control.disabled = !curves.length;
        tools.querySelector("[data-count]").textContent = curves.length
            ? `${curves.length} curve${curves.length === 1 ? "" : "s"}` : "No curves added";
        if (!workspace.dirty || panels.dataset.view !== key) return;
        workspace.dirty = false;
        try {
            workspace.node.hidden = false;
            const scatter = key === "light";
            const connected = scatter && tools.querySelector("[data-connect]").checked;
            const traces = curves.map(({data, polarization, name, uid}, index) => ({
                ...canvasTrace(data, polarization, scatter, curveColors[index % curveColors.length], connected),
                name, id: uid,
            }));
            const chart = workspace.chart ??= new LinePlot(workspace.node, {
                toggleLegend: true, error: error => failWorkspace(workspace, error),
            });
            workspace.node.scientificPlot = chart;
            chart.setData(traces, {x: scatter ? canvasTimeAxis() : canvasVelocity,
                y: {title: curves.length ? amplitudeLabel(curves[0].data) : "Amplitude"}}, legend.checked);
            chart.frame.draw();
            workspace.ready = true;
            reset.disabled = false;
        } catch (error) {
            failWorkspace(workspace, error);
        }
    }

    for (const [key, workspace] of Object.entries(workspaces)) {
        const changed = () => {
            workspace.dirty = true;
            renderWorkspace(key);
        };
        on(workspace.tools.querySelector("[data-remove]"), "click", () => {
            workspace.curves.pop();
            changed();
        });
        on(workspace.tools.querySelector("[data-clear]"), "click", () => {
            workspace.generation++;
            for (const request of workspace.requests) request.abort();
            workspace.requests.clear();
            workspace.curves.length = 0;
            actionStatus.textContent = "";
            changed();
        });
        on(workspace.tools.querySelector("[data-legend]"), "change", changed);
        const connect = workspace.tools.querySelector("[data-connect]");
        if (connect) on(connect, "change", event => {
            if (workspace.ready && workspace.curves.length) {
                workspace.chart.setConnected(event.target.checked);
            }
        });
    }

    function curveEndpoint(velocity) {
        const endpoint = new URL(state.dataset.light_curve_url, location.href);
        endpoint.searchParams.set("velocity", velocity);
        return endpoint;
    }

    function closeMenu() {
        menu.hidden = true;
        menuSelection = null;
    }

    function openMenu(event, cell) {
        const matrix = plots.dynamic.data;
        if (matrix?.polarization !== state.polarization) return;
        event.preventDefault();
        menuSelection = {
            datasetId: state.dataset.dataset_id, revision: state.dataset.revision,
            id: matrix.observation_ids[cell.column], channel: cell.channel, polarization: state.polarization,
            velocity: matrix.velocity[cell.channel],
        };
        menu.hidden = false;
        menu.style.left = `${Math.max(4, Math.min(event.clientX, window.innerWidth - menu.offsetWidth - 4))}px`;
        menu.style.top = `${Math.max(4, Math.min(event.clientY, window.innerHeight - menu.offsetHeight - 4))}px`;
        menu.querySelector("button").focus({preventScroll: true});
    }

    on(menu, "click", async event => {
        const key = event.target.closest("[data-add]")?.dataset.add;
        if (!key || !menuSelection) return;
        const selected = menuSelection;
        const workspace = workspaces[key];
        const generation = workspace.generation;
        const request = new AbortController();
        workspace.requests.add(request);
        closeMenu();
        const isSpectrum = key === "spectrum";
        const title = isSpectrum ? "Single Spectrum View" : "Light Curve View";
        actionStatus.textContent = `Adding curve to ${title}…`;
        try {
            const data = await readArrays(key, isSpectrum ? state.observations.get(selected.id).spectrum_url
                : curveEndpoint(selected.velocity), isSpectrum ? selected.id : selected.velocity, request.signal);
            if (signal.aborted || request.signal.aborted || workspace.generation !== generation || data.dataset_id !== selected.datasetId ||
                data.revision !== selected.revision) return;
            const label = isSpectrum ? data.observation.filename : `Channel ${data.channel} · ${data.selected_velocity.toFixed(4)} km/s`;
            workspace.curves.push({data, polarization: selected.polarization,
                name: `${label} · ${selected.polarization}`, uid: String(nextCurveId++)});
            workspace.dirty = true;
            actionStatus.textContent = `Curve added to ${title}.`;
            renderWorkspace(key);
        } catch (error) {
            if (!signal.aborted && !request.signal.aborted && workspace.generation === generation) {
                actionStatus.textContent = failureText(error);
            }
        } finally {
            workspace.requests.delete(request);
        }
    });
    on(document, "pointerdown", event => {
        if (!menu.hidden && !menu.contains(event.target)) closeMenu();
        if (rangeMenu.open && !rangeMenu.contains(event.target)) rangeMenu.open = false;
    });
    on(document, "keydown", event => {
        if (event.key !== "Escape") return;
        if (!menu.hidden) {
            closeMenu();
            plots.dynamic.node.focus({preventScroll: true});
            event.preventDefault();
        } else if (rangeMenu.open) {
            rangeMenu.open = false;
            rangeMenu.querySelector("summary").focus();
            event.preventDefault();
        }
    });
    on(window, "resize", closeMenu);
    on(window, "scroll", closeMenu, {passive: true});

    function showMetadata(data) {
        const table = document.createElement("table");

        for (const [key, value] of Object.entries(data.metadata)) {
            const row = table.insertRow();
            const label = document.createElement("th");
            label.scope = "row";
            label.textContent = key;
            row.append(label);
            row.insertCell().textContent = value;
        }
        byId("header-table-container").replaceChildren(table);
        byId("active-filename-badge").textContent = data.observation.filename;
        byId("observation-readout").textContent = `${data.observation.source} · MJD ${data.observation.mjd.toFixed(5)} UTC`;
    }

    function selectObservation(id) {
        if (!state.observations.has(id) || (id === state.id && plots.spectrum.status.dataset.error === undefined)) return;
        const old = state.buttons.get(state.id);
        old?.classList.remove("active");
        old?.setAttribute("aria-pressed", "false");
        state.id = id;
        const current = state.buttons.get(id);
        current.classList.add("active");
        current.setAttribute("aria-pressed", "true");
        updateMarkers();
        refresh("spectrum", state.observations.get(id).spectrum_url, id, data => {
            showMetadata(data);
            if (state.channel === null) selectChannel(Math.floor(data.velocity.length / 2), data.velocity);
        });
    }

    function selectChannel(channel, axis) {
        const velocity = axis?.[channel];
        if (!Number.isInteger(channel) || !Number.isFinite(velocity)) return;
        state.channel = channel;
        updateMarkers();
        if (state.velocity === velocity) return;
        state.velocity = velocity;
        readout.textContent = "Reading channel…";
        refresh("light", curveEndpoint(velocity), velocity, data => {
            readout.textContent = `Channel ${data.channel} · ${data.selected_velocity.toFixed(4)} km/s`;
        });
    }

    for (const name of Object.keys(dynamicColorScale.palettes)) colorPalette.add(new Option(name));
    try {
        const saved = localStorage.getItem("viewer-color-palette");
        if (Object.hasOwn(dynamicColorScale.palettes, saved)) colorPalette.value = saved;
        logColors.checked = localStorage.getItem("viewer-log-colors") === "true";
    } catch { /* The active workspace works with browser storage disabled. */ }
    for (const input of [logColors, colorPalette]) {
        on(input, "change", () => {
            try {
                localStorage.setItem("viewer-color-palette", colorPalette.value);
                localStorage.setItem("viewer-log-colors", logColors.checked);
            } catch { /* Keep the preference for this page. */ }
            scheduleColorUpdate(0);
        });
    }

    function scheduleColorUpdate(delay = 85) {
        clearTimeout(colorTimer);
        colorTimer = setTimeout(() => {
            const plot = plots.dynamic;
            if (!plot.ready || plot.node.hidden || plot.chart.frame.drag) return;
            try {
                plot.chart.normalize(colorPalette.value, logColors.checked);
            } catch (error) {
                failPlot("dynamic", error);
            }
        }, delay);
    }

    function canvasTimeAxis() {
        return state.separateEpochs
            ? {
                title: "Observation order · MJD UTC",
                ticks: ([low, high], count) => plotGeometry.ticks(
                    [Math.max(1, low), Math.min(high, state.dataset.observations.length)], count, 1),
                format: value => state.dataset.observations[Math.round(value) - 1]?.mjd.toFixed(4) ?? "",
            }
            : {title: "Time (MJD UTC)", decimals: 4};
    }

    async function loadMatrix() {
        const plot = plots.dynamic;
        const endpoint = new URL(state.dataset.dynamic_url, location.href);
        const polarization = state.polarization;
        endpoint.searchParams.set("pol", polarization);
        plot.request?.abort();
        const request = plot.request = new AbortController();
        plot.status.textContent = "Loading…";
        setPlotControls("dynamic", false);
        delete plot.status.dataset.error;
        try {
            const data = plot.data?.polarization === polarization ? plot.data :
                cachedMatrix?.polarization === polarization ? cachedMatrix : await scienceArrays.read(endpoint, {
                kind: "dynamic", datasetId: state.dataset.dataset_id, revision: state.dataset.revision,
                observationIds: state.observationIds, polarization,
            }, AbortSignal.any([signal, request.signal]));
            if (signal.aborted || request.signal.aborted) return;
            const chart = plot.chart ??= new DynamicSpectrum(plot.node, {
                amplitudeLabel,
                context: openMenu,
                click: ({column, channel}) => {
                    if (plot.data.polarization !== state.polarization) return;
                    plot.node.focus({preventScroll: true});
                    selectObservation(plot.data.observation_ids[column]);
                    selectChannel(channel, plot.data.velocity);
                },
                change: frame => {
                    linkRange(frame.manual.x ? frame.range.x : null, "epochRange", "light");
                    linkRange(frame.manual.y ? frame.range.y : null, "velocityRange", "spectrum");
                    scheduleColorUpdate();
                },
                error: error => failPlot("dynamic", error),
            });
            plot.node.scientificPlot = chart;
            if (data !== plot.data) {
                // Keep one previous packet for quick comparison of two polarizations.
                const old = plot.data;
                cachedMatrix = old?.amplitude.buffer.byteLength <= 32 * 1024 * 1024 ? old : null;
                plot.data = data;
                chart.setData(data, state.separateEpochs ? state.ordinals : data.mjd, {x: canvasTimeAxis(), y: canvasVelocity});
            }
            chart.normalize(colorPalette.value, logColors.checked);
            plot.node.hidden = false;
            chart.frame.draw();
            plot.ready = true;
            reset.disabled = false;
            plot.status.textContent = data.warnings.join(" ");
            setPlotControls("dynamic", true);
            if (state.channel === null) selectChannel(Math.floor(data.velocity.length / 2), data.velocity);
            updateMarkers();
        } catch (error) {
            if (!request.signal.aborted) failPlot("dynamic", error);
        }
    }

    function fullSelectionBounds(matrix) {
        return {x: [0, matrix.observation_ids.length - 1], y: [0, matrix.velocity.length - 1]};
    }

    function applySelectionBounds() {
        const plot = plots.dynamic;
        if (!plot.ready || plot.node.hidden) return false;
        const full = fullSelectionBounds(plot.data);
        const limits = state.selectionBounds ?? full;
        const {chart} = plot;
        const ranges = {};
        for (const axis of ["x", "y"]) {
            const [first, last] = limits[axis];
            const edges = chart[`${axis}Edges`];
            const lower = edges[first];
            const upper = edges[last + 1];
            chart.frame.limits[axis] = [first > 0 ? lower : -Infinity, last < full[axis][1] ? upper : Infinity];
            ranges[axis] = first > 0 || last < full[axis][1] ? [lower, upper] : null;
        }
        chart.frame.setRange(ranges, true);
        return true;
    }

    function moveSelection(epochs, channels) {
        const matrix = plots.dynamic.data;
        const limits = state.selectionBounds ?? fullSelectionBounds(matrix);
        const step = (index, direction, [first, last]) => {
            const next = index + direction;
            if (next < first || next > last) return direction > 0 ? first : last;
            return next;
        };
        if (epochs) {
            const column = step(matrix.observation_ids.indexOf(state.id), epochs, limits.x);
            selectObservation(matrix.observation_ids[column]);
        }
        if (channels) selectChannel(step(state.channel, channels, limits.y), matrix.velocity);
    }

    rangeMenu.querySelectorAll("[data-bound]").forEach(button => on(button, "click", () => {
        const matrix = plots.dynamic.data;
        const limits = state.selectionBounds ?? fullSelectionBounds(matrix);
        const [axis, side] = {
            "first-epoch": ["x", 0], "last-epoch": ["x", 1],
            "lower-velocity": ["y", 0], "upper-velocity": ["y", 1],
        }[button.dataset.bound];
        const index = axis === "x" ? matrix.observation_ids.indexOf(state.id) : state.channel;
        if (!Number.isInteger(index) || index < 0 || (side === 0 && index > limits[axis][1]) ||
            (side === 1 && index < limits[axis][0])) return;
        limits[axis][side] = index;
        state.selectionBounds = limits;
        if (rangeMenu.open) rangeMenu.querySelector("summary").focus();
        rangeMenu.open = false;
        applySelectionBounds();
    }));

    on(byId("reset-range"), "click", () => {
        state.selectionBounds = null;
        if (rangeMenu.open) rangeMenu.querySelector("summary").focus();
        rangeMenu.open = false;
        applySelectionBounds();
    });

    setPlotControls("dynamic", false);

    function linkRange(bounds, key, target) {
        state[key] = bounds;
        const linked = plots[target];
        if (linked.ready && !linked.node.hidden) {
            linked.chart.frame.setRange({x: bounds});
        }
    }

    try {
        state.dataset = await readJSON(url, signal);
        if (signal.aborted) return;
        const {observations} = state.dataset;
        state.observationIds = observations.map(item => item.id);
        state.separateEpochs = new Set(observations.map(item => item.mjd)).size !== observations.length;
        if (state.separateEpochs) state.ordinals = Float64Array.from(observations, (_, i) => i + 1);
        observations.forEach((item, index) => {
            state.observations.set(item.id, {...item, ordinal: index + 1});
            const button = document.createElement("button");
            button.type = "button";
            button.className = "observation-button";
            button.setAttribute("aria-pressed", "false");
            const filename = document.createElement("span");
            const date = document.createElement("small");
            filename.textContent = item.filename;
            date.textContent = `${item.utc.replace("T", " ")} UTC`;
            button.append(filename, date);
            button.title = `${item.filename} · ${item.utc} UTC`;
            button.dataset.observationId = item.id;
            on(button, "click", () => selectObservation(item.id));
            state.buttons.set(item.id, button);
            byId("file-selector-list").append(button);
        });
        const sources = [...new Set(observations.map(item => item.source))];
        const heading = document.createElement("strong");
        heading.textContent = sources.length === 1 ? sources[0] : `${sources.length} FITS source labels`;
        const details = document.createElement("p");
        details.className = "muted text-xs";
        const start = observations[0].utc.slice(0, 10);
        const end = observations.at(-1).utc.slice(0, 10);
        details.textContent = `${observations.length} observation${observations.length === 1 ? "" : "s"} · ${start === end ? start : `${start} – ${end}`}`;
        byId("dataset-status").replaceChildren(heading, details);
        on(byId("polarization"), "change", event => {
            state.polarization = event.target.value;
            recolorPreviews();
            loadMatrix();
        });
        selectObservation(observations[0].id);
        loadMatrix();
    } catch (error) {
        if (signal.aborted) return;
        byId("dataset-status").textContent = failureText(error);
        for (const plot of Object.values(plots)) plot.status.textContent = "";
    }
}
