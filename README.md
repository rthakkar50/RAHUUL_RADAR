# RAHUUL RADAR

RAHUUL RADAR is a stock screening and analysis project for the Indian equity market. The repository contains a Python desktop application, a FastAPI backend, and a Flutter mobile client. It includes intraday, swing, and active scanners, market analytics, signal ranking, and data export features.

## Project components

- **Python desktop application:** scanner and analysis UI, launched with `python main.py`.
- **FastAPI backend:** REST API, launched with Uvicorn as described in [SETUP.md](SETUP.md).
- **Flutter mobile client:** Android/iOS source under [`mobile/`](mobile/).
- **Tests:** Python tests under [`tests/`](tests/), run with pytest.

## Requirements

- Python 3.11 or newer (CI validates with Python 3.11).
- Flutter 3.22 stable and Java 17 for mobile development and Android builds.
- A supported market data or broker provider configuration for live data features. See [`.env.example`](.env.example) and [API.md](API.md); never commit credentials.

## Quick start

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python main.py                   # Desktop application
```

To start the API, use the same virtual environment:

```bash
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

For the complete setup, API configuration, and mobile instructions, see [SETUP.md](SETUP.md), [API.md](API.md), and [`mobile/README.md`](mobile/README.md).

## Checks

```bash
QT_QPA_PLATFORM=offscreen python -m pytest -q
```

The GitHub Actions build workflow also checks Python syntax and API imports, runs the Python suite, and analyzes the Flutter client. Production deployment is a separate manual workflow requiring an explicitly approved commit SHA; see [DEPLOYMENT.md](DEPLOYMENT.md).

## Data and trading risk

Market data availability and freshness depend on the configured provider and its service limits. Signals are analytical outputs and are not a guarantee of returns. Review provider, broker, and operational settings before using live features.

## License

See [LICENSE](LICENSE) for the project terms.
