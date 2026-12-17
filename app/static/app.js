// Helpers shared by every page.

async function uploadFile(inputElement) {
    if (!inputElement.files || inputElement.files.length === 0) {
        throw new Error("Choose a file before starting.");
    }
    const formData = new FormData();
    formData.append("file", inputElement.files[0]);
    const res = await fetch("/api/upload", { method: "POST", body: formData });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Upload failed.");
    return data.path;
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
    const data = await res.json();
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
