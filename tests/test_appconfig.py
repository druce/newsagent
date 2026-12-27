import pytest

from lib.appconfig import AppConfig, load_app_config, url_is_blocked


def test_missing_file_returns_empty_config(tmp_path):
    cfg = load_app_config(tmp_path / "nope.yaml")
    assert cfg == AppConfig(blocked_domains=frozenset())


def test_load_normalizes_domains(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(
        "blocked_domains:\n"
        "  - Fool.com\n"
        "  - www.biztoc.com\n"
        "  - naturalnews.com\n"
    )
    cfg = load_app_config(p)
    assert cfg.blocked_domains == frozenset(
        {"fool.com", "biztoc.com", "naturalnews.com"}
    )


def test_empty_or_absent_key_is_empty(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text("blocked_domains:\n")
    assert load_app_config(p).blocked_domains == frozenset()
    p.write_text("# nothing here\n")
    assert load_app_config(p).blocked_domains == frozenset()


def test_malformed_blocked_domains_raises(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text("blocked_domains: not-a-list\n")
    with pytest.raises(ValueError, match="blocked_domains"):
        load_app_config(p)


def test_url_is_blocked_exact_and_subdomain():
    blocked = frozenset({"fool.com", "investorshub.advfn.com"})
    assert url_is_blocked("https://www.fool.com/x/y", blocked)
    assert url_is_blocked("https://m.fool.com/article", blocked)
    assert url_is_blocked("https://investorshub.advfn.com/z", blocked)
    assert not url_is_blocked("https://advfn.com/other", blocked)
    assert not url_is_blocked("https://notfool.com/a", blocked)
    assert not url_is_blocked("", blocked)
    assert not url_is_blocked("https://anything.com/a", frozenset())


def test_section_seeds_default_empty(tmp_path):
    assert load_app_config(tmp_path / "nope.yaml").section_seeds == ()
    p = tmp_path / "config.yaml"
    p.write_text("blocked_domains:\n  - fool.com\n")
    assert load_app_config(p).section_seeds == ()


def test_section_seeds_loaded_in_order_stripped_deduped(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(
        "section_seeds:\n"
        "  - ' Cybersecurity and Hacks '\n"
        "  - Nvidia\n"
        "  - nvidia\n"
        "  - ''\n"
        "  - China\n"
    )
    assert load_app_config(p).section_seeds == ("Cybersecurity and Hacks", "Nvidia", "China")


def test_malformed_section_seeds_raises(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text("section_seeds: Nvidia\n")
    with pytest.raises(ValueError, match="section_seeds"):
        load_app_config(p)


def test_curation_defaults(tmp_path):
    from lib.appconfig import Curation
    assert load_app_config(tmp_path / "nope.yaml").curation == Curation(1.5, 50, 50)
    p = tmp_path / "config.yaml"
    p.write_text("curation:\n  preselect: 40\n")
    assert load_app_config(p).curation == Curation(1.5, 40, 50)


def test_curation_loaded(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text("curation: {min_rating: 2, preselect: 60, max_items: 45}\n")
    c = load_app_config(p).curation
    assert (c.min_rating, c.preselect, c.max_items) == (2.0, 60, 45)


@pytest.mark.parametrize("body", [
    "[1, 2]", "{preslect: 60}", "{preselect: 0}", "{preselect: true}", "{preselect: 5.5}",
    "{max_items: -1}", "{min_rating: high}", "{min_rating: true}", "{min_rating: .nan}",
])
def test_malformed_curation_raises(tmp_path, body):
    p = tmp_path / "config.yaml"
    p.write_text(f"curation: {body}\n")
    with pytest.raises(ValueError, match="curation"):
        load_app_config(p)
