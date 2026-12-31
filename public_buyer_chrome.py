"""Isolated public-page headless reader. Never connects to an existing profile.
Read-only browsing and variant selectors; no purchase, restock, login or form submit.
Stop on explicit access block, security challenge, or rate limit. Do not retry via another identity.
"""
import base64, hashlib, json, os, secrets, shutil, socket, struct, subprocess, tempfile, time, signal
from urllib.parse import urlsplit
from urllib.request import urlopen

class AccessRestricted(RuntimeError):pass
class CDP:
    def __init__(self,url):
        u=urlsplit(url)
        if u.scheme!='ws' or u.hostname!='127.0.0.1':raise ValueError('only local temporary Chrome')
        self.sock=socket.create_connection((u.hostname,u.port),timeout=20)
        self.file=self.sock.makefile('rb')
        key=base64.b64encode(secrets.token_bytes(16)).decode()
        path=u.path+('?' + u.query if u.query else '')
        req=(f'GET {path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n'
             f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n')
        self.sock.sendall(req.encode())
        status=self.file.readline().decode().strip();headers={}
        while True:
            l=self.file.readline().decode().strip()
            if not l:break
            k,v=l.split(':',1);headers[k.lower()]=v.strip()
        token=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        if '101' not in status or headers.get('sec-websocket-accept')!=token:
            raise RuntimeError('local websocket refused')
        self.n=0
    def send_frame(self, op, data):
        length=len(data);mask=secrets.token_bytes(4)
        h=bytes([0x80|op])
        if length<126:h+=bytes([0x80|length])
        elif length<65536:h+=bytes([0x80|126])+struct.pack('!H',length)
        else:h+=bytes([0x80|127])+struct.pack('!Q',length)
        self.sock.sendall(h+mask+bytes(v^mask[i%4] for i,v in enumerate(data)))
    def recv_frame(self):
        h=self.file.read(2)
        if len(h)!=2:raise EOFError('CDP closed')
        fin=bool(h[0]&0x80);op=h[0]&15;length=h[1]&127
        if length==126:length=struct.unpack('!H',self.file.read(2))[0]
        if length==127:length=struct.unpack('!Q',self.file.read(8))[0]
        mask=self.file.read(4) if h[1]&128 else None;data=self.file.read(length)
        if len(data)!=length:raise EOFError('truncated CDP data')
        if mask:data=bytes(v^mask[i%4] for i,v in enumerate(data))
        return fin,op,data
    def message(self):
        chunks=[]
        while True:
            fin,op,data=self.recv_frame()
            if op==8:raise EOFError('CDP closed')
            if op==9:self.send_frame(10,data);continue
            if op in (0,1):chunks.append(data)
            if fin and chunks:return json.loads(b''.join(chunks))
    def call(self,method,params=None):
        self.n+=1;n=self.n
        self.send_frame(1,json.dumps({'id':n,'method':method,'params':params or {}}).encode())
        while True:
            r=self.message()
            if r.get('id')==n:
                if 'error' in r:raise RuntimeError(r['error'])
                return r.get('result',{})
    def evaluate(self,expr):
        r=self.call('Runtime.evaluate',{'expression':expr,'returnByValue':True,'awaitPromise':True})
        if r.get('exceptionDetails'):raise RuntimeError(r['exceptionDetails'])
        return r.get('result',{}).get('value')
    def close(self):
        try:self.send_frame(8,b'')
        except OSError:pass
        self.file.close();self.sock.close()

class PublicChrome:
    def __init__(self,chrome=None):
        self.chrome=chrome or os.environ.get('PUBLIC_CHROME') or shutil.which('chromium') or shutil.which('google-chrome') or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
    def __enter__(self):
        self.dir=tempfile.TemporaryDirectory(prefix='buyer-audit-headless-',ignore_cleanup_errors=True)
        self.proc=subprocess.Popen([self.chrome,'--headless=new','--no-first-run','--no-default-browser-check',
            '--disable-extensions','--disable-background-networking','--disable-gpu','--window-size=1440,900',
            '--remote-debugging-address=127.0.0.1','--remote-debugging-port=0',
            '--user-data-dir='+self.dir.name,'about:blank'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
        try:
            path=os.path.join(self.dir.name,'DevToolsActivePort')
            for _ in range(100):
                if os.path.isfile(path):break
                if self.proc.poll() is not None:raise RuntimeError('headless Chrome could not launch')
                time.sleep(.1)
            with open(path) as f:p=int(f.readline().strip())
            with urlopen(f'http://127.0.0.1:{p}/json/list',timeout=5) as r:pages=json.load(r)
            tab=next(x for x in pages if x.get('type')=='page')
            self.cdp=CDP(tab['webSocketDebuggerUrl'])
            self.cdp.call('Page.enable')
            self.cdp.call('Emulation.setDeviceMetricsOverride',{'width':1440,'height':900,'deviceScaleFactor':1,'mobile':False})
            return self
        except Exception:
            self.__exit__(None,None,None);raise
    def __exit__(self,*_):
        try:
            if hasattr(self,'cdp'):self.cdp.close()
        finally:
            try:os.killpg(self.proc.pid,signal.SIGTERM)
            except ProcessLookupError:pass
            try:self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:os.killpg(self.proc.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                self.proc.wait()
            time.sleep(.4)
            self.dir.cleanup()
    def get(self,url,timeout=25):
        if not url.startswith('https://'):raise ValueError('public HTTPS only')
        result=self.cdp.call('Page.navigate',{'url':url})
        if result.get('errorText'):raise RuntimeError(result['errorText'])
        limit=time.monotonic()+timeout
        while time.monotonic()<limit:
            info=self.cdp.evaluate("""(() => ({href:location.href,title:document.title,
            ready:document.readyState,text:document.body?.innerText?.slice(0,600)||'',
            pageStatus:performance.getEntriesByType('navigation')[0]?.responseStatus||0,
            hasControls:!!document.querySelector('.card-item-addcart, .variations_form,table.FS2_additional_image_tableVariation_table,button[data-title-product]')}))()""")
            if info:
                if info.get('pageStatus') in (401,403,429):raise AccessRestricted(str(info))
                txt=(info.get('title','')+' '+info.get('text','')).lower()
                if any(x in txt for x in ('too many requests','access denied','403 forbidden','performing security verification','verify you are human','attention required!','just a moment...')):
                    raise AccessRestricted(txt[:150])
                if (urlsplit(info.get('href','')).hostname==urlsplit(url).hostname and (info.get('ready')=='complete' or info.get('hasControls'))):
                    return info
            time.sleep(.2)
        raise RuntimeError('public page did not load: '+str(info)[:350])
    def read(self,script):
        return self.cdp.evaluate('('+script+')()')
