"use strict";

const byId = (id) => document.getElementById(id);
const upload = byId("upload-form");
upload.addEventListener("submit", () => {
    byId("upload-status").textContent = "Uploading and validating FITS files…";
    upload.querySelector("button").disabled = true;
});
window.addEventListener("pageshow", () => {
    upload.querySelector("button").disabled = false;
    byId("upload-status").textContent = "";
});

const datasetUrl = byId("viewer").dataset.datasetUrl;
if (datasetUrl) startViewer(datasetUrl);

async function startViewer(url) {
    const plotColors = {I: "#22c55e", V: "#c084fc", LHC: "#ef4444", RHC: "#3b82f6"};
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
    const config = {responsive: true, displaylogo: false, scrollZoom: true};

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
        const style = {type: "line", line: {color: "#f7b955", width: 1, dash: "dot"}};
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

    function layout(key, xaxis, yaxis) {
        const axis = {gridcolor: "#3e454d", zerolinecolor: "#555d66"};
        return {
            margin: {l: 77, b: 55, r: 28, t: 12},
            paper_bgcolor: "#212529", plot_bgcolor: "#1b1f23",
            font: {color: "#dee2e6"}, hovermode: "closest",
            xaxis: {...axis, ...xaxis}, yaxis: {...axis, ...yaxis},
            uirevision: state.dataset.revision,
            shapes: markers(key),
        };
    }

    async function refresh(key, endpoint, figure, apply = () => {}) {
        const plot = plots[key];
        plot.request?.abort();
        const controller = new AbortController();
        plot.request = controller;
        plot.status.textContent = "Loading…";
        plot.status.classList.remove("text-warning");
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
            plot.status.textContent = data.warnings.join(" ");
            updateMarkers();
        } catch (error) {
            if (controller.signal.aborted) return;
            plot.node.hidden = true;
            plot.status.classList.add("text-warning");
            plot.status.textContent = error.message;
        }
    }

    function lineTraces(data, x, scatter) {
        return Object.entries(plotColors).map(([name, color]) => ({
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
        table.className = "table table-hover table-striped table-sm mb-0";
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
        if (!Number.isFinite(velocity)) return;
        state.velocity = velocity;
        state.selectedVelocity = null;
        updateMarkers();
        const endpoint = new URL(state.dataset.light_curve_url, location.href);
        endpoint.searchParams.set("velocity", velocity);
        refresh("light", endpoint, data => [
            lineTraces(data, epochCoordinates(data.observation_ids), true),
            layout("light", {...timeAxis(), ...range(state.epochRange)}, {title: {
                text: `${amplitudeLabel(data)}<br>Channel ${data.channel} · ${data.selected_velocity.toFixed(4)} km/s`,
            }}),
        ], data => { state.selectedVelocity = data.selected_velocity; });
    }

    function loadMatrix() {
        const endpoint = new URL(state.dataset.dynamic_url, location.href);
        endpoint.searchParams.set("pol", state.polarization);
        refresh("dynamic", endpoint, data => [[{
            type: "heatmap", x: epochCoordinates(data.observation_ids), y: data.velocity,
            z: data.amplitude, colorscale: "Jet", hoverongaps: false,
            meta: data.observation_ids,
            colorbar: {title: {text: amplitudeLabel(data), side: "top"}, thickness: 15},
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
            button.className = "list-group-item list-group-item-action small py-1 text-truncate";
            button.textContent = item.filename;
            button.title = `${item.filename} · ${item.utc} UTC`;
            button.dataset.observationId = item.id;
            button.addEventListener("click", () => selectObservation(item.id));
            state.buttons.set(item.id, button);
            byId("file-selector-list").append(button);
        });
        byId("dataset-status").textContent = `${observations.length} observation(s) · ${observations[0].source}`;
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
