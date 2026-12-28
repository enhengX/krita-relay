import json

import pytest

from krita_relay.contract.wire import protocol
from krita_relay import app
from socket_bridge import socket_bridge


@pytest.mark.parametrize('argv,rectangle', [
    (['--x','3','--y','4','--width','80','--height','60'], {'x':3,'y':4,'width':80,'height':60}),
    (['--aspect-ratio','16:9'], {'x':0,'y':38,'width':400,'height':225}),
])
def test_canonical_crop_survives_app_validation_and_binds_target(runtime_env,capsys,argv,rectangle):
    doc_id = 'doc-' + 'a' * 32 + '-1'
    def peer(message, conn):
        if message['op']=='hello':
            return {'protocol_version':1}
        if message['op']=='doc.info':
            return {'document_id':doc_id,'width':400,'height':300}
        return {'document_id':doc_id,'undo_steps':1,'undo_command':'Crop','width':rectangle['width'],'height':rectangle['height']}
    with socket_bridge(protocol.config_dir(),peer) as (_,calls):
        code=app.main(['geometry','+crop','--doc',doc_id,*argv])
    output=json.loads(capsys.readouterr().out)
    assert code==0 and output['ok']
    assert calls[-1]['op']=='doc.crop'
    assert calls[-1]['params']=={'document_id':doc_id,**rectangle}
    assert len({call['deadline_mono'] for call in calls})==1


def test_valid_business_timeout_keeps_detailed_message_full_envelope(runtime_env,capsys):
    detail='Rotation outcome is unknown. Inspect the document before repeating.'
    def peer(message, conn):
        if message['op']=='hello':
            return {'protocol_version':1}
        conn.sendall(protocol.encode(protocol.failure(message['id'],protocol.TIMEOUT,detail)))
        return None
    with socket_bridge(protocol.config_dir(), peer) as (_, calls):
        code = app.main(["geometry", "+orient", "--degrees", "3", "--doc", "fixed"])
    output = json.loads(capsys.readouterr().out)
    request_id = output["request_id"]
    assert code == 1
    assert output == {"ok": False, "domain": "geometry", "command": "+orient", "request_id": request_id,
                      "error": {"code": "TIMEOUT", "message": detail, "details": {
                          "outcome": "unknown", "phase": "response", "document_id": None,
                          "created_uuids": [], "confirmed_undo_steps": 0, "last_action_unknown": True,
                          "undo_steps_unknown": True, "op_id": f"{request_id}:2", "business_sent": True,
                      }}}
    assert calls[-1]["id"] == f"{request_id}:2"
    assert [call["op"] for call in calls].count("doc.rotate") == 1
