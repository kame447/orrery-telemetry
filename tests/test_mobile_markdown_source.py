"""Bundled parser drift is explicit, even without an upstream checkout."""
import hashlib
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def bundled():
    header, source = (ROOT / 'dashboard/mobile/conversation_markdown.js').read_bytes().split(b'\n', 1)
    assert header.startswith(b'// Source: gyroid-eth/orrery bridge/conversation_markdown.js @ fe38205 ')
    return source


def test_bundled_parser_has_the_reviewed_upstream_digest():
    assert hashlib.sha256(bundled()).hexdigest() == 'cb159d32ffe02592648d57bc6af140e69aa64f1a82f469964181a03647344f27'


def test_bundled_parser_matches_upstream_byte_for_byte():
    source = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if not source or not Path(source).is_file():
        pytest.skip('ORRERY_MARKDOWN_SOURCE is not available')
    assert bundled() == Path(source).read_bytes()


def test_bundled_document_helper_matches_the_reviewed_source():
    header, source = (ROOT / 'dashboard/mobile/conversation_document.js').read_bytes().split(b'\n', 1)
    assert header.startswith(b'// Source: gyroid-eth/orrery bridge/conversation_document.js @ blob 6705afcc8d70aabe4314dd6b8f808336d781e122 ')
    assert hashlib.sha256(source).hexdigest() == '829c7038a811fde8e09267c0f789e9fe3692d1265af47875b9f2e94fe3c16662'
    upstream = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if upstream:
        helper = Path(upstream).with_name('conversation_document.js')
        if helper.is_file():
            assert (header + b"\n" + source) == generator().vendor_document(helper.read_bytes())


def generator():
    import importlib.util
    script = ROOT / 'scripts/sync-reader-markdown.py'
    spec = importlib.util.spec_from_file_location('sync_reader_markdown', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_vendoring_generator_preserves_source_bytes_and_provenance():
    source = bundled()
    assert generator().vendor('fe38205' + '0' * 33, source) == (
        ROOT / 'dashboard/mobile/conversation_markdown.js').read_bytes()


def test_document_adapter_refuses_unreviewed_source_drift():
    module = generator()
    source = b"\n".join(desktop for desktop, _ in module._DOCUMENT_ADAPTER)
    assert module.adapt_document(source) == b"\n".join(mobile for _, mobile in module._DOCUMENT_ADAPTER)
    with pytest.raises(ValueError, match="no longer matches"):
        module.adapt_document(source.replace(b"document-quote-button", b"changed", 1))
