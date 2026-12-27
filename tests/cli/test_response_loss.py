import json
import socket
import pytest
from krita_relay import envelope
from krita_relay.contract.wire import protocol
from krita_relay.ops_client import OpsClient, ClientError
from socket_bridge import socket_bridge


@pytest.mark.parametrize('failure', ['eof','reset','malformed'])
def test_actual_client_write_response_lost_is_unknown_and_never_retried(tmp_path,failure):
    modifications=[]
    def handler(message,conn):
        if message['op']=='hello':
            return {'protocol_version':1}
        modifications.append(message)
        if failure=='reset':
            conn.shutdown(socket.SHUT_RDWR)
        if failure=='malformed':
            conn.sendall(b'{invalid}\n')
        return None
    deadline=protocol.monotonic()+2
    with socket_bridge(tmp_path,handler) as (discovery,calls):
        with OpsClient('write',deadline,discovery=discovery) as client:
            with pytest.raises(ClientError) as caught:
                client.call('doc.crop',{'x':0,'y':0,'width':1,'height':1})
        assert caught.value.unknown_result is True
        assert caught.value.business_sent is True
        body = json.loads(json.dumps(envelope.failure("geometry", "+crop", "write", caught.value)))
        details = body["error"]["details"]
        assert body["request_id"] == "write" and details["op_id"] == "write:2"
        assert details["business_sent"] and details["last_action_unknown"]
        assert details["outcome"] == "unknown" and details["confirmed_undo_steps"] == 0
        assert details["phase"] == "response" and details["undo_steps_unknown"]
        assert 'unknown' in caught.value.message
        assert 'Observe' in caught.value.message
        assert 'retry' not in caught.value.message
        assert len(modifications)==1
        assert [message['op'] for message in calls]==['hello','doc.crop']
        assert {message['deadline_mono'] for message in calls}=={deadline}


def test_connection_failure_before_write_not_unknown(tmp_path):
    path=tmp_path/'bridge.json'
    path.write_text(json.dumps({'address':str(tmp_path/'absent.sock')}))
    with OpsClient('write',protocol.monotonic()+1,discovery=path) as client:
        with pytest.raises(ClientError) as caught:
            client.call('filter.create_mask',{})
    assert not caught.value.business_sent
    assert not caught.value.unknown_result
    assert caught.value.details["outcome"] == "not_applied"
    assert caught.value.details["phase"] == "connect" and caught.value.details["op_id"] is None


def test_hello_eof_before_business_not_unknown(tmp_path):
    with socket_bridge(tmp_path,lambda request,conn:None) as (discovery,calls):
        with OpsClient('write',protocol.monotonic()+1,discovery=discovery) as client:
            with pytest.raises(ClientError) as caught:
                client.call('filter.create_mask',{})
        assert not caught.value.unknown_result
        assert not caught.value.business_sent
        assert caught.value.details["outcome"] == "not_applied"
        assert caught.value.details["op_id"] is None and not caught.value.details["business_sent"]
        assert [message['op'] for message in calls]==['hello']


def test_hello_and_multiple_calls_use_original_deadline(tmp_path):
    deadline=protocol.monotonic()+1
    with socket_bridge(tmp_path,lambda request,conn:{'protocol_version':1}) as (discovery,calls):
        with OpsClient('state',deadline,discovery=discovery) as client:
            for op in ['status','doc.info','undo.state']:
                client.call(op,{})
        assert [message['op'] for message in calls]==['hello','status','doc.info','undo.state']
        assert {message['deadline_mono'] for message in calls}=={deadline}


@pytest.mark.parametrize("version", [3, 999])
def test_hello_protocol_mismatch_prevents_business(tmp_path, version):
    with socket_bridge(tmp_path,lambda request,conn:{'protocol_version':version}) as (discovery,calls):
        with OpsClient('write',protocol.monotonic()+1,discovery=discovery) as client:
            with pytest.raises(protocol.OpError,match='PROTOCOL_MISMATCH') as caught:
                client.call('filter.create_mask',{})
        assert caught.value.details["outcome"] == "not_applied"
        assert caught.value.details["op_id"] is None and not caught.value.details["business_sent"]
        assert [message['op'] for message in calls]==['hello']


def test_remaining_budget_decreases_across_handshake_and_aggregate_calls(tmp_path,monkeypatch):
    real_remaining=protocol.remaining
    budgets=[]
    def observe(deadline):
        budget=real_remaining(deadline)
        budgets.append(budget)
        return budget
    monkeypatch.setattr(protocol,'remaining',observe)
    with socket_bridge(tmp_path,lambda request,conn:{'protocol_version':1}) as (discovery,calls):
        with OpsClient('read',protocol.monotonic()+2,discovery=discovery) as client:
            client.call('status')
            client.call('doc.info')
            client.call('undo.state')
    assert len(budgets)>5
    assert budgets==sorted(budgets,reverse=True)
    assert budgets[-1]<budgets[0]
