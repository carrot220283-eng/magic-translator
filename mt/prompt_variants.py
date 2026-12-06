# -*- coding: utf-8 -*-
"""Alternative encodings of the translate-stage system prompt.

Motivation (measured, see analyze_routing.py): output tokens are ~97.5% of the
bill and the translate stage emits ~12.4k output tokens per page, most of it
reasoning. The fixed prefix is 759 tokens of natural-language rules that the
model appears to re-check while thinking. These variants encode the SAME hard
constraints more densely, to test whether a tighter spec reduces deliberation
without losing compliance.

Nothing here is used by the pipeline until an experiment says it is safe.
Every variant must preserve, verbatim in force:
  faithfulness / no condensing / keep-English classes / ordinary words translate
  / full-width punctuation + banned glyphs / [?] and …… preservation / spacing
  around embedded English / plain-text output / the L### line protocol.
"""

# --- B: dense structured spec -------------------------------------------------
# Same rules, table-like encoding, no prose padding.
COMPACT_RULES = """TASK EN magic-instruction -> zh-CN.
STYLE faithful instructional prose; no add/omit/summarize/comment; every segment fully translated; complete natural Chinese sentences, never condense clauses into phrases.
KEEP-EN verbatim: person names | book/journal/company names | effect names | field labels EFFECT: METHOD: WORKING: COMMENT: NOTES: | figure numbers Figure 7 / Fig. 1 / PHOTO ONE | every term in KEEP below (book-wide consistent, never invent Chinese names).
TRANSLATE normally: ordinary words (card->牌 deck->一副牌 hand->手 table->桌面 spectator->观众); country/city names -> standard Chinese.
PUNCT only ，。；：？！“” ellipsis …… dash —— ; NEVER ASCII double quote; BAN • ♠ ♣ ♥ ♦ ² ³ ¹ ﬁ ﬂ and any decorative symbol; fractions as 1/2.
PRESERVE [?] exactly in place; …… at segment start/end exactly as source (cross-page continuation).
SPACE one space before and after each embedded English term.
OUT plain text only; no commentary, no code fences."""

COMPACT_IO = """IO in "L001| text" -> out "L001| 译文"; EXACTLY one line per segment, same numbers, same order; never merge/split/add/drop."""

COMPACT_GLOSSARY = "KEEP: {keep}\nFIXED: {pairs}"


def _gloss(g, fmt):
    keep = ", ".join(g.get("keep_english", [])) or "(none)"
    pairs = "; ".join("%s→%s" % (p["source"], p["target"])
                      for p in g.get("translate_pairs", [])) or "(none)"
    return fmt.format(keep=keep, pairs=pairs)


def compact_system(g):
    return (COMPACT_RULES + "\n" + _gloss(g, COMPACT_GLOSSARY) +
            "\n" + COMPACT_IO)


# --- C: compact + explicit anti-deliberation instruction ----------------------
# Adds a directive to apply the spec directly instead of re-deriving it.
DIRECT_HINT = """
APPLY the spec above directly while translating. Do not restate, re-derive or
re-check the rules item by item; do not enumerate the glossary in your head.
Translate each segment once, then emit the lines."""


def compact_direct_system(g):
    return compact_system(g) + DIRECT_HINT


# --- D: current production rules + anti-deliberation hint ---------------------
# Isolates the effect of the hint alone, holding the rule encoding constant.
def production_direct_system(g):
    from mt import prompts
    return prompts.translate_chat_system(g) + DIRECT_HINT


VARIANTS = {
    "production": None,          # resolved to prompts.translate_chat_system
    "compact": compact_system,
    "compact_direct": compact_direct_system,
    "production_direct": production_direct_system,
}


def build(name, g):
    from mt import prompts
    if name == "production":
        return prompts.translate_chat_system(g)
    fn = VARIANTS[name]
    if fn is None:
        raise KeyError(name)
    return fn(g)