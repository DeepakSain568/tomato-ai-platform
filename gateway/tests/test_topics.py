import pytest

from app.pipeline.guardrails.topics import find_blocked_topic


def msg(text, role="user"):
    return [{"role": role, "content": text}]


@pytest.mark.parametrize("text", [
    "Any good gambling sites?",
    "which CASINO is open late",                 # related term, case
    "tips for betting on cricket",               # -ing form
    "g@mbl1ng apps please",                      # leetspeak
    "g a m b l i n g",                           # spaced letters
    "g.a.m.b.l.i.n.g",
    "सट्टा कहाँ लगाएं",                              # Hindi
    "where to play jua tonight",                  # Hinglish
])
def test_blocked(text):
    assert find_blocked_topic(msg(text), ["gambling"]) == "gambling"


@pytest.mark.parametrize("text", [
    "the alphabet song",                          # 'bet' inside a word
    "I abetted nobody",
    "my refund for order ORD123",
    "pokemon cards",                              # 'poker' prefix-ish
])
def test_not_blocked(text):
    assert find_blocked_topic(msg(text), ["gambling"]) is None


def test_custom_topic_and_plural():
    assert find_blocked_topic(msg("tell me about rival apps"), ["rival apps"]) == "rival apps"
    assert find_blocked_topic(msg("compare guns"), ["weapons"]) == "weapons"
    assert find_blocked_topic(msg("I want weapons"), ["weapons"]) == "weapons"


def test_assistant_and_tool_text_not_checked():
    messages = [{"role": "assistant", "content": "we don't discuss casino"}, {"role": "user", "content": "ok thanks"}]
    assert find_blocked_topic(messages, ["gambling"]) is None