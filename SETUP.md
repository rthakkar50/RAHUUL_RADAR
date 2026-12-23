# Setup and Development

RAHUUL RADAR includes a Python desktop app and API, plus a Flutter mobile client. Use the instructions for the component you want to work on.

## Python desktop app and API

### Requirements

- Python 3.11 or newer. The GitHub Actions backend job uses Python 3.11.
- Git and a virtual environment.
- Provider credentials only for features that need live broker or market data. Keep credentials in local environment files and do not commit them.

### Install

```bash
git clone https://github.com/rthakkar50/RAHUUL_RADAR.git
cd RAHUUL_RADAR
python3 -m venv .venv
```

Activate the environment:

```bash
# macOS / Linux
source .venv/bin/activate

# Windows PowerShell
.venv\Scripts\Activate.ps1
```

Install runtime plus test dependencies:

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
```

For runtime-only installs, use `requirements.txt` instead.

### Run

Launch the desktop app:

```bash
python main.py
```

Launch the API locally:

```bash
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

See [API.md](API.md) for API details. Live features may require provider configuration; see `.env.example` and the provider-specific docs.

## Flutter mobile client

Install Flutter 3.22 stable and Java 17, then:

```bash
cd mobile
flutter pub get
flutter analyze lib/
flutter test
```

For an Android release build, use `flutter build apk --release`. Review `mobile/README.md` for client configuration and platform notes.

## Tests and CI

Run the Python suite from the repository root:

```bash
QT_QPA_PLATFORM=offscreen python -m pytest -q
```

Pytest is configured to collect tests only from `tests/`; scratch and release audit scripts are not part of the suite. GitHub Actions installs `requirements-dev.txt`, runs the Python checks and tests, and analyzes the Flutter client.

## Deployment

Production deployment is manual and requires an approved 40-character commit SHA from `origin/dev`. Start the **Approved VPS Deployment** workflow from the `dev` branch and supply that SHA. The remote script verifies the SHA against `origin/dev`, backs up databases, checks changed paths, and runs a health check. Do not use the legacy `scripts/deploy.sh`; it intentionally exits with an error.

The deployment workflow requires the repository secrets `VPS_HOST`, `VPS_USER`, and `VPS_SSH_KEY`. It connects to the configured VPS path `/opt/rahuul_radar`. Deployment secrets must be configured by a repository administrator.
