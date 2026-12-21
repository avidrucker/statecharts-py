"""Regression tests for #43 — the SCXML loader must reject a DTD internal subset.

Graduated from the SCP-C-059 Claim test (code-review finding §3.2). Keeps its Claim ID in the
docstring for verify-claims ledger parity.

SAFETY (ticket #43, core requirement): the payload below is deliberately bounded — 4 entity
levels, ~10 KB total expansion. It must NOT be deepened. These tests run RED before the guard
exists, and RED means `load_string` really does parse and expand the payload; an unbounded
"billion laughs" here would amplify for real and can OOM the machine running the suite. The
guard fires on the *presence* of the DOCTYPE, before expansion, so a shallow entity proves
rejection exactly as well as a deep one.
"""

BOUNDED_ENTITY_DOC = (
    '<?xml version="1.0"?>\n'
    "<!DOCTYPE scxml [\n"
    ' <!ENTITY a "aaaaaaaaaa">\n'
    ' <!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">\n'
    ' <!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">\n'
    ' <!ENTITY d "&c;&c;&c;&c;&c;&c;&c;&c;&c;&c;">\n'
    "]>\n"
    '<scxml xmlns="http://www.w3.org/2005/07/scxml" version="1.0" initial="s">\n'
    '  <state id="s"><onentry><log expr="&d;"/></onentry></state>\n'
    "</scxml>"
)


def test_scp_c_059_loader_rejects_internal_entity_dtd():
    """
    Rule: #43: load_string MUST reject a document with a DTD internal subset, raising
      InsecureDocument before any entity is expanded.
    Given: an SCXML document whose DOCTYPE nests 4 levels of entities (10 KB when expanded;
      kept small on purpose, because without the guard it is really expanded).
    When: load_string parses it.
    Then: InsecureDocument is raised.
    Kind: regression
    Catches: a loader that expands entities ("billion laughs"; claim SCP-C-059).
    """
    from statecharts.scxml.loader import InsecureDocument, load_string

    try:
        load_string(BOUNDED_ENTITY_DOC)
    except InsecureDocument:
        return
    raise AssertionError(
        "loader accepted a document with a DTD internal subset (billion-laughs exposure)"
    )


def test_loader_accepts_prolog_without_doctype():
    """
    Rule: #43: the DOCTYPE guard MUST accept every prolog without a DOCTYPE: an XML
      declaration, a comment (even one that mentions <!DOCTYPE), a processing instruction.
    Given: a document with those three before <scxml>.
    When: load_string parses it.
    Then: it returns the chart (root id "scxml") with binding "early".
    Kind: regression
    Catches: a guard that rejects valid SCXML, such as one that matches the text "<!DOCTYPE"
      anywhere in the prolog.
    """
    from statecharts.scxml.loader import load_string

    doc = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<!-- a comment, which may itself mention <!DOCTYPE without being one -->\n"
        '<?pi-target some instruction?>\n'
        '<scxml xmlns="http://www.w3.org/2005/07/scxml" version="1.0" initial="s">\n'
        '  <state id="s"/>\n'
        "</scxml>"
    )
    root, meta = load_string(doc)
    assert root.id == "scxml"
    assert meta["binding"] == "early"
