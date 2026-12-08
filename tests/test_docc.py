"""Synthetic DocC render-node tests; no production archive or network calls."""

import json

import pytest
from lxml import html

from local_crawler import docc

URL = docc.DOCC_SCOPE + "swift.json"


def paragraph(text):
    return {"type": "paragraph", "inlineContent": [{"type": "text", "text": text}]}


def document(*blocks, **kwargs):
    root = {"schemaVersion": {"major": 0, "minor": 3, "patch": 0},
            "metadata": {"title": "Swift"},
            "identifier": {"url": "doc://com.apple.Swift/documentation/Swift", "interfaceLanguage": "swift"},
            "kind": "symbol", "primaryContentSections": [{"kind": "content", "content": list(blocks)}],
            "sections": [], "references": {}}
    root.update(kwargs)
    return json.dumps(root, ensure_ascii=False).encode()


def test_text_code_negation_numbers_and_declarations_remain_in_order():
    code = ['if count != 1_000 {', '    print("``` <tag>")', '}', '']
    result = docc.parse_docc(document(
        paragraph("Do not replace 1.00e-3 or ≤ 2."),
        {"type": "codeListing", "syntax": "swift", "code": code},
        paragraph("After code.")), URL)
    text = result["markdown"]
    assert "Do not replace 1.00e-3 or ≤ 2." in text
    assert "\n".join(code) in text
    assert "````swift\n" in text
    assert text.index("Do not") < text.index(code[0]) < text.index("After code")
    assert result["engine"] == "apple-docc"
    assert result["full_text"] is True


def test_parameters_declaration_tokens_preserved_exactly():
    declaration = 'func print(_ items: Any..., terminator: String = "\\n")'
    result = docc.parse_docc(document(primaryContentSections=[
        {"kind": "declarations", "declarations": [{"languages": ["swift"], "tokens": [
            {"kind": "keyword", "text": "func"}, {"kind": "text", "text": declaration[4:]}]}]},
        {"kind": "parameters", "parameters": [
            {"name": "items", "content": [paragraph("Zero or more; not exactly 1.")]},
            {"name": "terminator", "content": [paragraph("A newline.")]}]}]), URL)
    assert declaration in result["markdown"]
    assert result["markdown"].index("### items") < result["markdown"].index("### terminator")
    assert "Zero or more; not exactly 1." in result["markdown"]


def test_explicit_links_and_resource_provenance_no_identifier_url_guess():
    identifier = "doc://bundle/documentation/Swift/Thing"
    result = docc.parse_docc(document({"type": "paragraph", "inlineContent": [
        {"type": "reference", "identifier": identifier, "overridingTitle": "Not the default"},
        {"type": "reference", "identifier": "doc://bundle/NoURL"}]}, references={
            identifier: {"type": "topic", "title": "Thing", "url": "/documentation/swift/thing(_:a:)"},
            "doc://bundle/NoURL": {"type": "topic", "title": "No explicit URL"},
            "picture": {"type": "image", "variants": [{"url": "/images/image.png"}]} }), URL)
    assert "Not the default" in result["markdown"]
    assert "No explicit URL" in result["markdown"]
    assert len(result["links"]) == 1
    assert result["links"][0]["source_url"] == "/documentation/swift/thing(_:a:)"
    assert result["links"][0]["source_path"] == "references/" + identifier + "/url"
    assert result["resources"][0]["url"] == "https://developer.apple.com/images/image.png"
    assert result["full_text"] is False


def test_html_and_unsafe_reference_urls_are_inert():
    result = docc.parse_docc(document(paragraph('<script>not runnable & not removed</script>'),
        {"type": "paragraph", "inlineContent": [{"type": "reference", "identifier": "bad"}]},
        references={"bad": {"url": "javascript:alert(1)", "title": '<img src=x onerror="oops">'}}), URL)
    assert "<script>" not in result["markdown"]
    assert "&lt;script&gt;not runnable &amp; not removed&lt;/script&gt;" in result["markdown"]
    assert not result["links"]
    assert "javascript:" not in result["markdown"]
    assert result["quality"]["status"] == "limited"


def test_block_content_and_merged_table_html_preserve_cells():
    table = {"type": "table", "header": "row", "extendedData": {
        "0_0": {"colspan": 2, "rowspan": 1}, "0_1": {"colspan": 0, "rowspan": 1}},
        "rows": [[[paragraph("Merged <header>")], []],
                 [[paragraph("First"), paragraph("Do not merge paragraphs.")],
                  [{"type": "codeListing", "code": ["x < 2", "a & b"], "syntax": "swift"}]]]}
    result = docc.parse_docc(document(table), URL)
    text = result["markdown"]
    assert '<th colspan="2"><p>Merged &lt;header&gt;</p></th>' in text
    assert "<p>First</p><p>Do not merge paragraphs.</p>" in text
    assert "<pre><code>x &lt; 2\na &amp; b</code></pre>" in text
    assert text.count("<td>") == 2
    assert result["full_text"] is True


def test_authored_quotes_remain_literal_in_text_and_titles():
    prose = '''Don't replace "doesn't" or 'isn't'; <script> & stay text.'''
    safe = '''Don't replace "doesn't" or 'isn't'; &lt;script&gt; &amp; stay text.'''
    result = docc.parse_docc(document(
        paragraph(prose),
        {"type": "heading", "level": 2, "text": prose},
        {"type": "aside", "name": prose, "content": [paragraph(prose)]},
        {"type": "paragraph", "inlineContent": [{"type": "codeVoice", "code": prose},
            {"type": "reference", "identifier": "quoted"}]},
        metadata={"title": prose},
        references={"quoted": {"type": "topic", "title": prose,
            "url": '/documentation/swift/thing?value="quoted"&other=\'apostrophe\''}},
        topicSections=[{"title": prose, "identifiers": ["quoted"]}]), URL)
    text = result["markdown"]
    assert text.startswith("# " + safe + "\n")
    assert "## " + safe in text
    assert "> " + safe in text
    assert "<code>" + safe + "</code>" in text
    # Quotes remain literal in element text while href attribute quotes keep
    # their escaping. This must not create executable elements or attributes.
    tree = html.fragment_fromstring(text, create_parent="div")
    assert not tree.xpath(".//script")
    assert all(node.text == prose for node in tree.xpath(".//a"))
    assert 'value=&quot;quoted&quot;&amp;other=&#x27;apostrophe&#x27;' in text
    assert result["quality"]["model_reviewed"] is False


def test_table_quotes_and_html_text_are_preserved_and_code_bytes_match():
    prose = '''don't & doesn't "run" '<script>alert("no")</script>' '' '가'.'''
    code = ['print("don\'t & <script>")', "// doesn't change 'quotes' or 1.00e-3", '']
    table = {"type": "table", "header": "none", "rows": [[
        [paragraph(prose)], [{"type": "codeListing", "code": code, "syntax": "swift"}]]]}
    result = docc.parse_docc(document(table,
        {"type": "codeListing", "code": code, "syntax": "swift"}), URL)
    text = result["markdown"]
    tree = html.fragment_fromstring(text.split("</table>", 1)[0] + "</table>", create_parent="div")
    assert tree.xpath(".//td/p")[0].text == prose
    assert "don't" in text and "doesn't" in text and '"run"' in text
    assert "'&lt;script&gt;alert(\"no\")&lt;/script&gt;'" in text
    assert not tree.xpath(".//script")
    original = "\n".join(code).encode("utf-8")
    assert tree.xpath(".//pre/code")[0].text.encode("utf-8") == original
    assert original in text.encode("utf-8")


def test_unknown_nodes_and_sections_retain_all_values_and_lower_quality():
    result = docc.parse_docc(document(paragraph("Before"),
        {"type": "futureNode", "text": "Not 3; 2.", "values": ["z", "a"], "active": False},
        paragraph("After")), URL)
    text = result["markdown"]
    assert text.index("Before") < text.index('"futureNode"') < text.index("After")
    assert '"Not 3; 2."' in text
    assert text.index('"z"') < text.index('"a"')
    assert '"active": false' in text
    assert result["quality"]["status"] == "limited"
    assert result["full_text"] is False


@pytest.mark.parametrize("url", [
    "https://example.com/tutorials/data/documentation/swift.json",
    "http://developer.apple.com/tutorials/data/documentation/swift.json",
    "https://developer.apple.com:443/tutorials/data/documentation/swift.json",
    "https://user@developer.apple.com/tutorials/data/documentation/swift.json",
    "https://developer.apple.com/tutorials/data/index.json",
    "https://developer.apple.com/tutorials/data/documentation/swift.json?token=secret",
    "https://developer.apple.com/tutorials/data/documentation/swift.json#x",
    "https://developer.apple.com/tutorials/data/documentation/../login.json",
    "https://developer.apple.com/tutorials/data/documentation/%252e%252e/login.json",
    "https://developer.apple.com/tutorials/data/documentation/a%2f..%2flogin.json",
    "https://developer.apple.com/tutorials/data/documentation/.json",
    "https://developer.apple.com/tutorials/data/documentation/swift.json\n",
])
def test_strict_url_scope(url):
    assert not docc.is_docc_url(url)
    with pytest.raises(ValueError, match="docc_url_out_of_scope"):
        docc.parse_docc(document(paragraph("body")), url)


@pytest.mark.parametrize("value", [{"login": "required"}, [], {"data": "API"},
    {"metadata": {"title": "JSON is not DocC"}}, {"error": "unauthorized"}])
def test_general_json_and_auth_payloads_are_not_documents(value):
    with pytest.raises(ValueError, match="docc_invalid_render_node"):
        docc.parse_docc(json.dumps(value).encode(), URL)


def test_input_decode_duplicate_and_structure_limits(monkeypatch):
    with pytest.raises(ValueError, match="docc_invalid_json"):
        docc.parse_docc(b'\xff', URL)
    with pytest.raises(ValueError, match="docc_duplicate_key"):
        docc.parse_docc(b'{"metadata":1,"metadata":2}', URL)
    with pytest.raises(ValueError, match="docc_invalid_number"):
        docc.parse_docc(b'{"number":NaN}', URL)
    monkeypatch.setattr(docc, "MAX_INPUT_BYTES", 2)
    with pytest.raises(ValueError, match="docc_input_limit"):
        docc.parse_docc(b'{} ', URL)
    monkeypatch.setattr(docc, "MAX_INPUT_BYTES", 100_000)
    monkeypatch.setattr(docc, "MAX_DEPTH", 5)
    with pytest.raises(ValueError, match="docc_structure_limit"):
        docc.parse_docc(document(paragraph("body")), URL)


def test_node_and_output_caps(monkeypatch):
    monkeypatch.setattr(docc, "MAX_NODES", 10)
    with pytest.raises(ValueError, match="docc_structure_limit"):
        docc.parse_docc(document(paragraph("body")), URL)
    monkeypatch.setattr(docc, "MAX_NODES", 100_000)
    monkeypatch.setattr(docc, "MAX_OUTPUT_BYTES", 100)
    with pytest.raises(ValueError, match="docc_output_limit"):
        docc.parse_docc(document(paragraph("body" * 100)), URL)


def test_empty_body_unknown_schema_and_variant_patches_do_not_claim_full_text():
    result = docc.parse_docc(document(primaryContentSections=[], abstract=[{"type": "text", "text": "Preview."}],
        schemaVersion={"major": 99, "minor": 3}, variantOverrides=[{"patch": [{"op": "replace", "value": "must not execute"}]}]), URL)
    assert result["full_text"] is False
    assert "must not execute" not in result["markdown"]
    assert "docc_no_body_sections" in result["warnings"]
    assert "docc_unrecognized_schema_version" in result["warnings"]


@pytest.mark.parametrize("node", [
    {"type": {}},
    {"type": "paragraph", "inlineContent": [{"type": []}]},
    {"type": "codeListing", "code": "not lines"},
    {"type": "orderedList", "items": [None]},
    {"type": "image", "identifier": []},
    {"type": "heading", "level": {}, "text": "Still here"},
    {"type": "table", "rows": [[[paragraph("Covered text must remain")]]],
     "extendedData": {"0_0": {"colspan": 0}}},
])
def test_malformed_authored_nodes_are_bounded_partial_content(node):
    result = docc.parse_docc(document(node), URL)
    assert result["full_text"] is False
