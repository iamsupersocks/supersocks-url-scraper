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
        "<time itemprop='datePublished' datetime='2026-01-01'>1</time><time itemprop='datePublished' datetime='2026-01-02'>2</time>",
        '<script type="application/ld+json">[{"@type":"BlogPosting","datePublished":"2026-01-01"},{"@type":"BlogPosting","datePublished":"2026-01-02"}]</script>',
    ],
)
def test_date_of_something_else_is_not_the_publication_date(read, extra: str) -> None:
    assert "published_at" not in read(page(f"<article><p>{P1}</p><p>{P2}</p></article>{extra}"))


def test_no_publication_date_means_no_field(read) -> None:
    assert "published_at" not in read(page(f"<p>{P1}</p><p>{P2}</p>"))


# --- incomplete reads -------------------------------------------------------

QUOTES = ", ".join(f'{{"text": "\\u201cUne citation qu\'on lit, assez longue pour compter comme une phrase numéro {i}.\\u201d"}}' for i in range(8))
JS_WRITES = f"""<div class="container"><h1>Citations</h1><a href="/login">Connexion</a></div>
<script src="/jquery.js"></script><script>var data = [{QUOTES}];
for (var i in data) {{ document.write("<div class='quote'><span>" + data[i]['text'] + "</span></div>"); }}</script>"""
JS_APP = """<header><a href="/">Catalogue</a></header><div id="root"></div><script src="/static/app.js"></script>"""
JS_NOSCRIPT = """<h1>Catalogue</h1><noscript>You need to enable JavaScript to run this app.</noscript><main></main><script src="/a.js"></script>"""


JS_LOADING = """<div id="root"><div class="spinner">Chargement en cours…</div></div><script src="/static/app.js"></script>"""
JS_COOKIES = """<div id="cookie-banner"><p>Nous utilisons des traceurs pour mesurer la fréquentation du site et pour vous proposer des contenus adaptés
à vos centres d'intérêt. Vous pouvez changer d'avis à tout moment depuis le bas de chaque page du site, sans aucune conséquence.</p></div>
<div id="app"></div><script src="/static/app.js"></script>"""
JS_FOOTER = """<div id="root"></div><script src="/static/app.js"></script><footer><p>Société anonyme au capital de 100 000 euros, dont le siège est
situé au 1 rue de la Paix. Directeur de la publication : la direction. Hébergement assuré en France par un prestataire certifié depuis 2019.</p></footer>"""


@pytest.mark.parametrize("body", [JS_WRITES, JS_APP, JS_NOSCRIPT, JS_LOADING, JS_COOKIES, JS_FOOTER])
def test_page_built_by_javascript_is_partial(read, body: str) -> None:
    result = read(page(body))
    assert result["status"] == "partial"
    assert any("JavaScript" in warning for warning in result["warnings"])


def test_javascript_page_uses_the_browser_but_not_archives(read, monkeypatch: pytest.MonkeyPatch) -> None:
    rendered = page(f'<div id="root"><h1>Catalogue</h1><p>{P1}</p><p>{P2}</p></div><script src="/static/app.js"></script>')
    url = "https://site.example/aide"
    browser = FetchedResource(url, url, 200, rendered.encode(), "text/html", {"x-fetch-method": "cloak"})
    monkeypatch.setattr(reader, "fetch_with_browser", lambda *a, **k: browser)
    monkeypatch.setattr(reader, "fetch_from_archives", lambda *a, **k: pytest.fail("no archive request expected"))
    result = read(page(JS_APP), browser_fallback=True, archive_fallback=True)
    assert (result["status"], result["fetch_method"]) == ("ok", "cloak")
    assert read(page(JS_APP), archive_fallback=True)["status"] == "partial"


def test_page_without_text_says_so(read) -> None:
    result = read(page("<main><img src='/plan.png'></main>", head=""))
    assert result["status"] == "partial"
    assert any("no readable text" in warning for warning in result["warnings"])


def test_small_part_of_visible_text_is_partial(read, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader, "_extract_text", lambda markup, url: reader.ArticleContent("Titre", P1, "test"))
    result = read(page("<main>" + f"<p>{P1}</p><p>{P2}</p>" * 20 + "</main>"))
    assert result["status"] == "partial"
    assert any("small part of the visible text" in warning for warning in result["warnings"])
    assert result["summary"] and result["content"] == P1


def test_long_partial_read_is_reported_too(read, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader, "_extract_text", lambda markup, url: reader.ArticleContent("Titre", P1 * 35, "test"))
    result = read(page("<main>" + f"<p>{P1}</p><p>{P2}</p>" * 200 + "</main>"))
    assert len(result["content"]) > 3000
    assert result["status"] == "partial"


def test_unread_tables_are_reported_without_the_article_extra(read, monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def bare_import(name, *args, **kwargs):
        if name.split(".")[0] in {"lxml", "bs4", "trafilatura", "readability"}:
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", bare_import)
    result = read(page(f"<main><p>{P1}</p>{INCOME}<p>{P2}</p></main>"))
    assert result["status"] == "partial"
    assert any("tables of the page were not extracted" in warning for warning in result["warnings"])
    assert read(page(f"<main><p>{P1}</p><p>{P2}</p></main>"))["status"] == "ok"


ANALYTICS = """<script async src="https://stats.example/tag.js"></script>
<script>window.dataLayer = window.dataLayer || []; document.write('<script src="/x.js"><\\/script>');</script>"""


@pytest.mark.parametrize(
    "body",
    [
        "<h1>Domaine d'exemple</h1><p>Ce domaine sert d'exemple dans les documents.</p>",
        f"<h1>Horaires</h1><p>Ouvert du lundi au vendredi, de 9 h à 17 h.</p>{ANALYTICS}",
        "<h1>Avis</h1><p>Le bureau est fermé.</p><noscript>Please enable JavaScript to view the comments.</noscript><script src='/c.js'></script>",
        "<h1>Avis</h1><p>Le bureau de la mairie est fermé jusqu'au lundi 4 janvier inclus.</p><noscript>JavaScript is required for the map.</noscript><script src='/c.js'></script>",
        "<h1>Fermeture</h1><p>La piscine municipale est fermée jusqu'au lundi 4 janvier 2027 inclus.</p><div id='root'></div><script src='/chat.js'></script>",
        "<h1>Horaires</h1><p>Ouvert de 9 h à 17 h</p><div id='app'></div><script src='/chat.js'></script><noscript>JavaScript is required.</noscript>",
        "<h1>Liens</h1><ul><li><a href='/a'>Guide des aides</a></li><li><a href='/b'>Annuaire</a></li></ul><div id='app'></div><script src='/chat.js'></script>",
        "<nav>" + "<a href='/x'>Une rubrique du site</a> " * 200 + f"</nav><main><p>{P1}</p></main><footer>" + "Mentions légales et adresse. " * 100 + "</footer>",
        f"<main><p>{P1}</p></main><section class='comments'>" + "<p>Un commentaire de lecteur sur cet article.</p>" * 60 + "</section>",
    ],
)
def test_short_but_complete_page_stays_ok(read, body: str) -> None:
    result = read(page(body))
    assert result["status"] == "ok", result["warnings"]
    assert not any("incomplete read" in warning for warning in result["warnings"])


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
