# Dani Enterprises — System Architecture & Flowcharts (`ARCHITECTURE.md`)

**Business:** Dani Enterprises (Real Estate — Greater Noida, UP, India)  
**Agent Persona:** Riya (Automated Voice Assistant — Hindi, Hinglish & English)  
**Scope Status:** Covers **Phases 0–3 (Implemented & Tested)** and shows integration seams for **Phases 4–5 (Planned)**.

---

## 1. Implementation Status & Boundaries

| Phase | Scope | Status | Primary Modules |
|---|---|---|---|
| **Phase 0–1** | Spec, fail-fast `.env` config, PII masking, provider interfaces, health check | **Implemented** | `src/dani_voice/config.py`, `providers/base.py`, `utils/masking.py`, `scripts/check_setup.py` |
| **Phase 2** | Conversation brain, state machine, 6 function tools, guardrails, `HOT`/`WARM`/`COLD` scoring, CLI text simulator | **Implemented** | `prompts/system_prompt.md`, `core/*.py`, `providers/llm/gemini.py`, `scripts/chat_sim.py` |
| **Phase 3** | Real-time laptop voice pipeline (Pipecat + Silero VAD), Sarvam/Google/NVIDIA/Mock STT & TTS, barge-in, silence & timeout timers, provider benchmark | **Implemented** | `src/dani_voice/voice/*.py`, `providers/stt/*.py`, `providers/tts/*.py`, `scripts/voice_sim.py`, `scripts/compare_providers.py` |
| **Phase 4** | Live Google Sheets `LeadStore` & manager `Notifier` adapters | **Planned** *(Interfaces & stubs ready)* | `providers/crm/google_sheets.py`, `providers/crm/webhook.py` |
| **Phase 5** | FastAPI webhook + Exotel `wss://` PSTN/ExoPhone bridge & outbound dialer | **Planned** *(Interfaces & stubs ready)* | `src/dani_voice/main.py`, `providers/telephony/exotel.py`, `core/dialer.py` |

---

## 2. High-Level System Architecture

```mermaid
flowchart LR
    subgraph AudioIO["Audio & Transport Layer"]
        MIC["Laptop Mic / Speaker\n(LocalAudioTransport + PyAudio)"]
        VAD["Silero VAD\n(VADProcessor)"]
        TEL["Planned: Exotel ExoPhone\n(FastAPI WSS 8kHz PCM)"]
    end

    subgraph VoiceRuntime["Real-Time Voice Runtime (Pipecat)"]
        PROC["DaniVoiceProcessor\n(pipecat_pipeline.py)"]
        CTRL["VoiceSessionController\n(session.py)\n- Greeting Cache\n- Barge-In & Echo Gate\n- 6s/12s Silence & Max Call"]
    end

    subgraph Brain["Conversation Brain (Text-In / Text-Out)"]
        ORCH["TextConversationOrchestrator\n(orchestrator.py)"]
        SM["ConversationStateMachine\n(state_machine.py)\n7 Slots + 6 Tools"]
        GRD["Guardrails\n(guardrails.py)\n<=2 Sentences, <=1 Q, Grounding"]
        SCR["Lead Scorer\n(scoring.py)\nHOT / WARM / COLD"]
        KB[("knowledge/properties.json\n(KnowledgeBase)")]
        PR[("prompts/system_prompt.md\n(Riya Persona)")]
    end

    subgraph Providers["Swappable Provider Layer (providers/base.py)"]
        STT["STTProvider\nDefault: Sarvam saaras:v4\nFallback: Google | Exp: NVIDIA"]
        LLM["LLMProvider\nDefault: Gemini 3.5 Flash Lite\nMock / NVIDIA NIM"]
        TTS["TTSProvider\nDefault: Sarvam bulbul:v3\nFallback: Google | Exp: NVIDIA"]
    end

    subgraph Ops["Audit, Security & Planned CRM"]
        LOG[("logs/calls/YYYY-MM-DD/*.jsonl\nMasked Phone + Latency + Cost")]
        CRM["Planned: Google Sheets LeadStore\n& Manager Notifier"]
    end

    MIC --> VAD --> PROC
    TEL -. "Phase 5" .-> PROC
    PROC <--> CTRL
    CTRL -->|"PCM16 16kHz / 8kHz"| STT
    STT -->|"Transcript + Lang"| ORCH
    ORCH <--> SM
    ORCH <--> PR
    ORCH <--> KB
    ORCH <--> LLM
    ORCH --> GRD
    SM --> SCR
    ORCH -->|"Safe Clauses"| TTS
    TTS -->|"PCM16 40ms Frames"| CTRL
    PROC -->|"OutputAudioRawFrame"| MIC
    CTRL -->|"Masked Audit Record"| LOG
    SM -. "Phase 4" .-> CRM
```

---

## 3. Real-Time Voice Turn & Interruption Sequence

This diagram shows how **Pipecat**, **Silero VAD**, **`VoiceSessionController`**, **Gemini tool calling**, and **Sarvam STT/TTS** coordinate during a live call, including barge-in, `--echo-gate`, and silence/timeout watchdogs.

```mermaid
sequenceDiagram
    autonumber
    participant Caller as Caller (Mic / Speaker)
    participant VAD as Silero VADProcessor
    participant Ctrl as VoiceSessionController
    participant STT as STTProvider (Sarvam/Fallback)
    participant Brain as TextConversationOrchestrator
    participant LLM as GeminiLLMProvider (SSE + Tools)
    participant TTS as TTSProvider (Sarvam/Fallback)

    Note over Ctrl,TTS: Call Start
    Ctrl->>Brain: start_call()
    Brain-->>Ctrl: Opening + AI Disclosure
    Ctrl->>TTS: synthesize() if not in _AUDIO_CACHE
    TTS-->>Ctrl: Cached PCM16 bytes
    Ctrl->>Caller: Emit 40ms OutputAudioRawFrame chunks

    Note over Caller,Ctrl: Caller Speaks (or Barges In)
    Caller->>VAD: InputAudioRawFrame
    alt EchoGate=OFF (Headphones) & Bot Speaking
        VAD->>Ctrl: VADUserStartedSpeakingFrame
        Ctrl->>Ctrl: Cancel active turn task & clear _playback_until
        Ctrl->>Caller: broadcast_interruption() -> halt speaker
    else EchoGate=ON (Laptop Speakers)
        Note over Ctrl: Ignore VAD while _is_playback_active() + 450ms tail
        VAD->>Ctrl: UserSpeakingFrame after playback ends
        Ctrl->>Ctrl: on_speech_active() -> begin capture
    end

    Caller->>VAD: Stops speaking
    VAD->>Ctrl: VADUserStoppedSpeakingFrame (mark end_of_speech_ts)
    Ctrl->>STT: transcribe(pcm16, sample_rate)
    STT-->>Ctrl: transcript + detected_language + stt_ms

    Ctrl->>Brain: handle_user_message(transcript, on_clause)
    Brain->>Brain: Check abusive cutoff + search properties.json
    Brain->>LLM: stream_generate_turn(history + tools)
    alt LLM Emits Tool Call(s)
        LLM-->>Brain: functionCall (e.g., save_lead_field / book_site_visit)
        Brain->>Brain: StateMachine validates & executes tool
        Brain->>LLM: Round 2 stream with role="user" functionResponse
    end
    LLM-->>Brain: Text deltas (merged if < 25 chars)
    Brain->>Brain: enforce_turn_guardrails() per clause & turn
    Brain-->>Ctrl: on_clause(safe_text)

    Ctrl->>TTS: stream_synthesize(safe_text, sample_rate)
    TTS-->>Ctrl: PCM16 chunks (mark first_tts_byte_ts)
    Ctrl->>Caller: Emit 40ms OutputAudioRawFrame chunks
    Ctrl->>Ctrl: Record end-to-end latency & turn cost

    Note over Ctrl,Caller: Watchdog Timers
    alt 6s Idle Silence
        Ctrl->>Caller: Play cached "Hello, are you there?"
    else 12s Total Unresponsive
        Ctrl->>Caller: Polite closing + end_call("silence_timeout")
    else Elapsed >= MAX_CALL_SECONDS
        Ctrl->>Caller: Handover + polite closing + end_call("max_call_seconds")
    end
```

---

## 4. Call State Machine & Qualification Flow

Qualification slots are tracked deterministically in `ConversationStateMachine` (`src/dani_voice/core/state_machine.py`) in strict order so Riya **never repeats a collected question** and **rejects half-information** (such as vague dates or after-dark site visit times).

```mermaid
stateDiagram-v2
    [*] --> INIT
    INIT --> GREETING_AND_DISCLOSURE: start_call() / opening_message()

    GREETING_AND_DISCLOSURE --> QUALIFY_REQUIREMENT: Permission granted OR slot shared
    GREETING_AND_DISCLOSURE --> OPT_OUT_DND: "Not interested" / "Wrong number"
    GREETING_AND_DISCLOSURE --> CALLBACK_SCHEDULED: "Call later" / "Ask wife"

    state QUALIFY_REQUIREMENT {
        [*] --> Q1_Name: next_target_field()
        Q1_Name --> Q2_Location: save_lead_field("name")
        Q2_Location --> Q3_Budget: save_lead_field("preferred_location")
        Q3_Budget --> Q4_PropertyBHK: save_lead_field("budget_range")
        Q4_PropertyBHK --> Q5_Timeline: save_lead_field("property_type_bhk")
        Q5_Timeline --> Q6_HomeLoan: save_lead_field("buying_timeline")
        Q6_HomeLoan --> [*]: save_lead_field("home_loan_needed")
    }

    QUALIFY_REQUIREMENT --> QUALIFY_REQUIREMENT: Vague budget/timeline -> clarification_needed
    QUALIFY_REQUIREMENT --> OFFER_SITE_VISIT: 6 slots collected
    OFFER_SITE_VISIT --> OFFER_SITE_VISIT: Vague date OR slot outside 10AM-6PM -> clarify
    OFFER_SITE_VISIT --> CONFIRM_SITE_VISIT: book_site_visit(resolved_date, daytime_slot)

    CONFIRM_SITE_VISIT --> ENDED: handover_to_human() + end_call("visit_booked")
    CALLBACK_SCHEDULED --> ENDED: request_callback(time) + end_call("callback_scheduled")
    OPT_OUT_DND --> ENDED: mark_not_interested() + end_call()
    QUALIFY_REQUIREMENT --> ENDED: Abusive / Silence 12s / MAX_CALL_SECONDS

    ENDED --> [*]
```

### Slot Validation & Half-Information Rules
- **`buying_timeline`:** Calendar dates (`"2 january"`) and Hinglish phrases (`"do mahine"`, `"immediate"`) are parsed via `parse_timeline_months()`. Vague values (`"not exact date"`, `"maybe"`) trigger 1 polite clarification request (`clarification_needed`) before accepting undecided.
- **`budget_range`:** Parsed via `parse_budget_lakhs()` (supporting `"72-89 lakhs"`, `"1.2 crore"`). Non-numeric vague answers request an approximate range once.
- **`book_site_visit(date, time_slot)`:** Resolves relative weekdays (`"sunday"` -> `"2026-12-06 (Sunday)"`) and enforces **daylight site-visit hours (`10:00 AM – 6:00 PM`)**—rejecting `7:00 PM` or `"weekend"` with a polite re-prompt.

---

## 5. Grounding Guardrails & Lead Scoring Decision Flow

```mermaid
flowchart TD
    IN["Raw LLM Text + User Text + properties.json"] --> PII["scrub_phones_in_text()\nMask any 10-digit / E.164 numbers"]
    PII --> CLAIM{"Contains price, %, or RERA\nNOT in properties.json\nor caller's own budget?"}
    CLAIM -->|"Yes"| SAFE_P["Replace with SAFE_PRICING_FALLBACK\n+ next_question_fallback"]
    CLAIM -->|"No"| LOAN{"Contains loan approval\npromise?"}
    LOAN -->|"Yes"| SAFE_L["Replace with SAFE_LOAN_FALLBACK\n+ next_question_fallback"]
    LOAN -->|"No"| LEN["Enforce <= 2 Sentences\nand <= 1 Question Mark"]
    SAFE_P --> LEN
    SAFE_L --> LEN
    LEN --> OUT["Safe Spoken Reply -> TTS"]

    SCORE_IN["Lead State Update"] --> NEG{"not_interested OR\nwrong_number OR abusive?"}
    NEG -->|"Yes"| COLD1["COLD"]
    NEG -->|"No"| HOT_CHK{"budget_range set AND\ntimeline < 3 months AND\nsite_visit.booked?"}
    HOT_CHK -->|"Yes"| HOT["HOT"]
    HOT_CHK -->|"No"| WARM_CHK{"visit_booked OR callback OR\ncollected_count >= 2?"}
    WARM_CHK -->|"No"| COLD2["COLD"]
    WARM_CHK -->|"Yes"| LONG_CHK{"timeline > 9 months AND\nno visit_booked?"}
    LONG_CHK -->|"Yes"| COLD3["COLD"]
    LONG_CHK -->|"No"| WARM["WARM"]
```

---

## 6. Swappable Provider Matrix & Fallback Design

Every vendor integration sits behind an abstract base class in `src/dani_voice/providers/base.py` and is instantiated through `src/dani_voice/providers/factory.py`.

| Role | Interface | Default (Production) | Fallback | Experimental / Offline | Sample Rates |
|---|---|---|---|---|---|
| **LLM** | `LLMProvider` | `GeminiLLMProvider` (`gemini-3.5-flash-lite`, SSE + Tools) | `NvidiaNimLLMProvider` *(planned adapter; config ready)* | `MockLLMProvider` | N/A |
| **STT** | `STTProvider` | `SarvamSTTProvider` (`saaras:v4` `codemix` / `saarika:v2.5`) | `GoogleSTTProvider` (`FallbackSTTProvider` auto-switch) | `NvidiaNimSTTProvider` (Preview), `MockSTTProvider` | `16000` Hz, `8000` Hz |
| **TTS** | `TTSProvider` | `SarvamTTSProvider` (`bulbul:v3` / `bulbul:v4-flash`, WS + REST) | `GoogleTTSProvider` (`FallbackTTSProvider` auto-switch) | `NvidiaNimTTSProvider` (Preview), `MockTTSProvider` | `16000` Hz, `8000` Hz |
| **Lead Store** | `LeadStore` | `GoogleSheetsLeadStore` *(Phase 4)* | `LocalJsonCRMProvider` *(Phase 4)* | `WebhookCRMProvider` *(Phase 4)* | N/A |
| **Notifier** | `Notifier` | `ConsoleNotifier` *(Phase 4)* | `WebhookNotifier` *(Phase 4)* | — | N/A |
| **Telephony** | `TelephonyProvider` | `ExotelTelephonyProvider` *(Phase 5)* | `TwilioTelephonyProvider` *(Phase 5)* | `MockTelephonyProvider` | `8000` / `16000` Hz |

---

## 7. Security, Observability & Repository Layout

### Security & Compliance Controls
- **Zero hardcoded secrets:** Loaded exclusively from `.env` via `load_settings()` in `src/dani_voice/config.py` with fail-fast `ConfigurationError` validation; `.env`, `secrets/`, `logs/`, and `data/tts_samples/` are excluded in `.gitignore`.
- **PII Phone Masking:** `mask_phone()` formats `+919876543210` -> `+91-98XXXXXX10`. `PhoneMaskingFilter` scrubs every application log line, and `write_call_audit_log()` scrubs all transcript turns before writing JSONL.
- **Latency & Cost Telemetry:** Every call records per-turn `stt_ms`, `llm_ms`, `tts_ms`, `total_ms` (end of user speech -> first TTS audio byte), summary `avg` / `p95` / `worst` ms, and estimated USD costs (`utils/cost.py`) in `logs/calls/YYYY-MM-DD/<call_id>.jsonl`.

### Active Project Map

```text
dani-voice-telecaller/
├── ARCHITECTURE.md                 # This architecture & flowchart reference
├── SPEC.md                         # Original design specification & risk register
├── .env.example                    # Environment variable template (empty secrets)
├── prompts/system_prompt.md        # Riya persona, rules, and edge-case playbook
├── knowledge/properties.json       # Verified Dani Enterprises project facts
├── scripts/
│   ├── check_setup.py              # Provider credential health check
│   ├── chat_sim.py                 # Text-in / text-out CLI simulator
│   ├── voice_sim.py                # Live laptop Mic -> VAD -> STT -> LLM -> TTS -> Speaker
│   └── compare_providers.py        # 10-phrase STT/TTS accuracy, latency & cost benchmark
├── src/dani_voice/
│   ├── config.py                   # Fail-fast Pydantic settings loader
│   ├── models/                     # Lead, CallAuditLog, CallState, PropertyProject
│   ├── core/                       # KnowledgeBase, StateMachine, Guardrails, Scoring, Orchestrator
│   ├── providers/                  # Base ABCs, factory + fallback, LLM/STT/TTS adapters
│   ├── voice/                      # Pipecat processor + VoiceSessionController
│   └── utils/                      # Phone masking, logger, audio PCM/WAV, cost estimators
└── tests/                          # Unit & E2E tests (config, masking, scoring, brain, voice)
```
