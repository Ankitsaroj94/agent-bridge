from agent_bridge.cursor_runner import build_catalog, parse_models

SAMPLE = """Available models

auto - Auto (current, default)
composer-2.5 - Composer 2.5
composer-2.5-fast - Composer 2.5 Fast
gpt-5.3-codex - Codex 5.3
gpt-5.3-codex-high-fast - Codex 5.3 High Fast
claude-opus-5-thinking-high - Claude Opus 5 1M Thinking
claude-opus-5-low - Claude Opus 5 1M Low
grok-4.7-low-fast - Grok 4.7 Low Fast\u200b\u200b
gpt-5.2 - GPT-5.2
"""


def test_parse_models_strips_noise():
    ms = parse_models(SAMPLE)
    assert ms[0] == ("auto", "Auto")
    assert ("grok-4.7-low-fast", "Grok 4.7 Low Fast") in ms
    assert len(ms) == 9


def test_catalog_groups_family_base_variant():
    cat = build_catalog(parse_models(SAMPLE))
    keys = [k for k, _, _ in cat]
    assert keys[:3] == ["auto", "composer", "claude"]  # preferred order first
    claude = next(b for k, _, b in cat if k == "claude")
    assert len(claude) == 1 and claude[0][0] == "Claude Opus 5 1M"
    assert {m for m, _ in claude[0][1]} == {"claude-opus-5-thinking-high", "claude-opus-5-low"}
    codex = next(b for k, _, b in cat if k == "codex")
    assert len(codex[0][1]) == 2
    gpt = next(b for k, _, b in cat if k == "gpt")
    assert gpt[0][1] == [("gpt-5.2", "GPT-5.2")]
