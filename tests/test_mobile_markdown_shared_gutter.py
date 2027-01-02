"""Markdown selection and saved notes share one stable gutter on narrow Reader."""
import pytest

from mobile_reader_browser import phone  # noqa: F401
from test_mobile_reference_reply import document_fixture, open_document, select_document


BODY = ('A short passage for a saved comment.\n\n' +
        'A longer paragraph wraps at the available phone width. ' * 9 +
        '\n\n| Heading | Value |\n| --- | --- |\n| alpha | beta |\n\n' +
        'Closing details keep the preview scrollable. ' * 16)


def layout(js):
    return js("""(()=>{
      const view=document.querySelector('.conversation-preview-body');
      const doc=view.querySelector('.conversation-preview-markdown');
      const p=doc.querySelector('p'), box=p.getBoundingClientRect(), body=view.getBoundingClientRect();
      const marks=doc.querySelector(':scope > .doc-comment-marks').getBoundingClientRect();
      return {bodyPadding:parseFloat(getComputedStyle(view).paddingInlineEnd),
        docPadding:parseFloat(getComputedStyle(doc).paddingRight), p:[box.left,box.top,box.width,box.height],
        marksRight:marks.right,viewRight:body.right,scroll:view.scrollTop};
    })()""")


def select_first(js, wait):
    select_document(js)
    wait("!!document.querySelector('.document-quote-button:not([hidden])')&&!!document.querySelector('.doc-comment-trigger:not([hidden])')&&!!document.querySelector('.read-selection')")


def save_pin(js, wait):
    js("document.querySelector('.doc-comment-trigger').click()")
    wait("!!document.querySelector('.doc-comment-popover:not([hidden]) .doc-comment-input')")
    js("""const input=document.querySelector('.doc-comment-input');input.value='Keep this fixture note';
       input.dispatchEvent(new Event('input',{bubbles:true}));
       document.querySelector('.doc-comment-popover .doc-comment-act.is-primary').click()""")
    wait("!!document.querySelector('.doc-comment-tag')&&document.querySelector('.doc-comment-popover').hidden")
    js("document.querySelector('.conversation-preview-body').scrollTop=0;getSelection().removeAllRanges()")
    wait("document.querySelector('.document-quote-button').hidden")


@pytest.mark.parametrize('phone', [(320, 844), (390, 844), (402, 844), (820, 1180)], indirect=True, ids=['phone0','phone1','phone2','phone3'])
def test_markdown_gutter_is_not_added_twice_and_selection_keeps_layout(phone):
    _, js, wait, state = phone
    document_fixture(phone,text=BODY)
    open_document(js,wait)
    wait("!!document.querySelector('.conversation-preview-markdown > .doc-comment-marks')"
         " && getComputedStyle(document.querySelector('.conversation-preview-markdown > .doc-comment-marks')).position==='absolute'"
         " && !!document.querySelector('link[data-doc-comments-css]')?.sheet")
    assert js("CSS.supports('selector(:dir(ltr))') && document.querySelector('.conversation-preview-body.can-quote').matches(':dir(ltr)')") is True
    narrow=js("matchMedia('(max-width:600px)').matches")
    before=layout(js)
    assert before['bodyPadding'] == 52
    assert before['docPadding'] == (0 if narrow else 48)
    if narrow:
        assert before['marksRight'] <= before['viewRight'] + 1
        assert before['marksRight'] >= before['viewRight'] - 18  # scrollbar/border
    assert js("!!document.querySelector('.conversation-preview-markdown table')")
    select_first(js,wait)
    after=layout(js)
    assert after['p'] == pytest.approx(before['p'],abs=1)
    assert after['scroll'] == before['scroll']
    save_pin(js,wait)
    pinned=layout(js)
    assert pinned['docPadding'] == before['docPadding']
    assert pinned['p'] == pytest.approx(before['p'],abs=1)
    select_first(js,wait)
    if narrow:
        assert js("""(()=>{
          const nodes=[...document.querySelectorAll('.document-quote-button:not([hidden]),.doc-comment-trigger:not([hidden]),.read-selection,.doc-comment-tag')];
          const area=document.querySelector('.conversation-preview-body').getBoundingClientRect();
          const selection=[...getSelection().getRangeAt(0).getClientRects()];
          const boxes=nodes.map(n=>n.getBoundingClientRect());
          const overlap=(a,b)=>a.left<b.right&&a.right>b.left&&a.top<b.bottom&&a.bottom>b.top;
          return nodes.length===4&&boxes.every((b,i)=>b.width>0&&b.height>0&&b.left>=area.left-1&&
            b.right<=area.right+1&&b.top>=area.top-1&&b.bottom<=area.bottom+1&&
            !boxes.slice(i+1).some(other=>overlap(b,other))&&
            !selection.some(r=>overlap(b,r))&&
            nodes[i].contains(document.elementFromPoint(b.left+b.width/2,b.top+b.height/2)));
        })()""")
    js("getSelection().removeAllRanges();document.querySelector('.doc-comment-tag').click()")
    wait("document.querySelector('.doc-comment-popover:not([hidden]) .doc-comment-input')?.value==='Keep this fixture note'")
    js("document.querySelector('.doc-comment-close-x').click()")
    assert not any(op in {'prepare','commit'} for op,_ in state['calls'])


def test_stale_markdown_pin_is_retained_in_notes_without_readding_the_gutter(phone):
    _, js, wait, state = phone
    document_fixture(phone,text=BODY)
    open_document(js,wait)
    wait("!!document.querySelector('.conversation-preview-markdown > .doc-comment-marks')"
         " && getComputedStyle(document.querySelector('.conversation-preview-markdown > .doc-comment-marks')).position==='absolute'"
         " && !!document.querySelector('link[data-doc-comments-css]')?.sheet")
    assert js("CSS.supports('selector(:dir(ltr))') && document.querySelector('.conversation-preview-body.can-quote').matches(':dir(ltr)')") is True
    select_first(js,wait)
    save_pin(js,wait)
    before=layout(js)
    # Remove the selected passage from the live document, not the saved note.
    state['file_preview']['text']=state['file_preview']['text'].replace('A short passage for a saved comment.','A completely different first paragraph.')
    js("document.querySelector('.conversation-preview').look()")
    wait("document.querySelector('.conversation-preview-markdown p').textContent==='A completely different first paragraph.'")
    wait("!document.querySelector('.doc-comment-tag')")
    after=layout(js)
    assert after['docPadding'] == before['docPadding']
    assert after['bodyPadding'] == before['bodyPadding']
    js("document.querySelector('.doc-comment-badge').click()")
    wait("document.querySelector('.doc-comment-edit')?.value==='Keep this fixture note'")
    assert not any(op in {'prepare','commit'} for op,_ in state['calls'])
