// /analyze page: upload a file or pick a finished matrix from the result menus,
// then create one job. The map and the shift graph open their result at once.
// Preprocessing stays on this page. Average and difference select the new
// matrix for the map. /analyze?from=<token> shows only the map and the shift
// graph, hides their result menus and file pickers, and sends that token
// instead of a matrix path. The browser polls /api/jobs/<token> while it waits
// and opens /result/<token>. An input path
// results/<job id>/<file> still uses the job id. Average is its own section
// and can take up to eight matrices. Difference is a later section and always
// uses exactly two, A minus B. While a job runs, the status line shows the
// elapsed time. Any status other than finished shows error_message, or a
// fallback that names the status.

function elapsedClock(startedAt) {
    const started = new Date(startedAt);
    if (!startedAt || Number.isNaN(started.getTime())) return "";
    const seconds = Math.max(0, Math.floor((Date.now() - started.getTime()) / 1000));
    const minutes = Math.floor(seconds / 60);
    const rest = String(seconds % 60).padStart(2, "0");
    return `${minutes}:${rest}`;
}

function failureMessage(result) {
    return result.error_message || `The job ended with status ${result.status}.`;
}

async function pollJob(token, statusEl) {
    while (true) {
        const res = await fetch(`/api/jobs/${encodeURIComponent(token)}`);
        let data;
        try {
            data = await res.json();
        } catch (e) {
            throw new Error("Could not read the job.");
        }
        if (!res.ok) throw new Error(data.error || "Could not read the job.");
        if (data.status !== "queued" && data.status !== "running") return data;
        if (statusEl) {
            const clock = elapsedClock(data.started_at);
            if (clock) statusEl.textContent = `Running for ${clock}`;
        }
        await new Promise((r) => setTimeout(r, 1500));
    }
}

function localClock(timestamp) {
    const date = new Date(timestamp);
    if (Number.isNaN(date.getTime())) return "";
    const hours = String(date.getHours()).padStart(2, "0");
    const minutes = String(date.getMinutes()).padStart(2, "0");
    const seconds = String(date.getSeconds()).padStart(2, "0");
    return `${hours}:${minutes}:${seconds}`;
}

function matrixOptionLabel(item) {
    const time = localClock(item.created_at);
    let text = item.label || "";
    if (time) text = text ? `${text}, ${time}` : time;
    if (Number.isFinite(item.n_residues) && Number.isFinite(item.n_frames)) {
        text += ` (${item.n_residues} x ${item.n_frames})`;
    }
    return text;
}

async function refreshMatrices() {
    const res = await fetch("/api/matrices");
    if (!res.ok) throw new Error("Could not list matrices.");
    const data = await res.json();
    document.querySelectorAll("select.matrix-select").forEach((select) => {
        const current = select.value;
        select.replaceChildren();
        const blank = document.createElement("option");
        blank.value = "";
        blank.textContent = "Select a result";
        select.appendChild(blank);
        for (const item of data.matrices) {
            const option = document.createElement("option");
            option.value = item.path;
            option.textContent = matrixOptionLabel(item);
            if (item.n_residues != null) option.dataset.residues = String(item.n_residues);
            if (item.n_frames != null) option.dataset.frames = String(item.n_frames);
            select.appendChild(option);
        }
        if ([...select.options].some((option) => option.value === current)) select.value = current;
    });
    return data.matrices;
}

async function chosenMatrixPath(fileInput, select) {
    if (fileInput.files && fileInput.files.length > 0) return uploadFile(fileInput);
    if (select.value) return select.value;
    throw new Error("Choose a matrix.");
}

function selectResult(selectId, path) {
    const select = document.getElementById(selectId);
    const file = document.getElementById(select.dataset.file);
    if (file) file.value = "";
    if ([...select.options].some((option) => option.value === path)) {
        select.value = path;
        select.dispatchEvent(new Event("change"));
    }
}

function resultFileLink(token, name, label) {
    const link = document.createElement("a");
    link.href = "/api/results/"
        + encodeURIComponent(token) + "/"
        + encodeURIComponent(name);
    link.download = name;
    link.textContent = label;
    return link;
}

function parentToken() {
    return new URLSearchParams(window.location.search).get("from");
}

function showStatusError(status, error) {
    status.replaceChildren(document.createTextNode(error.message));
    if (!error.token) return;
    const link = document.createElement("a");
    link.href = `/result/${encodeURIComponent(error.token)}`;
    link.textContent = "Open the existing result";
    status.appendChild(document.createTextNode(" "));
    status.appendChild(link);
}

function applyFromMode() {
    if (!parentToken()) return;
    for (const id of ["preprocess-section", "average-section", "difference-section"]) {
        document.getElementById(id).hidden = true;
    }
    document.querySelectorAll(".reuse-source, .matrix-file, .reuse-note").forEach((element) => {
        element.hidden = true;
    });
    const note = document.createElement("p");
    note.id = "from-note";
    note.textContent = "The matrix comes from the finished preprocessing result.";
    document.getElementById("map-section").prepend(note);
}

function showRefreshError(status, error) {
    const note = document.createElement("span");
    note.textContent = error.message;
    status.appendChild(document.createTextNode(" "));
    status.appendChild(note);
}

async function whileRunning(button, action) {
    button.disabled = true;
    try {
        await action();
    } finally {
        button.disabled = false;
    }
}

// --- 1) Preprocessing ---
document.getElementById("preproc-run").addEventListener("click", () => {
    const button = document.getElementById("preproc-run");
    const status = document.getElementById("preproc-status");
    whileRunning(button, async () => {
        try {
            status.textContent = "Uploading files...";
            const topologyPath = await uploadFile(document.getElementById("topology-file"));
            const trajectoryInput = document.getElementById("trajectory-file");
            const trajectoryPath = trajectoryInput.files && trajectoryInput.files.length > 0
                ? await uploadFile(trajectoryInput)
                : topologyPath;
            const stride = parseInt(document.getElementById("stride").value, 10);
            const molecule = document.getElementById("molecule-type").value;

            status.textContent = "Running preprocessing...";
            const job = await createJob("preprocess", {
                topology_path: topologyPath,
                trajectory_path: trajectoryPath,
                stride,
                molecule,
            });
            const result = await pollJob(job.token, status);
            if (result.status !== "finished") { status.textContent = failureMessage(result); return; }

            const meta = result.metadata || {};
            const summary = Number.isInteger(meta.n_residues) && Number.isInteger(meta.n_frames)
                ? `Done. ${meta.n_residues} residues, ${meta.n_frames} frames. `
                : "Done. ";
            const files = result.outputs || [];
            status.replaceChildren(document.createTextNode(summary));
            files.forEach((item, index) => {
                if (index > 0) status.appendChild(document.createTextNode(", "));
                const label = item.id === "traj2pdb_output.pdb" ? "Aligned trajectory (PDB)" : item.id;
                status.appendChild(resultFileLink(job.token, item.id, label));
            });
            const openResult = document.createElement("a");
            openResult.href = `/result/${encodeURIComponent(job.token)}`;
            openResult.textContent = "Open the result";
            status.appendChild(document.createTextNode(" "));
            status.appendChild(openResult);
            const matrix = files.find((item) => item.id === "matrix.csv");
            try {
                await refreshMatrices();
                if (matrix) {
                    selectResult("map-matrix", `results/${job.job_id}/${matrix.id}`);
                    selectResult("shift-matrix", `results/${job.job_id}/${matrix.id}`);
                }
            } catch (error) {
                showRefreshError(status, error);
            }
        } catch (e) {
            status.textContent = e.message;
        }
    });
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

document.getElementById("map-run").addEventListener("click", () => {
    const button = document.getElementById("map-run");
    const status = document.getElementById("map-status");
    whileRunning(button, async () => {
        try {
            const cmap = parseInt(document.getElementById("map-cmap").value, 10);
            const vmin = parseFloat(document.getElementById("map-vmin").value);
            const vmax = parseFloat(document.getElementById("map-vmax").value);
            if ((cmap === 1 || cmap === 3) && !(Number.isFinite(vmin) && Number.isFinite(vmax) && vmax > 0 && Math.abs(vmin + vmax) < 1e-9)) {
                status.textContent = "The color range must be symmetric around zero.";
                return;
            }
            status.textContent = "Reading the matrix...";
            const fromToken = parentToken();
            const fields = {
                title: document.getElementById("map-title").value,
                vmin,
                vmax,
                cmap,
            };
            let job;
            if (fromToken) {
                job = await createJob("matrix2map", fields, { fromToken });
            } else {
                fields.csv_path = await chosenMatrixPath(
                    document.getElementById("map-csv-file"),
                    document.getElementById("map-matrix"),
                );
                job = await createJob("matrix2map", fields);
            }
            goToResults(job.token);
        } catch (e) {
            showStatusError(status, e);
        }
    });
});

// --- 3) Shift graph ---
document.getElementById("shift-run").addEventListener("click", () => {
    const button = document.getElementById("shift-run");
    const status = document.getElementById("shift-status");
    whileRunning(button, async () => {
        try {
            status.textContent = "Reading the matrix...";
            const fromToken = parentToken();
            const params = {
                res1: parseInt(document.getElementById("res1").value, 10),
                res2: parseInt(document.getElementById("res2").value, 10),
                time1: parseInt(document.getElementById("time1").value, 10),
                time2: parseInt(document.getElementById("time2").value, 10),
                title: "Shift graph",
                label: "region",
                roll_avg: document.getElementById("roll-avg").value.trim() === ""
                    ? 0
                    : parseInt(document.getElementById("roll-avg").value, 10),
                color: document.getElementById("shift-color").value,
            };
            const yMin = document.getElementById("y-min").value;
            const yMax = document.getElementById("y-max").value;
            if (yMin !== "") params.y_min = parseFloat(yMin);
            if (yMax !== "") params.y_max = parseFloat(yMax);
            let job;
            if (fromToken) {
                job = await createJob("shift", params, { fromToken });
            } else {
                params.csv_path = await chosenMatrixPath(
                    document.getElementById("shift-csv-file"),
                    document.getElementById("shift-matrix"),
                );
                job = await createJob("shift", params);
            }
            goToResults(job.token);
        } catch (e) {
            showStatusError(status, e);
        }
    });
});

// --- 4) Average ---
const AVERAGE_CAP = 8;

function matrixLetter(index) {
    return String.fromCharCode(65 + index);
}

function averageEntries() {
    const fixed = [
        { select: document.getElementById("matrix-a-select"), file: document.getElementById("matrix-a-file") },
        { select: document.getElementById("matrix-b-select"), file: document.getElementById("matrix-b-file") },
    ];
    const extra = [...document.querySelectorAll("#average-extra .average-row")].map((row) => ({
        select: row.querySelector("select"),
        file: row.querySelector("input"),
    }));
    return fixed.concat(extra);
}

function renumberAverageRows() {
    [...document.querySelectorAll("#average-extra .average-row")].forEach((row, index) => {
        const letter = matrixLetter(index + 2);
        row.querySelector(".row-result-label").textContent = `Matrix ${letter} result`;
        row.querySelector(".row-file-label").textContent = `Matrix ${letter} file`;
    });
}

function updateAverageControls() {
    const atLimit = averageEntries().length >= AVERAGE_CAP;
    document.getElementById("average-add").disabled = atLimit;
    document.getElementById("average-limit").hidden = !atLimit;
}

document.getElementById("average-add").addEventListener("click", async () => {
    if (averageEntries().length >= AVERAGE_CAP) return;
    const letter = matrixLetter(averageEntries().length);
    const row = document.createElement("div");
    row.className = "average-row";
    const resultLabel = document.createElement("label");
    const resultText = document.createElement("span");
    resultText.className = "row-result-label";
    resultText.textContent = `Matrix ${letter} result`;
    const select = document.createElement("select");
    select.className = "matrix-select";
    resultLabel.append(resultText, select);
    const fileLabel = document.createElement("label");
    const fileText = document.createElement("span");
    fileText.className = "row-file-label";
    fileText.textContent = `Matrix ${letter} file`;
    const file = document.createElement("input");
    file.type = "file";
    fileLabel.append(fileText, file);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove-row";
    remove.textContent = "Remove";
    remove.addEventListener("click", () => {
        row.remove();
        renumberAverageRows();
        updateAverageControls();
    });
    row.append(resultLabel, fileLabel, remove);
    document.getElementById("average-extra").appendChild(row);
    updateAverageControls();
    try {
        await refreshMatrices();
    } catch (e) {
        document.getElementById("average-status").textContent = e.message;
    }
});

async function finishMatrixJob(status, job, outputName, difference) {
    const files = document.createElement("a");
    files.href = `/result/${encodeURIComponent(job.token)}`;
    files.textContent = "Open the files";
    status.replaceChildren(
        document.createTextNode("Done. "),
        files,
        document.createTextNode(". The matrix is selected for the map."),
    );
    try {
        await refreshMatrices();
        selectResult("map-matrix", `results/${job.job_id}/${outputName}`);
        if (difference) {
            writeMapLimits(-7, 7);
            seismicRangeUntouched = true;
            document.getElementById("map-cmap").value = "1";
            document.getElementById("map-cmap").dispatchEvent(new Event("change"));
        }
    } catch (error) {
        showRefreshError(status, error);
    }
}

document.getElementById("average-run").addEventListener("click", () => {
    const button = document.getElementById("average-run");
    const status = document.getElementById("average-status");
    whileRunning(button, async () => {
        try {
            status.textContent = "Reading matrices...";
            const paths = [];
            for (const entry of averageEntries()) {
                paths.push(await chosenMatrixPath(entry.file, entry.select));
            }
            const job = await createJob("matrix_average", { csv_paths: paths });
            status.textContent = "Running...";
            const result = await pollJob(job.token, status);
            if (result.status !== "finished") { status.textContent = failureMessage(result); return; }
            const matrix = (result.outputs || []).find((item) => item.id === "average.csv");
            if (!matrix) { status.textContent = "The average file is missing."; return; }
            await finishMatrixJob(status, job, matrix.id, false);
        } catch (e) {
            status.textContent = e.message;
        }
    });
});

// --- 5) Difference ---
document.getElementById("subtract-run").addEventListener("click", () => {
    const button = document.getElementById("subtract-run");
    const status = document.getElementById("difference-status");
    whileRunning(button, async () => {
        try {
            status.textContent = "Reading matrices...";
            const job = await createJob("matrix_subtract", {
                csv_path_a: await chosenMatrixPath(
                    document.getElementById("diff-a-file"),
                    document.getElementById("diff-a-select"),
                ),
                csv_path_b: await chosenMatrixPath(
                    document.getElementById("diff-b-file"),
                    document.getElementById("diff-b-select"),
                ),
            });
            status.textContent = "Running...";
            const result = await pollJob(job.token, status);
            if (result.status !== "finished") { status.textContent = failureMessage(result); return; }
            const matrix = (result.outputs || []).find((item) => item.id === "difference.csv");
            if (!matrix) { status.textContent = "The difference file is missing."; return; }
            await finishMatrixJob(status, job, matrix.id, true);
        } catch (e) {
            status.textContent = e.message;
        }
    });
});

document.getElementById("shift-matrix").addEventListener("change", () => {
    const option = document.getElementById("shift-matrix").selectedOptions[0];
    if (!option || option.dataset.residues == null || option.dataset.frames == null) return;
    if (option.dataset.residues === "" || option.dataset.frames === "") return;
    document.getElementById("res1").value = "1";
    document.getElementById("res2").value = option.dataset.residues;
    document.getElementById("time1").value = "2";
    document.getElementById("time2").value = String(Number(option.dataset.frames) + 1);
});

updateAverageControls();
applyFromMode();
if (!parentToken()) {
    refreshMatrices().catch((error) => {
        document.getElementById("map-status").textContent = error.message;
    });
}
