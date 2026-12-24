"""Write names and terms the way the user listed them.

A pure speech model takes no hints, so it spells an unknown name by ear:
"Quency" for "Qwen". Nothing here can check what was really said, so a missed
name is the accepted price of leaving normal sentences alone.
"""

import re

_WORD = re.compile(r"\w+")
# What may stand between the words of one name: "Open Router", "whisper-local".
_JOINT = r"[ \-]"
# "C++" or ".NET" would be looked for as "C" and "net", which are other words.
_CORRECTABLE = re.compile(r"\w(?:[\w .\-]*\w)?")
# Letters that sound alike in English or German. Order matters.
_SOUNDS = tuple((re.compile(letters), sound) for letters, sound in (
    (r"ph|v", "f"),
    (r"q[uw]", "kw"),
    (r"ck", "k"),
    (r"c(?=[eiy])", "s"),
    (r"c(?!h)", "k"),
    (r"x", "ks"),
    (r"z", "s"),
    (r"th|dt", "t"),
    (r"ee|y", "i"),
    (r"(?<=[aeiouäöü])h", ""),
    (r"([^\W\d])\1+", r"\1"),
))


def correct(text: str, known: list[str]) -> str:
    """`text`, with known words that were split or misheard put right."""
    listed = {word for term in known for word in _WORD.findall(term)}
    # Longest first, so "Qwen Omni" is tried before "Qwen".
    for term in sorted(known, key=len, reverse=True):
        if _CORRECTABLE.fullmatch(term):
            text = _correct_misheard(_correct_split(text, term), term, listed)
    return text


def _correct_split(text: str, term: str) -> str:
    """Fix the same letters written another way: "open router", "L L M"."""
    letters = f"{_JOINT}?".join(map(re.escape, _letters(term)))
    return re.sub(
        rf"(?<!\w){letters}(?!\w)",
        lambda match: term if _is_same_name(match[0], term) else match[0],
        text,
        flags=re.IGNORECASE,
    )


def _is_same_name(heard: str, term: str) -> bool:
    if term.isupper():
        return heard.isupper()  # "Dry your hands" is not about DRY.
    if any(character.isupper() for character in term[1:]):
        return True  # "GitHub" is hardly ever two ordinary words.
    if heard.casefold() == term.casefold():
        return False  # "go" may be the verb, not Go.
    return term.islower() or not heard.islower()


def _correct_misheard(text: str, term: str, listed: set[str]) -> str:
    size = len(_WORD.findall(term))
    words = list(_WORD.finditer(text))
    pieces, position, index = [], 0, 0
    while index + size <= len(words):
        start, end = words[index].start(), words[index + size - 1].end()
        heard = text[start:end]
        if (
            re.fullmatch(rf"\w+(?:{_JOINT}\w+)*", heard)
            # With "Jeff" and "Jev" both listed, "Jeff" is right as it is.
            and not listed.issuperset(_WORD.findall(heard))
            and _is_misheard(heard, term)
        ):
            pieces += [text[position:start], term]
            position = end
            index += size
        else:
            index += 1
    return "".join(pieces) + text[position:]


def _is_misheard(heard: str, term: str) -> bool:
    # Speech models capitalize names, so a word in lower case was not meant as one.
    if not all(word[0].isupper() for word in _WORD.findall(f"{heard} {term}")):
        return False
    # Acronyms are too short to compare: "LM" is not a misheard "LLM".
    if term.isupper() or heard.isupper():
        return False
    # "Quen3" is more than "Qwen", and "Qwens" is a plural.
    if _digits(heard) != _digits(term) or _letters(heard).startswith(_letters(term)):
        return False
    ours, theirs = _sound(heard), _sound(term)
    # The name must be there in full, with at most a short wrong end: "Quency" for
    # "Qwen". Anything looser swaps real words, such as "Gibt" for "Git".
    return ours.startswith(theirs) and 2 * len(ours) <= 3 * len(theirs)


def _letters(text: str) -> str:
    return "".join(character for character in text.casefold() if character.isalnum())


def _digits(text: str) -> str:
    return "".join(character for character in text if character.isdigit())


def _sound(text: str) -> str:
    sound = _letters(text)
    for letters, replacement in _SOUNDS:
        sound = letters.sub(replacement, sound)
    return sound
