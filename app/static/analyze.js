// /analyze page: upload, create a job, wait, then chain the next step
// (for example preprocess, then a map or a shift graph).

async function pollJob(jobId) {
    while (true) {
        const res = await fetch(`/api/jobs/${jobId}`);
        let data;
        try {
            data = await res.json();
        } catch (e) {
            throw new Error("Could not read the job.");
        }
        if (!res.ok) throw new Error(data.error || "Could not read the job.");
        if (data.status === "finished" || data.status === "failed") return data;
        await new Promise((r) => setTimeout(r, 1500));
    }
}

// --- 1) Preprocessing ---
document.getElementById("preproc-run").addEventListener("click", async () => {
    const status = document.getElementById("preproc-status");
    try {
        status.textContent = "Uploading files...";
        const topologyPath = await uploadFile(document.getElementById("topology-file"));
        const trajectoryPath = await uploadFile(document.getElementById("trajectory-file"));
        const stride = parseInt(document.getElementById("stride").value, 10);
        const molecule = document.getElementById("molecule-type").value;

        status.textContent = "Running preprocessing...";
        const jobId = await createJob("preprocess", {
            topology_path: topologyPath,
            trajectory_path: trajectoryPath,
            stride,
            molecule,
        });
        const result = await pollJob(jobId);
        if (result.status === "failed") { status.textContent = result.error_message; return; }

        status.textContent = `Done. Matrix ready at results/${jobId}/${result.outputs.outputs[0]}`;
    } catch (e) {
        status.textContent = e.message;
    }
});

// --- 2) Trajectory map ---
// True until the user types a color range. The seismic default -7..7 then
// returns to 0..7 when a sequential map is chosen again. A typed range stays.
let seismicRangeUntouched = true;

function mapLimit(id) {
    return document.getElementById(id);
}

function readMapLimit(input) {
    if (input.value.trim() === "") return null;
    const value = Number(input.value);
    return Number.isFinite(value) ? value : null;
}

function writeMapLimits(vmin, vmax) {
    mapLimit("map-vmin").value = String(vmin);
    mapLimit("map-vmax").value = String(vmax);
}

function isSeismicCode(code) {
    return code === "1" || code === "3";
}

document.getElementById("map-cmap").addEventListener("change", () => {
    const code = document.getElementById("map-cmap").value;
    const vmin = readMapLimit(mapLimit("map-vmin"));
    const vmax = readMapLimit(mapLimit("map-vmax"));
    const symmetric = vmin !== null && vmax !== null && Math.abs(vmin + vmax) < 1e-9 && vmax > 0;
    if (isSeismicCode(code) && !symmetric) {
        let magnitude = Math.max(Math.abs(vmin ?? 0), Math.abs(vmax ?? 0));
        if (!Number.isFinite(magnitude) || magnitude === 0) magnitude = 7;
        const stillDefault = seismicRangeUntouched && magnitude === 7;
        writeMapLimits(-magnitude, magnitude);
        seismicRangeUntouched = stillDefault;
    } else if (
        (code === "0" || code === "2" || code === "4")
        && seismicRangeUntouched
        && vmin === -7
        && vmax === 7
    ) {
        writeMapLimits(0, 7);
    }
});

function onMapLimitInput() {
    seismicRangeUntouched = false;
    const code = document.getElementById("map-cmap").value;
    if (!isSeismicCode(code)) return;
    const value = readMapLimit(this);
    if (value === null || value === 0) return;
    const magnitude = Math.abs(value);
    writeMapLimits(-magnitude, magnitude);
}

document.getElementById("map-vmin").addEventListener("input", onMapLimitInput);
document.getElementById("map-vmax").addEventListener("input", onMapLimitInput);

document.getElementById("map-run").addEventListener("click", async () => {
    const status = document.getElementById("map-status");
    try {
        const cmap = parseInt(document.getElementById("map-cmap").value, 10);
        const vmin = parseFloat(document.getElementById("map-vmin").value);
        const vmax = parseFloat(document.getElementById("map-vmax").value);
        if ((cmap === 1 || cmap === 3) && !(Number.isFinite(vmin) && Number.isFinite(vmax) && vmax > 0 && Math.abs(vmin + vmax) < 1e-9)) {
            status.textContent = "The color range must be symmetric around zero.";
            return;
        }
        status.textContent = "Uploading matrix...";
        const csvPath = await uploadFile(document.getElementById("map-csv-file"));
        const jobId = await createJob("matrix2map", {
            csv_path: csvPath,
            title: document.getElementById("map-title").value,
            vmin,
            vmax,
            cmap,
        });
        goToResults(jobId);
    } catch (e) {
        status.textContent = e.message;
    }
});

// --- 3) Shift graph (matrix2shift -> shift2graph) ---
document.getElementById("shift-run").addEventListener("click", async () => {
    const status = document.getElementById("shift-status");
    try {
        status.textContent = "Uploading matrix...";
        const csvPath = await uploadFile(document.getElementById("shift-csv-file"));
        const shiftJobId = await createJob("matrix2shift", {
            csv_path: csvPath,
            res1: parseInt(document.getElementById("res1").value, 10),
            res2: parseInt(document.getElementById("res2").value, 10),
            time1: parseInt(document.getElementById("time1").value, 10),
            time2: parseInt(document.getElementById("time2").value, 10),
        });
        status.textContent = "Computing shift data...";
        const shiftResult = await pollJob(shiftJobId);
        if (shiftResult.status === "failed") { status.textContent = shiftResult.error_message; return; }

        const shiftCsvPath = `results/${shiftJobId}/${shiftResult.outputs.outputs[0]}`;
        const graphParams = {
            shift_csv_path: shiftCsvPath,
            title: "Shift graph",
            label: "region",
            roll_avg: document.getElementById("roll-avg").value.trim() === ""
                ? 0
                : parseInt(document.getElementById("roll-avg").value, 10),
            color: document.getElementById("shift-color").value,
        };
        const yMin = document.getElementById("y-min").value;
        const yMax = document.getElementById("y-max").value;
        if (yMin !== "") graphParams.y_min = parseFloat(yMin);
        if (yMax !== "") graphParams.y_max = parseFloat(yMax);
        const graphJobId = await createJob("shift2graph", graphParams);
        goToResults(graphJobId);
    } catch (e) {
        status.textContent = e.message;
    }
});

// --- 4) Average / difference ---
async function runCombine(functionName) {
    const status = document.getElementById("combine-status");
    try {
        status.textContent = "Uploading matrices...";
        const pathA = await uploadFile(document.getElementById("matrix-a-file"));
        const pathB = await uploadFile(document.getElementById("matrix-b-file"));
        const params = functionName === "matrix_average"
            ? { csv_paths: [pathA, pathB] }
            : { csv_path_a: pathA, csv_path_b: pathB };
        const jobId = await createJob(functionName, params);
        goToResults(jobId);
    } catch (e) {
        status.textContent = e.message;
    }
}

document.getElementById("average-run").addEventListener("click", () => runCombine("matrix_average"));
document.getElementById("subtract-run").addEventListener("click", () => runCombine("matrix_subtract"));
