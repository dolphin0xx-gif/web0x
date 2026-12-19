#!/usr/bin/env python3
"""Code Studio 0X helper: a small local bridge to arduino-cli.
Install arduino-cli (https://arduino.github.io/arduino-cli/), then run:  python helper.py
It only listens on 127.0.0.1:8765."""
import base64, glob, json, os, re, shutil, subprocess, tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

TOKEN = os.environ.get('CS_TOKEN', '')
CLI = shutil.which('arduino-cli') or 'arduino-cli'
URLS = ['https://espressif.github.io/arduino-esp32/package_esp32_index.json',
        'https://arduino.esp8266.com/stable/package_esp8266com_index.json',
        'https://github.com/earlephilhower/arduino-pico/releases/download/global/package_rp2040_index.json']

def cli(*a, env=None):
    p = subprocess.run([CLI, *a], capture_output=True, text=True, timeout=1800, env={**os.environ, **(env or {})})
    return p.returncode, p.stdout + p.stderr

def jcli(*a):
    p = subprocess.run([CLI, *a, '--json'], capture_output=True, text=True, timeout=300)
    try: return json.loads(p.stdout or '{}')
    except ValueError: return {}

def build_args(b, out):
    a = ['--fqbn', b['fqbn'], '--output-dir', out]
    if b.get('warnings') and b['warnings'] != 'default': a += ['--warnings', b['warnings']]
    if b.get('verbose'): a.append('-v')
    return a

def with_sketch(b, fn):
    d = tempfile.mkdtemp()
    try:
        s = os.path.join(d, 'sketch'); os.makedirs(s)
        open(os.path.join(s, 'sketch.ino'), 'w', encoding='utf-8').write(b['sketch'])
        for n, c in (b.get('files') or {}).items():
            n = os.path.basename(n)
            if re.fullmatch(r'[\w-]+\.(ino|h|hpp|c|cpp)', n) and n != 'sketch.ino': open(os.path.join(s, n), 'w', encoding='utf-8').write(c)
        return fn(s, os.path.join(d, 'out'))
    finally: shutil.rmtree(d, ignore_errors=True)

def compile_(b):
    def go(s, out):
        rc, log = cli('compile', *build_args(b, out), s)
        files = []
        for f in glob.glob(out + '/*'):
            if f.split('.')[-1] in ('bin', 'hex', 'uf2') and os.path.getsize(f) < 16e6:
                files.append({'name': os.path.basename(f), 'data': base64.b64encode(open(f, 'rb').read()).decode()})
        return {'ok': rc == 0, 'log': log, 'files': files}
    return with_sketch(b, go)

def upload_(b):
    def go(s, out):
        a = ['compile', '--upload', '-p', b['port'], *build_args(b, out)]
        if b.get('programmer'): a += ['-P', b['programmer']]
        rc, log = cli(*a, s)
        return {'ok': rc == 0, 'log': log}
    return with_sketch(b, go)

def zip_(b):
    d = tempfile.mkdtemp()
    try:
        p = os.path.join(d, os.path.basename(b['name']) or 'lib.zip'); open(p, 'wb').write(base64.b64decode(b['data']))
        return ok(cli('lib', 'install', '--zip-path', p, env={'ARDUINO_LIBRARY_ENABLE_UNSAFE_INSTALL': 'true'}))
    finally: shutil.rmtree(d, ignore_errors=True)

def ok(rc_log): return {'ok': rc_log[0] == 0, 'log': rc_log[1]}
def core_id(b): return b.get('core') or ':'.join(b.get('fqbn', '').split(':')[:2])

def ports():
    j = jcli('board', 'list'); items = j.get('detected_ports', j) if isinstance(j, dict) else j
    out = []
    for i in items or []:
        p = i.get('port', i); out.append({'address': p.get('address', ''), 'label': p.get('label', '') or p.get('protocol_label', '')})
    return {'ports': out}

def libs_search(q):
    out = []
    for l in jcli('lib', 'search', q).get('libraries', [])[:40]:
        lt = l.get('latest', {}); out.append({'name': l.get('name'), 'version': lt.get('version', ''), 'sentence': lt.get('sentence', '')})
    return {'libs': out}

def libs_list():
    return {'libs': [{'name': x['library']['name'], 'version': x['library'].get('version', '')} for x in jcli('lib', 'list').get('installed_libraries', [])]}

def cores(cmd, q=None):
    j = jcli('core', cmd, *( [q] if q else [] )); out = []
    for p in j.get('platforms', []):
        rel = p.get('releases', {}); v = p.get('installed_version') or p.get('latest_version') or ''
        name = (rel.get(v) or next(iter(rel.values()), {})).get('name', p.get('id'))
        out.append({'id': p['id'], 'name': name, 'version': v})
    return {'cores': out}

POST = {'/compile': compile_, '/upload': upload_, '/lib/zip': zip_,
  '/bootloader': lambda b: ok(cli('burn-bootloader', '-b', b['fqbn'], '-p', b['port'], '-P', b['programmer'])),
  '/core/install': lambda b: ok(cli('core', 'install', core_id(b))), '/core/uninstall': lambda b: ok(cli('core', 'uninstall', core_id(b))),
  '/core/upgrade': lambda b: ok(cli('core', 'upgrade')), '/lib/install': lambda b: ok(cli('lib', 'install', b['name'])),
  '/lib/uninstall': lambda b: ok(cli('lib', 'uninstall', b['name'])), '/lib/upgrade': lambda b: ok(cli('lib', 'upgrade'))}
GET = {'/ports': lambda q: ports(), '/lib/search': lambda q: libs_search(q), '/lib/list': lambda q: libs_list(),
  '/core/search': lambda q: cores('search', q), '/core/list': lambda q: cores('list')}

class H(BaseHTTPRequestHandler):
    def send(self, obj, code=200):
        data = json.dumps(obj).encode()
        self.send_response(code)
        for k, v in [('Content-Type', 'application/json'), ('Access-Control-Allow-Origin', '*'), ('Access-Control-Allow-Headers', 'content-type, x-token'),
                     ('Access-Control-Allow-Methods', 'GET, POST, OPTIONS'), ('Access-Control-Allow-Private-Network', 'true'), ('Content-Length', str(len(data)))]:
            self.send_header(k, v)
        self.end_headers(); self.wfile.write(data)
    def do_OPTIONS(self): self.send({})
    def do_GET(self):
        if TOKEN and self.headers.get('x-token') != TOKEN: return self.send({'error': 'bad token'}, 401)
        u = urlparse(self.path); f = GET.get(u.path)
        try: self.send(f(parse_qs(u.query).get('q', [''])[0]) if f else {'error': 'not found'}, 200 if f else 404)
        except Exception as e: self.send({'ok': False, 'log': str(e)}, 500)
    def do_POST(self):
        if TOKEN and self.headers.get('x-token') != TOKEN: return self.send({'error': 'bad token'}, 401)
        f = POST.get(urlparse(self.path).path)
        try:
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
            self.send(f(body) if f else {'error': 'not found'}, 200 if f else 404)
        except Exception as e: self.send({'ok': False, 'log': str(e)}, 500)
    def log_message(self, *a): pass

if __name__ == '__main__':
    have = cli('config', 'get', 'board_manager.additional_urls')[1]
    for u in URLS:
        if u not in have: cli('config', 'add', 'board_manager.additional_urls', u)
    print('Updating board index…'); cli('core', 'update-index'); cli('lib', 'update-index')
    print('Code Studio 0X helper running on http://127.0.0.1:8765  (Ctrl+C to stop)')
    host, prt = os.environ.get('CS_HOST', '127.0.0.1'), int(os.environ.get('PORT', 8765))
    if host != '127.0.0.1' and not TOKEN: raise SystemExit('Refusing to listen publicly without CS_TOKEN set.')
    ThreadingHTTPServer((host, prt), H).serve_forever()
