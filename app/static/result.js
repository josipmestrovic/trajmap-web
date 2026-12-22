/* Edit a finished map or shift. The last good image stays until the new one loads. */

const panel = document.getElementById("edit-panel");

if (panel) {
    const status = document.getElementById("render-status");
    const postUrl = panel.dataset.renderUrl;
    const latestUrl = panel.dataset.latestUrl;
    const fileBase = panel.dataset.fileUrl;
    let timer = null;
    let seq = 0;
    let pollSeq = 0;
    const previewPanel = String(fileBase || "").indexOf("/api/examples/") === 0;
    let accepted = Number(panel.dataset.latestRevision || 0);
    let shownRevision = Number(panel.dataset.lastGood || 0);
    let inFlight = false;
    let refused = false;
    let unconfirmed = false;
    let unconfirmedUntil = 0;
    let keepFailure = false;
    let lostBase = 0;
    let formGen = 0;
    let seismicUntouched = true;

    function field(name) {
        return panel.querySelector(`[data-field="${name}"]`);
    }

    function formatBytes(bytes) {
        const size = Number(bytes);
        if (!Number.isFinite(size) || size < 0) return "";
        if (size < 1024) return size + " B";
        if (size < 1024 * 1024) return (Math.round((size / 1024) * 10) / 10) + " KiB";
        return (Math.round((size / (1024 * 1024)) * 10) / 10) + " MiB";
    }

    function clearErrors() {
        panel.querySelectorAll(".field-error").forEach((slot) => {
            slot.textContent = "";
            slot.hidden = true;
        });
    }

    function showErrors(fields) {
        clearErrors();
        if (!fields) return;
        Object.entries(fields).forEach(([name, message]) => {
            panel.querySelectorAll(`[data-error-for="${name}"]`).forEach((slot) => {
                slot.textContent = message;
                slot.hidden = false;
            });
        });
    }

    function numberOrNull(name) {
        const raw = field(name).value.trim();
        if (raw === "") return null;
        const value = Number(raw);
        return Number.isFinite(value) ? value : raw;
    }

    function isSeismic(code) {
        return code === "1" || code === "3";
    }

    let editedLimit = null;

    function applySeismic() {
        if (panel.dataset.function !== "matrix2map") return;
        const code = field("cmap").value;
        const vmin = numberOrNull("vmin");
        const vmax = numberOrNull("vmax");
        if (typeof vmin !== "number" || typeof vmax !== "number") return;
        const symmetric = Math.abs(vmin + vmax) < 1e-9 && vmax > 0;
        if (isSeismic(code) && !symmetric) {
            let magnitude = 0;
            if (editedLimit === "vmin" && vmin !== 0) magnitude = Math.abs(vmin);
            else if (editedLimit === "vmax" && vmax !== 0) magnitude = Math.abs(vmax);
            else magnitude = Math.max(Math.abs(vmin), Math.abs(vmax));
            if (!Number.isFinite(magnitude) || magnitude === 0) magnitude = 7;
            field("vmin").value = String(-magnitude);
            field("vmax").value = String(magnitude);
            seismicUntouched = seismicUntouched && magnitude === 7;
        } else if (
            (code === "0" || code === "2" || code === "4")
            && seismicUntouched
            && vmin === -7
            && vmax === 7
        ) {
            field("vmin").value = "0";
            field("vmax").value = "7";
        }
    }

    function mirrorLimit(input) {
        seismicUntouched = false;
        if (!isSeismic(field("cmap").value)) return;
        const raw = input.value.trim();
        if (raw === "") return;
        const value = Number(raw);
        if (!Number.isFinite(value) || value === 0) return;
        const magnitude = Math.abs(value);
        field("vmin").value = String(-magnitude);
        field("vmax").value = String(magnitude);
    }

    function collect() {
        if (panel.dataset.function === "matrix2map") {
            return {
                title: field("title").value,
                vmin: numberOrNull("vmin"),
                vmax: numberOrNull("vmax"),
                cmap: Number(field("cmap").value),
                aspect: Number(field("aspect").value),
                x_major: numberOrNull("x_major"),
                x_minor: numberOrNull("x_minor"),
                y_major: numberOrNull("y_major"),
                y_minor: numberOrNull("y_minor"),
            };
        }
        const roll = field("roll_avg").value.trim();
        return {
            res1: Number(field("res1").value),
            res2: Number(field("res2").value),
            time1: Number(field("time1").value),
            time2: Number(field("time2").value),
            roll_avg: roll === "" ? 0 : Number(roll),
            y_min: numberOrNull("y_min"),
            y_max: numberOrNull("y_max"),
            color: field("color").value,
            title: field("title").value,
            label: field("label").value,
        };
    }

    function setStatus(text) {
        status.textContent = text;
    }

    function imageName() {
        return panel.dataset.function === "shift" ? "graph.png" : "map.png";
    }

    function renderUrl(revision, name) {
        return `${fileBase}/${revision}/${name}`;
    }

    let swapWanted = 0;

    function swapImage(revision, outputs) {
        const name = imageName();
        const url = renderUrl(revision, name);
        swapWanted = revision;
        const loader = new Image();
        loader.onload = () => {
            if (revision !== swapWanted || revision < shownRevision) return;
            let image = document.querySelector("img.result-image");
            const fullSize = document.getElementById("open-full-size");
            if (!image) {
                image = document.createElement("img");
                image.className = "result-image";
                image.alt = panel.dataset.function === "shift" ? "Shift graph" : "Trajectory map";
                panel.parentNode.insertBefore(image, panel);
            }
            image.src = url;
            if (fullSize) fullSize.href = url + (url.includes("?") ? "&" : "?") + "inline=1";
            shownRevision = revision;
            const box = document.getElementById("render-downloads");
            if (box) box.hidden = false;
            (outputs || []).forEach((item) => {
                const fileName = item.label || item.name;
                const link = document.querySelector(`a[data-render-file="${fileName}"]`);
                if (!link) return;
                link.href = renderUrl(revision, fileName);
                const size = link.parentNode.querySelector(`[data-render-size="${fileName}"]`)
                    || link.parentNode.querySelector("[data-render-size]");
                if (size) size.textContent = formatBytes(item.size_bytes ?? item.size);
            });
        };
        loader.onerror = () => {
            if (revision !== swapWanted) return;
            setStatus("The new image could not be loaded.");
        };
        loader.src = url;
    }

    async function poll() {
        const mine = ++pollSeq;
        try {
            const res = await fetch(latestUrl);
            if (mine !== pollSeq) return;
            if (res.status === 404) {
                window.location.reload();
                return;
            }
            if (!res.ok) {
                if (!refused && !keepFailure) setStatus("The render status could not be read.");
                setTimeout(poll, 500);
                return;
            }
            const data = await res.json();
            if (mine !== pollSeq) return;
            const latest = data.latest;
            if ((unconfirmed || keepFailure) && latest && latest.revision > lostBase) {
                unconfirmed = false;
                keepFailure = false;
            }
            if (unconfirmed) {
                const good = data.last_good;
                if (good && good.revision > shownRevision) swapImage(good.revision, good.outputs);
                setStatus("The render could not be started.");
                if (Date.now() < unconfirmedUntil) setTimeout(poll, 500);
                else {
                    unconfirmed = false;
                    keepFailure = true;
                }
                return;
            }
            if (previewPanel && latest && latest.revision < accepted) {
                accepted = 0;
                shownRevision = 0;
            }
            if (!latest || latest.revision < accepted) {
                if (!inFlight && !refused && !keepFailure) setStatus("");
                return;
            }
            if (latest.status === "queued" || latest.status === "running") {
                if (!refused && !keepFailure) setStatus("Updating...");
                if (latest.revision > accepted) accepted = latest.revision;
                setTimeout(poll, 500);
                return;
            }
            const good = data.last_good;
            if (good && good.revision > shownRevision) {
                swapImage(good.revision, good.outputs);
            }
            if (latest.status === "failed") {
                setStatus(latest.error_message || "The render failed.");
                return;
            }
            if (!inFlight && !refused && !keepFailure) setStatus("");
        } catch (error) {
            if (!refused && !keepFailure) setStatus("The render status could not be read.");
            setTimeout(poll, 500);
        }
    }

    function limitsReady() {
        if (panel.dataset.function !== "matrix2map") return true;
        return typeof numberOrNull("vmin") === "number" && typeof numberOrNull("vmax") === "number";
    }

    async function send() {
        if (!limitsReady()) {
            inFlight = false;
            unconfirmed = false;
            clearErrors();
            setStatus("");
            return;
        }
        const mine = ++seq;
        const gen = formGen;
        const base = accepted;
        inFlight = true;
        refused = false;
        unconfirmed = false;
        keepFailure = false;
        setStatus("Updating...");
        clearErrors();
        applySeismic();
        try {
            const res = await fetch(postUrl, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ params: collect() }),
            });
            if (res.status === 404) {
                window.location.reload();
                return;
            }
            const data = await res.json();
            if (res.status === 202) {
                if (previewPanel && data.revision < accepted) {
                    accepted = data.revision;
                    shownRevision = 0;
                } else if (data.revision >= accepted) {
                    accepted = data.revision;
                }
                if (mine === seq) inFlight = false;
                poll();
                return;
            }
            if (mine !== seq || gen !== formGen || !limitsReady()) return;
            if (res.status === 422) {
                inFlight = false;
                setStatus("");
                showErrors(data.fields);
                return;
            }
            if (!res.ok) {
                inFlight = false;
                refused = true;
                setStatus(data.error || "The render could not be started.");
                return;
            }
            if (data.revision >= accepted) accepted = data.revision;
            inFlight = false;
            poll();
        } catch (error) {
            if (mine !== seq || gen !== formGen) return;
            inFlight = false;
            unconfirmed = true;
            lostBase = base;
            unconfirmedUntil = Date.now() + 30000;
            setStatus("The render could not be started.");
            poll();
        }
    }

    function schedule() {
        clearTimeout(timer);
        timer = setTimeout(send, 500);
    }

    panel.addEventListener("input", (event) => {
        formGen += 1;
        const name = event.target.getAttribute("data-field");
        if (name === "vmin" || name === "vmax") {
            seismicUntouched = false;
            editedLimit = name;
        }
        schedule();
    });
    panel.addEventListener("change", (event) => {
        formGen += 1;
        const name = event.target.getAttribute("data-field");
        if (name === "vmin" || name === "vmax") {
            editedLimit = name;
            mirrorLimit(event.target);
        }
        if (name === "cmap") {
            editedLimit = null;
            applySeismic();
        }
        schedule();
    });

    const start = panel.dataset.latestStatus;
    if (start === "queued" || start === "running") {
        setStatus("Updating...");
        poll();
    }
}
