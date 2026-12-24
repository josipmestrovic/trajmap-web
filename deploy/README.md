# Running TrajMap on a server

This is for one Linux machine (Ubuntu or Debian), plain HTTP, no nginx and no HTTPS yet. The laptop instructions stay in the project README.

There is no login. Anyone who can open the port can upload a file and start a job. The app listens publicly on port 8000. If a host firewall is on, allow 8000/tcp. Any network firewall in front of the server is outside this guide. nginx with HTTPS on ports 80 and 443 is a later step.

## 1. Check Python

```bash
python3 --version
```

You need **Python 3.12 or newer**. That is the minimum the pinned numpy and mdtraj packages declare (`Requires-Python >=3.12`). pandas allows 3.11, but the stricter packages win.

Ubuntu 22.04 ships Python 3.10, which is too old. Install 3.12 before you go on. Ubuntu 24.04 ships Python 3.12, so `python3` is enough and you skip these three commands.

```bash
sudo add-apt-repository ppa:deadsnakes/ppa
sudo apt update
sudo apt install python3.12 python3.12-venv python3.12-dev
```

## 2. Packages

On Ubuntu 24.04:

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-dev build-essential git
```

On Ubuntu 22.04, Python 3.12 is already installed from section 1. Install the build tools and git:

```bash
sudo apt install -y build-essential git
```

If `pip install` later fails while building mdtraj, read the error and install the library it names (often an HDF5 package). Stop and read the error. Do not ignore it.

## 3. The account and the checkout

These steps use the account `trajmap-web` and the directory `/home/trajmap-web/trajmap-web`. If you change them, use the same paths in the three systemd units.

If the `trajmap-web` account already exists (it may even have sudo), skip the adduser, mkdir, and chown steps and run the steps as that account.

If the account does not exist yet, you are the admin user. Create the account first. `chown` and `sudo -u` fail if it does not exist yet.

```bash
sudo adduser --disabled-password --gecos "" trajmap-web
sudo mkdir -p /home/trajmap-web
sudo chown trajmap-web:trajmap-web /home/trajmap-web
sudo -u trajmap-web -H bash
```

You are now `trajmap-web`. Stay in this shell through the end of section 4.

```bash
cd /home/trajmap-web
git clone --branch v0.1.0 https://github.com/josipmestrovic/trajmap-web.git
cd trajmap-web
git describe --tags
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python scripts/build_samples.py zip
python scripts/build_samples.py examples
```

`git describe --tags` should print `v0.1.0`.

The examples command writes the published example pages. A visitor can redraw the map, shift, and average examples. Those previews live in `data/sample-previews/` and are deleted after `TRAJMAP_SAMPLE_PREVIEW_TTL_HOURS`. The job worker's cleanup does that. The published files under `data/samples/` stay.

On Ubuntu 22.04, `python3` is still 3.10. Create the venv with `python3.12 -m venv .venv`.

## 4. The env file

Still as `trajmap-web`. The web app and the job worker read this same file. Keep it outside the git checkout.

```bash
python -c "import secrets; print(secrets.token_hex(32))"
cp /home/trajmap-web/trajmap-web/deploy/trajmap.env.example /home/trajmap-web/trajmap.env
chmod 600 /home/trajmap-web/trajmap.env
```

Open `/home/trajmap-web/trajmap.env` and set `TRAJMAP_SECRET_KEY` to the string you just printed. Leave `TRAJMAP_COOKIE_SECURE=false` until the site has HTTPS. `TRAJMAP_MAX_FILE_MIB`, `TRAJMAP_MAX_JOB_INPUT_MIB`, `TRAJMAP_MAX_FILES_PER_JOB`, and `TRAJMAP_MAX_AVERAGE_MATRICES` are placeholders until the client gives values. `GET /api/limits` shows those four. `TRAJMAP_MAX_TICKS` is a placeholder and is not shown there. An explicit map tick step that would draw more marks than that is rejected, including a minor step derived from an explicit major step. The x count includes the reference column and the pad column the picture adds. The size comes from the upload sidecar, or from the parent's stored counts for a child. A shift range outside that size is rejected. An explicit shift tick step that would draw more marks than that is rejected once the axis span is known. A step the request left out is not checked. File size is enforced on upload. The job's file count and total input size are enforced when a job is submitted. `TRAJMAP_MAX_AVERAGE_MATRICES` is enforced when a job is submitted and again in the worker. Lowering it fails a job already queued with more matrices. The analyze page reads this limit from `GET /api/limits` and falls back to eight if that request fails. Do not commit this file. `TRAJMAP_JOB_MEMORY_LIMIT_MIB` and `TRAJMAP_MAX_JOB_WORKSPACE_MIB` both default to 8192. They are placeholders until the client confirms the server's RAM and disk, and `GET /api/limits` does not show them. The memory limit is Linux resident memory for one process group and must stay below the server's RAM minus room for the web process. The job worker and the render worker can each run a heavy process at the same time, so the limit has to leave room for both. `TRAJMAP_MAX_QUEUED_RENDERS`, `TRAJMAP_RENDER_RATE_MAX`, and `TRAJMAP_RENDER_RATE_WINDOW_SECONDS` are placeholders and are not shown by `GET /api/limits`. They cap the render queue and how often one address may ask for a redraw. An expired job's queued render does not count toward the queue. `TRAJMAP_SAMPLE_PREVIEW_TTL_HOURS` (default 24) is how long an example preview is kept. It is a placeholder and is not shown by `GET /api/limits`.

Create the temp directory named in `TMPDIR` (the example uses `data/tmp` inside the checkout). It must exist before the services start, or Python quietly uses `/tmp` instead.

```bash
mkdir -p /home/trajmap-web/trajmap-web/data/tmp
exit
```

`exit` returns you to the admin user. If this account has no sudo, switch back to the admin user for the next section.

A large upload is written to `TMPDIR` and then copied into `data/sessions/.../uploads`. The disk needs about twice the size of the largest file at the same time, and an upload is refused when free space cannot cover that plus `TRAJMAP_MIN_FREE_DISK_GIB`. The check uses the disk that holds `data/`. Keep `TMPDIR` on that same disk. `data/` is created by the app and is not in git. Keep it on a local disk, not a network share. The SQLite database is `data/trajmap.db`.

## 5. systemd

You are the admin user again. The three units use the same `WorkingDirectory` and the same `EnvironmentFile`, so both workers see the same timeouts, retention, and data directory as the web app. There must be exactly one job worker and exactly one render worker. They can run a heavy process at the same time.

```bash
sudo cp /home/trajmap-web/trajmap-web/deploy/trajmap-web.service /etc/systemd/system/trajmap-web.service
sudo cp /home/trajmap-web/trajmap-web/deploy/trajmap-worker.service /etc/systemd/system/trajmap-worker.service
sudo cp /home/trajmap-web/trajmap-web/deploy/trajmap-render-worker.service /etc/systemd/system/trajmap-render-worker.service
sudo systemctl daemon-reload
sudo systemctl enable --now trajmap-web.service
sudo systemctl enable --now trajmap-worker.service
sudo systemctl enable --now trajmap-render-worker.service
```

The example units expect the paths in section 3. Edit the copies under `/etc/systemd/system/` if your checkout lives somewhere else, then run `daemon-reload` again.

## 6. See if it is running

```bash
sudo systemctl status trajmap-web.service
sudo systemctl status trajmap-worker.service
sudo systemctl status trajmap-render-worker.service
sudo journalctl -u trajmap-web.service -u trajmap-worker.service -u trajmap-render-worker.service -f
```

The page is `http://<this-machine>:8000` when you keep the bind address in `gunicorn.conf.py`. Port 8000 is the example. It is not 80 and not 443. Gunicorn stays at one process because failed token lookups are counted in that process's memory. Do not raise `workers` in `gunicorn.conf.py` until that counter moves to SQLite or nginx. `threads` is `TRAJMAP_MAX_CONCURRENT_UPLOADS_GLOBAL` plus eight. There is no proxy, so the client address is the connecting address. When nginx is added, set `ProxyFix(x_for=1)` before trusting `X-Forwarded-For`, and give its access log the same omission as gunicorn: no path, query, request line, or referer, because a token is in the path and in the referer of a download. Gunicorn's own access log already leaves those four out and records the client, time, method, protocol, status, size, duration, and user agent. `TRAJMAP_LOOKUP_FAILURE_MAX` (default 20) and `TRAJMAP_LOOKUP_WINDOW_SECONDS` (default 600) are placeholders in the env file.

Press Ctrl+C to leave the log. The services keep running.

If a host firewall is on, allow 8000/tcp:

```bash
sudo ufw allow 8000/tcp
```

## 7. Update to a new release

The server runs a tag, not whatever `main` happens to be. The current release tag is `v0.1.0`.

You are the admin user. Stop the services first:

```bash
sudo systemctl stop trajmap-web.service trajmap-worker.service trajmap-render-worker.service
```

Back up the database before the update. The backup runs as `trajmap-web`, from the checkout (the folder that contains `data/`). `sqlite3.connect` creates an empty file if the source is missing, so check that `data/trajmap.db` exists first.

```bash
sudo -u trajmap-web -H bash -c 'cd /home/trajmap-web/trajmap-web && test -f data/trajmap.db && . .venv/bin/activate && python -c "import sqlite3; s=sqlite3.connect('"'"'data/trajmap.db'"'"'); d=sqlite3.connect('"'"'data/trajmap.db.bak'"'"'); s.backup(d); d.close(); s.close()"'
```

To restore, stop the three services again, copy the backup over the database, and delete the WAL files if they are there:

```bash
sudo systemctl stop trajmap-web.service trajmap-worker.service trajmap-render-worker.service
sudo -u trajmap-web -H bash -c 'cd /home/trajmap-web/trajmap-web && cp data/trajmap.db.bak data/trajmap.db && rm -f data/trajmap.db-wal data/trajmap.db-shm'
```

Git and pip run as `trajmap-web`, inside the app directory. If root runs them, git refuses with "dubious ownership", or root leaves files the service cannot change.

```bash
sudo -u trajmap-web -H bash -c 'cd /home/trajmap-web/trajmap-web && git fetch origin && git checkout v0.1.0 && . .venv/bin/activate && pip install -r requirements.txt && python scripts/build_samples.py zip && python scripts/build_samples.py examples'
```

You are the admin user again. Start the three services:

```bash
sudo systemctl start trajmap-render-worker.service trajmap-worker.service trajmap-web.service
```

Replace `v0.1.0` with the tag you are deploying. To go back, check out the previous tag the same way and start the three services again.

After updating, run [Check the installation](#check-the-installation).

## 8. Stop

```bash
sudo systemctl stop trajmap-web.service trajmap-worker.service trajmap-render-worker.service
```

Stopping a worker sends SIGTERM. The job worker stops the job it is running and records that the job was stopped. The render worker stops the render it is running and records that the render failed. Each exits. `TimeoutStopSec` is 30 seconds, which is longer than the 5 second kill grace.

<a id="check-the-installation"></a>

## 9. Check the installation

Run this once after the first install, and again after every update. You are the admin user. The commands use the units `trajmap-web`, `trajmap-worker`, and `trajmap-render-worker`, and the env file `/home/trajmap-web/trajmap.env`. The job worker and the render worker can run a heavy process at the same time, so `TRAJMAP_JOB_MEMORY_LIMIT_MIB` must leave room for the web process and both.

Steps 3 to 6 interrupt running jobs, so run them before real users arrive or announce the downtime.

### 1. Services up

```bash
sudo systemctl status trajmap-web trajmap-worker trajmap-render-worker
```

The three units show `Active: active (running)`.

```bash
curl -I http://localhost:8000/
```

The first line is `HTTP/1.1 200 OK`.

Open `http://<this-machine>:8000/` in a browser. Open the trajectory map sample link. The analyze form shows the sample file name and does not start a job. Press `Generate map`. The browser then opens `/result/<token>`. You should see the `Finished` badge, `Sample data`, a map picture, and a link `map.png`. If you open the page a moment earlier, the badge is `Running` and the page shows a running clock. It reloads by itself when the status changes and then shows `Finished`.

### 2. Normal job

On the home page, click `Start analysis`. Choose a small trajectory of your own. Set the topology file. Check `Use one PDB file as both topology and trajectory` only when that same PDB is both files. A `.gro` topology still needs a trajectory. Click `Run preprocessing`.

You should see the status line say `Redirecting to result page`. The browser then opens the result page. A fast job may already show `Finished`. A longer job shows `Queued` or `Running` and the private result link.

When the preprocessing result is finished, it shows `Continue to trajectory map` and `Continue to shift graph`. Click `Continue to trajectory map`. The analyze page shows only the map and the shift, and a note that the matrix comes from that result. Click `Generate map`. The result page shows the `Finished` badge, a map picture, Open full size, and a Download button for `map.png`. Click the button. The file downloads.

Go back to the preprocessing result. Click `Continue to shift graph`. The trajectory needs at least 10 frames. Leave `Single residue` selected, set `Residue` to 1, `Frame 1` to 2, and `Frame 2` to 10. If the Done line showed fewer than 10 frames, set `Frame 2` to that last frame number. Click `Generate shift graph`. The result page shows the `Finished` badge, the graph picture, Open full size, and Download buttons for `shift.csv` and `graph.png`. Click `Download graph.png`. The file downloads.

### 3. Timeout

The env file already contains `TRAJMAP_PREPROCESS_TIMEOUT=7200`. Leave that line. Add a second line at the end. The last line is the one the worker uses.

```bash
sudo sh -c 'printf "\nTRAJMAP_PREPROCESS_TIMEOUT=10\n" >> /home/trajmap-web/trajmap.env'
sudo systemctl restart trajmap-worker
sudo systemctl status trajmap-worker
```

`Active: active (running)`.

On Analyze, run preprocessing on a large trajectory, one that takes longer than 10 seconds. Wait until the line says `Running for` and the clock is moving. The line then becomes exactly:

```text
The job took longer than 1 minute and was stopped.
```

Ten seconds is rounded up to one minute. The sentence says `1 minute`. One minute is written as `minute`.

Remove only the line you added, then restart the worker. If you forget, every preprocessing job stops after about 10 seconds with that same sentence.

```bash
sudo sed -i '/^TRAJMAP_PREPROCESS_TIMEOUT=10$/d' /home/trajmap-web/trajmap.env
sudo systemctl restart trajmap-worker
sudo grep TRAJMAP_PREPROCESS_TIMEOUT /home/trajmap-web/trajmap.env
```

You should see only `TRAJMAP_PREPROCESS_TIMEOUT=7200`. You should not see `TRAJMAP_PREPROCESS_TIMEOUT=10`. Then:

```bash
sudo systemctl status trajmap-worker
```

`Active: active (running)`.

### 4. Clean stop mid-job

On Analyze, start preprocessing on a large trajectory. Wait until the line says `Running for` and the clock is moving.

```bash
sudo systemctl stop trajmap-worker
```

The line under `Run preprocessing` becomes exactly:

```text
The server stopped while this job was running. Please run it again.
```

The result page for that job, if you have it open, reloads once. The badge becomes `Interrupted`. The same sentence is on the page, and the page does not keep asking for an update.

```bash
sudo systemctl start trajmap-worker
sudo systemctl status trajmap-worker
```

`Active: active (running)`. The job stays interrupted with the stopped sentence. It does not start again by itself.

### 5. Hard kill mid-job

On Analyze, start preprocessing on a large trajectory. Wait until the line says `Running for` and the clock is moving.

```bash
sudo systemctl kill -s KILL trajmap-worker
```

Do not start the worker yourself. `Restart=on-failure` and `RestartSec=5` start it after about 5 seconds. This kill stops the job because the unit uses `KillMode=mixed`. A SIGKILL sent only to the worker process does not stop the job child, because the child is in its own process group. Stop that child with SIGTERM or Ctrl+C. Wait those 5 seconds, then:

```bash
sudo systemctl status trajmap-worker
```

`Active: active (running)`.

The line under `Run preprocessing` becomes exactly:

```text
The server restarted while this job was running. Please run it again.
```

The result page for that job, if you have it open, reloads once. The badge is `Interrupted`, the same sentence is on the page, and the page does not keep asking for an update.

### 6. Reboot

Optional. Do this only when nobody is using the server. On a shared server a reboot needs the server admin's agreement.

```bash
sudo reboot
```

The connection closes. Log in again, then:

```bash
sudo systemctl status trajmap-web trajmap-worker trajmap-render-worker
```

The three units show `Active: active (running)`. You did not start them by hand.

### 7. When something fails

```bash
sudo journalctl -u trajmap-worker -n 100
sudo journalctl -u trajmap-render-worker -n 100
sudo journalctl -u trajmap-web -n 100
```

In steps 1 to 6, none of these logs should contain `Traceback`. `timeout` means the job hit its time limit. `interrupted` means the worker stopped or restarted while the job was running. `failed` means the analysis failed, or the child exited with no result. `resource_limit` means the job was stopped because it used too much memory or storage, or because less than `TRAJMAP_MIN_FREE_DISK_GIB` was free. The stored code is `memory`, `workspace`, or `disk`. A stop and a kill use the sentences above and store `interrupted`.
