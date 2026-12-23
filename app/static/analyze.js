// /analyze page: choosing a file uploads it. Run waits for that upload.
// Open /analyze?from=<token> to use a finished preprocess, average, or difference result.
// After the server accepts a job, every analysis says Redirecting to result page
// and then opens /result/<token>.
// /analyze?from=<token> shows only the map and the shift graph, keeps Step 2
// visible with the preloaded CSV, hides the file pickers, and sends that token
// instead of a matrix path. When that
// result stores a residue count and a frame count, the shift form uses them. Average
// is its own section. Its cap comes from GET /api/limits and falls back to
// eight. /analyze?sample=<analysis> fills catalog files after that list loads
// and marks each filled upload card with the sample file name, size, and
// CSV dimensions when the catalog has them.
// A SAMPLE DATA LOADED banner then names the sample, links to its example,
// and offers Clear sample. Remove sample file clears one slot and shows
// that file picker again.
// A file chosen before the fill is cancelled so Run sends the sample id.
// /analyze?type=<analysis> opens that analysis tab. Plain /analyze and an
// unknown type leave every analysis unselected. Difference is a later section
// and always uses exactly two, A minus B.
// The page sends at most two uploads at once. A second Run click in a section
// does nothing until the first one finishes. The submit button stays disabled
// until the required files are ready, and the hint under it names what is missing.
// An added average row must be filled or removed. A checked rolling average
// needs a window of at least 1.
// While a job runs, the status line shows the elapsed time. Any status other
// than finished shows error_message, or a fallback that names the status.
// A rejected upload writes its message once, on the field error under that file.
// The side panel shows the live limits and a short note for the chosen analysis.

let redirecting = false;

function redirectToResult(token, statusEl) {
    redirecting = true;
    updateSubmitButtons();
    statusEl.textContent = "Redirecting to result page";
    window.setTimeout(() => {
        window.location.assign(`/result/${encodeURIComponent(token)}`);
    }, 400);
}

// Two at once, matching the server default. Not read from GET /api/limits.
const MAX_CONCURRENT_UPLOADS = 2;
const uploads = new WeakMap();
const sampleSlots = new WeakMap();
const uploadQueue = [];
let activeUploads = 0;

function roleFor(input) {
    const field = input.getAttribute("data-field");
    if (field === "topology_path") return "topology";
    if (field === "trajectory_path") return "trajectory";
    if (field === "csv_path" || field === "csv_paths" || field === "csv_path_a" || field === "csv_path_b") {
        return "matrix";
    }
    return "";
}

function uploadCard(input) {
    return input.closest(".upload-card");
}

function uploadNote(input) {
    const card = uploadCard(input);
    if (card) {
        const inside = card.querySelector(".upload-note");
        if (inside) return inside;
    }
    const anchor = input.closest("label") || input;
    const next = anchor.nextElementSibling;
    if (next && next.classList.contains("upload-note")) return next;
    const note = document.createElement("p");
    note.className = "upload-note";
    anchor.insertAdjacentElement("afterend", note);
    return note;
}

function setSampleLoaded(input, loaded) {
    const card = uploadCard(input);
    if (card) card.classList.toggle("is-sample", loaded);
    input.hidden = Boolean(loaded);
}

function sampleRemoveButton(input) {
    const card = uploadCard(input);
    if (!card) return null;
    let button = card.querySelector(".sample-remove");
    if (button) return button;
    button = document.createElement("button");
    button.type = "button";
    button.className = "sample-remove";
    button.textContent = "Remove sample file";
    button.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        clearSampleSlot(input);
    });
    card.appendChild(button);
    return button;
}

function clearSampleSlot(input) {
    sampleSlots.delete(input);
    setSampleLoaded(input, false);
    updateComparableConfirm();
    const card = uploadCard(input);
    if (card) {
        const button = card.querySelector(".sample-remove");
        if (button) button.remove();
    }
    const note = uploadNote(input);
    note.textContent = "";
    note.classList.remove("is-sample", "error");
    if (card) card.insertAdjacentElement("afterend", note);
    updatePdbBoth();
    updateSubmitButtons();
    if (![...document.querySelectorAll('input[type="file"]')].some((item) => sampleSlots.has(item))) {
        hideSampleBanner();
    }
}

function setUploadNote(input, text, isError) {
    const note = uploadNote(input);
    note.textContent = text;
    note.classList.toggle("error", Boolean(isError));
    note.classList.toggle("is-sample", false);
    if (!isError) setSampleLoaded(input, false);
}

function errorFieldFor(input) {
    const field = input.getAttribute("data-field");
    if (field !== "csv_paths") return field;
    const index = averageEntries().indexOf(input);
    return index >= 0 ? "csv_paths[" + index + "]" : field;
}

function showInputError(input, message) {
    const section = sectionOf(input);
    const field = errorFieldFor(input);
    const slots = section && field
        ? [...section.querySelectorAll(`[data-error-for="${field}"]`)]
        : [];
    if (slots.length) {
        setUploadNote(input, "", false);
        slots.forEach((slot) => {
            slot.textContent = message;
            slot.hidden = false;
        });
        return;
    }
    setUploadNote(input, message, true);
}

function dropQueued(state) {
    const index = uploadQueue.indexOf(state);
    if (index >= 0) uploadQueue.splice(index, 1);
}

function cancelUpload(input) {
    const state = uploads.get(input);
    if (!state) return;
    state.dropped = true;
    dropQueued(state);
    if (state.controller) state.controller.abort();
    if (state.resolve) state.resolve();
    uploads.delete(input);
}

function fileTooLargeMessage(file) {
    const mib = Math.max(1, Math.ceil(file.size / (1024 * 1024)));
    return "File is " + mib + " MiB. The maximum file size is " + maxFileMib + " MiB.";
}

function counted(n, one, many) {
    return n + " " + (n === 1 ? one : many);
}

function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) return "";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) {
        const kib = bytes / 1024;
        return (kib < 10 ? kib.toFixed(1) : String(Math.round(kib))) + " KiB";
    }
    return (bytes / (1024 * 1024)).toFixed(1) + " MiB";
}

function detectedLine(detected) {
    if (detected && Number.isInteger(detected.n_residues) && Number.isInteger(detected.n_frames)) {
        return "Detected: " + counted(detected.n_residues, "residue", "residues")
            + " × " + counted(detected.n_frames, "frame", "frames") + ".";
    }
    return "";
}

function fileReadyNote(name, sizeBytes, detected, undetected) {
    const parts = [];
    if (name) parts.push(name);
    const size = formatBytes(sizeBytes);
    if (size) parts.push(size);
    let text = parts.join(" · ");
    const detectedText = detectedLine(detected);
    if (detectedText) return text ? text + ". " + detectedText : detectedText;
    if (undetected) return text ? text + ". The size was not counted for this file." : "The size was not counted for this file.";
    return text;
}

function detectedNote(data) {
    return fileReadyNote(data.name, data.size_bytes, data.detected, data.detected === null);
}

function hasChosenFile(input) {
    // A failed upload clears the input so the same file can be chosen again.
    // The stored error still means the user picked a file.
    if (input.files && input.files.length > 0) return true;
    if (sampleSlots.has(input)) return true;
    const state = uploads.get(input);
    return Boolean(state && (state.path || state.error));
}

function allowRetry(input) {
    // Clearing the value lets the same file fire change again. The flag
    // ignores the empty change some browsers emit for that assignment.
    input.dataset.retryReset = "1";
    input.value = "";
}

function rememberFailure(input, message) {
    let resolve;
    const promise = new Promise((done) => { resolve = done; });
    resolve();
    uploads.set(input, {
        input: input,
        path: null,
        error: message,
        promise: promise,
        resolve: resolve,
        dropped: false,
    });
    showInputError(input, message);
    allowRetry(input);
}

function onFileChosen(input) {
    if (sampleSlots.has(input)) clearSampleSlot(input);
    else setSampleLoaded(input, false);
    updateComparableConfirm();
    updatePdbBoth();
    updateSubmitButtons();
    if (input.dataset.retryReset === "1") {
        delete input.dataset.retryReset;
        if (!input.files || input.files.length === 0) return;
    }
    cancelUpload(input);
    const file = input.files && input.files[0];
    if (!file) {
        setUploadNote(input, "", false);
        return;
    }
    if (maxFileMib !== null && file.size > maxFileMib * 1024 * 1024) {
        rememberFailure(input, fileTooLargeMessage(file));
        return;
    }
    let resolve;
    const promise = new Promise((done) => { resolve = done; });
    const state = {
        input: input,
        file: file,
        path: null,
        controller: null,
        promise: promise,
        resolve: resolve,
        dropped: false,
    };
    uploads.set(input, state);
    setUploadNote(input, "Waiting to upload…", false);
    uploadQueue.push(state);
    pumpUploads();
}

function pumpUploads() {
    while (activeUploads < MAX_CONCURRENT_UPLOADS && uploadQueue.length > 0) {
        const state = uploadQueue.shift();
        if (state.dropped) continue;
        activeUploads += 1;
        state.controller = new AbortController();
        setUploadNote(state.input, "Uploading…", false);
        sendUpload(state).finally(() => {
            activeUploads -= 1;
            pumpUploads();
        });
    }
}

async function sendUpload(state) {
    try {
        const data = await uploadFile(state.file, roleFor(state.input), state.controller.signal);
        if (state.dropped) return;
        state.path = data.path;
        state.controller = null;
        setUploadNote(state.input, detectedNote(data), false);
        updateSubmitButtons();
    } catch (error) {
        if (state.dropped || (error && error.name === "AbortError")) return;
        state.path = null;
        state.error = (error && error.message) || "Upload failed.";
        showInputError(state.input, state.error);
        allowRetry(state.input);
        updateSubmitButtons();
    } finally {
        if (state.resolve) state.resolve();
    }
}

async function pathFor(input) {
    while (true) {
        if (sampleSlots.has(input) && !uploads.get(input)) {
            return { sample: sampleSlots.get(input).sample };
        }
        const state = uploads.get(input);
        if (!state) throw new Error("Choose a file before starting.");
        await state.promise;
        if (uploads.get(input) !== state) continue;
        if (state.path) return state.path;
        if (state.error) throw new Error(state.error);
        throw new Error("Choose a file before starting.");
    }
}

function parentToken() {
    return new URLSearchParams(window.location.search).get("from");
}

function sampleAnalysis() {
    return new URLSearchParams(window.location.search).get("sample");
}

const ANALYSIS_SECTIONS = {
    preprocessing: "preprocess-section",
    map: "map-section",
    shift: "shift-section",
    average: "average-section",
    difference: "difference-section",
};

function requestedAnalysis() {
    const params = new URLSearchParams(window.location.search);
    const type = params.get("type");
    if (params.get("from")) {
        return type === "shift" ? "shift" : "map";
    }
    const sample = params.get("sample");
    if (sample && ANALYSIS_SECTIONS[sample]) return sample;
    if (type && ANALYSIS_SECTIONS[type]) return type;
    return null;
}

function visibleAnalysisTabs() {
    return [...document.querySelectorAll(".analysis-tab")].filter((tab) => !tab.hidden);
}

const ANALYSIS_SIDE = {
    preprocessing: {
        files: "2 (topology + trajectory)",
        runKey: "runPreprocess",
        help: "/help#input-formats",
        about: "Converts a topology and a trajectory into an aligned backbone PDB and a residue-displacement matrix (CSV). Runs traj2pdb and pdb2csv as one job.",
    },
    map: {
        files: "1 (CSV)",
        runKey: "runMatrix2map",
        help: "/help#trajectory-map",
        about: "Draws a residue-by-frame heatmap from a displacement matrix. Frame 1 is the empty reference, real frames start at 2, and residues start at 1.",
    },
    shift: {
        files: "1 (CSV)",
        runKey: "runShift",
        help: "/help#shift-graph",
        about: "Plots one residue or a residue range over time. Residues start at 1. Frame 1 is the empty reference, so the first real frame is 2.",
    },
    average: {
        files: "",
        runKey: "runMatrixAverage",
        help: "/help#matrix-average",
        about: "Averages two or more compatible CSV matrices of the same shape.",
    },
    difference: {
        files: "2 (CSV)",
        runKey: "runMatrixSubtract",
        help: "/help#difference",
        about: "Subtracts matrix B from matrix A. The download is difference.csv only, not a heatmap image.",
    },
};

function updateAnalyzeSide(analysis) {
    const meta = ANALYSIS_SIDE[analysis] || ANALYSIS_SIDE.preprocessing;
    const files = document.getElementById("limit-files");
    const runTime = document.getElementById("limit-run-time");
    const about = document.getElementById("about-analysis");
    const help = document.getElementById("about-help");
    const side = document.querySelector(".analyze-side");
    if (files) {
        files.textContent = analysis === "average"
            ? "2 to " + averageCap + " CSV"
            : meta.files;
    }
    if (runTime && side) {
        const minutes = side.dataset[meta.runKey];
        if (minutes) runTime.textContent = minutes + " min";
    }
    if (about) about.textContent = meta.about;
    if (help) help.setAttribute("href", meta.help);
}

function showAnalysis(analysis) {
    let chosen = ANALYSIS_SECTIONS[analysis] ? analysis : null;
    if (parentToken() && chosen !== "map" && chosen !== "shift") chosen = "map";
    const empty = chosen === null;
    Object.entries(ANALYSIS_SECTIONS).forEach(([key, sectionId]) => {
        const section = document.getElementById(sectionId);
        const tab = document.getElementById("tab-" + key);
        const active = key === chosen;
        if (section) section.hidden = !active;
        if (tab) {
            tab.setAttribute("aria-selected", active ? "true" : "false");
            tab.tabIndex = active ? 0 : -1;
        }
    });
    if (empty) {
        const first = visibleAnalysisTabs()[0];
        if (first) first.tabIndex = 0;
    }
    const emptyBox = document.getElementById("analysis-empty");
    const layout = document.getElementById("analyze-layout");
    if (emptyBox) emptyBox.hidden = !empty;
    if (layout) layout.hidden = empty;
    if (!empty) updateAnalyzeSide(chosen);
}

function bindAnalysisTabs() {
    document.querySelectorAll(".analysis-tab").forEach((tab) => {
        tab.addEventListener("click", () => {
            if (tab.hidden) return;
            showAnalysis(tab.dataset.analysis);
        });
        tab.addEventListener("keydown", (event) => {
            const tabs = visibleAnalysisTabs();
            const index = tabs.indexOf(tab);
            if (index < 0) return;
            let next = -1;
            if (event.key === "ArrowRight" || event.key === "ArrowDown") next = (index + 1) % tabs.length;
            if (event.key === "ArrowLeft" || event.key === "ArrowUp") next = (index - 1 + tabs.length) % tabs.length;
            if (event.key === "Home") next = 0;
            if (event.key === "End") next = tabs.length - 1;
            if (next < 0) return;
            event.preventDefault();
            tabs[next].focus();
            showAnalysis(tabs[next].dataset.analysis);
        });
    });
}

function bindDropzone(card) {
    if (!card || card.dataset.dropBound === "1") return;
    card.dataset.dropBound = "1";
    card.addEventListener("dragover", (event) => {
        event.preventDefault();
        card.classList.add("is-drop");
    });
    card.addEventListener("dragleave", () => {
        card.classList.remove("is-drop");
    });
    card.addEventListener("drop", (event) => {
        event.preventDefault();
        card.classList.remove("is-drop");
        const input = card.querySelector('input[type="file"]');
        if (!input || !event.dataTransfer || event.dataTransfer.files.length === 0) return;
        input.files = event.dataTransfer.files;
        input.dispatchEvent(new Event("change", { bubbles: true }));
    });
}

function bindDropzones(root) {
    (root || document).querySelectorAll(".upload-card").forEach(bindDropzone);
}

function bindMultiChainDialog() {
    const dialog = document.getElementById("multi-chain-dialog");
    const open = document.getElementById("multi-chain-open");
    if (!dialog || !open) return;
    open.addEventListener("click", () => {
        if (typeof dialog.showModal === "function") dialog.showModal();
    });
}

function shiftText(id, fallback) {
    const input = document.getElementById(id);
    const value = input ? input.value.trim() : "";
    return value === "" ? fallback : value;
}

function showSampleName(input, entry) {
    const note = uploadNote(input);
    const card = uploadCard(input);
    const detail = fileReadyNote(entry.filename, entry.size_bytes, entry.dimensions, false);
    note.textContent = "Sample file loaded: " + detail;
    note.classList.remove("error");
    note.classList.add("is-sample");
    setSampleLoaded(input, true);
    if (card) card.appendChild(note);
    sampleRemoveButton(input);
}

function fillSampleSlot(input, entry) {
    cancelUpload(input);
    input.value = "";
    sampleSlots.set(input, { sample: entry.id, filename: entry.filename });
    showSampleName(input, entry);
    updatePdbBoth();
    updateComparableConfirm();
    updateSubmitButtons();
}

function inputsAreAllSamples(inputs) {
    return inputs.length > 0 && inputs.every((input) => sampleSlots.has(input));
}

function setComparableVisible(checkboxId, visible) {
    const box = document.getElementById(checkboxId);
    if (!box) return;
    const row = box.closest(".check-row");
    const section = box.closest("section");
    const error = section && section.querySelector('[data-error-for="comparable_confirmed"]');
    if (row) row.hidden = !visible;
    if (!visible) {
        box.checked = false;
        if (error) {
            error.textContent = "";
            error.hidden = true;
        }
    }
}

function updateComparableConfirm() {
    setComparableVisible("average-comparable", !inputsAreAllSamples(averageEntries()));
    setComparableVisible("difference-comparable", !inputsAreAllSamples([
        document.getElementById("diff-a-file"),
        document.getElementById("diff-b-file"),
    ]));
}

function comparableConfirmed(checkboxId, inputs) {
    if (inputsAreAllSamples(inputs)) return true;
    return document.getElementById(checkboxId).checked;
}

function clearExtraAverageRows() {
    [...document.querySelectorAll("#average-extra .average-row")].forEach((row) => {
        const file = row.querySelector("input[type=file]");
        if (file) cancelUpload(file);
        row.remove();
    });
    updateAverageControls();
}

let sampleFillPending = false;

const SAMPLE_BANNER = {
    preprocessing: {
        copy: "The preprocessing sample is filled in. You can now run this job.",
        href: "/example/preprocessing",
    },
    map: {
        copy: "The trajectory map sample is filled in. You can now run this job.",
        href: "/example/map",
    },
    shift: {
        copy: "The shift graph sample is filled in. You can now run this job.",
        href: "/example/shift",
    },
    average: {
        copy: "The matrix average sample is filled in. You can now run this job.",
        href: "/example/average",
    },
    difference: {
        copy: "The difference sample is filled in. You can now run this job.",
        href: "/example/difference",
    },
};

function showSampleBanner(analysis) {
    const banner = document.getElementById("sample-banner");
    const copy = document.getElementById("sample-banner-copy");
    const read = document.getElementById("sample-banner-read");
    const info = SAMPLE_BANNER[analysis];
    if (!banner || !copy || !read || !info) return;
    copy.textContent = info.copy;
    read.href = info.href;
    banner.hidden = false;
}

function hideSampleBanner() {
    const banner = document.getElementById("sample-banner");
    if (banner) banner.hidden = true;
}

function clearAllSamples() {
    document.querySelectorAll('input[type="file"]').forEach((input) => {
        if (sampleSlots.has(input)) clearSampleSlot(input);
    });
    hideSampleBanner();
    updateSubmitButtons();
}

async function applySampleMode() {
    const analysis = sampleAnalysis();
    if (!analysis) return;
    const note = document.createElement("p");
    note.id = "sample-note";
    if (parentToken()) {
        note.textContent = "Sample files cannot be combined with a finished preprocessing result.";
        document.querySelector("h1").after(note);
        return;
    }
    const known = {
        preprocessing: true, map: true, shift: true, average: true, difference: true,
    };
    if (!known[analysis]) {
        note.textContent = "Unknown sample analysis.";
        document.querySelector("h1").after(note);
        return;
    }
    showAnalysis(analysis);
    sampleFillPending = true;
    note.textContent = "Loading sample files...";
    document.querySelector("h1").after(note);
    try {
    const res = await fetch("/api/samples");
    const data = await readJson(res);
    if (!res.ok) {
        note.textContent = data.error || "Could not load the sample files.";
        return;
    }
    const byId = {};
    (data.files || []).forEach((entry) => { byId[entry.id] = entry; });
    if (analysis === "preprocessing" && byId.test_protein) {
        fillSampleSlot(document.getElementById("topology-file"), byId.test_protein);
        fillSampleSlot(document.getElementById("trajectory-file"), byId.test_protein);
        document.getElementById("molecule-type").value = "protein";
        document.getElementById("stride").value = "1";
    } else if (analysis === "map" && byId.protein_matrix) {
        fillSampleSlot(document.getElementById("map-csv-file"), byId.protein_matrix);
    } else if (analysis === "shift" && byId.protein_matrix) {
        fillSampleSlot(document.getElementById("shift-csv-file"), byId.protein_matrix);
        document.getElementById("res1").value = "46";
        document.getElementById("res2").value = "47";
        document.getElementById("shift-mode-range").checked = true;
        document.getElementById("time1").value = "2";
        document.getElementById("time2").value = "51";
        document.getElementById("roll-avg-on").checked = true;
        document.getElementById("roll-avg").value = "3";
        updateShiftMode();
        document.getElementById("shift-color").value = "purple";
        document.getElementById("y-min").value = "0";
        document.getElementById("y-max").value = "2";
    } else if (analysis === "average") {
        await loadAverageCap();
        if (averageCap < 3) {
            note.textContent = "The average sample needs three matrices, and the current limit is lower.";
            return;
        }
        clearExtraAverageRows();
        fillSampleSlot(document.getElementById("matrix-a-file"), byId.avg1A);
        fillSampleSlot(document.getElementById("matrix-b-file"), byId.avg2A);
        document.getElementById("average-add").click();
        const extra = document.querySelector("#average-extra input[type=file]");
        if (extra && byId.avg3A) fillSampleSlot(extra, byId.avg3A);
    } else if (analysis === "difference") {
        fillSampleSlot(document.getElementById("diff-a-file"), byId.avg_30223);
        fillSampleSlot(document.getElementById("diff-b-file"), byId.avg_30671);
    }
    note.remove();
    showSampleBanner(analysis);
    updateComparableConfirm();
    updateSubmitButtons();
    } catch (e) {
        note.textContent = "Could not load the sample files.";
    } finally {
        sampleFillPending = false;
    }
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
    const range = document.getElementById("shift-mode-range");
    if (fields.res2 && range && !range.checked) {
        const visible = section.querySelector('[data-error-for="res1"]');
        if (visible && visible.hidden) {
            visible.textContent = fields.res2;
            visible.hidden = false;
        }
    }
}

function onFieldEdited(event) {
    const field = event.target.getAttribute("data-field");
    if (!field) return;
    const section = sectionOf(event.target);
    clearFieldError(section, field);
    if (field !== "csv_paths" || !section) return;
    const index = averageEntries().indexOf(event.target);
    if (index >= 0) clearFieldError(section, `csv_paths[${index}]`);
}

document.addEventListener("input", onFieldEdited);
document.addEventListener("change", onFieldEdited);
document.addEventListener("change", (event) => {
    if (event.target && event.target.type === "file") onFileChosen(event.target);
});

function parentCsvName(data) {
    const outputs = (data && data.outputs) || [];
    for (const item of outputs) {
        if (item && typeof item.id === "string" && item.id.endsWith(".csv")) {
            return item.label || item.id;
        }
    }
    return "matrix.csv";
}

function showFromPreload(sectionId, filename) {
    const section = document.getElementById(sectionId);
    if (!section) return;
    const box = section.querySelector(".input-files");
    if (!box) return;
    box.hidden = false;
    const card = section.querySelector(".matrix-file");
    if (card) card.hidden = true;
    let preload = box.querySelector(".from-preload");
    if (!preload) {
        preload = document.createElement("div");
        preload.className = "upload-card is-sample from-preload";
        preload.innerHTML = (
            '<span class="upload-name">CSV</span>'
            + '<span class="upload-note is-sample"></span>'
            + '<span class="upload-formats">Preloaded automatically from the previous analysis.</span>'
        );
        if (card) card.after(preload);
        else box.appendChild(preload);
    }
    preload.querySelector(".upload-note").textContent = filename;
}

async function applyFromMode() {
    const token = parentToken();
    if (!token) return;
    for (const id of ["preprocess-section", "average-section", "difference-section"]) {
        document.getElementById(id).hidden = true;
    }
    for (const key of ["preprocessing", "average", "difference"]) {
        const tab = document.getElementById("tab-" + key);
        if (tab) tab.hidden = true;
    }
    document.querySelectorAll(".matrix-file").forEach((element) => {
        element.hidden = true;
    });
    showFromPreload("map-section", "matrix.csv");
    showFromPreload("shift-section", "matrix.csv");
    showAnalysis(requestedAnalysis());
    const note = document.createElement("p");
    note.id = "from-note";
    note.textContent = "The matrix comes from the finished preprocessing result.";
    document.querySelector("h1").after(note);
    try {
        const res = await fetch(`/api/jobs/${encodeURIComponent(token)}`);
        if (!res.ok) return;
        const data = await res.json();
        const filename = parentCsvName(data);
        showFromPreload("map-section", filename);
        showFromPreload("shift-section", filename);
        if (data.function === "matrix_subtract") {
            const shiftTab = document.getElementById("tab-shift");
            if (shiftTab) shiftTab.hidden = true;
            const cmap = document.getElementById("map-cmap");
            cmap.value = "1";
            cmap.dispatchEvent(new Event("change"));
            showAnalysis("map");
            note.textContent = "The matrix comes from the finished difference result.";
        } else if (data.function === "matrix_average") {
            note.textContent = "The matrix comes from the finished average result.";
        }
        const meta = data.metadata || {};
        if (!Number.isInteger(meta.n_residues) || !Number.isInteger(meta.n_frames)) return;
        document.getElementById("res1").value = "1";
        document.getElementById("res2").value = String(meta.n_residues);
        document.getElementById("shift-mode-range").checked = meta.n_residues > 1;
        updateShiftMode();
        document.getElementById("time1").value = "2";
        document.getElementById("time2").value = String(meta.n_frames + 1);
    } catch (e) {
        // A bad token still submits as from_token. The server error is shown then.
    }
}

const sectionBusy = new WeakMap();

const SUBMIT_CONTROLS = {
    "preprocess-section": { button: "preproc-run", hint: "preproc-hint", label: "Run preprocessing" },
    "map-section": { button: "map-run", hint: "map-hint", label: "Generate map" },
    "shift-section": { button: "shift-run", hint: "shift-hint", label: "Generate shift graph" },
    "average-section": { button: "average-run", hint: "average-hint", label: "Average" },
    "difference-section": { button: "subtract-run", hint: "difference-hint", label: "Difference (A − B)" },
};

function inputReady(input) {
    if (!input) return false;
    if (sampleSlots.has(input) && !uploads.get(input)) return true;
    const state = uploads.get(input);
    return Boolean(state && state.path);
}

function inputBusy(input) {
    const state = input ? uploads.get(input) : null;
    return Boolean(state && !state.path && !state.error);
}

function inputFailed(input) {
    const state = input ? uploads.get(input) : null;
    return Boolean(state && state.error);
}

function rollingAverageReason() {
    if (!document.getElementById("roll-avg-on").checked) return "";
    const windowSize = parseInt(document.getElementById("roll-avg").value, 10);
    if (!Number.isInteger(windowSize) || windowSize < 1) {
        return "Set a rolling average window of at least 1.";
    }
    return "";
}

function missingSubmitReason(sectionId) {
    if (sectionId === "shift-section") {
        const rollReason = rollingAverageReason();
        if (rollReason) return rollReason;
    }
    if (parentToken() && (sectionId === "map-section" || sectionId === "shift-section")) {
        return "";
    }
    if (sectionId === "preprocess-section") {
        const topology = document.getElementById("topology-file");
        const trajectory = document.getElementById("trajectory-file");
        if (inputBusy(topology) || (!usingOnePdb() && inputBusy(trajectory))) {
            return "Wait for the upload to finish.";
        }
        if (inputFailed(topology) || (!usingOnePdb() && inputFailed(trajectory))) {
            return "Fix the file error before submitting.";
        }
        if (!inputReady(topology)) return "Add a topology file.";
        if (!usingOnePdb() && !inputReady(trajectory)) return "Add a trajectory file.";
        return "";
    }
    if (sectionId === "map-section" || sectionId === "shift-section") {
        const csv = document.getElementById(sectionId === "map-section" ? "map-csv-file" : "shift-csv-file");
        if (inputBusy(csv)) return "Wait for the upload to finish.";
        if (inputFailed(csv)) return "Fix the file error before submitting.";
        if (!inputReady(csv)) return "Add a CSV file.";
        return "";
    }
    if (sectionId === "average-section") {
        const files = averageEntries();
        if (files.some(inputBusy)) return "Wait for the upload to finish.";
        if (files.some(inputFailed)) return "Fix the file error before submitting.";
        if (files.filter(inputReady).length < 2) return "Add at least two CSV matrices.";
        if (files.some((input) => !inputReady(input))) return "Add a CSV file for every matrix.";
        return "";
    }
    if (sectionId === "difference-section") {
        const a = document.getElementById("diff-a-file");
        const b = document.getElementById("diff-b-file");
        if (inputBusy(a) || inputBusy(b)) return "Wait for the upload to finish.";
        if (inputFailed(a) || inputFailed(b)) return "Fix the file error before submitting.";
        if (!inputReady(a) || !inputReady(b)) return "Add matrix A and matrix B.";
        return "";
    }
    return "";
}

function updateSubmitButtons() {
    Object.entries(SUBMIT_CONTROLS).forEach(([sectionId, control]) => {
        const button = document.getElementById(control.button);
        const hint = document.getElementById(control.hint);
        if (!button || !hint) return;
        const section = document.getElementById(sectionId);
        if (sectionBusy.get(section) || redirecting) {
            button.disabled = true;
            button.textContent = "Submitting…";
            hint.textContent = "";
            return;
        }
        const reason = missingSubmitReason(sectionId);
        button.disabled = Boolean(reason);
        button.textContent = control.label;
        hint.textContent = reason;
    });
}

// A second click in this section does nothing until the first request,
// including its uploads, has settled.
async function whileRunning(section, action) {
    if (sampleFillPending || sectionBusy.get(section)) return;
    sectionBusy.set(section, true);
    updateSubmitButtons();
    try {
        await action();
    } finally {
        sectionBusy.set(section, false);
        updateSubmitButtons();
    }
}

// --- 1) Preprocessing ---
document.getElementById("preproc-run").addEventListener("click", () => {
    const status = document.getElementById("preproc-status");
    const section = document.getElementById("preprocess-section");
    whileRunning(section, async () => {
        clearSectionErrors(section);
        try {
            status.textContent = "Waiting for the files...";
            const topologyPath = await pathFor(document.getElementById("topology-file"));
            const trajectoryInput = document.getElementById("trajectory-file");
            const trajectoryPath = usingOnePdb()
                ? topologyPath
                : await pathFor(trajectoryInput);
            const stride = parseInt(document.getElementById("stride").value, 10);
            const molecule = document.getElementById("molecule-type").value;

            status.textContent = "Submitting…";
            const job = await createJob("preprocess", {
                topology_path: topologyPath,
                trajectory_path: trajectoryPath,
                stride,
                molecule,
            });
            redirectToResult(job.token, status);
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
    const status = document.getElementById("map-status");
    const section = document.getElementById("map-section");
    whileRunning(section, async () => {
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
                    csv_path: await pathFor(document.getElementById("map-csv-file")),
                });
            redirectToResult(job.token, status);
        } catch (e) {
            showStatusError(status, e);
            showSectionErrors(section, e.fields);
        }
    });
});

// --- 3) Shift graph ---
document.getElementById("shift-run").addEventListener("click", () => {
    const status = document.getElementById("shift-status");
    const section = document.getElementById("shift-section");
    whileRunning(section, async () => {
        clearSectionErrors(section);
        try {
            status.textContent = "Reading the matrix...";
            const fromToken = parentToken();
            const res1 = parseInt(document.getElementById("res1").value, 10);
            const range = document.getElementById("shift-mode-range").checked;
            const params = {
                res1,
                res2: range ? parseInt(document.getElementById("res2").value, 10) : res1,
                time1: parseInt(document.getElementById("time1").value, 10),
                time2: parseInt(document.getElementById("time2").value, 10),
                title: shiftText("shift-title", "Shift graph"),
                label: shiftText("shift-label", "region"),
                roll_avg: document.getElementById("roll-avg-on").checked
                    ? parseInt(document.getElementById("roll-avg").value, 10)
                    : 0,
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
                    csv_path: await pathFor(document.getElementById("shift-csv-file")),
                });
            redirectToResult(job.token, status);
        } catch (e) {
            showStatusError(status, e);
            showSectionErrors(section, e.fields);
        }
    });
});

// --- 4) Average ---
let averageCap = 8;
const averageSection = document.getElementById("average-section");
const renderedAverageCap = averageSection
    ? Number(averageSection.dataset.averageCap)
    : NaN;
if (Number.isInteger(renderedAverageCap) && renderedAverageCap >= 2) {
    averageCap = renderedAverageCap;
}

function applyAverageCap(count) {
    averageCap = count;
    document.getElementById("average-intro").textContent =
        `Mean of two or more matrices of the same shape, up to ${count}.`;
    document.getElementById("average-limit").textContent =
        `You can average at most ${count} matrices.`;
    updateAverageControls();
    const tab = document.getElementById("tab-average");
    if (tab && tab.getAttribute("aria-selected") === "true") updateAnalyzeSide("average");
}

async function loadAverageCap() {
    try {
        const response = await fetch("/api/limits");
        if (!response.ok) return;
        const data = await readJson(response);
        if (Number.isInteger(data.max_file_mib) && data.max_file_mib > 0) {
            maxFileMib = data.max_file_mib;
        }
        const count = data.max_average_matrices;
        if (!Number.isInteger(count) || count < 2) return;
        applyAverageCap(count);
    } catch (e) {
        // The page keeps the fallback of eight. Size is checked on the server.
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

function averageErrorSlot(input) {
    const row = input.closest(".average-row");
    if (row) return row.querySelector(".field-error");
    let node = input.closest("label");
    node = node ? node.nextElementSibling : null;
    while (node && !node.classList.contains("field-error")) {
        node = node.nextElementSibling;
    }
    return node;
}

function renumberAverageRows() {
    const section = document.getElementById("average-section");
    averageEntries().forEach((input, index) => {
        const slot = averageErrorSlot(input);
        if (slot) slot.setAttribute("data-error-for", `csv_paths[${index}]`);
    });
    [...document.querySelectorAll("#average-extra .average-row")].forEach((row, index) => {
        const letter = matrixLetter(index + 2);
        row.querySelector(".row-file-label").textContent = `Matrix ${letter}`;
    });
    if (section) {
        section.querySelectorAll("[data-error-for^='csv_paths[']").forEach((slot) => {
            const match = /^csv_paths\[(\d+)\]$/.exec(slot.getAttribute("data-error-for") || "");
            if (match && Number(match[1]) >= averageEntries().length) {
                slot.remove();
            }
        });
    }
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
    fileText.className = "row-file-label upload-name";
    fileText.textContent = `Matrix ${letter}`;
    const dropCopy = document.createElement("span");
    dropCopy.className = "upload-drop-copy";
    dropCopy.textContent = "Drag & drop a file, or browse";
    const formats = document.createElement("span");
    formats.className = "upload-formats";
    formats.textContent = ".csv · max " + (document.body.dataset.maxFileMib || "") + " MiB";
    const file = document.createElement("input");
    file.type = "file";
    file.setAttribute("data-field", "csv_paths");
    fileLabel.append(fileText, dropCopy, formats, file);
    const error = document.createElement("p");
    error.className = "field-error error";
    error.hidden = true;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove-row";
    remove.textContent = "Remove";
    remove.addEventListener("click", () => {
        cancelUpload(file);
        row.remove();
        renumberAverageRows();
        updateAverageControls();
        updateComparableConfirm();
        updateSubmitButtons();
    });
    fileLabel.classList.add("upload-card");
    row.append(fileLabel, error, remove);
    document.getElementById("average-extra").appendChild(row);
    bindDropzone(fileLabel);
    renumberAverageRows();
    updateAverageControls();
    updateComparableConfirm();
    updateSubmitButtons();
});

document.getElementById("average-run").addEventListener("click", () => {
    const status = document.getElementById("average-status");
    const section = document.getElementById("average-section");
    whileRunning(section, async () => {
        clearSectionErrors(section);
        try {
            status.textContent = "Reading matrices...";
            const paths = [];
            for (const file of averageEntries()) {
                paths.push(await pathFor(file));
            }
            const params = { csv_paths: paths };
            if (comparableConfirmed("average-comparable", averageEntries())) {
                params.comparable_confirmed = true;
            }
            const job = await createJob("matrix_average", params);
            redirectToResult(job.token, status);
        } catch (e) {
            showStatusError(status, e);
            showSectionErrors(section, e.fields);
        }
    });
});

// --- 5) Difference ---
document.getElementById("subtract-run").addEventListener("click", () => {
    const status = document.getElementById("difference-status");
    const section = document.getElementById("difference-section");
    whileRunning(section, async () => {
        clearSectionErrors(section);
        try {
            status.textContent = "Reading matrices...";
            const params = {
                csv_path_a: await pathFor(document.getElementById("diff-a-file")),
                csv_path_b: await pathFor(document.getElementById("diff-b-file")),
            };
            if (comparableConfirmed("difference-comparable", [
                document.getElementById("diff-a-file"),
                document.getElementById("diff-b-file"),
            ])) {
                params.comparable_confirmed = true;
            }
            const job = await createJob("matrix_subtract", params);
            redirectToResult(job.token, status);
        } catch (e) {
            showStatusError(status, e);
            showSectionErrors(section, e.fields);
        }
    });
});

function chosenFileName(input) {
    if (input && input.files && input.files[0]) return input.files[0].name;
    const slot = input ? sampleSlots.get(input) : null;
    return slot && slot.filename ? slot.filename : "";
}

function fileExtension(name) {
    const match = /\.([^.]+)$/.exec(name || "");
    return match ? match[1].toLowerCase() : "";
}

function usingOnePdb() {
    const box = document.getElementById("pdb-both");
    const topology = document.getElementById("topology-file");
    return Boolean(box && box.checked && fileExtension(chosenFileName(topology)) === "pdb");
}

function updatePdbBoth() {
    const topology = document.getElementById("topology-file");
    const box = document.getElementById("pdb-both");
    const note = document.getElementById("gro-trajectory-note");
    const slot = document.getElementById("trajectory-slot");
    if (!topology || !box || !slot) return;
    const ext = fileExtension(chosenFileName(topology));
    const gro = ext === "gro";
    const pdb = ext === "pdb";
    box.disabled = gro || (ext !== "" && !pdb);
    if (box.disabled) box.checked = false;
    if (note) note.hidden = !gro;
    slot.hidden = box.checked && !box.disabled;
}

function bindPdbBoth() {
    const box = document.getElementById("pdb-both");
    const topology = document.getElementById("topology-file");
    if (!box || !topology) return;
    box.addEventListener("change", () => {
        updatePdbBoth();
        updateSubmitButtons();
    });
    topology.addEventListener("change", () => {
        updatePdbBoth();
        updateSubmitButtons();
    });
    updatePdbBoth();
    updateSubmitButtons();
}

function updateShiftMode() {
    const range = document.getElementById("shift-mode-range");
    const res2Row = document.getElementById("res2-row");
    const res1Label = document.getElementById("res1-label");
    const rollOn = document.getElementById("roll-avg-on");
    const rollRow = document.getElementById("roll-avg-row");
    if (!range || !res2Row || !rollOn || !rollRow) return;
    res2Row.hidden = !range.checked;
    if (res1Label) res1Label.textContent = range.checked ? "First residue" : "Residue";
    rollRow.hidden = !rollOn.checked;
}

function bindShiftMode() {
    document.querySelectorAll('input[name="shift-mode"]').forEach((input) => {
        input.addEventListener("change", updateShiftMode);
    });
    const rollOn = document.getElementById("roll-avg-on");
    const rollAvg = document.getElementById("roll-avg");
    if (rollOn) {
        rollOn.addEventListener("change", () => {
            updateShiftMode();
            updateSubmitButtons();
        });
    }
    if (rollAvg) rollAvg.addEventListener("input", updateSubmitButtons);
    updateShiftMode();
}

bindAnalysisTabs();
bindDropzones();
bindMultiChainDialog();
bindPdbBoth();
bindShiftMode();
showAnalysis(requestedAnalysis());
renumberAverageRows();
updateAverageControls();
updateComparableConfirm();
loadAverageCap();
applyFromMode();
applySampleMode();
updateSubmitButtons();
const sampleClear = document.getElementById("sample-clear");
if (sampleClear) sampleClear.addEventListener("click", clearAllSamples);
