"""Read the MCP history through fixed HTTP routes on isolated loopback fixtures."""

from contextlib import closing
import http.client
import json
import sqlite3
from urllib.parse import urlencode

import pytest

from dashboard import mobile_relay, server
from _dashboard_http_fixture import install_offline_quotas, dashboard_http_fixture
from test_external_mcp_nodes import INSTANCE, OTHER_INSTANCE, record
from test_mobile_relay import serving


PROJECT = "/fixture/selected"
OWNER_HEADERS = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test'}
PATH = '/api/mail/node-history'
MOBILE_PATH = '/view/mail/node-history'


@pytest.fixture
def reader(tmp_path, monkeypatch):
    db = tmp_path / 'mail.sqlite3'
    with closing(sqlite3.connect(db)) as con, con:
        con.executescript("""
            CREATE TABLE mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT);
            CREATE TABLE projects (id INTEGER PRIMARY KEY,human_key TEXT);
            CREATE TABLE agents (id INTEGER PRIMARY KEY,project_id INTEGER,name TEXT,last_active_ts TEXT,retired_at TEXT);
            CREATE TABLE messages (id INTEGER PRIMARY KEY,project_id INTEGER,sender_id INTEGER, created_ts,
                                   subject TEXT,body_md TEXT,ack_required INTEGER,thread_id TEXT);
            CREATE TABLE message_recipients (message_id INTEGER,agent_id INTEGER,kind TEXT,read_ts,ack_ts,
                                             PRIMARY KEY (message_id,agent_id));
            CREATE TABLE notifications (message_id INTEGER,agent_id INTEGER,delivered_at TEXT);
            INSERT INTO projects VALUES (1,'/fixture/selected'),(2,'/fixture/other');
            INSERT INTO agents VALUES
                (1,1,'External','original activity','retirement'), (2,1,'Public','original activity',NULL),
                (3,1,'Blind','original activity',NULL),(4,2,'OtherProject','original activity',NULL),
                (5,1,'Third','original activity',NULL), (6,1,'OtherExternal','original activity',NULL);
        """)
        con.execute("INSERT INTO mail_instances VALUES(1,?)", (INSTANCE,))
        rows = [
            (1,1,1,1700000000123456,'sent','日本語'*30000,1,'same-thread'),
            (2,1,2,'2023-11-14T22:13:20.123456Z','received','received body',0,'same-thread'),
            (3,1,2,1700000000123456,'bcc only','hidden bcc body',0,'same-thread'),
            (4,1,2,1700000000123456,'third party','hidden third body',0,'same-thread'),
            (5,1,1,1700000000123456,'self','self body',0,'same-thread'),
            (6,2,1,1700000000123456,'cross-project','cross project body',0,'same-thread'),
            (7,1,1,1700000000123456,'deleted recipient','deleted recipient body',0,'same-thread'),
            (8,1,6,1700000000123456,'other target','other target body',0,'same-thread'),
        ]
        con.executemany("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?)", rows)
        con.executescript("""
            INSERT INTO message_recipients VALUES
                (1,2,'to',1700000000123456,NULL), (1,3,'bcc',NULL,NULL),
                (1,4,'cc',NULL,NULL), (1,5,'cc',NULL,1700000000123456),
                (2,1,'to',NULL,NULL), (3,1,'bcc',NULL,NULL), (3,5,'to',NULL,NULL),
                (4,5,'to',NULL,NULL), (5,1,'to',NULL,NULL), (6,4,'to',NULL,NULL),
                (7,999,'to',NULL,NULL),(8,2,'to',NULL,NULL);
            INSERT INTO notifications VALUES (1,2,'original notification');
            ALTER TABLE messages ADD COLUMN importance TEXT DEFAULT 'normal';
            ALTER TABLE messages ADD COLUMN topic TEXT;
        """)
    directory = tmp_path / 'external-mcp'
    record(directory,'approved')
    record(directory,'another-approved',agent=6)
    monkeypatch.setattr(server, 'DB_PATH', str(db))
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    monkeypatch.setattr(server, '_project_key', lambda: PROJECT)
    monkeypatch.setattr(server, '_INSTANCE_SCOPE', None)
    monkeypatch.setattr(server, 'GLOBAL_MODE', False)
    monkeypatch.setattr(server, 'FRESH_MODE', False)
    install_offline_quotas(server, monkeypatch=monkeypatch)
    return db


def get(port, path, headers=None):
    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=4)) as connection:
        connection.request('GET', path, headers=headers or {})
        r = connection.getresponse()
        return r.status, r.getheader('Cache-Control'), r.read()


def query(instance=INSTANCE, target=1, **kwargs):
    return '?' + urlencode(dict(mail_instance_id=instance, mail_agent_id=target, **kwargs))


def test_http_admission_visibility_keyset_and_no_mail_side_effects(reader, monkeypatch):
    def snapshot():
        with closing(sqlite3.connect(reader)) as con:
            return list(con.iterdump())

    before = snapshot()
    with serving(dashboard_http_fixture(server)) as port:
        code, cache, raw = get(port, PATH + query(limit=2))
        assert (code, cache) == (200, 'no-store'), raw
        page = json.loads(raw)
        assert [m['id'] for m in page['messages']] == [5, 2]
        assert [m['direction'] for m in page['messages']] == ['both', 'incoming']
        cursor = page['next_cursor']
        assert cursor
        code, _, raw = get(port, PATH + query(limit=2, cursor=cursor))
        assert code == 200, raw
        second = json.loads(raw)
        assert second['next_cursor'] is None
        msg, = second['messages']
        assert msg['id'] == 1 and msg['direction'] == 'outgoing' and msg['ack_required']
        assert msg['body_truncated'] and len(msg['body_md'].encode()) <= 65536
        assert [(r['name'], bool(r['read_ts']), bool(r['ack_ts'])) for r in msg['recipients']] == [
            ('Public', True, False), ('Third', False, True)]
        assert all(r['notified_ts'] is None for r in msg['recipients'])
        assert b'deleted recipient' not in raw and b'cross project' not in raw and b'Blind' not in raw

        for q, status in [(query(OTHER_INSTANCE),404),(query(target=2),404),
                          (query(target=6,cursor=cursor),410),(query(cursor='b'*32),410),
                          (query(message_id=1),400),(query(thread_id='same-thread'),400),
                          (query(limit=51),400),(query()+'&mail_agent_id=1',400)]:
            actual, cache, body = get(port, PATH + q)
            assert (actual, cache) == (status, 'no-store'), body
            assert 'messages' not in json.loads(body)

        assert get(port, PATH + query(), {'X-Forwarded-For':'192.0.2.1'})[0] == 403
        assert get(port, PATH + query(), {'Sec-Fetch-Site':'cross-site'})[0] == 403
        monkeypatch.setattr(server, '_project_key', lambda: '/fixture/other')
        assert get(port, PATH + query())[0] == 404
    assert snapshot() == before


def test_owner_relay_forwards_only_the_fixed_route_and_keeps_auth_boundaries(reader):
    with serving(dashboard_http_fixture(server)) as upstream:
        config = mobile_relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443', upstream_port=upstream)
        with serving(mobile_relay.make_server(config, test_port=0)) as port:
            assert get(port, MOBILE_PATH + query(), {})[0] == 403
            assert get(port, MOBILE_PATH + query(), {**OWNER_HEADERS, 'Origin':'https://foreign.example.test'})[0] == 403
            code, cache, raw = get(port, MOBILE_PATH + query(limit=1), OWNER_HEADERS)
            assert (code, cache) == (200, 'no-store'), raw
            page = json.loads(raw)
            assert page['messages'][0]['id'] == 5
            assert get(port, PATH + query(cursor=page['next_cursor']), OWNER_HEADERS)[0] == 404
            assert get(upstream, PATH + query(cursor=page['next_cursor']))[0] == 410
            assert get(port, MOBILE_PATH + query(cursor='b'*32), OWNER_HEADERS)[0] == 410


def test_reader_static_assets_are_explicit_even_before_ui_files_exist(tmp_path):
    assets = mobile_relay.static_assets(tmp_path)
    for name, mime in [('mail_node_reader.js', 'text/javascript'), ('mail_node_reader.css', 'text/css')]:
        route = '/' + name
        assert server.is_public_static(route)
        path, content_type = server.THEME_ASSETS[route]
        assert path.endswith('/'+name) and content_type == mime + '; charset=utf-8'
        assert assets[route] == (tmp_path/name, content_type)
        assert not assets[route][0].exists()
        assert not server.is_public_static('/extra'+route)


def test_graph_project_scope_is_project_key_of_current_dashboard(reader, monkeypatch):
    monkeypatch.setattr(server, 'graph_payload', lambda *args: {'nodes': [], 'edges': [], 'spawn': []})
    with serving(dashboard_http_fixture(server)) as port:
        code, _, raw = get(port, '/api/graph')
        assert code == 200 and json.loads(raw)['project_key'] == PROJECT


def test_page_limits_serialized_projection_and_recipient_rows(reader):
    with closing(sqlite3.connect(reader)) as con, con:
        con.executemany(
            """INSERT INTO messages(id,project_id,sender_id,created_ts,subject,body_md,ack_required)
               VALUES(?,1,1,1700000000123456,'big',?,0)""",
            [(mid, 'x'*65536) for mid in range(20, 30)],
        )
        con.executemany("INSERT INTO message_recipients VALUES(?,2,'to',NULL,NULL)",
                        [(mid,) for mid in range(20, 30)])
    with serving(dashboard_http_fixture(server)) as port:
        code, _, raw = get(port, PATH+query(limit=50))
        assert code == 200
        page = json.loads(raw)
        assert sum(len(json.dumps(m)) for m in page['messages']) <= 240*1024
        assert [m['id'] for m in page['messages']] == [29,28,27]
        code, _, raw = get(port, PATH+query(limit=50, cursor=page['next_cursor']))
        assert code == 200 and json.loads(raw)['messages'][0]['id'] == 26
        with closing(sqlite3.connect(reader)) as con, con:
            con.executemany("INSERT INTO agents VALUES(?,1,'Public','original',NULL)",
                            [(aid,) for aid in range(1000, 2000)])
            con.executemany("INSERT INTO message_recipients VALUES(29,?,'to',NULL,NULL)",
                            [(aid,) for aid in range(1000, 2000)])
        code, _, raw = get(port, PATH+query(limit=1))
        assert code == 503 and 'messages' not in json.loads(raw)


def test_global_http_requires_operator_and_keeps_the_selected_viewpoint(tmp_path, monkeypatch):
    from dashboard import global_backend, http_operator

    home = tmp_path / 'operator'
    home.mkdir(mode=0o700)
    http_operator.configure(home)
    token = http_operator.read_capability(home)
    headers = {'Authorization': 'Bearer ' + token}
    runtime = tmp_path / 'global'
    runtime.mkdir(mode=0o700)
    binding = record(runtime/'external-mcp', 'approved')
    value = json.loads(binding.read_text())
    binding.write_text(json.dumps({**value, 'scope_mode':'global', 'project_id':None}))
    calls = []

    class Operator:
        def __init__(self, config):
            self.runtime = runtime
            self.binding = {'expected_server_instance_id': INSTANCE}

        def read(self, params):
            if params['mail_instance_id'] != INSTANCE:
                raise RuntimeError('TARGET_UNAVAILABLE')
            calls.append(params)
            return {'data': {'ok':True, 'messages':[],
                             'target': {'mail_instance_id': INSTANCE, 'mail_agent_id': params['target_agent_id']}}}

    monkeypatch.setitem(global_backend.OPERATOR_API, 'RuntimeOperator', Operator)
    monkeypatch.setenv('AGENTSTACK_HOME', str(home))
    monkeypatch.setattr(server, 'GLOBAL_MODE', True)
    monkeypatch.setattr(server, 'FRESH_MODE', False)
    monkeypatch.setattr(server, 'BIND_HOST', '127.0.0.1')
    install_offline_quotas(server, monkeypatch=monkeypatch)
    with serving(dashboard_http_fixture(server)) as port:
        assert get(port, PATH + query(view_as_agent_id=2))[0] == 403
        assert get(port, PATH + query(), headers)[0] == 400
        assert get(port, PATH + query(OTHER_INSTANCE, view_as_agent_id=2), headers)[0] == 404
        assert get(port, PATH + query(view_as_agent_id=2), headers)[0] == 200
        assert get(port, '/api/mobile-mail-node-history' + query(view_as_agent_id=2), headers)[0] == 404
        code, _, raw = get(port, '/api/version', headers)
        assert code == 200 and json.loads(raw)['capabilities']['mail_node_history'] == 1
    assert calls == [dict(kind='node_history', target_agent_id=1, mail_instance_id=INSTANCE,
                          view_as_agent_id=2, limit=30, cursor=None)]


def test_mobile_history_echoes_the_normalized_uuid_from_its_roster(reader):
    stored = '11111111-1111-1111-1111-111111111111'
    with closing(sqlite3.connect(reader)) as con, con:
        con.execute('UPDATE mail_instances SET instance_id=? WHERE id=1', (stored,))
    with serving(dashboard_http_fixture(server)) as upstream:
        config = mobile_relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443', upstream_port=upstream)
        with serving(mobile_relay.make_server(config, test_port=0)) as port:
            status, _, raw = get(port, MOBILE_PATH + query(INSTANCE, limit=1), OWNER_HEADERS)
            assert status == 200, raw
            page = json.loads(raw)
            assert page['target'] == {'mail_instance_id': INSTANCE, 'mail_agent_id': 1}
            assert page['messages'][0]['id'] == 5
            status, _, raw = get(port, MOBILE_PATH + query(stored, limit=1, cursor=page['next_cursor']), OWNER_HEADERS)
            assert status == 200, raw
            assert json.loads(raw)['target']['mail_instance_id'] == stored


def test_legacy_reader_is_a_to_cc_subset_of_existing_edge_messages(reader):
    with serving(dashboard_http_fixture(server)) as port:
        visible_on_edges = set()
        for peer in ('External', 'Public', 'Third', 'Blind', 'OtherProject'):
            code, _, raw = get(port, '/api/edge-messages?' + urlencode(dict(a='External', b=peer)))
            assert code == 200, raw
            visible_on_edges.update(m['id'] for m in json.loads(raw)['messages'])
        code, _, raw = get(port, PATH+query(limit=50))
        assert code == 200, raw
        history = json.loads(raw)['messages']
        assert {m['id'] for m in history} == {1, 2, 5}
        assert {m['id'] for m in history} < visible_on_edges
        assert all(r['kind'] in {'to', 'cc'} for m in history for r in m['recipients'])


@pytest.mark.parametrize('failure,status', [
    ('FRESH_CLIENT_CONTEXT_CHANGED',403),
    ('FRESH_CLIENT_CONFIG_MISMATCH',403),
    ('FRESH_BINDING_CHANGED',403),
    ('FRESH_DATABASE_UNSAFE',503),
])
def test_fresh_reader_distinguishes_authority_changes_from_unavailability(reader, monkeypatch, failure, status):
    from agentstack_mail.storage_origin_contract import B1Error

    class Backend:
        async def node_history(self, params, *, surface):
            raise B1Error(failure)

    monkeypatch.setattr(server,'FRESH_MODE',True)
    monkeypatch.setattr(server,'_fresh_backend',Backend)
    with serving(dashboard_http_fixture(server)) as port:
        for route in (PATH, '/api/mobile-mail-node-history'):
            code, cache, raw = get(port, route+query())
            assert (code, cache) == (status, 'no-store'), raw
            assert 'messages' not in json.loads(raw)
        config = mobile_relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443', upstream_port=port)
        with serving(mobile_relay.make_server(config, test_port=0)) as relay_port:
            code, cache, raw = get(relay_port, MOBILE_PATH+query(), OWNER_HEADERS)
            assert (code, cache) == (status, 'no-store'), raw
            assert 'messages' not in json.loads(raw)


def test_large_history_stops_at_sql_work_budget_before_returning_bodies(reader):
    with closing(sqlite3.connect(reader)) as con, con:
        con.executescript("""
            CREATE INDEX target_outgoing ON messages(project_id,sender_id,created_ts);
            CREATE INDEX target_incoming ON message_recipients(agent_id,message_id);
            WITH RECURSIVE seq(n) AS (SELECT 100 UNION ALL SELECT n+1 FROM seq WHERE n<20100)
            INSERT INTO messages(id,project_id,sender_id,created_ts,subject,body_md,ack_required)
            SELECT n,1,1,1700000000123456,'fixture','fixture body',0 FROM seq;
            INSERT INTO message_recipients SELECT id,2,'to',NULL,NULL FROM messages WHERE id>=100;
        """)
    with serving(dashboard_http_fixture(server)) as port:
        status, cache, raw = get(port, PATH+query(limit=1))
        assert (status, cache) == (503, 'no-store'), raw
        assert 'messages' not in json.loads(raw)
        # A separate small history at the same endpoint still loads normally.
        status, _, raw = get(port, PATH+query(target=6, limit=1))
        assert status == 200 and json.loads(raw)['messages'][0]['id'] == 8


def test_dashboard_reader_imports_without_installed_mail_dependencies(tmp_path):
    from pathlib import Path
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    program = (
        'import sys; sys.path.insert(0, sys.argv[1]); '
        'from dashboard import server, mobile_relay; '
        'assert server.node_history is mobile_relay.node_history; '
        'assert server.node_history.PC_ROUTE == "/api/mail/node-history"'
    )
    result = subprocess.run([sys.executable, '-I', '-S', '-c', program, str(root)],
                            env={'HOME':str(tmp_path), 'PATH':'/usr/bin:/bin'},
                            cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def history_response(port, path, headers=None):
    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=4)) as connection:
        connection.request('GET', path, headers=headers or {})
        response = connection.getresponse()
        stable_headers = tuple((key, value) for key, value in response.getheaders() if key != 'Date')
        return response.status, stable_headers, response.read()


def test_expired_global_binding_hides_mcp_registration(tmp_path, monkeypatch):
    from dashboard import global_backend, http_operator

    home = tmp_path / 'operator'
    home.mkdir(mode=0o700)
    http_operator.configure(home)
    headers = {'Authorization': 'Bearer ' + http_operator.read_capability(home)}
    runtime = tmp_path / 'global'
    runtime.mkdir(mode=0o700)
    binding = record(runtime/'external-mcp', 'approved')
    value = json.loads(binding.read_text())
    binding.write_text(json.dumps({**value, 'scope_mode':'global', 'project_id':None}))

    class ExpiredOperator:
        def __init__(self, config):
            self.runtime = runtime
            self.binding = {'expected_server_instance_id': INSTANCE}

        def read(self, params):
            raise RuntimeError('STALE_RUNTIME_BINDING')

    monkeypatch.setitem(global_backend.OPERATOR_API, 'RuntimeOperator', ExpiredOperator)
    monkeypatch.setenv('AGENTSTACK_HOME', str(home))
    monkeypatch.setattr(server, 'GLOBAL_MODE', True)
    monkeypatch.setattr(server, 'FRESH_MODE', False)
    monkeypatch.setattr(server, 'BIND_HOST', '127.0.0.1')
    install_offline_quotas(server, monkeypatch=monkeypatch)
    with serving(dashboard_http_fixture(server)) as port:
        registered = history_response(port, PATH+query(target=1, view_as_agent_id=2), headers)
        unregistered = history_response(port, PATH+query(target=2, view_as_agent_id=2), headers)
        assert registered == unregistered
        assert registered[0] == 403
        assert json.loads(registered[2]) == {'ok': False, 'error': 'mail_reader_forbidden'}


def test_rejected_fresh_actor_project_hides_mcp_registration(reader, monkeypatch):
    from types import SimpleNamespace
    from dashboard.fresh_readers import Reader

    class FixtureBindings(set):
        def __call__(self):
            return self

    owner = SimpleNamespace(state={'default_project_id':1}, actor=SimpleNamespace(project_id=2),
                            records={1:SimpleNamespace(project_id=1)})
    bindings = FixtureBindings({1})

    class Backend:
        async def node_history(self, params, *, surface):
            return await Reader().node_history(owner, INSTANCE, params, bindings, surface=surface)

    monkeypatch.setattr(server, 'FRESH_MODE', True)
    monkeypatch.setattr(server, '_fresh_backend', Backend)
    with serving(dashboard_http_fixture(server)) as port:
        for route in (PATH, '/api/mobile-mail-node-history'):
            registered = history_response(port, route+query(target=1))
            unregistered = history_response(port, route+query(target=2))
            assert registered == unregistered
            assert registered[0] == 403
            assert json.loads(registered[2]) == {'ok': False, 'error': 'mail_reader_forbidden'}
