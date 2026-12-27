"""lib/bsky_queue/text.py — fit a headline into a post's character limit."""
from lib.bsky_queue.text import fit_post_text


def test_fit_short_unchanged():
    assert fit_post_text("Kick: short") == ("Kick: short", False)
    s = "x" * 300
    assert fit_post_text(s) == (s, False)


def test_fit_cuts_at_sentence():
    first = "Kick: " + "word " * 40 + "ends here."
    text = first + " " + "more words follow " * 20
    out, cut = fit_post_text(text)
    assert cut and out == first


def test_fit_cuts_at_word():
    text = "Kick: " + " ".join(f"w{i}" for i in range(200))
    out, cut = fit_post_text(text)
    assert cut and out.endswith("…") and len(out) <= 300
    assert out[:-1] == text[:len(out) - 1] and text[len(out) - 1] == " "


def test_fit_hard_cut_no_spaces():
    out, cut = fit_post_text("x" * 400)
    assert cut and len(out) == 300 and out.endswith("…")


def test_fit_custom_limit():
    out, cut = fit_post_text("aaa bbb ccc ddd", limit=10)
    assert cut and out == "aaa bbb…"


def test_fit_sentence_too_early_falls_back_to_word():
    text = "Hi. " + "longword " * 60
    out, _ = fit_post_text(text, limit=100)
    assert out.endswith("…") and len(out) <= 100
