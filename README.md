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

Keep exactly one worker. Each job runs in its own process. The worker records whether it finished or failed. The child writes a result file under data/job-results/ and the worker deletes that file after reading it. On start the worker marks every job still listed as running as failed, because a restart means that job was interrupted, deletes that job's partial results, and removes leftover result files. Run the job again.

The app creates the data/ folder (database, uploads, generated sample matrix) on first run; it is gitignored and never committed.

Frame 1 of a matrix is the empty reference frame. Real frames start at 2, and residues start at 1. The trajectory map and the shift graph use those numbers. Major ticks on the map follow the matrix size unless they are set by hand. The black edge on the left and the bottom is padding added by the TrajMap core. Average is the mean of two or more matrices, up to eight. Difference is only A minus B; average each group first, then subtract the averages. The shift graph y-axis fits the data unless a maximum is set by hand. The map is a large picture, about 4800 pixels wide; the results page scales it to the window.

## Tests

```powershell
pip install -r requirements-dev.txt
python -m pytest
```

GitHub Actions runs these same tests on every push to main and on every pull request. A red check does not block main.
