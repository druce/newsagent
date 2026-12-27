"""Tests for lib/check.py — the newsagent:check linter over a beehiiv draft dump."""
import json

from click.testing import CliRunner

from lib import check
from lib.check import lint, parse_fix_lines, verify_fixes


# ---- dump builders (same shape dump_draft.js writes) ----

def run(text, href=None, italic=False):
    return {"text": text, "href": href, "italic": italic, "bold": False}


def item(link_text, source, href="https://www.example.com/a", tail_italic=True):
    return {"type": "paragraph", "text": f"{link_text} - {source}",
            "runs": [run(link_text, href), run(" - "), run(source, italic=tail_italic)]}


def head(t):
    return {"type": "heading", "level": 1, "text": t, "runs": [run(t)]}


IMG = {"type": "imageBlock", "src": "https://media.beehiiv.com/x.jpg"}
HR = {"type": "horizontalRule"}
FOOT = {"type": "paragraph", "text": check.FOOTER,
        "runs": [run(check.FOOTER, "https://bsky.app/profile/druce.ai")]}

GOOD_SUM = "Meta releases a new open model that beats rivals on 12 benchmarks at half the cost"


def dump(blocks, post=None):
    p = {"title": "AI Reading for Sunday December 20", "subject": "AI Reading for Sunday December 20",
         "subtitle": "Doom for improvement", "preview": "Doom for improvement", "status": "draft"}
    p.update(post or {})
    return {"version": 1, "post": p, "blocks": blocks}


def ok_issue(n_sections=2, per=3):
    blocks, k = [], 0
    for s in range(n_sections):
        if s:
            blocks.append(HR)
        blocks += [head(f"Section number {s + 1}"), IMG]
        for _ in range(per):
            k += 1
            blocks.append(item(f"Joke {k}: {GOOD_SUM}", "Bloomberg",
                               href=f"https://www.bloomberg.com/{k}"))
    blocks += [HR, FOOT]  # house style: a content break above the footer
    return dump(blocks)


def kinds(res, item=None):
    return [f["kind"] for f in res["findings"] if item is None or f.get("item") == item]


# ---- structure ----

def test_clean_issue_has_no_findings():
    res = lint(ok_issue())
    assert res["counts"]["items"] == 6 and res["counts"]["sections"] == 2
    assert res["findings"] == [], res["findings"]


def test_items_numbered_in_order_with_kicker_summary_source():
    res = lint(ok_issue())
    it = res["items"][3]
    assert it["n"] == 4 and it["section"] == 2
    assert it["kicker"] == "Joke 4" and it["summary"] == GOOD_SUM and it["source"] == "Bloomberg"
    assert it["host"] == "www.bloomberg.com"


def test_over_50_items_flagged_with_count():
    res = lint(ok_issue(n_sections=3, per=17))
    f = [f for f in res["findings"] if f["kind"] == "item_count"]
    assert f and "51" in f[0]["explain"]


def test_missing_image_and_extra_images():
    d = ok_issue()
    d["blocks"].remove(IMG)  # first section loses its image
    d["blocks"].insert(d["blocks"].index(HR) + 4, dict(IMG))  # second section gets a 2nd image
    res = lint(d)
    assert "missing_image" in kinds(res)
    assert "extra_images" in kinds(res)


def test_missing_section_title_after_break():
    d = ok_issue()
    i = d["blocks"].index(HR)
    del d["blocks"][i + 1]  # heading after the break
    assert "missing_section_title" in kinds(lint(d))


def test_items_before_first_heading():
    d = ok_issue()
    d["blocks"].insert(0, item(f"Early: {GOOD_SUM}", "Reuters"))
    assert "missing_section_title" in kinds(lint(d))


def test_editor_notes_and_stray_text_are_extraneous():
    d = ok_issue()
    d["blocks"].insert(3, {"type": "bulletList", "items": ["Alt kickers: a | b | c"]})
    d["blocks"].insert(5, {"type": "paragraph", "text": "Stories: 67", "runs": [run("Stories: 67")]})
    res = lint(d)
    assert kinds(res).count("extraneous") == 2


def test_italic_aside_is_not_extraneous():
    d = ok_issue()
    d["blocks"].insert(3, {"type": "paragraph", "text": "lol this again",
                           "runs": [run("lol this again", italic=True)]})
    res = lint(d)
    assert "extraneous" not in kinds(res)
    assert res["items"][0]["aside"] == "lol this again"


def test_footer_missing_or_not_last():
    d = ok_issue()
    d["blocks"].remove(FOOT)
    assert "footer" in kinds(lint(d))


def test_break_above_footer_is_not_a_section():
    res = lint(ok_issue())
    assert res["counts"]["sections"] == 2
    assert "missing_section_title" not in kinds(res)
    assert len(res["sections"]) == 2


def test_missing_break_above_footer_warns():
    d = ok_issue()
    del d["blocks"][d["blocks"].index(FOOT) - 1]  # the HR above the footer
    f = [f for f in lint(d)["findings"] if f["kind"] == "content_break" and f["where"] == "footer"]
    assert f and f[0]["severity"] == "warn"


def test_section_headline_rules():
    d = ok_issue()
    d["blocks"][0] = head("The Very Long Title Case Headline Here.")
    res = lint(d)
    ks = kinds(res)
    assert "headline_length" in ks and "headline_punctuation" in ks


def test_duplicate_section_headlines():
    d = ok_issue()
    d["blocks"][d["blocks"].index(HR) + 1] = head("Section number 1")
    assert "headline_repeat" in kinds(lint(d))


# ---- item format ----

def test_label_not_italic_and_link_split():
    d = ok_issue()
    d["blocks"][2] = item(f"A: {GOOD_SUM}", "Bloomberg", tail_italic=False)
    b = d["blocks"][3]
    b["runs"] = [run("Joke 2: Meta releases", "https://a.com/1"), run(" a new model", "https://b.com/2"),
                 run(" - "), run("Bloomberg", italic=True)]
    res = lint(d)
    assert "label_format" in kinds(res, 1)
    assert "link_split" in kinds(res, 2)


def test_label_table_fix():
    d = ok_issue()
    d["blocks"][2] = item(f"A: {GOOD_SUM}", "theregister")
    f = [f for f in lint(d)["findings"] if f["kind"] == "label_table"][0]
    assert f["item"] == 1 and f["old"] == "theregister" and f["new"] == "The Register"


def test_tracking_params_flag_only():
    d = ok_issue()
    d["blocks"][2] = item(f"A: {GOOD_SUM}", "Bloomberg",
                          href="https://www.bloomberg.com/x?utm_source=feed&smid=nytcore&gift=abc")
    f = [f for f in lint(d)["findings"] if f["kind"] == "tracking_params"][0]
    assert f["item"] == 1 and "utm_source" in f["explain"] and "smid" in f["explain"]
    assert "gift" not in f["explain"].split("Keep")[0]
    assert f.get("new") is None


def test_duplicate_links():
    d = ok_issue()
    d["blocks"][3] = item(f"B: {GOOD_SUM}", "Bloomberg", href="https://www.bloomberg.com/1")
    assert "duplicate_link" in kinds(lint(d), 2)


# ---- mechanics ----

def mech(summary, kicker: "str | None" = "K", source="Bloomberg"):
    d = ok_issue(n_sections=1, per=1)
    d["blocks"][2] = item(f"{kicker}: {summary}" if kicker else summary, source)
    return lint(d)["findings"]


def by_kind(fs, kind):
    return [f for f in fs if f["kind"] == kind]


def test_curly_quotes_fix():
    f = by_kind(mech("Nvidia’s board says the CEO is “back” for good after a long fight with rivals"), "curly_quotes")
    olds = {x["old"]: x["new"] for x in f}
    assert olds.get("Nvidia’s") == "Nvidia's"
    assert '“back”' in olds and olds['“back”'] == '"back"'


def test_us_and_ai_abbreviations():
    f = by_kind(mech("The U.S. government says A.I. chips need new export rules before the end of next year"), "abbrev")
    pairs = {(x["old"], x["new"]) for x in f}
    assert ("U.S.", "US") in pairs and ("A.I.", "AI") in pairs


def test_money_and_percent():
    fs = mech("OpenAI raises $40B at a $500M premium as revenue grows 20 percent over the prior year")
    pairs = {(x["old"], x["new"]) for x in by_kind(fs, "money") + by_kind(fs, "percent")}
    assert ("$40B", "$40 billion") in pairs and ("$500M", "$500 million") in pairs
    assert ("20 percent", "20%") in pairs


def test_dates_ap_style():
    fs = by_kind(mech("Connecticut expects its systems back on December 22 and a full audit by Sep. 30 next year"), "date")
    pairs = {(x["old"], x["new"]) for x in fs}
    assert ("December 22", "Dec. 22") in pairs and ("Sep. 30", "Sept. 30") in pairs


def test_dates_march_to_july_not_abbreviated():
    fs = by_kind(mech("The law takes effect on Jun. 1 and covers every employer with more than 50 workers in the state"), "date")
    assert ("Jun. 1", "June 1") in {(x["old"], x["new"]) for x in fs}


def test_en_dash_range_and_em_dash():
    fs = mech("HBM prices could rise 100–150% next year — analysts warn the shortage will last through 2028")
    assert ("100–150%", "100-150%") in {(x["old"], x["new"]) for x in by_kind(fs, "dash")}
    assert by_kind(fs, "em_dash") and by_kind(fs, "em_dash")[0].get("new") is None


def test_terminal_period():
    f = by_kind(mech("Meta releases a new open model that beats rivals on 12 benchmarks at half the cost."), "terminal_period")
    assert f and f[0]["old"].endswith("cost.") and f[0]["new"].endswith("cost")


def test_summary_too_long():
    long = " ".join(["word"] * 31)
    assert by_kind(mech(long), "summary_length")


def test_kicker_too_long():
    assert by_kind(mech(GOOD_SUM, kicker="one two three four five six seven eight nine ten eleven"), "kicker_length")


def test_british_spelling():
    fs = by_kind(mech("Microsoft builds new data centres in Ireland to realise its defence and AI behaviour goals"), "spelling")
    pairs = {(x["old"], x["new"]) for x in fs}
    assert ("centres", "centers") in pairs and ("realise", "realize") in pairs
    assert ("defence", "defense") in pairs and ("behaviour", "behavior") in pairs


def test_repeated_word_and_double_space():
    fs = mech("Meta releases the the new model  that beats rivals on 12 benchmarks at half the cost")
    pairs = {(x["old"], x["new"]) for x in by_kind(fs, "typo")}
    assert ("the the", "the") in pairs and ("model  that", "model that") in pairs


def test_possible_serial_comma_and_small_number_are_checks():
    fs = mech("Researchers in Michigan, Pennsylvania, and Iowa find 3 reactors could restart to supply 2.25 GW by 2028")
    assert by_kind(fs, "serial_comma")[0]["severity"] == "check"
    assert by_kind(fs, "number")[0]["severity"] == "check"
    # versions, money, % and units are not small-number hits
    fs = mech("GPT-6 costs $5 million and runs 3x faster with 3% errors on 4 GPUs in Gemini 4 tests")
    assert [x["old"] for x in by_kind(fs, "number")] == ["4 GPUs"]


def test_question_kicker_parsed():
    res = lint(dump([head("Two words"), IMG, item(f"Sparking joy? {GOOD_SUM}", "Reuters"), FOOT]))
    assert res["items"][0]["kicker"] == "Sparking joy?"


def test_bad_kicker_delimiter():
    fs = mech(f"Sparkly - {GOOD_SUM}", kicker=None)
    assert by_kind(fs, "kicker_delimiter")


def test_title_case_summary():
    fs = mech("The AI Boom Looks A Lot Like The Housing Bubble Of The Last Decade", kicker="Subprime AI")
    assert by_kind(fs, "title_case")


# ---- post fields ----

def test_post_fields():
    d = ok_issue()
    d["post"].update(subject="AI Reading for", subtitle="You are a seasoned culture-tech editor writing a witty newsletter",
                     preview="other")
    ks = kinds(lint(d))
    assert "subject" in ks and "subtitle" in ks and "preview" in ks


def test_title_weekday_mismatch():
    d = ok_issue()
    d["post"].update(title="AI Reading for Monday December 20", subject="AI Reading for Monday December 20")
    assert "title" in kinds(lint(d), None)


# ---- fix lines + verification ----

def test_parse_fix_lines():
    fx = parse_fix_lines('21: "a few weeks worth" → "a few weeks\' worth" (apostrophe)\n'
                         '#3 Lead…: "x" -> "y"\nnot a fix')
    assert fx == [(21, "a few weeks worth", "a few weeks' worth"), (3, "x", "y")]


def test_parse_fix_lines_section_refs():
    fx = parse_fix_lines('S5: "Grid Expectations." → "Grid expectations" (no period)\n'
                         '18: ""SNL" calling for" → ""SNL" by calling for" (preposition)')
    assert fx == [("S5", "Grid Expectations.", "Grid expectations"),
                  (18, '"SNL" calling for', '"SNL" by calling for')]


def test_verify_section_and_aside_fixes():
    d = ok_issue()
    d["blocks"].insert(3, {"type": "paragraph", "text": "lol aginst it", "runs": [run("lol aginst it", italic=True)]})
    rows = verify_fixes(d, [("S2", "Section number 2", "Section two"), (1, "aginst", "against")])
    assert rows[0]["ok"] and rows[0]["n_in_item"] == 1
    assert rows[1]["ok"] and rows[1]["n_in_item"] == 1


def test_verify_fixes_unique_and_uniform():
    d = ok_issue()
    d["blocks"][2] = item("K: Meta releases U.S. chips at a $5 million price", "Bloomberg")
    rows = verify_fixes(d, [(1, "U.S.", "US"), (1, "Meta", "X"), (1, "price - Bloomberg", "x"), (1, "nope", "x")])
    assert rows[0]["ok"] and rows[0]["n"] == 1
    assert not rows[1]["ok"] and rows[1]["n"] > 1 and rows[1]["n_in_item"] == 1
    assert not rows[2]["ok"] and rows[2]["uniform"] is False
    assert not rows[3]["ok"] and rows[3]["n"] == 0


def test_cli_writes_lint_and_view(tmp_path):
    p = tmp_path / "dump.json"
    p.write_text(json.dumps(ok_issue()))
    from lib.steps.check import cli
    r = CliRunner().invoke(cli, ["--dump", str(p), "--out", str(tmp_path / "o")])
    assert r.exit_code == 0, r.output
    assert (tmp_path / "o" / "lint.json").exists()
    view = (tmp_path / "o" / "view.md").read_text()
    assert "#1 " in view and "Section number 1" in view


# ---- regressions from the eval fixtures ----

def test_kicker_spelling_is_check_not_error():
    f = by_kind(mech(GOOD_SUM, kicker="Grey's Annotation"), "spelling")
    assert f and f[0]["severity"] == "check"


def test_question_headline_keeps_its_question_mark():
    d = ok_issue()
    d["blocks"][0] = head("Who regulates the watchmen?")
    assert "headline_punctuation" not in kinds(lint(d))


def test_long_kicker_still_split():
    k = "I'll get right on that, said every Siri product manager since the year 2011"
    fs = mech(GOOD_SUM, kicker=k)
    assert by_kind(fs, "kicker_length") and not by_kind(fs, "summary_length")


def test_many_note_lists_grouped():
    d = ok_issue(n_sections=2, per=6)
    for i in [k for k, b in enumerate(d["blocks"]) if b["type"] == "paragraph"][::-1][:12]:
        d["blocks"].insert(i + 1, {"type": "bulletList", "items": ["Alt kickers: a | b | c"]})
    ex = [f for f in lint(d)["findings"] if f["kind"] == "extraneous"]
    assert len(ex) == 1 and "12 editor-note lists" in ex[0]["explain"]


def test_notes_before_image_do_not_move_it():
    d = ok_issue()
    d["blocks"].insert(1, {"type": "bulletList", "items": ["Alt titles: a | b"]})
    assert "image_position" not in kinds(lint(d))



# ---- cross-item name consistency ----

def test_model_version_variants_flagged_not_fixed():
    d = ok_issue(n_sections=1, per=3)
    d["blocks"][2] = item("A: OpenAI's GPT-6.3 Astra reads lips in four of five tests", "TechRadar")
    d["blocks"][3] = item("B: Claude Fable 5.2 costs more than GPT-6.3 Astra per task", "Lukas Schwab")
    d["blocks"][4] = item("C: OpenAI's GPT-6.2 Astra identifies the artist of an 1808 sketchbook", "Engadget")
    f = [x for x in lint(d)["findings"] if x["kind"] == "name_variant"]
    assert len(f) == 1 and f[0]["new"] is None and f[0]["item"] == 3
    assert "GPT-6.3 Astra" in f[0]["explain"] and "#1" in f[0]["explain"]


def test_spelling_outlier_flagged():
    d = ok_issue(n_sections=1, per=3)
    d["blocks"][2] = item("A: Google launches Gemini Helium with fewer tokens", "Google Blog")
    d["blocks"][3] = item("B: Google replaces Hydrogen with Gemini Helios, claiming gains", "Ars Technica")
    d["blocks"][4] = item("C: Gemini Helium can cost more per task than rivals", "VentureBeat")
    f = [x for x in lint(d)["findings"] if x["kind"] == "name_variant"]
    assert len(f) == 1 and f[0]["item"] == 2 and f[0]["old"] == "Helios" and "Helium" in f[0]["explain"]


def test_name_variant_ignores_possessives_plurals_and_distinct_names():
    d = ok_issue(n_sections=1, per=3)
    d["blocks"][2] = item("A: Nvidia's board backs Gemini and Gemma models", "Bloomberg")
    d["blocks"][3] = item("B: Nvidia shares rise as Gemini ships", "Reuters")
    d["blocks"][4] = item("C: Nvidia GPUs run Gemma faster than Gemini", "CNBC")
    assert not [x for x in lint(d)["findings"] if x["kind"] == "name_variant"]


# ---- conditional fixes on flags ----

def test_name_variant_suggests_conditional_fix():
    d = ok_issue(n_sections=1, per=3)
    d["blocks"][2] = item("A: OpenAI's GPT-6.3 Astra reads lips in four of five tests", "TechRadar")
    d["blocks"][3] = item("B: Claude Fable 5.2 costs more than GPT-6.3 Astra per task", "Lukas Schwab")
    d["blocks"][4] = item("C: OpenAI's GPT-6.2 Astra identifies the artist of an 1808 sketchbook", "Engadget")
    f = [x for x in lint(d)["findings"] if x["kind"] == "name_variant"][0]
    assert f["new"] is None and f["suggest"] == "GPT-6.3 Astra"


def test_tracking_params_suggest_clean_url():
    d = ok_issue()
    d["blocks"][2] = item(f"A: {GOOD_SUM}", "Bloomberg",
                          href="https://www.bloomberg.com/x?utm_source=feed&gift=abc")
    f = [x for x in lint(d)["findings"] if x["kind"] == "tracking_params"][0]
    assert f["suggest"] == "https://www.bloomberg.com/x?gift=abc"


def test_parse_if_wrong_prefix():
    assert parse_fix_lines('    if wrong: 36: "GPT-6.2 Astra" → "GPT-6.3 Astra"') == [(36, "GPT-6.2 Astra", "GPT-6.3 Astra")]


def _sites_db(tmp_path, rows):
    import sqlite3
    p = tmp_path / "n.db"
    with sqlite3.connect(p) as c:
        c.execute("CREATE TABLE sites (id INTEGER PRIMARY KEY, domain TEXT UNIQUE, name TEXT)")
        c.executemany("INSERT INTO sites (domain, name) VALUES (?, ?)", rows)
    return str(p)


def test_site_sql_updates_existing_rows(tmp_path):
    db = _sites_db(tmp_path, [("www.theregister.com", "theregister"), ("theregister.com", "theregister")])
    sql = check.site_sql("www.theregister.com", "The Register", db)
    assert sql == ("UPDATE sites SET name = 'The Register' "
                   "WHERE domain IN ('www.theregister.com', 'theregister.com');")


def test_site_sql_inserts_when_missing_and_none_when_right(tmp_path):
    db = _sites_db(tmp_path, [("nbcnews.com", "NBC News")])
    assert check.site_sql("www.nbcnews.com", "NBC News", db) is None
    assert check.site_sql("www.newsite.io", "O'Site", db) == (
        "INSERT INTO sites (domain, name) VALUES ('newsite.io', 'O''Site');")


def test_label_table_finding_carries_sql(tmp_path):
    db = _sites_db(tmp_path, [("theregister.com", "theregister")])
    d = ok_issue()
    d["blocks"][2] = item(f"A: {GOOD_SUM}", "theregister", href="https://www.theregister.com/x")
    f = [f for f in lint(d, db_path=db)["findings"] if f["kind"] == "label_table"][0]
    assert f["sql"] == "UPDATE sites SET name = 'The Register' WHERE domain IN ('theregister.com');"


def test_items_carry_find_text_and_counts_section_sizes():
    res = lint(ok_issue(n_sections=2, per=3))
    first = res["items"][0]
    assert first["find"] == " ".join(f"{first['kicker']}: {first['summary']}".split()[:3])
    assert res["counts"]["section_sizes"] == [3, 3]


def test_cli_site_sql(tmp_path):
    from lib.steps.check import cli
    db = _sites_db(tmp_path, [])
    r = CliRunner().invoke(cli, ["--site-sql", "www.foo.com", "Foo", "--db", db])
    assert r.exit_code == 0 and "INSERT INTO sites (domain, name) VALUES ('foo.com', 'Foo');" in r.output


def test_number_rule_ignores_millions_and_billions():
    s = "Nvidia ships 4 million chips, 2 billion parts and 3 racks to a new buyer in rural Ohio this week"
    assert [f["old"] for f in by_kind(mech(s), "number")] == ["3 racks"]


def test_name_variant_ignores_one_summary_comparing_versions():
    from lib.check import _name_variants
    one = [{"n": 1, "summary": "xAI says Grok 4.8 beats Grok 4.7 on every test"}]
    assert _name_variants(one) == []
    two = [*one, {"n": 2, "summary": "Musk demos Grok 4.7 on stage"}]
    assert [(f["item"], f["old"]) for f in _name_variants(two)] == [(1, "Grok 4.8")]


def test_site_sql_substack_inserts_own_row_and_leaves_shared_row_alone(tmp_path):
    db = _sites_db(tmp_path, [("substack.com", "Substack")])
    assert check.site_sql("aaronfeller.substack.com", "Latent Spaces", db) == (
        "INSERT INTO sites (domain, name) VALUES ('aaronfeller.substack.com', 'Latent Spaces');")
    # the shared row's name must not count as this Substack's name either
    assert check.site_sql("new.substack.com", "Substack", db) == (
        "INSERT INTO sites (domain, name) VALUES ('new.substack.com', 'Substack');")


def test_site_sql_substack_with_own_row_updates_only_that_row(tmp_path):
    db = _sites_db(tmp_path, [("substack.com", "Substack"), ("thezvi.substack.com", "Zvi")])
    assert check.site_sql("thezvi.substack.com", "Don't Worry About the Vase", db) == (
        "UPDATE sites SET name = 'Don''t Worry About the Vase' WHERE domain IN ('thezvi.substack.com');")
    assert check.site_sql("thezvi.substack.com", "Zvi", db) is None
    assert check.site_sql("substack.com", "Substack", db) is None


def test_check_sentences_complete():
    text = ('1: ok\n\n2: "a" → "b" (why)\n2: "c" → "d" (a second fix)\n'
            '3: ok (borderline: "it" is clear enough)\n')
    assert check.check_sentences(text, [1, 2, 3]) == []


def test_check_sentences_reports_every_problem():
    text = '1: ok\n1: "a" → "b" (why)\n2: looks fine\n9: ok\n'
    errs = "\n".join(check.check_sentences(text, [1, 2, 3]))
    assert "missing: 2, 3" in errs
    assert "2: looks fine" in errs   # neither ok nor a fix
    assert "#9" in errs              # no such item
    assert "#1" in errs              # both ok and a fix


def test_cli_sentences(tmp_path):
    from lib.steps.check import cli
    d = tmp_path / "dump.json"
    d.write_text(json.dumps(ok_issue(n_sections=1, per=2)))
    s = tmp_path / "sentences.txt"
    s.write_text("1: ok\n")
    r = CliRunner().invoke(cli, ["--dump", str(d), "--sentences", str(s)])
    assert r.exit_code == 1 and "missing: 2" in r.output
    s.write_text('1: ok\n2: "Joke 2" → "Gag 2" (x)\n')
    r = CliRunner().invoke(cli, ["--dump", str(d), "--sentences", str(s)])
    assert r.exit_code == 0 and "2/2 items covered, 1 with a fix" in r.output
