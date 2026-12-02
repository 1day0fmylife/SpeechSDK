from fastapi.testclient import TestClient
from speechkit.app import Config, create_app
import pytest
TOKEN='x'*32
H={'Authorization':'Bearer '+TOKEN}
P={**H,'Content-Type':'application/octet-stream'}
@pytest.fixture
def c():
    with TestClient(create_app(Config(TOKEN,engine='mock',max_seconds=1))) as c: yield c

def start(c):
    r=c.post('/v1/sessions',json={'language':'kk'},headers=H); assert r.status_code==201; return '/v1/sessions/'+r.json()['session_id']

def test_auth(c):
    assert c.get('/v1/capabilities').status_code==401
    assert c.get('/readyz').status_code==200

def test_lifecycle(c):
    s=start(c)
    assert c.post('/v1/sessions',json={},headers=H).status_code==429
    p=s+'/chunks/0'; r=c.put(p,content=b'\0'*320,headers=P); assert r.status_code==200
    assert c.put(p,content=b'\0'*320,headers=P).json()==r.json()
    assert c.put(p,content=b'\1'*320,headers=P).status_code==409
    assert c.put(s+'/chunks/2',content=b'\0'*320,headers=P).status_code==409
    r=c.post(s+'/finish',headers=H); assert r.json()=={'final':True,'raw':' mock end','text':' mock end','audio_ms':10}
    s=start(c); assert c.delete(s,headers=H).status_code==204
    assert c.delete(s,headers=H).status_code==204

def test_limits(c):
    s=start(c);p=s+'/chunks/0'
    assert c.put(p,content=b'x',headers=P).status_code==422
    assert c.put(p,content=b'x'*32002,headers=P).status_code==413
    assert c.put(p,content=b'x'*32000,headers=P).status_code==200
    assert c.put(s+'/chunks/1',content=b'xx',headers=P).status_code==413

def test_v4_language():
    with TestClient(create_app(Config(TOKEN,engine='mock',model='v4_rnnt'))) as c:
        assert c.post('/v1/sessions',json={'language':'kk'},headers=H).status_code==422

def test_independent_sessions():
    with TestClient(create_app(Config(TOKEN,engine='mock',slots=2))) as c:
        a,b=start(c),start(c)
        c.put(a+'/chunks/0',content=b'xx',headers=P)
        assert c.post(b+'/finish',headers=H).json()['text']==''
        assert c.post(a+'/finish',headers=H).json()['text']==' mock end'
