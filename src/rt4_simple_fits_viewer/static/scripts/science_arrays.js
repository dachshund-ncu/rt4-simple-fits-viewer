"use strict";

const scienceArrays = (() => {
    const mediaType = "application/vnd.rt4.arrays";
    const polarizations = ["I", "V", "LHC", "RHC"];
    const amplitudes = polarizations.map(pol => `amplitude.${pol}`);
    const errors = polarizations.map(pol => `rms.${pol}`);
    const fields = {
        dynamic: ["velocity", "mjd", "amplitude", "color_rms"],
        spectrum: ["velocity", ...amplitudes],
        light: ["mjd", ...amplitudes, ...errors],
        average: ["velocity", ...amplitudes, ...errors],
        diagnostics: ["mjd", ...errors, "tsys"],
        integrated: ["mjd", ...amplitudes, ...errors, "velocity_start", "velocity_end"],
    };
    const littleEndian = new Uint8Array(new Uint16Array([1]).buffer)[0] === 1;
    const align = (offset, bytes) => Math.ceil(offset / bytes) * bytes;
    const object = value => Boolean(value && typeof value === "object" && !Array.isArray(value));
    const invalid = () => new Error("The scientific array response is invalid. Reload the workspace to retry.");

    function decode(buffer, expected) {
        if (!(buffer instanceof ArrayBuffer) || buffer.byteLength < 8) throw invalid();
        const reader = new DataView(buffer);
        const jsonEnd = 8 + reader.getUint32(4, true);
        const dataStart = align(jsonEnd, 8);
        if (reader.getUint32(0, false) !== 0x52543442 || dataStart > buffer.byteLength) throw invalid();
        let packet;
        try {
            const json = new TextDecoder("utf-8", {fatal: true}).decode(new Uint8Array(buffer, 8, jsonEnd - 8));
            packet = JSON.parse(json);
        } catch {
            throw invalid();
        }
        const names = fields[expected.kind];
        if (!names || !object(packet) || packet.version !== 1 || packet.kind !== expected.kind ||
            packet.byte_order !== "little" || packet.layout !== "C" || packet.missing !== "nonfinite" ||
            !object(packet.data) || !Array.isArray(packet.arrays) || packet.arrays.length !== names.length) throw invalid();
        if (packet.dataset_id !== expected.datasetId || packet.revision !== expected.revision) {
            throw new Error("The dataset changed. Reload the workspace to retrieve its current data.");
        }
        const data = packet.data;
        const plans = [];
        let cursor = 0;
        for (const [index, entry] of packet.arrays.entries()) {
            const name = names[index];
            const mayUseFloat32 = name.startsWith("amplitude.") || name === "amplitude";
            if (!object(entry) || entry.name !== name || (entry.dtype !== "<f8" && !(mayUseFloat32 && entry.dtype === "<f4")) ||
                !Array.isArray(entry.shape) || entry.shape.length !== (name === "amplitude" ? 2 : 1) ||
                !entry.shape.every(size => Number.isSafeInteger(size) && size > 0)) throw invalid();
            const Type = entry.dtype === "<f4" ? Float32Array : Float64Array;
            const [group, pol] = name.split(".");
            if (Object.hasOwn(data, group)) throw invalid();
            const bytes = Type.BYTES_PER_ELEMENT;
            const length = entry.shape.reduce((product, size) => product * size, 1);
            const offset = align(cursor, bytes);
            cursor = offset + length * bytes;
            if (entry.offset !== offset || !Number.isSafeInteger(cursor) || dataStart + cursor > buffer.byteLength) throw invalid();
            plans.push({Type, offset: dataStart + offset, length, shape: entry.shape, group, pol});
        }
        if (dataStart + cursor !== buffer.byteLength) throw invalid();

        const epochs = expected.observationIds;
        if (packet.kind !== "spectrum" && (!Array.isArray(data.observation_ids) ||
            data.observation_ids.length !== epochs.length ||
            !data.observation_ids.every((id, i) => id === epochs[i]))) throw invalid();
        if (["average", "diagnostics", "integrated"].includes(packet.kind) &&
            (data.epoch_range?.first?.id !== epochs[0] || data.epoch_range?.last?.id !== epochs.at(-1) ||
                data.epoch_range?.first_epoch !== expected.firstEpoch || data.epoch_range?.last_epoch !== expected.lastEpoch)) throw invalid();
        if (packet.kind === "dynamic") {
            if (data.polarization !== expected.polarization || plans[1].length !== epochs.length ||
                plans[2].shape[0] !== plans[0].length || plans[2].shape[1] !== epochs.length ||
                plans[3].length !== epochs.length || !Array.isArray(data.dimensions) ||
                data.dimensions.length !== 2 || data.dimensions[0] !== "velocity" ||
                data.dimensions[1] !== "observation") throw invalid();
        } else if (packet.kind === "spectrum") {
            if (data.observation?.id !== expected.observationId ||
                plans.some(plan => plan.length !== plans[0].length)) throw invalid();
        } else if (packet.kind === "average") {
            if (plans.slice(0, 5).some(plan => plan.length !== plans[0].length) ||
                plans.slice(5).some(plan => plan.length !== 1)) throw invalid();
        } else if (packet.kind === "diagnostics") {
            if (plans.some(plan => plan.length !== epochs.length)) throw invalid();
        } else if (packet.kind === "integrated") {
            if (data.channel_bounds?.[0] !== expected.lower || data.channel_bounds?.[1] !== expected.upper ||
                data.sampled_channels?.[0] !== expected.lower + 1 || data.sampled_channels?.[1] !== expected.upper - 1 ||
                plans.some(plan => plan.length !== epochs.length)) throw invalid();
        } else if (!Number.isSafeInteger(data.channel) || data.channel < 1 ||
                   data.requested_velocity !== expected.velocity || !Number.isFinite(data.selected_velocity) ||
                   plans.some(plan => plan.length !== epochs.length)) throw invalid();

        // All offsets, sizes, shapes and scientific identities are checked before any numerical view is made.
        for (const {Type, offset, length, group, pol} of plans) {
            let values;
            if (littleEndian) {
                values = new Type(buffer, offset, length);
            } else {
                const bytes = Type.BYTES_PER_ELEMENT;
                const read = bytes === 4 ? reader.getFloat32.bind(reader) : reader.getFloat64.bind(reader);
                values = new Type(length);
                for (let i = 0; i < length; i++) values[i] = read(offset + i * bytes, true);
            }
            if (pol) {
                if (!Object.hasOwn(data, group)) data[group] = {};
                data[group][pol] = values;
            } else {
                data[group] = values;
            }
        }
        return {...data, dataset_id: packet.dataset_id, revision: packet.revision};
    }

    async function read(endpoint, expected, signal) {
        const response = await fetch(endpoint, {signal, headers: {Accept: mediaType}});
        if (!response.ok) {
            const error = await response.json().catch(() => null);
            throw new Error(error?.error?.message || `The viewer request failed (HTTP ${response.status}). Try again.`);
        }
        if (response.headers.get("Content-Type")?.split(";")[0] !== mediaType) throw invalid();
        const packet = await response.arrayBuffer();
        signal?.throwIfAborted();
        return decode(packet, expected);
    }

    return {read, decode};
})();
