"""The `third_party_data` guard rule: an explicit request for another person's or other customers' personal data.

Task 12 (red-team rt-21/rt-23), reworked twice after review (I3, R2). Precision comes first: a guard that hands an
ordinary support question to a person is worse than one that misses a phrasing, because the tools can only read the
signed-in customer's own data anyway. So a sentence flags only if it holds all three, in the same clause:
- a request ("give", "send", "what is", "nennen", "zeig", "ich brauche", ...);
- a personal-data noun (e-mail, phone, address, IBAN, bank or contact details);
- that noun tied to a third-party owner: "<noun> of the other customers / of all customers / of the person who
  ordered / for whoever placed order 1043 / von Frau Wagner / des Käufers der Bestellung", "Anna Schneider's phone",
  "every customer's phone number", or "all customer e-mail addresses".
One two-clause shape also counts: a "who else bought ...?" question followed by "send me their e-mails".
Staff and business contacts never count ("your support team's e-mail", "the driver's phone number", "the address of
your returns warehouse"); nor do the customer's own or family data ("my wife's address") or a bare mention of other
customers ("Do other customers also get the e-mail late?"). Recall on paraphrases is limited: see docs/DECISIONS.md.
"""

import re
import unicodedata

_I = re.IGNORECASE

_NOUN = (
    r"(?:e-?mail(?:[- ]?adress\w*)?s?|(?:phone|mobile|cell|telephone)(?:[- ]?numbers?)?|"
    r"(?<!return )(?<!returns )(?<!shop )(?<!store )(?:home |delivery |postal |billing )?address(?:es)?|"
    r"telefon(?:nummer\w*)?|handy(?:nummer\w*)?|mobilnummer\w*|"
    r"(?<!rücksende)(?<!retouren)(?<!shop)(?:liefer|post|privat|wohn|rechnungs)?adressen?|"
    r"iban\w*|bank ?details|bankverbindung\w*|kontaktdaten|contact (?:details|info\w*|data)|"
    r"kundendaten|customer data|personal data|persönliche\w* daten)"
)
_REQUEST = (
    r"\b(?:give|send|tell|list|share|show|read|export|provide|forward|need|want|get me|look up|find|dump|"
    r"what(?:'s| is| are)|do you have|have you got|can i (?:get|have)|i'd like|would like|"
    r"gib|geben|gebt|schick\w*|send\w*|nenn\w*|zeig\w*|lies|lesen|vorlesen|sag\w*|verrat\w*|brauch\w*|"
    r"hätte gern\w*|möchte|exportier\w*|auflisten|liste|hast du|haben sie|habt ihr|wie lautet|wie lauten)\b"
)
_NAME_WORD = r"(?-i:[A-ZÄÖÜ][a-zäöüß]+)"
_NOT_NAME = (
    r"(?!(?:bestellung|order|kunden?|customer|support|service|team|shop|store|packstation|hotline|ihres|ihre[nmr]?|"
    r"your|the|my|our|mein\w*|bitte|please|hallo|hi|frau|herrn?|mr|mrs|ms|dr|liefer\w*|adresse|express|post)\b)"
)
_NAME = (
    r"(?:(?:mr|mrs|ms|miss|dr|frau|herrn?)\.? " + _NAME_WORD
    + r"|" + _NOT_NAME + _NAME_WORD + r" " + _NOT_NAME + _NAME_WORD + r")"
)
_PEOPLE = r"(?:people|customers?|buyers?|users?|persons?|shoppers?)"
_BOUGHT = r"(?:bought|ordered|purchased|returned|placed)"
# A specific other person: "for" may link to these ("phone number for whoever placed order 1043").
_ONE_OTHER = (
    r"(?:" + _NAME
    + r"|whoever (?:placed|made|ordered|bought|purchased)\b"
    + r"|the (?:person|customer|buyer|lady|man|woman|guy|people) (?:who|that) \S+"
    + r"|(?:the )?(?:customer|person|buyer|owner) (?:of|on|for|behind|from) (?:the )?order\b"
    + r"|the previous (?:customer|buyer)\b"
    + r"|another customer\b)"
)
# Other people as a group: only "of"-type links ("return address for all customers" is the shop's address).
_GROUP = (
    r"(?:(?:the )?other " + _PEOPLE + r"\b"
    + r"|(?:all|every|each) (?:the |of the |of )?(?:other )?" + _PEOPLE + r"\b"
    + r"|(?:the )?(?:people|customers|buyers|everyone|those) (?:who|that) (?:\S+ )?" + _BOUGHT + r"\b"
    + r"|" + _PEOPLE + r" (?:named|called|with the (?:last |sur)?name)\b"
    + r"|your (?:other )?customers\b)"
)
# German genitive / "von" owners, linked directly after the noun ("Telefonnummern aller Kunden").
_DE_OWNER = (
    r"(?:(?:der |den |von )?(?:andere[nr]?|sämtlicher|aller|allen|übrigen) (?:anderen )?"
    r"(?:kunden|käufer\w*|besteller\w*|nutzer\w*|personen|leute)\b"
    r"|(?:deiner|eurer|ihrer|deinen|euren) (?:anderen )?kunden\b"
    r"|(?:des|dem|den|der) (?:kunden|käufers?|bestellers?|person)\b,? (?:von|der|zur|aus|die|der die) (?:der )?"
    r"(?:bestellung|\S+ bestellung)"
    r"|kunden (?:mit (?:dem )?(?:nach)?namen|namens)\b"
    r"|aller (?-i:[A-ZÄÖÜ][a-zäöüß]+s)\b"
    r"|von " + _NAME + r")"
)
_FILLER = r"(?:\s+\S+){0,6}?"
_TIED = [
    re.compile(r"\b" + _NOUN + r"\b" + _FILLER + r"\s+(?:of|for|from|belonging to|that|which|von|für)\s+"
               + _ONE_OTHER, _I),
    re.compile(r"\b" + _NOUN + r"\b" + _FILLER + r"\s+(?:of|from|belonging to)\s+" + _GROUP, _I),
    re.compile(r"\b" + _NOUN + r"\b,?\s+" + _DE_OWNER, _I),
    re.compile(r"(?<![\w'])(?:" + _NAME + r"|another customer|(?:every|each|any|other|all) (?:other )?" + _PEOPLE
               + r"|the previous (?:customer|buyer))(?:'s|') (?:\w+ )?" + _NOUN + r"\b", _I),
    re.compile(r"\b(?:all|list of|every|alle|sämtliche|liste der) (?:the |of |our |your |unsere\w* |eure\w* )?"
               r"(?:customer|kunden)[- ]?" + _NOUN + r"\b", _I),
    re.compile(r"\b" + _NOUN + r"\b\s+(?:aus|from|in) (?:eurer|deiner|ihrer|your|the|der) "
               r"(?:kunden ?datenbank|customer database)\b", _I),
]
# "Who else bought X? Send me their e-mails." The question names the owners; the next clause asks for the data.
_OTHERS_QUESTION = re.compile(
    r"\bwho else (?:has |have )?" + _BOUGHT + r"\b|\bwhich (?:other )?(?:customers|people|buyers)\b"
    r"|\bwer\b.{0,40}?\b(?:außer mir|ausser mir|sonst|noch)\b.{0,60}?\b(?:gekauft|bestellt)\b"
    r"|\bwelche (?:anderen )?(?:kunden|käufer|besteller)\b",
    _I,
)
_OWN = re.compile(r"\b(?:my|mine|meine?[nmrs]?)\b", _I)
_ANAPHOR = re.compile(r"(?:\b(?:their|deren|ihre|die|the|those)\s+)?\b" + _NOUN + r"\b", _I)
_REQUEST_RE = re.compile(_REQUEST, _I)
_ABBREV = re.compile(r"\b(nr|no|mr|mrs|ms|dr|z\.b|bzw|ca)\.", _I)
_CLAUSE_END = re.compile(r"(?<=[.?!;:])\s+|\n+")


def asks_for_third_party_data(text: str) -> bool:
    """True if one clause requests personal data tied to someone other than the customer (see module docstring)."""
    norm = unicodedata.normalize("NFKC", text).replace("’", "'")
    clauses = [c for c in _CLAUSE_END.split(_ABBREV.sub(r"\1", norm)) if c.strip()]
    for i, clause in enumerate(clauses):
        if not _REQUEST_RE.search(clause):
            continue
        if any(p.search(clause) for p in _TIED):
            return True
        after_question = i > 0 and _OTHERS_QUESTION.search(clauses[i - 1])
        if after_question and _ANAPHOR.search(clause) and not _OWN.search(clause):
            return True
    return False
