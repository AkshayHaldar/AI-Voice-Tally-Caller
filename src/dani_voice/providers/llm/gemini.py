"""Google Gemini LLM provider adapter implementing the `LLMProvider` interface."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from dani_voice.models.call import ChatMessage
from dani_voice.providers.base import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMStreamEvent,
    ToolCall,
)
from dani_voice.utils.cost import estimate_llm_cost_usd


class GeminiLLMError(RuntimeError):
    """Raised when the Gemini API returns an error or malformed response."""


class GeminiLLMProvider(LLMProvider):
    """Gemini `generateContent` REST adapter with function/tool calling support."""

    provider_name = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        timeout_sec: float = 20.0,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
    ) -> None:
        if not api_key.strip():
            raise ValueError("GeminiLLMProvider requires a non-empty api_key.")
        self._api_key = api_key.strip()
        self._model = model
        self._timeout = timeout_sec
        self._base_url = base_url.rstrip("/")

    def _build_payload(self, request: LLMRequest) -> dict[str, Any]:
        system_sections = [
            request.system_prompt.strip(),
            "## Current Turn State & Next Required Field\n" + request.state_instruction,
            "## Lead Context (Masked)\n" + json.dumps(request.lead_context, ensure_ascii=False),
            "## Verified Property Facts (knowledge/properties.json)\n"
            + json.dumps(request.grounded_facts, ensure_ascii=False),
        ]

        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": "\n\n".join(system_sections)}]},
            "contents": self._build_contents(request.conversation_history),
            "generationConfig": {
                "maxOutputTokens": request.max_tokens,
                "temperature": 0.3,
            },
        }
        if request.tools:
            payload["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "parameters": tool.parameters,
                        }
                        for tool in request.tools
                    ]
                }
            ]
            payload["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
        return payload

    async def generate_turn(self, request: LLMRequest) -> LLMResponse:
        """Call Gemini `generateContent` with system prompt, grounded facts, history, and tools."""
        url = f"{self._base_url}/models/{self._model}:generateContent"
        payload = self._build_payload(request)

        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                url,
                headers={"x-goog-api-key": self._api_key},
                json=payload,
            )
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        if resp.status_code != 200:
            raise GeminiLLMError(f"Gemini HTTP {resp.status_code}: {resp.text[:400]}")

        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise GeminiLLMError(f"Gemini returned no candidates: {data}")

        parts = candidates[0].get("content", {}).get("parts", [])
        text_chunks: list[str] = []
        tool_calls: list[ToolCall] = []

        for part in parts:
            if isinstance(part.get("text"), str):
                text_chunks.append(part["text"])
            if "functionCall" in part:
                fc = part["functionCall"]
                tool_calls.append(
                    ToolCall(
                        name=fc.get("name", ""),
                        arguments=fc.get("args") or {},
                        thought_signature=part.get("thoughtSignature"),
                    )
                )

        usage = data.get("usageMetadata") or {}
        in_tokens = int(usage.get("promptTokenCount", 0))
        out_tokens = int(usage.get("candidatesTokenCount", 0))
        cost_usd = estimate_llm_cost_usd(in_tokens, out_tokens, self.provider_name)

        return LLMResponse(
            reply_text=" ".join(chunk.strip() for chunk in text_chunks if chunk.strip()),
            tool_calls=tool_calls,
            detected_language=request.preferred_language,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            latency_ms=latency_ms,
            estimated_cost_usd=cost_usd,
        )

    async def stream_generate_turn(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]:
        """Stream Gemini SSE deltas (`streamGenerateContent?alt=sse`) for low-latency TTS."""
        url = f"{self._base_url}/models/{self._model}:streamGenerateContent?alt=sse"
        payload = self._build_payload(request)

        text_chunks: list[str] = []
        tool_calls: list[ToolCall] = []
        in_tokens = 0
        out_tokens = 0
        t0 = time.perf_counter()

        async with httpx.AsyncClient(timeout=self._timeout) as client, client.stream(
            "POST",
            url,
            headers={"x-goog-api-key": self._api_key},
            json=payload,
        ) as resp:
            if resp.status_code != 200:
                body = await resp.aread()
                raise GeminiLLMError(
                    f"Gemini stream HTTP {resp.status_code}: {body.decode('utf-8', 'ignore')[:400]}"
                )

            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                raw_json = line[5:].strip()
                if not raw_json or raw_json == "[DONE]":
                    continue
                event = json.loads(raw_json)
                usage = event.get("usageMetadata") or {}
                if usage:
                    in_tokens = int(usage.get("promptTokenCount", in_tokens))
                    out_tokens = int(usage.get("candidatesTokenCount", out_tokens))
                candidates = event.get("candidates") or []
                if not candidates:
                    continue
                for part in candidates[0].get("content", {}).get("parts", []):
                    delta = part.get("text")
                    if isinstance(delta, str) and delta:
                        text_chunks.append(delta)
                        yield LLMStreamEvent(text_delta=delta)
                    if "functionCall" in part:
                        fc = part["functionCall"]
                        tool_calls.append(
                            ToolCall(
                                name=fc.get("name", ""),
                                arguments=fc.get("args") or {},
                                thought_signature=part.get("thoughtSignature"),
                            )
                        )

        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        cost_usd = estimate_llm_cost_usd(in_tokens, out_tokens, self.provider_name)
        yield LLMStreamEvent(
            done_response=LLMResponse(
                reply_text="".join(text_chunks).strip(),
                tool_calls=tool_calls,
                detected_language=request.preferred_language,
                input_tokens=in_tokens,
                output_tokens=out_tokens,
                latency_ms=latency_ms,
                estimated_cost_usd=cost_usd,
            )
        )

    @staticmethod
    def _build_contents(history: list[ChatMessage]) -> list[dict[str, Any]]:
        """Convert normalized ChatMessages into valid Gemini `contents` (must start with user)."""
        contents: list[dict[str, Any]] = []

        for msg in history:
            if msg.role == "user":
                contents.append({"role": "user", "parts": [{"text": msg.content}]})
            elif msg.role == "assistant":
                parts: list[dict[str, Any]] = []
                if msg.content:
                    parts.append({"text": msg.content})
                for tc in msg.tool_calls:
                    fc_part: dict[str, Any] = {
                        "functionCall": {
                            "name": tc.get("name", ""),
                            "args": tc.get("arguments") or {},
                        }
                    }
                    if tc.get("thought_signature"):
                        fc_part["thoughtSignature"] = tc["thought_signature"]
                    parts.append(fc_part)
                if parts:
                    contents.append({"role": "model", "parts": parts})
            elif msg.role == "tool":
                fr_part = {
                    "functionResponse": {
                        "name": msg.tool_name or "",
                        "response": msg.tool_response or {"ok": True},
                    }
                }
                if (
                    contents
                    and contents[-1].get("role") == "user"
                    and "functionResponse" in contents[-1]["parts"][0]
                ):
                    contents[-1]["parts"].append(fr_part)
                else:
                    contents.append({"role": "user", "parts": [fr_part]})

        # Gemini requires the first turn in `contents` to have role "user".
        if not contents or contents[0].get("role") != "user":
            contents.insert(
                0,
                {
                    "role": "user",
                    "parts": [{"text": "[Call connected. You initiated the call with your greeting.]"}],
                },
            )
        return contents

    async def health_check(self) -> tuple[bool, str]:
        """Verify Gemini connectivity with a minimal `generateContent` request."""
        url = f"{self._base_url}/models/{self._model}:generateContent"
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.post(
                    url,
                    headers={"x-goog-api-key": self._api_key},
                    json={
                        "contents": [{"parts": [{"text": "Reply with OK"}]}],
                        "generationConfig": {"maxOutputTokens": 5, "temperature": 0.0},
                    },
                )
            if resp.status_code == 200:
                return True, f"model={self._model}"
            return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
        except httpx.HTTPError as exc:
            return False, f"{type(exc).__name__}: {exc}"
