"""Interactive text-in / text-out CLI chat simulator for Dani Enterprises (Riya).

Usage:
    python scripts/chat_sim.py
    python scripts/chat_sim.py --mock
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.config import ConfigurationError, load_settings
from dani_voice.core.knowledge_base import KnowledgeBase
from dani_voice.core.orchestrator import TextConversationOrchestrator, TurnOutput
from dani_voice.models.lead import Lead, LeadContact, LeadSource
from dani_voice.providers.factory import build_llm_provider
from dani_voice.utils.masking import mask_phone


def _build_demo_lead() -> Lead:
    now = datetime.now(UTC)
    raw_phone = "+919876543210"
    return Lead(
        lead_id=f"lead_sim_{now.strftime('%Y%m%d_%H%M%S')}",
        created_at=now,
        updated_at=now,
        contact=LeadContact(
            full_name="Customer",
            phone_e164=raw_phone,
            phone_masked=mask_phone(raw_phone),
            preferred_language="hinglish",
        ),
        source=LeadSource(
            channel="cli_simulator",
            enquiry_project_id="dani_gn_west_sector1",
            campaign="greater_noida_local_sim",
        ),
    )


def _print_turn(turn: TurnOutput) -> None:
    for tc in turn.tool_calls:
        args_json = json.dumps(tc.arguments, ensure_ascii=False)
        res_json = json.dumps(tc.result, ensure_ascii=False)
        print(f"  [TOOL] {tc.name}({args_json}) -> {res_json}")
    if turn.guardrail_reasons:
        print(f"  [GUARDRAIL] {', '.join(turn.guardrail_reasons)}")
    meta = f"{turn.state.value} | {turn.language} | {turn.lead_score}"
    if turn.llm_ms > 0:
        meta += f" | {turn.llm_ms:.0f} ms"
    print(f"\nRiya [{meta}]: {turn.reply_text}\n")


async def run_simulator(*, force_mock: bool) -> int:
    """Run an interactive text conversation loop against the configured LLM provider."""
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"[FAIL] Configuration validation:\n{exc}", file=sys.stderr)
        return 1

    llm = build_llm_provider(settings, force_mock=force_mock)
    kb = KnowledgeBase.load()
    lead = _build_demo_lead()

    orchestrator = TextConversationOrchestrator(
        llm_provider=llm,
        lead=lead,
        knowledge_base=kb,
        manager_name=settings.manager_default_name,
    )

    print("=" * 68)
    print(f"Dani Enterprises — Text Chat Simulator (LLM={llm.provider_name})")
    print("Commands: /state (inspect collected fields), /quit (end & save log)")
    print("=" * 68)

    opening = orchestrator.start_call()
    _print_turn(opening)

    while not orchestrator.state_machine.ended:
        try:
            user_text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting simulator...")
            break

        if not user_text:
            continue
        if user_text == "/quit":
            break
        if user_text == "/state":
            sm = orchestrator.state_machine
            print(
                "\n[STATE]",
                json.dumps(
                    {
                        "state": sm.state.value,
                        "language": sm.language,
                        "lead_score": sm.current_lead_score(),
                        "collected_fields": sm.collected_fields,
                        "missing_fields": sm.missing_fields(),
                        "site_visit_booked": sm.lead.site_visit.booked,
                        "dnd": sm.lead.compliance.dnd,
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
                "\n",
            )
            continue

        try:
            turn = await orchestrator.handle_user_message(user_text)
        except Exception as exc:  # noqa: BLE001
            print(f"\n[ERROR] Turn failed: {exc}\n", file=sys.stderr)
            continue

        _print_turn(turn)

    log_path = orchestrator.finalize_call()
    sm = orchestrator.state_machine
    print("=" * 68)
    print("Call Summary")
    print(f"  Final State     : {sm.state.value}")
    print(f"  Lead Score      : {sm.current_lead_score()}")
    print(f"  Collected Fields: {json.dumps(sm.collected_fields, ensure_ascii=False)}")
    print(f"  Total Cost (USD): ${orchestrator.audit_log.totals.total_estimated_cost_usd:.6f}")
    print(f"  Audit Log Saved : {log_path}")
    print("=" * 68)
    return 0


def main() -> int:
    """CLI entrypoint for `python scripts/chat_sim.py`."""
    parser = argparse.ArgumentParser(description="Dani Enterprises AI tele-caller text simulator.")
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Use offline MockLLMProvider instead of calling Gemini API.",
    )
    args = parser.parse_args()
    try:
        return asyncio.run(run_simulator(force_mock=args.mock))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
