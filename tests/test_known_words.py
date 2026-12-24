import pytest

from whisper_local.known_words import correct


@pytest.mark.parametrize("heard, known, typed", [
    # Misheard names, also inside German compounds.
    ("Ask Quen Omni, please.", "Qwen", "Ask Qwen Omni, please."),
    ("Das Quen-Modell ist schnell.", "Qwen", "Das Qwen-Modell ist schnell."),
    ("Can you ask Jeff?", "Jev", "Can you ask Jev?"),
    ("Meet Anna Maier today", "Anna Mayer", "Meet Anna Mayer today"),
    # The same letters, split or joined differently.
    ("the open router key", "OpenRouter", "the OpenRouter key"),
    ("push whisper local now", "whisper-local", "push whisper-local now"),
    ("my github page", "GitHub", "my GitHub page"),
    ("ein L L M hier", "LLM", "ein LLM hier"),
])
def test_known_word_is_written_as_listed(heard, known, typed):
    assert correct(heard, [known]) == typed


@pytest.mark.parametrize("heard, known", [
    # Other words that look or sound close.
    ("Hier sind die Quellen.", "Qwen"),
    ("The Queen spoke. When? Then Gwen left.", "Qwen"),
    ("Das ist German Code in schöner Farbe", "Gemma"),
    ("Das ist German Code in schöner Farbe", "Codex"),
    ("Das ist German Code in schöner Farbe", "Fable"),
    # Ordinary words that are also names.
    ("dry the dishes. Dry them well.", "DRY"),
    ("let it go", "Go"),
    ("UV light", "uv"),
    ("open LM Studio", "LLM"),
    # A lower-case word was not heard as a name.
    ("he said jeff once", "Jev"),
    # Capitalized words that differ from a name by a letter or two.
    ("Gibt es Tests?", "Git"),
    ("Der Markt ist offen.", "Marc"),
    ("Dann machen wir das.", "Dan"),
    ("Hier sind die Codes.", "Codex"),
    ("Die Sonne scheint.", "Sonnet"),
    ("Check the OpenAPI file", "OpenAI"),
    ("Ask Christian Huber", "Christian Weber"),
    # Another version, a plural, and words from two sentences.
    ("run Gemma 3 today", "Gemma 4"),
    ("run Quen3 today", "Qwen"),
    ("two Qwens", "Qwen"),
    ("It is open. Router is next.", "OpenRouter"),
    # Without its symbols the name would be another word.
    ("the net and vitamin C", ".NET"),
    ("the net and vitamin C", "C++"),
])
def test_normal_sentence_is_left_alone(heard, known):
    assert correct(heard, [known]) == heard


def test_listed_word_is_not_replaced_by_another():
    assert correct("ask Jeff and Jev", ["Jeff", "Jev"]) == "ask Jeff and Jev"


def test_longer_known_word_goes_first():
    assert correct("ask Quen Omni and Quen", ["Qwen", "Qwen-Omni"]) == "ask Qwen-Omni and Qwen"
