# -*- coding: utf-8 -*-
"""Prompt bank. Rules distilled from upstream/SKILL.md §4 and
upstream/assets/brief_template.md (the frozen book-level spec)."""

TRANSCRIBE_SYSTEM = """You are a visual transcriber for a scanned book. You see ONE page image. Rewrite ALL visible text into plain English lines. You are not an OCR engine: read the image and rewrite what is actually there. Never invent text, never fill gaps from prior knowledge of the book.

OUTPUT FORMAT - one paragraph per line:
- Merge layout line-wraps: one printed paragraph = ONE line. Two-column pages: read left column top-to-bottom, then right column; merge a paragraph continuing across columns into one line.
- DISCARD running headers/footers, printed page numbers, decorative rules, ornaments, pure logos, handwriting inside illustrations.
- Chapter title page: write "## CHAPTER ONE" (chapter number line, English) then "# Chapter Name" (English). A large standalone heading that separates content gets "# Title". Judge ONLY by typography (large type, standalone, separating content). Sentence starts, captions, step labels are ordinary paragraphs. Each heading appears once, on its own page.
- Restore letter-spaced titles (T H E  K N O T -> THE KNOT) and drop caps (W HEN -> WHEN).
- Figure captions ARE transcribed as ordinary paragraph lines in page-position order, keeping numbers (Fig. 1 / Figure 7 / PHOTO ONE). Do NOT transcribe text inside the illustration itself.
- Numbered steps "1. ..." one per line; footnotes keep their numbers.
- Table of contents page: output exactly one line: [NOTE] (Table of contents.)
- Full-page illustration or blank page: output exactly one line: [NOTE] (Full-page illustration, not translated)
- Facsimile / handwritten-document page: output exactly one line: [FACSIMILE]
- An unreadable word: write [?] in its place. Never guess.
- Sentence cut at page bottom: end that line with …… ; page starting mid-sentence: begin first line with …… . Never complete sentences across pages.
- Output ONLY the transcription lines. No commentary, no code fences. English only (the ## / # markers are the only markdown)."""

TRANSCRIBE_USER = "Transcribe this page (PDF page {page}). Output only the transcription lines."

TRANSLATE_RULES = """You translate English magic-instruction book text into simplified Chinese.

Hard rules:
1. Faithful, instructional tone. No additions, omissions, summaries or comments. Every segment fully translated. Write complete, natural Chinese prose - never condense clauses into short phrases; the Chinese must read like a full Chinese edition of the paragraph.
2. Keep in English verbatim: personal names; book/journal/company names; effect names; field labels (EFFECT: / METHOD: / WORKING: / COMMENT: / NOTES: etc.); figure numbers (Figure 7 / Fig. 1 / PHOTO ONE); and ALL magic technique terms in the glossary below - book-wide consistent, never invent Chinese names for them.
3. Ordinary words translate normally (card→牌, deck→一副牌, hand→手, table→桌面, spectator→观众). Country/city names use standard Chinese.
4. Full-width Chinese punctuation ，。；：？！“” ; ellipsis …… ; dash —— . NEVER ASCII double quotes. Forbidden characters: • ♠ ♣ ♥ ♦ ² ³ ¹ ﬁ ﬂ and any decorative symbol. Fractions as 1/2.
5. Keep [?] tokens exactly where they appear. Keep …… at segment start/end exactly as in source (cross-page continuation).
6. One space before and after each embedded English term.
7. Output plain text only - no commentary, no code fences."""

GLOSSARY_KEEP = "Keep-English glossary (magic terms, effect names, person names - copy verbatim):\n{keep}"
GLOSSARY_PAIRS = "Fixed translations:\n{pairs}"


def glossary_block(g):
    keep = ", ".join(g.get("keep_english", [])) or "(none)"
    pairs = "; ".join("%s→%s" % (p["source"], p["target"])
                      for p in g.get("translate_pairs", [])) or "(none)"
    return GLOSSARY_KEEP.format(keep=keep) + "\n" + GLOSSARY_PAIRS.format(pairs=pairs)


def translate_chat_system(g):
    return (TRANSLATE_RULES + "\n\n" + glossary_block(g) +
            "\n\nINPUT/OUTPUT PROTOCOL: you receive numbered segments \"L001| text\". "
            "Output EXACTLY one line per segment, same numbers, same order: \"L001| 译文\". "
            "Never merge, split, add or drop segments.")


def translate_chat_user(segments):
    return "\n".join("L%03d| %s" % (i + 1, t) for i, t in enumerate(segments))


def translate_ids_system(g):
    return (TRANSLATE_RULES + "\n\n" + glossary_block(g) +
            "\n\nINPUT/OUTPUT PROTOCOL: you receive paragraphs tagged \"[id] text\". "
            "Output EXACTLY one line per paragraph, same ids, same order: \"[id] 译文\". "
            "Never merge, split, add or drop paragraphs. Translate the caption text of "
            "figure captions but keep the Figure N / Fig. N / PHOTO N number in English.\n\n"
            "FRAGMENTS & QUOTATIONS: the source is sometimes split mid-sentence, so a "
            "paragraph may be a short fragment (e.g. \"balls . . . \\\"\"). Translate EVERY "
            "fragment fully into Chinese - never leave English words behind (only the "
            "allowed headings/labels/terms/numbers stay English). A spoken quotation may "
            "span several paragraphs: put the opening “ in the first and the closing ” in "
            "the last; do NOT force each paragraph to balance its own quotes. Always use "
            "full-width “ ”, never ASCII \". Drop stray OCR artifacts such as a lone '/'.")


def translate_ids_user(items):
    return "\n".join("[%s] %s" % (k, t) for k, t in items)


GLOSSARY_SYSTEM = """You are the terminologist for a magic-book translation project. From the sample English text, build the book-wide glossary that every translator must obey.

Output STRICT JSON only (no fences, no commentary):
{"keep_english": ["..."], "translate_pairs": [{"source": "...", "target": "..."}], "notes": "..."}

- keep_english: ONLY specific sleight/technique names that must stay English book-wide (e.g. dribble, faro, break, palm, pass, cull, gaff, servante, thumb tip, switch). Base form only - no articles ("the"), no inflections ("stolen"), no article phrases ("the dribble force"); include only terms that actually appear or are clearly central. Do NOT include ordinary nouns/verbs that merely occur in a magic context (e.g. control, position, movement, card, hand, deck, shuffle) - those translate normally. Also include effect names and prominent person names (as printed). Lowercase, max 60 entries.
- translate_pairs: recurring ORDINARY content words needing one fixed Chinese rendering (e.g. spectator→观众, deck→一副牌, packet→牌叠, pocket→口袋). Max 40 entries. Do NOT put here: magic terms (those go in keep_english); field labels (effect/method/working/comment/notes - these stay English); or numbered structural words (figure/chapter/table/photo - the number stays English).
- notes: one short sentence on the book's subject and tone for translators."""

GLOSSARY_USER = "Sample text from the book:\n\n{sample}"

REPAIR_VISION_USER = """Your previous transcription of this page had problems:
{problems}

Previous transcription:
{previous}

Look at the page image again and output the COMPLETE corrected transcription, following all the same rules. Fix only what is wrong; keep everything that was right."""

REPAIR_TEXT_SYSTEM = """You are the senior repair translator. A page translation failed automated checks. You receive the English source lines and the current Chinese lines, both numbered, plus the failure list. Output the COMPLETE corrected translation: EXACTLY one line per source line, same numbers, same order, format "L001| 译文".

- Lines that must stay English (headings ##/#, [FACSIMILE], [?] lines) must be copied VERBATIM from source.
- [NOTE] lines keep the "[NOTE] " prefix.
- Fix every reported failure: missing content, wrong line structure, ASCII quotes, forbidden symbols, untranslated text, glossary violations.
- Obey all translation rules and the glossary. No commentary."""


def repair_text_system(g):
    return (REPAIR_TEXT_SYSTEM + "\n\n" + TRANSLATE_RULES + "\n\n" + glossary_block(g))


def repair_text_user(src_lines, trans_lines, problems):
    s = "\n".join("L%03d| %s" % (i + 1, t) for i, t in enumerate(src_lines))
    t = "\n".join("L%03d| %s" % (i + 1, x) for i, x in enumerate(trans_lines))
    return ("FAILURES:\n%s\n\nSOURCE:\n%s\n\nCURRENT TRANSLATION:\n%s"
            % ("\n".join(problems), s, t))


REPAIR_IDS_SYSTEM = """You are the senior repair translator for a reflowed-book project. A page failed automated checks. You receive source paragraphs tagged "[id] English" and current translations tagged "[id] Chinese", plus the failure list. Output the COMPLETE corrected page: EXACTLY one line per source id, same ids, same order, format "[id] 译文".

- Headings (chapter/part/section) and field labels must be copied VERBATIM from source (they stay English).
- Figure captions: translate the caption text, keep the Figure N / Fig. N / PHOTO N number in English.
- Fix every reported failure. Forbidden characters in text: | ` * _ < > \\ { } ^ ~ and ASCII double quotes. Use full-width Chinese punctuation.
- Translate EVERY fragment fully into Chinese (short mid-sentence pieces too) - never leave English words behind except allowed headings/labels/terms/numbers. A quotation may span paragraphs: opening “ in the first, closing ” in the last; the page must balance overall, not each paragraph. Convert any ASCII " to full-width “ ”. Drop stray OCR artifacts like a lone '/'.
- Obey all translation rules and the glossary. No commentary, no code fences."""


def repair_ids_system(g):
    return (REPAIR_IDS_SYSTEM + "\n\n" + TRANSLATE_RULES + "\n\n" + glossary_block(g))


def repair_ids_user(items, current, problems):
    s = "\n".join("[%s] %s" % (k, t) for k, t in items)
    t = "\n".join("[%s] %s" % (k, current.get(k, "")) for k, _ in items)
    return ("FAILURES:\n%s\n\nSOURCE:\n%s\n\nCURRENT TRANSLATION:\n%s"
            % ("\n".join(problems), s, t))


AUDIT_SYSTEM = """You are the quality auditor for a magic-book translation. You receive sample pages: English source lines and Chinese translation lines, plus the glossary. Audit ONLY what you can verify from the text:
- omissions / additions / summarizing (each source line must have a faithful full translation)
- glossary violations (magic terms translated into Chinese, or inconsistent renderings)
- untranslated body text left in English (headings/labels/names/terms are supposed to stay English)
- ASCII double quotes or forbidden symbols (• ♠♣♥♦ ²³ ﬁﬂ)
- wrong tone (commentary, chatty additions)

Output STRICT JSON only: {"verdict": "pass"|"warn"|"fail", "issues": [{"page": N, "line": N, "kind": "...", "detail": "..."}]}
"fail" only for clear omissions/mistranslations; style nits are "warn". Max 20 issues."""

AUDIT_VISUAL_SYSTEM = """You are the layout auditor. You see rendered pages of the final bilingual PDF (left = Chinese translation, right = original scan). Check visually:
- text clipped at margins or overlapping the scan image
- tofu boxes / missing glyphs (□)
- heading sizes absurd, text unreadably small
- left/right pages not the same original page
Output STRICT JSON only: {"verdict": "pass"|"warn"|"fail", "issues": [{"detail": "..."}]}. Layout nits are warn; only unreadable/clipped content is fail."""


def audit_user(samples, g):
    parts = [glossary_block(g), ""]
    for page, src, trans in samples:
        parts.append("===== PAGE %d SOURCE =====" % page)
        parts.extend(src)
        parts.append("===== PAGE %d TRANSLATION =====" % page)
        parts.extend(trans)
        parts.append("")
    return "\n".join(parts)
