// /analyze page: upload a CSV, or open /analyze?from=<token> to use a
// finished preprocessing result. The map and the shift graph open their
// result at once. Preprocessing stays on this page and links to its result.
// Average and difference take uploaded CSVs and then open their result.
// /analyze?from=<token> shows only the map and the shift graph, hides their
// file pickers, and sends that token instead of a matrix path. When that
// result stores a residue count and a frame count, the shift form uses them. The browser
// polls /api/jobs/<token> while it waits and opens /result/<token>. Average
// is its own section. Its cap comes from GET /api/limits and falls back to
// eight. Difference is a later section and always uses exactly two, A minus B.
// While a job runs,
// the status line shows the elapsed time. Any status other than finished
// shows error_message, or a fallback that names the status.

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

function chosenMatrixPath(fileInput) {
    return uploadFile(fileInput);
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

function sectionOf(element) {
    return element.closest("section.workflow");
}

function clearFieldError(section, field) {
    if (!section) return;
    section.querySelectorAll(`[data-error-for="${field}"]`).forEach((slot) => {
        slot.textContent = "";
        slot.hidden = true;
    });
}

function clearSectionErrors(section) {
    section.querySelectorAll(".field-error").forEach((slot) => {
        slot.textContent = "";
        slot.hidden = true;
    });
}

function showSectionErrors(section, fields) {
    clearSectionErrors(section);
    if (!fields) return;
    Object.entries(fields).forEach(([field, message]) => {
        section.querySelectorAll(`[data-error-for="${field}"]`).forEach((slot) => {
            slot.textContent = message;
            slot.hidden = false;
        });
    });
}

function onFieldEdited(event) {
    const field = event.target.getAttribute("data-field");
    if (!field) return;
    clearFieldError(sectionOf(event.target), field);
}

document.addEventListener("input", onFieldEdited);
document.addEventListener("change", onFieldEdited);

async function applyFromMode() {
    const token = parentToken();
    if (!token) return;
    for (const id of ["preprocess-section", "average-section", "difference-section"]) {
        document.getElementById(id).hidden = true;
    }
    document.querySelectorAll(".matrix-file").forEach((element) => {
        element.hidden = true;
    });
    const note = document.createElement("p");
    note.id = "from-note";
    note.textContent = "The matrix comes from the finished preprocessing result.";
    document.getElementById("map-section").prepend(note);
    try {
        const res = await fetch(`/api/jobs/${encodeURIComponent(token)}`);
        if (!res.ok) return;
        const data = await res.json();
        const meta = data.metadata || {};
        if (!Number.isInteger(meta.n_residues) || !Number.isInteger(meta.n_frames)) return;
        document.getElementById("res1").value = "1";
        document.getElementById("res2").value = String(meta.n_residues);
        document.getElementById("time1").value = "2";
        document.getElementById("time2").value = String(meta.n_frames + 1);
    } catch (e) {
        // A bad token still submits as from_token. The server error is shown then.
    }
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
    const section = document.getElementById("preprocess-section");
    whileRunning(button, async () => {
        clearSectionErrors(section);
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
        } catch (e) {
            status.textContent = e.message;
            showSectionErrors(section, e.fields);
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
    const section = document.getElementById("map-section");
    clearFieldError(section, "vmin");
    clearFieldError(section, "vmax");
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
    const section = document.getElementById("map-section");
    whileRunning(button, async () => {
        clearSectionErrors(section);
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
            const job = fromToken
                ? await createJob("matrix2map", fields, { fromToken })
                : await createJob("matrix2map", {
                    ...fields,
                    csv_path: await chosenMatrixPath(document.getElementById("map-csv-file")),
                });
            goToResults(job.token);
        } catch (e) {
            showStatusError(status, e);
            showSectionErrors(section, e.fields);
        }
    });
});

// --- 3) Shift graph ---
document.getElementById("shift-run").addEventListener("click", () => {
    const button = document.getElementById("shift-run");
    const status = document.getElementById("shift-status");
    const section = document.getElementById("shift-section");
    whileRunning(button, async () => {
        clearSectionErrors(section);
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
            const job = fromToken
                ? await createJob("shift", params, { fromToken })
                : await createJob("shift", {
                    ...params,
                    csv_path: await chosenMatrixPath(document.getElementById("shift-csv-file")),
                });
            goToResults(job.token);
        } catch (e) {
            showStatusError(status, e);
            showSectionErrors(section, e.fields);
        }
    });
});

// --- 4) Average ---
let averageCap = 8;

function applyAverageCap(count) {
    averageCap = count;
    document.getElementById("average-intro").textContent =
        `Mean of two or more matrices of the same shape, up to ${count}.`;
    document.getElementById("average-limit").textContent =
        `You can average at most ${count} matrices.`;
    updateAverageControls();
}

async function loadAverageCap() {
    try {
        const response = await fetch("/api/limits");
        if (!response.ok) return;
        const data = await response.json();
        const count = data.max_average_matrices;
        if (!Number.isInteger(count) || count < 2) return;
        applyAverageCap(count);
    } catch (e) {
        // The page keeps the fallback of eight.
    }
}

function matrixLetter(index) {
    return String.fromCharCode(65 + index);
}

function averageEntries() {
    const fixed = [
        document.getElementById("matrix-a-file"),
        document.getElementById("matrix-b-file"),
    ];
    const extra = [...document.querySelectorAll("#average-extra .average-row input")];
    return fixed.concat(extra);
}

function renumberAverageRows() {
    [...document.querySelectorAll("#average-extra .average-row")].forEach((row, index) => {
        const letter = matrixLetter(index + 2);
        row.querySelector(".row-file-label").textContent = `Matrix ${letter} file`;
    });
}

function updateAverageControls() {
    const atLimit = averageEntries().length >= averageCap;
    document.getElementById("average-add").disabled = atLimit;
    document.getElementById("average-limit").hidden = !atLimit;
}

document.getElementById("average-add").addEventListener("click", () => {
    if (averageEntries().length >= averageCap) return;
    const letter = matrixLetter(averageEntries().length);
    const row = document.createElement("div");
    row.className = "average-row";
    const fileLabel = document.createElement("label");
    const fileText = document.createElement("span");
    fileText.className = "row-file-label";
    fileText.textContent = `Matrix ${letter} file`;
    const file = document.createElement("input");
    file.type = "file";
    file.setAttribute("data-field", "csv_paths");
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
    row.append(fileLabel, remove);
    document.getElementById("average-extra").appendChild(row);
    updateAverageControls();
});

document.getElementById("average-run").addEventListener("click", () => {
    const button = document.getElementById("average-run");
    const status = document.getElementById("average-status");
    const section = document.getElementById("average-section");
    whileRunning(button, async () => {
        clearSectionErrors(section);
        try {
            status.textContent = "Reading matrices...";
            const paths = [];
            for (const file of averageEntries()) {
                paths.push(await chosenMatrixPath(file));
            }
            const params = { csv_paths: paths };
            if (document.getElementById("average-comparable").checked) {
                params.comparable_confirmed = true;
            }
            const job = await createJob("matrix_average", params);
            status.textContent = "Running...";
            const result = await pollJob(job.token, status);
            if (result.status !== "finished") { status.textContent = failureMessage(result); return; }
            const matrix = (result.outputs || []).find((item) => item.id === "average.csv");
            if (!matrix) { status.textContent = "The average file is missing."; return; }
            goToResults(job.token);
        } catch (e) {
            showStatusError(status, e);
            showSectionErrors(section, e.fields);
        }
    });
});

// --- 5) Difference ---
document.getElementById("subtract-run").addEventListener("click", () => {
    const button = document.getElementById("subtract-run");
    const status = document.getElementById("difference-status");
    const section = document.getElementById("difference-section");
    whileRunning(button, async () => {
        clearSectionErrors(section);
        try {
            status.textContent = "Reading matrices...";
            const params = {
                csv_path_a: await chosenMatrixPath(document.getElementById("diff-a-file")),
                csv_path_b: await chosenMatrixPath(document.getElementById("diff-b-file")),
            };
            if (document.getElementById("difference-comparable").checked) {
                params.comparable_confirmed = true;
            }
            const job = await createJob("matrix_subtract", params);
            status.textContent = "Running...";
            const result = await pollJob(job.token, status);
            if (result.status !== "finished") { status.textContent = failureMessage(result); return; }
            const matrix = (result.outputs || []).find((item) => item.id === "difference.csv");
            if (!matrix) { status.textContent = "The difference file is missing."; return; }
            goToResults(job.token);
        } catch (e) {
            showStatusError(status, e);
            showSectionErrors(section, e.fields);
        }
    });
});

updateAverageControls();
loadAverageCap();
applyFromMode();
