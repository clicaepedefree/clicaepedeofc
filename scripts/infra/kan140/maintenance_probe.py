"""Fixed GET-only HTTP/verified-TLS probe, isolated behind a process deadline.

No credentials, proxies, redirects, sends or endpoint configuration. The child
has no descendants and only emits bounded header observations. Its hard parent
deadline also covers DNS, TLS and slowly delivered headers. Import is inert.
This proves attributed API denial, NOT exclusion of Docker/file/panel writers.
"""
import json
import os
import subprocess
import sys

import maintenance_fence as fence
import native_routing


PROBE = r'''
import http.client,json,re,ssl,sys
value=json.load(sys.stdin)
assert set(value)=={'owner','challenge'}
assert all(type(value[k]) is str and re.fullmatch('[a-f0-9]{32}',value[k]) for k in value)
host='painel.clicaepede.com.br'
rows=[]
for entry in ('http','https'):
 connection=(http.client.HTTPSConnection(host,timeout=8,context=ssl.create_default_context())
             if entry=='https' else http.client.HTTPConnection(host,timeout=8))
 try:
  connection.request('GET','/api?kan140_probe='+value['challenge'],headers={
   'Connection':'close','Cache-Control':'no-cache, no-store','Pragma':'no-cache',
   'Accept-Encoding':'identity','X-KAN140-Probe':value['challenge']})
  response=connection.getresponse()
  headers=response.getheaders()
  owners=[v for k,v in headers if k.lower()=='x-kan140-maintenance-owner']
  ages=[v for k,v in headers if k.lower()=='age']
  assert len(owners)==1 and owners[0]==value['owner']
  assert not ages or ages==['0']
  assert response.status==418 and response.getheader('Location') is None
  rows.append({'entrypoint':entry,'status':response.status,'owner_header':owners[0],'redirected':False})
  response.close()
 finally:connection.close()
print(json.dumps({'responses':rows},separators=(',',':')))
'''


class NativeProbe:
    def __init__(self, *, _run=subprocess.run):
        self._run = _run

    def __call__(self, request):
        fence.require(type(request) is fence.ProbeRequest
                      and request.host == fence.HOST and request.path == '/api'
                      and fence.hex_pin(request.owner, 32)
                      and fence.hex_pin(request.challenge, 32)
                      and fence.hex_pin(request.guard_sha256), 'probe-request-rejected')
        try:
            result = self._run([sys.executable, '-I', '-c', PROBE],
                input=json.dumps({'owner': request.owner, 'challenge': request.challenge}).encode(),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
                env={key: value for key, value in os.environ.items()
                     if key in ('PATH', 'SYSTEMROOT', 'WINDIR')}, check=False)
            fence.require(result.returncode == 0 and len(result.stdout) <= 4096,
                          'native-denial-unproven')
            value = native_routing.decode(result.stdout)
            fence.require(set(value) == {'responses'} and type(value['responses']) is list
                          and len(value['responses']) == 2, 'native-denial-unproven')
            responses = []
            for entry, row in zip(('http', 'https'), value['responses']):
                fence.require(type(row) is dict and set(row) == {
                    'entrypoint', 'status', 'owner_header', 'redirected'}
                    and row['entrypoint'] == entry and type(row['status']) is int
                    and row['status'] == 418 and row['owner_header'] == request.owner
                    and row['redirected'] is False, 'native-denial-unproven')
                responses.append(fence.Denial(**row))
            return fence.ProbeProof(request, tuple(responses))
        except Exception:
            raise fence.Rejected('native-denial-unproven') from None
