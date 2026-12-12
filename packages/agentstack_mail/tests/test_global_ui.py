"""Operator reads reuse visibility and never consume notification facts."""
import json
import os

import pytest
from agentstack_mail.global_s2c import S2cRuntime
from agentstack_mail.global_server import GlobalError
from agentstack_mail.global_s2a import revision
from agentstack_mail.namespace_store import changed
from test_global_server_s2c import prepared


def request(runtime, query):
    return dict(version=1, action='ui_read', expected_server_instance_id=runtime.instance,
                candidate_generation=runtime.candidate_generation, authority_epoch=runtime.epoch, query=query)


def read(runtime, **query):
    return runtime._management_apply(request(runtime, query), os.getuid())


def test_read_snapshot_roster_health_resolve(prepared):
    r=S2cRuntime(prepared['config_path'])
    assert read(r,kind='resolve_name',name='Beta')['data']['agent_id']==2
    page=read(r,kind='roster',before_agent_id=None,limit=1)
    assert len(page['data']['items'])==1 and page['data']['next_before_agent_id']
    assert 'registration_token' not in json.dumps(page)
    assert read(r,kind='health')['data']['server_ready'] is True
    with pytest.raises(GlobalError,match='PEER_UID_REQUIRED'):
        r._management_apply(request(r,dict(kind='health')),os.getuid()+1)


def test_visible_projection_and_cursor_no_consumption(prepared):
    r=S2cRuntime(prepared['config_path'])
    with r.transaction() as db:
        before=revision(db)
        facts=[tuple(v) for v in db.execute('SELECT * FROM message_recipients')]
    out=read(r,kind='activity',view_as_agent_id=2,limit=1,cursor=None)
    assert out['data']['items']
    cursor=out['data']['next_cursor']
    if cursor:
        second=read(r,kind='activity',view_as_agent_id=2,limit=1,cursor=cursor)
        assert second['data']['items'][0]['id']<out['data']['items'][0]['id']
    mid=out['data']['items'][0]['id']
    assert read(r,kind='message',view_as_agent_id=2,message_id=mid)['data']['body_md'] is not None
    with r.transaction() as db:
        assert revision(db)==before
        assert [tuple(v) for v in db.execute('SELECT * FROM message_recipients')]==facts
    with pytest.raises(GlobalError,match='TARGET_UNAVAILABLE'):
        read(r,kind='activity',view_as_agent_id=999,limit=10,cursor=None)


def test_edge_visibility_before_max_and_pagination(prepared):
    r=S2cRuntime(prepared['config_path'])
    from test_global_server_s2b import owner
    import uuid
    first=r.apply('send_message', owner(prepared,1,request_id=str(uuid.uuid4()),to_agent_ids=[2],subject='pair',body_md='visible'))
    hidden=r.apply('send_message', owner(prepared,1,request_id=str(uuid.uuid4()),to_agent_ids=[1],subject='hidden',body_md='private'))
    out=read(r,kind='edge_messages',view_as_agent_id=2,a_agent_id=1,b_agent_id=2,limit=1,cursor=None)['data']
    assert out['items'][0]['id']==first['message_id']
    assert out['max_message_id']==first['message_id']<hidden['message_id']
    with pytest.raises(GlobalError,match='CURSOR_INVALID'):
        read(r,kind='edge_messages',view_as_agent_id=2,a_agent_id=1,b_agent_id=1,limit=1,cursor=out['next_cursor'])


def test_history_and_after_filters_precede_max_and_bind_cursor(prepared):
    r=S2cRuntime(prepared['config_path'])
    from test_global_server_s2b import owner
    import uuid
    visible=r.apply('send_message',owner(prepared,1,request_id=str(uuid.uuid4()),to_agent_ids=[2],subject='one',body_md='body'))
    hidden=r.apply('send_message',owner(prepared,1,request_id=str(uuid.uuid4()),to_agent_ids=[1],bcc_agent_ids=[2],subject='bcc',body_md='body'))
    page=read(r,kind='activity',view_as_agent_id=1,target_agent_id=2,after_id=visible['message_id']-1,limit=1,cursor=None)['data']
    assert page['items'][0]['id']==hidden['message_id']
    assert page['max_message_id']==hidden['message_id']
    empty=read(r,kind='activity',view_as_agent_id=1,target_agent_id=999,after_id=0,limit=1,cursor=None)['data']
    assert empty['max_message_id']==0 and empty['items']==[]
    # A recipient can see the message but cannot discover another hidden BCC.
    private=r.apply('send_message',owner(prepared,1,request_id=str(uuid.uuid4()),to_agent_ids=[2],bcc_agent_ids=[1],subject='private target',body_md='body'))
    page=read(r,kind='activity',view_as_agent_id=2,target_agent_id=1,after_id=private['message_id']-1,limit=1,cursor=None)['data']
    # Sender 1 is public, so this row belongs in their history.
    assert page['items'][0]['id']==private['message_id']
    r.apply('set_contact_policy',owner(prepared,3,request_id=str(uuid.uuid4()),policy='open'))
    bcc=r.apply('send_message',owner(prepared,1,request_id=str(uuid.uuid4()),to_agent_ids=[2],bcc_agent_ids=[3],subject='hidden bcc',body_md='body'))
    page=read(r,kind='activity',view_as_agent_id=2,target_agent_id=3,after_id=bcc['message_id']-1,limit=1,cursor=None)['data']
    assert page['items']==[] and page['max_message_id']==0
    edge=read(r,kind='edge_messages',view_as_agent_id=2,a_agent_id=1,b_agent_id=3,limit=1,cursor=None)['data']
    assert all(item['id']!=bcc['message_id'] for item in edge['items'])


def test_node_history_wire_binds_viewpoint_and_shows_only_own_bcc(prepared, monkeypatch):
    from uuid import uuid4
    from agentstack_mail import node_history
    from test_global_server_s2b import owner

    runtime = S2cRuntime(prepared['config_path'])
    # The shared cutover fixture uses a named, non-UUID instance. Keep its
    # wire/transaction test independent from the HTTP UUID parser.
    normalize = node_history.instance_id
    monkeypatch.setattr(node_history, 'instance_id',
        lambda value: value if value == runtime.instance else normalize(value))
    bindings = runtime.runtime_root / 'external-mcp'
    bindings.mkdir(mode=0o700)
    for aid in (1, 2):
        path = bindings / f'fixture-{aid}.json'
        path.write_text(json.dumps(dict(kind='orrery-external-mcp-node-v1', node_kind='external_mcp',
            scope_mode='global', mail_instance_id=runtime.instance, project_id=None, mail_agent_id=aid)))
        path.chmod(0o600)

    def send(sender, to, **kwargs):
        return runtime.apply('send_message', owner(prepared, sender,
            request_id=str(uuid4()), to_agent_ids=to, subject='fixture', body_md='fixture body', **kwargs))['message_id']

    parent = send(1, [1])
    first = send(1, [2])
    viewer_bcc = send(1, [1], bcc_agent_ids=[2])
    runtime.apply('set_contact_policy', owner(prepared, 3, request_id=str(uuid4()), policy='open'))
    other_bcc = send(1, [1], bcc_agent_ids=[3])
    reply = send(1, [2], reply_to=parent)

    def state():
        with runtime.transaction() as db:
            return (revision(db), [tuple(row) for row in db.execute('SELECT * FROM message_recipients')],
                    [tuple(row) for row in db.execute('SELECT id,last_active_ts FROM agents')])

    before = state()
    query = dict(kind='node_history', view_as_agent_id=2, target_agent_id=1, limit=1, cursor=None,
                 mail_instance_id=runtime.instance)
    page = read(runtime, **query)['data']
    assert page['target'] == {'mail_instance_id': runtime.instance, 'mail_agent_id': 1}
    assert [row['id'] for row in page['messages']] == [reply]
    assert page['messages'][0]['reply_to'] is None
    assert page['messages'][0]['recipients'][0]['mail_agent_id'] == 2
    assert page['next_cursor']
    next_page = read(runtime, **{**query, 'cursor': page['next_cursor']})['data']
    assert [row['id'] for row in next_page['messages']] == [viewer_bcc]
    assert {(r['mail_agent_id'], r['kind']) for r in next_page['messages'][0]['recipients']} == {(1, 'to'), (2, 'bcc')}
    older = read(runtime, **{**query, 'cursor': next_page['next_cursor']})['data']
    assert [row['id'] for row in older['messages']] == [first]
    for changed in ({'view_as_agent_id': 1}, {'target_agent_id': 2}):
        with pytest.raises(GlobalError, match='MAIL_CURSOR_UNAVAILABLE'):
            read(runtime, **{**query, 'cursor': page['next_cursor'], **changed})
    all_visible = read(runtime, **{**query, 'limit': 50})['data']['messages']
    assert parent not in {row['id'] for row in all_visible}
    assert other_bcc not in {row['id'] for row in all_visible}
    with pytest.raises(GlobalError, match='TARGET_UNAVAILABLE'):
        read(runtime, **{**query, 'target_agent_id': 3})
    for target in (1, 3):
        with pytest.raises(GlobalError, match='MAIL_READER_FORBIDDEN'):
            read(runtime, **{**query, 'target_agent_id': target, 'view_as_agent_id': 999})
        expired = request(runtime, {**query, 'target_agent_id': target})
        expired['authority_epoch'] += '-expired'
        with pytest.raises(GlobalError, match='STALE_RUNTIME_BINDING'):
            runtime._management_apply(expired, os.getuid())
    assert state() == before
