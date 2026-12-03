"""Claude API engine: the app calls Claude directly with the Anthropic SDK.

Auth: Settings.api_key if set, otherwise whatever the SDK finds
(ANTHROPIC_API_KEY, or an `ant auth login` profile).
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import TypeVar

import anthropic
from pydantic import BaseModel

from . import prompts
from .imaging import page_for_claude
from .models import Chapter, ChapterTranslation, PageReading, Project, RefitResult, Settings

T = TypeVar("T", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class EngineError(RuntimeError):
    pass


def _image_block(png: bytes) -> dict:
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": base64.standard_b64encode(png).decode()},
    }


class ApiEngine:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = anthropic.Anthropic(api_key=settings.api_key) if settings.api_key else anthropic.Anthropic()

    def _call(self, system: str, content: list[dict], schema: type[T], max_tokens: int = 64000) -> T:
        """One streamed, structured request. Falls back server-side on refusals."""
        try:
            with self.client.beta.messages.stream(
                model=self.settings.api_model,
                max_tokens=max_tokens,
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": content}],
                thinking={"type": "adaptive"},
                output_config={"effort": self.settings.api_effort},
                output_format=schema,
                betas=[FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                msg = stream.get_final_message()
        except anthropic.AuthenticationError as e:
            raise EngineError("Claude API: authentication failed. Set an API key in Settings or run `ant auth login`.") from e
        except anthropic.RateLimitError as e:
            raise EngineError("Claude API: rate limited even after retries. Try again in a bit or lower concurrency.") from e
        except anthropic.APIStatusError as e:
            raise EngineError(f"Claude API error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise EngineError(f"Claude API: network error ({e})") from e

        if msg.stop_reason == "refusal":
            cat = getattr(msg.stop_details, "category", None) if msg.stop_details else None
            raise EngineError(f"Claude declined this request (category: {cat}).")
        if msg.stop_reason == "max_tokens":
            raise EngineError("Claude ran out of output tokens - try a smaller chapter.")
        if msg.parsed_output is None:
            raise EngineError("Claude returned no structured output.")
        return msg.parsed_output

    # ------------------------------------------------------------ stages

    def read_page(self, image: Path, project: Project) -> PageReading:
        png, _, _ = page_for_claude(image)
        system = prompts.style_guide(self.settings, project)
        content = [_image_block(png), {"type": "text", "text": prompts.READ_INSTRUCTIONS}]
        return self._call(system, content, PageReading, max_tokens=32000)

    def translate(
        self,
        project: Project,
        chapter: Chapter,
        images: list[Path],
        summaries: list[tuple[str, str]],
    ) -> ChapterTranslation:
        system = prompts.style_guide(self.settings, project)
        content: list[dict] = []
        if len(images) > 95:
            raise EngineError("Chapters over 95 pages exceed the per-request image limit; split the chapter.")
        side = 1100 if len(images) <= 40 else 800
        for i, img in enumerate(images):
            png, _, _ = page_for_claude(img, max_side=side)
            content.append({"type": "text", "text": f"Page {i + 1}"})
            content.append(_image_block(png))
        content.append({"type": "text", "text": prompts.context_block(project, chapter, summaries)})
        content.append({"type": "text", "text": "JAPANESE SCRIPT:\n" + prompts.script_json(chapter)})
        content.append({"type": "text", "text": prompts.TRANSLATE_INSTRUCTIONS})
        return self._call(system, content, ChapterTranslation, max_tokens=128000)

    def research(self, project: Project, sample_jp: str = "") -> tuple[str, list[str]]:
        """Web-search the series. Returns (background brief, source URLs)."""
        tools = [
            {"type": "web_search_20260209", "name": "web_search", "max_uses": 8},
            {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 6},
        ]
        messages: list[dict] = [{"role": "user", "content": prompts.research_instructions(project, sample_jp)}]
        sources: list[str] = []
        for _ in range(6):  # resume pause_turn a few times at most
            try:
                with self.client.beta.messages.stream(
                    model=self.settings.api_model,
                    max_tokens=32000,
                    messages=messages,
                    tools=tools,
                    thinking={"type": "adaptive"},
                    output_config={"effort": "medium"},
                    betas=[FALLBACK_BETA],
                    fallbacks="default",
                ) as stream:
                    msg = stream.get_final_message()
            except anthropic.APIStatusError as e:
                raise EngineError(f"Claude API error {e.status_code}: {e.message}") from e
            except anthropic.APIConnectionError as e:
                raise EngineError(f"Claude API: network error ({e})") from e
            for block in msg.content:
                if block.type == "web_search_tool_result" and isinstance(block.content, list):
                    sources += [r.url for r in block.content if getattr(r, "url", None)]
                elif block.type == "web_fetch_tool_result":
                    url = getattr(block.content, "url", None)
                    if url:
                        sources.append(url)
            if msg.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": msg.content})
                continue
            if msg.stop_reason == "refusal":
                raise EngineError("Claude declined the research request.")
            text = "\n".join(b.text for b in msg.content if b.type == "text").strip()
            if not text:
                raise EngineError("Research returned no text.")
            return text, list(dict.fromkeys(sources))[:20]
        raise EngineError("Research did not finish (too many pauses).")

    def refit(self, project: Project, items: list[dict]) -> RefitResult:
        system = prompts.style_guide(self.settings, project)
        content = [{"type": "text", "text": prompts.refit_instructions(items)}]
        return self._call(system, content, RefitResult, max_tokens=16000)


def check(settings: Settings) -> str:
    """Cheap credential check for the Settings page."""
    eng = ApiEngine(settings)
    try:
        m = eng.client.models.retrieve(settings.api_model)
        return f"OK - {m.display_name} reachable"
    except anthropic.AuthenticationError:
        return "Authentication failed (no valid API key / login found)"
    except anthropic.NotFoundError:
        return f"Model {settings.api_model!r} not found for this key"
    except anthropic.APIConnectionError as e:
        return f"Network error: {e}"
    except anthropic.APIStatusError as e:
        return f"API error {e.status_code}: {e.message}"
    except Exception as e:  # noqa: BLE001 - surface anything else to the UI
        return f"Error: {e}"

