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
    assert hashlib.sha256(source[a:b]).hexdigest() == '167d0b3174c2754aa60acdfb5e7f1038a60f9e5a110a3fb5a61164b82ad77c4e'
    source = source[:a] + source[b:]
    source = once(source, b'copyText=text,literal=false){\n', b'copyText=text){\n')
    source = once(source, b'if(literal)code.textContent=text;else renderText(text,code);',
                  b'renderText(text,code);')
    source = once(source, b"m.language.slice(0,40),copyValue,m.language==='orrery-ui');",
                  b"m.language.slice(0,40),copyValue);")
    source = once(source,
                  b'  function blocks(lines,host,depth,tight=false,options={},uiBudget=null){\n',
                  b'  function blocks(lines,host,depth,tight=false,options={}){\n')
    source = once(source,
                  b'        const widget=depth===0?intelligentFence(m.info,value,closed,host,uiBudget):null;\n'
                  b'        if(widget){host.appendChild(widget);continue;}\n',
                  b'')
    return once(source,
                b'    const limit=options.intelligentUIWidgetLimit===undefined?4:options.intelligentUIWidgetLimit;\n'
                b'    const uiBudget=options.intelligentUI===true&&!options.obsidian&&Number.isSafeInteger(limit)&&limit>=1&&limit<=4?\n'
                b'      {blocks:0,bytes:0,widgets:0,limit}:null;\n'
                b'    blocks(options.obsidian?stripObsidianComments(body):body,host,0,false,options,uiBudget);\n',
                b'    blocks(options.obsidian?stripObsidianComments(body):body,host,0,false,options);\n')


def test_bundled_parser_has_the_reviewed_upstream_digest():
    source = bundled()
    assert hashlib.sha256(source).hexdigest() == 'd15f1ec272730e0c20cd7a1520e5f885c013d58c9f635f49ae321f46e75682f4'
    assert hashlib.sha256(reverse_intelligent_ui_overlay(source)).hexdigest() == 'acacd8c2449fe03063961cb70704ae0aa1dea1b1d0a4e7622c97412eef971dfe'


def test_bundled_parser_matches_upstream_byte_for_byte():
    source = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if not source or not Path(source).is_file():
        pytest.skip('ORRERY_MARKDOWN_SOURCE is not available')
    assert reverse_intelligent_ui_overlay(bundled()) == Path(source).read_bytes()


def reverse_find_query_overlay(source):
    edits = (
        (b"      get open(){return open;},get searching(){return queryActive;},\n      dispose(){stopLooking();open=false;words='';syncQueryActivity(true);clearMarks();box.remove();}});\n",
         b"      get open(){return open;},dispose(){stopLooking();clearMarks();box.remove();}});\n"),
        (b"      stopLooking();open=false;words='';hits=[];result=wide=null;input.value='';box.classList.remove('open');syncQueryActivity();\n",
         b"      stopLooking();open=false;words='';hits=[];result=wide=null;input.value='';box.classList.remove('open');\n"),
        (b"      open=true;box.classList.add('open');input.hidden=get('count').hidden=get('close').hidden=false;syncQueryActivity();paint();\n",
         b"      open=true;box.classList.add('open');input.hidden=get('count').hidden=get('close').hidden=false;paint();\n"),
        (b"      stopLooking();words=next;syncQueryActivity();\n",
         b"      stopLooking();words=next;\n"),
        (b"      stopLooking();show();input.value=asked.words;words=fold(asked.words);syncQueryActivity();\n",
         b"      stopLooking();show();input.value=asked.words;words=fold(asked.words);\n"),
        (b"        leave=null;stopLooking();({hits,result,wide,words,origin}=saved);current=null;input.value=saved.value;syncQueryActivity();back();\n",
         b"        leave=null;stopLooking();({hits,result,wide,words,origin}=saved);current=null;input.value=saved.value;back();\n"),
        (b"    function clearMarks(){for(const [name,range] of mine)highlight(name)?.delete(range);mine=[];ticks.replaceChildren();}\n    let queryActive=false;\n    // Reader projections may temporarily restore the raw source before\n    // searching. Do not expose search words or change search requests.\n    function syncQueryActivity(disposed=false){\n      const active=open&&Boolean(words);\n      if(active===queryActive)return;\n      queryActive=active;\n      if(typeof onQueryActiveChange!=='function')return;\n      clearMarks();\n      // Keep Find usable even if an optional local projection cannot refresh.\n      try{onQueryActiveChange(active,{disposed});}catch(_){}\n    }\n",
         b"    function clearMarks(){for(const [name,range] of mine)highlight(name)?.delete(range);mine=[];ticks.replaceChildren();}\n"),
        (b"  function mount({touch=false,key=child=>child.dataset.eventId,thread,rows,scroll,agent,search,searchAll=null,here=()=>'',openHit=null,leave=null,row,reveal,place,restore,renderAvatar,onQueryActiveChange=null}){\n",
         b"  function mount({touch=false,key=child=>child.dataset.eventId,thread,rows,scroll,agent,search,searchAll=null,here=()=>'',openHit=null,leave=null,row,reveal,place,restore,renderAvatar}){\n"),
        (b"      node.parentElement.closest('.conversation-byline,.conversation-speaker,button:not(.conversation-find-hit),[data-orrery-intelligent-ui],[data-orrery-intelligent-ui-source][hidden]')?NodeFilter.FILTER_REJECT:NodeFilter.FILTER_ACCEPT});\n",
         b"      node.parentElement.closest('.conversation-byline,.conversation-speaker,button:not(.conversation-find-hit)')?NodeFilter.FILTER_REJECT:NodeFilter.FILTER_ACCEPT});\n"),
    )
    for new, old in edits:
        assert source.count(new) == 1
        source = source.replace(new, old, 1)
    return source


@pytest.mark.parametrize('name,blob,digest',[
    ('conversation_document.js','ef45204268b738d38ef30e1fc82ff750927cf0e6',
     '41f9708f94eb3c176bd65b1e0e15bcce6438d6916247e0715c317acb0017f08f'),
    ('conversation_document_quote.js','6492f9b037577d9f3ca7fe3278dd1b7c1f57d295',
     '4f9bec8202957716da5c6077fdc189d6a0e5df156b3c58ae4026c5636cf9c3ea'),
    ('conversation_find.js','547e2f4bc9ae2b8ebfe4f54810aebe6fac06f122',
     'df47eab0465bca7160198ad44536d97adbd77b4fdab8c495ecf0c9b0552e7a0e'),
    ('conversation_find.css','8bd234fe1d32ec50a714cdc7389ef83b52177409',
     '751841d77771946696c0f8042176b0c6c3b2170b9fdf02d391ae00f2a801d63f'),
])
def test_bundled_document_helper_matches_the_reviewed_source(name,blob,digest):
    header, source = (ROOT / 'dashboard/mobile' / name).read_bytes().split(b'\n', 1)
    assert header[3:].startswith(f'Source: gyroid-eth/orrery bridge/{name} @ blob {blob} '.encode())
    assert hashlib.sha256(source).hexdigest() == digest
    original_find = reverse_find_query_overlay(source) if name == 'conversation_find.js' else None
    if original_find is not None:
        assert hashlib.sha256(original_find).hexdigest() == '6211327cb621fddf9621d0546e5e6ca51ea317b59a5ebd3527a342413886d591'
    upstream = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if upstream:
        helper = Path(upstream).with_name(name)
        if helper.is_file():
            if original_find is not None:
                assert original_find == helper.read_bytes()
                return
            # The two platform-specific variants are pinned independently.
            upstream_digest = {
                'conversation_document.js': 'fc32171cb29fc47b221884fd6a58ce12fbd08d9abe4b6757c1c687bcf17a200c',
                'conversation_find.css': 'dc913a2c953279474869850641a8177b1287190a0508b59559b93d291344e78e',
            }.get(name, digest)
            assert hashlib.sha256(helper.read_bytes()).hexdigest() == upstream_digest
