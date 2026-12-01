"""System prompt loader and tool declarations for Riya (Dani Enterprises)."""

from __future__ import annotations

from pathlib import Path

from dani_voice.config import PROJECT_ROOT
from dani_voice.providers.base import ToolDefinition

SYSTEM_PROMPT_PATH = PROJECT_ROOT / "prompts" / "system_prompt.md"

QUALIFICATION_ORDER: tuple[str, ...] = (
    "name",
    "preferred_location",
    "budget_range",
    "property_type_bhk",
    "buying_timeline",
    "home_loan_needed",
    "site_visit_slot",
)

FIELD_QUESTIONS: dict[str, dict[str, str]] = {
    "name": {
        "hinglish": "Aapka shubh naam kya hai?",
        "hi": "आपका शुभ नाम क्या है?",
        "en": "May I know your good name, please?",
    },
    "preferred_location": {
        "hinglish": "Greater Noida mein aapko kaunsa area ya sector zyada pasand hai?",
        "hi": "ग्रेटर नोएडा में आपको कौन-सा एरिया या सेक्टर ज़्यादा पसंद है?",
        "en": "Which area or sector in Greater Noida do you prefer?",
    },
    "budget_range": {
        "hinglish": "Aapne apna lagbhag budget range kya socha hai?",
        "hi": "आपने अपना लगभग बजट क्या सोचा है?",
        "en": "What approximate budget range do you have in mind?",
    },
    "property_type_bhk": {
        "hinglish": "Aap 2BHK, 3BHK flat dekh rahe hain, ya plot ya villa?",
        "hi": "आप 2BHK, 3BHK फ्लैट देख रहे हैं, या प्लॉट या विला?",
        "en": "Are you looking for a 2BHK, 3BHK flat, or a plot or villa?",
    },
    "buying_timeline": {
        "hinglish": "Aap kab tak property lene ka plan kar rahe hain?",
        "hi": "आप कब तक प्रॉपर्टी लेने की योजना बना रहे हैं?",
        "en": "What is your buying timeline?",
    },
    "home_loan_needed": {
        "hinglish": "Kya aapko is purchase ke liye home loan ki zaroorat hogi?",
        "hi": "क्या आपको इस खरीदारी के लिए होम लोन की ज़रूरत होगी?",
        "en": "Will you require a home loan for this purchase?",
    },
    "site_visit_slot": {
        "hinglish": "Site visit ke liye aapke liye kaunsa din aur time slot sahi rahega?",
        "hi": "साइट विज़िट के लिए आपके लिए कौन-सा दिन और समय सही रहेगा?",
        "en": "Which day and time slot would work best for a site visit?",
    },
}

TOOL_DEFINITIONS: list[ToolDefinition] = [
    ToolDefinition(
        name="save_lead_field",
        description=(
            "Save one collected qualification field from the caller. "
            "Call this immediately whenever the user provides any qualification detail."
        ),
        parameters={
            "type": "OBJECT",
            "properties": {
                "field": {
                    "type": "STRING",
                    "description": (
                        "Field name. Must be one of: name, preferred_location, "
                        "budget_range, property_type_bhk, buying_timeline, home_loan_needed."
                    ),
                },
                "value": {
                    "type": "STRING",
                    "description": "Normalized value provided by the caller (e.g., 'yes'/'no' for home_loan_needed).",
                },
            },
            "required": ["field", "value"],
        },
    ),
    ToolDefinition(
        name="book_site_visit",
        description="Book a Greater Noida property site visit once the caller gives a date and time slot.",
        parameters={
            "type": "OBJECT",
            "properties": {
                "date": {
                    "type": "STRING",
                    "description": "Preferred visit date or day (e.g. '2026-12-06' or 'this Saturday').",
                },
                "time_slot": {
                    "type": "STRING",
                    "description": "Preferred time window (e.g. '11:00 AM - 12:00 PM' or 'morning').",
                },
            },
            "required": ["date", "time_slot"],
        },
    ),
    ToolDefinition(
        name="request_callback",
        description="Schedule a callback when the caller says call later, is busy, wants WhatsApp info, or wants to ask family.",
        parameters={
            "type": "OBJECT",
            "properties": {
                "time": {
                    "type": "STRING",
                    "description": "Requested callback time or context (e.g. 'evening 6 PM' or 'tomorrow morning').",
                },
            },
            "required": ["time"],
        },
    ),
    ToolDefinition(
        name="mark_not_interested",
        description="Mark the lead as not interested or wrong number so they are not called again.",
        parameters={"type": "OBJECT", "properties": {}},
    ),
    ToolDefinition(
        name="handover_to_human",
        description="Escalate or hand over the lead to a human sales manager (for closing, visit follow-up, pricing/WhatsApp details, or explicit request).",
        parameters={
            "type": "OBJECT",
            "properties": {
                "reason": {
                    "type": "STRING",
                    "description": "Short reason for manager handover.",
                },
            },
            "required": ["reason"],
        },
    ),
    ToolDefinition(
        name="end_call",
        description="End the conversation politely once visit is booked, callback is set, or caller opts out/is abusive.",
        parameters={
            "type": "OBJECT",
            "properties": {
                "reason": {
                    "type": "STRING",
                    "description": "Short ending reason (e.g. visit_booked, callback_scheduled, not_interested, wrong_number, abusive_caller).",
                },
            },
            "required": ["reason"],
        },
    ),
]


def load_system_prompt(
    *,
    company_name: str = "Dani Enterprises",
    manager_name: str = "Sales Manager",
    prompt_path: Path | str = SYSTEM_PROMPT_PATH,
) -> str:
    """Load `prompts/system_prompt.md` and substitute runtime business placeholders."""
    target = Path(prompt_path)
    raw = target.read_text(encoding="utf-8")
    return (
        raw.replace("[Riya]", "Riya")
        .replace("[Company Name]", company_name)
        .replace("{{manager_name}}", manager_name)
    )
