# TrajMap web

Web interface for [TrajMap](https://github.com/matkozic/TrajMap), Matej Kožić's tool for viewing residue shifts from molecular dynamics simulations.

This is a development version.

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

Without the worker, jobs stay queued. The app is at http://127.0.0.1:5000.

`python run.py` is the only debug entry. The server refuses to start until `TRAJMAP_SECRET_KEY` is set to a long random string. Generate one on the server and keep it only in the env file, never in the repo or in a log:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

The session cookie is marked Secure by default (`TRAJMAP_COOKIE_SECURE`). On plain HTTP set it to `false` until HTTPS exists. Accepted values are `1`/`true`/`yes` and `0`/`false`/`no`. A blank value is rejected. A production key must be at least 32 characters.

Keep exactly one worker. A second one exits at once. It holds an operating-system lock on data/worker.lock for as long as it runs, and the system releases that lock when the process dies. The PID written in the file is only there so a person can see who holds it, and it can be read while the lock is held. Each job runs in its own process. The worker records finished, failed, timeout, or interrupted. The child writes a result file under data/job-results/ and the worker deletes that file after reading it. A stop also deletes the temporary file next to it. On start the worker marks every job still listed as running as interrupted, because a restart means that job was interrupted, deletes that job's partial results, and removes leftover result files. A folder or file that cannot be deleted is logged and skipped, and the worker still starts. Run the job again. A queued job whose expiry has passed is not started. The worker's cleanup deletes an expired job, whether it was queued or finished, about once an hour and at startup, together with its result files and the uploads that no live job in that session still uses. Until that run, the job stays queued and is not started. A job that is already running finishes even if the expiry passes during the run, and the result page then shows expired. The worker does not stop a job in the middle because of expiry. The run time limit is 30 minutes, or 2 hours for preprocessing, which is far below the 7 day retention.

A map, shift, average, difference, or validate job is stopped after 30 minutes (`TRAJMAP_JOB_TIMEOUT`, in seconds). Preprocess is stopped after 2 hours (`TRAJMAP_PREPROCESS_TIMEOUT`) because it loads the whole trajectory. That job holds the single queue until it finishes or is stopped. The message names the limit in minutes. Partial files of a stopped job are deleted. `TRAJMAP_JOB_KILL_GRACE_SECONDS` is how long the worker waits after asking the job to stop before it forces it to stop. If the job process stops with no result, including when the system kills it for using too much memory, the message says the file may be too large. Any other unexpected failure asks to try again later, and the traceback stays in the worker log. A crash, an unexpected exception, and an expected failure all remove that job's partial files, including a partial aligned PDB, and record the failure in the session log. An expected failure keeps its own message, even when the partial folder cannot be deleted. A failed session log still deletes that folder. A failed status write still deletes that folder. A timeout keeps its message if the folder cannot be deleted. There is no memory cap in the app. Stopping the worker stops the process that is running the job, marks that job interrupted, and does not put it back on the queue. The message asks to run it again. Ctrl+C does not stop the job process by itself, because that process ignores it, so the worker stops it. If a stop signal kills the job process first, and it left no result, the job is still interrupted as a shutdown and its partial files are removed. A job that already wrote its result is recorded, including when Ctrl+C arrives while the worker is waiting for that process to exit.

Uploads and results are deleted 7 days after the job is submitted (`TRAJMAP_RETENTION_DAYS`). An upload that no job uses is deleted after 24 hours (`TRAJMAP_ORPHAN_UPLOAD_TTL_HOURS`). A session folder with no job and no newer file is deleted with them. A deleted token answers expired for 90 days (`TRAJMAP_TOMBSTONE_DAYS`), counted from when it was deleted, and then the link is the same as an unknown one. A job that is still queued or running is kept, including one that starts while cleanup is looking. The worker runs cleanup when it starts and then every 60 minutes (`TRAJMAP_CLEANUP_INTERVAL_MINUTES`). Rows that are not queued or running, and whose session folder is already gone, are deleted then too. A queued or running row is kept, and a database error is left for the next check. A session that cannot be deleted is left in place, and the worker keeps going. An error outside the job process is logged and that job is failed if it is still running. The worker then waits, starting at its poll interval and backing off up to about 30 seconds if the error keeps happening. A stop is noticed within about a second. The database file is not deleted. The aligned trajectory PDB stays until its session is deleted. The browser cookie lasts the same number of days and is refreshed on each page request. A token link does not set or refresh it. Opening a page does not create a session folder. Static files do not set or refresh the cookie.

The app creates the data/ folder (database and uploads) on first run; it is gitignored and never committed. The sample matrix is shipped in the app, not generated into data/. The schema version is `PRAGMA user_version`. The web app and the worker run migrations when they start. Migrations only add columns and tables.

Each job stores a 43-character url-safe token, an expiry, an optional parent job id, and an error code. Stored statuses are queued, running, finished, failed, timeout, interrupted, and resource_limit. A queued job, and one whose stored status is finished, failed, timeout, interrupted, or resource_limit, counts as expired once that expiry has passed. A running job does not. expired is not written on the row. Deleting a job records only the hash of its token.

Frame 1 of a matrix is the empty reference frame. Real frames start at 2, and residues start at 1. The trajectory map and the shift graph use those numbers. Major ticks on the map follow the matrix size unless they are set by hand. The black edge on the left and the bottom is padding added by the TrajMap core. Average is the mean of two or more matrices, up to eight. Difference is only A minus B; average each group first, then subtract the averages. The shift graph y-axis fits the data unless a maximum is set by hand. The map is a large picture, about 4800 pixels wide; the result page scales it to the window.

## Server

One Linux machine, plain HTTP, no domain yet: [deploy/README.md](deploy/README.md). Gunicorn uses one process. Its thread count is the global upload cap plus eight, so pages stay reachable while uploads run. `python run.py` on a laptop stays the section above.

`POST /api/jobs` accepts `from_token` for `matrix2map` and `shift`. The parent is a finished preprocess job that lists `matrix.csv`. The child reads that matrix, is stored in the caller's session, and keeps the parent's expiry. The request does not send a matrix path: `csv_path` or `csv_from_job` together with `from_token` is 400, and `csv_from_job` without `from_token` is 400. Any other function with `from_token` is 400. An unknown token, a parent that is missing, not preprocess, not finished, or expired, and a parent without `matrix.csv` are the same 404 as a missing job. A second child of that function, while the first is queued, running, or finished, is 409 and returns the first child's token. A finished preprocess result links on to the map and the shift. Average and difference take uploaded CSV files and then open their own result.

A job body that is not a JSON object is 400, `Request body must be a JSON object.` An unknown function is 400, and `params` must be an object. Those checks, and the `from_token` parent checks above, run before parameter validation, so a bad parent stays 404. A second live child is 409 only after its parameters have passed; bad parameters on that request are 422. A parameter that fails a known rule is 422. The body is `{"error": "<first message>", "fields": {"<field>": "<message>"}}`. No job row is stored. The same 422 is used when a path leaves the session, or when a named file is missing, a directory, or a symlink. A path ending in `.meta.json` is 422, `A metadata file cannot be used as a job input.` A regular file inside the session is accepted, including `results/<job id>/...`. On an average or a difference, `comparable_confirmed` must be true. A non-boolean is rejected with its own message. The value is stored with the job. The worker does not read it, so a job queued earlier still runs. The analyze page shows `error` on the status line and the same message beside the matching field. `POST /api/sample` is not a job request and is unchanged.

`GET /api/jobs/<token>` needs no session. It returns the public job as JSON: status, times, a file-name summary, and, for a finished job, the output file names and sizes. When the core stored them as whole numbers, that body also has n_residues and n_frames, and nothing else from the stored metadata. An expired or tombstoned token is 200 with status `expired` and no files. An unknown or malformed token is the same 404 as a missing job. The response does not set a session cookie, even when the browser already has one. It sends `X-Robots-Tag: noindex, nofollow`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store` on success, on an expired job, and on that 404. Anything that is not a 43-character token, including the 32-character job id, is that same 404 and sends the same three headers.

`/result/<token>` is the same public job as a page. It shows queued, running, finished, and the failure states, the expiry sentence, and one HTML 404 for a bad or unknown link, including a trailing slash and an extra path segment. It sets no cookie and sends the same three headers. A queued page reloads when its status or the number of jobs ahead changes. A running page with the same status only updates the elapsed clock, and reloads when the status changes. Both reload when the job expires or the status request is not found. A network error tries again after two seconds. A finished page links each output and shows `map.png` and `graph.png`. There is no image for a difference. Static files do not set or refresh the session cookie.

`GET /api/results/<token>/<name>` downloads one output of a finished job. The name has to be one of that job's files. An unknown token, junk, an expired or deleted job, a job that is not finished, a name that is not an output, and a malformed path are the same JSON 404 as a missing job. An expired job is still 200 on the page and on `GET /api/jobs/<token>`. The download sets no cookie. It sends `X-Robots-Tag: noindex, nofollow`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, and `X-Content-Type-Options: nosniff`. The type is fixed: `image/png`, `text/csv`, or `chemical/x-pdb`.

A token lookup is that page, that download, and `GET /api/jobs/<token>`. Twenty failed lookups from one address in 600 seconds (`TRAJMAP_LOOKUP_FAILURE_MAX` and `TRAJMAP_LOOKUP_WINDOW_SECONDS`, both placeholders) get `429` and `Retry-After`, including a later request for a real token. A successful lookup is not counted. A request from another site is counted too: the server cannot tell it from a script that sets `Sec-Fetch-Site`, and on plain HTTP the browser does not send that header. `GET /api/jobs/<id>` counts for every id, including a 32-character job id and junk. The counter is in the memory of the one web process. The development server log replaces the segment after `/result/`, `/api/jobs/`, and `/api/results/` with `<token>`, and does the same for `from=` on `/analyze`. Gunicorn's access log records the client, time, method, protocol, status, size, duration, and user agent. It leaves out the path, the query, the request line, and the referer, because a token is in the path and in the referer of a download.

`POST /api/upload` stores one file for the session. The file field is `file`. An optional `role` limits the extension: `topology` accepts `.pdb` and `.gro`, `trajectory` accepts `.xtc`, `.nc`, and `.pdb`, and `matrix` accepts `.csv`. With no role the set is `.pdb`, `.gro`, `.xtc`, `.nc`, and `.csv`. A role that does not accept the extension is 400, for example `".psf" is not supported for topology. Accepted: .pdb, .gro.` A declared size over `TRAJMAP_MAX_FILE_MIB` is 413, `File is X MiB. The maximum file size is N MiB.`, and the file is not stored. Low storage is 503, `The server is temporarily out of storage. Please try again later.` Too many uploads in a short time is 429 with `Retry-After`. Too many uploads at once is 429, `Too many uploads at once. Please wait for one to finish.` A saved file returns `path`, `name` (the original file name), and `size_bytes`. A CSV also returns `detected` as `{"n_residues", "n_frames"}`, or `null` when the file is larger than `TRAJMAP_CSV_INSPECT_MAX_MIB` and is stored without that count. A CSV whose rows do not share one width, or that fails the matrix checks, is 400 and is not stored. The same facts are written beside the file as `<stored-name>.meta.json`. If that metadata file cannot be written, the upload is deleted and the response is 500, `The upload could not be saved.`

`GET /api/limits` reports the current limits as JSON. `TRAJMAP_MAX_FILE_MIB` is shown there and enforced on upload. The request cap is one MiB above that file cap. `TRAJMAP_MAX_JOB_INPUT_MIB` and `TRAJMAP_MAX_FILES_PER_JOB` are placeholders shown there and enforced when a job is submitted. `TRAJMAP_MAX_AVERAGE_MATRICES` is enforced when a job is submitted and again when the worker runs it. Lowering it fails a job that was already queued with more matrices. The analyze page reads this limit from `GET /api/limits` and falls back to eight if that request fails. Choosing a file uploads it then. The page sends at most two uploads at a time and shows the detected size under the input. Run ignores a second click until the first one finishes. A failed limits request skips the page's own size check and leaves the 413 to the server. `TRAJMAP_MAX_TICKS` (default 100) is not shown there. An explicit map tick step that would draw more marks than that is rejected once the matrix size is known, including a minor step derived from an explicit major step. The x count includes the reference column and the pad column the picture adds. Automatic ticks stay within the default. The shift graph is not capped by this setting.

## Tests

```powershell
pip install -r requirements-dev.txt
python -m pytest
```

GitHub Actions runs these same tests on every push to main and on every pull request. A red check does not block main.
