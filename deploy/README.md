# Running TrajMap on a server

This is for one Linux machine (Ubuntu or Debian), plain HTTP, no nginx and no HTTPS yet. The laptop instructions stay in the project README.

There is no login. Anyone who can open the port can upload a file and start a job. Allow that port only from Josip's address and the client's address.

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
sudo apt install -y python3 python3-venv python3-dev build-essential
```

On Ubuntu 22.04, Python 3.12 is already installed from section 1. Install the build tools:

```bash
sudo apt install -y build-essential
```

If `pip install` later fails while building mdtraj, read the error and install the library it names (often an HDF5 package). Stop and read the error. Do not ignore it.

## 3. The account and the checkout

These steps use the account `trajmap-web` and the directory `/home/trajmap-web/trajmap-web`. If you change them, use the same paths in both systemd units.

You are the admin user. Create the account first. `chown` and `sudo -u` fail if it does not exist yet.

```bash
sudo adduser --disabled-password --gecos "" trajmap-web
sudo mkdir -p /home/trajmap-web
sudo chown trajmap-web:trajmap-web /home/trajmap-web
sudo -u trajmap-web -H bash
```

You are now `trajmap-web`. Stay in this shell through the end of section 4.

```bash
cd /home/trajmap-web
git clone https://github.com/josipmestrovic/trajmap-web.git
cd trajmap-web
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

On Ubuntu 22.04, `python3` is still 3.10. Create the venv with `python3.12 -m venv .venv`.

## 4. The env file

Still as `trajmap-web`. The web app and the job worker read this same file. Keep it outside the git checkout.

```bash
python -c "import secrets; print(secrets.token_hex(32))"
cp /home/trajmap-web/trajmap-web/deploy/trajmap.env.example /home/trajmap-web/trajmap.env
chmod 600 /home/trajmap-web/trajmap.env
```

Open `/home/trajmap-web/trajmap.env` and set `TRAJMAP_SECRET_KEY` to the string you just printed. Leave `TRAJMAP_COOKIE_SECURE=false` until the site has HTTPS. Do not commit this file.

Create the temp directory named in `TMPDIR` (the example uses `data/tmp` inside the checkout). It must exist before the services start, or Python quietly uses `/tmp` instead.

```bash
mkdir -p /home/trajmap-web/trajmap-web/data/tmp
exit
```

`exit` returns you to the admin user. The next section needs `sudo`, which this account does not have.

A large upload is written to `TMPDIR` and then copied into `data/sessions/.../uploads`. The disk needs about twice the size of the largest file at the same time. `data/` is created by the app and is not in git. Keep it on a local disk, not a network share. The SQLite database is `data/trajmap.db`.

## 5. systemd

You are the admin user again. Both units use the same `WorkingDirectory` and the same `EnvironmentFile`, so the worker sees the same timeouts, retention, and data directory as the web app. There must be exactly one job worker.

```bash
sudo cp /home/trajmap-web/trajmap-web/deploy/trajmap-web.service /etc/systemd/system/trajmap-web.service
sudo cp /home/trajmap-web/trajmap-web/deploy/trajmap-worker.service /etc/systemd/system/trajmap-worker.service
sudo systemctl daemon-reload
sudo systemctl enable --now trajmap-web.service
sudo systemctl enable --now trajmap-worker.service
```

The example units expect the paths in section 3. Edit the copies under `/etc/systemd/system/` if your checkout lives somewhere else, then run `daemon-reload` again.

## 6. See if it is running

```bash
sudo systemctl status trajmap-web.service
sudo systemctl status trajmap-worker.service
sudo journalctl -u trajmap-web.service -u trajmap-worker.service -f
```

The page is `http://<this-machine>:8000` when you keep the bind address in `gunicorn.conf.py`. Port 8000 is the example. It is not 80 and not 443.

Press Ctrl+C to leave the log. The services keep running.

On the firewall, allow port 8000 once for each address that may open the page. Replace `<ip>` with Josip's address, run it, then run it again with the client's address. Do not leave the port open to the whole internet for this test.

```bash
sudo ufw allow from <ip> to any port 8000
```

## 7. Update to a new release

The server runs a tag, not whatever `main` happens to be. The first planned tag is `v0.1.0`.

You are the admin user. Stop the services first:

```bash
sudo systemctl stop trajmap-web.service trajmap-worker.service
```

Git and pip run as `trajmap-web`, inside the app directory. If root runs them, git refuses with "dubious ownership", or root leaves files the service cannot change.

```bash
sudo -u trajmap-web -H bash -c 'cd /home/trajmap-web/trajmap-web && git fetch origin && git checkout v0.1.0 && . .venv/bin/activate && pip install -r requirements.txt'
```

You are the admin user again. Start both services:

```bash
sudo systemctl start trajmap-worker.service trajmap-web.service
```

Replace `v0.1.0` with the tag you are deploying. To go back, check out the previous tag the same way and start both services again.

## 8. Stop

```bash
sudo systemctl stop trajmap-web.service trajmap-worker.service
```

Stopping the worker sends SIGTERM. It stops the job it is running, records that the job was stopped, and exits. `TimeoutStopSec` is 30 seconds, which is longer than the 5 second kill grace.
