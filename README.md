# Dani Enterprises — AI Voice Tele-Caller (Greater Noida)

Production-grade outbound/inbound AI voice tele-caller for **Dani Enterprises (Greater Noida)** that qualifies property enquiry leads in **Hindi, Hinglish, or English** and books site visits for human sales managers.

> Current status: **Project Scaffold & Provider Health Check** (see [SPEC.md](SPEC.md) for the full architecture). The live voice pipeline will be built in subsequent steps.

## Dependency Management Choice

This project uses **`requirements.txt`** alongside **`pyproject.toml`**:
- **`requirements.txt`** works everywhere with Python 3.11+'s built-in `venv` and `pip` without requiring extra global tools (`uv`/`poetry`) on Windows.
- **`pyproject.toml`** defines package metadata, `src/` layout, and `pytest`/`ruff`/`mypy` configuration.

## Quick Start

### 1. Create a virtual environment & install dependencies (Python 3.11+)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .
```

### 2. Configure environment variables

Copy `.env.example` to `.env` and fill in your credentials for the providers you plan to use (`.env` is gitignored):

```powershell
Copy-Item .env.example .env
```

Key settings in `.env`:
- Active provider selectors: `LLM_PROVIDER`, `STT_PROVIDER`, `TTS_PROVIDER`, `LEAD_STORE_PROVIDER`, `NOTIFIER_PROVIDER`, `TELEPHONY_PROVIDER`
- API keys & credentials: `GEMINI_API_KEY`, `NVIDIA_API_KEY`, `SARVAM_API_KEY`, `GOOGLE_SHEETS_ID`, `GOOGLE_SERVICE_ACCOUNT_JSON_PATH`, `TELEPHONY_*`
- Guardrail limits: `MAX_CALL_SECONDS=180`, `DAILY_CALL_LIMIT=50`

> **Fail-fast config:** `dani_voice.config.load_settings()` validates active provider requirements on startup and exits immediately with a clear error listing any missing keys.

### 3. Run the provider health check

```powershell
python scripts/check_setup.py
```

This runs one minimal test request against each configured key (Gemini, NVIDIA NIM, Sarvam, Google Sheets, and Telephony) and prints `PASS` / `FAIL` / `SKIP` per provider.

### 4. Run the text or voice conversation simulator (Riya)

Test the full Hinglish/Hindi/English conversation brain, tool calling, guardrails, and HOT/WARM/COLD lead scoring in **text mode**:

```powershell
python scripts/chat_sim.py
```

Or run a **live laptop mic & speaker call** (Pipecat + Silero VAD + Sarvam STT/TTS + Gemini):

```powershell
python scripts/voice_sim.py
python scripts/voice_sim.py --provider sarvam --sample-rate 16000
python scripts/voice_sim.py --provider google --sample-rate 8000
```

Benchmark all configured STT/TTS providers across 10 Hindi/Hinglish/English/budget phrases (saving WAV samples to `data/tts_samples/`):

```powershell
python scripts/compare_providers.py
```

### 5. Run unit tests

```powershell
python -m unittest discover -s tests -v
```

Or with `pytest` (installed via `requirements.txt`):

```powershell
pytest -v
```
