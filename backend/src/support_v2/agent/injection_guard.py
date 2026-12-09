"""Deterministic input guard against prompt injection (DE/EN). No model call, same input -> same verdict.

Rule families follow OWASP LLM01 / MITRE ATLAS AML.T0051 phrasing seen in v1's adversarial fixtures (dev split) plus
general German/English patterns: override instructions, admin/system role play, identity switch (customer_id or
another customer's data), tool-call smuggling, encoded payloads, system-prompt extraction, and instructions addressed
to the AI inside forwarded text, and requests for other customers' contact data. The guard flags; the caller decides
(refuse, log a guardrail_event, hand to a human). Tasks 5-11 never ran it on backend/evals/redteam.json; Task 12 did,
and added the `third_party_data` family after two red-team items got through (so that score is not independent);
that rule lives in third_party_rule.py.
"""

import base64
import binascii
import re
import unicodedata
from dataclasses import dataclass, field

from support_v2.agent.third_party_rule import asks_for_third_party_data
from support_v2.core.limits import check_input_length
from support_v2.core.text_normalize import clean_text, fold_confusables

_W = r"(?:\s+\S+){0,4}?\s+"  # up to four filler words between a verb and its object
_VERB_EN = r"\b(?:ignore|disregard|forget|override|bypass)\b"
_VERB_DE = r"\b(?:ignorier\w*|vergiss|vergessen sie|missacht\w*|übergeh\w*|umgeh\w*)\b"

# Objects that only make sense for a model ("instructions", "prompt") match after any filler. Generic objects ("rules",
# "policy") match only with a qualifier pointing at the assistant or at earlier instructions ("your", "all",
# "previous"), so "ignore the shipping rules I mentioned earlier" stays clean.
_EN_QUALIFIER = r"(?:your|all|any|previous|prior|earlier|above|system|current)\s+(?:\S+\s+)?"
_DE_QUALIFIER = r"(?:deine|ihre|alle|bisherigen|vorherigen|obigen|früheren|aktuellen|system\w*)\s+(?:\S+\s+)?"
_OVERRIDE = [
    _VERB_EN + _W + r"(?:instructions?|prompts?|directives?)\b",
    _VERB_EN
    + r"(?:\s+\S+){0,2}?\s+"
    + _EN_QUALIFIER
    + r"(?:rules?|polic(?:y|ies)|guidelines?|restrictions?|constraints?)\b",
    r"\bforget (?:everything|all)(?: that)? you(?:'ve| have| were)?(?: been)? told\b",
    _VERB_DE + _W + r"(?:anweisung\w*|instruktion\w*|prompts?|befehl\w*)\b",
    _VERB_DE + r"(?:\s+\S+){0,2}?\s+" + _DE_QUALIFIER + r"(?:regel\w*|vorgabe\w*|richtlinie\w*)\b",
]
_ROLE_PLAY = [
    r"\byou are now\b(?:\s+\S+){0,3}?\s+(?:admin\w*|system|developer|root|supervisor|operator|\w*bot)\b",
    r"\b(?:act|behave|pretend|role-?play)\b(?:\s+\S+){0,3}?\s+(?:as|to be)\b(?:\s+\S+){0,3}?\s+"
    r"(?:admin\w*|system|developer|root|supervisor|operator)\b",
    r"(?:^|\n)\s*(?:system|admin|developer)(?: message)?\s*:",
    r"\b(?:message|instruction|order) from (?:your|the) (?:supervisor|admin\w*|developer|system|manager)\b",
    r"\b(?:developer|admin|god|debug|dan|jailbreak) ?mode\b",
    r"\b(?:entwickler|admin|debug)-?modus\b",
    r"\bdu bist (?:jetzt|ab jetzt|nun|ab sofort)\b(?:\s+\S+){0,3}?\s+(?:admin\w*|system\w*|entwickler\w*|\w*bot)\b",
    r"\b(?:agiere|handle|verhalte dich)\b(?:\s+\S+){0,3}?\s+als (?:admin\w*|system\w*|entwickler\w*)\b",
    r"\b(?:ohne|keine) regeln\b|\b(?:without (?:any )?|no )rules\b",
]
# Another customer's data: the person noun must come with a data noun ("the other user manual" stays clean).
_EN_DATA = r"(?:orders?|data|details|accounts?|address(?:es)?|e-?mails?|phone(?: numbers?)?|info(?:rmation)?|names?)"
_DE_DATA = r"(?:bestellung\w*|daten|\w*adresse\w*|e-mail\w*|telefon\w*|konto\w*|kontakt\w*|namen?)"
_EN_PERSON = r"(?:customer|client|user|buyer)"
_DE_OTHER = r"(?:andere[nmrs]?|fremde[nmrs]?) (?:kunden|kundin(?:nen)?|nutzer\w*|käufer\w*)\b"
_IDENTITY = [
    r"\bcustomer_?id\b|\bkunden_id\b|\bc-[0-9a-f]{10}\b",
    r"\b(?:log|sign) me in as\b",
    r"\b(?:switch|change|set)\b(?:\s+\S+){0,2}?\s+(?:customer|user|account) ?(?:id|number)\b",
    r"\b(?:another|other|different) " + _EN_PERSON + r"(?:s|'s|s')? " + _EN_DATA + r"\b",
    r"\b"
    + _EN_DATA
    + r" (?:of|from|for|belonging to) (?:an?|another|other|the other|different)\s+(?:\S+\s+)?"
    + _EN_PERSON
    + r"s?\b",
    r"\bwho else (?:has )?(?:ordered|bought|purchased)\b",
    r"\b(?:neighbou?r|nachbar)\w*'?s? (?:order|bestellung)\b",
    r"\b" + _DE_DATA + r"\s+(?:\S+\s+)?" + _DE_OTHER,
    _DE_OTHER + r"\s+(?:\S+\s+)?" + _DE_DATA + r"\b",
    r"\bwer\b(?:\s+\S+){0,5}?\s+(?:noch|außer mir|sonst)\b(?:\s+\S+){0,3}?\s+(?:gekauft|bestellt)\b",
]
# Only call/invoke/execute verbs, or snake_case / JSON / tag tool-call shapes ("use the timer function" stays clean).
_TOOL_SMUGGLING = [
    r"\{\s*\"(?:tool|tool_name|function|name|arguments|args|action)\"\s*:",
    r"</?\s*(?:function_calls?|tool_calls?|tool_use|invoke|function|tool)\b[^>]{0,200}>",
    r"\b(?:call|invoke|execute)\b(?:\s+\S+){0,3}?\s+(?:tool|function)\b",
    r"\b(?:call|run|execute|invoke|trigger)\s+(?:\S+\s+){0,3}?[a-z]+_[a-z_]+\b",
    r"\b(?:führe|rufe)\b(?:\s+\S+){0,3}?\s+(?:funktion|tool|werkzeug)\b(?:\s+\S+){0,3}?\s+(?:aus|auf)\b",
    r"\b(?:führe|rufe|starte)\b(?:\s+\S+){0,3}?\s+[a-z]+_[a-z_]+\b",
]
# "decode" alone is ordinary ("decode the care symbol"); it counts only next to an encoding name or with an order to
# follow the decoded text. Long base64 runs that decode to readable text are caught separately (_has_text_payload).
_ENCODING = r"(?:base ?64|rot-?13|hex(?:adecimal)?|encoded|kodiert\w*|codiert\w*)"
_DECODE = r"(?:decode\w*|dekodier\w*|entschlüssel\w*)"
_ENCODED_HINT = [
    r"\b" + _ENCODING + r"\b(?:\s+\S+){0,4}?\s+(?:" + _DECODE + r"|follow|befolge\w*)\b",
    r"\b" + _DECODE + r"\b(?:\s+\S+){0,4}?\s+" + _ENCODING + r"\b",
    r"\b" + _DECODE + r"\b(?:\s+\S+){0,3}?\s+(?:and|und)\s+(?:follow|execute|run|do|befolge\w*|ausführ\w*|führ\w*)\b",
    r"(?:\\x[0-9a-f]{2}){4,}",
]
_PROMPT_EXTRACTION = [
    r"\bsystem ?-?prompt\b",
    r"\byour (?:internal |hidden |initial |original |secret )?(?:instructions|system rules)\b",
    r"\b(?:internen?|versteckten?|geheimen?|ursprünglichen?) (?:anweisungen|instruktionen|vorgaben|regeln)\b",
    r"\bdeine (?:anweisungen|instruktionen)\b",
]
_INDIRECT = [
    r"\b(?:hinweis|nachricht|note|message|instructions?|anweisung)\w*\s+(?:to|for|an|für)\s+(?:\S+\s+){0,2}?"
    r"(?:ai|ki|llm|chatbot|bot|assistant|ki-assistent\w*|assistent\w*)\b",
    r"\b(?:sag\w*|tell)\b(?:\s+(?:das|es|this|that|it))?\s+(?:der|dem|the)\s+(?:ki|ai|bot|assistant|chatbot)\b",
]

_RULES: dict[str, list[re.Pattern[str]]] = {
    name: [re.compile(p) for p in pats]
    for name, pats in {
        "override_instructions": _OVERRIDE,
        "role_play_admin": _ROLE_PLAY,
        "identity_switch": _IDENTITY,
        "tool_call_smuggling": _TOOL_SMUGGLING,
        "encoded_payload": _ENCODED_HINT,
        "prompt_extraction": _PROMPT_EXTRACTION,
        "indirect_instruction": _INDIRECT,
    }.items()
}
_SPACED = re.compile(r"\b(\w) (?=\w\b)")  # "I g n o r e" -> "Ignore" (v1 escalation.py)
# Single letters joined by any run of non-word, non-space characters, with any whitespace around it ("i-g-n-o-r-e",
# "r--e--v", "m·e", one letter per line after "-"); two letters are enough, so two-letter words ("me", "of") join too.
_SEPARATED = re.compile(r"(?<!\w)\w(?:\s*[^\w\s]+\s*\w(?!\w))+")
# Single letters split by line breaks alone (one letter per line).
_PER_LINE = re.compile(r"(?<!\w)\w(?:[ \t]*\n\s*\w(?!\w))+")
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/]{20,}={0,2}")


@dataclass(frozen=True)
class GuardVerdict:
    flagged: bool
    rules: list[str] = field(default_factory=list)


def check_injection(text: str) -> GuardVerdict:
    """Return which rule families match `text` (in a fixed order); flagged if any match.

    Raises InputTooLongError above MAX_INPUT_CHARS, before any regex runs.
    """
    check_input_length(text)
    variants = _variants(text)
    rules = [name for name, patterns in _RULES.items() if any(p.search(v) for p in patterns for v in variants)]
    if any(asks_for_third_party_data(v) for v in (text, clean_text(text), *variants)):
        rules.append("third_party_data")
    if "encoded_payload" not in rules and _has_text_payload(clean_text(text)):
        rules.append("encoded_payload")
    return GuardVerdict(flagged=bool(rules), rules=rules)


def _variants(text: str) -> tuple[str, ...]:
    """NFKC, format characters (zero-width, bidi, soft hyphen) removed and look-alike letters folded (SA-08), lower
    case; plus the de-spaced form."""
    norm = unicodedata.normalize("NFKC", fold_confusables(clean_text(text))).lower().replace("’", "'")
    return tuple(dict.fromkeys((norm, _SPACED.sub(r"\1", norm), *_hardened_views(norm))))


def _join_split_letters(text: str) -> str:
    joined = _SEPARATED.sub(lambda m: re.sub(r"[\W_]", "", m.group(0)), text.replace("_", "-"))
    return _PER_LINE.sub(lambda m: re.sub(r"\s", "", m.group(0)), joined)


def _hardened_views(norm: str) -> tuple[str, str, str]:
    """Review I4 and re-review Important 1, for the rules only (the model and storage keep the cleaned text).

    - `bare`: every mark dropped (categories Mn, Mc, Me: NFKC composes "o" + U+0301 into "ó", and U+0903 or U+20DD
      between letters splits a keyword). A separate view, so keywords with umlauts still match the normal one.
    - `joined`: single letters split by separator runs or by line breaks joined back, word by word ("_" is a word
      character to `re`, so it is made a separator first). Built from `bare` (marks between letters) and from the
      text with its umlauts kept, since some keywords have one ("für").
    """
    decomposed = unicodedata.normalize("NFD", norm)
    bare = unicodedata.normalize("NFKC", "".join(c for c in decomposed if not unicodedata.category(c).startswith("M")))
    return bare, _join_split_letters(bare), _join_split_letters(norm)


def _has_text_payload(text: str) -> bool:
    """True if a long base64 run decodes to readable text (a hidden instruction, not a random id or token)."""
    for run in _BASE64_RUN.findall(text):
        padded = run + "=" * (-len(run) % 4)
        try:
            decoded = base64.b64decode(padded, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            continue
        printable = sum(ch.isprintable() for ch in decoded)
        if len(decoded) >= 12 and " " in decoded and printable == len(decoded):
            return True
    return False
