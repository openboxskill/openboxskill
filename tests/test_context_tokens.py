"""Token estimator behavior must stay deterministic and budget-safe."""

from context.tokens import TiktokenCounter


def test_tiktoken_counter_truncates_multilingual_text_to_budget():
    counter = TiktokenCounter()
    text = "Bigbox 中文 context " * 100

    clipped = counter.truncate(text, 37)

    assert counter.name == "cl100k_base"
    assert counter.count(clipped) <= 37
    assert clipped
    assert clipped != text


def test_tiktoken_counter_preserves_text_within_budget():
    counter = TiktokenCounter()

    assert counter.truncate("hello 世界", 100) == "hello 世界"
    assert counter.truncate("hello", 0) == ""
