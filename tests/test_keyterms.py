"""The keyterms the cascade's speech-to-text is given: bounded, from the site's catalog only."""

from vagent.application.speech import (
    MAX_KEYTERM_WORDS,
    MAX_KEYTERMS,
    catalog_keyterms,
    keyterms_version,
)
from vagent.bootstrap import load_catalogs, load_sites


def test_keyterms_come_from_the_catalog_bounded_and_in_a_fixed_order() -> None:
    catalog = load_catalogs(load_sites())["demo-electronics"].catalog
    terms = catalog_keyterms(catalog)

    assert terms == catalog_keyterms(catalog)  # the same catalog, the same list and version
    assert len(terms) <= MAX_KEYTERMS and sum(len(t.split()) for t in terms) <= MAX_KEYTERM_WORDS
    assert len({t.casefold() for t in terms}) == len(terms)
    # Brands first, with the spelling shoppers use; never SKUs (nobody says them).
    assert terms[:2] == (catalog.brands[0].name, catalog.brands[0].aliases[0])
    assert not {p.id for p in catalog.products} & set(terms)
    assert len(keyterms_version(terms)) == 12 and keyterms_version(terms[1:]) != keyterms_version(
        terms
    )
