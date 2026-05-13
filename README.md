# TCX Merge

This project runs on both Windows and Ubuntu, but the Python virtual environment must be created separately on each OS. Do not reuse one shared `.venv` folder across machines or across dual-boot installs.

## Setup

Recommended venv names for a shared Windows/Ubuntu repo:

- Windows: `.venv-win`
- Ubuntu: `.venv-linux`

That avoids one OS overwriting the other OS's interpreter paths and binaries.

Project data paths are now anchored to the project directory:

- `.env` is read from the project root.
- SQLite is stored at `instance/activities.db`.
- CLI output is written next to the source GPX file and avoids overwriting the source file.
- Time offset defaults to `4` minutes and is applied after sensor matching and merge.
- Merge-tool Download and Strava upload use a lightly smoothed HR export; Save Activity keeps the raw merged GPX.
- Tailwind, Chart.js, and Leaflet are vendored locally under `static/vendor`, so the main UI can load without internet.
- Set `PREFER_LOCAL_DB=1` in `.env` to skip the remote Postgres probe and start directly on local SQLite.

## Windows

If you copied this project from another machine and `.venv`, `.venv-win`, or `.venv-1` already exists, delete the old Windows environment first. A copied virtual environment keeps absolute Python paths from the original device and will break activation or startup.

```powershell
cd e:\Projects\TCX_Merge
Remove-Item .\.venv-win -Recurse -Force
py -3.14 -m venv .venv-win
Unblock-File .\.venv-win\Scripts\Activate.ps1
.\.venv-win\Scripts\Activate.ps1
py -3.14 -m pip install --upgrade pip
py -3.14 -m pip install -r requirements.txt
python app.py
```

If `Remove-Item` fails because the copied environment is in a bad state, use:

```powershell
cmd /c rmdir /s /q E:\Projects\TCX_Merge\.venv-win
```

`Unblock-File` removes the one-time PowerShell security warning for the activation script.

If you still have old environments from earlier attempts, you can remove them too:

```powershell
cmd /c rmdir /s /q E:\Projects\TCX_Merge\.venv
cmd /c rmdir /s /q E:\Projects\TCX_Merge\.venv-1
```

CLI example:

```powershell
python run-merge.py GOOD_TCX_WITH_LAP.tcx GOOD_GPX_WITH_TEMP.gpx
```

Use a negative offset to shift timestamps backward, for example `--offset -4`.

## Ubuntu

```bash
cd /mnt/e/Projects/TCX_Merge
rm -rf .venv-linux
python3.14 -m venv .venv-linux
source .venv-linux/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python app.py
```

CLI example:

```bash
python run-merge.py GOOD_TCX_WITH_LAP.tcx GOOD_GPX_WITH_TEMP.gpx
```

Use a negative offset to shift timestamps backward, for example `--offset -4`.

## Notes

- If `DATABASE_URL` is set but unreachable, the app falls back to local SQLite.
- If you want offline-first startup with no remote DB delay, set `PREFER_LOCAL_DB=1` in `.env`.
- The sample files `GOOD_GPX_WITH_TEMP.gpx` and `GOOD_TCX_WITH_LAP.tcx` do not overlap in time, so the web merge endpoint rejects them by design.
- If you keep the repo on the shared E: drive, use `.venv-win` on Windows and `.venv-linux` on Ubuntu rather than sharing one environment folder.
- If `.venv`, `.venv-win`, or `.venv-linux` points to an old Python path such as `C:\Python314\python.exe`, that environment was copied from another machine and must be recreated.
- Basic merge, save, import, local dashboard views, and local SQLite all work offline. Strava upload, weather fetching, remote Postgres/Supabase, and online map tiles still require internet.