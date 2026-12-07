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
    const state = {
        dataset: null, observations: new Map(), id: null, polarization: "I", velocity: null,
        selectedVelocity: null, epochRange: null, velocityRange: null,
        separateEpochs: false, buttons: new Map(),
    };
    const config = {displaylogo: false, scrollZoom: true};
    const panels = byId("view-panels");
    const tabs = [...document.querySelectorAll("[data-view][role=tab]")];
    const reset = byId("reset-zoom");
    const readout = byId("channel-readout");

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
    for (const plot of Object.values(plots)) observer.observe(plot.node);

    reset.addEventListener("click", () => {
        state.epochRange = state.velocityRange = null;
        for (const plot of Object.values(plots)) {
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

    function marker(value, vertical) {
        if (value === null || value === undefined) return null;
        const style = {type: "line", line: {color: color("--crosshair"), width: 1, dash: "dot"}};
        return vertical
            ? {...style, x0: value, x1: value, xref: "x", y0: 0, y1: 1, yref: "paper"}
            : {...style, y0: value, y1: value, yref: "y", x0: 0, x1: 1, xref: "paper"};
    }

    function markers(key) {
        const x = state.id ? epochCoordinates([state.id])[0] : null;
        const velocity = state.selectedVelocity ?? state.velocity;
        return {
            dynamic: [marker(x, true), marker(velocity, false)],
            spectrum: [marker(velocity, true)],
            light: [marker(x, true)],
        }[key].filter(Boolean);
    }

    function updateMarkers() {
        for (const [key, plot] of Object.entries(plots)) {
            if (plot.ready && !plot.node.hidden) Plotly.relayout(plot.node, {shapes: markers(key)});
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
            shapes: markers(key),
        };
    }

    document.addEventListener("viewer-theme", async () => {
        for (const [key, plot] of Object.entries(plots)) {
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
                shapes: markers(key),
            });
            if (key !== "dynamic") {
                const colors = Object.values(traceColors());
                const update = {"line.color": colors, "marker.color": colors};
                if (key === "light") update["error_y.color"] = colors;
                await Plotly.restyle(plot.node, update);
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

    function lineTraces(data, x, scatter) {
        return Object.entries(traceColors()).map(([name, color]) => ({
            type: "scatter", x, y: data.amplitude[name], name,
            mode: scatter ? "markers" : "lines",
            marker: {color, size: 6}, line: {color, width: 1.5},
            ...(scatter ? {
                customdata: data.observation_ids,
                error_y: {type: "data", array: data.rms[name], visible: true, color},
            } : {}),
        }));
    }

    const velocityAxis = {title: {text: "Radio velocity (km/s)"}};
    const range = (bounds) => bounds ? {range: bounds, autorange: false} : {};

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
        refresh("spectrum", state.observations.get(id).spectrum_url, data => [
            lineTraces(data, data.velocity, false),
            layout("spectrum", {...velocityAxis, ...range(state.velocityRange)},
                {title: {text: amplitudeLabel(data)}}),
        ], data => {
            showMetadata(data);
            if (state.velocity === null) selectVelocity(data.velocity[Math.floor(data.velocity.length / 2)]);
        });
    }

    function selectVelocity(velocity) {
        if (!Number.isFinite(velocity) || state.velocity === velocity) return;
        state.velocity = velocity;
        state.selectedVelocity = null;
        readout.textContent = "Reading channel…";
        updateMarkers();
        const endpoint = new URL(state.dataset.light_curve_url, location.href);
        endpoint.searchParams.set("velocity", velocity);
        refresh("light", endpoint, data => [
            lineTraces(data, epochCoordinates(data.observation_ids), true),
            layout("light", {...timeAxis(), ...range(state.epochRange)}, {title: {
                text: amplitudeLabel(data),
            }}),
        ], data => {
            state.selectedVelocity = data.selected_velocity;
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
        node.on("plotly_click", ({points: [point]}) => {
            if (!point) return;
            if (key === "dynamic") selectObservation(node.data[0].meta[point.pointNumber?.[1]]);
            if (key === "light") selectObservation(point.customdata);
            if (key !== "light") selectVelocity(key === "dynamic" ? point.y : point.x);
        });
        if (key === "dynamic") node.on("plotly_relayout", event => {
            linkRange(event, "xaxis", "epochRange", "light");
            linkRange(event, "yaxis", "velocityRange", "spectrum");
        });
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
            loadMatrix();
        });
        selectObservation(observations[0].id);
        loadMatrix();
    } catch (error) {
        byId("dataset-status").textContent = error.message;
        for (const plot of Object.values(plots)) plot.status.textContent = "";
    }
}
