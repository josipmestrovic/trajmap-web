// Helpers shared by every page.

// Null until GET /api/limits succeeds. The page then skips its own size
// check, and a failed connection does not guess a limit.
var maxFileMib = null;

async function readJson(res) {
    try {
        return await res.json();
    } catch (e) {
        return {};
    }
}

function uploadFailureMessage() {
    if (maxFileMib === null) return "The upload failed. Check your connection.";
    return "The upload failed. Check your connection, or the file may be larger than "
        + maxFileMib + " MiB.";
}

// file is a File. role is topology, trajectory, matrix, or empty.
// signal aborts the request. A network failure is a short sentence, never a TypeError.
async function uploadFile(file, role, signal) {
    const formData = new FormData();
    formData.append("file", file);
    if (role) formData.append("role", role);
    let res;
    try {
        res = await fetch("/api/upload", { method: "POST", body: formData, signal: signal });
    } catch (e) {
        if (e && e.name === "AbortError") throw e;
        throw new Error(uploadFailureMessage());
    }
    const data = await readJson(res);
    if (!res.ok) throw new Error(data.error || "Upload failed.");
    return data;
}

// createJob returns {job_id, status, token}. The browser opens /result/<token>.
// extra.fromToken is sent beside function and params. A 409 keeps that
// existing child's token on the thrown error so the page can link to it.
// A 422 keeps fields so the page can show each message beside its control.

async function createJob(functionName, params, extra) {
    const body = { function: functionName, params };
    if (extra && extra.fromToken) body.from_token = extra.fromToken;
    const res = await fetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
    });
    const data = await readJson(res);
    if (res.status === 409 && data.token) {
        const error = new Error(data.error || "A continuation for this result already exists.");
        error.token = data.token;
        throw error;
    }
    if (!res.ok) {
        const error = new Error(data.error || "Could not create the job.");
        if (data.fields && typeof data.fields === "object") error.fields = data.fields;
        throw error;
    }
    return data;
}

function goToResults(token) {
    window.location.href = `/result/${encodeURIComponent(token)}`;
}
