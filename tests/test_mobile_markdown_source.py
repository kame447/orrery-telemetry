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
                      b'Reviewed Core multiline inline-code comment protection overlay.')
    return source


def reverse_obsidian_code_overlay(source):
    start = b'    let fence=null,comment=null,codeEnd=null;\n'
    end = b'      if(!comment&&!fromCode){\n'
    assert source.count(start) == source.count(end) == 1
    a, b = source.index(start), source.index(end) + len(end)
    assert a < b
    assert hashlib.sha256(source[a:b]).hexdigest() == '7a06401634b75109947ea0adf4633b81b09063052cfd298a7da004e6eee94e71'
    source = source[:a] + (
        b'    let fence=null,comment=null;\n'
        b'    const visible=lines.map((line,row)=>{\n'
        b"      const prefix=/^(?: {0,3}> ?)*/.exec(line)[0],body=line.slice(prefix.length);\n"
        b'      if(!comment){\n'
    ) + source[b:]
    edits = (
        (b'      token.lastIndex=fromCode;\n', b'      token.lastIndex=0;\n'),
        (b'          else if(end<0&&(codeEnd=continuation(row,prefix,body,m[1],m.index)))break;\n', b''),
    )
    for new, old in edits:
        assert source.count(new) == 1
        source = source.replace(new, old, 1)
    return source


def test_bundled_parser_has_the_reviewed_upstream_digest():
    source = bundled()
    assert hashlib.sha256(source).hexdigest() == 'e7252c868316a2b488c362f629c36285a28f008829ae2e62ebca922f9d2914b8'
    assert hashlib.sha256(reverse_obsidian_code_overlay(source)).hexdigest() == 'acacd8c2449fe03063961cb70704ae0aa1dea1b1d0a4e7622c97412eef971dfe'


def test_bundled_parser_matches_upstream_byte_for_byte():
    source = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if not source or not Path(source).is_file():
        pytest.skip('ORRERY_MARKDOWN_SOURCE is not available')
    assert reverse_obsidian_code_overlay(bundled()) == Path(source).read_bytes()


def test_bundled_obsidian_multiline_code_keeps_only_literal_comments():
    import json
    import shutil
    import subprocess

    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    # Reuse the Core preview's synthetic DOM and the same seven fixtures.
    # The parser gets no process, network or document beyond this fake DOM.
    cases = [
        ('before `a\n%%literal%%\nb` after %%hidden%%', '<code>a\n%%literal%%\nb</code>', True),
        ('> `a\n> %%literal%%\n> b` after %%hidden%%', '<code>a\n%%literal%%\nb</code>', True),
        ('- `a\n  %%literal%%\n  b` after %%hidden%%', '<code>a\n%%literal%%\nb</code>', True),
        ('`open\n%%hidden%%\n\n# end`', '<h1 class="markdown-heading">end`</h1>', False),
        ('`open\n%%hidden%%\n# end`', '<h1 class="markdown-heading">end`</h1>', False),
        ('- `open\n  %%hidden%%\n- end`', '<li>end`</li>', False),
        ('> [!tip] `open\n> %%hidden%%\n> end`', '<p>end`</p>', False),
    ]
    dom = r"""
const esc=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
class Text{constructor(t){this.data=String(t);}get textContent(){return this.data;}html(){return esc(this.data);}}
class Element{
  constructor(tag){this.tag=tag;this.children=[];this.className='';this.dataset={};this.style={};this.attrs={};}
  appendChild(c){this.children.push(c);return c;}
  append(...c){c.forEach(x=>this.appendChild(x));}
  setAttribute(k,v){this.attrs[k]=String(v);}
  addEventListener(){}
  set textContent(t){this.children=[new Text(t)];}
  get childElementCount(){return this.children.filter(child=>child instanceof Element).length;}
  get textContent(){return this.children.map(c=>c.textContent).join('');}
  html(){
    const a=[];if(this.className)a.push(`class="${esc(this.className)}"`);
    for(const k of ['href','target','rel','title','start'])if(this[k]!==undefined&&this[k]!=='')a.push(`${k}="${esc(this[k])}"`);
    for(const [k,v] of Object.entries(this.dataset))a.push(`data-${k}="${esc(v)}"`);
    return `<${this.tag}${a.length?' '+a.join(' '):''}>`+this.children.map(c=>c.html()).join('')+`</${this.tag}>`;
  }
}
globalThis.document={createElement:t=>new Element(t),createElementNS:(_,t)=>new Element(t),createTextNode:t=>new Text(t)};
"""
    script = r"""
const vm=require('node:vm');
const cases=JSON.parse(process.argv[3]);
const ctx=vm.createContext({cases},{codeGeneration:{strings:false,wasm:false}});
vm.runInContext(process.argv[2],ctx,{timeout:1000});
vm.runInContext(process.argv[1],ctx,{timeout:1000});
const html=vm.runInContext("cases.map(([source])=>OrreryConversationMarkdown.renderDocument(source,new Element('div'),{obsidian:true}).html())",ctx,{timeout:1000});
console.log(JSON.stringify(html));
"""
    result = subprocess.run([node, '-e', script, bundled().decode('utf-8'), dom, json.dumps(cases)],
                            capture_output=True, text=True, check=True, timeout=10)
    values = json.loads(result.stdout)
    assert len(values) == len(cases)
    for html, (source, expected, keeps_after) in zip(values, cases):
        assert expected in html and 'hidden' not in html, source
        if keeps_after:
            assert 'after' in html, source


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
