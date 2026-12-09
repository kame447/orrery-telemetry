"""A receipt button left over from an earlier state must not query status again.

#638 restores a refused draft only while the receipt is unknown. A stale
"Check receipt" handler (an old DOM node) would otherwise re-run status() after
the receipt was already settled. The browser test of the full flow is in
test_mobile_reader_browser.py; this pins the two guards without a browser.
"""
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[1] / "dashboard/mobile/mobile.js").read_text(encoding="utf-8")


def test_status_runs_only_while_the_receipt_is_unknown():
    body = SOURCE[SOURCE.index("async function status(){"):]
    assert body.split("\n", 2)[1].lstrip().startswith(
        "if(phase!=='unknown'||!receipt||receipt.nativeQueue||operationController)return;")


def test_a_check_receipt_button_only_acts_for_the_receipt_it_was_drawn_for():
    assert ("{const shown=receipt;actions.append(action('Check receipt','terminal-primary',"
            "()=>{if(receipt===shown&&!shown?.nativeQueue&&phase==='unknown')status();}));}") in SOURCE
    assert ("{const shown=receipt;box.append(action('Check receipt','',"
            "()=>{if(receipt===shown&&!shown?.nativeQueue&&phase==='unknown')status();}));}") in SOURCE
