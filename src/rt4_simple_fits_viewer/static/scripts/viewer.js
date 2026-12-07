"use strict";

const byId = (id) => document.getElementById(id);
const datasetUrl = byId("viewer").dataset.datasetUrl;
if (datasetUrl) startViewer(datasetUrl);

async function startViewer(url) {
    const traceColors = () => document.documentElement.dataset.theme === "light"
        ? {I: "#167846", V: "#833b9c", LHC: "#b22636", RHC: "#235ba4"}
        : {I: "#50d187", V: "#d8a2fb", LHC: "#ff727c", RHC: "#76aaff"};
    const color = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    const plots = {
        dynamic: {node: byId("dynamic-spectrum-chart"), status: byId("dynamic-status")},
        spectrum: {node: byId("spectrum-chart"), status: byId("spectrum-status")},
        light: {node: byId("light-curve-chart"), status: byId("light-status")},
    };
    const workspaces = Object.fromEntries(["spectrum", "light"].map(key => [key, {
        node: byId(`${key}-workspace-chart`), tools: byId(`${key}-workspace-tools`),
        curves: [], generation: 0, dirty: true,
    }]));
    const state = {
        dataset: null, observations: new Map(), id: null, polarization: "I", velocity: null,
        channel: null, epochRange: null, velocityRange: null,
        separateEpochs: false, buttons: new Map(),
    };
    const config = {displaylogo: false, scrollZoom: true};
    const panels = byId("view-panels");
    const tabs = [...document.querySelectorAll("[data-view][role=tab]")];
    const reset = byId("reset-zoom");
    const readout = byId("channel-readout");
    const menu = byId("dynamic-menu");
    const actionStatus = byId("workspace-action");
    let menuSelection = null;
    let nextCurveId = 0;
    const allPlots = [...Object.values(plots), ...Object.values(workspaces)];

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
        if (workspaces[view]) renderWorkspace(view);
    }

    tabs.forEach((tab, index) => {
        tab.addEventListener("click", () => selectView(tab));
        tab.addEventListener("keydown", event => {
            const next = {
                ArrowRight: (index + 1) % tabs.length,
                ArrowLeft: (index + tabs.length - 1) % tabs.length,
                Home: 0, End: tabs.length - 1,
            }[event.key];
            if (next === undefined) return;
            event.preventDefault();
            tabs[next].focus();
            selectView(tabs[next]);
        });
    });

    const observer = new ResizeObserver(entries => {
        for (const {target, contentRect} of entries) {
            if (target.data && contentRect.width && contentRect.height) {
                Plotly.Plots.resize(target).catch(() => {});
            }
        }
    });
    for (const plot of allPlots) observer.observe(plot.node);

    reset.addEventListener("click", () => {
        const workspace = workspaces[panels.dataset.view];
        if (!workspace) state.epochRange = state.velocityRange = null;
        for (const plot of workspace ? [workspace] : Object.values(plots)) {
            if (plot.ready) Plotly.relayout(plot.node, {"xaxis.autorange": true, "yaxis.autorange": true});
        }
    });

    async function readJSON(endpoint, signal) {
        const response = await fetch(endpoint, {signal});
        const data = await response.json();
        if (!response.ok) throw new Error(data.error?.message || "The viewer request failed.");
        return data;
    }

    function epochCoordinates(ids) {
        return ids.map(id => {
            const observation = state.observations.get(id);
            return state.separateEpochs ? observation.ordinal : observation.mjd;
        });
    }

    function timeAxis() {
        if (!state.separateEpochs) return {title: {text: "Time (MJD UTC)"}, tickformat: ".4f"};
        const ticks = [...state.observations.values()].filter((item, index, list) =>
            index % Math.ceil(list.length / 8) === 0);
        return {
            title: {text: "Observation order · MJD UTC"},
            tickvals: ticks.map(item => item.ordinal),
            ticktext: ticks.map(item => item.mjd.toFixed(4)),
        };
    }

    function amplitudeLabel(data) {
        const {unit, declared} = data.amplitude_unit;
        if (unit) return `Amplitude (${unit.replace(/[&<>"']/g, "")})`;
        return declared.length ? "Amplitude (conflicting units)" : "Amplitude (unit undeclared)";
    }

    function selectionMarker(key, data) {
        const matrix = plots.dynamic.data;
        const channel = state.channel;
        let x = null;
        let y = null;
        if (matrix?.polarization === state.polarization && channel !== null) {
            const column = matrix.observation_ids.indexOf(state.id);
            const intensity = matrix.amplitude[channel]?.[column];
            if (Number.isFinite(intensity)) {
                if (key === "spectrum" && data.observation.id === state.id) {
                    x = data.velocity[channel];
                    y = intensity;
                } else if (key === "light" && data.channel === channel + 1) {
                    x = epochCoordinates([state.id])[0];
                    y = intensity;
                }
            }
        }
        return {
            type: "scatter", mode: "markers", x: [x], y: [y], uid: "selected-sample",
            marker: {size: 11, color: "#ff53ac", line: {color: "#641239", width: 1.5}},
            showlegend: false, hoverinfo: "skip",
        };
    }

    function updateMarkers() {
        const map = plots.dynamic.node;
        if (plots.dynamic.ready && !map.hidden) {
            const column = map.data[0].meta.indexOf(state.id);
            Plotly.relayout(map, {shapes: heatmapInteraction.shapes(map, column, state.channel)});
        }
        for (const key of ["spectrum", "light"]) {
            const plot = plots[key];
            if (!plot.ready || plot.node.hidden || !plot.data) continue;
            const marker = selectionMarker(key, plot.data);
            Plotly.restyle(plot.node, {x: [marker.x], y: [marker.y]}, [1]);
        }
    }

    function palette() {
        return {
            background: color("--surface"), foreground: color("--foreground"),
            grid: color("--plot-grid"), border: color("--outline"),
            hover: color("--panel"),
        };
    }

    function layout(key, xaxis, yaxis) {
        const colors = palette();
        const axis = {
            gridcolor: colors.grid, zerolinecolor: colors.border,
            spikecolor: color("--crosshair"), spikethickness: 1, spikedash: "dot",
        };
        return {
            autosize: true,
            margin: {l: 67, b: 45, r: key === "dynamic" ? 60 : 16, t: 17},
            paper_bgcolor: colors.background, plot_bgcolor: colors.background,
            font: {color: colors.foreground, size: 12}, hovermode: "closest",
            hoverlabel: {bgcolor: colors.hover, bordercolor: colors.border, font: {color: colors.foreground}},
            legend: {orientation: "h", y: 1.03, yanchor: "bottom", bgcolor: colors.background},
            xaxis: {...axis, ...xaxis}, yaxis: {...axis, ...yaxis},
            uirevision: state.dataset.revision,
        };
    }

    document.addEventListener("viewer-theme", async () => {
        for (const plot of allPlots) {
            await plot.render?.catch(() => {});
            if (!plot.ready) continue;
            const colors = palette();
            await Plotly.relayout(plot.node, {
                paper_bgcolor: colors.background, plot_bgcolor: colors.background,
                "font.color": colors.foreground, "legend.bgcolor": colors.background,
                "hoverlabel.bgcolor": colors.hover, "hoverlabel.bordercolor": colors.border,
                "hoverlabel.font.color": colors.foreground,
                "xaxis.gridcolor": colors.grid, "yaxis.gridcolor": colors.grid,
                "xaxis.zerolinecolor": colors.border, "yaxis.zerolinecolor": colors.border,
                "xaxis.spikecolor": color("--crosshair"), "yaxis.spikecolor": color("--crosshair"),
            });
            const previewKey = ["spectrum", "light"].find(key => plots[key] === plot);
            if (previewKey && plot.node.data.length) {
                const tint = traceColors()[plot.node.data[0].name];
                const update = {"line.color": tint, "marker.color": tint};
                if (previewKey === "light") update["error_y.color"] = tint;
                await Plotly.restyle(plot.node, update, [0]);
            }
        }
    });

    async function refresh(key, endpoint, figure, apply = () => {}) {
        const plot = plots[key];
        plot.request?.abort();
        const controller = new AbortController();
        plot.request = controller;
        plot.status.textContent = "Loading…";
        delete plot.status.dataset.error;
        try {
            const data = await readJSON(endpoint, controller.signal);
            if (controller.signal.aborted || data.revision !== state.dataset.revision ||
                data.dataset_id !== state.dataset.dataset_id) return;
            // Plotly renders asynchronously. Finish any in-flight render before replacing it.
            await plot.render?.catch(() => {});
            if (controller.signal.aborted) return;
            apply(data);
            plot.data = data;
            const [traces, figureLayout] = figure(data);
            plot.node.hidden = false;
            plot.render = Plotly.react(plot.node, traces, figureLayout, config);
            await plot.render;
            if (controller.signal.aborted) return;
            if (!plot.ready) connectPlot(key, plot.node);
            plot.ready = true;
            reset.disabled = false;
            plot.status.textContent = data.warnings.join(" ");
            updateMarkers();
        } catch (error) {
            if (controller.signal.aborted) return;
            plot.node.hidden = true;
            plot.status.dataset.error = "";
            if (key === "light") readout.textContent = "Channel unavailable";
            plot.status.textContent = error.message;
        }
    }

    function lineTrace(data, polarization, scatter, tint) {
        return {
            type: "scatter", x: scatter ? epochCoordinates(data.observation_ids) : data.velocity,
            y: data.amplitude[polarization], name: polarization,
            mode: scatter ? "markers" : "lines",
            marker: {color: tint, size: 6}, line: {color: tint, width: 1.5},
            ...(scatter ? {
                customdata: data.observation_ids,
                error_y: {type: "data", array: data.rms[polarization], visible: true, color: tint},
            } : {}),
        };
    }

    const velocityAxis = {title: {text: "Radio velocity (km/s)"}};
    const range = (bounds) => bounds ? {range: bounds, autorange: false} : {};

    function previewFigure(key, data) {
        const scatter = key === "light";
        return [
            [lineTrace(data, state.polarization, scatter, traceColors()[state.polarization]), selectionMarker(key, data)],
            layout(key, scatter ? {...timeAxis(), ...range(state.epochRange)}
                : {...velocityAxis, ...range(state.velocityRange)},
                {title: {text: amplitudeLabel(data)}}),
        ];
    }

    function recolorPreviews() {
        for (const key of ["spectrum", "light"]) {
            const plot = plots[key];
            if (!plot.ready || plot.node.hidden) continue;
            const trace = lineTrace(plot.data, state.polarization, key === "light", traceColors()[state.polarization]);
            Plotly.restyle(plot.node, {
                y: [trace.y], name: trace.name, "line.color": trace.line.color,
                "marker.color": trace.marker.color,
                ...(trace.error_y ? {"error_y.array": [trace.error_y.array], "error_y.color": trace.error_y.color} : {}),
            }, [0]);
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
        const scatter = key === "light";
        const traces = curves.map(({data, polarization, name, uid}, index) => ({
            ...lineTrace(data, polarization, scatter, curveColors[index % curveColors.length]),
            name, uid,
        }));
        const figure = layout(key, scatter ? timeAxis() : velocityAxis, {
            title: {text: curves.length ? amplitudeLabel(curves[0].data) : "Amplitude"},
        });
        figure.showlegend = curves.length > 0 && legend.checked;
        workspace.render = Plotly.react(workspace.node, traces, figure, config);
        workspace.ready = true;
        reset.disabled = false;
    }

    for (const [key, workspace] of Object.entries(workspaces)) {
        const changed = () => {
            workspace.dirty = true;
            renderWorkspace(key);
        };
        workspace.tools.querySelector("[data-remove]").addEventListener("click", () => {
            workspace.curves.pop();
            changed();
        });
        workspace.tools.querySelector("[data-clear]").addEventListener("click", () => {
            workspace.generation++;
            workspace.curves.length = 0;
            actionStatus.textContent = "";
            changed();
        });
        workspace.tools.querySelector("[data-legend]").addEventListener("change", changed);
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
        const cell = heatmapInteraction.hit(plots.dynamic.node, event);
        const matrix = plots.dynamic.data;
        if (!cell || !Number.isFinite(matrix?.amplitude[cell.channel]?.[cell.column])) return;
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

    menu.addEventListener("click", async event => {
        const key = event.target.closest("[data-add]")?.dataset.add;
        if (!key || !menuSelection) return;
        const selected = menuSelection;
        const workspace = workspaces[key];
        const generation = workspace.generation;
        closeMenu();
        const isSpectrum = key === "spectrum";
        const title = isSpectrum ? "Single Spectrum View" : "Light Curve View";
        actionStatus.textContent = `Adding curve to ${title}…`;
        try {
            const data = await readJSON(isSpectrum ? state.observations.get(selected.id).spectrum_url
                : curveEndpoint(selected.velocity));
            if (workspace.generation !== generation || data.dataset_id !== selected.datasetId ||
                data.revision !== selected.revision) return;
            const label = isSpectrum ? data.observation.filename : `Channel ${data.channel} · ${data.selected_velocity.toFixed(4)} km/s`;
            const safeLabel = label.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
            workspace.curves.push({data, polarization: selected.polarization,
                name: `${safeLabel} · ${selected.polarization}`, uid: String(nextCurveId++)});
            workspace.dirty = true;
            renderWorkspace(key);
            actionStatus.textContent = `Curve added to ${title}.`;
        } catch (error) {
            if (workspace.generation === generation) actionStatus.textContent = error.message;
        }
    });
    document.addEventListener("pointerdown", event => {
        if (!menu.hidden && !menu.contains(event.target)) closeMenu();
    });
    document.addEventListener("keydown", event => {
        if (event.key === "Escape" && !menu.hidden) closeMenu();
    });
    window.addEventListener("resize", closeMenu);
    window.addEventListener("scroll", closeMenu, {passive: true});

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
        if (!state.observations.has(id) || id === state.id) return;
        state.id = id;
        for (const [key, button] of state.buttons) {
            button.classList.toggle("active", key === id);
            button.setAttribute("aria-pressed", String(key === id));
        }
        updateMarkers();
        refresh("spectrum", state.observations.get(id).spectrum_url, data => previewFigure("spectrum", data), data => {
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
        refresh("light", curveEndpoint(velocity), data => previewFigure("light", data), data => {
            readout.textContent = `Channel ${data.channel} · ${data.selected_velocity.toFixed(4)} km/s`;
        });
    }

    function loadMatrix() {
        const endpoint = new URL(state.dataset.dynamic_url, location.href);
        endpoint.searchParams.set("pol", state.polarization);
        refresh("dynamic", endpoint, data => [[{
            type: "heatmap", x: epochCoordinates(data.observation_ids), y: data.velocity,
            z: data.amplitude, colorscale: "Jet", hoverongaps: false,
            meta: data.observation_ids,
            colorbar: {
                title: {text: amplitudeLabel(data), side: "right"}, thickness: 12,
            },
        }], layout("dynamic", timeAxis(), velocityAxis)]);
    }

    function linkRange(event, axis, key, target) {
        const bounds = event[`${axis}.range`] ??
            (event[`${axis}.range[0]`] !== undefined
                ? [event[`${axis}.range[0]`], event[`${axis}.range[1]`]] : undefined);
        if (!bounds && !event[`${axis}.autorange`]) return;
        state[key] = bounds ?? null;
        const linked = plots[target];
        if (linked.ready && !linked.node.hidden) {
            const update = bounds ? {"xaxis.range": bounds} : {"xaxis.autorange": true};
            Plotly.relayout(linked.node, update);
        }
    }

    function connectPlot(key, node) {
        node.on("plotly_click", ({event, points: [point]}) => {
            if (!point || (event && event.button !== 0)) return;
            if (key === "dynamic") {
                const [channel, column] = point.pointNumber;
                const matrix = plots.dynamic.data;
                selectObservation(matrix.observation_ids[column]);
                selectChannel(channel, matrix.velocity);
            } else if (point.curveNumber === 0) {
                if (key === "light") selectObservation(point.customdata);
                else selectChannel(point.pointNumber, plots.dynamic.data?.velocity ?? plots.spectrum.data.velocity);
            }
        });
        if (key === "dynamic") {
            node.addEventListener("contextmenu", openMenu);
            node.on("plotly_relayout", event => {
                linkRange(event, "xaxis", "epochRange", "light");
                linkRange(event, "yaxis", "velocityRange", "spectrum");
            });
        }
    }

    try {
        state.dataset = await readJSON(url);
        const {observations} = state.dataset;
        state.separateEpochs = new Set(observations.map(item => item.mjd)).size !== observations.length;
        observations.forEach((item, index) => {
            state.observations.set(item.id, {...item, ordinal: index + 1});
            const button = document.createElement("button");
            button.type = "button";
            button.className = "observation-button";
            const filename = document.createElement("span");
            const date = document.createElement("small");
            filename.textContent = item.filename;
            date.textContent = `${item.utc.replace("T", " ")} UTC`;
            button.append(filename, date);
            button.title = `${item.filename} · ${item.utc} UTC`;
            button.dataset.observationId = item.id;
            button.addEventListener("click", () => selectObservation(item.id));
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
        byId("polarization").addEventListener("change", event => {
            state.polarization = event.target.value;
            recolorPreviews();
            loadMatrix();
        });
        selectObservation(observations[0].id);
        loadMatrix();
    } catch (error) {
        byId("dataset-status").textContent = error.message;
        for (const plot of Object.values(plots)) plot.status.textContent = "";
    }
}
