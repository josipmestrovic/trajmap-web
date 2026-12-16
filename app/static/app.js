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
// job_id is only for an input path results/<job id>/<file>.

async function createJob(functionName, params) {
    const res = await fetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ function: functionName, params }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Could not create the job.");
    return data;
}

function goToResults(token) {
    window.location.href = `/result/${encodeURIComponent(token)}`;
}
