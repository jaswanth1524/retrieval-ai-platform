"""Which language a text is written in, as far as its commonest words (or its script)
show it: for the checks that compare an answer's words with its passages', which can say
nothing about an answer in another language than the documents."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable

# Articles, prepositions, pronouns and auxiliaries. A word may stand in several lists:
# it then counts for each, and only what sets one language apart decides.
_COMMON_WORDS = {
    language: frozenset(words.split())
    for language, words in {
        "en": (
            "a an the and or of to is are was were be been for with that this these those it "
            "its from by at on in as if you your they their there what when which who not "
            "have has had will would should can could may must do does than each after "
            "before within during per no but into up any all also only"
        ),
        "de": (
            "der die das den dem des ein eine einen einem einer eines und oder aber von zu "
            "zum zur mit auf für im in ins bei aus nach über unter ist sind war wird werden "
            "wurde hat haben kann können muss müssen darf dürfen sie es er ihr ihre sich "
            "nicht kein keine auch noch dass wenn wie als pro während bis um am an vor durch "
            "innerhalb jeder jede jedes alle beträgt nur"
        ),
        "fr": (
            "le la les un une des du de au aux et ou mais dans pour avec sans sur sous par "
            "entre est sont été être avoir a ont il elle ils elles se ce cette ces qui que "
            "dont ne pas plus aussi en à chaque tout tous peut peuvent doit doivent leur "
            "leurs sa ses son jusqu après avant pendant"
        ),
        "es": (
            "el la los las un una unos unas de del al en con por para sin sobre entre hasta "
            "desde y o pero que como es son está están ser fue ha han se su sus este esta "
            "estos estas no más muy también cuando cada todo todos puede pueden debe deben "
            "durante"
        ),
        "pt": (
            "o a os as um uma de do da dos das no na nos nas ao aos à às em com por pela pelo "
            "para sem sobre entre e ou mas que é são foi ser estar tem têm se seu sua seus "
            "suas este esta não mais muito também cada todo todos pode podem deve devem "
            "durante até"
        ),
        "it": (
            "il lo la i gli le un uno una di da del dei degli della delle dello nel nella nei "
            "al alla in a sul sulla con per tra fra e ed o ma che è sono essere ha hanno si "
            "suo sua questo questa non più anche ogni tutto tutti può possono deve devono "
            "durante entro"
        ),
        "nl": (
            "de het een en of van voor met op te in aan bij uit naar over is zijn was wordt "
            "worden heeft hebben kan kunnen moet moeten niet geen ook maar dat die deze dit "
            "als per tot om door na binnen elke alle"
        ),
        # Without the ones that are words of the languages above ("i", "do", "to", "de").
        "pl": (
            "w z ze na od po za przez dla bez pod nad przy przed podczas jest są był była "
            "było być nie jak tego tej tym się który która które którzy lub oraz ale czy że "
            "już tylko także może mogą musi muszą każdy każda każde jego ich"
        ),
        "tr": (
            "ve veya ile için bir bu şu gibi daha çok her olarak olan olduğu değil değildir "
            "ama ancak sonra önce göre kadar tarafından ise içinde üzere olmalıdır edilir "
            "eğer yalnızca tüm"
        ),
    }.items()
}
_LETTERS_RE = re.compile(r"[^\W\d_]+")
# Words that stand alone: "e2e", "docs.example.com" and "--file" hold letters that are
# words in Italian or Portuguese.
_WHOLE_WORD_RE = re.compile(r"(?<![\w./:@-])[^\W\d_]+(?![\w@]|[./:-]\w)")
# As much of a text as is read: enough to tell, and a long passage costs no more.
_SAMPLE_CHARS = 4000


def _letters(text: str) -> list[str]:
    return [word.lower() for word in _LETTERS_RE.findall(text[:_SAMPLE_CHARS])]


def _whole_words(text: str) -> list[str]:
    return [word.lower() for word in _WHOLE_WORD_RE.findall(text[:_SAMPLE_CHARS])]


def _script(words: list[str]) -> str | None:
    """The script most of the letters are in ("latin", "cyrillic"; Chinese and Japanese
    are both "cjk"), or None when none has half of them."""

    letters = "".join(words)
    if not letters:
        return None
    scripts = Counter(unicodedata.name(letter, "?").split(maxsplit=1)[0] for letter in letters)
    script, count = scripts.most_common(1)[0]
    if count * 2 < len(letters):
        return None
    return "cjk" if script in ("CJK", "HIRAGANA", "KATAKANA") else script.lower()


def _common_words(words: list[str]) -> Counter[str]:
    """How many of the words are common ones of each language."""

    return Counter(
        {
            language: sum(word in common for word in words)
            for language, common in _COMMON_WORDS.items()
        }
    )


# One language's common words over another's before a text is told apart from it: Spanish
# and Portuguese share most of theirs, and a heading or a name holds one by chance.
_CLEARLY = 1.5
_MIN_WORDS = 2


def written_in(text: str) -> str | None:
    """A language's code, a script's name when the text isn't in Latin letters, or None
    when the text doesn't show it."""

    script = _script(_letters(text))
    if script != "latin":
        return script
    (best, most), (_, next_most) = _common_words(_whole_words(text)).most_common(2)
    return best if most >= _MIN_WORDS and most >= next_most * _CLEARLY else None


def in_another_language(text: str, passages: Iterable[str]) -> bool:
    """Whether ``text`` is clearly in another language than every one of ``passages``;
    False when either side doesn't show its language, or there is no passage. Which other
    language isn't asked: a French sentence may read as Spanish too, and is as clearly
    not English."""

    script = _script(_letters(text))
    if script is None:
        return False
    counts = _common_words(_whole_words(text)) if script == "latin" else Counter[str]()
    most = max(counts.values(), default=0)
    checked = False
    for passage in passages:
        language = written_in(passage)
        if language is None:
            return False
        if script == "latin" and (most < _MIN_WORDS or most < counts.get(language, 0) * _CLEARLY):
            return False
        if script == language:
            return False
        checked = True
    return checked
