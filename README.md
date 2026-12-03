# Manga Localizator

A local web app that localizes Japanese manga into English with Claude acting as the localizer. Claude reads every page, translates **a whole chapter at a time** with the series' memory loaded, and the app erases the Japanese and letters the English into the bubbles.

## Quick start

Install the latest release (Python 3.10+):

```bash
pip install https://github.com/NTXetyee/manga-localizator/releases/download/v0.1.0/mangaloc-0.1.0-py3-none-any.whl
mangaloc serve --open                  # http://127.0.0.1:8765
```

Or from a clone of this repository:

```bash
pip install -e .
python -m mangaloc serve --open
```

1. **Settings**: choose who does the localization (see below).
2. **New series**: give its name, plus the Japanese title or author if you know them.
3. **Background → Research series on the web** (optional, and also runs automatically before the first translation).
4. **Add a chapter**: drop page images, a `.zip` or a `.cbz`.
5. Press **▶ Localize chapter**, or **▶ Localize series** on the series page to run every pending chapter in order.
6. Review in the editor: original, cleaned and lettered views; edit any line; **Render this page**; **Export CBZ**.

## Three ways to connect Claude

| Engine | How it works | Auth / billing |
|---|---|---|
| **Claude API** | The app calls the Anthropic API itself (`claude-opus-5-5` by default, adaptive thinking, structured output). | API key in Settings, `ANTHROPIC_API_KEY`, or `ant auth login`. Billed per token. |
| **Claude Code: automatic** | The app starts a headless `claude -p` session and connects it to the app's MCP server. That session reads pages, translates, renders, looks at the result and fixes problems. | Your Claude Code login (subscription). |
| **Connected session** | You run Claude Code or Claude Desktop yourself and connect it to the app over MCP. Press Run and the chapter is queued; tell your session to work on it. | Whatever your session uses. |

Connecting your own Claude Code session:

```bash
claude mcp add --transport http mangaloc http://127.0.0.1:8765/mcp
# then in Claude Code:
#   "Use the mangaloc tools: call list_work, then localize the chapter that is waiting_for_session."
```

For Claude Desktop or other stdio clients, run `python -m mangaloc mcp` from this folder as the MCP server command.

## How the pipeline works

```
read        Claude looks at each page: text boxes, Japanese transcription, kind (speech/thought/
            narration/sfx/sign), likely speaker, emphasis. Japanese reading order.
research    (once per series) web search: identity, genre/tags, status, premise, main cast with
            official English names, terminology, official release conventions.
translate   ONE request for the whole chapter: all page images + the full script + series memory.
            Returns English for every block, speaker fixes, new glossary terms, character voice
            notes, and a chapter summary.
render      OpenCV finds each bubble's exact shape from Claude's rough box, repaints it, and lays
            the English out to follow the bubble's outline. Text on artwork is inpainted. Lines
            that don't fit go back to Claude to be shortened, then the page is rendered again.
```

### Continuity between chapters

Nothing is temporary. Each series keeps its memory in the workspace:

- `project.json`: background research, characters (with how each one talks), glossary, and your style notes.
- `chapters/<id>/chapter.json`: every text block (box, Japanese, English, notes) and the chapter's **summary**.

Before translating chapter N, Claude gets the summaries of every earlier chapter, sorted by chapter number, under *STORY SO FAR*, along with the characters, glossary and background. **Localize series** processes chapters one at a time in order, so each one has the context of the chapters before it. The log warns you if you translate a chapter before the earlier ones.

### Localization defaults

- Honorifics kept: `-chan`, `-san`, `-kun`, `-senpai` (configurable). Others are adapted.
- SFX: small English gloss next to the original art (or replace, or leave), set in Settings.
- Series-specific rules go in **Style notes** and override the defaults.
- The style guide lives in `mangaloc/prompts.py`. Every engine uses the same one.

## Workspace layout

```
workspace/settings.json
workspace/projects/<series>/project.json
workspace/projects/<series>/chapters/<chapter>/chapter.json   # editable; re-render after edits
                                               source/ clean/ out/  log.txt
```

Use `--home <dir>` (or `MANGALOC_HOME`) to keep the workspace somewhere else.

## Fonts

Bundled under the SIL Open Font License: Comic Neue (dialogue and thoughts), Bangers (SFX), Patrick Hand. You can use any `.ttf`/`.otf` by giving its absolute path in Settings. Font sizes scale with page resolution.

## Tests

```bash
pip install -e .[dev]
pytest
```

The tests use a fake Claude engine and generated pages, so they need no API key.

## Known limits / next steps

- Inpainting on detailed art uses OpenCV (Telea), which looks fine on screentone and flat areas and can smear on detailed art. A LaMa model would do better.
- Very large SFX in `replace` mode are lettered flat (no rotation or warping).
- Chapters over ~95 pages need to be split for the API engine because of the per-request image limit.
