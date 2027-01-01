"""Bundled parser drift is explicit, even without an upstream checkout."""
import hashlib
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def bundled():
    header, source = (ROOT / 'dashboard/mobile/conversation_markdown.js').read_bytes().split(b'\n', 1)
    assert header == (b'// Source: gyroid-eth/orrery bridge/conversation_markdown.js @ 5dd166ab '
                      b'(Apache License 2.0 with the Commons Clause License Condition v1.0). '
                      b'Reviewed Orrery #442 Intelligent UI fence-hook overlay.')
    return source


def reverse_intelligent_ui_overlay(source):
    def once(data, new, old):
        assert data.count(new) == 1
        return data.replace(new, old, 1)

    start = b'  // Reader-only Intelligent UI projection. Every attempt shares one budget\n'
    end = b'  // `tight`: a list item without blank lines; its text needs no paragraph.\n'
    assert source.count(start) == source.count(end) == 1
    a, b = source.index(start), source.index(end)
    assert a < b
    assert hashlib.sha256(source[a:b]).hexdigest() == '2e88195cc87c091d6811f9e438723f0ff3f5c9c3a7cb2ba5079e471c0c2c3659'
    source = source[:a] + source[b:]
    source = once(source, b'copyText=text,literal=false){\n', b'copyText=text){\n')
    source = once(source, b'if(literal)code.textContent=text;else renderText(text,code);',
                  b'renderText(text,code);')
    source = once(source, b"m.language.slice(0,40),copyValue,m.info==='orrery-ui');",
                  b"m.language.slice(0,40),copyValue);")
    source = once(source,
                  b'  function blocks(lines,host,depth,tight=false,options={},uiBudget=null){\n',
                  b'  function blocks(lines,host,depth,tight=false,options={}){\n')
    source = once(source,
                  b'        const widget=depth===0?intelligentFence(m.info,value,closed,host,uiBudget):null;\n'
                  b'        if(widget){host.appendChild(widget);continue;}\n',
                  b'')
    return once(source,
                b'    const uiBudget=options.intelligentUI===true&&!options.obsidian?{blocks:0,bytes:0}:null;\n'
                b'    blocks(options.obsidian?stripObsidianComments(body):body,host,0,false,options,uiBudget);\n',
                b'    blocks(options.obsidian?stripObsidianComments(body):body,host,0,false,options);\n')


def test_bundled_parser_has_the_reviewed_upstream_digest():
    source = bundled()
    assert hashlib.sha256(source).hexdigest() == '60ac2d7ff7cb125266989a7bd00a815c2d9f3e7b16d958f5dcb5a7c276b405df'
    assert hashlib.sha256(reverse_intelligent_ui_overlay(source)).hexdigest() == 'acacd8c2449fe03063961cb70704ae0aa1dea1b1d0a4e7622c97412eef971dfe'


def test_bundled_parser_matches_upstream_byte_for_byte():
    source = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if not source or not Path(source).is_file():
        pytest.skip('ORRERY_MARKDOWN_SOURCE is not available')
    assert reverse_intelligent_ui_overlay(bundled()) == Path(source).read_bytes()


@pytest.mark.parametrize('name,blob,digest',[
    ('conversation_document.js','ef45204268b738d38ef30e1fc82ff750927cf0e6',
     '41f9708f94eb3c176bd65b1e0e15bcce6438d6916247e0715c317acb0017f08f'),
    ('conversation_document_quote.js','6492f9b037577d9f3ca7fe3278dd1b7c1f57d295',
     '4f9bec8202957716da5c6077fdc189d6a0e5df156b3c58ae4026c5636cf9c3ea'),
    ('conversation_find.js','547e2f4bc9ae2b8ebfe4f54810aebe6fac06f122',
     '6211327cb621fddf9621d0546e5e6ca51ea317b59a5ebd3527a342413886d591'),
    ('conversation_find.css','8bd234fe1d32ec50a714cdc7389ef83b52177409',
     '751841d77771946696c0f8042176b0c6c3b2170b9fdf02d391ae00f2a801d63f'),
])
def test_bundled_document_helper_matches_the_reviewed_source(name,blob,digest):
    header, source = (ROOT / 'dashboard/mobile' / name).read_bytes().split(b'\n', 1)
    assert header[3:].startswith(f'Source: gyroid-eth/orrery bridge/{name} @ blob {blob} '.encode())
    assert hashlib.sha256(source).hexdigest() == digest
    upstream = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if upstream:
        helper = Path(upstream).with_name(name)
        if helper.is_file():
            # The two platform-specific variants are pinned independently.
            upstream_digest = {
                'conversation_document.js': 'fc32171cb29fc47b221884fd6a58ce12fbd08d9abe4b6757c1c687bcf17a200c',
                'conversation_find.css': 'dc913a2c953279474869850641a8177b1287190a0508b59559b93d291344e78e',
            }.get(name, digest)
            assert hashlib.sha256(helper.read_bytes()).hexdigest() == upstream_digest
