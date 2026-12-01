# Dani Enterprises — AI Voice Tele-Caller Specification (`SPEC.md`)

**Client / Business:** Dani Enterprises (Real Estate — Greater Noida, UP, India)  
**Goal:** Production-grade outbound & inbound AI voice tele-caller that contacts property enquiry leads, qualifies them in **Hindi, Hinglish, or English**, answers basic project questions strictly from verified local data, and **books site visits** for human sales managers to close.

---

## 1. Core Design Principles & Non-Negotiable Constraints

| # | Rule | Enforcement Mechanism |
|---|------|-----------------------|
| 1 | **No hardcoded secrets** | All API keys, endpoints, and credentials loaded via `pydantic-settings` from `.env`. `.env` is gitignored; `.env.example` ships with empty values. |
| 2 | **Swappable providers** | `STT`, `LLM`, `TTS`, `Telephony`, and `CRM` sit behind strict abstract interfaces (`abc.ABC` / `typing.Protocol`). Switching Gemini, NVIDIA NIM, Sarvam, Google, or telephony vendors requires only `.env` changes. |
| 3 | **Zero hallucinated claims** | Property facts come exclusively from `knowledge/properties.json`. Price, availability, offers, possession dates, and RERA/legal claims not present in that file trigger a safe fallback: *"Our sales manager will share those exact details with you."* |
| 4 | **Short, single-question turns** | Every generated response is constrained via prompt + post-processing guardrails to **1–2 short sentences** and **at most one question per turn**. |
| 5 | **AI disclosure & opt-out** | Every call opens with an explicit automated-assistant disclosure. Phrases indicating *"not interested"*, *"wrong number"*, or *"do not call"* immediately transition to `OPT_OUT_DND`, confirm politely, mark DND in CRM, and hang up. |
| 6 | **Full masked call logging** | Every call logs turn-by-turn transcripts, ISO-8601 timestamps, per-turn latency (`stt_ms`, `llm_ms`, `tts_ms`, `total_ms`), and estimated cost. Phone numbers are masked in logs (`+91-98XXXXXX10`). |
| 7 | **Maintainability** | Full Python type hints, Google-style docstrings, unit/integration tests, and a `README.md` with setup and verification commands. |

---

## 2. Architecture Diagram (Text)

```text
                        +-----------------------------------+
                        |       CRM / Lead Source           |
                        |  (Local JSON / Webhook / Sheets)  |
                        +-----------------+-----------------+
                                          |
                          Fetch Leads /   |   Update Status,
                          Check DND       |   Site Visit, DND
                                          v
+------------------+    Trigger    +------+----------------------------+
| Outbound Dialer  +-------------->+       Call Session Manager        |
| Scheduler / CLI  |               |  (FastAPI + AsyncIO Orchestrator) |
+------------------+               +------+----------------------------+
                                          |
        +---------------------------------+---------------------------------+
        |                                 |                                 |
        v                                 v                                 v
+-------+--------+              +---------+---------+             +---------+---------+
|   Telephony    |  Audio/Events|  Voice Pipeline   |   Facts     | Grounded Knowledge|
|   Provider     +<------------>+  - VAD / Barge-in +<------------+ Base              |
| (Mock/Twilio/  |  (PCM/mulaw) |  - Call State     |  Read-only  | knowledge/        |
|  Exotel/Plivo) |              |    Machine        |             | properties.json   |
+-------+--------+              |  - Turn Guardrails|             +-------------------+
        ^                       +----+----+----+----+
        |                            |    |    |
   PSTN / SIP                        |    |    |  Interface Calls (Swappable)
        |                            |    |    +-----------------------+
        v                            |    +--------------+             |
+-------+--------+                   v                   v             v
|  Lead's Phone  |           +-------+-------+   +-------+-------+ +---+-----------+
| (Hindi /       |           | STT Provider  |   | LLM Provider  | | TTS Provider  |
|  Hinglish /    |           | (Sarvam /     |   | (Gemini /     | | (Sarvam /     |
|  English)      |           |  Google /     |   |  NVIDIA NIM / | |  Google /     |
+----------------+           |  Mock)        |   |  Mock)        | |  Mock)        |
                             +---------------+   +---------------+ +---------------+
                                     |                   |                 |
                                     +-------------------+-----------------+
                                                         |
                                              Latency, Tokens/Chars,
                                              Transcript, Masked Phone
                                                         v
                                             +-----------+------------+
                                             |   Call Audit Logger    |
                                             | logs/calls/*.jsonl     |
                                             | (No raw phone numbers) |
                                             +------------------------+
```

### Runtime Flow Summary
1. **Inbound** (`POST /webhooks/telephony/inbound`) or **Outbound** (Dialer pulls eligible non-DND leads via `CRMProvider`) initiates a `CallSession`.
2. **Media Loop**: Telephony streams caller audio over WebSocket (or local mic/text simulator in dev mode). VAD segments caller utterances and supports barge-in (canceling ongoing TTS playback if the caller speaks).
3. **Turn Execution**:
   - `STTProvider` transcribes audio and detects language (`hi`, `hi-Latn`/Hinglish, `en`).
   - `CallStateMachine` evaluates intents (opt-out, clarification, slot answer, property question, visit confirmation) and fetches verified facts from `knowledge/properties.json`.
   - `LLMProvider` produces structured output: `{reply_text, detected_language, intent, extracted_slots, next_action}`.
   - **Response Guardrail** verifies sentence count (<= 2), single question mark, and blocks ungrounded numeric/legal claims before synthesis.
   - `TTSProvider` synthesizes speech in the caller's active language/voice and streams frames back to `TelephonyProvider`.
4. **Post-Call**: Transcript, per-turn latencies, cost estimate, and masked phone (`+91-98XXXXXX10`) are flushed to `logs/calls/`, and `CRMProvider` updates the lead record (qualified, site visit booked, callback, or DND).

---

## 3. Folder Structure

```text
dani-voice-telecaller/
├── .env.example                    # Template env vars (all secret values empty)
├── .gitignore                      # Ignores .env, venv, __pycache__, logs/, *.db
├── pyproject.toml                  # Project metadata, dependencies, ruff/mypy/pytest config
├── README.md                       # Setup, provider switching, CLI/server run & test guide
├── SPEC.md                         # This architecture & design specification
├── knowledge/
│   └── properties.json             # Single source of truth for Dani Enterprises projects
├── data/
│   └── leads.sample.json           # Sample non-production leads for local testing
├── logs/
│   └── .gitkeep                    # Call JSONL logs written here at runtime (gitignored)
├── src/
│   └── dani_voice/
│       ├── __init__.py
│       ├── config.py               # Pydantic Settings reading .env + provider selection
│       ├── main.py                 # FastAPI app entrypoint (webhooks, WS media, health)
│       ├── cli.py                  # Local CLI simulator (text/voice loop & outbound trigger)
│       ├── models/
│       │   ├── __init__.py
│       │   ├── lead.py             # Lead, QualificationProfile, SiteVisitBooking schemas
│       │   ├── call.py             # CallState, TurnRecord, LatencyMetrics, CostEstimate
│       │   └── property.py         # PropertyProject schema for knowledge/properties.json
│       ├── providers/
│       │   ├── __init__.py
│       │   ├── base.py             # Abstract interfaces: STT, LLM, TTS, Telephony, CRM
│       │   ├── factory.py          # Instantiates configured providers from Settings
│       │   ├── stt/
│       │   │   ├── sarvam.py       # Sarvam AI Saarika/Saaras STT adapter
│       │   │   ├── google.py       # Google Cloud Speech-to-Text adapter
│       │   │   └── mock.py         # Deterministic local mock STT for tests/CLI
│       │   ├── llm/
│       │   │   ├── gemini.py       # Google Gemini adapter
│       │   │   ├── nvidia_nim.py   # NVIDIA NIM (OpenAI-compatible) adapter
│       │   │   └── mock.py         # Deterministic local mock LLM for tests/CLI
│       │   ├── tts/
│       │   │   ├── sarvam.py       # Sarvam AI Bulbul TTS adapter
│       │   │   ├── google.py       # Google Cloud Text-to-Speech adapter
│       │   │   └── mock.py         # Deterministic local mock TTS for tests/CLI
│       │   ├── telephony/
│       │   │   ├── exotel.py       # Exotel / Indian PSTN webhook + WS adapter
│       │   │   ├── twilio.py       # Twilio Media Streams adapter
│       │   │   └── mock.py         # Local console/audio-file simulator
│       │   └── crm/
│       │       ├── local_json.py   # JSON-backed CRM adapter (dev/MVP)
│       │       └── webhook.py      # Generic HTTP CRM webhook adapter
│       ├── core/
│       │   ├── __init__.py
│       │   ├── state_machine.py    # Deterministic call state machine & transitions
│       │   ├── orchestrator.py     # Turn pipeline (STT -> SM/LLM -> Guardrails -> TTS)
│       │   ├── knowledge_base.py   # Loader & safe lookup over knowledge/properties.json
│       │   ├── guardrails.py       # 1-2 sentence, 1-question, no-hallucination checks
│       │   ├── prompts.py          # System prompts (Hindi/Hinglish/English rules)
│       │   └── dialer.py           # Outbound call queue & business-hours/DND gate
│       └── utils/
│           ├── __init__.py
│           ├── masking.py          # Phone masking (+91-98XXXXXX10) & PII scrubbing
│           ├── cost.py             # Provider unit-cost estimator per call
│           └── logger.py           # Structured JSONL call & app logger
└── tests/
    ├── test_masking.py
    ├── test_knowledge_base.py
    ├── test_guardrails.py
    ├── test_state_machine.py
    ├── test_provider_swapping.py
    └── test_call_flow_e2e.py
```

---

## 4. Provider Interfaces

All external providers sit behind Python abstract base classes (`abc.ABC`) in `src/dani_voice/providers/base.py`. Core orchestration logic imports **only** these abstractions and normalized DTOs—never vendor SDK types.

### 4.1 `STTProvider` (Speech-to-Text)
- **Purpose:** Convert caller audio chunks into text + language hint + timing/usage metrics.
- **Swappable Backends:** `SarvamSTTProvider`, `GoogleSTTProvider`, `MockSTTProvider`.
- **Contract:**
  - `provider_name: str`
  - `async def transcribe(audio_bytes: bytes, sample_rate: int = 8000, language_hints: list[str] | None = None) -> STTResult`
  - `async def stream_transcribe(audio_stream: AsyncIterator[bytes], ...) -> AsyncIterator[STTResult]` (optional streaming path; default wraps buffered utterance)
- **Normalized `STTResult`:**
  - `text: str`
  - `detected_language: Literal["hi", "en", "hinglish", "unknown"]`
  - `confidence: float`
  - `audio_duration_sec: float`
  - `latency_ms: float`
  - `estimated_cost_usd: float`

### 4.2 `LLMProvider` (Dialogue Generation & Slot Extraction)
- **Purpose:** Generate a short, grounded reply and structured slot/intent extraction from conversation state + verified property facts.
- **Swappable Backends:** `GeminiLLMProvider`, `NvidiaNimLLMProvider`, `MockLLMProvider`.
- **Contract:**
  - `provider_name: str`
  - `async def generate_turn(request: LLMRequest) -> LLMResponse`
- **Normalized `LLMRequest`:**
  - `system_prompt: str`
  - `state_instruction: str` (current state goal + single question target)
  - `conversation_history: list[ChatMessage]`
  - `grounded_facts: list[dict[str, Any]]` (matching entries from `knowledge/properties.json`)
  - `lead_context: dict[str, Any]` (non-PII context: first name, enquiry project, known slots)
  - `preferred_language: Literal["hi", "en", "hinglish"]`
  - `max_tokens: int` (capped low, e.g., `120`, to enforce brevity)
- **Normalized `LLMResponse`:**
  - `reply_text: str`
  - `intent: Literal["answer", "ask_property_info", "book_visit", "request_callback", "opt_out", "unclear"]`
  - `extracted_slots: dict[str, Any]` (e.g., `budget_lakhs`, `property_type`, `preferred_location`, `visit_slot`)
  - `detected_language: Literal["hi", "en", "hinglish"]`
  - `needs_human_followup: bool`
  - `input_tokens: int`
  - `output_tokens: int`
  - `latency_ms: float`
  - `estimated_cost_usd: float`

### 4.3 `TTSProvider` (Text-to-Speech)
- **Purpose:** Synthesize short conversational audio in Indian Hindi/Hinglish/English voices.
- **Swappable Backends:** `SarvamTTSProvider`, `GoogleTTSProvider`, `MockTTSProvider`.
- **Contract:**
  - `provider_name: str`
  - `async def synthesize(text: str, language: Literal["hi", "en", "hinglish"], voice_id: str | None = None, sample_rate: int = 8000) -> TTSResult`
- **Normalized `TTSResult`:**
  - `audio_bytes: bytes`
  - `sample_rate: int`
  - `encoding: Literal["pcm16", "mulaw", "mp3", "wav"]`
  - `char_count: int`
  - `latency_ms: float`
  - `estimated_cost_usd: float`

### 4.4 `TelephonyProvider` (Call Control & Media Transport)
- **Purpose:** Abstract outbound dialing, inbound call acceptance, audio frame transport, and call termination.
- **Swappable Backends:** `ExotelTelephonyProvider`, `TwilioTelephonyProvider`, `MockTelephonyProvider`.
- **Contract:**
  - `provider_name: str`
  - `async def initiate_outbound_call(to_number: str, call_session_id: str, webhook_url: str) -> CallInitResult`
  - `async def send_audio(stream_id: str, audio_bytes: bytes, encoding: str) -> None`
  - `async def interrupt_audio(stream_id: str) -> None` (clear outbound audio buffer on caller barge-in)
  - `async def hangup(provider_call_id: str) -> None`
  - `def verify_webhook_signature(headers: dict[str, str], raw_body: bytes) -> bool`

### 4.5 `CRMProvider` (Lead Persistence & Manager Handoff)
- **Purpose:** Fetch callable leads, enforce DND flags, save qualification data, book site visits, and alert the human sales manager.
- **Swappable Backends:** `LocalJsonCRMProvider`, `WebhookCRMProvider` (future: Zoho/HubSpot/Google Sheets).
- **Contract:**
  - `provider_name: str`
  - `async def get_lead(lead_id: str) -> Lead | None`
  - `async def list_pending_outbound_leads(limit: int = 20) -> list[Lead]`
  - `async def update_lead(lead: Lead) -> None`
  - `async def mark_dnd(lead_id: str, reason: str) -> None`
  - `async def record_site_visit(lead_id: str, booking: SiteVisitBooking) -> None`

---

## 5. Call State Machine

The state machine in `src/dani_voice/core/state_machine.py` governs **what question is asked next** and **when the call ends**, keeping the LLM strictly scoped to phrasing and slot extraction.

### 5.1 States

| State | Purpose & Behavior |
|-------|--------------------|
| `INIT` | Load lead & project context; verify DND=false and calling hours (09:00–20:00 IST for outbound). |
| `GREETING_AND_DISCLOSURE` | Mandatory opening: greet lead by first name (if known), state **Dani Enterprises** and **automated assistant** status, confirm if it is a good time to talk. |
| `LANGUAGE_AND_INTENT_CHECK` | Confirm language (Hindi/Hinglish/English matched automatically) and what they are looking for (buy / invest / self-use) in Greater Noida. |
| `QUALIFY_REQUIREMENT` | Collect missing qualification slots **one question per turn**: (1) property type (`flat`/`plot`/`villa`/`commercial`), (2) preferred Greater Noida micro-market, (3) budget range, (4) purchase timeline. |
| `ANSWER_AND_GROUND` | Triggered when caller asks about a project/price/offer/RERA. Queries `knowledge/properties.json`. Answers strictly from matched fields, or states *"Our sales manager will share those exact details."* Then resumes qualification/booking. |
| `OFFER_SITE_VISIT` | Once core qualification is gathered (or caller requests a visit), propose a Greater Noida site visit and ask for preferred day/time window. |
| `CONFIRM_SITE_VISIT` | Repeat back project/area, day, and time window; confirm human sales manager will meet/coordinate. |
| `CALLBACK_SCHEDULED` | Caller is busy right now -> ask preferred callback time and wrap up politely. |
| `OPT_OUT_DND` | Immediate terminal branch if caller says *"not interested"*, *"don't call"*, *"wrong number"*, etc. Apologize/thank politely, mark `dnd=True`, hang up. |
| `CLOSING` | Polite sign-off summarizing next step (site visit confirmed or manager callback). |
| `ENDED` | Terminal state: flush masked call log, update CRM, close telephony session. |

### 5.2 Transition Diagram

```text
                             +--------+
                             |  INIT  |
                             +---+----+
                                 | (Outbound connected / Inbound answered)
                                 v
                  +--------------+--------------+
                  |   GREETING_AND_DISCLOSURE   |
                  |  ("Dani Enterprises automated|
                  |   assistant... good time?") |
                  +--+-----------+-----------+--+
                     |           |           |
       [Not interested / DND]    |           | [Busy / Call later]
                     |           | [Yes]     +-------------------+
                     |           v                               |
                     |   +-------+------------------+            |
                     |   | LANGUAGE_AND_INTENT_CHECK|            |
                     |   +-------+------------------+            |
                     |           |                               |
                     |           v                               |
                     |   +-------+------------------+            |
                     |   |   QUALIFY_REQUIREMENT    |<-----+     |
                     |   | (1 slot per turn: type ->|      |     |
                     |   |  sector -> budget ->     |      |     |
                     |   |  timeline)               |      |     |
                     |   +--+--------+-----------+--+      |     |
                     |      |        |           |         |     |
                     |      |  [Project Q]       |         |     |
                     |      |        v           |         |     |
                     |      |  +-----+--------+  |         |     |
                     |      |  |ANSWER_AND_   +--+---------+     |
                     |      |  |GROUND        |                  |
                     |      |  +--------------+                  |
                     |      |                                    |
                     |      | [Qualified or Visit Requested]     |
                     |      v                                    |
                     |   +--+---------------+                    |
                     |   | OFFER_SITE_VISIT |                    |
                     |   +--+---------------+                    |
                     |      |                                    |
                     |      | [Day/Time given]                   |
                     |      v                                    |
                     |   +--+-----------------+                  |
                     |   | CONFIRM_SITE_VISIT |                  |
                     |   +--+-----------------+                  |
                     |      |                                    |
                     |      |                                    v
                     |      |                         +----------+---------+
                     |      |                         | CALLBACK_SCHEDULED |
                     |      |                         +----------+---------+
                     |      |                                    |
                     v      |                                    |
              +------+------+---+                                |
              |   OPT_OUT_DND   |                                |
              | (Mark DND=true) |                                |
              +--------+--------+                                |
                       |                                         |
                       +------------------+----------------------+
                                          |
                                          v
                                     +----+----+
                                     | CLOSING |
                                     +----+----+
                                          |
                                          v
                                     +----+----+
                                     |  ENDED  |
                                     +---------+
```

### 5.3 Global Interrupt / Edge Transitions (Active in Any Non-Terminal State)
- **Opt-out / DND detected** -> immediate jump to `OPT_OUT_DND` -> `ENDED`.
- **Caller asks a property question** -> temporarily handle in `ANSWER_AND_GROUND`, then return to previous slot state.
- **Unintelligible audio / silence (`>= 2` consecutive retries)** -> polite prompt to repeat once; on 3rd failure, offer callback and move to `CLOSING`.
- **Max turn cap (e.g., `16` turns) or max duration (e.g., `5 min`)** -> transition cleanly to `CALLBACK_SCHEDULED` / `CLOSING` so human manager follows up.

---

## 6. Data Schema for a Lead (and Call Log)

### 6.1 Lead Schema (`Lead` — stored in CRM)

```json
{
  "lead_id": "lead_gn_20261201_001",
  "created_at": "2026-12-01T14:30:00+05:30",
  "updated_at": "2026-12-01T15:15:00+05:30",
  "contact": {
    "full_name": "Rahul Sharma",
    "phone_e164": "+919876543210",
    "phone_masked": "+91-98XXXXXX10",
    "preferred_language": "hinglish"
  },
  "source": {
    "channel": "99acres | magicbricks | website | inbound_call | referral",
    "enquiry_project_id": "dani_gn_west_sector1",
    "campaign": "greater_noida_winter_2026"
  },
  "compliance": {
    "consent_to_call": true,
    "dnd": false,
    "dnd_reason": null,
    "dnd_updated_at": null
  },
  "qualification": {
    "status": "new | contacted | qualified | visit_booked | callback | not_interested | unreachable",
    "intent": "self_use | investment | null",
    "property_type": "flat | plot | villa | commercial | null",
    "configuration": "2BHK | 3BHK | 100_sq_yd | null",
    "preferred_locations": ["Greater Noida West", "Sector 1"],
    "budget_min_lakhs": 60,
    "budget_max_lakhs": 85,
    "timeline_months": 3,
    "notes": "Asked about possession timeline; deferred exact payment plan to manager."
  },
  "site_visit": {
    "booked": true,
    "project_id": "dani_gn_west_sector1",
    "preferred_date": "2026-12-06",
    "preferred_time_window": "11:00-13:00",
    "assigned_manager": "Amit Verma",
    "confirmation_sent": false
  },
  "dial_stats": {
    "attempt_count": 1,
    "last_attempt_at": "2026-12-01T15:10:00+05:30",
    "next_retry_at": null,
    "last_call_id": "call_20261201_00042"
  }
}
```

> **Note on `phone_e164` vs `phone_masked`:** Only the CRM store and telephony dialer hold `phone_e164` for placing calls. Application logs, console output, analytics, and LLM prompts **must only receive `phone_masked`** (`+91-98XXXXXX10`).

### 6.2 Call Audit Log Schema (`logs/calls/YYYY-MM-DD/<call_id>.jsonl` or `.json`)

```json
{
  "call_id": "call_20261201_00042",
  "lead_id": "lead_gn_20261201_001",
  "phone_masked": "+91-98XXXXXX10",
  "direction": "outbound | inbound",
  "providers": {
    "telephony": "exotel",
    "stt": "sarvam",
    "llm": "gemini",
    "tts": "sarvam",
    "crm": "local_json"
  },
  "started_at": "2026-12-01T15:10:00+05:30",
  "ended_at": "2026-12-01T15:12:18+05:30",
  "duration_sec": 138.0,
  "final_state": "ENDED",
  "outcome": "visit_booked",
  "disclosure_delivered": true,
  "turns": [
    {
      "turn_index": 1,
      "timestamp": "2026-12-01T15:10:02+05:30",
      "state": "GREETING_AND_DISCLOSURE",
      "speaker": "agent",
      "text": "Namaste Rahul ji, main Dani Enterprises se automated assistant bol raha hoon. Kya abhi baat karne ka sahi samay hai?",
      "language": "hinglish",
      "latency_ms": {
        "stt_ms": 0.0,
        "llm_ms": 210.4,
        "tts_ms": 340.1,
        "total_ms": 550.5
      },
      "estimated_cost_usd": 0.0018
    },
    {
      "turn_index": 2,
      "timestamp": "2026-12-01T15:10:09+05:30",
      "state": "LANGUAGE_AND_INTENT_CHECK",
      "speaker": "lead",
      "text": "Haan boliye, Greater Noida West mein 3BHK dekh raha hoon.",
      "language": "hinglish",
      "latency_ms": {
        "stt_ms": 295.2,
        "llm_ms": 0.0,
        "tts_ms": 0.0,
        "total_ms": 295.2
      },
      "estimated_cost_usd": 0.0012
    }
  ],
  "totals": {
    "avg_agent_turn_latency_ms": 780.0,
    "p95_agent_turn_latency_ms": 1120.0,
    "total_estimated_cost_usd": 0.0195
  }
}
```

### 6.3 Grounded Knowledge Schema (`knowledge/properties.json` preview)
Each property entry contains: `project_id`, `name`, `micro_market` (e.g., Greater Noida West / Yamuna Expressway / Alpha-Beta-Gamma / Pari Chowk), `property_types`, `configurations`, `starting_price_display` (verified range or `null`), `rera_number` (verified only or `null`), `possession_status`, `highlights`, and `site_visit_address`. Unknown fields are `null` and never guessed.

---

## 7. Risk List & Mitigations

| ID | Risk | Severity | Impact | Mitigation |
|----|------|----------|--------|------------|
| R1 | **Price / Offer / RERA Hallucination** | Critical | Legal liability, angry leads, brand damage for Dani Enterprises. | Strict retrieval from `knowledge/properties.json`; explicit system prompt prohibition; regex/validator guardrail blocking unverified currency amounts (`₹`, `lakh`, `crore`), percentages, or RERA IDs not present in retrieved `grounded_facts`. |
| R2 | **TRAI DND / Telemarketing Compliance Violation** | Critical | Regulatory penalties and blocked caller IDs in India. | Outbound dialer checks `compliance.dnd == false` & `consent_to_call == true` + IST calling window (09:00–20:00) before dialing; instant `OPT_OUT_DND` transition on refusal; use registered DLT/telephony routes in production. |
| R3 | **High Turn Latency (>1.5s) Causing Awkward Silences** | High | Callers hang up or talk over the agent. | Keep LLM outputs <= 2 short sentences (`max_tokens` capped), stream TTS/audio where supported, track per-turn `stt_ms`, `llm_ms`, `tts_ms` in logs, and tune VAD end-of-speech timeout (e.g., 500–700 ms). |
| R4 | **Hinglish / Code-Switching ASR & TTS Errors** | High | Misunderstood budgets ("pachas lakh" vs "15 lakh") or unnatural robotic pronunciation. | Prefer Indian-language-tuned providers (Sarvam / Google `hi-IN`/`en-IN` with code-mix hints), confirm critical numbers (budget, date/time) verbally before finalizing booking, and keep provider layer swappable. |
| R5 | **PII / Phone Number Leakage in Logs or Prompts** | High | Privacy breach and non-compliance. | Central `mask_phone()` utility used by logger, error handlers, and telemetry; automated unit test scanning sample logs with regex to reject unmasked 10-digit Indian phone numbers; never pass raw phone number to LLM. |
| R6 | **Overly Long or Multi-Question AI Replies** | Medium | Callers get confused on voice calls and drop off. | Enforce sentence-count (`<= 2`) and question-mark (`<= 1`) validator in `guardrails.py`; if violated, truncate/rewrite or fall back to deterministic state template. |
| R7 | **Barge-In / Background Noise (Traffic, Family)** | Medium | False speech triggers or agent talking over the caller. | VAD energy + minimum speech duration threshold; telephony `interrupt_audio()` cancels buffered TTS on genuine caller speech; graceful noise fallback after 2–3 failed turns. |
| R8 | **External Provider Outage or Rate Limit** | Medium | Dropped calls or stalled outbound queue. | Timeouts + bounded retries on provider HTTP calls; clean fallback message (*"A manager will call you back shortly"*) + `ENDED` state; easy failover via `.env` provider switch. |
| R9 | **Runaway API / Telephony Costs** | Medium | Unexpected monthly bill during bulk lead campaigns. | Hard per-call max duration (5 min) and max turn cap (16 turns); dialer concurrency/daily budget limits; per-turn cost estimation logged on every call. |
