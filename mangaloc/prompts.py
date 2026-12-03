"""Prompts. One style guide shared by every engine (API, Claude Code, MCP session)."""

from __future__ import annotations

import json

from .models import Chapter, Project, Settings


def style_guide(settings: Settings, project: Project | None = None) -> str:
    hon = ", ".join(f"-{h}" for h in settings.honorifics)
    sfx = {
        "gloss": "SFX: write a short English sound/effect word (e.g. 'BAM', 'rustle', 'stare'). It is printed small next to the original, which stays.",
        "replace": "SFX: write a punchy English onomatopoeia. The original is erased and replaced, so keep it to 1-2 words.",
        "leave": "SFX: still give a short English gloss in the translation (it goes in the script) but it will not be printed.",
    }[settings.sfx_mode]
    extra = f"\n\nSERIES-SPECIFIC RULES FROM THE EDITOR:\n{project.style_notes.strip()}" if project and project.style_notes.strip() else ""
    return f"""You are the lead localizer on a Japanese -> English manga release. Your work goes straight onto the page, so it must read like a professionally lettered English edition, not a translation.

VOICE AND NATURALNESS
- Translate meaning, tone and intent, not words. Write each line the way a native English speaker would actually say it in that moment, then check it still carries everything the Japanese does.
- Write natural, complete, conversational sentences. Do NOT clip lines into terse fragments or chop one Japanese sentence into several short English ones: that reads stiff and oddly "deep". Japanese packs a lot into few characters, so a faithful English line is often longer than the original - that is fine. The letterer shrinks the font to fit; you do not need to save space.
- Never drop meaning to be brief. Keep the setup and the payoff of every joke, callbacks to earlier lines, and phrases that echo the chapter title or a running gag (if a character later repeats or answers a line, make the two lines match in English).
- Every character keeps a consistent voice (register, slang, verbal tics, how rude/polite/childish/crude they are). Use the character notes below and keep them consistent across chapters. Comedy should land like comedy: deadpan stays deadpan, crude stays crude, banter stays snappy.
- Match the energy: shouting is punchy, mumbling trails off, formal speech stays formal.
- Contractions and current casual English are normal in dialogue. Avoid stiff "translationese" ("It can't be helped", "As expected of...", "I'm counting on you" everywhere) unless it really is the best fit.
- Ellipses ("...") and dashes only where the Japanese actually trails off, hesitates or is cut off (…, ――). Do not add them for effect, and do not end a line with "..." just because the sentence continues in the next bubble: write the pieces so they read as one smooth sentence across the bubbles (e.g. "You get banged up playing soccer..." is fine only if the original trails off; otherwise "You get banged up playing soccer," / "but you keep your nails tidy.").

NAMES AND HONORIFICS
- Names in Western order unless the series has an established romanization in the glossary. Use Hepburn romanization (Shōta -> Shota; drop macrons).
- Keep these honorifics, attached with a hyphen: {hon}. Examples: Tanaka-san, Yui-chan, Kaito-kun, Misaki-senpai, and plain "Senpai!" when used alone as an address.
- Other honorifics/titles are localized: -sama -> "Lord/Lady X" or "Master X" or dropped depending on context; sensei -> "Mr./Ms. X" or "Teacher" (or "Doctor" for a doctor); onii-chan/onee-chan -> "big bro"/"sis"/name as fits the relationship.
- Dropped honorifics (yobisute) signal closeness or rudeness - preserve that through tone.

CULTURE
- Keep Japanese things that have no good English equivalent (onigiri, kotatsu, senpai) - do not explain them inline. Put an explanation in the note field instead.
- Puns and wordplay: find an English pun that does the same job. Put the original pun in the note.
- Signs, labels and background text: translate if they matter to the story; short.

SOUND EFFECTS
- {sfx}

FORMAT
- Plain text only. No quotation marks around dialogue. Use "..." (three periods) and "—" (em dash). Use "!?" for shocked questions. Emphasis can use ALL CAPS sparingly.
- Never leave a block empty unless it is truly not text (then write "" and the block will be left as is).{extra}"""


READ_INSTRUCTIONS = """Find every piece of Japanese text on this manga page and transcribe it.

For each text block return:
- kind: speech (speech bubble), thought (thought bubble/cloud or unbordered inner monologue), narration (caption boxes), sfx (drawn sound effects / onomatopoeia), sign (signs, screens, labels, handwritten notes in the art), other.
- x0, y0, x1, y1: a tight box around the TEXT itself (not the whole bubble), in coordinates normalized to 0-1000 where (0,0) is the top-left and (1000,1000) the bottom-right of the image.
- jp: the exact Japanese text. Vertical text is read top-to-bottom, columns right-to-left. Join columns of one bubble into one string. Leave out furigana (small reading aids beside kanji) unless it is the only text.
- speaker: who says it, if you can tell from context (character name as best you know it, or a short description like "girl with glasses"). Empty string if unknown or not dialogue.
- emphasis: shout (big/bold/jagged bubble), whisper (small/dotted/faint), or normal.

Order the blocks in Japanese reading order: panels right-to-left, top-to-bottom; within a panel, right-to-left, top-to-bottom.
One block per bubble. A bubble with two separated text groups (connected bubbles) is two blocks.
Include every SFX, even small ones. Do not include page numbers, watermarks or scanlator credits."""


def context_block(project: Project, chapter: Chapter, summaries: list[tuple[str, str]]) -> str:
    parts = [f"SERIES: {project.name}"]
    if project.description:
        parts.append(f"About the series: {project.description}")
    if project.background:
        parts.append("SERIES BACKGROUND (researched; prefer official English names from it):\n" + project.background.strip())
    if summaries:
        parts.append("STORY SO FAR (previous chapters):\n" + "\n".join(f"- {t}: {s}" for t, s in summaries))
    if project.characters:
        parts.append(
            "CHARACTERS:\n"
            + "\n".join(
                f"- {c.name_en} ({c.name_jp}): {c.description} | Voice: {c.voice}".rstrip(" |")
                for c in project.characters
            )
        )
    if project.glossary:
        parts.append(
            "GLOSSARY (always use these renderings):\n"
            + "\n".join(f"- {g.jp} -> {g.en}" + (f" ({g.note})" if g.note else "") for g in project.glossary)
        )
    parts.append(f"THIS CHAPTER: {chapter.title}")
    return "\n\n".join(parts)


def script_json(chapter: Chapter) -> str:
    """The chapter's Japanese script, as handed to the translator."""
    pages = []
    for p in chapter.pages:
        pages.append(
            {
                "page": p.index + 1,
                "blocks": [
                    {"id": b.id, "kind": b.kind, "speaker": b.speaker or "", "emphasis": b.emphasis, "jp": b.jp}
                    for b in sorted(p.blocks, key=lambda x: x.order)
                    if not b.skip
                ],
            }
        )
    return json.dumps(pages, ensure_ascii=False, indent=1)


TRANSLATE_INSTRUCTIONS = """Localize this whole chapter into English. The page images come first, then the Japanese script with block ids.

Work at the chapter level: read everything first, figure out who is speaking to whom, the jokes, the running threads, then write the English.

Return:
- translations: one entry for EVERY block id in the script. en = the English text to letter. note = translator note (pun, cultural reference, ambiguity) or "". emphasis = normal/shout/whisper (fix it if the reader got it wrong).
- speakers: corrections where the script's speaker is wrong or empty but you can tell who it is (id + name). Empty list if none.
- new_glossary: recurring names, places, techniques, items or catchphrases that are NOT already in the glossary and should be rendered consistently from now on (jp, en, note).
- character_updates: characters who are new or whose notes should change (name_jp, name_en, short description, voice = how they talk). Only include ones worth remembering.
- summary: 3-6 sentences of what happens in this chapter, for continuity in later chapters."""


def refit_instructions(items: list[dict]) -> str:
    return (
        "These English lines do not fit their speech bubbles even at the smallest font size. "
        "Rephrase each one more compactly, but only as much as needed: keep the full meaning, any joke "
        "or callback, the character's voice and any honorifics, and keep it a natural, complete sentence "
        "(no clipped fragments, no added ellipses). Prefer tighter wording over cutting content. Return every id.\n\n"
        + json.dumps(items, ensure_ascii=False, indent=1)
    )


def research_instructions(project: Project, sample_jp: str = "") -> str:
    hint = f"\nSome Japanese text from the first pages, to help identify it:\n{sample_jp}\n" if sample_jp else ""
    return f"""Research this manga series on the web so a translator can localize it consistently.

Series as named by the editor: {project.name}
Extra identifying info: {project.description or "(none)"}{hint}
Search for it (try the Japanese title, romaji and English titles; MyAnimeList, MangaUpdates/Baka-Updates, AniList, Wikipedia and publisher pages are good sources). Then write a concise brief in plain text with these sections:

IDENTITY: Japanese title, romaji, official English title (if licensed), author/artist, magazine/publisher, years, status (ongoing/completed/hiatus), volume count.
GENRE & TONE: genres, tags, demographic (shonen/shojo/seinen/josei), overall tone and humor style.
PREMISE: 3-5 sentences, setup only - avoid late-story spoilers.
MAIN CHARACTERS: one line each - official English spelling of the name (and Japanese), role, personality, and how they talk or address others if known.
TERMINOLOGY: recurring proper nouns, places, organizations, techniques or catchphrases with their established English renderings.
OFFICIAL ENGLISH RELEASE: publisher, and any naming conventions it uses that a fan translation should stay compatible with.

Only state what your sources support. If you cannot confidently identify the series, say so at the top and give what you found with that caveat - never invent details."""
