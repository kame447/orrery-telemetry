"""Real fresh ORM -> private dashboard Handler -> mobile reader contracts."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import threading
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from sqlalchemy import select

from agentstack_mail.models import Message, MessageRecipient
from agentstack_mail.fresh_child import prepare
from agentstack_mail.fresh_client import FreshBoundClient
from agentstack_mail.storage_origin_contract import B1Error
from dashboard.fresh_backend import Backend
from dashboard.fresh_readers import Reader
from dashboard.mobile_projection import project_mail, project_graph, checked_content, SnapshotStore
from dashboard.mobile_relay import Upstream
from test_fresh_guard import live
from test_fresh_mail import snapshot
from test_fresh_dashboard import dashboard

ROOT=Path(__file__).resolve().parents[3]


def test_reader_imports_module_and_direct_without_hiding_dependency_errors(tmp_path):
    import os
    import subprocess
    import sys
    from textwrap import dedent
    code=dedent("""
        import builtins,importlib,json,sys
        from pathlib import Path
        from types import SimpleNamespace
        root=Path(sys.argv[1]);mode=sys.argv[2]
        prefix='dashboard.' if mode=='module' else ''
        reader=importlib.import_module(prefix+'fresh_readers')
        backend=importlib.import_module(prefix+'fresh_backend')
        backend.FreshBoundClient=lambda path:SimpleNamespace(path=Path(path))
        obj=backend.Backend(Path.cwd()/'private-context.json',root)
        assert type(obj.reader) is reader.Reader
        original=builtins.__import__
        checked=[]
        for target in ('dashboard.mobile_projection','dashboard.fresh_readers'):
            def broken(name,*args,**kwargs):
                if name==target:
                    raise ModuleNotFoundError('fixture dependency missing',name='fixture_internal_dependency')
                if name in ('mobile_projection','fresh_readers'):
                    checked.append(name)
                return original(name,*args,**kwargs)
            builtins.__import__=broken
            try:
                try:
                    if target.endswith('mobile_projection'):importlib.reload(reader)
                    else:backend.Backend(Path.cwd()/'private-context.json',root)
                except ModuleNotFoundError as error:
                    assert error.name=='fixture_internal_dependency'
                else:raise AssertionError('internal dependency failure was hidden')
            finally:builtins.__import__=original
        assert not checked
        print(json.dumps(dict(mode=mode,reader=reader.__name__,backend=backend.__name__,
                              context_io=0,db=0,http=0,internal_error_preserved=True)))
    """)
    for mode,paths in (('module',[ROOT,ROOT/'packages/agentstack_mail/src']),
                       ('direct',[ROOT/'dashboard',ROOT/'packages/agentstack_mail/src'])):
        env=dict(os.environ,PYTHONPATH=os.pathsep.join(map(str,paths)),PYTHONDONTWRITEBYTECODE='1')
        result=subprocess.run([sys.executable,'-P','-c',code,str(ROOT),mode],cwd=tmp_path,env=env,
                              capture_output=True,text=True,timeout=30)
        assert result.returncode==0,result.stderr
        proof=json.loads(result.stdout)
        assert proof['mode']==mode and proof['internal_error_preserved'] and proof['db']==proof['http']==0
        (tmp_path/('api2a-import-'+mode+'.json')).write_text(json.dumps(proof)+'\n')



async def seed(runtime, people, count=1, *, body='fixture body'):
    # Actual tool handler for the first message; bulk ORM rows exercise paging.
    first=await runtime.core.write_message('send',expected_server_instance_id=runtime.config['instance_id'],
        auth=people[0]['auth'],request_id=str(uuid4()),recipients=[{'target_name':'Beta'}],
        subject='reader subject',body_md=body,thread_id='reader-thread')
    async with runtime.sessions() as s:
        original=(await s.execute(select(Message))).scalars().first()
        stamp=original.created_ts
        for n in range(count-1):
            message=Message(project_id=original.project_id,sender_id=people[0]['agent_id'],
                subject='bulk '+str(n),body_md=body,thread_id='reader-thread',created_ts=stamp)
            s.add(message);await s.flush()
            s.add(MessageRecipient(message_id=message.id,agent_id=people[1]['agent_id']))
            s.add(MessageRecipient(message_id=message.id,agent_id=people[2]['agent_id'],kind='cc'))
        await s.commit()
    return first


def test_actual_handler_metadata_body_page_cache_graph_and_zero_side_effects(tmp_path,monkeypatch):
    async def run():
        async with live(tmp_path) as (runtime,people,parent,_):
            await seed(runtime,people,105,body='日本語'*24000)
            backend=Backend(parent.path,ROOT)
            before=await snapshot(runtime)
            with dashboard(parent,backend,monkeypatch,tmp_path) as (module,request):
                code,raw=await asyncio.to_thread(request,'/api/mobile-mail?window=day')
                assert code==200,raw
                meta=project_mail(raw,'day')
                assert len(meta['events'])==200 and raw['events_truncated'] and len(meta['edges'])==2
                instance=runtime.config['instance_id']
                assert meta['mail_instance_id']==instance and meta['edges'][0]['source_agent_id']==people[0]['agent_id']
                code,page=await asyncio.to_thread(request,'/api/mobile-mail-page?'+urlencode(dict(window='day',cursor=meta['next_cursor'])))
                assert code==200 and len(page['events'])==9 and not page['next_cursor'],page
                keys=[e['key'] for e in meta['events']+page['events']]
                assert len(set(keys))==209
                code,_=await asyncio.to_thread(request,'/api/mobile-mail-page?'+urlencode(dict(window='all',cursor=meta['next_cursor'])))
                assert code==410
                event=meta['events'][0]
                path='/api/mobile-message?'+urlencode(dict(window='day',event=event['key']))
                code,body=await asyncio.to_thread(request,path)
                value=checked_content(body)
                assert code==200 and value['body_truncated'] and len(value['body'].encode())<=65536
                assert value['event']['mail_instance_id']==instance
                code,revision=await asyncio.to_thread(request,path+'&mode=revision')
                assert code==200 and revision['revision']==body['revision'] and 'body' not in revision
                code,cache=await asyncio.to_thread(request,'/api/mobile-cache-page')
                assert code==200 and 1<=len(cache['items'])<=32 and not cache['complete']
                assert cache['reason']=='serialized_batch_limit'
                for item in cache['items']:checked_content(item)
                cache_ids={x['fingerprint'] for x in cache['items']}
                code,next_cache=await asyncio.to_thread(request,'/api/mobile-cache-page?cursor='+cache['next_cursor'])
                assert code==200 and not cache_ids.intersection(x['fingerprint'] for x in next_cache['items'])
                code,_=await asyncio.to_thread(request,'/api/mobile-cache-page?cursor='+cache['next_cursor'])
                assert code==410
                code,graph=await asyncio.to_thread(request,'/api/graph?all=1')
                assert code==200 and len(project_graph(graph)['nodes'])==3
                assert len(graph['edges'])==2 and graph['mail_instance_id']==instance
                # Use the existing relay's real fixed-loopback transport too.
                server=module.ThreadingHTTPServer(('127.0.0.1',0),module.Handler)
                thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
                try:
                    upstream=Upstream(server.server_port)
                    relayed=await asyncio.to_thread(upstream,'mail:day')
                    assert project_mail(relayed,'day')['events']==meta['events']
                    relayed_body=await asyncio.to_thread(upstream.message,'day',event['key'],'content')
                    assert checked_content(relayed_body)==value
                finally:
                    server.shutdown();server.server_close();thread.join(timeout=5)
                    assert not thread.is_alive()
                code,edge=await asyncio.to_thread(request,'/api/edge-messages?a=Alpha&b=Beta&limit=2')
                assert code==200 and edge['count']==2 and edge['messages'][0]['body_truncated']
                code,comets=await asyncio.to_thread(request,'/api/messages-since?since=0&limit=2')
                assert code==200 and len(comets['messages'])==2 and comets['since']>=comets['now']-300
                assert comets['messages'][0]['sender_agent_id']==people[0]['agent_id']
                code,hist=await asyncio.to_thread(request,'/api/agent-history?name=Alpha&hours=24')
                assert code==200 and hist['events'] and hist['range']['end_ts']==hist['now_ts']
                assert all(e['kind'] in {'mail_sent','mail_recv','spawn','retire'} for e in hist['events'])
                code,recent=await asyncio.to_thread(request,'/api/mail/recent?limit=2&agent=Beta')
                assert code==200 and len(recent['messages'])==2 and 'excerpt' in recent['messages'][0]
                mid=recent['messages'][0]['id']
                code,pc=await asyncio.to_thread(request,'/api/mail/message?id='+str(mid))
                assert code==200 and pc['message']['body_truncated'] and pc['message']['body_md']
                code,thread=await asyncio.to_thread(request,'/api/mail/thread?thread_id=reader-thread&limit=2')
                assert code==200 and len(thread['messages'])==2
                assert thread['messages'][0]['id']<thread['messages'][1]['id']
                store=SnapshotStore(lambda k: raw if k.startswith('mail:') else graph if k=='graph' else asyncio.run(backend.roster()))
                view=await asyncio.to_thread(store.snapshot,'day')
                assert len(view['graph']['edges'])==2 and view['sources']['mail']['status']=='available'
                wire=json.dumps([raw,page,body,cache,graph,edge,comets,hist,recent,pc,thread,view])
                assert not any(secret in wire for secret in ('registration_token','credential_generation','context_path','database'))
                # Wrong I / invalid query never reaches legacy or grants another scope.
                for path,status in [
                    ('/api/mail/recent?mail_instance_id='+'0'*32,409),
                    ('/api/mobile-mail?window=invalid',400),
                    ('/api/mobile-message?window=day&event='+'0'*32,410),
                    ('/api/mobile-mail?window=day&window=all',400),
                    ('/api/mail/recent?project_key=old',400),
                ]:
                    code,_=await asyncio.to_thread(request,path);assert code==status,path
                assert await snapshot(runtime)==before
    asyncio.run(run())


def test_cursor_epoch_pair_binding_and_revoked_owner(tmp_path):
    async def run():
        async with live(tmp_path) as (runtime,people,parent,_):
            await seed(runtime,people,202)
            backend=Backend(parent.path,ROOT)
            first=await backend.read('/api/mobile-mail-page',dict(window='all',a='Alpha',b='Beta',direction='forward'))
            assert len(first['events'])==200 and first['next_cursor']
            query=dict(window='all',a='Alpha',b='Beta',direction='reverse',cursor=first['next_cursor'])
            with pytest.raises(LookupError):await backend.read('/api/mobile-mail-page',query)
            other=Backend(parent.path,ROOT)
            query['direction']='forward'
            with pytest.raises(LookupError):await other.read('/api/mobile-mail-page',query)
            # Absolute I/A selector uses the same query identity and target rows.
            query.pop('cursor')
            query.update(mail_instance_id=runtime.config['instance_id'],a_id=str(people[0]['agent_id']),b_id=str(people[1]['agent_id']))
            page=await backend.read('/api/mobile-mail-page',query)
            assert page['events'][0]['key']==first['events'][0]['key']
            await runtime.core.recover(people[0]['agent_id'],expected_generation=people[0]['credential_generation'],
                                       new_token='private-reader-recovery-token')
            with pytest.raises(B1Error):await backend.read('/api/mobile-mail',dict(window='day'))
    asyncio.run(run())


def test_public_mobile_excludes_bcc_but_pc_preserves_existing_scope_and_period(tmp_path):
    async def run():
        async with live(tmp_path) as (runtime,people,parent,_):
            await seed(runtime,people)
            async with runtime.sessions() as s:
                msg=(await s.execute(select(Message))).scalars().one()
                s.add(MessageRecipient(message_id=msg.id,agent_id=people[2]['agent_id'],kind='bcc'))
                await s.commit()
            backend=Backend(parent.path,ROOT)
            raw=await backend.read('/api/mobile-mail',dict(window='all'))
            assert [e['target'] for e in raw['events']]==['Beta']
            pc=await backend.read('/api/mail/message',dict(id=str(msg.id)))
            assert {r['kind'] for r in pc['message']['recipients']}=={'to','bcc'}
            graph=await backend.read('/api/graph',dict(all='1'))
            assert {e['kind'] for e in graph['edges']}=={'to','bcc'}
            async with runtime.sessions() as s:
                old=await s.get(Message,msg.id);old.created_ts=datetime.now(timezone.utc)-timedelta(days=2)
                await s.commit()
            assert not (await backend.read('/api/mobile-mail',dict(window='day')))['events']
            assert (await backend.read('/api/mobile-mail',dict(window='all')))['events']
            assert (await backend.read('/api/mobile-cache-page',{}))['items']==[]
    asyncio.run(run())


def test_name_selector_counts_retired_alias_and_explicit_ids_pin_active_target(tmp_path):
    async def run():
        async with live(tmp_path) as (runtime,people,parent,_):
            await seed(runtime,people)
            alias=await runtime.register_local(request_id=str(uuid4()),name='ALPHA',program='fixture',model='fixture')
            await runtime.core.retire(alias['agent_id'])
            backend=Backend(parent.path,ROOT)
            before=await snapshot(runtime)
            with pytest.raises(B1Error,match='TARGET_NAME_AMBIGUOUS'):
                await backend.read('/api/edge-messages',dict(a='Alpha',b='Beta'))
            result=await backend.read('/api/edge-messages',dict(a_id=str(people[0]['agent_id']),
                b_id=str(people[1]['agent_id']),mail_instance_id=runtime.config['instance_id']))
            assert result['count']==1 and result['messages'][0]['sender_agent_id']==people[0]['agent_id']
            with pytest.raises(B1Error,match='TARGET_RETIRED'):
                await backend.read('/api/mail/recent',dict(mail_agent_id=str(alias['agent_id']),
                    mail_instance_id=runtime.config['instance_id']))
            assert await snapshot(runtime)==before
    asyncio.run(run())


def test_graph_logical_parent_excludes_standalone_preparation_root(tmp_path):
    async def run():
        async with live(tmp_path) as (runtime,people,parent,_):
            child=await prepare(parent,'reader_child','ReaderChild','codex','fixture','fixture')
            solo=await prepare(parent,'reader_solo','ReaderSolo','codex','fixture','fixture',standalone=True)
            backend=Backend(parent.path,ROOT)
            before=await snapshot(runtime)
            graph=await backend.read('/api/graph',dict(all='1',spawn_only='1'))
            assert not graph['nodes'] and not graph['edges']
            assert len(graph['spawn'])==1 and graph['spawn'][0]['target_agent_id']==child['mail_agent_id']
            assert graph['spawn'][0]['source_agent_id']==people[0]['agent_id']
            assert solo['mail_agent_id']!=child['mail_agent_id'] and await snapshot(runtime)==before
    asyncio.run(run())



def test_topology_http_keeps_relations_without_runtime_observation(tmp_path, monkeypatch):
    async def run():
        async with live(tmp_path) as (runtime, people, parent, _):
            await seed(runtime, people)
            child = await prepare(parent, 'topology_child', 'TopologyChild', 'codex', 'fixture', 'fixture')
            await prepare(parent, 'topology_solo', 'TopologySolo', 'codex', 'fixture', 'fixture', standalone=True)
            backend = Backend(parent.path, ROOT)
            full = await backend.read('/api/graph', dict(all='1'))
            before = await snapshot(runtime)
            async def forbidden_roster():
                raise AssertionError('topology projection observed per-node runtime')
            monkeypatch.setattr(backend, 'roster', forbidden_roster)
            with dashboard(parent, backend, monkeypatch, tmp_path) as (_, request):
                code, compact = await asyncio.to_thread(request, '/api/graph?all=1&topology_only=1')
                assert code == 200 and compact['topology_only'] is True, compact
                assert compact['nodes'] == []
                assert compact['edges'] == [dict(source='Alpha', target='Beta')]
                assert compact['spawn'] == full['spawn']
                assert compact['spawn'][0]['target_agent_id'] == child['mail_agent_id']
                assert compact['mail_instance_id'] == runtime.config['instance_id']
                assert compact['degraded'] == full['degraded']
                assert compact['timestamp_diagnostics'] == full['timestamp_diagnostics']
                assert '_selected' not in compact
                for path, status in [
                    ('/api/graph?all=1&topology_only=1&project_key=other', 400),
                    ('/api/graph?all=1&topology_only=1&mail_instance_id=' + '0' * 32, 409),
                    ('/api/graph?all=1&topology_only=1&topology_only=0', 400),
                ]:
                    code, _ = await asyncio.to_thread(request, path)
                    assert code == status, path
            assert await snapshot(runtime) == before
    asyncio.run(run())


def test_fresh_http_reader_scope_changes_with_viewer_in_same_instance(tmp_path, monkeypatch):
    async def run():
        async with live(tmp_path) as (runtime, people, parent, _):
            other = await FreshBoundClient.prepare(runtime.root / 'config.json', people[1]['binding_path'],
                parent.context['endpoint'], client_id=str(uuid4()))
            first = Backend(parent.path, ROOT)
            second = Backend(other.path, ROOT)
            instance = runtime.config['instance_id']
            paths = ('/api/agents', '/api/graph?all=1', '/api/graph?all=1&topology_only=1')
            with dashboard(parent, first, monkeypatch, tmp_path) as (module, request):
                async def scopes():
                    values = set()
                    for path in paths:
                        status, payload = await asyncio.to_thread(request, path)
                        assert status == 200 and payload['mail_instance_id'] == instance
                        values.add(payload['mail_reader_scope'])
                    assert len(values) == 1
                    return values

                initial = await scopes()
                assert await scopes() == initial
                module._FRESH_BACKEND = second  # replace the process-bound viewer on the same HTTP origin
                assert await scopes() != initial
                await runtime.core.retire(people[1]['agent_id'])
                for path in paths:
                    status, payload = await asyncio.to_thread(request, path)
                    assert status == 409 and payload['error_code'] == 'ACTOR_RETIRED'
                    assert 'mail_reader_scope' not in payload
    asyncio.run(run())


def test_fresh_roster_and_graph_brand_only_bound_chatgpt_mcp_identity(tmp_path):
    from test_fresh_client import prepare
    from test_fresh_mail import state

    async def run():
        async with state(tmp_path) as (runtime, people):
            client = await prepare(runtime, people[0])
            backend = Backend(client.path, ROOT)
            instance = runtime.config['instance_id']
            target, generic = (person['agent_id'] for person in people[1:])
            records = runtime.root / 'external-mcp'
            records.mkdir(mode=0o700)

            def mark(name, aid, bound_instance):
                path = records / name
                path.write_text(json.dumps(dict(kind='orrery-external-mcp-node-v1', node_kind='external_mcp',
                    scope_mode='fresh', mail_instance_id=bound_instance, mail_agent_id=aid, project_id=None)))
                path.chmod(0o600)

            async def views():
                return ((await backend.roster(), 'agents'),
                        (await backend.read('/api/graph', dict(all='1')), 'nodes'))

            mark('fixture.json', generic, instance)
            mark('chatgpt-mcp.json', target, '0' * 32 if instance != '0' * 32 else '1' * 32)
            before = await views()
            mark('chatgpt-mcp.json', target, instance)
            after = await views()
            for (old, key), (new, _) in zip(before, after, strict=True):
                assert old['mail_reader_scope'] == new['mail_reader_scope']
                old_rows = {row['mail_agent_id']: row for row in old[key]}
                new_rows = {row['mail_agent_id']: row for row in new[key]}
                assert old_rows.keys() == new_rows.keys()
                assert old_rows[target].get('node_kind') is None
                assert old_rows[target].get('provider') != 'openai'
                assert new_rows[target]['node_kind'] == 'external_mcp'
                assert {aid for aid, row in new_rows.items() if row.get('provider') == 'openai'} == {target}
                for rows in (old_rows, new_rows):
                    for aid in (target, generic):
                        assert (rows[aid]['mail_instance_id'], rows[aid]['mail_agent_id']) == (instance, aid)
                    assert rows[generic]['node_kind'] == 'external_mcp'
                    assert rows[generic].get('provider') != 'openai'
                assert new_rows[generic].get('provider') == old_rows[generic].get('provider')
    asyncio.run(run())


def test_fresh_mcp_node_route_uses_bound_instance_and_does_not_consume_mail(tmp_path, monkeypatch):
    async def run():
        async with live(tmp_path) as (runtime, people, parent, _):
            await seed(runtime, people, 2)
            instance = runtime.config['instance_id']
            target = people[0]['agent_id']
            records = runtime.root / 'external-mcp'
            records.mkdir(mode=0o700)
            binding = records / 'fixture.json'
            binding.write_text(json.dumps(dict(kind='orrery-external-mcp-node-v1', node_kind='external_mcp',
                scope_mode='fresh', mail_instance_id=instance, mail_agent_id=target, project_id=None)))
            binding.chmod(0o600)
            before = await snapshot(runtime)
            backend = Backend(parent.path, ROOT)
            with dashboard(parent, backend, monkeypatch, tmp_path) as (_, request):
                query = dict(mail_instance_id=instance, mail_agent_id=target, limit=1)
                path = '/api/mail/node-history?'
                code, page = await asyncio.to_thread(request, path+urlencode(query))
                assert code == 200, page
                assert len(page['messages']) == 1 and page['next_cursor']
                first, = page['messages']
                assert first['sender']['mail_agent_id'] == target
                query['cursor'] = page['next_cursor']
                code, page = await asyncio.to_thread(request, path+urlencode(query))
                assert code == 200 and page['messages'][0]['id'] != first['id']
                query['mail_instance_id'] = 'f'*32
                assert (await asyncio.to_thread(request, path+urlencode(query)))[0] == 404
            assert await snapshot(runtime) == before
    asyncio.run(run())


def test_fresh_mcp_history_requires_authenticated_viewer_participation(tmp_path, monkeypatch):
    from dashboard import mobile_relay
    from test_mobile_relay import serving

    async def run():
        async with live(tmp_path) as (runtime, people, parent, _):
            viewer, target, other = [person['agent_id'] for person in people]
            assert parent.context['mail_agent_id'] == viewer
            async with runtime.sessions() as session:
                cases = [
                    (target, [(other, 'to')], 'unrelated', 6),
                    (target, [(viewer, 'to'), (other, 'bcc')], 'viewer-to', 5),
                    (target, [(other, 'to'), (viewer, 'bcc')], 'viewer-bcc', 4),
                    (viewer, [(target, 'to')], 'viewer-sent', 3),
                    (viewer, [(target, 'bcc'), (other, 'to')], 'target-bcc', 2),
                ]
                for sender, recipients, subject, seconds in cases:
                    msg = Message(project_id=1, sender_id=sender, subject=subject, body_md=subject,
                                  thread_id='same-thread', created_ts=datetime(2026, 1, 1, 0, 0, seconds, tzinfo=timezone.utc))
                    session.add(msg)
                    await session.flush()
                    for agent, kind in recipients:
                        session.add(MessageRecipient(message_id=msg.id, agent_id=agent, kind=kind))
                await session.commit()
            instance = runtime.config['instance_id']
            records = runtime.root / 'external-mcp'
            records.mkdir(mode=0o700)
            binding = records / 'fixture.json'
            binding.write_text(json.dumps(dict(kind='orrery-external-mcp-node-v1', node_kind='external_mcp',
                scope_mode='fresh', mail_instance_id=instance, mail_agent_id=target, project_id=None)))
            binding.chmod(0o600)
            before = await snapshot(runtime)
            backend = Backend(parent.path, ROOT)
            with dashboard(parent, backend, monkeypatch, tmp_path) as (module, request):
                query = urlencode(dict(mail_instance_id=instance, mail_agent_id=target))
                for route in ('/api/mail/node-history', '/api/mobile-mail-node-history'):
                    code, page = await asyncio.to_thread(request, route+'?'+query)
                    assert code == 200, page
                    assert [msg['subject'] for msg in page['messages']] == ['viewer-to', 'viewer-bcc', 'viewer-sent']
                    assert all(msg['body_md'] != 'unrelated' for msg in page['messages'])
                    assert {(r['mail_agent_id'], r['kind']) for r in page['messages'][0]['recipients']} == {
                        (viewer, 'to')}
                    assert {(r['mail_agent_id'], r['kind']) for r in page['messages'][1]['recipients']} == {
                        (other, 'to'), (viewer, 'bcc')}
                projected = page['messages']

                def relay_request():
                    import urllib.request

                    httpd = module.ThreadingHTTPServer(('127.0.0.1', 0), module.Handler)
                    with serving(httpd) as upstream:
                        config = mobile_relay.Config(
                            'owner@example.test', 'https://viewer.example.ts.net:9443', upstream_port=upstream,
                        )
                        with serving(mobile_relay.make_server(config, test_port=0)) as port:
                            request = urllib.request.Request(
                                f'http://127.0.0.1:{port}/view/mail/node-history?{query}',
                                headers={'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':'owner@example.test'},
                            )
                            with urllib.request.urlopen(request, timeout=4) as response:
                                return response.status, json.load(response)

                relay_status, relay_page = await asyncio.to_thread(relay_request)
                assert relay_status == 200 and relay_page['messages'] == projected
                from agentstack_mail import node_history
                with monkeypatch.context() as limits:
                    limits.setattr(node_history, 'MAX_WORK_STEPS', 1)
                    limits.setattr(node_history, 'WORK_CHECK_INTERVAL', 1)
                    code, page = await asyncio.to_thread(request, '/api/mail/node-history?'+query)
                    assert code == 503 and page == {'ok': False, 'error': 'mail_page_unavailable'}
                code, page = await asyncio.to_thread(request, '/api/mail/node-history?'+query)
                assert code == 200 and len(page['messages']) == 3
            assert await snapshot(runtime) == before
    asyncio.run(run())
