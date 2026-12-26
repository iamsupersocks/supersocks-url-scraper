"""Offline tests: tables and dates are kept, incomplete reads are not reported as ok."""

from __future__ import annotations

import time

import pytest

from supersocks_url_scraper import reader
from supersocks_url_scraper.html_content import merge_tables, next_page_url, prepare_markup, scan_page
from supersocks_url_scraper.reader import FetchedResource, read_url, to_markdown

P1 = "Le programme aide les communes qui rénovent leurs bâtiments, avec un suivi annuel et une aide versée en deux fois."
P2 = "Les dossiers sont étudiés par un comité local, puis la décision est envoyée à la mairie avec le calendrier des travaux."


def page(body: str, head: str = "<title>Aide à la rénovation des bâtiments</title>") -> str:
    return f"<!doctype html><html lang='fr'><head>{head}</head><body>{body}</body></html>"


@pytest.fixture
def read(monkeypatch: pytest.MonkeyPatch):
    def run(markup: str, *, url: str = "https://site.example/aide", method: str = "http", **kwargs):
        resource = FetchedResource(url, url, 200, markup.encode(), "text/html; charset=utf-8", {"x-fetch-method": method})
        monkeypatch.setattr(reader, "_fetch_with_pipeline", lambda *a, **k: resource)
        kwargs.setdefault("archive_fallback", False)
        return read_url(url, include_content=True, **kwargs)

    return run


@pytest.fixture
def article_extra() -> None:
    for module in ("lxml", "bs4", "trafilatura", "readability"):
        pytest.importorskip(module)


# --- tables -----------------------------------------------------------------

INCOME = """<table><caption>Plafonds de revenus</caption>
<thead><tr><th>Foyer</th><th colspan="2">Revenus</th></tr><tr><th></th><th>Modestes</th><th>Intermédiaires</th></tr></thead>
<tbody><tr><td>1 personne</td><td>17 363 €</td><td>22 259 €</td></tr><tr><td>2 personnes</td><td>25 393 €</td><td>32 553 €</td></tr></tbody></table>"""


@pytest.mark.usefixtures("article_extra")
def test_table_is_kept_in_place_with_its_headers(read) -> None:
    result = read(page(f"<main><h1>Aide</h1><p>{P1}</p>{INCOME}<p>{P2}</p></main>"))
    content = result["content"]
    assert "| Foyer | Revenus - Modestes | Revenus - Intermédiaires |" in content
    assert "| 2 personnes | 25 393 € | 32 553 € |" in content
    assert content.index(P1) < content.index("Plafonds de revenus") < content.index("17 363") < content.index(P2)
    assert result["status"] == "ok"


@pytest.mark.usefixtures("article_extra")
def test_fact_box_is_kept(read) -> None:
    box = """<table class="infobox"><tr><th colspan="2">Soleil SA</th></tr><tr><th>Création</th><td><time datetime="2005">2005</time></td></tr>
    <tr><th>SIREN</th><td>123 456 789</td></tr><tr><th>Effectif</th><td>491</td></tr></table>"""
    content = read(page(f"<main>{box}<p>{P1}</p><p>{P2}</p></main>"))["content"]
    assert "| Soleil SA |  |" in content
    assert "| Création | 2005 |" in content
    assert "| SIREN | 123 456 789 |" in content
    assert P2 in content


@pytest.mark.usefixtures("article_extra")
def test_fact_box_in_aside_is_appended(read) -> None:
    box = "<aside><table><tr><th>Puissance</th><td>12 MW</td></tr><tr><th>Commune</th><td>Aubagne</td></tr></table></aside>"
    content = read(page(f"<main><h1>Projet</h1><p>{P1}</p>{box}<p>{P2}</p></main>"))["content"]
    assert "| Puissance | 12 MW |" in content
    assert content.index(P2) < content.index("Puissance")


@pytest.mark.usefixtures("article_extra")
def test_definition_list_fact_box_is_kept(read) -> None:
    content = read(page(f"<main><h1>Fiche</h1><p>{P1}</p><dl><dt>SIREN</dt><dd>123456789</dd><dt>Effectif</dt><dd>491</dd></dl></main>"))["content"]
    assert "123456789" in content and "491" in content


@pytest.mark.usefixtures("article_extra")
def test_merged_cells_are_repeated_and_lists_stay_readable(read) -> None:
    table = """<table><tr><th>Centrale</th><th>Réacteur</th><th>Porteurs</th></tr>
    <tr><td rowspan="2">Belleville</td><td>B-1</td><td><ul><li>Région</li><li>Ville</li></ul></td></tr>
    <tr><td>B-2</td><td>12 m<sup>2</sup> a|b</td></tr></table>"""
    content = read(page(f"<main><p>{P1}</p>{table}<p>{P2}</p></main>"))["content"]
    assert "| Belleville | B-1 | Région; Ville |" in content
    assert "| Belleville | B-2 | 12 m2 a\\|b |" in content


@pytest.mark.usefixtures("article_extra")
def test_page_made_only_of_a_table_is_read(read) -> None:
    rows = "".join(f"<tr><td>Aide {i}</td><td>Région {i}</td><td>{i}0 000 €</td></tr>" for i in range(1, 9))
    result = read(page(f"<h1>Liste des aides</h1><table><thead><tr><th>Nom</th><th>Périmètre</th><th>Montant</th></tr></thead><tbody>{rows}</tbody></table>"))
    assert "| Nom | Périmètre | Montant |" in result["content"]
    assert "| Aide 8 | Région 8 | 80 000 € |" in result["content"]
    assert result["status"] == "ok"
    assert "Aide 1" in result["summary"] and "---" not in result["summary"]


@pytest.mark.usefixtures("article_extra")
def test_navigation_and_cookie_tables_are_not_added(read) -> None:
    noise = """<nav><table><tr><td>Accueil</td><td>Contact</td></tr></table></nav>
    <div id="cookie-banner"><table><tr><th>Traceur</th><th>Durée</th></tr><tr><td>_ga</td><td>13 mois</td></tr></table></div>
    <table class="navbox"><tr><th>Voir</th><td>Autres pages</td></tr></table>"""
    result = read(page(f"<main><p>{P1}</p><p>{P2}</p></main>{noise}"))
    assert "13 mois" not in result["content"] and "Autres pages" not in result["content"]
    assert result["status"] == "ok"


@pytest.mark.usefixtures("article_extra")
def test_summary_uses_sentences_not_table_rows(read) -> None:
    rows = "".join(f"<tr><td>aide aide aide</td><td>communes communes {i}</td></tr>" for i in range(60))
    result = read(page(f"<main><p>{P1}</p><p>{P2}</p><table><tr><th>A</th><th>B</th></tr>{rows}</table></main>"), length=300)
    assert "|" not in result["summary"]
    assert "comité local" in result["summary"]


def test_text_is_never_traded_for_a_table() -> None:
    reference = "Une phrase importante du texte. " * 4
    merged = merge_tables(reference, "zqkepttable000000zq", ["| a | b |\n| --- | --- |\n| 1 | 2 |"])
    assert merged.startswith(reference.strip()) and merged.endswith("| 1 | 2 |")


@pytest.mark.usefixtures("article_extra")
def test_page_without_table_or_date_reaches_the_extractor_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    original = reader._try_trafilatura
    monkeypatch.setattr(reader, "_try_trafilatura", lambda markup, url: seen.append(markup) or original(markup, url))
    markup = page(f"<article><h1>Titre</h1><p>{P1}</p><p>{P2}</p></article>")
    reader.extract_article(markup, "https://site.example/a")
    assert seen == [markup]


@pytest.mark.usefixtures("article_extra")
def test_definition_list_in_aside_is_kept(read) -> None:
    sheet = "<aside class='infobox'><dl><dt>SIREN</dt><dd>123456789</dd><dt>Effectif</dt><dd>491</dd></dl></aside>"
    content = read(page(f"<main><p>{P1}</p>{sheet}<p>{P2}</p></main>"))["content"]
    assert "| SIREN | 123456789 |" in content and "| Effectif | 491 |" in content


@pytest.mark.usefixtures("article_extra")
@pytest.mark.parametrize("wrap", ["<div style='display: none'>{}</div>", "<div hidden>{}</div>", "<template>{}</template>", "<noscript>{}</noscript>"])
def test_tables_the_reader_cannot_see_are_not_added(read, wrap: str) -> None:
    table = "<table><tr><th>Nom</th><th>Valeur</th></tr><tr><td>secret</td><td>42</td></tr></table>"
    assert "secret" not in read(page(f"<main><p>{P1}</p><p>{P2}</p></main>{wrap.format(table)}"))["content"]


@pytest.mark.usefixtures("article_extra")
def test_article_set_in_a_two_column_table_reads_as_text(read) -> None:
    result = read(page(f"<table><tr><td>Rubriques</td><td><h1>Aide</h1><p>{P1}</p><p>{P2}</p><p>{P1} Fin.</p></td></tr></table>"))
    assert "comité local" in result["content"] and "|" not in result["content"]
    assert "comité local" in result["summary"]


LONG = " ".join(f"Phrase {i} qui décrit une étape particulière du chantier." for i in range(40))


@pytest.mark.usefixtures("article_extra")
def test_table_with_headers_is_kept_even_with_a_very_long_cell(read) -> None:
    rows = "".join(f"<tr><td>Aide {i}</td><td>{i}0 000 €</td><td>{LONG if i == 3 else 'Courte.'}</td></tr>" for i in range(1, 8))
    content = read(page(f"<main><p>{P1}</p><p>{P2}</p><table><thead><tr><th>Aide</th><th>Montant</th><th>Description</th></tr></thead>{rows}</table></main>"))["content"]
    assert all(f"| Aide {i} | {i}0 000 €" in content for i in range(1, 8))


DELIBERATIONS = "".join(f"<tr><td><a href='/d{i}'>Délibération {i} du {i} mars 2026</a></td></tr>" for i in range(1, 20))
FRAMED = f"<tr><td>Budget voté</td><td>45 200 euros hors taxes</td><td>{LONG}</td></tr>"


@pytest.mark.usefixtures("article_extra")
@pytest.mark.parametrize("rows", [DELIBERATIONS, FRAMED])
def test_table_left_out_is_reported(read, monkeypatch: pytest.MonkeyPatch, rows: str) -> None:
    monkeypatch.setattr(reader, "_extract_text", lambda markup, url: reader.ArticleContent("Titre", f"{P1}\n{P2} Le 3 mars 2026, 12 du 5.", "test"))
    result = read(page(f"<main><p>{P1}</p><p>{P2}</p><table>{rows}</table></main>"))
    assert result["status"] == "ok"
    assert any("tables of the page were left out: 1" in warning for warning in result["warnings"])


@pytest.mark.usefixtures("article_extra")
@pytest.mark.parametrize(
    "table",
    [
        "<table><tr><td><a href='/a'>Chapitre précédent du guide</a></td><td><a href='/b'>Chapitre suivant du guide</a></td></tr></table>",
        "<nav><table><tr><td>Accueil du site de la commune</td></tr></table></nav>",
        "<table hidden><tr><td>Une valeur que personne ne voit</td></tr></table>",
    ],
)
def test_link_bars_and_hidden_tables_are_not_reported(read, table: str) -> None:
    result = read(page(f"<main><p>{P1}</p><p>{P2}</p></main>{table}"))
    assert not any("incomplete read" in warning for warning in result["warnings"])


@pytest.mark.usefixtures("article_extra")
@pytest.mark.parametrize(
    "wrap",
    [
        "<article class='post category-juridique tag-rgpd'>{}</article>",
        "<div id='page' class='site cookies-not-set'><h1>Aide</h1>{}</div>",
        "<main><h1>Politique de cookies</h1><div class='cookie-policy'>{}</div></main>",
        "<header><h1>Cookies</h1></header><div class='cookie-policy'>{}</div>",
        "<div id='contenu'><h1>Données personnelles</h1><section id='rgpd-durees'><h2>Durées</h2>{}</section></div>",
        "<div class='cookie-policy'><h1>Cookies</h1><div class='cookie-table'>{}</div></div>",
        "<div id='page' class='site cookies-not-set cookie-bar-visible'><h2>Aide</h2>{}</div>",
        "<div class='consentement'>{}</div>",
        "<div class='cookie-notice'>{}</div>",
        "<main><section id='cookie-notice'>{}</section></main>",
        "<div class='cookie-notice'><main>{}</main></div>",
        "<article>{}</article>",
    ],
)
def test_table_is_kept_when_only_a_class_name_looks_like_a_banner(read, wrap: str) -> None:
    result = read(page(wrap.format(f"<p>{P1}</p><p>{P2}</p>{INCOME}")))
    assert "| 1 personne | 17 363 € | 22 259 € |" in result["content"]


@pytest.mark.usefixtures("article_extra")
@pytest.mark.parametrize(
    "wrap",
    [
        "<main><article><h1>Extension</h1><section id='cookie-banner'><h2>Cookie banner</h2>{}</section></article></main>",
        "<div role='main'><section id='cookie-banner'><h2>Cookie banner</h2>{}</section></div>",
        "<main><h1>Titre</h1></main><div class='modal-body'>{}</div>",
        "<main><h1>Titre</h1></main><div class='tag-rgpd has-banner'>{}</div>",
        "<div role='main'><section id='cookies-bar'><h1>Cookies bar</h1>{}</section></div>",
        "<main><section id='onetrust-consent-sdk'><h2>OneTrust consent SDK</h2>{}</section></main>",
        "<div id='app' class='cookie-banner-visible'><main>{}</main></div>",
        "<main class='hero'><h1>Titre</h1></main><article class='post tag-rgpd-modal'>{}</article>",
        "<main id='app'></main><div class='cookie-policy'><h1>Cookies</h1>{}</div>",
        "<main><h1>Titre</h1></main></div><section id='rgpd-durees'><h2>Durées</h2>{}</section>",
    ],
)
def test_part_of_the_article_named_like_a_banner_keeps_its_table(read, wrap: str) -> None:
    result = read(page(wrap.format(f"<p>{P1}</p><p>{P2}</p>{INCOME}")))
    assert "| 1 personne | 17 363 € | 22 259 € |" in result["content"]


TRACKERS = "<table><tr><th>Traceur</th><th>Durée</th></tr><tr><td>_ga du site</td><td>13 mois au plus</td></tr></table>"


@pytest.mark.usefixtures("article_extra")
@pytest.mark.parametrize("name", ["id='cookie-banner'", "class='bandeau-cookies'", "class='cookieModal'", "id='gdpr-popup'"])
@pytest.mark.parametrize("wrap", ["{0}<main><h1>Aide</h1>{1}</main>", "<main><h1>Aide</h1>{1}</main>{0}"])
def test_consent_banner_apart_from_main_is_not_added(read, name: str, wrap: str) -> None:
    result = read(page(wrap.format(f"<div {name}><h2>Vos choix</h2>{TRACKERS}</div>", f"<p>{P1}</p><p>{P2}</p>")))
    assert "13 mois" not in result["content"]
    assert not any("incomplete read" in warning for warning in result["warnings"])


@pytest.mark.parametrize("name", ["onetrust-consent-sdk", "tarteaucitronRoot", "cookie-law-info-bar"])
def test_blocks_of_consent_tools_are_always_ignored(read, name: str) -> None:
    result = read(page(f"<h1>Aide</h1><p>{P1}</p><p>{P2}</p><div id='{name}'>{TRACKERS}</div>"))
    assert "13 mois" not in result["content"]
    assert not any("incomplete read" in warning for warning in result["warnings"])


def test_a_consent_tool_only_hides_its_own_block() -> None:
    table = "<table><tr><td>Effectif</td></tr></table>"
    assert scan_page(f"<div id='didomi-host'><p>Vos choix</p></div>{table}").table_text == ["Effectif"]
    assert scan_page(f"<section id='didomi-host'>{table}</section>").table_text == ["Effectif"]


def test_only_a_block_apart_from_the_article_is_a_banner() -> None:
    size = len(P1)
    assert scan_page(f"<div class='cookies-not-set'><h1></h1><p>{P1}</p></div>").visible == size
    assert scan_page(f"<main><div class='cookie-policy'><p>{P1}</p></div></main>").visible == size
    assert scan_page(f"<div class='cookie-banner'><p>{P2}</p></div><p>{P1}</p>").visible == size
    assert scan_page(f"<div class='cookie-choices'><p>{P2}</p></div><p>{P1}</p>").visible == size


def test_consent_names_do_not_hide_tables_from_the_completeness_checks() -> None:
    table = "<table><tr><td>Effectif</td></tr></table>"
    for name in ("cookies-not-set", "cookie-policy", "tag-rgpd", "consentement"):
        assert scan_page(f"<div class='{name}'>{table}</div>").table_text == ["Effectif"]
    assert scan_page(f"<body style='display:none'><p>{P1}</p>{table}").table_text == ["Effectif"]
    for wrap in ("<nav>{}</nav>", "<div hidden>{}</div>", "<aside class='widget-area'>{}</aside>", "<div id='didomi-host'>{}</div>"):
        assert scan_page(wrap.format(table)).table_text == []


def test_long_consent_text_is_not_a_missing_part(read) -> None:
    result = read(page(f"<h1>Horaires</h1><p>{P1}</p><div class='cookie-choices'>" + f"<div>{P2}</div>" * 30 + "</div>"))
    assert not any("small part" in warning for warning in result["warnings"])


@pytest.mark.usefixtures("article_extra")
def test_sortable_column_names_are_kept(read) -> None:
    table = "<table><tr><th><button>Commune</button></th><th><button>Montant</button></th></tr><tr><td>Aubas</td><td>12 €</td></tr></table>"
    assert "| Commune | Montant |" in read(page(f"<main><p>{P1}</p>{table}<p>{P2}</p></main>"))["content"]


WIDE = "<tr>" + "<td colspan=200></td>" * 300 + "<td>x</td></tr>"
HOSTILE_TABLES = {
    "colspan": "<table><tr><td colspan=999999999 rowspan=999999999>large</td><td>1</td></tr>" + "<tr><td>x</td><td>y</td></tr>" * 3000 + "</table>",
    "many colspans": f"<table>{WIDE}" + "<tr><td>x" * 4000 + "</table>",
    "wide and long": "<table><tr>" + "<td>x</td>" * 4000 + "</tr>" + "<tr><td>x" * 4000 + "</table>",
    "repeated text": "<table><tr>" + f"<td rowspan=60000 colspan=200>{'z' * 290}</td>" * 20 + "</tr>" + "<tr><td>x" * 4000 + "</table>",
    "header rows": "<table>" + "<tr><th>a</th><th>b</th></tr>" * 4000 + "<tr>" + "<td>x</td>" * 4000 + "</tr></table>",
    "frame": "<table><tr><td>" + "<table><tr><td>Fiche</td><td>12 MW</td></tr></table>" * 1500 + "</td></tr></table>",
}


@pytest.mark.usefixtures("article_extra")
@pytest.mark.parametrize("name", HOSTILE_TABLES)
def test_hostile_tables_stay_bounded_in_size_and_time(name: str) -> None:
    started = time.monotonic()
    prepared = prepare_markup(page(f"<main><p>{P1}</p>{HOSTILE_TABLES[name]}</main>"))
    assert prepared.tables and sum(map(len, prepared.tables)) < 3_000_000
    assert time.monotonic() - started < 3


@pytest.mark.usefixtures("article_extra")
@pytest.mark.parametrize(
    "body",
    [
        "<aside><dl><dt>a</dt>" + "<dd>b</dd>" * 100_000 + "</dl></aside>",
        "<table><tr><td>" * 80 + "mot " * 250_000 + "</td></tr></table>" * 80,
    ],
)
def test_time_follows_the_size_of_hostile_pages(body: str) -> None:
    started = time.monotonic()
    prepare_markup(page(body))
    scan_page(page(body))
    assert time.monotonic() - started < 3


# --- dates ------------------------------------------------------------------


@pytest.mark.usefixtures("article_extra")
def test_dates_in_text_and_lists_are_kept(read) -> None:
    items = "".join(
        f"<li><h3>Délibération numéro {i} portant sur le raccordement au réseau</h3><p>Date du document : <time datetime='2026-12-{i:02}'>{i:02}/12/2026</time></p></li>"
        for i in range(10, 16)
    )
    content = read(page(f"<main><h1>Délibérations</h1><p>Depuis <time datetime='2025-12'>décembre 2025</time>, {P1}</p><ul>{items}</ul></main>"))["content"]
    assert "Depuis décembre 2025, Le programme" in content
    assert all(f"{i:02}/12/2026" in content for i in range(10, 16))


@pytest.mark.usefixtures("article_extra")
def test_date_only_in_attribute_is_kept(read) -> None:
    content = read(page(f"<main><p>{P1}</p><p>Clôture des candidatures le <time datetime='2027-03-31'></time> à midi, sans délai.</p><p>{P2}</p></main>"))["content"]
    assert "2027-03-31" in content


@pytest.mark.parametrize(
    "extra",
    [
        '<meta property="article:published_time" content="2026-11-10T16:29:28Z">',
        '<script type="application/ld+json">{"@type":"NewsArticle","datePublished":"2026-11-10T16:29:28Z"}</script>',
        '<header><time datetime="2026-11-10T16:29:28Z" itemprop="datePublished">Publié le 10 novembre</time></header>',
        '<div class="entry-meta"><time class="entry-date published" datetime="2026-11-10T16:29:28Z">10 novembre</time><time class="updated" datetime="2026-12-01">1er</time></div>',
        '<div>Publié le <time datetime="2026-11-10T16:29:28Z">10 novembre 2026</time></div>',
        '<div class="wp-block-post-date"><time datetime="2026-11-10T16:29:28Z">10 novembre 2026</time></div>',
        '<script type="application/ld+json">[{"@type":"Article","datePublished":"2026-11-10"},{"@type":"NewsArticle","datePublished":"2026-11-10T16:29:28Z"}]</script>',
        '<script type="application/ld+json">{"@type":"NewsArticle","datePublished":"2026-11-10T16:29:28Z"}</script><div>À lire <time itemprop="datePublished" datetime="2019-05-05">2019</time></div>',
    ],
)
def test_declared_publication_date_is_returned(read, extra: str) -> None:
    result = read(page(f"{extra}<article><p>{P1}</p><p>{P2}</p></article>"))
    assert result["published_at"] == "2026-11-10T16:29:28Z"
    assert "Published: 2026-11-10" in to_markdown(result)


@pytest.mark.parametrize(
    "extra",
    [
        "<div class='comments'><time itemprop='datePublished' datetime='2019-01-01'>2019</time></div>",
        "<div class='card'><a href='/b'>Autre billet</a> <time itemprop='datePublished' datetime='2019-05-05'>2019</time></div>",
        "<ul class='wp-block-post-template'><li><div class='wp-block-post-date'><time datetime='2025-01-04'>4 janvier</time></div></li></ul>",
        "<p>Réunion publique le <time datetime='2026-03-03'>3 mars 2026</time>.</p>",
        "<time itemprop='datePublished' datetime='2026-01-01'>1</time><time itemprop='datePublished' datetime='2026-01-02'>2</time>",
        '<script type="application/ld+json">[{"@type":"BlogPosting","datePublished":"2026-01-01"},{"@type":"BlogPosting","datePublished":"2026-01-02"}]</script>',
    ],
)
def test_date_of_something_else_is_not_the_publication_date(read, extra: str) -> None:
    assert "published_at" not in read(page(f"<article><p>{P1}</p><p>{P2}</p></article>{extra}"))


def test_no_publication_date_means_no_field(read) -> None:
    assert "published_at" not in read(page(f"<p>{P1}</p><p>{P2}</p>"))


# --- incomplete reads -------------------------------------------------------

# "partial" is for reads that hold almost nothing; other gaps are warnings on an "ok" read.
APP = "<script src='/static/app.js'></script>"
NOSCRIPT = "We're sorry but this app doesn't work properly without JavaScript enabled. Please enable it to continue."
ALMOST_EMPTY = {
    "app root": f"<header><a href='/'>Catalogue</a></header><div id='root'></div>{APP}",
    "loading": f"<div id='root'><p>Chargement de l'application, merci de patienter…</p></div>{APP}",
    "loading in English": f"<app-root><div>Loading your workspace...</div></app-root>{APP}",
    "footer": f"<div id='app'></div><div class='footer'>© 2026 Ville d'Exemple - Tous droits réservés</div>{APP}",
    "noscript": f"<noscript><strong>{NOSCRIPT}</strong></noscript><div id='app'></div>{APP}",
    "written by script": "<h1>Citations</h1><a href='/login'>Connexion</a><script>document.write('<p>' + data[0] + '</p>')</script>",
}


@pytest.mark.parametrize("name", ALMOST_EMPTY)
def test_page_read_almost_empty_is_partial(read, name: str) -> None:
    result = read(page(ALMOST_EMPTY[name], head="<title>Portail</title>"))
    assert result["status"] == "partial"
    reasons = ("almost nothing was read", "no readable text", "title-only stub")
    assert any(reason in warning for warning in result["warnings"] for reason in reasons)


def test_long_title_alone_is_not_a_read(read) -> None:
    title = "Portail des démarches en ligne de la communauté de communes, services aux habitants et aux entreprises"
    for body in ("", "Chargement de l'application…", f"<h1>{title}</h1>", "<footer>© 2026 Val d'Exemple</footer>", "<button>Se connecter</button>"):
        result = read(page(f"<div id='root'>{body}</div>{APP}", head=f"<title>{title}</title>"))
        assert result["status"] == "partial", body


def test_very_short_page_with_a_script_is_partial_but_keeps_its_text(read) -> None:
    result = read(page(f"<h1>Avis</h1><p>Le bureau est fermé.</p>{APP}"))
    assert result["status"] == "partial"
    assert "Le bureau est fermé." in result["content"] and "Le bureau est fermé." in result["summary"]


def test_almost_empty_page_uses_the_browser_but_not_archives(read, monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://site.example/aide"
    empty = page(ALMOST_EMPTY["loading"])

    def browser_returns(markup: str) -> None:
        resource = FetchedResource(url, url, 200, markup.encode(), "text/html", {"x-fetch-method": "cloak"})
        monkeypatch.setattr(reader, "fetch_with_browser", lambda *a, **k: resource)

    monkeypatch.setattr(reader, "fetch_from_archives", lambda *a, **k: pytest.fail("no archive request expected"))
    browser_returns(page(f'<div id="root"><h1>Catalogue</h1><p>{P1}</p><p>{P2}</p></div>{APP}'))
    result = read(empty, browser_fallback=True, archive_fallback=True)
    assert (result["status"], result["fetch_method"]) == ("ok", "cloak")
    browser_returns(page(APP))
    result = read(empty, browser_fallback=True, archive_fallback=True)
    assert (result["status"], result["fetch_method"]) == ("partial", "http")
    assert "patienter" in result["content"]


def test_page_without_text_says_so(read) -> None:
    result = read(page("<main><img src='/plan.png'></main>", head=""))
    assert result["status"] == "partial"
    assert any("no readable text" in warning for warning in result["warnings"])


def test_small_part_of_visible_text_is_reported(read, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader, "_extract_text", lambda markup, url: reader.ArticleContent("Titre", P1, "test"))
    result = read(page("<main>" + f"<p>{P1}</p><p>{P2}</p>" * 20 + "</main>"))
    assert result["status"] == "ok"
    assert any("small part of the visible text" in warning for warning in result["warnings"])
    assert result["summary"] and result["content"] == P1


def test_a_few_words_of_a_long_page_are_partial(read, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader, "_extract_text", lambda markup, url: reader.ArticleContent("Titre", "Une seule ligne lue.", "test"))
    result = read(page("<main>" + f"<p>{P1}</p><p>{P2}</p>" * 20 + "</main>"))
    assert result["status"] == "partial"
    assert any("almost nothing was read" in warning for warning in result["warnings"])


def test_long_partial_read_is_reported_too(read, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader, "_extract_text", lambda markup, url: reader.ArticleContent("Titre", P1 * 35, "test"))
    result = read(page("<main>" + f"<p>{P1}</p><p>{P2}</p>" * 200 + "</main>"))
    assert len(result["content"]) > 3000
    assert any("small part of the visible text" in warning for warning in result["warnings"])


def test_unread_tables_are_reported_without_the_article_extra(read, monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def bare_import(name, *args, **kwargs):
        if name.split(".")[0] in {"lxml", "bs4", "trafilatura", "readability"}:
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", bare_import)
    result = read(page(f"<main><p>{P1}</p>{INCOME}<p>{P2}</p></main>"))
    assert result["status"] == "ok"
    assert any("tables of the page were not extracted" in warning for warning in result["warnings"])
    assert read(page(f"<main><p>{P1}</p><p>{P2}</p></main>"))["status"] == "ok"


ANALYTICS = """<script async src="https://stats.example/tag.js"></script>
<script>window.dataLayer = window.dataLayer || []; document.write('<script src="/x.js"><\\/script>');</script>"""


@pytest.mark.parametrize(
    "body",
    [
        "<h1>Domaine d'exemple</h1><p>Ce domaine sert d'exemple dans les documents.</p>",
        f"<h1>Horaires</h1><p>Ouvert du lundi au vendredi, de 9 h à 17 h, et le samedi matin de 9 h à midi, sauf en août.</p>{ANALYTICS}",
        f"<h1>Avis</h1><p>{P1}</p><noscript>JavaScript is required for the map.</noscript><script src='/c.js'></script>",
        f"<h1>Fermeture</h1><p>{P1}</p><div id='root'></div><script src='/chat.js'></script>",
        f"<h1>Horaires</h1><p>{P1}</p><select>" + "<option>Un pays de la liste</option>" * 200 + "</select><script src='/chat.js'></script>",
        f"<main><p>{P1}</p></main><dialog>" + f"<p>{P2}</p>" * 30 + "</dialog>",
        "<h1>Liens</h1><ul><li><a href='/a'>Guide des aides</a></li><li><a href='/b'>Annuaire</a></li></ul>",
        "<nav>" + "<a href='/x'>Une rubrique du site</a> " * 200 + f"</nav><main><p>{P1}</p></main><footer>" + "Mentions légales et adresse. " * 100 + "</footer>",
        f"<main><p>{P1}</p></main><section class='comments'>" + "<p>Un commentaire de lecteur sur cet article.</p>" * 60 + "</section>",
    ],
)
def test_short_but_complete_page_stays_ok(read, body: str) -> None:
    result = read(page(body))
    assert result["status"] == "ok", result["warnings"]
    assert not any("incomplete read" in warning for warning in result["warnings"])


def test_page_without_closing_head_is_read_like_any_other(read) -> None:
    body = f"<main>{f'<p>{P1}</p><p>{P2}</p>' * 10}</main><div id=app></div><script src=/b.js></script>"
    result = read(f"<!doctype html><html><head><title>Aide</title><body>{body}")
    assert result["status"] == "ok" and "Le programme aide" in result["summary"]
    assert not any("incomplete read" in warning for warning in result["warnings"])
    assert scan_page(f"<head><title>Aide</title><p>{P1}</p>").visible == len(P1)


# --- following pages --------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "href", "expected"),
    [
        ("https://a.example/", "/page/2/", "https://a.example/page/2/"),
        ("https://a.example/aides/?text=pv", "?text=pv&amp;page=2", "https://a.example/aides/?text=pv&page=2"),
        ("https://a.example/d.html", "/d.html?tx_solr%5Bpage%5D=2&amp;cHash=ab", "https://a.example/d.html?tx_solr%5Bpage%5D=2&cHash=ab"),
        ("https://a.example/l?page=3", "/l?page=4", "https://a.example/l?page=4"),
        ("https://a.example/l?page=3", "/l?page=2", None),
        ("https://a.example/doc/intro.html", "/doc/next-chapter.html", None),
        ("https://a.example/article", "/article/comment-page-2", None),
        ("https://a.example/article", "/other?page=2", None),
        ("https://a.example/l", "/l?page=1", None),
        ("https://blog.example/", "/?p=2", None),
    ],
)
def test_next_page_url(url: str, href: str, expected: str | None) -> None:
    assert next_page_url(scan_page(f'<a rel="next" href="{href}">Suite</a>').links, url) == expected


def test_next_page_when_numbering_starts_at_zero() -> None:
    links = '<a href="?page=0">1</a><a href="?page=1">2</a><a href="?page=2">3</a>'
    assert next_page_url(scan_page(links).links, "https://a.example/l") == "https://a.example/l?page=1"


def test_following_page_is_announced_without_changing_the_status(read) -> None:
    result = read(page(f"<main><p>{P1}</p><p>{P2}</p><a href='?page=2'>Suivant</a></main>"))
    assert result["status"] == "ok"
    assert any("more pages exist" in warning and "page=2" in warning for warning in result["warnings"])
