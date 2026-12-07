"use strict";

class HeatmapGL {
    static vertex = `#version 300 es
        void main() {
            vec2 position = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
            gl_Position = vec4(position * 2.0 - 1.0, 0.0, 1.0);
        }`;

    static fragment = `#version 300 es
        precision highp float;
        precision highp int;
        uniform highp sampler2D samples;
        uniform highp isampler2D xBins;
        uniform highp isampler2D yBins;
        uniform ivec2 lookupWidth;
        uniform ivec4 tile;
        uniform vec2 bounds;
        uniform bool logarithmic;
        uniform vec4 palette[7];
        uniform int stops;
        out vec4 pixel;

        void main() {
            ivec2 p = ivec2(gl_FragCoord.xy);
            int x = texelFetch(xBins, ivec2(p.x % lookupWidth.x, p.x / lookupWidth.x), 0).r - tile.x;
            int y = texelFetch(yBins, ivec2(p.y % lookupWidth.y, p.y / lookupWidth.y), 0).r - tile.y;
            if (x < 0 || y < 0 || x >= tile.z || y >= tile.w) discard;
            float value = texelFetch(samples, ivec2(x, y), 0).r;
            if (isnan(value) || isinf(value)) discard;
            float fraction = 0.0;
            if (!logarithmic || value > 0.0) {
                if (logarithmic) value = log(value);
                fraction = clamp((value - bounds.x) / (bounds.y - bounds.x), 0.0, 1.0);
            }
            vec3 rgb = palette[0].yzw;
            for (int i = 1; i < stops; i++) {
                vec4 right = palette[i];
                vec4 left = palette[i - 1];
                rgb = mix(left.yzw, right.yzw, clamp((fraction - left.x) / (right.x - left.x), 0.0, 1.0));
                if (fraction <= right.x) break;
            }
            pixel = vec4(rgb, 1.0);
        }`;

    constructor(canvas, tileLimit = Infinity) {
        this.canvas = canvas;
        this.gl = canvas.getContext("webgl2", {alpha: true, antialias: false, depth: false, stencil: false});
        if (!this.gl) throw new Error("WebGL2 is unavailable.");
        const gl = this.gl;
        this.maxTextureSize = gl.getParameter(gl.MAX_TEXTURE_SIZE);
        this.limit = Math.min(this.maxTextureSize, tileLimit);
        this.maxViewport = gl.getParameter(gl.MAX_VIEWPORT_DIMS);
        const debug = gl.getExtension("WEBGL_debug_renderer_info");
        this.renderer = gl.getParameter(debug?.UNMASKED_RENDERER_WEBGL ?? gl.RENDERER);
        this.tiles = [];
        this.axes = [];
        this.palette = new Float32Array(28);
        try {
            this.program = this.compileProgram();
            this.vao = gl.createVertexArray();
            if (!this.vao || this.limit < 1) throw new Error("Could not allocate WebGL resources.");
            gl.bindVertexArray(this.vao);
            gl.useProgram(this.program);
            this.uniforms = Object.fromEntries(
                ["samples", "xBins", "yBins", "lookupWidth", "tile", "bounds", "logarithmic", "palette[0]", "stops"]
                    .map(name => [name, gl.getUniformLocation(this.program, name)]));
            for (const [unit, name] of ["samples", "xBins", "yBins"].entries()) gl.uniform1i(this.uniforms[name], unit);
        } catch (error) {
            this.dispose();
            throw error;
        }
    }

    compileProgram() {
        const gl = this.gl;
        const program = gl.createProgram();
        if (!program) throw new Error("Could not allocate a WebGL shader program.");
        try {
            for (const [type, source] of [[gl.VERTEX_SHADER, HeatmapGL.vertex], [gl.FRAGMENT_SHADER, HeatmapGL.fragment]]) {
                const shader = gl.createShader(type);
                if (!shader) throw new Error("Could not allocate a WebGL shader.");
                try {
                    gl.shaderSource(shader, source);
                    gl.compileShader(shader);
                    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
                        throw new Error(`Heatmap shader: ${gl.getShaderInfoLog(shader)}`);
                    }
                    gl.attachShader(program, shader);
                } finally {
                    gl.deleteShader(shader);
                }
            }
            gl.linkProgram(program);
            if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
                throw new Error(`Heatmap program: ${gl.getProgramInfoLog(program)}`);
            }
            return program;
        } catch (error) {
            gl.deleteProgram(program);
            throw error;
        }
    }

    texture(unit, format, width, height, layout, type, values, previous) {
        const gl = this.gl;
        const texture = previous ?? gl.createTexture();
        if (!texture) throw new Error("Could not allocate a heatmap texture.");
        gl.activeTexture(gl.TEXTURE0 + unit);
        gl.bindTexture(gl.TEXTURE_2D, texture);
        if (!previous) {
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        }
        gl.texImage2D(gl.TEXTURE_2D, 0, format, width, height, 0, layout, type, values);
        if (gl.getError() !== gl.NO_ERROR) {
            gl.deleteTexture(texture);
            throw new Error("The graphics device could not allocate or upload a heatmap texture.");
        }
        return texture;
    }

    load(samples, columns, rows) {
        const gl = this.gl;
        this.clearTiles();
        this.conversionError = 0;
        const float32 = samples instanceof Float32Array;
        // Staging is bounded independently of a driver's maximum texture size.
        const rowLimit = Math.min(this.limit, Math.max(1, Math.floor(4_194_304 / Math.min(columns, this.limit))));
        for (let y = 0; y < rows; y += rowLimit) {
            const height = Math.min(rowLimit, rows - y);
            for (let x = 0; x < columns; x += this.limit) {
                const width = Math.min(this.limit, columns - x);
                let values;
                if (float32 && width === columns) {
                    values = samples.subarray(y * columns, (y + height) * columns);
                } else {
                    values = new Float32Array(width * height);
                    for (let row = 0; row < height; row++) {
                        const start = (y + row) * columns + x;
                        values.set(samples.subarray(start, start + width), row * width);
                    }
                }
                for (let row = 0; row < height; row++) {
                    for (let col = 0; col < width; col++) {
                        const value = values[row * width + col];
                        const native = samples[(y + row) * columns + x + col];
                        if (!Number.isFinite(native)) continue;
                        if (!Number.isFinite(value) || (native !== 0 && Math.abs(value) < 1.1754943508222875e-38)) {
                            throw new Error("This intensity range requires Canvas 2D color rendering.");
                        }
                        if (!float32) this.conversionError = Math.max(this.conversionError, Math.abs(native - value));
                    }
                }
                const texture = this.texture(0, gl.R32F, width, height, gl.RED, gl.FLOAT, values);
                this.tiles.push({x, y, width, height, texture});
            }
        }
        this.textureBytes = columns * rows * 4;
    }

    lookup(unit, bins) {
        const gl = this.gl;
        const old = this.axes[unit - 1];
        if (old?.bins === bins) return old.width;
        const width = Math.min(this.maxTextureSize, bins.length);
        const height = Math.ceil(bins.length / width);
        let values = bins;
        if (width * height !== bins.length) {
            values = new Int32Array(width * height);
            values.set(bins);
        }
        const texture = this.texture(unit, gl.R32I, width, height, gl.RED_INTEGER, gl.INT, values, old?.texture);
        this.axes[unit - 1] = {width, bins, texture};
        return width;
    }

    draw(frame, bins, xEdges, yEdges, region, color) {
        const gl = this.gl;
        const {pixelWidth: width, pixelHeight: height, scaleX, scaleY} = frame;
        if (width > this.maxViewport[0] || height > this.maxViewport[1]) {
            throw new Error("The plot exceeds the graphics device's viewport size.");
        }
        if (this.canvas.width !== width) this.canvas.width = width;
        if (this.canvas.height !== height) this.canvas.height = height;
        if (gl.drawingBufferWidth !== width || gl.drawingBufferHeight !== height) {
            throw new Error("The graphics device could not allocate the heatmap drawing buffer.");
        }
        gl.viewport(0, 0, width, height);
        gl.disable(gl.SCISSOR_TEST);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT);
        if (!region) return;
        const bounds = color.bounds.map(value => Math.fround(color.logarithmic ? Math.log(value) : value));
        if (!bounds.every(Number.isFinite) || !(bounds[1] > bounds[0]) || !Number.isFinite(Math.fround(bounds[1] - bounds[0]))) {
            throw new Error("These color limits require Canvas 2D color rendering.");
        }
        const xWidth = this.lookup(1, bins.x);
        const yWidth = this.lookup(2, bins.y);
        this.allocatedBytes = this.textureBytes + 4 * (width * height +
            xWidth * Math.ceil(bins.x.length / xWidth) + yWidth * Math.ceil(bins.y.length / yWidth));
        const uniforms = this.uniforms;
        gl.uniform2i(uniforms.lookupWidth, xWidth, yWidth);
        gl.uniform2fv(uniforms.bounds, bounds);
        gl.uniform1i(uniforms.logarithmic, color.logarithmic);
        for (const [i, [stop, r, g, b]] of color.palette.entries()) this.palette.set([stop, r / 255, g / 255, b / 255], i * 4);
        gl.uniform4fv(uniforms["palette[0]"], this.palette);
        gl.uniform1i(uniforms.stops, color.palette.length);
        const {left, top, right, bottom} = frame.rect;
        gl.enable(gl.SCISSOR_TEST);
        gl.activeTexture(gl.TEXTURE0);
        for (const tile of this.tiles) {
            if (tile.x > region.columns[1] || tile.x + tile.width <= region.columns[0] ||
                tile.y > region.channels[1] || tile.y + tile.height <= region.channels[0]) continue;
            const x0 = Math.floor(Math.max(left, frame.x.toPixel(xEdges[tile.x])) * scaleX);
            const x1 = Math.ceil(Math.min(right, frame.x.toPixel(xEdges[tile.x + tile.width])) * scaleX);
            const y0 = height - Math.ceil(Math.min(bottom, frame.y.toPixel(yEdges[tile.y])) * scaleY);
            const y1 = height - Math.floor(Math.max(top, frame.y.toPixel(yEdges[tile.y + tile.height])) * scaleY);
            if (x1 <= x0 || y1 <= y0) continue;
            gl.scissor(x0, y0, x1 - x0, y1 - y0);
            gl.bindTexture(gl.TEXTURE_2D, tile.texture);
            gl.uniform4i(uniforms.tile, tile.x, tile.y, tile.width, tile.height);
            gl.drawArrays(gl.TRIANGLES, 0, 3);
        }
        gl.disable(gl.SCISSOR_TEST);
    }

    clearTiles() {
        for (const tile of this.tiles) this.gl.deleteTexture(tile.texture);
        this.tiles.length = 0;
        this.textureBytes = 0;
    }

    dispose() {
        this.clearTiles();
        const gl = this.gl;
        for (const axis of this.axes) gl.deleteTexture(axis.texture);
        this.axes = [];
        if (this.vao) gl.deleteVertexArray(this.vao);
        if (this.program) gl.deleteProgram(this.program);
    }
}
