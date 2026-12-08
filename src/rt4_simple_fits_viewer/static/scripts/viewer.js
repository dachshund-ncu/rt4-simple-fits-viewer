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
    const diagnostics = {
        rms: {node: byId("diagnostic-rms-chart")},
        tsys: {node: byId("diagnostic-tsys-chart")},
        integrated: {node: byId("diagnostic-integrated-chart")},
    };
    const diagnosticPol = byId("diagnostic-polarization");
    const connectDiagnostics = byId("connect-diagnostics");
    const diagnosticsStatus = byId("diagnostics-status");
    let diagnosticRange;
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
    const rangeSummary = rangeMenu.querySelector("summary");
    const logColors = byId("log-colors");
    const colorPalette = byId("color-palette");
    const connectPreview = byId("connect-preview");
    let menuSelection = null;
    let nextCurveId = 0;
    let cachedMatrix = null;
    let colorTimer;
    const allPlots = [...Object.values(plots), ...Object.values(workspaces), ...Object.values(diagnostics)];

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
        reset.title = view === "dynamic" ? "Fit the complete dynamic spectrum and reset analysis bounds" : "Fit the plots in this view";
        closeMenu();
        rangeMenu.open = false;
        if (workspaces[view]) renderWorkspace(view);
        if (view === "diagnostics" && state.dataset) loadDiagnostics();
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
        if (panels.dataset.view === "diagnostics") {
            for (const plot of Object.values(diagnostics)) plot.chart?.frame.reset();
            return;
        }
        const workspace = workspaces[panels.dataset.view];
        for (const plot of workspace ? [workspace] : Object.values(plots)) plot.chart?.frame.reset();
    });

    bindDownloads(key => {
        if (!state.dataset) return null;
        const epochs = data => ({first: data.epoch_range.first.id, last: data.epoch_range.last.id});
        const values = {
            "spectrum-preview": () => [state.id],
            "light-preview": () => [plots.light.data.channel],
            spectrum: () => workspaces.spectrum.curves.map(({data}) => data.observation?.id ?? epochs(data)),
            light: () => workspaces.light.curves.map(curve => curve.data.channel),
            rms: () => [epochs(diagnostics.rms.data)],
            tsys: () => [epochs(diagnostics.tsys.data)],
            diagnostics: () => [epochs(diagnostics.rms.data)],
            integrated: () => {
                const data = diagnostics.integrated.data;
                const [lower, upper] = data.channel_bounds;
                return [{...epochs(data), lower, upper}];
            },
        }[key]();
        const kind = key === "light-preview" ? "light" : key;
        return {url: state.dataset.export_urls[kind], timeSeries: !kind.startsWith("spectrum"), values};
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
        updateDiagnosticMarkers();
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
            for (const control of [logColors, colorPalette, byId("average-epochs"), byId("integrate-interval"),
                ...rangeMenu.querySelectorAll("button")]) {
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

    function diagnosticTrace(data, values, name, color, valueLabel, connected) {
        const x = state.separateEpochs ? Float64Array.from(data.observation_ids,
            id => state.observations.get(id).ordinal) : data.mjd;
        return {id: name, name, x, y: values, mjd: data.mjd, points: true, connected, color, valueLabel};
    }

    function updateDiagnosticMarkers() {
        for (const plot of Object.values(diagnostics)) {
            if (!plot.chart || !plot.data) continue;
            const index = state.observations.get(state.id).ordinal - plot.data.epoch_range.first_epoch;
            const trace = plot.chart.traces[0];
            plot.chart.setMarker(index < 0 || index >= plot.data.observation_ids.length || !trace
                ? null : {x: trace.x[index], y: trace.y[index]});
        }
    }

    function drawDiagnostic(plot, trace, label) {
        plot.chart ??= new LinePlot(plot.node, {
            click: index => selectObservation(plot.data.observation_ids[index]),
            error: error => { diagnosticsStatus.textContent = failureText(error); },
        });
        plot.node.scientificPlot = plot.chart;
        plot.chart.setData([trace], {x: canvasTimeAxis(), y: {title: label}}, true);
    }

    function drawDiagnostics() {
        const pol = diagnosticPol.value;
        const colors = traceColors();
        const data = diagnostics.rms.data;
        const connect = connectDiagnostics.checked;
        if (data) {
            const rmsUnit = data.mixed_units ? "RMS (mixed FITS units)" : amplitudeLabel(data).replace("Amplitude", "RMS");
            const temperature = diagnosticTrace(data, data.tsys, "Tsys", colors.I, "Tsys (K)", connect);
            const rms = diagnosticTrace(data, data.rms[pol], `RMS · ${pol}`, colors[pol], rmsUnit, connect && !data.mixed_units);
            drawDiagnostic(diagnostics.rms, rms, rmsUnit);
            drawDiagnostic(diagnostics.tsys, temperature, "Tsys (K)");
        }
        const integrated = diagnostics.integrated.data;
        if (integrated) {
            const unit = integrated.integrated_unit ?? "amplitude unit undeclared × km/s";
            const label = `Integrated intensity (${unit})`;
            const trace = diagnosticTrace(integrated, integrated.amplitude[pol], `Integrated · ${pol}`, colors[pol], label, connect);
            drawDiagnostic(diagnostics.integrated, {...trace, error: integrated.rms[pol], errorLabel: "Integrated RMS"}, label);
        }
        updateDiagnosticMarkers();
    }

    async function loadDiagnostics() {
        const {endpoint, ...epochs} = selectedEpochRange();
        const range = `${endpoint.first}:${endpoint.last}`;
        if (diagnosticRange === range) return;
        diagnosticRange = range;
        diagnostics.rms.request?.abort();
        const controller = diagnostics.rms.request = new AbortController();
        const requestSignal = AbortSignal.any([signal, controller.signal]);
        const target = new URL(state.dataset.diagnostics_url, location.href);
        target.search = new URLSearchParams(endpoint);
        diagnosticsStatus.textContent = "Loading observation diagnostics…";
        try {
            const data = await scienceArrays.read(target, {
                kind: "diagnostics", datasetId: state.dataset.dataset_id, revision: state.dataset.revision, ...epochs,
            }, requestSignal);
            if (requestSignal.aborted) return;
            diagnostics.rms.data = diagnostics.tsys.data = data;
            for (const kind of ["rms", "tsys", "diagnostics"]) {
                document.querySelector(`[data-export="${kind}"]`).disabled = false;
            }
            byId("diagnostic-epochs").textContent = `Epochs ${epochs.firstEpoch}–${epochs.lastEpoch}`;
            const missing = data.tsys.reduce((count, sample) => count + Number(!Number.isFinite(sample)), 0);
            byId("tsys-status").textContent = missing ? `Tsys unavailable for ${missing} of ${data.tsys.length} observations.` : "";
            diagnosticsStatus.textContent = data.warnings.join(" ");
            drawDiagnostics();
            reset.disabled = false;
        } catch (error) {
            if (!requestSignal.aborted) {
                diagnosticRange = null;
                diagnosticsStatus.textContent = failureText(error);
            }
        }
    }

    on(diagnosticPol, "change", drawDiagnostics);
    on(connectDiagnostics, "change", drawDiagnostics);
    on(document, "viewer-theme", drawDiagnostics);

    on(byId("integrate-interval"), "click", async () => {
        const plot = diagnostics.integrated;
        const {endpoint, ...epochs} = selectedEpochRange();
        const [start, end] = state.selectionBounds?.y ?? [0, plots.dynamic.data.velocity.length - 1];
        const lower = start + 1;
        const upper = end + 1;
        if (upper - lower < 3) {
            actionStatus.textContent = "Choose velocity bounds with at least two channels strictly between them.";
            return;
        }
        plot.request?.abort();
        const controller = plot.request = new AbortController();
        const requestSignal = AbortSignal.any([signal, controller.signal]);
        const target = new URL(state.dataset.integration_url, location.href);
        target.search = new URLSearchParams({...endpoint, lower, upper});
        actionStatus.textContent = "Integrating selected epochs…";
        try {
            const data = await scienceArrays.read(target, {
                kind: "integrated", datasetId: state.dataset.dataset_id, revision: state.dataset.revision,
                ...epochs, lower, upper,
            }, requestSignal);
            if (requestSignal.aborted) return;
            plot.data = data;
            document.querySelector('[data-export="integrated"]').disabled = false;
            const [a, b] = data.sampled_channels;
            const span = [data.velocity_start[0], data.velocity_end[0]].map(value => value.toFixed(4)).join(" to ");
            byId("integration-range").textContent =
                `Epochs ${epochs.firstEpoch}–${epochs.lastEpoch} · Bounds ${lower}–${upper} (exclusive) · Sampled channels ${a}–${b} · ${span} km/s`;
            selectView(byId("tab-diagnostics"));
            drawDiagnostics();
            reset.disabled = false;
            actionStatus.textContent = data.warnings.join(" ");
        } catch (error) {
            if (!requestSignal.aborted) actionStatus.textContent = failureText(error);
        }
    });

    function drawPreview(key) {
        const {chart, data} = plots[key];
        const scatter = key === "light";
        const trace = canvasTrace(data, state.polarization, scatter, traceColors()[state.polarization], connectPreview.checked);
        const selection = plotSelection(scatter ? "x" : "y");
        const linked = scatter ? state.epochRange : state.velocityRange;
        const refit = plots[key].refit && (scatter ? data.channel === state.channel + 1 :
            data.observation.id === state.id);
        const visible = refit && linked && plotGeometry.visibleBins(
            plots.dynamic.chart[scatter ? "xEdges" : "yEdges"], linked);
        chart.setData([{...trace, id: "preview", name: previewName(key, data)}],
            {x: scatter ? canvasTimeAxis() : canvasVelocity, y: {title: amplitudeLabel(data)}}, true, selection, visible || null);
        if (!plots[key].ready || refit) {
            chart.frame.setRange({x: linked, y: null});
            if (refit) plots[key].refit = false;
        }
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

    function openMenu(event) {
        const matrix = plots.dynamic.data;
        if (matrix?.polarization !== state.polarization) return;
        event.preventDefault();
        menuSelection = {
            datasetId: state.dataset.dataset_id, revision: state.dataset.revision,
            id: state.id, channel: state.channel, polarization: state.polarization,
            velocity: matrix.velocity[state.channel],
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
            const label = isSpectrum ? `[${state.observations.get(selected.id).ordinal - 1}] ${data.observation.utc}` : `Channel ${data.channel} · ${data.selected_velocity.toFixed(4)} km/s`;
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
    on(rangeMenu, "toggle", () => {
        if (!rangeMenu.open) return;
        const items = rangeSummary.nextElementSibling;
        const anchor = rangeSummary.getBoundingClientRect();
        const left = Math.max(4, Math.min(anchor.left, window.innerWidth - items.offsetWidth - 4));
        const top = anchor.bottom + items.offsetHeight + 4 <= window.innerHeight
            ? anchor.bottom : Math.max(4, anchor.top - items.offsetHeight);
        items.style.left = `${left}px`;
        items.style.top = `${top}px`;
    });
    on(document, "keydown", event => {
        if (event.key !== "Escape") return;
        if (!menu.hidden) {
            closeMenu();
            plots.dynamic.node.focus({preventScroll: true});
            event.preventDefault();
        } else if (rangeMenu.open) {
            rangeMenu.open = false;
            rangeSummary.focus();
            event.preventDefault();
        }
    });
    for (const type of ["resize", "scroll"]) on(window, type, () => {
        closeMenu();
        rangeMenu.open = false;
    }, {passive: true});

    function showMetadata(data) {
        const table = document.createElement("table");

        for (const [key, value] of Object.entries(data.metadata)) {
            const row = table.insertRow();
            const label = document.createElement("th");
            label.scope = "row";
            label.textContent = key;
            row.append(label);
            const cell = row.insertCell();
            cell.textContent = value;
            cell.tabIndex = 0;
            cell.addEventListener("click", () => {
                table.querySelector("[aria-selected=true]")?.removeAttribute("aria-selected");
                cell.setAttribute("aria-selected", "true");
                cell.focus();
            });
            cell.addEventListener("focus", () => {
                table.querySelector("[aria-selected=true]")?.removeAttribute("aria-selected");
                cell.setAttribute("aria-selected", "true");
            });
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
                title: "Observation number",
                ticks: ([low, high], count) => plotGeometry.ticks(
                    [Math.max(1, low), Math.min(high, state.dataset.observations.length)], count, 1),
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
                    for (const key of ["spectrum", "light"]) plots[key].refit = true;
                    selectObservation(plot.data.observation_ids[column]);
                    selectChannel(channel, plot.data.velocity);
                    for (const key of ["spectrum", "light"]) {
                        const plot = plots[key];
                        const current = key === "spectrum" ? plot.data?.observation.id === state.id :
                            plot.data?.channel === state.channel + 1;
                        if (plot.ready && current) drawPreview(key);
                    }
                },
                change: (frame, axes) => {
                    if (axes.includes("x")) linkRange(frame.manual.x ? frame.range.x : null, "epochRange", "light");
                    if (axes.includes("y")) linkRange(frame.manual.y ? frame.range.y : null, "velocityRange", "spectrum");
                    // Reset Zoom (toolbar, global button, double-click or B)
                    // restores both scientific intervals. Ordinary navigation does not.
                    if (axes.includes("x") && axes.includes("y") && !frame.manual.x && !frame.manual.y) {
                        state.selectionBounds = null;
                        showScientificRange();
                    }
                    fitLinkedPreviews(axes.map(axis => axis === "x" ? "light" : "spectrum"));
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
                setMapDefaults();
                if (!old) fitLinkedPreviews();
            }
            chart.normalize(colorPalette.value, logColors.checked);
            plot.node.hidden = false;
            chart.frame.draw();
            plot.ready = true;
            reset.disabled = false;
            plot.status.textContent = data.warnings.join(" ");
            setPlotControls("dynamic", true);
            showScientificRange();
            if (state.channel === null) selectChannel(Math.floor(data.velocity.length / 2), data.velocity);
            updateMarkers();
        } catch (error) {
            if (!request.signal.aborted) failPlot("dynamic", error);
        }
    }

    function fullSelectionBounds(matrix) {
        return {x: [0, matrix.observation_ids.length - 1], y: [0, matrix.velocity.length - 1]};
    }

    function showScientificRange() {
        const {x, y} = state.selectionBounds ?? fullSelectionBounds(plots.dynamic.data);
        byId("scientific-range").textContent = `Epochs ${x[0] + 1}–${x[1] + 1} · Channels ${y[0] + 1}–${y[1] + 1}`;
    }

    function selectedEpochRange() {
        const [start, end] = state.selectionBounds?.x ?? [0, state.observationIds.length - 1];
        const endpoint = {first: state.observationIds[start], last: state.observationIds[end]};
        return {endpoint, firstEpoch: start + 1, lastEpoch: end + 1, observationIds: state.observationIds.slice(start, end + 1)};
    }

    on(byId("average-epochs"), "click", async () => {
        const {endpoint, ...epochs} = selectedEpochRange();
        const target = new URL(state.dataset.average_url, location.href);
        target.search = new URLSearchParams(endpoint);
        const polarization = state.polarization;
        const workspace = workspaces.spectrum;
        const controller = new AbortController();
        const requestSignal = AbortSignal.any([signal, controller.signal]);
        workspace.requests.add(controller);
        const label = `Epochs ${epochs.firstEpoch}–${epochs.lastEpoch}`;
        actionStatus.textContent = `Averaging ${label.toLowerCase()}…`;
        try {
            const data = await scienceArrays.read(target, {
                kind: "average", datasetId: state.dataset.dataset_id, revision: state.dataset.revision, ...epochs,
            }, requestSignal);
            if (requestSignal.aborted) return;
            workspace.curves.push({data, polarization, name: `Mean · ${label} · ${polarization}`, uid: String(nextCurveId++)});
            workspace.dirty = true;
            selectView(byId("tab-spectrum"));
            actionStatus.textContent = data.warnings.join(" ");
        } catch (error) {
            if (!requestSignal.aborted) actionStatus.textContent = failureText(error);
        } finally {
            workspace.requests.delete(controller);
        }
    });

    function plotSelection(axis) {
        const {chart, data} = plots.dynamic;
        if (!chart || !data) return null;
        const indices = fullSelectionBounds(data)[axis];
        const edges = chart[`${axis}Edges`];
        return {indices, range: [edges[indices[0]], edges[indices[1] + 1]]};
    }

    function setMapDefaults() {
        const {frame} = plots.dynamic.chart;
        // Navigation limits and reset defaults always describe the full data.
        // Explicit analysis indices never constrain either linked camera.
        const ranges = {x: plotSelection("x").range, y: plotSelection("y").range};
        frame.limits = ranges;
        frame.setDefaults(ranges, frame.labels);
    }

    function fitLinkedPreviews(keys = ["spectrum", "light"]) {
        for (const key of keys) {
            const plot = plots[key];
            plot.refit = true;
            if (plot.ready) drawPreview(key);
        }
    }

    function applySelectionBounds(axis, side, index) {
        const {chart} = plots.dynamic;
        const edges = chart[`${axis}Edges`];
        const range = [...chart.frame.range[axis]];
        range[side] = edges[index + side];
        // The camera may be disjoint from the analysis interval. If the new
        // edge crosses its opposite edge, use the full extent on that side.
        if (range[0] >= range[1]) range[1 - side] = chart.frame.defaults[axis][1 - side];
        const unchanged = range.every((value, i) => value === chart.frame.range[axis][i]);
        chart.frame.setRange({[axis]: range}, true);
        // Even an unchanged camera boundary is an explicit fit action.
        if (unchanged) fitLinkedPreviews([axis === "x" ? "light" : "spectrum"]);
        showScientificRange();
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
        if (!Number.isInteger(index) || index < 0) return;
        // Keep the previous valid scientific interval when an endpoint
        // would invert it, but still honor the requested camera boundary.
        if (side === 0 ? index <= limits[axis][1] : index >= limits[axis][0]) {
            limits[axis][side] = index;
            state.selectionBounds = limits;
        }
        if (rangeMenu.open) rangeSummary.focus();
        rangeMenu.open = false;
        applySelectionBounds(axis, side, index);
    }));

    on(byId("reset-range"), "click", () => {
        state.selectionBounds = null;
        if (rangeMenu.open) rangeSummary.focus();
        rangeMenu.open = false;
        plots.dynamic.chart.frame.reset();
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
        if (panels.dataset.view === "diagnostics") loadDiagnostics();
        loadMatrix();
    } catch (error) {
        if (signal.aborted) return;
        byId("dataset-status").textContent = failureText(error);
        for (const plot of Object.values(plots)) plot.status.textContent = "";
    }
}
