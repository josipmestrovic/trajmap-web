# TrajMap web

[![CI](https://github.com/josipmestrovic/trajmap-web/actions/workflows/ci.yml/badge.svg)](https://github.com/josipmestrovic/trajmap-web/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Flask-3.0+-000000?logo=flask)](https://flask.palletsprojects.com/)
[![pytest](https://img.shields.io/badge/tested%20with-pytest-green)](https://docs.pytest.org/)
[![GitHub Actions](https://img.shields.io/badge/CI-GitHub%20Actions-blue?logo=github-actions)](https://github.com/josipmestrovic/trajmap-web/actions)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Last commit](https://img.shields.io/github/last-commit/josipmestrovic/trajmap-web)](https://github.com/josipmestrovic/trajmap-web/commits/main)
[![Issues](https://img.shields.io/github/issues/josipmestrovic/trajmap-web)](https://github.com/josipmestrovic/trajmap-web/issues)
[![Code size](https://img.shields.io/github/languages/code-size/josipmestrovic/trajmap-web)](https://github.com/josipmestrovic/trajmap-web)
[![Repo size](https://img.shields.io/github/repo-size/josipmestrovic/trajmap-web)](https://github.com/josipmestrovic/trajmap-web)

Web interface for [TrajMap](https://github.com/matkozic/TrajMap), [Matej Kožić](https://github.com/mtjkzc)'s tool for viewing residue shifts from molecular dynamics simulations.

This is a development version.

## Overview

TrajMap web turns molecular dynamics trajectories into displacement matrices, trajectory maps, and shift graphs in the browser, without requiring an account.

Available analyses:

- **Preprocessing** – convert a trajectory into a displacement matrix
- **Trajectory map** – heat map of residue shifts over time
- **Shift graph** – shift of one residue or a residue range over time
- **Matrix average** – average of several displacement matrices
- **Difference** – difference between two displacement matrices

**Citation:** M. Kožić and B. Bertoša, *NAR Genomics and Bioinformatics*, 6 (2024), 1–8, https://doi.org/10.1093/nargab/lqad114

## Contents

- [Overview](#overview)
- [Run](#run)
- [Server](#server)
- [Samples](#samples)
- [Tests](#tests)

## Run

Python 3.12. Preprocessing a trajectory needs mdtraj; the other analyses do not.

`python run.py` keeps the terminal busy, so the worker goes in a second window.

Terminal 1:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py
```

Terminal 2, after activating `.venv` in that window too:

```powershell
.\.venv\Scripts\Activate.ps1
python -m app.worker
```

Terminal 3, after activating `.venv` in that window too. This process redraws a finished map or shift. Without it those requests stay queued. It is not required for the first analysis.

```powershell
.\.venv\Scripts\Activate.ps1
python -m app.render_worker
```

Without the job worker, jobs stay queued. The app is at http://127.0.0.1:5000.

`python run.py` is the only debug entry. The server refuses to start until `TRAJMAP_SECRET_KEY` is set to a long random string. Generate one on the server and keep it only in the env file, never in the repo or in a log:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

The session cookie is marked Secure by default (`TRAJMAP_COOKIE_SECURE`). On plain HTTP set it to `false` until HTTPS exists. Accepted values are `1`/`true`/`yes` and `0`/`false`/`no`. A blank value is rejected. A production key must be at least 32 characters.

Keep exactly one worker. A second one exits at once. It holds an operating-system lock on data/worker.lock for as long as it runs, and the system releases that lock when the process dies. The PID written in the file is only there so a person can see who holds it, and it can be read while the lock is held. Each job runs in its own process. The worker records finished, failed, timeout, interrupted, or resource_limit. The child writes a result file under data/job-results/ and the worker deletes that file after reading it. A stop also deletes the temporary file next to it. On start the worker marks every job still listed as running as interrupted, because a restart means that job was interrupted, deletes that job's partial results, and removes leftover result files. A folder or file that cannot be deleted is logged and skipped, and the worker still starts. Run the job again. A queued job whose expiry has passed is not started. The worker's cleanup deletes an expired job, whether it was queued or finished, about once an hour and at startup, together with its result files and the uploads that no live job in that session still uses. Until that run, the job stays queued and is not started. A job that is already running finishes even if the expiry passes during the run, and the result page then shows expired. The worker does not stop a job in the middle because of expiry. The run time limit is 30 minutes, or 2 hours for preprocessing, which is far below the 7 day retention.

A map, shift, average, difference, or validate job is stopped after 30 minutes (`TRAJMAP_JOB_TIMEOUT`, in seconds). Preprocess is stopped after 2 hours (`TRAJMAP_PREPROCESS_TIMEOUT`) because it loads the whole trajectory. That job holds the single queue until it finishes or is stopped. The message names the limit in minutes. Partial files of a stopped job are deleted. `TRAJMAP_JOB_KILL_GRACE_SECONDS` is how long the worker waits after asking the job to stop before it forces it to stop. If the job process stops with no result, including when the system kills it for using too much memory, the message says the file may be too large. Any other unexpected failure asks to try again later, and the traceback stays in the worker log. A crash, an unexpected exception, and an expected failure all remove that job's partial files, including a partial aligned PDB, and record the failure in the session log. An expected failure keeps its own message, even when the partial folder cannot be deleted. A failed session log still deletes that folder. A failed status write still deletes that folder. A timeout keeps its message if the folder cannot be deleted. A running job that uses too much memory or storage, or runs while the data disk is nearly full, is stored as resource_limit. The message names the limit. Memory is the sum of that job's process-group resident memory on Linux, and that check is quiet on Windows. A SIGKILL sent only to the worker does not stop the job child, because the child is in its own process group. Stop the worker with SIGTERM or Ctrl+C. Stopping the worker stops the process that is running the job, marks that job interrupted, and does not put it back on the queue. The message asks to run it again. Ctrl+C does not stop the job process by itself, because that process ignores it, so the worker stops it. If a stop signal kills the job process first, and it left no result, the job is still interrupted as a shutdown and its partial files are removed. A job that already wrote its result is recorded, including when Ctrl+C arrives while the worker is waiting for that process to exit.

Uploads and results are deleted 7 days after the job is submitted (`TRAJMAP_RETENTION_DAYS`). An upload that no job uses is deleted after 24 hours (`TRAJMAP_ORPHAN_UPLOAD_TTL_HOURS`). A session folder with no job and no newer file is deleted with them. A deleted token answers expired for 90 days (`TRAJMAP_TOMBSTONE_DAYS`), counted from when it was deleted, and then the link is the same as an unknown one. A job that is still queued or running is kept, and so is a job whose render is still running, along with the files that render reads. That includes a job that starts while cleanup is looking. Cleanup reads the live file references again immediately before it deletes an expired job's files, so a job stored after the first snapshot keeps the files it now names. The worker runs cleanup when it starts and then every 60 minutes (`TRAJMAP_CLEANUP_INTERVAL_MINUTES`). Rows that are not queued or running, and whose session folder is already gone, are deleted then too. A queued or running row is kept, and a database error is left for the next check. A session that cannot be deleted is left in place, and the worker keeps going. An error outside the job process is logged and that job is failed if it is still running. The worker then waits, starting at its poll interval and backing off up to about 30 seconds if the error keeps happening. A stop is noticed within about a second. The database file is not deleted. The aligned trajectory PDB stays until its session is deleted. The browser cookie lasts the same number of days and is refreshed on each page request. A token link does not set or refresh it. Opening a page does not create a session folder. Static files do not set or refresh the cookie.

The app creates the data/ folder (database and uploads) on first run; it is gitignored and never committed. The sample matrix is shipped in the app, not generated into data/. The schema version is `PRAGMA user_version` (4). The web app and the worker run migrations when they start. Migrations only add columns and tables. Version 2 adds the `renders` table and a nullable `jobs.render_json`. Version 3 adds `jobs.is_sample`, which is 1 when a job reads a catalog sample. Version 4 adds nullable `renders.example_key` and `renders.preview_id`, plus a unique index on `(example_key, preview_id, revision)` for preview rows. `TRAJMAP_SAMPLE_PREVIEW_TTL_HOURS` (default 24) is how long an example preview is kept. Cleanup deletes an expired preview and its folder. Catalog files and the published examples stay. A render left running can be recorded as failed with the message that the server restarted while this render was running. The model does not delete render files. The stored render params are only the fields the result page edits. Path keys, `dpi`, and any other key are dropped. The picture is drawn from the job's params overlaid by that request. A null value clears that field, so an emptied tick or axis limit returns to automatic.

Keep exactly one render worker. A second one exits at once. It holds data/render-worker.lock, separate from data/worker.lock. Each render runs in its own process, with the same 30 minute limit and the same memory, workspace, and free-disk checks as a job. The child writes data/render-results/<id>.json and the worker deletes that file after reading it. A job render writes results/<job id>/render/<revision>/. An example preview writes data/sample-previews/<preview id>/<analysis>/<revision>/ and does not change the published example. When a newer revision is already queued, that folder is deleted and the last good render stays. On start, a render still marked running is failed and its revision folder is removed. A folder that cannot be deleted is logged and skipped.

Each job stores a 43-character url-safe token, an expiry, an optional parent job id, and an error code. Stored statuses are queued, running, finished, failed, timeout, interrupted, and resource_limit. A queued job, and one whose stored status is finished, failed, timeout, interrupted, or resource_limit, counts as expired once that expiry has passed. A running job does not. expired is not written on the row. Deleting a job records only the hash of its token.

Frame 1 of a matrix is the empty reference frame. Real frames start at 2, and residues start at 1. The trajectory map and the shift graph use those numbers. Major ticks on the map follow the matrix size unless they are set by hand. The black edge on the left and the bottom is padding added by the TrajMap core. Average is the mean of two or more matrices, up to the configured maximum (eight by default). Difference is only A minus B; average each group first, then subtract the averages. The shift graph y-axis fits the data unless a maximum is set by hand. The map is a large picture, about 4800 pixels wide; the result page scales it to the window.

## Server

One Linux machine, plain HTTP, no domain yet: [deploy/README.md](deploy/README.md). Gunicorn uses one process. Its thread count is the global upload cap plus eight, so pages stay reachable while uploads run. `python run.py` on a laptop stays the section above.

`POST /api/jobs` accepts `from_token` for `matrix2map` and `shift`. The parent is a finished preprocess job that lists `matrix.csv`. The child reads that matrix, is stored in the caller's session, and keeps the parent's expiry. The request does not send a matrix path: `csv_path` or `csv_from_job` together with `from_token` is 400, and `csv_from_job` without `from_token` is 400. Any other function with `from_token` is 400. An unknown token, a parent that is missing, not preprocess, not finished, or expired, and a parent without `matrix.csv` are the same 404 as a missing job. A second child of that function, while the first is queued, running, or finished, is 409 and returns the first child's token. A finished preprocess result links on to the map and the shift. Average and difference take uploaded CSV files and then open their own result.

A job body that is not a JSON object is 400, `Request body must be a JSON object.` An unknown function is 400, and `params` must be an object. Those checks, and the `from_token` parent checks above, run before parameter validation, so a bad parent stays 404. A second live child is 409 after the parameter and file checks and before storage, the queue, and the submit rate, so a duplicate does not consume a rate event. Bad parameters on that request are 422. A lost race can record one rate event and still answer 409. A parameter that fails a known rule is 422. The body is `{"error": "<first message>", "fields": {"<field>": "<message>"}}`. No job row is stored. A shift `dpi`, `x_tick`, or `y_tick` that is not greater than 0 is one of those rules. The same 422 is used when a path leaves the session, or when a named file is missing, a directory, or a symlink. An average reports each bad matrix on `csv_paths[i]` and names that file. A combined size error stays on `csv_paths` and names the file that pushed the job over the limit. A path ending in `.meta.json` is 422, `A metadata file cannot be used as a job input.` Too many distinct files is 422, `This job uses N files. The maximum is M.` The same resolved path counts once, including a topology that is also the trajectory, and a `results/` file counts when it exists. Too large a total is 422, `This job's files are X MiB. The maximum is N MiB.` For an average, that sentence also names the file that pushed the job over the limit. Low storage is 503, `The server is temporarily out of storage. Please try again later.` A full queue is 503, `The job queue is full. Please try again later.` Expired queued jobs are not counted. The count and the insert are not one transaction, so concurrent submits can go a few past the cap. Submitting too quickly is 429 with `Retry-After`, `You are submitting too quickly. Please wait N seconds.` A regular file inside the session is accepted, including `results/<job id>/...`. On an average or a difference, `comparable_confirmed` must be true. A non-boolean is rejected with its own message. The value is stored with the job. The worker does not read it, so a job queued earlier still runs. The analyze page shows `error` on the status line and the same message beside the matching field. `POST /api/sample` copies the sample only after the same storage, queue, and rate checks. It does not ask for `comparable_confirmed`.

`GET /api/jobs/<token>` needs no session. It returns the public job as JSON: status, times, a file-name summary, `params_summary`, and, for a finished job, the output file names and sizes. `params_summary` is a list of label and value rows. It uses file names, never a path, a session id, or an internal job id. A map or a shift uses the render the page would show. When the core stored them as whole numbers, that body also has n_residues and n_frames, and nothing else from the stored metadata. An expired or tombstoned token is 200 with status `expired` and no files. An unknown or malformed token is the same 404 as a missing job. The response does not set a session cookie, even when the browser already has one. It sends `X-Robots-Tag: noindex, nofollow`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store` on success, on an expired job, and on that 404. Anything that is not a 43-character token, including the 32-character job id, is that same 404 and sends the same three headers.

`/result/<token>` is the same public job as a page. It shows a readable status label for queued, running, finished, and the failure states, while `GET /api/jobs/<token>` still returns the raw status. The page also shows the expiry sentence, and one HTML 404 for a bad or unknown link, including a trailing slash and an extra path segment. It sets no cookie and sends the same three headers. A queued page reloads when its status or the number of jobs ahead changes. A running page with the same status only updates the elapsed clock, and reloads when the status changes. Both reload when the job expires or the status request is not found. A network error tries again after two seconds. A finished page links each output and shows `map.png` and `graph.png`. There is no image for a difference. A finished map or shift also shows an edit panel. The page waits half a second after a change, posts the new values, and shows `Updating...` until that render finishes. The previous picture stays until the new image has loaded. A bad value is shown beside its field and does not replace the picture. Reloading the page keeps the last good render and the values that produced it. Difference, preprocess, and average have no edit panel. Static files do not set or refresh the session cookie.

`POST /api/jobs/<token>/renders` queues one redraw of a finished map or shift. The body is `{"params": {...}}`. Only the editable fields are kept: for a map, `title`, `vmin`, `vmax`, `cmap`, `aspect`, and the four tick steps; for a shift, `res1`, `res2`, `time1`, `time2`, `roll_avg`, `y_min`, `y_max`, `color`, `title`, and `label`. The matrix always comes from the job. An accepted request is 202 with `revision` and `status` `queued`. A later request for the same job replaces its queued render. Bad values are 422 with `fields`. A finished job that is not a map or a shift is 400. An unknown, expired, or unfinished job is the same 404 as a missing job. A missing matrix is 409. Low storage or a full render queue is 503. Too many render requests from one address is 429 with `Retry-After`. The queue cap is `TRAJMAP_MAX_QUEUED_RENDERS` (20). An expired job's queued render is not counted. The rate is `TRAJMAP_RENDER_RATE_MAX` requests in `TRAJMAP_RENDER_RATE_WINDOW_SECONDS` (60 in 60 seconds). Those three are placeholders and are not shown by `GET /api/limits`.

`GET /api/jobs/<token>/renders/latest` returns `latest` and `last_good`. `latest` is the newest request, with its status, params, and error message, or null. `last_good` is the render the page shows, with file ids such as `render/1/map.png`, or null. The same 404 and 400 rules apply.

`GET /api/results/<token>/render/<revision>/<name>` downloads one file of the current render. An older revision is 404 after a newer one has replaced it. The original `/api/results/<token>/map.png` stays available. The download uses the same privacy headers and `nosniff` as the other token downloads.

`GET /api/results/<token>/<name>` downloads one output of a finished job. The name has to be one of that job's files. An unknown token, junk, an expired or deleted job, a job that is not finished, a name that is not an output, and a malformed path are the same JSON 404 as a missing job. An expired job is still 200 on the page and on `GET /api/jobs/<token>`. The download sets no cookie. It sends `X-Robots-Tag: noindex, nofollow`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, and `X-Content-Type-Options: nosniff`. The type is fixed: `image/png`, `text/csv`, or `chemical/x-pdb`.

A token lookup is that page, those downloads, `GET /api/jobs/<token>`, and the two render routes. Twenty failed lookups from one address in 600 seconds (`TRAJMAP_LOOKUP_FAILURE_MAX` and `TRAJMAP_LOOKUP_WINDOW_SECONDS`, both placeholders) get `429` and `Retry-After`, including a later request for a real token. A successful lookup is not counted. A request from another site is counted too: the server cannot tell it from a script that sets `Sec-Fetch-Site`, and on plain HTTP the browser does not send that header. `GET /api/jobs/<id>` counts for every id, including a 32-character job id and junk. The counter is in the memory of the one web process. The development server log replaces the segment after `/result/`, `/api/jobs/`, and `/api/results/` with `<token>`, and does the same for `from=` on `/analyze`. Gunicorn's access log records the client, time, method, protocol, status, size, duration, and user agent. It leaves out the path, the query, the request line, and the referer, because a token is in the path and in the referer of a download.

`POST /api/upload` stores one file for the session. The file field is `file`. An optional `role` limits the extension: `topology` accepts `.pdb` and `.gro`, `trajectory` accepts `.xtc`, `.nc`, and `.pdb`, and `matrix` accepts `.csv`. With no role the set is `.pdb`, `.gro`, `.xtc`, `.nc`, and `.csv`. A role that does not accept the extension is 400, for example `".psf" is not supported for topology. Accepted: .pdb, .gro.` A declared size over the request cap, one MiB above `TRAJMAP_MAX_FILE_MIB`, is 413, `File is X MiB. The maximum file size is N MiB.`, before the body is stored. A saved file over the file cap is the same 413 and is deleted. The data cap counts the copy that stays, so an upload that would cross `TRAJMAP_MAX_TOTAL_DATA_GIB` is 503. Low storage is 503, `The server is temporarily out of storage. Please try again later.` Too many uploads in a short time is 429 with `Retry-After`. Too many uploads at once is 429, `Too many uploads at once. Please wait for one to finish.` A saved file returns `path`, `name` (the original file name), and `size_bytes`. A CSV also returns `detected` as `{"n_residues", "n_frames"}`, or `null` when the file is larger than `TRAJMAP_CSV_INSPECT_MAX_MIB` and is stored without that count. A CSV whose rows do not share one width, or that fails the matrix checks, is 400 and is not stored. The same facts are written beside the file as `<stored-name>.meta.json`. If that metadata file cannot be written, the upload is deleted and the response is 500, `The upload could not be saved.`

`GET /api/limits` reports the current limits as JSON. `TRAJMAP_MAX_FILE_MIB` is shown there and enforced on upload. The request cap is one MiB above that file cap. `TRAJMAP_MAX_JOB_INPUT_MIB` and `TRAJMAP_MAX_FILES_PER_JOB` are placeholders shown there and enforced when a job is submitted. `TRAJMAP_MAX_AVERAGE_MATRICES` is enforced when a job is submitted and again when the worker runs it. Lowering it fails a job that was already queued with more matrices. The analyze page reads this limit from `GET /api/limits` and falls back to eight if that request fails. Choosing a file uploads it then. The page sends at most two uploads at a time and shows the detected size under the input. A failed upload can be chosen again, and Run repeats that failure. Run ignores a second click until the first one finishes. A failed limits request skips the page's own size check and leaves the 413 to the server. `TRAJMAP_MAX_TICKS` (default 100) is not shown there. An explicit map tick step that would draw more marks than that is rejected once the matrix size is known from the upload sidecar, or from the parent's stored residue and frame counts for a child, including a minor step derived from an explicit major step. The x count includes the reference column and the pad column the picture adds. Automatic ticks stay within the default. A shift range outside that size is rejected on res1 and res2, on time1 and time2, or on both pairs. An explicit shift `x_step`, `x_tick`, `y_step`, or `y_tick` that would draw more marks than that is rejected once the axis span is known. A step the request left out is not checked.

## Samples

`/samples` lists the committed catalog. The files live in `app/sample_data/` and are not deleted with a job. `GET /api/samples` returns the same list as JSON, without a filesystem path. `GET /samples/files/<id>` downloads one file. `GET /samples/bundle.zip` downloads `data/samples/trajmap-sample-data.zip`. That zip is not committed. Build it with `python scripts/build_samples.py zip`, or `python scripts/build_samples.py zip --data-dir <folder>`. A missing zip is 404. These pages set no session cookie. A miss does not count toward the token lookup limit.

`python scripts/build_samples.py examples` writes `data/samples/examples/` from the catalog recipes. `/example/<analysis>` shows the inputs, parameters, and outputs for `preprocessing`, `map`, `shift`, `average`, and `difference`, plus a Try this sample link to `/analyze?sample=<analysis>`. `GET /samples/examples/<analysis>/<file>` serves one published output. A missing examples folder is 404. The preprocessing example publishes `matrix.csv` only. The difference example publishes `difference.csv` only. Opening an example page sets no session cookie. The map, shift, and average pages show the same edit panel as a finished map or shift result. After a preview re-render, each editable output keeps one download link, and that link points at the new preview file. Preprocessing and difference do not show the panel. A finished average job still has no edit panel.

`POST /api/examples/<analysis>/renders` queues one preview of the map, shift, or average example. The body is `{"params": {...}}`. Only the editable fields are kept. The matrix comes from the catalog, or from the published average CSV. An accepted request is 202 and sets the session cookie. The preview belongs to that cookie and is not shared. A later request for the same visitor and analysis replaces its queued preview. Bad values are 422 with `fields`. Preprocessing and difference are 400. An unknown analysis, or a missing examples build, is 404. The same queue and rate limits as a job render apply.

`GET /api/examples/<analysis>/renders/latest` returns `latest` and `last_good` for that cookie. `last_good.outputs` names each file and its size. A missing cookie is 404 and does not set a cookie. Preview responses send `Cache-Control: no-store` and `Vary: Cookie`. A new request after the preview has expired starts again at revision 1 and does not bring the old image back.

`GET /api/examples/<analysis>/renders/<revision>/<name>` downloads one file of that visitor's current preview. The type is `image/png` or `text/csv`, with `nosniff`. Another cookie, an old revision, and a bad name are 404. Those misses do not count toward the token lookup limit.

Each analysis preview expires on its own after `TRAJMAP_SAMPLE_PREVIEW_TTL_HOURS`. Cleanup deletes that pair's rows and `data/sample-previews/<preview id>/<analysis>/`, unless a render of that pair is still running. An orphan folder with no row is deleted when it is older than the same TTL. The visitor folder is removed once it is empty. `app/sample_data/` and `data/samples/` are not deleted.

A job input may be a session path or `{"sample": "<id>"}`. The sample file is read in place. It is not copied into `uploads/` and cleanup does not delete it. A job that uses any sample input stores `is_sample` 1. An unknown sample id, or a sample that does not match the slot, is 400. `from_token` still refuses a matrix path, including a sample id.

The landing page cards link to `/analyze?type=<analysis>`. The landing page, `/samples`, and `/analyze` also link to `/analyze?sample=<analysis>`. That page fills the form and does not start a job until Run. The result page and `GET /api/jobs/<token>` mark those jobs as sample data.

`python scripts/build_samples.py matrices --source <folder>` regenerates the catalog from the original trajectory files. `python scripts/build_samples.py verify` checks every catalog matrix. Catalog files keep LF line endings, and the manifest size and SHA-256 are those bytes. `app/sample_data/sample_matrix.csv` and `app/core/sample_data.py` stay on disk unused. `POST /api/sample` is gone.

## Tests

```powershell
pip install -r requirements-dev.txt
python -m playwright install chromium
python -m pytest
```

The browser tests for `/analyze` need that Chromium install. If Chromium is missing, those tests skip on a laptop and fail in CI. GitHub Actions installs Chromium and its system libraries, then runs the same tests on every push to main and on every pull request. A red check does not block main.
