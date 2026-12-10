import json
import re

from django.conf import settings
from openai import OpenAI, OpenAIError

from apps.sources.models import SourceConfiguration


class OpenAIBackendError(RuntimeError):
    pass


def parse_json_reply(content):
    """Accept an entire JSON response, optionally wrapped in one Markdown code block."""
    raw = (content or "").strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", raw, flags=re.I | re.S)
    return json.loads(fenced.group(1) if fenced else raw)


class OpenAICompatibleClient:
    def __init__(self, *, api_key=None, base_url=None, model=None, client=None):
        config = SourceConfiguration.effective_settings(
            "openai",
            {
                "api_key": settings.OPENAI_API_KEY,
                "base_url": settings.OPENAI_BASE_URL,
                "model": settings.OPENAI_MODEL,
            },
        )
        self.model = model or config["model"]
        resolved_api_key = api_key or config["api_key"]
        # The SDK accepts an empty string and fails only on the first request.
        # Validate our effective configuration before constructing a transport.
        if client is None and not (resolved_api_key or "").strip():
            raise OpenAIBackendError("AI provider configuration is missing an API key.")
        try:
            self.client = client if client is not None else OpenAI(
                api_key=resolved_api_key,
                base_url=base_url or config["base_url"] or None,
            )
        except OpenAIError as exc:
            raise OpenAIBackendError("AI provider could not be initialized; check its configuration.") from exc

    def complete(self, *, system, user, temperature=0.2, model=None, reasoning_level=None):
        return self.complete_messages(
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=temperature,
            model=model,
            reasoning_level=reasoning_level,
        )

    def complete_messages(self, *, messages, temperature=0.2, model=None, reasoning_level=None):
        message = self._message(messages, temperature, model, reasoning_level)
        return (message.content or "").strip()

    def tool_turn(self, messages, *, schemas, model, reasoning_level):
        """Return one native tool request or a final JSON result; keep SDK objects out of the runner."""
        options = {"tools": schemas, "parallel_tool_calls": False} if schemas else {}
        message = self._message(messages, 0.1, model, reasoning_level, **options)
        calls = message.tool_calls or []
        if not calls:
            return parse_json_reply(message.content), None
        if len(calls) != 1 or calls[0].type != "function":
            raise ValueError("Expected one lookup.")
        call = calls[0]
        assistant = {"role": "assistant", "tool_calls": [{"id": call.id, "type": "function",
                     "function": {"name": call.function.name, "arguments": call.function.arguments}}]}
        return {"tool": call.function.name, "arguments": json.loads(call.function.arguments)}, assistant

    def _message(self, messages, temperature, model, reasoning_level, **options):
        selected_model = model or self.model
        request = {
            "model": selected_model,
            "messages": messages,
            **options,
        }
        if temperature is not None and self._supports_temperature(selected_model):
            request["temperature"] = temperature
        if reasoning_level:
            request["reasoning_effort"] = reasoning_level
        try:
            response = self.client.chat.completions.create(**request)
        except Exception as exc:
            # OpenAI-compatible providers do not expose a model-capabilities
            # endpoint consistently. Retry once when an otherwise unknown model
            # explicitly rejects temperature, then keep the compatible request.
            if "temperature" in request and self._temperature_is_unsupported(exc):
                request.pop("temperature")
                try:
                    response = self.client.chat.completions.create(**request)
                except Exception as retry_exc:
                    raise OpenAIBackendError(str(retry_exc)) from retry_exc
            else:
                raise OpenAIBackendError(str(exc)) from exc

        return response.choices[0].message

    @staticmethod
    def _supports_temperature(model):
        """Return whether a model accepts a non-default temperature setting."""
        normalized_model = (model or "").strip().lower()
        return not normalized_model.startswith(("gpt-5", "o1", "o3", "o4-mini"))

    @staticmethod
    def _temperature_is_unsupported(exc):
        message = str(exc).lower()
        return "temperature" in message and (
            "unsupported" in message or "only the default" in message
        )
